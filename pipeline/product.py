"""Versioned channel profile catalog shared by the API and Studio."""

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


def profile_catalog() -> dict:
    return {
        "version": PROFILE_VERSION,
        "production_modes": list(ProductionMode),
        "niches": list(Niche),
    }
