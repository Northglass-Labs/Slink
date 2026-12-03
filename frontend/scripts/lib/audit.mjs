// The npm audit gate, ported from the maintainers' other repositories, whose
// reviews found the cases scripts/test/audit.test.mjs holds. Left out: their
// bundle check (which builds the app to see which packages ship). Here a
// package is "in production" when `npm audit --omit=dev` reports it: the
// frontend's dependencies, which the built bundle carries.
import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

/** The package directory the script runs in: where package.json and the lockfile are. */
const ROOT = new URL("../../", import.meta.url);

const PACKAGE_NAME = /^(@[a-z0-9-~][a-z0-9-._~]*\/)?[a-z0-9-~][a-z0-9-._~]*$/i;

export const USAGE = "Usage: npm run audit [-- --strict]";

/** The strict audit's accept-list, beside package.json. */
export const ACCEPT_LIST = "audit-accepted.json";

/** How far away an entry's date may be: every acceptance is looked at again within this many days. */
export const MAX_ACCEPT_DAYS = 90;

/** @typedef {"info" | "low" | "moderate" | "high" | "critical"} Severity */

const SEVERITIES = new Set(["info", "low", "moderate", "high", "critical"]);

/**
 * An advisory as npm audit names it, in the `via` of the package it is about.
 *
 * @typedef {object} ViaAdvisory
 * @property {number} [source]  npm's number for it.
 * @property {string} [name]    The package it is about.
 * @property {string} [url]     Its address: GitHub's advisory database for every advisory npm reports today.
 * @property {Severity} severity
 */

/**
 * The part of an `npm audit --json` report this check reads: one entry per
 * vulnerable package, keyed by its name. Its `via` says why it is
 * vulnerable: an advisory about the package itself (an object), or a
 * vulnerable package it depends on (that package's name). npm lists every
 * package in such a chain, each with the worst severity that reaches it.
 *
 * @typedef {object} AuditReport
 * @property {Record<string, { name?: string, severity: Severity, via: (string | ViaAdvisory)[] }>} vulnerabilities
 */

/**
 * One advisory, as this check judges it.
 *
 * @typedef {object} Finding
 * @property {string} advisory      Its GHSA id; its address, or npm's number for it, when it has none.
 * @property {string} package       The vulnerable package: the one the advisory is about.
 * @property {Severity} severity    The advisory's own severity.
 * @property {boolean} production   The package is a production dependency (`npm audit --omit=dev` reports the
 *   advisory).
 * @property {string[]} dependents  The packages npm lists as vulnerable only because they depend on it, sorted.
 */

/**
 * @typedef {Finding & { until: string, reason: string }} AcceptedFinding  One the accept-list accepts, and until when.
 */

/**
 * @typedef {object} AuditResult
 * @property {boolean} ok         Nothing blocks, and the accept-list has no problem.
 * @property {Finding[]} blocking
 * @property {Finding[]} noted    Printed, but not failing: moderate, low and info advisories in development tools.
 * @property {AcceptedFinding[]} accepted  Strict audit only: printed, but not failing, until the entry's date.
 * @property {string[]} problems  Strict audit only: what is wrong with the accept-list. Each fails the run.
 */

/**
 * One entry of the accept-list.
 *
 * @typedef {object} Acceptance
 * @property {string} advisory  The advisory as this check names it: a GHSA id as GitHub writes it, or an address.
 * @property {string} package   The package the advisory is about.
 * @property {string} reason    Why it can wait.
 * @property {string} expires   YYYY-MM-DD: the last day (UTC) it holds.
 */

/**
 * @typedef {object} AcceptList
 * @property {string} today              YYYY-MM-DD, UTC: the day it is judged on.
 * @property {Acceptance[]} entries      The well-formed entries.
 * @property {string[]} problems         What is wrong with the file or an entry; such an entry is not used.
 */

const NOT_A_REPORT = "npm audit printed something that is not a report.";

/** GitHub's address for an advisory, which npm gives every advisory it reports. */
const GITHUB_ADVISORY = /^https:\/\/github\.com\/advisories\/(GHSA(?:-[0-9a-z]{4}){3})$/i;

/**
 * An advisory's name in this check's output: its GHSA id (as GitHub writes
 * it) when its address is GitHub's, its address when it is another, and
 * npm's number for it when it has no address.
 *
 * @param {ViaAdvisory} via
 * @returns {string}
 */
export function advisoryId(via) {
  if (typeof via.url === "string" && via.url !== "") {
    const ghsa = GITHUB_ADVISORY.exec(via.url)?.[1];
    return ghsa ? `GHSA${ghsa.slice(4).toLowerCase()}` : via.url;
  }
  return `npm advisory ${via.source}`;
}

/**
 * Whether one item of a `via` list is something this check can read: a
 * package's name, or an advisory with a known severity and an address or
 * npm's number.
 *
 * @param {unknown} via
 */
function readableVia(via) {
  if (typeof via === "string") {
    return via !== "";
  }
  if (typeof via !== "object" || via === null) {
    return false;
  }
  const { severity, url, source } = /** @type {{ severity?: unknown, url?: unknown, source?: unknown }} */ (via);
  return (
    typeof severity === "string" &&
    SEVERITIES.has(severity) &&
    ((typeof url === "string" && url !== "") || typeof source === "number")
  );
}

/**
 * @param {string[]} argv The arguments after the script name.
 * @returns {{ strict: boolean }}
 */
export function parseAuditArgs(argv) {
  if (argv.length > 1 || (argv.length === 1 && argv[0] !== "--strict")) {
    throw new Error(USAGE);
  }
  return { strict: argv.length === 1 };
}

/**
 * The report in what `npm audit --json` printed. A local npm wrapper may print
 * notice lines around it, so the report is the text from the first `{` to the
 * last `}`. Anything that is not a report throws,
 * npm's own error included (its shape when the registry cannot be reached), so
 * the check fails rather than passing on no information.
 *
 * @param {string} stdout
 * @returns {AuditReport}
 */
export function parseAuditReport(stdout) {
  const start = stdout.indexOf("{");
  const end = stdout.lastIndexOf("}");
  if (start === -1 || end < start) {
    throw new Error("npm audit printed no report.");
  }

  /** @type {unknown} */
  let parsed;
  try {
    parsed = JSON.parse(stdout.slice(start, end + 1));
  } catch {
    throw new Error(NOT_A_REPORT);
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    throw new Error(NOT_A_REPORT);
  }

  const object = /** @type {{ error?: { summary?: string, code?: string }, message?: string, vulnerabilities?: unknown }} */ (parsed);
  if (object.error) {
    const reason = object.error.summary || object.message || object.error.code || "no reason given";
    throw new Error(`npm audit could not get a report: ${reason}`);
  }

  const { vulnerabilities } = object;
  if (typeof vulnerabilities !== "object" || vulnerabilities === null || Array.isArray(vulnerabilities)) {
    throw new Error(NOT_A_REPORT);
  }
  for (const entry of Object.values(vulnerabilities)) {
    const { severity, via } =
      typeof entry === "object" && entry !== null ? /** @type {{ severity?: unknown, via?: unknown }} */ (entry) : {};
    if (typeof severity !== "string" || !SEVERITIES.has(severity) || !Array.isArray(via) || !via.every(readableVia)) {
      throw new Error(NOT_A_REPORT);
    }
  }
  return /** @type {AuditReport} */ (object);
}

/**
 * @typedef {{ advisory: string, package: string, severity: Severity, dependents: Set<string> }} Reported
 */

/** One advisory about one package: an advisory can name more than one package. */
const keyOf = (/** @type {{ advisory: string, package: string }} */ advisory) => `${advisory.advisory} ${advisory.package}`;

/**
 * Every advisory in a report, once, keyed by `keyOf`, with the packages npm
 * lists as vulnerable through it: those whose `via` chain reaches it. A
 * package whose chain reaches no advisory fails the check rather than being
 * left out.
 *
 * @param {AuditReport} report
 * @returns {Map<string, Reported>}
 */
function advisoriesIn(report) {
  const entries = report.vulnerabilities;
  /** @type {(via: ViaAdvisory, key: string) => Reported} */
  const reported = (via, key) => ({
    advisory: advisoryId(via),
    package: via.name ?? entries[key]?.name ?? key,
    severity: via.severity,
    dependents: new Set(),
  });

  /** @type {Map<string, Reported>} */
  const found = new Map();
  for (const [key, entry] of Object.entries(entries)) {
    for (const via of entry.via) {
      if (typeof via !== "string") {
        const advisory = reported(via, key);
        if (!found.has(keyOf(advisory))) {
          found.set(keyOf(advisory), advisory);
        }
      }
    }
  }

  for (const [start, entry] of Object.entries(entries)) {
    const name = entry.name ?? start;
    /** @type {Set<string>} */
    const reached = new Set();
    const seen = new Set();
    const queue = [start];
    for (let key = queue.pop(); key !== undefined; key = queue.pop()) {
      if (seen.has(key)) {
        continue;
      }
      seen.add(key);
      for (const via of entries[key]?.via ?? []) {
        if (typeof via === "string") {
          queue.push(via);
        } else {
          reached.add(keyOf(reported(via, key)));
        }
      }
    }
    if (reached.size === 0) {
      throw new Error(`npm audit listed ${name} as vulnerable without naming an advisory.`);
    }
    for (const key of reached) {
      const advisory = /** @type {Reported} */ (found.get(key));
      if (advisory.package !== name) {
        advisory.dependents.add(name);
      }
    }
  }
  return found;
}

/** Orders findings by package, then advisory, so the output reads the same every run. */
const byPackage = (/** @type {Finding} */ a, /** @type {Finding} */ b) => {
  const [left, right] = [`${a.package}\0${a.advisory}`, `${b.package}\0${b.advisory}`];
  return left < right ? -1 : left > right ? 1 : 0;
};

/**
 * Judges each advisory of the full report once, by its own severity and by
 * the package it is about. Blocking: any advisory in production, and high or
 * critical ones anywhere; in strict mode, every advisory. A gate on moderate
 * advisories in development tools could block every pull request, the fix
 * included, so those are noted instead.
 *
 * Production is what the production report has (the package is a
 * production dependency).
 *
 * In strict mode the accept-list may accept an advisory until its date: it
 * is reported, not failing. It accepts only what --strict alone would fail
 * on (moderate, low and info advisories in development tools), never what
 * fails every pull request and release too. Every problem with the list
 * fails the run: a malformed entry, one past its date, one whose advisory is
 * no longer reported, one for what it cannot accept. Without --strict the
 * list is not read: what it could accept is only noted there anyway, and a
 * pull request that fixes an advisory, leaving its entry behind, must pass.
 *
 * @param {{ all: AuditReport, production: AuditReport }} reports
 * @param {{ strict: boolean, acceptList?: AcceptList }} options
 * @returns {AuditResult}
 */
export function judgeAudit({ all, production }, { strict, acceptList }) {
  const found = advisoriesIn(all);
  const inProduction = advisoriesIn(production);
  for (const [key, advisory] of inProduction) {
    const known = found.get(key);
    if (known) {
      advisory.dependents.forEach((name) => known.dependents.add(name));
    } else {
      found.set(key, advisory);
    }
  }

  /** @type {Finding[]} */
  const findings = [...found.values()]
    .map((advisory) => ({
      advisory: advisory.advisory,
      package: advisory.package,
      severity: advisory.severity,
      production: inProduction.has(keyOf(advisory)),
      dependents: [...advisory.dependents].sort(),
    }))
    .sort(byPackage);

  const { acceptances, problems } = strict && acceptList ? accept(findings, acceptList) : { acceptances: new Map(), problems: [] };

  /** @type {Finding[]} */
  const blocking = [];
  /** @type {Finding[]} */
  const noted = [];
  /** @type {AcceptedFinding[]} */
  const accepted = [];
  for (const finding of findings) {
    const acceptance = acceptances.get(keyOf(finding));
    if (acceptance) {
      accepted.push({ ...finding, until: acceptance.expires, reason: acceptance.reason });
    } else {
      (strict || blocksAlways(finding) ? blocking : noted).push(finding);
    }
  }
  return { ok: blocking.length === 0 && problems.length === 0, blocking, noted, accepted, problems };
}

/** A GHSA id, in any case. */
const GHSA_ID = /^GHSA(?:-[0-9a-z]{4}){3}$/i;

/**
 * An accept-list entry's advisory as this check names advisories: a GHSA id,
 * or GitHub's address for one, as the id GitHub writes; any other https
 * address as it is. Null for anything else.
 *
 * @param {unknown} value
 * @returns {string | null}
 */
function acceptedAdvisory(value) {
  if (typeof value !== "string") {
    return null;
  }
  const text = value.trim();
  const ghsa = GHSA_ID.test(text) ? text : GITHUB_ADVISORY.exec(text)?.[1];
  if (ghsa) {
    return `GHSA${ghsa.slice(4).toLowerCase()}`;
  }
  return /^https:\/\/\S+$/.test(text) ? text : null;
}

/**
 * The day number (days since 1970-01-01) of a real date written YYYY-MM-DD,
 * or null.
 *
 * @param {unknown} text
 * @returns {number | null}
 */
function dayOf(text) {
  const match = typeof text === "string" ? /^(\d{4})-(\d{2})-(\d{2})$/.exec(text) : null;
  if (!match) {
    return null;
  }
  const [year, month, day] = [Number(match[1]), Number(match[2]), Number(match[3])];
  const date = new Date(Date.UTC(year, month - 1, day));
  const real = date.getUTCFullYear() === year && date.getUTCMonth() === month - 1 && date.getUTCDate() === day;
  return real ? date.getTime() / 86_400_000 : null;
}

const ENTRY_KEYS = ["advisory", "package", "reason", "expires"];

/**
 * Reads the accept-list: advisories the strict audit reports without
 * failing, each until a date. The file is JSON:
 *
 *   { "//": "a note", "accepted": [{ "advisory": "GHSA-xxxx-xxxx-xxxx",
 *     "package": "minimatch", "reason": "...", "expires": "2027-01-15" }] }
 *
 * `advisory` is the GHSA id (or GitHub's address for it; another advisory's
 * https address as the audit prints it), `package` the package it is about,
 * as the audit prints them; `reason` says why it can wait; `expires`, the
 * last day it holds, at most MAX_ACCEPT_DAYS after today. An absent file is
 * an empty list. Whatever is wrong is a problem, and such an entry is not
 * used. Whether an entry has run out, or its advisory is still reported,
 * judgeAudit decides.
 *
 * @param {string | null} text The file's text; null when there is none.
 * @param {string} today YYYY-MM-DD, in UTC.
 * @returns {AcceptList}
 */
export function parseAcceptList(text, today) {
  /** @type {AcceptList} */
  const list = { today, entries: [], problems: [] };
  if (text === null) {
    return list;
  }
  /** @type {unknown} */
  let parsed;
  try {
    parsed = JSON.parse(text);
  } catch {
    list.problems.push(`${ACCEPT_LIST} is not JSON.`);
    return list;
  }
  const file = typeof parsed === "object" && parsed !== null && !Array.isArray(parsed) ? /** @type {Record<string, unknown>} */ (parsed) : null;
  for (const key of Object.keys(file ?? {}).filter((key) => key !== "accepted" && key !== "//")) {
    list.problems.push(`${ACCEPT_LIST}: unknown key "${key}"; the file holds "accepted" (the list) and "//" (a note).`);
  }
  if (!file || !Array.isArray(file.accepted)) {
    list.problems.push(`${ACCEPT_LIST} must be an object with its list under "accepted".`);
    return list;
  }

  const seen = new Set();
  file.accepted.forEach((/** @type {unknown} */ item, index) => {
    const problem = (/** @type {string} */ text) => list.problems.push(`${ACCEPT_LIST}, entry ${index + 1}: ${text}`);
    if (typeof item !== "object" || item === null || Array.isArray(item)) {
      problem("must be an object with advisory, package, reason and expires.");
      return;
    }
    const fields = /** @type {Record<string, unknown>} */ (item);
    const before = list.problems.length;
    for (const key of Object.keys(fields).filter((key) => !ENTRY_KEYS.includes(key))) {
      problem(`unknown key "${key}"; an entry has advisory, package, reason and expires.`);
    }
    const advisory = acceptedAdvisory(fields.advisory);
    if (advisory === null) {
      problem("advisory must be a GHSA id (GHSA-xxxx-xxxx-xxxx) or the advisory's https address.");
    }
    if (typeof fields.package !== "string" || !PACKAGE_NAME.test(fields.package)) {
      problem("package must be the npm name of the package the advisory is about.");
    }
    if (typeof fields.reason !== "string" || fields.reason.trim() === "") {
      problem("reason must say why the advisory can wait.");
    }
    const expires = dayOf(fields.expires);
    const days = expires === null ? 0 : expires - /** @type {number} */ (dayOf(today));
    if (expires === null) {
      problem("expires must be a date, written YYYY-MM-DD.");
    } else if (days > MAX_ACCEPT_DAYS) {
      problem(`expires is ${fields.expires}, ${days} days away; it can be at most ${MAX_ACCEPT_DAYS}, so the advisory is looked at again.`);
    }
    if (list.problems.length > before) {
      return;
    }
    const entry = {
      advisory: /** @type {string} */ (advisory),
      package: /** @type {string} */ (fields.package),
      reason: /** @type {string} */ (fields.reason),
      expires: /** @type {string} */ (fields.expires),
    };
    if (seen.has(keyOf(entry))) {
      problem(`${entry.advisory} in ${entry.package} is already listed.`);
      return;
    }
    seen.add(keyOf(entry));
    list.entries.push(entry);
  });
  return list;
}

/** Whether a finding fails the run without --strict: it is in production, or high or critical. */
const blocksAlways = (/** @type {Finding} */ finding) =>
  finding.production || finding.severity === "high" || finding.severity === "critical";

/**
 * Which findings the accept-list accepts, and what is wrong with it, for the
 * strict audit (see judgeAudit).
 *
 * @param {Finding[]} findings
 * @param {AcceptList} list
 * @returns {{ acceptances: Map<string, Acceptance>, problems: string[] }}
 */
function accept(findings, list) {
  const reported = new Map(findings.map((finding) => [keyOf(finding), finding]));
  const today = /** @type {number} */ (dayOf(list.today));
  /** @type {Map<string, Acceptance>} */
  const acceptances = new Map();
  const problems = [...list.problems];
  for (const entry of list.entries) {
    const finding = reported.get(keyOf(entry));
    const named = `${entry.advisory} in ${entry.package}`;
    if (!finding) {
      const elsewhere = findings.filter((other) => other.advisory === entry.advisory).map((other) => other.package);
      problems.push(
        elsewhere.length > 0
          ? `${ACCEPT_LIST}: ${entry.advisory} is reported in ${elsewhere.join(", ")}, not ${entry.package}. An entry names the package the advisory is about.`
          : `${ACCEPT_LIST}: ${named} is no longer reported. Remove its entry.`,
      );
    } else if (blocksAlways(finding)) {
      const why = [finding.severity === "high" || finding.severity === "critical" ? finding.severity : "", finding.production ? "in production code" : ""]
        .filter((part) => part !== "")
        .join(" and ");
      problems.push(
        `${ACCEPT_LIST}: ${named} cannot be accepted: it is ${why}, so it fails every pull request and release too. ` +
          "Fix it, or override the package (docs/DELIVERY.md, section Fixing an advisory).",
      );
    } else if (/** @type {number} */ (dayOf(entry.expires)) < today) {
      problems.push(
        `${ACCEPT_LIST}: ${named} was accepted until ${entry.expires}. ` +
          `Fix it, or renew the entry with a reason and a date at most ${MAX_ACCEPT_DAYS} days away.`,
      );
    } else {
      acceptances.set(keyOf(entry), entry);
    }
  }
  return { acceptances, problems };
}

/**
 * The arguments for `npm audit`. npm's own configuration can make it report
 * nothing (`offline`) or leave dependencies out (`NODE_ENV=production`, an
 * `omit` setting), and the check would then pass on no information, so these
 * say explicitly that it must ask the registry, about which dependencies.
 *
 * `cache` is a folder this call alone uses. npm reuses an advisory it has
 * cached (@npmcli/metavuln-calculator) while the vulnerable range is
 * unchanged, so an advisory whose severity was raised later would still read
 * as the old one from a restored npm cache (setup-node's `cache: npm` keeps
 * one): a high advisory reported as moderate, and the gate passing.
 *
 * @param {boolean} omitDev The production report: everything but development tools.
 * @param {string} cache An empty folder for npm's cache.
 * @returns {string[]}
 */
export function npmAuditArgs(omitDev, cache) {
  return [
    "audit",
    "--json",
    "--no-offline",
    "--cache",
    cache,
    omitDev ? "--omit=dev" : "--include=dev",
    "--include=optional",
    "--include=peer",
  ];
}

/**
 * Runs `npm audit` and returns what it printed on stdout, with a new empty
 * cache folder for each call, removed afterwards. npm exits non-zero when it
 * finds something; only the report decides.
 *
 * @param {{ spawn?: typeof spawnSync, cwd?: URL | string }} [options]
 * @returns {(omitDev: boolean) => string}
 */
export function makeNpmAudit({ spawn = spawnSync, cwd = ROOT } = {}) {
  return (omitDev) => {
    const cache = mkdtempSync(join(tmpdir(), "npm-audit-cache-"));
    try {
      return spawn("npm", npmAuditArgs(omitDev, cache), { cwd, encoding: "utf8", maxBuffer: 64 * 1024 * 1024 }).stdout ?? "";
    } finally {
      rmSync(cache, { recursive: true, force: true });
    }
  };
}

/**
 * @typedef {object} AuditDeps
 * @property {(omitDev: boolean) => string} npmAudit What `npm audit --json` printed on stdout.
 * @property {() => string | null} readAcceptList The accept-list's text; null when there is no file.
 * @property {() => string} today Today's date in UTC, YYYY-MM-DD.
 */

/**
 * Reads the full report and the production-only report and judges them; in
 * strict mode, with the accept-list.
 *
 * @param {{ strict: boolean }} options
 * @param {AuditDeps} deps
 * @returns {AuditResult}
 */
export function runAudit({ strict }, deps) {
  const all = parseAuditReport(deps.npmAudit(false));
  const production = parseAuditReport(deps.npmAudit(true));
  const acceptList = strict ? parseAcceptList(deps.readAcceptList(), deps.today()) : undefined;
  return judgeAudit({ all, production }, { strict, acceptList });
}

/** @type {AuditDeps} */
export const realDeps = {
  npmAudit: makeNpmAudit(),
  readAcceptList: () => {
    const file = new URL(ACCEPT_LIST, ROOT);
    return existsSync(file) ? readFileSync(file, "utf8") : null;
  },
  today: () => new Date().toISOString().slice(0, 10),
};

/** GitHub's encoding for a workflow command's message, so no value can end the line or start a command. */
const escapeData = (/** @type {string} */ text) => text.replaceAll("%", "%25").replaceAll("\r", "%0D").replaceAll("\n", "%0A");

/** "a", "a and b", "a, b and c". */
const listed = (/** @type {string[]} */ names) =>
  names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;

/** @param {Finding} finding */
const describeFinding = (finding) =>
  `${finding.advisory} in ${finding.package}: ${finding.severity} advisory in ` +
  `${finding.production ? "production code" : "a development tool"}` +
  `${finding.dependents.length > 0 ? `, used by ${listed(finding.dependents)}` : ""}.`;

/**
 * Lines for the Actions log: an error for each blocking finding, a warning
 * for each noted or accepted one, so it is seen on every run, not only in
 * the JSON, and an error for each problem with the accept-list.
 *
 * @param {AuditResult} result
 * @returns {string[]}
 */
export function annotations({ blocking, noted, accepted, problems }) {
  const line = (/** @type {string} */ kind, /** @type {Finding} */ finding, /** @type {string} */ verdict) =>
    `::${kind} title=npm audit::${escapeData(`${describeFinding(finding)} ${verdict}`)}`;
  return [
    ...blocking.map((finding) => line("error", finding, "It blocks.")),
    ...noted.map((finding) => line("warning", finding, "Noted, not blocking: fix it when you can.")),
    ...accepted.map((finding) => line("warning", finding, `Accepted until ${finding.until}: ${finding.reason}`)),
    ...problems.map((problem) => `::error title=npm audit accept-list::${escapeData(problem)}`),
  ];
}

/**
 * The run's summary: every finding in a table, blocking ones first, each
 * GitHub advisory linked to its page; then what the accept-list accepted,
 * with each reason, and every problem with it.
 *
 * @param {AuditResult} result
 * @returns {string}
 */
export function stepSummary({ blocking, noted, accepted, problems }) {
  const cell = (/** @type {string} */ text) => text.replaceAll("|", "\\|").replace(/[\r\n]+/g, " ");
  const line = (/** @type {string} */ text) => text.replace(/[\r\n]+/g, " ");
  const advisory = (/** @type {string} */ id) => (GHSA_ID.test(id) ? `[${id}](https://github.com/advisories/${id})` : cell(id));
  const row = (/** @type {Finding} */ finding, /** @type {string} */ blocks) =>
    `| ${advisory(finding.advisory)} | ${cell(finding.package)} | ${finding.severity} | ${finding.production ? "yes" : "no"} | ` +
    `${blocks} | ${cell(finding.dependents.join(", "))} |`;
  const table =
    blocking.length + noted.length + accepted.length === 0
      ? ["No known vulnerabilities.", ""]
      : [
          "| Advisory | Package | Severity | Production | Blocks | Used by |",
          "|---|---|---|---|---|---|",
          ...blocking.map((finding) => row(finding, "yes")),
          ...noted.map((finding) => row(finding, "no")),
          ...accepted.map((finding) => row(finding, `no, accepted until ${finding.until}`)),
          "",
        ];
  const reasons =
    accepted.length === 0
      ? []
      : [
          `Accepted in ${ACCEPT_LIST}:`,
          "",
          ...accepted.map((finding) => line(`- ${finding.advisory} in ${finding.package}, until ${finding.until}: ${finding.reason}`)),
          "",
        ];
  const listProblems = problems.length === 0 ? [] : [`Problems with ${ACCEPT_LIST} (each fails the run):`, "", ...problems.map((problem) => line(`- ${problem}`)), ""];
  return ["### npm audit", "", ...table, ...reasons, ...listProblems].join("\n");
}

/**
 * What `npm run audit` prints and writes: the JSON line; in GitHub Actions
 * (GITHUB_ACTIONS=true), an annotation line for each finding after it; and
 * the step summary, when Actions names a file for it (GITHUB_STEP_SUMMARY).
 *
 * @param {AuditResult} result
 * @param {Record<string, string | undefined>} env
 * @returns {{ lines: string[], summary: string | null }}
 */
export function output(result, env) {
  return {
    lines: [JSON.stringify(result), ...(env.GITHUB_ACTIONS === "true" ? annotations(result) : [])],
    summary: env.GITHUB_STEP_SUMMARY ? stepSummary(result) : null,
  };
}
