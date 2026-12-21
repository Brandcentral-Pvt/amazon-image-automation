import type { Marketplace } from "../types";

export const MARKETPLACES: [Marketplace, string][] = [
  ["amazon", "Amazon India"], ["myntra", "Myntra"], ["flipkart", "Flipkart"], ["ajio", "AJIO"],
];

export function MarketplaceSelect({ value, onChange, legacy = false }: {
  value: Marketplace | ""; onChange: (value: Marketplace | "") => void; legacy?: boolean;
}) {
  return <label>
    Marketplace
    <select value={value} onChange={e => onChange(e.target.value as Marketplace | "")}>
      {legacy && <option value="">Legacy image set</option>}
      {MARKETPLACES.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
    </select>
  </label>;
}
