"""Review six Studio drafts and render one through the local demo queue, entirely offline."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from contextlib import chdir
from pathlib import Path
from tempfile import mkdtemp
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Niche, frame, host target, expected B-roll categories and original test narration.
CASES = [
    ("technology", "16:9", .6, {"interfaces"},
     "Why let routine email alerts bury messages from your closest teammates? "
     "Open the settings panel and switch off email alerts for project updates. "
     "Now direct messages can still reach you without those extra project emails."),
    ("history", "4:5", 0, {"historical_material", "documents"},
     "Which detail links these archival photographs of the old ticket office? "
     "Compare the lettering on the station sign with this handwritten postcard. "
     "The date on the document gives us a starting point for comparison."),
    ("business_finance", "1:1", .5, {"people", "charts"},
     "How many orders did our little shop really keep this month? "
     "For example, ten customers returned one purchase each after the spring holiday. "
     "The chart shows 120 orders and ten returns for the same month. "
     "This means 110 orders remained after the shop processed all those returns. "
     "However, last month ended with 112 orders after all returns were counted. "
     "In short, the shop kept two fewer orders than it did last month."),
    ("wildlife_nature", "9:16", 0, {"wildlife", "locations"},
     "Why do ripples appear near the reeds just before sunrise? "
     "Watch the otter surface beside the bank and turn downstream. "
     "Follow the wake to see where this swimmer disappears again."),
    ("travel", "16:9", 0, {"product", "locations"},
     "What fits inside a tiny bag for a weekend away? "
     "Pack headphones for the long train ride along the coast. "
     "Then follow the river from the station to the harbor."),
    ("education", "4:5", 0, {"objects", "tools", "processes"},
     "What happens to a cube of ice in warm water? "
     "Use a thermometer to check the water temperature before adding ice. "
     "Watch the melting process until only a tiny sliver remains."),
]
EDIT = {"ordinal": 2, "subject": "Illustrative notification settings panel",
        "action": "Switch Email alerts off and leave Direct messages on."}
DIRECTION = ("role", "beat_kind", "category", "intent", "subject", "setting", "action", "camera",
             "motion", "framing", "source_preference", "must_show", "must_avoid", "factual_accuracy",
             "visual_prompt")


def request(client: TestClient, route: str, data: dict | None = None) -> dict:
    response = client.get(route) if data is None else client.post(route, json=data)
    if not response.is_success:
        raise RuntimeError(f"{route} failed: {response.text[:500]}")
    return response.json()


def check_plan(plan: dict, script: str, ratio: str, expected: set[str]) -> None:
    """Check the public contract independently of the planner implementation."""
    beats, shots = plan["beats"], plan["scenes"]
    if not isinstance(plan["plan_id"], str) or not plan["plan_id"]:
        raise ValueError("Missing plan identity")
    if " ".join(b["text"] for b in beats) != script or " ".join(s["narration"] for s in shots) != script:
        raise ValueError("Narration lost, duplicated or rewritten")
    if [b["id"] for b in beats] != list(range(1, len(beats) + 1)) or not all(b["kind"] for b in beats):
        raise ValueError("Expected ordered, classified beats")
    for beat in beats:
        linked = [s for s in shots if beat["id"] in s["beat_ids"]]
        if not linked or [s["ordinal"] for s in linked] != beat["shot_ordinals"] or (
                {s["role"] for s in linked} != set(beat["roles"])):
            raise ValueError(f"Invalid shot or role references for beat {beat['id']}")
    end = 0
    for index, shot in enumerate(shots, 1):
        if shot["ordinal"] != index or shot["start"] != end or not 3 <= shot["duration"] <= 6:
            raise ValueError(f"Invalid cut for shot {index}: {shot}")
        end = shot["end"]
        if abs(end - shot["start"] - shot["duration"]) > .001:
            raise ValueError(f"Incorrect duration for shot {index}")
        if not all(isinstance(shot[k], str) and shot[k].strip() for k in DIRECTION):
            raise ValueError(f"Missing direction for shot {index}")
        if ratio not in shot["framing"] or not shot["beat_ids"] or any(
                not 1 <= beat_id <= len(beats) for beat_id in shot["beat_ids"]):
            raise ValueError(f"Missing framing or beat reference for shot {index}")
        if shot["role"] not in {"establish", "interpret", "demonstrate", "return", "conclude"}:
            raise ValueError(f"Unknown editorial role for shot {index}")
    if abs(end - plan["duration"]) > .001:
        raise ValueError("Incomplete timeline coverage")
    actual = {s["category"] for s in shots if s["role"] == "demonstrate"}
    if not expected <= actual:
        raise ValueError(f"Missing B-roll categories {expected - actual} in {actual}")


def check_edit(plan: dict) -> None:
    shots = plan["scenes"]
    if [(s["type"], s["role"]) for s in shots] != [
        ("PRESENTER", "establish"), ("FULL_VISUAL", "demonstrate"), ("PRESENTER", "return")
    ]:
        raise ValueError("Expected a host opening, a demonstration and a host return")
    demo = shots[1]
    if demo["source_preference"] != "screen_recording" or set(demo["edited_fields"]) != {"subject", "action"}:
        raise ValueError("Expected an edited interface shot")
    for key in ("subject", "action"):
        if demo[key] != EDIT[key] or EDIT[key] not in demo["visual_prompt"]:
            raise ValueError(f"Lost the reviewed {key} edit")


def check_export(client: TestClient, project_id: str, review: dict, script: str) -> dict:
    plan = request(client, f"/studio/productions/{project_id}/files/plan")
    if plan["schema"] != "aivatar.shot-plan.v1" or plan["script"] != script:
        raise ValueError("Unexpected plan export schema or script")
    if plan["plan_id"] != review["plan_id"] or plan["beats"] != review["beats"]:
        raise ValueError("Export changed the reviewed beats")
    for original, exported in zip(review["scenes"], plan["scenes"], strict=True):
        for field in ("ordinal", "type", "narration", "beat_ids", "edited_fields", *DIRECTION):
            if exported[field] != original[field]:
                raise ValueError(f"Export changed shot {original['ordinal']} {field}")
    return plan


def interface_clip(root: Path) -> Path:
    """Original illustrative upload. Only the first switch changes, two seconds in."""
    from pipeline.render.ffmpeg import run

    def label(text, x, y, size, color="18324a"):
        return f"drawtext=font=Sans:text='{text}':x={x}:y={y}:fontsize={size}:fontcolor=0x{color}"

    filters = [
        label("SETTINGS     /     NOTIFICATIONS", 124, 58, 22, "91e5dd"),
        label("ILLUSTRATIVE DEMO", 902, 58, 22, "bed1e5"),
        "drawbox=120:120:1040:352:white:fill",
        label("Project updates", 174, 160, 43),
        "drawbox=174:230:932:2:0xd3e2e8:fill",
    ]
    for y, title in ((258, "Email alerts"), (362, "Direct messages")):
        filters.extend([label(title, 174, y + 14, 34),
                        f"drawbox=908:{y}:198:64:0x097365:fill",
                        label("ON", 940, y + 18, 28, "ffffff"),
                        f"drawbox=1050:{y + 8}:48:48:white:fill"])
    after = ":enable='gte(t,2)'"
    filters.extend([
        "drawbox=908:258:198:64:0x62738a:fill" + after,
        "drawbox=916:266:48:48:white:fill" + after,
        label("OFF", 1000, 276, 28, "ffffff") + after,
        "drawbox=896:246:222:88:0xe59a20:5:enable='between(t,1,2.5)'",
    ])
    output = root / "notification-controls.mp4"
    run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=0x10263c:s=1280x720:r=30:d=6",
         "-vf", ",".join(filters), "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(output)])
    return output


def review_frames(final: Path, shots: list[dict], sheet: Path) -> None:
    """Check the rendered switch states and extract a contact sheet from delivery frames."""
    from pipeline.render.ffmpeg import run

    opening, middle, closing = shots
    before, after = middle["start"] + .8, middle["end"] - .8
    for timestamp, expected in ((before, (True, True)), (after, (False, True))):
        # The white handle occupies the right side only while the switch is on.
        states = []
        for y in (278, 382):
            sample = subprocess.check_output([
                "ffmpeg", "-v", "error", "-ss", str(timestamp), "-i", str(final), "-frames:v", "1",
                "-vf", f"crop=16:16:1064:{y},format=gray", "-f", "rawvideo", "-"])
            states.append(len(sample) == 256 and min(sample) > 220)
        if tuple(states) != expected:
            raise ValueError(f"Unexpected notification switches at {timestamp:.2f}s: {states}")
    frames = [(opening["end"] / 2, "01    Mock host opens"), (before, "02    Both alerts on"),
              (after, "02    Email alerts off"), (closing["start"] + 1.5, "03    Mock host returns")]
    inputs, filters = [], []
    for index, (second, title) in enumerate(frames):
        inputs.extend(["-ss", str(second), "-i", str(final)])
        filters.append(f"[{index}:v]scale=640:360,pad=640:414:0:54:0x10263c,"
                       f"drawtext=font=Sans:text='{title}     /     {second:.2f}s':"
                       f"fontsize=22:fontcolor=0x91e5dd:x=22:y=16[f{index}]")
    filters.append("[f0][f1]hstack[top];[f2][f3]hstack[bottom];[top][bottom]vstack")
    run(["ffmpeg", "-v", "error", *inputs, "-filter_complex", ";".join(filters), "-frames:v", "1", str(sheet)])


def render(client: TestClient, root: Path, saved: dict) -> dict:
    from pipeline.models.entities import Asset
    from pipeline.render.ffmpeg import run, sha256
    from pipeline.render.media import delivery_qc
    from pipeline.storage.db import engine

    project, review = saved["project"], saved["review"]
    route = f"/studio/productions/{project['id']}"
    if review["uncovered_visual_count"] or review["presenter_count"] != 2:
        raise ValueError("Expected two presenters and one supplied visual")
    queued = request(client, f"{route}/generate", {
        "approved": True, "reviewed_plan_id": review["plan_id"],
        "reviewed_visual_count": review["uncovered_visual_count"],
        "reviewed_presenter_count": review["presenter_count"],
    })
    deadline = time.monotonic() + 180
    while True:
        status = request(client, route)
        job, = status["jobs"]
        if job["id"] != queued["job_id"] or job["state"] not in {"QUEUED", "RUNNING", "COMPLETED"}:
            raise RuntimeError(job["error"] or "Unexpected render job")
        if job["state"] == "COMPLETED":
            break
        if time.monotonic() >= deadline:
            raise TimeoutError("Studio demo exceeded three minutes")
        time.sleep(.25)

    plan = check_export(client, project["id"], review, project["script"])
    check_plan(plan, project["script"], "16:9", {"interfaces"})
    check_edit(plan)
    if status["scenes"][1]["visual_prompt"] != plan["scenes"][1]["visual_prompt"]:
        raise ValueError("The persisted shot does not match the edited export")
    result = job["payload_json"]["result"]
    if result["render_credits"] or status["project"]["actual_cost_usd"] or result["mode"] != "demo":
        raise ValueError("Unexpected charges or render mode")
    with Session(engine) as db:
        providers = sorted(db.scalars(select(Asset.provider).where(
            Asset.project_id == project["id"], Asset.kind.in_(["master_audio", "presenter_clip", "visual"]))))
    if providers != ["mock_presenter", "mock_presenter", "mock_voice"]:
        raise ValueError(f"Unexpected provider assets: {providers}")
    final = Path(result["final"])
    video = client.get(f"{route}/files/video")
    captions = client.get(f"{route}/files/captions")
    video.raise_for_status()
    captions.raise_for_status()
    if video.content != final.read_bytes():
        raise ValueError("Downloaded video differs from the delivered file")
    lines = [line for block in captions.text.strip().split("\n\n") for line in block.splitlines()[2:]]
    if " ".join(lines) != project["script"]:
        raise ValueError("Downloaded captions differ from the script")
    qc = delivery_qc(final, 1280, 720, len(project["script"].split()) * 60 / 145, tolerance=1 / 30)
    run(["ffmpeg", "-v", "error", "-xerror", "-i", str(final), "-f", "null", "-"])
    sheet = root / "review.png"
    review_frames(final, plan["scenes"], sheet)
    return {"final": str(final), "sha256": sha256(final), "delivery": qc, "providers": providers,
            "render_credits": result["render_credits"], "actual_cost_usd": status["project"]["actual_cost_usd"],
            "contact_sheet": str(sheet), "captions": str(final.parent / "captions" / "captions.srt"),
            "production_plan": str(final.parent / "production-plan.json"), "shot_edit": EDIT}


def verify(root: Path) -> dict:
    from pipeline.api.main import app

    clip = interface_clip(root)
    drafts = {}
    with TestClient(app) as client:
        upload = client.post("/studio/uploads/asset", content=clip.read_bytes(), headers={"X-Filename": clip.name})
        upload.raise_for_status()
        for niche, ratio, target, expected, script in CASES:
            print(f"Reviewing {niche} ({ratio})", flush=True)
            channel = request(client, "/channels", {"name": niche, "niche": niche,
                                                   "aspect_ratio": ratio, "resolution": "720p"})
            demo = niche == "technology"
            draft = {"name": niche, "channel_id": channel["id"], "script": script, "mode": "demo",
                     "layout": "auto" if target else "voiceover_only", "presenter_target": target,
                     "words_per_minute": 145, "transition_style": "cut", "caption_size": 16,
                     "asset_paths": [upload.json()["path"]] if demo else []}
            initial = request(client, "/studio/plan", draft)
            check_plan(initial, script, ratio, expected)
            if demo:
                draft.update(edit_plan_id=initial["plan_id"], shot_edits=[EDIT])
                stale = client.post("/studio/plan", json={**draft, "script": "Changed. " + script})
                if stale.status_code != 409:
                    raise ValueError("Studio did not reject an edit tied to another script")
            saved = request(client, "/studio/productions", draft)
            review, project = saved["review"], saved["project"]
            if not review["ready"] or review["estimated_render_credits"] or project["script"] != script:
                raise ValueError(f"Invalid demo draft: {review['blockers']}")
            check_plan(review, script, ratio, expected)
            exported = check_export(client, project["id"], review, script)
            check_plan(exported, script, ratio, expected)
            if demo:
                check_edit(exported)
                tutorial = saved
            path = root / f"{niche}.json"
            path.write_text(json.dumps(exported, indent=2, ensure_ascii=False), encoding="utf-8")
            drafts[niche] = {"plan": str(path), "aspect_ratio": ratio, "beats": len(review["beats"]),
                             "roles": [s["role"] for s in review["scenes"]],
                             "categories": [s["category"] for s in review["scenes"]],
                             "durations": [s["duration"] for s in review["scenes"]]}
        print("Rendering the edited tutorial through the Studio queue", flush=True)
        delivery = render(client, root, tutorial)

    return {"status": "passed", "mode": "demo", "drafts": drafts, **delivery,
            "scope": "Local presenter test patterns, tone and original illustrative UI. No live providers."}


def main() -> None:
    # Load pipeline settings from an empty working directory and a credential-free environment.
    workspace = Path(os.environ.get("AIVATAR_WORKSPACE", ROOT / "workspace")).resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    root = Path(mkdtemp(prefix="m3-studio-", dir=workspace))
    print(root, flush=True)
    env = {k: os.environ[k] for k in ("HOME", "PATH", "TMPDIR", "LANG", "SYSTEMROOT") if k in os.environ}
    env.update(AIVATAR_DATABASE_URL=f"sqlite:///{root / 'acceptance.db'}", AIVATAR_WORKSPACE=str(root),
               AIVATAR_AUTH_MODE="local")
    with (
        chdir(root), patch.dict(os.environ, env, clear=True),
        patch("socket.getaddrinfo", side_effect=RuntimeError("Offline verification")) as lookup,
        patch("socket.socket.connect", side_effect=RuntimeError("Offline verification")) as network,
    ):
        report = verify(root)
        lookup.assert_not_called()
        network.assert_not_called()
    evidence = root / "evidence.json"
    evidence.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(evidence)


if __name__ == "__main__":
    main()
