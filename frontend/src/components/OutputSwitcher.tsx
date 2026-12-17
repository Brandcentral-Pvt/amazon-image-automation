import { useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, FolderOpen, X } from "lucide-react";
import { useApi, useSession } from "../context";
import { normalizeOutputFolder } from "../lib/api";
import type { OutputFolders } from "../types";

const NEW_FOLDER = "__new__";

/** Choose the batch or seller folder every page reads from and writes to, or create one. */
export function OutputSwitcher({ admin = true }: { admin?: boolean }) {
  const api = useApi();
  const queries = useQueryClient();
  const { output, setOutput } = useSession();
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const folders = useQuery<OutputFolders, Error>({
    queryKey: [api.key, "/api/outputs"],
    queryFn: ({ signal }) => api.get<OutputFolders>("/api/outputs", signal),
    staleTime: 5000,
    retry: false,
  });
  const details = folders.data?.details || [];
  const known = details.some((folder) => folder.name === output);

  function close() {
    setCreating(false);
    setName("");
    setProblem("");
  }

  async function create(event: FormEvent) {
    event.preventDefault();
    setProblem("");
    let folder: string;
    try {
      folder = normalizeOutputFolder(name);
      if (!folder) throw new Error("Enter a folder name.");
    } catch (error) {
      setProblem((error as Error).message);
      return;
    }
    setBusy(true);
    try {
      const saved = await api.post<OutputFolders>("/api/outputs", {
        name: folder,
      });
      queries.setQueryData([api.key, "/api/outputs"], saved);
      setOutput(folder);
      close();
    } catch (error) {
      setProblem(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="output-switcher">
      <FolderOpen size={16} aria-hidden="true" />
      <label className="sr-only" htmlFor="output-folder">
        Output folder
      </label>
      <select
        id="output-folder"
        value={creating ? NEW_FOLDER : output}
        title="Select the seller or output folder for this workspace."
        onChange={(event) => {
          if (event.target.value === NEW_FOLDER) {
            setCreating(true);
            return;
          }
          close();
          setOutput(event.target.value);
        }}
      >
        {admin ? <option value="">
          Default folder (admin only)
          {folders.data ? ` (${folders.data.defaultProducts})` : ""}
        </option> : <option value="" disabled>Select a seller</option>}
        {details.map((folder) => (
          <option key={folder.name} value={folder.name} disabled={folder.available === false}>
            {folder.label || folder.name} ({folder.products}){folder.active === false ? " (archived)" : ""}{folder.available === false ? " (unavailable)" : ""}
          </option>
        ))}
        {admin && output && !known && <option value={output}>{output}</option>}
        {admin && <option value={NEW_FOLDER}>New folder…</option>}
      </select>
      {admin && creating && (
        <form className="output-create" onSubmit={create}>
          <label htmlFor="output-folder-name">New folder name</label>
          <div className="row">
            <input
              id="output-folder-name"
              name="output-folder-name"
              value={name}
              autoFocus
              autoComplete="off"
              spellCheck={false}
              maxLength={64}
              placeholder="seller-a…"
              aria-invalid={problem ? true : undefined}
              aria-describedby="output-folder-help"
              onChange={(event) => setName(event.target.value)}
            />
            <button className="button primary small" disabled={busy} type="submit">
              <Check size={14} aria-hidden="true" />
              {busy ? "Creating…" : "Create"}
            </button>
            <button
              className="icon-button"
              type="button"
              onClick={close}
              aria-label="Cancel new folder"
            >
              <X size={16} />
            </button>
          </div>
          <p className="small-text muted" id="output-folder-help">
            Letters, digits, dot, underscore or hyphen. Saved as
            output/&lt;name&gt;/&lt;ASIN&gt;.
          </p>
          {problem && (
            <p className="small-text error-text" role="alert">
              {problem}
            </p>
          )}
        </form>
      )}
    </div>
  );
}
