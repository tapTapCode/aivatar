import { useEffect, useRef, useState } from "react";
import { request } from "../lib/api";
import { deliveryAspects, deliveryTiers } from "../lib/delivery";
import { BaseButton, BaseCheckbox, BaseSelect, BaseSlider } from "./BaseControls";

type Topic = {
  niche: string;
  production_mode: string;
  aspect_ratio: string;
  resolution: string;
  settings_json: Record<string, any>;
};
export type Preset = Topic & { id: string; label: string };
export type Catalog = { presets: Preset[]; production_modes: string[]; niches: string[] };
export type Channel = Topic & { id: string; name: string; style_preset: string; revision: number };
export type Character = {
  id: string; revision: number; channel_id: string; name: string;
  presenter_provider: string; provider_avatar_id: string | null; reference_image_path: string | null;
  voice_provider: string; voice_id: string | null;
  likeness_consent_status: string; voice_consent_status: string;
  settings_json: Record<string, any>;
};
type EditorProps<T> = {
  current?: T;
  busy: boolean;
  work: (action: () => Promise<void>) => Promise<void>;
  saved: (profile: T) => Promise<void>;
  cancel: () => void;
};

export const profileLabel = (value: string) => value.replaceAll("_", " ");
const choices = (values: readonly string[]) => values.map(value => ({ value, label: profileLabel(value) }));

export const layoutChoices = [
  {value:"auto", label:"Automatic"},
  {value:"full_host", label:"Full host"},
  {value:"split_screen", label:"Split screen"},
  {value:"pip", label:"Picture in picture"},
  {value:"host_with_evidence", label:"Host with evidence"},
  {value:"voiceover_only", label:"Voiceover only"},
];

export function layoutSettings(layout: string, target: number) {
  if (layout === "voiceover_only") return { layout, presenter_target: 0 };
  if (layout === "full_host") return { layout, presenter_target: 1 };
  return { layout, presenter_target: layout === "auto" ? target : target || 0.3 };
}

export function LayoutPicker({ layout, target, update }: {
  layout: string; target: number; update: (settings: ReturnType<typeof layoutSettings>) => void;
}) {
  return <div className="cs-layout-picker">
    <BaseSelect label="Host layout" options={layoutChoices} value={layout}
      onChange={value => update(layoutSettings(value, layout === "full_host" || layout === "voiceover_only" ? 0.3 : target))} />
    {layout === "voiceover_only" ? <p className="cs-muted">Use a character’s authorized voice or upload narration. No host appears on screen.</p>
      : layout === "full_host" ? <p className="cs-muted">The host fills every scene. Supporting visuals are unused.</p>
      : <>
        <label>Presenter coverage · {Math.round(target * 100)}%
          <BaseSlider ariaLabel="Presenter coverage" min={layout === "auto" ? 0 : 0.05} max={1} step={0.05}
            value={target} onChange={value => update(layoutSettings(layout, value))} />
        </label>
        <p className="cs-muted">{layout === "host_with_evidence"
          ? "Pair your host with a chart, document or image. Add the supporting visuals in scene order."
          : "Coverage rounds to whole scenes. Other scenes use supporting visuals."}</p>
      </>}
  </div>;
}

export function channelDefaults(channel?: Topic) {
  const s = channel?.settings_json || {};
  return {
    aspect_ratio: channel?.aspect_ratio || "16:9", resolution: channel?.resolution || "1080p",
    audience: s.audience ?? "", narration_tone: s.narration_tone ?? "",
    visual_style: s.visual_style || "Cinematic documentary, natural lighting, consistent warm colors",
    words_per_minute: s.words_per_minute ?? 145,
    music_strategy: s.music_strategy || "off", music_volume: s.music_volume ?? .12, music_mood: s.music_mood || "calm documentary",
    captions: s.captions ?? true, caption_size: s.caption_size ?? 22,
    ...layoutSettings(s.layout || "auto", s.presenter_target ?? 0.3),
  };
}

function topicForm(topic?: Topic) {
  const { aspect_ratio, resolution, ...defaults } = channelDefaults(topic);
  return { aspect_ratio, resolution, ...defaults, consistency: topic?.settings_json.consistency ?? "",
    niche: topic?.niche || "general", production_mode: topic?.production_mode || "documentary_explainer" };
}

export function ChannelEditor({ current, catalog, busy, work, saved, cancel }: EditorProps<Channel> & { catalog: Catalog }) {
  const presets = catalog.presets || [];
  const source = current || presets.find(p => p.id === "documentary_explainer") || presets[0];
  const [name, setName] = useState(current?.name || "");
  const [preset, setPreset] = useState(current?.style_preset || source?.id || "documentary");
  const [form, setForm] = useState(() => topicForm(source));
  const update = (fields: Partial<typeof form>) => setForm(old => ({ ...old, ...fields }));
  function save() {
    const { niche, production_mode, aspect_ratio, resolution, ...settings_json } = form;
    return work(async () => {
      const body = { name: name.trim(), style_preset: preset, niche, production_mode, aspect_ratio, resolution,
        expected_revision: current?.revision, settings_json };
      const result = await request<Channel>(current ? "/studio/channels/" + current.id : "/channels",
        { method: current ? "PATCH" : "POST", body: JSON.stringify(body) });
      await saved(result);
    });
  }
  return <form className="cs-card cs-profile" onSubmit={event => {event.preventDefault(); void save();}}>
    <span className="cs-step">01 / CHANNEL PROFILE</span>
    <h2>{current ? "Edit channel · v" + current.revision : "Create a channel"}</h2>
    <label>Channel name<input required maxLength={160} value={name} onChange={e => setName(e.target.value)} placeholder="Everyday Discoveries" /></label>
    {presets.length > 0 && <fieldset className="cs-presets">
      <legend>Start from a topic preset</legend>
      <p className="cs-muted">Choosing a preset replaces the defaults below. Customize them before saving.</p>
      <div>{presets.map(p => <button type="button" key={p.id} aria-pressed={p.id === preset}
        onClick={() => {setPreset(p.id); setForm(topicForm(p));}}>{p.label}</button>)}</div>
    </fieldset>}
    <div className="cs-field-row">
      <div><BaseSelect label="Niche" options={choices(catalog.niches)} value={form.niche} onChange={niche => update({niche})} /></div>
      <div><BaseSelect label="Production mode" options={choices(catalog.production_modes)} value={form.production_mode} onChange={production_mode => update({production_mode})} /></div>
    </div>
    <label>Audience<input value={form.audience} maxLength={500} placeholder="Curious adults new to the topic" onChange={e => update({audience:e.target.value})} /></label>
    <label>Narration tone<input value={form.narration_tone} maxLength={500} placeholder="Conversational, calm and direct" onChange={e => update({narration_tone:e.target.value})} /></label>
    <label>Visual style<textarea required value={form.visual_style} maxLength={1000} onChange={e => update({visual_style:e.target.value})} /></label>
    <label>Keep consistent across episodes<textarea value={form.consistency} maxLength={1000}
      placeholder="Use earth tones, natural light and restrained camera movement." onChange={e => update({consistency:e.target.value})} /></label>
    <h3>Delivery defaults</h3>
    <div className="cs-field-row">
      <div><BaseSelect label="Format" options={choices(deliveryAspects)} value={form.aspect_ratio} onChange={aspect_ratio => update({aspect_ratio})} /></div>
      <div><BaseSelect label="Resolution" options={choices(deliveryTiers.map(t => t + "p"))} value={form.resolution} onChange={resolution => update({resolution})} /></div>
    </div>
    <LayoutPicker layout={form.layout} target={form.presenter_target} update={update} />
    <div className="cs-field-row">
      <div><BaseSelect label="Music" options={[{value:"off",label:"Off"},{value:"automatic",label:"Automatic"},{value:"uploaded",label:"Upload per episode"}]}
        value={form.music_strategy} onChange={music_strategy => update({music_strategy})} /></div>
      <label>Music mood<input required minLength={2} maxLength={120} value={form.music_mood} onChange={e => update({music_mood:e.target.value})}/></label>
    </div>
    <label>Music level · {Math.round(form.music_volume * 100)}%
      <BaseSlider ariaLabel="Default music level" value={form.music_volume} min={0} max={0.4} step={0.01} onChange={music_volume => update({ music_volume })} />
    </label>
    <BaseCheckbox checked={form.captions} onChange={captions => update({captions})}>Burn captions into the video</BaseCheckbox>
    <div className="cs-field-row">
      <label>Words per minute<input type="number" required min={80} max={220} value={form.words_per_minute} onChange={e => update({words_per_minute:Number(e.target.value)})} /></label>
      <label>Caption size<input type="number" disabled={!form.captions} required min={14} max={40} value={form.caption_size} onChange={e => update({caption_size:Number(e.target.value)})} /></label>
    </div>
    <div className="cs-actions">
      <BaseButton type="submit" className="btn" disabled={busy || !name.trim()}>{current ? "Save channel changes" : "Create channel"}</BaseButton>
      {current && <button type="button" className="btn secondary" onClick={cancel}>Cancel edit</button>}
    </div>
  </form>;
}

export const characterImage = (c: Character, index = 0) =>
  "http://127.0.0.1:8765/studio/characters/" + encodeURIComponent(c.id) + "/image?index=" + index + "&revision=" + c.revision;

function references(character?: Character): string[] {
  const others = character?.settings_json.reference_images;
  return [...new Set<string>([character?.reference_image_path, ...(Array.isArray(others) ? others : [])].filter(Boolean))];
}

function characterForm(c?: Character) {
  const s = c?.settings_json || {};
  return {
    name: c?.name || "", presenter_provider: c?.presenter_provider || "authorized_higgsfield",
    provider_avatar_id: c?.provider_avatar_id || "", voice_provider: c?.voice_provider || "ai33",
    voice_id: c?.voice_id || "", reference_images: references(c),
    persona: s.persona ?? "Warm, clear and trustworthy", language: s.language ?? "English",
    appearance: s.appearance ?? "", wardrobe: s.wardrobe ?? "", background: s.background ?? "",
    framing: s.framing ?? "", consistency: s.consistency ?? "",
    motion: s.motion ?? s.higgsfield_motion_prompt ?? "Natural blinking, subtle head movement, relaxed shoulders and restrained hand gestures.",
    likeness_consent_status: c?.likeness_consent_status || "pending",
    voice_consent_status: c?.voice_consent_status || "pending",
  };
}

function Permission({kind, status, update}: {kind: string; status: string; update: (value: string) => void}) {
  return <div className="cs-permission">
    <BaseCheckbox checked={status === "confirmed"} onChange={value => update(value ? "confirmed" : "pending")}>
      I have permission to use this character’s {kind}.
    </BaseCheckbox>
    {status === "confirmed"
      ? <button type="button" className="cs-link" onClick={() => update("revoked")}>Revoke {kind} permission</button>
      : <small>{status === "revoked" ? "Revoked" : "Pending"}</small>}
  </div>;
}

export function CharacterEditor({ current, channelId, busy, work, saved, cancel }: EditorProps<Character> & { channelId: string }) {
  const [form, setForm] = useState(() => characterForm(current));
  const previews = useRef(new Map<string,string>());
  // Never echo saved grants as fresh consent if an edit normalizes a legacy identity.
  const permissionsEdited = useRef({likeness:false, voice:false});
  const savedImages = references(current);
  useEffect(() => {
    const urls = previews.current;
    return () => urls.forEach(url => URL.revokeObjectURL(url));
  }, []);
  const update = (fields: Partial<typeof form>) => setForm(old => ({ ...old, ...fields }));
  const likeness = (fields: Partial<typeof form>) => update({...fields, likeness_consent_status:"pending"});
  const voice = (fields: Partial<typeof form>) => update({...fields, voice_consent_status:"pending"});
  const images = form.reference_images;
  async function addReferences(files: File[]) {
    if (files.length === 0) return;
    await work(async () => {
      if (files.length + images.length > 12) throw new Error("Use up to 12 character references.");
      const next = [...images];
      for (const file of files) {
        const result = await request<{path:string}>("/studio/uploads/image", {
          method:"POST", headers:{"X-Filename":encodeURIComponent(file.name), "Content-Type":"application/octet-stream"}, body:file,
        });
        previews.current.set(result.path, URL.createObjectURL(file));
        next.push(result.path);
        likeness({reference_images:[...next]});
      }
    });
  }
  function generateImage() {
    return work(async () => {
      const result = await request<{path:string}>("/studio/character-image", {
        method:"POST",body:JSON.stringify({prompt:form.appearance.trim(),approved:true}),
      });
      likeness({reference_images:[result.path, ...images]});
    });
  }
  function save() {
    const {name, presenter_provider, provider_avatar_id, voice_provider, voice_id,
      likeness_consent_status, voice_consent_status, ...settings_json} = form;
    return work(async () => {
      const body = {channel_id:channelId, name:name.trim(), presenter_provider,
        provider_avatar_id:presenter_provider === "authorized_heygen" ? provider_avatar_id.trim() || null : null,
        reference_image_path:images[0] || null, voice_provider, voice_id:voice_id.trim() || null,
        likeness_consent_status: permissionsEdited.current.likeness || current?.likeness_consent_status !== likeness_consent_status
          ? likeness_consent_status : undefined,
        voice_consent_status: permissionsEdited.current.voice || current?.voice_consent_status !== voice_consent_status
          ? voice_consent_status : undefined,
        settings_json:{...settings_json, reference_images:images.slice(1)}, expected_revision:current?.revision};
      const result = await request<Character>(current ? "/studio/characters/" + current.id : "/avatars", {
        method:current ? "PUT" : "POST",body:JSON.stringify(body),
      });
      await saved(result);
    });
  }
  return <form className="cs-card cs-profile" onSubmit={event => {event.preventDefault(); void save();}}>
    <span className="cs-step">02 / CHARACTER PROFILE</span>
    <h2>{current ? "Edit character · v" + current.revision : "Create a recurring host"}</h2>
    <label>Character name<input required value={form.name} maxLength={160} onChange={e => update({name:e.target.value})} placeholder="Maya Chen" /></label>
    <BaseSelect label="Presenter service" value={form.presenter_provider}
      onChange={presenter_provider => likeness({presenter_provider})}
      options={[{value:"authorized_higgsfield",label:"Higgsfield · reference image"},{value:"authorized_heygen",label:"HeyGen · account avatar"}]} />
    {form.presenter_provider === "authorized_heygen" && <label>HeyGen avatar ID<input maxLength={255}
      value={form.provider_avatar_id} onChange={e => likeness({provider_avatar_id:e.target.value})} placeholder="Verified avatar ID" /></label>}
    <label>Appearance<textarea value={form.appearance} maxLength={2000}
      onChange={e => likeness({appearance:e.target.value})} placeholder="Describe an original adult presenter, hairstyle and distinctive features." /></label>
    <label>Reference images · {images.length}/12<input type="file" accept="image/png,image/jpeg,image/webp" multiple
      disabled={busy || images.length >= 12} onChange={e => {void addReferences(Array.from(e.target.files || [])); e.target.value="";}} /></label>
    <p className="cs-muted">Higgsfield uses the primary reference. Keep additional angles for continuity or make one primary before saving.</p>
    {images.length > 0 && <ul className="cs-references">{images.map((path,index) => {
      const savedIndex = savedImages.indexOf(path);
      const url = previews.current.get(path) || (current && savedIndex >= 0 ? characterImage(current,savedIndex) : "");
      return <li key={path}>
        {url ? <img src={url} alt={"Reference " + (index+1)} /> : <span>New</span>}
        <div><b>{index ? "Reference " + (index + 1) : "Primary"}</b>
          <small>{url ? path.split("/").pop() : "Generated image · save to preview"}</small></div>
        {index > 0 && <button className="cs-link" type="button" disabled={busy}
          onClick={() => likeness({reference_images:[path,...images.filter(p => p !== path)]})}>Make primary</button>}
        <button className="cs-link" type="button" disabled={busy}
          onClick={() => likeness({reference_images:images.filter(p => p !== path)})}>Remove</button>
      </li>;
    })}</ul>}
    {form.presenter_provider === "authorized_higgsfield" && <button type="button" className="btn secondary"
      disabled={busy || images.length >= 12 || form.appearance.trim().length < 10}
      onClick={() => void generateImage()}>Generate primary image · uses provider credits</button>}
    <div className="cs-field-row">
      <label>Wardrobe<input maxLength={1000} value={form.wardrobe} placeholder="Olive linen shirt" onChange={e => update({wardrobe:e.target.value})} /></label>
      <label>Background<input maxLength={1000} value={form.background} placeholder="Sunlit field station" onChange={e => update({background:e.target.value})} /></label>
    </div>
    <label>Framing<input maxLength={1000} value={form.framing} placeholder="Eye level, medium close-up" onChange={e => update({framing:e.target.value})} /></label>
    <label>Motion<textarea maxLength={1000} value={form.motion} onChange={e => update({motion:e.target.value})} /></label>
    <label>Keep consistent across episodes<textarea value={form.consistency} maxLength={1000} placeholder="Keep the same glasses, hair part, and studio lighting." onChange={e => update({consistency:e.target.value})} /></label>
    <h3>Voice and delivery</h3>
    <div className="cs-field-row">
      <div><BaseSelect label="Voice service" value={form.voice_provider}
        onChange={voice_provider => voice({voice_provider,voice_id:""})}
        options={[{value:"ai33",label:"AI33"},{value:"69labs",label:"69Labs"}]} /></div>
      <label>Voice ID<input value={form.voice_id} maxLength={255} onChange={e => voice({voice_id:e.target.value})} placeholder="Provider voice ID" /></label>
    </div>
    <p className="cs-muted">Enter a provider voice ID for previews and generated narration. You can also upload recorded narration for an episode.</p>
    <label>Persona and delivery<textarea value={form.persona} maxLength={2000} onChange={e => update({persona:e.target.value})} /></label>
    <label>Language<input value={form.language} maxLength={80} onChange={e => update({language:e.target.value})} /></label>
    <h3>Permissions</h3>
    <p className="cs-muted">Save a draft anytime. Confirm each permission before use. Changing the identity or voice resets its permission.</p>
    <Permission kind="likeness" status={form.likeness_consent_status}
      update={likeness_consent_status => {permissionsEdited.current.likeness = true; update({likeness_consent_status});}} />
    <Permission kind="voice" status={form.voice_consent_status}
      update={voice_consent_status => {permissionsEdited.current.voice = true; update({voice_consent_status});}} />
    <div className="cs-actions">
      <BaseButton type="submit" className="btn" disabled={busy || !form.name.trim()}>Save character</BaseButton>
      {current && <button type="button" className="btn secondary" disabled={busy} onClick={cancel}>Cancel edit</button>}
    </div>
  </form>;
}

export function ProfileHistory({ profile }: {profile: Character | Channel}) {
  const [versions, setVersions] = useState<(Character | Channel)[] | null>(null);
  const [error, setError] = useState("");
  if (profile.revision < 2) return null;
  const kind = "channel_id" in profile ? "characters" : "channels";
  async function show() {
    setError("");
    try {
      setVersions(await request<(Character | Channel)[]>("/studio/" + kind + "/" + profile.id + "/revisions"));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load versions.");
    }
  }
  return <details className="cs-versions" onToggle={e => {if (e.currentTarget.open && !versions) void show();}}>
    <summary>Version history</summary>
    {error ? <p role="alert">{error}</p> : !versions ? <p>Loading versions…</p> :
      <ol>{versions.map(v => <li key={v.revision}>
        <b>v{v.revision} · {v.name}</b>
        {"channel_id" in v
          ? <div>{[v.presenter_provider, "Likeness " + v.likeness_consent_status, v.voice_provider, "Voice " + v.voice_consent_status,
            v.settings_json.language, v.settings_json.persona, v.settings_json.appearance, v.settings_json.wardrobe,
            v.settings_json.background, v.settings_json.framing, v.settings_json.motion, v.settings_json.consistency].filter(Boolean).join(" · ")}</div>
          : <div>{[profileLabel(v.niche), profileLabel(v.production_mode), v.aspect_ratio, v.resolution, profileLabel(v.settings_json.layout || "auto"),
            v.settings_json.audience, v.settings_json.narration_tone, v.settings_json.visual_style, v.settings_json.consistency,
            v.settings_json.music_strategy, v.settings_json.captions === false ? "Captions off" : "Captions on"].filter(Boolean).join(" · ")}</div>}
      </li>)}</ol>}
  </details>;
}
