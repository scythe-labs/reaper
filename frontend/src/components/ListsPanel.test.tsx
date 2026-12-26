// SPDX-License-Identifier: AGPL-3.0-or-later
// Settings -> Lists: what a protection list's row says, and what its buttons do.
//
// A list that stopped protecting must read differently from one that was never in use, so
// every health state is driven here and checked against its sentence, not just its chip. The
// chip is a few words; the sentence tells the operator whether to fix something now or later.
//
// The health state comes from the server (`lists.ListHealth`) and is not recomputed here. This
// file checks the wording for each state, plus what the component itself decides: whether a
// keep rule uses the list at all (the green "In use" chip versus the gray "Not in use"),
// whether a count is live or cached, and the join between a list's definition and its
// membership, which is what lets a row show Edit and Check now at all.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { expectNoA11yViolations } from "../test/a11y";
import { renderWithProviders } from "../test/renderWithProviders";
import type { ListConfig, ListPolicyUse, ProtectionList } from "../api";
import { IDLE_SCAN } from "../test/apiFixtures";
import { ListsPanel } from "./ListsPanel";

// Mock every read the tree performs, including the modal's. A missing one makes React Query
// render a failed read, and the test would pass against that fallback instead of the real one.
const { apiMock } = await vi.hoisted(async () => ({
  apiMock: (await import("../test/apiMock")).makeApiMock(),
}));
vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  api: apiMock,
}));

/** The default hard use: one keeps-it-outright rule per media type, the shape a fresh list
 *  gets server-side. Two entries collapse to one sentence, since the panel deduplicates them. */
const HARD_USE: ListPolicyUse[] = [
  { media_type: "movie", strength: "hard", points: null },
  { media_type: "tv", strength: "hard", points: null },
];

/** The shipped IMDb chart, as a definition. */
const IMDB_DEF: ListConfig = {
  id: 1,
  name: "IMDb Top 250",
  source: "imdb",
  config: { preset: "top250" },
  policy_use: HARD_USE,
  authorable_media: ["movie"],
};

/** Its membership row, joined on `list_id`. */
const WORKING: ProtectionList = {
  slug: "imdb-top-250-list1",
  name: "IMDb Top 250",
  source: "imdb",
  state: "working",
  item_count: 250,
  last_checked_at: new Date(Date.now() - 8 * 60_000).toISOString(),
  error: null,
  list_id: 1,
  tags: null,
  server: null,
  media_types: ["movie"],
};

/** A Plex collection the operator defined. */
const PLEX_DEF: ListConfig = {
  id: 2,
  name: "Never Reap",
  source: "plex_collection",
  config: { library: "Films", collection: "Never Reap" },
  policy_use: HARD_USE,
  authorable_media: ["movie"],
};

/** What the server stores for a watchlist added through the modal: the form with no fields,
 *  so a test can walk the whole add flow without setting anything up. */
const WATCHLIST_DEF: ListConfig = {
  id: 4,
  name: "My watchlist",
  source: "plex_watchlist",
  config: {},
  policy_use: HARD_USE,
  authorable_media: ["movie", "tv"],
};

/** A tag list, read once per *arr instance. */
const TAG_DEF: ListConfig = {
  id: 3,
  name: "Titles you've tagged",
  source: "arr_tag",
  config: { tags: ["reaper-keep", "keep-forever"], match: "any" },
  policy_use: HARD_USE,
  authorable_media: ["movie", "tv"],
};

function tagRow(slug: string, over: Partial<ProtectionList> = {}): ProtectionList {
  return {
    slug,
    name: "tag: reaper-keep",
    source: "arr_tag",
    state: "working",
    item_count: 4,
    last_checked_at: new Date(Date.now() - 60 * 60_000).toISOString(),
    error: null,
    list_id: 3,
    tags: null,
    server: null,
    // A Radarr row by default: one *arr instance, one media type. A Sonarr row overrides to
    // ["tv"], and a test spanning both seeds one of each.
    media_types: ["movie"],
    ...over,
  };
}

function renderPanel(onGoToPolicy = vi.fn()) {
  renderWithProviders(<ListsPanel onGoToPolicy={onGoToPolicy} />);
  return { onGoToPolicy };
}

/** Both reads answered. Every test needs both, because the screen renders one row per
 *  definition and reads its health from the other call. */
function seed(definitions: ListConfig[], rows: ProtectionList[]) {
  apiMock.listConfigs.mockResolvedValue(definitions);
  apiMock.lists.mockResolvedValue(rows);
}

beforeEach(() => {
  Object.values(apiMock).forEach((fn) => fn.mockReset());
  apiMock.plexLibraries.mockResolvedValue([]);
  apiMock.syncPlexLibraries.mockResolvedValue([]);
  apiMock.syncLists.mockResolvedValue({ checked: 1, failed: 0, plex_error_reason: null });
  apiMock.startScan.mockResolvedValue({ running: true, followup_queued: false });
  apiMock.scanStatus.mockResolvedValue(IDLE_SCAN);
});

describe("the Lists panel", () => {
  it("has no accessibility violations", async () => {
    seed([IMDB_DEF], [WORKING]);
    renderPanel();
    expect(await screen.findByText("IMDb Top 250")).toBeInTheDocument();
    await expectNoA11yViolations();
  });

  it("says a working, in-use list is in use, with its live count and last check", async () => {
    seed([IMDB_DEF], [WORKING]);
    renderPanel();

    expect(await screen.findByText("IMDb Top 250")).toBeInTheDocument();
    expect(screen.getByText("In use")).toBeInTheDocument();
    expect(screen.getByText(/250 titles on it\./)).toBeInTheDocument();
    expect(screen.getByText(/Last checked 8 minutes ago\./)).toBeInTheDocument();
  });

  it("shows the service's own words for a list that is not working", async () => {
    // The error message names what needs fixing.
    seed(
      [PLEX_DEF],
      [
        {
          ...WORKING,
          slug: "plex-collection-never-reap-list2",
          name: "Never Reap",
          source: "plex_collection",
          state: "failing",
          item_count: 0,
          last_checked_at: null,
          error: "there is no library called 'Movies'",
          list_id: 2,
        },
      ],
    );
    renderPanel();

    expect(await screen.findByText("Not working")).toBeInTheDocument();
    expect(screen.getByText("there is no library called 'Movies'")).toBeInTheDocument();
    expect(screen.getByText(/Nothing cached\./)).toBeInTheDocument();
    // Nothing has ever landed, so there is no "last checked" clause to render a bogus date in.
    expect(screen.queryByText(/Last checked/)).not.toBeInTheDocument();
  });

  it("distinguishes a failing list that is still covering its titles", async () => {
    // A failing list can still protect its old membership. `sync` swaps the list atomically,
    // so a failed check leaves the previous titles in place and the operator does not need to
    // act immediately.
    seed(
      [IMDB_DEF],
      [{ ...WORKING, state: "failing", item_count: 37, error: "Sonarr refused the request" }],
    );
    renderPanel();

    expect(await screen.findByText("Not working")).toBeInTheDocument();
    // Cached, not live: the count is the last good one, and the red chip and the error line
    // carry the failure. No "protecting" claim, which a lean rule would make false anyway.
    expect(screen.getByText(/37 titles cached\./)).toBeInTheDocument();
    expect(screen.getByText("Sonarr refused the request")).toBeInTheDocument();
  });

  describe("a custom IMDb list", () => {
    const CUSTOM_DEF: ListConfig = {
      ...IMDB_DEF,
      name: "Films worth keeping",
      config: { list_id: "ls000000000" },
    };
    const FAILED: ProtectionList = { ...WORKING, state: "failing", error: "HTTP 503" };

    it("says it no longer updates while its stored titles still count", async () => {
      seed([CUSTOM_DEF], [{ ...FAILED, item_count: 42 }]);
      renderPanel();

      expect(await screen.findByText("No longer updates")).toHaveClass("status-warn");
      expect(screen.getByText(/42 titles cached\./)).toBeInTheDocument();
      expect(
        screen.getByText(
          "Reaper can no longer read custom IMDb lists. It still uses the titles it has.",
        ),
      ).toBeInTheDocument();
      expect(screen.queryByText("HTTP 503")).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /Check now/ })).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Edit Films worth keeping" })).toBeInTheDocument();
    });

    it("asks for its removal when nothing was ever stored", async () => {
      seed([CUSTOM_DEF], [{ ...FAILED, item_count: 0 }]);
      renderPanel();

      expect(await screen.findByText("Not working")).toBeInTheDocument();
      expect(
        screen.getByText(
          "Reaper can no longer read custom IMDb lists, so this one protects nothing. Remove it.",
        ),
      ).toBeInTheDocument();
    });

    it("claims no use of its titles when no keep rule names it", async () => {
      seed([{ ...CUSTOM_DEF, policy_use: [] }], [{ ...FAILED, item_count: 42 }]);
      renderPanel();

      expect(await screen.findByText("Not in use")).toBeInTheDocument();
      expect(screen.getByText("Reaper can no longer read custom IMDb lists.")).toBeInTheDocument();
    });
  });

  it("does not call an empty list working, however well the check went", async () => {
    // An empty list can still show a green, working check: the sync succeeded, so `working` is
    // correct about the check itself. But a green chip on an empty list tells the operator they
    // are covered when they are not, which looks the same as Reaper reading the wrong library or
    // a list whose entries it cannot match.
    seed([PLEX_DEF], [{ ...WORKING, source: "plex_collection", item_count: 0, list_id: 2 }]);
    renderPanel();

    expect(await screen.findByText("Nothing on it")).toBeInTheDocument();
    expect(screen.getByText(/Check it's the one you meant\./)).toBeInTheDocument();
    // An empty keep list must never show the green "In use" chip: that would tell the operator
    // it is covered when it is not.
    expect(screen.queryByText("In use")).not.toBeInTheDocument();
  });

  it("does not call an empty stale list out of date either", async () => {
    // The same problem applies to a stale, empty list: "still protecting 0 titles" claims
    // coverage that does not exist.
    seed([IMDB_DEF], [{ ...WORKING, state: "stale", item_count: 0 }]);
    renderPanel();

    expect(await screen.findByText("Nothing on it")).toBeInTheDocument();
    expect(screen.queryByText("Out of date")).not.toBeInTheDocument();
  });

  it("warns that a stale list does not cover what was added since", async () => {
    seed([IMDB_DEF], [{ ...WORKING, state: "stale", item_count: 37 }]);
    renderPanel();

    expect(await screen.findByText("Out of date")).toBeInTheDocument();
    // Cached count, no coverage prose: the amber chip says it is out of date.
    expect(screen.getByText(/37 titles cached\./)).toBeInTheDocument();
  });

  it("says a list that has never run has not been checked yet", async () => {
    // No membership row at all: the definition was saved and no scan has run since. The row
    // must still render, or a list the operator just added is invisible until a scan.
    seed([PLEX_DEF], []);
    renderPanel();

    expect(await screen.findByText("Not checked yet")).toBeInTheDocument();
    expect(screen.getByText(/Runs with your next scan\./)).toBeInTheDocument();
  });

  it("says a never-checked family holding titles is still protecting them", async () => {
    // A family, the same list read across several *arr instances, takes its state from its
    // worst member, and `never_checked` outranks `working`. So a second Radarr added to a tag
    // list that already holds titles can show `never_checked` on the family even though titles
    // are protected elsewhere in it.
    seed(
      [TAG_DEF],
      [
        tagRow("radarr-1-keeptags-any-list3", { item_count: 40, server: "Radarr (HD)" }),
        tagRow("radarr-2-keeptags-any-list3", {
          state: "never_checked",
          item_count: 0,
          server: "Radarr (4k)",
        }),
      ],
    );
    renderPanel();

    expect(await screen.findByText("Not checked yet")).toBeInTheDocument();
    // The family holds 40 titles from a member that has checked, so the count still shows, as
    // cached rather than "on it", because the family's own state is not checked yet.
    expect(screen.getByText(/40 titles cached\./)).toBeInTheDocument();
    expect(screen.queryByText(/40 titles on it/)).not.toBeInTheDocument();
  });

  it("names where a list points, so two lists are told apart by more than their names", async () => {
    seed([PLEX_DEF], []);
    renderPanel();

    expect(await screen.findByText(/The "Never Reap" collection in Films\./)).toBeInTheDocument();
  });

  it("does not read silence as 'your lists are fine' when the read fails", async () => {
    // This screen must not let an operator conclude nothing is wrong when the read simply
    // failed. An unreadable answer says it could not tell them, rather than staying silent.
    apiMock.listConfigs.mockResolvedValue([]);
    apiMock.lists.mockRejectedValue(new Error("nope"));
    renderPanel();

    expect(await screen.findByText(/Couldn't load your lists/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });

  it("says the same when it is the DEFINITIONS that could not be read", async () => {
    // This is the read that decides whether any row exists at all. Without this check, a
    // failed read renders an empty page with just an Add button, which looks like "you have no
    // lists" to an operator who actually has several.
    apiMock.lists.mockResolvedValue([WORKING]);
    apiMock.listConfigs.mockRejectedValue(new Error("nope"));
    renderPanel();

    expect(await screen.findByText(/Couldn't load your lists/)).toBeInTheDocument();
  });

  it("retries both reads on Try again", async () => {
    const user = userEvent.setup();
    apiMock.listConfigs.mockResolvedValue([IMDB_DEF]);
    apiMock.lists.mockRejectedValueOnce(new Error("nope")).mockResolvedValue([WORKING]);
    renderPanel();

    await user.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByText("IMDb Top 250")).toBeInTheDocument();
  });
});

describe("the kind badges", () => {
  it("wears each service's own mark: Plex gold, IMDb yellow, and the Sonarr-Radarr gradient", async () => {
    seed([IMDB_DEF, PLEX_DEF, TAG_DEF], []);
    renderPanel();
    expect(await screen.findByText("IMDb Top 250")).toBeInTheDocument();

    expect(document.querySelector(".kind-badge.kind-imdb")).toHaveTextContent("IMDb");
    expect(document.querySelector(".kind-badge.kind-plex")).toHaveTextContent("Plex");
    // The two-color pill: one badge for a list read from both *arrs at once.
    const arr = document.querySelector(".kind-badge.kind-arr");
    expect(arr).not.toBeNull();
    expect(arr).toHaveTextContent(/Sonarr.*Radarr/);
    // Each half of the badge is its own span with its own fill and padding, so the seam lands
    // on the gap between the words rather than beside it. Both spans are hidden from a screen
    // reader, and the full name is read once from a `.sr-only` sibling. Read together as plain
    // text the two spans would run into each other as one invented word, and jsdom cannot say
    // whether whitespace between flex items reaches the accessibility tree, so the name must
    // not depend on that.
    expect(arr?.querySelectorAll(':scope > span[aria-hidden="true"]')).toHaveLength(2);
    expect(arr?.querySelector(".sr-only")?.textContent).toBe("Sonarr and Radarr");
  });
});

describe("the policy link, and in use vs not", () => {
  it("an in-use list offers Change policy, and never restates the rule's strength", async () => {
    const user = userEvent.setup();
    seed([IMDB_DEF], [WORKING]);
    const { onGoToPolicy } = renderPanel();

    expect(await screen.findByText("In use")).toBeInTheDocument();
    // The row states one fact: that the list is in use, and its count. It never restates the
    // rule's strength, since "Keeps every title on it" would be false the moment the rule is a
    // lean.
    expect(screen.queryByText(/Keeps every title/)).not.toBeInTheDocument();
    expect(screen.queryByText(/points off/)).not.toBeInTheDocument();
    // There is no "Configure in Policy" button here. That action belongs to a not-in-use list.
    expect(screen.queryByRole("button", { name: "Configure in Policy" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Change policy" }));
    expect(onGoToPolicy).toHaveBeenCalled();
  });

  it("reads a lean the same as any other use: in use, no false 'keeps every title'", async () => {
    // A lean rule does not keep every title, so the row must not claim it does. It reads
    // "In use" and the plain count only, with nothing about strength.
    seed(
      [{ ...IMDB_DEF, policy_use: [{ media_type: "movie", strength: "lean", points: 15 }] }],
      [WORKING],
    );
    renderPanel();

    expect(await screen.findByText("In use")).toBeInTheDocument();
    expect(screen.getByText(/250 titles on it\./)).toBeInTheDocument();
    expect(screen.queryByText(/Keeps every title/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Leans toward keeping/)).not.toBeInTheDocument();
    expect(screen.queryByText(/points off/)).not.toBeInTheDocument();
  });

  it("a list no rule names reads Not in use, and offers Configure in Policy", async () => {
    // A working check on a list that no rule uses still protects nothing, so the chip must not
    // read green "In use". Its action offers to set the list up, not to change it.
    const user = userEvent.setup();
    seed([{ ...IMDB_DEF, policy_use: [] }], [WORKING]);
    const { onGoToPolicy } = renderPanel();

    expect(await screen.findByText("Not in use")).toBeInTheDocument();
    expect(screen.getByText(/250 titles on it\./)).toBeInTheDocument();
    expect(screen.queryByText("In use")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Change policy" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Configure in Policy" }));
    expect(onGoToPolicy).toHaveBeenCalled();
  });
});

describe("media-type coverage on a mixed list (#533)", () => {
  // A keep rule protects a media TYPE, and a list holds whichever types its members do. A rule
  // that names a mixed list on only one type leaves the other type deletable, and the screen
  // must say so rather than showing a full green "In use" that would tell the operator their
  // shows are safe when they are not. The pill dims the uncovered half; the count line names
  // it; and a flat-badge list with no half to dim turns amber instead.
  const MOVIE_ONLY: ListPolicyUse[] = [{ media_type: "movie", strength: "hard", points: null }];

  /** The two halves of a tag pill, Sonarr then Radarr, so a test can assert which is dim. */
  function arrHalves() {
    const arr = document.querySelector(".kind-badge.kind-arr");
    const [sonarr, radarr] = arr!.querySelectorAll<HTMLElement>(
      ':scope > span[aria-hidden="true"]',
    );
    return { arr, sonarr, radarr };
  }

  it("dims the shows half and names the exposed side when a tag rule covers movies only", async () => {
    seed(
      [{ ...TAG_DEF, policy_use: MOVIE_ONLY }],
      [
        tagRow("radarr-1-keeptags-any-list3", { server: "Radarr", media_types: ["movie"] }),
        tagRow("sonarr-1-keeptags-any-list3", { server: "Sonarr", media_types: ["tv"] }),
      ],
    );
    renderPanel();

    // The chip still reads "In use" and stays green, since the list really is in use. The
    // dimmed half carries the partial-cover warning instead of the chip color, so a true
    // "In use" chip never turns into a false one.
    const chip = await screen.findByText("In use");
    expect(chip).toHaveClass("status-kept");
    expect(chip).toHaveAttribute("title", "Protecting movies only");

    // The sentence, in the operator's words, and it must not restate the strength.
    expect(
      screen.getByText(/Keeps your movies\. Shows on it can still be deleted\./),
    ).toBeInTheDocument();

    // Shows (Sonarr) is the exposed half and fades; movies (Radarr) stays lit.
    const { arr, sonarr, radarr } = arrHalves();
    expect(sonarr).toHaveClass("dim");
    expect(radarr).not.toHaveClass("dim");
    // Color is not the only signal: the badge's spoken name also states the exposed side, so a
    // reader who cannot see color still gets the same information.
    expect(arr?.querySelector(".sr-only")?.textContent).toBe("Sonarr and Radarr, shows not kept");

    await expectNoA11yViolations(document.body);
  });

  it("keeps both halves lit and the plain count when a rule covers both sides", async () => {
    seed(
      [TAG_DEF],
      [
        tagRow("radarr-1-keeptags-any-list3", { media_types: ["movie"] }),
        tagRow("sonarr-1-keeptags-any-list3", { media_types: ["tv"] }),
      ],
    );
    renderPanel();

    const chip = await screen.findByText("In use");
    expect(chip).toHaveClass("status-kept");
    expect(chip).toHaveAttribute("title", "Protecting movies and shows");
    // No exposure, so it reads the plain count, not the coverage sentence.
    expect(screen.getByText(/8 titles on it\./)).toBeInTheDocument();
    expect(screen.queryByText(/can still be deleted/)).not.toBeInTheDocument();

    const { arr, sonarr, radarr } = arrHalves();
    expect(sonarr).not.toHaveClass("dim");
    expect(radarr).not.toHaveClass("dim");
    expect(arr?.querySelector(".sr-only")?.textContent).toBe("Sonarr and Radarr");
  });

  it("turns the chip amber for a flat-badge list, which has no half to dim", async () => {
    // A Plex watchlist or an IMDb list can hold both types too, but its badge is one flat pill
    // with no half to dim. So the chip itself turns amber to carry the exposure warning.
    seed([{ ...IMDB_DEF, policy_use: MOVIE_ONLY }], [{ ...WORKING, media_types: ["movie", "tv"] }]);
    renderPanel();

    const chip = await screen.findByText("In use");
    expect(chip).toHaveClass("status-warn");
    expect(chip).not.toHaveClass("status-kept");
    expect(chip).toHaveAttribute("title", "Protecting movies only");
    expect(
      screen.getByText(/Keeps your movies\. Shows on it can still be deleted\./),
    ).toBeInTheDocument();
  });

  it("dims both halves before the first check, when it cannot know what is on the list", async () => {
    // Never checked: Reaper does not know the members yet, so it can confirm neither side is
    // protected. Both halves are dim, and the chip is the unchanged "Not checked yet".
    seed([TAG_DEF], []);
    renderPanel();

    expect(await screen.findByText("Not checked yet")).toBeInTheDocument();
    const { sonarr, radarr } = arrHalves();
    expect(sonarr).toHaveClass("dim");
    expect(radarr).toHaveClass("dim");
  });
});

describe("the row actions", () => {
  it("offers Edit then Check now, rightmost, and never a row-level Remove", async () => {
    // Remove lives inside Edit, behind the form that names what it destroys, so a row's
    // actions are two buttons and the destructive one is never one slip away.
    seed([PLEX_DEF], []);
    renderPanel();
    expect(await screen.findByText("Never Reap")).toBeInTheDocument();

    const actions = document.querySelector(".jobrow-actions")!;
    const buttons = within(actions as HTMLElement).getAllByRole("button");
    expect(buttons.map((b) => b.getAttribute("aria-label"))).toEqual([
      "Edit Never Reap",
      "Check now, Never Reap",
    ]);
    expect(screen.queryByRole("button", { name: /^Remove / })).not.toBeInTheDocument();
  });

  it("checks one list without touching the others", async () => {
    // A narrowed check sweeps only the definition it checked (`sync_protection_lists`). That is
    // why the id is sent, rather than the button re-running every list.
    const user = userEvent.setup();
    seed([IMDB_DEF, PLEX_DEF], [WORKING]);
    renderPanel();

    await user.click(await screen.findByRole("button", { name: "Check now, Never Reap" }));
    await waitFor(() => expect(apiMock.syncLists).toHaveBeenCalledWith({ list_id: 2 }));
  });

  it("re-reads the health rows once a check settles, and not before", async () => {
    // The chip is the result, so the button must keep saying "Checking…" until the refetch
    // lands. Otherwise it reports done while the old answer is still on screen.
    const user = userEvent.setup();
    seed([IMDB_DEF], [WORKING]);
    renderPanel();
    await screen.findByText("IMDb Top 250");
    apiMock.lists.mockResolvedValue([{ ...WORKING, item_count: 249 }]);

    await user.click(screen.getByRole("button", { name: "Check now, IMDb Top 250" }));
    expect(await screen.findByText(/249 titles on it\./)).toBeInTheDocument();
  });

  it("says on the row when its check could not run", async () => {
    // The failure renders beside the button that retries it, rather than in a page-level slot
    // where an operator with several lists could not tell which one it is about.
    const user = userEvent.setup();
    seed([IMDB_DEF], [WORKING]);
    apiMock.syncLists.mockRejectedValue(new Error("Radarr refused the request"));
    renderPanel();

    await user.click(await screen.findByRole("button", { name: "Check now, IMDb Top 250" }));
    expect(await screen.findByText(/Radarr refused the request/)).toBeInTheDocument();
  });

  it("offers Add a list alone in the footer, with no second way to check everything", async () => {
    seed([IMDB_DEF], [WORKING]);
    renderPanel();

    // Checking every list is the nightly upkeep job's job, and that job has its own Run now
    // button on Settings, Jobs. A button here doing the same thing would offer one job in two
    // places. Per-row Check now stays because it does something the nightly job cannot: check
    // the single list you just edited.
    expect(await screen.findByRole("button", { name: "Add a list" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Check all now" })).not.toBeInTheDocument();
    const foot = document.querySelector(".list-foot")!;
    const footButtons = within(foot as HTMLElement).getAllByRole("button");
    expect(footButtons.map((b) => b.textContent)).toEqual(["Add a list"]);
  });

  it("shows every row as busy while a whole-pass check runs", async () => {
    // A whole-pass check must show every row as busy. Otherwise a row could invite a second
    // check while the pass it belongs to was still running, even though a button should report
    // the state it is actually in.
    //
    // This is driven from an orphan row, since that is the only button left that checks every
    // list: a stored row with no definition has no id to check by on its own. The footer's
    // "Check all now" button is gone, and the nightly job now checks every list.
    const user = userEvent.setup();
    let release: (v: unknown) => void = () => {};
    apiMock.syncLists.mockReturnValue(new Promise((r) => (release = r)));
    seed([IMDB_DEF, PLEX_DEF], [WORKING, ORPHAN_ROW]);
    renderPanel();

    await user.click(await screen.findByRole("button", { name: `Check now, ${ORPHAN_ROW.name}` }));
    await waitFor(() => expect(apiMock.syncLists).toHaveBeenCalledWith({}));

    expect(screen.getByRole("button", { name: "Checking…, IMDb Top 250" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Checking…, Never Reap" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: /^Check now/ })).not.toBeInTheDocument();

    release({ checked: 2, failed: 0, plex_error_reason: null });
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Check now, IMDb Top 250" })).toBeEnabled(),
    );
  });

  it("checks a list as soon as it is added, without a second press", async () => {
    // A list protects nothing until something reads it. Waiting for the next scan to do that
    // first read would leave an operator who just added a list with no way to know whether the
    // collection they named was even the right one.
    const user = userEvent.setup();
    seed([], []);
    apiMock.addList.mockResolvedValue(WATCHLIST_DEF);
    renderPanel();

    await user.click(await screen.findByRole("button", { name: "Add a list" }));
    await user.click(await screen.findByRole("button", { name: "Add a Plex watchlist" }));
    // The definition the save wrote is on screen by the time its check starts, so the row is
    // the one that reports it.
    apiMock.listConfigs.mockResolvedValue([WATCHLIST_DEF]);
    await user.click(await screen.findByRole("button", { name: "Add list" }));

    await waitFor(() => expect(apiMock.syncLists).toHaveBeenCalledWith({ list_id: 4 }));
    expect(await screen.findByRole("button", { name: "Check now, My watchlist" })).toBeEnabled();
  });

  it("says the new row is being checked, rather than to wait for the next scan", async () => {
    // A brand-new row has nothing stored yet, so its default sentence talks about the scan
    // that would read it. Showing that sentence beside a button already reading "Checking…"
    // gives two different answers to the same question, so the row must show only the
    // checking state.
    const user = userEvent.setup();
    let release: (v: unknown) => void = () => {};
    apiMock.syncLists.mockReturnValue(new Promise((r) => (release = r)));
    seed([], []);
    apiMock.addList.mockResolvedValue(WATCHLIST_DEF);
    renderPanel();

    await user.click(await screen.findByRole("button", { name: "Add a list" }));
    await user.click(await screen.findByRole("button", { name: "Add a Plex watchlist" }));
    apiMock.listConfigs.mockResolvedValue([WATCHLIST_DEF]);
    await user.click(await screen.findByRole("button", { name: "Add list" }));

    expect(await screen.findByText("Checking it now.")).toBeInTheDocument();
    expect(screen.queryByText(/Runs with your next scan/)).not.toBeInTheDocument();

    release({ checked: 1, failed: 0, plex_error_reason: null });
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Check now, My watchlist" })).toBeEnabled(),
    );
    // Once the check settles, the row falls back to its stored state. The health read here
    // still answers empty, so that stored state is what the row shows.
    expect(await screen.findByText(/Runs with your next scan/)).toBeInTheDocument();
  });

  it("shows the new row as busy while that check runs, and says what came back", async () => {
    // This check belongs to the panel, so it reports the same way every other check does: on
    // the row's button, and on the row's error line if the source refuses.
    const user = userEvent.setup();
    seed([], []);
    apiMock.addList.mockResolvedValue(WATCHLIST_DEF);
    apiMock.syncLists.mockRejectedValue(new Error("Reaper isn't signed in to Plex"));
    renderPanel();

    await user.click(await screen.findByRole("button", { name: "Add a list" }));
    await user.click(await screen.findByRole("button", { name: "Add a Plex watchlist" }));
    apiMock.listConfigs.mockResolvedValue([WATCHLIST_DEF]);
    await user.click(await screen.findByRole("button", { name: "Add list" }));

    expect(await screen.findByText(/Reaper isn't signed in to Plex/)).toBeInTheDocument();
  });

  it("checks an edited list too, since an edit re-points what it reads", async () => {
    const user = userEvent.setup();
    seed([PLEX_DEF], []);
    apiMock.editList.mockResolvedValue({ ...PLEX_DEF, name: "Films worth keeping" });
    renderPanel();

    await user.click(await screen.findByRole("button", { name: "Edit Never Reap" }));
    await user.click(await screen.findByRole("button", { name: "Save" }));

    await waitFor(() => expect(apiMock.syncLists).toHaveBeenCalledWith({ list_id: 2 }));
  });

  it("re-scans after a save, so the queue stops showing fates from the old lists", async () => {
    // A membership check refreshes which titles a list holds. It does not rescore the queue,
    // so editing a used list can leave the queue still offering titles for deletion under the
    // old membership until the next scan. Saving triggers a scan for exactly this reason: a
    // list is part of the policy that lives outside the policy body itself.
    const user = userEvent.setup();
    seed([PLEX_DEF], []);
    apiMock.editList.mockResolvedValue({ ...PLEX_DEF, name: "Films worth keeping" });
    renderPanel();

    await user.click(await screen.findByRole("button", { name: "Edit Never Reap" }));
    await user.click(await screen.findByRole("button", { name: "Save" }));

    await waitFor(() => expect(apiMock.startScan).toHaveBeenCalled());
  });

  it("does not scan when a list is added, since it names no rule yet", async () => {
    // A hand-added list writes no keep rule yet, so no fate can have changed, and a
    // whole-library scan would do nothing useful. The membership check still runs, since that
    // is how the operator learns what is on the list.
    const user = userEvent.setup();
    seed([], []);
    apiMock.addList.mockResolvedValue({ ...WATCHLIST_DEF, policy_use: [] });
    apiMock.listConfigs.mockResolvedValue([{ ...WATCHLIST_DEF, policy_use: [] }]);
    renderPanel();

    await user.click(await screen.findByRole("button", { name: "Add a list" }));
    await user.click(await screen.findByRole("button", { name: "Add a Plex watchlist" }));
    await user.click(await screen.findByRole("button", { name: "Add list" }));

    await waitFor(() => expect(apiMock.syncLists).toHaveBeenCalled());
    expect(apiMock.startScan).not.toHaveBeenCalled();
  });

  it("re-scans after removing a list a rule named", async () => {
    // Removing a list that a rule uses removes the rule too, changing what is protected, and
    // leaves no row for a membership check to run against. PLEX_DEF is used here, so removing
    // it triggers a scan.
    const user = userEvent.setup();
    seed([PLEX_DEF], []);
    apiMock.removeList.mockResolvedValue(undefined);
    renderPanel();

    await user.click(await screen.findByRole("button", { name: "Edit Never Reap" }));
    await user.click(await screen.findByRole("button", { name: "Remove list…" }));
    await user.click(await screen.findByRole("button", { name: "Remove list" }));

    await waitFor(() => expect(apiMock.startScan).toHaveBeenCalled());
  });

  it("says so when Plex could not be reached, since no row can", async () => {
    // With no live Plex server, no collection provider gets built, so nothing syncs and no row
    // carries an error explaining the silence. Without this notice the screen would report a
    // successful check that actually skipped every Plex list.
    const user = userEvent.setup();
    seed([PLEX_DEF], []);
    apiMock.syncLists.mockResolvedValue({
      checked: 0,
      failed: 0,
      plex_error_reason: { k: "plexError", p: { error: "timed out" } },
    });
    renderPanel();

    await user.click(await screen.findByRole("button", { name: "Check now, Never Reap" }));
    expect(await screen.findByText(/couldn't reach Plex/)).toBeInTheDocument();
  });
});

describe("a tag list's counts", () => {
  // One definition, one row per *arr instance. The pills carry the combined count per tag;
  // the per-server split folds under the row, so four servers stay one row until asked.
  const radarr = tagRow("radarr-1-list3", {
    server: "Radarr",
    item_count: 8,
    tags: { "reaper-keep": 8 },
  });
  const sonarr = tagRow("sonarr-2-list3", {
    server: "Sonarr",
    item_count: 6,
    tags: { "reaper-keep": 4, "keep-forever": 2 },
  });

  it("sums each tag's count across servers into one pill", async () => {
    seed([TAG_DEF], [radarr, sonarr]);
    renderPanel();

    expect(await screen.findByText("Titles you've tagged")).toBeInTheDocument();
    const pills = [...document.querySelectorAll(".tag-pill")];
    // The space must be in the TEXT, not just a flex gap. Adjacent flex items with no text
    // space between them would read and copy as "reaper-keep12".
    expect(pills.map((p) => p.textContent)).toEqual(["reaper-keep 12", "keep-forever 2"]);
    expect(screen.getByText(/Across 2 servers\./)).toBeInTheDocument();
    expect(screen.getByText(/14 titles on it\./)).toBeInTheDocument();
  });

  it("folds the per-server counts into a matrix: tags down, servers across, totals both ways", async () => {
    seed([TAG_DEF], [radarr, sonarr]);
    renderPanel();

    expect(await screen.findByText("Counts by server")).toBeInTheDocument();
    const table = document.querySelector(".tag-matrix")!;
    const rowOf = (tr: Element) => [...tr.querySelectorAll("th, td")].map((c) => c.textContent);
    // Servers across the top, the Total column last.
    expect(rowOf(table.querySelector("thead tr")!)).toEqual(["Tag", "Radarr", "Sonarr", "Total"]);
    // A tag reads across its row; a dash is a server that does not carry it, its Total sums the
    // servers shown.
    expect([...table.querySelectorAll("tbody tr")].map(rowOf)).toEqual([
      ["reaper-keep", "8", "4", "12"],
      ["keep-forever", "—", "2", "2"],
    ]);
    // The footer totals each server's column, and the corner is the grand total.
    expect(rowOf(table.querySelector("tfoot tr")!)).toEqual(["Total", "8", "6", "14"]);
  });

  it("shows a bare pill for a tag no check has counted yet, never a zero", async () => {
    // A row synced before this screen existed has `tags: null`, meaning unknown. Showing zero
    // would claim a check found nothing, which no check actually said.
    seed([TAG_DEF], [tagRow("radarr-1-list3")]);
    renderPanel();

    expect(await screen.findByText("Titles you've tagged")).toBeInTheDocument();
    const pills = [...document.querySelectorAll(".tag-pill")];
    // A trailing space and no count: nothing has been counted, so the pill is bare.
    expect(pills.map((p) => p.textContent?.trim())).toEqual(["reaper-keep", "keep-forever"]);
    expect(screen.queryByText("Counts by server")).not.toBeInTheDocument();
  });

  it("drops a server with nothing to say about these tags from the fold-out", async () => {
    // A stats body from before per-tag counts existed, or for tags since renamed, can carry a
    // server name with an empty counts object. Rendering it would put a bare instance name
    // beside an empty column, which reads as a broken row.
    seed([TAG_DEF], [radarr, tagRow("sonarr-2-list3", { server: "Sonarr", tags: {} })]);
    renderPanel();

    expect(await screen.findByText("Counts by server")).toBeInTheDocument();
    const cols = [...document.querySelectorAll(".tag-matrix thead th")].map((t) => t.textContent);
    // Sonarr had an empty counts object, so it is not a column: Tag, the one real server, Total.
    expect(cols).toEqual(["Tag", "Radarr", "Total"]);
  });

  it("says titles need every tag only when the list matches ALL of them", async () => {
    seed([{ ...TAG_DEF, config: { tags: ["reaper-keep"], match: "all" } }], []);
    renderPanel();

    expect(await screen.findByText(/Titles need every tag\./)).toBeInTheDocument();
  });

  it("does not say it for an ANY list, the wider net", async () => {
    seed([TAG_DEF], []);
    renderPanel();

    expect(await screen.findByText("Titles you've tagged")).toBeInTheDocument();
    expect(screen.queryByText(/Titles need every tag/)).not.toBeInTheDocument();
  });
});

/** A stored row no definition owns: an upgrade re-homes it on its first successful check.
 *  It is also the only button left that checks EVERY list, having no id to check by. */
const ORPHAN_ROW: ProtectionList = {
  slug: "plex-collection-never-reap",
  name: 'Plex collection: "Never Reap"',
  source: "plex_collection",
  state: "working",
  item_count: 12,
  last_checked_at: new Date(Date.now() - 60 * 60_000).toISOString(),
  error: null,
  list_id: null,
  tags: null,
  server: null,
  media_types: ["movie"],
};

describe("a list stored before the registry existed", () => {
  // A stored list gets re-homed under a slug carrying its definition's id on its first
  // successful check. Until then, the old row has no definition to render from, but it is
  // still protecting titles, so hiding it would make this screen lie by omission about the
  // very thing it exists to show.
  it("still shows what it is protecting, and that the next check re-homes it", async () => {
    seed([], [ORPHAN_ROW]);
    renderPanel();

    expect(await screen.findByText('Plex collection: "Never Reap"')).toBeInTheDocument();
    // An orphan row has no definition to hold a policy_use, so it defaults to in use and shows
    // its live count. Hiding a row that still holds titles is the exact lie this screen exists
    // to prevent.
    expect(screen.getByText(/12 titles on it\./)).toBeInTheDocument();
    expect(
      screen.getByText(/Your next check moves it onto a list you can edit\./),
    ).toBeInTheDocument();
  });

  it("offers no Edit, having nothing to edit, but can still be checked", async () => {
    seed([], [ORPHAN_ROW]);
    renderPanel();

    expect(await screen.findByText('Plex collection: "Never Reap"')).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Edit / })).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: 'Check now, Plex collection: "Never Reap"' }),
    ).toBeInTheDocument();
  });
});
