"""Compose editorial decisions independently of provider availability or charges."""
from hashlib import sha256
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

SCHEMA = "aivatar.shot-plan.v1"
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Motion = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
Source = Literal["presenter", "generated", "stock", "upload", "graphic", "screen_recording", "archive"]


class ShotEdit(BaseModel):
    """Only creative direction is editable. The planner owns timing and paid routing."""
    model_config = ConfigDict(extra="forbid", strict=True)
    ordinal: int = Field(ge=1, le=2400)
    intent: Note | None = None
    subject: Note | None = None
    setting: Note | None = None
    action: Note | None = None
    camera: Note | None = None
    motion: Motion | None = None
    framing: Note | None = None
    source_preference: Source | None = None
    must_show: Note | None = None
    must_avoid: Note | None = None
    factual_accuracy: Note | None = None

    @model_validator(mode="after")
    def has_change(self):
        if not self.changes():
            raise ValueError("Include at least one shot direction to edit")
        return self

    def changes(self) -> dict:
        return self.model_dump(exclude_none=True, exclude={"ordinal"})


class PlanChanged(ValueError):
    """A shot was moved, added or removed after the user reviewed its narration."""


def plan_identity(options, shots: list[dict]) -> str:
    # Bind edits to their actual words and layout. A small clock correction alone
    # must not invalidate an edit if it still covers exactly the same words.
    data = [SCHEMA, options.script, options.scene_seconds, options.words_per_minute,
            options.layout, options.presenter_target, options.aspect_ratio,
            [(s["start_word"], s["end_word"], s["type"], s["beat_ids"]) for s in shots]]
    return sha256(json.dumps(data, separators=(",", ":")).encode()).hexdigest()


def primary_beat(shot: dict, beats: list[dict]) -> dict:
    # Prefer the most substantial overlap. On a tie prefer a concrete demonstration.
    def rank(beat):
        size = min(shot["end_word"], beat["end_word"]) - max(shot["start_word"], beat["start_word"])
        return size, beat["kind"] in {"evidence", "example"}
    return max((beats[i - 1] for i in shot["beat_ids"]), key=rank)


def presenter_indices(shots: list[dict], target: float, layout: str) -> set[int]:
    """Reserve the opening and return. Spread interpretation through the middle."""
    count = len(shots)
    if target <= 0 or layout == "voiceover_only":
        return set()
    if target >= 1 or layout == "full_host":
        return set(range(count))
    wanted = max(1, round(count * target))
    if layout == "auto" and target >= 0.25 and count >= 3:
        wanted = max(2, wanted)
    spoken = [i for i, shot in enumerate(shots) if shot["narration"]]
    if len(spoken) <= wanted:
        return set(spoken)
    selected = {spoken[0]}
    if wanted == 1:
        return selected
    selected.add(spoken[-1])
    # Look locally around each target so that dense claims don't cluster the host.
    span = (len(spoken) - 1) / (wanted - 1)
    preference = {"explanation": 3, "transition": 2, "claim": 1, "evidence": -3, "example": -2}
    for k in range(1, wanted - 1):
        center = k * span
        radius = max(1, min(4, int(span / 2)))
        nearby = spoken[max(1, round(center) - radius):min(len(spoken) - 1, round(center) + radius + 1)]
        candidates = [i for i in nearby if i not in selected]
        if candidates:
            selected.add(max(candidates, key=lambda i: (
                preference.get(shots[i]["beat_kind"], 0) - abs(i - spoken[round(center)]),
                -abs(i - spoken[round(center)]), -i)))
    if len(selected) < wanted:
        selected.update([i for i in spoken if i not in selected][:wanted - len(selected)])
    return selected
