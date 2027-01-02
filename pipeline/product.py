"""Versioned channel profile catalog shared by the API and Studio."""

from copy import deepcopy
from enum import StrEnum


PROFILE_VERSION = 1


class ProductionMode(StrEnum):
    DOCUMENTARY = "documentary_explainer"
    FACELESS = "faceless_broll"
    PRESENTER = "presenter_led"
    TUTORIAL = "tutorial"
    UGC = "ugc"


class Niche(StrEnum):
    GENERAL = "general"
    BUSINESS = "business_finance"
    WILDLIFE = "wildlife_nature"
    HISTORY = "history"
    TECHNOLOGY = "technology"
    EDUCATION = "education"
    HEALTH = "health_fitness"
    TRAVEL = "travel"
    COMMENTARY = "commentary"


class ConsentStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    REVOKED = "revoked"


def _preset(preset_id: str, label: str, mode: ProductionMode, niche: Niche, *,
            audience: str, tone: str, visuals: str, consistency: str, mood: str,
            layout: str, coverage: float, pace: int, resolution: str = "1080p",
            music: str = "automatic", caption_size: int = 22) -> dict:
    return {
        "id": preset_id, "label": label, "niche": niche, "production_mode": mode,
        "aspect_ratio": "16:9", "resolution": resolution,
        "settings_json": {
            "audience": audience, "narration_tone": tone, "visual_style": visuals,
            "consistency": consistency, "music_strategy": music, "music_mood": mood,
            "captions": True, "caption_size": caption_size, "layout": layout,
            "presenter_target": coverage, "words_per_minute": pace,
        },
    }


_TOPIC_PRESETS = [
    _preset(
        "documentary_explainer", "Documentary explainer", ProductionMode.DOCUMENTARY, Niche.GENERAL,
        audience="Curious viewers new to the subject",
        tone="Measured and conversational. Open with a question and explain the evidence.",
        visuals="Natural light, location footage and close details that illustrate each claim.",
        consistency="Keep the same color grade and establish each location before close-ups.",
        mood="quiet documentary", layout="auto", coverage=.3, pace=145,
    ),
    _preset(
        "wildlife_nature", "Wildlife and nature expert", ProductionMode.PRESENTER, Niche.WILDLIFE,
        audience="Wildlife enthusiasts and aspiring naturalists",
        tone="Patient field guide. Describe observable behavior before interpreting it.",
        visuals="Wide habitat views followed by long-lens animal behavior and macro details.",
        consistency="Keep species, habitat, season and daylight consistent within each sequence.",
        mood="gentle acoustic", layout="auto", coverage=.25, pace=135, resolution="1440p",
    ),
    _preset(
        "business_finance", "Finance and business", ProductionMode.PRESENTER, Niche.BUSINESS,
        audience="Business owners and readers of financial reports",
        tone="Precise and calm. Explain units, time periods and uncertainty.",
        visuals="A clean studio with room for supplied charts, documents and comparisons.",
        consistency="Keep charts legible. Use supplied figures and preserve their scales and units.",
        mood="minimal instrumental", layout="host_with_evidence", coverage=.6, pace=140,
    ),
    _preset(
        "history", "History", ProductionMode.DOCUMENTARY, Niche.HISTORY,
        audience="History enthusiasts seeking context for events",
        tone="Reflective storyteller. Anchor each event in time and place.",
        visuals="Period maps, archival photographs and restrained reconstructions in muted colors.",
        consistency="Keep geography, clothing and technology appropriate to the period.",
        mood="restrained orchestral", layout="split_screen", coverage=.35, pace=130,
    ),
    _preset(
        "tutorial", "Tutorial", ProductionMode.TUTORIAL, Niche.TECHNOLOGY,
        audience="Beginners following along one step at a time",
        tone="Friendly instructor. Give one instruction at a time and pause for the result.",
        visuals="Clear screen recordings, close demonstrations and a small presenter inset.",
        consistency="Maintain the same workspace and zoom. Keep controls visible throughout.",
        mood="light instrumental", music="off", layout="pip", coverage=.65, pace=125, caption_size=20,
    ),
    _preset(
        "faceless_educational", "Faceless educational", ProductionMode.FACELESS, Niche.EDUCATION,
        audience="Independent learners looking for a concise explanation",
        tone="Friendly and direct. Define each new concept using a familiar example.",
        visuals="Simple diagrams, object studies and demonstrations with uncluttered backgrounds.",
        consistency="Use one illustration style and color palette. Keep the narrator off camera.",
        mood="soft ambient", layout="voiceover_only", coverage=0, pace=150, caption_size=24,
    ),
]


def profile_catalog() -> dict:
    return {
        "version": PROFILE_VERSION,
        "production_modes": list(ProductionMode),
        "niches": list(Niche),
        "presets": deepcopy(_TOPIC_PRESETS),
    }
