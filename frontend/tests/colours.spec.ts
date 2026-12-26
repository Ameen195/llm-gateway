import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";

// Every line of the map must be told apart from every other one, by everybody. The distances are
// 100 times those in OKLab, and colour blindness is simulated as by Machado and others in 2009.

type Rgb = [number, number, number];

const css = readFileSync("src/app/globals.css", "utf8");
const pairOf = (name: string) => css.match(new RegExp(`--${name}: light-dark\\((#\\w{6}), (#\\w{6})\\)`))!.slice(1) as [string, string];
const LINES = ["gemini", "groq", "mock", "other", "backup", "cache", "failed"];

const BLIND: Record<string, number[][]> = {
  "red-blind": [[0.152286, 1.052583, -0.204868], [0.114503, 0.786281, 0.099216], [-0.003882, -0.048116, 1.051998]],
  "green-blind": [[0.367322, 0.860646, -0.227968], [0.280085, 0.672501, 0.047413], [-0.01182, 0.04294, 0.968881]],
  "blue-blind": [[1.255528, -0.076749, -0.178779], [-0.078411, 0.930809, 0.147602], [0.004733, 0.691367, 0.3039]],
};

const linear = (hex: string) =>
  [1, 3, 5].map((at) => {
    const value = Number.parseInt(hex.slice(at, at + 2), 16) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  }) as Rgb;
const seenBy = (who: string, colour: Rgb) =>
  BLIND[who]!.map((row) => Math.min(1, Math.max(0, row[0]! * colour[0] + row[1]! * colour[1] + row[2]! * colour[2]))) as Rgb;
function lab([r, g, b]: Rgb): Rgb {
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  return [
    0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
  ];
}
const apart = (a: Rgb, b: Rgb) => 100 * Math.hypot(...lab(a).map((value, at) => value - lab(b)[at]!));
const light = ([r, g, b]: Rgb) => 0.2126 * r + 0.7152 * g + 0.0722 * b;
const contrast = (a: Rgb, b: Rgb) => (Math.max(light(a), light(b)) + 0.05) / (Math.min(light(a), light(b)) + 0.05);

for (const [mode, theme] of ["light", "dark"].entries()) {
  test(`every pair of lines can be told apart in ${theme} mode`, () => {
    const colours = LINES.map((name) => [name, linear(pairOf(name)[mode]!)] as const);
    const alike: string[] = [];
    for (const [at, [name, colour]] of colours.entries()) {
      for (const [other, second] of colours.slice(at + 1)) {
        if (apart(colour, second) < 15) alike.push(`${name} and ${other}`);
        for (const who of Object.keys(BLIND)) {
          if (apart(seenBy(who, colour), seenBy(who, second)) < 8) alike.push(`${name} and ${other}, ${who}`);
        }
      }
    }
    expect(alike).toEqual([]);
  });

  test(`lines and the edges of controls stand out from the page in ${theme} mode`, () => {
    for (const ground of ["paper", "land"]) {
      const behind = linear(pairOf(ground)[mode]!);
      for (const name of [...LINES, "control"]) {
        expect(contrast(linear(pairOf(name)[mode]!), behind), `${name} on ${ground}`).toBeGreaterThanOrEqual(3);
      }
    }
  });
}

test("the colours that were too much alike would fail this test", () => {
  expect(apart(linear("#2bbfd6"), linear("#93a8b6"))).toBeLessThan(15);
  expect(apart(linear("#12a383"), linear("#2bbfd6"))).toBeLessThan(15);
});
