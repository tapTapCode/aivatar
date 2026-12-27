from pathlib import Path
import subprocess
from pipeline.providers.base import VoiceProvider, PresenterProvider, ImageProvider, VideoProvider, ProviderResult

def run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode:
        raise RuntimeError(proc.stderr[-4000:])

class MockVoiceProvider(VoiceProvider):
    name = "mock_voice"
    def generate(self, text: str, duration: float, output_dir: Path, **kwargs) -> ProviderResult:
        output_dir.mkdir(parents=True, exist_ok=True)
        wav = output_dir / "master_voice.wav"
        mp3 = output_dir / "master_voice.mp3"
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency=220:duration={duration}", "-af", "volume=0.12", "-ar", "48000", "-ac", "1", str(wav)])
        run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-codec:a", "libmp3lame", "-q:a", "5", str(mp3)])
        return ProviderResult(wav, duration, self.name)

class MockPresenterProvider(PresenterProvider):
    name = "mock_presenter"
    def generate(self, audio_path: Path, duration: float, output_dir: Path, **kwargs) -> ProviderResult:
        output_dir.mkdir(parents=True, exist_ok=True)
        scene_id = kwargs.get("scene_id")
        out = output_dir / (f"presenter_{scene_id}.mp4" if scene_id else "presenter.mp4")
        width, height, fps = int(kwargs.get("width", 1920)), int(kwargs.get("height", 1080)), int(kwargs.get("fps", 30))
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate={fps}:duration={duration}", "-an", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(out)])
        return ProviderResult(out, duration, self.name)

class MockImageProvider(ImageProvider):
    name = "mock_image"
    def generate(self, prompt: str, output_dir: Path, **kwargs) -> ProviderResult:
        output_dir.mkdir(parents=True, exist_ok=True)
        out = output_dir / "image.png"
        width, height = int(kwargs.get("width", 1920)), int(kwargs.get("height", 1080))
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=0x16213e:s={width}x{height}", "-frames:v", "1", str(out)])
        return ProviderResult(out, 0.0, self.name)

class MockVideoProvider(VideoProvider):
    name = "mock_video"
    def generate(self, prompt: str, duration: float, output_dir: Path, **kwargs) -> ProviderResult:
        output_dir.mkdir(parents=True, exist_ok=True)
        out = output_dir / "video.mp4"
        width, height, fps = int(kwargs.get("width", 1920)), int(kwargs.get("height", 1080)), int(kwargs.get("fps", 30))
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc=size={width}x{height}:rate={fps}:duration={duration}", "-an", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(out)])
        return ProviderResult(out, duration, self.name)
