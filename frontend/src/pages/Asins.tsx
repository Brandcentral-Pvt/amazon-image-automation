import { useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ArrowUpRight, Plus, Search } from "lucide-react";
import { useApi, useResource, useSession } from "../context";
import { formatDate, parseAsins, withOutputFolder } from "../lib/api";
import type { Asin, Slot, Marketplace, MarketplaceProduct } from "../types";
import {
  Badge,
  Empty,
  ErrorNotice,
  Heading,
  Loading,
  Notice,
  Panel,
  RefreshButton,
} from "../components/Common";
import { ImageCard } from "../components/Images";
import { MarketplaceSelect, MARKETPLACES } from "../components/MarketplaceSelect";
import { AsinInput } from "../components/AsinInput";
import { MarketplaceExport } from "../components/MarketplaceExport";
import { DownloadZipButton } from "../components/Downloads";
import { PlanPanel } from "../components/PlanPanel";

export function AsinsPage() {
  const api = useApi(),
    { output } = useSession(),
    queries = useQueryClient();
  const result = useResource<Asin[]>("/api/asins", 10000);
  const [search, setSearch] = useState(""),
    [status, setStatus] = useState("");
  const [input, setInput] = useState(""),
    [busy, setBusy] = useState(false),
    [message, setMessage] = useState("");
  const [error, setError] = useState<unknown>(),
    [selected, setSelected] = useState<string[]>([]);
  async function add(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setMessage("");
    const parsed = parseAsins(input);
    if (parsed.invalid.length || !parsed.asins.length) {
      setError(
        new Error(
          parsed.invalid.length
            ? `Invalid ASIN or product URL: ${parsed.invalid.join(", ")}`
            : "Enter at least one ASIN.",
        ),
      );
      return;
    }
    setBusy(true);
    try {
      const job = await api.post<{ jobId: string }>("/api/asins", {
        asins: parsed.asins,
        out: output,
        scrapeOnly: true,
      });
      setMessage(
        `Scrape queued for ${parsed.asins.length} product(s). Job ${job.jobId}.`,
      );
      setInput("");
      await queries.invalidateQueries();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }
  const rows = (result.data || []).filter(
    (item) =>
      `${item.asin} ${item.title} ${item.brand}`
        .toLowerCase()
        .includes(search.toLowerCase()) &&
      (!status || item.status === status),
  );
  const statuses = [
    ...new Set((result.data || []).map((item) => item.status)),
  ].sort();
  const withImages = rows
    .filter((item) => item.slotsCompleted > 0)
    .map((item) => item.asin);
  return (
    <>
      <Heading
        eyebrow="PRODUCT REFERENCES"
        title="ASIN workspace"
        description="Collect the original listing before creating its image set."
      />
      <Panel title="Add products">
        <form onSubmit={add} className="asin-add">
          <AsinInput
            label="ASINs or Amazon product URLs"
            value={input}
            onChange={setInput}
            rows={2}
            placeholder="One ASIN per line, or paste a comma-separated list…"
            help="Type or paste ASINs, or import a .txt or .csv list. Duplicates are removed."
          />
          <button className="button primary" disabled={busy} type="submit">
            <Plus size={16} aria-hidden="true" />
            {busy ? "Queueing…" : "Add and scrape"}
          </button>
        </form>
        <ErrorNotice error={error} />
        {message && (
          <Notice success>
            {message} <Link to="/generation">View job progress</Link>
          </Notice>
        )}
      </Panel>
      <Panel
        title="Products"
        action={
          <RefreshButton
            onClick={() => void result.refetch()}
            busy={result.isFetching}
          />
        }
      >
        <div className="toolbar">
          <label className="search-field">
            <Search size={17} />
            <input
              aria-label="Search products"
              placeholder="Search ASIN, title, or brand"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </label>
          <select
            aria-label="Filter products by status"
            value={status}
            onChange={(e) => setStatus(e.target.value)}
          >
            <option value="">All statuses</option>
            {statuses.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
          {selected.length > 0 ? (
            <>
              <Link
                className="button primary small"
                to={`/generation?asins=${encodeURIComponent(selected.join(","))}`}
              >
                Generate selected ({selected.length})
              </Link>
              <DownloadZipButton
                asins={selected.slice(0, 200)}
                label={`Download selected (${Math.min(selected.length, 200)})`}
              />
            </>
          ) : (
            withImages.length > 0 && (
              <DownloadZipButton
                asins={withImages.slice(0, 200)}
                label={`Download all images (${Math.min(withImages.length, 200)} products)`}
              />
            )
          )}
        </div>
        <ErrorNotice
          error={result.error}
          onRetry={() => void result.refetch()}
        />
        {result.isPending ? (
          <Loading />
        ) : result.error && !result.data ? null : !rows.length ? (
          <Empty
            title={
              search || status ? "No matching products" : "No products yet"
            }
          >
            Add an ASIN above to collect its product information and images.
          </Empty>
        ) : (
          <div
            className="table-scroll"
            role="region"
            aria-label="Product records"
            tabIndex={0}
          >
            <table>
              <thead>
                <tr>
                  <th>
                    <input
                      type="checkbox"
                      aria-label="Select all visible products"
                      checked={
                        rows.length > 0 &&
                        rows.every((x) => selected.includes(x.asin))
                      }
                      onChange={(e) =>
                        setSelected(
                          e.target.checked
                            ? [
                                ...new Set([
                                  ...selected,
                                  ...rows.map((x) => x.asin),
                                ]),
                              ]
                            : selected.filter(
                                (x) => !rows.some((row) => row.asin === x),
                              ),
                        )
                      }
                    />
                  </th>
                  <th>Product</th>
                  <th>References</th>
                  <th>Images</th>
                  <th>Status</th>
                  <th>Review</th>
                  <th>Updated</th>
                  <th>
                    <span className="sr-only">Open product</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {rows.map((item) => (
                  <tr key={item.asin}>
                    <td>
                      <input
                        type="checkbox"
                        aria-label={`Select ${item.asin}`}
                        checked={selected.includes(item.asin)}
                        onChange={(e) =>
                          setSelected(
                            e.target.checked
                              ? [...selected, item.asin]
                              : selected.filter((x) => x !== item.asin),
                          )
                        }
                      />
                    </td>
                    <td>
                      <Link
                        className="product-title"
                        to={`/asins/${item.asin}`}
                      >
                        {item.title || item.asin}
                      </Link>
                      <div className="small-text muted">
                        <code>{item.asin}</code>
                        {item.brand && ` · ${item.brand}`}
                      </div>
                      {item.lastError && (
                        <p className="error-text small-text">
                          {item.lastError}
                        </p>
                      )}
                    </td>
                    <td>{item.imageCount}</td>
                    <td>
                      {item.slotsCompleted}/{item.slotsTotal}
                    </td>
                    <td>
                      <Badge status={item.status} />
                    </td>
                    <td>
                      <Badge status={item.reviewStatus || "pending"} review />
                    </td>
                    <td className="small-text muted">
                      {formatDate(item.updatedAt)}
                    </td>
                    <td>
                      <Link
                        className="icon-button"
                        to={`/asins/${item.asin}`}
                        aria-label={`Open ${item.asin}`}
                      >
                        <ArrowUpRight size={17} />
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </>
  );
}

export function AsinDetail() {
  const { asin = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const rawMarket = params.get("marketplace");
  const product = useResource<Asin>(
    `/api/asins/${encodeURIComponent(asin)}`,
    10000,
  );
  const marketplace = MARKETPLACES.find(([id]) => id === rawMarket)?.[0] || product.data?.marketplace || "";
  const slots = useResource<Slot[]>(
    `/api/asins/${encodeURIComponent(asin)}/slots${marketplace ? `?marketplace=${marketplace}` : ""}`,
    5000,
  );
  return (
    <>
      <Link to="/asins" className="back-link">
        <ArrowLeft size={16} />
        All products
      </Link>
      <Heading
        eyebrow={asin}
        title={product.data?.title || "Product details"}
        description={
          product.data?.brand || "Product reference and output review"
        }
        action={
          <div className="row wrap">
            <MarketplaceSelect
              value={marketplace}
              onChange={value => {
                if (value) {
                  setParams({ marketplace: value });
                }
              }}
            />
            <Link
              className="button primary"
              to={`/generation?asins=${encodeURIComponent(asin)}${marketplace ? `&marketplace=${marketplace}` : ""}`}
            >
              Generate image set
            </Link>
          </div>
        }
      />
      <ErrorNotice error={product.error} />
      {product.isPending && <Loading />}
      {product.data && (
        <div className="product-summary">
          <div>
            <span className="muted small-text">References</span>
            <strong>{product.data.imageCount}</strong>
          </div>
          <div>
            <span className="muted small-text">Saved images</span>
            <strong>
              {product.data.slotsCompleted}/{product.data.slotsTotal}
            </strong>
          </div>
          <div>
            <span className="muted small-text">Technical status</span>
            <Badge status={product.data.status} />
          </div>
          <div>
            <span className="muted small-text">Human review</span>
            <Badge status={product.data.reviewStatus || "pending"} review />
          </div>
        </div>
      )}
      {product.data?.lastError && (
        <ErrorNotice error={product.data.lastError} />
      )}
      <PlanPanel asin={asin} marketplace={marketplace} />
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

export function SlotWorkspace({
  asin,
  marketplace = "",
  slots,
  pending,
  error,
  onRefresh,
}: {
  asin: string;
  marketplace?: Marketplace | "";
  slots: Slot[];
  pending: boolean;
  error?: unknown;
  onRefresh: () => void;
}) {
  const api = useApi(),
    { output } = useSession(),
    queries = useQueryClient(),
    navigate = useNavigate();
  const [selected, setSelected] = useState<string[]>([]),
    [notes, setNotes] = useState("");
  const [actionError, setActionError] = useState<unknown>(),
    [message, setMessage] = useState(""),
    [busy, setBusy] = useState(false);
  const [regenerate, setRegenerate] = useState<Slot | null>(null);
  const available = slots.filter(
    (slot) => slot.imageUrl && slot.status === "completed",
  );
  const approvedCount = available.filter(
    (slot) => (slot.reviewStatus || slot.review?.status) === "approved",
  ).length;
  const targetIds = selected.filter((id) =>
    available.some((slot) => slot.id === id),
  );
  async function review(approved: boolean) {
    setActionError(null);
    setMessage("");
    if (!approved && !notes.trim()) {
      setActionError(
        new Error("Add a reason so rejected images can be corrected."),
      );
      return;
    }
    setBusy(true);
    try {
      await api.post(
        withOutputFolder(`/api/asins/${encodeURIComponent(asin)}/review${marketplace ? `?marketplace=${marketplace}` : ""}`, output),
        {
          approved,
          notes: notes.trim(),
          slot_ids: targetIds.length
            ? targetIds
            : available.map((slot) => slot.id),
        },
      );
      setMessage(
        `${targetIds.length || available.length} image(s) ${approved ? "approved" : "rejected"}.`,
      );
      setSelected([]);
      setNotes("");
      await queries.invalidateQueries();
    } catch (e) {
      setActionError(e);
    } finally {
      setBusy(false);
    }
  }
  async function runSlot() {
    if (!regenerate) return;
    setBusy(true);
    setActionError(null);
    try {
      const preview = marketplace ? await api.post<MarketplaceProduct[]>("/api/generation/preview", { asins: [asin], marketplace, out: output }) : [];
      const job = await api.post<{ jobId: string }>("/api/generate", {
        asins: [asin],
        ...(marketplace ? { marketplace, slotSelections: { [asin]: [regenerate.id] },
          profileDigests: { [asin]: preview[0].profileDigest } } : { onlySlots: [regenerate.id] }),
        force: true,
        out: output,
      });
      await queries.invalidateQueries();
      navigate(`/generation?job=${encodeURIComponent(job.jobId)}`);
    } catch (e) {
      setActionError(e);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <Panel
        title="Image review"
        action={<RefreshButton onClick={onRefresh} />}
      >
        <p className="muted">
          Check product identity, garment details, model consistency, text and
          image quality before approval. Technical completion alone does not
          approve an image. {marketplace && "ZIP downloads export marketplace JPEGs; individual previews retain PNG masters."}
        </p>
        {marketplace && available.length > 0 && <MarketplaceExport asin={asin} initial={marketplace} slotIds={targetIds} />}
        <div className="review-form">
          <label className="grow">
            Review notes
            <textarea
              rows={2}
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder="Add observations or correction instructions"
            />
          </label>
          <div className="review-actions">
            <span className="small-text muted">
              {targetIds.length
                ? `${targetIds.length} selected images`
                : `All ${available.length} available images`}
            </span>
            <div className="row wrap">
              {available.length > 0 && (
                <DownloadZipButton
                  asins={[asin]}
                  marketplace={marketplace || undefined}
                  slotIds={targetIds.length ? targetIds : undefined}
                  className="button secondary"
                  label={
                    targetIds.length
                      ? `Download selected (${targetIds.length})`
                      : `Download all (${available.length})`
                  }
                />
              )}
              {approvedCount > 0 && !targetIds.length && (
                <DownloadZipButton
                  asins={[asin]}
                  marketplace={marketplace || undefined}
                  approvedOnly
                  className="button secondary"
                  label={`Download approved (${approvedCount})`}
                />
              )}
              <button
                className="button secondary"
                onClick={() => void review(false)}
                disabled={busy || !available.length}
              >
                Reject
              </button>
              <button
                className="button primary"
                onClick={() => void review(true)}
                disabled={busy || !available.length}
              >
                Approve
              </button>
            </div>
          </div>
        </div>
        <ErrorNotice error={actionError || error} />
        {message && <Notice success>{message}</Notice>}
        {regenerate && (
          <div className="notice">
            <div>
              <strong>{regenerate.title}</strong>
              <p className="small-text">
                Generate this image again? The existing output and its approval
                will be replaced when the new result is saved.
              </p>
              <div className="row wrap">
                <button
                  className="button primary small"
                  onClick={() => void runSlot()}
                  disabled={busy}
                >
                  Queue regeneration
                </button>
                <button
                  className="button secondary small"
                  onClick={() => setRegenerate(null)}
                >
                  Keep current image
                </button>
              </div>
            </div>
          </div>
        )}
      </Panel>
      {pending ? (
        <Loading />
      ) : error && !slots.length ? null : !slots.length ? (
        <Panel>
          <Empty title="No image slots yet">
            Complete a scrape, then queue generation to prepare the image set.
          </Empty>
        </Panel>
      ) : (
        <div className="image-grid">
          {[...slots]
            .sort((a, b) => a.order - b.order)
            .map((slot) => (
              <ImageCard
                asin={asin}
                marketplace={marketplace || undefined}
                slot={slot}
                key={`${asin}/${slot.id}`}
                selected={targetIds.includes(slot.id)}
                onSelect={
                  slot.status === "completed"
                    ? (checked) =>
                        setSelected(
                          checked
                            ? [...selected, slot.id]
                            : selected.filter((id) => id !== slot.id),
                        )
                    : undefined
                }
                onRegenerate={() => setRegenerate(slot)}
              />
            ))}
        </div>
      )}
    </>
  );
}
