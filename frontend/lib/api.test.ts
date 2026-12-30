import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, apiRequest } from "./api";
import { formatBytes, statusColorClasses } from "./utils";

describe("API client", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("returns parsed JSON on HTTP 200", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({ status: "ok" }),
      })
    );
    const result = await apiRequest<{ status: string }>("/api/health", {
      baseUrl: "http://example.local",
    });
    expect(result).toEqual({ status: "ok" });
  });

  it("raises ApiError with backend detail on HTTP error", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: false,
        status: 409,
        json: async () => ({ detail: "Approval blocked" }),
      })
    );
    await expect(
      apiRequest("/api/tasks/1/approval", { baseUrl: "http://example.local", method: "POST" })
    ).rejects.toMatchObject({ status: 409, detail: "Approval blocked" });
  });

  it("maps network failure to ApiError(503)", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    await expect(apiRequest("/api/health", { baseUrl: "http://example.local" })).rejects.toBeInstanceOf(
      ApiError
    );
  });
});

describe("Utils", () => {
  it("formats byte sizes", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(1024)).toBe("1.0 KB");
    expect(formatBytes(1048576)).toBe("1.0 MB");
  });

  it("maps statuses to restrained badge classes", () => {
    expect(statusColorClasses("completed")).toContain("emerald");
    expect(statusColorClasses("failed")).toContain("red");
    expect(statusColorClasses("running")).toContain("blue");
    expect(statusColorClasses("needs_review")).toContain("amber");
  });
});
