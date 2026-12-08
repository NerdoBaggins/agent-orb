const POPOUT_SIZE = { width: 460, height: 420 };
const POPOUT_MIN = { width: 240, height: 60 };
const POPOUT_MAX = { width: 1200 };

function popoutUrl(pageUrl, files, file) {
  if (!files.includes(file) || !/\.html?$/i.test(file) || !file.isWellFormed()) return null;
  return `${pageUrl.replace(/[^/]*$/, "")}${file.split("/").map(encodeURIComponent).join("/")}?popout=1`;
}

function popoutWidth(asked) {
  return Math.round(Math.min(POPOUT_MAX.width, Math.max(POPOUT_MIN.width, Number(asked) || POPOUT_SIZE.width)));
}

// The modal's page sits one frame down, inside this relay. The relay's origin is its own, so a click on the orb page
// never counts as one here: its user activation says the user acted inside the page, which the page cannot fake.
function popoutRelay() {
  const page = document.querySelector("iframe");
  addEventListener("message", (ev) => {
    if (ev.source === page.contentWindow) parent.postMessage({ relayed: ev.data, clicked: navigator.userActivation.isActive }, "*");
    else if (ev.source === parent) page.contentWindow.postMessage(ev.data, "*");
  });
  page.addEventListener("load", () => parent.postMessage({ loaded: true }, "*"));
  // Chromium drops a focus handed on while the relay's own is still arriving.
  addEventListener("focus", () => setTimeout(() => page.focus(), 0));
}

function popoutShell(address, sandbox) {
  return `<style>:root{color-scheme:dark}body{margin:0}iframe{display:block;border:0;width:100vw;height:100vh}</style>`
    + `<iframe sandbox="${sandbox}" referrerpolicy="no-referrer" src="${address}"></iframe><script>(${popoutRelay})()</script>`;
}

if (typeof module !== "undefined") module.exports = { POPOUT_SIZE, POPOUT_MIN, POPOUT_MAX, popoutUrl, popoutWidth };
