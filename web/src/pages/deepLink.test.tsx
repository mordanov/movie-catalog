import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const apiMocks = vi.hoisted(() => ({
  login: vi.fn(),
  me: vi.fn(),
  mediaGet: vi.fn(),
  mediaList: vi.fn(),
  mediaUpdate: vi.fn(),
  mediaLogout: vi.fn(),
  statsGet: vi.fn(),
  genresList: vi.fn(),
}));

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    api: {
      auth: {
        login: apiMocks.login,
        me: apiMocks.me,
        logout: apiMocks.mediaLogout,
      },
      media: {
        get: apiMocks.mediaGet,
        list: apiMocks.mediaList,
        update: apiMocks.mediaUpdate,
      },
      stats: { get: apiMocks.statsGet },
      genres: { list: apiMocks.genresList },
    },
  };
});

import App from "../App";

const media = {
  id: "123e4567-e89b-12d3-a456-426614174000",
  title: "Target film",
  title_ru: null,
  year: 2024,
  description: "Exact linked record",
  poster_url: null,
  type: "movie" as const,
  category: "adult_movie" as const,
  cartoon_subtype: null,
  genres: ["Drama"],
  actors: [],
  external_ids: { tmdb: 862 },
  rating_external: 7.5,
  added_at: "2026-12-07T12:00:00Z",
  watched_at: null,
  watched_status: "not_watched" as const,
  source: "web_ui" as const,
  added_by: null,
  notes: null,
  trailer_url: null,
};

function openPath(path: string) {
  window.history.replaceState({}, "", path);
}

describe("authenticated media deep links", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.mediaList.mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 24,
    });
    apiMocks.genresList.mockResolvedValue({ genres: [] });
    apiMocks.mediaGet.mockResolvedValue(media);
  });

  it("loads and opens the exact media record for an authenticated visit", async () => {
    openPath(`/media/${media.id}`);
    apiMocks.me.mockResolvedValue({ login: "member" });

    render(<App />);

    await waitFor(() => {
      expect(apiMocks.mediaGet).toHaveBeenCalledWith(media.id);
    });
    expect(await screen.findAllByText("Target film")).toHaveLength(2);
    expect(apiMocks.mediaGet).toHaveBeenCalledWith(media.id);
  });

  it("returns an unauthenticated visitor to the requested media after login", async () => {
    openPath(`/media/${media.id}?from=assistant#details`);
    apiMocks.me
      .mockRejectedValueOnce(new Error("not authenticated"))
      .mockResolvedValue({ login: "member" });
    apiMocks.login.mockResolvedValue({ ok: true });

    const { container } = render(<App />);
    fireEvent.change(await screen.findByRole("textbox"), {
      target: { value: "member" },
    });
    fireEvent.change(container.querySelector('input[type="password"]')!, {
      target: { value: "password" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Войти" }));

    await waitFor(() => {
      expect(apiMocks.login).toHaveBeenCalledWith("member", "password");
    });
    await waitFor(() => {
      expect(window.location.pathname).toBe(`/media/${media.id}`);
    });
    await waitFor(() => {
      expect(apiMocks.mediaGet).toHaveBeenCalledWith(media.id);
    });
    expect(window.location.pathname + window.location.search + window.location.hash).toBe(
      `/media/${media.id}?from=assistant#details`,
    );
    expect(await screen.findAllByText("Target film")).toHaveLength(2);
  });

  it.each(["not-a-uuid", "123e4567-e89b-12d3-a456-426614174999"])(
    "shows the normal not-found state for invalid or unknown ID %s",
    async (mediaId) => {
      openPath(`/media/${mediaId}`);
      apiMocks.me.mockResolvedValue({ login: "member" });
      apiMocks.mediaGet.mockRejectedValue(new Error("Not found"));

      render(<App />);

      expect(await screen.findByText("Фильм не найден")).toBeInTheDocument();
      expect(apiMocks.mediaGet).toHaveBeenCalledWith(mediaId);
    },
  );
});
