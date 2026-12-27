"""Higgsfield Seedance 2.6 text-to-video for supporting footage."""
from __future__ import annotations

import math
from hashlib import sha256
from pathlib import Path

import httpx

from pipeline.providers.base import ProviderResult, ProviderUnavailable, VideoProvider
from pipeline.providers.presenter import HiggsfieldClient, HiggsfieldGenerationFailed
from pipeline.core.config import settings
from pipeline.render.ffmpeg import ffprobe
from pipeline.render.media import video_stream
from pipeline.render.profile import dimensions


class SeedanceProvider(VideoProvider):
    name = "higgsfield_seedance_2_6"
    model = "bytedance/seedance-2.6/text-to-video"
    # Published base prices per second, before account-specific discounts.
    rates = {"720p": 0.2647, "1080p": 0.6518, "4k": 1.1052}

    @staticmethod
    def parameters(aspect: str, tier: str, duration: float) -> dict:
        if not 0 < duration <= 30:
            raise ValueError("Seedance 2.6 requires a scene of more than zero and at most 30 seconds")
        width, height = dimensions(aspect, tier)
        resolution = "4k" if tier == "1440p" else tier
        if resolution == "4k":
            width, height = width * 3 // 2, height * 3 // 2
        # Seedance offers 3:4. Preserve width and crop the extra height for 4:5 delivery.
        if aspect == "4:5":
            aspect, height = "3:4", width * 4 // 3
        return {"width": width, "height": height, "request": {
            "resolution": resolution, "aspect_ratio": aspect, "duration": max(4, math.ceil(duration)),
            "bitrate_mode": "high", "output_format": "mp4", "generate_audio": False,
        }}

    @classmethod
    def estimate(cls, params: dict) -> float:
        return round(cls.rates[params["resolution"]] * params["duration"], 4)

    def _submit(self, client: HiggsfieldClient, ticket: Path, prompt: str, params: dict) -> str:
        # An empty ticket guards against another charge when the POST response is lost.
        try:
            receipt = client.submit(self.model, {"prompt": prompt, **params})
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {400, 401, 402, 403, 404, 422, 429}:
                ticket.unlink()
            raise
        request_id = client._body(receipt).get("request_id") or receipt.get("request_id")
        if not isinstance(request_id, str) or not request_id.strip():
            raise RuntimeError("Seedance submission unconfirmed. Check Higgsfield request history before retrying.")
        pending = ticket.with_suffix(".tmp")
        pending.write_text(request_id, encoding="utf-8")
        pending.replace(ticket)
        return request_id

    def generate(self, prompt: str, duration: float, output_dir: Path, *,
                 retry_failed: bool = False, **kwargs) -> ProviderResult:
        if not settings.higgsfield_api_key:
            raise ProviderUnavailable("Configure HIGGSFIELD_API_KEY on the server.")
        params = self.parameters(kwargs["aspect_ratio"], kwargs["resolution"], duration)["request"]
        client = HiggsfieldClient(settings.higgsfield_api_key, base_url=settings.higgsfield_api_base_url,
                                  timeout=settings.higgsfield_http_timeout_seconds,
                                  poll_interval=settings.higgsfield_poll_interval_seconds)
        output_dir.mkdir(parents=True, exist_ok=True)
        ticket = output_dir / "request.id"
        if ticket.exists():
            request_id = ticket.read_text(encoding="utf-8").strip()
            if not request_id:
                raise RuntimeError("Seedance submission unconfirmed. Check Higgsfield request history before retrying.")
        else:
            ticket.touch(exist_ok=False)
            request_id = self._submit(client, ticket, prompt, params)
            retry_failed = False
        clip = output_dir / "source.mp4"
        if not clip.is_file():
            timeout = settings.higgsfield_generation_timeout_seconds
            try:
                result = client.wait({"request_id": request_id}, timeout=timeout)
            except HiggsfieldGenerationFailed as failure:
                if not retry_failed or failure.request_id != request_id:
                    raise
                # Only one worker may replace this failed ID, even if two pollers saw it fail.
                digest = sha256(request_id.encode()).hexdigest()
                archive = output_dir / f"request.failed-{digest}.id"
                with archive.open("x", encoding="utf-8") as saved:
                    saved.write(request_id)
                if ticket.read_text(encoding="utf-8").strip() != request_id:
                    raise RuntimeError("Seedance request changed during retry.") from failure
                ticket.write_text("", encoding="utf-8")
                request_id = self._submit(client, ticket, prompt, params)
                result = client.wait({"request_id": request_id}, timeout=timeout)
            temp = output_dir / "download.mp4"
            client.download(result["video_url"], temp)
            info = ffprobe(temp)
            stream = video_stream(info)
            if stream.get("codec_name") in {"png", "mjpeg", "webp"} or float(info["format"].get("duration", 0)) <= 0:
                raise ValueError("Seedance returned invalid video")
            temp.replace(clip)
        return ProviderResult(clip, params["duration"], self.name, estimated_cost_usd=self.estimate(params),
                              metadata={"model": self.model, "request_id": request_id, "request": params})
