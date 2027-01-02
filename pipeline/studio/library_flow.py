"""Bind a Studio review to specific approved originals, never to preview media."""
from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from pipeline.core.config import settings
from pipeline.director.editorial import PlanChanged
from pipeline.models.entities import LibraryAsset
from pipeline.studio.library import library_item, library_items
from pipeline.studio.library_match import rank_assets
from pipeline.studio.planning import ProductionOptions


def check_direct_paths(db: Session, options: ProductionOptions) -> None:
    """Keep managed uploads and proxies out of the legacy direct-file input."""
    if not options.asset_paths:
        return
    root = settings.aivatar_workspace.resolve()
    paths = [Path(value).resolve() for value in options.asset_paths]
    if any(path.is_relative_to(root / "library") for path in paths):
        raise PlanChanged("Select an approved original from the library instead of a preview.")
    if options.mode == "production" and any(path.is_relative_to(root / "uploads") for path in paths):
        raise PlanChanged("Add managed supporting media to the asset library and approve it before rendering.")
    # Demo accepts standalone samples, but cannot reuse a catalogued original
    # as a raw upload to bypass revocation or cross a channel boundary.
    if db.scalar(select(LibraryAsset.id).where(LibraryAsset.path.in_([str(path) for path in paths])).limit(1)):
        raise PlanChanged("Select the approved visual through this channel's library.")


def pinned_matches(matches: list[dict]) -> list[dict]:
    """Keep provenance in jobs and exports, without local paths or unused suggestions."""
    return [{k: v for k, v in m.items() if k not in {"thumbnail_url", "alternatives"}} for m in matches]


def _identity(channel: str, plan_id: str, matches: list[dict]) -> str:
    payload = json.dumps([channel, plan_id, pinned_matches(matches)], sort_keys=True, ensure_ascii=False)
    return sha256(payload.encode()).hexdigest()


def review_visuals(db: Session, options: ProductionOptions, plan: dict,
                   blockers: list[str], warnings: list[str]) -> dict:
    if not options.use_library:
        try:
            check_direct_paths(db, options)
        except PlanChanged as exc:
            blockers.append(str(exc))
        return {}
    shots = [s for s in plan["scenes"] if s["type"] != "PRESENTER"]
    choices = options.library_choices
    if choices and (options.library_plan_id != plan["plan_id"]
                    or set(choices) - {s["ordinal"] for s in shots}):
        if plan.get("recut_id"):
            warnings.append("The cut list changed. Manual selections were cleared. Review each new match.")
        else:
            blockers.append("The shot plan changed. Clear the replacements and review the new shots.")
        choices = {}
    items = library_items(db, options.channel_id)
    by_id = {item["id"]: item for item in items}
    checked = {}
    used = set()
    matches = []
    for shot in shots:
        ordinal = shot["ordinal"]
        ranked = rank_assets(shot, items, fallback_collection=options.fallback_collection, used_ids=used)
        manual = ordinal in choices
        chosen = choices.get(ordinal) if manual else (ranked[0]["id"] if ranked else None)
        match = dict(ordinal=ordinal, asset_id=None, title="", thumbnail_url=None, source_type="",
                     restrictions="", reasons=[], fallback=False, manual=manual, alternatives=ranked[:6])
        matches.append(match)
        if chosen not in by_id:
            blockers.append(f"Shot {ordinal} needs an approved visual from this channel. "
                            "Select a replacement or choose a fallback collection.")
            continue
        if chosen not in checked:
            checked[chosen] = library_item(db, options.channel_id, chosen, verify=True)
        item = checked[chosen]
        if not item or not item["eligible"] or item["revision"] != by_id[chosen]["revision"]:
            blockers.append(f"Shot {ordinal} has unavailable, changed or unapproved media. Review its rights or replace it.")
            continue
        if chosen not in used:
            warnings.extend(f"{item['title']}: {warning}" for warning in item["warnings"])
        used.add(chosen)
        match.update(asset_id=chosen, reasons=["Selected manually"] if manual else ranked[0]["reasons"],
                     fallback=not manual and ranked[0]["fallback"])
        for key in ("title", "thumbnail_url", "source_type", "restrictions", "checksum", "revision",
                    "rights_epoch", "owner", "license", "expires_on"):
            match[key] = item[key]
        if match["fallback"]:
            warnings.append(f"Shot {ordinal} uses the fallback collection. Confirm that the visual fits the narration.")
        if not item["is_still"] and item["duration"] + .05 < shot["duration"]:
            warnings.append(f"Shot {ordinal} uses a short clip. Review the motion at the end of the shot.")
    return {"library_matches": matches, "library_id": _identity(options.channel_id, plan["plan_id"], matches)}


def approved_visuals(db: Session, options: ProductionOptions, limits: dict,
                     plan: dict | None = None) -> dict[int, dict]:
    """Recheck the queue snapshot, including on retry. Never substitute a new automatic match."""
    check_direct_paths(db, options)
    if not options.use_library:
        return {}
    matches = limits.get("approved_library_matches")
    plan_id = limits.get("approved_library_plan_id")
    if (not plan_id or not isinstance(matches, list)
            or limits.get("approved_library_id") != _identity(options.channel_id, plan_id, matches)):
        raise PlanChanged("Review and approve the library selections before generating.")
    if plan is not None:
        expected = [s["ordinal"] for s in plan["scenes"] if s["type"] != "PRESENTER"]
        if plan_id != plan["plan_id"] or expected != [m["ordinal"] for m in matches]:
            raise PlanChanged("Recorded narration changed the shots. Review their library selections again.")
    originals = {}
    checked = {}
    for match in matches:
        asset_id = match["asset_id"]
        if asset_id not in checked:
            checked[asset_id] = library_item(db, options.channel_id, asset_id, verify=True) if asset_id else None
        item = checked[asset_id]
        if (not item or not item["eligible"]
                or any(item[k] != match[k] for k in ("revision", "rights_epoch", "checksum"))):
            raise PlanChanged(f"Shot {match['ordinal']} needs a new review. Its library file or approval changed.")
        originals[match["ordinal"]] = item
    return originals
