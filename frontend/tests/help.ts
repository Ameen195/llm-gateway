import { type Locator, type Page } from "@playwright/test";

export const PAGES = {
  Overview: "/",
  Requests: "/requests",
  Evaluations: "/evaluations",
  Settings: "/settings",
  Playground: "/playground",
};

/** Everything that went wrong in the browser, blocked scripts and styles included. */
export function problemsOf(page: Page): string[] {
  const problems: string[] = [];
  page.on("console", (message) => {
    if (["error", "warning"].includes(message.type())) problems.push(message.text());
  });
  page.on("pageerror", (error) => problems.push(String(error)));
  return problems;
}

/** Labels that a line of the drawing runs through. It walks along each line, a few pixels at a time. */
export function crossedLabelsIn(drawing: Locator): Promise<string[]> {
  return drawing.evaluate((map) => {
    const labels = [...map.querySelectorAll("text")].map((text) => ({
      text: text.textContent,
      box: text.getBoundingClientRect(),
    }));
    const crossed = new Set<string>();
    for (const line of map.querySelectorAll<SVGPathElement>("path.strand")) {
      const matrix = line.getScreenCTM()!;
      const half = (Number(line.getAttribute("stroke-width")) / 2) * matrix.a;
      // Not at its two ends, where a thick line would seem to reach beyond them.
      const end = Number(line.getAttribute("stroke-width")) / 2;
      for (let at = end; at <= line.getTotalLength() - end; at += 3) {
        const { x, y } = line.getPointAtLength(at).matrixTransform(matrix);
        for (const { text, box } of labels) {
          const near = Math.max(box.left - x, x - box.right, box.top + 4 - y, y - box.bottom + 4);
          if (near < half) crossed.add(`${text} on ${line.getAttribute("class")}`);
        }
      }
    }
    return [...crossed];
  });
}

/** Labels of a drawing that cover each other, or stick out of it. */
export function clashesIn(drawing: Locator): Promise<string[]> {
  return drawing.evaluate((map) => {
    const labels = [...map.querySelectorAll("text")].map((text) => ({
      text: text.textContent,
      box: text.getBoundingClientRect(),
    }));
    const edge = map.getBoundingClientRect();
    return labels.flatMap(({ text, box }, index) => [
      ...(box.left < edge.left - 1 || box.right > edge.right + 1 ? [`${text} is cut off`] : []),
      ...labels
        .slice(index + 1)
        .filter(
          (other) =>
            box.left < other.box.right &&
            other.box.left < box.right &&
            box.top + 3 < other.box.bottom &&
            other.box.top + 3 < box.bottom,
        )
        .map((other) => `${text} / ${other.text}`),
    ]);
  });
}

/** Lines of different colours whose middles cross. Where one starts on another one does not count. */
export function crossingsIn(drawing: Locator): Promise<string[]> {
  return drawing.evaluate((map) => {
    type Piece = { line: string; from: number[]; to: number[] };
    const pieces = [...map.querySelectorAll<SVGPathElement>("path.strand")].flatMap((path): Piece[] => {
      const points = path.getAttribute("d")!.slice(1).split("L").map((point) => point.split(" ").map(Number));
      return points.slice(1).map((to, at) => ({ line: path.dataset.line!, from: points[at]!, to }));
    });
    const side = (a: number[], b: number[], c: number[]) =>
      Math.sign((b[0]! - a[0]!) * (c[1]! - a[1]!) - (b[1]! - a[1]!) * (c[0]! - a[0]!));
    const found = new Set<string>();
    for (const [at, a] of pieces.entries()) {
      for (const b of pieces.slice(at + 1)) {
        if (a.line === b.line) continue;
        const cross =
          side(a.from, a.to, b.from) * side(a.from, a.to, b.to) < 0 && side(b.from, b.to, a.from) * side(b.from, b.to, a.to) < 0;
        if (cross) found.add([a.line, b.line].sort().join(" x "));
      }
    }
    return [...found];
  });
}
