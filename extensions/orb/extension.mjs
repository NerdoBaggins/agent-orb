import os from "node:os";
import path from "node:path";
import { joinSession } from "@github/copilot-sdk/extension";
import { openDoor, stateDir } from "../../channel/door.mjs";
import { copilotForeground } from "../../copilot/foreground.mjs";
import { joinOptions } from "../../copilot/instructions.mjs";
import { RECORD_NAME, copilotRoutes } from "../../copilot/routes.mjs";

const session = await joinSession(joinOptions());
const repoRoot = process.cwd();
const log = (message) => process.stderr.write(`[orb-extension] ${message}\n`);
openDoor({
  recordFile: path.join(stateDir(process.env.ORB_HOME || os.homedir(), repoRoot), RECORD_NAME),
  record: { sessionId: session.sessionId, repoRoot },
  routes: copilotRoutes(session, log),
  log,
  foreground: copilotForeground(session),
});
