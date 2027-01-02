"""Enforce Studio's reviewed shot counts and cost estimates before generating media."""

import math

from pipeline.core.credit_guard import estimate_heygen_cost
from pipeline.presenter.service import PRESENTER_SCENE_TYPES
from pipeline.studio.planning import ProductionOptions, broll_estimate, build_plan, uncovered_visuals


def presenter_count(scenes: list[dict]) -> int:
    return sum(scene["type"] in PRESENTER_SCENE_TYPES for scene in scenes)


def presenter_estimate(options: ProductionOptions, scenes: list[dict]) -> float:
    """Match the presenter's per-request minute guard, including split and PIP shots."""
    if options.mode == "demo":
        return 0.0
    return sum(
        estimate_heygen_cost(scene["end"] - scene["start"])
        for scene in scenes if scene["type"] in PRESENTER_SCENE_TYPES
    )


def require_shot_budget(
    options: ProductionOptions,
    scenes: list[dict],
    *,
    approved_visual_count: int | None = None,
    approved_presenter_count: int | None = None,
    approved_broll_estimate_usd: float | None = None,
    expected_duration: float | None = None,
) -> None:
    """Compare the actual plan to independent approval limits, before any cache savings."""
    if options.mode == "demo":
        return

    # Changing narration can raise the price per call even with unchanged counts.
    video_estimate = broll_estimate(options, scenes)
    estimate = presenter_estimate(options, scenes) + video_estimate
    if round(estimate, 4) > options.budget_usd:
        raise ValueError("Replanned B-roll and presenter costs exceed the project budget.")

    # Legacy jobs may only have a visual count. Rebuild missing limits from the
    # saved draft's timing, never from the new narration or a modified scene list.
    if approved_visual_count is None or approved_presenter_count is None:
        saved = build_plan(options, expected_duration or None)["scenes"]
        if approved_visual_count is None:
            approved_visual_count = len(uncovered_visuals(options, saved))
        if approved_presenter_count is None:
            approved_presenter_count = presenter_count(saved)

    if any(type(n) is not int or n < 0 for n in (approved_visual_count, approved_presenter_count)):
        raise ValueError("Invalid shot approval. Review the updated plan first.")
    # The default supporting-image path also submits paid requests.
    if len(uncovered_visuals(options, scenes)) > approved_visual_count:
        raise ValueError("Narration needs additional paid B-roll. Review the updated plan or add more uploads.")
    if presenter_count(scenes) > approved_presenter_count:
        raise ValueError("Narration needs additional paid presenter shots. Review the updated plan first.")
    if approved_broll_estimate_usd is not None:
        if (type(approved_broll_estimate_usd) not in (int, float)
                or not math.isfinite(approved_broll_estimate_usd) or approved_broll_estimate_usd < 0):
            raise ValueError("Invalid B-roll estimate approval. Review the updated plan first.")
        if video_estimate > approved_broll_estimate_usd:
            raise ValueError("The B-roll estimate exceeds the approved amount. Review the updated plan first.")
