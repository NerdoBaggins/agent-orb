function releaseName(release) {
  return release.date ? `${release.version}, released ${release.date}` : `${release.version}, which is not released yet`;
}

function explainChange(release, section, entry) {
  const where = section.heading ? `, under ${section.heading}` : "";
  return `Explain this agent-orb change to me in plain spoken language, as if I had not seen it. It is in release ${releaseName(release)}${where}: ${entry} Say what it was, why it matters to someone using the orb, and what I would notice, in a few sentences.`;
}

function explainRelease(release) {
  const changes = release.sections.flatMap((s) => s.entries.map((entry) => (s.heading ? `${s.heading}: ${entry}` : entry))).join(" ");
  return `Explain agent-orb release ${releaseName(release)} to me in plain spoken language. Its changes: ${changes} Give the gist in a few sentences, then say what I would notice most.`;
}

function releaseRows(releases) {
  return releases.flatMap((release) => [
    { kind: "release", text: release.date ? `${release.version} — ${release.date}` : release.version, request: explainRelease(release) },
    ...release.sections.flatMap((section) => [
      ...(section.heading ? [{ kind: "section", text: section.heading }] : []),
      ...section.entries.map((entry, i) => ({ kind: "entry", text: entry, request: explainChange(release, section, entry), stripe: i % 2 === 1 })),
    ]),
  ]);
}

const TEXT_SIZES = { min: 12, max: 28, step: 2, start: 16 };

function clampTextSize(size) {
  return Math.min(TEXT_SIZES.max, Math.max(TEXT_SIZES.min, size));
}

function storedTextSize(stored) {
  return stored === null ? TEXT_SIZES.start : Number(stored);
}

function nextTextSize(size, direction) {
  return clampTextSize(size + direction * TEXT_SIZES.step);
}

function releasesPart({ $, releases, explainButton }) {
  const SIZE_KEY = "orb.releasesTextSize";
  function savedSize() {
    try { return storedTextSize(localStorage.getItem(SIZE_KEY)); } catch { return TEXT_SIZES.start; }
  }
  function saveSize(size) {
    try { localStorage.setItem(SIZE_KEY, String(size)); } catch {}
  }

  return {
    size: savedSize(),
    resize(direction) {
      this.size = nextTextSize(this.size, direction);
      saveSize(this.size);
      this.render();
    },
    render() {
      const box = $("builtin-releases"), p = releases();
      if (!box || !p) return;
      const rows = releaseRows(p.data);
      box.style.fontSize = `${this.size}px`;
      box.replaceChildren(this.controls());
      if (!rows.length) { box.append("No release notes were found."); return; }
      rows.forEach((row, i) => box.appendChild(this.row(row, `row${i}`)));
    },
    controls() {
      const bar = document.createElement("div");
      bar.className = "rn-zoom";
      for (const { text, direction, name } of [{ text: "A−", direction: -1, name: "Smaller text" }, { text: "A+", direction: 1, name: "Larger text" }]) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = text;
        button.title = name;
        button.setAttribute("aria-label", name);
        button.addEventListener("click", () => this.resize(direction));
        bar.appendChild(button);
      }
      return bar;
    },
    row({ kind, text, request, stripe }, id) {
      const element = document.createElement("div");
      element.className = `rn-${kind}${stripe ? " rn-stripe" : ""}`;
      const label = document.createElement(kind === "release" ? "h3" : "span");
      label.textContent = text;
      element.appendChild(label);
      if (request) element.appendChild(explainButton(id, request));
      return element;
    },
  };
}

if (typeof module !== "undefined") module.exports = { explainChange, explainRelease, releaseRows, TEXT_SIZES, clampTextSize, nextTextSize, storedTextSize };
