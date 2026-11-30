import { describe, expect, it } from "vitest";
import snapshotJson from "../__snapshots__/plugin-api.json";
import { readyStore } from "../test/helpers";
import { createLq, createPluginRegistry, SLOT_PARTS } from "./api";

// A plain JSON comparison on purpose (not toMatchSnapshot), so `vitest -u` cannot rewrite it.
const snapshot: { version: string; parts: string[]; lq: string[] } = snapshotJson;

describe("plugin API surface", () => {
  it("matches the committed snapshot", () => {
    const lq = createLq(readyStore(), createPluginRegistry());
    const current = { version: lq.version, parts: [...SLOT_PARTS], lq: Object.keys(lq).sort() };
    const surfaceMatches = JSON.stringify([current.parts, current.lq]) === JSON.stringify([snapshot.parts, snapshot.lq]);
    if (!surfaceMatches && current.version === snapshot.version) {
      throw new Error(
        `The plugin API (SLOT_PARTS or the keys of lq) changed but lq.version is still ${current.version}. ` +
          "Bump lq.version (it is STYLE_CONTRACT_VERSION in src/parts.ts: major for a removal or rename, minor for an " +
          "addition) and update src/__snapshots__/plugin-api.json and src/__snapshots__/contract.json by hand.",
      );
    }
    expect(current.version, "update version in src/__snapshots__/plugin-api.json to match lq.version").toBe(snapshot.version);
    expect(current.parts).toEqual(snapshot.parts);
    expect(current.lq).toEqual(snapshot.lq);
  });
});
