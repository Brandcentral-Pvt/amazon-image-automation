import { useState, type FormEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { Play } from "lucide-react";
import { useApi, useResource, useSession } from "../context";
import type { GeminiConnection, Settings, WorkspaceOptions } from "../types";
import { GeminiConnectionPanel } from "../components/GeminiConnection";
import { AsinInput } from "../components/AsinInput";
import { parseAsins, SLOT_LABELS } from "../lib/api";
import { ErrorNotice, Heading, Notice, Panel } from "../components/Common";
import { JobsPanel } from "../components/Jobs";

export function GenerationPage({ admin = true }: { admin?: boolean }) {
  const api = useApi(),
    { output } = useSession(),
    queries = useQueryClient(),
    settings = useResource<Settings>("/api/settings", false, admin),
    options = useResource<WorkspaceOptions>("/api/workspace/options", 15000),
    gemini = useResource<GeminiConnection>("/api/gemini/connection", 12000, admin),
    [params] = useSearchParams();
  const [asins, setAsins] = useState(params.get("asins") || ""),
    [notes, setNotes] = useState("");
  const [slots, setSlots] = useState<string[]>(SLOT_LABELS.map(([id]) => id));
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
                Notes apply to fresh plans and selected replacements. Continuing an existing set uses its saved plan and identity.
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
              results. Review the new images again. Replacing all eight creates a fresh plan; replacing selected images keeps the plan and identity where available, and applies notes only to those images.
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
            <button className="button primary" type="submit" disabled={busy || providerUnavailable || (!admin && (!options.data || Boolean(options.error)))}>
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
