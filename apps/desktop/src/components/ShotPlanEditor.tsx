import { memo, useEffect, useRef, useState } from "react";
import { MatchPreview, MatchRights, ShotAssetPicker, type LibraryMatch, type ShotLibrary } from "./ShotLibrary";
import type { LibraryItem } from "./AssetLibrary";

const schema = "aivatar.shot-plan.v1";
const labels = {
  intent: "Intent", subject: "Subject", setting: "Setting", action: "Action",
  camera: "Camera", motion: "Motion", framing: "Framing", source_preference: "Preferred source",
  must_show: "Must show", must_avoid: "Must avoid", factual_accuracy: "Factual accuracy",
};
const sources = {
  presenter: "Presenter", generated: "Generated", stock: "Stock", upload: "Upload",
  graphic: "Graphic", screen_recording: "Screen recording", archive: "Archive",
};
type Field = keyof typeof labels;
const fields = Object.keys(labels) as Field[];
const limit = (field: Field) => field === "motion" ? 40 : 500;
type Beat = { id: number; kind: string; text: string };
type Shot = Record<Field, string> & {
  ordinal: number; start: number; end: number; duration: number; narration: string; type: string;
  beat_ids: number[]; beat_kind: string; role: string; category: string; visual_prompt: string;
};
export type ShotPlan = {
  plan_id: string; beats: Beat[]; scenes: Shot[];
  library_id?: string | null; library_matches?: LibraryMatch[];
};
export type ShotEdit = { ordinal: number } & Partial<Record<Field, string>>;

function validate(field: Field, value: unknown, ordinal: number) {
  const name = `Shot ${ordinal} · ${labels[field]}`;
  if (typeof value !== "string" || !value.trim()) return `${name} needs a value.`;
  if (value.trim().length > limit(field)) return `${name} must be ${limit(field)} characters or fewer.`;
  if (field === "source_preference" && !Object.hasOwn(sources, value)) return `${name} is invalid.`;
  return "";
}

export function shotEditError(edits: ShotEdit[]) {
  for (const edit of edits) {
    for (const field of fields) {
      if (edit[field] === undefined) continue;
      const problem = validate(field, edit[field], edit.ordinal);
      if (problem) return problem;
    }
  }
  return "";
}

// Saved model snapshots may include nulls for every unspecified override.
export function sparseEdits(edits: ShotEdit[]) {
  return edits.map(edit => {
    const result: ShotEdit = { ordinal: edit.ordinal };
    for (const key of fields) if (edit[key] != null) result[key] = edit[key];
    return result;
  }).filter(edit => Object.keys(edit).length > 1);
}

const editMap = (edits: ShotEdit[]) => new Map(edits.map(edit => [edit.ordinal, edit]));
const beatData = ({ id, kind, text }: Beat) => ({ id, kind, text });
const shotData = (shot: Shot) => ({
  ordinal: shot.ordinal, start: shot.start, end: shot.end, duration: shot.duration,
  narration: shot.narration, type: shot.type, beat_ids: shot.beat_ids, beat_kind: shot.beat_kind,
  role: shot.role, category: shot.category,
});

function downloadPlan(plan: ShotPlan, edits: Map<number, ShotEdit>) {
  // Export editorial data only. Never copy production settings, media paths or profile snapshots.
  const scenes = plan.scenes.map(shot => {
    const edit = edits.get(shot.ordinal);
    const direction = Object.fromEntries(fields.map(key => [key, edit?.[key]?.trim() ?? shot[key]]));
    return { ...shotData(shot), ...direction };
  });
  const data = { schema, plan_id: plan.plan_id, beats: plan.beats.map(beatData), scenes };
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = "aivatar-shot-plan.json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function matches(item: unknown, fixed: Record<string, unknown>, required: string[], metadata: string[]) {
  if (!item || typeof item !== "object" || Array.isArray(item)) return false;
  const data = item as Record<string, unknown>;
  return Object.keys(data).every(key => Object.hasOwn(fixed, key) || required.includes(key) || metadata.includes(key))
    && Object.entries(fixed).every(([key, value]) => JSON.stringify(data[key]) === JSON.stringify(value))
    && required.every(key => Object.hasOwn(data, key));
}

// Server downloads also carry display metadata and, after render, measured timestamps.
// Validate the original narration and cut boundaries. Only direction fields become overrides.
const planMetadata = ["duration", "name", "mode", "script", "profiles", "layout", "aspect_ratio",
  "scene_seconds", "narration_tone", "audience", "library_id", "library_matches", "fallback_collection"];
const beatMetadata = ["start_word", "end_word", "shot_ordinals", "roles"];
const shotMetadata = ["start_word", "end_word", "aspect_ratio", "layout_json", "edited_fields", "visual_prompt"];

function readPlan(text: string, plan: ShotPlan, submitted: ShotEdit[]) {
  const data = JSON.parse(text);
  if (data?.schema !== schema || data.plan_id !== plan.plan_id)
    throw new Error("This file does not match the current plan. Download the current JSON to edit it.");
  const serverExport = typeof data.script === "string" && Number.isFinite(data.duration);
  if (serverExport && data.script.trim().split(/\s+/).join(" ") !== plan.beats.map(beat => beat.text).join(" ").trim().split(/\s+/).join(" "))
    throw new Error("Keep the original narration. Review a new script before editing its shots.");
  if (!matches(data, { schema, plan_id: plan.plan_id }, ["beats", "scenes"], serverExport ? planMetadata : [])
    || !Array.isArray(data.beats) || !Array.isArray(data.scenes)
    || data.beats.length !== plan.beats.length || data.scenes.length !== plan.scenes.length
    || plan.beats.some((beat, index) => !matches(data.beats[index], beatData(beat), [], serverExport ? beatMetadata : [])))
    throw new Error("Keep the original beats and shot list. Only shot direction can change.");
  const applied = editMap(submitted);
  const edits: ShotEdit[] = [];
  plan.scenes.forEach((shot, index) => {
    const item = data.scenes[index];
    const fixed = shotData(shot);
    if (serverExport && item) {
      const { start, end, duration } = item;
      if (![start, end, duration].every(Number.isFinite) || start !== (data.scenes[index - 1]?.end ?? 0)
        || end <= start || Math.abs(end - start - duration) > .002
        || (index === plan.scenes.length - 1 && Math.abs(end - data.duration) > .002))
        throw new Error(`Shot ${shot.ordinal} has invalid timing.`);
      Object.assign(fixed, { start, end, duration });
    }
    if (!matches(item, fixed, fields, serverExport ? shotMetadata : []))
      throw new Error(`Shot ${shot.ordinal} has missing, extra or changed read-only fields.`);
    const edit: ShotEdit = { ...applied.get(shot.ordinal), ordinal: shot.ordinal };
    for (const key of fields) {
      const problem = validate(key, item[key], shot.ordinal);
      if (problem) throw new Error(problem);
      const value = item[key].trim();
      if (value !== shot[key]) edit[key] = value;
    }
    if (Object.keys(edit).length > 1) edits.push(edit);
  });
  return edits;
}

const pretty = (value: string) => value.replaceAll("_", " ");
const shotTypes: Record<string, string> = {
  PRESENTER: "Host only", FULL_VISUAL: "B-roll", SPLIT: "Host + B-roll · Split", PIP: "Host + B-roll · PiP",
};
function time(seconds: number) {
  const tenths = Math.round(seconds * 10);
  return `${Math.floor(tenths / 600)}:${((tenths % 600) / 10).toFixed(1).padStart(4, "0")}`;
}

const ShotRow = memo(function ShotRow({ shot, edit, open, select, match, choice, replacement, pending }: {
  shot: Shot; edit?: ShotEdit; open?: boolean; select?: (ordinal: number | null) => void;
  match?: LibraryMatch; choice?: string; replacement?: LibraryItem; pending?: boolean;
}) {
  const changed = edit && fields.some(key => edit[key] != null && edit[key] !== shot[key]);
  const content = <>
      <span className="cs-shot-number">{String(shot.ordinal).padStart(2, "0")}</span>
      <span className="cs-shot-copy">
        <span className="cs-shot-meta">
          <strong>{shotTypes[shot.type] ?? pretty(shot.type)}</strong>
          <span>{time(shot.start)}–{time(shot.end)} · {Number(shot.duration.toFixed(2))}s</span>
          {edit && <em>{changed ? "Changed" : "Edited"}</em>}
        </span>
        <span className="cs-shot-narration">{shot.narration}</span>
        <span className="cs-shot-meta">Beat {shot.beat_ids.join(", ")} · {pretty(shot.beat_kind)} · {pretty(shot.role)}</span>
        <span className="cs-shot-meta">{edit?.camera ?? shot.camera} · Prefers {pretty(edit?.source_preference ?? shot.source_preference)}</span>
        {match && <MatchPreview match={match} pending={pending} choice={choice} replacement={replacement} />}
      </span>
  </>;
  return <li>
    {select ? <button type="button" className="cs-shot-row" aria-expanded={open}
      onClick={() => select(open ? null : shot.ordinal)}>
      {content}
      <span className="cs-shot-toggle">{open ? "Close" : "Edit"}</span>
    </button> : <>
      <div className="cs-shot-row">{content}</div>
      {match && <MatchRights item={match} />}
      <details className="cs-shot-context">
        <summary>Review direction for shot {shot.ordinal}</summary>
        {fields.map(key => <p key={key}><strong>{labels[key]}</strong> · {pretty(shot[key])}</p>)}
      </details>
    </>}
  </li>;
});

export function ReviewedShots({ plan }: { plan: ShotPlan }) {
  const matches = new Map(plan.library_matches?.map(match => [match.ordinal, match]));
  return <ol className="cs-shot-list" aria-label="Updated shots">
    {plan.scenes.map(shot => <ShotRow key={shot.ordinal} shot={shot} match={matches.get(shot.ordinal)} />)}
  </ol>;
}

type EditorProps = {
  plan: ShotPlan; edits: ShotEdit[]; submitted: ShotEdit[]; busy: boolean; pending: boolean;
  library?: ShotLibrary;
  demo: boolean;
  change: (edits: ShotEdit[]) => void;
  work: (action: () => Promise<void>) => Promise<void>;
};

export function ShotPlanEditor({ plan, edits, submitted, busy, pending, change, work, library, demo }: EditorProps) {
  const [selected, select] = useState<number | null>(null);
  const [feedback, setFeedback] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);
  useEffect(() => setFeedback(""), [plan]);
  const byShot = editMap(edits);
  const shot = plan.scenes.find(item => item.ordinal === selected);
  const edit = shot && byShot.get(shot.ordinal);
  const matches = new Map(library && plan.library_matches?.map(match => [match.ordinal, match]));
  const items = new Map(library?.items.map(item => [item.id, item]));
  const selectedMatch = shot && matches.get(shot.ordinal);
  const problem = shotEditError(edits);

  function update(shot: Shot, key: Field, value: string) {
    const next = { ...edit, ordinal: shot.ordinal, [key]: value };
    if (value === shot[key] && submitted.find(item => item.ordinal === shot.ordinal)?.[key] == null)
      delete next[key];
    if (Object.keys(next).length === 1) byShot.delete(shot.ordinal);
    else byShot.set(shot.ordinal, next);
    setFeedback("");
    change([...byShot.values()]);
  }

  async function importFile(file: File) {
    try {
      const next = readPlan(await file.text(), plan, submitted);
      if (!fileInput.current) return;
      change(next);
      const changed = next.find(edit => {
        const original = plan.scenes.find(scene => scene.ordinal === edit.ordinal);
        return fields.some(key => edit[key] != null && edit[key] !== original?.[key]);
      });
      if (changed) select(changed.ordinal);
      setFeedback(changed ? "Imported direction. Review changes before saving." : "Imported plan matches the reviewed direction.");
    } catch (error) {
      setFeedback(error instanceof SyntaxError ? "Choose a valid shot plan JSON file."
        : error instanceof Error ? error.message : "Could not read this file.");
    }
  }

  return <fieldset disabled={busy} className="cs-shot-plan">
    <legend>Shot plan</legend>
    <div className="cs-shot-actions">
      <span>{plan.beats.length} {plan.beats.length === 1 ? "beat" : "beats"} · {plan.scenes.length} {plan.scenes.length === 1 ? "shot" : "shots"}</span>
      <button className="cs-link" type="button" disabled={!!problem} onClick={() => downloadPlan(plan, byShot)}>Download JSON</button>
      <button className="cs-link" type="button" onClick={() => fileInput.current?.click()}>Import JSON</button>
      <input hidden type="file" ref={fileInput} accept=".json,application/json" aria-label="Import shot plan JSON"
        onChange={event => {
          const file = event.target.files?.[0];
          event.target.value = "";
          if (file) void work(() => importFile(file));
        }} />
    </div>
    <p className="cs-muted">Select a shot to edit its direction{library && " or replace its B-roll"}. Import a matching JSON file to replace direction edits. Narration, timing and shot types stay fixed.</p>
    {feedback && <p className="cs-shot-feedback" role="status">{feedback}</p>}
    <ol className="cs-shot-list" aria-label="Planned shots">
      {plan.scenes.map(scene => {
        const choice = library?.choices[scene.ordinal];
        return <ShotRow key={scene.ordinal} shot={scene} edit={byShot.get(scene.ordinal)}
          open={selected === scene.ordinal} select={select} match={matches.get(scene.ordinal)}
          pending={pending} choice={choice} replacement={choice ? items.get(choice) : undefined} />;
      })}
    </ol>
    {shot && <section className="cs-shot-inspector" aria-label={`Edit shot ${shot.ordinal}`}>
      <div className="cs-shot-actions">
        <h3>Shot {shot.ordinal} · {pretty(shot.category)}</h3>
        <button className="cs-link" type="button" onClick={() => select(null)}>Close editor</button>
      </div>
      <p className="cs-shot-narration">{shot.narration}</p>
      <details className="cs-shot-context">
        <summary>See linked beats</summary>
        {plan.beats.filter(beat => shot.beat_ids.includes(beat.id)).map(beat =>
          <p key={beat.id}><b>{beat.id} · {pretty(beat.kind)}</b> {beat.text}</p>)}
      </details>
      {shot.type === "PRESENTER" && <p className="cs-muted">The host fills this shot. It uses no B-roll.</p>}
      {library && selectedMatch && <ShotAssetPicker library={library} match={selectedMatch} pending={pending} />}
      <div className="cs-shot-fields">
        {fields.map(key => {
          const value = edit?.[key] ?? shot[key];
          const invalid = Boolean(validate(key, value, shot.ordinal));
          return <label key={key} data-changed={value !== shot[key]} data-field={key}>
            <span>{labels[key]}{key === "motion" && " · 40 max"}</span>
            {key === "source_preference"
              ? <select aria-label={labels[key]} value={value} onChange={e => update(shot, key, e.target.value)}>
                  {Object.entries(sources).map(([id, title]) => <option key={id} value={id}>{title}</option>)}
                </select>
              : <textarea aria-label={labels[key]} rows={key === "motion" ? 1 : 2} maxLength={limit(key)} aria-invalid={invalid}
                  value={value} onChange={e => update(shot, key, e.target.value)}
                  onBlur={() => { if (value !== value.trim()) update(shot, key, value.trim()); }} />}
          </label>;
        })}
      </div>
      {!library && !pending && shot.type !== "PRESENTER" && shot.visual_prompt && <details className="cs-shot-context">
        <summary>Reviewed B-roll prompt</summary><p>{shot.visual_prompt}</p>
      </details>}
    </section>}
    {problem && <p role="alert" className="cs-job-error">{problem}</p>}
    <p className="cs-muted">{library
      ? "Review changes to refresh automatic matches. Manual selections stay with their shots until you reset them or change the cuts."
      : demo ? "Demo uploads cover B-roll in order. Other shots use test patterns."
      : "Source preferences are suggestions only. The selected generation provider determines the B-roll estimate."}</p>
  </fieldset>;
}
