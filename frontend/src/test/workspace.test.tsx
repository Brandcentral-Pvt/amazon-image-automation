import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactElement } from "react";
import { SessionProvider } from "../context";
import { CONNECTION_KEY, storeConnection } from "../lib/api";
import { ConnectionScreen } from "../components/Connection";
import { GenerationPage } from "../pages/Generation";
import { SettingsPage } from "../pages/Settings";
import { SlotWorkspace } from "../pages/Asins";
import { ImageCard } from "../components/Images";
import { JobsPanel, jobActions } from "../components/Jobs";
import { Tabs } from "../components/Tabs";
import type { Settings, Slot } from "../types";
import { useState } from "react";
import App from "../App";
import { UsersPage } from "../pages/Users";
import { SellersPage } from "../pages/Sellers";
import type { User } from "../types";

const admin = { id: "abc123", username: "admin", name: "Test Admin", role: "admin", active: true, mustChangePassword: false, createdAt: 1 };
const reply = (data: unknown, status = 200) =>
  new Response(
    JSON.stringify({
      success: status < 400,
      data: status < 400 ? data : null,
      error: status >= 400 ? data : null,
    }),
    { status, headers: { "Content-Type": "application/json" } },
  );
function mount(element: ReactElement, path = "/", connected = true) {
  if (connected)
    storeConnection({
      url: "http://127.0.0.1:8000",
      token: "local-test-token",
    });
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}>{element}</MemoryRouter>
      </SessionProvider>
    </QueryClientProvider>,
  );
}

const settings: Settings = {
  generation: { provider: "gemini" },
  chatgpt: {
    parallelTabs: 7,
    maxReferenceImages: 6,
    generationTimeoutSec: 300,
    planningTimeoutSec: 240,
    uploadTimeoutSec: 45,
  },
  gemini: {
    browserMode: "existing",
    cdpUrl: "http://127.0.0.1:9222",
    maxReferenceImages: 6,
    attachReferencesEverySlot: false,
    slotRetries: 1,
    parallelTabs: 8,
    parallelAnchorFirst: false,
    generationTimeoutSec: 180,
    uploadWaitSec: 20,
    betweenSlotsSec: [15, 30],
    newChatPerSlot: false,
    aspectRatio: "3:4",
  },
  studio: { panelWidth: 1536, panelHeight: 2048, panelCount: 8, aiPlanning: true, autoGenerateAfterScrape: true },
  paapi: { accessKey: "", secretKey: "", associateTag: "", marketplace: "IN" },
  spapi: { clientId: "", clientSecret: "", refreshToken: "", marketplaceId: "A21TJRUUN4KGV", region: "eu" },
  scraper: {
    domain: "amazon.in",
    locale: "en-IN",
    maxGalleryImages: 12,
    minImagePx: 500,
    scrollPasses: 4,
    pageTimeoutMs: 45000,
    delayBetweenAsins: [4, 9],
  },
  watermark: {
    enabled: false,
    engineDir: "",
    python: "",
    model: "",
    device: "cpu",
    threads: 0,
    timeoutSec: 180,
  },
  output: { root: "output", keepBaseImages: true },
};
const slot: Slot = {
  id: "01_hero_white",
  order: 1,
  title: "Hero image",
  intent: "",
  targetFile: "01_hero_white.png",
  source: "aiie",
  status: "completed",
  imageUrl: "/api/asins/B012345678/slots/01_hero_white/image",
  watermarkStatus: "disabled",
  reviewStatus: "pending",
};

it("requires a successful authenticated connection before saving credentials", async () => {
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(reply("Invalid username or password", 401))
    .mockResolvedValueOnce(reply({ token:"local-test-token", user:admin, expiresAt:123 }));
  vi.stubGlobal("fetch", fetcher);
  const user = userEvent.setup();
  mount(<ConnectionScreen />, "/", false);
  await user.type(screen.getByLabelText("Username"), "admin");
  await user.type(screen.getByLabelText("Password", {exact:true}), "test password for admin");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Invalid username or password");
  expect(sessionStorage.getItem(CONNECTION_KEY)).toBeNull();
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  await waitFor(() =>
    expect(sessionStorage.getItem(CONNECTION_KEY)).toContain(
      "local-test-token",
    ),
  );
});

it("queues server-derived marketplace slots without creative notes", async () => {
  const requests: { path: string; body: unknown }[] = [];
  const product = {
    asin: "B012345678", title: "Women's kurta", scrapedCategory: "Kurtas",
    categoryLabel: "Apparel / topwear", width: 1200, height: 1600, ratio: "3:4",
    format: "JPEG", background: "light grey", source: "https://example.com/guidelines",
    warning: "Recommended preset", profileDigest: "server-profile",
    slots: [
      { id: "01_hero_white", title: "Main / front", status: "completed", reviewStatus: "approved" },
      { id: "02_back_view", title: "Back view", status: "pending", reviewStatus: "pending" },
    ],
  };
  vi.stubGlobal("fetch", vi.fn((path: string, init: RequestInit) => {
    if (init.method === "POST") {
      requests.push({ path, body: JSON.parse(init.body as string) });
      return Promise.resolve(reply(path.endsWith("/api/generation/preview") ? [product] : { jobId: "job-real" }));
    }
    return Promise.resolve(reply([]));
  }));
  const user = userEvent.setup();
  mount(<GenerationPage />, "/generation?asins=B012345678");
  await user.selectOptions(screen.getByLabelText("Marketplace"), "myntra");
  await user.click(screen.getByRole("button", { name: "Load image requirements" }));
  expect(await screen.findByText("1200 × 1600 px")).toBeInTheDocument();
  expect(screen.queryByLabelText("Creative notes")).not.toBeInTheDocument();
  await user.click(screen.getByRole("checkbox", { name: /Back view/ }));
  await user.click(screen.getByRole("button", { name: "Queue image generation" }));
  expect(await screen.findByText(/Generation queued as job-real/)).toBeInTheDocument();
  const generation = requests.find(request => request.path.endsWith("/api/generate"));
  expect(generation).toBeDefined();
  expect(generation?.body).toEqual({
    asins: ["B012345678"], marketplace: "myntra",
    slotSelections: { B012345678: ["01_hero_white"] },
    profileDigests: { B012345678: "server-profile" },
    force: false, out: "",
  });
});

it("selects optional shots and queues chosen quality tier", async () => {
  const requests: { path: string; body: unknown }[] = [];
  const product = {
    asin: "B012345678", title: "Women's kurta", scrapedCategory: "Kurtas",
    categoryLabel: "Apparel / topwear", width: 1200, height: 1600, ratio: "3:4",
    format: "JPEG", background: "light grey", source: "https://example.com/guidelines",
    warning: "Recommended preset", profileDigest: "server-profile", maxImages: 2,
    slots: [
      { id: "01_hero_white", title: "Main / front", status: "completed", reviewStatus: "approved", recommended: true },
      { id: "02_back_view", title: "Back view", status: "pending", reviewStatus: "pending", recommended: false },
    ],
  };
  vi.stubGlobal("fetch", vi.fn((path: string, init: RequestInit) => {
    if (init.method === "POST") {
      requests.push({ path, body: JSON.parse(init.body as string) });
      return Promise.resolve(reply(path.endsWith("/api/generation/preview") ? [product] : { jobId: "job-real" }));
    }
    return Promise.resolve(reply([]));
  }));
  const user = userEvent.setup();
  mount(<GenerationPage />, "/generation?asins=B012345678");
  await user.selectOptions(screen.getByLabelText("Marketplace"), "myntra");
  await user.selectOptions(screen.getByLabelText("Image quality"), "standard");
  await user.click(screen.getByRole("button", { name: "Load image requirements" }));
  expect(await screen.findByText("1200 × 1600 px")).toBeInTheDocument();
  expect(screen.queryByLabelText("Creative notes")).not.toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: /Back view/ })).not.toBeChecked();
  await user.click(screen.getByRole("checkbox", { name: /Back view/ }));
  await user.click(screen.getByRole("button", { name: "Queue image generation" }));
  expect(await screen.findByText(/Generation queued as job-real/)).toBeInTheDocument();
  const generation = requests.find(request => request.path.endsWith("/api/generate"));
  expect(generation).toBeDefined();
  expect(generation?.body).toEqual({
    asins: ["B012345678"], marketplace: "myntra",
    qualityTier: "standard",
    slotSelections: { B012345678: ["01_hero_white", "02_back_view"] },
    profileDigests: { B012345678: "server-profile" },
    force: false, out: "",
  });
});

it("uses ChatGPT mode without blocking on Gemini connection state", async () => {
  const chatgptSettings = structuredClone(settings);
  chatgptSettings.generation.provider = "chatgpt";
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) => Promise.resolve(
      url.endsWith("/api/settings") ? reply(chatgptSettings) : emptyApi(url),
    )),
  );
  mount(<GenerationPage />, "/generation");
  expect(await screen.findByText("CHATGPT GENERATION")).toBeInTheDocument();
  expect(await screen.findByText(/ChatGPT website mode requires chatgpt.com/)).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Gemini connection" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Load image requirements" })).toBeEnabled();
});

it("shows generation rejection instead of reporting a successful job", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn((_path: string, init: RequestInit) =>
      Promise.resolve(
        init.method === "POST"
          ? reply("Product reference images are required", 422)
          : reply([]),
      ),
    ),
  );
  const user = userEvent.setup();
  mount(<GenerationPage />, "/generation?asins=B012345678");
  await user.click(
    screen.getByRole("button", { name: "Load image requirements" }),
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Product reference images are required",
  );
  expect(screen.queryByText(/Generation queued/)).not.toBeInTheDocument();
});

it("sends jobId and waits for server state when pausing a real job", async () => {
  let status = "running";
  let control: unknown;
  vi.stubGlobal(
    "fetch",
    vi.fn((_path: string, init: RequestInit) => {
      if (init.method === "POST") {
        control = JSON.parse(init.body as string);
        status = "pausing";
        return Promise.resolve(reply({}));
      }
      return Promise.resolve(
        reply([
          {
            id: "job-a",
            kind: "generate",
            asin: "B012345678",
            asins: ["B012345678"],
            status,
            progress: 25,
            slotsCompleted: 2,
            slotsFailed: 0,
            slotsTotal: 8,
            createdAt: "2026-12-01T09:00:00Z",
          },
        ]),
      );
    }),
  );
  const user = userEvent.setup();
  mount(<JobsPanel />);
  await user.click(await screen.findByRole("button", { name: "pause job-a" }));
  await waitFor(() =>
    expect(control).toEqual({ jobId: "job-a", action: "pause" }),
  );
  expect(
    await screen.findByText("Pauses after the current image finishes."),
  ).toBeInTheDocument();
  expect(jobActions("pausing")).toEqual([]);
  expect(jobActions("paused")).toEqual(["resume", "cancel"]);
  expect(jobActions("interrupted")).toEqual(["retry"]);
});

it("loads current settings and persists changed values rather than acknowledging locally", async () => {
  let stored = structuredClone(settings);
  let posted: unknown;
  vi.stubGlobal(
    "fetch",
    vi.fn((_path: string, init: RequestInit) => {
      if (init.method === "POST") {
        posted = JSON.parse(init.body as string);
        stored = (posted as { settings: Settings }).settings;
      }
      return Promise.resolve(reply(stored));
    }),
  );
  const user = userEvent.setup();
  mount(<SettingsPage />);
  const provider = await screen.findByRole("combobox", { name: /Image generation provider/ });
  await user.selectOptions(provider, "chatgpt");
  await user.click(await screen.findByRole("tab", { name: "Gemini" }));
  const timeout = await screen.findByLabelText("Generation timeout (seconds)");
  expect(timeout).toHaveValue(180);
  await user.clear(timeout);
  await user.type(timeout, "240");
  await user.click(screen.getByRole("tab", { name: "Image output" }));
  expect(screen.getByLabelText("Output width (pixels)")).toHaveValue(1536);
  await user.click(screen.getByRole("tab", { name: "Storage" }));
  const retainedReferences = screen.getByRole("checkbox", {
    name: /Keep original reference images/,
  });
  expect(retainedReferences).toBeChecked();
  expect(retainedReferences).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Save settings" }));
  expect(
    await screen.findByText("Settings saved to the server configuration."),
  ).toBeInTheDocument();
  expect(
    (posted as { settings: Settings }).settings.gemini.generationTimeoutSec,
  ).toBe(240);
  expect((posted as { settings: Settings }).settings.generation.provider).toBe("chatgpt");
  expect((posted as { settings: Settings }).settings.studio.aiPlanning).toBe(true);
  expect(screen.getByRole("button", { name: "Save settings" })).toBeDisabled();
});

it("blocks enabling watermark cleanup without an engine path before calling the API", async () => {
  const requests: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((path: string, init: RequestInit) => {
      if (init.method === "POST") requests.push(path);
      return Promise.resolve(reply(settings));
    }),
  );
  const user = userEvent.setup();
  mount(<SettingsPage />);
  await user.click(await screen.findByRole("tab", { name: "Gemini" }));
  await screen.findByLabelText("Generation timeout (seconds)");
  await user.click(screen.getByRole("tab", { name: "Watermark engine" }));
  await user.click(screen.getByRole("checkbox", { name: "Run the local watermark engine" }));
  await user.click(screen.getByRole("button", { name: "Save settings" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "enter the engine directory first",
  );
  expect(requests).toHaveLength(0);
});

it("records a selected image review separately from technical completion", async () => {
  let mutation: { url: string; body: unknown } | undefined;
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, init: RequestInit) => {
      if (init.method === "POST") {
        mutation = { url, body: JSON.parse(init.body as string) };
        return Promise.resolve(reply({}));
      }
      return Promise.resolve(
        new Response(new Blob(["pixels"], { type: "image/png" }), {
          headers: { "Content-Type": "image/png" },
        }),
      );
    }),
  );
  const user = userEvent.setup();
  mount(
    <SlotWorkspace
      asin="B012345678"
      slots={[slot]}
      pending={false}
      onRefresh={() => {}}
    />,
  );
  await user.click(
    screen.getByRole("checkbox", { name: "Select Hero image for review" }),
  );
  await user.type(
    screen.getByLabelText("Review notes"),
    "Product matches the reference.",
  );
  await user.click(screen.getByRole("button", { name: "Approve" }));
  expect(await screen.findByText("1 image(s) approved.")).toBeInTheDocument();
  expect(mutation?.url.endsWith("/api/asins/B012345678/review")).toBe(true);
  expect(mutation?.body).toEqual({
    approved: true,
    notes: "Product matches the reference.",
    slot_ids: ["01_hero_white"],
  });
});

it("revokes authenticated image object URLs when a preview unmounts", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      new Response(new Blob(["pixels"], { type: "image/png" }), {
        headers: { "Content-Type": "image/png" },
      }),
    ),
  );
  const view = mount(<ImageCard asin="B012345678" slot={slot} />);
  expect(await screen.findByRole("link", { name: "Download" })).toHaveAttribute(
    "href",
    "blob:test-image",
  );
  view.unmount();
  expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:test-image");
});

it("moves keyboard focus and selected tab with arrow keys", async () => {
  function TestTabs() {
    const [value, setValue] = useState("a");
    return (
      <Tabs
        label="Settings"
        tabs={[
          { id: "a", label: "Gemini" },
          { id: "b", label: "Storage" },
        ]}
        value={value}
        onChange={setValue}
      />
    );
  }
  const user = userEvent.setup();
  render(<TestTabs />);
  screen.getByRole("tab", { name: "Gemini" }).focus();
  await user.keyboard("{ArrowRight}");
  expect(screen.getByRole("tab", { name: "Storage" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  expect(screen.getByRole("tab", { name: "Storage" })).toHaveFocus();
});

function emptyApi(url: string) {
  if (url.endsWith("/api/auth/me")) return reply(admin);
  if (url.endsWith("/api/settings")) return reply(settings);
  if (url.endsWith("/api/health"))
    return reply({
      scraper: { status: "unverified", detail: "No live scrape performed." },
      provider: {
        name: "Gemini",
        status: "unreachable",
        detail: "Local debugging endpoint unavailable.",
        authentication: "unverified",
        browserMode: "existing",
        cdpReachable: false,
      },
      gemini: {
        status: "unreachable",
        detail: "Local debugging endpoint unavailable.",
        authentication: "unverified",
        browserMode: "existing",
        cdpReachable: false,
      },
      watermark: { status: "disabled", detail: "Disabled in configuration." },
      storage: { status: "healthy", freeBytes: 10000, totalBytes: 20000 },
      jobs: { active: 0, queued: 0, workerRunning: true },
    });
  if (url.endsWith("/api/stats"))
    return reply({
      totalASINs: 0,
      totalImagesGenerated: 0,
      reviewPending: 0,
      reviewApproved: 0,
    });
  return reply([]);
}

it("renders and navigates every operational route without placeholder data", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) => Promise.resolve(emptyApi(url))),
  );
  const user = userEvent.setup();
  mount(<App />, "/dashboard");
  expect(
    await screen.findByRole("heading", {
      name: "Product imagery, under control.",
    }),
  ).toBeInTheDocument();
  for (const [link, heading] of [
    ["ASIN workspace", "ASIN workspace"],
    ["Generation", "Build the product image set"],
    ["Image library", "Inspect every detail"],
    ["Watermark checks", "Watermark checks"],
    ["Settings", "Configure your workflow"],
    ["Operator guide", "Run, inspect, improve"],
  ]) {
    await user.click(screen.getByRole("link", { name: link }));
    expect(
      await screen.findByRole("heading", { level: 1, name: heading }),
    ).toBeInTheDocument();
  }
  expect(screen.queryByText("Demo product")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Sign out" }));
  expect(
    await screen.findByRole("heading", { name: "Sign in to your workspace" }),
  ).toBeInTheDocument();
  expect(sessionStorage.getItem(CONNECTION_KEY)).toBeNull();
});

it("opens mobile navigation, closes on route change, and restores focus on Escape", async () => {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((query: string) => ({
      matches: true,
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  );
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) => Promise.resolve(emptyApi(url))),
  );
  const user = userEvent.setup();
  mount(<App />, "/dashboard");
  expect(
    screen.queryByRole("navigation", { name: "Main navigation" }),
  ).not.toBeInTheDocument();
  const trigger = await screen.findByRole("button", { name: "Open navigation" });
  await user.click(trigger);
  expect(
    screen.getByRole("dialog", { name: "Workspace navigation" }),
  ).toHaveAttribute("aria-modal", "true");
  await user.click(screen.getByRole("link", { name: "Operator guide" }));
  expect(
    await screen.findByRole("heading", { name: "Run, inspect, improve" }),
  ).toBeInTheDocument();
  expect(trigger).toHaveAttribute("aria-expanded", "false");
  await user.click(trigger);
  await user.keyboard("{Escape}");
  expect(trigger).toHaveAttribute("aria-expanded", "false");
  expect(trigger).toHaveFocus();
  expect(document.body.style.overflow).toBe("");
});


it("keeps unassigned employees out of operational pages", async () => {
  const calls: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    calls.push(url);
    return url.endsWith("/api/auth/me") ? reply({...admin, role:"employee"}) : reply({default:"", defaultProducts:0, folders:[], details:[]});
  }));
  mount(<App />, "/settings");
  expect(await screen.findByRole("heading", {name:"No sellers assigned"})).toBeInTheDocument();
  expect(screen.queryByRole("link", {name:"Settings"})).not.toBeInTheDocument();
  expect(screen.queryByRole("link", {name:"User management"})).not.toBeInTheDocument();
  expect(calls.every(url=>url.endsWith("/api/auth/me") || url.endsWith("/api/outputs"))).toBe(true);
});

it("requires a temporary password change even for an administrator", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => reply({...admin, mustChangePassword:true})));
  mount(<App />, "/users");
  expect(await screen.findByRole("heading", {name:"Change your temporary password"})).toBeInTheDocument();
  expect(screen.queryByRole("link", {name:"User management"})).not.toBeInTheDocument();
});

it("clears an expired session before displaying the workspace", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => reply("Session expired.",401)));
  mount(<App />, "/dashboard");
  expect(await screen.findByRole("heading", {name:"Sign in to your workspace"})).toBeInTheDocument();
  expect(sessionStorage.getItem(CONNECTION_KEY)).toBeNull();
});


it("creates a named employee using the admin users API and refreshes the list", async () => {
  const people: User[] = [admin as User];
  const sent: unknown[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith("/api/users/audit")) return reply([]);
    if (url.endsWith("/api/workers")) return reply({mode:"shared",maxWorkers:1,tabBudget:8,profiles:[]});
    if (url.endsWith("/api/users") && init.method === "POST") {
      const payload = JSON.parse(String(init.body));
      sent.push(payload);
      const employee: User = { id:"employee1", name:payload.name, username:payload.username, role:"employee", active:true, mustChangePassword:true, createdAt:2 };
      people.push(employee);
      return reply(employee,201);
    }
    return reply([...people]);
  }));
  const user = userEvent.setup();
  mount(<UsersPage current={admin as User} />);
  await screen.findByText("Test Admin (you)");
  await user.type(screen.getByLabelText("Username"),"operator");
  await user.type(screen.getByLabelText("Full name"),"Operator One");
  await user.type(screen.getByLabelText("Temporary password"),"long temporary password");
  await user.click(screen.getByRole("button",{name:"Create user"}));
  expect(await screen.findByText("Operator One")).toBeInTheDocument();
  expect(sent).toEqual([{username:"operator",name:"Operator One",password:"long temporary password",role:"employee"}]);
  expect(screen.getByLabelText("Temporary password")).toHaveValue("");
});

it("opens only assigned sellers for an employee and scopes generation to the selected seller", async () => {
  const calls: string[] = [], posts: unknown[] = [];
  const assigned = {default:"", defaultProducts:0, folders:["seller-one","seller-two"], details:[
    {name:"seller-one",label:"Seller One",sellerId:"s1",products:2,active:true,available:true},
    {name:"seller-two",label:"Seller Two",sellerId:"s2",products:1,active:true,available:true},
  ]};
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit = {}) => {
    const path = new URL(url).pathname;
    calls.push(url);
    if (path === "/api/auth/me") return reply({...admin, id:"employee1",name:"Operator",role:"employee"});
    if (path === "/api/outputs") return reply(assigned);
    if (path === "/api/workspace/options") return reply({provider:"gemini",watermarkEnabled:false});
    if (path === "/api/generation/preview") return reply([{
      asin: "B012345678", title: "Kurta", categoryLabel: "Apparel", scrapedCategory: "Kurtas",
      width: 1536, height: 2048, ratio: "3:4", format: "JPEG", profileDigest: "profile",
      slots: [{ id: "01_hero_white", title: "Main / front", status: "pending", reviewStatus: "pending" }]
    }]);
    if (path === "/api/generate" && init.method === "POST") {
      posts.push(JSON.parse(String(init.body))); return reply({jobId:"job-real"},202);
    }
    return reply([]);
  }));
  const user = userEvent.setup();
  mount(<App />, "/generation");
  await screen.findByRole("heading",{name:"Build the product image set"});
  await waitFor(() => expect(screen.getByLabelText("Output folder")).toHaveValue("seller-one"));
  expect(screen.getByRole("option",{name:"Seller One (2)"})).toBeInTheDocument();
  expect(screen.queryByRole("option",{name:/Default folder|New folder/})).not.toBeInTheDocument();
  for (const name of ["Settings","User management","Seller management"]) {
    expect(screen.queryByRole("link",{name})).not.toBeInTheDocument();
  }
  await user.type(screen.getByLabelText("ASINs"),"B012345678");
  await user.selectOptions(screen.getByLabelText("Output folder"),"seller-two");
  await waitFor(() => expect(screen.getByLabelText("ASINs")).toHaveValue(""));
  await user.type(screen.getByLabelText("ASINs"),"B012345678");
  await user.click(screen.getByRole("button",{name:"Load image requirements"}));
  const button = screen.getByRole("button",{name:"Queue image generation"});
  await waitFor(() => expect(button).toBeEnabled());
  await user.click(button);
  await waitFor(() => expect(posts).toEqual([{asins:["B012345678"],marketplace:"amazon",slotSelections:{B012345678:["01_hero_white"]},profileDigests:{B012345678:"profile"},force:false,out:"seller-two"}]));
  expect(calls.some(url=>/\/api\/(settings|gemini|users|health)/.test(url))).toBe(false);
  expect(calls.some(url=>url.includes("/api/jobs?out=seller-two"))).toBe(true);
});

it("registers a seller and assigns an active employee from seller management", async () => {
  const people = [admin, {...admin,id:"employee1",username:"operator",name:"Operator One",role:"employee"},
                  {...admin,id:"disabled",username:"disabled",name:"Disabled Operator",role:"employee",active:false}];
  const rows: unknown[] = [], posts: unknown[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit = {}) => {
    const path = new URL(url).pathname;
    if (path === "/api/users") return reply(people);
    if (path === "/api/outputs") return reply({default:"",defaultProducts:0,folders:[],details:[]});
    if (path === "/api/sellers/audit") return reply([]);
    if (path === "/api/sellers" && init.method === "POST") {
      const payload = JSON.parse(String(init.body)); posts.push(payload);
      const seller = {...payload, id:"s1",active:true,createdAt:1}; rows.push(seller);
      return reply(seller,201);
    }
    return reply(rows);
  }));
  const user = userEvent.setup();
  mount(<SellersPage />);
  await user.type(screen.getByLabelText("Seller name"),"Brand One");
  expect(screen.getByLabelText("Folder name")).toHaveValue("seller-brand-one");
  await user.click(await screen.findByRole("checkbox",{name:/Operator One/}));
  expect(screen.queryByRole("checkbox",{name:/Disabled Operator/})).not.toBeInTheDocument();
  await user.click(screen.getByRole("button",{name:"Create seller"}));
  await waitFor(() => expect(posts).toEqual([{name:"Brand One",folder:"seller-brand-one",employeeIds:["employee1"],adoptExisting:false}]));
  expect(await screen.findByText("Brand One")).toBeInTheDocument();
});


it("shows assigned dedicated browsers in user management and sends the selected user action", async () => {
  const calls: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit) => {
    const path = new URL(url).pathname;
    if (path === "/api/workers") return reply({mode:"dedicated",maxWorkers:3,tabBudget:8,
      profiles:[{userId:"employee1",username:"operator",name:"Operator One",active:true,assigned:true,
        state:"disconnected",detail:"Start the saved browser",port:9301,profileSaved:true}]});
    if (path === "/api/workers/employee1/start" && init.method === "POST") {
      calls.push(path); return reply({state:"browser_ready"});
    }
    if (path === "/api/users/audit") return reply([]);
    return reply([admin]);
  }));
  mount(<UsersPage current={admin as User}/>);
  await screen.findByText("Port 9301: disconnected");
  await userEvent.click(screen.getByRole("button",{name:"Start saved session"}));
  await waitFor(() => expect(calls).toEqual(["/api/workers/employee1/start"]));
});

it("uploads a shot example, refreshes its preview digest and preserves selection", async () => {
  const posts: {path: string; body: any}[] = [];
  let uploaded = false;
  const product = () => ({
    asin: "B012345678", title: "Kurta", scrapedCategory: "Kurtas", categoryLabel: "Apparel",
    width: 1600, height: 1920, ratio: "5:6", format: "JPEG", background: "neutral",
    masterWidth: 2250, masterHeight: 3000, profileDigest: uploaded ? "new" : "old",
    slots: [
      {id: "shot_white", title: "White background", status: "pending", recommended: true, examples: []},
      {id: "shot_back", title: "Back view", status: "pending", recommended: false, examples: uploaded ? [{id: "example", bytes: 10}] : []},
    ],
  });
  vi.stubGlobal("fetch", vi.fn((path: string, init: RequestInit) => {
    if (init.method === "POST") {
      posts.push({path, body: JSON.parse(init.body as string)});
      if (path.includes("/shots/shot_back/examples")) { uploaded = true; return Promise.resolve(reply([{id: "example", bytes: 10}])); }
      if (path.endsWith("/api/generation/preview")) return Promise.resolve(reply([product()]));
      return Promise.resolve(reply({jobId: "shared-job"}));
    }
    return Promise.resolve(reply([]));
  }));
  const user = userEvent.setup();
  mount(<GenerationPage />, "/generation?asins=B012345678");
  await user.click(screen.getByRole("button", {name: "Load image requirements"}));
  await user.click(await screen.findByRole("checkbox", {name: /Back view/}));
  await user.upload(screen.getByLabelText("Reference examples for Back view"), new File(["photo"], "pose.png", {type: "image/png"}));
  await waitFor(() => expect(screen.getByRole("button", {name: "Remove example from Back view"})).toBeInTheDocument());
  expect(screen.getByRole("checkbox", {name: /Back view/})).toBeChecked();
  await user.click(screen.getByRole("button", {name: "Queue image generation"}));
  await waitFor(() => expect(posts.find(p => p.path.endsWith("/api/generate"))?.body).toMatchObject({
    profileDigests: {B012345678: "new"}, slotSelections: {B012345678: ["shot_white", "shot_back"]},
  }));
});
