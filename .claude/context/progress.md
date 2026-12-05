# Slink progress

This is the project's handoff record: the active objective, what is done, the
decisions behind it, how it was checked, and what comes next. It is public, so
it names no private paths, people's addresses or machines.

## Where things stand (2026-12-05)

- `main` is at `73b26f3` (#91, the minimatch 11.0.10 fix). CI on `main`
  passed, and the daily Audit workflow passed on 2026-12-05.
- Nothing is deployed from this repository: the maintainers run no copy.
  No version tag, GitHub release or GHCR image exists yet; the release
  workflow publishes images only when a `v*.*.*` tag is pushed.
- Merged since the automation baseline (#70): the base-image refresh, the
  pip-compile locks (ADR 0002), the review residuals (#85), Compose's
  PostgreSQL 16 pin (#88), the command check (#89) and the minimatch fix
  (#91).
- Open, the owner's: the release environment's required reviewer and
  `v*.*.*` deployment rule, and the protected `v*` tag ruleset (open since
  2026-12-02; see `docs/DELIVERY.md`, "The owner's steps for the release,
  once"). Until they are set, anyone who can push a `v*.*.*` tag can publish
  images, so the first tag waits for them.
- Open, held for review: Dependabot pull requests #72, #73, #82, #87 and #90
  (check `gh pr list` for the current set). The daily maintenance run that
  would handle `daily-run` updates is not active yet, so they accumulate.
- Open, for one later sweep pull request: a lockfile named like
  `package-lock.json` in another letter case, and a job- or workflow-level
  `env` or `defaults` that changes how the command check runs (see
  "Commands packages install" below).
- Stale branches from merged or closed pull requests remain on GitHub; the
  maintainers decide whether to delete them.

## History

Everything below is the record as it stood when each piece landed. Its
"Active objective" and "Next" sections are finished work, kept for the
reasoning.

## Active objective (2026-12-02, done: merged as #70)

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

## Base images (2026-12-03, branch `chore/base-images`)

#70 merged as `69ba826`. The first follow-up: the daily audit's image scans.
Scanned locally as the release scans (Trivy 0.70.0, fixable critical and
high): the newest bases alone (python:3.12-slim 5b5fe80, #71's digest;
nginx-unprivileged 1.31.7-trixie, #66's) still left libzstd1 (high) in the
API and libbrotli1 (critical) and sixty highs in the frontend, all fixed in
Debian's security updates but not yet in the base images. Both images now
take those updates at build (`apt-get upgrade`), and both scan clean. Test
first (red on the old Dockerfiles; green: 316). #66 and #71 are superseded
by the same digests; Dependabot closes them once main has them.

### #77 review round (2026-12-03)

The review held on one must-fix: the release scanned a no-cache amd64
candidate, then built the image it pushed separately, from the Actions
cache, for amd64 and arm64. The `apt-get upgrade` layer is keyed on its
text and the base digest, so a later release would reuse a stale cached
layer while the fresh candidate scanned 0/0, and arm64 was never scanned.
Fixed, test first (red: 3 failed, 42 passed; green: 318):

- One build of both platforms (arm64 under the QEMU emulator BuildKit's own
  image carries) with no cache, pushed to a registry of the job's own
  (`registry:3` by digest, as a service on localhost:5000).
- Trivy scans each platform there by the build's digest (`TRIVY_PLATFORM`,
  `TRIVY_IMAGE_SRC=remote`), with no cached database.
- Only then the GHCR login, and `docker buildx imagetools create` copies that
  digest to the version's tag; the step fails unless GHCR names the same
  digest, and the attestation names it.
- No step reads or writes the Actions cache. The daily audit's image job is
  the release's steps up to its last scan (a test holds them the same), so
  it scans both platforms too. `build-and-publish` re-pinned.
- Round 2 (bypass review held on credential timing): trivy-action handed
  the job's token to setup-trivy, whose checkout kept it on disk from the
  first scan on, with Trivy on PATH for every later step. Now each scan is
  `docker run` of `aquasec/trivy:0.70.0` pinned by digest with nothing of
  the runner's but the host network; no workflow uses trivy-action or
  setup-trivy (a test); before the GHCR login run only the checkout, the
  builder, the build and the scans (a test); the registry binds
  127.0.0.1; BuildKit is pinned (`moby/buildkit:v0.35.1` by digest, what
  `buildx-stable-1` was). trivy-action left the pins; the hygiene test that
  the release scans now looks for the Trivy container. Red: 2 failed, 44
  passed; green: 319.
- Run locally with these steps (a registry, a builder on the host network,
  Trivy 0.70.0 by digest, the publish step's own script copying to a second
  registry): both images built both platforms with no cache, all four scans
  0/0 with the right architecture each, and the copy kept the frontend's
  index digest with both platforms and both attestations. The amd64 half
  ran with no binfmt registered on the host, so BuildKit's own emulator
  carries a whole foreign build (npm, esbuild and rolldown included).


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

## Review residuals (2026-12-03, branch `chore/review-residuals`)

The follow-up to #77 and #81 with the reviewers' residuals, one pull request.

1. Trivy 0.77.0 by digest in the release and the daily audit; the test's
   minimum is 0.72.0 (0.70.0 had GHSA-mcj4-mphf-j9ff). The release job is
   re-pinned.
2. The images the workflows and manifests run: `.github/images/Dockerfile`
   names Trivy, BuildKit, the release's registry, CI's Helm and PostgreSQL
   (the test's scan found the last two), nothing builds it, and Dependabot's
   docker entry for it proposes each new release and digest. A test holds
   every workflow and `deploy/` manifest to it, so a proposal fails CI until
   a person moves them. Chosen over a daily-audit check or a monthly bump
   (`docs/DELIVERY.md`, "Images the workflows run"; ADR 0001, "Amendments").
3. The Python check fails on a line that `splitlines()` splits and jq does
   not (`\r` mid-line, `\v`, `\f`, `\x1c` to `\x1e`, `\x85`, U+2028, U+2029),
   after it strips a trailing `\r`. The merge job is re-pinned.
4. pip-audit has a lock (`scripts/requirements-audit.txt`, never merged by
   the merge job) and an environment of its own, and reads each lock as a
   requirement file. CI builds it and audits before it installs the
   development lock, since a package that had run in the job could plant
   what a later interpreter loads; the daily audit installs nothing it
   audits and audits all four locks. The development lock drops pip-audit
   and the 20 packages only it needed (ADR 0002, "Amendments").
5. The correctness review's test gaps: a top-of-file index option, pin-name
   normalisation, `# via` continuation state, a dependency declared on only
   one side, a reordered hash list. ADR 0002 now says where Dependabot reads
   the Python version (a Pipfile, a `pyproject.toml`, then the lock header's
   "autogenerated by pip-compile with Python 3.12" line), and a test holds
   that neither of the first two sits beside a lock.
6. No retry was added around the scans' database fetch.

Tests first, each red before its fix: separators and test gaps 9 failed and 5
passed, then 353; pip-audit's lock 6 failed and 10 passed, its order 1
failed, then 357; the images 3 failed and 10 passed, then 364. On Linux
(`python:3.12-slim`), the auditor installs from its lock and finds no known
vulnerability in any of the four locks; the new development lock installs
in a fresh environment, `pip check` passes, and all 790 backend tests
collect.

## Compose's PostgreSQL (2026-12-03, branch `fix/compose-postgres`)

#63, a grouped Dependabot Compose update ("2 updates": an nginx patch and
PostgreSQL 16 to 19), merged by hand on 2026-11-27, moved Compose's
database to `postgres:19-alpine`. PostgreSQL 18 and later images refuse a
mount at `/var/lib/postgresql/data`, which is where Compose mounts its data,
so `docker compose up` could not start the database from then on (run with
the pinned 19 image and that mount, it exits with the image's "in 18+ ..."
error). No release was tagged, so no Compose install has a 19 data
directory. The merge job did not merge it: it came later (#70), and takes
only frontend npm and backend pip branches.

- Compose runs `postgres:16-alpine` by the digest CI's service and
  `deploy/k8s` run, which `.github/images/Dockerfile` names; a test holds
  Compose to it, and Dependabot's Compose entry ignores postgres, so it
  moves from `/.github/images` alone.
- Dependabot's Compose group takes minor and patch updates only, so a
  major comes in a pull request of its own.
- CI's `compose` job starts the database from `docker-compose.yml` and
  waits for its healthcheck (`docker compose up --detach --wait`), with a
  read-only token, no secret and the backend job's test-only values; the
  merge job needs it, and is re-pinned.
- Checked locally: the pinned 16 image starts with Compose's mount, creates
  the `slink` database and passes `pg_isready`. Tests first: red 3 failed,
  1 passed; green 366.
- #85's correctness should-fixes, folded in: a test that the Python check
  reads a CRLF lock and refuses `\r\r\n` (it fails with the strip removed or
  made greedy); AGENTS.md's command blocks each start from the repository
  root; Dependabot passes `--allow-unsafe` only to a lock that pins pip,
  setuptools or distribute, which only the auditor's lock does, and what
  that leaves to a person (ADR 0002); GHSA-mcj4-mphf-j9ff is a path
  traversal. Green: 367.

## Commands packages install (2026-12-03, branch `chore/bin-shadowing`)

The bypass review's sweep across the npm repositories, ported with all of
its later rounds: npm links each package's `bin` into `node_modules/.bin`,
first on `PATH` for every npm script, so a dependency whose only feature is
`bin: { node: "shim.sh" }` runs in Node's place in `npm run build`, in CI
and in the frontend image's build, with no install script.

- `frontend/scripts/lib/commands.mjs`: every tracked lockfile's entries, at
  any depth; `node`, the package managers, shells, `env`, `git` and Python
  fail, and `eslint`, `rolldown`, `tsc`, `vite` and `vitest` fail from any
  package but their owner in `frontend/scripts/command-owners.json`. Names
  are read as npm links them (`path.basename`) and as macOS finds them
  (Unicode case folding), without a Windows launcher's extension; every name
  an entry goes by, its recorded name and its folder, must be an owner.
- CI runs it as `node scripts/commands.mjs` in `frontend/`, its own step
  right after `npm ci --ignore-scripts`, before npm can run anything (npm
  starts every script through `sh`, which a package could shadow).
- The merge job holds an update that adds or changes a `bin`, "(a new or
  changed command)", and the summary names it. Re-pinned.
- Tests first: red, the command tests could not load the module and 4
  workflow tests failed (3 passed); green, 341 workflow tests and the
  frontend's 60.
- The last round: a tracked `npm-shrinkwrap.json`, in any letter case, is
  refused (`npm ci` would install from it in place of the lockfile the check
  reads), and a test pins the CI step exactly, the very next after the
  install. Red, the shrinkwrap test failed; green, 341 workflow tests and
  the frontend's 61.
- Open, for one later sweep pull request per repository (neither can land
  without a reviewed pull request):
  - a tracked lockfile named like `package-lock.json` in another letter case,
    which npm on macOS would read and the check does not;
  - a job- or workflow-level `env` (such as `NODE_OPTIONS`) or `defaults`
    that would change how the check step runs without touching the step
    itself.

## Next (as of 2026-12-03, done)

- #85 (the reviewers' residuals) merged as `1fc7fbe`, and #88 (Compose's
  PostgreSQL) as `94663ba`. This pull request is the command check (#86)
  rebased onto main on a fresh branch, with the merge job re-pinned.
- Stale branches from merged or closed pull requests remain on GitHub; the
  maintainers decide whether to delete them.
