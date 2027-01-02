"""Exercise Studio's library through the same offline workflow for two kinds of B-roll."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from contextlib import chdir
from math import cos, sin, tau
from pathlib import Path
from shutil import which
from tempfile import mkdtemp
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Each script has three ten-word beats. The last has no literal subject match.
CASES = {
    "education": (
        "The missing lanterns",
        "This sample invoice lists twelve lanterns for the spring festival. "
        "The receipt shows that only ten lanterns reached the hall. "
        "How many more should arrive before the doors open tonight?",
    ),
    "wildlife_nature": (
        "Flight at sunrise",
        "Sunrise brings a ribbon of gold to the winding river. "
        "Three birds skim the water before climbing above the reeds. "
        "Watch where they disappear as the morning light grows brighter.",
    ),
}
FALLBACK = "Closing shots"


def label(text: str, x: int | str, y: int, size: int, color: str) -> str:
    return f"drawtext=font=Sans:text='{text}':x={x}:y={y}:fontsize={size}:fontcolor=0x{color}"


def documents(root: Path) -> list[tuple[Path, str, list[str]]]:
    """Original teaching materials with an explicit sample label on every frame."""
    from pipeline.render.ffmpeg import run

    assets = []
    for name, heading, detail, number, color, subjects in [
        ("invoice", "Spring festival invoice", "Paper lanterns ordered", "12", "235388",
         ["invoice", "twelve lanterns", "spring festival"]),
        ("receipt", "Delivery receipt", "Paper lanterns at the hall", "10", "986039",
         ["receipt", "ten lanterns", "hall"]),
        ("detail", "Receipt detail", "Paper lanterns delivered", "10", "007467", ["receipt"]),
        ("balance", "What is missing?", "12 ordered    -    10 delivered", "2", "803f65", ["balance"]),
    ]:
        path = root / f"{name}.png"
        filters = [
            "drawbox=112:78:1076:404:0x0a1c2d:fill",
            "drawbox=102:68:1076:404:0xfffbf0:fill",
            f"drawbox=102:68:18:404:0x{color}:fill",
            label("SAMPLE     /     FESTIVAL SUPPLIES", 172, 116, 24, color),
            label(heading, 170, 178, 58, "18324a"),
            "drawbox=172:274:936:2:0xb9c7cb:fill",
            label(detail, 172, 338, 36, "18324a"),
            f"drawbox=918:304:190:108:0x{color}:fill",
            label(number, "(2026-text_w)/2", 331, 68, "ffffff"),
        ]
        run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=0x18324a:s=1280x720",
             "-vf", ",".join(filters), "-frames:v", "1", str(path)])
        assets.append((path, heading, subjects))
    return assets


def span(image: bytearray, y: int, left: int, right: int, color: bytes) -> None:
    left, right = max(0, left), min(1280, right)
    if 0 <= y < 720 and left < right:
        start = 3 * (1280 * y + left)
        image[start:start + 3 * (right - left)] = color * (right - left)


def river(sun: int, sky: str) -> bytearray:
    """Paint the still layers once. The renderer needs only Python and FFmpeg."""
    image = bytearray(1280 * 720 * 3)
    for y in range(720):
        ratio = y / 340 if y < 340 else (y - 340) / 380
        start, end = (sky, "ffd995") if y < 340 else ("69a69f", "19485c")
        color = bytes(round(a + (b - a) * ratio) for a, b in zip(bytes.fromhex(start), bytes.fromhex(end)))
        span(image, y, 0, 1280, color)
        if abs(y - 184) < 72:
            radius = round((72 ** 2 - (y - 184) ** 2) ** .5)
            span(image, y, sun - radius, sun + radius, b"\xff\xf2\xb9")
    for y, color in [(265, "698b8d"), (318, "326476")]:
        for x in range(1280):
            top = round(y + 25 * sin(x / 103 + y) + 9 * cos(x / 43))
            for row in range(top, 340):
                span(image, row, x, x + 1, bytes.fromhex(color))
    for y in range(340, 720):
        center = 640 + round(150 * sin((y - 340) / 67))
        width = 150 + (y - 340) * 2
        for left, right in [(0, center - width), (center + width, 1280)]:
            span(image, y, left, right, bytes.fromhex("1c5359"))
    for x in range(0, 1280, 8):
        if 204 < x < 1024:
            continue
        height = round(96 + 174 * (1 + sin(x * 5)) * abs(x - 640) / 640)
        for dy in range(height):
            left = x + int(dy * dy / 1700 * cos(x))
            span(image, 719 - dy, left, left + 1 + (height - dy) // 37, bytes.fromhex("103946"))
    return image


def flock(image: bytearray, t: float, size: int) -> None:
    """Three silhouettes rise together with offset wing beats."""
    ink = bytes.fromhex("0c2436")
    for index, (dx, dy) in enumerate([(0, 0), (-138, -62), (-248, 22)]):
        cx = round(218 + 290 * t + dx)
        cy = round(374 - 11 * t * t + dy + 4 * sin(6 * t + index))
        phase = sin(t * tau * 1.45 + index * 1.8)
        for x in range(-size, size + 1):
            u = x / size
            wing = round(size * (.48 * phase * abs(u) + .16 * sin(abs(u) * 3.14)))
            depth = round(size * (.09 + .06 * cos(u * 8)) * (1 - abs(u)))
            for y in range(cy - wing, cy - wing + depth + 1):
                span(image, y, cx + x, cx + x + 1, ink)


def footage(root: Path) -> list[tuple[Path, str, list[str]]]:
    """Locally animated stand-ins for field footage. No live wildlife or stock media."""
    assets = []
    for name, heading, subjects, sun, sky, size in [
        ("river", "Sunrise over the winding river", ["sunrise", "river", "gold"], 556, "d77856", 0),
        ("birds", "Three birds above the reeds", ["birds", "water", "reeds"], 758, "af6d63", 40),
        ("flight", "Flock in flight", ["birds"], 740, "de9171", 65),
        ("shore", "Quiet shoreline", ["shoreline"], 686, "88bbca", 0),
    ]:
        path = root / f"{name}.mp4"
        background = river(sun, sky)
        filters = ["drawbox=48:46:494:50:0x103946@0.90:fill",
                   label("RIVER STUDY     /     ANIMATED ILLUSTRATION", 66, 62, 19, "fff1ce")]
        cmd = ["ffmpeg", "-v", "error", "-f", "rawvideo", "-pixel_format", "rgb24", "-s", "1280x720",
               "-r", "30", "-i", "-", "-vf", ",".join(filters), "-an", "-c:v", "libx264",
               "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", str(path)]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE) as process:
            for frame in range(150):
                t = frame / 30
                image = background.copy()
                for i in range(56):
                    x = round(sun + (20 + i) * sin(i * 23 + t * 2))
                    span(image, 348 + 5 * i, x - 22, x + 22, bytes.fromhex("ffe2a1"))
                if size:
                    flock(image, t, size)
                process.stdin.write(image)
        if process.returncode:
            raise RuntimeError(f"Could not create {name} footage")
        assets.append((path, heading, subjects))
    return assets


def request(client: TestClient, route: str, data: dict | None = None, *, edit: bool = False) -> dict:
    method = "PATCH" if edit else ("POST" if data is not None else "GET")
    result = client.request(method, route, json=data)
    if not result.is_success:
        raise RuntimeError(f"{method} {route} failed: {result.text[:500]}")
    return result.json()


def register(client: TestClient, channel: str, source: Path, title: str, subjects: list[str], closing: bool) -> dict:
    from pipeline.render.ffmpeg import sha256

    upload = client.post("/studio/uploads/asset", content=source.read_bytes(), headers={"X-Filename": source.name})
    upload.raise_for_status()
    still = source.suffix == ".png"
    asset = request(client, "/studio/library", {
        "path": upload.json()["path"], "channel_id": channel, "title": title,
        "source": "Original local illustration", "source_type": "upload",
        "owner": "Studio test author", "license": "Original work for local testing",
        "restrictions": "Illustration only", "rights_confirmed": True, "approved": True,
        "topics": ["documents", "education"] if still else ["nature", "wildlife"],
        "depicted": subjects, "collections": [FALLBACK] if closing else ["Primary shots"],
        "action": "Compare quantities" if still else "Observe motion",
        "setting": "Festival supplies" if still else "River at dawn",
        "intent": "Summarize" if closing else "Illustrate the subject",
    })
    measured = tuple(asset[k] for k in ("width", "height", "is_still", "duration", "fps"))
    if measured != (1280, 720, still, 0 if still else 5, 0 if still else 30):
        raise ValueError(f"Inaccurate media metadata for {title}: {measured}")
    if not asset["eligible"] or asset["checksum"] != sha256(source):
        raise ValueError(f"Original failed review: {title}")
    for key in ("thumbnail_url", "proxy_url"):
        response = client.get(asset[key])
        response.raise_for_status()
        mime = "image/jpeg" if still or key == "thumbnail_url" else "video/mp4"
        if response.headers["content-type"] != mime or not response.content:
            raise ValueError(f"Missing {key} for {title}")
    return asset


def check_matches(plan: dict, items: list[dict], *, manual: bool) -> None:
    first, automatic, replacement, last = items
    expected = [first, replacement if manual else automatic, last]
    for n, (match, asset) in enumerate(zip(plan["library_matches"], expected, strict=True), 1):
        if (match["ordinal"] != n or match["asset_id"] != asset["id"]
                or match["manual"] != (manual and n == 2) or match["fallback"] != (n == 3)
                or match["checksum"] != asset["checksum"] or not match["reasons"]):
            raise ValueError(f"Unexpected shot {n} match: {match}")
    if not plan["library_id"] or [s["duration"] for s in plan["scenes"]] != [5, 5, 5]:
        raise ValueError("Expected a library selection and three five-second shots")


def approval(review: dict) -> dict:
    if not review["ready"] or any(review[key] for key in (
        "estimated_render_credits", "uncovered_visual_count", "presenter_count",
        "kling_estimate_usd", "seedance_estimate_usd",
    )):
        raise ValueError(f"Expected a fully covered free review: {review['blockers']}")
    return {"approved": True, "reviewed_plan_id": review["plan_id"], "reviewed_library_id": review["library_id"],
            "reviewed_visual_count": 0, "reviewed_presenter_count": 0, "reviewed_broll_estimate_usd": 0}


def blocked(client: TestClient, route: str, review: dict) -> str:
    response = client.post(f"{route}/generate", json=approval(review))
    if response.status_code != 409 or request(client, route)["jobs"]:
        raise ValueError(f"Expected a conflict before queueing: {response.text[:500]}")
    return response.json()["detail"]


def check_rights(client: TestClient, route: str, review: dict, asset: dict) -> dict:
    """Exercise a past expiry and an explicit revocation separately across the two cases."""
    item = f"/studio/library/{asset['id']}"
    change = {"expires_on": "2000-01-01"} if asset["is_still"] else {"rights_confirmed": False}
    updated = request(client, item, {"channel_id": asset["channel_id"], "expected_revision": asset["revision"],
                                     **change}, edit=True)
    if updated["eligible"] or not updated["issues"] or updated["rights_epoch"] <= asset["rights_epoch"]:
        raise ValueError("Rights change did not invalidate the previous grant")
    if asset["is_still"] and not any("expired" in issue.lower() for issue in updated["issues"]):
        raise ValueError("Expected an explicit expiry warning")
    conflict = blocked(client, route, review)
    restored = request(client, item, {
        "channel_id": asset["channel_id"], "expected_revision": updated["revision"],
        "expires_on": None, "rights_confirmed": True, "approved": True,
    }, edit=True)
    if not restored["eligible"] or restored["rights_epoch"] <= updated["rights_epoch"]:
        raise ValueError("Renewal must create a fresh grant")
    return {"change": change, "issues": updated["issues"], "blocked": conflict,
            "old_approval_after_renewal": blocked(client, route, review)}


def sample(path: Path, second: float) -> bytes:
    # Ignore burned-in captions; compare only the upper two thirds at quarter scale.
    seek = [] if path.suffix == ".png" else ["-ss", str(second)]
    frame = subprocess.check_output([
        "ffmpeg", "-v", "error", *seek, "-i", str(path), "-frames:v", "1",
        "-vf", "crop=1280:480:0:0,scale=320:120:flags=area,format=rgb24", "-f", "rawvideo", "-",
    ])
    if len(frame) != 320 * 120 * 3:
        raise ValueError(f"Missing frame at {second}s in {path.name}")
    return frame


def compare_frames(final: Path, plan: dict, sources: list[Path]) -> list[dict]:
    checks = []
    for shot, path in zip(plan["scenes"], sources, strict=True):
        errors, frames = [], []
        for second in (1, 4) if path.suffix == ".mp4" else (2,):
            actual, expected = sample(final, shot["start"] + second), sample(path, second)
            error = sum(abs(a - b) for a, b in zip(actual, expected)) / len(actual)
            if error > 3:
                raise ValueError(f"Shot {shot['ordinal']} does not show {path.name}: RGB error {error:.2f}")
            errors.append(round(error, 3))
            frames.append(actual)
        check = {"ordinal": shot["ordinal"], "source": path.name, "mean_rgb_errors": errors}
        if path.stem == "flight":
            # Check the sky above the river, excluding moving reflections below the horizon.
            before, after = (frame[:320 * 85 * 3:3] for frame in frames)
            changed = sum(abs(a - b) > 48 for a, b in zip(before, after))
            if changed <= 100:
                raise ValueError("The replacement clip lost the flock's motion")
            check["changed_sky_pixels"] = changed
        checks.append(check)
    return checks


def render(client: TestClient, route: str, review: dict, script: str, sources: list[Path]) -> dict:
    from pipeline.render.ffmpeg import run, sha256
    from pipeline.render.media import delivery_qc

    queued = request(client, f"{route}/generate", approval(review))
    deadline = time.monotonic() + 180
    while True:
        status = request(client, route)
        job, = status["jobs"]
        if job["id"] != queued["job_id"] or job["state"] not in {"QUEUED", "RUNNING", "COMPLETED"}:
            raise RuntimeError(job["error"] or "Unexpected Studio job")
        if job["state"] == "COMPLETED":
            break
        if time.monotonic() >= deadline:
            raise TimeoutError("Studio render exceeded three minutes")
        time.sleep(.25)

    result = job["payload_json"]["result"]
    if result["render_credits"] or status["project"]["actual_cost_usd"] or result["mode"] != "demo":
        raise ValueError("Unexpected charges or render mode")
    final = Path(result["final"])
    video, captions = client.get(f"{route}/files/video"), client.get(f"{route}/files/captions")
    video.raise_for_status()
    captions.raise_for_status()
    lines = [line for block in captions.text.strip().split("\n\n") for line in block.splitlines()[2:]]
    if video.content != final.read_bytes() or " ".join(lines) != script:
        raise ValueError("Downloaded video or caption mismatch")
    plan = request(client, f"{route}/files/plan")
    if (plan["plan_id"], plan["library_id"], plan["script"]) != (review["plan_id"], review["library_id"], script):
        raise ValueError("Delivery changed the reviewed plan")
    history, = status["renders"]
    qc_log = history["qc_json"]
    if (plan["library_matches"] != job["payload_json"]["approved_library_matches"]
            or plan["library_matches"] != qc_log["library_matches"]
            or qc_log["source_quality"]["state"] != "native"):
        raise ValueError("Expected approved, native-resolution media in the export and render history")
    qc = delivery_qc(final, 1280, 720, 15, tolerance=1 / 30)
    run(["ffmpeg", "-v", "error", "-xerror", "-i", str(final), "-f", "null", "-"])
    return {"final": str(final), "sha256": sha256(final), "delivery": qc,
            "captions": str(final.parent / "captions" / "captions.srt"),
            "production_plan": str(final.parent / "production-plan.json"),
            "library_id": plan["library_id"], "matches": plan["library_matches"],
            "render_credits": result["render_credits"], "actual_cost_usd": status["project"]["actual_cost_usd"],
            "frames": compare_frames(final, plan, sources)}


def verify_case(client: TestClient, root: Path, niche: str) -> dict:
    title, script = CASES[niche]
    print(f"Reviewing {title}", flush=True)
    channel = request(client, "/channels", {"name": title, "niche": niche, "production_mode": "documentary_explainer",
                                             "aspect_ratio": "16:9", "resolution": "720p"})
    fixtures = documents(root) if niche == "education" else footage(root)
    items = [register(client, channel["id"], *fixture, closing=i == 3) for i, fixture in enumerate(fixtures)]
    draft = {"name": title, "channel_id": channel["id"], "script": script, "mode": "demo",
             "layout": "voiceover_only", "words_per_minute": 120, "scene_seconds": 5,
             "transition_style": "cut", "caption_size": 16, "use_library": True}
    missing = request(client, "/studio/plan", draft)
    if missing["ready"] or not missing["blockers"] or missing["library_matches"][2]["asset_id"]:
        raise ValueError("An unmatched shot must require a replacement or explicit fallback")
    draft.update(fallback_collection=FALLBACK)
    initial = request(client, "/studio/plan", draft)
    check_matches(initial, items, manual=False)
    draft.update(library_plan_id=initial["plan_id"], library_choices={2: items[2]["id"]})
    saved = request(client, "/studio/productions", draft)
    route = f"/studio/productions/{saved['project']['id']}"
    review = saved["review"]
    check_matches(review, items, manual=True)
    exported = request(client, f"{route}/files/plan")
    check_matches(exported, items, manual=True)
    if exported["library_id"] != review["library_id"]:
        raise ValueError("The draft export lost the reviewed selection")
    stale = blocked(client, route, initial)
    rights = check_rights(client, route, review, items[2])
    fresh = request(client, f"{route}/review")
    check_matches(fresh, items, manual=True)
    if fresh["library_id"] == review["library_id"]:
        raise ValueError("Renewal failed to invalidate the stale approval")
    print(f"Rendering {title}", flush=True)
    delivery = render(client, route, fresh, script, [fixtures[i][0] for i in (0, 2, 3)])
    return {"title": title, "unmatched": missing["blockers"],
            "automatic": [m["title"] for m in initial["library_matches"]],
            "stale_selection_blocked": stale, "rights": rights, **delivery}


def review_sheet(cases: dict, output: Path) -> None:
    """Six actual delivery frames. Each row follows the same selection workflow."""
    from pipeline.render.ffmpeg import run

    inputs, filters = [], []
    for row, case in enumerate(cases.values()):
        for col, action in enumerate(("Automatic match", "Manual replacement", "Collection fallback")):
            index = 3 * row + col
            second = col * 5 + 2.5
            inputs.extend(["-ss", str(second), "-i", case["final"]])
            caption = label(f"0{col + 1}    {action}    /    {second:.1f}s", 20, 18, 21, "97e4db")
            filters.append(f"[{index}:v]scale=576:324,pad=576:380:0:56:0x0b2030,{caption}[f{index}]")
    filters.extend(["[f0][f1][f2]hstack=inputs=3[top]", "[f3][f4][f5]hstack=inputs=3[bottom]",
                    "[top][bottom]vstack"])
    run(["ffmpeg", "-v", "error", *inputs, "-filter_complex", ";".join(filters), "-frames:v", "1", str(output)])


def main() -> None:
    # Import the application only after isolating the database, filesystem and settings.
    workspace = Path(os.environ.get("AIVATAR_WORKSPACE", ROOT / "workspace")).resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    root = Path(mkdtemp(prefix="m4-studio-", dir=workspace))
    print(root, flush=True)
    env = {k: os.environ[k] for k in ("HOME", "PATH", "TMPDIR", "LANG", "SYSTEMROOT") if k in os.environ}
    # Some bundled FFmpeg builds look for fonts under their original build prefix.
    for executable in ("ffmpeg", "fc-match"):
        binary = which(executable)
        if binary:
            fonts = Path(binary).parent.parent / "etc" / "fonts" / "fonts.conf"
            if fonts.is_file():
                env["FONTCONFIG_FILE"] = str(fonts)
                break
    env.update(AIVATAR_DATABASE_URL=f"sqlite:///{root / 'acceptance.db'}", AIVATAR_WORKSPACE=str(root),
               AIVATAR_AUTH_MODE="local")
    with (
        chdir(root), patch.dict(os.environ, env, clear=True),
        patch("socket.getaddrinfo", side_effect=RuntimeError("Offline verification")) as lookup,
        patch("socket.socket.connect", side_effect=RuntimeError("Offline verification")) as connection,
    ):
        from pipeline.api.main import app

        with TestClient(app) as client:
            cases = {niche: verify_case(client, root, niche) for niche in CASES}
        sheet = root / "review.png"
        review_sheet(cases, sheet)
        lookup.assert_not_called()
        connection.assert_not_called()
    report = {"status": "passed", "mode": "demo", "cases": cases, "contact_sheet": str(sheet),
              "scope": "Original sample documents, animated stand-ins for field footage and a test tone. No live providers."}
    evidence = root / "evidence.json"
    evidence.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(evidence)


if __name__ == "__main__":
    main()
