import hashlib
import struct
import subprocess
from pathlib import Path

import pytest

from pipeline.render.ffmpeg import ffprobe, run
from pipeline.studio.library_media import ingest, probe_upload


def _make(path, *args):
    run(["ffmpeg", "-nostdin", "-v", "error", *args, str(path)])
    return path


def _check_previews(result, directory):
    width, height = result["width"], result["height"]
    for key, limit in (("thumbnail_path", 320), ("proxy_path", 720)):
        file = Path(result[key])
        assert file.is_absolute() and file.parent == directory.resolve()
        stream, = ffprobe(file)["streams"]
        assert stream["sample_aspect_ratio"] == "1:1"
        assert max(stream["width"], stream["height"]) <= limit
        assert stream["width"] / stream["height"] == pytest.approx(width / height, rel=0.01)
        assert not any(s.get("rotation") for s in stream.get("side_data_list", []))
        if key == "proxy_path" and not result["is_still"]:
            assert file.name == "proxy.mp4"
            content = file.read_bytes()
            assert content.index(b"moov") < content.index(b"mdat")
            assert (stream["codec_name"], stream["pix_fmt"]) == ("h264", "yuv420p")
            assert float(stream["duration"]) == pytest.approx(min(120, result["duration"]), abs=0.05)
            run(["ffmpeg", "-v", "error", "-xerror", "-i", str(file), "-f", "null", "-"])
        else:
            assert file.suffix == ".jpg" and stream["codec_name"] == "mjpeg"


@pytest.mark.parametrize("suffix", [".png", ".jpeg", ".webp"])
def test_real_stills_include_exif_orientation_and_no_artificial_timing(tmp_path, suffix):
    image = _make(tmp_path / ("photo" + suffix), "-f", "lavfi", "-i", "testsrc2=s=1280x720",
                  "-frames:v", "1")
    if suffix == ".jpeg":
        # Insert a minimal little-endian EXIF Orientation=6 (90 degrees clockwise).
        jpeg = image.read_bytes()
        exif = b"Exif\0\0II" + struct.pack("<HIHHHIHHI", 42, 8, 1, 0x112, 3, 1, 6, 0, 0)
        image.write_bytes(jpeg[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + jpeg[2:])
    track, = probe_upload(image)["streams"]
    assert track["codec_type"] == "video" and not track["disposition"]["attached_pic"]
    assert track["codec_name"] == {".png": "png", ".jpeg": "mjpeg", ".webp": "webp"}[suffix]
    assert (track["width"], track["height"]) == (1280, 720)
    original = image.read_bytes()
    directory = tmp_path / "previews"
    result = ingest(image, directory)
    width, height = (720, 1280) if suffix == ".jpeg" else (1280, 720)
    assert result == {
        "is_still": True, "width": width, "height": height, "duration": 0.0, "fps": 0.0,
        "checksum": hashlib.sha256(original).hexdigest(), "warnings": [],
        "thumbnail_path": str(directory.resolve() / "thumbnail.jpg"),
        "proxy_path": str(directory.resolve() / "proxy.jpg"),
    }
    assert image.read_bytes() == original
    _check_previews(result, directory)


@pytest.mark.parametrize("suffix", [".mp4", ".mov", ".webm"])
def test_video_previews_are_playable_silent_and_use_display_dimensions(tmp_path, suffix):
    webm = suffix == ".webm"
    codecs = ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-c:a", "libopus"] if webm else [
        "-c:v", "libx264", "-c:a", "aac"]
    video = _make(tmp_path / ("source.webm" if webm else "source.mp4"),
                  "-f", "lavfi", "-i", "testsrc2=s=480x360:r=24000/1001:d=1",
                  "-f", "lavfi", "-i", "sine=d=4", "-vf", "setsar=4/3", *codecs)
    if suffix == ".mov":
        video = _make(tmp_path / "phone.mov", "-display_rotation", "90", "-i", str(video), "-c", "copy")
    track, = probe_upload(video)["streams"]
    assert track["codec_type"] == "video" and not track["disposition"]["attached_pic"]
    assert (track["width"], track["height"]) == (480, 360)
    directory = tmp_path / "library"
    result = ingest(video, directory)
    assert result["is_still"] is False
    assert (result["width"], result["height"]) == ((360, 640) if suffix == ".mov" else (640, 360))
    assert result["duration"] == pytest.approx(1.0, abs=0.05)
    assert result["fps"] == pytest.approx(24000 / 1001, abs=0.01)
    assert result["checksum"] == hashlib.sha256(video.read_bytes()).hexdigest()
    warnings = " ".join(result["warnings"]).lower()
    assert "low resolution" in warnings and "short" in warnings and "fps" in warnings
    _check_previews(result, directory)


def test_fast_portrait_video_preserves_duration_when_capped_at_thirty_fps(tmp_path):
    path = _make(tmp_path / "fast.mp4", "-f", "lavfi", "-i", "color=s=720x1280:r=60:d=0.3")
    result = ingest(path, tmp_path / "preview")
    assert result["fps"] == 60 and result["duration"] == pytest.approx(0.3)
    assert ffprobe(Path(result["proxy_path"]))["streams"][0]["avg_frame_rate"] == "30/1"
    _check_previews(result, tmp_path / "preview")


def test_long_preview_is_bounded_without_truncating_source_measurement(tmp_path):
    path = _make(tmp_path / "long.mp4", "-f", "lavfi", "-i", "color=s=64x48:r=1:d=125")
    result = ingest(path, tmp_path / "preview")
    assert result["duration"] == 125
    assert any("120 seconds" in warning for warning in result["warnings"])
    _check_previews(result, tmp_path / "preview")


def test_invalid_unsupported_or_oversized_media_do_not_create_previews(tmp_path):
    output = tmp_path / "preview"
    playlist = tmp_path / "playlist.mp4"
    playlist.write_text("#EXTM3U\n#EXTINF:1,\nhttps://example.invalid/remote.ts\n")
    # A normal autodetecting reader could follow this playlist to a valid nearby file.
    _make(tmp_path / "nearby.png", "-f", "lavfi", "-i", "color=s=64x48", "-frames:v", "1")
    local_playlist = tmp_path / "playlist.mov"
    local_playlist.write_text("ffconcat version 1.0\nfile 'nearby.png'\n")
    oversized = tmp_path / "oversized.mov"
    with oversized.open("wb") as stream:
        stream.truncate(100 * 1024 * 1024 + 1)
    audio = _make(tmp_path / "audio.mp4", "-f", "lavfi", "-i", "sine=d=0.1")
    link = tmp_path / "link.mov"
    link.symlink_to(audio)
    for path in (playlist, local_playlist, oversized, audio, link,
                 Path("https://example.invalid/video.mov"), tmp_path):
        with pytest.raises(ValueError):
            probe_upload(path)
        with pytest.raises(ValueError):
            ingest(path, output)
    assert not output.exists()


def test_failed_encode_cleans_partials_and_preserves_prior_files(tmp_path, monkeypatch):
    source = _make(tmp_path / "photo.jpg", "-f", "lavfi", "-i", "color=s=64x48", "-frames:v", "1")
    directory = tmp_path / "preview"
    directory.mkdir()
    original_run = subprocess.run

    def fail_encode(command, **kwargs):
        if command[0] == "ffmpeg":
            Path(command[-1]).write_bytes(b"partial")
            raise subprocess.TimeoutExpired(command, 120)
        return original_run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", fail_encode)
    with pytest.raises(ValueError):
        ingest(source, directory)
    assert source.exists() and not list(directory.iterdir())
    thumbnail = directory / "thumbnail.jpg"
    thumbnail.write_bytes(b"prior")
    with pytest.raises(ValueError, match="already exist"):
        ingest(source, directory)
    assert thumbnail.read_bytes() == b"prior"
