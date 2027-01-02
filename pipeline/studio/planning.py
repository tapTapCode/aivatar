"""Deterministic, inspectable planning. No paid calls and no script rewriting."""
import math
from pathlib import Path
from pydantic import BaseModel, Field, ConfigDict, model_validator
from typing import Literal
from pipeline.render.profile import AspectRatio, Resolution
from pipeline.assets.broll import BROLL_PROVIDERS, request_duration
from pipeline.studio.profile_fields import StudioLayout
from pipeline.director.beats import segment_beats
from pipeline.director.direction import default_exclusions, direct_shot
from pipeline.director.editorial import SCHEMA, PlanChanged, ShotEdit, plan_identity, presenter_indices, primary_beat
from pipeline.director.timing import retime_reviewed, shot_windows
from pipeline.director.prompts import visual_prompt


class ProductionOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel_id: str
    avatar_id: str | None = None
    name: str = Field(min_length=1, max_length=220)
    script: str = Field(min_length=1, max_length=100000)
    words_per_minute: int = Field(default=145, ge=80, le=220)
    # Retain 7–15s values when reading older drafts. Studio offers 3–6s targets.
    scene_seconds: int = Field(default=5, ge=3, le=15)
    director_version: Literal[1, 3] = 3
    review_duration: float | None = Field(default=None, gt=0, le=7200)
    edit_plan_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    shot_edits: list[ShotEdit] = Field(default_factory=list, max_length=2400)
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
    use_library: bool = False
    library_choices: dict[int, str] = Field(default_factory=dict, max_length=2400)
    library_plan_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    fallback_collection: str | None = Field(default=None, max_length=120)
    broll_provider: Literal["default", "seedance_2_6", "kling_v3_4k"] = "default"
    mode: Literal["production", "demo"] = "production"

    @classmethod
    def from_saved(cls, data: dict):
        # Do not multiply provider calls when an existing, approved job resumes.
        return cls.model_validate({"director_version": 1, "scene_seconds": 12, **data})

    @model_validator(mode="after")
    def validate_text(self):
        if self.fallback_collection:
            self.fallback_collection = self.fallback_collection.strip() or None
        if self.use_library:
            if self.asset_paths or self.director_version != 3 or self.scene_seconds > 6:
                raise ValueError("Choose a 3–6 second shot plan without direct uploads to use the library.")
            if self.library_choices and not self.library_plan_id:
                raise ValueError("Review the shot plan before selecting a replacement.")
            if any(not 1 <= n <= 2400 or not i.strip() or len(i) > 64 for n, i in self.library_choices.items()):
                raise ValueError("Choose a valid shot number and library asset.")
        elif self.library_choices or self.library_plan_id or self.fallback_collection:
            raise ValueError("Enable the library to select assets or a fallback collection.")
        if self.shot_edits and (not self.edit_plan_id or self.director_version != 3):
            raise ValueError("Review the shot plan before editing it")
        if len({e.ordinal for e in self.shot_edits}) != len(self.shot_edits):
            raise ValueError("Combine edits for the same shot")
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
    # The library is a closed set. A missing match is a blocker, never a provider order.
    if options.use_library:
        return []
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


def _legacy_plan(options: ProductionOptions, duration: float | None = None) -> dict:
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



def build_plan(options: ProductionOptions, duration: float | None = None, *,
               word_times: list[dict] | None = None, rendering: bool = False) -> dict:
    # Legacy clients explicitly requested longer takes. Splitting those could
    # multiply the number of provider calls on a previously approved project.
    if options.director_version == 1 or options.scene_seconds > 6:
        if options.shot_edits:
            raise ValueError("Choose a 3–6 second pace before editing individual shots")
        return _legacy_plan(options, duration)
    word_count = len(options.script.split())
    if duration is None:
        duration = max(2.0, word_count / options.words_per_minute * 60)
    if not 0 < duration <= 7200:
        raise ValueError("Narration duration must be positive and at most two hours")
    duration = max(0.001, round(duration, 3))
    beats = segment_beats(options.script)
    if rendering and (options.shot_edits or options.library_choices) and options.review_duration:
        shots = shot_windows(options.script, beats, options.review_duration, options.scene_seconds)
        retime_reviewed(shots, options.script, duration, word_times)
    else:
        shots = shot_windows(options.script, beats, duration, options.scene_seconds, word_times=word_times)
    for shot in shots:
        shot["beat_kind"] = primary_beat(shot, beats)["kind"]
    hosts = presenter_indices(shots, options.presenter_target, options.layout)
    first = min(hosts, default=-1)
    last = max(hosts, default=-1)
    for i, shot in enumerate(shots):
        kind, layout, role = "FULL_VISUAL", {}, "demonstrate"
        if i in hosts:
            # A two-shot all-host auto sequence still needs a demonstration.
            endpoint = i in {first, last} and not (i == 1 and len(shots) == len(hosts) == 2)
            kind, layout = _host_layout(options, endpoint)
            if i == first:
                role = "establish"
            elif i == last:
                role = "return" if len(hosts) < len(shots) else "conclude"
            else:
                role = "interpret"
        shot.update(ordinal=i + 1, type=kind, layout_json=layout, role=role, aspect_ratio=options.aspect_ratio,
                    duration=round(shot["end"] - shot["start"], 3))
    identity = plan_identity(options, shots)
    edits = {edit.ordinal: edit.changes() for edit in options.shot_edits}
    if edits and (identity != options.edit_plan_id or max(edits) > len(shots)):
        raise PlanChanged("Narration or layout changed the shot boundaries. Review the new plan before applying edits.")
    style = _visual_direction(options)
    for beat in beats:
        beat["shot_ordinals"] = []
        beat["roles"] = []
    for shot in shots:
        covered = [beats[i - 1] for i in shot["beat_ids"]]
        for beat in covered:
            beat["shot_ordinals"].append(shot["ordinal"])
            if shot["role"] not in beat["roles"]:
                beat["roles"].append(shot["role"])
        # A split or inset needs a visual demonstration alongside the speaking host.
        shot.update(direct_shot(
            shot["narration"], context=" ".join(b["text"] for b in covered),
            beat_kind=shot["beat_kind"], role=shot["role"] if shot["type"] == "PRESENTER" else "demonstrate",
            aspect_ratio=options.aspect_ratio, ordinal=shot["ordinal"],
        ))
        overrides = edits.get(shot["ordinal"], {})
        shot.update(overrides)
        if "source_preference" in overrides and "must_avoid" not in overrides:
            shot["must_avoid"] = default_exclusions(shot["source_preference"])
        shot["edited_fields"] = sorted(overrides)
        shot["visual_prompt"] = visual_prompt(shot, style)
    return {
        "schema": SCHEMA, "plan_id": identity, "duration": round(duration, 3),
        "word_count": word_count, "beats": beats, "scenes": shots,
        "presenter_seconds": round(sum(shots[i]["duration"] for i in hosts), 3),
        "timing_note": "Cuts follow narration beats and are timed again against the recorded narration.",
    }


def recut_recording(options: ProductionOptions, duration: float, words: list[dict] | None) -> dict:
    """Rebuild infeasible cuts without moving a manual edit to unrelated speech."""
    # Validate the original edit anchors first. Never repair a stale draft by guessing.
    original = build_plan(options, options.review_duration)
    fresh = options.model_copy(update={"shot_edits": [], "edit_plan_id": None, "review_duration": None})
    plan = build_plan(fresh, duration, word_times=words)

    def anchor(shot):
        return shot["start_word"], shot["end_word"], shot["type"], shot["role"], tuple(shot["beat_ids"])

    destinations = {anchor(s): s["ordinal"] for s in plan["scenes"] if s["narration"]}
    kept, omitted = [], []
    for edit in options.shot_edits:
        ordinal = destinations.get(anchor(original["scenes"][edit.ordinal - 1]))
        if ordinal is None:
            omitted.append(edit.ordinal)
        else:
            kept.append(edit.model_copy(update={"ordinal": ordinal}))
    if kept:
        revised = fresh.model_copy(update={"edit_plan_id": plan["plan_id"], "shot_edits": kept})
        plan = build_plan(revised, duration, word_times=words)
    plan["omitted_edit_ordinals"] = omitted
    return plan


def export_plan(options: ProductionOptions, plan: dict, scenes=None) -> dict:
    """Exclude storage paths, provider identities and credentials from editable exports."""
    refs = {key: {field: value[field] for field in ("id", "name", "revision")}
            for key, value in options.profile_snapshot.items() if value}
    data = {k: plan[k] for k in ("schema", "plan_id", "beats", "duration", "scenes") if k in plan}
    data.update(name=options.name, mode=options.mode, script=options.script, profiles=refs,
                layout=options.layout, aspect_ratio=options.aspect_ratio, scene_seconds=options.scene_seconds,
                narration_tone=options.narration_tone, audience=options.audience)
    if options.use_library:
        data.update(library_id=plan.get("library_id"), library_matches=plan.get("library_matches", []),
                    fallback_collection=options.fallback_collection)
    if scenes is not None:
        # Source the final prompt and layout from the actual rendered scene records.
        data["scenes"] = [{
            **(s.layout_json or {}).get("editorial", {}),
            "ordinal": s.ordinal, "start": s.start, "end": s.end, "type": s.type,
            "duration": round(s.end - s.start, 3), "motion": s.motion,
            "narration": (s.layout_json or {}).get("narration", ""), "visual_prompt": s.visual_prompt,
        } for s in scenes]
    return data
