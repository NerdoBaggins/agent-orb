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

if (typeof module !== "undefined") module.exports = { POPOUT_SIZE, POPOUT_MIN, POPOUT_MAX, popoutUrl, popoutWidth };
