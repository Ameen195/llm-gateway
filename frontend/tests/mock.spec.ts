import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { type Model, replyOf, tokensOf } from "../src/lib/mock";

// Made by the real mock. A backend test checks that they are still what it says.
const { replies } = JSON.parse(readFileSync("tests/mock-replies.json", "utf8")) as {
  replies: { model: Model; instructions: string; question: string; reply: string; output_tokens: number }[];
};

test("the browser's copy of the mock says the same as the real one", ({ isMobile }) => {
  test.skip(isMobile, "This needs no browser, so once is enough.");
  expect(replies.length).toBeGreaterThan(30);
  for (const { model, instructions, question, reply, output_tokens } of replies) {
    expect(replyOf(model, instructions, question), `${model}: ${question}`).toBe(reply);
    expect(tokensOf(reply)).toBe(output_tokens);
  }
});
