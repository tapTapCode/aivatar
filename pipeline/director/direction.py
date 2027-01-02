"""Local editorial suggestions. A preferred source never authorizes or acquires media."""
from __future__ import annotations

import re
from dataclasses import dataclass


# Match explicit media before incidental subjects, e.g. a map of a city or a
# recording of a chart editor. Word boundaries keep "app" out of "apple".
_CUES = {
    "interfaces": r"interfaces?|ui|apps?|software|menus?|screens?|screenshots?|dashboards?|buttons?|"
                  r"toolbars?|tabs?|drop[- ]?downs?|browsers?|websites?|cursor|click|checkbox|settings panel|"
                  r"notifications?|email alerts?|direct messages?",
    "historical_material": r"archives?|archival|historical|historic|newsreels?|period (?:map|photo|footage)|"
                           r"(?:in|from|during|circa|dated) 1\d{3}|ancient|medieval|centur(?:y|ies)|"
                           r"artifacts?|artefacts?|antiquity|wartime|(?:1[0-9]|20)\d0s",
    "documents": r"documents?|reports?|contracts?|letters?|postcards?|forms?(?! (?:an?|the|when|into)\b)|"
                 r"records (?:show|reveal)|receipts?|invoices?|statements?|filings?|newspapers?|articles?|"
                 r"papers?|pages?|manuscripts?|quotes?|quotations?|maps?|certificates?|pdfs?",
    "charts": r"charts?|graphs?|plots?|data tables?|statistics?|datasets?|data points?|percent(?:age)?s?|"
              r"trends?|histograms?|diagrams?|\d+(?:\.\d+)?\s*[%％٪]|"
              r"\d+(?:\.\d+)?(?: [\w-]+){0,8} (?:comparison|compared|versus)",
    "product": r"products?|prototypes?|packages?|packaging|unbox(?:ing)?|devices?|gadgets?|"
               r"smartphones?|headphones?|laptops?|chargers?|wearables?|batter(?:y|ies)",
    "objects": r"(?:wax|rubber|plastic) seals?|(?:cricket|baseball|softball) bats?",
    "wildlife": r"wildlife|animals?|species|predators?|prey|herds?|flocks?|mammals?|reptiles?|insects?|"
                r"(?:shore|song|water|sea|humming)?birds?|(?:sea)?gulls?|herons?|eagles?|owls?|hawks?|"
                r"falcons?|penguins?|ducks?|fish|sharks?|whales?|dolphins?|turtles?|crabs?|seals?|sea lions?|"
                r"frogs?|bees?|butterfl(?:y|ies)|wolves|wolf|fox(?:es)?|lions?|tigers?|bears?|elephants?|"
                r"deer|otters?|bats?|rabbits?|snakes?|lizards?|nest(?:s|ing)?",
    "tools": r"tools?|equipment|machin(?:e|es|ery)|hammers?|screwdrivers?|wrenches?|scissors|knives|knife|"
             r"microscopes?|telescopes?|calipers?|thermometers?|sensors?|(?:power|hand|cordless) drills?",
    "processes": r"process(?:es)?|steps?|stages?|sequences?|workflows?|cycles?|assembly|transformation|"
                 r"mix(?:es|ing)?|stir(?:s|ring)?|pour(?:s|ing)?|heat(?:s|ing)?|cool(?:s|ing)?|"
                 r"melt(?:s|ing)?|evaporat\w*|condens\w*|ferment\w*|photosynthesis|germinat\w*|first .{1,100} then",
    "people": r"people|persons?|humans?|crowds?|famil(?:y|ies)|children|adults?|women|woman|men|man|"
              r"teams?|workers?|staff|customers?|residents?|visitors?|neighbors?|farmers?|artists?|students?|"
              r"teachers?|engineers?|scientists?|researchers?|doctors?|nurses?|chefs?|drivers?|interviews?|portraits?",
    "locations": r"locations?|places?|landscapes?|towns?|cit(?:y|ies)|villages?|streets?|marketplaces?|buildings?|"
                 r"offices?|factories|factory|schools?|bridges?|harbou?rs?|ports?|coasts?|forests?|mountains?|"
                 r"rivers?|lakes?|valleys?|islands?|beaches|beach|deserts?|oceans?|reefs?|parks?|countryside",
}
# Polysemous terms should not override a more concrete subject in the same
# shot, e.g. a researcher records an otter or students join a fire drill.
_SECONDARY = {
    "interfaces": r"tap|swipe|drag|settings",
    "historical_material": r"history",
    "documents": r"records?",
    "charts": r"figures|table of|tables? (?:shows?|compares?|lists?)|"
              r"\d[\d,]* (?:orders|returns|sales|shipments|transactions|subscriptions|visits|impressions)",
    "locations": r"wetlands?|marshes|marsh|ponds?|shorelines?|riverbanks?|estuaries|estuary|"
                 r"(?:near|among|through|between|beside) (?:the )?reeds|(?:up|down)stream|"
                 r"(?:follow|trace|watch) (?:the )?(?:wake|ripples)",
    "tools": r"brush(?:es)?|instruments?|rulers?|drills?(?! down)",
    "objects": r"objects?|bottles?|vases?|coins?|beads?|cubes?|spheres?|bowls?|jars?",
}
_PATTERNS = [
    (name, re.compile(rf"\b(?:{terms})(?!\w)", re.I))
    for cues in (_CUES, _SECONDARY) for name, terms in cues.items()
]


def _match(text: str) -> tuple[str, re.Match | None]:
    for category, pattern in _PATTERNS:
        if cue := pattern.search(text):
            return category, cue
    return "objects", None


def classify_subject(text: str) -> str:
    """Return the strongest explicit visual cue, defaulting to an object study."""
    return _match(text)[0]


@dataclass(frozen=True)
class _Coverage:
    source: str
    setting: str
    action: str
    shots: tuple[tuple[str, str], ...]
    show: str
    accuracy: str


_COVERAGE = {
    "people": _Coverage(
        "stock", "The activity's real surroundings, with the background held soft.",
        "Follow one gesture through its effect on the interaction.",
        (("Eye-level medium view", "static"), ("Three-quarter view at eye level", "slow_push_in")),
        "Keep the participant and the relevant gesture together.",
        "Use cleared likenesses. Never imply an unrelated person is the speaker or subject.",
    ),
    "locations": _Coverage(
        "stock", "The named place at the stated time of day, with a clear horizon.",
        "Reveal the relationship between a foreground landmark and its surroundings.",
        (("Wide establishing view", "pan_right"), ("Ground-level view along a sightline", "slow_pull_out")),
        "Retain a recognizable geographic reference and a sense of scale.",
        "Verify the location and season. Do not substitute an unrelated landmark.",
    ),
    "wildlife": _Coverage(
        "stock", "The species' documented habitat with space for natural movement.",
        "Observe the narrated behavior without staging contact or distress.",
        (("Long lens at subject height", "static"), ("Wide habitat view from a distance", "slow_push_in")),
        "Keep the animal's identifying features and habitat visible.",
        "Verify species, range and observed behavior. Disclose any reconstruction.",
    ),
    "tools": _Coverage(
        "generated", "An uncluttered work surface with a clear line to the point of contact.",
        "Show how the tool is positioned and hold on the result of its use.",
        (("Overhead view of the working area", "static"), ("Side detail of the working end", "slow_push_in")),
        "Preserve the working end, its orientation and the material being handled.",
        "Check tool geometry and safe technique against a reference.",
    ),
    "processes": _Coverage(
        "generated", "One consistent workspace or environment across the change.",
        "Follow one input through the described step and pause on the resulting state.",
        (("Fixed view across the stages", "static"), ("Close view of the changing material", "slow_pull_out")),
        "Make the starting state, transition and result distinguishable.",
        "Preserve the order of operations. Disclose time compression and simplified models.",
    ),
    "documents": _Coverage(
        "upload", "A flat, evenly lit view of the cleared source page.",
        "Hold the whole page and isolate the referenced passage without altering it.",
        (("Straight-on page view", "static"), ("Full page with a detail inset", "static")),
        "Keep the original passage and source context visible. Mask private details.",
        "Verify exact wording and attribution against the supplied original. Never synthesize a record.",
    ),
    "charts": _Coverage(
        "graphic", "A neutral plotting area with room for the original scale and legend.",
        "Hold the axes fixed and emphasize only the comparison supported by the data.",
        (("Straight-on chart overview", "static"), ("Full plot with an inset for the comparison", "static")),
        "Retain the baseline, units, time range and relevant series.",
        "Use verified values and scales only. Leave missing values out and retain uncertainty.",
    ),
    "interfaces": _Coverage(
        "screen_recording", "A clean recording of the relevant app version with private data hidden.",
        "Follow the control from its initial state through the interaction to its result.",
        (("Full application window", "static"), ("Fixed crop including the control and its output", "static")),
        "Keep the pointer or touch target and resulting state visible together.",
        "Verify the actual controls and behavior. Never invent a screen or successful outcome.",
    ),
    "product": _Coverage(
        "upload", "An uncluttered surface with consistent lighting on the actual item.",
        "Show the whole product before isolating the feature described in the narration.",
        (("Three-quarter product view", "slow_push_in"), ("Profile detail revealing the whole item", "slow_pull_out")),
        "Keep the item's proportions and the referenced feature recognizable.",
        "Verify the exact model and appearance. Do not invent performance or imply endorsement.",
    ),
    "historical_material": _Coverage(
        "archive", "A cleared archival source from the period and place under discussion.",
        "Hold the source intact and draw attention to a documented period detail.",
        (("Straight-on archival overview", "static"), ("Original frame with a detail inset", "static")),
        "Keep the source boundaries and relevant period details visible.",
        "Verify date, location and provenance. Label reconstructions and exclude anachronisms.",
    ),
    "objects": _Coverage(
        "generated", "A quiet background with side lighting to separate form and texture.",
        "Reveal the defining detail and its relationship to the whole subject.",
        (("Three-quarter study of the whole form", "slow_push_in"), ("Close detail widening to context", "slow_pull_out")),
        "Preserve the described shape, relative size and distinguishing detail.",
        "Keep the illustration consistent with the description. Do not present it as evidence.",
    ),
}

_WATERSIDE = _Coverage(
    "stock", "An unobstructed view across the water in the light described by the narration.",
    "Follow the surface movement and hold on its effect against the shoreline.",
    (("Low view across the surface", "static"), ("Wide shoreline view", "pan_right")),
    "Keep a fixed reference on the bank and show the direction of movement.",
    "Verify the habitat and season. Do not imply a particular animal caused a disturbance without evidence.",
)

# When a claim has no concrete subject, avoid inventing a physical prop or
# implying that an illustration is documentary evidence.
_CONCEPT = _Coverage(
    "graphic", "A plain field with one distinct shape per element in the explanation.",
    "Reveal each element as it is mentioned, then hold on their relationship.",
    (("Flat diagram overview", "static"), ("Detail widening to the full relationship", "slow_pull_out")),
    "Keep the elements visually distinct. Connect only those explicitly linked in the narration.",
    "Use a conceptual illustration. Do not imply measured quantities or unverified causation.",
)

_INTENT = {
    "hook": "Open on the detail that raises the question.",
    "claim": "Isolate the point the viewer will need to evaluate.",
    "explanation": "Make the relationship behind the explanation visible.",
    "evidence": "Give the viewer time to inspect the supporting source.",
    "example": "Make the example concrete through one observable detail.",
    "transition": "Carry a visual reference across the change of topic.",
    "conclusion": "Return to the detail that supports the takeaway.",
    "context": "Establish the subject and its surroundings before moving closer.",
}
_HOST = {
    "establish": ("Introduce the subject directly to the viewer.", "Eye-level medium shot"),
    "interpret": ("Explain the significance of the preceding detail.", "Eye-level medium close-up"),
    "return": ("Resume eye contact and connect the last visual to the next point.", "Matching medium shot"),
    "conclude": ("Deliver the takeaway and hold eye contact through the final pause.", "Steady close-up"),
}
_FRAMING = {
    "16:9": "Use the horizontal thirds and leave look room beside the focal point.",
    "9:16": "Center the action in a vertical column clear of the top and bottom controls.",
    "4:5": "Keep the action inside the central portrait crop with room at both sides.",
    "1:1": "Balance the focal point in the square with equal margins on all sides.",
}


_LEAD = re.compile(r"^(?:for example|for instance|next|then|now|finally|in conclusion),?\s+", re.I)
_PLACE = re.compile(
    rf"\b(?:at|in|beside|across|through|along|near|over|under|around|toward|outside|inside) "
    rf"(?:[\w'-]+ ){{0,3}}(?:{_CUES['locations']})\b", re.I,
)


def _subject(narration: str, context: str) -> tuple[str, str, bool]:
    """Recover a cue lost at a timed cut. Keep excerpts short even for very long beats."""
    line = " ".join(narration.split())
    beat = " ".join(context.split())
    category, cue = _match(line)
    # A trailing location is often incidental to the actual subject of a beat.
    if beat and beat != line and (not cue or _PLACE.match(line)):
        beat_category, beat_cue = _match(beat)
        if beat_cue or len(line.split()) < 4:
            line, category, cue = beat, beat_category, beat_cue
    if not line:
        raise ValueError("Shot direction requires narration or beat context")
    if len(line) > 180:
        start = max(0, cue.start() - 72) if cue else 0
        start = min(start, len(line) - 180)
        line = ("…" if start else "") + line[start:start + 180].strip() + ("…" if start + 180 < len(line) else "")
    return _LEAD.sub("", line) or line, category, cue is not None


def default_exclusions(source: str) -> str:
    """Leave captions to the compositor without erasing genuine source labels."""
    if source in {"screen_recording", "archive", "graphic", "upload"}:
        return "No added embedded text, logos, captions or watermarks. Preserve original source labels."
    return "No embedded text, logos, captions or watermarks. Do not add unrelated subjects."


def direct_shot(narration: str, *, context: str, beat_kind: str, role: str,
                aspect_ratio: str, ordinal: int) -> dict[str, str]:
    """Plan one shot without rewriting the spoken text or selecting a provider."""
    subject, category, concrete = _subject(narration, context)
    coverage = _COVERAGE[category]
    if category == "locations" and re.search(r"\b(?:ripples?|wake|current|waves?)\b", subject, re.I):
        coverage = _WATERSIDE
    if not concrete and beat_kind in {"claim", "explanation", "evidence"}:
        coverage = _CONCEPT
    framing = _FRAMING[aspect_ratio]
    if role == "demonstrate":
        source, setting, action, show = coverage.source, coverage.setting, coverage.action, coverage.show
        camera, motion = coverage.shots[(ordinal - 1) % len(coverage.shots)]
        if category == "wildlife" and re.search(r"\b(?:flippers|wings)\b", subject, re.I):
            # A side profile hides the far limb during a stroke. Override off-centre
            # composition for paired motion, including narrow portrait deliveries.
            camera, motion = "Head-on, eye-level wide shot, looking straight at the animal", "static"
            framing = "Center the entire animal, leaving clear space beyond both fully extended tips."
            show = "Keep both sides of the movement visible together from start to finish."
        if source in {"stock", "generated"} and (place := _PLACE.search(subject)):
            setting = f"Frame the scene {place[0]}. {setting}"
    else:
        action, camera = _HOST[role]
        source, motion = "presenter", "static"
        setting = "Use the approved presenter setting with matching light and eyeline."
        show = "Keep the presenter's face and natural gestures clear of overlays."
    return {
        "intent": _INTENT[beat_kind], "subject": subject, "category": category,
        "setting": setting, "action": action, "camera": camera, "motion": motion,
        "framing": f"{aspect_ratio} frame. {framing} Leave the caption area clear.",
        "source_preference": source, "must_show": show,
        "must_avoid": default_exclusions(source),
        "factual_accuracy": f"{coverage.accuracy} Never invent quotations, figures or historical sources.",
    }
