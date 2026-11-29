import { render, screen } from "@testing-library/react";
import { Profiler } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { bootPrefs, forgetPrefs, PREFS_KEY, USER_CSS_ID } from "./state/appearance";
import { createAppStore } from "./state/store";
import { defaultConfig, fakeApi } from "./test/helpers";

vi.mock("./fonts", () => ({ loadThemeFonts: vi.fn(async () => {}) }));

afterEach(() => forgetPrefs());

describe("prefs belong to the signed-in user (M1)", () => {
  it("the commit that first shows the chat already has no other user's CSS (not left to an effect after paint)", async () => {
    localStorage.setItem(
      PREFS_KEY,
      JSON.stringify({ userId: "other", prefs: { css: "a { color: red }" }, gates: { allow_user_prefs: true, allow_user_css: true, lock_tokens: [] } }),
    );
    bootPrefs(); // first paint, before the user is known (shown on the boot screen: accepted, M7)
    const api = fakeApi(defaultConfig()); // signs in as "u"
    // A Profiler's onRender runs in the commit, after the layout effects of everything inside
    // it and before any passive effect: what the page holds then is what the frame paints.
    const atCommit: (string | null)[] = [];
    const onRender = () => {
      if (document.querySelector("form")) atCommit.push(document.getElementById(USER_CSS_ID)?.textContent ?? null);
    };
    render(
      <Profiler id="app" onRender={onRender}>
        <App store={createAppStore(api, { pageQuery: () => ({}) })} api={api} />
      </Profiler>,
    );
    await screen.findByRole("form", { name: /message/i });
    expect(atCommit.length).toBeGreaterThan(0);
    expect(atCommit[0]).toBeNull();
    expect(document.getElementById(USER_CSS_ID)).toBeNull();
  });
});
