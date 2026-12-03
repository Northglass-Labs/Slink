// Which packages declare an install script. CI and the image install with
// install scripts off, and a new package that declares one fails here, for a
// person to decide. Ported from the maintainers' other repositories.
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { describe, expect, it } from "vitest";
import { packagesWithInstallScripts } from "../lib/install-scripts.mjs";

describe("install scripts", () => {
  it("names each package the lockfile records with an install script, once, at any depth", () => {
    const lock = {
      lockfileVersion: 3,
      packages: {
        "": { name: "frontend", version: "0.0.0" },
        "node_modules/esbuild": { version: "0.28.2", hasInstallScript: true },
        "node_modules/fsevents": { version: "2.3.3", hasInstallScript: true },
        "node_modules/vite/node_modules/fsevents": { version: "2.3.2", hasInstallScript: true },
        "node_modules/@scope/tool": { version: "1.0.0", hasInstallScript: true },
        "node_modules/react": { version: "19.3.1" },
      },
    };
    expect(packagesWithInstallScripts(lock)).toEqual(["@scope/tool", "esbuild", "fsevents"]);
  });

  it("counts the package itself, and names a workspace by the name the lockfile gives it", () => {
    expect(packagesWithInstallScripts({ packages: { "": { name: "frontend", hasInstallScript: true } } })).toEqual(["frontend"]);
    expect(
      packagesWithInstallScripts({ packages: { "": { name: "frontend" }, "packages/helper": { name: "@app/helper", hasInstallScript: true } } }),
    ).toEqual(["@app/helper"]);
  });

  it("refuses an install script it cannot put a name to, and what is not a lockfile", () => {
    expect(() => packagesWithInstallScripts({ packages: { "": { hasInstallScript: true } } })).toThrow(/\(the root package\) without its name/);
    expect(() => packagesWithInstallScripts({})).toThrow(/not a lockfile/);
    expect(() => packagesWithInstallScripts(null)).toThrow(/not a lockfile/);
    expect(() => packagesWithInstallScripts({ packages: [] })).toThrow(/not a lockfile/);
  });

  it("lists in package.json's installScripts exactly the packages whose install scripts the lockfile records", () => {
    // The frontend folder, from this file's own path (import.meta.url is not a file address in this environment).
    const frontend = join(dirname(expect.getState().testPath), "..", "..");
    const read = (file) => JSON.parse(readFileSync(join(frontend, file), "utf8"));
    const listed = [...(read("package.json").installScripts ?? [])].sort();
    expect(packagesWithInstallScripts(read("package-lock.json"))).toEqual(listed);
    expect(listed).toEqual(["fsevents"]);
  });
});
