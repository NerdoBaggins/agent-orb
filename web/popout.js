const POPOUT_SIZE = { width: 460, height: 420 };
const POPOUT_MIN = { width: 240, height: 160 };
const POPOUT_MAX = { width: 1200, height: 900 };

function popoutUrl(pageUrl, files, file) {
  if (!files.includes(file) || !/\.html?$/i.test(file) || !file.isWellFormed()) return null;
  return `${pageUrl.replace(/[^/]*$/, "")}${file.split("/").map(encodeURIComponent).join("/")}?popout=1`;
}

function popoutFeatures(asked) {
  const side = (key) => Math.round(Math.min(POPOUT_MAX[key], Math.max(POPOUT_MIN[key], Number(asked[key]) || POPOUT_SIZE[key])));
  return `popup,width=${side("width")},height=${side("height")}`;
}

if (typeof module !== "undefined") module.exports = { POPOUT_SIZE, POPOUT_MIN, POPOUT_MAX, popoutUrl, popoutFeatures };
