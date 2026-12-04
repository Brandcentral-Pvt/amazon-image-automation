import { useState, type FormEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { Play } from "lucide-react";
import { useApi } from "../context";
import { parseAsins, SLOT_LABELS } from "../lib/api";
import { ErrorNotice, Heading, Notice, Panel } from "../components/Common";
import { JobsPanel } from "../components/Jobs";

export function GenerationPage() {
  const api = useApi(),
    queries = useQueryClient(),
    [params] = useSearchParams();
  const [asins, setAsins] = useState(params.get("asins") || ""),
    [notes, setNotes] = useState("");
  const [slots, setSlots] = useState<string[]>(SLOT_LABELS.map(([id]) => id));
  const [force, setForce] = useState(false),
    [busy, setBusy] = useState(false),
    [message, setMessage] = useState("");
  const [error, setError] = useState<unknown>();
  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setMessage("");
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
        eyebrow="GEMINI GENERATION"
        title="Build the product image set"
        description="Use scraped references. Completed images are reused unless you choose to replace them."
      />
      <Panel title="New generation job">
        <form onSubmit={submit}>
          <div className="form-grid">
            <label>
              ASINs
              <textarea
                rows={3}
                value={asins}
                onChange={(e) => setAsins(e.target.value)}
                placeholder="Paste ASINs that have collected references"
                required
                spellCheck={false}
              />
            </label>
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
              Generation uses your configured Gemini browser. Keep the session
              available while jobs run.
            </p>
            <button className="button primary" type="submit" disabled={busy}>
              <Play size={16} />
              {busy ? "Queueing..." : "Queue Gemini generation"}
            </button>
          </div>
        </form>
      </Panel>
      <JobsPanel />
    </>
  );
}
