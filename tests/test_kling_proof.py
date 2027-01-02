"""Exercise the opt-in CLI without macOS speech or live model calls."""
import json
import sys

from pipeline.core.config import settings
from pipeline.providers.base import ProviderResult
from pipeline.providers.kling import KlingProvider
from pipeline.render.ffmpeg import run
from scripts import verify_seedance_m1 as proof


def test_kling_proof_preflight_submit_and_resume(tmp_path, monkeypatch):
    def tone(root):
        audio = root / "voice.wav"
        run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=5", str(audio)])
        return audio

    calls = []

    def generate(self, prompt, duration, output_dir, **kwargs):
        calls.append(prompt)
        assert duration == 5 and not kwargs["retry_failed"]
        params = self.parameters(kwargs["aspect_ratio"], kwargs["resolution"], duration)
        output_dir.mkdir(parents=True)
        video = output_dir / "source.mp4"
        run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=3840x2160:rate=30:duration=5",
             "-c:v", "libx264", "-preset", "ultrafast", "-threads", "2", str(video)])
        return ProviderResult(video, duration, self.name, estimated_cost_usd=self.estimate(params["request"]),
                              metadata={"request_id": "offline-kling"})

    monkeypatch.setattr(proof, "narration", tone)
    monkeypatch.setattr(KlingProvider, "generate", generate)
    monkeypatch.setattr(settings, "higgsfield_api_key", None)
    monkeypatch.setattr(settings, "fal_api_key", "fixture")
    monkeypatch.setattr(settings, "aivatar_render_credits_per_minute", 0)
    for flags in ([], ["--submit"], ["--submit"]):
        monkeypatch.setattr(settings, "aivatar_workspace", tmp_path)
        monkeypatch.setattr(sys, "argv", ["verify_seedance_m1.py", "--provider", "kling", *flags])
        assert proof.main() == 0
        assert len(calls) == int(bool(flags))
    assert not (tmp_path / "m1-seedance-1440p").exists()
    result = json.loads((tmp_path / "m1-kling-1440p" / "evidence.json").read_text())
    assert result["frames"] == 150 and result["source_quality"]["model"] == KlingProvider.model
    assert result["source_quality"]["request_id"] == "offline-kling"
