import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join, posix } from "node:path";

/**
 * Commands a package must not install unless it is the command's known owner. npm links each package's `bin` into
 * node_modules/.bin and puts that folder first on PATH for every npm script, so a dependency whose only feature is
 * `bin: { node: "shim.sh" }` runs in Node's place during `npm run build` (`tsc -b && vite build`), in CI and in the
 * frontend image's build, and needs no install script (the bypass review of the merge jobs, 2026-12). These are never
 * a package's to install: Node and its package managers, the shells, `env`, Git and Python. The commands the
 * frontend's toolchain runs are guarded too, each with its owners, in frontend/scripts/command-owners.json, which the
 * merge job never merges.
 */
export const SHADOWING = Object.freeze([
  "node",
  "nodejs",
  "npm",
  "npx",
  "pnpm",
  "yarn",
  "corepack",
  "sh",
  "bash",
  "zsh",
  "dash",
  "env",
  "git",
  "python",
  "python3",
  "pip",
]);

/**
 * The command a `bin` key installs, as PATH finds it: npm links the key's path.basename (after `\` and `:` become `/`),
 * so `node/`, `node\` and `node:` all link `.bin/node`; APFS finds a name with Unicode case folding, so `ſh` (a long s)
 * is found for `sh` and the Kelvin sign for `k` (NFKC, then upper and lower case, folds as it does); and Windows runs a
 * `.cmd`, `.exe`, `.ps1` or `.bat` launcher by its bare name.
 *
 * @param {string} key
 * @returns {string}
 */
export function commandName(key) {
  const last = posix.basename(String(key).replace(/[\\:]/g, "/"));
  return last.normalize("NFKC").toUpperCase().toLowerCase().replace(/\.(cmd|exe|ps1|bat)$/, "");
}

/**
 * Each command a lockfile entry's `bin` installs that is one of SHADOWING, or one of `owners`' commands from a package
 * not among its owners, at any depth and from the root package too; and each entry whose `bin` cannot be read.
 *
 * @param {unknown} lock A parsed package-lock.json.
 * @param {Record<string, string[]>} owners Each toolchain command, with the packages that may install it.
 * @returns {string[]}
 */
export function shadowingCommands(lock, owners) {
  const packages = typeof lock === "object" && lock !== null ? /** @type {{ packages?: unknown }} */ (lock).packages : undefined;
  if (typeof packages !== "object" || packages === null || Array.isArray(packages)) {
    throw new Error("This is not a lockfile.");
  }
  /** @type {Map<string, string[]>} */
  const guarded = new Map(SHADOWING.map((command) => [command, []]));
  for (const [command, names] of Object.entries(owners)) {
    guarded.set(commandName(command), [...names]);
  }
  /** @type {string[]} */
  const problems = [];
  for (const [path, entry] of Object.entries(packages)) {
    if (typeof entry !== "object" || entry === null || !Object.hasOwn(entry, "bin")) {
      continue;
    }
    // Every name the entry goes by: the one the lockfile records (its package.json's, given when it differs from the
    // folder: an alias install, a git dependency, the root, a workspace) and the folder npm installed it in. Each must
    // be an owner, so neither a folder an alias borrows nor a package that calls itself eslint passes on one name.
    const at = path.lastIndexOf("node_modules/");
    const given = /** @type {{ name?: unknown }} */ (entry).name;
    const recorded = typeof given === "string" ? given : "";
    const folder = at === -1 ? "" : path.slice(at + "node_modules/".length);
    const names = [...new Set([recorded, folder].filter((each) => each !== ""))];
    const name = recorded || folder;
    const where = `${path === "" ? "(the root package)" : path} (${names.join(", ") || "?"})`;
    const bin = /** @type {{ bin?: unknown }} */ (entry).bin;
    // npm names a bin given as a string after the package, without its scope.
    const keys =
      typeof bin === "string"
        ? [name.split("/").pop() ?? ""]
        : typeof bin === "object" && bin !== null && !Array.isArray(bin)
          ? Object.keys(bin)
          : null;
    if (keys === null) {
      problems.push(`${where}: its bin cannot be read`);
      continue;
    }
    for (const key of keys) {
      const command = commandName(key);
      const allowed = guarded.get(command);
      if (allowed !== undefined && (names.length === 0 || !names.every((each) => allowed.includes(each)))) {
        problems.push(`${where} installs "${key}", which shadows ${command}`);
      }
    }
  }
  return problems;
}

/**
 * Each problem in every lockfile Git tracks under `root`, against the owners in `ownersFile` (relative to `root`). CI
 * runs it with node as its own step, before npm runs anything: npm starts every script through `sh` on a PATH that
 * puts node_modules/.bin first, so a package installing `sh` could blank a check that ran under npm.
 *
 * @param {string} root
 * @param {string} ownersFile
 * @returns {string[]}
 */
export function checkRepository(root, ownersFile) {
  const tracked = execFileSync("git", ["ls-files", "-z"], { cwd: root, encoding: "utf8" }).split("\0");
  // npm ci installs from an npm-shrinkwrap.json in place of package-lock.json when one is present, and macOS finds one
  // in any letter case, so any is refused: this reads only package-lock.json.
  const shrinkwraps = tracked.filter((file) => posix.basename(file).toLowerCase() === "npm-shrinkwrap.json");
  const lockfiles = tracked.filter((file) => file === "package-lock.json" || file.endsWith("/package-lock.json"));
  if (lockfiles.length === 0) {
    throw new Error("Git tracks no package-lock.json here.");
  }
  const owners = JSON.parse(readFileSync(join(root, ownersFile), "utf8")).commands;
  return [
    ...shrinkwraps.map((file) => `${file}: npm ci installs from an npm-shrinkwrap.json in place of package-lock.json, which is all this check reads`),
    ...lockfiles.flatMap((file) =>
      shadowingCommands(JSON.parse(readFileSync(join(root, file), "utf8")), owners).map((problem) => `${file}: ${problem}`),
    ),
  ];
}
