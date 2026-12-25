import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const createChoices = createRequire(import.meta.url)("./choices.js");

const settled = () => new Promise((resolve) => setTimeout(resolve, 0));

function load(kept = null) {
  const page = { kept, sent: [], drawn: 0, gone: new Set() };
  page.choices = createChoices({
    send: (text) => new Promise((resolve, reject) => page.sent.push({ text, resolve, reject: (m) => reject(new Error(m)) })),
    keep: (state) => { page.kept = structuredClone(state); },
    changed: () => { page.drawn++; },
    offered: (question, option) => !page.gone.has(question) && !page.gone.has(`${question}/${option}`),
  });
  if (kept) page.choices.recall(structuredClone(kept));
  return page;
}

test("a pick sends nothing, a second one replaces it, and the same one again clears it", () => {
  const { choices, sent } = load();
  choices.pick("DB?", "Postgres");
  choices.pick("DB?", "SQLite");
  assert.deepEqual([choices.isPicked("DB?", "Postgres"), choices.isPicked("DB?", "SQLite"), choices.count], [false, true, 1]);
  choices.pick("DB?", "SQLite");
  assert.deepEqual([choices.isPicked("DB?", "SQLite"), choices.count, sent.length], [false, 0, 0]);
});

test("a question that takes several keeps each pick until it is clicked again", () => {
  const { choices } = load();
  for (const option of ["a", "b", "c", "b"]) choices.pickAmongSeveral("Which?", option);
  assert.deepEqual(["a", "b", "c"].map((o) => choices.isPicked("Which?", o)), [true, false, true]);
});

test("Send names every question and its picks in one request, and nothing goes without a pick", () => {
  const { choices, sent } = load();
  choices.submit();
  assert.equal(sent.length, 0);
  assert.equal(choices.locked, false);
  choices.pick("DB?", "Postgres");
  choices.pickAmongSeveral("Which?", "a");
  choices.pickAmongSeveral("Which?", "b");
  choices.submit();
  assert.deepEqual(sent.map((s) => s.text), ["My choices:\n- DB? → Postgres\n- Which? → a; b"]);
});

test("a pick whose question left the page is not counted or sent", () => {
  const { choices, sent, gone } = load();
  choices.pick("Merge 1?", "yes");
  choices.pick("Merge 2?", "no");
  gone.add("Merge 1?");
  assert.equal(choices.count, 1);
  choices.submit();
  assert.deepEqual(sent.map((s) => s.text), ["My choices:\n- Merge 2? → no"]);
});

test("with every picked question gone from the page, Send sends nothing and does not lock", () => {
  const { choices, sent, gone } = load();
  choices.pick("Merge 1?", "yes");
  gone.add("Merge 1?");
  choices.submit();
  assert.deepEqual([choices.locked, sent.length], [false, 0]);
});

test("a pick is sent again once its question is back on the page", () => {
  const { choices, sent, gone } = load();
  choices.pick("Merge 1?", "yes");
  gone.add("Merge 1?");
  assert.equal(choices.count, 0);
  gone.delete("Merge 1?");
  choices.submit();
  assert.deepEqual(sent.map((s) => s.text), ["My choices:\n- Merge 1? → yes"]);
});

test("an option that left its question is not sent with the ones that stayed", () => {
  const { choices, sent, gone } = load();
  choices.pickAmongSeveral("Which?", "a");
  choices.pickAmongSeveral("Which?", "b");
  gone.add("Which?/a");
  choices.submit();
  assert.deepEqual(sent.map((s) => s.text), ["My choices:\n- Which? → b"]);
});

test("Send locks picks and Send, and the reply does not lift that", async () => {
  const { choices, sent } = load();
  choices.pick("DB?", "Postgres");
  choices.submit();
  choices.submit();
  choices.pick("DB?", "SQLite");
  sent[0].resolve("Done.");
  await settled();
  choices.submit();
  choices.pick("DB?", "SQLite");
  assert.deepEqual([choices.locked, choices.isPicked("DB?", "Postgres"), sent.length], [true, true, 1]);
});

test("a refused send lifts the lock, redraws, and keeps the picks to send again", async () => {
  const page = load();
  page.choices.pick("DB?", "Postgres");
  page.choices.submit();
  const drawn = page.drawn;
  page.sent[0].reject("not sent: this page already has a request waiting");
  await settled();
  assert.deepEqual([page.choices.locked, page.choices.isPicked("DB?", "Postgres"), page.drawn], [false, true, drawn + 1]);
  assert.equal(page.kept.sent, false);
  page.choices.submit();
  assert.equal(page.sent[1].text, page.sent[0].text);
});

test("an interrupted send stays locked, since the agent may have the picks", async () => {
  const { choices, sent } = load();
  choices.pick("DB?", "Postgres");
  choices.submit();
  sent[0].reject("interrupted");
  await settled();
  assert.equal(choices.locked, true);
});

test("picks come back after a reload once the page shows their options", () => {
  const first = load();
  first.choices.pick("DB?", "Postgres");
  first.choices.pickAmongSeveral("Which?", "a");
  first.choices.pickAmongSeveral("Which?", "b");
  const { choices, sent } = load(first.kept);
  assert.equal(choices.count, 0);
  choices.shown("DB?", "SQLite");
  choices.shown("DB?", "Postgres");
  choices.shown("Which?", "a");
  choices.shown("Which?", "b");
  choices.submit();
  assert.deepEqual(sent.map((s) => s.text), ["My choices:\n- DB? → Postgres\n- Which? → a; b"]);
});

test("a pick the page has not shown yet survives another reload and other picks", () => {
  const first = load();
  first.choices.pick("In another view?", "yes");
  const second = load(first.kept);
  second.choices.pick("DB?", "Postgres");
  const third = load(second.kept);
  third.choices.shown("In another view?", "yes");
  assert.equal(third.choices.isPicked("In another view?", "yes"), true);
});

test("a new pick replaces the one recalled for that question", () => {
  const first = load();
  first.choices.pick("DB?", "Postgres");
  const { choices } = load(first.kept);
  choices.pick("DB?", "SQLite");
  choices.shown("DB?", "Postgres");
  assert.deepEqual([choices.isPicked("DB?", "Postgres"), choices.isPicked("DB?", "SQLite")], [false, true]);
});

test("the update after Send unlocks, drops what it decided, and keeps what it left open", () => {
  const first = load();
  first.choices.pick("DB?", "Postgres");
  first.choices.pick("Host?", "Fly");
  first.choices.submit();
  assert.equal(first.kept.sent, true);
  const update = load(first.kept);
  const { choices } = update;
  choices.decided("DB?");
  choices.shown("DB?", "Postgres");
  choices.shown("Host?", "Fly");
  assert.deepEqual([choices.locked, choices.isPicked("DB?", "Postgres"), choices.isPicked("Host?", "Fly")], [false, false, true]);

  const next = load(update.kept);
  next.choices.shown("Host?", "Fly");
  assert.equal(next.choices.isPicked("Host?", "Fly"), true);
});

test("a sent pick whose question is gone after the update does not return when it is asked again later", () => {
  const first = load();
  first.choices.pick("Merge?", "yes");
  first.choices.submit();
  const update = load(first.kept);
  update.choices.save();
  const later = load(update.kept);
  later.choices.shown("Merge?", "yes");
  assert.equal(later.choices.count, 0);
});

test("a question decided while it is picked loses its pick", () => {
  const page = load();
  page.choices.pick("DB?", "Postgres");
  page.choices.decided("DB?");
  assert.equal(page.choices.count, 0);
  assert.deepEqual(page.kept.picks, []);
});

test("a pick the page shows only while Send is locked is not marked", () => {
  const first = load();
  first.choices.pick("In another view?", "yes");
  const second = load(first.kept);
  second.choices.pick("DB?", "Postgres");
  second.choices.submit();
  second.choices.shown("In another view?", "yes");
  assert.equal(second.choices.isPicked("In another view?", "yes"), false);
});

test("a pick made before the kept ones arrive is not replaced by them", () => {
  const { choices } = load();
  choices.pick("DB?", "SQLite");
  choices.recall({ picks: [["DB?", ["Postgres"]]], sent: false });
  choices.shown("DB?", "Postgres");
  assert.deepEqual([choices.isPicked("DB?", "Postgres"), choices.isPicked("DB?", "SQLite")], [false, true]);
});
