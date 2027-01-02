"""Offline, explainable matching against the reviewed shot and catalog metadata."""
from __future__ import annotations

import re
from functools import lru_cache


TOPICS = ("nature", "wildlife", "people", "office", "documents", "technology", "tools",
          "machinery", "products", "travel", "history", "science", "education")

# Source priority breaks ties between comparable subjects. A more precise subject
# or a fresh take can outweigh the source bonus. Never infer clearance from it.
_SOURCES = {
    "upload": (10, "Approved upload"), "stock": (8, "Licensed stock"),
    "archive": (6, "Approved archive"), "reusable": (4, "Reusable clip"),
    "graphic": (4, "Graphic"), "generated_still": (2, "Generated still"),
    "generated_motion": (0, "Generated motion"),
}

# Use whole words and conservative English equivalents. A receipt and an invoice
# are both documents, but only an invoice can stand in for a bill.
_EQUIVALENTS = (
    "document paperwork doc pdf", "contract agreement", "permit licence license",
    "invoice bill", "ledger register logbook",
    "handwritten handwriting longhand", "signature signed signing",
    "wildlife animal fauna", "bird avian", "gull seagull", "wolf wolves",
    "forest woodland", "marsh wetland", "shore shoreline coast coastline",
    "river riverbank", "ocean sea", "harbor harbour", "sunrise dawn",
    "swim swims swimming swam swum", "fly flying flew flight", "glide gliding glided",
    "dive diving dived", "skim skimming skimmed", "soar soaring soared",
    "sweep sweeping swept", "run running ran", "walk walking walked",
    "inspect inspecting inspected inspection", "compare comparing comparison compared",
    "review reviewing reviewed", "explain explaining explained explanation",
    "demonstrate demonstration demonstrating", "evidence proof", "illustrate illustration",
    "person people human", "machine machinery", "history historical historic archival",
)
_ALIASES = {term: group.split()[0] for group in _EQUIVALENTS for term in group.split()}
_DOCUMENTS = set("contract permit invoice receipt ledger postcard letter manuscript certificate "
                 "report form statement newspaper article filing map".split())
_BIRDS = set("gull heron eagle owl hawk falcon penguin duck dove shorebird songbird seabird "
             "waterbird hummingbird kingfisher pelican".split())
_ANIMALS = _BIRDS | set("otter turtle fox wolf bear whale dolphin shark seal fish frog crab "
                         "lion tiger elephant deer rabbit bat snake lizard bee butterfly".split())
_PLACES = set("river shore forest marsh ocean harbor lake stream reef mountain beach island city "
              "street school office factory village desert park bridge".split())
_MODIFIERS = set("bright dark new old tiny small large big beautiful thin long short red green blue "
                 "yellow black white gold golden brown gray grey".split())
_IGNORE = set("""
    a an and as at be before behind beside between by can do does did each for from had has have
    he her here him his how i if in into is it its just like may more near no of on one or our out
    over she so some than that the their them then there these they this those through to two under
    up us was we were what when where which while who why will with without would you your
    about above across after along around down first next now should still toward very
    background camera clear clip close context detail effect follow footage frame hold keep light
    look make movement natural original scene see shot show source subject take time use video view
    viewer visible visual watch whole cinematic documentary lighting zoom wide angle pan image
    photograph photo real slow motion example observe narrated behavior described
""".split())
_WORD = re.compile(r"[^\W_]+")


def _normalize(word: str) -> str:
    if word in _ALIASES:
        return _ALIASES[word]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is", "news", "species")):
        if word.endswith("ies"):
            word = word[:-3] + "y"
        elif word.endswith(("ches", "shes", "sses", "xes")):
            word = word[:-2]
        else:
            word = word[:-1]
    return _ALIASES.get(word, word)


def _words(text: str) -> frozenset[str]:
    text = text.casefold()
    text = re.sub(r"\bpost[ _-]cards?\b", "postcard", text)
    text = re.sub(r"\bsea[ _-]gulls?\b", "seagull", text)
    text = re.sub(r"\baccount[ _-]books?\b", "ledger", text)
    # Keep M3's non-animal senses separate from species names.
    text = re.sub(r"\b(wax|rubber|plastic) seals?\b", r"\1seal", text)
    text = re.sub(r"\b(cricket|baseball|softball) bats?\b", r"\1bat", text)
    return frozenset(_normalize(word) for word in _WORD.findall(text))


@lru_cache(maxsize=4096)
def _terms(text: str) -> frozenset[str]:
    return frozenset(word for word in _words(text) if len(word) > 1 and not word.isdecimal()) - _IGNORE


_BROAD = _terms(" ".join(TOPICS))


def _focus(subject: frozenset[str], category: str | None) -> frozenset[str]:
    """Exclude incidental props, descriptions and places from the admission test."""
    for group in (_DOCUMENTS, _ANIMALS, {"bird", "document"}, {"wildlife"}):
        if named := subject & group:
            return named
    core = subject - _MODIFIERS
    if category == "locations" and core & _PLACES:
        return core & _PLACES
    if category in {"people", "tools", "interfaces", "product"}:
        return core - _BROAD - _PLACES or core - _BROAD or core
    return core - _BROAD or core


def _depicted(item: dict) -> frozenset[str]:
    return _terms(" ".join([item.get("title", ""), *item.get("depicted", [])]))


def _categories(words: frozenset[str]) -> set[str]:
    """Generalize catalog descriptions only, never broaden a specific request."""
    categories = set()
    if words & _DOCUMENTS:
        categories.add("document")
    if words & _BIRDS:
        categories.add("bird")
    if words & _ANIMALS or "bird" in words:
        categories.add("wildlife")
    return categories


def matches_search(item: dict, q: str) -> bool:
    """Catalog search includes provenance and collections, even for unapproved items."""
    if not q.strip():
        return True
    fields = ("title", "action", "setting", "intent", "source", "source_type",
              "owner", "license", "restrictions")
    values = [item.get(field) or "" for field in fields]
    for field in ("depicted", "topics", "collections"):
        values.extend(item.get(field, []))
    text = " ".join(values).casefold()
    if all(part in text for part in q.casefold().split()):
        return True
    query = _words(q)
    return bool(query) and query <= _words(text) | _categories(_depicted(item))


def rank_assets(shot: dict, items: list[dict], *, fallback_collection: str | None = None,
                used_ids: set[str] | None = None) -> list[dict]:
    """Rank eligible items by what they depict, then supporting editorial cues.

    The reviewed subject supersedes narration. Direction boilerplate, rights text,
    collection names and negative prompt terms cannot establish a subject match.
    """
    subject = _terms(shot.get("subject") or shot.get("narration") or "")
    focus = _focus(subject, shot.get("category"))
    cues = {field: _terms(shot.get(field) or "") for field in ("action", "setting", "intent")}
    collection = (fallback_collection or "").strip().casefold()
    used_ids = used_ids or set()
    used_files = {item["checksum"] for item in items if item.get("id") in used_ids and item.get("checksum")}
    results = []
    for item in items:
        if item.get("eligible") is not True:
            continue
        asset_id = item["id"]
        depicted = _depicted(item)
        topics = _terms(" ".join(item.get("topics", [])))
        subjects = depicted | topics | _categories(depicted)
        priority, source = _SOURCES.get(item.get("source_type"), (0, "Library item"))
        fallback = not (focus & subjects)
        if fallback:
            if not collection or not any(c.strip().casefold() == collection for c in item.get("collections", [])):
                continue
            score = 12
            reasons = ["Selected fallback collection"]
        else:
            shared = subject & subjects
            reasons = ["Subject matches " + ", ".join(sorted(shared)[:4])]
            score = 40 + 10 * min(3, len(shared) - 1)
            for field, weight in (("action", 8), ("setting", 6), ("intent", 4)):
                terms = _terms(item.get(field) or "")
                # M3 often leaves the specific behavior or place in the sentence.
                matches = terms & (cues[field] | subject)
                if matches:
                    reasons.append(f"{field.title()} matches " + ", ".join(sorted(matches)[:3]))
                    score += weight
        reasons.append(source)
        if asset_id in used_ids or item.get("checksum") in used_files:
            reasons.append("Already used in this plan")
            score -= 12
        results.append({"id": asset_id, "score": score + priority, "reasons": reasons, "fallback": fallback})
    return sorted(results, key=lambda row: (row["fallback"], -row["score"], row["id"]))
