import { useEffect, useRef, useState, type FormEvent } from "react";
import { request } from "../lib/api";
import { BaseButton } from "./BaseControls";

const statuses = {
  unverified: "Unverified",
  approved: "Approved",
  restricted: "Restricted",
  rejected: "Rejected",
};

type AssetRights = {
  source: string;
  status: keyof typeof statuses;
  license: string;
  restrictions: string;
};

type ProductionAsset = {
  id: string;
  name: string;
  kind: string;
  rights_json: Partial<AssetRights>;
};

function assetLabel(asset: ProductionAsset) {
  return `${asset.kind.replaceAll("_", " ")} · ${asset.name}`;
}

function AssetRightsForm({ endpoint, asset, onSave }: {
  endpoint: string;
  asset: ProductionAsset;
  onSave: (rights: AssetRights) => void;
}) {
  const [rights, setRights] = useState<AssetRights>({
    source: "",
    status: "unverified",
    license: "",
    restrictions: "",
    ...asset.rights_json,
  });
  const saveInProgress = useRef(false);
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  function change<K extends keyof AssetRights>(key: K, value: AssetRights[K]) {
    setRights(current => ({ ...current, [key]: value }));
    setFeedback("");
    setError("");
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    if (saveInProgress.current) return;
    setFeedback("");
    setError("");
    const payload = {
      ...rights,
      source: rights.source.trim(),
      license: rights.license.trim(),
      restrictions: rights.restrictions.trim(),
    };
    if (!payload.source || ((payload.status === "approved" || payload.status === "restricted") && !payload.license)) {
      setError("Enter the source and record the license or permission for approved or restricted assets.");
      return;
    }
    saveInProgress.current = true;
    setSaving(true);
    try {
      const result = await request<{ rights_json: AssetRights }>(`${endpoint}/${encodeURIComponent(asset.id)}/rights`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      });
      setRights(result.rights_json);
      onSave(result.rights_json);
      setFeedback("Asset rights saved.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save asset rights.");
    } finally {
      saveInProgress.current = false;
      setSaving(false);
    }
  }

  return <form onSubmit={save} aria-label="Edit asset rights">
    <fieldset className="cs-rights-fields" disabled={saving}>
      <div className="cs-field-row">
        <label>Source
          <input required maxLength={2000} value={rights.source} onChange={event => change("source", event.target.value)} />
        </label>
        <label>Rights status
          <select value={rights.status} onChange={event => change("status", event.target.value as AssetRights["status"])}>
            {Object.entries(statuses).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
      </div>
      <label>License or permission
        <textarea maxLength={2000} value={rights.license} required={rights.status === "approved" || rights.status === "restricted"}
          onChange={event => change("license", event.target.value)} />
      </label>
      <label>Use restrictions
        <textarea maxLength={2000} value={rights.restrictions} onChange={event => change("restrictions", event.target.value)} />
      </label>
      <BaseButton type="submit" className="btn" disabled={saving}>{saving ? "Saving…" : "Save asset rights"}</BaseButton>
    </fieldset>
    {error && <p className="cs-alert error" role="alert">{error}</p>}
    {feedback && <p className="cs-file" role="status">{feedback}</p>}
  </form>;
}

export function StudioAssetRights({ projectId }: { projectId: string }) {
  const endpoint = `/studio/commercial/productions/${encodeURIComponent(projectId)}/assets`;
  const [assets, setAssets] = useState<ProductionAsset[] | null>(null);
  const [selected, setSelected] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    request<ProductionAsset[]>(endpoint, { signal: controller.signal })
      .then(items => {
        if (controller.signal.aborted) return;
        setAssets(items);
        setSelected(items[0]?.id ?? "");
      })
      .catch(err => {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "Could not load assets.");
      });
    return () => controller.abort();
  }, [endpoint]);

  const asset = assets?.find(item => item.id === selected);

  return <section aria-label="Production asset rights" className="cs-asset-rights">
    {error ? <p className="cs-alert error" role="alert">{error}</p>
      : assets === null ? <p className="cs-muted" role="status">Loading production assets…</p>
        : assets.length === 0 ? <p className="cs-muted">This production has no saved media yet.</p>
          : <label>Asset
            <select value={selected} onChange={event => setSelected(event.target.value)}>
              {assets.map(item => <option key={item.id} value={item.id}>
                {assetLabel(item)} ({statuses[item.rights_json.status ?? "unverified"]})
              </option>)}
            </select>
          </label>}
    {asset && <AssetRightsForm key={asset.id} asset={asset} endpoint={endpoint} onSave={rights => {
      setAssets(items => items?.map(item => item.id === asset.id ? { ...item, rights_json: rights } : item) ?? null);
    }} />}
  </section>;
}
