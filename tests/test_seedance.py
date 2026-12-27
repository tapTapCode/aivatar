"""Offline Seedance contract, spend controls, recovery and Studio acceptance tests."""
import json
import sys

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from pipeline.assets.service import _source_contract
from pipeline.core.config import settings
from pipeline.models.entities import Channel, Scene
from pipeline.providers.presenter import HiggsfieldClient
from pipeline.providers.seedance import SeedanceProvider
from pipeline.render.ffmpeg import run
from pipeline.storage.db import Base
from pipeline.studio.api import preflight
from pipeline.studio.planning import ProductionOptions
from scripts import verify_seedance_m1 as proof


def test_contract():
    scene = Scene(start=0, end=4.1, visual_prompt="A clear lake")
    native = _source_contract(scene, "seedance_2_6", "16:9", "1440p")
    assert native.parameters["request"] == {"resolution": "4k", "duration": 5, "aspect_ratio": "16:9",
                                            "bitrate_mode": "high", "output_format": "mp4", "generate_audio": False}
    assert (native.parameters["width"], native.parameters["height"]) == (3840, 2160)
    assert len({native.key, _source_contract(scene, "seedance_2_6", "16:9", "1080p").key,
                _source_contract(scene, "seedance_2_6", "9:16", "1440p").key,
                _source_contract(scene, "ltx_video", "16:9", "1440p").key,
                _source_contract(scene, "seedance_2_6", "16:9", "1440p", mock=True).key}) == 5
    portrait = SeedanceProvider.parameters("4:5", "720p", 2.1)
    assert portrait["request"]["aspect_ratio"] == "3:4"
    assert (portrait["width"], portrait["height"], portrait["request"]["duration"]) == (720, 960, 4)
    with pytest.raises(ValueError):
        SeedanceProvider.parameters("16:9", "1440p", 31)


def test_preflight_selects_only_needed_provider(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "fal_api_key", None)
    monkeypatch.setattr(settings, "higgsfield_api_key", None)
    monkeypatch.setattr(settings, "aivatar_render_credits_per_minute", 0)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        channel = Channel(name="Seedance test")
        db.add(channel)
        db.flush()
        audio = tmp_path / "sample.wav"
        audio.touch()
        options = ProductionOptions(channel_id=channel.id, name="Proof", script=proof.SCRIPT,
                                    presenter_target=0, narration_path=str(audio), mode="production",
                                    resolution="1440p", budget_usd=6, broll_provider="seedance_2_6")
        review = preflight(options, db)
        assert len(review["blockers"]) == 1 and "HIGGSFIELD_API_KEY" in review["blockers"][0]
        assert review["seedance_estimate_usd"] == pytest.approx(5.526)
        monkeypatch.setattr(settings, "higgsfield_api_key", "fixture")
        assert preflight(options, db)["ready"]
        options.budget_usd = 4
        assert not preflight(options, db)["ready"]
        monkeypatch.setattr(settings, "higgsfield_api_key", None)
        options.asset_paths = [str(audio)]
        assert preflight(options, db)["seedance_estimate_usd"] == 0
        options.asset_paths = []
        options.mode = "demo"
        assert preflight(options, db)["ready"]


@pytest.mark.parametrize("lost_receipt", [True, False])
def test_interrupted_request_cannot_double_bill(tmp_path, monkeypatch, lost_receipt):
    monkeypatch.setattr(settings, "higgsfield_api_key", "fixture")
    calls = []

    def submit(self, model, payload):
        calls.append(model)
        if lost_receipt:
            raise TimeoutError("lost receipt")
        return {"request_id": "remember-me"}

    def wait(self, request, timeout):
        assert request["request_id"] == "remember-me"
        raise TimeoutError("still rendering")

    monkeypatch.setattr(HiggsfieldClient, "submit", submit)
    monkeypatch.setattr(HiggsfieldClient, "wait", wait)
    provider = SeedanceProvider()
    for error in (TimeoutError, RuntimeError if lost_receipt else TimeoutError):
        with pytest.raises(error):
            provider.generate("Lake", 5, tmp_path, resolution="1440p", aspect_ratio="16:9", retry_failed=True)
    assert calls == [provider.model]


@pytest.fixture
def seedance_api(monkeypatch):
    """Simulate the REST boundary, including HTTP 200 responses containing an error."""
    monkeypatch.setattr(settings, "higgsfield_api_key", "fixture")
    submissions = []
    statuses = {}

    def request(self, method, url, **kwargs):
        if method == "POST":
            request_id = f"job-{len(submissions) + 1}"
            submissions.append(request_id)
            payload = {"request_id": request_id}
        else:
            assert method == "GET" and url.endswith("/status")
            payload = statuses[url.split("/")[-2]]
        return httpx.Response(200, json=payload, request=httpx.Request(method, url))

    monkeypatch.setattr(httpx.Client, "request", request)
    return submissions, statuses


@pytest.mark.parametrize("legacy", [False, True], ids=["new-failure", "saved-failure"])
def test_only_explicit_retry_replaces_confirmed_failure(tmp_path, seedance_api, legacy):
    submissions, statuses = seedance_api
    ticket = tmp_path / "request.id"
    provider = SeedanceProvider()
    options = {"resolution": "1440p", "aspect_ratio": "16:9"}
    first = {"status": "failed", "request_id": "job-1", "error": "Insufficient credit"}
    if legacy:
        ticket.write_text("job-1", encoding="utf-8")
        submissions.append("job-1")
        statuses["job-1"] = {"data": first}
    else:
        statuses["job-1"] = first
        with pytest.raises(RuntimeError):
            provider.generate("Lake", 5, tmp_path, retry_failed=True, **options)
        assert submissions == ["job-1"]

    with pytest.raises(RuntimeError):
        provider.generate("Lake", 5, tmp_path, **options)
    assert submissions == ["job-1"]

    # Even a second terminal failure must stop after one new paid submission.
    statuses["job-2"] = {"request_id": "job-2", "status": "failed", "error": "Insufficient credit"}
    with pytest.raises(RuntimeError):
        provider.generate("Lake", 5, tmp_path, retry_failed=True, **options)
    assert submissions == ["job-1", "job-2"]


@pytest.mark.parametrize("status", [
    {"status": "failed", "request_id": "another-job", "error": "Insufficient credit"},
    {"status": "failed", "error": "Insufficient credit"},
    {"request_id": "original", "error": "Temporary error"},
    {"status": "running", "data": {"status": "failed", "request_id": "original"}},
    {"status": "failed", "request_id": "original", "video": {"url": "fixture"}},
    {"status": "canceled", "request_id": "original"},
    {"status": "nsfw", "request_id": "original"},
    {"status": "completed", "request_id": "original"},
], ids=["wrong-id", "missing-id", "ambiguous", "conflicting-status", "conflicting-video",
        "canceled", "moderated", "missing-download"])
def test_retry_preserves_unconfirmed_or_ineligible_receipts(tmp_path, seedance_api, status):
    submissions, statuses = seedance_api
    ticket = tmp_path / "request.id"
    ticket.write_text("original", encoding="utf-8")
    statuses["original"] = status
    with pytest.raises(RuntimeError):
        SeedanceProvider().generate("Lake", 5, tmp_path, resolution="1440p", aspect_ratio="16:9", retry_failed=True)
    assert ticket.read_text(encoding="utf-8") == "original"
    assert submissions == []


def test_completed_job_retries_download_without_resubmitting(tmp_path, seedance_api, monkeypatch):
    submissions, statuses = seedance_api
    statuses["job-1"] = {"status": "completed", "request_id": "job-1", "video": {"url": "fixture"}}
    downloads = []

    def download(self, url, destination):
        downloads.append(url)
        raise TimeoutError("interrupted download")

    monkeypatch.setattr(HiggsfieldClient, "download", download)
    for retry in (False, True):
        with pytest.raises(TimeoutError, match="interrupted download"):
            SeedanceProvider().generate("Lake", 5, tmp_path, resolution="1440p", aspect_ratio="16:9",
                                        retry_failed=retry)
    assert downloads == ["fixture", "fixture"]
    assert submissions == ["job-1"]


def test_4k_studio_proof_offline(tmp_path, monkeypatch):
    # Exercise the CLI and real FFmpeg pipeline in a disposable workspace.
    # Replace all network access and macOS speech so this also runs on Linux.
    def tone(root):
        path = root / "tone.wav"
        run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=5", str(path)])
        return path

    calls = []

    def request(self, method, url, **kwargs):
        calls.append(method)
        if method == "POST":
            assert url.endswith("/bytedance/seedance-2.6/text-to-video")
            assert kwargs["json"]["resolution"] == "4k"
            assert kwargs["json"]["duration"] == 5
            return {"request_id": "failed-job" if len(calls) == 1 else "offline-fixture"}
        if url.endswith("/requests/failed-job/status"):
            return {"status": "failed", "request_id": "failed-job", "error": "Insufficient credit"}
        assert url.endswith("/requests/offline-fixture/status")
        return {"status": "completed", "video": {"url": "fixture"}}

    def download(self, url, destination):
        assert url == "fixture"
        run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "smptebars=size=3840x2160:rate=30:duration=5",
             "-c:v", "libx264", "-preset", "ultrafast", str(destination)])
        return destination

    monkeypatch.setattr(sys, "argv", ["verify_seedance_m1.py", "--submit"])
    monkeypatch.setattr(settings, "aivatar_workspace", tmp_path)
    monkeypatch.setattr(settings, "aivatar_render_credits_per_minute", 0)
    monkeypatch.setattr(settings, "higgsfield_api_key", "fixture")
    monkeypatch.setattr(proof, "narration", tone)
    monkeypatch.setattr(HiggsfieldClient, "_request", request)
    monkeypatch.setattr(HiggsfieldClient, "download", download)
    with pytest.raises(RuntimeError, match="Insufficient credit"):
        proof.main()
    assert calls == ["POST", "GET"]
    # Simulate a second CLI invocation after the balance has been replenished.
    monkeypatch.setattr(settings, "aivatar_workspace", tmp_path)
    assert proof.main() == 0
    root = tmp_path / "m1-seedance-1440p"
    report = json.loads((root / "evidence.json").read_text())
    assert report["frames"] == 150
    assert report["delivery"]["width"] == 2560 and report["delivery"]["height"] == 1440
    assert report["source_quality"]["request_id"] == "offline-fixture"
    assert report["source_quality"]["width"] == 3840
    assert report["visual_review"] == "pending"
    assert calls == ["POST", "GET", "GET", "POST", "GET"]
