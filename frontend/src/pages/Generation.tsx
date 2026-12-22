import { useState, type FormEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { Play } from "lucide-react";
import { useApi, useResource, useSession } from "../context";
import type { GeminiConnection, Settings, WorkspaceOptions, Marketplace, MarketplaceProduct, QualityTier } from "../types";
import { GeminiConnectionPanel } from "../components/GeminiConnection";
import { AsinInput } from "../components/AsinInput";
import { ShotExamples } from "../components/ShotExamples";
import { parseAsins } from "../lib/api";
import { ErrorNotice, Heading, Notice, Panel } from "../components/Common";
import { JobsPanel } from "../components/Jobs";
import { MarketplaceSelect, MARKETPLACES } from "../components/MarketplaceSelect";
import { Link } from "react-router-dom";

export function GenerationPage({ admin = true }: { admin?: boolean }) {
  const api = useApi(),
    { output } = useSession(),
    queries = useQueryClient(),
    settings = useResource<Settings>("/api/settings", false, admin),
    options = useResource<WorkspaceOptions>("/api/workspace/options", 15000),
    gemini = useResource<GeminiConnection>("/api/gemini/connection", 12000, admin),
    [params] = useSearchParams();
  const [asins, setAsins] = useState(params.get("asins") || ""),
    [marketplace, setMarketplace] = useState<Marketplace>(MARKETPLACES.find(([id]) => id === params.get("marketplace"))?.[0] || "amazon");
  const [quality, setQuality] = useState<QualityTier | "">("");
  const [preview, setPreview] = useState<MarketplaceProduct[]>([]);
  const [previewKey, setPreviewKey] = useState("");
  const [slots, setSlots] = useState<Record<string, string[]>>({});
  const currentKey = JSON.stringify([output, marketplace, quality, parseAsins(asins).asins, parseAsins(asins).invalid]);
  const currentPreview = previewKey === currentKey ? preview : [];
  const recommended = (product: MarketplaceProduct) => product.slots.filter(slot => slot.recommended !== false).map(slot => slot.id);
  const invalidSelection = currentPreview.some(product => !slots[product.asin]?.length || (product.maxImages != null && slots[product.asin].length > product.maxImages));
  const selectedCount = currentPreview.reduce((n, product) => n + (slots[product.asin]?.length || 0), 0);
  async function loadPreview(preserve = false) {
    setError(null);
    setMessage("");
    setPreviewKey("");
    const parsed = parseAsins(asins);
    if (!parsed.asins.length || parsed.invalid.length) {
      setError(new Error("Enter valid scraped ASINs before loading image requirements."));
      return;
    }
    setBusy(true);
    try {
      const products = await api.post<MarketplaceProduct[]>("/api/generation/preview", {
        asins: parsed.asins, marketplace, out: output, ...(quality ? {qualityTier: quality} : {}),
      });
      setPreview(products);
      setSlots(previous => Object.fromEntries(products.map(product => [product.asin, preserve ? (previous[product.asin] || []).filter(id => product.slots.some(s => s.id === id)) : recommended(product)])));
      setPreviewKey(currentKey);
    } catch (e) { setError(e); }
    finally { setBusy(false); }
  }
  const [force, setForce] = useState(false),
    [busy, setBusy] = useState(false),
    [message, setMessage] = useState("");
  const [error, setError] = useState<unknown>();
  const provider = (admin ? settings.data?.generation?.provider : options.data?.provider) || "gemini";
  const providerLabel = provider === "chatgpt" ? "ChatGPT" : "Gemini";
  // Either provider needs its signed-in editor verified in the saved Chrome.
  const dedicated = options.data?.workerMode === "dedicated" || gemini.data?.browserMode === "dedicated";
  const providerUnavailable = dedicated
    ? options.data?.workerAssigned !== true
    : Boolean(admin && gemini.data && typeof gemini.data.state === "string" && gemini.data.state !== "ready");
  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setMessage("");
    if (!admin && (!options.data || options.error)) {
      setError(new Error("Unable to verify the assigned seller workspace."));
      return;
    }
    if (providerUnavailable) {
      setError(new Error(dedicated ? "Ask an administrator to assign your dedicated generation browser." : `Connect ${providerLabel} and verify its prompt editor before starting generation.`));
      return;
    }
    const parsed = parseAsins(asins);
    if (!parsed.asins.length || parsed.invalid.length) {
      setError(
        new Error(
          parsed.invalid.length
            ? `Invalid ASIN or URL: ${parsed.invalid.join(", ")}`
            : "Enter at least one scraped ASIN.",
        ),
      );
      return;
    }
    if (!currentPreview.length || invalidSelection) {
      setError(new Error("Load the marketplace requirements and select at least one image for each product within its marketplace limit."));
      return;
    }
    setBusy(true);
    try {
      const job = await api.post<{ jobId: string }>("/api/generate", {
        asins: parsed.asins,
        marketplace,
        ...(quality ? {qualityTier: quality} : {}),
        slotSelections: Object.fromEntries(currentPreview.map(product => [product.asin, slots[product.asin]])),
        profileDigests: Object.fromEntries(currentPreview.map(product => [product.asin, product.profileDigest])),
        force,
        out: output,
      });
      setMessage(`Generation queued as ${job.jobId}. Progress appears below.`);
      await queries.invalidateQueries();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <Heading
        eyebrow={`${provider.toUpperCase()} GENERATION`}
        title="Build the product image set"
        description="Use scraped references. Completed images are reused unless you choose to replace them."
      />
      {dedicated ? <Notice>{options.data?.workerAssigned
        ? `Your dedicated provider browser is assigned. Up to ${options.data.maxWorkers ?? 1} users can work concurrently on different sellers. Contact an administrator if your browser needs sign-in.`
        : "No dedicated generation browser is assigned to your account. Contact your administrator."}</Notice>
        : admin ? <GeminiConnectionPanel compact provider={provider} /> : <Notice>Generation uses the server's shared provider session. Jobs are processed one at a time; contact your administrator if the provider is disconnected.</Notice>}
      {!admin && <ErrorNotice error={options.error} />}
      {admin && provider === "chatgpt" && (
        <Notice>
          ChatGPT website mode requires chatgpt.com to be signed in within the
          Chrome profile attached to the local CDP session. Browser reachability
          alone does not verify image-generation access.
        </Notice>
      )}
      <Panel title="New generation job">
        <form onSubmit={submit}>
          <div className="form-grid">
            <AsinInput
              label="ASINs"
              value={asins}
              onChange={setAsins}
              placeholder="Paste ASINs that have collected references…"
              help="Type or paste scraped ASINs, or import a .txt or .csv list."
            />
            <div>
              <MarketplaceSelect value={marketplace} onChange={value => {
                if (value) setMarketplace(value);
              }} />
              <label>Image quality<select value={quality} onChange={e => setQuality(e.target.value as QualityTier | "")}>
                <option value="">Use marketplace default</option><option value="standard">Standard</option>
                <option value="highQuality">High quality</option><option value="highRes">High-res</option>
              </select></label>
              <p className="field-help">Shots are generated once as reusable masters. The selected marketplace and quality determine export sizes, not generation dimensions.</p>
              <button type="button" className="button secondary" disabled={busy || (!admin && (!options.data || Boolean(options.error)))} onClick={() => void loadPreview()}>
                {busy ? "Please wait…" : "Load image requirements"}
              </button>
            </div>
          </div>
          {currentPreview.length > 0 && (
            <section className="marketplace-preview">
              <div className="row wrap">
                <strong>{currentPreview.length} products · {selectedCount} selected images</strong>
                <button type="button" className="button secondary small" onClick={() =>
                  setSlots(Object.fromEntries(currentPreview.map(product => [product.asin, recommended(product)])))}>
                  Select recommended
                </button>
                <button type="button" className="button secondary small" onClick={() => setSlots(Object.fromEntries(currentPreview.map(product => [product.asin, []])))}>Clear selections</button>
              </div>
              {currentPreview.map(product => <fieldset key={product.asin} className="marketplace-product">
                <legend>{product.asin} · {product.categoryLabel}</legend>
                <p>{product.title}</p>
                <p className="muted small-text">Scraped category: {product.scrapedCategory || "Not supplied"}</p>
                <div className="row wrap">
                  <strong>{product.width} × {product.height} px</strong>
                  <span>{product.ratio} · {product.format} export</span>
                  {product.masterWidth && <span>Shared master: {product.masterWidth} × {product.masterHeight} px</span>}
                  {product.qualityTier && <span>{product.qualityTier === "highRes" ? "High-res" : product.qualityTier === "highQuality" ? "High quality" : "Standard"} · {product.sizeSource}</span>}
                  {product.maxImages != null && <span>{slots[product.asin]?.length || 0} / {product.maxImages} images selected</span>}
                  {product.whiteMain && <span>White main image</span>}
                  <span>{product.background}</span>
                  {product.maxBytes && <span>{product.minBytes / 1000}–{product.maxBytes / 1000} KB</span>}
                </div>
                <p className="small-text muted">{product.warning} <a href={product.source} target="_blank" rel="noreferrer">Image guidelines</a></p>
                <div className="slot-options">
                  {product.slots.map(slot => <div className="shot-tile" key={slot.id}><label className="check-option" title={slot.instruction}>
                    <input type="checkbox" checked={slots[product.asin]?.includes(slot.id) || false}
                      disabled={product.maxImages != null && (slots[product.asin]?.length || 0) >= product.maxImages && !slots[product.asin]?.includes(slot.id)}
                      onChange={e => setSlots(previous => ({ ...previous, [product.asin]: e.target.checked
                        ? [...(previous[product.asin] || []), slot.id]
                        : (previous[product.asin] || []).filter(id => id !== slot.id) }))} />
                    <span>{slots[product.asin]?.includes(slot.id) && <b>{product.slots.filter(item => slots[product.asin]?.includes(item.id)).findIndex(item => item.id === slot.id) + 1}. </b>}{slot.title}{slot.recommended && <small className="muted"> · Recommended</small>}<small className="muted"> · {slot.status}{slot.reviewStatus === "approved" ? " · Approved" : ""}</small></span>
                  </label>
                  <ShotExamples asin={product.asin} shotId={slot.id} title={slot.title} examples={slot.examples || []}
                    disabled={busy} onBusy={setBusy} onChanged={() => loadPreview(true)} onError={setError} />
                  </div>)}
                </div>
                <Link to={`/images?asin=${encodeURIComponent(product.asin)}&marketplace=${marketplace}`}>Review shared masters and export</Link>
              </fieldset>)}
            </section>
          )}
          <label className="check-row">
            <input
              type="checkbox"
              checked={force}
              onChange={(e) => setForce(e.target.checked)}
            />
            <span>
              Replace completed shared masters and clear their approval across marketplaces
            </span>
          </label>
          {force && (
            <p className="small-text error-text">
              Selected existing outputs will be replaced by newly generated
              results. Review the new images again. Replacing selected images keeps the existing plan and identity where available.
            </p>
          )}
          <ErrorNotice error={error} />
          {message && <Notice success>{message}</Notice>}
          <div className="form-footer">
            <p className="muted small-text">
              {dedicated ? "Your assigned Chrome profile processes your jobs. Keep its server window open." : !admin ? "The central server processes seller jobs in its queue." : providerUnavailable
                ? `Connect ${providerLabel} above before queueing images. Your ${provider === "chatgpt" ? "ChatGPT" : "Google"} session stays in the saved Chrome profile.`
                : provider === "chatgpt"
                  ? "Generation uses the signed-in ChatGPT website in the saved Chrome profile. Keep Chrome open while jobs run."
                  : "Generation uses your saved Gemini Chrome profile. Keep Chrome open while jobs run."}
            </p>
            <button className="button primary" type="submit" disabled={busy || providerUnavailable || !currentPreview.length || invalidSelection || (!admin && (!options.data || Boolean(options.error)))}>
              <Play size={16} />
              {busy ? "Queueing..." : "Queue image generation"}
            </button>
          </div>
        </form>
      </Panel>
      <JobsPanel />
    </>
  );
}
