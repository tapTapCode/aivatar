# Plan and edit shots in Channel Studio

Aivatar keeps the narration you supply. It breaks the script into beats and shows which shots cover each beat. You can make and review a plan locally before starting a paid production.

## Review a script

1. In **Channel Studio → Create video**, enter the title and script. Choose a layout, frame shape and **Target shot length**. Start with five seconds. For a free rehearsal, choose **Demo**.
2. Select **Review production**. Read the narration beside each shot's time range, beat, role and proposed visual. Look for places where viewers need to see an action or inspect evidence.
3. Select a shot. Edit its intent, subject, setting, action, camera, motion, framing and preferred source. Specify what must appear, what to avoid and what needs factual verification.
4. Choose **Review changes** and check the costs. **Save reviewed draft** stores the plan without starting generation. Editing the plan clears the approval.
5. In **Productions**, use **Shot plan JSON** to download a saved plan. Use **Use as new draft** to make another version with the current channel and character settings.

For example, a tutorial host might ask why important alerts get buried. The second shot can show the user turning off project email while leaving direct messages on. The host can return to explain which alerts will still arrive. To show a real product accurately, supply an authorized screen recording and check that both controls remain visible in the chosen frame.

## How shots are chosen

- The planner uses sentence and clause boundaries and English cues for hooks, context, claims, explanations, evidence, examples, transitions and conclusions. Each beat links to its shot numbers and roles. Short beats can share a shot and longer beats can span several shots.
- With automatic layout, at least three shots and at least 25% host coverage, the planner reserves an introduction and a return when there is enough speech. It favors host interpretation for explanations and B-roll for evidence and examples. Explicit voiceover, host, split and inset layouts remain available.
- Shot targets run from three to six seconds. A recording shorter than three seconds stays intact. The planner uses recorded word times when available and otherwise estimates timing proportionally. A pause can have a cutaway with no repeated narration. Scripts without spaces between words may need manual review.
- Subject cues cover people, locations, wildlife, objects, tools, processes, documents, charts, interfaces, products and historical material. Framing accounts for 16:9, 9:16, 4:5 and 1:1. Check ambiguous subjects and abstract claims in the editor.
- Source preferences guide the shot. With the [approved library](ASSET_LIBRARY.md), Studio proposes eligible assets for each supporting shot. In provider mode, Studio can generate supporting media. Direct demo uploads play in shot order. Choosing an archive, graphic or screen recording does not acquire media, grant rights or verify facts. Check source material, sensitive claims, labels and numbers before publishing.

## Check framing, motion and captions

For wildlife shots that describe wings or flippers, the director requests a centered head-on view with room for both tips. Check the full stroke on the generated footage. If the animal turns or leaves the frame, adjust the shot and review the replacement.

Studio checks the first six seconds of lower-frame-rate video for rapid changes. When enough of the picture changes on consecutive frames, Studio repeats original frames as needed to reach 30 fps. This protects fast edges from optical-flow artifacts, though movement can look less smooth. Slower footage still uses optical flow.

Studio fits captions to each reviewed shot after it times the recording. It uses aligned provider word times when available and estimates spacing within each shot otherwise. Silent cutaways get no text. The burned-in captions and both subtitle downloads use the same cues.

## Exchange edits as JSON

Use **Download JSON** in the editor and keep an original copy. Edit only the direction fields in `scenes`. **Import JSON** replaces pending direction edits for a matching plan. Both the editor download and the saved production export use `aivatar.shot-plan.v1`. The latter also includes project information and, after rendering, recorded timings.

Keep the script, beat links, shot order, types, times and plan ID intact. Only direction changes are applied. Studio binds edits to the reviewed words and layout so an edit cannot silently move to different narration. If a change invalidates the plan, review the new cut and reapply the relevant direction.

## Timing and approval

The review estimates shot counts and costs. Studio checks the plan again against the recording before requesting presenter or supporting visuals. If additional paid shots or a higher video estimate require approval, open **Productions → Review updated plan** and check the new totals. **Approve updated plan** reuses the saved recording. If the recording needs different cuts, Studio rebuilds them from the saved audio. Edits follow matching words and host roles. Studio lists original shot numbers for any edits left out, which stay in the draft. Expand each revised shot to check its direction before approving. The original approval cannot start the revised render. Project budgets and provider estimates are local safeguards. Actual provider charges can vary.

Previously saved jobs without a director version and clients requesting 7–15 second takes keep their original planning behavior. Choose a 3–6 second target in a new Studio draft to use the shot editor.

## Reproduce the offline check

With the project Python dependencies, FFmpeg and FFprobe installed, run `python scripts/verify_studio_m3.py` from the repository root. The script checks six scripts across four frame shapes, exports draft plans and renders one edited tutorial. It prints the path to `evidence.json`. The adjacent `review.png` shows the mock host, an original interface demonstration and the host return. Test patterns and a tone stand in for a live presenter and voice.
