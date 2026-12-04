export const ORB_MARK = "[orb]";

export const READ_ALOUD_RULE =
  `A request that starts with ${ORB_MARK} came from the orb, spoken or typed by the user or sent by an orb page as marked. The text of your last message is read aloud, ` +
  "or your task_complete summary when that message has no text, so put the whole answer to the user there, " +
  "never a description of what you did.";

export const joinOptions = () => ({ systemMessage: { mode: "append", content: READ_ALOUD_RULE } });
