"""Exercise the actual local upload, catalog, rights, preview and migration boundaries."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import Session

from pipeline.core.config import settings
from pipeline.models.entities import Channel, LibraryAsset
from pipeline.render.ffmpeg import run, sha256
from pipeline.storage import migrate as bootstrap
from pipeline.studio import library
from pipeline.studio.library import library_item, library_items
from test_channel_studio import studio


CATALOG = "/studio/library"
GRANT = {"source": "Camera roll", "owner": "Field unit", "license": "Own footage",
         "rights_confirmed": True, "approved": True}


@pytest.fixture
def upload(studio, tmp_path, monkeypatch):
    client, _, channel = studio
    monkeypatch.setattr(settings, "aivatar_auth_mode", "local")

    def create(extension=".png", kind="asset"):
        original = tmp_path / ("sample" + extension)
        run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
             "testsrc2=s=320x180:r=24:d=1", *(["-frames:v", "1"] if extension == ".png" else []), str(original)])
        response = client.post(f"/studio/uploads/{kind}", headers={"X-Filename": original.name},
                               content=original.read_bytes())
        response.raise_for_status()
        return {"channel_id": channel["id"], "title": "Wetland field study", "path": response.json()["path"]}

    return create


def test_review_search_and_preview_real_uploads(studio, upload):
    client, engine, channel = studio
    scope = {"channel_id": channel["id"]}
    original = upload()
    still = client.post(CATALOG, json={**original, **GRANT, "source_type": "archive",
                        "topics": ["Nature", " wildlife ", "WILDLIFE"], "depicted": [" Heron ", "heron"],
                        "collections": ["Marsh birds", "MARSH BIRDS"], "restrictions": "Credit the field unit",
                        "action": "gliding", "setting": "reed bed", "intent": "Introduce the species"}).json()
    assert still["eligible"] and not still["issues"]
    assert still["revision"] == still["rights_epoch"] == 1
    assert still["checksum"] == sha256(Path(original["path"]))
    assert still["is_still"] and (still["width"], still["height"]) == (320, 180)
    assert still["fps"] == still["duration"] == 0 and still["warnings"]
    assert still["topics"] == ["nature", "wildlife"] and still["depicted"] == ["Heron"]
    assert still["collections"] == ["Marsh birds"]
    assert still["restrictions"] == "Credit the field unit"
    assert not ({"path", "file_state", "thumbnail_path", "proxy_path"} & still.keys())
    for key in ("thumbnail_url", "proxy_url"):
        image = client.get(still[key])
        assert image.headers["content-type"] == "image/jpeg" and image.content.startswith(b"\xff\xd8")
        assert "no-store" in image.headers["cache-control"]
    movie = client.post(CATALOG, json=upload(".mp4")).json()
    assert not movie["is_still"] and movie["fps"] == 24 and movie["duration"] == pytest.approx(1)
    assert movie["issues"] and not movie["approved"] and not movie["eligible"]
    clip = client.get(movie["proxy_url"])
    assert clip.headers["content-type"] == "video/mp4" and clip.content[4:8] == b"ftyp"
    assert client.get(CATALOG, params=scope).json() == [movie, still]
    for filters in ({"approved_only": True}, {"q": "field unit"}, {"topic": "WILDLIFE"},
                    {"collection": "marsh birds", "q": "heron", "topic": "nature"}):
        assert client.get(CATALOG, params={**scope, **filters}).json() == [still]
    assert client.get(CATALOG, params={**scope, "q": "forest"}).json() == []
    with Session(engine) as db:
        assert library_items(db, channel["id"]) == [movie, still]
        loaded = library_item(db, channel["id"], still["id"], verify=True)
        assert loaded == {**still, "path": original["path"]}


def test_approval_requires_current_terms_and_explicit_confirmation(studio, upload):
    client, engine, channel = studio
    scope = {"channel_id": channel["id"]}
    initial = client.post(CATALOG, json=upload()).json()
    url = CATALOG + "/" + initial["id"]
    today = datetime.now(timezone.utc).date()
    yesterday = (today - timedelta(days=1)).isoformat()
    for bad in ({"owner": " "}, {"source": ""}, {"license": ""}, {"rights_confirmed": False},
                {"expires_on": yesterday}, {"approved": "true"}, {"rights_confirmed": 1}):
        assert client.patch(url, json={**scope, **GRANT, **bad}).status_code == 422
    assert client.get(CATALOG, params=scope).json() == [initial]
    first = client.patch(url, json={**scope, **GRANT, "expires_on": today.isoformat(),
                                    "expected_revision": 1}).json()
    assert first["eligible"] and first["revision"] == first["rights_epoch"] == 2
    assert client.patch(url, json={**scope, "expected_revision": 1, "title": "Stale"}).status_code == 409
    renamed = client.patch(url, json={**scope, "title": "Marsh", "topics": ["wildlife"]}).json()
    assert renamed["eligible"] and renamed["revision"] == 3 and renamed["rights_epoch"] == 2
    with Session(engine) as worker:
        cached = worker.get(LibraryAsset, initial["id"])
        revoked = client.patch(url, json={**scope, "rights_confirmed": False}).json()
        assert not revoked["approved"] and not revoked["eligible"]
        assert cached.approved
        assert not library_item(worker, channel["id"], cached.id, verify=True)["eligible"]
        restored = client.patch(url, json={**scope, "approved": True, "rights_confirmed": True}).json()
        assert restored["eligible"] and restored["rights_epoch"] == 4
        assert library_item(worker, channel["id"], cached.id, verify=True)["rights_epoch"] == 4
    for key, value in (("source", "New source"), ("source_type", "stock"), ("owner", "Archive"),
                       ("license", "Licensed only"), ("restrictions", "Attribution"), ("expires_on", None)):
        changed = client.patch(url, json={**scope, key: value}).json()
        assert not changed["approved"] and not changed["rights_confirmed"] and not changed["eligible"]
        assert client.patch(url, json={**scope, "approved": True}).status_code == 422
        confirmed = client.patch(url, json={**scope, "approved": True, "rights_confirmed": True}).json()
        assert confirmed["eligible"]
    with Session(engine) as db:
        # Simulate a previously approved license reaching its expiry.
        db.get(LibraryAsset, initial["id"]).expires_on = today - timedelta(days=1)
        db.commit()
    expired, = client.get(CATALOG, params=scope).json()
    assert not expired["eligible"] and "expired" in " ".join(expired["issues"])
    assert client.get(CATALOG, params={**scope, "approved_only": True}).json() == []


def test_channel_scope_local_access_and_managed_paths(studio, upload, tmp_path, monkeypatch):
    client, engine, channel = studio
    other = {"channel_id": client.post("/channels", json={"name": "Other channel"}).json()["id"]}
    payload = upload()
    source = Path(payload["path"])
    outside = tmp_path / source.name
    outside.write_bytes(source.read_bytes())
    link = source.with_name(f"{uuid4()}.png")
    link.symlink_to(outside)
    for path in (link, outside, source.with_name("unmanaged.png"), source.parent / ".." / "asset" / source.name,
                 Path(upload(kind="image")["path"])):
        assert client.post(CATALOG, json={**payload, "path": str(path)}).status_code == 422
    assert client.post(CATALOG, json={**payload, "channel_id": "unknown"}).status_code == 404
    saved = client.post(CATALOG, json={**payload, **GRANT}).json()
    url = CATALOG + "/" + saved["id"]
    assert client.post(CATALOG, json={**payload, **other}).status_code == 409
    alternate = f"{source.parent}/./{source.name}"
    assert client.post(CATALOG, json={**payload, **other, "path": alternate}).status_code == 422
    assert client.get(CATALOG, params=other).json() == []
    assert client.patch(url, json={**other, "approved": False}).status_code == 404
    assert client.patch(url, json={"approved": False}).status_code == 422
    for kind in ("thumbnail", "proxy"):
        assert client.get(f"{url}/{kind}", params=other).status_code == 404
        assert client.get(f"{url}/{kind}").status_code == 422
    with Session(engine) as db:
        assert library_item(db, other["channel_id"], saved["id"], verify=True) is None
    preview = settings.aivatar_workspace / "library" / saved["id"] / "thumbnail.jpg"
    preview.unlink()
    preview.symlink_to(outside)
    assert client.get(saved["thumbnail_url"]).status_code == 404
    monkeypatch.setattr(settings, "aivatar_auth_mode", "hosted")
    assert client.get(CATALOG, params={"channel_id": channel["id"]}).status_code == 403
    assert client.get(saved["proxy_url"]).status_code == 403
    assert client.patch(url, json={"channel_id": channel["id"], "approved": False}).status_code == 403
    assert client.post(CATALOG, json=payload).status_code == 403
    with Session(engine) as db:
        assert not library_items(db, channel["id"])
        assert library_item(db, channel["id"], saved["id"], verify=True) is None


@pytest.mark.parametrize("change", ["timestamp", "before", "after"])
def test_synced_folder_changes_during_ingest(studio, upload, monkeypatch, change):
    client, _, channel = studio
    payload = upload()
    ingest = library.ingest

    def sync(path, directory):
        if change == "before":
            run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                 "color=blue:s=320x180", "-frames:v", "1", str(path)])
        result = ingest(path, directory)
        if change == "after":
            path.write_bytes(b"x" * path.stat().st_size)
        if change == "timestamp":
            path.touch()
        return result

    monkeypatch.setattr(library, "ingest", sync)
    response = client.post(CATALOG, json={**payload, **GRANT})
    listed = client.get(CATALOG, params={"channel_id": channel["id"]}).json()
    if change == "timestamp":
        assert response.status_code == 200 and response.json()["eligible"]
        assert listed == [response.json()]
    else:
        assert response.status_code == 409 and listed == []
        assert not list((settings.aivatar_workspace / "library").iterdir())


def test_replaced_and_missing_files_are_ineligible(studio, upload):
    client, engine, channel = studio
    payload = upload()
    saved = client.post(CATALOG, json={**payload, **GRANT}).json()
    source = Path(payload["path"])
    source.write_bytes(b"x" * source.stat().st_size)
    with Session(engine) as db:
        for issue in ("changed", "missing"):
            checked = library_item(db, channel["id"], saved["id"], verify=True)
            assert not checked["eligible"] and issue in " ".join(checked["issues"])
            assert not library_items(db, channel["id"])[0]["eligible"]
            assert client.patch(CATALOG + "/" + saved["id"],
                                json={"channel_id": channel["id"], "approved": True}).status_code == 422
            source.unlink(missing_ok=True)


def test_metadata_validation_and_failed_ingest_cleanup(studio, upload):
    client, _, channel = studio
    payload = upload()
    for invalid in ({"topics": ["unregistered"]}, {"title": " "}, {"source_type": "other"},
                    {"collections": [" "]}, {"depicted": ["x" * 101]}, {"expires_on": 0},
                    {"expires_on": "2026-02-30"}, {"revision": 5}, {"approved": True}):
        assert client.post(CATALOG, json={**payload, **invalid}).status_code == 422
    source = Path(payload["path"])
    source.write_bytes(b"invalid")
    assert client.post(CATALOG, json=payload).status_code == 422
    assert not list((settings.aivatar_workspace / "library").iterdir())
    assert client.get(CATALOG, params={"channel_id": channel["id"]}).json() == []


def test_existing_channel_survives_both_migration_paths(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'catalog.db'}"
    engine = sa.create_engine(url)
    monkeypatch.setattr(settings, "aivatar_database_url", url)
    monkeypatch.setattr(bootstrap, "engine", engine)
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "migrations"))
    command.upgrade(config, "head")
    with Session(engine) as db:
        db.add(Channel(id="old", name="Existing"))
        db.commit()
    for upgrade in (bootstrap.migrate, lambda: command.upgrade(config, "head")):
        command.downgrade(config, "0008_profile_revisions")
        assert "library_assets" not in sa.inspect(engine).get_table_names()
        upgrade()
        assert "library_assets" in sa.inspect(engine).get_table_names()
        command.upgrade(config, "head")
        bootstrap.migrate()
        with Session(engine) as db:
            assert db.get(Channel, "old").name == "Existing"
            assert library_items(db, "old") == []
    engine.dispose()
