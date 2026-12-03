/**
 * The packages a lockfile records as having an install script (`hasInstallScript`), by name, sorted, each once.
 * package.json's `installScripts` must name exactly these (scripts/test/install-scripts.test.mjs), so a new package
 * with an install script fails CI and a person decides. Ported from the maintainers' other repositories.
 *
 * @param {unknown} lock A parsed package-lock.json.
 * @returns {string[]}
 */
export function packagesWithInstallScripts(lock) {
  const packages = typeof lock === "object" && lock !== null ? /** @type {{ packages?: unknown }} */ (lock).packages : undefined;
  if (typeof packages !== "object" || packages === null || Array.isArray(packages)) {
    throw new Error("This is not a lockfile.");
  }
  /** @type {Set<string>} */
  const names = new Set();
  for (const [path, entry] of Object.entries(packages)) {
    if (typeof entry !== "object" || entry === null || /** @type {{ hasInstallScript?: unknown }} */ (entry).hasInstallScript !== true) {
      continue;
    }
    // A package under node_modules is named by its path; the root and a workspace by the name the lockfile gives.
    const at = path.lastIndexOf("node_modules/");
    const name = at === -1 ? /** @type {{ name?: unknown }} */ (entry).name : path.slice(at + "node_modules/".length);
    if (typeof name !== "string" || name === "") {
      throw new Error(`The lockfile records an install script for ${path === "" ? "(the root package)" : path} without its name.`);
    }
    names.add(name);
  }
  return [...names].sort();
}
