import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Pause, Play, RotateCcw, X } from "lucide-react";
import { useApi, useResource } from "../context";
import { ACTIVE_JOB_STATES, formatDate } from "../lib/api";
import type { Job, JobAction } from "../types";
import {
  Badge,
  Empty,
  ErrorNotice,
  Loading,
  Panel,
  RefreshButton,
} from "./Common";

export function jobActions(status: string): JobAction[] {
  if (status === "running" || status === "queued") return ["pause", "cancel"];
  if (status === "paused") return ["resume", "cancel"];
  if (["partial", "failed", "interrupted", "cancelled"].includes(status))
    return ["retry"];
  return [];
}

export function JobsPanel({
  limit,
  kind,
  title = "Job history",
}: {
  limit?: number;
  kind?: Job["kind"];
  title?: string;
}) {
  const api = useApi(),
    queries = useQueryClient();
  const result = useResource<Job[]>("/api/jobs", (jobs) =>
    jobs?.some((job) => ACTIVE_JOB_STATES.has(job.status)) ? 3000 : false,
  );
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<unknown>();
  async function control(job: Job, action: JobAction) {
    setPending(job.id);
    setError(null);
    try {
      await api.post<Job>("/api/jobs/control", { jobId: job.id, action });
      await queries.invalidateQueries();
    } catch (e) {
      setError(e);
    } finally {
      setPending(null);
    }
  }
  const jobs = (result.data || [])
    .filter((job) => !kind || job.kind === kind)
    .sort((a, b) => (b.createdAt || "").localeCompare(a.createdAt || ""));
  const shown = limit ? jobs.slice(0, limit) : jobs;
  const icons = { pause: Pause, resume: Play, cancel: X, retry: RotateCcw };
  return (
    <Panel
      title={title}
      action={
        <RefreshButton
          onClick={() => void result.refetch()}
          busy={result.isFetching}
        />
      }
    >
      <ErrorNotice
        error={error || result.error}
        onRetry={() => void result.refetch()}
      />
      {result.isPending ? (
        <Loading />
      ) : result.error && !result.data ? null : !shown.length ? (
        <Empty title="No jobs yet">
          Start a scrape or generate images to create your first job.
        </Empty>
      ) : (
        <div className="job-list">
          {shown.map((job) => (
            <article className="job" key={job.id}>
              <div className="job-main">
                <div className="row wrap">
                  <span className="job-kind">{job.kind}{job.marketplace ? ` · ${job.marketplace.toUpperCase()}` : ""}</span>
                  <Badge status={job.status} />
                  <code className="subtle">{job.id}</code>
                </div>
                <h3>
                  {job.asins?.join(", ") || job.asin || "No ASIN recorded"}
                </h3>
                <p className="muted small-text">
                  {formatDate(job.createdAt)}{job.outputFolder && ` · ${job.outputFolder}`}
                  {job.currentSlot &&
                    ` · ${job.currentSlot.replaceAll("_", " ")}`}
                </p>
                {job.error && <p className="error-text">{job.error}</p>}
                {job.status === "pausing" && (
                  <p className="small-text">
                    Pauses after the current image finishes.
                  </p>
                )}
                {job.status === "cancelling" && (
                  <p className="small-text">
                    Stops after the current image. A submitted generation cannot
                    be recalled.
                  </p>
                )}
                {job.childJobId && <p className="small-text muted">Generation queued separately: <code>{job.childJobId}</code></p>}
                {job.parentJobId && <p className="small-text muted">Created from scrape: <code>{job.parentJobId}</code></p>}
                <div className="progress-row">
                  <progress
                    max={100}
                    value={Math.max(
                      0,
                      Math.min(100, Number(job.progress) || 0),
                    )}
                    aria-label={`${job.kind} progress for ${job.asin}`}
                  />
                  <span>{Math.round(Number(job.progress) || 0)}%</span>
                </div>
                <p className="small-text muted">
                  {job.kind === "generate"
                    ? `${job.slotsCompleted} of ${job.slotsTotal} images complete${job.slotsFailed ? ` · ${job.slotsFailed} failed` : ""}`
                    : `${job.unitsCompleted ?? 0} of ${job.unitsTotal ?? job.asins?.length ?? 0} ${job.progressUnit || "items"} processed`}
                </p>
              </div>
              <div className="job-actions">
                {job.canControl !== false && jobActions(job.status).map((action) => {
                  const Icon = icons[action];
                  return (
                    <button
                      key={action}
                      className="button secondary small"
                      disabled={pending === job.id}
                      onClick={() => void control(job, action)}
                      aria-label={`${action} ${job.id}`}
                    >
                      <Icon size={14} />
                      {action === "retry"
                        ? "Retry remaining"
                        : action[0].toUpperCase() + action.slice(1)}
                    </button>
                  );
                })}
                {ACTIVE_JOB_STATES.has(job.status) && (
                  <span className="small-text muted">
                    Updates automatically
                  </span>
                )}
              </div>
            </article>
          ))}
        </div>
      )}
    </Panel>
  );
}
