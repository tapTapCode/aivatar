"""End-to-end review contracts for editorial planning, edits and approval."""
import json

import pytest
from sqlalchemy.orm import Session

from pipeline.assets.service import _source_contract
from pipeline.core.config import settings
from pipeline.director.editorial import PlanChanged
from pipeline.models.entities import Project, Scene
from pipeline.queue.manager import job_manager
from pipeline.render.ffmpeg import run
from pipeline.studio.planning import ProductionOptions, build_plan
from test_channel_studio import studio


SCRIPT = ("Why do gulls follow boats into the bay? "
          "For example, a gull can follow a fishing boat looking for food. "
          "In short, watch where the birds gather when boats return.")


def draft(channel, **fields):
    return {"channel_id": channel["id"], "name": "Coastal birds", "script": SCRIPT,
            "mode": "demo", "words_per_minute": 120, "presenter_target": 0.5, **fields}


def test_review_edits_draft_export_and_stale_guards(studio):
    client, engine, channel = studio
    payload = draft(channel)
    review = client.post("/studio/plan", json=payload).json()
    assert review["schema"] == "aivatar.shot-plan.v1"
    assert [s["role"] for s in review["scenes"]] == ["establish", "demonstrate", "return"]
    assert " ".join(s["narration"] for s in review["scenes"]) == SCRIPT
    for b in review["beats"]:
        assert b["roles"] and b["shot_ordinals"]
        assert b["shot_ordinals"] == [s["ordinal"] for s in review["scenes"] if b["id"] in s["beat_ids"]]
    edits = {"ordinal": 2, "subject": "A gull following the boat", "setting": "Western edge of the bay",
             "camera": "Waterline tracking shot", "framing": "Keep sky clear", "motion": "pan_left",
             "must_show": "Wings and wake", "must_avoid": "Staged feeding", "source_preference": "upload",
             "factual_accuracy": "Check the species against field notes."}
    changed = {**payload, "edit_plan_id": review["plan_id"], "shot_edits": [edits]}
    saved = client.post("/studio/productions", json=changed).json()
    shot = saved["review"]["scenes"][1]
    assert all(shot[key] == value for key, value in edits.items())
    assert shot["edited_fields"] == sorted(set(edits) - {"ordinal"})
    assert all(x in shot["visual_prompt"] for x in ("Wings and wake", "16:9", "Staged feeding", "Waterline"))
    assert saved["review"]["uncovered_visual_count"] == review["uncovered_visual_count"]
    pid = saved["project"]["id"]
    with Session(engine) as db:
        options = ProductionOptions.from_saved(db.get(Project, pid).production_json)
        assert build_plan(options)["scenes"][1] == shot
    exported = client.get(f"/studio/productions/{pid}/files/plan").json()
    assert exported["scenes"] == saved["review"]["scenes"]
    assert "profile_snapshot" not in json.dumps(exported)
    for key, value in (("script", SCRIPT.replace("boats", "rafts")), ("scene_seconds", 3),
                       ("aspect_ratio", "4:5"), ("layout", "pip")):
        assert client.post("/studio/plan", json={**changed, key: value}).status_code == 409
    res = client.post(f"/studio/productions/{pid}/generate", json={"approved": True, "reviewed_plan_id": "0"*64})
    assert res.status_code == 409 and "plan changed" in res.text


@pytest.mark.parametrize("update", [
    {"shot_edits": [{"ordinal": 1, "motion": "zoom"}]},
    {"edit_plan_id": "0"*64, "shot_edits": [{"ordinal": 1, "subject": " "}]},
    {"edit_plan_id": "0"*64, "shot_edits": [{"ordinal": 1, "asset_strategy": "kling_v3_4k"}]},
    {"edit_plan_id": "0"*64, "shot_edits": [{"ordinal": 1, "narration": "replaced"}]},
    {"edit_plan_id": "0"*64, "shot_edits": [{"ordinal": 2, "camera": "a"}]*2},
    {"review_duration": 600}, {"director_version": 1},
])
def test_reject_unsafe_edits(studio, update):
    client, _, channel = studio
    assert client.post("/studio/productions", json=draft(channel, **update)).status_code == 422


@pytest.mark.parametrize("text,reviewed,actual", [
    ("One two three", 6.1, 6.1), ("One two three", 12, 12), (SCRIPT, 15, 15.7),
])
def test_recorded_audio_keeps_edits_attached_to_the_same_words(text, reviewed, actual):
    opt = ProductionOptions(**draft({"id": "channel"}, script=text))
    review = build_plan(opt, reviewed)
    opt = ProductionOptions(**{**opt.model_dump(), "review_duration": reviewed,
                               "edit_plan_id": review["plan_id"],
                               "shot_edits": [{"ordinal": 2, "camera": "Wide track"}]})
    rendered = build_plan(opt, actual, rendering=True)
    assert rendered["plan_id"] == review["plan_id"]
    shot = rendered["scenes"][1]
    assert shot["narration"] == review["scenes"][1]["narration"] and shot["camera"] == "Wide track"
    assert rendered["scenes"][-1]["end"] == actual
    with pytest.raises(PlanChanged):
        build_plan(opt, 45, rendering=True)


def test_same_shot_higher_quote_needs_fresh_approval(studio, tmp_path, monkeypatch):
    client, _, channel = studio
    monkeypatch.setattr(settings, "fal_api_key", "offline")
    monkeypatch.setattr(job_manager, "enqueue_studio_render", lambda *a, **kw: pytest.fail("must not queue"))
    wav = tmp_path / "timing.wav"
    def make_audio(seconds):
        run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=duration={seconds}", str(wav)])
    make_audio(3)
    body = draft(channel, mode="production", script="Check the chart.", layout="voiceover_only",
                 broll_provider="kling_v3_4k", narration_path=str(wav))
    saved = client.post("/studio/productions", json=body).json()
    initial = saved["review"]
    make_audio(5.8)
    revised = client.post("/studio/plan", json=body).json()
    assert initial["plan_id"] == revised["plan_id"]
    assert revised["kling_estimate_usd"] > initial["kling_estimate_usd"] > 0
    response = client.post(f"/studio/productions/{saved['project']['id']}/generate", json={
        "approved": True, "reviewed_plan_id": initial["plan_id"], "reviewed_visual_count": 1,
        "reviewed_presenter_count": 0, "reviewed_broll_estimate_usd": initial["kling_estimate_usd"],
    })
    assert response.status_code == 409 and "estimate" in response.text


def test_legacy_and_editorial_prompt_caches_are_separate(monkeypatch):
    monkeypatch.setattr(settings, "aivatar_image_provider", "fal_flux")
    shot = Scene(visual_prompt="The same phrase", start=0, end=4, layout_json={})
    old = _source_contract(shot, "flux_motion", "16:9", "1080p")
    shot.layout_json = {"editorial": {"role": "demonstrate"}}
    current = _source_contract(shot, "flux_motion", "16:9", "1080p")
    assert old.key != current.key


def test_legacy_replanning_rejected_for_reviewed_studio_shots(studio):
    client, _, channel = studio
    payload = draft(channel)
    saved = client.post("/studio/productions", json=payload).json()
    pid = saved["project"]["id"]
    for endpoint in ("plan", "visual-plan", "render-mock", "render-presenter", "assets"):
        response = client.post(f"/projects/{pid}/{endpoint}", json={})
        assert response.status_code == 409 and "Channel Studio" in response.text
    assert client.get(f"/studio/productions/{pid}/review").json()["plan_id"] == saved["review"]["plan_id"]


@pytest.mark.parametrize("bad", [
    {"approved": "true"}, {"reviewed_presenter_count": True},
    {"reviewed_visual_count": False}, {"reviewed_broll_estimate_usd": True},
])
def test_approval_disallows_coercion(studio, bad):
    client, _, _ = studio
    result = client.post("/studio/productions/test/generate", json={"approved": True, **bad})
    assert result.status_code == 422


def test_manual_shot_boundary_can_remain_inside_a_long_pause():
    opt = ProductionOptions(**draft({"id": "channel"}, script="Go. Stop."))
    review = build_plan(opt, 12)
    opt = ProductionOptions(**{**opt.model_dump(), "review_duration": 12,
                               "edit_plan_id": review["plan_id"],
                               "shot_edits": [{"ordinal": 1, "subject": "Starting flag"}]})
    plan = build_plan(opt, 12, word_times=[
        {"word": "Go", "start": 0, "end": 1}, {"word": "Stop", "start": 8, "end": 12},
    ], rendering=True)
    assert plan["scenes"][0]["subject"] == "Starting flag"
    assert plan["scenes"][0]["end"] == 6


def test_rereview_uses_saved_master_and_can_reapprove_higher_quote(studio, tmp_path, monkeypatch):
    from pipeline.models.entities import Asset
    from pipeline.studio import production

    client, engine, channel = studio
    monkeypatch.setattr(settings, "fal_api_key", "fixture")
    monkeypatch.setattr(settings, "ai33_api_key", "fixture")
    monkeypatch.setattr(settings, "ai33_api_base_url", "https://test.invalid")
    host = client.post("/avatars", json={"channel_id": channel["id"], "name": "Reader",
                       "voice_id": "test-voice", "voice_consent_status": "confirmed"}).json()
    saved = client.post("/studio/productions", json=draft(
        channel, mode="production", avatar_id=host["id"], script="Look at the chart.",
        layout="voiceover_only", broll_provider="kling_v3_4k",
    )).json()
    pid = saved["project"]["id"]
    master = tmp_path / "speech.wav"
    run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=5.8", str(master)])
    with Session(engine) as db:
        db.add(Asset(project_id=pid, kind="master_audio", path=str(master), duration=5.8, provider="ai33"))
        db.commit()
    monkeypatch.setattr(production, "generate_master_voice", lambda *a, **kw: pytest.fail("duplicate speech"))
    monkeypatch.setattr(production, "generate_visual_assets", lambda *a, **kw: pytest.fail("unapproved media"))
    with Session(engine) as db, pytest.raises(ValueError, match="B-roll estimate"):
        from pipeline.models.entities import Job
        production.run_production(db, db.get(Project, pid), job=Job(payload_json={
            "approved_broll_estimate_usd": saved["review"]["kling_estimate_usd"],
            "approved_visual_count": 1, "approved_presenter_count": 0,
        }))
    latest = client.get(f"/studio/productions/{pid}/review").json()
    assert latest["duration"] == 5.8 and latest["kling_estimate_usd"] == 2.52
    assert latest["ready"]
    queued = []
    monkeypatch.setattr(job_manager, "enqueue_studio_render", lambda project_id, **limits:
                        queued.append((project_id, limits)) or "queued")
    result = client.post(f"/studio/productions/{pid}/generate", json={
        "approved": True, "reviewed_plan_id": latest["plan_id"], "reviewed_visual_count": 1,
        "reviewed_presenter_count": 0, "reviewed_broll_estimate_usd": latest["kling_estimate_usd"],
    })
    assert result.status_code == 200
    assert queued == [(pid, {"approved_visual_count": 1, "approved_broll_estimate_usd": 2.52})]


def test_legacy_direction_preview_accepts_long_takes(studio):
    client, _, _ = studio
    result = client.post("/studio/commercial/scene-direction", json={"script": SCRIPT, "scene_seconds": 12})
    assert result.status_code == 200
    assert all(s["direction"] for s in result.json()["scenes"])


def test_current_director_rejects_unrelated_stored_shots():
    from pipeline.studio.production import check_saved_shots
    plan = build_plan(ProductionOptions(**draft({"id": "example"})))
    with pytest.raises(ValueError, match="stored shots differ"):
        check_saved_shots([Scene(ordinal=1, start=0, end=1, type="FULL_VISUAL")], plan)


def test_simultaneous_studio_launch_reuses_first_workspace(studio):
    from unittest.mock import patch
    from sqlalchemy import select
    from pipeline.models.entities import WorkspaceAccount, WorkspaceMember
    from pipeline.studio.commercial import ensure_workspace

    _, engine, _ = studio
    with Session(engine) as db:
        winner = ensure_workspace(db).id
    with Session(engine) as db:
        # Simulate the second tab reading an empty result before the first tab committed.
        with patch.object(db, "scalars") as lookup:
            lookup.return_value.first.return_value = None
            assert ensure_workspace(db).id == winner
        assert len(db.scalars(select(WorkspaceAccount)).all()) == 1
        assert len(db.scalars(select(WorkspaceMember)).all()) == 1


def test_edited_recording_can_be_reapproved_and_rendered_without_buying_speech_twice(studio, tmp_path, monkeypatch):
    from sqlalchemy.orm import sessionmaker
    from pipeline.models.entities import Asset, Job
    from pipeline.providers.mock import MockImageProvider
    from pipeline.queue import manager
    from pipeline.studio import production

    client, engine, channel = studio
    monkeypatch.setattr(manager, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(job_manager, "_submit", lambda job_id: None)
    monkeypatch.setattr(settings, "aivatar_render_credits_per_minute", 0)
    monkeypatch.setattr(settings, "ai33_api_key", "offline")
    monkeypatch.setattr(settings, "ai33_api_base_url", "https://test.invalid")
    monkeypatch.setattr(production, "generate_visual_assets", lambda *a, **kw: pytest.fail("unexpected B-roll"))
    host = client.post("/avatars", json={"channel_id": channel["id"], "name": "Reader",
                       "voice_id": "test-voice", "voice_consent_status": "confirmed"}).json()
    still = MockImageProvider().generate("chart", tmp_path, width=1280, height=720).path
    body = draft(channel, mode="production", avatar_id=host["id"], layout="voiceover_only",
                 script="Open the chart and compare orders from last month with this month.",
                 asset_paths=[str(still), str(still)], captions=False, resolution="720p", transition_style="cut")
    original = client.post("/studio/plan", json=body).json()
    assert original["duration"] == 6 and len(original["scenes"]) == 1
    body.update(edit_plan_id=original["plan_id"], shot_edits=[{"ordinal": 1, "camera": "Overhead camera"}])
    saved = client.post("/studio/productions", json=body).json()
    pid = saved["project"]["id"]
    url = f"/studio/productions/{pid}"
    master = tmp_path / "master_voice.wav"
    calls = []

    def record(db, project, provider, **kwargs):
        calls.append(provider)
        assert len(calls) == 1
        run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=6.1", str(master)])
        db.add(Asset(project_id=pid, kind="master_audio", provider=provider, path=str(master), duration=6.1))
        project.expected_duration = 6.1
        db.commit()

    monkeypatch.setattr(production, "generate_master_voice", record)
    approval = {"approved": True, "reviewed_plan_id": original["plan_id"], "reviewed_visual_count": 0,
                "reviewed_presenter_count": 0, "reviewed_broll_estimate_usd": 0}
    first = client.post(url + "/generate", json=approval).json()["job_id"]
    job_manager._run_dispatched(first)
    with Session(engine) as db:
        job = db.get(Job, first)
        assert job.state == "FAILED" and job.payload_json["needs_plan_review"], job.error
        assert not db.get(Project, pid).scenes

    reviewed = client.get(url + "/review")
    assert reviewed.status_code == 200
    revised = reviewed.json()
    assert revised["ready"] and len(revised["scenes"]) == 2
    assert revised["omitted_edit_ordinals"] == [1] and any("original shot" in w for w in revised["warnings"])
    assert all(s["camera"] != "Overhead camera" for s in revised["scenes"])
    assert client.post(url + "/generate", json=approval).status_code == 409
    approval["reviewed_plan_id"] = revised["plan_id"]
    assert client.post(url + "/generate", json=approval).status_code == 409
    approval["reviewed_recut_id"] = revised["recut_id"]
    incomplete = {k: v for k, v in approval.items() if k != "reviewed_broll_estimate_usd"}
    assert client.post(url + "/generate", json=incomplete).status_code == 409
    second = client.post(url + "/generate", json=approval).json()["job_id"]
    # A timing change between approval and dispatch must stop even with the same shot count.
    with Session(engine) as db:
        production.latest_asset(db, pid, "master_audio").duration = 6.2
        db.commit()
    job_manager._run_dispatched(second)
    with Session(engine) as db:
        job = db.get(Job, second)
        assert job.state == "FAILED" and job.payload_json["needs_plan_review"], job.error
        assert not db.get(Project, pid).scenes
        production.latest_asset(db, pid, "master_audio").duration = 6.1
        db.commit()
    third = client.post(url + "/generate", json=approval).json()["job_id"]
    job_manager._run_dispatched(third)
    with Session(engine) as db:
        job = db.get(Job, third)
        assert job.state == "COMPLETED", job.error
        project = db.get(Project, pid)
        assert len(project.scenes) == 2
        assert project.production_json["shot_edits"][0]["camera"] == "Overhead camera"
    assert calls == ["ai33"]
    assert client.get(url + "/files/plan").json()["plan_id"] == revised["plan_id"]


def test_recut_retains_only_edits_matching_the_same_words_and_role():
    from pipeline.studio.planning import recut_recording

    text = " ".join(["word"] * 24)
    opt = ProductionOptions(**draft({"id": "test"}, script=text, layout="voiceover_only"))
    review = build_plan(opt, 12)
    opt = ProductionOptions(**{**opt.model_dump(), "review_duration": 12, "edit_plan_id": review["plan_id"],
                               "shot_edits": [{"ordinal": 1, "camera": "Keep the overview"},
                                              {"ordinal": 2, "camera": "Do not move this edit"}]})
    # The first twelve words stay together. The remaining twelve split into two shots.
    boundaries = [i * 5 / 12 for i in range(12)] + [5 + i * 10 / 12 for i in range(13)]
    words = [{"word": "word", "start": a, "end": b} for a, b in zip(boundaries, boundaries[1:])]
    plan = recut_recording(opt, 15, words)
    assert plan["omitted_edit_ordinals"] == [2]
    assert plan["scenes"][0]["camera"] == "Keep the overview"
    assert all(s["camera"] != "Do not move this edit" for s in plan["scenes"])
