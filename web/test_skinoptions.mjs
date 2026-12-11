import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const { optionTitle, nextChoice, optionForKey } = createRequire(import.meta.url)("./skinoptions.js");

test("an option with a key names the key without its Key prefix", () => assert.equal(optionTitle({ label: "Background", key: "KeyB" }), "Background (B)"));
test("an option without a key is titled by its label alone", () => assert.equal(optionTitle({ label: "Glow" }), "Glow"));
test("the next choice follows the current one", () => assert.equal(nextChoice(["nebula", "hud", "eye"], "nebula"), "hud"));
test("the last choice wraps round to the first", () => assert.equal(nextChoice(["nebula", "hud", "eye"], "eye"), "nebula"));
test("the option whose key was pressed is found by its name", () => assert.equal(optionForKey({ glow: { key: "KeyG" }, background: { key: "KeyB" } }, "KeyB"), "background"));
test("a key no option claims finds none", () => assert.equal(optionForKey({ background: { key: "KeyB" } }, "KeyX"), undefined));
test("a skin with no options finds none", () => assert.equal(optionForKey(undefined, "KeyB"), undefined));
