"""Verify Studio's native upload path with NASA SVS 4619. No generation or billing."""
import argparse
import json
import sys
from pathlib import Path
from tempfile import mkdtemp
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipeline.core.config import settings
from pipeline.models.entities import Channel, Project, RenderHistory
from pipeline.render.ffmpeg import ffprobe, run, sha256
from pipeline.render.media import delivery_qc, video_stream
from pipeline.storage.db import Base
from pipeline.studio.api import preflight
from pipeline.studio.planning import ProductionOptions
from pipeline.studio.production import run_production

SOURCE = "https://assets.science.nasa.gov/content/dam/science/cds/svs/a000000/a004600/a004619/moontour_notitle_2160p30.mp4"
DIGEST = "5559301d6b5600ff4476b00db76de5695b6f93344bec6ed65e3ba348e5547c7e"
# Equal word counts give each section exactly 15 seconds on Studio's word-aligned timeline.
SECTIONS = {
    15: "What makes a crater stand out on the Moon? Watch what happens near the boundary between day and night. The sunlight comes in sideways, and every ridge casts a shadow.",
    85: "Now look at the far side. The colors here are a way of showing height. The deep blues mark a giant basin that is hard to see in ordinary light.",
    155: "A patch of color can tell us something a photograph alone would miss. Instruments on a spacecraft can measure the surface, then scientists can map those readings onto the terrain.",
    230: "When the colors disappear, watch the rims of the craters. One wall catches the light while the other falls into shadow. That simple contrast turns a circle into a landscape.",
}


def prepare(root: Path, source: Path) -> tuple[list[Path], Path]:
    clips, speech = [], []
    for offset, words in SECTIONS.items():
        clip, voice = root / f"{offset}.mp4", root / f"{offset}.aiff"
        run(["ffmpeg", "-v", "error", "-ss", str(offset), "-i", str(source),
             "-map", "0:v:0", "-an", "-c:v", "copy", "-t", "16", str(clip)])
        stream = video_stream(ffprobe(clip))
        if (stream["width"], stream["height"]) != (3840, 2160) or float(stream["duration"]) < 15:
            raise ValueError("Expected at least 15 seconds of UHD footage per shot")
        clips.append(clip)
        run(["say", "-v", "Samantha", "-r", "145", "-o", str(voice), words])
        if float(ffprobe(voice)["format"]["duration"]) > 15:
            raise ValueError("Narration exceeds its scene")
        speech.extend(["-i", str(voice)])
    audio = root / "narration.wav"
    filters = "".join(f"[{i}:a]apad,atrim=duration=15[a{i}];" for i in range(4))
    run(["ffmpeg", "-v", "error", *speech, "-filter_complex",
         filters + "[a0][a1][a2][a3]concat=n=4:v=0:a=1", "-ar", "48000", "-ac", "1", str(audio)])
    return clips, audio


def render(root: Path, clips: list[Path], audio: Path) -> RenderHistory:
    engine = create_engine(f"sqlite:///{root / 'acceptance.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        channel = Channel(name="M1 native upload verification")
        db.add(channel)
        db.flush()
        options = ProductionOptions(
            channel_id=channel.id, name="Light on the Moon", script=" ".join(SECTIONS.values()),
            words_per_minute=120, scene_seconds=15, presenter_target=0, narration_path=str(audio),
            asset_paths=[str(clip) for clip in clips], mode="production", resolution="1440p",
            aspect_ratio="16:9", transition_style="cut", captions=False,
        )
        review = preflight(options, db)
        if review["blockers"]:
            raise ValueError(review["blockers"])
        project = Project(channel_id=channel.id, name=options.name, script=options.script,
                          expected_duration=60, resolution="1440p", aspect_ratio="16:9",
                          presenter_target=0, production_json=options.model_dump())
        db.add(project)
        db.commit()
        with patch("pipeline.studio.production.generate_visual_assets",
                   side_effect=RuntimeError("Proof requires full upload coverage")):
            run_production(db, project, progress=lambda stage, _: print(stage, flush=True))
        return db.scalars(select(RenderHistory).where(RenderHistory.project_id == project.id)).one()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help=f"Local copy of {SOURCE}")
    source = parser.parse_args().source
    if sha256(source) != DIGEST:
        raise ValueError("Unexpected NASA source. Check the file and its provenance.")
    settings.aivatar_workspace.mkdir(parents=True, exist_ok=True)
    root = Path(mkdtemp(prefix="m1-moon-", dir=settings.aivatar_workspace)).resolve()
    print(root, flush=True)
    settings.aivatar_workspace = root
    settings.aivatar_render_credits_per_minute = 0
    clips, audio = prepare(root, source)
    history = render(root, clips, audio)
    quality = history.qc_json["source_quality"]
    if quality["state"] != "native" or len(quality["sources"]) != 4:
        raise ValueError("Expected four native scenes")
    final = Path(history.output_path)
    qc = delivery_qc(final, 2560, 1440, 60, tolerance=1/30)
    frames = int(video_stream(ffprobe(final))["nb_frames"])
    if frames != 1800:
        raise ValueError(f"Unexpected frame count {frames}")
    for path in [*clips, final]:
        run(["ffmpeg", "-v", "error", "-xerror", "-i", str(path), "-f", "null", "-"])
        grid = "4x3" if path == final else "3x1"
        run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"fps=1/5,scale=400:-2,tile={grid}",
             "-frames:v", "1", str(root / f"{path.stem}-review.png")])
    evidence = {"source": SOURCE, "credit": "NASA Scientific Visualization Studio / Ernie Wright",
                "source_sha256": DIGEST, "offsets": list(SECTIONS), "source_quality": quality,
                "final": str(final), "delivery": qc, "frames": frames, "final_sha256": sha256(final),
                "technical_checks": "passed", "visual_review": "pending"}
    (root / "evidence.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(final, flush=True)


if __name__ == "__main__":
    main()
