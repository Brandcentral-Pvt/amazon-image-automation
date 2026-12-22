import { useEffect, useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Save } from "lucide-react";
import { useApi, useResource, useSession } from "../context";
import type { Settings } from "../types";
import {
  ErrorNotice,
  Heading,
  Loading,
  Notice,
  Panel,
} from "../components/Common";
import { Tabs } from "../components/Tabs";
import { CatalogRulesEditor } from "../components/CatalogRules";
import { GeminiConnectionPanel } from "../components/GeminiConnection";

type Group = "catalog" | "generation" | "chatgpt" | "gemini" | "studio" | "scraper" | "watermark" | "output" | "paapi" | "spapi";
interface Field {
  key: string;
  label: string;
  type: "number" | "text" | "check" | "select" | "pair" | "password";
  options?: string[];
  help?: string;
  min?: number;
  max?: number;
  readOnly?: boolean;
}
const fields: Record<Group, Field[]> = {
  catalog: [],
  generation: [
    {
      key: "provider",
      label: "Image generation provider",
      type: "select",
      options: ["gemini", "chatgpt"],
      help: "ChatGPT uses the signed-in chatgpt.com website through the local Chrome session; it does not use an OpenAI API key.",
    },
  ],
  chatgpt: [
    { key: "parallelTabs", label: "Parallel ChatGPT tabs", type: "number", min: 1, max: 8, help: "Maximum active requests after the hero image. Account limits still apply." },
    { key: "maxReferenceImages", label: "Maximum reference images", type: "number", min: 1, max: 20 },
    { key: "generationTimeoutSec", label: "Image generation timeout (seconds)", type: "number", min: 30, max: 900 },
    { key: "planningTimeoutSec", label: "Prompt planning timeout (seconds)", type: "number", min: 30, max: 900 },
    { key: "uploadTimeoutSec", label: "Reference upload timeout (seconds)", type: "number", min: 10, max: 180 },
  ],
  gemini: [
    {
      key: "browserMode",
      label: "Browser connection",
      type: "select",
      options: ["existing", "isolated"],
      help: "Existing attaches to a running Chrome CDP session. Isolated opens a separate automation profile.",
    },
    {
      key: "cdpUrl",
      label: "Local CDP endpoint",
      type: "text",
      help: "For existing mode, Chrome must already expose this loopback endpoint.",
    },
    {
      key: "maxReferenceImages",
      label: "Maximum reference images",
      type: "number",
      min: 1,
      max: 20,
    },
    {
      key: "generationTimeoutSec",
      label: "Generation timeout (seconds)",
      type: "number",
      min: 30,
      max: 900,
    },
    {
      key: "uploadWaitSec",
      label: "Upload wait (seconds)",
      type: "number",
      min: 1,
      max: 120,
    },
    {
      key: "slotRetries",
      label: "Retries per image",
      type: "number",
      min: 0,
      max: 5,
    },
    {
      key: "parallelTabs",
      label: "Parallel Gemini tabs (1-8)",
      type: "number",
      min: 1,
      max: 8,
      help: "Opens up to 8 Gemini tabs simultaneously to generate slots in parallel.",
    },
    {
      key: "parallelAnchorFirst",
      label: "Generate hero panel first to anchor model identity before parallel tabs",
      type: "check",
    },
    {
      key: "betweenSlotsSec",
      label: "Delay between images (min / max seconds)",
      type: "pair",
      min: 0,
      max: 3600,
    },
    {
      key: "aspectRatio",
      label: "Image aspect ratio",
      type: "text",
      readOnly: true,
      help: "Must match the output width and height.",
    },
    {
      key: "attachReferencesEverySlot",
      label: "Attach references for every image",
      type: "check",
    },
    {
      key: "newChatPerSlot",
      label: "Start a fresh conversation for each image",
      type: "check",
    },
  ],
  studio: [
    {
      key: "panelCount",
      label: "Images per product",
      type: "number",
      readOnly: true,
    },
    {
      key: "panelWidth",
      label: "Output width (pixels)",
      type: "number",
      min: 1000,
      max: 8192,
    },
    {
      key: "panelHeight",
      label: "Output height (pixels)",
      type: "number",
      min: 1000,
      max: 8192,
    },
    {
      key: "aiPlanning",
      label: "Use the selected website model to plan requested shots",
      type: "check",
      help: "The plan is validated and wrapped in local product-fidelity rules; if planning fails, local prompts are used.",
    },
    {
      key: "aiShotValidation",
      label: "AI visual review of generated catalogue shots",
      type: "check",
      help: "Checks actual images against selected roles after generation. Rejected shots cannot be exported. Uncertain or unavailable checks require human review.",
    },
    {
      key: "autoGenerateAfterScrape",
      label: "Legacy API auto-generate after scrape",
      type: "check",
      help: "Applies only to legacy scrape API clients. The dashboard waits for explicit shot selection.",
    },
  ],
  paapi: [
    { key: "accessKey", label: "PA-API Access Key", type: "password", help: "Leave blank to retain the configured key." },
    { key: "secretKey", label: "PA-API Secret Key", type: "password", help: "Write-only. Leave blank to retain the configured key." },
    { key: "associateTag", label: "Associate Tag", type: "text", help: "Your Amazon Associates Tracking ID (e.g., yourtag-21)" },
    { key: "marketplace", label: "Marketplace", type: "text", help: "Marketplace code (e.g., IN, US, UK, DE)" },
  ],
  spapi: [
    { key: "clientId", label: "SP-API Client ID", type: "password", help: "Leave blank to retain the configured ID." },
    { key: "clientSecret", label: "SP-API Client Secret", type: "password", help: "Write-only. Leave blank to retain the configured secret." },
    { key: "refreshToken", label: "SP-API Refresh Token", type: "password", help: "Write-only. Leave blank to retain the configured token." },
    { key: "marketplaceId", label: "Marketplace ID", type: "text", help: "Amazon marketplace ID (e.g., A21TJRUUN4KGV for India)" },
    { key: "region", label: "Region", type: "text", help: "SP-API region (eu, na, fe)" },
  ],
  scraper: [
    { key: "domain", label: "Amazon marketplace domain", type: "text" },
    { key: "locale", label: "Marketplace language", type: "text" },
    {
      key: "maxGalleryImages",
      label: "Maximum reference downloads",
      type: "number",
      min: 1,
      max: 50,
    },
    {
      key: "minImagePx",
      label: "Minimum source image dimension",
      type: "number",
      min: 100,
      max: 4096,
    },
    {
      key: "scrollPasses",
      label: "Page scroll passes",
      type: "number",
      min: 0,
      max: 20,
    },
    {
      key: "pageTimeoutMs",
      label: "Page timeout (milliseconds)",
      type: "number",
      min: 5000,
      max: 300000,
    },
    {
      key: "delayBetweenAsins",
      label: "Delay between products (min / max seconds)",
      type: "pair",
      min: 0,
      max: 3600,
    },
  ],
  watermark: [
    { key: "enabled", label: "Run the local watermark engine", type: "check" },
    {
      key: "engineDir",
      label: "Engine directory on the API server",
      type: "text",
    },
    {
      key: "python",
      label: "Python executable (blank uses engine environment)",
      type: "text",
    },
    {
      key: "model",
      label: "Model file (blank uses engine default)",
      type: "text",
    },
    {
      key: "device",
      label: "Processing device",
      type: "select",
      options: ["cpu", "cuda", "auto"],
    },
    {
      key: "threads",
      label: "Threads (0 uses runtime default)",
      type: "number",
      min: 0,
      max: 128,
    },
    {
      key: "timeoutSec",
      label: "Timeout per image (seconds)",
      type: "number",
      min: 10,
      max: 900,
    },
  ],
  output: [
    {
      key: "root",
      label: "Output directory on the API server",
      type: "text",
      help: "Changing this location changes the products and files displayed in the workspace.",
    },
    {
      key: "keepBaseImages",
      label: "Keep original reference images",
      type: "check",
      readOnly: true,
      help: "Required. References are retained for reliable resume and product fidelity.",
    },
  ],
};

export function SettingsPage() {
  const api = useApi(),
    queries = useQueryClient(),
    { connection, connect } = useSession();
  const result = useResource<Settings>("/api/settings");
  const [draft, setDraft] = useState<Settings | null>(null),
    [dirty, setDirty] = useState(false);
  const [tab, setTab] = useState<Group>("generation"),
    [busy, setBusy] = useState(false),
    [message, setMessage] = useState("");
  const [error, setError] = useState<unknown>();
  useEffect(() => {
    if (result.data && !dirty) setDraft(structuredClone(result.data));
  }, [result.data, dirty]);
  function update(group: Group, field: string, value: unknown) {
    setDraft((current) =>
      current
        ? { ...current, [group]: { ...current[group], [field]: value } }
        : current,
    );
    setDirty(true);
    setMessage("");
  }
  async function save(event: FormEvent) {
    event.preventDefault();
    if (!draft) return;
    if (draft.watermark.enabled && !draft.watermark.engineDir.trim()) {
      setTab("watermark");
      setError(new Error("To enable watermark cleanup, enter the engine directory first. Otherwise turn watermark cleanup off."));
      return;
    }
    setBusy(true);
    setError(null);
    setMessage("");
    try {
      const saved = await api.post<Settings>("/api/settings", {
        settings: draft,
      });
      queries.setQueryData([api.key, "/api/settings"], saved);
      setDraft(structuredClone(saved));
      setDirty(false);
      setMessage("Settings saved to the server configuration.");
      await queries.invalidateQueries();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }
  const tabs = [
    { id: "generation", label: "Generation provider" },
    { id: "chatgpt", label: "ChatGPT" },
    { id: "gemini", label: "Gemini" },
    { id: "studio", label: "Image output" },
    { id: "catalog", label: "Catalogue rules" },
    { id: "paapi", label: "PA-API 5.0" },
    { id: "spapi", label: "SP-API" },
    { id: "scraper", label: "Amazon scraper" },
    { id: "watermark", label: "Watermark engine" },
    { id: "output", label: "Storage" },
  ];
  return (
    <>
      <Heading
        eyebrow="WORKSPACE SETTINGS"
        title="Configure your workflow"
        description="Choose Gemini or the signed-in ChatGPT website. ChatGPT uses the local Chrome session, not an OpenAI API key; its web UI may change."
      />
      <GeminiConnectionPanel provider={draft?.generation.provider} />
      {draft?.generation.provider === "chatgpt" && (
        <Notice>
          Sign in to chatgpt.com in the same dedicated Chrome profile used by the
          local CDP session. The ChatGPT website UI is not a stable API; test a
          small batch before production use. The dashboard does not store your
          ChatGPT password or browser cookies.
        </Notice>
      )}
      <Panel title="Server connection">
        <div className="row between wrap">
          <div>
            <code>{connection?.url}</code>
            <p className="muted small-text">
              The access token is stored for this browser tab only.
            </p>
          </div>
          <button className="button secondary" onClick={() => connect(null)}>
            Disconnect / change server
          </button>
        </div>
      </Panel>
      <ErrorNotice error={result.error} onRetry={() => void result.refetch()} />
      {result.isPending ? (
        <Loading />
      ) : (
        draft && (
          <Panel>
            <Tabs
              tabs={tabs}
              value={tab}
              onChange={(value) => setTab(value as Group)}
              label="Settings sections"
              panelId="settings-panel"
            />
            <form onSubmit={save}>
              <div
                role="tabpanel"
                id="settings-panel"
                aria-labelledby={`settings-panel-tab-${tab}`}
                className="settings-panel"
              >
                <h2>{tabs.find((item) => item.id === tab)?.label}</h2>
                {tab === "catalog" && draft.catalog && <CatalogRulesEditor value={draft.catalog} onChange={catalog => {
                  setDraft(current => current ? {...current, catalog} : current); setDirty(true); setMessage("");
                }} />}
                <div className="form-grid">
                  {fields[tab].map((field) => {
                    const values = draft[tab] as unknown as Record<
                        string,
                        unknown
                      >,
                      value = values[field.key];
                    return (
                      <label
                        className={field.type === "check" ? "check-row" : ""}
                        key={`${tab}.${field.key}`}
                      >
                        {field.type === "check" ? (
                          <>
                            <input
                              type="checkbox"
                              checked={Boolean(value)}
                              disabled={field.readOnly}
                              onChange={(e) =>
                                update(tab, field.key, e.target.checked)
                              }
                            />
                            <span>{field.label}</span>
                          </>
                        ) : (
                          <>
                            {field.label}
                            {field.type === "select" ? (
                              <select
                                value={String(value ?? "")}
                                onChange={(e) =>
                                  update(tab, field.key, e.target.value)
                                }
                              >
                                {field.options?.map((option) => (
                                  <option key={option} value={option}>
                                    {option}
                                  </option>
                                ))}
                              </select>
                            ) : field.type === "pair" ? (
                              <div className="pair-fields">
                                {[0, 1].map((index) => (
                                  <input
                                    key={index}
                                    type="number"
                                    aria-label={`${field.label} ${index === 0 ? "minimum" : "maximum"}`}
                                    value={(value as number[])?.[index] ?? 0}
                                    min={field.min}
                                    max={field.max}
                                    required
                                    onChange={(e) => {
                                      const pair = [...(value as number[])];
                                      pair[index] = Number(e.target.value);
                                      update(tab, field.key, pair);
                                    }}
                                  />
                                ))}
                              </div>
                            ) : (
                              <input
                                type={field.type}
                                value={
                                  typeof value === "number" ||
                                  typeof value === "string"
                                    ? value
                                    : ""
                                }
                                min={field.min}
                                max={field.max}
                                readOnly={field.readOnly}
                                required={
                                  ![
                                    "python",
                                    "model",
                                    "engineDir",
                                    "cdpUrl",
                                  ].includes(field.key)
                                }
                                onChange={(e) =>
                                  update(
                                    tab,
                                    field.key,
                                    field.type === "number"
                                      ? Number(e.target.value)
                                      : e.target.value,
                                  )
                                }
                              />
                            )}
                          </>
                        )}
                        {field.help && (
                          <span className="field-help">{field.help}</span>
                        )}
                      </label>
                    );
                  })}
                </div>
              </div>
              <ErrorNotice error={error} />
              {message && <Notice success>{message}</Notice>}
              <div className="form-footer">
                <p className="small-text muted">
                  Wait for unfinished jobs before changing server settings.
                  {dirty ? " You have unsaved changes." : ""}
                </p>
                <button
                  className="button primary"
                  type="submit"
                  disabled={busy || !dirty}
                >
                  <Save size={16} />
                  {busy ? "Saving..." : "Save settings"}
                </button>
              </div>
            </form>
          </Panel>
        )
      )}
    </>
  );
}
