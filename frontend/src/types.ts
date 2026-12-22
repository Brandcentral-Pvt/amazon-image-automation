export interface Envelope<T> {
  success: boolean;
  data: T;
  error?: string | null;
  message?: string;
}
export interface Connection {
  url: string;
  token: string;
}
export type UserRole = "admin" | "employee";
export interface User {
  id: string;
  username: string;
  name: string;
  role: UserRole;
  active: boolean;
  mustChangePassword: boolean;
  createdAt: number;
}
export interface LoginResult {
  token: string;
  user: User;
  expiresAt: number;
}
export interface AuthAudit {
  id: number;
  at: number;
  actor_id: string | null;
  target_id: string | null;
  action: string;
}
export interface Asin {
  asin: string;
  title: string;
  brand: string;
  category: string;
  marketplace?: Marketplace | null;
  price?: string | null;
  status: string;
  createdAt: string;
  updatedAt: string;
  lastError?: string | null;
  imageCount: number;
  slotsCompleted: number;
  slotsTotal: number;
  reviewStatus?: string;
  approvedSlots?: number;
  rejectedSlots?: number;
}
export interface Slot {
  id: string;
  order: number;
  title: string;
  intent: string;
  targetFile: string;
  source: string;
  status: string;
  file?: string | null;
  imageUrl?: string | null;
  imageVersion?: string | null;
  validationDetail?: string;
  visualQa?: {status: string; reason: string};
  watermarkStatus: string;
  watermarkDetail?: string;
  attempts?: number;
  error?: string | null;
  generatedAt?: string;
  reviewStatus?: string;
  reviewNotes?: string;
  reviewedAt?: string;
  review?: { status?: string; notes?: string; at?: string };
}
export type JobAction = "pause" | "resume" | "cancel" | "retry";
export interface Job {
  marketplace?: Marketplace | null;
  ownerId?: string | null;
  sellerId?: string | null;
  outputFolder?: string;
  canControl?: boolean;
  id: string;
  kind: "scrape" | "generate" | "watermark";
  asins: string[];
  asin: string;
  status: string;
  progress: number;
  slotsCompleted: number;
  slotsFailed: number;
  slotsTotal: number;
  currentAsin?: string;
  currentSlot?: string;
  createdAt: string;
  startedAt?: string;
  completedAt?: string;
  error?: string | null;
  retryOf?: string;
  parentJobId?: string | null;
  childJobId?: string | null;
  progressUnit?: "asins" | "slots" | "images";
  unitsCompleted?: number;
  unitsTotal?: number;
}
export interface Stats {
  totalASINs: number;
  completedToday: number;
  inProgress: number;
  failed: number;
  totalImagesGenerated: number;
  successRate: number;
  watermarkRemoved: number;
  watermarkIssues: number;
  ok: number;
  slotsOk: number;
  slotsFailed: number;
  totalTime: number;
  avgGenerationTime: number;
  reviewPending?: number;
  reviewApproved?: number;
  reviewRejected?: number;
}
export interface Health {
  scraper: { status: string; detail: string };
  provider: {
    name: string;
    status: string;
    browserMode: string;
    cdpReachable: boolean | null;
    authentication: string;
    detail: string;
  };
  gemini: {
    status: string;
    browserMode: string;
    cdpReachable: boolean | null;
    authentication: string;
    detail: string;
  };
  watermark: { status: string; detail: string };
  storage: { status: string; freeBytes: number; totalBytes: number };
  jobs: { active: number; queued: number; workerRunning: boolean };
}
export interface WatermarkRow {
  id: string;
  asin: string;
  slotId: string;
  status: string;
  method?: string;
  probeBefore?: number;
  probeAfter?: number;
  seconds?: number;
  detail?: string;
  generatedAt?: string;
}
export type QualityTier = "standard" | "highQuality" | "highRes";
export interface MarketplaceSizeRule {
  standard: [number, number]; highQuality: [number, number]; highRes: [number, number];
  defaultTier: QualityTier; whiteMain: boolean; maxImages: number | null; minBytes?: number | null; maxBytes?: number | null;
}
export interface CatalogShotRule {
  id: string; title: string; instruction: string; model: boolean; categories: string[];
}
export interface CatalogRules {
  masterSize?: [number, number];
  sizes: Record<string, MarketplaceSizeRule>;
  categorySizes: Record<string, Record<string, MarketplaceSizeRule>>;
  shots: CatalogShotRule[];
}
export interface Settings {
  catalog?: CatalogRules;
  generation: { provider: "gemini" | "chatgpt" };
  gemini: {
    browserMode: "existing" | "isolated";
    cdpUrl: string;
    maxReferenceImages: number;
    attachReferencesEverySlot: boolean;
    slotRetries: number;
    parallelTabs: number;
    parallelAnchorFirst: boolean;
    generationTimeoutSec: number;
    uploadWaitSec: number;
    betweenSlotsSec: [number, number];
    newChatPerSlot: boolean;
    aspectRatio: string;
  };
  chatgpt: {
    parallelTabs: number;
    maxReferenceImages: number;
    generationTimeoutSec: number;
    planningTimeoutSec: number;
    uploadTimeoutSec: number;
  };
  studio: { panelWidth: number; panelHeight: number; panelCount: number; aiPlanning: boolean; aiShotValidation?: boolean; autoGenerateAfterScrape: boolean };
  paapi: { accessKey: string; secretKey: string; associateTag: string; marketplace: string };
  spapi: { clientId: string; clientSecret: string; refreshToken: string; marketplaceId: string; region: string };
  scraper: {
    domain: string;
    locale: string;
    maxGalleryImages: number;
    minImagePx: number;
    scrollPasses: number;
    pageTimeoutMs: number;
    delayBetweenAsins: [number, number];
  };
  watermark: {
    enabled: boolean;
    engineDir: string;
    python: string;
    model: string;
    device: "auto" | "cpu" | "cuda";
    threads: number;
    timeoutSec: number;
  };
  output: { root: string; keepBaseImages: true };
}

export interface OutputFolders {
  default: string;
  defaultProducts: number;
  folders: string[];
  details: { name: string; products: number; label?: string; sellerId?: string; active?: boolean; available?: boolean }[];
  created?: string;
}

export interface Seller {
  id: string;
  name: string;
  folder: string;
  active: boolean;
  createdAt: number;
  employeeIds?: string[];
}
export interface WorkspaceOptions {
  provider: "gemini" | "chatgpt";
  watermarkEnabled: boolean;
  workerMode?: "shared" | "dedicated";
  workerAssigned?: boolean;
  maxWorkers?: number;
}
export interface SellerAudit {
  id: number;
  at: number;
  actor_id: string;
  seller_id: string;
  action: string;
}

export interface CreativePlan {
  plannedBy: string;
  provider: string;
  modelRequired: boolean;
  modelCard: string;
  backgroundFamily: string;
  audience: string;
  panels: {
    id: string;
    order: number;
    title: string;
    promptSource: string;
    prompt: string;
    direction?: Record<string, string>;
    unsupported?: string | null;
  }[];
}

export interface GeminiConnection {
  provider?: "gemini" | "chatgpt";
  providerLabel?: string;
  state: "disconnected" | "sign_in_open" | "browser_ready" | "ready" | "needs_login" | "unsupported";
  detail: string;
  browserMode: "existing" | "isolated" | "dedicated";
  browserConnected: boolean;
  profileSaved: boolean;
  profilePath: string;
  checkedAt: string | null;
  editorReady: boolean;
}

export type Marketplace = "amazon" | "myntra" | "flipkart" | "ajio";
export interface MarketplaceProduct {
  asin: string;
  title: string;
  scrapedCategory: string;
  marketplace: Marketplace;
  categoryLabel: string;
  width: number;
  height: number;
  ratio: string;
  format: string;
  background: string;
  source: string;
  warning: string;
  profileDigest: string;
  minBytes: number;
  maxBytes: number | null;
  masterWidth?: number;
  masterHeight?: number;
  qualityTier?: QualityTier;
  sizes?: Record<QualityTier, [number, number]>;
  sizeSource?: string;
  maxImages?: number | null;
  mainSlot?: string;
  whiteMain?: boolean;
  slots: { id: string; title: string; instruction: string; exportFile: string; status: string; reviewStatus: string; recommended?: boolean; model?: boolean; examples?: {id: string; bytes: number}[] }[];
}
