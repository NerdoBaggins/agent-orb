(function (root, factory) {
  const { createChoices, bindChoices } = factory();
  if (typeof module === "object" && module.exports) module.exports = createChoices;
  else bindChoices(root);
})(typeof window !== "undefined" ? window : globalThis, function () {
  function createChoices({ send, keep, changed, offered }) {
    const picks = new Map();
    const notShownSinceReload = new Map();
    let sentBeforeReload = false;
    let locked = false;

    const save = () => keep({ picks: [...(sentBeforeReload ? [] : notShownSinceReload), ...picks], sent: locked });
    const update = () => { save(); changed(); };
    const sendable = () => [...picks]
      .map(([question, options]) => [question, options.filter((option) => offered(question, option))])
      .filter(([, options]) => options.length);

    const picked = (question, options) => {
      if (locked) return;
      notShownSinceReload.delete(question);
      if (options.length) picks.set(question, options);
      else picks.delete(question);
      update();
    };

    return {
      save,
      recall(kept) {
        sentBeforeReload = kept.sent;
        for (const [question, options] of kept.picks) if (!picks.has(question)) notShownSinceReload.set(question, options);
        changed();
      },
      get locked() { return locked; },
      get count() { return sendable().length; },
      isPicked: (question, option) => (picks.get(question) || []).includes(option),
      pick: (question, option) => picked(question, (picks.get(question) || []).includes(option) ? [] : [option]),
      pickAmongSeveral(question, option) {
        const had = picks.get(question) || [];
        picked(question, had.includes(option) ? had.filter((o) => o !== option) : [...had, option]);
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
    const optionOf = (el) => flat(el.getAttribute("data-orb-option"));
    const boxOf = (option) => option.closest("[data-orb-question]");

    const tellOrb = (message) => root.parent.postMessage({ orb: "choices", page: root.location.href, ...message }, "*");
    const offered = (question, option) => [...doc.querySelectorAll("[data-orb-option]")].some((el) =>
      boxOf(el) && questionOf(boxOf(el)) === question && optionOf(el) === option);
    const choices = createChoices({ send: (text) => root.orb.send(text), keep: (kept) => tellOrb({ kept }), changed: draw, offered });

    function draw() {
      for (const el of doc.querySelectorAll("[data-orb-question][data-orb-decided]")) choices.decided(questionOf(el));
      for (const el of doc.querySelectorAll("[data-orb-option]")) {
        const asked = boxOf(el);
        if (!asked) continue;
        const question = questionOf(asked), option = optionOf(el);
        choices.shown(question, option);
        el.setAttribute("aria-pressed", String(choices.isPicked(question, option)));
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
      const control = ev.target.closest("[data-orb-option], [data-orb-send]");
      if (!control) return;
      ev.preventDefault();
      const pressedEnterInAField = ev.detail === 0 && doc.activeElement !== control;
      if (pressedEnterInAField) return;
      if (control.hasAttribute("data-orb-send")) { choices.submit(); return; }
      const asked = boxOf(control);
      if (!asked) return;
      const pick = asked.hasAttribute("data-orb-many") ? choices.pickAmongSeveral : choices.pick;
      pick(questionOf(asked), optionOf(control));
    }, { capture: true });
    new root.MutationObserver(draw).observe(doc, {
      childList: true, subtree: true, attributeFilter: ["data-orb-question", "data-orb-option", "data-orb-decided"],
    });
    root.addEventListener("message", (ev) => {
      if (ev.source !== root.parent || ev.data?.orb !== "choices") return;
      choices.recall(ev.data.kept);
      choices.save();
    });
    root.addEventListener("DOMContentLoaded", () => tellOrb({}));
  }

  return { createChoices, bindChoices };
});
