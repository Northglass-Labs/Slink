---
status: accepted
date: 2026-12-03
---

# ADR 0002: Python locks are compiled by pip-compile, and Python updates merge themselves

## Context

ADR 0001 left Python out of the merge job. CI and the images installed hash
locks made by `uv pip compile`, which Dependabot cannot make again, so its pip
pull requests edited `requirements*.txt` and failed CI until a person
regenerated the locks on them. The owner's direction (2026-12-03) is that
every app updates and patches itself, leaving people only credentials and
dashboard clicks.

Dependabot compiles one layout of hash locks itself: pip-tools'
`requirements*.in`, compiled by `pip-compile` into `requirements*.txt`. Read
from dependabot-core's pip-compile updater:

- it compiles again every `.in` file whose lock holds the dependency, in the
  order their `-r` lines need, with `-P <name>==<version>`, so other pins
  stay where they are;
- it keeps each lock's header, takes the Python version from its second line,
  and passes `--generate-hashes`, `--allow-unsafe` (when the lock pins pip or
  setuptools), `--strip-extras` and the `# via` notes again because the lock
  shows them;
- it runs pip-tools 7.6.1 with pip 26.2.1.

## Decision

- **Layout.** `backend/requirements.in` (what the API ships) and
  `backend/requirements-dev.in` (`-r requirements.in` and the development
  tools) compile into `backend/requirements.txt` and
  `backend/requirements-dev.txt` with `pip-compile --allow-unsafe
  --generate-hashes --strip-extras`, on Linux with Python 3.12, as Dependabot
  compiles them. The first compile was seeded from the uv locks, so no
  version moved; colorama and tzdata, needed only on Windows, are not in a
  Linux compile.
- **Wheels only.** The image, CI and the audit install with
  `--only-binary :all:`, so nothing of a package runs when it is installed,
  and a release that ships only a source distribution fails CI, for a person
  to decide. Every locked package has a CPython 3.12 wheel for Linux amd64
  and arm64, and for macOS on Apple silicon.
- **The merge job takes `dependabot/pip/backend/` branches**, with the checks
  npm updates get (Dependabot's own push, every other job passed, a patch or
  minor whose description is complete, the below-1.0 rule, `main` unmoved).
  In place of the npm toolchain check, a Python check reads both locks before
  and after, from GitHub's API as data, and holds anything that moved outside
  the trees of the declared dependencies that moved, and any file but the
  four backend requirement files. pip-compile's `# via` notes give each tree;
  an `-r` note marks what the `.in` files declare. A held update is labelled
  `daily-run`.
- **The pins check keeps a lock of its own.** The action pins job installs
  `scripts/requirements.txt` (PyYAML alone), which Dependabot proposes from
  `/scripts` and the merge job never merges. An installed package can run
  whenever Python starts (a `.pth` file), so a backend update that merged
  itself must not be installed in the job that checks every workflow.
- **Every compiled lock is audited** every day, and the API's on every pull
  request.
- **Dependabot's pip groups** hold at most five of today's dependencies each,
  so no description is cut short.

## Consequences

- A Python patch or minor update merges itself when the trees of what it
  updates explain every pin that moved. An indirect update, such as a
  security fix to a transitive package, which skips the cooldown, waits for
  the daily run, as npm's does.
- No Python package is held by name as a toolchain: none runs at install,
  and the image build installs wheels only. What ships still waits for the
  release review of the dependency diff since the last tag.
- A package that merged itself runs in CI's Python from then on (pytest,
  Ruff, Bandit), as npm's test tools run in CI. A malicious release that
  outlasts the three-day cooldown could tamper with those runs; the release
  review is the line it does not cross by itself. pip-audit is out of its
  reach (amendment below).
- The locks are for Linux, where CI, Dependabot and the images run. They
  install on macOS on Apple silicon too; on Windows, contributors use WSL or
  the containers.
- GitHub's dependency graph now reads every locked package from
  `requirements*.txt`, transitive ones included, so its alerts describe what
  ships.
- A pin with an environment marker, or an index option in a lock, fails the
  Python check, so such an update waits for a person.
- A hash added to a version that did not change (a new wheel for some
  platform) counts as a move: the same version, new code.

## Alternatives not taken

- **uv's project layout (`pyproject.toml` and `uv.lock`)**, which Dependabot
  also updates. It changes how the backend is packaged and run, a larger move
  than this one.
- **Keeping `uv pip compile` and regenerating the locks on Dependabot's
  branches from CI.** A job that pushes to the pull request needs a token
  that can write, and the push would no longer be Dependabot's, which the
  merge job requires before it merges.
- **Leaving every Python update for a person.** It would leave the owner's
  direction unmet for the backend.

## Amendments

- **2026-12-03, the review's follow-up.** pip-audit ran in the interpreter
  the development lock installs into, where a package that merged itself
  could load (a `.pth` file runs at every start) and hide an advisory. It
  now has a lock of its own, `scripts/requirements-audit.txt` (from
  `scripts/requirements-audit.in`), which the merge job never merges, and
  runs in an environment of its own that reads each lock as a requirement
  file (`--disable-pip -r`). CI builds that environment and audits before
  it installs the development lock, since a package that had run in the job
  could plant what a later interpreter loads; the daily audit installs
  nothing it audits.
