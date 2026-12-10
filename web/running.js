function taskAge(startedAt, now) {
  const s = Math.max(0, Math.floor((now - Date.parse(startedAt)) / 1000));
  return s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${Math.floor(s / 3600)}h ${Math.floor(s / 60) % 60}m`;
}

function runningPart({ $, menuOpen }) {
  const ui = {
    tasks: [],
    set(tasks) {
      this.tasks = tasks || [];
      $("menu-running").hidden = this.tasks.length === 0;
      $("running-title").textContent = `running · ${this.tasks.length}`;
      this.render();
    },
    render() {
      const list = $("tasks-list");
      list.replaceChildren(...this.tasks.map((t) => {
        const row = document.createElement("div");
        row.className = "task-row";
        for (const [cls, text] of [["task-desc", t.description], ["task-kind", t.kind], ["task-age", t.startedAt ? taskAge(t.startedAt, Date.now()) : ""]]) {
          const cell = document.createElement("span");
          cell.className = cls;
          cell.textContent = text;
          row.appendChild(cell);
        }
        row.title = t.description;
        return row;
      }));
    },
  };
  setInterval(() => { if (menuOpen()) ui.render(); }, 1000);
  return {
    handlers: { background: (m) => ui.set(m.tasks) },
    snapshot: (m) => ui.set(m.background),
  };
}

if (typeof module !== "undefined") module.exports = { taskAge };
