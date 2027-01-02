# Character and Channel Studio

Open **Channel Studio** in the desktop sidebar. A channel owns its characters and production defaults. Each saved episode records the revisions it used.

## Make a series

1. Choose **New channel**. Select a starting preset and adjust its niche, audience, narration tone, visual direction, consistency notes, music, pacing, captions, layout and delivery size. Applying a preset replaces the editable defaults in the form.
2. In **Characters**, create a recurring host. Set appearance, wardrobe, background, framing, movement, provider and voice ID. Add reference images you have permission to use. Studio keeps a primary image and supporting references. A single-image provider receives only the primary image. HeyGen uses the saved provider avatar ID.
3. Confirm voice and likeness rights separately when you have authorization. You can save a draft while permissions are pending. Use **Demo** for local test patterns and a tone.
4. In **Create video**, choose a character, enter the title and narration, and review the layout and estimated costs. Episode overrides leave channel defaults intact. **Apply channel defaults** restores those settings. **Save draft** records the settings without calling a provider.
5. In **Productions**, check the saved channel and character versions. Choose **Use as new draft** to reuse the episode settings with the current profiles. Replace the script and title, then review the new episode.

## Starting points

| Preset | Starting layout | Direction |
| --- | --- | --- |
| Documentary explainer | Automatic | Introduce each location before showing details |
| Wildlife and nature expert | Automatic, 1440p | Keep habitat, season and lighting consistent |
| Finance and business | Host with evidence | Keep supplied figures and chart scales visible |
| History | Split screen | Pair narration with period-appropriate references |
| Tutorial | Picture in picture | Leave room for the demonstration |
| Faceless educational | Voiceover only | Use diagrams and demonstrations throughout |

**Full host** places the presenter in every scene. **Voiceover only** keeps the host off screen. For mixed layouts, coverage rounds to whole scenes. Split screen uses equal regions. Host with evidence gives the supporting visual more room and fits its entire frame. Both stack vertically in portrait formats. Picture in picture overlays a smaller presenter.

Narration tone and language describe the intended performance. The current speech adapters use the selected voice and supplied text. They do not automatically change vocal delivery to match written direction. Automatic music uses the configured local catalog. Uploaded music is selected per episode.

## Permissions and revisions

- A change to an identity, provider or reference requires renewed permission for the affected use. Styling changes such as wardrobe can keep the existing grant. A hosted voice preview or generated narration needs a saved voice ID and confirmed voice rights. A generated presenter needs both grants. An uploaded narration track can be used without a character in voiceover-only mode.
- Revocation blocks future use of that grant, including cached presenter reuse. Reconfirming permission does not reactivate older drafts. Make a new draft and review it. Revocation cannot withdraw a request already sent to a provider or remove an exported file.
- Editing a profile creates a revision. Existing Studio drafts keep their saved creative settings. Keep referenced files available because revisions store paths. Projects that predate snapshots retain the legacy profile lookup.
- Studio rejects edits based on an outdated revision. Reload and review before saving again. The exported production plan and render history include the profile IDs and revision numbers.

## Verify locally

Use the Python and FFmpeg setup in the [README](../README.md). From the repository root run

```sh
python -m pytest -q tests/test_m2_*.py
python scripts/verify_studio_m2.py
```

The second command creates an isolated database under a new `workspace/m2-studio-*` folder. It renders two three-second 2560 × 1440 episodes at 30 fps, edits the profiles between renders, and checks that a third draft uses the new revisions. Open `review.png` to compare frames and `evidence.json` to inspect the output paths, delivery checks, profile versions and zero-credit result. This exercise verifies reuse with mock media. Visual likeness, vocal consistency and lip-sync require a separate authorized provider test.
