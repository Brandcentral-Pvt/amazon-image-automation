import { useState } from "react";
import { Download } from "lucide-react";
import { useApi, useSession } from "../context";
import type { Marketplace } from "../types";
import { saveBlob } from "../lib/api";

/** Download the completed images of one or more products as a single ZIP. */
export function DownloadZipButton({
  asins,
  marketplace,
  slotIds,
  approvedOnly = false,
  label,
  className = "button secondary small",
}: {
  asins: string[];
  marketplace?: Marketplace;
  slotIds?: string[];
  approvedOnly?: boolean;
  label: string;
  className?: string;
}) {
  const api = useApi();
  const { output } = useSession();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");

  async function download() {
    setBusy(true);
    setProblem("");
    try {
      const blob = await api.archive({
        asins,
        out: output,
        approvedOnly,
        ...(marketplace ? { marketplace } : {}),
        ...(slotIds?.length ? { slotIds } : {}),
      });
      const subject =
        asins.length === 1 ? asins[0] : `${asins.length}-products`;
      saveBlob(
        blob,
        `${output || "images"}-${subject}${marketplace ? `-${marketplace}` : ""}${approvedOnly ? "-approved" : ""}.zip`,
      );
    } catch (error) {
      setProblem(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <span className="download-zip">
      <button
        type="button"
        className={className}
        disabled={busy || !asins.length}
        onClick={() => void download()}
      >
        <Download size={15} aria-hidden="true" />
        {busy ? "Preparing ZIP…" : label}
      </button>
      {problem && (
        <span className="small-text error-text" role="alert">
          {problem}
        </span>
      )}
    </span>
  );
}
