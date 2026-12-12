import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactElement } from "react";
import { SessionProvider } from "../context";
import { storeConnection } from "../lib/api";
import { GeminiConnectionPanel } from "../components/GeminiConnection";
import { GenerationPage } from "../pages/Generation";
import type { GeminiConnection } from "../types";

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

const disconnected: GeminiConnection = {
  state: "disconnected",
  detail: "Gemini is not connected.",
  browserMode: "existing",
  browserConnected: false,
  profileSaved: false,
  profilePath: "C:/persistent-gemini",
  checkedAt: null,
  editorReady: false,
};

it("offers Connect Gemini and opens normal Chrome for manual sign-in", async () => {
  let state: GeminiConnection = { ...disconnected };
  const calls: string[] = [];
  vi.stubGlobal("fetch", vi.fn((path: string, init: RequestInit) => {
    calls.push(path);
    if (path.endsWith("/api/gemini/connect")) {
      state = { ...state, profileSaved: true, state: "sign_in_open" };
      return Promise.resolve(reply(state));
    }
    return Promise.resolve(reply(state));
  }));
  const user = userEvent.setup();
  mount(<GeminiConnectionPanel />);
  await user.click(await screen.findByRole("button", { name: "Connect Gemini" }));
  expect(await screen.findByText(/Sign in to Google in the Chrome window/)).toBeInTheDocument();
  expect(await screen.findByRole("button", { name: "Start saved Gemini session" })).toBeEnabled();
  expect(calls.some((path) => path.endsWith("/api/gemini/connect"))).toBe(true);
  expect(screen.getByText(/cookies remain inside Chrome/)).toBeInTheDocument();
});

it("reuses a saved Chrome profile then verifies Gemini before showing Ready", async () => {
  let state: GeminiConnection = { ...disconnected, profileSaved: true };
  const posts: string[] = [];
  vi.stubGlobal("fetch", vi.fn((path: string, init: RequestInit) => {
    if (init.method === "POST") {
      posts.push(path);
      if (path.endsWith("/api/gemini/start")) {
        state = { ...state, browserConnected: true, state: "browser_ready" };
      } else if (path.endsWith("/api/gemini/verify")) {
        state = { ...state, browserConnected: true, state: "ready",
                  editorReady: true, checkedAt: "2026-12-04T11:00:00Z" };
      }
    }
    return Promise.resolve(reply(state));
  }));
  const user = userEvent.setup();
  mount(<GeminiConnectionPanel compact />);
  await user.click(await screen.findByRole("button", { name: "Start saved Gemini session" }));
  await waitFor(() => expect(screen.getByText("Gemini ready")).toBeInTheDocument());
  expect(posts.map((path) => path.split("/").pop())).toEqual(["start", "verify"]);
  expect(screen.getByRole("button", { name: "Check again" })).toBeEnabled();
});

it("preserves sign-in failure and does not claim a successful connection", async () => {
  const state = { ...disconnected, profileSaved: true };
  vi.stubGlobal("fetch", vi.fn((path: string, init: RequestInit) => Promise.resolve(
    init.method === "POST"
      ? reply("Close all normal Chrome windows and try again.", 409)
      : reply(state),
  )));
  const user = userEvent.setup();
  mount(<GeminiConnectionPanel compact />);
  await user.click(await screen.findByRole("button", { name: "Start saved Gemini session" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Close all normal Chrome windows");
  expect(screen.queryByText("Gemini ready")).not.toBeInTheDocument();
});

it("disables generation while Gemini is disconnected and offers connection controls", async () => {
  vi.stubGlobal("fetch", vi.fn((path: string) => Promise.resolve(
    reply(path.endsWith("/api/gemini/connection") ? disconnected : []),
  )));
  mount(<GenerationPage />);
  expect(await screen.findByRole("button", { name: "Connect Gemini" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "Queue image generation" })).toBeDisabled();
  expect(screen.getByText(/Connect Gemini above before queueing images/)).toBeInTheDocument();
});

it("labels the connection for ChatGPT and blocks queueing while it is signed out", async () => {
  const signedOut: GeminiConnection = {
    ...disconnected,
    provider: "chatgpt",
    providerLabel: "ChatGPT",
    state: "needs_login",
    detail: "ChatGPT is signed out in the saved Chrome profile.",
    browserConnected: true,
    profileSaved: true,
  };
  vi.stubGlobal("fetch", vi.fn((path: string) => Promise.resolve(
    reply(
      path.endsWith("/api/gemini/connection")
        ? signedOut
        : path.endsWith("/api/settings")
          ? { generation: { provider: "chatgpt" } }
          : [],
    ),
  )));
  mount(<GenerationPage />);
  expect(await screen.findByRole("heading", { name: "ChatGPT connection" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Check ChatGPT login" })).toBeEnabled();
  expect(screen.queryByText(/Gemini/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Queue image generation" })).toBeDisabled();
  expect(screen.getByText(/Connect ChatGPT above before queueing images/)).toBeInTheDocument();
});
