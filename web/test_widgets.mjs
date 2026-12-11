import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const { MIN_WIDTH, MIN_HEIGHT, CORNER_INSET, SCALE_FLOOR, referenceOf, paneScale, scaledSize, scaledPlace, clampPlace, cornerPlace, toPixels, fromPixels, resizedFromEdge, edgeAction, MENU_CORNER, stopAtCorner, LABEL_GAP, labelPlace } = createRequire(import.meta.url)("./widgets.js");

const pane = { width: 400, height: 200 };

test("a widget dragged past the right or bottom edge stops at it", () => {
  const place = clampPlace({ x: 0.95, y: 0.9, width: 100, height: 50 }, pane);
  assert.deepEqual(place, { x: 0.75, y: 0.75, width: 100, height: 50 });
});

test("a widget dragged past the left or top edge stops at it", () => {
  assert.deepEqual(clampPlace({ x: -0.2, y: -1, width: 100, height: 50 }, pane), { x: 0, y: 0, width: 100, height: 50 });
});

test("a widget is never smaller than the minimum nor larger than the pane", () => {
  const tiny = clampPlace({ x: 0, y: 0, width: 1, height: 1 }, pane);
  assert.deepEqual([tiny.width, tiny.height], [MIN_WIDTH, MIN_HEIGHT]);
  const huge = clampPlace({ x: 0.5, y: 0.5, width: 9000, height: 9000 }, pane);
  assert.deepEqual(huge, { x: 0, y: MENU_CORNER.height / 200, width: 400, height: 200 - MENU_CORNER.height });
});

test("a pane with no size leaves the place alone, so a hidden pane does not pile every widget at the origin", () => {
  const place = { x: 0.3, y: 0.4, width: 100, height: 50 };
  assert.deepEqual(clampPlace(place, { width: 0, height: 0 }), place);
});

test("each corner puts the widget inset from that corner", () => {
  const size = { width: 100, height: 50 };
  assert.deepEqual(cornerPlace("top-left", size, pane), { x: CORNER_INSET / 400, y: CORNER_INSET / 200, width: 100, height: 50 });
  assert.deepEqual(cornerPlace("bottom-right", size, pane), { x: (400 - 112) / 400, y: (200 - 62) / 200, width: 100, height: 50 });
  assert.equal(cornerPlace("top-right", size, pane).x, (400 - 112) / 400);
  assert.equal(cornerPlace("bottom-left", size, pane).x, CORNER_INSET / 400);
});

test("a corner has no place yet in a pane with no size, rather than one at infinity", () => {
  assert.equal(cornerPlace("top-left", { width: 100, height: 50 }, { width: 0, height: 0 }), null);
  assert.equal(cornerPlace("bottom-right", { width: 100, height: 50 }, { width: 0, height: 0 }), null);
});

test("a corner place in a pane too small for the inset still lands inside the pane", () => {
  const place = cornerPlace("bottom-right", { width: 100, height: 50 }, { width: 60, height: 30 });
  assert.deepEqual(place, { x: 0, y: 0, width: 60, height: 30 });
});

test("pixels and fractions round-trip", () => {
  const place = { x: 0.25, y: 0.5, width: 100, height: 50 };
  assert.deepEqual(toPixels(place, pane), { left: 100, top: 100, width: 100, height: 50 });
  assert.deepEqual(fromPixels(toPixels(place, pane), pane), place);
});

test("a place read back from pixels is rounded, so the saved file holds whole pixels and short fractions", () => {
  assert.deepEqual(fromPixels({ left: 100.4, top: 33.333333, width: 170.49, height: 45.5 }, pane), { x: 0.251, y: 0.1667, width: 170, height: 46 });
});

test("a place names the pane it was made in only when both sides are positive numbers", () => {
  assert.deepEqual(referenceOf({ x: 0, y: 0, width: 1, height: 1, pane_width: 800, pane_height: 400 }), { width: 800, height: 400 });
  assert.equal(referenceOf({ x: 0, y: 0, width: 1, height: 1 }), null);
  assert.equal(referenceOf({ pane_width: 800 }), null);
  assert.equal(referenceOf({ pane_width: 0, pane_height: 400 }), null);
  assert.equal(referenceOf(null), null);
});

test("a widget scales with the pane's shorter side, the way the orb does", () => {
  const ref = { width: 800, height: 400 };
  assert.equal(paneScale(ref, { width: 400, height: 200 }), 0.5);
  assert.equal(paneScale(ref, { width: 800, height: 300 }), 0.75);
  assert.equal(paneScale(ref, { width: 1600, height: 800 }), 2);
  assert.deepEqual(scaledSize({ width: 200, height: 40 }, ref, { width: 800, height: 300 }), { width: 150, height: 30 });
});

test("a pane that only gets narrower or wider leaves the widget alone while the shorter side holds, as it does the orb", () => {
  const ref = { width: 2048, height: 1152 };
  assert.equal(paneScale(ref, { width: 1400, height: 1152 }), 1);
  assert.equal(paneScale(ref, { width: 3000, height: 1152 }), 1);
});

test("a pane whose shorter side is a third makes the widget a third the size, not stuck at half", () => {
  const scale = paneScale({ width: 900, height: 900 }, { width: 300, height: 900 });
  assert.ok(Math.abs(scale - 1 / 3) < 1e-9);
});

test("a widget stops shrinking at the floor, so it stays legible in a very small pane", () => {
  assert.equal(paneScale({ width: 800, height: 400 }, { width: 80, height: 40 }), SCALE_FLOOR);
  assert.deepEqual(scaledSize({ width: 200, height: 40 }, { width: 800, height: 400 }, { width: 80, height: 40 }), { width: 200 * SCALE_FLOOR, height: 40 * SCALE_FLOOR });
});

test("with no reference, or a pane with no size, the widget keeps its size", () => {
  assert.equal(paneScale(null, pane), 1);
  assert.equal(paneScale({ width: 800, height: 400 }, { width: 0, height: 0 }), 1);
  assert.equal(paneScale({ width: 0, height: 400 }, pane), 1);
  assert.deepEqual(scaledSize({ width: 200, height: 40 }, null, pane), { width: 200, height: 40 });
});

// Two widgets 5 px apart in a 2000 x 1000 pane: the left one 100 x 40 at (10, 10), the next 100 x 40 at (10, 55).
const reference = { width: 2000, height: 1000 };
const upper = { x: 10 / 2000, y: 10 / 1000, width: 100, height: 40 };
const lower = { x: 10 / 2000, y: 55 / 1000, width: 100, height: 40 };
const gapBetween = (a, b, pane) => b.y * pane.height - (a.y * pane.height + a.height);

test("a place in the pane it was made in comes back as it was", () => {
  const same = scaledPlace(upper, reference, reference);
  assert.ok(Math.abs(same.x - upper.x) < 1e-12 && Math.abs(same.y - upper.y) < 1e-12);
  assert.deepEqual([same.width, same.height], [100, 40]);
});

test("two widgets in one corner keep their spacing in proportion as the pane's shape changes", () => {
  for (const pane of [{ width: 1000, height: 500 }, { width: 600, height: 1000 }, { width: 3000, height: 500 }]) {
    const scale = paneScale(reference, pane);
    const a = scaledPlace(upper, reference, pane), b = scaledPlace(lower, reference, pane);
    assert.ok(Math.abs(gapBetween(a, b, pane) - 5 * scale) < 1e-9, `${pane.width}x${pane.height}`);
    assert.ok(Math.abs(a.x * pane.width - 10 * scale) < 1e-9);
  }
});

test("a widget nearer the right or bottom edge keeps its distance from that edge, scaled", () => {
  const right = { x: (2000 - 10 - 100) / 2000, y: (1000 - 10 - 40) / 1000, width: 100, height: 40 };
  const pane = { width: 1000, height: 1000 };  // narrower, same shorter side: nothing scales, the right edge moves in
  const placed = scaledPlace(right, reference, pane);
  assert.ok(Math.abs(pane.width - (placed.x * pane.width + placed.width) - 10) < 1e-9);
  assert.ok(Math.abs(pane.height - (placed.y * pane.height + placed.height) - 10) < 1e-9);
});

test("with no reference or a pane with no size, the place is left as it is", () => {
  assert.deepEqual(scaledPlace(upper, null, { width: 800, height: 400 }), upper);
  assert.deepEqual(scaledPlace(upper, reference, { width: 0, height: 0 }), upper);
});

const start = { left: 100, top: 50, width: 200, height: 80 };
const stage = { width: 400, height: 200 };

test("dragging the bottom edge changes only the height", () => {
  assert.deepEqual(resizedFromEdge("bottom", start, 37, 20, stage), { left: 100, top: 50, width: 200, height: 100 });
});

test("dragging the right edge changes only the width", () => {
  assert.deepEqual(resizedFromEdge("right", start, 30, 99, stage), { left: 100, top: 50, width: 230, height: 80 });
});

test("dragging the left edge changes the width and keeps the right edge where it was", () => {
  const out = resizedFromEdge("left", start, -40, 99, stage);
  assert.deepEqual(out, { left: 60, top: 50, width: 240, height: 80 });
  assert.equal(out.left + out.width, start.left + start.width);
});

test("an edge dragged past the minimum stops at it, the opposite edge still in place", () => {
  assert.equal(resizedFromEdge("bottom", start, 0, -500, stage).height, MIN_HEIGHT);
  assert.equal(resizedFromEdge("right", start, -500, 0, stage).width, MIN_WIDTH);
  const left = resizedFromEdge("left", start, 500, 0, stage);
  assert.equal(left.width, MIN_WIDTH);
  assert.equal(left.left + left.width, 300);
});

test("an edge dragged past the pane stops at the pane edge without moving the widget", () => {
  assert.deepEqual(resizedFromEdge("right", start, 900, 0, stage).width, 300);
  assert.equal(resizedFromEdge("bottom", start, 0, 900, stage).height, 150);
  const left = resizedFromEdge("left", start, -900, 0, stage);
  assert.deepEqual([left.left, left.width], [0, 300]);
});

test("only the top edge says it moves the widget; the others say they resize it", () => {
  assert.equal(edgeAction("top"), "drag to move");
  for (const side of ["left", "right", "bottom"]) assert.equal(edgeAction(side), "drag to resize");
});

const inPixels = (place) => toPixels(clampPlace(place, pane), pane);

test("a widget dropped low over the menu button's corner moves down out of it", () => {
  const out = inPixels({ x: 280 / 400, y: 30 / 200, width: 100, height: 50 });
  assert.deepEqual([out.left, out.top, out.width, out.height], [280, MENU_CORNER.height, 100, 50]);
});

test("a widget barely reaching into the menu button's corner from the left moves back left", () => {
  const out = inPixels({ x: 255 / 400, y: 0, width: 100, height: 50 });
  assert.deepEqual([out.left, out.top], [400 - MENU_CORNER.width - 100, 0]);
});

test("a widget too tall to go below the menu button goes beside it", () => {
  const out = inPixels({ x: 0.75, y: 0, width: 100, height: 180 });
  assert.deepEqual([out.left, out.top, out.height], [250, 0, 180]);
});

test("a pane too small to hold a widget clear of the menu button leaves it inside the pane", () => {
  const place = clampPlace({ x: 0, y: 0, width: 60, height: 30 }, { width: 60, height: 30 });
  assert.deepEqual(place, { x: 0, y: 0, width: 60, height: 30 });
});

test("dragging the top edge changes the height and keeps the bottom edge where it was", () => {
  assert.deepEqual(resizedFromEdge("top", start, 99, -20, stage), { left: 100, top: 30, width: 200, height: 100 });
  assert.deepEqual(resizedFromEdge("top", start, 0, 500, stage), { left: 100, top: 130 - MIN_HEIGHT, width: 200, height: MIN_HEIGHT });
  assert.deepEqual(resizedFromEdge("top", start, 0, -500, stage), { left: 100, top: 0, width: 200, height: 130 });
});

test("a widget below the menu button stops growing upward at its corner", () => {
  const from = { left: 300, top: 60, width: 100, height: 50 };
  const out = stopAtCorner(from, { left: 300, top: 10, width: 100, height: 100 }, pane);
  assert.deepEqual(out, { left: 300, top: MENU_CORNER.height, width: 100, height: 64 });
});

test("a widget beside the menu button stops growing rightward at its corner", () => {
  const from = { left: 200, top: 10, width: 100, height: 50 };
  const out = stopAtCorner(from, { ...from, width: 180 }, pane);
  assert.deepEqual(out, { left: 200, top: 10, width: 400 - MENU_CORNER.width - 200, height: 50 });
});

for (const height of [605, 714]) {
  test(`a widget pushed below the menu button keeps its width when resized in a pane ${height} high`, () => {
    const tall = { width: 400, height };
    const from = toPixels(clampPlace({ x: 280 / 400, y: 30 / height, width: 100, height: 50 }, tall), tall);
    const out = stopAtCorner(from, { ...from, height: 80 }, tall);
    assert.deepEqual([out.width, out.height], [100, 80]);
  });
}

test("a resize that stays clear of the menu button is left as asked", () => {
  const from = { left: 100, top: 10, width: 100, height: 50 };
  assert.deepEqual(stopAtCorner(from, { ...from, width: 250 }, pane), { ...from, width: 250 });
});


test("a session label in an empty corner sits at the corner's inset", () => {
  const label = { width: 160, height: 18 }, area = { width: 400, height: 300 };
  assert.deepEqual(labelPlace("bottom-left", label, [], area), { left: CORNER_INSET, top: 300 - 18 - CORNER_INSET });
  assert.deepEqual(labelPlace("bottom-right", label, [], area), { left: 400 - 160 - CORNER_INSET, top: 300 - 18 - CORNER_INSET });
  assert.deepEqual(labelPlace("top-left", label, [], area), { left: CORNER_INSET, top: CORNER_INSET });
});

test("a session label in a bottom corner sits above the widgets stacked there", () => {
  const label = { width: 160, height: 18 }, area = { width: 400, height: 300 };
  const limits = { left: 12, top: 248, width: 150, height: 40 }, clock = { left: 12, top: 200, width: 150, height: 40 };
  assert.deepEqual(labelPlace("bottom-left", label, [limits, clock], area), { left: CORNER_INSET, top: 200 - 18 - LABEL_GAP });
});

test("a session label in a top corner sits below a widget there, and ignores one in another corner", () => {
  const label = { width: 160, height: 18 }, area = { width: 400, height: 300 };
  const agents = { left: 12, top: 12, width: 150, height: 40 }, far = { left: 238, top: 248, width: 150, height: 40 };
  assert.deepEqual(labelPlace("top-left", label, [far, agents], area), { left: CORNER_INSET, top: 52 + LABEL_GAP });
});
