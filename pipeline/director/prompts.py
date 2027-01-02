"""Compile a reviewed shot into separate visual and talking-head instructions."""
import re

from pipeline.director.direction import default_exclusions


def _prompt(parts: list[str], limit: int) -> str:
    """Keep short instructions intact and share remaining space among long edits."""
    lines = []
    for part in parts:
        line = " ".join(part.replace("\x00", " ").split())
        if line:
            lines.append(line if line.endswith((".", "!", "?", "…", "。", "！", "？")) else line + ".")
    remaining = limit - (len(lines) - 1)  # spaces between instructions
    for index, i in enumerate(sorted(range(len(lines)), key=lambda i: len(lines[i]))):
        allowance = remaining // (len(lines) - index)
        if len(lines[i]) > allowance:
            prefix = lines[i][:allowance - 1]
            space = prefix.rfind(" ")
            lines[i] = (prefix[:space] if space > allowance // 2 else prefix) + "…"
        remaining -= len(lines[i])
    return " ".join(lines)


def _constraints(shot: dict) -> list[str]:
    show = shot.get("must_show", "")
    avoid = shot.get("must_avoid", "")
    # Keep caption and source-label safeguards even when exclusions are edited.
    defaults = default_exclusions(shot.get("source_preference", "generated"))
    parts = [f"Must show: {show}" if show else "", defaults]
    if avoid and avoid != defaults:
        negative = re.match(r"^(?:avoid|exclude|no|never|do not|don't)\b", avoid, re.I)
        parts.append(avoid if negative else f"Avoid {avoid}")
    return parts


def _framing(shot: dict, *, inset: bool = False) -> str:
    framing = "Keep the face centered and gestures small." if inset else shot.get("framing", "")
    ratio = shot.get("aspect_ratio")
    if ratio and ratio not in framing[:50]:
        return f"{ratio} frame. {framing}"
    return framing


def visual_prompt(shot: dict, style: str) -> str:
    """Send the reviewed visual instructions without appending the script or provider metadata."""
    # Give audience and consistency separate space even when the channel style is long.
    channel = re.split(r"\. (?=Audience: |Keep consistent: )", style, maxsplit=2)
    parts = [
        f"Subject: {shot['subject']}", shot["action"], f"Setting: {shot['setting']}",
        f"View: {shot['camera']}", f"Motion: {shot['motion'].replace('_', ' ')}", _framing(shot),
        shot["intent"], *channel, *_constraints(shot), shot["factual_accuracy"],
    ]
    # The compositor supplies the presenter as a separate layer.
    if shot["type"] == "PIP":
        parts.append("Leave the lower right unobstructed. Do not draw an inset or presenter.")
    elif shot["type"] == "SPLIT":
        parts.append("Center the subject for cropping. Do not draw a divider or presenter.")
    # Stay below the LTX worker's 4,000-character cut and keep one compact
    # prompt for the image and video adapters, including provider suffixes.
    return _prompt(parts, 1800)


_DELIVERY = {
    "establish": "Begin with an attentive expression and direct eye contact.",
    "interpret": "Use a slight change in expression to emphasize the explanation.",
    "return": "Resume eye contact with a small nod as the emphasis shifts.",
    "conclude": "Let the gesture settle and hold eye contact through the last word.",
}


def presenter_prompt(shot: dict, scene_type: str, character: list[str], motion: str) -> str:
    """Deliver the host role without reenacting the supporting shot."""
    parts = [*character, motion]
    delivery = _DELIVERY.get(shot["role"], "")
    if scene_type == "PRESENTER" and shot.get("type", scene_type) == "PRESENTER":
        parts.extend([shot.get("action") or delivery, shot.get("setting", ""), shot.get("camera", ""),
                      _framing(shot), f"Camera movement: {shot.get('motion', 'static').replace('_', ' ')}",
                      *_constraints(shot)])
    else:
        # SPLIT and PIP store the visual layer's action, setting and lens in these fields.
        parts.extend([delivery, _framing(shot, inset=True)])
    parts.extend([
        "Preserve the same face, hair, clothing, framing and identity across scenes.",
        "Keep the mouth aligned to the supplied speech audio.",
        "One presenter only. No text, overlays, facial distortion or extra limbs.",
    ])
    return _prompt(parts, 1500)
