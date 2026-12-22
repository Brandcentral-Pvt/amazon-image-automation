import { useEffect, useRef, useState } from "react";
import { useApi, useSession } from "../context";
import { withOutputFolder } from "../lib/api";

type Example = {id: string; bytes: number};

function ExampleThumbnail({path}: {path: string}) {
  const api = useApi();
  const [url, setUrl] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    let objectUrl = "";
    api.blob(path, controller.signal).then(blob => {
      if (!controller.signal.aborted) {
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
      }
    }).catch(() => {});
    return () => { controller.abort(); if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [api, path]);
  return url ? <img src={url} alt="Shot composition example" /> : <span className="muted small-text">Example</span>;
}

function base64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("Unable to read example."));
    reader.onload = () => resolve(String(reader.result).split(",")[1]);
    reader.readAsDataURL(file);
  });
}

export function ShotExamples({asin, shotId, title, examples, disabled, onBusy, onChanged, onError}: {
  asin: string; shotId: string; title: string; examples: Example[]; disabled: boolean;
  onBusy: (busy: boolean) => void; onChanged: () => Promise<void>; onError: (error: unknown) => void;
}) {
  const api = useApi(), {output} = useSession(), input = useRef<HTMLInputElement>(null);
  const path = `/api/asins/${encodeURIComponent(asin)}/shots/${encodeURIComponent(shotId)}/examples`;
  async function upload(files: FileList | null) {
    if (!files?.length) return;
    const filesToUpload = Array.from(files);
    if (examples.length + filesToUpload.length > 3) { onError(new Error("Maximum three examples per shot.")); return; }
    if (filesToUpload.some(file => file.size > 5 * 1024 * 1024)) { onError(new Error("Examples must be at most 5 MB each.")); return; }
    onBusy(true);
    let failure: unknown;
    try {
      for (const file of filesToUpload) await api.post(withOutputFolder(path, output), {content: await base64(file)});
    } catch (error) { failure = error; }
    finally { await onChanged(); if (failure) onError(failure); onBusy(false); if (input.current) input.current.value = ""; }
  }
  async function remove(id: string) {
    onBusy(true);
    try { await api.post(withOutputFolder(path + "/remove", output), {id}); await onChanged(); }
    catch (error) { onError(error); }
    finally { onBusy(false); }
  }
  return <div className="shot-examples">
    <input hidden ref={input} aria-label={`Reference examples for ${title}`} type="file" multiple accept="image/jpeg,image/png,image/webp" onChange={e => void upload(e.target.files)} />
    <button className="button secondary small" type="button" disabled={disabled || examples.length >= 3} onClick={() => input.current?.click()} aria-label={`Add examples for ${title}`}>Add examples ({examples.length}/3)</button>
    {examples.length > 0 && <div className="example-thumbnails">
      {examples.map(example => <div key={example.id}>
        <ExampleThumbnail path={withOutputFolder(path + "/" + example.id, output)} />
        <button className="button secondary small" type="button" disabled={disabled} onClick={() => void remove(example.id)} aria-label={`Remove example from ${title}`}>Remove</button>
      </div>)}
    </div>}
  </div>;
}
