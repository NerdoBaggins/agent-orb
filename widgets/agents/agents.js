// The agents widget's pure logic: nothing here touches the page, so node can test it. It keeps its own age(): the
// orb serves a page only panel.js and the files beside its index.html, so web/orb.js's helper is out of reach, and
// this one reads in the widget's narrower space (no seconds past a minute).
function age(startedAt, now) {
  const s = Math.max(0, Math.floor((now - Date.parse(startedAt)) / 1000));
  return s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m` : `${Math.floor(s / 3600)}h ${Math.floor(s / 60) % 60}m`;
}

function agentsOf(data) {
  return (data && data.agents) || [];
}

function describeAgent(agent, now) {
  return Number.isNaN(Date.parse(agent.startedAt)) ? agent.description : `${agent.description} · ${age(agent.startedAt, now)}`;
}

function summary(data, now) {
  const agents = agentsOf(data);
  return {
    count: String(agents.length),
    label: agents.length === 1 ? "agent running" : "agents running",
    busy: agents.length > 0,
    hover: agents.length ? agents.map((a) => describeAgent(a, now)).join("\n") : "No agents running in the background",
  };
}

if (typeof module !== "undefined") module.exports = { age, summary };
