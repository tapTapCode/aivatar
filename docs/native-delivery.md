# Native 1440p delivery

## One-minute check with public 4K imagery

This check uses four sections from [Tour of the Moon 4K Redux](https://science.nasa.gov/svs/tour-of-the-moon-4k-redux/), visualized by Ernie Wright at NASA's Scientific Visualization Studio. It uses only the picture track. See the [SVS usage notes](https://science.nasa.gov/svs/svs-faq/).

On macOS, download the [4K version without a title](https://assets.science.nasa.gov/content/dam/science/cds/svs/a000000/a004600/a004619/moontour_notitle_2160p30.mp4) as `moontour_notitle_2160p30.mp4`. Activate the project Python environment and make sure FFmpeg, ffprobe and the Samantha voice are installed.

```sh
python scripts/verify_native_m1.py ~/Downloads/moontour_notitle_2160p30.mp4
```

The script checks the file digest, extracts four clips without re-encoding, synthesizes narration locally and runs Studio production in a separate directory under the workspace. It disables billing and blocks generated visuals. No API credentials are needed.

The acceptance target is four native sources, 1,800 frames over 60 seconds, 2560 × 1440 at 30 fps with square pixels, H.264, AAC and regular timestamps. Both the inputs and output must decode fully. Check the review sheets, play the final MP4 and record the review separately from the automatic results in `evidence.json`. This exercises delivery from supplied media. A generated clip also requires the provider check below.

## Generate B-roll with fal.ai

Set `FAL_API_KEY` in the server environment or ignored local `.env` and restart the pipeline. Select **B-roll generation → fal.ai · Kling V3 4K video** in Studio. The selection applies to uncovered visual scenes. Uploads take priority. Presenter and voice choices are independent. Prompts can include narration text.

[Kling V3 4K through fal](https://fal.ai/models/fal-ai/kling-video/v3/4k/text-to-video/api) generates silent footage for Aivatar. It supports 16:9, 9:16 and 1:1. Studio crops a square clip for 4:5. Every tier uses the same 4K model. The estimate rounds each clip up to a whole second with a three-second minimum and a 15-second maximum. The published base rate is $0.42 per second and may change. Check the estimate before approving.

### Five-second live generation check

The existing M1 command accepts an explicit provider. Without that option it keeps the original [Seedance workflow](higgsfield-presenter.md).

```sh
python scripts/verify_seedance_m1.py --provider kling
```

Preflight checks readiness without submitting a job. Adding `--submit` authorizes one paid generation, estimated at $2.10 for five seconds. Rerunning with the same arguments resumes a saved fal request. An empty request ID means the submission outcome is uncertain. Check the fal dashboard before taking any action that could incur another charge. A failed Kling job is never resubmitted automatically.

Review the source and export in `workspace/m1-kling-1440p/`. The check requires provider, model, request ID, request settings, a full 3840 × 2160 source, 150 delivery frames and successful decoding. Play the MP4 and compare both contact sheets before accepting a live result.
