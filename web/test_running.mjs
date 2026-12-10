import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const { taskAge } = createRequire(import.meta.url)("./running.js");

const START = "2026-12-10T08:00:00Z";
const after = (seconds) => Date.parse(START) + seconds * 1000;

test("an age under a minute is in seconds", () => assert.equal(taskAge(START, after(59)), "59s"));
test("an age under an hour is in minutes and seconds", () => assert.equal(taskAge(START, after(3599)), "59m 59s"));
test("an age of an hour or more is in hours and minutes", () => assert.equal(taskAge(START, after(3 * 3600 + 7 * 60 + 5)), "3h 7m"));
test("a start in the future reads as no time at all", () => assert.equal(taskAge(START, after(-30)), "0s"));
