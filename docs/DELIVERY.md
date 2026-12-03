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
| Backend | Installs the development hash lock, then pytest with 65% coverage against PostgreSQL 16, Ruff, Bandit, `pip check`, and pip-audit on the production lock |
| Frontend | `npm ci --ignore-scripts`, build, lint, tests, and the npm audit gate |
| Production container builds | Builds the API image |
| Deployment manifests | Renders Kustomize and Helm, and checks they fail closed; builds the frontend image |
| Secret scan | Gitleaks (checksum-verified) over the whole history and the tree |
| Action pins | Each action's tag is its pinned commit, and GitHub's advisory database has nothing for its version |
| merge-dependabot | Runs only for Dependabot's frontend npm updates; see below |

Every workflow reads the repository and no more by default; only the merge
job can write, and every checkout drops its token. No workflow a pull request
or a schedule starts names a secret.

## Releases

`.github/workflows/release.yml` runs for a tag `vMAJOR.MINOR.PATCH` on a
commit already in `main`, in the `release` environment. It builds both
images, scans each with Trivy (fixable critical and high findings fail it),
publishes them to GHCR for amd64 and arm64 with an SBOM and build-provenance
attestation, and creates the GitHub release. No package manager or project
code runs on the runner beside its token: the frontend's `npm ci` and build
run inside the image build (a test holds this).

Every job of the release can see a secret (each runs in the `release`
environment, and the publishing one holds a token that can write packages,
attestations and the release), so each is pinned whole by its digest
("Action pins", below): any change to one fails CI until a maintainer reviews
it and pins it again. `docker/build-push-action` is never given `secrets`,
`secret-envs`, `secret-files`, `build-args` or `ssh`, and no Dockerfile
mounts a secret or an SSH agent, so the token cannot reach the image build.

To release:

1. Check that `main`'s CI and the latest daily audit passed.
2. Review what the dependencies changed since the last tag, since the merge
   job merges some updates with no person reading them:
   `git diff <last tag>..main -- frontend/package.json frontend/package-lock.json backend/requirements.txt backend/requirements.lock frontend/Dockerfile backend/Dockerfile`.
3. Push the tag from an up-to-date `main`.

### The owner's steps for the release, once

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
pip (`/backend`), the two Dockerfiles, Compose, and GitHub Actions. It
proposes daily, grouped, and only versions published at least **three days**
earlier, so a bad or malicious publish has time to be caught and withdrawn.
**Security updates** are a repository setting and do not wait.

npm's minor and patch updates come in small groups by purpose (the build
toolchain, test tools, lint, types, React, data libraries, and a catch-all),
at most five of today's dependencies each, so a pull request's description
stays under GitHub's 65,536-character cut; majors come together.

### What merges by itself

CI's `merge-dependabot` job merges a pull request only when all of these hold:

1. Dependabot opened it and pushed the commit CI ran on (a person's push, or a
   reopen, leaves it for review), it is a frontend npm update
   (`dependabot/npm_and_yarn/frontend/`), and its base is `main`.
2. Every other CI job passed.
3. It is a patch or minor update, its maintainers did not change, and its
   description was not cut short (the maintainer check reads it).
4. No version involved is below 1.0 for a minor update, or below 0.1 at all:
   npm's `^` treats those as breaking. A version it cannot read counts as
   below 0.1.
5. It moves nothing in the build toolchain (TypeScript, which type-checks
   every image build; Vite, its React and Tailwind plugins, Rolldown,
   esbuild, Rollup, Tailwind), nothing those run (their dependencies and
   peers, read from the lockfiles before and after), no indirect package,
   and no file but `frontend/package.json` and `frontend/package-lock.json`.
   Such an update is labelled `daily-run`. The image build loads nothing
   else: `vite.config.ts` imports only held packages (a test holds it), and
   Vitest's settings live in `vitest.config.ts`, which the build never reads.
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
| pip (`/backend`) | Dependabot edits `requirements*.txt` but cannot regenerate the hash locks CI and the images install, so CI fails | On the pull request's branch, regenerate both locks (CONTRIBUTING.md, "Dependency locks"), push, review the lock diff, merge |
| Dockerfile or Compose images | CI builds the images but never runs them, and Compose is not tested at all | Review; run the Audit workflow on the branch (Actions, "Run workflow") to scan the images; merge |
| GitHub Actions | The merge job runs the pull request's own copy of the workflow | Review the action's changes; the Action pins job checks the new tag and its advisories |
| Labelled `daily-run` | It moves the build toolchain, what that runs, or an indirect package | The maintainers' daily maintenance run, or a person, reviews the lockfile diff and merges |
| Majors, below 1.0, maintainers changed, description cut short | Each needs reading | Review and merge |

When the merge job's summary says `main` moved since the checks ran, comment
`@dependabot rebase` on the pull request: Dependabot rebases by itself only
on a conflict, and the rebase runs CI again.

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
- **Python**: pip-audit, pinned in `backend/requirements-dev.txt`, audits the
  production lock with hashes; any advisory fails.

### Every day

`.github/workflows/audit.yml` runs at 11:41 UTC and on demand:

- the npm audit with `--strict`: any advisory fails, unless
  `frontend/audit-accepted.json` accepts it (below);
- pip-audit on both Python locks;
- both production images, built as a release builds them and scanned by
  Trivy with the release's settings (fixable critical and high fail).

A failed scheduled run emails whoever last changed its cron line. A base
image's new CVE shows up here, not on pull requests: it arrives with no pull
request, and gating every pull request on it would also stop the npm
security updates until a person merged the base refresh.

### Fixing an advisory

- **npm**: update the package (`npm update <name>` for one inside another's
  range), or override it in `package.json` with the reason written down when
  no compatible release has the fix.
- **Python**: raise the version in `requirements*.txt` and regenerate both
  locks.
- **Images**: take Dependabot's base refresh, or refresh the digest by hand
  when the fix has shipped and the cooldown has not passed.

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

**Jobs that can see a secret, pinned whole.** A job that declares an
environment, or names `secrets` anywhere (in any letter case, after YAML has
decoded its escapes), can see a secret: today the three release jobs. Each is
pinned in the pins' `jobs` by its digest, the SHA-256 of the job as parsed
(every key, and every step with all its keys) and of its workflow's `on`,
`env`, `defaults`, `permissions` and `concurrency`, with each action's
commit left out, so Dependabot's action bumps keep it. The tag-check job is
pinned beside them. A comment, a quote or the order of keys changes nothing;
any value does, and fails CI until a maintainer reviews the whole job and
pins it again: `python scripts/workflow_pins.py --print` prints every pin as
the workflows stand, and none while any rule is broken, so a re-pin cannot
bless what the rules refuse. A pin for a job that no longer exists fails
too. No workflow gives `docker/build-push-action` `secrets`, `secret-envs`,
`secret-files`, `build-args` or `ssh`: the review of the first version of
this pull request passed the publishing token into the image build that way,
and every check passed.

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

CI and both images install `backend/requirements.lock` and
`backend/requirements-dev.lock` with `--require-hashes`; they never install
`requirements*.txt`. The locks are generated by `uv pip compile --universal
--python-version 3.12 --generate-hashes`, the command written at the top of
each. A test fails when a lock does not satisfy its requirements file, or
when the development lock pins a package the image ships at a different
version, since CI would then test one version and the image ship another.

## Install scripts

Every install runs with install scripts off: CI, the daily audit and the
frontend image use `npm ci --ignore-scripts`. Only `fsevents`, a macOS file
watcher, declares one, and nothing needs it to run. `frontend/package.json`'s
`installScripts` lists it, and a test fails when the lockfile records an
install script for any other package, for a person to decide.

## Known gaps

- **Python updates do not merge themselves.** Moving to a layout Dependabot
  can compile would fix that, at the cost of changing how locks are made;
  ADR 0001 leaves it as a separate decision.
- **GitHub's Python alerts read `requirements.txt`**, which lists direct
  dependencies only. The pip-audit runs on the locks cover the rest.
- **The release workflow has not run yet** (no version tag exists).
- **The release's environment reviewer and tag rules are the owner's**
  ("The owner's steps for the release, once", above); until then, anyone who
  can push a `v*.*.*` tag can publish images.
