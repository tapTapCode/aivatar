import { useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, request } from "../lib/api";
import { BaseButton } from "./BaseControls";
import "./asset-library.css";

const sourceTypes = {
  upload: "Upload",
  stock: "Stock",
  archive: "Archive",
  reusable: "Reusable footage",
  graphic: "Graphic",
  generated_still: "Generated still",
  generated_motion: "Generated motion",
};

const topics = [
  "nature", "wildlife", "people", "office", "documents", "technology", "tools",
  "machinery", "products", "travel", "history", "science", "education",
];

type Metadata = {
  title: string;
  source_type: keyof typeof sourceTypes;
  source: string;
  owner: string;
  license: string;
  restrictions: string;
  expires_on: string | null;
  rights_confirmed: boolean;
  approved: boolean;
  topics: string[];
  depicted: string[];
  action: string;
  setting: string;
  intent: string;
  collections: string[];
};

export type LibraryItem = Metadata & {
  id: string;
  channel_id: string;
  revision: number;
  rights_epoch: number;
  width: number;
  height: number;
  duration: number;
  fps: number;
  is_still: boolean;
  checksum: string;
  warnings: string[];
  eligible: boolean;
  issues: string[];
  thumbnail_url: string;
  proxy_url: string;
};

export function libraryMediaUrl(path: string | null) {
  return path?.startsWith("/studio/library/") ? `http://127.0.0.1:8765${path}` : undefined;
}

function tags(value: string) {
  const values = value.split(",").map(tag => tag.trim()).filter(Boolean);
  if (values.length > 64 || values.some(tag => tag.length > 100)) {
    throw new Error("Use up to 64 names per list, with up to 100 characters per name.");
  }
  return values;
}

function mediaInfo(item: LibraryItem) {
  const size = `${item.width} × ${item.height}`;
  return item.is_still ? `Still · ${size}` : `${item.duration.toFixed(1)} s · ${size} · ${+item.fps.toFixed(2)} fps`;
}

function status(item: LibraryItem) {
  return item.eligible ? "Approved" : item.approved ? "Blocked" : "Needs approval";
}

function Preview({ url, still, title }: { url: string; still: boolean; title: string }) {
  const [failed, setFailed] = useState(false);
  if (failed) return <p className="cs-muted" role="status">Preview unavailable for this file.</p>;
  return still
    ? <img src={url} alt={title} onError={() => setFailed(true)} />
    : <video controls playsInline preload="metadata" aria-label={title} src={url} onError={() => setFailed(true)} />;
}

function AssetEditor({ channelId, item, collections, onCancel, onSaved, onConflict }: {
  channelId: string;
  item: LibraryItem | null;
  collections: string[];
  onCancel: () => void;
  onSaved: (saved: LibraryItem) => void;
  onConflict: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [file, setFile] = useState<File>();
  const [localUrl, setLocalUrl] = useState("");
  const uploadedPath = useRef("");
  const [title, setTitle] = useState(item?.title ?? "");
  const [groups, setGroups] = useState(item?.collections.join(", ") ?? "");
  const [confirmed, setConfirmed] = useState(item?.rights_confirmed ?? false);
  const [rightsChanged, setRightsChanged] = useState(false);
  const [pending, setPending] = useState("");
  const [error, setError] = useState("");
  const [conflict, setConflict] = useState(false);
  const keepApproval = item?.approved && confirmed && !rightsChanged;
  const names = groups.split(",").map(value => value.trim()).filter(Boolean);
  const preview = item ? libraryMediaUrl(item.proxy_url) : localUrl;

  useLayoutEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);

  useEffect(() => {
    if (!file) return;
    const url = URL.createObjectURL(file);
    setLocalUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);

  function chooseFile(next?: File) {
    const stem = (name?: string) => name?.replace(/\.[^.]+$/, "").slice(0, 200) ?? "";
    if (!title || title === stem(file?.name)) setTitle(stem(next?.name));
    uploadedPath.current = "";
    setLocalUrl("");
    setFile(next);
    setError("");
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending || conflict) return;
    const action = (event.nativeEvent as SubmitEvent).submitter?.getAttribute("value");
    const fields = new FormData(event.currentTarget);
    const text = (name: string) => String(fields.get(name) ?? "").trim();
    setError("");
    try {
      const metadata: Metadata = {
        title: title.trim(), source_type: text("source_type") as Metadata["source_type"],
        source: text("source"), owner: text("owner"), license: text("license"),
        restrictions: text("restrictions"), expires_on: text("expires_on") || null,
        topics: fields.getAll("topics").map(String), depicted: tags(text("depicted")),
        action: text("action"), setting: text("setting"), intent: text("intent"),
        collections: tags(groups), rights_confirmed: confirmed,
        approved: action === "approve" || (action !== "revoke" && Boolean(keepApproval)),
      };
      if (!metadata.title) throw new Error("Enter an asset title.");
      if (confirmed && (!metadata.source || !metadata.owner || !metadata.license)) {
        throw new Error("Enter the source, rights owner and license before confirming rights.");
      }
      if (action === "approve" && metadata.expires_on && metadata.expires_on < new Date().toISOString().slice(0, 10)) {
        throw new Error("This license has expired. Update the expiry date or save without approval.");
      }
      if (!item && !uploadedPath.current) {
        if (!file) throw new Error("Choose an image or video.");
        if (file.size > 100 * 1024 * 1024) throw new Error("Choose a file up to 100 MB.");
        setPending("Uploading…");
        const result = await request<{ path: string }>("/studio/uploads/asset", {
          method: "POST", headers: { "X-Filename": encodeURIComponent(file.name), "Content-Type": "application/octet-stream" },
          body: file,
        });
        uploadedPath.current = result.path;
      }
      setPending("Saving…");
      const target = item ? { expected_revision: item.revision } : { path: uploadedPath.current };
      // Editing a title or collection must not implicitly renew the existing rights grant.
      const changes = item ? Object.fromEntries(Object.entries(metadata).filter(([name, value]) =>
        (name === "approved" && action === "approve")
        || (name === "rights_confirmed" && (rightsChanged || action === "approve"))
        || JSON.stringify(item[name as keyof Metadata]) !== JSON.stringify(value)
      )) : metadata;
      const saved = await request<LibraryItem>(item ? `/studio/library/${encodeURIComponent(item.id)}` : "/studio/library", {
        method: item ? "PATCH" : "POST",
        body: JSON.stringify({ channel_id: channelId, ...target, ...changes }),
      });
      onSaved(saved);
    } catch (err) {
      if (item && err instanceof ApiError && err.status === 409) {
        setConflict(true);
        onConflict();
        setError("This asset has changed. Close the editor and reopen the latest version before saving.");
      } else {
        setError(err instanceof Error ? err.message : "Could not save the asset.");
      }
      setPending("");
    }
  }

  return <dialog className="al-dialog" ref={dialog} aria-labelledby="al-edit-title"
    onCancel={event => { event.preventDefault(); if (!pending) onCancel(); }}>
    <form onSubmit={save} onChange={() => { if (!conflict) setError(""); }}>
      <header>
        <h2 id="al-edit-title">{item ? "Edit asset" : "Add asset"}</h2>
        <BaseButton type="button" className="btn secondary" disabled={!!pending} onClick={onCancel}>Cancel</BaseButton>
      </header>
      <div className="al-scroll">
        <fieldset disabled={!!pending || conflict} className="al-editor">
          <div>
            {!item && <label>Image or video
              <input type="file" aria-label="Image or video" aria-describedby="al-file-note" required accept=".png,.jpg,.jpeg,.webp,.mp4,.webm,.mov"
                onChange={event => chooseFile(event.target.files?.[0])} />
              <span id="al-file-note" className="cs-muted">PNG, JPG, WebP, MP4, WebM or MOV up to 100 MB</span>
            </label>}
            {preview && <div className="al-preview">
              <Preview key={preview} url={preview} still={item?.is_still ?? /\.(png|jpe?g|webp)$/i.test(file?.name ?? "")}
                title={title || "Asset preview"} />
            </div>}
            {item && <>
              <p className="cs-muted">{mediaInfo(item)} · Revision {item.revision}</p>
              <details className="al-checksum"><summary>File checksum</summary>{item.checksum}</details>
              {[...item.issues, ...item.warnings].map(message => <p key={message} className="al-warning">{message}</p>)}
            </>}
            <label>Title
              <input required maxLength={200} value={title} onChange={event => setTitle(event.target.value)} />
            </label>
            <fieldset className="al-rights" onChange={() => { setConfirmed(false); setRightsChanged(true); }}>
              <legend>Source and rights</legend>
              <p className="cs-muted">Approval requires a source, rights owner and license or permission.</p>
              <label>Source type
                <select name="source_type" defaultValue={item?.source_type ?? "upload"}>
                  {Object.entries(sourceTypes).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
                </select>
              </label>
              <label>Source
                <input name="source" maxLength={2000} defaultValue={item?.source} placeholder="Original file, provider or URL" />
              </label>
              <label>Rights owner
                <input name="owner" maxLength={2000} defaultValue={item?.owner} />
              </label>
              <label>License or permission
                <textarea name="license" maxLength={2000} defaultValue={item?.license} />
              </label>
              <label>Use restrictions
                <textarea name="restrictions" maxLength={2000} defaultValue={item?.restrictions} />
              </label>
              <label>License expiry (optional)
                <input type="date" min="0001-01-01" max="9999-12-31" name="expires_on" defaultValue={item?.expires_on ?? ""} />
              </label>
            </fieldset>
          </div>
          <div>
            <fieldset className="al-topics">
              <legend>Topics</legend>
              <div className="al-tags">{topics.map(topic =>
                <label key={topic}>
                  <input type="checkbox" name="topics" aria-label={topic} value={topic} defaultChecked={item?.topics.includes(topic)} />
                  <span>{topic[0].toUpperCase() + topic.slice(1)}</span>
                </label>)}
              </div>
            </fieldset>
            <label>People and objects depicted
              <input name="depicted" aria-label="People and objects depicted" aria-describedby="al-depicted-note" defaultValue={item?.depicted.join(", ")} placeholder="Eagle, river, pine trees" />
              <span id="al-depicted-note" className="cs-muted">Separate names with commas.</span>
            </label>
            <label>Action
              <input name="action" maxLength={2000} defaultValue={item?.action} placeholder="An eagle glides over the river" />
            </label>
            <label>Setting
              <input name="setting" maxLength={2000} defaultValue={item?.setting} placeholder="Forested valley at sunrise" />
            </label>
            <label>Visual intent
              <textarea name="intent" maxLength={2000} defaultValue={item?.intent} placeholder="Establish the scale of the habitat" />
            </label>
            <label>Fallback collections
              <input aria-label="Fallback collections" aria-describedby="al-collection-note" value={groups} onChange={event => setGroups(event.target.value)} placeholder="Wildlife, establishing shots" />
              <span id="al-collection-note" className="cs-muted">Add or remove names separated by commas. Only approved, eligible assets can be used as fallbacks.</span>
            </label>
            {collections.length > 0 && <div className="al-tags" role="group" aria-label="Existing collections">
              {collections.map(name => {
                const matches = (value: string) => value.toLowerCase() === name.toLowerCase();
                const included = names.some(matches);
                return <BaseButton type="button" key={name} aria-label={name} aria-pressed={included}
                  onClick={() => {
                    setError("");
                    setGroups((included ? names.filter(value => !matches(value)) : [...names, name]).join(", "));
                  }}>
                  {name}
                </BaseButton>;
              })}
            </div>}
          </div>
        </fieldset>
      </div>
      <footer>
        {error && <p className="cs-alert error" role="alert">{error}</p>}
        {item?.approved && !keepApproval && <p className="al-warning">Saving will revoke the previous approval.</p>}
        <div className="al-actions">
          <label className="cs-check">
            <input type="checkbox" checked={confirmed} disabled={!!pending || conflict} onChange={event => setConfirmed(event.target.checked)} />
            I confirm the rights to use this asset in this channel.
          </label>
          {pending ? <span role="status">{pending}</span> : !conflict && <>
            <BaseButton type="submit" value="save" className={keepApproval ? "btn primary" : "btn secondary"}>
              {item ? "Save changes" : "Save asset"}
            </BaseButton>
            {keepApproval
              ? <BaseButton type="submit" value="revoke" className="btn secondary">Revoke approval</BaseButton>
              : <BaseButton type="submit" value="approve" className="btn primary" disabled={!confirmed}>Save &amp; approve</BaseButton>}
          </>}
        </div>
      </footer>
    </form>
  </dialog>;
}

type LibraryProps = { channelId: string; onChange: () => void };

const clearFilters = { query: "", topic: "", collection: "", source: "", state: "" };

function LibraryCard({ item, onOpen }: { item: LibraryItem; onOpen: () => void }) {
  const [unavailable, setUnavailable] = useState(false);
  return <BaseButton type="button" className="al-card" data-asset={item.id} onClick={onOpen} aria-haspopup="dialog">
    <span className="al-thumb">
      {unavailable ? "Preview unavailable" : <img alt="" loading="lazy" src={libraryMediaUrl(item.thumbnail_url)}
        onError={() => setUnavailable(true)} />}
      <span>{item.is_still ? "Still" : `${item.duration.toFixed(1)} s`}</span>
    </span>
    <span className="al-copy">
      <span className="al-byline">
        {sourceTypes[item.source_type]}
        <span className={item.eligible ? "cs-status done" : "cs-status"}>{status(item)}</span>
      </span>
      <strong>{item.title}</strong>
      <span>{item.width} × {item.height}{item.topics.length ? ` · ${item.topics.join(", ")}` : ""}</span>
      {item.collections.length > 0 && <span>Fallback · {item.collections.join(", ")}</span>}
    </span>
  </BaseButton>;
}

function ChannelLibrary({ channelId, onChange }: LibraryProps) {
  const [catalog, setCatalog] = useState<LibraryItem[]>([]);
  const [items, setItems] = useState<LibraryItem[]>([]);
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const [filters, setFilters] = useState(clearFilters);
  const [editor, setEditor] = useState<LibraryItem | "new" | null>(null);

  const library = useRef<HTMLElement>(null);
  const returnFocus = useRef("");
  // Refreshing the list after a save or a conflict can replace the original dialog trigger.
  useLayoutEffect(() => {
    if (editor || loading || !returnFocus.current) return;
    const trigger = library.current?.querySelector<HTMLButtonElement>(`[data-asset="${CSS.escape(returnFocus.current)}"]`);
    (trigger ?? library.current?.querySelector<HTMLButtonElement>(".al-add"))?.focus();
    returnFocus.current = "";
  }, [editor, loading]);

  const approvedOnly = filters.state === "Approved";
  useEffect(() => {
    const controller = new AbortController();
    const params = new URLSearchParams({ channel_id: channelId });
    if (filters.query.trim()) params.set("q", filters.query.trim());
    if (filters.topic) params.set("topic", filters.topic);
    if (filters.collection) params.set("collection", filters.collection);
    if (approvedOnly) params.set("approved_only", "true");
    setLoading(true);
    setError("");
    const timer = setTimeout(async () => {
      try {
        const result = await request<LibraryItem[]>(`/studio/library?${params}`, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setItems(result);
        if (params.size === 1) setCatalog(result);
      } catch (err) {
        if (controller.signal.aborted) return;
        setItems([]);
        setError(err instanceof Error ? err.message : "Could not load the library.");
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }, filters.query.trim() ? 180 : 0);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [channelId, refresh, filters.query, filters.topic, filters.collection, approvedOnly]);

  function saved(item: LibraryItem) {
    setCatalog(current => editor === "new" ? [item, ...current] : current.map(row => row.id === item.id ? item : row));
    returnFocus.current = item.id;
    setLoading(true);
    setRefresh(count => count + 1);
    setFeedback(`${item.title} saved. ${status(item)}.`);
    setEditor(null);
    onChange();
  }

  const collections = [...new Map(catalog.flatMap(item => item.collections).map(name => [name.toLowerCase(), name])).values()].sort();
  const visible = items.filter(item => (!filters.source || filters.source === item.source_type)
    && (!filters.state || filters.state === status(item)));
  const filtering = Object.values(filters).some(Boolean);

  return <section ref={library} className="cs-card al-library" aria-labelledby="al-heading">
    <div className="cs-section-heading">
      <div>
        <h2 id="al-heading">Asset library</h2>
        <p>Review images and clips for this channel and group approved assets into fallback collections.</p>
      </div>
      <BaseButton type="button" className="btn primary al-add" disabled={loading} aria-haspopup="dialog"
        onClick={() => { returnFocus.current = "new"; setFeedback(""); setEditor("new"); }}>
        <span aria-hidden="true">+</span> Add asset
      </BaseButton>
    </div>
    <div className="al-filters" role="search" aria-label="Filter library">
      <label>Search
        <input type="search" placeholder="Title, subject, owner…" value={filters.query}
          onChange={event => setFilters({ ...filters, query: event.target.value })} />
      </label>
      <label>Source type
        <select value={filters.source} onChange={event => setFilters({ ...filters, source: event.target.value })}>
          <option value="">All sources</option>
          {Object.entries(sourceTypes).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
      </label>
      <label>Topic
        <select value={filters.topic} onChange={event => setFilters({ ...filters, topic: event.target.value })}>
          <option value="">All topics</option>
          {topics.map(topic => <option key={topic} value={topic}>{topic[0].toUpperCase() + topic.slice(1)}</option>)}
        </select>
      </label>
      <label>Fallback collection
        <select value={filters.collection} onChange={event => setFilters({ ...filters, collection: event.target.value })}>
          <option value="">All collections</option>
          {collections.map(name => <option key={name}>{name}</option>)}
          {filters.collection && !collections.includes(filters.collection) && <option>{filters.collection}</option>}
        </select>
      </label>
      <label>Status
        <select value={filters.state} onChange={event => setFilters({ ...filters, state: event.target.value })}>
          <option value="">All statuses</option>
          <option>Approved</option><option>Needs approval</option><option>Blocked</option>
        </select>
      </label>
    </div>
    <div className="al-results">
      <span role="status">{loading ? "Loading assets…" : `${visible.length} ${visible.length === 1 ? "asset" : "assets"}`}</span>
      {filtering && <BaseButton type="button" className="cs-link" onClick={() => setFilters(clearFilters)}>Clear filters</BaseButton>}
      <BaseButton type="button" className="cs-link" disabled={loading}
        onClick={() => { setFeedback(""); setRefresh(count => count + 1); }}>Refresh</BaseButton>
    </div>
    {error && <p className="cs-alert error" role="alert">{error}</p>}
    {feedback && <p className="cs-shot-feedback" role="status">{feedback}</p>}
    {!loading && !error && !visible.length && <div className="cs-empty">
      <h3>{filtering ? "No matching assets" : "Add your first image or video"}</h3>
      <p>{filtering ? "Try a different search or clear your filters."
        : "Add a file from your device, describe the scene, then confirm usage rights when you’re ready to approve it."}</p>
    </div>}
    <div className="al-grid" aria-busy={loading}>
      {!loading && visible.map(item => <LibraryCard key={item.id} item={item} onOpen={() => { returnFocus.current = item.id; setFeedback(""); setEditor(item); }} />)}
    </div>
    {editor && <AssetEditor item={editor === "new" ? null : editor} channelId={channelId} collections={collections}
      onCancel={() => setEditor(null)} onSaved={saved} onConflict={() => setRefresh(count => count + 1)} />}
  </section>;
}

export function AssetLibrary(props: LibraryProps) {
  return props.channelId ? <ChannelLibrary key={props.channelId} {...props} /> : null;
}
