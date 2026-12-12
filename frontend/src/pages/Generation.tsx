import { useState, type FormEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { Play } from "lucide-react";
import { useApi, useResource, useSession } from "../context";
import type { GeminiConnection, Settings } from "../types";
import { GeminiConnectionPanel } from "../components/GeminiConnection";
import { AsinInput } from "../components/AsinInput";
import { parseAsins, SLOT_LABELS } from "../lib/api";
import { ErrorNotice, Heading, Notice, Panel } from "../components/Common";
import { JobsPanel } from "../components/Jobs";

export function GenerationPage() {
  const api = useApi(),
    { output } = useSession(),
    queries = useQueryClient(),
    settings = useResource<Settings>("/api/settings"),
    gemini = useResource<GeminiConnection>("/api/gemini/connection", 12000),
    [params] = useSearchParams();
  const [asins, setAsins] = useState(params.get("asins") || ""),
    [notes, setNotes] = useState("");
  const [slots, setSlots] = useState<string[]>(SLOT_LABELS.map(([id]) => id));
  const [force, setForce] = useState(false),
    [busy, setBusy] = useState(false),
    [message, setMessage] = useState("");
  const [error, setError] = useState<unknown>();
  const provider = settings.data?.generation?.provider || "gemini";
  const providerLabel = provider === "chatgpt" ? "ChatGPT" : "Gemini";
  // Either provider needs its signed-in editor verified in the saved Chrome.
  const providerUnavailable = Boolean(
    gemini.data && typeof gemini.data.state === "string" && gemini.data.state !== "ready",
  );
  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setMessage("");
    if (providerUnavailable) {
      setError(new Error(`Connect ${providerLabel} and verify its prompt editor before starting generation.`));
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
    if (!slots.length) {
      setError(new Error("Select at least one image to generate."));
      return;
    }
    setBusy(true);
    try {
      const job = await api.post<{ jobId: string }>("/api/generate", {
        asins: parsed.asins,
        notes: notes.trim(),
        force,
        out: output,
        ...(slots.length < 8 ? { onlySlots: slots } : {}),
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
      <GeminiConnectionPanel compact provider={provider} />
      {provider === "chatgpt" && (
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
            <label>
              Creative notes
              <textarea
                aria-label="Creative notes"
                rows={3}
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                placeholder="Describe styling, backgrounds, or corrections without changing product details"
              />
              <span className="field-help">
                These notes are appended to the image prompts.
              </span>
            </label>
          </div>
          <fieldset>
            <legend>Images to generate</legend>
            <div className="slot-options">
              {SLOT_LABELS.map(([id, title], index) => (
                <label className="check-option" key={id}>
                  <input
                    type="checkbox"
                    checked={slots.includes(id)}
                    onChange={(e) =>
                      setSlots(
                        e.target.checked
                          ? [...slots, id]
                          : slots.filter((s) => s !== id),
                      )
                    }
                  />
                  <span>
                    <b>{String(index + 1).padStart(2, "0")}</b>
                    {title}
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
          <label className="check-row">
            <input
              type="checkbox"
              checked={force}
              onChange={(e) => setForce(e.target.checked)}
            />
            <span>
              Replace completed images and clear their existing approval
            </span>
          </label>
          {force && (
            <p className="small-text error-text">
              Selected existing outputs will be replaced by newly generated
              results. Review the new images again.
            </p>
          )}
          <ErrorNotice error={error} />
          {message && <Notice success>{message}</Notice>}
          <div className="form-footer">
            <p className="muted small-text">
              {providerUnavailable
                ? `Connect ${providerLabel} above before queueing images. Your ${provider === "chatgpt" ? "ChatGPT" : "Google"} session stays in the saved Chrome profile.`
                : provider === "chatgpt"
                  ? "Generation uses the signed-in ChatGPT website in the saved Chrome profile. Keep Chrome open while jobs run."
                  : "Generation uses your saved Gemini Chrome profile. Keep Chrome open while jobs run."}
            </p>
            <button className="button primary" type="submit" disabled={busy || providerUnavailable}>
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
