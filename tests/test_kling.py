"""fal Kling contract, billing safety and full-source checks without external calls."""
import json

import httpx
import pytest

from pipeline.core.config import settings
from pipeline.providers.base import ProviderUnavailable
from pipeline.providers.kling import KlingProvider
from pipeline.render.ffmpeg import run


def test_kling_contract():
    expected = {"16:9": (3840, 2160), "9:16": (2160, 3840), "1:1": (2160, 2160), "4:5": (2160, 2160)}
    for tier in ("720p", "1080p", "1440p"):
        for aspect, shape in expected.items():
            params = KlingProvider.parameters(aspect, tier, 4.1)
            assert (params["width"], params["height"]) == shape
            assert params["request"] == {"aspect_ratio": "1:1" if aspect == "4:5" else aspect,
                                         "duration": "5", "generate_audio": False}
            assert KlingProvider.estimate(params["request"]) == 2.10
    assert KlingProvider.parameters("16:9", "720p", 0.5)["request"]["duration"] == "3"
    assert KlingProvider.parameters("16:9", "1080p", 15)["request"]["duration"] == "15"
    for duration in (0, -1, 15.01, float("nan")):
        with pytest.raises(ValueError):
            KlingProvider.parameters("1:1", "720p", duration)


@pytest.fixture
def queue(monkeypatch):
    monkeypatch.setattr(settings, "fal_api_key", "fake")
    monkeypatch.setattr(settings, "fal_base_url", "https://queue.fal.run")
    monkeypatch.setattr(settings, "fal_poll_interval_seconds", 0)
    calls = []
    replies = []
    real_client = httpx.Client

    def respond(request):
        calls.append(request)
        assert request.headers.get("authorization") == ("Key fake" if request.url.host == "queue.fal.run" else None)
        response = replies.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw))
    return calls, replies


def generate(folder):
    return KlingProvider().generate("Lake", 3, folder, aspect_ratio="4:5", resolution="1440p")


def test_kling_resumes_validates_and_reuses(queue, tmp_path):
    calls, replies = queue
    sample = tmp_path / "fixture.mp4"
    run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=blue:s=2160x2160:r=24:d=3",
         "-c:v", "libx264", "-preset", "ultrafast", "-threads", "2", str(sample)])
    replies.extend([
        httpx.Response(200, json={"request_id": "job-1", "status_url": "https://unsafe.example/status"}),
        httpx.ReadTimeout("interrupted"),
        httpx.Response(200, json={"status": "IN_PROGRESS"}),
        httpx.Response(200, json={"status": "COMPLETED", "response_url": "https://unsafe.example/result"}),
        httpx.Response(200, json={"video": {"url": "https://v3.fal.media/files/clip.mp4"}}),
        httpx.Response(200, content=sample.read_bytes()),
    ])
    with pytest.raises(httpx.ReadTimeout):
        generate(tmp_path)
    result = generate(tmp_path)
    assert result == generate(tmp_path)
    assert result.path.read_bytes() == sample.read_bytes()
    assert result.metadata["request_id"] == "job-1"
    assert result.estimated_cost_usd == 1.26
    assert calls[0].method == "POST" and calls[0].headers["X-Fal-No-Retry"] == "1"
    assert json.loads(calls[0].content) == {"prompt": "Lake", "aspect_ratio": "1:1", "generate_audio": False,
                                           "duration": "3"}
    assert [r.url.path for r in calls] == [
        "/fal-ai/kling-video/v3/4k/text-to-video", *(["/fal-ai/kling-video/requests/job-1/status"] * 3),
        "/fal-ai/kling-video/requests/job-1", "/files/clip.mp4",
    ]


def test_unconfirmed_submission_never_resubmits(queue, tmp_path):
    calls, replies = queue
    replies.append(httpx.ReadTimeout("lost receipt"))
    with pytest.raises(httpx.ReadTimeout):
        generate(tmp_path)
    with pytest.raises(ProviderUnavailable, match="unconfirmed"):
        generate(tmp_path)
    assert len(calls) == 1


def test_rejected_submission_can_be_corrected(queue, tmp_path, monkeypatch):
    calls, replies = queue
    replies.append(httpx.Response(401))
    with pytest.raises(httpx.HTTPStatusError):
        generate(tmp_path)
    assert not (tmp_path / "request.id").exists()
    monkeypatch.setattr(settings, "fal_api_key", None)
    with pytest.raises(ProviderUnavailable, match="FAL_API_KEY"):
        generate(tmp_path)
    assert len(calls) == 1


@pytest.mark.parametrize("url", ["http://fal.media/file", "https://fal.media.example/file",
                                 "https://localhost/file", "https://v3.fal.media:1234/file"])
def test_untrusted_video_urls_are_rejected(queue, tmp_path, url):
    calls, replies = queue
    replies.extend([httpx.Response(200, json={"request_id": "job"}),
                    httpx.Response(200, json={"status": "COMPLETED"}),
                    httpx.Response(200, json={"video": {"url": url}})])
    with pytest.raises(ProviderUnavailable, match="host"):
        generate(tmp_path)
    assert len(calls) == 3


def test_invalid_clip_cannot_replace_source(queue, tmp_path):
    _, replies = queue
    replies.extend([httpx.Response(200, json={"request_id": "job"}),
                    httpx.Response(200, json={"status": "COMPLETED"}),
                    httpx.Response(200, json={"video": {"url": "https://fal.media/file.mp4"}}),
                    httpx.Response(200, content=b"truncated")])
    with pytest.raises(RuntimeError):
        generate(tmp_path)
    assert not list(tmp_path.glob("*.mp4"))
    assert (tmp_path / "request.id").read_text() == "job"


@pytest.mark.parametrize("state", [{"status": "FAILED"}, {"status": "COMPLETED", "error": "rejected"}])
def test_failed_request_is_not_resubmitted(queue, tmp_path, state):
    calls, replies = queue
    replies.extend([httpx.Response(200, json={"request_id": "job"}),
                    httpx.Response(200, json=state), httpx.Response(200, json=state)])
    for _ in range(2):
        with pytest.raises(ProviderUnavailable, match="failed"):
            generate(tmp_path)
    assert [request.method for request in calls] == ["POST", "GET", "GET"]


@pytest.mark.parametrize("changes", [{"width": 1920, "height": 1080}, {"duration": "2"}, {"duration": "nan"},
                                      {"codec_name": "png"}, {"avg_frame_rate": "0/0"}])
def test_wrong_source_rejected(tmp_path, monkeypatch, changes):
    stream = {"codec_type": "video", "width": 3840, "height": 2160, "codec_name": "h264",
              "avg_frame_rate": "24/1", "duration": "5", **changes}
    monkeypatch.setattr("pipeline.providers.kling.ffprobe", lambda _: {"streams": [stream]})
    with pytest.raises(ValueError, match="4K"):
        KlingProvider._validate(tmp_path / "clip.mp4", KlingProvider.parameters("16:9", "1440p", 5))


@pytest.mark.parametrize(("aspect", "changes", "valid"), [
    ("4:5", {}, False),  # This format requires a square source, not a wider frame.
    ("1:1", {}, False),
    ("16:9", {"side_data_list": [{"rotation": -90}]}, False),
    ("16:9", {"tags": {"rotate": "90"}}, False),
    ("16:9", {"side_data_list": [{"rotation": 45}]}, False),
    ("16:9", {"sample_aspect_ratio": "4:3"}, False),
    ("16:9", {"avg_frame_rate": "1/24"}, False),
    ("16:9", {"sample_aspect_ratio": "1:1", "height": 2162}, True),
    ("9:16", {"side_data_list": [{"rotation": -90}]}, True),
    ("1:1", {"width": 2880, "height": 2880}, True),
])
def test_kling_checks_displayed_geometry(tmp_path, monkeypatch, aspect, changes, valid):
    from types import SimpleNamespace

    stream = {"codec_type": "video", "width": 3840, "height": 2160, "codec_name": "h264",
              "avg_frame_rate": "24/1", "duration": "5", **changes}
    monkeypatch.setattr("pipeline.providers.kling.ffprobe", lambda _: {"streams": [stream]})
    monkeypatch.setattr("pipeline.providers.kling.run", lambda _: SimpleNamespace(stdout="frame=120\n"))
    sizing = KlingProvider.parameters(aspect, "1440p", 5)
    if valid:
        KlingProvider._validate(tmp_path / "clip.mp4", sizing)
    else:
        with pytest.raises(ValueError, match="4K"):
            KlingProvider._validate(tmp_path / "clip.mp4", sizing)


@pytest.mark.parametrize(("seconds", "frames", "valid"), [
    ("5.041667", 121, True),  # A live Kling 5s request returned 121 frames at 24 fps.
    ("4.958333", 119, True),
    ("5.041668", 121, False),
    ("5.083333", 122, False),
    ("4.916667", 118, False),
])
def test_kling_allows_one_frame_with_ffprobe_rounding(tmp_path, monkeypatch, seconds, frames, valid):
    from types import SimpleNamespace

    stream = {"codec_type": "video", "width": 3840, "height": 2160, "codec_name": "h264",
              "avg_frame_rate": "24/1", "duration": seconds}
    monkeypatch.setattr("pipeline.providers.kling.ffprobe", lambda _: {"streams": [stream]})
    monkeypatch.setattr("pipeline.providers.kling.run", lambda _: SimpleNamespace(stdout=f"frame={frames}\n"))
    sizing = KlingProvider.parameters("16:9", "1440p", 5)
    if valid:
        KlingProvider._validate(tmp_path / "clip.mp4", sizing)
    else:
        with pytest.raises(ValueError, match="4K"):
            KlingProvider._validate(tmp_path / "clip.mp4", sizing)
