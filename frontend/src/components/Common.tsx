import { AlertCircle, RefreshCw, Inbox } from "lucide-react";
import type { ReactNode } from "react";

export function Heading({
  eyebrow,
  title,
  description,
  action,
}: {
  eyebrow?: string;
  title: string;
  description?: string;
  action?: ReactNode;
}) {
  return (
    <header className="page-heading">
      <div>
        {eyebrow && <p className="eyebrow">{eyebrow}</p>}
        <h1>{title}</h1>
        {description && <p className="muted">{description}</p>}
      </div>
      {action && <div className="heading-action">{action}</div>}
    </header>
  );
}
export function Panel({
  title,
  action,
  children,
  className = "",
}: {
  title?: string;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`panel ${className}`}>
      {title && (
        <div className="panel-heading">
          <h2>{title}</h2>
          {action}
        </div>
      )}
      {children}
    </section>
  );
}
export function Loading({
  label = "Loading current data",
}: {
  label?: string;
}) {
  return (
    <div className="loading" role="status">
      <RefreshCw size={18} className="spin" />
      <span>{label}...</span>
    </div>
  );
}
export function Empty({
  title,
  children,
}: {
  title: string;
  children?: ReactNode;
}) {
  return (
    <div className="empty">
      <Inbox size={30} strokeWidth={1.4} />
      <h3>{title}</h3>
      {children && <div className="muted">{children}</div>}
    </div>
  );
}
export function ErrorNotice({
  error,
  onRetry,
}: {
  error?: unknown;
  onRetry?: () => void;
}) {
  if (!error) return null;
  return (
    <div className="notice error" role="alert">
      <AlertCircle size={18} />
      <div>{error instanceof Error ? error.message : String(error)}</div>
      {onRetry && (
        <button className="button small secondary" onClick={onRetry}>
          Try again
        </button>
      )}
    </div>
  );
}
export function Notice({
  children,
  success = false,
}: {
  children: ReactNode;
  success?: boolean;
}) {
  return (
    <div className={`notice ${success ? "success" : ""}`} role="status">
      {children}
    </div>
  );
}
export function Badge({
  status,
  review = false,
}: {
  status?: string | null;
  review?: boolean;
}) {
  const value = status || "unknown";
  const good = review
    ? value === "approved"
    : [
        "completed",
        "generated",
        "healthy",
        "available",
        "removed",
        "no-mark",
      ].includes(value);
  const bad = [
    "failed",
    "error",
    "rejected",
    "unreachable",
    "unavailable",
  ].includes(value);
  const active = ["running", "generating", "scraping", "reachable"].includes(
    value,
  );
  return (
    <span
      className={`badge ${good ? "good" : bad ? "bad" : active ? "active" : "neutral"}`}
    >
      {review && "Review: "}
      {value.replaceAll("_", " ")}
    </span>
  );
}
export function RefreshButton({
  onClick,
  busy = false,
}: {
  onClick: () => void;
  busy?: boolean;
}) {
  return (
    <button
      className="button secondary small"
      onClick={onClick}
      disabled={busy}
    >
      <RefreshCw size={15} className={busy ? "spin" : ""} />
      Refresh
    </button>
  );
}
