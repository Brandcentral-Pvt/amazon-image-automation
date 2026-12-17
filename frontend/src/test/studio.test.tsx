import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState, type ReactElement } from "react";
import { SessionProvider, useSession } from "../context";
import { extractAsins, OUTPUT_KEY, storeConnection } from "../lib/api";
import { AsinInput } from "../components/AsinInput";
import { DownloadZipButton } from "../components/Downloads";
import { OutputSwitcher } from "../components/OutputSwitcher";
import { PlanPanel } from "../components/PlanPanel";
import type { CreativePlan, OutputFolders } from "../types";

const reply = (data: unknown, status = 200) =>
  new Response(
    JSON.stringify({
      success: status < 400,
      data: status < 400 ? data : null,
      error: status >= 400 ? data : null,
    }),
    { status, headers: { "Content-Type": "application/json" } },
  );

function mount(node: ReactElement) {
  storeConnection({ url: "http://127.0.0.1:8000", token: "test-dashboard-token" });
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <SessionProvider>
        <MemoryRouter>{node}</MemoryRouter>
      </SessionProvider>
    </QueryClientProvider>,
  );
}

function Field() {
  const [value, setValue] = useState("B0TYPED001");
  return <AsinInput label="ASINs" value={value} onChange={setValue} />;
}

it("reads ASINs out of a spreadsheet export and skips everything else", () => {
  const csv = [
    "asin,title,price",
    "B0DEMO1234,Cotton kurti,499",
    'b0demo5678,"Linen shirt, blue",899   # seasonal',
    "https://www.amazon.in/dp/B0LINK0001?ref=x,Bottle,250",
    "B0DEMO1234,duplicate row,1",
    "LIFESTYLES,not an asin,2",
  ].join("\n");
  const result = extractAsins(csv);
  expect(result.asins).toEqual(["B0DEMO1234", "B0DEMO5678", "B0LINK0001"]);
  expect(result.ignored).toBeGreaterThan(0);
  expect(extractAsins("# only a comment\n\n").asins).toEqual([]);
});

it("imports an ASIN list from a file and keeps what was already typed", async () => {
  const user = userEvent.setup();
  mount(<Field />);
  const file = new File(
    ["asin,title\nB0FILE0001,One\nB0TYPED001,Already typed\nB0FILE0002,Two\n"],
    "seller-a.csv",
    { type: "text/csv" },
  );
  await user.upload(screen.getByLabelText("Import ASINs from a file"), file);
  await waitFor(() =>
    expect(screen.getByLabelText("ASINs")).toHaveValue(
      "B0TYPED001\nB0FILE0001\nB0FILE0002",
    ),
  );
  expect(screen.getByRole("status")).toHaveTextContent(
    "Added 2 ASINs from seller-a.csv. 1 already listed.",
  );
  expect(screen.getByText("3 ASINs ready")).toBeInTheDocument();
});

it("explains a file it cannot import instead of failing silently", async () => {
  const user = userEvent.setup({ applyAccept: false });
  mount(<Field />);
  const input = screen.getByLabelText("Import ASINs from a file");
  await user.upload(input, new File(["%PDF"], "catalogue.pdf", { type: "application/pdf" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "catalogue.pdf is not a .txt, .csv or .tsv file",
  );
  await user.upload(input, new File(["title\nno asins here\n"], "empty.csv", { type: "text/csv" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("No ASINs found in empty.csv");
  expect(screen.getByLabelText("ASINs")).toHaveValue("B0TYPED001");
});

function CurrentOutput() {
  return <output data-testid="current-output">{useSession().output}</output>;
}

it("lists output folders, switches between them and creates a new one", async () => {
  let folders: OutputFolders = {
    default: "",
    defaultProducts: 4,
    folders: ["seller-a"],
    details: [{ name: "seller-a", products: 2 }],
  };
  const posts: unknown[] = [];
  vi.stubGlobal("fetch", vi.fn((path: string, init: RequestInit = {}) => {
    if (init.method === "POST" && path.endsWith("/api/outputs")) {
      const body = JSON.parse(String(init.body));
      posts.push(body);
      if (body.name === "taken")
        return Promise.resolve(reply("A folder name cannot look like an ASIN.", 422));
      folders = {
        ...folders,
        folders: [...folders.folders, body.name],
        details: [...folders.details, { name: body.name, products: 0 }],
        created: body.name,
      };
    }
    return Promise.resolve(reply(folders));
  }));
  const user = userEvent.setup();
  mount(
    <>
      <OutputSwitcher />
      <CurrentOutput />
    </>,
  );
  const select = screen.getByLabelText("Output folder");
  expect(await screen.findByRole("option", { name: "seller-a (2)" })).toBeInTheDocument();
  expect(screen.getByRole("option", { name: "Default folder (admin only) (4)" })).toBeInTheDocument();

  await user.selectOptions(select, "seller-a");
  expect(screen.getByTestId("current-output")).toHaveTextContent("seller-a");
  expect(sessionStorage.getItem(OUTPUT_KEY)).toBe("seller-a");

  await user.selectOptions(select, "New folder…");
  const name = screen.getByLabelText("New folder name");
  await user.type(name, "../escape");
  await user.click(screen.getByRole("button", { name: "Create" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Output folder must be one name");
  expect(posts).toEqual([]);

  await user.clear(name);
  await user.type(name, "taken");
  await user.click(screen.getByRole("button", { name: "Create" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("cannot look like an ASIN");
  expect(screen.getByTestId("current-output")).toHaveTextContent("seller-a");

  await user.clear(name);
  await user.type(name, "seller-b");
  await user.click(screen.getByRole("button", { name: "Create" }));
  await waitFor(() =>
    expect(screen.getByTestId("current-output")).toHaveTextContent("seller-b"),
  );
  expect(posts.at(-1)).toEqual({ name: "seller-b" });
  expect(screen.queryByLabelText("New folder name")).not.toBeInTheDocument();
  expect(screen.getByRole("option", { name: "seller-b (0)" })).toBeInTheDocument();
});

it("downloads the selected products' images as one ZIP from the current folder", async () => {
  sessionStorage.setItem(OUTPUT_KEY, "seller-a");
  const requests: { path: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", vi.fn((path: string, init: RequestInit = {}) => {
    requests.push({ path, body: init.body ? JSON.parse(String(init.body)) : null });
    return Promise.resolve(
      new Response(new Blob(["zip-bytes"]), {
        status: 200,
        headers: { "Content-Type": "application/zip" },
      }),
    );
  }));
  const saved: string[] = [];
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    saved.push(this.download);
  });
  const user = userEvent.setup();
  mount(
    <DownloadZipButton
      asins={["B0DEMO1234", "B0DEMO5678"]}
      label="Download selected (2)"
    />,
  );
  await user.click(screen.getByRole("button", { name: "Download selected (2)" }));
  await waitFor(() => expect(saved).toEqual(["seller-a-2-products.zip"]));
  expect(requests[0].path).toMatch(/\/api\/download$/);
  expect(requests[0].body).toEqual({
    asins: ["B0DEMO1234", "B0DEMO5678"],
    out: "seller-a",
    approvedOnly: false,
  });
});

it("says why a download is unavailable", async () => {
  vi.stubGlobal("fetch", vi.fn(() =>
    Promise.resolve(reply("No completed images to download yet.", 404)),
  ));
  const user = userEvent.setup();
  mount(<DownloadZipButton asins={["B0DEMO1234"]} label="Download all (0)" />);
  await user.click(screen.getByRole("button", { name: "Download all (0)" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "No completed images to download yet.",
  );
  expect(screen.getByRole("button", { name: "Download all (0)" })).toBeEnabled();
});

it("shows who planned the image set, the invented model and each prompt", async () => {
  const plan: CreativePlan = {
    plannedBy: "chatgpt",
    provider: "chatgpt",
    modelRequired: true,
    modelCard: "A fictional 27-year-old woman with long wavy hair.",
    backgroundFamily: "Warm sandstone studio",
    audience: "Women",
    panels: [
      { id: "01_hero_white", order: 1, title: "White background hero", promptSource: "chatgpt-plan", prompt: "Create the hero image." },
    ],
  };
  vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(reply(plan))));
  mount(<PlanPanel asin="B0DEMO1234" />);
  expect(await screen.findByText("Planned by ChatGPT")).toBeInTheDocument();
  expect(screen.getByText(/fictional 27-year-old woman/)).toBeInTheDocument();
  expect(screen.getByText("Warm sandstone studio")).toBeInTheDocument();
  expect(screen.getByText("Create the hero image.")).toBeInTheDocument();
});

it("states plainly when a product has no prompts yet", async () => {
  vi.stubGlobal("fetch", vi.fn(() =>
    Promise.resolve(reply("No prompts have been prepared for this product yet.", 404)),
  ));
  mount(<PlanPanel asin="B0DEMO1234" />);
  expect(await screen.findByText(/No prompts yet/)).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
