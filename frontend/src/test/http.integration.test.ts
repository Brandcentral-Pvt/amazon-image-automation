import { ApiClient } from "../lib/api";
import type {
  Asin,
  Health,
  LoginResult,
  User,
  Job,
  Settings,
  Slot,
  Stats,
  WatermarkRow,
} from "../types";

const url = process.env.FRONTEND_HTTP_URL;
const token = process.env.FRONTEND_HTTP_TOKEN;
if (!url || !token)
  throw new Error("Run this contract suite with npm run test:api.");
const api = new ApiClient({ url, token });

it("requires bearer authentication for actual JSON and binary HTTP routes", async () => {
  for (const route of [
    "/api/asins",
    "/api/settings",
    "/api/asins/B012345678/slots/01_hero_white/image",
  ]) {
    const response = await fetch(url + route);
    expect(response.status).toBe(401);
    expect((await response.json()).success).toBe(false);
  }
});

it("reads actual products, image metadata, output counts, and honest health", async () => {
  const products = await api.get<Asin[]>("/api/asins");
  expect(products[0].asin).toBe("B012345678");
  expect(products[0].imageCount).toBe(2);
  expect(products[0].slotsCompleted).toBe(1);
  const slots = await api.get<Slot[]>("/api/asins/B012345678/slots");
  expect(slots).toHaveLength(8);
  expect(slots[0].status).toBe("completed");
  expect(slots[0].reviewStatus).toBe("pending");
  expect(slots[0].imageVersion).toMatch(/^[a-f0-9]{64}$/);
  const bytes = new Uint8Array(
    await (await api.blob(slots[0].imageUrl!)).arrayBuffer(),
  );
  expect([...bytes.slice(0, 4)]).toEqual([137, 80, 78, 71]);
  const stats = await api.get<Stats>("/api/stats");
  expect(stats.totalImagesGenerated).toBe(1);
  expect(stats.reviewPending).toBe(1);
  const health = await api.get<Health>("/api/health");
  expect(health.provider.authentication).toBe("unverified");
  expect(health.provider.status).toBe("unverified");
  expect(health.watermark.status).toBe("disabled");
});

it("round-trips the frontend's full settings payload and rejects invalid geometry", async () => {
  const settings = await api.get<Settings>("/api/settings");
  settings.gemini.generationTimeoutSec = 240;
  settings.chatgpt.parallelTabs = 2;
  settings.studio.autoGenerateAfterScrape = false;
  const saved = await api.post<Settings>("/api/settings", { settings });
  expect(saved.gemini.generationTimeoutSec).toBe(240);
  expect(
    (await api.get<Settings>("/api/settings")).gemini.generationTimeoutSec,
  ).toBe(240);
  expect(saved.studio).toEqual({
    panelWidth: 1536,
    panelHeight: 2048,
    panelCount: 8,
    aiPlanning: true,
    autoGenerateAfterScrape: false,
  });
  expect(saved.chatgpt.parallelTabs).toBe(2);
  expect((await api.get<Settings>("/api/settings")).studio.autoGenerateAfterScrape).toBe(false);
  await expect(
    api.post("/api/settings", {
      settings: { studio: { panelWidth: 1600, panelHeight: 1920 } },
    }),
  ).rejects.toMatchObject({ status: 422 });
  await expect(
    api.post("/api/settings", {
      settings: { output: { keepBaseImages: false } },
    }),
  ).rejects.toMatchObject({ status: 422 });
});

it("records image approval and rejection through the same payload used by the UI", async () => {
  const route = "/api/asins/B012345678/review";
  const approved = await api.post<Slot[]>(route, {
    approved: true,
    notes: "Fixture reviewed",
    slot_ids: ["01_hero_white"],
  });
  expect(approved[0].reviewStatus).toBe("approved");
  expect((await api.get<Stats>("/api/stats")).reviewApproved).toBe(1);
  const rejected = await api.post<Slot[]>(route, {
    approved: false,
    notes: "Correction needed",
    slot_ids: ["01_hero_white"],
  });
  expect(rejected[0].reviewStatus).toBe("rejected");
  expect(rejected[0].reviewNotes).toBe("Correction needed");
  await expect(
    api.post(route, { approved: true, slot_ids: ["02_back_view"] }),
  ).rejects.toMatchObject({ status: 409 });
});

it("queues selected slots, returns real job history, and applies pause, resume, cancel, retry", async () => {
  const result = await api.post<{ jobId: string }>("/api/generate", {
    asins: ["B012345678"],
    notes: "Three-quarter angle",
    onlySlots: ["03_side_view"],
    force: false,
  });
  expect(result.jobId).toMatch(/^job-[a-f0-9]+$/);
  const job = await api.get<Job>(`/api/jobs/${result.jobId}`);
  expect(job.status).toBe("queued");
  expect(job.kind).toBe("generate");
  expect(job.asins).toEqual(["B012345678"]);
  await expect(
    api.post("/api/settings", { settings: { gemini: { slotRetries: 3 } } }),
  ).rejects.toMatchObject({ status: 409 });
  for (const [action, status] of [
    ["pause", "paused"],
    ["resume", "queued"],
    ["cancel", "cancelled"],
  ]) {
    expect(
      (
        await api.post<Job>("/api/jobs/control", {
          jobId: result.jobId,
          action,
        })
      ).status,
    ).toBe(status);
  }
  const retry = await api.post<Job>("/api/jobs/control", {
    jobId: result.jobId,
    action: "retry",
  });
  expect(retry.id).not.toBe(job.id);
  expect(retry.retryOf).toBe(job.id);
  await api.post("/api/jobs/control", { jobId: retry.id, action: "cancel" });
  expect(await api.get<Job[]>("/api/jobs")).toHaveLength(2);
});

it("queues ASIN collection and reports disabled cleanup without pretending it ran", async () => {
  const added = await api.post<{ jobId: string }>("/api/asins", {
    asins: ["B087654321"],
  });
  expect((await api.get<Job>(`/api/jobs/${added.jobId}`)).kind).toBe("scrape");
  await api.post("/api/jobs/control", { jobId: added.jobId, action: "cancel" });
  const rows = await api.get<WatermarkRow[]>("/api/watermark/jobs");
  expect(rows[0].status).toBe("disabled");
  await expect(
    api.post("/api/watermark/clean", { asins: ["B012345678"] }),
  ).rejects.toMatchObject({ status: 409 });
});

it("reports Gemini connection truthfully over real HTTP and rejects browser launch in isolated mode", async () => {
  const connection = await api.get<import("../types").GeminiConnection>("/api/gemini/connection");
  expect(connection.browserMode).toBe("isolated");
  expect(connection.state).toBe("unsupported");
  expect(connection.editorReady).toBe(false);
  expect(connection.checkedAt).toBeNull();
  const unauthenticated = await fetch(url + "/api/gemini/connection");
  expect(unauthenticated.status).toBe(401);
  for (const action of ["connect", "start", "verify"]) {
    await expect(api.post("/api/gemini/" + action, {})).rejects.toMatchObject({ status: 409 });
  }
});

it("authenticates an individual user and revokes the HTTP session on logout", async () => {
  const password = process.env.FRONTEND_HTTP_PASSWORD;
  if (!password) throw new Error("Missing integration fixture password");
  const anonymous = new ApiClient({url, token:""});
  const result = await anonymous.post<LoginResult>("/api/auth/login", {username:"admin",password});
  expect(result.user.role).toBe("admin");
  const authenticated = new ApiClient({url,token:result.token});
  expect((await authenticated.get<User>("/api/auth/me")).username).toBe("admin");
  await authenticated.post("/api/auth/logout",{});
  await expect(authenticated.get("/api/jobs")).rejects.toMatchObject({status:401});
});
