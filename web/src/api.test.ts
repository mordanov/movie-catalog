import { describe, it, expect, vi, beforeEach } from "vitest";

// Mock fetch globally
const mockFetch = vi.fn();
globalThis.fetch = mockFetch;

// Reset location mock
Object.defineProperty(window, "location", {
  value: {
    href: "",
    origin: "http://localhost",
    pathname: "/",
    search: "",
    hash: "",
  },
  writable: true,
});

describe("api.media.list", () => {
  beforeEach(() => { mockFetch.mockReset(); });

  it("builds correct URL with no params", async () => {
    mockFetch.mockResolvedValueOnce({
      ok: true, status: 200,
      json: async () => ({ items: [], total: 0, page: 1, page_size: 20 }),
    });
    const { api } = await import("./api");
    await api.media.list();
    expect(mockFetch).toHaveBeenCalledWith("/api/media", expect.any(Object));
  });

  it("appends query params correctly", async () => {
    mockFetch.mockResolvedValueOnce({
      ok: true, status: 200,
      json: async () => ({ items: [], total: 0, page: 1, page_size: 20 }),
    });
    const { api } = await import("./api");
    await api.media.list({ page: 2, category: "cartoon" });
    const url = (mockFetch.mock.calls[0][0] as string);
    expect(url).toContain("page=2");
    expect(url).toContain("category=cartoon");
  });

  it("redirects to /login on 401", async () => {
    mockFetch.mockResolvedValueOnce({ ok: false, status: 401, json: async () => ({}) });
    const { api } = await import("./api");
    await expect(api.media.list()).rejects.toThrow("Unauthorized");
    expect(window.location.href).toBe("/login?next=%2F");
  });

  it("preserves the current media route when an API request expires", async () => {
    window.location.pathname = "/media/123";
    window.location.search = "?from=assistant";
    window.location.hash = "#details";
    mockFetch.mockResolvedValueOnce({ ok: false, status: 401, json: async () => ({}) });
    const { api } = await import("./api");

    await expect(api.media.get("123")).rejects.toThrow("Unauthorized");

    expect(window.location.href).toBe(
      "/login?next=%2Fmedia%2F123%3Ffrom%3Dassistant%23details",
    );
  });
});

describe("safeNextPath", () => {
  it("preserves internal media paths and rejects external destinations", async () => {
    const apiModule = await import("./api");
    const safeNextPath = (
      apiModule as unknown as { safeNextPath?: (next: string | null) => string }
    ).safeNextPath;

    expect(safeNextPath?.("/media/123?from=assistant#details")).toBe(
      "/media/123?from=assistant#details",
    );
    expect(safeNextPath?.("https://attacker.example")).toBe("/");
    expect(safeNextPath?.("//attacker.example")).toBe("/");
  });
});
