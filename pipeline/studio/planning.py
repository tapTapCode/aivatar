"""Deterministic, inspectable planning. No paid calls and no script rewriting."""
import math
from pathlib import Path
from pydantic import BaseModel, Field, ConfigDict, model_validator
from typing import Literal
from pipeline.render.profile import AspectRatio, Resolution
from pipeline.assets.broll import BROLL_PROVIDERS, request_duration
from pipeline.studio.profile_fields import StudioLayout


class ProductionOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel_id: str
    avatar_id: str | None = None
    name: str = Field(min_length=1, max_length=220)
    script: str = Field(min_length=1, max_length=100000)
    words_per_minute: int = Field(default=145, ge=80, le=220)
    scene_seconds: int = Field(default=12, ge=5, le=15)
    presenter_target: float = Field(default=.30, ge=0, le=1)
    layout: StudioLayout = "auto"
    audience: str = Field(default="", max_length=500)
    narration_tone: str = Field(default="", max_length=500)
    expected_channel_revision: int | None = Field(default=None, ge=1)
    expected_character_revision: int | None = Field(default=None, ge=1)
    profile_snapshot: dict = Field(default_factory=dict)
    aspect_ratio: AspectRatio = "16:9"
    resolution: Resolution = "1080p"
    budget_usd: float = Field(default=50, gt=0, le=1000)
    visual_style: str = Field(default="Cinematic documentary, natural lighting", max_length=1000)
    captions: bool = True
    caption_size: int = Field(default=22, ge=14, le=40)
    background_color: str = Field(default="#f4d2dc", pattern=r"^#[0-9a-fA-F]{6}$")
    music_path: str | None = None
    narration_path: str | None = None
    music_volume: float = Field(default=.12, ge=0, le=.4)
    music_strategy: Literal["off", "automatic", "uploaded"] = "off"
    music_mood: str = Field(default="calm documentary", min_length=2, max_length=120)
    transition_style: Literal["cut", "crossfade", "fade", "wipeleft", "slideright"] = "crossfade"
    scene_direction_mode: Literal["manual", "assisted"] = "assisted"
    ugc_preset: Literal["standard", "creator_tutorial"] = "standard"
    asset_paths: list[str] = Field(default_factory=list, max_length=12)
    broll_provider: Literal["default", "seedance_2_6", "kling_v3_4k"] = "default"
    mode: Literal["production", "demo"] = "production"

    @model_validator(mode="after")
    def validate_text(self):
        self.name = self.name.strip()
        self.script = self.script.strip()
        if not self.name or not self.script:
            raise ValueError("A title and non-empty script are required")
        self.asset_paths = [str(Path(path).resolve()) for path in self.asset_paths if str(path).strip()]
        if len(self.script.split()) / self.words_per_minute * 60 > 7200:
            raise ValueError("Split scripts longer than two hours into separate productions")
        if self.layout == "voiceover_only":
            self.presenter_target = 0.0
        elif self.layout == "full_host":
            self.presenter_target = 1.0
        elif self.layout != "auto" and self.presenter_target == 0:
            self.presenter_target = 0.30
        # Leave omitted auto coverage for Studio preflight to resolve from the channel.
        explicit_host = self.layout != "auto" or "presenter_target" in self.model_fields_set
        if explicit_host and self.presenter_target > 0 and not self.avatar_id and self.mode != "demo":
            raise ValueError("Choose a character or use a voiceover-only layout")
        return self


def uncovered_visuals(options: ProductionOptions, scenes: list[dict]) -> list[dict]:
    return [s for s in scenes if s["type"] != "PRESENTER"][len(options.asset_paths):]


def broll_estimate(options: ProductionOptions, scenes: list[dict]) -> float:
    """Estimate all uncovered B-roll before cache savings or account discounts."""
    provider = BROLL_PROVIDERS.get(options.broll_provider)
    if options.mode != "production" or not provider:
        return 0.0
    return round(sum(provider.estimate(provider.parameters(
        options.aspect_ratio, options.resolution, request_duration(s["start"], s["end"])
    )["request"]) for s in uncovered_visuals(options, scenes)), 4)


def _host_layout(options: ProductionOptions, endpoint: bool) -> tuple[str, dict]:
    portrait = options.aspect_ratio in {"9:16", "4:5"}
    if options.layout == "full_host":
        return "PRESENTER", {}
    if options.layout == "pip":
        return "PIP", {"size": 0.34 if portrait else 0.28}
    if options.layout in {"split_screen", "host_with_evidence"}:
        evidence = options.layout == "host_with_evidence"
        return "SPLIT", {"presenter_ratio": 0.35 if evidence else 0.50,
                         "stacked": portrait, "evidence": evidence}
    # Legacy auto direction places the host full-frame at selected endpoints.
    return ("PRESENTER" if endpoint else "SPLIT"), {}


def _visual_direction(options: ProductionOptions) -> str:
    # Only the channel's editorial guidance belongs in supporting-media prompts.
    direction = options.visual_style
    if options.audience:
        direction += f". Audience: {options.audience}"
    channel = options.profile_snapshot.get("channel") or {}
    consistency = (channel.get("settings_json") or {}).get("consistency")
    if consistency:
        direction += f". Keep consistent: {consistency}"
    return direction


def build_plan(options: ProductionOptions, duration: float | None = None) -> dict:
    words = options.script.split()
    duration = duration or max(2.0, len(words) / options.words_per_minute * 60)
    count = min(len(words), max(1, math.ceil(duration / options.scene_seconds)))
    if options.mode == "production" and options.broll_provider == "kling_v3_4k" and options.layout != "full_host":
        # Word-aligned cuts can exceed the provider's 15s limit even when
        # the average shot fits. Keep every planned shot within that limit.
        words_per_shot = max(1, math.floor(15 * len(words) / duration))
        count = max(count, math.ceil(len(words) / words_per_shot))
    presenter_count = min(count, max(0, round(count * options.presenter_target)))
    if options.presenter_target > 0:
        presenter_count = max(1, presenter_count)
    # Distribute presenter beats across the whole story instead of only its opening.
    presenter_indices = {round(i * (count - 1) / max(1, presenter_count - 1)) for i in range(presenter_count)}
    scenes = []
    direction = _visual_direction(options)
    for i in range(count):
        start_word, end_word = i * len(words) // count, (i + 1) * len(words) // count
        narration = " ".join(words[start_word:end_word])
        kind, layout = "FULL_VISUAL", {}
        if i in presenter_indices:
            kind, layout = _host_layout(options, i == 0 or i == count - 1)
        scenes.append({
            "ordinal": i + 1, "start": round(start_word / len(words) * duration, 3),
            "end": round(end_word / len(words) * duration, 3), "type": kind,
            "narration": narration, "layout_json": layout,
            "visual_prompt": f"{direction}. Illustrate: {narration}",
            "motion": ["slow_push_in", "pan_right", "slow_pull_out", "pan_left"][i % 4],
        })
    presenter_seconds = sum(s["end"] - s["start"] for s in scenes if s["type"] != "FULL_VISUAL")
    return {"duration": round(duration, 2), "word_count": len(words), "scenes": scenes,
            "presenter_seconds": round(presenter_seconds, 2),
            "timing_note": "Estimated at the selected speaking rate; timing is rebuilt from generated narration. Script is preserved."}

