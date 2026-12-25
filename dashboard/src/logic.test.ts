import { describe, expect, it } from "vitest";
import { change, count, diff, filterResults, money, words } from "./logic";
import type { Result } from "./types";

const result = (name: string, passed: boolean, output = ""): Result => ({
  case: name,
  repeat: 1,
  output,
  error: "",
  passed,
  checks: [],
  latency_ms: 1,
  input_tokens: 1,
  output_tokens: 1,
  cost: null,
});

describe("diff", () => {
  it("marks only what changed", () => {
    expect(diff(["a", "b", "c"], ["a", "x", "c"]).map((p) => `${p.kind}:${p.text}`)).toEqual([
      "same:a",
      "removed:b",
      "added:x",
      "same:c",
    ]);
  });
  it("rebuilds both sides exactly", () => {
    const a = words("the quick  brown fox\njumps over");
    const b = words("a quick brown fox jumps\nover it");
    const parts = diff(a, b);
    const side = (skip: string) =>
      parts
        .filter((p) => p.kind !== skip)
        .map((p) => p.text)
        .join("");
    expect(side("added")).toBe(a.join(""));
    expect(side("removed")).toBe(b.join(""));
  });
  it("handles empty and oversized input", () => {
    expect(diff([], [])).toEqual([]);
    expect(diff(["a", "b"], ["b"], 1).map((p) => p.kind)).toEqual(["removed", "removed", "added"]);
  });
});

describe("filterResults", () => {
  const rows = [result("alpha", true, "Yes"), result("beta", false, "no"), result("gamma", false, "YES")];
  it("combines state and search", () => {
    expect(filterResults(rows, { show: "failed", search: "" }).map((r) => r.case)).toEqual(["beta", "gamma"]);
    expect(filterResults(rows, { show: "all", search: " yes " }).map((r) => r.case)).toEqual(["alpha", "gamma"]);
    expect(filterResults(rows, { show: "passed", search: "beta" })).toEqual([]);
  });
});

it("never shows an unknown value as zero", () => {
  expect([count(null), change(null), money(null)]).toEqual(["unknown", "unknown", "unknown"]);
  expect([count(1234.4, " ms"), change(0.125), money(0.0000125)]).toEqual(["1,234 ms", "+12.5%", "0.000013"]);
});
