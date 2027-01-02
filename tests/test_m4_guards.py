"""Studio library approvals from browser review to the last delivery check."""
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from pipeline.core.config import settings
from pipeline.models.entities import BillingOperation, CreditLedger, Job, LibraryAsset, Project, RenderHistory
from pipeline.providers.mock import MockImageProvider
from pipeline.queue import manager
from pipeline.render.ffmpeg import run
from pipeline.studio import production
from test_channel_studio import studio


def _ok(response):
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def library_studio(studio, tmp_path, monkeypatch):
    client, engine, channel = studio
    # Persist the real job, then dispatch it synchronously after changing the source.
    monkeypatch.setattr(manager, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(manager.job_manager, "_submit", lambda job_id: None)
    monkeypatch.setattr(settings, "aivatar_auth_mode", "local")
    monkeypatch.setattr(settings, "aivatar_default_credits", 20)
    monkeypatch.setattr(settings, "aivatar_render_credits_per_minute", Decimal(60))
    monkeypatch.setattr(settings, "fal_api_key", "offline")
    monkeypatch.setattr(production, "generate_visual_assets", lambda *a, **kw: pytest.fail("Unexpected B-roll"))
    monkeypatch.setattr(production, "generate_presenter_for_scene", lambda *a, **kw: pytest.fail("Unexpected host"))

    image = MockImageProvider().generate("harbor", tmp_path, width=1280, height=720).path
    upload = _ok(client.post("/studio/uploads/asset", content=image.read_bytes(),
                             headers={"X-Filename": "harbor.png"}))
    item = _ok(client.post("/studio/library", json={
        "channel_id": channel["id"], "path": upload["path"], "title": "Northern gulls",
        "source": "Field camera", "source_type": "upload", "owner": "Studio", "license": "Original",
        "rights_confirmed": True, "approved": True, "topics": ["wildlife"], "depicted": ["gulls"],
        "action": "glide", "setting": "harbor", "intent": "establish", "collections": ["Coast"],
    }))
    narration = tmp_path / "narration.wav"
    run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=3", str(narration)])
    draft = {"channel_id": channel["id"], "name": "Shorebirds", "script": "Gulls glide over the harbor.",
             "mode": "production", "layout": "voiceover_only", "captions": False, "resolution": "720p",
             "narration_path": str(narration), "broll_provider": "kling_v3_4k", "use_library": True}
    return client, engine, draft, item


def _approve_item(client, item, approved):
    return _ok(client.patch(f"/studio/library/{item['id']}", json={
        "channel_id": item["channel_id"], "expected_revision": item["revision"],
        "approved": approved, "rights_confirmed": True,
    }))


def _approval(review):
    return {"approved": True, "reviewed_plan_id": review["plan_id"], "reviewed_library_id": review.get("library_id"),
            "reviewed_visual_count": review["uncovered_visual_count"], "reviewed_presenter_count": 0,
            "reviewed_broll_estimate_usd": 0}


def _blocked_draft(client, draft):
    # A draft can be saved with problems, but approval cannot start a job.
    saved = _ok(client.post("/studio/productions", json=draft))
    review = saved["review"]
    assert not review["ready"] and review["blockers"]
    url = f"/studio/productions/{saved['project']['id']}"
    assert client.post(url + "/generate", json=_approval(review)).status_code == 409
    assert client.get(url + "/files/video").status_code == 404
    assert not _ok(client.get(url))["jobs"]
    return review


def test_manual_choice_requires_current_shot_plan_and_same_channel(library_studio):
    client, _, draft, item = library_studio
    plan = _ok(client.post("/studio/plan", json=draft))
    manual = {**draft, "library_choices": {"1": item["id"]}}
    assert client.post("/studio/plan", json=manual).status_code == 422
    manual["library_plan_id"] = plan["plan_id"]
    chosen = _ok(client.post("/studio/plan", json=manual))
    assert chosen["ready"] and chosen["library_matches"][0]["manual"]
    stale = {**manual, "script": "Gulls gather near fishing boats."}
    blocked = _blocked_draft(client, stale)
    assert blocked["plan_id"] != plan["plan_id"]
    assert not blocked["library_matches"][0]["manual"]

    other = _ok(client.post("/channels", json={"name": "Other channel"}))
    foreign = {**draft, "channel_id": other["id"], "fallback_collection": "Coast"}
    empty = _ok(client.post("/studio/plan", json=foreign))
    assert not empty["ready"] and item["id"] not in str(empty)
    foreign.update(library_plan_id=empty["plan_id"], library_choices={"1": item["id"]})
    blocked = _blocked_draft(client, foreign)
    assert blocked["library_matches"][0]["asset_id"] is None
    assert item["title"] not in str(blocked)


@pytest.mark.parametrize("mode", ["production", "demo"])
def test_revoked_managed_files_cannot_bypass_review_as_direct_assets(library_studio, mode):
    client, engine, draft, item = library_studio
    _approve_item(client, item, False)
    with Session(engine) as db:
        original = Path(db.get(LibraryAsset, item["id"]).path)
    proxy = settings.aivatar_workspace / "library" / item["id"] / "proxy.jpg"
    for path in (original, proxy):
        assert path.is_file()
        _blocked_draft(client, {**draft, "mode": mode, "use_library": False, "asset_paths": [str(path)]})


@pytest.mark.parametrize("mode", ["production", "demo"])
def test_unmatched_shot_cannot_queue_or_buy_a_generated_replacement(library_studio, mode):
    client, _, draft, _ = library_studio
    review = _blocked_draft(client, {**draft, "mode": mode, "script": "Invoices document each office payment."})
    assert review["library_matches"][0]["asset_id"] is None
    assert review["uncovered_visual_count"] == review["kling_estimate_usd"] == 0


def test_missing_or_superseded_library_approval_cannot_queue(library_studio):
    client, engine, draft, item = library_studio
    saved = _ok(client.post("/studio/productions", json=draft))
    url = f"/studio/productions/{saved['project']['id']}"
    review = saved["review"]
    approval = _approval(review)
    incomplete = {key: value for key, value in approval.items() if key != "reviewed_library_id"}
    assert client.post(url + "/generate", json=incomplete).status_code == 409
    # Restoring permission to the same original must not revive its old approval.
    revoked = _approve_item(client, item, False)
    _approve_item(client, revoked, True)
    fresh = _ok(client.get(url + "/review"))
    assert fresh["ready"] and fresh["plan_id"] == review["plan_id"]
    assert fresh["library_matches"][0]["asset_id"] == item["id"]
    assert fresh["library_id"] != review["library_id"]
    assert client.post(url + "/generate", json=approval).status_code == 409
    with Session(engine) as db:
        assert db.scalar(select(Job)) is None
    # The same project should now render and settle exactly one delivery.
    job_id = _ok(client.post(url + "/generate", json=_approval(fresh)))["job_id"]
    manager.job_manager._run_dispatched(job_id)
    with Session(engine) as db:
        job = db.get(Job, job_id)
        assert job.state == "COMPLETED", job.error
        assert db.scalars(select(BillingOperation)).one().amount > 0
        assert db.scalars(select(RenderHistory)).one().qc_json["library_id"] == fresh["library_id"]
    assert client.get(url + "/files/video").status_code == 200
    exported = _ok(client.get(url + "/files/plan"))
    assert exported["library_id"] == fresh["library_id"]
    assert exported["library_matches"][0]["asset_id"] == item["id"]
    assert str(settings.aivatar_workspace) not in str(exported)


@pytest.mark.parametrize("stage", ["queued", "finalizing"])
@pytest.mark.parametrize("change", ["revoke", "replace"])
def test_source_change_blocks_delivery_and_debit(library_studio, monkeypatch, stage, change):
    client, engine, draft, item = library_studio
    saved = _ok(client.post("/studio/productions", json=draft))
    review = saved["review"]
    assert review["ready"] and review["estimated_render_credits"] > 0
    pid = saved["project"]["id"]
    url = f"/studio/productions/{pid}"
    balance = _ok(client.get("/studio/commercial/credits"))
    job_id = _ok(client.post(url + "/generate", json=_approval(review)))["job_id"]
    with Session(engine) as db:
        payload = db.get(Job, job_id).payload_json
        assert payload["approved_library_id"] == review["library_id"]
        assert payload["approved_library_plan_id"] == review["plan_id"]
        assert payload["approved_library_matches"][0]["asset_id"] == item["id"]
        source = Path(db.get(LibraryAsset, item["id"]).path)

    def invalidate():
        if change == "revoke":
            assert not _approve_item(client, item, False)["approved"]
        else:
            # Another decodable image of the same size must still invalidate approval.
            run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=red:s=1280x720",
                 "-frames:v", "1", str(source)])

    checked = []
    if stage == "queued":
        invalidate()
        monkeypatch.setattr(production, "generate_master_voice", lambda *a, **kw: pytest.fail("Started narration"))
        monkeypatch.setattr(production, "normalize_video", lambda *a, **kw: pytest.fail("Rendered stale source"))
    else:
        delivery_qc = production.delivery_qc

        def change_after_qc(path, *args, **kwargs):
            result = delivery_qc(path, *args, **kwargs)
            invalidate()
            checked.append(path)
            return result

        monkeypatch.setattr(production, "delivery_qc", change_after_qc)
    manager.job_manager._run_dispatched(job_id)
    with Session(engine) as db:
        job = db.get(Job, job_id)
        if stage == "finalizing":
            assert checked, job.error
        assert job.state == "FAILED" and job.payload_json["needs_plan_review"], job.error
        assert "result" not in job.payload_json
        assert db.get(Project, pid).state != "COMPLETED"
        assert db.get(BillingOperation, f"render:{pid}") is None
        assert db.scalar(select(CreditLedger).where(CreditLedger.delta < 0)) is None
        assert db.scalar(select(RenderHistory)) is None
    directory = settings.aivatar_workspace / "projects" / pid
    assert not (directory / "final.mp4").exists()
    assert not (directory / "pending_final.mp4").exists()
    assert client.get(url + "/files/video").status_code == 404
    assert _ok(client.get("/studio/commercial/credits")) == balance


def test_new_recording_cuts_clear_manual_choices_and_require_reapproval(library_studio, monkeypatch):
    client, engine, draft, item = library_studio
    plan = _ok(client.post("/studio/plan", json=draft))
    saved = _ok(client.post("/studio/productions", json={
        **draft, "library_choices": {"1": item["id"]}, "library_plan_id": plan["plan_id"],
    }))
    initial = saved["review"]
    assert initial["library_matches"][0]["manual"] and len(initial["scenes"]) == 1
    pid = saved["project"]["id"]
    url = f"/studio/productions/{pid}"
    first = _ok(client.post(url + "/generate", json=_approval(initial)))["job_id"]
    # Three seconds fit one shot. Eight seconds require new boundaries.
    run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=duration=8", draft["narration_path"]])
    manager.job_manager._run_dispatched(first)
    with Session(engine) as db:
        job = db.get(Job, first)
        assert job.state == "FAILED" and job.payload_json["needs_plan_review"], job.error
        assert not db.get(Project, pid).scenes
        assert db.get(BillingOperation, f"render:{pid}") is None

    fresh = _ok(client.get(url + "/review"))
    assert fresh["ready"] and fresh["recut_id"] and len(fresh["library_matches"]) == 2
    assert fresh["library_id"] != initial["library_id"]
    assert not any(match["manual"] for match in fresh["library_matches"])
    assert any("manual" in w.lower() and "clear" in w.lower() for w in fresh["warnings"])
    approval = _approval(fresh)
    assert client.post(url + "/generate", json=approval).status_code == 409
    approval["reviewed_recut_id"] = fresh["recut_id"]
    stale = {**approval, "reviewed_library_id": initial["library_id"]}
    assert client.post(url + "/generate", json=stale).status_code == 409

    monkeypatch.setattr(production, "generate_master_voice", lambda *a, **kw: pytest.fail("Repeated narration"))
    second = _ok(client.post(url + "/generate", json=approval))["job_id"]
    manager.job_manager._run_dispatched(second)
    with Session(engine) as db:
        job = db.get(Job, second)
        assert job.state == "COMPLETED", job.error
        assert job.payload_json["approved_recut_id"] == fresh["recut_id"]
        assert len(db.get(Project, pid).scenes) == 2
        assert db.scalars(select(BillingOperation)).one().amount > 0


def test_demo_keeps_the_approved_fallback_when_a_better_match_arrives(library_studio, tmp_path, monkeypatch):
    client, engine, draft, item = library_studio
    saved = _ok(client.post("/studio/productions", json={
        **draft, "mode": "demo", "narration_path": None, "fallback_collection": "Coast",
        "script": "Invoices document each office payment.",
    }))
    url = f"/studio/productions/{saved['project']['id']}"
    review = saved["review"]
    match = review["library_matches"][0]
    assert match["fallback"] and match["asset_id"] == item["id"]
    job_id = _ok(client.post(url + "/generate", json=_approval(review)))["job_id"]

    # A new automatic match would change the selection if the worker ranked again.
    invoice = tmp_path / "invoice.png"
    run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=white:s=1280x720", "-frames:v", "1", str(invoice)])
    upload = _ok(client.post("/studio/uploads/asset", content=invoice.read_bytes(),
                             headers={"X-Filename": invoice.name}))
    better = _ok(client.post("/studio/library", json={
        "channel_id": draft["channel_id"], "path": upload["path"], "title": "Invoice",
        "source": "Sample", "owner": "Studio", "license": "Original", "rights_confirmed": True, "approved": True,
    }))
    assert _ok(client.get(url + "/review"))["library_matches"][0]["asset_id"] == better["id"]
    with Session(engine) as db:
        original = Path(db.get(LibraryAsset, item["id"]).path)
    normalize = production.normalize_video
    sources = []

    def record_source(source, *args, **kwargs):
        sources.append(source)
        return normalize(source, *args, **kwargs)

    monkeypatch.setattr(production, "normalize_video", record_source)
    manager.job_manager._run_dispatched(job_id)
    with Session(engine) as db:
        job = db.get(Job, job_id)
        assert job.state == "COMPLETED", job.error
        assert sources == [original]
        assert job.payload_json["result"]["render_credits"] == 0
        assert db.scalar(select(BillingOperation)) is None
    assert _ok(client.get(url + "/files/plan"))["library_id"] == review["library_id"]
