import { useCallback, useEffect, useRef, useState } from "react";
import { request } from "../lib/api";
import { deliveryAspects, deliveryTiers } from "../lib/delivery";
import { BaseAccordion, BaseButton, BaseCheckbox, BaseSelect, BaseSlider, BaseTabs } from "./BaseControls";
import { StudioAssetRights } from "./StudioAssetRights";

import {
  CharacterEditor, ChannelEditor, LayoutPicker, ProfileHistory, characterImage, channelDefaults, profileLabel,
  type Catalog, type Character, type Channel
} from "./StudioProfiles";

type Production = { id: string; channel_id: string; name: string; script: string; state: string; error?: string; expected_duration: number; final_duration?: number; production_json: Record<string, any> };
type Job = { id: string; project_id: string; state: string; progress: number; error?: string; attempts: number; max_attempts: number; payload_json: {stage?: string} };
type Workspace = { production_profiles: Catalog; channels: Channel[]; characters: Character[]; projects: Production[]; jobs: Job[]; usage: { finished_minutes: number; reported_cost_usd: number; concurrent_projects: number; cost_note: string }; commercial?: any };
type Review = { uncovered_visual_count: number; estimated_render_credits: number; duration: number; word_count: number; ready: boolean; presenter_guard_estimate_usd: number; seedance_estimate_usd?: number; kling_estimate_usd?: number; blockers: string[]; warnings: string[]; timing_note: string; cost_note: string; scenes: { ordinal: number; start: number; end: number; type: string; narration: string; visual_prompt: string }[] };
const initialOptions = {
  ...channelDefaults(), name: "", script: "", avatar_id: "", scene_seconds: 12, broll_provider: "default",
  budget_usd: 50, background_color: "#f4d2dc", music_path: "", narration_path: "",
  transition_style: "crossfade", scene_direction_mode: "assisted",
  ugc_preset: "standard", asset_paths: [] as string[], mode: "production",
};

function SavedProfile({project}: {project: Production}) {
  const snapshot = project.production_json.profile_snapshot;
  if (!snapshot?.channel) return null;
  const {channel, character} = snapshot;
  return <p className="cs-muted">{channel.name} · v{channel.revision}
    {character && <> / {character.name} · v{character.revision}</>}</p>;
}
const seconds = (n: number) => `${Math.floor(n / 60)}:${Math.round(n % 60).toString().padStart(2, "0")}`;
const exportUrl = (id: string, kind: string) => `http://127.0.0.1:8765/studio/productions/${encodeURIComponent(id)}/files/${kind}`;

type SourceQuality = {
  name: string;
  scene?: number;
  state: string;
  width?: number;
  height?: number;
  fps?: number | null;
};

type RenderQuality = {
  mode?: string;
  delivery?: { width: number; height: number; fps: number; codec: string; pixel_format: string; sar: string; time_base: string };
  source_quality?: { state: string; sources: SourceQuality[] };
};

type ProductionDetail = { renders: { qc_json: RenderQuality }[] };

function PlanningEstimate({ review }: { review: Review }) {
  const broll = (review.kling_estimate_usd ?? 0) + (review.seedance_estimate_usd ?? 0);
  const presenter = review.presenter_guard_estimate_usd;
  const label = broll > 0 ? (presenter > 0 ? "B-roll + presenter estimate" : "B-roll estimate") : "presenter guard estimate";
  return <div><b>${(presenter + broll).toFixed(2)}</b><small>{label}</small></div>;
}

function DeliveryReport({ quality }: { quality?: RenderQuality }) {
  const delivery = quality?.delivery;
  const sources = quality?.source_quality;
  if (!delivery && !sources) return null;
  return <section aria-label="Export quality">
    {delivery && <p>
      <strong>{delivery.width} × {delivery.height} · {delivery.fps} fps</strong>
      <span className="cs-muted"> · {delivery.codec.toUpperCase()} · {delivery.pixel_format} · SAR {delivery.sar} · time base {delivery.time_base}</span>
    </p>}
    {sources && <details className="cs-details">
      <summary>Source quality · {sources.state}</summary>
      <ul className="cs-muted">{sources.sources.map((source, index) =>
        <li key={index}>
          {source.scene != null && <>Scene {source.scene} · </>}{source.name}
          {source.width && source.height ? <> · {source.width} × {source.height}</> : null}
          {source.fps ? <> · {Number(source.fps.toFixed(2))} fps</> : null}
          {" · "}{source.state}
        </li>)}</ul>
    </details>}
  </section>;
}

export function ChannelStudio() {
  const [tab, setTab] = useState("create");
  const [data, setData] = useState<Workspace | null>(null);
  const [channelId, setChannelId] = useState("");
  const [options, setOptions] = useState(initialOptions);
  const [reviewed, setReviewed] = useState<{body: string; plan: Review; draftId?: string} | null>(null);
  const [editingCharacter, setEditingCharacter] = useState<Character | null>(null);
  const [editingChannel, setEditingChannel] = useState<Channel | null>(null);
  const initialized = useRef(false);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [voicePreviewUrl, setVoicePreviewUrl] = useState("");
  const [directionBusy, setDirectionBusy] = useState(false);
  const [approved, setApproved] = useState(false);
  const [selected, setSelected] = useState<Production | null>(null);
  const [rightsProjectId, setRightsProjectId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ProductionDetail | null>(null);
  const refresh = useCallback(async () => {
    const next = await request<Workspace>("/studio/workspace");
    setData(next);
    if (!initialized.current && next.channels.length) {
      initialized.current = true;
      setChannelId(next.channels[0].id);
      setOptions(old => ({...old, ...channelDefaults(next.channels[0])}));
    }
    return next;
  }, []);
  useEffect(() => { void refresh().catch(e => setError(e.message)); }, [refresh]);
  useEffect(() => {
    if (!data?.jobs.some(j => ["QUEUED", "RUNNING"].includes(j.state))) return;
    const timer = window.setInterval(() => void refresh().catch(e => setError(e.message)), 3000);
    return () => window.clearInterval(timer);
  }, [data?.jobs, refresh]);
  useEffect(() => {
    if (!selected) return;
    const controller = new AbortController();
    void request<ProductionDetail>(`/studio/productions/${selected.id}`, { signal: controller.signal })
      .then(result => { if (!controller.signal.aborted) setDetail(result); })
      .catch(error => { if (!controller.signal.aborted) setError(error.message); });
    return () => controller.abort();
  }, [selected]);
  async function work(action: () => Promise<void>) {
    if (busyRef.current) return;
    busyRef.current = true; setBusy(true); setError(""); setNotice("");
    try { await action(); } catch(e) { setError(e instanceof Error ? e.message : "Could not complete this action"); }
    finally { busyRef.current = false; setBusy(false); }
  }
  function resetReview() {
    setReviewed(null); setApproved(false); setVoicePreviewUrl("");
  }
  function updateOptions(values: Partial<typeof initialOptions>) {
    setOptions(old => ({...old, ...values}));
    resetReview();
  }
  function change(key: keyof typeof initialOptions, value: string | number | boolean | string[]) {
    updateOptions({[key]:value});
  }
  function chooseChannel(id: string, profile = data?.channels.find(c => c.id === id)) {
    if (busyRef.current && !profile) return;
    setChannelId(id);
    setEditingCharacter(null);
    setEditingChannel(null);
    setRightsProjectId(null);
    resetReview();
    setOptions(old => ({
      ...initialOptions, ...channelDefaults(profile), name:old.name, script:old.script,
      mode:old.mode, avatar_id:id === channelId ? old.avatar_id : "",
    }));
  }
  function reuseProject(p: Production) {
    const saved = Object.fromEntries(Object.entries(p.production_json)
      .filter(([key]) => Object.hasOwn(initialOptions, key)));
    setOptions({...initialOptions, ...saved, avatar_id:saved.avatar_id || "",
      music_path:saved.music_path || "", narration_path:saved.narration_path || "", asset_paths:saved.asset_paths || []});
    resetReview();
    setTab("create");
    setNotice("Editing a new copy with the current profiles. The original production is unchanged.");
  }
  async function upload(file: File | undefined, kind: string, assign: (path: string) => void) {
    if (!file) return;
    await work(async () => {
      const result = await request<{path:string}>(`/studio/uploads/${kind}`, {method:"POST", headers:{"X-Filename":encodeURIComponent(file.name), "Content-Type":"application/octet-stream"}, body:file});
      assign(result.path); setNotice(`${file.name} is ready.`);
    });
  }
  async function uploadUgcAssets(files: FileList | null) {
    if (!files?.length) return;
    for (const file of Array.from(files)) {
      await upload(file, "asset", path => {
        setOptions(old => ({ ...old, asset_paths: [...old.asset_paths, path] }));
        setReviewed(null); setApproved(false);
      });
    }
  }
  async function saveDraft() {
    const saved = await request<{project:Production;review:Review}>("/studio/productions", {method:"POST",body:productionBody});
    setReviewed({body:productionBody, plan:saved.review, draftId:saved.project.id}); setApproved(false); await refresh(); return saved.project.id;
  }
  async function savedChannel(saved: Channel) {
    await refresh();
    chooseChannel(saved.id, saved);
    setTab(editingChannel ? "create" : "characters");
    setNotice(saved.name + " · v" + saved.revision + " saved. Channel defaults are ready to use.");
  }
  async function savedCharacter(saved: Character) {
    await refresh();
    setEditingCharacter(null);
    resetReview();
    setTab("create");
    setOptions(old => ({...old, avatar_id:saved.id}));
    setNotice(saved.name + " · v" + saved.revision + " saved and selected.");
  }
  const channel = data?.channels.find(c => c.id === channelId);
  const characters = data?.characters.filter(c => c.channel_id === channelId) || [];
  const host = characters.find(c => c.id === options.avatar_id);
  const productionBody = JSON.stringify({...options, channel_id:channelId, avatar_id:options.avatar_id || null,
    expected_channel_revision:channel?.revision, expected_character_revision:host?.revision,
    music_path:options.music_path || null, narration_path:options.narration_path || null});
  // Polls can change the active profile while a review request is in flight.
  const review = reviewed?.body === productionBody ? reviewed.plan : null;
  const projects = data?.projects.filter(p => p.channel_id === channelId && p.production_json?.script) || [];
  const wordCount = options.script.trim().split(/\s+/).filter(Boolean).length;
  async function previewVoice() {
    if (!options.script.trim()) return;
    await work(async () => {
      const c = characters.find(item => item.id === options.avatar_id);
      if (!c?.voice_provider || !c.voice_id?.trim()) throw new Error("Add a voice ID to this character before previewing.");
      if (c.voice_consent_status !== "confirmed") throw new Error("Confirm permission for this voice before previewing.");
      const result = await request<{preview_url:string}>("/studio/commercial/voice-preview", {method:"POST", body:JSON.stringify({text: options.script.slice(0, 650), avatar_id:c.id, channel_id:channelId, provider:c.voice_provider, voice_id:c.voice_id || null})});
      setVoicePreviewUrl(`http://127.0.0.1:8765${result.preview_url}`); setNotice("Voice preview ready. Review pacing before production.");
    });
  }
  async function assistDirection() {
    if (!options.script.trim()) return;
    setDirectionBusy(true); setError("");
    try {
      const result = await request<{scenes:{direction:string}[]}>("/studio/commercial/scene-direction", {method:"POST", body:JSON.stringify({script:options.script, visual_style:options.visual_style, scene_seconds:options.scene_seconds})});
      const direction = result.scenes.map((scene, index) => `Scene ${index + 1}: ${scene.direction}`).join("\n");
      change("visual_style", direction); setNotice("Scene direction suggested. Review it before saving.");
    } catch (e) { setError(e instanceof Error ? e.message : "Could not suggest scene direction"); }
    finally { setDirectionBusy(false); }
  }
  async function recommendMusic() {
    await work(async () => {
      const result = await request<{selected:string|null;note:string}>(`/studio/commercial/music/recommend?mood=${encodeURIComponent(options.music_mood)}`);
      if (result.selected) { change("music_path", result.selected); change("music_strategy", "automatic"); }
      setNotice(result.note);
    });
  }

  return <div className="channel-studio">
    <header className="cs-hero"><div><span className="cs-eyebrow">AIVATAR / CHANNEL STUDIO</span><h1>Your character. Every story.</h1><p>Build a recurring host, drop in a script, and produce a complete video.</p></div><span className="cs-local">Local workspace</span></header>
    <div className="cs-toolbar"><div className="cs-toolbar-select"><BaseSelect label="Channel" ariaLabel="Active channel" value={channelId} onChange={id => {if (!busy) chooseChannel(id);}} options={[{value:"",label:"Choose a channel"}, ...(data?.channels.map(c => ({value:c.id,label:c.name})) || [])]} /></div><BaseButton type="button" className="btn secondary" disabled={busy} onClick={() => {setEditingChannel(null); setTab("channels");}}>+ New channel</BaseButton><div className="cs-usage"><b>{data?.usage.finished_minutes ?? 0} min</b><span>finished · {data?.usage.concurrent_projects ?? "—"} concurrent jobs</span></div></div>
    <BaseTabs value={tab} onChange={setTab} items={[["create","Create video"],["characters",<>Characters<small>{characters.length}</small></>],["productions","Productions"],["channels","Channels"]].map(([value,label]) => ({value: String(value), label}))} />
    {error && <div className="cs-alert error" role="alert">{error}<button aria-label="Dismiss error" onClick={() => setError("")}>×</button></div>}
    {notice && <div className="cs-alert" role="status">{notice}</div>}
    {!data && !error && <p role="status">Connecting to your studio…</p>}
    {!channelId && tab !== "channels" && <div className="cs-empty"><h2>Start with a channel</h2><p>Each channel keeps its own characters, visual style and productions.</p><button className="btn" onClick={() => setTab("channels")}>Create your first channel</button></div>}
    {tab === "channels" && data && <div className="cs-columns">
      <ChannelEditor key={editingChannel?.id || "new"} current={editingChannel || undefined}
        catalog={data.production_profiles} busy={busy} work={work} saved={savedChannel} cancel={() => setEditingChannel(null)} />
      <section className="cs-card">
        <h2>Your channels</h2>
        {data.channels.map(c => <article className="cs-list-item cs-profile-row" key={c.id}>
          <div><b>{c.name} · v{c.revision}</b>
            <small>{profileLabel(c.niche)} · {profileLabel(c.production_mode)}</small>
            <small>{c.aspect_ratio} · {c.resolution} · {profileLabel(c.settings_json.layout || "auto")}</small>
            <ProfileHistory key={c.revision} profile={c} />
          </div>
          <span className="cs-actions">
            <button type="button" disabled={busy} className="cs-link" onClick={() => setEditingChannel(c)}>Edit</button>
            <button type="button" disabled={busy} className="btn secondary" onClick={() => {chooseChannel(c.id);setTab("create");}}>Open</button>
          </span>
        </article>)}
        <div className="cs-commercial"><h3>Commercial controls</h3><div className="cs-commercial-stats"><b>{data?.commercial?.credits ?? 0} credits</b><span>{data?.commercial?.credit_buckets?.monthly ?? 0} monthly</span><span>{data?.commercial?.credit_buckets?.pack ?? 0} prepaid</span><span>{data?.commercial?.subscription?.plan || "free"} plan</span><span>{data?.commercial?.members?.length || 0} member{data?.commercial?.members?.length === 1 ? "" : "s"}</span></div><p className="cs-muted">Voice previews, automatic music, transitions and scene direction are active. Stripe checkout requires server-side prices, credit allotments, and a webhook signing secret.</p></div></section></div>}
    {tab === "characters" && channelId && <div className="cs-columns">
      <CharacterEditor key={editingCharacter?.id || channelId} current={editingCharacter || undefined}
        channelId={channelId} work={work} busy={busy} saved={savedCharacter} cancel={() => setEditingCharacter(null)} />
      <section className="cs-card">
        <h2>Cast of {channel?.name}</h2>
        {!characters.length && <p className="cs-muted">Save a character once and reuse it across every episode.</p>}
        {characters.map(c => <article className="cs-character" key={c.id}>
          <div className="cs-avatar">{c.reference_image_path
            ? <img src={characterImage(c)} alt={c.name} /> : c.name.slice(0,1)}</div>
          <div>
            <h3>{c.name} · v{c.revision}</h3>
            <p>{c.settings_json.persona || "No persona set"}</p>
            <small>{c.settings_json.language || "Language not set"} · {c.presenter_provider === "authorized_heygen" ? "HeyGen" : "Higgsfield"} · {c.voice_provider}</small>
            <p>Likeness {c.likeness_consent_status} · Voice {c.voice_consent_status}</p>
            <ProfileHistory key={c.revision} profile={c} />
            <div className="cs-actions">
              <button disabled={busy} className="btn secondary" onClick={() => {change("avatar_id",c.id);setTab("create");}}>Use character</button>
              <button disabled={busy} className="cs-link" onClick={() => setEditingCharacter(c)}>Edit character</button>
            </div>
          </div>
        </article>)}
      </section>
    </div>}
    {tab === "create" && channelId && <div className="cs-columns"><section className="cs-card"><span className="cs-step">03 / TELL YOUR STORY</span><h2>From script to finished video</h2>
      {channel && <div className="cs-profile-bar">
        <span><b>{channel.name} · v{channel.revision}</b>{host && <> / {host.name} · v{host.revision}</>}</span>
        <button type="button" className="cs-link" disabled={busy}
          onClick={() => updateOptions({...channelDefaults(channel), music_path:"", ugc_preset:"standard"})}>Apply channel defaults</button>
      </div>}
      <label>Video title<input value={options.name} onChange={e => change("name",e.target.value)} placeholder="Give this episode a name" /></label><BaseSelect label="Character" value={options.avatar_id} onChange={value => change("avatar_id",value)} options={[{value:"",label:"No character · upload narration"},...characters.map(c => ({value:c.id,label:c.name + " · v" + c.revision}))]} />{options.mode === "production" && host && <p className="cs-muted">
        Voice {host.voice_consent_status} · Likeness {host.likeness_consent_status}
        {!host.voice_id?.trim() && !options.narration_path && " · Enter a voice ID or upload narration."}
        {" "}<button type="button" className="cs-link" onClick={() => {setEditingCharacter(host);setTab("characters");}}>Edit permissions</button>
      </p>}
      <label>Script<textarea className="cs-script" value={options.script} onChange={e => change("script",e.target.value)} placeholder="Paste the complete narration. Your words are preserved." /></label><div className="cs-script-meta"><span>{wordCount} words · ≈ {seconds(wordCount / options.words_per_minute * 60)}</span><label className="cs-import">Import .txt<input type="file" accept=".txt,text/plain" onChange={e => {const file=e.target.files?.[0];if(file) void file.text().then(text => change("script",text));}} /></label></div>
      <div className="cs-field-row"><BaseSelect label="Format" value={options.aspect_ratio} onChange={value => change("aspect_ratio",value)} options={deliveryAspects.map(value => ({value,label:value}))} /><BaseSelect label="Resolution" value={options.resolution} onChange={value => change("resolution",value)} options={deliveryTiers.map(tier => ({value: tier+"p", label: tier+"p"}))} /></div><BaseSelect label="Production style" value={options.ugc_preset} onChange={value => { change("ugc_preset",value); if (value === "creator_tutorial") { change("aspect_ratio","9:16"); change("scene_seconds",6); change("presenter_target",.55); change("layout","pip"); change("captions",true); change("music_strategy","automatic"); change("visual_style","Creator tutorial / UGC style: energetic hook, screen recording or phone footage, product close-ups, circular presenter picture-in-picture, bold readable captions, quick but smooth cuts, consistent lighting, no generated text inside images."); } }} options={[{value:"standard",label:"Standard production"},{value:"creator_tutorial",label:"Creator tutorial / UGC"}]} /><label>Audience<input maxLength={500} value={options.audience} onChange={e => change("audience",e.target.value)} /></label>
      <label>Narration tone<input maxLength={500} value={options.narration_tone} onChange={e => change("narration_tone",e.target.value)} /></label>
      <label>Visual direction<textarea maxLength={1000} value={options.visual_style} onChange={e => change("visual_style",e.target.value)} /></label><div className="cs-actions"><button type="button" className="btn secondary" disabled={directionBusy || !options.script.trim()} onClick={() => void assistDirection()}>{directionBusy ? "Suggesting…" : "Suggest scene direction"}</button></div>
      <LayoutPicker layout={options.layout} target={options.presenter_target} update={updateOptions} />
      <BaseSelect label="B-roll generation" value={options.broll_provider}
        onChange={value => change("broll_provider", value)}
        options={[
          { value: "default", label: "Default supporting visuals" },
          { value: "seedance_2_6", label: "Higgsfield · Seedance 2.6 video" },
          { value: "kling_v3_4k", label: "fal.ai · Kling V3 4K video" },
        ]} />
      {options.broll_provider === "kling_v3_4k" && options.mode === "production" && <p className="cs-muted">
        Uploaded visuals come first. For each remaining B-roll scene, Aivatar sends the scene prompt to fal.ai
        and requests native 4K video at $0.42 per second. Clips round up to whole seconds, from 3 to 15 seconds.
        {options.aspect_ratio === "4:5" && " Aivatar center-crops square video to 4:5."}
        {" "}Generation requires FAL_API_KEY on the server.
      </p>}
      {options.broll_provider === "seedance_2_6" && <p className="cs-muted">
        Uploaded visuals come first. Each remaining B-roll scene uses at least four seconds of paid video in production.
        {options.resolution === "1440p" && " Aivatar requests 4K and scales it down to 1440p."}
        {options.aspect_ratio === "4:5" && " Aivatar crops the 3:4 source to 4:5."}
      </p>}
      {options.layout !== "full_host" && <div className="cs-ugc-assets"><label>Supporting images and video clips<input type="file" accept="image/png,image/jpeg,image/webp,video/mp4,video/webm,video/quicktime" multiple disabled={busy} onChange={e => void uploadUgcAssets(e.target.files)} /></label><p className="cs-muted">Assets are used in scene order for B-roll, screen recordings, product shots, and phone footage. Aivatar normalizes them to the selected format and duration.</p>{options.asset_paths.length > 0 && <ul>{options.asset_paths.map((path, index) => <li key={path}>Asset {index + 1}: {path.split("/").pop()} <button type="button" className="cs-link" onClick={() => change("asset_paths", options.asset_paths.filter(item => item !== path))}>Remove</button></li>)}</ul>}</div>}
      <BaseAccordion title="Audio, captions, music and pacing"><div className="cs-field-row"><label>Words per minute<input type="number" min={80} max={220} value={options.words_per_minute} onChange={e => change("words_per_minute",Number(e.target.value))} /></label><label>Target scene length<input type="number" min={5} max={15} value={options.scene_seconds} onChange={e => change("scene_seconds",Number(e.target.value))} /></label></div><div className="cs-actions"><button type="button" className="btn secondary" disabled={busy || host?.voice_consent_status !== "confirmed" || !host.voice_id?.trim() || !options.script.trim()} onClick={() => void previewVoice()}>Preview selected voice</button>{voicePreviewUrl && <audio controls src={voicePreviewUrl} />}</div><label>Narration audio (optional)<input type="file" accept=".mp3,.wav,.m4a" disabled={busy} onChange={e => void upload(e.target.files?.[0],"narration",path => change("narration_path",path))} /></label>{options.narration_path && <button className="cs-link" onClick={() => change("narration_path","")}>Remove uploaded narration</button>}<div className="cs-field-row"><BaseSelect label="Music mode" value={options.music_strategy} onChange={value => change("music_strategy",value)} options={[{value:"off",label:"Off"},{value:"automatic",label:"Automatic local catalog"},{value:"uploaded",label:"Uploaded track"}]} /><label>Mood<input value={options.music_mood} onChange={e => change("music_mood",e.target.value)} /></label></div><div className="cs-actions"><button type="button" className="btn secondary" disabled={busy} onClick={() => void recommendMusic()}>Choose ambient music</button></div><label>Background music (optional)<input type="file" accept=".mp3,.wav,.m4a" disabled={busy} onChange={e => void upload(e.target.files?.[0],"music",path => change("music_path",path))} /></label>{options.music_path && <button className="cs-link" onClick={() => change("music_path","")}>Remove music</button>}<p className="cs-muted">Automatic selection only uses tracks in the licensed local music catalog. Music is ducked during speech.</p><label>Music level · {Math.round(options.music_volume*100)}%<BaseSlider ariaLabel="Music level" min={0} max={.4} step={.01} value={options.music_volume} onChange={value => change("music_volume",value)} /></label><BaseSelect label="Transitions" value={options.transition_style} onChange={value => change("transition_style",value)} options={[{value:"crossfade",label:"Smooth crossfade"},{value:"fade",label:"Fade"},{value:"wipeleft",label:"Wipe left"},{value:"slideright",label:"Slide right"},{value:"cut",label:"Hard cut"}]} /><BaseCheckbox checked={options.captions} onChange={checked => change("captions",checked)}>Burn captions into video</BaseCheckbox><div className="cs-field-row"><label>Caption size<input type="number" min={14} max={40} value={options.caption_size} onChange={e => change("caption_size",Number(e.target.value))} /></label><label>Split-layout background<input type="color" value={options.background_color} onChange={e => change("background_color",e.target.value)} /></label></div></BaseAccordion>
      <div className="cs-field-row"><label>Planning budget (USD)<input type="number" min={1} max={1000} value={options.budget_usd} onChange={e => change("budget_usd",Number(e.target.value))} /></label><BaseSelect label="Generation mode" value={options.mode} onChange={value => change("mode",value)} options={[{value:"production",label:"Production · paid providers"},{value:"demo",label:"Demo · test patterns and tone"}]} /></div><div className="cs-actions"><BaseButton type="button" className="btn" disabled={busy || !options.script.trim() || !options.name.trim()} onClick={() => void work(async () => {setReviewed({body:productionBody, plan:await request<Review>("/studio/plan",{method:"POST",body:productionBody})});setApproved(false);})}>{busy ? "Working…" : "Review production →"}</BaseButton><button className="btn secondary" disabled={busy || !options.script.trim() || !options.name.trim()} onClick={() => void work(async () => {await saveDraft();setNotice("Draft saved. No generation has started.");})}>Save draft</button></div></section>
      <section className="cs-card cs-review"><span className="cs-step">04 / REVIEW & GENERATE</span><h2>The production plan</h2>{!review ? <div className="cs-empty"><div className="cs-orbit">✦</div><h3>Your story, planned automatically</h3><p>Review timing, scene layouts and provider readiness before starting a render.</p><ol><li>Narration in your selected voice</li><li>Presenter and supporting visuals</li><li>Music, captions and MP4 export</li></ol></div> : <><div className="cs-stat-row"><div><b>{seconds(review.duration)}</b><small>estimated runtime</small></div><div><b>{review.scenes.length}</b><small>planned scenes</small></div><PlanningEstimate review={review} /></div><p className="cs-muted">{review.cost_note}</p>{review.estimated_render_credits > 0 && <p className="cs-muted">Estimated delivery: {review.estimated_render_credits} credits. The final charge is based on export duration.</p>}{review.blockers.length > 0 && <div className="cs-blockers"><b>Setup needed before production</b><ul>{review.blockers.map(s => <li key={s}>{s}</li>)}</ul></div>}{review.warnings.map(s => <p className="cs-muted" key={s}>{s}</p>)}<div className="cs-scenes">{review.scenes.map(s => <article key={s.ordinal}><span className="cs-scene-number">{String(s.ordinal).padStart(2,"0")}</span><div><small>{s.type.replaceAll("_"," ")} · {seconds(s.start)}–{seconds(s.end)}</small><p>{s.narration}</p></div></article>)}</div><p className="cs-muted">{review.timing_note}</p><BaseCheckbox checked={approved} onChange={setApproved}>I approve this script and the selected providers’ generation charges{options.mode === "demo" ? " (demo has no provider calls)" : ""}.</BaseCheckbox><button className="btn cs-generate" disabled={busy || !approved || !review.ready} onClick={() => void work(async () => {const id=reviewed?.draftId || await saveDraft();await request(`/studio/productions/${id}/generate`,{method:"POST",body:JSON.stringify({approved:true,reviewed_visual_count:review.uncovered_visual_count})});await refresh();setTab("productions");resetReview();setNotice("Production queued. Progress is saved automatically.");})}>Approve & generate video</button></>}</section></div>}
    {tab === "productions" && channelId && <section className="cs-card"><div className="cs-section-heading"><div><h2>Productions</h2><p>Saved drafts and render progress for {channel?.name}.</p></div><button className="btn secondary" disabled={busy} onClick={() => void work(async () => {await refresh();})}>Refresh</button></div>{projects.length === 0 && <div className="cs-empty"><h3>Your next video starts here</h3><p>Save a script or generate a production to see it here.</p><button className="btn" onClick={() => setTab("create")}>Create video</button></div>}{projects.map(p => {const job=data?.jobs.find(j => j.project_id === p.id); const active=job && ["RUNNING","QUEUED"].includes(job.state);return <article className="cs-production" key={p.id}><div className="cs-section-heading"><div><h3>{p.name}</h3><SavedProfile project={p}/><small>{p.production_json.mode === "demo" ? "DEMO · " : ""}{p.production_json.ugc_preset === "creator_tutorial" ? "UGC · " : ""}{seconds(p.final_duration || p.expected_duration)} · {p.production_json.aspect_ratio} · {p.production_json.resolution}</small></div><span className={`cs-status ${p.state === "COMPLETED" ? "done" : ""}`}>{job?.state || p.state}</span></div>{job && <><progress value={job.progress} max={1} aria-label={`${p.name} progress`} /><p className="cs-muted">{job.payload_json.stage || job.state}{active && " · You can leave this page while the API remains running."}</p></>}{(job?.error || p.error) && <p className="cs-job-error">{job?.error || p.error}</p>}<div className="cs-actions"><BaseButton type="button" className="btn secondary" aria-expanded={rightsProjectId === p.id} onClick={() => setRightsProjectId(current => current === p.id ? null : p.id)}>Asset rights</BaseButton>{p.state === "COMPLETED" && <><button className="btn" onClick={() => {setSelected(p);setDetail(null);}}>Preview</button><a className="btn secondary" href={exportUrl(p.id,"video")} download>Download MP4</a><a className="cs-link" href={exportUrl(p.id,"captions")} download>Captions</a><a className="cs-link" href={exportUrl(p.id,"plan")} download>Scene plan</a></>}{!active && <button className="btn secondary" disabled={busy} onClick={() => reuseProject(p)}>Use as new draft</button>}{active && <button className="cs-link" disabled={busy} onClick={() => void work(async () => {await request(`/jobs/${job.id}/cancel`,{method:"POST"});await refresh();setNotice("Cancellation requested. An in-flight provider request may finish before the job stops.");})}>Cancel at next stage</button>}</div>{rightsProjectId === p.id && <StudioAssetRights key={p.id} projectId={p.id} />}</article>;})}<p className="cs-muted">Reported provider cost: ${data?.usage.reported_cost_usd.toFixed(2)}. {data?.usage.cost_note}</p></section>}
    {selected && <div className="cs-modal" role="dialog" aria-modal="true" aria-label="Video preview">
      <div className="cs-card">
        <div className="cs-section-heading">
          <h2>{selected.name}</h2>
          <button className="btn secondary" onClick={() => setSelected(null)}>Close</button>
        </div>
        <video src={exportUrl(selected.id,"video")} controls />
        <DeliveryReport quality={detail?.renders[0]?.qc_json} />
        <p className="cs-muted">{selected.production_json.mode === "demo" ? "Demo output with test media only." : "Review lip sync, captions and visual consistency before publishing."}</p>
        <a className="btn" href={exportUrl(selected.id,"video")} download>Download MP4</a>
      </div>
    </div>}
  </div>;
}

