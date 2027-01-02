"""Validated, partial Studio settings. Provider-specific JSON extensions survive edits."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, field_validator, model_validator


StudioLayout = Literal["auto", "full_host", "split_screen", "pip", "host_with_evidence", "voiceover_only"]
Text = Annotated[str, StringConstraints(strip_whitespace=True)]
Direction = Annotated[Text, Field(max_length=1000)]
ReferencePath = Annotated[Text, Field(min_length=1, max_length=4096, pattern=r"^[^\x00]+$")]
_RESERVED = {"history", "revision", "revisions", "profile_history", "profile_revision",
             "profile_version", "profile_snapshot", "version_history"}


class _Settings(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True, allow_inf_nan=False)
    __pydantic_extra__: dict[str, JsonValue]
    consistency: Direction = ""

    @model_validator(mode="after")
    def check_extensions(self):
        # Never accept server-owned version data, even inside an extension or a list.
        pending = [self.model_extra]
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                if any(key.strip("_").lower() in _RESERVED for key in value):
                    raise ValueError("Profile versions and history are managed by Studio")
                pending.extend(value.values())
            elif isinstance(value, list):
                pending.extend(value)
        return self


class _ChannelSettings(_Settings):
    audience: Text = Field(default="", max_length=500)
    narration_tone: Text = Field(default="", max_length=500)
    visual_style: Direction = ""
    music_strategy: Literal["off", "automatic", "uploaded"] = "off"
    music_mood: Text = Field(default="calm documentary", min_length=2, max_length=120)
    voice_provider: Text = Field(default="ai33", min_length=1, max_length=80)
    music_volume: float = Field(default=.12, ge=0, le=.4)
    captions: bool = True
    caption_size: int = Field(default=22, ge=14, le=40)
    words_per_minute: int = Field(default=145, ge=80, le=220)
    presenter_target: float = Field(default=.30, ge=0, le=1)
    layout: StudioLayout = "auto"


class _CharacterSettings(_Settings):
    appearance: Text = Field(default="", max_length=2000)
    persona: Text = Field(default="", max_length=2000)
    language: Text = Field(default="", max_length=80)
    wardrobe: Direction = ""
    background: Direction = ""
    framing: Direction = ""
    motion: Direction = ""
    higgsfield_motion_prompt: Text = Field(default="", max_length=4000)
    reference_images: list[ReferencePath] = Field(default_factory=list, max_length=12)

    @field_validator("reference_images")
    @classmethod
    def unique_references(cls, paths: list[str]) -> list[str]:
        if len(set(paths)) != len(paths):
            raise ValueError("Choose distinct valid image paths")
        return paths


def validate_channel_settings(settings: dict) -> dict:
    return _ChannelSettings.model_validate(settings).model_dump(exclude_unset=True)


def validate_character_settings(settings: dict) -> dict:
    return _CharacterSettings.model_validate(settings).model_dump(exclude_unset=True)
