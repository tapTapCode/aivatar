"""Exercise two Studio productions using one pinned host and channel, without paid calls."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from tempfile import mkdtemp
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CHANNEL = {
    "name": "Field Notes", "niche": "wildlife_nature", "aspect_ratio": "16:9", "resolution": "1440p",
    "settings_json": {"layout": "host_with_evidence", "audience": "Coastal explorers",
                      "narration_tone": "Calm and curious", "visual_style": "Blue coastal field guide",
                      "consistency": "Preserve the full evidence card", "music_strategy": "off",
                      "captions": False, "presenter_target": 1.0, "words_per_minute": 120},
}
HOST = {
    "name": "Rae", "presenter_provider": "authorized_heygen", "provider_avatar_id": "demo-rae",
    "voice_provider": "ai33", "voice_id": "demo-voice",
    "settings_json": {"persona": "Naturalist", "appearance": "Short dark curls",
                      "wardrobe": "Navy field jacket", "background": "Pale studio wall",
                      "framing": "Chest up", "motion": "Subtle nods", "consistency": "Keep glasses on"},
}
EPISODES = [("Tide pools", "Watch the water between the rocks."),
            ("Rocky shores", "Follow the shoreline around the headland.")]


def request(client: TestClient, method: str, route: str, payload: dict) -> dict:
    response = client.request(method, route, json=payload)
    if not response.is_success:
        raise RuntimeError(f"{route} failed: {response.text[:500]}")
    return response.json()


def card(root: Path, number: int, title: str) -> str:
    """Create a local visual so the two mock episodes are distinguishable."""
    from pipeline.render.ffmpeg import run

    output = root / f"card-{number}.png"
    filters = [
        "drawbox=x=58:y=70:w=716:h=4:color=0x6fe1cd:t=fill",
        f"drawtext=text='FIELD NOTES     /     0{number}':fontsize=24:fontcolor=0x6fe1cd:x=58:y=102",
        f"drawtext=text='{title}':fontsize=76:fontcolor=white:x=58:y=298",
        "drawtext=text='STUDIO DEMO     /     MOCK PRESENTER':fontsize=21:fontcolor=0xb8ccdb:x=58:y=608",
    ]
    run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=0x102941:s=832x720",
         "-vf", ",".join(filters), "-frames:v", "1", str(output)])
    return str(output)


def render(project_id: str, snapshot: dict) -> dict:
    from pipeline.models.entities import Asset, Project, RenderHistory
    from pipeline.presenter.service import _presenter_prompt
    from pipeline.studio.profiles import project_avatar
    from pipeline.providers.mock import MockPresenterProvider
    from pipeline.render.ffmpeg import run, sha256
    from pipeline.render.media import delivery_qc
    from pipeline.storage.db import engine
    from pipeline.studio.production import run_production

    with Session(engine, expire_on_commit=False) as db:
        project = db.get(Project, project_id)
        options = project.production_json
        if options["mode"] != "demo" or options["profile_snapshot"] != snapshot:
            raise ValueError("Project mode or pinned profile changed")
        for key in ("visual_style", "audience", "narration_tone", "captions", "music_strategy", "layout"):
            if options[key] != CHANNEL["settings_json"][key]:
                raise ValueError(f"Draft did not inherit {key}")
        # Observe the actual inputs sent to the local mock without replacing its FFmpeg output.
        with patch.object(MockPresenterProvider, "generate", autospec=True,
                          side_effect=MockPresenterProvider.generate) as presenter:
            result = run_production(db, project)
        presenter.assert_called_once()
        inputs = presenter.call_args.kwargs
        if inputs["avatar_id"] or inputs["reference_image_path"]:
            raise ValueError("A mock presenter must not receive a real identity")
        providers = {a.kind: a.provider for a in db.scalars(select(Asset).filter_by(project_id=project_id))}
        if providers.get("presenter_clip") != "mock_presenter" or providers.get("master_audio") != "mock_voice":
            raise ValueError("Expected both demo providers")
        scene, = project.scenes
        # Check the pinned identity and direction separately. Mock clips carry no likeness.
        avatar = project_avatar(db, project)
        direction = _presenter_prompt(avatar.settings_json, scene)
        if (avatar.provider_avatar_id != HOST["provider_avatar_id"] or avatar.voice_id != HOST["voice_id"]
                or not all(value in direction for value in HOST["settings_json"].values())):
            raise ValueError("The saved host identity or direction changed")
        if scene.type != "SPLIT" or not scene.layout_json.get("evidence"):
            raise ValueError("Expected the host-with-evidence layout")
        if CHANNEL["settings_json"]["visual_style"] not in scene.visual_prompt:
            raise ValueError("Visual direction changed")
        if result["render_credits"] or project.actual_cost_usd:
            raise ValueError("Demo incurred a charge")
        final = Path(result["final"])
        history = db.scalars(select(RenderHistory).filter_by(project_id=project_id)).one()
        plan = json.loads((final.parent / "production-plan.json").read_text(encoding="utf-8"))
        refs = {k: {field: v[field] for field in ("id", "name", "revision")} for k, v in snapshot.items()}
        if history.qc_json["profiles"] != refs or plan["profiles"] != refs:
            raise ValueError("Profile revisions changed during production")
        qc = delivery_qc(final, 2560, 1440, 3, tolerance=1 / 30)
        run(["ffmpeg", "-v", "error", "-xerror", "-i", str(final), "-f", "null", "-"])
        return {"project": project.name, "id": project.id, "final": str(final), "sha256": sha256(final),
                "delivery": qc, "providers": providers, "profiles": refs, "render_credits": result["render_credits"],
                "pinned_direction": direction, "visual_prompt": scene.visual_prompt}


def main() -> None:
    # Configure the standalone process before any pipeline modules read .env or open a database.
    workspace = Path(os.environ.get("AIVATAR_WORKSPACE", ROOT / "workspace")).resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    root = Path(mkdtemp(prefix="m2-studio-", dir=workspace)).resolve()
    print(root, flush=True)
    os.chdir(root)
    os.environ.update(AIVATAR_DATABASE_URL=f"sqlite:///{root / 'acceptance.db'}",
                      AIVATAR_WORKSPACE=str(root), AIVATAR_AUTH_MODE="local")
    from pipeline.api.main import app
    from pipeline.render.ffmpeg import run

    with TestClient(app) as client:
        channel = request(client, "POST", "/channels", CHANNEL)
        host_data = {**HOST, "channel_id": channel["id"]}
        host = request(client, "POST", "/avatars", host_data)
        draft = {"channel_id": channel["id"], "avatar_id": host["id"], "mode": "demo"}
        projects = []
        for index, (name, script) in enumerate(EPISODES, 1):
            saved = request(client, "POST", "/studio/productions", {
                **draft, "name": name, "script": script, "asset_paths": [card(root, index, name)]})
            if not saved["review"]["ready"]:
                raise ValueError(saved["review"]["blockers"])
            projects.append(saved["project"])
        snapshot = projects[0]["production_json"]["profile_snapshot"]
        for kind, profile in (("channel", channel), ("character", host)):
            if snapshot[kind]["id"] != profile["id"] or snapshot[kind]["revision"] != 1:
                raise ValueError(f"Unexpected {kind} snapshot")
        results = [render(projects[0]["id"], snapshot)]
        # Edit both live profiles before rendering the second saved project.
        changed_channel = request(client, "PATCH", f"/studio/channels/{channel['id']}",
                                  {"settings_json": {"visual_style": "Monochrome atlas"}})
        changed_host = request(client, "PUT", f"/studio/characters/{host['id']}", {
            **host_data, "settings_json": {**HOST["settings_json"], "wardrobe": "Green raincoat"}})
        if changed_channel["revision"] != 2 or changed_host["revision"] != 2:
            raise ValueError("Both profile revisions must advance")
        results.append(render(projects[1]["id"], snapshot))
        if results[0]["pinned_direction"] != results[1]["pinned_direction"] or results[0]["sha256"] == results[1]["sha256"]:
            raise ValueError("Expected distinct episodes with identical host direction")
        latest = request(client, "POST", "/studio/productions", {**draft, "name": "Next", "script": "New draft."})
        current = latest["project"]["production_json"]["profile_snapshot"]
        if (current["channel"]["revision"] != 2 or current["character"]["revision"] != 2
                or current["channel"]["settings_json"]["visual_style"] != "Monochrome atlas"
                or current["character"]["settings_json"]["wardrobe"] != "Green raincoat"):
            raise ValueError("New draft did not receive both updated profiles")

    sheet = root / "review.png"
    run(["ffmpeg", "-v", "error", "-ss", "1", "-i", results[0]["final"], "-ss", "1", "-i", results[1]["final"],
         "-filter_complex", "vstack=inputs=2,scale=960:-2", "-frames:v", "1", str(sheet)])
    report = {"status": "passed", "mode": "demo", "scope": "Local test pattern and tone, no live likeness or voice.",
              "pinned_profiles": snapshot, "episodes": results, "contact_sheet": str(sheet),
              "new_draft_revisions": {k: current[k]["revision"] for k in ("channel", "character")}}
    evidence = root / "evidence.json"
    evidence.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(evidence)


if __name__ == "__main__":
    main()
