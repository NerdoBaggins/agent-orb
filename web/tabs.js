function arrangedTabs(open, order) {
  const rank = new Map(order.map((name, i) => [name, i]));
  const known = open.filter((name) => rank.has(name)).sort((a, b) => rank.get(a) - rank.get(b));
  return [...known, ...open.filter((name) => !rank.has(name))];
}

function movedTab(names, name, before) {
  if (before === name) return names;
  const rest = names.filter((n) => n !== name);
  const at = before === null ? rest.length : rest.indexOf(before);
  return [...rest.slice(0, at), name, ...rest.slice(at)];
}

function keptOrder(shown, saved) {
  return [...shown, ...saved.filter((name) => !shown.includes(name))];
}

function matchingTabs(entries, query) {
  const q = query.trim().toLowerCase();
  return q ? entries.filter((e) => e.title.toLowerCase().includes(q)) : entries;
}

const DRAG_EDGE_PX = 24;
const DRAG_SCROLL_PX = 12;

function tabsPart({ $, send, activate }) {
  const strip = $("tab-strip"), more = $("tab-more"), list = $("tab-list"), filter = $("tab-filter"), rows = $("tab-rows");
  let order = [];
  let dragged = null;
  const shown = () => [...strip.children].map((tab) => tab.dataset.name);
  const entries = () => [...strip.children].map((tab) => ({ name: tab.dataset.name, title: tab.querySelector(".tab-title").textContent, active: tab.classList.contains("active") }));

  function offEdge() {
    const box = strip.getBoundingClientRect();
    return [...strip.children].filter((tab) => {
      const r = tab.getBoundingClientRect();
      return r.left < box.left - 1 || r.right > box.right + 1;
    });
  }
  function count() {
    const hidden = offEdge().length;
    more.hidden = hidden === 0;
    $("tab-more-count").textContent = hidden;
    if (hidden === 0) close();
  }
  function arrange() {
    for (const name of arrangedTabs(shown(), order)) strip.appendChild(strip.querySelector(`[data-name="${CSS.escape(name)}"]`));
    count();
  }

  function render() {
    rows.replaceChildren(...matchingTabs(entries(), filter.value).map(({ name, title, active }) => {
      const row = document.createElement("button");
      row.type = "button";
      row.className = `tab-row${active ? " active" : ""}`;
      row.textContent = title;
      row.addEventListener("click", () => { activate(name); close(); });
      return row;
    }));
  }
  function open() {
    filter.value = "";
    render();
    list.hidden = false;
    filter.focus();
  }
  function close() {
    list.hidden = true;
  }
  more.addEventListener("click", () => (list.hidden ? open() : close()));
  filter.addEventListener("input", render);
  filter.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); close(); }
    if (ev.key === "Enter") { ev.preventDefault(); rows.querySelector(".tab-row")?.click(); }
  });
  addEventListener("pointerdown", (ev) => { if (!list.hidden && !ev.target.closest("#tab-list, #tab-more")) close(); }, true);

  strip.addEventListener("wheel", (ev) => {
    if (Math.abs(ev.deltaY) <= Math.abs(ev.deltaX)) return;
    ev.preventDefault();
    strip.scrollLeft += ev.deltaY;
  }, { passive: false });
  strip.addEventListener("scroll", count);
  new ResizeObserver(count).observe(strip);

  function clearMarks() {
    for (const tab of strip.children) tab.classList.remove("drop-before", "drop-after");
  }
  function dropTarget(ev) {
    const tab = ev.target.closest(".tab");
    if (!tab || tab.dataset.name === dragged) return null;
    const r = tab.getBoundingClientRect();
    const after = ev.clientX > r.left + r.width / 2;
    return { tab, after, before: after ? (tab.nextElementSibling?.dataset.name ?? null) : tab.dataset.name };
  }
  strip.addEventListener("dragover", (ev) => {
    if (dragged === null) return;
    ev.preventDefault();
    const box = strip.getBoundingClientRect();
    if (ev.clientX < box.left + DRAG_EDGE_PX) strip.scrollLeft -= DRAG_SCROLL_PX;
    if (ev.clientX > box.right - DRAG_EDGE_PX) strip.scrollLeft += DRAG_SCROLL_PX;
    clearMarks();
    const target = dropTarget(ev);
    if (target) target.tab.classList.add(target.after ? "drop-after" : "drop-before");
  });
  strip.addEventListener("drop", (ev) => {
    if (dragged === null) return;
    ev.preventDefault();
    const target = dropTarget(ev);
    clearMarks();
    if (!target) return;
    const names = movedTab(shown(), dragged, target.before);
    order = keptOrder(names, order);
    arrange();
    send({ type: "tab_order", order });
  });

  return {
    handlers: { tab_order: (m) => { order = m.order; arrange(); } },
    snapshot: (m) => { order = m.tab_order || []; arrange(); },
    add(name, tab) {
      tab.dataset.name = name;
      tab.draggable = true;
      tab.addEventListener("dragstart", (ev) => { dragged = name; ev.dataTransfer.effectAllowed = "move"; ev.dataTransfer.setData("text/plain", name); });
      tab.addEventListener("dragend", () => { dragged = null; clearMarks(); });
      strip.appendChild(tab);
      arrange();
    },
    removed() {
      count();
    },
    reveal(tab) {
      tab.scrollIntoView({ block: "nearest", inline: "nearest" });
      count();
    },
  };
}

if (typeof module !== "undefined") module.exports = { arrangedTabs, movedTab, keptOrder, matchingTabs };
