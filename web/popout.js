const POPOUT_SIZE = { width: 460, height: 420 };
const POPOUT_MIN = { width: 240, height: 160 };
const POPOUT_MAX = { width: 1200, height: 900 };

function popoutUrl(pageUrl, file) {
  if (typeof file !== "string" || !/\.html?$/i.test(file)) return null;
  const parts = file.split("/");
  if (parts.length > 2 || parts.some((part) => part === "" || part.startsWith(".") || part.includes("\\"))) return null;
  return `${pageUrl.replace(/[^/]*$/, "")}${parts.map(encodeURIComponent).join("/")}?popout=1`;
}

function popoutFeatures(asked) {
  const side = (key) => Math.round(Math.min(POPOUT_MAX[key], Math.max(POPOUT_MIN[key], Number(asked[key]) || POPOUT_SIZE[key])));
  return `popup,width=${side("width")},height=${side("height")}`;
}

if (typeof module !== "undefined") module.exports = { POPOUT_SIZE, POPOUT_MIN, POPOUT_MAX, popoutUrl, popoutFeatures };
