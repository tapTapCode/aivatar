"""Channel-scoped media review and rights checks for Studio's local library."""
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
from shutil import rmtree
from stat import S_ISREG
from typing import Annotated, Literal
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from pipeline.core.config import settings
from pipeline.models.entities import Channel, LibraryAsset, uid
from pipeline.render.ffmpeg import sha256
from pipeline.storage.db import get_db
from pipeline.studio.commercial import require_local_commercial
from pipeline.studio.library_match import TOPICS, matches_search
from pipeline.studio.library_media import ingest

router = APIRouter(prefix="/library", tags=["Media library"], dependencies=[Depends(require_local_commercial)])

_TERMS = ("source", "source_type", "owner", "license", "restrictions", "expires_on")
_TECHNICAL = ("width", "height", "duration", "fps", "is_still", "warnings", "checksum")
Title = Annotated[str, Field(min_length=1, max_length=200)]
Description = Annotated[str, Field(max_length=2000)]
Tag = Annotated[str, Field(min_length=1, max_length=100)]


class LibraryMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    channel_id: str = Field(min_length=1, max_length=36)
    source: Description = ""
    source_type: Literal["upload", "stock", "archive", "reusable", "graphic",
                         "generated_still", "generated_motion"] = "upload"
    owner: Description = ""
    license: Description = ""
    restrictions: Description = ""
    expires_on: date | None = None
    topics: list[Tag] = Field(default_factory=list, max_length=64)
    depicted: list[Tag] = Field(default_factory=list, max_length=64)
    action: Description = ""
    setting: Description = ""
    intent: Description = ""
    collections: list[Tag] = Field(default_factory=list, max_length=64)
    rights_confirmed: StrictBool = False
    approved: StrictBool = False

    @field_validator("expires_on", mode="before")
    @classmethod
    def iso_date(cls, value):
        if value is not None and (not isinstance(value, str) or len(value) != 10 or value[4:5] != "-"):
            raise ValueError("Use a YYYY-MM-DD expiry date.")
        return value

    @field_validator("topics", "depicted", "collections")
    @classmethod
    def unique_tags(cls, values: list[str], info) -> list[str]:
        distinct = {}
        for value in values:
            key = value.casefold()
            if info.field_name == "topics" and key not in TOPICS:
                raise ValueError(f"Choose one of these topics: {', '.join(TOPICS)}.")
            distinct.setdefault(key, key if info.field_name == "topics" else value)
        return list(distinct.values())


class LibraryCreate(LibraryMetadata):
    title: Title
    path: str = Field(min_length=1, max_length=4096)


class LibraryUpdate(LibraryMetadata):
    expected_revision: int | None = Field(default=None, strict=True, ge=1)
    title: Title | None = None

    @field_validator("title")
    @classmethod
    def nonempty_title(cls, value):
        if value is None:
            raise ValueError("Keep a title for the asset.")
        return value


def _file_state(path: Path) -> list[int] | None:
    """Accept only the canonical, server-named original in the managed upload folder."""
    root = settings.aivatar_workspace.resolve() / "uploads" / "asset"
    try:
        if (path.parent != root or str(UUID(path.stem, version=4)) != path.stem
                or path.suffix != path.suffix.lower() or path.resolve(strict=True) != path):
            return None
        stat = path.stat()
        if not S_ISREG(stat.st_mode) or stat.st_nlink != 1 or not 0 < stat.st_size <= 100 * 1024 * 1024:
            return None
        return [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]
    except (ValueError, OSError, RuntimeError):
        return None


@lru_cache(maxsize=1024)
def _search_checksum(path: Path, state: tuple[int, ...]) -> str:
    """Cache only for search, keyed on the latest size, modification and change times."""
    return sha256(path)


def _rights_issues(asset: LibraryAsset | LibraryMetadata) -> list[str]:
    issues = [f"Record the {field} before approving this asset."
              for field in ("source", "owner", "license") if not getattr(asset, field).strip()]
    if asset.expires_on and asset.expires_on < datetime.now(timezone.utc).date():
        issues.append("The license has expired.")
    if not asset.rights_confirmed:
        issues.append("Confirm the rights for this channel.")
    if not asset.approved:
        issues.append("Approve this asset for reuse.")
    return issues


def _issues(asset: LibraryAsset, *, verify: bool) -> list[str]:
    issues = _rights_issues(asset)
    path = Path(asset.path)
    state = _file_state(path)
    if state is None:
        issues.append("The original is missing or outside managed storage.")
    elif verify or state != asset.file_state:
        # Avoid re-reading every video on each search. Render and approval checks
        # always read the bytes, even if the filesystem timestamps are unchanged.
        try:
            checksum = sha256(path) if verify else _search_checksum(path, tuple(state))
            if checksum != asset.checksum:
                issues.append("The original has changed. Upload and review it again.")
        except OSError:
            issues.append("The original could not be read.")
    return issues


def _public(asset: LibraryAsset, *, verify: bool = False) -> dict:
    issues = _issues(asset, verify=verify)
    base = f"/studio/library/{asset.id}"
    query = urlencode({"channel_id": asset.channel_id})
    fields = (*LibraryMetadata.model_fields, "id", "title", "revision", "rights_epoch", *_TECHNICAL)
    return {**{key: getattr(asset, key) for key in fields},
            "expires_on": asset.expires_on.isoformat() if asset.expires_on else None,
            "issues": issues, "eligible": not issues,
            "thumbnail_url": f"{base}/thumbnail?{query}", "proxy_url": f"{base}/proxy?{query}"}


def _lookup(db: Session, channel_id: str, asset_id: str) -> LibraryAsset | None:
    return db.scalar(select(LibraryAsset).where(
        LibraryAsset.channel_id == channel_id, LibraryAsset.id == asset_id,
    ).execution_options(populate_existing=True))


def library_item(db: Session, channel_id: str, asset_id: str, *, verify: bool = False) -> dict | None:
    """Return the current grant plus the private source path for internal production use."""
    if settings.aivatar_auth_mode != "local":
        return None
    asset = _lookup(db, channel_id, asset_id)
    return {**_public(asset, verify=verify), "path": asset.path} if asset else None


def library_items(db: Session, channel_id: str) -> list[dict]:
    if settings.aivatar_auth_mode != "local":
        return []
    assets = db.scalars(select(LibraryAsset).where(LibraryAsset.channel_id == channel_id)
                        .order_by(LibraryAsset.created_at.desc(), LibraryAsset.id)
                        .execution_options(populate_existing=True))
    return [_public(asset) for asset in assets]


@router.get("")
def list_assets(channel_id: str, q: str = "", topic: str = "", collection: str = "",
                approved_only: bool = False, db: Session = Depends(get_db)):
    if db.get(Channel, channel_id) is None:
        raise HTTPException(404, "Channel not found")
    topic, collection = topic.strip().casefold(), collection.strip().casefold()
    return [item for item in library_items(db, channel_id)
            if (not approved_only or item["eligible"])
            and (not topic or topic in item["topics"])
            and (not collection or any(tag.casefold() == collection for tag in item["collections"]))
            and matches_search(item, q)]


def _save(db: Session, asset: LibraryAsset) -> None:
    db.add(asset)
    try:
        db.commit()
    except (IntegrityError, StaleDataError) as exc:
        db.rollback()
        raise HTTPException(409, "The upload is already assigned or the asset changed. Reload the library.") from exc


@router.post("")
def add_asset(payload: LibraryCreate, db: Session = Depends(get_db)):
    if db.get(Channel, payload.channel_id) is None:
        raise HTTPException(404, "Channel not found")
    path = Path(payload.path)
    state = _file_state(path)
    if state is None or str(path) != payload.path:
        raise HTTPException(422, "Select a managed Studio asset upload.")
    if payload.approved and (issues := _rights_issues(payload)):
        raise HTTPException(422, " ".join(issues))
    if db.scalar(select(LibraryAsset.id).where(LibraryAsset.path == payload.path)):
        raise HTTPException(409, "This upload is already assigned to a library.")
    try:
        checksum = sha256(path)
    except OSError as exc:
        raise HTTPException(422, "The original could not be read.") from exc
    asset_id = uid()
    directory = settings.aivatar_workspace.resolve() / "library" / asset_id
    if directory.parent.is_symlink():
        raise HTTPException(422, "Invalid library storage folder.")
    try:
        directory.mkdir(parents=True)
    except OSError as exc:
        raise HTTPException(409, "Cannot create local library previews.") from exc
    try:
        try:
            media = ingest(path, directory)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        # Synced folders may change ctime without touching the media. A changed
        # file signature alone is not a reason to discard a completed preview.
        latest = _file_state(path)
        unchanged = latest is not None and checksum == media["checksum"]
        if unchanged and latest != state:
            try:
                unchanged = sha256(path) == checksum
            except OSError:
                unchanged = False
        if not unchanged:
            raise HTTPException(409, "The original changed while creating previews. Upload it again.")
        asset = LibraryAsset(id=asset_id, file_state=latest, **payload.model_dump(),
                             **{field: media[field] for field in _TECHNICAL})
        _save(db, asset)
    except Exception:
        rmtree(directory, ignore_errors=True)
        raise
    return _public(asset)


@router.patch("/{asset_id}")
def edit_asset(asset_id: str, payload: LibraryUpdate, db: Session = Depends(get_db)):
    asset = _lookup(db, payload.channel_id, asset_id)
    if asset is None:
        raise HTTPException(404, "Asset not found in this channel")
    if payload.expected_revision is not None and asset.revision != payload.expected_revision:
        raise HTTPException(409, "Asset changed. Reload the library before saving.")
    changes = payload.model_dump(exclude_unset=True, exclude={"channel_id", "expected_revision"})
    terms_changed = any(key in changes and changes[key] != getattr(asset, key) for key in _TERMS)
    if terms_changed:
        changes.setdefault("rights_confirmed", False)
        changes.setdefault("approved", False)
    if changes.get("rights_confirmed") is False:
        changes.setdefault("approved", False)
    if terms_changed or any(key in changes and changes[key] != getattr(asset, key)
                            for key in ("rights_confirmed", "approved")):
        asset.rights_epoch += 1
    for key, value in changes.items():
        setattr(asset, key, value)
    if changes.get("approved") and (issues := _issues(asset, verify=True)):
        raise HTTPException(422, " ".join(issues))
    _save(db, asset)
    return _public(asset)


@router.get("/{asset_id}/{kind}")
def preview(asset_id: str, kind: Literal["thumbnail", "proxy"], channel_id: str,
            db: Session = Depends(get_db)):
    asset = _lookup(db, channel_id, asset_id)
    if asset is None:
        raise HTTPException(404, "Asset not found in this channel")
    extension = ".mp4" if kind == "proxy" and not asset.is_still else ".jpg"
    path = settings.aivatar_workspace.resolve() / "library" / asset.id / (kind + extension)
    try:
        if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1:
            raise HTTPException(404, "Preview not found")
    except (OSError, RuntimeError) as exc:
        raise HTTPException(404, "Preview not found") from exc
    return FileResponse(path, media_type="video/mp4" if extension == ".mp4" else "image/jpeg",
                        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
