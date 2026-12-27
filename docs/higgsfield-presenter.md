# Higgsfield video providers

## Seedance 2.6 B-roll

In Studio, select **B-roll generation → Higgsfield · Seedance 2.6 video**. The corresponding production option is `broll_provider="seedance_2_6"`. Existing projects keep their default visual workflow. Uploaded assets take priority. Seedance receives the visual prompt for each uncovered visual scene, including any narration text in that prompt. The original narration audio stays on the local timeline. Presenter settings remain independent.

Set `HIGGSFIELD_API_KEY` in the server environment or the ignored local `.env` using a fresh [Higgsfield API credential](https://docs.higgsfield.ai/docs/authentication). The [Seedance 2.6 text-to-video endpoint](https://open.higgsfield.ai/models/bytedance/seedance-2.6/text-to-video/playground) accepts 4–30 seconds per request. Studio rounds up to whole seconds, requests 4K for 1440p delivery, and requests 720p or 1080p directly. For 4:5 it center-crops 3:4 footage. Preflight estimates base prices before discounts and cache hits. The estimate is checked again when narration fixes the scene timings. Provider prices can change.

### M1 acceptance on macOS

From the checkout root with the pipeline environment active, run `python scripts/verify_seedance_m1.py` for preflight. Add `--submit` to authorize one paid five-second 4K generation. This isolated proof uses local speech and the Studio production pipeline. It stores source and export paths, checksums, request ID, frame count and technical checks in `workspace/m1-seedance-1440p/evidence.json`. Review both contact sheets and play the final MP4 before signing off. The proof never updates ClickUp.

Rerunning with `--submit`, approving the production again, or selecting Retry first checks the saved request. If Higgsfield confirms that the same request failed, this action authorizes one new paid submission for that scene. Automatic restart recovery resumes polling only. An empty `request.id` means the submission outcome is unknown. Check the provider request history before retrying and preserve the project directory while a job is outstanding.

## Wan presenter clips

Aivatar can use Higgsfield as its primary presenter provider. The renderer and scene timeline
remain provider-neutral; only the presenter adapter uploads the scene audio/reference image,
submits the Higgsfield job, polls it, downloads the MP4, and hands it back to FFmpeg.

## Configuration

Set these values in the server-side `.env` file. Never put the key in the desktop bundle or a
browser request:

```dotenv
HIGGSFIELD_API_KEY=key-id:secret
AIVATAR_PRESENTER_PROVIDER=authorized_higgsfield
HIGGSFIELD_MODEL=wan/v2.7/image-to-video
```

The default model is the documented Higgsfield image-to-video endpoint that accepts an
`audio_url`. The model path is configurable because the provider catalog changes. A reference
image is required on the selected avatar (`reference_image_path`).

The server uses Higgsfield's signed upload flow for the reference image and scene WAV, then polls
the returned request status URL. The API key is never returned by `/providers`, `/infrastructure`,
or the desktop app.

HeyGen remains registered as an explicit fallback/compatibility provider for existing avatars, but
new avatars default to `authorized_higgsfield`.

## Important limitation

Higgsfield's documented public API is model-specific. The default image-to-video model accepts
audio, but the public schema does not promise HeyGen-style phoneme-level lip synchronization. The
adapter therefore records the selected model in asset metadata and Aivatar's normal QC must verify
mouth motion, frame integrity, duration, and audio alignment before a production export is used.
