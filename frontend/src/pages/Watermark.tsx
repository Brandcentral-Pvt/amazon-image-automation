import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { useApi, useResource, useSession } from "../context";
import { formatDate, parseAsins } from "../lib/api";
import type { WatermarkRow, Health, WorkspaceOptions } from "../types";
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
import { JobsPanel } from "../components/Jobs";
import { AsinInput } from "../components/AsinInput";

export function WatermarkPage({ admin = true }: { admin?: boolean }) {
  const api = useApi(),
    { output } = useSession(),
    queries = useQueryClient();
  const results = useResource<WatermarkRow[]>("/api/watermark/jobs", 10000),
    health = useResource<Health>("/api/health", false, admin),
    options = useResource<WorkspaceOptions>("/api/workspace/options", 15000, !admin);
  const [asins, setAsins] = useState(""),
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
            : "Enter an ASIN with generated images.",
        ),
      );
      return;
    }
    setBusy(true);
    try {
      const job = await api.post<{ jobId: string }>("/api/watermark/clean", {
        asins: parsed.asins,
        out: output,
      });
      setMessage(
        `Cleanup queued as ${job.jobId}. Check the recorded result for each image below.`,
      );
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
        eyebrow="OUTPUT PROCESSING"
        title="Watermark checks"
        description="Run the configured local engine and inspect its actual result for each output."
      />
      <Panel
        title="Queue cleanup"
        action={health.data && <Badge status={health.data.watermark.status} />}
      >
        <p className="muted">
          {admin ? (health.data?.watermark.detail || "Engine availability has not been checked.") :
            options.data?.watermarkEnabled ? "Cleanup is enabled by your administrator." : "Cleanup is not available for this workspace."}{" "}
          {admin && <Link to="/settings">Configure engine</Link>}
        </p>
        <ErrorNotice error={admin ? health.error : options.error} />
        <form onSubmit={submit} className="asin-add">
          <AsinInput
            label="ASINs"
            value={asins}
            onChange={setAsins}
            rows={2}
            placeholder="Products with existing generated images…"
          />
          <button
            className="button primary"
            disabled={
              busy || (!admin && (!options.data?.watermarkEnabled || Boolean(options.error))) ||
              health.data?.watermark.status === "disabled" ||
              health.data?.watermark.status === "unavailable"
            }
          >
            {busy ? "Queueing..." : "Queue cleanup"}
          </button>
        </form>
        <ErrorNotice error={error} />
        {message && <Notice success>{message}</Notice>}
        <p className="small-text muted">
          A skipped, disabled, or failed cleanup is not a verified clean image.
          Any changed output requires review again.
        </p>
      </Panel>
      <JobsPanel kind="watermark" title="Cleanup job history" />
      <Panel
        title="Recorded image results"
        action={
          <RefreshButton
            onClick={() => void results.refetch()}
            busy={results.isFetching}
          />
        }
      >
        <ErrorNotice
          error={results.error}
          onRetry={() => void results.refetch()}
        />
        {results.isPending ? (
          <Loading />
        ) : results.error && !results.data ? null : !results.data?.length ? (
          <Empty title="No cleanup results">
            Per-image results appear after generation or a cleanup job.
          </Empty>
        ) : (
          <div
            className="table-scroll"
            role="region"
            aria-label="Watermark results"
            tabIndex={0}
          >
            <table>
              <thead>
                <tr>
                  <th>Product / image</th>
                  <th>Result</th>
                  <th>Method</th>
                  <th>Details</th>
                  <th>Recorded</th>
                </tr>
              </thead>
              <tbody>
                {results.data.map((row) => (
                  <tr key={row.id}>
                    <td>
                      <Link to={`/images?asin=${encodeURIComponent(row.asin)}`}>
                        {row.asin}
                      </Link>
                      <div className="small-text muted">{row.slotId}</div>
                    </td>
                    <td>
                      <Badge status={row.status} />
                    </td>
                    <td>{row.method || "Not recorded"}</td>
                    <td className="small-text">
                      {row.detail || "No additional detail"}
                      {typeof row.seconds === "number" && (
                        <div className="muted">
                          {row.seconds.toFixed(1)} seconds
                        </div>
                      )}
                    </td>
                    <td className="small-text muted">
                      {formatDate(row.generatedAt)}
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
