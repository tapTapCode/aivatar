# Architecture

`Aivatar Desktop -> localhost Pipeline API -> SQLite/Queue -> provider jobs -> scene intermediates -> FFmpeg final -> QC`

The authoritative clock is `master_voice.wav`. Presenter-returned audio is not authoritative during final assembly. Presenter, image and video providers return assets that are conformed to the master scene boundaries.

## Delivery quality

Studio uses the short edge to select the frame size in `pipeline/render/profile.py`.

| Tier | 16:9 | 9:16 | 1:1 | 4:5 |
| --- | --- | --- | --- | --- |
| 720p | 1280 × 720 | 720 × 1280 | 720 × 720 | 720 × 900 |
| 1080p | 1920 × 1080 | 1080 × 1920 | 1080 × 1080 | 1080 × 1350 |
| 1440p | 2560 × 1440 | 1440 × 2560 | 1440 × 1440 | 1440 × 1800 |

Studio records source measurements separately from the exported frame. A native source covers the delivery frame without enlargement. An upscaled source required enlargement, including known provider-side upscaling. A downgraded source came from a smaller provider request and still needed enlargement. Missing measurements are marked unknown. These labels describe resolution only.

Video uses H.264, yuv420p, square pixels and 30 frames per second with a 1/15360 timebase. The encoder targets CRF 17 with the slow preset. The pipeline can copy compatible streams through cuts and audio muxing. Resizing uses Lanczos and a center crop. Lower frame rates use motion-compensated interpolation. Studio checks presentation timestamps, stream formats, dimensions and durations against the narration before settling render credits.

Run `python -m pytest -q tests/test_m1_delivery_matrix.py` with FFmpeg and ffprobe available to exercise all 12 profiles, mixed sources and irregular timestamps without provider credentials.

## Cost strategy

Use the cheapest acceptable visual path in this order: approved cached asset, FLUX still, FLUX still + FFmpeg motion, LTX motion when genuine motion materially improves the scene.

## External provider boundary

Presenter and voice systems are adapters. HeyGen is the current primary presenter requirement, but the pipeline cannot require HeyGen in order to plan, generate mock assets, render, resume or validate a project.

## Phase 3 presenter boundary

Presenter clips are generated from exact slices of the authoritative master narration. `PRESENTER`, `SPLIT`, and `PIP` scenes all consume the same `PresenterProvider` interface. HeyGen-specific API versioning remains inside the adapter; local FFmpeg composition never depends on which presenter provider produced the clip.

For final assembly, presenter clip audio is discarded. The project-level master narration is always the final speech track.

## Product foundation

See the [Aivatar product brief](PRODUCT_BRIEF.md) for the editorial scope, reference-study rules, safety policy, and credit model.
