#!/usr/bin/env node
/**
 * npm run audit [-- --strict]
 *
 * Checks the dependencies for known vulnerabilities with `npm audit` and
 * prints one JSON line: { ok, blocking, noted }. Each advisory is listed
 * once, under the package it is about, with its own severity, whether that
 * package is in production, and the packages npm lists as vulnerable only
 * because they depend on it. Exits 1 if anything blocks:
 *   - any advisory in production: a production dependency (npm audit --omit=dev)
 *   - a high or critical advisory in a development tool
 *   - with --strict, any advisory at all (the daily check), except one that
 *     audit-accepted.json accepts until a date: listed under `accepted`
 *     instead. Only moderate, low and info advisories in development tools
 *     can be accepted, and every problem with the list (a malformed entry,
 *     one past its date, one whose advisory is no longer reported) is
 *     listed under `problems` and fails the run. Without --strict the list
 *     is not read.
 * Moderate, low and info advisories in development tools are listed under
 * `noted` without failing. In GitHub Actions each blocking finding and each
 * problem is also an error line in the log, each noted or accepted one a
 * warning line, and every finding a row in the run's summary. It needs the
 * network; if npm cannot get a report, it fails.
 */
import { appendFileSync } from "node:fs";
import { output, parseAuditArgs, realDeps, runAudit } from "./lib/audit.mjs";

try {
  const result = runAudit(parseAuditArgs(process.argv.slice(2)), realDeps);
  const { lines, summary } = output(result, process.env);
  for (const line of lines) {
    console.log(line);
  }
  if (summary !== null && process.env.GITHUB_STEP_SUMMARY) {
    appendFileSync(process.env.GITHUB_STEP_SUMMARY, summary);
  }
  if (!result.ok) {
    process.exitCode = 1;
  }
} catch (error) {
  console.error(error instanceof Error ? error.message : String(error));
  process.exitCode = 1;
}
