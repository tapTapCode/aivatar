# Choose approved B-roll in Channel Studio

The library belongs to the selected channel on the local Aivatar machine. The same workflow works for a receipt close-up, a field recording or a graphic.

## Add and review media

1. Choose the channel, open **Asset library** and select **Add asset**. Upload a PNG, JPEG, WebP, MP4, WebM or MOV up to 100 MB. Use an original you have permission to store. For stock, archive or generated material, supply a local copy.
2. Give it a descriptive title and select the source type. Record the source, owner, license or permission, restrictions and any expiry date. Selecting a source type does not grant permission. Save an unapproved item if details are still missing.
3. Add topics, the people, animals or objects depicted, the action, setting and intended use. Pick descriptive words that will appear in your narration. For example, tag an invoice with the item ordered and a river shot with the bird species and habitat.
4. To provide a backup, add a collection name such as “River cutaways” to several appropriate assets. A collection is available for fallback once it contains approved items.
5. Check the preview, dimensions, duration, warnings and terms. Confirm rights for this channel and choose **Save & approve**. Check attribution, territory and any limits on use yourself. Software cannot interpret the free-text restrictions or verify ownership.

Video previews have no audio and show up to two minutes. Studio renders from the original file. Do not move or replace the managed original. To use a new file, add it as a new asset and replace the shot selection. Licenses are valid through the entered day in UTC. Edit an item to revoke approval. Changing terms requires renewed confirmation.

## Review the shots

In **Create video**, enter your script and select **Approved library** under **B-roll source**. Choose a fallback collection only if its contents are suitable for this project. Select **Review production**.

- Studio matches the subject first, then considers the action, setting and intent. The matcher uses English metadata. It does not inspect the actual objects in a picture.
- For comparable matches, Studio favors approved uploads, licensed stock, archive material, reusable clips or graphics, generated stills, then generated motion. A closer match or unused shot can outrank a more generic or repeated one.
- Read the reason and restrictions for each proposed visual. Open a shot to choose a replacement. **Use automatic match** removes that override. Select **Review changes** and check the whole sequence before approving it.
- For an explainer, verify that the correct page and numbers remain readable. Studio fits documents and graphics inside the frame. For field footage, check the subject, action, direction of travel and clip length. Short clips can repeat.
- A missing match blocks generation unless you select a suitable approved replacement or a fallback. Library mode never sends a missing shot to a paid visual provider. Provider generation is a separate choice. Presenter and narration settings still apply.

## Saved work and delivery

You can save an incomplete draft. Use **Productions** to review the selections again or copy the draft to make changes. A queued render keeps the approved file for each shot even if a better match appears later. A changed recording can require a fresh review of the cuts.

Studio rechecks the original files, channel, approvals, expiry and revisions before work and again before delivery and billing. If an asset fails a check, review or replace it and approve the revised plan. An earlier approval cannot authorize a renewed license. A revoked grant cannot recall files already exported.

The production shot-plan export and render history record the selected assets and rights details. The shot editor's JSON import edits creative direction only. Choose replacement assets in Studio.

## Reproduce the acceptance check

Run `python scripts/verify_studio_m4.py` from the repository root with the project dependencies, FFmpeg and FFprobe installed. The script creates an isolated workspace, imports original illustrations, and renders a document explainer and an animated field-footage example using a test tone. It checks the selected originals against output frames and exercises replacement, fallback, revocation and expiry. Open the printed evidence file and the adjacent `review.png`. No hosted providers or production credits are used.
