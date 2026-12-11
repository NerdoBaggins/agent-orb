function optionTitle(option) {
  return option.key ? `${option.label} (${option.key.replace(/^Key/, "")})` : option.label;
}

function nextChoice(choices, current) {
  return choices[(choices.indexOf(current) + 1) % choices.length];
}

function optionForKey(options, code) {
  return Object.keys(options || {}).find((name) => options[name].key === code);
}

function skinOptionsPart({ $, send, skin }) {
  const sendChoice = (option, value) => send({ type: "skin_option", option, value });
  return {
    handlers: {
      skin_option: (m) => {
        skin().values[m.option] = m.value;
        const select = $("skin-options").querySelector(`select[data-option="${m.option}"]`);
        if (select) select.value = m.value;
      },
    },
    render(info) {
      const host = $("skin-options");
      host.textContent = "";
      for (const [name, option] of Object.entries(info.options || {})) {
        const label = document.createElement("label");
        label.title = optionTitle(option);
        label.append(`${option.label} `);
        const select = document.createElement("select");
        select.dataset.option = name;
        for (const choice of option.choices) {
          const o = document.createElement("option");
          o.value = o.textContent = choice;
          o.selected = choice === skin().values[name];
          select.append(o);
        }
        select.addEventListener("change", () => sendChoice(name, select.value));
        label.append(select);
        host.append(label);
      }
    },
    press(code) {
      const { info, values } = skin();
      const name = optionForKey(info.options, code);
      if (name === undefined) return false;
      sendChoice(name, nextChoice(info.options[name].choices, values[name]));
      return true;
    },
  };
}

if (typeof module !== "undefined") module.exports = { optionTitle, nextChoice, optionForKey };
