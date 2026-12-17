import { Link } from "react-router-dom";
import { ArrowUpRight, Boxes, Image, Layers3, ShieldCheck } from "lucide-react";
import { useResource } from "../context";
import { formatBytes } from "../lib/api";
import type { Health, Stats } from "../types";
import {
  Badge,
  ErrorNotice,
  Heading,
  Loading,
  Panel,
  RefreshButton,
} from "../components/Common";
import { JobsPanel } from "../components/Jobs";

export function Dashboard({ admin = true }: { admin?: boolean }) {
  const stats = useResource<Stats>("/api/stats", 10000),
    health = useResource<Health>("/api/health", 15000, admin);
  const metrics = [
    {
      label: "Products in workspace",
      value: stats.data?.totalASINs,
      icon: Boxes,
      note: "Recorded ASINs",
    },
    {
      label: "Generated images",
      value: stats.data?.totalImagesGenerated,
      icon: Image,
      note: "Saved output files",
    },
    {
      label: "Awaiting review",
      value: stats.data?.reviewPending,
      icon: Layers3,
      note: "Technical checks passed",
    },
    {
      label: "Approved images",
      value: stats.data?.reviewApproved,
      icon: ShieldCheck,
      note: "Human review recorded",
    },
  ];
  return (
    <>
      <Heading
        eyebrow="WORKSPACE OVERVIEW"
        title="Product imagery, under control."
        description="Follow references, generation, and review from one workspace."
        action={
          <Link className="button primary" to="/asins">
            Add products
            <ArrowUpRight size={16} />
          </Link>
        }
      />
      <ErrorNotice error={stats.error} onRetry={() => void stats.refetch()} />
      <div className="metrics-grid">
        {metrics.map((item) => (
          <section className="metric" key={item.label}>
            <div className="metric-top">
              <span>{item.label}</span>
              <item.icon size={18} />
            </div>
            <strong
              className={
                item.value === undefined ? "metric-missing" : undefined
              }
            >
              {item.value === undefined
                ? "Unavailable"
                : item.value.toLocaleString()}
            </strong>
            <p>{stats.isPending ? "Loading recorded data..." : item.note}</p>
          </section>
        ))}
      </div>
      <div className="overview-grid">
        {admin && <Panel
          title="System checks"
          action={
            <RefreshButton
              onClick={() => void health.refetch()}
              busy={health.isFetching}
            />
          }
        >
          <ErrorNotice error={health.error} />
          {health.isPending ? (
            <Loading />
          ) : health.data ? (
            <div className="health-list">
              <HealthLine
                title={`${health.data.provider.name} browser`}
                status={health.data.provider.status}
                detail={health.data.provider.detail}
              />
              {health.data.provider.authentication !== "ui_ready" && health.data.provider.name === "Gemini" && (
                <Link className="button secondary small" to="/settings">
                  Connect Gemini
                  <ArrowUpRight size={15} />
                </Link>
              )}
              <HealthLine
                title="Job worker"
                status={
                  health.data.jobs.workerRunning ? "available" : "unavailable"
                }
                detail={`${health.data.jobs.active} active jobs · ${health.data.jobs.queued} queued jobs`}
              />
              <HealthLine
                title="Amazon scraper"
                status={health.data.scraper.status}
                detail={health.data.scraper.detail}
              />
              <HealthLine
                title="Watermark engine"
                status={health.data.watermark.status}
                detail={health.data.watermark.detail}
              />
              <HealthLine
                title="Output storage"
                status={health.data.storage.status}
                detail={`${formatBytes(health.data.storage.freeBytes)} free of ${formatBytes(health.data.storage.totalBytes)}`}
              />
              <p className="small-text muted">
                Browser reachability does not confirm ChatGPT sign-in, Gemini
                login, image availability, or future account access.
              </p>
            </div>
          ) : null}
        </Panel>}
        <Panel className="workflow-panel" title="Your next step">
          <p className="muted">
            Each output moves through three separate checkpoints.
          </p>
          <ol className="workflow-list">
            <li>
              <span>1</span>
              <div>
                <h3>Collect the product</h3>
                <p>Scrape an ASIN to save product details and references.</p>
              </div>
            </li>
            <li>
              <span>2</span>
              <div>
                <h3>Create the image set</h3>
                <p>
                  The selected website provider creates each image and saves job progress.
                </p>
              </div>
            </li>
            <li>
              <span>3</span>
              <div>
                <h3>Review what customers will see</h3>
                <p>
                  Check product accuracy, text, and quality before approval.
                </p>
              </div>
            </li>
          </ol>
          <Link className="button secondary" to="/generation">
            Open generation
            <ArrowUpRight size={15} />
          </Link>
        </Panel>
      </div>
      <JobsPanel limit={5} title="Recent activity" />
    </>
  );
}

function HealthLine({
  title,
  status,
  detail,
}: {
  title: string;
  status: string;
  detail: string;
}) {
  return (
    <div className="health-item">
      <div className="row between">
        <h3>{title}</h3>
        <Badge status={status} />
      </div>
      <p className="muted small-text">{detail}</p>
    </div>
  );
}
