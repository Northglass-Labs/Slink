# Delivery

How a change gets from a pull request to a release, how dependencies stay
current, and what waits for a person. The decision behind it is
[ADR 0001](adr/0001-automated-dependency-maintenance.md).

Slink is self-hosted: the maintainers run no copy of it. **Nothing deploys
when a pull request merges.** A release is a maintainer's version tag, and
self-hosters upgrade to it.

## The checks on every pull request

`.github/workflows/ci.yml` runs on every pull request into `main` and every
push to `main`. A newer push to a pull request stops its older run; a run on
`main` is never stopped, since each is the record that its commit passed.

| Job | What it checks |
|---|---|
| Backend | pip-audit on the production lock, from a lock and an environment of its own, before anything else is installed; then the development hash lock (wheels only), pytest with 65% coverage against PostgreSQL 16, Ruff, Bandit and `pip check` |
| Frontend | `npm ci --ignore-scripts`, then the commands check with `node` before npm runs anything, then build, lint, tests, and the npm audit gate |
| Production container builds | Builds the API image |
| Deployment manifests | Renders Kustomize and Helm, and checks they fail closed; builds the frontend image |
| Compose | Starts the local stack's database from `docker-compose.yml` (its image, data mount and healthcheck) and waits until the healthcheck passes |
| Secret scan | Gitleaks (checksum-verified) over the whole history and the tree. The history is read with no Git attributes from any place, so a `-diff` or `binary` line cannot hide a diff. On a pull request both scans take `.gitleaks.toml` and `.gitleaksignore` from the base, and every scan ignores `gitleaks:allow` comments, so a change cannot allowlist its own secret. A reviewed finding's entry goes in `.gitleaksignore` through a pull request of its own, merged first |
| Action pins | Each action's tag is its pinned commit, and GitHub's advisory database has nothing for its version |
| merge-dependabot | Runs only for Dependabot's frontend npm and backend pip updates; see below |

Every workflow reads the repository and no more by default, and every
checkout drops its token. A job whose token can write, or that can see a
secret, is privileged and pinned whole ("Action pins", below): today the merge
job and the three release jobs, and a test holds that list, so a new one fails
CI until a maintainer reviews it. No workflow a pull request starts names a
secret, and of its jobs only the merge job can write.

## Releases

`.github/workflows/release.yml` runs for a tag `vMAJOR.MINOR.PATCH` on a
commit already in `main`, in the `release` environment. For each image it:

1. builds amd64 and arm64 in one build, with BuildKit pinned by digest
   (arm64 under the QEMU emulator its image carries) and no cache, so the
   build takes the distribution's security updates of its day, and pushes
   the result, with its SBOM and build provenance, to a registry of the
   job's own, bound to the runner's loopback;
2. scans each platform's image there, by the build's digest, with Trivy run
   as a container pinned by digest, given nothing of the runner's but the
   host network to reach the registry: no file, no variable, no token. It
   fetches its vulnerability database afresh, and a fixable critical or
   high finding fails it;
3. only then logs in to GHCR, copies that digest to the version's tag byte
   for byte, fails unless GHCR then names the same digest, and attests it.

So what is published is exactly what was scanned, on both platforms, and
no GHCR login exists before both scans: before it run only the checkout,
the builder, the build and the scans. (The job's own token exists from the
start, as in every job, and the build actions are handed it by default.)
The scanner is not `aquasecurity/trivy-action`: that hands the job's token
to `setup-trivy`, whose checkout keeps it on disk from the first scan on,
with Trivy on `PATH` for every later step, publishing included. Then the
release creates the GitHub release. No package manager or project code runs
on the runner beside its token: the frontend's `npm ci` and build run
inside the image build (tests hold all of this).

Every job of the release is privileged (each runs in the `release`
environment, and the publishing one holds a token that can write packages,
attestations and the release), so each is pinned whole by its digest
("Action pins", below): any change to one fails CI until a maintainer reviews
it and pins it again. In every workflow, `docker/build-push-action` builds a
directory of this repository named as its `context`, with no symbolic link on
the way, and is never given `secrets`, `secret-envs`, `secret-files`,
`build-args`, `ssh` or `github-token`. Every build file in the repository
mounts only a literal `cache`, `bind` or `tmpfs`, and names no build frontend
but `docker/dockerfile` pinned by digest. So these workflows hand neither a
secret nor the job's token to an image build. The action would otherwise do
it by itself: with no context, `{{defaultContext}}` or a Git context it
builds from Git and passes the job's token into the build as the
`GIT_AUTH_TOKEN` secret, which a Dockerfile can mount. These checks read what
the workflows say; "Known gaps" has what they cannot see.

To release:

1. Check that `main`'s CI and the latest daily audit passed.
2. Review what the dependencies changed since the last tag, since the merge
   job merges some updates with no person reading them:
   `git diff <last tag>..main -- frontend/package.json frontend/package-lock.json backend/requirements.in backend/requirements-dev.in backend/requirements.txt backend/requirements-dev.txt frontend/Dockerfile backend/Dockerfile`.
3. Push the tag from an up-to-date `main`.

### The owner's steps for the release, once (open since 2026-12-02)

These are repository settings, so they are the owner's. Until they are done,
anyone who can push a `v*.*.*` tag can publish images:

1. In Settings → Environments, give the `release` environment a required
   reviewer (the owner) and a deployment rule allowing only tags that match
   `v*.*.*`.
2. In Settings → Rules, add a tag ruleset protecting `v*`: only the owner may
   create, update or delete such a tag.
3. Keep step 2 of "To release" above in the release routine: a tag publishes
   whatever the merge job merged since the last one.

## Dependency updates

### What Dependabot proposes

`.github/dependabot.yml` covers every ecosystem that ships: npm (`/frontend`),
pip (`/backend`, and `/scripts` for the pins check's and the auditor's own
locks), the two Dockerfiles, Compose, GitHub Actions, and the images the
workflows and manifests run (`/.github/images`, below). It
proposes daily, grouped, and only versions published at least **three days**
earlier, so a bad or malicious publish has time to be caught and withdrawn.
**Security updates** are a repository setting and do not wait.

npm's minor and patch updates come in small groups by purpose (the build
toolchain, test tools, lint, types, React, data libraries, and a catch-all),
at most five of today's dependencies each, so a pull request's description
stays under GitHub's 65,536-character cut; majors come together. Python's
come the same way (web, data, clients, auth, tests, checks, and a
catch-all). Compose's images come grouped, minor and patch only, so a major
comes in a pull request of its own (#63 hid PostgreSQL 16 to 19 in a group
with an nginx patch), and its PostgreSQL moves only from `/.github/images`
(below). For pip, Dependabot edits `requirements*.in` and compiles both
locks again ("Python hash locks", below).

### What merges by itself

CI's `merge-dependabot` job merges a pull request only when all of these hold:

1. Dependabot opened it and pushed the commit CI ran on (a person's push, or a
   reopen, leaves it for review), it is a frontend npm update
   (`dependabot/npm_and_yarn/frontend/`) or a backend pip update
   (`dependabot/pip/backend/`), and its base is `main`.
2. Every other CI job passed.
3. It is a patch or minor update, its maintainers did not change, and its
   description was not cut short (the maintainer check reads it).
4. No version involved is below 1.0 for a minor update, or below 0.1 at all:
   npm's `^` treats those as breaking, and semantic versioning lets anything
   change below 1.0, which holds Python's to the same rule. A version it
   cannot read counts as below 0.1.
5. For npm: it moves nothing in the build toolchain (TypeScript, which type-checks
   every image build; Vite, its React and Tailwind plugins, Rolldown,
   esbuild, Rollup, Tailwind), nothing those run (their dependencies and
   peers, read from the lockfiles before and after), no indirect package,
   no package whose `bin` it adds or changes, at any depth ("Commands
   packages install", below), and no file but `frontend/package.json` and
   `frontend/package-lock.json`. Such an update is labelled `daily-run`. The image build loads nothing
   else: `vite.config.ts` imports only held packages (a test holds it), and
   Vitest's settings live in `vitest.config.ts`, which the build never reads.
   For Python: it moves no indirect package, which is anything that moved
   outside the trees of the declared dependencies that moved (pip-compile's
   `# via` notes in both locks, before and after, give each tree), and no
   file but `backend/requirements.in`, `backend/requirements-dev.in`,
   `backend/requirements.txt` and `backend/requirements-dev.txt`. Such an
   update is labelled `daily-run` too. No Python name is held as a
   toolchain: every install is wheels only, so no package runs at install.
6. `main` is still the commit CI tested.

It merges with `gh pr merge --squash --match-head-commit`, using its own
token: no repository setting or secret is needed. It never checks out or runs
the pull request's code. Its run summary says what it did and why. The next
release tag ships what it merged.

A merge made with a workflow's own token starts no workflow, so CI does not
run again on `main` for it. Nothing is lost: the job merges only while `main`
is the commit CI tested the pull request against, so the merged tree is the
tree CI passed, and the daily audit runs on `main` the next morning.

### What waits for a person

| Update | Why it waits | What to do |
|---|---|---|
| pip (`/scripts`) | The scripts' own locks: the pins check's runs in the job that checks every workflow, and the auditor's decides what an advisory is | Review the PyYAML or pip-audit change; merge |
| Dockerfile or Compose images | CI builds the images but never runs them, and of Compose it starts only the database | Review; run the Audit workflow on the branch (Actions, "Run workflow") to scan the images; merge |
| The images the workflows and manifests run (`/.github/images`) | CI fails it until every workflow and manifest names the proposed tag and digest ("Images the workflows run", below) | Read the release notes; move each reference; re-pin the release job; merge |
| GitHub Actions | The merge job runs the pull request's own copy of the workflow | Review the action's changes; the Action pins job checks the new tag and its advisories |
| Labelled `daily-run` | It moves the build toolchain, what that runs, a new or changed command, an indirect package (npm or Python), or a file beside its package files | The maintainers' daily maintenance run, or a person, reviews the lock diff and merges. That run is not active yet, so held updates accumulate until it runs or a person acts |
| Majors, below 1.0, maintainers changed, description cut short | Each needs reading | Review and merge |

When the merge job's summary says `main` moved since the checks ran, comment
`@dependabot rebase` on the pull request: Dependabot rebases by itself only
on a conflict, and the rebase runs CI again.

### Images the workflows run

Some images are named where Dependabot cannot read them: Trivy and BuildKit
(the release and the daily audit), the release's own registry (a service
there), Helm (CI's chart check) and PostgreSQL (CI's service and
`deploy/k8s`; a test holds Compose's to the same, and Dependabot's Compose
entry leaves it alone). `.github/images/Dockerfile`, which nothing builds,
names each with its tag and digest, and Dependabot's docker entry for that
directory proposes each new release, and each new digest of a moving tag such as
`registry:3`, daily after the cooldown. A test
(`backend/tests/test_workflows.py`) holds every image a workflow or a
`deploy/` manifest pins by tag and digest to that file, and fails when the
file names one nothing runs. So the proposal fails CI until a person, or the
daily maintenance run, moves every reference to it: read the release notes,
edit the workflows and manifests, and re-pin the release job from
`python scripts/workflow_pins.py --print`, since it is pinned whole.
PostgreSQL's majors are held: CI tests 16, which the Kubernetes manifest
ships, and a new major moves both in one reviewed change.

Why Dependabot, not a check in the daily audit or a monthly bump by hand: a
check of its own would have to read each registry's tags, know each tag's
scheme (`v0.35.1`, `3`, `16-alpine`) and notice a moving tag's new digest,
which is what Dependabot's docker updater already does for the Dockerfiles,
and it would turn the audit red for an ordinary release without proposing
the change. A monthly bump depends on someone remembering it and leaves a
rebuilt digest, often a security fix, waiting for up to a month. Dependabot's
pull request carries the release notes and the new digest the day the
cooldown ends; the test makes sure it cannot merge until the workflows
follow.

## Audits

### On every pull request

- **npm** (`frontend/scripts/audit.mjs`, `npm run audit`): any advisory in a
  production dependency, which the bundle ships, fails; so does a high or
  critical one in a development tool. Moderate and lower advisories in tools
  are noted, not failing, so a fix is never blocked by an unrelated
  advisory. Each advisory is reported once, under the package it is about.
  npm is asked with an empty cache of its own (a restored cache could report
  a re-rated advisory at its old severity), and a missing or unreadable
  report fails.
- **Python**: pip-audit audits the production lock (`backend/requirements.txt`)
  with hashes; any advisory fails. It has a lock of its own,
  `scripts/requirements-audit.txt` (from `scripts/requirements-audit.in`),
  which the merge job never merges, and runs in an environment of its own,
  built and run before the job installs the development lock: no package
  that merged itself has run in the job by then, to load in the auditor's
  interpreter or plant what it loads. It reads each lock as a requirement
  file (`--disable-pip -r`) and installs nothing it audits.

### Every day

`.github/workflows/audit.yml` runs at 11:41 UTC and on demand:

- the npm audit with `--strict`: any advisory fails, unless
  `frontend/audit-accepted.json` accepts it (below);
- pip-audit, in its own environment, on every compiled Python lock: the
  API's, the development tools', the pins check's and its own, with nothing
  it audits installed;
- both production images, on amd64 and arm64: the release's own build and
  scan steps (a test holds them the same), so a fixable critical or high
  finding fails it, and nothing is published.

A failed scheduled run emails whoever last changed its cron line. A base
image's new CVE shows up here, not on pull requests: it arrives with no pull
request, and gating every pull request on it would also stop the npm
security updates until a person merged the base refresh.

### Fixing an advisory

- **npm**: update the package (`npm update <name>` for one inside another's
  range), or override it in `package.json` with the reason written down when
  no compatible release has the fix.
- **Python**: raise the version in `requirements*.in` and compile both locks
  (CONTRIBUTING.md, "Dependency locks"); for a package no `.in` file names,
  compile both with `--upgrade-package <name>==<version>`.
- **Images**: take Dependabot's base refresh, or refresh the digest by hand
  when the fix has shipped and the cooldown has not passed. Both images
  also take the distribution's security updates at build time:
  `apt-get upgrade` in the API's base stage (so its `development` stage,
  built on it, runs it too) and in the frontend's nginx stage, which then
  runs as 101 again. So an OS package Debian has fixed but the base image
  has not been rebuilt with is fixed in ours. The release and the daily
  audit build with no cache, so each takes the updates of its day and fails
  only on what the distribution has not fixed. On 2026-12-03 the newest
  bases alone left libzstd1 (high) in the API and libbrotli1 (critical) and
  sixty highs in nginx's; with the updates both images scanned clean.

### The npm accept-list

`frontend/audit-accepted.json` may accept a moderate, low or info advisory in
a development tool, with a reason, until a date at most 90 days away. Only the
strict daily audit reads it. A malformed entry, one past its date, or one
whose advisory is no longer reported fails the strict run. Accepting an
advisory is the maintainers' security decision.

## Action pins

Every action is pinned to a commit with its full version in a comment
(`owner/name@<40 hex> # vX.Y.Z`, as Dependabot writes it), listed in
`.github/workflow-pins.json` with a minimum version. `python
scripts/workflow_pins.py` checks offline that every action is pinned, listed,
at or above its minimum, and pinned one way everywhere. It reads the
workflows as YAML and refuses what YAML readers disagree on (anchors,
aliases, merge keys, explicit tags, line-break characters only some readers
honour). With `--online`, CI's Action pins job also asks GitHub:

- that each version's tag is the pinned commit, an annotated tag peeled: a
  fork's commit shares the action's object store and would run under its name;
- that GitHub's advisory database (reviewed, malware and unreviewed) has
  nothing for the pinned version: an old version's tag really is its commit,
  so only this and the minimums stop a downgrade.

**Privileged jobs, pinned whole.** A job is privileged when its token can
write or it can see a secret. Its token can write by its own `permissions`,
else its workflow's: `write-all`, any scope at `write`, or no `permissions`
at all, since the repository's default could be write. It can see a secret
when it declares an environment, or names `secrets` anywhere (in any letter
case, after YAML has decoded its escapes), or its workflow's `env` or
`defaults` does. Today: the merge job, whose token can write the repository
and its pull requests, and the three release jobs. Each is pinned in the
pins' `jobs` by its digest, the SHA-256 of the job as parsed
(every key, and every step with all its keys) and of its workflow's `on`,
`env`, `defaults`, `permissions` and `concurrency`, with each action's
commit left out, so Dependabot's action bumps keep it. The tag-check job is
pinned beside them. A comment, a quote or the order of keys changes nothing;
any value does, and fails CI until a maintainer reviews the whole job and
pins it again: `python scripts/workflow_pins.py --print` prints every pin as
the workflows stand, and none while any rule is broken, so a re-pin cannot
bless what the rules refuse. A pin for a job that no longer exists fails
too.

**What reaches an image build.** These are the rules, held by the pins check
(the workflows) and by `backend/tests/test_release_hygiene.py` and
`backend/tests/test_workflows.py` (the build files):

- `docker/build-push-action` takes a `context` that is a directory of this
  repository: a plain relative path, no `..`, each component a real
  directory read with `lstat`, so no symbolic link (buildx resolves the
  context's root, and a tracked link out of the checkout would hand the
  build the runner's home, the registry login's credential included). A
  context from the matrix comes only from a matrix of `include` alone whose
  every entry gives one: another key makes combinations of its own, and one
  with no context builds from Git with the job's token.
- It is never given `secrets`, `secret-envs`, `secret-files`, `build-args`,
  `ssh` or `github-token`, in any letter case.
- Every `--mount` in every build file (each file named like a Dockerfile or
  Containerfile, in any letter case, and each file an image build names,
  none behind a symbolic link) is a literal `cache`, `bind` or `tmpfs`, with
  exactly one type, and its options hold only letters, digits and
  `. _ / = , : @ + -`, ending at a space, a tab or the end of the
  instruction: BuildKit expands an `ARG` and unquotes the options before it
  reads the type, and keeps the last type. Instructions are read as
  BuildKit's parser reads them: lines end only at a newline; a line ending
  in the escape character continues on the next with nothing inserted and
  the next line's leading whitespace kept; blank and comment lines inside an
  instruction are skipped; the escape character is a backslash, or the one
  a `# escape=` directive at the top names (directives end at the first
  line that is not one); keys and types in any letter case.
- A syntax directive names only `docker/dockerfile` pinned by digest: the
  frontend image runs inside the build. It is read as BuildKit reads it,
  after a byte-order mark or a `#!` line, with `#` or `//` as the comment;
  every such line in a build file is held, wherever it is.

The reviews of this pull request passed the publishing token into an image
build four times with every check passing: through `secrets`; with a new
workflow that built `{{defaultContext}}:frontend` and mounted the token with
`RUN --mount=type=Secret`; with a matrix dimension that left one combination
without a context, an `ARG` or a quote in a mount's type, and a symlinked
context; and with a mount split across a continuation line. Each rule above
closes one of them as a class.

Requests are retried on rate limits, server errors and network errors, four
tries at most within a six-minute budget, and any answer the check cannot
read fails it. A request whose token GitHub refuses (a 401 or 403 that is no
rate limit) is asked once more without it, since every action here is public:
CI's own token was refused for one organization's public tags in the first
run. An advisory with no fixed version can be accepted in the pins'
`acceptedAdvisories` for one action, with the maintainers' approval date, an
expiry at most 30 days later and a reason; never a malware advisory,
whether GitHub was asked for malware or the advisory's own `type` says so.

Dependabot's Actions updates move the commit and the comment together and
pass the offline check; raising a minimum is a deliberate edit of the pins.

## Python hash locks

The backend declares its dependencies in `backend/requirements.in` (what the
API image ships) and `backend/requirements-dev.in` (that, and the development
tools), and installs the hash locks `pip-compile` makes of them,
`backend/requirements.txt` and `backend/requirements-dev.txt`, with
`--require-hashes --only-binary :all:` (ADR 0002). Each lock's header names
the command, pip-compile with `--allow-unsafe --generate-hashes
--strip-extras` for Python 3.12; Dependabot keeps that header, reads the
Python version from it, and compiles both locks again on its pull requests
with the same options, except `--allow-unsafe`, which it passes only to a
lock that pins pip, setuptools or distribute (ADR 0002 says what that
leaves to a person). Tests fail when a lock does not satisfy its sources,
leaves a package without hashes, names an index, or when the development lock
pins a package the image ships at a different version, since CI would then
test one version and the image ship another.

The action pins check installs a lock of its own, `scripts/requirements.txt`
(PyYAML, from `scripts/requirements.in`), compiled the same way. The merge
job never merges it: the job that checks every workflow runs nothing that
merged itself. pip-audit has one too, `scripts/requirements-audit.txt` (from
`scripts/requirements-audit.in`), installed in an environment of its own
("Audits"), and the merge job never merges it either.

## Install scripts

Every install runs with install scripts off: CI, the daily audit and the
frontend image use `npm ci --ignore-scripts`. Only `fsevents`, a macOS file
watcher, declares one, and nothing needs it to run. `frontend/package.json`'s
`installScripts` lists it, and a test fails when the lockfile records an
install script for any other package, for a person to decide.

Python's counterpart is wheels only: CI, the daily audit and the API image
install with `--only-binary :all:`, and pip unpacks a wheel without running
anything of the package. A release that ships only a source distribution
fails CI, for a person to decide.

## Commands packages install

A package needs no install script to run in the build: npm links each
package's `bin` into `node_modules/.bin` and puts that folder first on `PATH`
for every npm script, so a dependency whose only feature is
`bin: { node: "shim.sh" }` would run in Node's place during `npm run build`
(`tsc -b && vite build`), in CI and in the frontend image's build.
`frontend/scripts/commands.mjs` (with its tests in
`frontend/scripts/test/commands.test.mjs`) fails CI when any tracked
lockfile's entry, at any depth, installs:

- `node`, `nodejs`, `npm`, `npx`, `pnpm`, `yarn`, `corepack`, `sh`, `bash`,
  `zsh`, `dash`, `env`, `git`, `python`, `python3` or `pip`, which no
  package here owns; or
- a command the frontend's toolchain runs, from a package that is not its
  known owner in `frontend/scripts/command-owners.json`: `eslint`,
  `rolldown`, `tsc` (`typescript`), `vite` and `vitest`.

A name counts as npm links it (its `path.basename`, so `node/` and `node:` are
`node`), as macOS finds it (Unicode case folding: `Node` and `ſh`, with a long
s, are found for `node` and `sh`), and without a Windows launcher's extension.
Every name an entry goes by must be an owner: the one the lockfile records
and the folder npm installed it in, so neither an alias's borrowed folder
(`"eslint": "npm:other@1"` sits at `node_modules/eslint`) nor a git dependency
that calls itself `eslint` in another folder passes; a genuine package under
another folder passes once that folder is listed too. CI runs the check with
`node` as its own step (`node scripts/commands.mjs` in `frontend/`), right
after `npm ci --ignore-scripts` and before any npm or npx step: npm starts
every script through `sh` on a `PATH` with `node_modules/.bin` first, so a
package installing `sh` could blank a check that ran under npm. A test pins that step exactly,
the very next after the install, so nothing can skip it, change how it runs or
run between the two. A tracked `npm-shrinkwrap.json`, in any letter case,
fails too: `npm ci` would install from it in place of `package-lock.json`,
which is all the check reads. A change to
the owners file is a reviewed decision; the merge job never merges it, and it
holds any update that adds or changes a command a package installs.

## Known gaps

- **A Python update that merged itself runs in CI's Python** from then on
  (pytest, Ruff, Bandit), as npm's test tools run in CI. A malicious release
  that outlasts the three-day cooldown could tamper with those runs; the
  release review of the dependency diff is the line it does not cross by
  itself. pip-audit is out of its reach: it has its own lock and
  environment, CI runs it before the development lock is installed, and the
  daily audit installs nothing it audits.
- **The Python locks are for Linux**, where CI, Dependabot and the images
  run. They install on macOS on Apple silicon too; on Windows, use WSL or the
  containers.
- **The release workflow has not run yet** (no version tag exists).
- **Two builds of one commit can differ in OS packages.** An uncached build
  (the release's, the daily audit's, CI's) takes the distribution's
  security updates of its day, and a local build that reuses a cached layer
  may carry older ones. A release publishes only the digest it scanned, and
  records its SBOM and build provenance.
- **The two images publish separately.** Each is published only when both
  of its platforms scan clean, but they are two jobs: one image can be
  published under the version's tag while the other's scan fails. The
  GitHub release is created only when both are published.
- **The release's environment reviewer and tag rules are the owner's**
  ("The owner's steps for the release, once", above); until then, anyone who
  can push a `v*.*.*` tag can publish images.
- **The workflow checks are a best-effort layer behind review, not a
  boundary.** They read what a workflow file says and refuse the ways the
  reviews found to reach a token; a way nobody has thought of yet passes them.
  A pull request a person merges can add a workflow, and only these checks
  and that person's review stand in its way. The real protection for
  publishing is the owner's `release` environment with a required reviewer,
  and the tag rules.
