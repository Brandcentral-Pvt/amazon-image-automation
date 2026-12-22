import { useState } from "react";
import { useApi, useSession, useResource } from "../context";
import { saveBlob } from "../lib/api";
import { MARKETPLACES } from "./MarketplaceSelect";
import type { Marketplace, QualityTier } from "../types";

export function MarketplaceExport({asin, slotIds, initial}: {asin: string; slotIds: string[]; initial: Marketplace}) {
  const api = useApi(), {output} = useSession();
  const options = useResource<{shared: boolean; targets: {marketplace: Marketplace; sizes: Record<QualityTier, [number, number]>; qualityTier: QualityTier; ratio: string; maxImages: number | null; whiteMain: boolean}[]}>(`/api/asins/${encodeURIComponent(asin)}/export-options`);
  const [targets, setTargets] = useState<Partial<Record<Marketplace, QualityTier | "">>>({[initial]: ""});
  const [approved, setApproved] = useState(true);
  const [requireMain, setRequireMain] = useState(true);
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  async function download() {
    setBusy(true); setError("");
    try {
      const exportTargets = Object.entries(targets).map(([marketplace, tier]) => ({ marketplace: marketplace as Marketplace, ...(tier ? {qualityTier: tier} : {}) }));
      const blob = await api.archive({asins: [asin], out: output, slotIds: slotIds.length ? slotIds : undefined, approvedOnly: approved, requireMain, exportTargets});
      saveBlob(blob, `${asin}-marketplace-exports.zip`);
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }
  if (options.data && !options.data.shared) return null;
  return <fieldset className="marketplace-product">
    <legend>Export shared masters</legend>
    <p className="small-text muted">Choose marketplaces and quality. Existing master images are fitted to the exact ratio without a new AI request. Select shots above if a marketplace has a lower image limit.</p>
    <div className="form-grid">
      {MARKETPLACES.map(([id, name]) => {
        const option = options.data?.targets.find(item => item.marketplace === id);
        const size = option?.sizes[targets[id] || option.qualityTier];
        return <div key={id} className="row wrap">
        <label className="check-row"><input type="checkbox" checked={id in targets} onChange={e => setTargets(previous => {
          const next = {...previous}; if (e.target.checked) next[id] = ""; else delete next[id]; return next;
        })} />{name}</label>
        <select aria-label={`${name} export quality`} disabled={!(id in targets)} value={targets[id] || ""} onChange={e => setTargets(previous => ({...previous, [id]: e.target.value as QualityTier | ""}))}>
          <option value="">Saved/default</option><option value="standard">Standard</option><option value="highQuality">High quality</option><option value="highRes">High-res</option>
        </select>
        {size && <small>{size.join(" × ")} px · {option?.ratio}{option?.maxImages ? ` · Max ${option.maxImages}` : ""}</small>}
      </div>})}
    </div>
    <label className="check-row"><input type="checkbox" checked={approved} onChange={e => setApproved(e.target.checked)} />Approved masters only</label>
    <label className="check-row"><input type="checkbox" checked={requireMain} onChange={e => setRequireMain(e.target.checked)} />Require each marketplace’s main image (uncheck for partial exports)</label>
    <button type="button" className="button primary" disabled={busy || !Object.keys(targets).length || !options.data?.shared} onClick={() => void download()}>{busy ? "Rendering exports…" : "Download marketplace ZIP"}</button>
    {error && <p className="error-text" role="alert">{error}</p>}
  </fieldset>;
}
