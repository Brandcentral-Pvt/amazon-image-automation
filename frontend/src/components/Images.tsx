import { useEffect, useRef, useState } from "react";
import { Download, Expand, ImageOff, X } from "lucide-react";
import { useApi } from "../context";
import type { Slot, Marketplace } from "../types";
import { Badge, ErrorNotice, Loading } from "./Common";

export function ImageCard({
  asin,
  marketplace,
  slot,
  selected,
  onSelect,
  onRegenerate,
}: {
  asin: string;
  marketplace?: Marketplace;
  slot: Slot;
  selected?: boolean;
  onSelect?: (selected: boolean) => void;
  onRegenerate?: () => void;
}) {
  const api = useApi();
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<unknown>();
  const [loading, setLoading] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    let objectUrl: string | null = null;
    setUrl(null);
    setError(null);
    if (!slot.imageUrl) {
      setLoading(false);
      return () => controller.abort();
    }
    setLoading(true);
    api
      .blob(slot.imageUrl, controller.signal)
      .then((blob) => {
        if (controller.signal.aborted) return;
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(e);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [api, slot.imageUrl, slot.generatedAt, slot.imageVersion, attempt]);
  const fileName = `${asin}_${marketplace ? marketplace + "_" : ""}${(slot.targetFile || slot.id + ".png").split(/[\\/]/).pop()}`;
  return (
    <article className="image-card">
      <div className="image-preview">
        {loading ? (
          <Loading label="Loading image" />
        ) : url ? (
          <button
            className="image-open"
            onClick={() => dialog.current?.showModal()}
            aria-label={`Preview ${slot.title}`}
          >
            <img src={url} alt={`${asin}: ${slot.title}`} />
            <span className="expand-icon">
              <Expand size={17} />
            </span>
          </button>
        ) : (
          <div className="image-missing">
            <ImageOff size={27} />
            <span>
              {slot.imageUrl ? "Image unavailable" : "No generated image"}
            </span>
          </div>
        )}
        {onSelect && slot.imageUrl && (
          <label className="image-select">
            <input
              type="checkbox"
              checked={selected || false}
              onChange={(e) => onSelect(e.target.checked)}
              aria-label={`Select ${slot.title} for review`}
            />
          </label>
        )}
      </div>
      <div className="image-info">
        <div className="row wrap">
          <span className="slot-number">
            {String(slot.order).padStart(2, "0")}
          </span>
          <h3>{slot.title || slot.id.replaceAll("_", " ")}</h3>
        </div>
        <div className="row wrap">
          <Badge status={slot.status} />
          {slot.imageUrl && (
            <Badge
              status={slot.reviewStatus || slot.review?.status || "pending"}
              review
            />
          )}
        </div>
        {slot.error && <p className="error-text small-text">{slot.error}</p>}
        {slot.visualQa && <p className="small-text muted">Visual QA: {slot.visualQa.status} · {slot.visualQa.reason}</p>}
        {slot.validationDetail && (
          <p className="error-text small-text">{slot.validationDetail}</p>
        )}
        <p className="muted small-text">
          Watermark: {slot.watermarkStatus || "unverified"}
          {slot.watermarkDetail ? ` · ${slot.watermarkDetail}` : ""}
        </p>
        {slot.reviewNotes && (
          <p className="small-text">Review: {slot.reviewNotes}</p>
        )}
        <ErrorNotice error={error} onRetry={() => setAttempt((n) => n + 1)} />
        <div className="row wrap">
          {url && (
            <a
              className="button secondary small"
              href={url}
              download={fileName}
            >
              <Download size={14} />
              {marketplace ? "PNG master" : "Download"}
            </a>
          )}
          {onRegenerate && (
            <button className="button text small" onClick={onRegenerate}>
              {slot.imageUrl ? "Regenerate" : "Generate"}
            </button>
          )}
        </div>
      </div>
      <dialog
        ref={dialog}
        className="image-dialog"
        onClick={(e) => {
          if (e.target === dialog.current) dialog.current?.close();
        }}
      >
        <div className="dialog-heading">
          <h2>{slot.title}</h2>
          <button
            className="icon-button"
            onClick={() => dialog.current?.close()}
            aria-label="Close image preview"
          >
            <X />
          </button>
        </div>
        {url && (
          <img
            className="full-image"
            src={url}
            alt={`${asin}: ${slot.title}`}
          />
        )}
        <div className="dialog-actions">
          {url && (
            <a className="button primary" href={url} download={fileName}>
              <Download size={16} />
              {marketplace ? "Download PNG master" : "Download image"}
            </a>
          )}
        </div>
      </dialog>
    </article>
  );
}
