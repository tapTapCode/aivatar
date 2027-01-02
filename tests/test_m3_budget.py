"""Offline Studio approval checks for narration changes and manually edited shots."""

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from pipeline.models.entities import Avatar, Channel, Job, Project
from pipeline.queue import manager
from pipeline.render.ffmpeg import run
from pipeline.storage.db import Base
from pipeline.studio import api, production
from pipeline.studio.planning import ProductionOptions
from pipeline.studio.shot_budget import presenter_count, presenter_estimate, require_shot_budget


def options(**overrides):
    return ProductionOptions(**{
        "channel_id": "studio", "avatar_id": "host", "name": "Field notes",
        "script": "river " * 20, "words_per_minute": 120, "scene_seconds": 5,
        **overrides,
    })


def shots(*kinds):
    return [{"type": kind, "start": i * 3, "end": (i + 1) * 3} for i, kind in enumerate(kinds)]


def test_host_and_evidence_are_counted_independently():
    plan = shots("PRESENTER", "FULL_VISUAL", "SPLIT", "PIP")
    opt = options(asset_paths=["first.png", "second.png"])
    assert presenter_count(plan) == 3
    assert presenter_estimate(opt, plan) == 12
    require_shot_budget(opt, plan, approved_visual_count=1, approved_presenter_count=3)
    with pytest.raises(ValueError, match="additional paid presenter"):
        require_shot_budget(opt, plan, approved_visual_count=2, approved_presenter_count=2)
    # The adapter rounds each presenter request up to a full billing minute.
    plan[-1]["end"] = plan[-1]["start"] + 60.01
    assert presenter_estimate(opt, plan) == 16


@pytest.mark.parametrize("provider", ["default", "seedance_2_6", "kling_v3_4k"])
def test_upload_coverage_preserves_explicit_zero_limit(provider):
    opt = options(broll_provider=provider, asset_paths=["first.png"])
    plan = shots("PRESENTER", "SPLIT")
    require_shot_budget(opt, plan, approved_visual_count=0, approved_presenter_count=2)
    with pytest.raises(ValueError, match="additional paid B-roll"):
        require_shot_budget(opt, shots("PRESENTER", "SPLIT", "FULL_VISUAL"),
                            approved_visual_count=0, approved_presenter_count=3)


def test_budget_is_rechecked_for_same_count_and_fully_uploaded_visuals():
    opt = options(broll_provider="kling_v3_4k", budget_usd=5.26)
    plan = shots("PIP")
    require_shot_budget(opt, plan, approved_visual_count=1, approved_presenter_count=1)
    plan[0]["end"] = 3.001  # The same one Kling request now needs a fourth second.
    with pytest.raises(ValueError, match="budget"):
        require_shot_budget(opt, plan, approved_visual_count=1, approved_presenter_count=1)
    opt.asset_paths = ["uploaded.png"]
    opt.budget_usd = 3.99
    with pytest.raises(ValueError, match="budget"):
        require_shot_budget(opt, plan, approved_visual_count=0, approved_presenter_count=1)


@pytest.mark.parametrize(("provider", "review_count", "review_estimate", "actual_count"), [
    ("kling_v3_4k", 1, 1.26, 1),
    ("seedance_2_6", 1, 2.6072, 1),
    ("kling_v3_4k", 3, 3.78, 2),
])
def test_longer_broll_cannot_exceed_reviewed_estimate_with_same_or_fewer_calls(
    provider, review_count, review_estimate, actual_count,
):
    opt = options(broll_provider=provider, budget_usd=50)
    limits = {"approved_visual_count": review_count, "approved_presenter_count": 0}
    initial = shots(*(["FULL_VISUAL"] * review_count))
    require_shot_budget(opt, initial, approved_broll_estimate_usd=review_estimate, **limits)
    actual = [{"type": "FULL_VISUAL", "start": i * 5.8, "end": (i + 1) * 5.8} for i in range(actual_count)]
    with pytest.raises(ValueError, match="B-roll estimate exceeds"):
        require_shot_budget(opt, actual, approved_broll_estimate_usd=review_estimate, **limits)
    # No dollar limit was recorded on older jobs. Their other guards still apply.
    require_shot_budget(opt, actual, **limits)


def test_estimate_zero_is_binding_and_does_not_mask_count_or_budget_failures():
    opt = options(broll_provider="kling_v3_4k")
    plan = shots("FULL_VISUAL")
    limits = {"approved_presenter_count": 0, "approved_broll_estimate_usd": 0.0}
    with pytest.raises(ValueError, match="B-roll estimate exceeds"):
        require_shot_budget(opt, plan, approved_visual_count=1, **limits)
    with pytest.raises(ValueError, match="additional paid B-roll"):
        require_shot_budget(opt, plan, approved_visual_count=0, **limits)
    opt.budget_usd = 1
    with pytest.raises(ValueError, match="budget"):
        require_shot_budget(opt, plan, approved_visual_count=0, **limits)


@pytest.mark.parametrize("invalid", [True, -0.01, float("nan"), float("inf")])
def test_invalid_estimate_cannot_authorize_broll(invalid):
    with pytest.raises(ValueError, match="Invalid B-roll estimate"):
        require_shot_budget(options(broll_provider="kling_v3_4k"), shots("FULL_VISUAL"),
                            approved_visual_count=1, approved_presenter_count=0,
                            approved_broll_estimate_usd=invalid)


@pytest.mark.parametrize(("layout", "kind", "message"), [
    ("full_host", "PRESENTER", "additional paid presenter"),
    ("voiceover_only", "FULL_VISUAL", "additional paid B-roll"),
])
def test_legacy_limits_use_saved_timing_or_script_when_absent(layout, kind, message):
    opt = options(layout=layout)
    plan = shots(kind, kind)
    require_shot_budget(opt, plan, expected_duration=0)
    with pytest.raises(ValueError, match=message):
        require_shot_budget(opt, plan, expected_duration=3)
    # A missing legacy limit must not replace an explicit zero in the other field.
    with pytest.raises(ValueError, match=message):
        require_shot_budget(opt, plan, approved_visual_count=0 if kind == "FULL_VISUAL" else None,
                            approved_presenter_count=0 if kind == "PRESENTER" else None)


def test_old_project_keeps_original_twelve_second_takes():
    saved = ProductionOptions.from_saved({
        "channel_id": "studio", "avatar_id": "host", "name": "Old episode",
        "script": "river " * 20, "layout": "pip", "presenter_target": 1,
    })
    # Old jobs may have recorded a visual allowance without a presenter limit.
    require_shot_budget(saved, shots("PIP"), approved_visual_count=2, expected_duration=10)
    with pytest.raises(ValueError, match="additional paid presenter"):
        require_shot_budget(saved, shots("PIP", "PIP"), approved_visual_count=2, expected_duration=10)


def test_demo_skips_paid_guards():
    opt = options(mode="demo", budget_usd=0.01, broll_provider="kling_v3_4k")
    plan = shots("PIP", "PRESENTER")
    assert presenter_estimate(opt, plan) == 0
    require_shot_budget(opt, plan, approved_visual_count=0, approved_presenter_count=0)


@pytest.mark.parametrize("invalid", [True, -1, float("nan")])
def test_invalid_approval_cannot_authorize_a_shot(invalid):
    with pytest.raises(ValueError, match="Invalid shot approval"):
        require_shot_budget(options(), shots("PRESENTER"), approved_visual_count=0,
                            approved_presenter_count=invalid)


@pytest.fixture
def studio(monkeypatch, tmp_path):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(manager, "SessionLocal", sessions)
    monkeypatch.setattr(manager.settings, "aivatar_job_max_attempts", 3)
    monkeypatch.setattr(manager, "job_manager", manager.JobManager())
    monkeypatch.setattr(manager.job_manager, "_submit", lambda job_id: None)
    monkeypatch.setattr(manager.settings, "aivatar_workspace", tmp_path)
    monkeypatch.setattr(manager.settings, "aivatar_render_credits_per_minute", 0)
    monkeypatch.setattr(production, "generate_presenter_for_scene", lambda *a, **k: pytest.fail("presenter call"))
    monkeypatch.setattr(production, "generate_visual_assets", lambda *a, **k: pytest.fail("visual call"))
    with sessions() as db:
        yield db
    engine.dispose()


@pytest.mark.parametrize(("visuals", "presenters", "stored", "estimate"), [
    (0, None, 0, 0.0), (0, 2, 2, None), (1, 0, 0, 1.26), (None, None, None, None),
])
def test_queued_limits_survive_retry(studio, visuals, presenters, stored, estimate):
    db = studio
    db.add(Project(id="movie", channel=Channel(name="Studio"), name="River", script="River."))
    db.commit()
    job_id = manager.job_manager.enqueue_studio_render(
        "movie", approved_visual_count=visuals, approved_presenter_count=presenters,
        approved_broll_estimate_usd=estimate,
    )
    job = db.get(Job, job_id)
    assert manager.job_manager._start_job(db, job)
    manager.job_manager._fail_job(db, job, RuntimeError("offline interruption"))
    assert manager.job_manager.retry(job_id)
    db.refresh(job)
    assert manager.job_manager._start_job(db, job)
    assert job.payload_json["approved_visual_count"] == visuals
    assert job.payload_json["approved_presenter_count"] == stored
    if estimate is None:
        assert "approved_broll_estimate_usd" not in job.payload_json
    else:
        assert job.payload_json["approved_broll_estimate_usd"] == estimate


@pytest.fixture
def recording(tmp_path):
    audio = tmp_path / "narration.wav"

    def change_recording(seconds):
        run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"sine=duration={seconds}", str(audio)])
        return str(audio)

    return change_recording


def test_presenter_only_narration_drift_at_review_queue_and_render(studio, recording, monkeypatch):
    db = studio
    monkeypatch.setattr(manager.settings, "heygen_api_key", "offline-fixture")
    host = Avatar(name="Host", channel=Channel(name="Studio"), presenter_provider="authorized_heygen",
                  provider_avatar_id="offline-host", voice_consent_status="confirmed",
                  likeness_consent_status="confirmed")
    db.add(host)
    db.commit()
    opt = options(channel_id=host.channel_id, avatar_id=host.id, layout="full_host", narration_path=recording(3))
    saved = api.save_production(opt, db)
    pid = saved["project"]["id"]
    assert saved["review"]["ready"] and saved["review"]["presenter_count"] == 1
    recording(10)
    # An older client approved the saved draft. A new client can have a stale
    # displayed count even if it saves a new draft at the moment of approval.
    with pytest.raises(HTTPException, match="additional paid presenter") as exc:
        api.generate(pid, api.Approval(approved=True), db)
    assert exc.value.status_code == 409
    later = api.save_production(opt, db)
    stale = api.Approval(approved=True, reviewed_visual_count=0, reviewed_presenter_count=1)
    with pytest.raises(HTTPException, match="additional paid presenter"):
        api.generate(later["project"]["id"], stale, db)

    # The queue must pin the server's actual count, even if the client sends more.
    reviewed = api.Approval(approved=True, reviewed_visual_count=0, reviewed_presenter_count=3)
    queued = api.generate(pid, reviewed, db)
    job = db.get(Job, queued["job_id"])
    assert job.payload_json["approved_presenter_count"] == 2
    recording(15)
    with pytest.raises(ValueError, match="additional paid presenter"):
        production.run_production(db, db.get(Project, pid), job=job)


def test_kling_cost_drift_stops_at_render_after_queue(studio, recording, monkeypatch):
    db = studio
    monkeypatch.setattr(manager.settings, "fal_api_key", "offline-fixture")
    channel = Channel(name="Studio")
    db.add(channel)
    db.commit()
    opt = options(channel_id=channel.id, avatar_id=None, layout="voiceover_only",
                  broll_provider="kling_v3_4k", narration_path=recording(3))
    saved = api.save_production(opt, db)
    pid, review = saved["project"]["id"], saved["review"]
    assert review["ready"] and review["kling_estimate_usd"] == 1.26
    approval = api.Approval(approved=True, reviewed_plan_id=review["plan_id"], reviewed_visual_count=1,
                            reviewed_presenter_count=0, reviewed_broll_estimate_usd=review["kling_estimate_usd"])
    job = db.get(Job, api.generate(pid, approval, db)["job_id"])
    assert job.payload_json["approved_broll_estimate_usd"] == 1.26
    recording(5.8)
    with pytest.raises(ValueError, match="B-roll estimate exceeds"):
        production.run_production(db, db.get(Project, pid), job=job)
