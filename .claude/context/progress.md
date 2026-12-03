# Slink progress

This is the project's handoff record: the active objective, what is done, the
decisions behind it, how it was checked, and what comes next. It is public, so
it names no private paths, people's addresses or machines.

## Active objective (2026-12-02)

Bring the repository onto the automation baseline, on branch
`chore/automation-baseline`, in one pull request:

- Dependabot: grouped, daily, a three-day cooldown for version updates;
  security updates (a repository setting) arrive at once.
- CI with an audit gate for each ecosystem it ships, on every pull request,
  and a strict audit every day.
- A merge job that merges passing patch and minor frontend npm updates from
  Dependabot, with the holds the maintainers' other repositories use.
- Every action pinned to a commit with its version in a comment, checked
  against its tag and GitHub's advisory database.
- `AGENTS.md` (imported by `CLAUDE.md`), `docs/DELIVERY.md`, an ADR and this
  record.

## Plan

1. Tests first: workflow and Dependabot properties, the pins checker, the
   lock drift check, the npm audit script, the install-script list, and the
   public-safety check for the agent files. Show them failing.
2. The pins checker (`scripts/workflow_pins.py`) and `.github/workflow-pins.json`.
3. `ci.yml`: action pins with full versions, `persist-credentials: false`,
   timeouts, cancel superseded pull request runs only, `npm ci
   --ignore-scripts`, the npm audit script, a pinned pip-audit, the
   `action-tags` job and the `merge-dependabot` job.
4. `audit.yml`: the strict daily audit (npm, both Python locks, both images).
5. `dependabot.yml`: daily, cooldown, small npm groups.
6. Regenerate the Python hash locks, which had drifted from
   `requirements.txt` (see Decisions), and fix cross-spawn
   (GHSA-ghv9-86vm-4v8m, critical, a development dependency through ESLint).
7. Docs, then the full suite locally, then CI on GitHub.

## Decisions

- **Python updates wait for a person.** Dependabot's pip support edits
  `requirements*.txt` only; it cannot regenerate the `uv pip compile` hash
  locks that CI and the images install. Its five merged backend updates
  (November 2026) changed nothing that runs: the locks still pinned the
  older versions (for example FastAPI 0.135.2 against a declared 0.165.0).
  A test now fails when a lock does not satisfy its `requirements*.txt`, or
  when the development lock pins a shipped package differently, and the
  locks were regenerated. Dependabot's pip pull requests therefore fail CI
  until someone regenerates the locks on them (CONTRIBUTING.md, "Dependency
  locks"). Moving to a layout Dependabot can compile (`requirements.in`
  with pip-tools) is a follow-up decision.
- **The merge job takes frontend npm updates only.** GitHub Actions updates
  change the workflow the job itself runs; pip updates cannot update the
  locks; Docker and Compose image updates are built but never run by CI.
  Each of those waits for review.
- **Build toolchain updates go to the daily run.** As in the maintainers'
  other repositories, an update that moves Vite, its plugins, Rolldown,
  esbuild, Rollup or Tailwind, or anything they run, or an indirect
  package, is labelled `daily-run` and not merged by the bot.
- **Images are audited daily and at release, not on every pull request.**
  A base image's new CVE arrives without any pull request and is fixed by a
  base refresh that waits for review; gating every pull request on it would
  also stop the npm security updates.
- **Agent instructions are public.** The earlier rule kept `AGENTS.md` and
  `CLAUDE.md` out of the public tree because they held internal notes. They
  now hold contributor-safe guidance only, and a test fails if they, this
  record or `docs/DELIVERY.md` contain a home-directory path, a personal
  mail address or a private network address.

- **Ruff keeps the project's rules.** The locks now install the Ruff that
  `requirements-dev.txt` declares (0.17.6, not the stale 0.15.21), whose
  wider default rules report about 300 findings in existing code.
  `backend/ruff.toml` selects the rules the project always used (E4, E7,
  E9, F); widening them is a separate cleanup.

## Verification (2026-12-02, before pushing)

- Red first: the new and changed tests failed before the implementation
  (backend: 8 failed and 107 errors from the missing checker, 21 passed;
  frontend: both new test files failed).
- Green: the workflow, pins and hygiene tests (136) and the frontend suite
  (51) pass; Ruff, Bandit, `pip check`, pip-audit on both locks, the npm
  audit (plain and `--strict`), the frontend build and the offline pins
  check pass.
- The regenerated locks: the backend suite passed against PostgreSQL 16,
  both production images build, and the API image started on a fresh
  database (every migration applied, `/api/health` 200, a bad login 401).
- Trivy on today's images (the daily audit's settings): fixable findings in
  the Debian bases, API 3 critical and 57 high, frontend 4 critical and 181
  high. The newest `python:3.12-slim` digest drops the API to 1 high;
  `nginx-unprivileged:1.31.7-trixie` (Dependabot's open base refresh) takes
  the frontend to 1 critical and 60 high. The first daily audit will be red
  on images until the bases are refreshed.

- First CI run on GitHub (pull request #70): every job passed but the
  action pins check. GitHub refused CI's own token (403) for
  `aquasecurity/trivy-action`'s annotated tag, which it serves to anyone
  without a token, and the check failed closed as designed. Fixed test
  first: a request whose token GitHub refuses (a 401 or 403 that is no rate
  limit) is asked once more without it. The online check then passed
  locally without a token: every tag is its pinned commit, no advisories.

- A self-review found that a `uses` the checker could not read as text
  (empty, a list, a mapping) stopped it with a bare error; it is now refused
  by name (test first).
- CI on GitHub at `addc71c`: every job passed (backend, frontend, images,
  manifests, secret scan, action pins); the merge job skipped, as it should
  for a pull request Dependabot did not open.

## Review round 1 (2026-12-02)

Correctness approved; the bypass review held #70. Fixed test first (red: 22
failed, 156 passed):

- TypeScript is held (it type-checks every image build); `vite.config.ts`
  takes `defineConfig` from Vite and Vitest's settings moved to
  `vitest.config.ts`, so the build loads only held packages (a test holds
  its imports to the held list).
- The three release jobs and the tag check are pinned whole by digest, and
  `docker/build-push-action` is never given `secrets`, `secret-envs`,
  `secret-files`, `build-args` or `ssh`; no Dockerfile mounts a secret. The
  secret-scan job's id is `secret-scan`, not `secrets`, which read as naming
  the secrets context from the merge job's `needs`.
- Malware by an advisory's own `type` (template #25); ids, versions and
  dates matched whole; the checker's source names refused characters by
  escape only (a write had put three of them in raw).
- Every tracked Markdown file is scanned for mail addresses (but the
  project's, GitHub noreply and example ones), home and scratch paths,
  private networks and private names; `docs/DEPLOYMENT.md`'s `$HOME` example
  became a generic path. Every locked package must carry hashes.
- `docs/DELIVERY.md` lists the owner's release safeguards: a required
  reviewer and a `v*.*.*` rule on the `release` environment, protected `v*`
  tags, and a dependency review since the last tag before each release.

## Review round 2 (2026-12-02)

Correctness approved `bd3307f`; the bypass review held on a new class: a new
nightly workflow with `packages: write` built `{{defaultContext}}:frontend`,
so the build action passed the job's own token into the build, and the
Dockerfile mounted it with `type=Secret`. Fixed with general rules, test
first (red: 27 failed, 192 passed; then 3 failed, 104 passed for the
build-file names):

- A job whose token can write (its own permissions, else its workflow's:
  `write-all`, any `write`, or none declared) is privileged and pinned whole,
  like one that can see a secret; the merge job is pinned now.
- `docker/build-push-action` builds a directory of this repository named as
  its context (matrix values from the job's own matrix), never the Git
  context, and never takes `github-token`. Checked against the pinned
  action's source: it adds `GIT_AUTH_TOKEN` exactly when the context starts
  with the Git context.
- Dockerfiles are read as BuildKit reads them (continuations, `# escape=`,
  any-case mount keys and types), every build file in the tree in any letter
  case, and every file a build names.
- The tests select workflows by trigger; a digest covering `env` and
  `defaults`, a workflow's `env`/`defaults` naming secrets, and upper-case
  build inputs each have a test; `tsconfig.node.json` includes
  `vitest.config.ts`.
- DELIVERY.md's known gaps say plainly that these checks are best effort
  behind review, and that the release environment's reviewer and the tag
  rules are the real protection.

## Review round 3 (2026-12-03)

Correctness approved round 2; the bypass review held on three cheap gaps,
each with a working bypass. Fixed test first, every reviewer's case red
first (red: 24 failed, 262 passed; green: 286):

- A matrix context needs an `include`-only matrix whose every entry gives
  one (`name: [api, frontend, docs]` above `include` left `docs` without a
  context, and `--print` had blessed it).
- Each context component is read with `lstat`: no symbolic link (a tracked
  `web -> ../../..` passed `is_dir()`).
- The mount check is an allowlist: a literal `cache`, `bind` or `tmpfs`,
  one type, no `$`, quote, backtick or backslash (`type=$T`, `${T}`, `$M`,
  `type="secret"` passed).
- A `# syntax=` line may name only `docker/dockerfile` pinned by digest; no
  file a build names sits behind a symbolic link.
- Guard tests: existing contexts outside the repository (`..`,
  `backend/..`, `/`, `/usr`, `backend//app`), and permissions as null, a
  list, a number, `Write` or `Write-All`, all fail closed.
- DELIVERY.md lists the rules in one place ("What reaches an image build").
  The coordinator set this as the last design round: a further hold needs
  a concrete bypass of those rules.
- Final delta (2026-12-03): one bypass, a mount split across a continuation
  line (with or without an empty line between). Fixed test first (red: 13
  failed, 93 passed; green: 300): the Dockerfile reader follows BuildKit's
  parser (no inserted space, the next line's leading whitespace kept, blank
  and comment lines skipped, lines end only at a newline, its directive
  rules), and a mount's options are an allowlist of characters ending at a
  space, a tab or the instruction's end.
- Correctness delta (2026-12-03): a byte-order mark before `# syntax=` hid
  it, and `// syntax=` was not read (BuildKit's DetectSyntax drops the mark
  and reads both comments); red 5 failed, 116 passed; green 315. Tests where
  the character ban alone refuses a cache mount (shown to fail without it).

## Python locks by pip-compile (2026-12-03, branch `chore/pip-compile`)

The second follow-up to #70 (ADR 0002): Python updates merge themselves.
`backend/requirements*.in` (the old `requirements*.txt`) compile with
pip-tools 7.6.1, Dependabot's, on Linux with Python 3.12, into hash locks
`requirements*.txt` (`--allow-unsafe --generate-hashes --strip-extras`),
seeded from the uv locks: no version moved; colorama and tzdata, Windows
only, are not in a Linux compile. Read from dependabot-core: it recompiles
each `.in` whose lock holds the dependency, in `-r` order, keeps the header,
and takes Python 3.12 from it.

- Every install is wheels only (`--only-binary :all:`); every locked package
  has a cp312 wheel for Linux amd64 and arm64, and macOS arm64 (checked).
- The merge job admits `dependabot/pip/backend/`; a Python check (gh and jq,
  as data) holds what moved outside the trees of the declared dependencies
  that moved (pip-compile's `# via` notes), and any file but the four
  requirement files. Below-1.0, the label, the merge and the summary cover
  both ecosystems; each hold step runs only for its own.
- The pins check installs `scripts/requirements.txt` (PyYAML) alone, which
  Dependabot proposes from `/scripts` and the merge job never merges.
- The audit audits every compiled lock; Dependabot's pip groups hold at most
  five each. `action-tags` and `merge-dependabot` re-pinned.
- Tests first: red 24 failed, 5 errors, 151 passed.

## Next

- Review, then merge pull request #70 (a maintainer's call).
- After it merges: comment `@dependabot rebase` on the open Dependabot pull
  requests so they run the new CI; Dependabot may also replace the frontend
  group with the new smaller groups.
- Refresh the base images (review Dependabot's base updates).
- Review, then merge the pip-compile pull request (a maintainer's call). Dependabot
  then rebases or replaces its open pip pull request (#75) in the new layout.
- Stale branches from merged or closed pull requests remain on GitHub; the
  maintainers decide whether to delete them.
