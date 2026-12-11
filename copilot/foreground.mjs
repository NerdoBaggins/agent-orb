export function copilotForeground(session) {
  const listeners = [];
  session.connection.onNotification("session.lifecycle", (event) => {
    if (event?.type === "session.foreground") listeners.forEach((listener) => listener());
  });
  return {
    ours: async () => (await session.connection.sendRequest("session.getForeground", {})).sessionId === session.sessionId,
    onChange: (listener) => listeners.push(listener),
  };
}
