"""Opt-in text-to-video adapters shared by Studio planning and asset generation."""
from pipeline.providers.kling import KlingProvider
from pipeline.providers.seedance import SeedanceProvider


BROLL_PROVIDERS = {
    "seedance_2_6": SeedanceProvider,
    "kling_v3_4k": KlingProvider,
}


def request_duration(start: float, end: float) -> float:
    # Timeline boundaries are in milliseconds. Don't round 5.000000000001 up
    # to a sixth billable second or reject a valid 15-second Kling shot.
    return round(end - start, 3)
