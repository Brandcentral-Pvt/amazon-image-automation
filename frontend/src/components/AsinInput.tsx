import { useId, useRef, useState, type DragEvent } from "react";
import { FileUp } from "lucide-react";
import { extractAsins, parseAsins } from "../lib/api";

const MAX_FILE_BYTES = 2 * 1024 * 1024;
const ACCEPTED = /\.(txt|csv|tsv)$/i;

function readText(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(file);
  });
}

/** ASIN entry that also takes a .txt/.csv list by file picker or drag and drop. */
export function AsinInput({
  label,
  value,
  onChange,
  placeholder,
  help,
  rows = 3,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  help?: string;
  rows?: number;
}) {
  const id = useId();
  const picker = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState("");
  const parsed = parseAsins(value);

  async function importFiles(files: File[]) {
    setNote("");
    setProblem("");
    if (!files.length) return;
    const rejected = files.find(
      (file) => !ACCEPTED.test(file.name) || file.size > MAX_FILE_BYTES,
    );
    if (rejected) {
      setProblem(
        ACCEPTED.test(rejected.name)
          ? `${rejected.name} is larger than 2 MB. Split the list and import it in parts.`
          : `${rejected.name} is not a .txt, .csv or .tsv file. Export the list as CSV and try again.`,
      );
      return;
    }
    try {
      const found: string[] = [];
      let ignored = 0;
      for (const file of files) {
        const result = extractAsins(await readText(file));
        found.push(...result.asins);
        ignored += result.ignored;
      }
      const existing = new Set(parsed.asins);
      const added = [...new Set(found)].filter((asin) => !existing.has(asin));
      if (!found.length) {
        setProblem(
          `No ASINs found in ${files.map((file) => file.name).join(", ")}. Each ASIN is ten letters and digits, such as B0DEMO1234.`,
        );
        return;
      }
      if (added.length)
        onChange([value.trim(), ...added].filter(Boolean).join("\n"));
      const skipped = found.length - added.length;
      setNote(
        `Added ${added.length} ASIN${added.length === 1 ? "" : "s"} from ${files.map((file) => file.name).join(", ")}.` +
          (skipped ? ` ${skipped} already listed.` : "") +
          (ignored ? ` ${ignored} other entries skipped.` : ""),
      );
    } catch {
      setProblem("That file could not be read. Save it as plain text or CSV and try again.");
    }
  }

  function drop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
    void importFiles(Array.from(event.dataTransfer.files));
  }

  return (
    <div className="asin-input grow">
      <label htmlFor={id}>{label}</label>
      <div
        className={`asin-drop ${dragging ? "dragging" : ""}`}
        onDragOver={(event) => {
          if (!Array.from(event.dataTransfer.types).includes("Files")) return;
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={drop}
      >
        <textarea
          id={id}
          rows={rows}
          value={value}
          onChange={(event) => onChange(event.target.value)}
          placeholder={placeholder}
          required
          spellCheck={false}
          autoComplete="off"
          aria-describedby={`${id}-status`}
        />
        {dragging && (
          <div className="asin-drop-hint" aria-hidden="true">
            Drop the list to import its ASINs
          </div>
        )}
      </div>
      <div className="asin-input-footer">
        <button
          type="button"
          className="button secondary small"
          onClick={() => picker.current?.click()}
        >
          <FileUp size={15} aria-hidden="true" />
          Import list
        </button>
        <input
          ref={picker}
          type="file"
          className="sr-only"
          accept=".txt,.csv,.tsv,text/plain,text/csv"
          multiple
          tabIndex={-1}
          aria-label={`Import ${label} from a file`}
          onChange={(event) => {
            const files = Array.from(event.target.files || []);
            event.target.value = "";
            void importFiles(files);
          }}
        />
        <span className="small-text muted" id={`${id}-status`}>
          {parsed.asins.length
            ? `${parsed.asins.length} ASIN${parsed.asins.length === 1 ? "" : "s"} ready` +
              (parsed.invalid.length
                ? `, ${parsed.invalid.length} not recognised`
                : "")
            : help || "Type or paste ASINs, or import a .txt or .csv list."}
        </span>
      </div>
      {note && (
        <p className="small-text asin-import-note" role="status">
          {note}
        </p>
      )}
      {problem && (
        <p className="small-text error-text" role="alert">
          {problem}
        </p>
      )}
    </div>
  );
}
