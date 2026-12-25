(function (root, factory) {
  const { createChoices, bindChoices } = factory();
  if (typeof module === "object" && module.exports) module.exports = createChoices;
  else bindChoices(root);
})(typeof window !== "undefined" ? window : globalThis, function () {
  function createChoices({ send, recallAcrossReload, keepAcrossReload, changed, offered }) {
    const picks = new Map();
    const before = recallAcrossReload();
    const notShownSinceReload = new Map(before ? before.picks : []);
    let locked = false;

    const save = () => keepAcrossReload({ picks: [...(before && before.sent ? [] : notShownSinceReload), ...picks], sent: locked });
    const update = () => { save(); changed(); };
    const sendable = () => [...picks]
      .map(([question, options]) => [question, options.filter((option) => offered(question, option))])
      .filter(([, options]) => options.length);

    return {
      save,
      get locked() { return locked; },
      get count() { return sendable().length; },
      picked: (question, option) => (picks.get(question) || []).includes(option),
      pick(question, option, many) {
        if (locked) return;
        const had = picks.get(question) || [];
        const rest = many ? had.filter((o) => o !== option) : [];
        const now = had.includes(option) ? rest : [...rest, option];
        notShownSinceReload.delete(question);
        if (now.length) picks.set(question, now);
        else picks.delete(question);
        update();
      },
      shown(question, option) {
        const options = notShownSinceReload.get(question);
        if (locked || !options || !options.includes(option)) return;
        picks.set(question, [...(picks.get(question) || []), option]);
        const rest = options.filter((o) => o !== option);
        if (rest.length) notShownSinceReload.set(question, rest);
        else notShownSinceReload.delete(question);
        save();
      },
      decided(question) {
        const had = picks.delete(question);
        if (notShownSinceReload.delete(question) || had) save();
      },
      submit() {
        const going = sendable();
        if (locked || !going.length) return;
        locked = true;
        update();
        const lines = going.map(([question, options]) => `- ${question} → ${options.join("; ")}`);
        send(`My choices:\n${lines.join("\n")}`).catch((error) => {
          if (error.message === "interrupted") return;
          locked = false;
          update();
        });
      },
    };
  }

  function bindChoices(root) {
    const doc = root.document;
    const flat = (text) => text.replace(/\s+/g, " ").trim();
    const questionOf = (el) => flat(el.getAttribute("data-orb-question"));
    const optionOf = (el) => flat(el.getAttribute("data-orb-option")) || flat(el.textContent);
    const openQuestion = (option) => {
      const el = option.closest("[data-orb-question]");
      return el && !el.hasAttribute("data-orb-decided") ? el : null;
    };

    const recallAcrossReload = () => {
      try {
        const { picks, sent } = JSON.parse(root.name).orbChoices;
        return { picks: picks.map(([question, options]) => [String(question), options.map(String)]), sent: !!sent };
      } catch {
        return null;
      }
    };
    const offered = (question, option) => [...doc.querySelectorAll("[data-orb-option]")].some((el) => {
      const asked = openQuestion(el);
      return asked && questionOf(asked) === question && optionOf(el) === option;
    });
    const reloaded = recallAcrossReload() !== null;
    const keepAcrossReload = (kept) => { root.name = JSON.stringify({ orbChoices: kept }); };
    const choices = createChoices({ send: (text) => root.orb.send(text), recallAcrossReload, keepAcrossReload, changed: draw, offered });

    function draw() {
      for (const el of doc.querySelectorAll("[data-orb-question][data-orb-decided]")) choices.decided(questionOf(el));
      for (const el of doc.querySelectorAll("[data-orb-option]")) {
        const asked = openQuestion(el);
        if (!asked) continue;
        const question = questionOf(asked), option = optionOf(el);
        choices.shown(question, option);
        el.setAttribute("aria-pressed", String(choices.picked(question, option)));
        el.setAttribute("aria-disabled", String(choices.locked));
      }
      for (const el of doc.querySelectorAll("[data-orb-send]")) {
        el.disabled = choices.locked || !choices.count;
        el.setAttribute("aria-busy", String(choices.locked));
        if (choices.count) el.setAttribute("data-orb-count", choices.count);
        else el.removeAttribute("data-orb-count");
      }
    }

    doc.addEventListener("click", (ev) => {
      const control = ev.target.closest("[data-orb-option], [data-orb-send], button, a, input, select, textarea, summary");
      if (!control) return;
      const option = control.hasAttribute("data-orb-option");
      if (!option && !control.hasAttribute("data-orb-send")) return;
      ev.preventDefault();
      if (!option) { choices.submit(); return; }
      const asked = openQuestion(control);
      if (asked) choices.pick(questionOf(asked), optionOf(control), asked.hasAttribute("data-orb-many"));
    }, { capture: true });
    new root.MutationObserver(draw).observe(doc, {
      childList: true, subtree: true, attributeFilter: ["data-orb-question", "data-orb-option", "data-orb-decided", "data-orb-send"],
    });
    if (reloaded) root.addEventListener("load", () => choices.save());
  }

  return { createChoices, bindChoices };
});
