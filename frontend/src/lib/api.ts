import type { Connection, Envelope } from "../types";

export const CONNECTION_KEY = "image-studio.connection.v1";
export const OUTPUT_KEY = "image-studio.output.v1";
const OUTPUT_FOLDER = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const dashboardLocation =
  typeof window !== "undefined" ? window.location : undefined;
export function defaultApiUrl(
  location: Pick<Location, "origin" | "protocol" | "hostname"> | undefined,
  configured?: string,
): string {
  if (configured && configured !== "same-origin") return configured;
  if (location && (configured === "same-origin" || location.protocol === "https:"))
    return location.origin;
  return `${location?.protocol || "http:"}//${location?.hostname || "127.0.0.1"}:8000`;
}
export const DEFAULT_API_URL = defaultApiUrl(dashboardLocation, import.meta.env.VITE_API_URL);

export class ApiError extends Error {
  constructor(
    message: string,
    public status = 0,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export function normalizeApiUrl(value: string): string {
  const url = new URL(value.trim() || DEFAULT_API_URL);
  if (
    !["http:", "https:"].includes(url.protocol) ||
    url.username ||
    url.password ||
    url.search ||
    url.hash
  ) {
    throw new Error(
      "Enter an HTTP or HTTPS API address without credentials, query, or fragment.",
    );
  }
  if (
    url.pathname !== "/" &&
    url.pathname !== "/api" &&
    url.pathname !== "/api/"
  ) {
    throw new Error(
      "Use the API server address, for example http://127.0.0.1:8000.",
    );
  }
  return url.origin;
}

export function readConnection(): Connection | null {
  try {
    const value = JSON.parse(sessionStorage.getItem(CONNECTION_KEY) || "null");
    return value && typeof value.token === "string" && value.token.trim()
      ? { url: normalizeApiUrl(value.url), token: value.token.trim() }
      : null;
  } catch {
    return null;
  }
}

export function storeConnection(value: Connection | null) {
  if (value) sessionStorage.setItem(CONNECTION_KEY, JSON.stringify(value));
  else sessionStorage.removeItem(CONNECTION_KEY);
}

export function normalizeOutputFolder(value: string): string {
  const text = value.trim();
  if (!text) return "";
  if (!OUTPUT_FOLDER.test(text) || text.endsWith(".") || text === "." || text === "..")
    throw new Error(
      "Output folder must be one name using letters, digits, dot, underscore or hyphen (maximum 64 characters).",
    );
  return text;
}

export function readOutputFolder(): string {
  try {
    return normalizeOutputFolder(sessionStorage.getItem(OUTPUT_KEY) || "");
  } catch {
    return "";
  }
}

export function storeOutputFolder(value: string) {
  const text = normalizeOutputFolder(value);
  if (text) sessionStorage.setItem(OUTPUT_KEY, text);
  else sessionStorage.removeItem(OUTPUT_KEY);
  return text;
}

export function withOutputFolder(path: string, output: string): string {
  if (!output) return path;
  return `${path}${path.includes("?") ? "&" : "?"}out=${encodeURIComponent(output)}`;
}

function errorMessage(data: unknown, fallback: string): string {
  if (data && typeof data === "object") {
    const body = data as Record<string, unknown>;
    for (const key of ["error", "message", "detail"]) {
      if (typeof body[key] === "string" && body[key])
        return body[key] as string;
    }
    if (Array.isArray(body.detail))
      return (
        body.detail
          .map((item: { msg?: string }) => item.msg)
          .filter(Boolean)
          .join("; ") || fallback
      );
  }
  return fallback;
}

let clientSequence = 0;
export class ApiClient {
  readonly key: string;
  constructor(readonly connection: Connection, private readonly onUnauthorized?: () => void) {
    this.key = connection.url + ":" + (++clientSequence);
  }

  private async fetch(
    path: string,
    init: RequestInit = {},
    timeoutMs = 20000,
  ): Promise<Response> {
    if (
      !path.startsWith("/api/") ||
      path.startsWith("//") ||
      path.includes("://")
    ) {
      throw new ApiError("The API returned an unsupported resource path.");
    }
    const controller = new AbortController();
    const abort = () => controller.abort();
    const timeout = setTimeout(abort, timeoutMs);
    if (init.signal?.aborted) controller.abort();
    init.signal?.addEventListener("abort", abort, { once: true });
    try {
      const response = await fetch(this.connection.url + path, {
        ...init,
        signal: controller.signal,
        credentials: "omit",
        headers: {
          ...(init.body ? { "Content-Type": "application/json" } : {}),
          ...init.headers,
          ...(this.connection.token ? { Authorization: `Bearer ${this.connection.token}` } : {}),
        },
      });
      if (!response.ok) {
        let body: unknown;
        try {
          body = await response.json();
        } catch {
          body = null;
        }
        if (response.status === 401 && this.connection.token) this.onUnauthorized?.();
        const fallback =
          response.status === 401
            ? "Your session has expired. Sign in again."
            : `Request failed (${response.status}).`;
        throw new ApiError(errorMessage(body, fallback), response.status);
      }
      return response;
    } catch (error) {
      if (init.signal?.aborted)
        throw new DOMException("Request cancelled", "AbortError");
      if (controller.signal.aborted)
        throw new ApiError(
          "The API request timed out. Check that the server is running.",
        );
      if (error instanceof ApiError) throw error;
      throw new ApiError(
        "Cannot reach the API. Check its address, allowed origins, and that the server is running.",
      );
    } finally {
      clearTimeout(timeout);
      init.signal?.removeEventListener("abort", abort);
    }
  }

  async get<T>(path: string, signal?: AbortSignal): Promise<T> {
    return this.json<T>(path, { signal });
  }
  async post<T>(path: string, data: unknown): Promise<T> {
    return this.json<T>(path, { method: "POST", body: JSON.stringify(data) });
  }
  private async json<T>(path: string, init: RequestInit): Promise<T> {
    const response = await this.fetch(path, init);
    let body: Envelope<T>;
    try {
      body = await response.json();
    } catch {
      throw new ApiError("The API returned an invalid JSON response.");
    }
    if (!body || body.success !== true)
      throw new ApiError(
        errorMessage(body, "The API could not complete this request."),
      );
    return body.data;
  }
  async blob(path: string, signal?: AbortSignal): Promise<Blob> {
    const response = await this.fetch(path, { signal });
    const blob = await response.blob();
    if (!blob.type.startsWith("image/"))
      throw new ApiError("This file is not an image.");
    return blob;
  }
  /** Generated images of the given products as one ZIP. Large sets take a while to pack. */
  async archive(data: {
    asins: string[];
    out?: string;
    slotIds?: string[];
    approvedOnly?: boolean;
    marketplace?: "amazon" | "myntra" | "flipkart" | "ajio";
    qualityTier?: "standard" | "highQuality" | "highRes";
    requireMain?: boolean; exportTargets?: {marketplace: "amazon" | "myntra" | "flipkart" | "ajio"; qualityTier?: "standard" | "highQuality" | "highRes"}[];
  }): Promise<Blob> {
    const response = await this.fetch(
      "/api/download",
      { method: "POST", body: JSON.stringify(data) },
      300000,
    );
    const blob = await response.blob();
    if (!blob.size) throw new ApiError("The download was empty.");
    return blob;
  }
}

/** Hand a file to the browser's download manager. */
export function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/**
 * ASINs found in an uploaded list or spreadsheet export. Unlike typed input,
 * a file usually carries headers, titles and prices, so anything that is not
 * an ASIN or an Amazon product link is counted and skipped, not rejected.
 */
export function extractAsins(text: string): {
  asins: string[];
  ignored: number;
} {
  const asins: string[] = [];
  let ignored = 0;
  for (const line of text.split(/\r?\n/)) {
    const content = line.split("#", 1)[0];
    for (const token of content.split(/[\s,;|"']+/).filter(Boolean)) {
      const fromUrl = token.match(
        /\/(?:dp|gp\/product)\/([a-z0-9]{10})(?:[/?#]|$)/i,
      )?.[1];
      // A bare ASIN always contains a digit; ten-letter words are column text.
      if (fromUrl) asins.push(fromUrl.toUpperCase());
      else if (/^[a-z0-9]{10}$/i.test(token) && /\d/.test(token))
        asins.push(token.toUpperCase());
      else ignored += 1;
    }
  }
  return { asins: [...new Set(asins)], ignored };
}

export function parseAsins(value: string): {
  asins: string[];
  invalid: string[];
} {
  const tokens = value
    .split(/[\s,;]+/)
    .map((v) => v.trim())
    .filter(Boolean);
  const asins: string[] = [],
    invalid: string[] = [];
  for (const token of tokens) {
    const candidate =
      token.match(/\/(?:dp|gp\/product)\/([a-z0-9]{10})(?:[/?#]|$)/i)?.[1] ||
      token;
    if (/^[a-z0-9]{10}$/i.test(candidate)) asins.push(candidate.toUpperCase());
    else invalid.push(token);
  }
  return { asins: [...new Set(asins)], invalid };
}

export function formatDate(value?: string): string {
  if (!value) return "Not recorded";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Not recorded" : date.toLocaleString();
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "Unavailable";
  if (bytes < 1024) return `${bytes} B`;
  const power = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), 4);
  return `${(bytes / 1024 ** power).toFixed(1)} ${["B", "KB", "MB", "GB", "TB"][power]}`;
}

export const ACTIVE_JOB_STATES = new Set([
  "queued",
  "running",
  "pausing",
  "cancelling",
]);
export const SLOT_LABELS = [
  ["01_hero_white", "White background hero"],
  ["02_back_view", "Back view"],
  ["03_side_view", "Side view"],
  ["04_craft_story", "Craft story"],
  ["05_lifestyle", "Lifestyle"],
  ["06_styling_lookbook", "Styling lookbook"],
  ["07_feature_highlight", "Feature highlight"],
  ["08_detail_closeup", "Detail close-up"],
] as const;
