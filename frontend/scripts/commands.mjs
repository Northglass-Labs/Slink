// The commands check (scripts/lib/commands.mjs): no package in any tracked lockfile installs a command that shadows
// node, a shell, a package manager or the toolchain, but from its known owner in scripts/command-owners.json. CI runs
// this with node as its own step, right after `npm ci --ignore-scripts` and before any npm or npx step: npm starts
// every script through `sh` on a PATH with node_modules/.bin first, so a package installing `sh` could blank the check
// if it ran under npm.
import { fileURLToPath } from "node:url";
import { checkRepository } from "./lib/commands.mjs";

const problems = checkRepository(fileURLToPath(new URL("../..", import.meta.url)), "frontend/scripts/command-owners.json");
if (problems.length > 0) {
  for (const problem of problems) console.error(problem);
  process.exit(1);
}
console.log("commands: no package installs a command that shadows node, a shell, a package manager or the toolchain");
