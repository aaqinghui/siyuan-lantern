// Count only actual invocation of this checkout's ZIP builder.
import {appendFileSync,realpathSync} from "node:fs";
import {resolve,basename} from "node:path";
const entry = process.argv[1];
if (entry && basename(entry) === "plugin.mjs" && process.env.GITHUB_WORKSPACE &&
    realpathSync(entry) === realpathSync(resolve(process.env.GITHUB_WORKSPACE, "platform/tools/plugin.mjs"))) {
  appendFileSync(resolve(process.env.RUNNER_TEMP, "trial-zip-builds"), "1\n");
}
