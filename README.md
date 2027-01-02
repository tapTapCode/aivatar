# Aivatar

**An AI video studio by [Jumar Juaton](https://github.com/tapTapCode)** · Python / FastAPI · React / TypeScript · SQLite · FFmpeg

I built Aivatar to turn a narrated script into an edited video. A scene can show a presenter, a supporting visual, or both. The challenge was keeping the presenter in sync with the narration when a single scene needed another take.

[Create a series in Channel Studio](docs/CHARACTER_CHANNEL_STUDIO.md) · [Plan and edit shots](docs/EDITORIAL_DIRECTOR.md) · [Choose approved B-roll](docs/ASSET_LIBRARY.md) · [Download a 21-second presenter sample (MP4, 13 MB)](apps/desktop/public/interview/higgsfield-presenter-sample.mp4?raw=true) · [Read the restart tests](tests/test_phase5_recovery.py) · [Explore the React app](apps/desktop/src)

The sample is a Higgsfield presenter clip generated from a reference image and scene audio. To see how the rest of the pipeline works, you can render a short video locally with mock assets. No provider account is needed for the tests below.

## Follow one scene through the code

1. **Choose the time range.** The [timeline planner](pipeline/director/timeline.py) assigns each scene a start and end time. The [presenter service](pipeline/presenter/service.py) cuts that interval from the master narration. Regenerating a scene keeps the same audio boundaries.
2. **Request a presenter clip.** [Provider adapters](pipeline/providers/presenter.py) translate the request into the format each service expects. An existing local clip can be reused. A forced replacement is blocked when the scene or asset is locked.
3. **Compose and check the video.** [FFmpeg composition](pipeline/render/composite.py) handles split screen and picture-in-picture. The [export checks](pipeline/render/graph.py) use ffprobe to detect missing audio or video, incorrect dimensions and timing drift.

## What happens if the app closes mid-render?

I kept job state in SQLite so the next process can decide which jobs to resume. A worker thread alone would lose that history on restart.

With recovery enabled and a three-attempt limit, the [job manager](pipeline/queue/manager.py) makes these decisions for interrupted jobs:

| Before restart | After restart |
| --- | --- |
| Retryable, two attempts used | Queue the same job and dispatch it once during recovery. |
| Retryable, all three attempts used | Mark it failed and record the finish time. |
| Provider operation marked non-retryable | Mark it failed even if attempts remain. |

The [recovery tests](tests/test_phase5_recovery.py) use a temporary database and capture dispatch calls. They verify the local decision. A separate concern is whether a provider already accepted a paid request before the connection dropped. That requires checking the remote job or using a provider-supported idempotency key before resubmitting.

## Run the examples

Use a fresh checkout with Python 3.12 or newer. The media tests need FFmpeg and ffprobe on your PATH, including FFmpeg support for libx264 and drawtext. From the repository root on macOS or Linux:

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e . pytest
python -m pytest -q tests/test_providers.py tests/test_presenter_phase3.py tests/test_phase5_recovery.py tests/test_mock_render.py
```

The [six-second mock render](tests/test_mock_render.py) checks for a 1920 × 1080 export with AAC audio. If media tests are skipped, check that both FFmpeg tools are available. The provider tests use simulated responses and do not make paid generation requests.

For native 1440p verification and optional Kling V3 4K B-roll, see the [delivery checks](docs/native-delivery.md).
