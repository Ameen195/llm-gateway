import type { components } from "./api-types";

export type Comparison = components["schemas"]["Comparison"];
export type ComparedCase = components["schemas"]["ComparedCase"];
export type RunSummary = components["schemas"]["RunSummary"];

export type Change = "worse" | "better" | "same" | "unknown";

export function changeOf({ old, new: now }: ComparedCase): Change {
  if (old.passed === null || now.passed === null) return "unknown";
  if (old.passed === now.passed) return "same";
  return now.passed ? "better" : "worse";
}

export interface DiffLine {
  text: string;
  kind: "same" | "removed" | "added";
}

/** Which lines were removed and added. The longest common part stays, as in any diff. */
export function diffOf(before: string, after: string): DiffLine[] {
  const a = before.split("\n");
  const b = after.split("\n");
  // common[i][j]: how many lines a[i..] and b[j..] have in common, in order.
  const common = Array.from({ length: a.length + 1 }, () => new Array<number>(b.length + 1).fill(0));
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      common[i]![j] =
        a[i] === b[j] ? common[i + 1]![j + 1]! + 1 : Math.max(common[i + 1]![j]!, common[i]![j + 1]!);
    }
  }
  const lines: DiffLine[] = [];
  let [i, j] = [0, 0];
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) {
      lines.push({ text: a[i]!, kind: "same" });
      i++;
      j++;
    } else if (j >= b.length || (i < a.length && common[i + 1]![j]! >= common[i]![j + 1]!)) {
      lines.push({ text: a[i++]!, kind: "removed" });
    } else {
      lines.push({ text: b[j++]!, kind: "added" });
    }
  }
  return lines;
}
