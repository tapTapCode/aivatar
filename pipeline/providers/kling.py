"""Opt-in native 4K B-roll via fal's Kling V3 queue."""
from __future__ import annotations

import math
import re
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from pipeline.core.config import settings
from pipeline.providers.base import ProviderResult, ProviderUnavailable, VideoProvider
from pipeline.render.ffmpeg import ffprobe, run
from pipeline.render.media import video_stream
from pipeline.render.profile import dimensions, fps_from_stream


class KlingProvider(VideoProvider):
    name = "fal_kling_v3_4k"
    app = "fal-ai/kling-video"
    model = f"{app}/v3/4k/text-to-video"
    # https://fal.ai/models/fal-ai/kling-video/v3/4k/text-to-video/api
    price_per_second = 0.42

    @staticmethod
    def parameters(aspect: str, tier: str, duration: float) -> dict:
        if not 0 < duration <= 15:
            raise ValueError("Kling V3 requires a scene of more than zero and at most 15 seconds")
        # The endpoint fixes the resolution. Use the square frame for a center crop to 4:5.
        if aspect == "4:5":
            aspect = "1:1"
        width, height = dimensions(aspect, "1440p")
        return {"width": width * 3 // 2, "height": height * 3 // 2, "request": {
            "aspect_ratio": aspect, "duration": str(max(3, math.ceil(duration))), "generate_audio": False,
        }}

    @classmethod
    def estimate(cls, params: dict) -> float:
        return round(cls.price_per_second * int(params["duration"]), 4)

    @classmethod
    def _submit(cls, client: httpx.Client, ticket: Path, headers: dict, payload: dict) -> str:
        # Claim the submission before sending. A lost receipt must never prompt a second charge.
        ticket.touch(exist_ok=False)
        response = client.post(cls.model, headers={**headers, "X-Fal-No-Retry": "1"}, json=payload)
        if response.status_code in {400, 401, 402, 403, 404, 422, 429}:
            ticket.unlink()
        response.raise_for_status()
        request_id = response.json().get("request_id")
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", request_id):
            raise ProviderUnavailable("Kling submission unconfirmed. Check fal request history before retrying.")
        pending = ticket.with_suffix(".tmp")
        pending.write_text(request_id, encoding="utf-8")
        pending.replace(ticket)
        return request_id

    @classmethod
    def _wait(cls, client: httpx.Client, request_id: str, headers: dict) -> str:
        # fal queue URLs use only the owner/app prefix. Never forward the key to receipt URLs.
        path = f"{cls.app}/requests/{request_id}"
        deadline = time.monotonic() + settings.fal_generation_timeout_seconds
        while time.monotonic() < deadline:
            status = client.get(f"{path}/status", headers=headers).raise_for_status().json()
            state = status.get("status")
            if status.get("error") or state not in {"IN_QUEUE", "IN_PROGRESS", "COMPLETED"}:
                raise ProviderUnavailable("Kling request failed. Check fal request history.")
            if state == "COMPLETED":
                result = client.get(path, headers=headers).raise_for_status().json()
                url = (result.get("video") or {}).get("url")
                if not isinstance(url, str) or result.get("error"):
                    raise ProviderUnavailable("Kling completed without a video URL.")
                return url
            time.sleep(settings.fal_poll_interval_seconds)
        raise ProviderUnavailable("Kling generation timed out. Resume to recheck the same fal request.")

    @staticmethod
    def _validate(clip: Path, sizing: dict) -> None:
        stream = video_stream(ffprobe(clip))
        fps = fps_from_stream(stream)
        duration = int(sizing["request"]["duration"])
        seconds = float(stream.get("duration") or 0)
        # FFmpeg auto-rotates before scaling. Check the displayed frame, including legacy rotation tags.
        rotation = float(next((item["rotation"] for item in stream.get("side_data_list", []) if "rotation" in item),
                              stream.get("tags", {}).get("rotate", 0)))
        width, height = stream.get("width", 0), stream.get("height", 0)
        if rotation % 180:
            width, height = height, width
        target_w, target_h = sizing["width"], sizing["height"]
        # Allow rounding to the nearest even pixel, but never a different provider crop.
        aspect_error = abs(width * target_h - height * target_w) / max(target_w, target_h)
        if (stream.get("codec_name") not in {"h264", "hevc", "av1"}
                or stream.get("sample_aspect_ratio") not in (None, "N/A", "0:1", "1:1")
                or rotation % 90 or width < target_w or height < target_h or aspect_error > 2
                or not math.isfinite(fps) or fps < 1 or not math.isfinite(seconds)
                # ffprobe prints seconds to six decimals. One extra frame at 24 fps
                # is reported as 0.041667 s, up to half a microsecond above 1/fps.
                or abs(seconds - duration) > 1 / fps + 0.5e-6):
            raise ValueError("Kling returned a video outside the requested 4K frame or duration.")
        # A complete MP4 header alone does not prove all the frames arrived.
        decode = run(["ffmpeg", "-v", "error", "-xerror", "-i", str(clip), "-map", "0:v:0",
                      "-fps_mode", "passthrough", "-progress", "pipe:1", "-f", "null", "-"])
        counts = re.findall(r"^frame=(\d+)", decode.stdout, re.MULTILINE)
        if not counts or int(counts[-1]) < round(fps * duration) - 1:
            raise ValueError("Kling returned an incomplete video.")

    @classmethod
    def _download(cls, client: httpx.Client, url: str, clip: Path, sizing: dict) -> None:
        source = httpx.URL(url)
        allowed = (source.host == "fal.media" or source.host.endswith(".fal.media")
                   or (source.host == "storage.googleapis.com" and source.path.startswith("/falserverless/")))
        if not allowed or source.scheme != "https" or source.userinfo or source.port:
            raise ProviderUnavailable("Kling returned an unexpected video host.")
        with TemporaryDirectory(dir=clip.parent) as temp:
            temporary = Path(temp) / clip.name
            with client.stream("GET", source) as response, temporary.open("wb") as file:
                response.raise_for_status()
                for chunk in response.iter_bytes():
                    file.write(chunk)
            cls._validate(temporary, sizing)
            temporary.replace(clip)

    def generate(self, prompt: str, duration: float, output_dir: Path, **kwargs) -> ProviderResult:
        if not settings.fal_api_key:
            raise ProviderUnavailable("Configure FAL_API_KEY on the server.")
        base = httpx.URL(settings.fal_base_url)
        if base.scheme != "https" or not base.host or base.userinfo:
            raise ProviderUnavailable("Kling requires a secure fal queue URL.")
        sizing = self.parameters(kwargs["aspect_ratio"], kwargs["resolution"], duration)
        params = sizing["request"]
        output_dir.mkdir(parents=True, exist_ok=True)
        ticket = output_dir / "request.id"
        clip = output_dir / "source.mp4"
        headers = {"Authorization": f"Key {settings.fal_api_key}"}
        with httpx.Client(base_url=base, timeout=settings.fal_http_timeout_seconds,
                          follow_redirects=False) as client:
            if ticket.exists():
                request_id = ticket.read_text(encoding="utf-8").strip()
                if not re.fullmatch(r"[A-Za-z0-9_-]+", request_id):
                    raise ProviderUnavailable("Kling submission unconfirmed. Check fal request history before retrying.")
            else:
                if clip.exists():
                    raise ProviderUnavailable("Missing fal request ID for existing Kling video.")
                request_id = self._submit(client, ticket, headers, {"prompt": prompt, **params})
            if clip.exists():
                self._validate(clip, sizing)
            else:
                url = self._wait(client, request_id, headers)
                self._download(client, url, clip, sizing)
        return ProviderResult(clip, int(params["duration"]), self.name, estimated_cost_usd=self.estimate(params),
                              metadata={"model": self.model, "request_id": request_id, "request": params})
