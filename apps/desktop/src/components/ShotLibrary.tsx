import { useEffect, useMemo, useState } from "react";
import { request } from "../lib/api";
import { libraryMediaUrl, type LibraryItem } from "./AssetLibrary";
import "./shot-library.css";

export type LibraryMatch = {
  ordinal: number; asset_id: string | null; title: string; thumbnail_url: string | null;
  source_type: string; restrictions: string; reasons: string[]; fallback: boolean; manual: boolean;
  owner?: string; license?: string; expires_on?: string | null;
  alternatives: { id: string; score: number; reasons: string[]; fallback: boolean }[];
};

export type ShotLibrary = {
  items: LibraryItem[];
  choices: Record<string, string>;
  choose: (ordinal: number, assetId: string) => void;
};

export function useShotLibrary(channelId: string) {
  const [items, setItems] = useState<LibraryItem[] | null>(null);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    setItems(null);
    setError("");
    if (!channelId) return;
    const controller = new AbortController();
    request<LibraryItem[]>("/studio/library?channel_id=" + encodeURIComponent(channelId), { signal: controller.signal })
      .then(result => {
        if (!controller.signal.aborted) setItems(result.filter(item => item.channel_id === channelId && item.eligible));
      })
      .catch(error => {
        if (!controller.signal.aborted) setError(error instanceof Error ? error.message : "Could not load the asset library.");
      });
    return () => controller.abort();
  }, [channelId, revision]);
  useEffect(() => {
    if (!channelId) return;
    const onFocus = () => setRevision(value => value + 1);
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [channelId]);
  const stamp = useMemo(() => items && JSON.stringify(items.map(item => [item.id, item.revision, item.rights_epoch])), [items]);
  return { items: items ?? [], stamp, loading: !items && !error, error, refresh: () => setRevision(value => value + 1) };
}

export function LibrarySettings({ catalog, collection, change, open }: {
  catalog: ReturnType<typeof useShotLibrary>; collection: string | null;
  change: (value: string | null) => void; open: () => void;
}) {
  const { items, error, loading, refresh } = catalog;
  const names = new Map(items.flatMap(item => item.collections).map(name => [name.toLowerCase(), name]));
  if (collection && names.has(collection.toLowerCase())) names.set(collection.toLowerCase(), collection);
  const collections = [...names.values()].sort((a, b) => a.localeCompare(b));
  return <section className="cs-library-settings" aria-label="Library matching">
    <div className="cs-shot-actions">
      {error ? <span className="cs-job-error" role="alert">{error}</span>
        : loading ? <span role="status">Loading approved assets…</span>
        : <span>{items.length} approved {items.length === 1 ? "asset" : "assets"} available</span>}
      {error && <button type="button" className="cs-link" onClick={refresh}>Try again</button>}
      <button type="button" className="cs-link" onClick={open}>Open asset library</button>
    </div>
    <p className="cs-muted">Every B-roll shot needs approved media. Review the suggested matches before rendering. Aivatar won’t generate missing B-roll.</p>
    <label>Fallback collection
      <select value={collection ?? ""} aria-label="Fallback collection" onChange={event => change(event.target.value || null)}>
        <option value="">None · flag unmatched shots</option>
        {collection && !collections.includes(collection) && <option value={collection} disabled>{collection}{!loading && !error && " · unavailable"}</option>}
        {collections.map(name => <option key={name} value={name}>{name}</option>)}
      </select>
    </label>
    <p className="cs-muted">If no subject matches, suggest an approved asset from this collection. Check each fallback before approving.</p>
  </section>;
}

function Thumbnail({ path }: { path: string | null }) {
  const url = libraryMediaUrl(path);
  const [failed, setFailed] = useState("");
  return url && failed !== url ? <img loading="lazy" src={url} alt="" width={82} height={58} onError={() => setFailed(url)} /> : null;
}

export function MatchRights({ item }: { item: LibraryMatch | LibraryItem }) {
  if (!item.owner && !item.license && !item.expires_on) return null;
  return <div className="cs-shot-rights">
    {item.owner && <span><strong>Rights owner</strong> · {item.owner}</span>}
    {item.license && <span><strong>License</strong> · {item.license}</span>}
    {item.expires_on && <span><strong>Expires</strong> · {item.expires_on}</span>}
  </div>;
}

// Keep the reviewed title, restrictions and reasons together. Catalog changes must
// never silently replace the snapshot the user is about to approve.
export function MatchPreview({ match, pending = false, choice, replacement }: {
  match: LibraryMatch; pending?: boolean; choice?: string; replacement?: LibraryItem;
}) {
  const changed = pending && (choice || "") !== (match.manual ? match.asset_id : "");
  if (changed && !choice) return <span className="cs-shot-meta"><em>Automatic match after review</em></span>;
  if (changed && !replacement) return <span className="cs-shot-meta"><em>Review the selected replacement</em></span>;
  const item = changed && replacement ? replacement : match;
  const reason = changed ? match.alternatives.find(asset => asset.id === choice)?.reasons : match.reasons;
  return <span className="cs-shot-match">
    <Thumbnail path={item.thumbnail_url} />
    <span>
      <span className="cs-shot-meta">
        {pending && <em>{changed ? "Replacement · review needed" : "Last review"}</em>}
        {!changed && !match.asset_id ? <em>No approved match</em> : <>
          {!changed && match.fallback && <em>Fallback</em>}
          {!changed && <span>{match.manual ? "Manual selection" : "Automatic match"}</span>}
          <span>Source · {item.source_type.replaceAll("_", " ")}</span>
        </>}
      </span>
      {item.title && <strong>{item.title}</strong>}
      {!!reason?.length && <span>{reason.join(" · ")}</span>}
      {item.restrictions && <span className="cs-shot-restriction">Restrictions · {item.restrictions}</span>}
      {changed && replacement?.warnings.map(text => <span key={text} className="cs-shot-restriction">{text}</span>)}
    </span>
  </span>;
}

export function ShotAssetPicker({ match, library, pending }: {
  match: LibraryMatch; library: ShotLibrary; pending: boolean;
}) {
  const { items, choices, choose } = library;
  const { ordinal, alternatives } = match;
  const choice = choices[ordinal] || "";
  const byId = new Map(items.map(item => [item.id, item]));
  const pendingItem = pending && choice && (!match.manual || choice !== match.asset_id) ? byId.get(choice) : null;
  const suggestions = alternatives.filter(asset => byId.has(asset.id));
  const suggestedIds = new Set(suggestions.map(asset => asset.id));
  const others = items.filter(item => !suggestedIds.has(item.id));
  return <section className="cs-asset-picker" aria-label={"B-roll for shot " + ordinal}>
    <h3>Library B-roll</h3>
    <MatchPreview match={match} pending={pending} choice={choice} replacement={byId.get(choice)} />
    {pendingItem ? <MatchRights item={pendingItem} />
      : !(pending && match.manual && choice !== match.asset_id) && <MatchRights item={match} />}
    <label>Library asset for shot {ordinal}
      <select aria-label={"Library asset for shot " + ordinal} value={choice}
        onChange={event => choose(ordinal, event.target.value)}>
        <option value="">Automatic match</option>
        {choice && !byId.has(choice) && <option value={choice} disabled>Selection unavailable</option>}
        {!!suggestions.length && <optgroup label="Suggested matches">
          {suggestions.map(asset => <option value={asset.id} key={asset.id}>
            {byId.get(asset.id)?.title}{asset.fallback && " · fallback"}
          </option>)}
        </optgroup>}
        {!!others.length && <optgroup label="Other approved assets">
          {others.map(item => <option value={item.id} key={item.id}>{item.title}</option>)}
        </optgroup>}
      </select>
    </label>
    {choice && <button type="button" className="cs-link" onClick={() => choose(ordinal, "")}>Use automatic match</button>}
    {!items.length && <p className="cs-muted">Add and approve media in the asset library to select a replacement.</p>}
    {suggestions.filter(asset => asset.id !== (choice || match.asset_id)).slice(0, 3).map(asset => {
      const item = byId.get(asset.id)!;
      return <button type="button" className="cs-shot-match cs-match-choice" key={asset.id}
        aria-label={"Use " + item.title + " for shot " + ordinal} onClick={() => choose(ordinal, asset.id)}>
        <Thumbnail path={item.thumbnail_url} />
        <span>
          <strong>{item.title}</strong>
          <span>{asset.reasons.join(" · ")}</span>
          {item.restrictions && <span className="cs-shot-restriction">Restrictions · {item.restrictions}</span>}
          <span className="cs-shot-toggle">{asset.fallback ? "Use fallback" : "Use this asset"}</span>
        </span>
      </button>;
    })}
  </section>;
}
