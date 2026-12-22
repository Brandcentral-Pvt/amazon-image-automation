import { useState } from "react";
import type { CatalogRules, MarketplaceSizeRule, QualityTier } from "../types";

const tiers: { key: QualityTier; label: string }[] = [
  { key: "standard", label: "Standard" }, { key: "highQuality", label: "High quality" }, { key: "highRes", label: "High-res" },
];
const names: Record<string, string> = { amazon: "Amazon", myntra: "Myntra", flipkart: "Flipkart", ajio: "AJIO" };

function ratio([w, h]: [number, number]) {
  if (!w || !h) return "—";
  let a = w, b = h;
  while (b) [a, b] = [b, a % b];
  return `${w / a}:${h / a}`;
}

export function CatalogRulesEditor({ value, onChange }: { value: CatalogRules; onChange: (next: CatalogRules) => void }) {
  const [scope, setScope] = useState("");
  const [newCategory, setNewCategory] = useState("");
  const [section, setSection] = useState<"sizes" | "shots">("sizes");
  const [newShot, setNewShot] = useState("");
  const markets = Object.keys(value.sizes);
  const overrides = value.categorySizes[scope] || {};
  function setRule(market: string, next: MarketplaceSizeRule) {
    onChange(scope ? { ...value, categorySizes: { ...value.categorySizes, [scope]: { ...overrides, [market]: next } } }
      : { ...value, sizes: { ...value.sizes, [market]: next } });
  }
  function reset(market: string) {
    const next = { ...overrides }; delete next[market];
    onChange({ ...value, categorySizes: { ...value.categorySizes, [scope]: next } });
  }
  function editShot(id: string, patch: Partial<CatalogRules["shots"][number]>) {
    onChange({ ...value, shots: value.shots.map(shot => shot.id === id ? { ...shot, ...patch } : shot) });
  }
  return <div className="catalog-rules">
    <div className="row wrap">
      <button type="button" className={`button ${section === "sizes" ? "primary" : "secondary"}`} onClick={() => setSection("sizes")}>Marketplace sizes</button>
      <button type="button" className={`button ${section === "shots" ? "primary" : "secondary"}`} onClick={() => setSection("shots")}>Shot library</button>
    </div>
    {section === "sizes" ? <>
      <div className="form-grid">
        <label>Shared master width (px)<input type="number" min={1000} max={8192} value={value.masterSize?.[0] || 2250} onChange={e => onChange({...value, masterSize: [Number(e.target.value), value.masterSize?.[1] || 3000]})} /></label>
        <label>Shared master height (px)<input type="number" min={1000} max={8192} value={value.masterSize?.[1] || 3000} onChange={e => onChange({...value, masterSize: [value.masterSize?.[0] || 2250, Number(e.target.value)]})} /></label>
        <label>Applies to<select value={scope} onChange={e => setScope(e.target.value)}>
          <option value="">All categories</option>
          {Object.keys(value.categorySizes).map(key => <option key={key} value={key}>{key}</option>)}
          {scope && !(scope in value.categorySizes) && <option value={scope}>{scope}</option>}
        </select></label>
        <label>Add category override (exact scraped category or category family)
          <div className="row"><input value={newCategory} onChange={e => setNewCategory(e.target.value)} placeholder="Clothing & Accessories > Kurtas" />
          <button type="button" className="button secondary" disabled={!newCategory.trim()} onClick={() => { setScope(newCategory.trim()); setNewCategory(""); }}>Add</button></div>
        </label>
      </div>
      <p className="small-text muted">Production presets, not guaranteed marketplace approval. All quality tiers for a marketplace must have the same ratio. Saved changes apply to future generation; previous outputs may need regeneration.</p>
      <div className="catalog-size-grid">
        {markets.map(market => {
          const rule = (scope && overrides[market]) || value.sizes[market];
          return <fieldset className="marketplace-product" key={market}>
            <legend>{names[market] || market} · {ratio(rule.standard)}</legend>
            <p className="muted small-text">{scope ? overrides[market] ? "Category override" : "Inherits all categories" : "Marketplace default"}</p>
            <div className="form-grid">
              {tiers.map(({key, label}) => <div key={key}><strong>{label}</strong><div className="row">
                {([0, 1] as const).map(index => <label key={index}>{index === 0 ? "Width (px)" : "Height (px)"}
                  <input type="number" min={256} max={8192} value={rule[key][index]} onChange={e => {
                    const size: [number, number] = [...rule[key]]; size[index] = Number(e.target.value);
                    setRule(market, { ...rule, [key]: size });
                  }} /></label>)}
              </div></div>)}
              <label>Used by default<select value={rule.defaultTier} onChange={e => setRule(market, { ...rule, defaultTier: e.target.value as QualityTier })}>
                {tiers.map(({key, label}) => <option key={key} value={key}>{label}</option>)}
              </select></label>
              <label>Max images<input type="number" min={1} max={100} value={rule.maxImages ?? ""} placeholder="Not specified" onChange={e => setRule(market, { ...rule, maxImages: e.target.value ? Number(e.target.value) : null })} /></label>
              <label>Minimum JPEG bytes<input type="number" min={0} max={20000000} value={rule.minBytes ?? ""} placeholder="Inherited; 0 = none" onChange={e => setRule(market, {...rule, minBytes: e.target.value === "" ? null : Number(e.target.value)})} /></label>
              <label>Maximum JPEG bytes<input type="number" min={0} max={20000000} value={rule.maxBytes ?? ""} placeholder="Inherited; 0 = unlimited" onChange={e => setRule(market, {...rule, maxBytes: e.target.value === "" ? null : Number(e.target.value)})} /></label>
              <label className="check-row"><input type="checkbox" checked={rule.whiteMain} onChange={e => setRule(market, { ...rule, whiteMain: e.target.checked })} /> Main image on white</label>
            </div>
            {scope && overrides[market] && <button type="button" className="button secondary" onClick={() => reset(market)}>Reset to marketplace default</button>}
          </fieldset>;
        })}
      </div>
    </> : <>
      <p className="small-text muted">Configure shot instructions and recommended categories. Stable shot IDs are used in generation, review and export.</p>
      <label>New shot name<div className="row"><input value={newShot} onChange={e => setNewShot(e.target.value)} />
        <button type="button" className="button secondary" disabled={!newShot.trim() || value.shots.length >= 100} onClick={() => {
          const id = "shot_" + newShot.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 48);
          if (id === "shot_" || value.shots.some(shot => shot.id === id)) return;
          onChange({...value, shots: [...value.shots, {id, title: newShot.trim(), instruction: "Show the exact documented product in a distinct supported composition.", model: false, categories: []}]});
          setNewShot("");
        }}>Add shot</button></div></label>
      {value.shots.map(shot => <fieldset className="marketplace-product" key={shot.id}>
        <legend>{shot.title}</legend>
        <div className="form-grid">
          <label>Title<input value={shot.title} onChange={e => editShot(shot.id, {title: e.target.value})} /></label>
          <label>Recommended categories (comma-separated)<input value={shot.categories.join(",")} onChange={e => editShot(shot.id, {categories: e.target.value.split(",")})} /></label>
          <label>Shot instruction<textarea value={shot.instruction} onChange={e => editShot(shot.id, {instruction: e.target.value})} /></label>
          <label className="check-row"><input type="checkbox" checked={shot.model} onChange={e => editShot(shot.id, {model: e.target.checked})} /> Uses model when supported</label>
        </div>
        {!["shot_white", "shot_hero"].includes(shot.id) && <button type="button" className="button secondary" onClick={() => onChange({...value, shots: value.shots.filter(item => item.id !== shot.id)})}>Remove shot</button>}
      </fieldset>)}
    </>}
  </div>;
}
