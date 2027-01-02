"""Run a resumable five-second Seedance or Kling M1 proof in a separate local workspace."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from pipeline.core.config import settings
from pipeline.models.entities import Asset, Channel, Project, RenderHistory
from pipeline.providers.kling import KlingProvider
from pipeline.providers.seedance import SeedanceProvider
from pipeline.render.ffmpeg import ffprobe, run, sha256
from pipeline.render.media import delivery_qc, video_stream
from pipeline.storage.db import Base
from pipeline.studio.api import preflight
from pipeline.studio.planning import ProductionOptions
from pipeline.studio.production import run_production


SCRIPT = "Sunlight glides across the mountain lake as a small sailboat passes."
PROJECT = "seedance-26-m1"
SECONDS = 5


def narration(root: Path) -> Path:
    audio = root / "narration.wav"
    if not audio.exists():
        if not shutil.which("say"):
            raise SystemExit("The M1 proof needs macOS say for local narration.")
        raw = root / "speech.aiff"
        run(["say", "-r", "165", "-o", str(raw), SCRIPT])
        run(["ffmpeg", "-v", "error", "-y", "-i", str(raw), "-af", "apad", "-ar", "48000",
             "-t", str(SECONDS), "-ac", "1", str(audio)])
    return audio


def verify(db: Session, project: Project, root: Path, provider=SeedanceProvider) -> dict:
    asset = db.scalars(select(Asset).where(Asset.project_id == project.id, Asset.kind == "visual")
                       .order_by(Asset.created_at.desc())).first()
    history = db.scalars(select(RenderHistory).where(RenderHistory.project_id == project.id)
                         .order_by(RenderHistory.created_at.desc())).first()
    quality = history.qc_json["source_quality"]["sources"][0]
    if (asset.provider.removeprefix("cache:") != provider.name or not quality.get("request_id")
            or quality.get("model") != provider.model or quality["state"] != "native"
            or quality.get("request") != provider.parameters("16:9", "1440p", SECONDS)["request"]):
        raise ValueError(f"Missing native {provider.name} production evidence")
    source, final = Path(asset.metadata_json["source_path"]), Path(history.output_path)
    raw = video_stream(ffprobe(source))
    if (raw["width"], raw["height"]) != (3840, 2160) or float(raw["duration"]) < SECONDS - 0.05:
        raise ValueError("Expected a full five-second 3840 × 2160 source")
    qc = delivery_qc(final, 2560, 1440, SECONDS, tolerance=1/30)
    frames = int(video_stream(ffprobe(final))["nb_frames"])
    if frames != SECONDS * 30:
        raise ValueError(f"Expected 150 delivery frames, received {frames}")
    for name, path in (("source", source), ("delivery", final)):
        run(["ffmpeg", "-v", "error", "-xerror", "-i", str(path), "-f", "null", "-"])
        run(["ffmpeg", "-v", "error", "-y", "-i", str(path), "-vf",
             "fps=1,scale=480:-2,tile=1x5", "-frames:v", "1", str(root / f"{name}-review.png")])
    evidence = {"source": str(source), "source_quality": quality, "source_sha256": sha256(source),
                "final": str(final), "delivery": qc, "frames": frames, "final_sha256": sha256(final),
                "technical_checks": "passed", "visual_review": "pending"}
    (root / "evidence.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--submit", action="store_true", help="Authorize one paid generation or resume it")
    parser.add_argument("--provider", choices=["seedance", "kling"], default="seedance")
    args = parser.parse_args()
    kling = args.provider == "kling"
    provider = KlingProvider if kling else SeedanceProvider
    selection = "kling_v3_4k" if kling else "seedance_2_6"
    project_id = "kling-v3-4k-m1" if kling else PROJECT
    root = (settings.aivatar_workspace / f"m1-{args.provider}-1440p").resolve()
    root.mkdir(parents=True, exist_ok=True)
    settings.aivatar_workspace = root
    # Internal proof only. No customer workspace, credit ledger or production queue.
    settings.aivatar_render_credits_per_minute = 0
    if not all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe")):
        raise SystemExit("The M1 proof needs ffmpeg and ffprobe.")
    engine = create_engine(f"sqlite:///{root / 'acceptance.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        project = db.get(Project, project_id)
        if project is None:
            channel = Channel(name="M1 isolated delivery check")
            db.add(channel)
            db.flush()
            options = ProductionOptions(
                channel_id=channel.id, name=f"{args.provider.title()} delivery proof", script=SCRIPT,
                mode="production", broll_provider=selection, resolution="1440p", aspect_ratio="16:9",
                presenter_target=0, narration_path=str(narration(root)), captions=False,
                transition_style="cut", budget_usd=2.10 if kling else 6, scene_seconds=10,
                visual_style="One continuous photorealistic wide shot. Slow lateral tracking, crisp ripples, "
                             "sunlit pine trees, stable horizon, no text, no logos",
            )
            project = Project(id=project_id, channel_id=channel.id, name=options.name, script=options.script,
                              expected_duration=SECONDS, resolution=options.resolution, aspect_ratio="16:9",
                              presenter_target=0, budget_usd=options.budget_usd, production_json=options.model_dump())
            db.add(project)
            db.commit()
        if project.state != "COMPLETED":
            options = ProductionOptions.from_saved(project.production_json)
            if options.broll_provider != selection:
                raise ValueError("Saved project uses a different provider")
            review = preflight(options, db)
            estimate = review[f"{args.provider}_estimate_usd"]
            print(f"One 5s 4K {args.provider.title()} request. Base estimate USD {estimate:.2f}.")
            if review["blockers"]:
                print("Blocked:", *review["blockers"], sep="\n")
                return 2
            if not args.submit:
                print("Ready. No generation requested.")
                return 0
            run_production(db, project, progress=lambda stage, _: print(stage, flush=True),
                           retry_failed=args.submit and not kling)
        print(json.dumps(verify(db, project, root, provider), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
