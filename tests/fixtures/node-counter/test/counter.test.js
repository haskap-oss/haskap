import { test } from "node:test";
import assert from "node:assert/strict";
import { next } from "../src/counter.js";

test("next returns a number", () => {
  assert.equal(typeof next(0), "number");
});
