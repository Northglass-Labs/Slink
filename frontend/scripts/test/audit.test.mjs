// The npm audit gate (scripts/audit.mjs), ported with its tests from the
// maintainers' other repositories, where review found the cases below.
import { existsSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { describe, expect, it } from "vitest";
import {
  ACCEPT_LIST,
  judgeAudit,
  makeNpmAudit,
  npmAuditArgs,
  parseAcceptList,
  parseAuditArgs,
  parseAuditReport,
  runAudit,
} from "../lib/audit.mjs";

const ghsa = "GHSA-aaaa-bbbb-cccc";
const advisory = (severity, name = "tool") => ({
  source: 1,
  name,
  url: `https://github.com/advisories/${ghsa}`,
  severity,
});
const report = (vulnerabilities) => JSON.stringify({ vulnerabilities });
const empty = report({});
const devOnly = (severity) => report({ tool: { name: "tool", severity, via: [advisory(severity)] } });
const TODAY = "2026-12-02";

// The frontend folder, from the running test file's own path (import.meta.url is not a file address in this environment).
const frontend = () => join(dirname(expect.getState().testPath), "..", "..");

const deps = (all, production, acceptText = null) => ({
  npmAudit: (omitDev) => (omitDev ? production : all),
  readAcceptList: () => acceptText,
  today: () => TODAY,
});

describe("npm audit gate", () => {
  it("passes a clean report, strict or not", () => {
    expect(runAudit({ strict: false }, deps(empty, empty)).ok).toBe(true);
    expect(runAudit({ strict: true }, deps(empty, empty)).ok).toBe(true);
  });

  it("notes a moderate advisory in a development tool, and blocks on it only in the strict audit", () => {
    const all = devOnly("moderate");
    const lenient = runAudit({ strict: false }, deps(all, empty));
    expect(lenient.ok).toBe(true);
    expect(lenient.noted).toHaveLength(1);
    const strict = runAudit({ strict: true }, deps(all, empty));
    expect(strict.ok).toBe(false);
    expect(strict.blocking[0].advisory).toBe(ghsa);
  });

  it("blocks every audit on a high or critical advisory in a development tool", () => {
    expect(runAudit({ strict: false }, deps(devOnly("high"), empty)).ok).toBe(false);
    expect(runAudit({ strict: false }, deps(devOnly("critical"), empty)).ok).toBe(false);
  });

  it("blocks every audit on any advisory in what ships", () => {
    const all = devOnly("low");
    const result = runAudit({ strict: false }, deps(all, all));
    expect(result.ok).toBe(false);
    expect(result.blocking[0].production).toBe(true);
  });

  it("lists a dependent under the package the advisory is about", () => {
    const all = report({
      tool: { name: "tool", severity: "moderate", via: [advisory("moderate")] },
      wrapper: { name: "wrapper", severity: "moderate", via: ["tool"] },
    });
    const result = judgeAudit({ all: parseAuditReport(all), production: parseAuditReport(empty) }, { strict: true });
    expect(result.blocking).toHaveLength(1);
    expect(result.blocking[0].dependents).toEqual(["wrapper"]);
  });

  it("fails, rather than passes, on a report npm could not produce", () => {
    expect(() => parseAuditReport("")).toThrow(/no report/);
    expect(() => parseAuditReport(JSON.stringify({ error: { summary: "offline" } }))).toThrow(/offline/);
    expect(() => parseAuditReport("{}")).toThrow(/not a report/);
    expect(() => parseAuditReport(report({ tool: { severity: "high", via: [{}] } }))).toThrow(/not a report/);
  });

  it("ignores a notice line a local npm wrapper prints around the report", () => {
    expect(parseAuditReport(`notice\n${empty}\nnotice`).vulnerabilities).toEqual({});
  });

  it("accepts a development-tool advisory until its date, in the strict audit only", () => {
    const all = devOnly("moderate");
    const list = JSON.stringify({ accepted: [{ advisory: ghsa, package: "tool", reason: "no fix yet", expires: "2026-12-20" }] });
    const strict = runAudit({ strict: true }, deps(all, empty, list));
    expect(strict.ok).toBe(true);
    expect(strict.accepted).toHaveLength(1);
  });

  it("fails the run on an expired entry, a stale entry and an entry for what ships", () => {
    const entry = (expires) => JSON.stringify({ accepted: [{ advisory: ghsa, package: "tool", reason: "r", expires }] });
    const dev = devOnly("moderate");
    expect(runAudit({ strict: true }, deps(dev, empty, entry("2026-11-01"))).ok).toBe(false);
    expect(runAudit({ strict: true }, deps(empty, empty, entry("2026-12-20"))).problems[0]).toMatch(/no longer reported/);
    expect(runAudit({ strict: true }, deps(dev, dev, entry("2026-12-20"))).problems[0]).toMatch(/cannot be accepted/);
  });

  it("keeps an entry's date at most 90 days away and checks the list's keys", () => {
    const far = parseAcceptList(
      JSON.stringify({ accepted: [{ advisory: ghsa, package: "tool", reason: "r", expires: "2027-12-31" }] }),
      TODAY,
    );
    expect(far.problems[0]).toMatch(/at most 90/);
    expect(parseAcceptList("not json", TODAY).problems[0]).toMatch(/not JSON/);
    expect(parseAcceptList(JSON.stringify({ accepted: [], extra: 1 }), TODAY).problems[0]).toMatch(/unknown key/);
    expect(parseAcceptList(null, TODAY).entries).toEqual([]);
  });

  it("fixes its arguments and npm's command line", () => {
    expect(parseAuditArgs(["--strict"])).toEqual({ strict: true });
    expect(parseAuditArgs([])).toEqual({ strict: false });
    expect(() => parseAuditArgs(["--loose"])).toThrow(/Usage/);
    expect(npmAuditArgs(true, "/c")).toContain("--omit=dev");
    expect(npmAuditArgs(false, "/c")).toContain("--include=dev");
    expect(npmAuditArgs(false, "/c")).toContain("--no-offline");
  });

  it("gives every npm audit call its own empty cache, removed afterwards", () => {
    // npm reuses a cached advisory while its range is unchanged, so a restored npm cache could report a re-rated
    // advisory at its old severity. A fresh cache per call cannot.
    const seen = [];
    const spawn = (command, args) => {
      const cache = args[args.indexOf("--cache") + 1];
      seen.push({ command, args, cache, existed: existsSync(cache) });
      return { stdout: empty };
    };
    const audit = makeNpmAudit({ spawn, cwd: "." });
    audit(false);
    audit(true);
    expect(seen).toHaveLength(2);
    for (const call of seen) {
      expect(call.command).toBe("npm");
      expect(call.args).toContain("--cache");
      expect(call.existed).toBe(true);
      expect(existsSync(call.cache)).toBe(false);
    }
    expect(seen[0].cache).not.toBe(seen[1].cache);
  });

  it("removes the cache folder when npm cannot start", () => {
    let cache;
    const spawn = (_command, args) => {
      cache = args[args.indexOf("--cache") + 1];
      throw new Error("spawn failed");
    };
    expect(() => makeNpmAudit({ spawn, cwd: "." })(false)).toThrow(/spawn failed/);
    expect(existsSync(cache)).toBe(false);
  });

  it("keeps this repository's accept-list empty and well formed", () => {
    const text = readFileSync(join(frontend(), ACCEPT_LIST), "utf8");
    const list = parseAcceptList(text, TODAY);
    expect(list.problems).toEqual([]);
    expect(list.entries).toEqual([]);
  });

  it("is what npm run audit runs", () => {
    const pkg = JSON.parse(readFileSync(join(frontend(), "package.json"), "utf8"));
    expect(pkg.scripts.audit).toBe("node scripts/audit.mjs");
  });
});
