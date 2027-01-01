// Issue #112 slice 8c pure helpers (server-tool UI logic).
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const Core = require("../../src/groundtruth/api/static/pdf-tools-core.js");

test("validateNewPassword accepts a matching password", () => {
  assert.equal(Core.validateNewPassword("secret123", "secret123"), null);
});

test("validateNewPassword rejects empty, short, long, mismatched", () => {
  assert.match(Core.validateNewPassword("", ""), /Type a new password/);
  assert.match(Core.validateNewPassword("abc", "abc"), /at least 4/);
  assert.match(Core.validateNewPassword("x".repeat(129), "x".repeat(129)), /too long/);
  assert.match(Core.validateNewPassword("secret123", "secret124"), /do not match/);
});

test("compressSummary is honest about savings", () => {
  assert.match(Core.compressSummary(1000, 400), /60% smaller/);
  assert.match(Core.compressSummary(1000, 1000), /No saving/);
  assert.match(Core.compressSummary(1000, 1200), /No saving/);
  assert.equal(Core.compressSummary(0, 0), "");
});
