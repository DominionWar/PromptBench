import type { Result } from "./types";

export type Part = { kind: "same" | "removed" | "added"; text: string };

/** Longest-common-subsequence diff. Very long inputs are shown as fully replaced instead of freezing the page. */
export function diff(a: string[], b: string[], limit = 4_000_000): Part[] {
  if (a.length * b.length > limit) {
    return [
      ...a.map((text) => ({ kind: "removed" as const, text })),
      ...b.map((text) => ({ kind: "added" as const, text })),
    ];
  }
  const width = b.length + 1;
  const table = new Uint32Array((a.length + 1) * width);
  const at = (i: number, j: number) => table[i * width + j] ?? 0;
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      table[i * width + j] = a[i] === b[j] ? at(i + 1, j + 1) + 1 : Math.max(at(i + 1, j), at(i, j + 1));
    }
  }
  const parts: Part[] = [];
  let i = 0;
  let j = 0;
  while (i < a.length || j < b.length) {
    const left = a[i];
    const right = b[j];
    if (left !== undefined && left === right) {
      parts.push({ kind: "same", text: left });
      i++;
      j++;
    } else if (left !== undefined && (right === undefined || at(i + 1, j) >= at(i, j + 1))) {
      parts.push({ kind: "removed", text: left });
      i++;
    } else if (right !== undefined) {
      parts.push({ kind: "added", text: right });
      j++;
    }
  }
  return parts;
}

export const words = (text: string): string[] => text.match(/\s+|[^\s]+/g) ?? [];

export interface Filter {
  show: "all" | "failed" | "passed";
  search: string;
}

export function filterResults(results: Result[], { show, search }: Filter): Result[] {
  const needle = search.trim().toLowerCase();
  return results.filter(
    (r) =>
      (show === "all" || r.passed === (show === "passed")) &&
      (!needle || r.case.toLowerCase().includes(needle) || r.output.toLowerCase().includes(needle)),
  );
}

export const count = (value: number | null, unit = ""): string =>
  value === null ? "unknown" : `${Math.round(value).toLocaleString("en")}${unit}`;
export const percent = (value: number): string => `${(value * 100).toFixed(1)}%`;
export const change = (value: number | null): string =>
  value === null ? "unknown" : `${value > 0 ? "+" : ""}${(value * 100).toFixed(1)}%`;
export const money = (value: number | null): string =>
  value === null ? "unknown" : value.toLocaleString("en", { maximumFractionDigits: 6 });
