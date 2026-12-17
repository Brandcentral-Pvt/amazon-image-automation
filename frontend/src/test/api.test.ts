import {
  defaultApiUrl,
  ApiClient,
  ApiError,
  CONNECTION_KEY,
  normalizeApiUrl,
  parseAsins,
  readConnection,
  storeConnection,
} from "../lib/api";

describe("authenticated API transport", () => {
  const client = new ApiClient({
    url: "http://127.0.0.1:8000",
    token: "test-session-token",
  });
  it("uses the token only in the Authorization header and sends JSON mutations", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValue(
        new Response(
          JSON.stringify({ success: true, data: { jobId: "job-1" } }),
          { headers: { "Content-Type": "application/json" } },
        ),
      );
    vi.stubGlobal("fetch", fetcher);
    expect(
      await client.post("/api/generate", { asins: ["B012345678"] }),
    ).toEqual({ jobId: "job-1" });
    const [url, init] = fetcher.mock.calls[0];
    expect(url).toBe("http://127.0.0.1:8000/api/generate");
    expect(init.headers.Authorization).toBe("Bearer test-session-token");
    expect(init.credentials).toBe("omit");
    expect(JSON.parse(init.body)).toEqual({ asins: ["B012345678"] });
  });
  it("rejects a foreign image route before sending credentials", async () => {
    const fetcher = vi.fn();
    vi.stubGlobal("fetch", fetcher);
    await expect(
      client.blob("https://another-host.example/image.png"),
    ).rejects.toThrow("unsupported resource path");
    expect(fetcher).not.toHaveBeenCalled();
  });
  it("surfaces HTTP authentication errors and unsuccessful response envelopes", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce(
          new Response(JSON.stringify({ error: "Token expired" }), {
            status: 401,
          }),
        )
        .mockResolvedValueOnce(
          new Response(
            JSON.stringify({ success: false, error: "References are missing" }),
          ),
        ),
    );
    await expect(client.get("/api/health")).rejects.toMatchObject({
      status: 401,
      message: "Token expired",
    });
    await expect(client.post("/api/generate", {})).rejects.toThrow(
      "References are missing",
    );
  });
  it("rejects a non-image response for a preview", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response("not an image", {
          headers: { "Content-Type": "text/plain" },
        }),
      ),
    );
    await expect(
      client.blob("/api/asins/B012345678/slots/01_hero_white/image"),
    ).rejects.toBeInstanceOf(ApiError);
  });
  it("cancels in-flight reads with the supplied signal", async () => {
    const controller = new AbortController();
    vi.stubGlobal(
      "fetch",
      vi.fn(
        (_url: string, init: RequestInit) =>
          new Promise((_resolve, reject) => {
            init.signal?.addEventListener("abort", () =>
              reject(new DOMException("aborted", "AbortError")),
            );
          }),
      ),
    );
    const result = client.get("/api/asins", controller.signal);
    controller.abort();
    await expect(result).rejects.toMatchObject({ name: "AbortError" });
  });
});

describe("connection and input validation", () => {
  it("normalizes server origins and rejects credentials, scripts, and arbitrary paths", () => {
    expect(normalizeApiUrl("http://127.0.0.1:8000/api/")).toBe(
      "http://127.0.0.1:8000",
    );
    for (const url of [
      "javascript:alert(1)",
      "https://user:pass@example.com",
      "https://example.com/arbitrary",
      "https://example.com/?token=secret",
    ]) {
      expect(() => normalizeApiUrl(url)).toThrow();
    }
  });
  it("persists only in session storage and clears on disconnect", () => {
    const value = { url: "http://127.0.0.1:8000", token: "test-token" };
    storeConnection(value);
    expect(readConnection()).toEqual(value);
    expect(localStorage.getItem(CONNECTION_KEY)).toBeNull();
    storeConnection(null);
    expect(readConnection()).toBeNull();
    sessionStorage.setItem(CONNECTION_KEY, "broken");
    expect(readConnection()).toBeNull();
  });
  it("accepts Amazon URL and bare ASIN inputs, normalizes and deduplicates, and reports invalid tokens", () => {
    expect(
      parseAsins(
        "b012345678, https://www.amazon.in/dp/B012345678?x=1\nhttps://www.amazon.com/gp/product/B087654321 bad-value",
      ),
    ).toEqual({ asins: ["B012345678", "B087654321"], invalid: ["bad-value"] });
  });
});

describe("secure same-origin deployment", () => {
  it("uses the current HTTPS origin for LAN and localhost without adding port 8000", () => {
    expect(defaultApiUrl(new URL("https://192.168.0.226:8443/"), "same-origin"))
      .toBe("https://192.168.0.226:8443");
    expect(defaultApiUrl(new URL("https://127.0.0.1:8443/"), "same-origin"))
      .toBe("https://127.0.0.1:8443");
    expect(defaultApiUrl(new URL("https://192.168.0.226:8443/")))
      .toBe("https://192.168.0.226:8443");
    expect(defaultApiUrl(new URL("http://127.0.0.1:5173/")))
      .toBe("http://127.0.0.1:8000");
    expect(defaultApiUrl(new URL("http://127.0.0.1:5173/"), "http://127.0.0.1:9000"))
      .toBe("http://127.0.0.1:9000");
  });
});
