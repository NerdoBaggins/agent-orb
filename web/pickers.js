function withActive(names, active) {
  return names.includes(active) ? names : [...names, active];
}

function pickersPart({ $, send, notice, skinInfo }) {
  const skinPicker = {
    names: [],
    current: null,
    key: null,
    render(names, current, key) {
      this.names = withActive(names, current);
      this.current = current;
      this.key = key;
      const select = $("skin-select");
      select.textContent = "";
      for (const name of this.names) {
        const o = document.createElement("option");
        o.value = o.textContent = name;
        o.selected = name === current;
        select.append(o);
      }
      $("skin-pick").title = key ? `Skin (${key.replace(/^Key/, "")} cycles)` : "Skin";
      $("skin-pick").hidden = this.names.length < 2;
    },
    cycle() {
      const info = skinInfo();
      if (this.names.length < 2 || !info) return;
      const i = this.names.indexOf(info.name);
      send({ type: "skin", name: this.names[(i + 1) % this.names.length] });
    },
  };
  $("skin-select").addEventListener("change", (ev) => send({ type: "skin", name: ev.target.value }));

  const themePicker = {
    current: null,
    render(names, theme) {
      if (!theme) return;
      this.current = theme.name;
      const select = $("theme-select");
      select.textContent = "";
      const shown = withActive(names, theme.name);
      for (const name of shown) {
        const o = document.createElement("option");
        o.value = o.textContent = name;
        o.selected = name === theme.name;
        select.append(o);
      }
      $("theme-pick").hidden = shown.length < 2;
      if (theme.fallback_reason) notice(`theme: ${theme.fallback_reason}; using default`, "error");
      if (theme.note) notice(theme.note, "error");
    },
  };
  $("theme-select").addEventListener("change", (ev) => send({ type: "theme", name: ev.target.value }));
  $("label-select").addEventListener("change", (ev) => send({ type: "label_place", place: ev.target.value }));

  return {
    handlers: {
      pickers: (m) => {
        skinPicker.render(m.skins, skinPicker.current, skinPicker.key);
        themePicker.render(m.themes, { name: themePicker.current });
      },
      theme: (m) => { if (m.name !== themePicker.current) location.reload(); },
    },
    snapshot: (m) => {
      skinPicker.render(m.skins || [], m.skin.name, m.skin_key);
      themePicker.render(m.themes || [], m.theme);
    },
    skinKey: () => skinPicker.key,
    cycleSkin: () => skinPicker.cycle(),
  };
}

if (typeof module !== "undefined") module.exports = { withActive };
