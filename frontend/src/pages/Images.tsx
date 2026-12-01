import { useSearchParams } from "react-router-dom";
import { useResource } from "../context";
import type { Asin, Slot } from "../types";
import {
  Empty,
  ErrorNotice,
  Heading,
  Loading,
  Panel,
} from "../components/Common";
import { SlotWorkspace } from "./Asins";

export function ImagesPage() {
  const [params, setParams] = useSearchParams();
  const asin = params.get("asin") || "";
  const products = useResource<Asin[]>("/api/asins", 15000);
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
              setParams(e.target.value ? { asin: e.target.value } : {})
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
        <ErrorNotice
          error={products.error}
          onRetry={() => void products.refetch()}
        />
        {products.isPending && <Loading />}
      </Panel>
      {asin ? (
        <ImageLibraryProduct key={asin} asin={asin} />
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

function ImageLibraryProduct({ asin }: { asin: string }) {
  const slots = useResource<Slot[]>(
    `/api/asins/${encodeURIComponent(asin)}/slots`,
    5000,
  );
  return (
    <SlotWorkspace
      asin={asin}
      slots={slots.data || []}
      pending={slots.isPending}
      error={slots.error}
      onRefresh={() => void slots.refetch()}
    />
  );
}
