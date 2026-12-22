import { useSearchParams } from "react-router-dom";
import { useResource } from "../context";
import type { Asin, Slot, Marketplace } from "../types";
import {
  Empty,
  ErrorNotice,
  Heading,
  Loading,
  Panel,
} from "../components/Common";
import { MarketplaceSelect, MARKETPLACES } from "../components/MarketplaceSelect";
import { PlanPanel } from "../components/PlanPanel";
import { SlotWorkspace } from "./Asins";

export function ImagesPage() {
  const [params, setParams] = useSearchParams();
  const asin = params.get("asin") || "";
  const rawMarket = params.get("marketplace");
  const products = useResource<Asin[]>("/api/asins", 15000);
  const marketplace = MARKETPLACES.find(([id]) => id === rawMarket)?.[0] || products.data?.find(p => p.asin === asin)?.marketplace || "";
  return (
    <>
      <Heading
        eyebrow="IMAGE LIBRARY"
        title="Inspect every detail"
        description="Review saved images, record corrections, and download the approved product assets."
      />
      <Panel>
        <label className="select-product">
          Product
          <select
            value={asin}
            onChange={(e) =>
              setParams({ ...(e.target.value ? { asin: e.target.value } : {}), ...(marketplace ? { marketplace } : {}) })
            }
          >
            <option value="">Select a product</option>
            {(products.data || []).map((product) => (
              <option key={product.asin} value={product.asin}>
                {product.asin} · {product.title || "Untitled product"}
              </option>
            ))}
          </select>
        </label>
        <MarketplaceSelect value={marketplace} legacy onChange={value => setParams({ ...(asin ? { asin } : {}), ...(value ? { marketplace: value } : {}) })} />
        <ErrorNotice
          error={products.error}
          onRetry={() => void products.refetch()}
        />
        {products.isPending && <Loading />}
      </Panel>
      {asin ? (
        <ImageLibraryProduct key={asin + marketplace} asin={asin} marketplace={marketplace} />
      ) : (
        <Panel>
          <Empty title="Choose a product to review">
            Images are loaded from the authenticated API. Select an ASIN above
            to view its actual outputs.
          </Empty>
        </Panel>
      )}
    </>
  );
}

function ImageLibraryProduct({ asin, marketplace }: { asin: string; marketplace: Marketplace | "" }) {
  const slots = useResource<Slot[]>(
    `/api/asins/${encodeURIComponent(asin)}/slots${marketplace ? `?marketplace=${marketplace}` : ""}`,
    5000,
  );
  return (
    <>
    {marketplace && <PlanPanel asin={asin} marketplace={marketplace} />}
    <SlotWorkspace
      asin={asin}
      marketplace={marketplace}
      slots={slots.data || []}
      pending={slots.isPending}
      error={slots.error}
      onRefresh={() => void slots.refetch()}
    />
    </>
  );
}
