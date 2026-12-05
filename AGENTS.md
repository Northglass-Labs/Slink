# Slink: instructions for agents and contributors

Slink is a self-hosted threat-intelligence watchtower: a FastAPI backend
(Python 3.12, PostgreSQL), a React and Vite frontend, container images
published to GHCR when a version is tagged, and Compose, Kustomize and Helm
manifests for self-hosters. The maintainers do not run a hosted copy; nothing
deploys when a pull request merges.

This file is the instruction source for every coding agent and the short
version for people. `CLAUDE.md` only imports it. Both are public, like the
rest of the repository.

## Read first

- [`README.md`](README.md): what Slink does and how to run it.
- [`CONTRIBUTING.md`](CONTRIBUTING.md): the development loop, dependency locks,
  migrations, and the pull-request checklist.
- [`docs/DELIVERY.md`](docs/DELIVERY.md): the checks on every pull request,
  dependency updates and what merges by itself, the audits, action pins, and
  releases. Updates labelled `daily-run` wait there for the maintainers' daily
  run, which is not active yet.
- [`.claude/context/progress.md`](.claude/context/progress.md): the active
  objective, decisions and next step. Keep it current while you work.
- [`docs/adr/`](docs/adr/): the decisions behind the above.
- [`SECURITY.md`](SECURITY.md): deployment assumptions and how to report a
  vulnerability.

## Layout

| Path | What it holds |
|---|---|
| `backend/` | FastAPI app (`app/`), Alembic migrations, tests, `requirements*.in` and the hash locks pip-compile makes of them (`requirements*.txt`) |
| `frontend/` | React app (`src/`), its tests, and `scripts/` for the npm audit, install-script and command checks |
| `deploy/` | Kustomize and Helm manifests |
| `scripts/` | Backup and restore, `workflow_pins.py` (the action pins check) with its own hash lock, and pip-audit's own hash lock |
| `.github/` | CI, the daily audit, the release, Dependabot, and `workflow-pins.json` |

## Commands

```bash
# Each block starts from the repository root.

# Backend (needs a PostgreSQL test database; see CONTRIBUTING.md)
cd backend
pip install --require-hashes --only-binary :all: -r requirements-dev.txt
pytest -q --cov=app --cov-fail-under=65
ruff check app tests
bandit -q -r app -ll
cd ..

# The auditor: its own lock, in an environment of its own (docs/DELIVERY.md, "Audits")
python -m venv .venv/audit
.venv/audit/bin/pip install --require-hashes --only-binary :all: -r scripts/requirements-audit.txt
.venv/audit/bin/pip-audit --strict --disable-pip --require-hashes -r backend/requirements.txt

# Frontend
cd frontend
npm ci --ignore-scripts
npm run build && npm run lint && npm test && npm run audit
cd ..

# Action pins, offline (CI also checks each tag and GitHub's advisories)
python scripts/workflow_pins.py
```

## Rules

- **Tests first.** A behavior change or a bug fix starts with a failing test.
- **Conventional Commits** (`feat:`, `fix:`, `chore:`, `docs:`, `test:`), one
  logical change per commit. Never bypass a repository hook.
- **This repository is public.** No secrets, and no local file paths, personal
  mail addresses, machine names or private network addresses in code, docs,
  commit messages or pull request text. The project's contact is
  `hello@northglass.io`. A test checks every tracked Markdown file for local
  paths, private network addresses and names, and mail addresses.
- **Python dependencies:** edit `requirements*.in` and compile both hash
  locks (`requirements*.txt`) with pip-compile in the same commit
  (CONTRIBUTING.md, "Dependency locks"), as Dependabot does. CI fails when a
  lock does not satisfy its sources. Installs are wheels only
  (`--only-binary :all:`).
- **npm dependencies:** install with `npm ci --ignore-scripts`. A new package
  that declares an install script fails a test until a person decides. A
  package that installs a command named like `node`, a shell, a package
  manager, `env`, `git`, Python or a toolchain command fails CI unless
  `frontend/scripts/command-owners.json` lists every name it goes by (its
  recorded name and its folder) as an owner; CI runs that check,
  `node scripts/commands.mjs` in `frontend/`, right after the install and
  before npm runs anything (docs/DELIVERY.md, "Commands packages install").
- **Workflows:** pin every action to a commit with its full version in a
  comment, list it in `.github/workflow-pins.json` with a minimum version, and
  grant each job the least the token needs. A job whose token can write or
  that can see a secret (the merge job and the release's) is pinned whole by
  its digest: change one only with the maintainers' review, then re-pin from
  `python scripts/workflow_pins.py --print`. An image build names a
  directory of this repository as its `context`, never the Git context. The
  merge job's guards are held by `backend/tests/test_workflows.py`; loosening
  one is a reviewed decision with an ADR, never a test edit to make CI pass.
- **Accepting an advisory** (the npm accept-list, or an action advisory) is the
  maintainers' security decision, dated and with a reason.
- **Releases** are a maintainer's version tag on reviewed `main`
  (docs/DELIVERY.md, "Releases"). Agents do not tag.
- **Docs follow behavior.** A change that makes a doc wrong fixes the doc in
  the same pull request.
