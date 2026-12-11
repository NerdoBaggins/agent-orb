import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const { withActive } = createRequire(import.meta.url)("./pickers.js");

test("an active name already listed keeps the list as it is", () => assert.deepEqual(withActive(["neb", "pulse"], "pulse"), ["neb", "pulse"]));
test("an active name missing from the list is added at its end", () => assert.deepEqual(withActive(["neb"], "mine"), ["neb", "mine"]));
test("an empty list holds just the active name", () => assert.deepEqual(withActive([], "neb"), ["neb"]));
