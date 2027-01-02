"""Studio routing, spend guards and cache evidence for the opt-in Kling provider."""
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from pipeline.api.main import providers
from pipeline.assets.service import _source_contract, generate_visual_assets
from pipeline.core.config import settings
from pipeline.models.entities import Channel, CostEntry, Job, Project, RenderHistory, Scene
from pipeline.providers.base import ProviderResult
from pipeline.providers.kling import KlingProvider
from pipeline.render.ffmpeg import run
from pipeline.storage.db import Base
from pipeline.studio.api import Approval, generate, preflight, save_production
from pipeline.studio.planning import ProductionOptions, build_plan
from pipeline.studio.production import run_production


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "aivatar_workspace", tmp_path)
    monkeypatch.setattr(settings, "aivatar_render_credits_per_minute", 0)
    monkeypatch.setattr(settings, "aivatar_asset_cache_enabled", True)
    monkeypatch.setattr(settings, "higgsfield_api_key", None)
    monkeypatch.setattr(settings, "fal_api_key", "fixture")
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        channel = Channel(name="Kling test")
        db.add(channel)
        db.flush()
        audio = tmp_path / "sample.wav"
        run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=3", str(audio)])
        yield db, ProductionOptions(
            channel_id=channel.id, name="Kling test", script="Walking among the old oak trees.",
            words_per_minute=120, presenter_target=0, narration_path=str(audio), captions=False,
            resolution="1440p", broll_provider="kling_v3_4k", budget_usd=2,
        )


def test_preflight_counts_only_uncovered_visuals(studio, monkeypatch):
    db, options = studio
    options.script = "oaks " * 20
    options.scene_seconds = 5
    options.budget_usd = 3
    run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=duration=10", options.narration_path])
    assert any(p["id"] == KlingProvider.name and p["status"] == "configured" for p in providers()["video"])
    review = preflight(options, db)
    assert review["kling_estimate_usd"] == 4.20 and review["seedance_estimate_usd"] == 0
    assert any("budget" in reason for reason in review["blockers"])
    options.asset_paths = [options.narration_path]  # Preflight only checks file existence.
    assert preflight(options, db)["ready"]
    monkeypatch.setattr(settings, "fal_api_key", None)
    review = preflight(options, db)
    assert review["kling_estimate_usd"] == 2.10
    assert len(review["blockers"]) == 1 and "FAL_API_KEY" in review["blockers"][0]
    options.asset_paths *= 2
    review = preflight(options, db)
    assert review["ready"] and review["kling_estimate_usd"] == 0
    options.asset_paths = []
    options.mode = "demo"
    review = preflight(options, db)
    assert review["ready"] and review["kling_estimate_usd"] == 0


def test_planned_word_boundaries_and_cache_contract(studio):
    _, options = studio
    options.scene_seconds = 15
    options.script = "tree " * 59
    shots = build_plan(options, 30)["scenes"]
    assert max(s["end"] - s["start"] for s in shots) <= 15
    scene = Scene(start=1.1, end=16.1, visual_prompt="Oak trees")
    contract = _source_contract(scene, "kling_v3_4k", "16:9", "1440p")
    assert contract.parameters["request"]["duration"] == "15"
    assert contract.provider == KlingProvider.name
    assert len({contract.key, _source_contract(scene, "seedance_2_6", "16:9", "1440p").key,
                _source_contract(scene, "kling_v3_4k", "16:9", "1080p").key,
                _source_contract(scene, "kling_v3_4k", "9:16", "1440p").key,
                _source_contract(scene, "kling_v3_4k", "16:9", "1440p", mock=True).key}) == 5


def test_narration_budget_checked_before_generation(studio, monkeypatch):
    db, options = studio
    options.script = "tree " * 6
    options.budget_usd = 1.30
    saved = save_production(options, db)
    assert saved["review"]["ready"]
    run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=duration=5", options.narration_path])
    monkeypatch.setattr(KlingProvider, "generate", lambda *a, **k: pytest.fail("paid call"))
    with pytest.raises(ValueError, match="budget"):
        run_production(db, db.get(Project, saved["project"]["id"]))


@pytest.mark.parametrize("uploads", [True, False])
def test_replanned_shots_cannot_exceed_approved_count(studio, monkeypatch, uploads):
    db, options = studio
    options.asset_paths = [options.narration_path] if uploads else []
    options.scene_seconds = 5
    options.budget_usd = 10
    saved = save_production(options, db)
    approved = saved["review"]["uncovered_visual_count"]
    assert approved == (0 if uploads else 1)
    run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=duration=10", options.narration_path])
    review = preflight(options, db)
    assert review["duration"] == 10 and review["uncovered_visual_count"] == approved + 1
    assert review["kling_estimate_usd"] == 2.10 * (approved + 1)
    monkeypatch.setattr(KlingProvider, "generate", lambda *a, **k: pytest.fail("paid call"))
    job = Job(kind="studio_render", payload_json={"approved_visual_count": approved})
    with pytest.raises(ValueError, match="additional paid B-roll"):
        run_production(db, db.get(Project, saved["project"]["id"]), job=job)


def test_legacy_batch_cannot_generate_unapproved_or_upload_covered_shots(studio, monkeypatch):
    db, options = studio
    options.asset_paths = [options.narration_path]
    project = db.get(Project, save_production(options, db)["project"]["id"])
    project.scenes.append(Scene(ordinal=1, start=0, end=3, type="FULL_VISUAL", asset_strategy="kling_v3_4k"))
    db.commit()
    monkeypatch.setattr(KlingProvider, "generate", lambda *a, **k: pytest.fail("paid call"))
    assert generate_visual_assets(db, project, mock=False, force=True) == []
    project.scenes.append(Scene(ordinal=2, start=3, end=6, type="FULL_VISUAL", asset_strategy="kling_v3_4k"))
    db.commit()
    with pytest.raises(ValueError, match="approve paid B-roll"):
        generate_visual_assets(db, project, mock=False)


def test_legacy_asset_batch_cannot_bill_a_demo(studio, monkeypatch):
    db, options = studio
    options.mode = "demo"
    project = db.get(Project, save_production(options, db)["project"]["id"])
    project.scenes.append(Scene(ordinal=1, start=0, end=3, type="FULL_VISUAL", asset_strategy="kling_v3_4k"))
    db.commit()
    monkeypatch.setattr(KlingProvider, "generate", lambda *a, **k: pytest.fail("paid call"))
    with pytest.raises(ValueError, match="Demo projects"):
        generate_visual_assets(db, project, mock=False)


def test_studio_preserves_kling_receipt_and_cache(studio, monkeypatch):
    db, options = studio
    calls = []

    def generate(self, prompt, duration, output_dir, **kwargs):
        calls.append(output_dir.name)
        assert kwargs["resolution"] == "1440p" and kwargs["aspect_ratio"] == "16:9"
        output_dir.mkdir(parents=True)
        source = output_dir / "source.mp4"
        run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "smptebars=size=3840x2160:rate=30:duration=3",
             "-c:v", "libx264", "-preset", "ultrafast", str(source)])
        return ProviderResult(source, duration, self.name, estimated_cost_usd=1.26,
                              metadata={"request_id": "offline-kling"})

    monkeypatch.setattr(KlingProvider, "generate", generate)
    project = db.get(Project, save_production(options, db)["project"]["id"])
    run_production(db, project)
    assert project.scenes[0].asset_strategy == "kling_v3_4k"
    quality = db.scalar(select(RenderHistory)).qc_json["source_quality"]["sources"][0]
    assert quality["state"] == "native" and quality["model"] == KlingProvider.model
    assert quality["request_id"] == "offline-kling" and quality["request"]["duration"] == "3"
    cached, = generate_visual_assets(db, project, mock=False)
    assert cached["cache_hit"] and calls == [cached["cache_key"]]
    assert cached["source_quality"]["request_id"] == "offline-kling"
    costs = {c.provider: c.estimated_cost_usd for c in db.scalars(select(CostEntry))}
    assert costs[KlingProvider.name] == 1.26 and costs["asset_cache"] == 0


@pytest.mark.parametrize("save_after_change", [False, True])
def test_queue_rejects_more_paid_shots_than_reviewed(studio, monkeypatch, save_after_change):
    from pipeline.queue.manager import job_manager

    db, options = studio
    options.asset_paths = [options.narration_path]
    options.scene_seconds = 5
    options.budget_usd = 10
    reviewed = preflight(options, db)
    assert reviewed["uncovered_visual_count"] == 0
    if not save_after_change:
        saved = save_production(options, db)
    run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=duration=10", options.narration_path])
    if save_after_change:
        saved = save_production(options, db)
    queued = []
    monkeypatch.setattr(job_manager, "enqueue_studio_render",
                        lambda project_id, approved_visual_count: queued.append(approved_visual_count))
    project_id = saved["project"]["id"]
    # Test a legacy client using a saved draft and a client saving at approval time.
    approval = Approval(approved=True, reviewed_visual_count=0 if save_after_change else None)
    with pytest.raises(HTTPException, match="additional paid B-roll") as error:
        generate(project_id, approval, db)
    assert error.value.status_code == 409 and queued == []
    generate(project_id, Approval(approved=True, reviewed_visual_count=1), db)
    assert queued == [1]
