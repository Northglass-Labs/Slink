"""The GitHub workflows and Dependabot's configuration, held to their rules.

The merge job is ported from the maintainers' template, where two adversarial
reviews went through it; these tests port the template's cases with this
repository's paths. Its step scripts run here as a runner runs them (bash -e),
with a stand-in `gh` that answers from fixtures, so the shell and jq that run
in CI are what is tested.
"""

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_release_hygiene import is_build_file

pytestmark = pytest.mark.no_db

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "workflow_pins.py"


@pytest.fixture(scope="module")
def wp():
    spec = importlib.util.spec_from_file_location("workflow_pins", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["workflow_pins"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def flows(wp):
    found = {workflow.name: workflow for workflow in wp.read_workflows(ROOT)}
    for workflow in found.values():
        assert workflow.problems == [], workflow.problems
    return found


def job_of(flows, workflow, name):
    return flows[workflow].value["jobs"][name]


def merge_job(flows):
    return job_of(flows, "ci.yml", "merge-dependabot")


def step(job, *, id=None, name=None):
    for candidate in job.get("steps", []):
        if (id is not None and candidate.get("id") == id) or (name is not None and candidate.get("name") == name):
            return candidate
    raise AssertionError(f"no step {id or name}")


def folded(text):
    """An `if:` written as a folded block, as its conditions joined by &&."""
    return [part.strip() for part in " ".join(text.split()).split("&&")]


requires_jq = pytest.mark.skipif(shutil.which("jq") is None or shutil.which("bash") is None, reason="needs bash and jq")


def run_step(tmp_path, run, env):
    """Runs a step's script as a runner does (bash -e), with only these variables."""
    summary = tmp_path / "summary"
    output = tmp_path / "output"
    summary.write_text("")
    output.write_text("")
    base = {"PATH": env.pop("PATH", None) or "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
    done = subprocess.run(
        ["bash", "-e", "-c", run],
        capture_output=True,
        text=True,
        env={**base, **env, "GITHUB_STEP_SUMMARY": str(summary), "GITHUB_OUTPUT": str(output)},
        check=False,
    )
    return {"status": done.returncode, "stdout": done.stdout, "stderr": done.stderr, "output": output.read_text(), "summary": summary.read_text()}


def fake_command(tmp_path, name, routes):
    """A PATH whose `name` answers each call by its exact arguments, and fails a call it does not know or one routed to
    None. Each call is recorded, one a line, in `calls` beside it (the PATH's first folder)."""
    folder = tmp_path / f"{name}-{len(list(tmp_path.iterdir()))}"
    folder.mkdir()
    for args, answer in routes.items():
        if answer is not None:
            (folder / f"{re.sub(r'[^A-Za-z0-9]', '_', args)}.json").write_text(answer)
    command = folder / name
    command.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> \"{folder}/calls\"\n"
        f"file=\"{folder}/$(printf '%s' \"$*\" | tr -c 'A-Za-z0-9' '_').json\"\n"
        f"[ -f \"$file\" ] || {{ echo \"HTTP 502: Bad Gateway ({name} $*)\" >&2; exit 1; }}\n"
        "cat \"$file\"\n"
    )
    command.chmod(0o755)
    path = ":".join(part for part in (str(folder), "/usr/bin", "/bin", "/usr/local/bin", "/opt/homebrew/bin"))
    return path


def fake_gh(tmp_path, routes):
    """A PATH whose `gh` answers each call by its exact arguments (fake_command)."""
    return fake_command(tmp_path, "gh", routes)


def uses(candidate, action):
    return str(candidate.get("uses", "")).startswith(f"{action}@")


def outputs_of(text):
    """GITHUB_OUTPUT as the Linux runner reads it: NAME=VALUE lines, a later one replacing an earlier."""
    found = {}
    for line in text.split("\n"):
        if line == "":
            continue
        name, equals, value = line.partition("=")
        if not equals:
            raise AssertionError(f"invalid line in GITHUB_OUTPUT: {line!r}")
        found[name] = value
    return found


# --- Every workflow ---------------------------------------------------------------------------------------------------


def test_every_workflow_reads_the_repository_and_no_more_by_default(flows):
    for name, workflow in flows.items():
        assert workflow.value.get("permissions") == {"contents": "read"}, name


def triggers(workflow):
    on = workflow.value.get("on")
    return [on] if isinstance(on, str) else list(on) if isinstance(on, (list, dict)) else []


def strings_in(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [text for item in value for text in strings_in(item)]
    if isinstance(value, dict):
        return [text for key, item in value.items() for text in (key, *strings_in(item))]
    return []


def test_every_workflow_is_started_only_by_triggers_these_rules_know(flows):
    # Every rule below selects workflows by what starts them, so a new workflow is held to them by its triggers.
    known = {"pull_request", "push", "schedule", "workflow_dispatch"}
    for name, workflow in flows.items():
        assert set(triggers(workflow)) <= known, (name, triggers(workflow))


def test_every_job_that_can_write_or_see_a_secret_is_pinned_whole_whatever_starts_it(wp, flows):
    # The round-2 review: a new workflow on push or a schedule published with its own token. A job whose token can
    # write, or that can see a secret, in any workflow, is privileged and pinned whole; today these.
    privileged = {f"{workflow.name} {name}" for workflow, name, _ in wp.privileged_jobs(list(flows.values()))}
    assert privileged == {
        "ci.yml merge-dependabot",
        "release.yml verify-source",
        "release.yml build-and-publish",
        "release.yml github-release",
    }
    pins = wp.read_pins(ROOT)
    assert privileged <= set(pins.jobs)
    assert wp.job_pin_problems(list(flows.values()), pins) == []


def test_what_a_pull_request_starts_names_no_secret_and_writes_only_through_the_merge_job(flows):
    # A pull_request run executes the pull request's own code. The `secrets` context in any expression, however YAML
    # wrote it, in any letter case, and an environment, are refused there; the one job that writes is the merge job,
    # held to Dependabot's own pull requests (its `if`) and pinned whole.
    started = {name: workflow for name, workflow in flows.items() if "pull_request" in triggers(workflow)}
    assert started, "no workflow a pull request starts?"
    for name, workflow in started.items():
        for text in strings_in(workflow.value):
            for expression in re.findall(r"\$\{\{(.*?)\}\}", text, re.S):
                assert not re.search(r"secrets", expression, re.I), (name, expression)
        for job_name, job in workflow.value["jobs"].items():
            assert "secrets" not in job and "environment" not in job, (name, job_name)
            permissions = job.get("permissions", workflow.value.get("permissions"))
            writes = permissions == "write-all" or (isinstance(permissions, dict) and "write" in permissions.values())
            assert writes == ((name, job_name) == ("ci.yml", "merge-dependabot")), (name, job_name)


MATRIX_VALUE = re.compile(r"\$\{\{\s*matrix\.([A-Za-z0-9_-]+)\s*\}\}")


def build_steps(flows):
    for name, workflow in flows.items():
        for job_name, job in workflow.value["jobs"].items():
            for candidate in job.get("steps", []):
                if str(candidate.get("uses", "")).startswith("docker/build-push-action@"):
                    yield name, job_name, job, candidate.get("with") or {}


def test_every_file_an_image_build_reads_is_one_the_mount_check_reads(flows):
    # The mount check reads the build files the tree holds by name, and `file:` can name any file. So each file a
    # build step names (a matrix value is read from its job's own matrix), or `<context>/Dockerfile` when it names
    # none, must be a tracked file the check reads.
    listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, text=True, check=True)
    tracked = set(listed.stdout.split("\0"))
    seen = 0
    for name, job_name, job, given in build_steps(flows):

        def values(key):
            found = []
            for input_name, value in given.items():
                if str(input_name).lower() != key:
                    continue
                matrix = MATRIX_VALUE.fullmatch(str(value).strip())
                found += [entry[matrix.group(1)] for entry in job["strategy"]["matrix"]["include"]] if matrix else [value]
            return found

        for path in values("file") or [f"{context}/Dockerfile" for context in values("context")]:
            path = str(path).removeprefix("./")
            assert is_build_file(path) and path in tracked, (name, job_name, path)
            # No symbolic link on the way, as for a context: the build would read whatever it points at.
            parts = path.split("/")
            assert not any((ROOT / "/".join(parts[: i + 1])).is_symlink() for i in range(len(parts))), (name, job_name, path)
            seen += 1
    assert seen, "no image build found?"


def test_check_out_without_keeping_the_token(flows):
    for name, workflow in flows.items():
        for job_name, job in workflow.value["jobs"].items():
            for candidate in job.get("steps", []):
                if str(candidate.get("uses", "")).startswith("actions/checkout@"):
                    assert (candidate.get("with") or {}).get("persist-credentials") == "false", (name, job_name)


def test_give_every_job_a_timeout(flows):
    for name, workflow in flows.items():
        for job_name, job in workflow.value["jobs"].items():
            assert re.fullmatch(r"\d+", str(job.get("timeout-minutes", ""))), (name, job_name)


# --- CI ---------------------------------------------------------------------------------------------------------------


def test_ci_runs_on_every_pull_request_into_main_and_every_push_to_main(flows):
    assert flows["ci.yml"].value["on"] == {"push": {"branches": ["main"]}, "pull_request": {"branches": ["main"]}}


def test_ci_stops_a_superseded_run_only_on_a_pull_request(flows):
    # On a pull request a newer push makes the older run moot, and its merge job must not act on the older commit.
    # On main each commit's run is the record that it passed: one already running finishes.
    assert flows["ci.yml"].value["concurrency"] == {
        "group": "ci-${{ github.ref }}",
        "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
    }


def test_the_frontend_installs_without_install_scripts_and_audits_after_its_tests(flows):
    runs = [candidate.get("run") for candidate in job_of(flows, "ci.yml", "frontend")["steps"] if "run" in candidate]
    assert runs == ["npm ci --ignore-scripts", "npm run build", "npm run lint", "npm test", "npm run audit"]
    for candidate in job_of(flows, "ci.yml", "frontend")["steps"]:
        if "run" in candidate:
            assert candidate.get("working-directory") == "frontend"


def test_the_backend_audits_what_ships_with_the_pinned_pip_audit(flows):
    job = job_of(flows, "ci.yml", "backend")
    runs = [candidate.get("run") for candidate in job["steps"] if "run" in candidate]
    assert "pip install --require-hashes -r requirements-dev.lock" in runs
    audit = (
        'pip-audit --strict --disable-pip --require-hashes --progress-spinner off '
        '--cache-dir "$RUNNER_TEMP/pip-audit" -r requirements.lock'
    )
    assert audit in runs
    assert runs.index(audit) > runs.index("pip install --require-hashes -r requirements-dev.lock")
    # pip-audit is the development lock's, at an exact version, never the version an action installs that day.
    assert not any(str(candidate.get("uses", "")).startswith("pypa/gh-action-pip-audit@") for candidate in job["steps"])
    declared = (ROOT / "backend" / "requirements-dev.txt").read_text()
    assert re.search(r"^pip-audit==\d+\.\d+\.\d+\b", declared, re.M)
    assert re.search(r"^pip-audit==\d+\.\d+\.\d+ \\$", (ROOT / "backend" / "requirements-dev.lock").read_text(), re.M)


def test_the_action_tags_job_asks_github_about_each_actions_tag_with_a_read_only_token(flows):
    job = job_of(flows, "ci.yml", "action-tags")
    assert job["permissions"] == {"contents": "read"}
    assert int(job["timeout-minutes"]) <= 10
    steps = job["steps"]
    assert steps[0]["uses"].startswith("actions/checkout@")
    assert steps[1]["uses"].startswith("actions/setup-python@")
    # No package cache, as in a job that holds a token: nothing restored from another run's cache.
    assert "cache" not in (steps[1].get("with") or {})
    assert steps[2]["run"] == "pip install --require-hashes -r backend/requirements.lock"
    assert steps[3]["run"] == "python scripts/workflow_pins.py --online"
    assert steps[3]["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert len(steps) == 4


# --- The merge job ----------------------------------------------------------------------------------------------------


def test_the_merge_job_is_for_dependabots_frontend_npm_updates_into_main_only(flows):
    # A pull_request run uses the pull request's own copy of this workflow, so an Actions update would run the
    # fetch-metadata it proposes, with the write token. The branch that may merge is allowed, rather than others
    # excluded, so a kind of branch nobody thought of waits for review too.
    assert folded(merge_job(flows)["if"]) == [
        "github.event_name == 'pull_request'",
        "github.event.pull_request.user.login == 'dependabot[bot]'",
        "github.actor == 'dependabot[bot]'",
        "startsWith(github.head_ref, 'dependabot/npm_and_yarn/frontend/')",
        "github.event.pull_request.base.ref == 'main'",
    ]


def test_the_merge_job_needs_every_other_check(flows):
    jobs = flows["ci.yml"].value["jobs"]
    assert sorted(merge_job(flows)["needs"]) == sorted(name for name in jobs if name != "merge-dependabot")


# A package manager or an interpreter run as a command: the word, then a space or the end of the line.
RUNS_PACKAGE_CODE = re.compile(r"(?:^|[\s;&|(`])(?:npm|npx|node|pip|pip3|python|python3|uv|uvx|yarn|pnpm)(?=\s|$)", re.M)


def test_the_merge_job_runs_nothing_of_the_pull_request(flows):
    job = merge_job(flows)
    text = json.dumps(job)
    assert "actions/checkout" not in text
    for candidate in job["steps"]:
        run = candidate.get("run", "")
        assert "${{" not in run, candidate.get("name")
        assert not RUNS_PACKAGE_CODE.search(run), candidate.get("name")
        assert "continue-on-error" not in candidate
        assert "working-directory" not in candidate
    assert "continue-on-error" not in job
    assert step(job, id="metadata")["uses"].startswith("dependabot/fetch-metadata@")


def test_the_merge_job_checks_in_this_order(flows):
    assert [candidate["name"] for candidate in merge_job(flows)["steps"]] == [
        "Read the update type",
        "Find updates that npm's ^ treats as breaking below 1.0",
        "Find toolchain and indirect updates, which the daily run takes",
        "Label it for the daily run",
        "Check that main has not moved",
        "Merge the tested commit",
        "Say what happened",
    ]


def test_the_merge_merges_only_the_tested_commit_of_a_patch_or_minor_update_that_passed_every_hold(flows):
    merge = step(merge_job(flows), name="Merge the tested commit")
    assert merge["run"] == 'gh pr merge "$PR_URL" --squash --match-head-commit "$HEAD_SHA"'
    assert merge["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "GH_REPO": "${{ github.repository }}",
        "PR_URL": "${{ github.event.pull_request.html_url }}",
        "HEAD_SHA": "${{ github.event.pull_request.head.sha }}",
    }
    conditions = folded(merge["if"])
    assert conditions == [
        "(steps.metadata.outputs.update-type == 'version-update:semver-patch' || steps.metadata.outputs.update-type == 'version-update:semver-minor')",
        "steps.metadata.outputs.maintainer-changes != 'true'",
        # fetch-metadata finds maintainer changes by reading the description; the sections cut off are not read.
        "!contains(github.event.pull_request.body, '_Description has been truncated_')",
        "steps.below-one.outcome == 'success'",
        "steps.below-one.outputs.held == ''",
        "steps.toolchain.outcome == 'success'",
        "steps.toolchain.outputs.toolchain == ''",
        "steps.base.outputs.current == 'true'",
    ]


# The ^ check -----------------------------------------------------------------------------------------------------------


def dependency(name, before, after, kind):
    return {"dependencyName": name, "prevVersion": before, "newVersion": after, "updateType": f"version-update:semver-{kind}", "dependencyType": "direct:production"}


@requires_jq
def test_holds_what_npms_caret_treats_as_breaking_below_one(flows, tmp_path):
    check = step(merge_job(flows), id="below-one")
    assert check["env"] == {"DEPENDENCIES": "${{ steps.metadata.outputs.updated-dependencies-json }}"}

    def held(dependencies):
        return run_step(tmp_path, check["run"], {"DEPENDENCIES": json.dumps(dependencies)})

    assert held([dependency("drizzle-orm", "0.45.4", "0.46.0", "minor")])["output"] == "held=drizzle-orm 0.45.4 to 0.46.0\n"
    both = held([dependency("drizzle-orm", "0.45.4", "0.45.5", "patch"), dependency("recharts", "3.11.1", "3.12.0", "minor")])
    assert (both["status"], both["output"]) == (0, "held=\n")
    assert held([dependency("small", "0.1.2", "0.1.3", "patch")])["output"] == "held=\n"
    assert held([dependency("tiny", "0.0.3", "0.0.4", "patch")])["output"] == "held=tiny 0.0.3 to 0.0.4\n"
    assert held([dependency("tiny", "v0.0.3", "v0.0.4", "patch")])["output"] == "held=tiny v0.0.3 to v0.0.4\n"
    assert held([dependency("tiny", "0.0.9", "0.1.0", "minor")])["output"] == "held=tiny 0.0.9 to 0.1.0\n"
    assert held([dependency("toolkit", "0.9.2", "1.0.0", "major")])["output"] == "held=toolkit 0.9.2 to 1.0.0\n"
    assert held([dependency("mystery", "", "2.1.0", "patch")])["output"] == "held=mystery ? to 2.1.0\n"
    assert held([{"dependencyName": "mystery", "updateType": "version-update:semver-patch"}])["output"] == "held=mystery ? to ?\n"
    assert held([dependency("tagged", "latest", "2.1.1", "patch")])["output"] == "held=tagged latest to 2.1.1\n"
    assert held([dependency("spaced", "2.1.0 ", "2.1.1", "patch")])["output"] == "held=spaced 2.1.0? to 2.1.1\n"
    assert held([dependency("padded", "01.2.3", "01.3.0", "minor")])["output"] == "held=padded 01.2.3 to 01.3.0\n"
    assert held([dependency("padded", "01.2.3", "01.2.4", "patch")])["output"] == "held=\n"
    assert held([dependency("react", "19.3.0-rc.1", "19.3.0", "minor"), dependency("vite", "8.3.8", "8.3.9+build.2", "patch")])["output"] == "held=\n"
    for unreadable in ("", "{}", "[]", "not json", '["drizzle-orm"]'):
        result = run_step(tmp_path, check["run"], {"DEPENDENCIES": unreadable})
        assert result["status"] != 0, unreadable
        assert result["output"] == "", unreadable


@requires_jq
def test_writes_the_held_list_as_one_line(flows, tmp_path):
    check = step(merge_job(flows), id="below-one")
    minor = {"prevVersion": "0.45.4", "newVersion": "0.46.0", "updateType": "version-update:semver-minor"}

    def outputs(dependency):
        result = run_step(tmp_path, check["run"], {"DEPENDENCIES": json.dumps([dependency])})
        assert result["status"] == 0
        return outputs_of(result["output"])

    assert outputs({**minor, "dependencyName": "drizzle-orm", "newVersion": "0.46.0\nheld="}) == {"held": "drizzle-orm 0.45.4 to 0.46.0?held?"}
    assert outputs({**minor, "dependencyName": "\nmerge=yes"}) == {"held": "?merge?yes 0.45.4 to 0.46.0"}
    patch = {"dependencyName": "react", "prevVersion": "19.3.0", "updateType": "version-update:semver-patch"}
    assert outputs({**patch, "newVersion": "19.3.1\nheld="}) == {"held": "react 19.3.0 to 19.3.1?held?"}


# The toolchain check -------------------------------------------------------------------------------------------------

MAIN = "1" * 40
MERGED = "2" * 40


def at(version, **more):
    return {"version": version, "integrity": f"sha512-{version}", **more}


PACKAGE = {
    "name": "frontend",
    "dependencies": {"react": "^19.3.0", "recharts": "^3.11.0"},
    "devDependencies": {
        "@tailwindcss/vite": "^4.3.0",
        "@types/node": "^26.0.0",
        "@vitejs/plugin-react": "^6.3.0",
        "eslint": "^10.0.0",
        "tiny-lib": "^1.0.0",
        "typescript": "~6.0.3",
        "vite": "^8.3.8",
        "vitest": "^5.1.0",
    },
}
VITE_PEERS = {
    "peerDependencies": {"@types/node": "*", "jiti": ">=1.21.0", "terser": "^5.16.0"},
    "peerDependenciesMeta": {"@types/node": {"optional": True}, "jiti": {"optional": True}, "terser": {"optional": True}},
}
VITE = {"lightningcss": "^1.33.0", "picomatch": "^4.0.7", "rolldown": "~1.2.18"}
BEFORE = {
    "node_modules/react": at("19.3.1"),
    "node_modules/recharts": at("3.11.1", dependencies={"react-is": "^19.0.0", "clsx": "^2.1.0"}),
    "node_modules/react-is": at("19.3.1"),
    "node_modules/clsx": at("2.1.1"),
    "node_modules/vite": at("8.3.8", dependencies=VITE, **VITE_PEERS),
    "node_modules/lightningcss": at("1.33.0"),
    "node_modules/picomatch": at("4.0.7"),
    "node_modules/rolldown": at("1.2.19", optionalDependencies={"@rolldown/binding-linux-x64-gnu": "1.2.19"}),
    "node_modules/@rolldown/binding-linux-x64-gnu": at("1.2.19"),
    "node_modules/jiti": at("2.7.0"),
    "node_modules/@vitejs/plugin-react": at("6.3.0", dependencies={"@rolldown/pluginutils": "^1.0.1"}, peerDependencies={"vite": "^8.0.0"}),
    "node_modules/@rolldown/pluginutils": at("1.0.1"),
    "node_modules/@tailwindcss/vite": at("4.3.5", dependencies={"@tailwindcss/node": "4.3.5", "tailwindcss": "4.3.5"}),
    "node_modules/@tailwindcss/node": at("4.3.5", dependencies={"jiti": "^2.6.1", "lightningcss": "1.33.0", "enhanced-resolve": "^5.18.0"}),
    "node_modules/enhanced-resolve": at("5.18.3"),
    "node_modules/tailwindcss": at("4.3.5"),
    "node_modules/@types/node": at("26.6.11", dependencies={"undici-types": "~7.16.0"}),
    "node_modules/undici-types": at("7.16.0"),
    "node_modules/vitest": at("5.1.2", dependencies={"vite": "^8.0.0", "tinyexec": "^1.0.0"}),
    "node_modules/tinyexec": at("1.0.2"),
    "node_modules/eslint": at("10.15.0", dependencies={"cross-spawn": "^7.0.6"}),
    "node_modules/cross-spawn": at("7.0.6"),
    "node_modules/tiny-lib": at("1.0.0", dependencies={"picomatch": "^4.0.0"}),
    "node_modules/typescript": at("6.0.3"),
}


def lock(packages):
    return json.dumps({"name": "frontend", "lockfileVersion": 3, "requires": True, "packages": {"": PACKAGE, **packages}})


def contents(sha):
    return f"api -H Accept: application/vnd.github.raw+json repos/example/app/contents/frontend/package-lock.json?ref={sha}"


COMMIT = f"api repos/example/app/commits/{MERGED}"
COMPARE = f"api repos/example/app/compare/{MAIN}...{MERGED}"
MERGE_COMMIT = json.dumps({"sha": MERGED, "parents": [{"sha": MAIN}, {"sha": "3" * 40}]})


def changed(*names):
    return json.dumps({"files": [{"filename": name, "status": "modified"} for name in names]})


@pytest.fixture
def toolchain(flows, tmp_path):
    check = step(merge_job(flows), id="toolchain")

    def between(before, after, extra=None):
        routes = {COMMIT: MERGE_COMMIT, COMPARE: changed("frontend/package.json", "frontend/package-lock.json"), contents(MAIN): before, contents(MERGED): after}
        routes.update(extra or {})
        result = run_step(tmp_path, check["run"], {"GH_TOKEN": "stand-in", "GH_REPO": "example/app", "GITHUB_SHA": MERGED, "PATH": fake_gh(tmp_path, routes)})
        return result["output"] if result["status"] == 0 else f"failed: {result['status']}"

    def found(after, extra=None):
        return between(lock(BEFORE), after if isinstance(after, str) else lock(after), extra)

    found.between = between
    return found


def test_the_toolchain_check_reads_the_lockfiles_as_data_with_the_jobs_own_token(flows):
    job = merge_job(flows)
    check = step(job, id="toolchain")
    label = step(job, id="daily-run")
    assert check["env"] == {"GH_TOKEN": "${{ github.token }}", "GH_REPO": "${{ github.repository }}"}
    assert label["if"] == "steps.toolchain.outputs.toolchain != ''"


@requires_jq
def test_passes_a_direct_update_with_what_its_own_tree_gains_or_loses(toolchain):
    assert toolchain(BEFORE) == "toolchain=\n"
    assert toolchain({**BEFORE, "node_modules/react": at("19.3.2")}) == "toolchain=\n"
    gains = {**BEFORE, "node_modules/recharts": at("3.11.2", dependencies={"react-is": "^19.0.0", "clsx": "^2.1.0", "eventemitter3": "^5.0.1"}), "node_modules/eventemitter3": at("5.0.1")}
    assert toolchain(gains) == "toolchain=\n"
    loses = {**BEFORE, "node_modules/recharts": at("3.11.3", dependencies={"react-is": "^19.0.0"})}
    del loses["node_modules/clsx"]
    assert toolchain(loses) == "toolchain=\n"
    # vitest is a test tool: its own tree moves, and nothing the build runs.
    assert toolchain({**BEFORE, "node_modules/vitest": at("5.1.3", dependencies={"vite": "^8.0.0", "tinyexec": "^1.0.0"}), "node_modules/tinyexec": at("1.0.3")}) == "toolchain=\n"
    assert toolchain({**BEFORE, "node_modules/eslint": at("10.16.0", dependencies={"cross-spawn": "^7.0.6"})}) == "toolchain=\n"


@requires_jq
def test_holds_whatever_the_build_toolchain_runs(toolchain):
    assert toolchain({**BEFORE, "node_modules/picomatch": at("4.0.8")}) == "toolchain=picomatch (run by the toolchain)\n"
    # A direct update of the app's own that moves a copy Vite shares.
    shared = {**BEFORE, "node_modules/tiny-lib": at("1.0.1", dependencies={"picomatch": "^4.0.8"}), "node_modules/picomatch": at("4.0.8")}
    assert toolchain(shared) == "toolchain=picomatch (run by the toolchain)\n"
    assert toolchain({**BEFORE, "node_modules/lightningcss": at("1.33.1")}) == "toolchain=lightningcss (run by the toolchain)\n"
    # An optional peer Vite loads whenever it is installed.
    assert toolchain({**BEFORE, "node_modules/jiti": at("2.7.1")}) == "toolchain=jiti (run by the toolchain)\n"
    assert toolchain({**BEFORE, "node_modules/enhanced-resolve": at("5.18.4")}) == "toolchain=enhanced-resolve (run by the toolchain)\n"
    added = {**BEFORE, "node_modules/react": at("19.3.2", dependencies={"terser": "^5.44.0"}), "node_modules/terser": at("5.44.0")}
    assert toolchain(added) == "toolchain=terser (run by the toolchain)\n"


@requires_jq
def test_names_each_toolchain_package_that_moved_at_any_depth(toolchain):
    vite = {**BEFORE, "node_modules/vite": at("8.3.9", dependencies=VITE, **VITE_PEERS), "node_modules/rolldown": at("1.2.20", optionalDependencies={"@rolldown/binding-linux-x64-gnu": "1.2.19"})}
    assert toolchain(vite) == "toolchain=rolldown, vite\n"
    assert toolchain({**BEFORE, "node_modules/@rolldown/binding-linux-x64-gnu": {"version": "1.2.19", "integrity": "sha512-other"}}) == "toolchain=@rolldown/binding-linux-x64-gnu\n"
    assert toolchain({**BEFORE, "node_modules/@vitejs/plugin-react": at("6.3.1", dependencies={"@rolldown/pluginutils": "^1.0.1"})}) == "toolchain=@vitejs/plugin-react\n"
    assert toolchain({**BEFORE, "node_modules/@tailwindcss/node": at("4.3.6", dependencies={"jiti": "^2.6.1", "lightningcss": "1.33.0", "enhanced-resolve": "^5.18.0"})}) == "toolchain=@tailwindcss/node\n"
    assert toolchain({**BEFORE, "node_modules/tailwindcss": at("4.3.6")}) == "toolchain=tailwindcss\n"
    without = dict(BEFORE)
    del without["node_modules/@rolldown/binding-linux-x64-gnu"]
    assert toolchain(without) == "toolchain=@rolldown/binding-linux-x64-gnu\n"
    assert toolchain({**BEFORE, "node_modules/recharts/node_modules/esbuild": at("0.28.0")}) == "toolchain=esbuild\n"


@requires_jq
def test_holds_typescript_which_type_checks_every_image_build(toolchain):
    # The #70 review: `tsc -b && vite build` runs TypeScript in every image build, and 6.0.3 to 6.0.4 would merge.
    assert toolchain({**BEFORE, "node_modules/typescript": at("6.0.4")}) == "toolchain=typescript\n"


@requires_jq
def test_holds_every_indirect_update(toolchain):
    # A security update skips the cooldown and names only the indirect package it bumps.
    assert toolchain({**BEFORE, "node_modules/cross-spawn": at("7.1.2")}) == "toolchain=cross-spawn (indirect)\n"
    assert toolchain({**BEFORE, "node_modules/react-is": at("19.3.2")}) == "toolchain=react-is (indirect)\n"
    assert toolchain({**BEFORE, "node_modules/react/node_modules/qs": at("6.14.1")}) == "toolchain=qs (indirect)\n"


@requires_jq
def test_never_holds_a_type_package(toolchain):
    assert toolchain({**BEFORE, "node_modules/@types/node": at("26.6.12", dependencies={"undici-types": "~7.16.0"})}) == "toolchain=\n"
    assert toolchain({**BEFORE, "node_modules/@types/estree": at("1.0.8")}) == "toolchain=\n"


@requires_jq
def test_counts_a_copy_whose_download_source_moved_as_moved(toolchain):
    def source(url):
        return {"version": "4.0.7", "resolved": url}

    before = {**BEFORE, "node_modules/picomatch": source("https://registry.npmjs.org/picomatch/-/picomatch-4.0.7.tgz")}
    after = {**before, "node_modules/picomatch": source("https://elsewhere.example/picomatch-4.0.7.tgz")}
    assert toolchain.between(lock(before), lock(after)) == "toolchain=picomatch (run by the toolchain)\n"
    assert toolchain.between(lock(before), lock(before)) == "toolchain=\n"


@requires_jq
def test_holds_an_update_that_changes_any_file_but_the_frontend_package_files(toolchain):
    assert toolchain(BEFORE, {COMPARE: changed("frontend/package-lock.json")}) == "toolchain=\n"
    assert toolchain(BEFORE, {COMPARE: changed("frontend/package.json")}) == "toolchain=\n"
    assert toolchain(BEFORE, {COMPARE: changed("frontend/package-lock.json", "backend/requirements.txt")}) == "toolchain=backend/requirements.txt (outside the frontend package files)\n"
    assert toolchain(BEFORE, {COMPARE: changed(".github/workflows/ci.yml")}) == "toolchain=.github/workflows/ci.yml (outside the frontend package files)\n"
    assert toolchain(BEFORE, {COMPARE: changed("package-lock.json")}) == "toolchain=package-lock.json (outside the frontend package files)\n"
    renamed = json.dumps({"files": [{"filename": "frontend/package.json", "previous_filename": "frontend/old/package.json", "status": "renamed"}]})
    assert toolchain(BEFORE, {COMPARE: renamed}) == "toolchain=frontend/old/package.json (outside the frontend package files)\n"


@requires_jq
def test_fails_and_merges_nothing_when_a_lockfile_or_the_tested_merge_cannot_be_read(toolchain):
    assert toolchain(BEFORE, {COMPARE: None}).startswith("failed")
    assert toolchain(BEFORE, {COMPARE: json.dumps({"files": []})}).startswith("failed")
    assert toolchain(BEFORE, {COMPARE: json.dumps({"message": "Not Found"})}).startswith("failed")
    assert toolchain("not json").startswith("failed")
    assert toolchain(json.dumps({"name": "frontend", "lockfileVersion": 3})).startswith("failed")
    assert toolchain("").startswith("failed")
    assert toolchain(BEFORE, {contents(MAIN): None}).startswith("failed")
    assert toolchain(BEFORE, {COMMIT: json.dumps({"sha": MERGED, "parents": []})}).startswith("failed")
    assert toolchain(BEFORE, {COMMIT: None}).startswith("failed")


@requires_jq
def test_reads_this_repositorys_own_frontend_lockfile(toolchain):
    real = (ROOT / "frontend" / "package-lock.json").read_text()
    lockfile = json.loads(real)

    def bumped(path):
        copy = json.loads(real)
        copy["packages"][path] = {**copy["packages"][path], "version": "99.0.0", "integrity": "sha512-bumped"}
        return json.dumps(copy)

    assert toolchain.between(real, real) == "toolchain=\n"
    for runtime in ("node_modules/react", "node_modules/recharts", "node_modules/axios", "node_modules/eslint", "node_modules/@types/node", "node_modules/vitest"):
        assert runtime in lockfile["packages"], runtime
        assert toolchain.between(real, bumped(runtime)) == "toolchain=\n", runtime
    assert toolchain.between(real, bumped("node_modules/vite")) == "toolchain=vite\n"
    assert toolchain.between(real, bumped("node_modules/typescript")) == "toolchain=typescript\n"
    assert toolchain.between(real, bumped("node_modules/picomatch")) == "toolchain=picomatch (run by the toolchain)\n"
    assert toolchain.between(real, bumped("node_modules/cross-spawn")) == "toolchain=cross-spawn (indirect)\n"


@requires_jq
def held_patterns(flows):
    """The toolchain step's two patterns, roots and named packages, as Python reads them."""
    run = step(merge_job(flows), id="toolchain")["run"]
    roots = re.search(r'def roots: \[keys\[\] \| select\(test\("([^"]+)"\)\)\]', run).group(1)
    named = re.search(r'\| if test\("([^"]+)"\) then \$name', run).group(1)
    return re.compile(roots), re.compile(named)


def test_the_image_build_runs_only_packages_the_merge_job_holds(flows):
    # The #70 review: `vite build` loads vite.config.ts, which took defineConfig from vitest/config, so Vitest's
    # config module ran in every production build. The build now loads Vite, its plugins and TypeScript alone, each
    # held; Vitest reads its own vitest.config.ts. A new import or build step here is held, or this fails.
    package = json.loads((ROOT / "frontend" / "package.json").read_text())
    assert package["scripts"]["build"] == "tsc -b && vite build"
    roots, named = held_patterns(flows)
    for tool in ("typescript", "vite"):
        assert roots.search(f"node_modules/{tool}") and named.search(f"node_modules/{tool}"), tool
    config = (ROOT / "frontend" / "vite.config.ts").read_text()
    imported = re.findall(r"""^\s*import\b[^'"]*['"]([^'"]+)['"]""", config, re.M)
    assert imported, "vite.config.ts imports nothing?"
    for specifier in imported:
        package_name = "/".join(specifier.split("/")[:2]) if specifier.startswith("@") else specifier.split("/")[0]
        assert named.search(f"node_modules/{package_name}"), f"vite.config.ts imports {specifier}, which the merge job does not hold"
    assert not [specifier for specifier in imported if specifier == "vitest" or specifier.startswith("vitest/")]
    vitest_config = (ROOT / "frontend" / "vitest.config.ts").read_text()
    assert "from 'vitest/config'" in vitest_config and "./vite.config" in vitest_config
    # Both configs are type-checked; the image's build context (.dockerignore) holds vite.config.ts alone, and an
    # include that matches no file is no error. tsconfig files allow comments, so the include list is read alone.
    node_config = (ROOT / "frontend" / "tsconfig.node.json").read_text()
    include = re.findall(r'^\s*"include"\s*:\s*(\[[^\]]*\])', node_config, re.M)
    assert len(include) == 1 and set(json.loads(include[0])) == {"vite.config.ts", "vitest.config.ts"}


def test_labels_a_held_update_daily_run_with_the_jobs_own_token(flows, tmp_path):
    label = step(merge_job(flows), id="daily-run")
    env = {"GH_TOKEN": "stand-in", "GH_REPO": "example/app", "PR_URL": "https://github.com/example/app/pull/7"}
    # GitHub refuses a label description over 100 characters.
    description = "Left for the daily run: a build toolchain or indirect update, not merged by the bot"
    assert len(description) <= 100
    create = f"label create daily-run --force --color 5319E7 --description {description}"
    add = "pr edit https://github.com/example/app/pull/7 --add-label daily-run"
    assert run_step(tmp_path, label["run"], {**env, "PATH": fake_gh(tmp_path, {create: "", add: ""})})["status"] == 0
    assert run_step(tmp_path, label["run"], {**env, "PATH": fake_gh(tmp_path, {create: None, add: ""})})["status"] != 0


# The base check --------------------------------------------------------------------------------------------------------


@requires_jq
def test_merges_only_while_main_is_the_commit_the_checks_ran_on(flows, tmp_path):
    check = step(merge_job(flows), name="Check that main has not moved")
    tested, base, newer, head = "1" * 40, "2" * 40, "3" * 40, "4" * 40
    merged = json.dumps({"sha": tested, "parents": [{"sha": base}, {"sha": head}]})

    def ask(main, merge=merged):
        routes = {f"api repos/example/app/commits/{tested}": merge, "api repos/example/app/commits/main": None if main is None else json.dumps({"sha": main})}
        return run_step(tmp_path, check["run"], {"GH_TOKEN": "stand-in", "GH_REPO": "example/app", "GITHUB_SHA": tested, "PATH": fake_gh(tmp_path, routes)})

    same = ask(base)
    assert same["status"] == 0
    assert outputs_of(same["output"]) == {"tested": base, "main": base, "current": "true"}
    moved = ask(newer)
    assert moved["status"] == 0
    assert outputs_of(moved["output"]) == {"tested": base, "main": newer, "current": "false"}
    assert ask(None)["status"] != 0
    assert ask(base, None)["status"] != 0
    assert ask(base, json.dumps({"sha": tested, "parents": []}))["status"] != 0
    assert ask("not a commit")["status"] != 0


# The summary -----------------------------------------------------------------------------------------------------------

UPDATE = {
    "PR_URL": "https://github.com/example/app/pull/7",
    "HEAD_SHA": "0123456789abcdef0123456789abcdef01234567",
    "METADATA": "success",
    "UPDATE_TYPE": "version-update:semver-minor",
    "MAINTAINER_CHANGES": "false",
    "TRUNCATED": "false",
    "BELOW_ONE": "success",
    "HELD": "",
    "TOOLCHAIN_STEP": "success",
    "TOOLCHAIN": "",
    "BASE_CURRENT": "true",
}


@requires_jq
def test_says_plainly_in_the_summary_what_happened(flows, tmp_path):
    say = step(merge_job(flows), name="Say what happened")
    assert say["if"] == "always()"

    def summary(**outcomes):
        return run_step(tmp_path, say["run"], {**UPDATE, **outcomes})["summary"].strip()

    url = UPDATE["PR_URL"]
    assert summary(MERGE="success") == (
        f"Merged {url} at {UPDATE['HEAD_SHA']}. Nothing is released by a merge: the next release tag ships it (docs/DELIVERY.md)."
    )
    assert summary(MERGE="skipped", TOOLCHAIN="vite", LABELLED="success") == (
        f"Left for the daily run: {url} moves vite: the build toolchain, what it runs, or an indirect update, "
        "none of which this job merges. It is labelled daily-run."
    )
    assert summary(MERGE="skipped", TOOLCHAIN="vite", LABELLED="failure").endswith("Labelling it daily-run failed (failure): label it by hand.")
    assert summary(MERGE="skipped", METADATA="failure") == f"Left for review: {url}. Its update type could not be read (failure)."
    assert summary(MERGE="skipped", BELOW_ONE="failure") == f"Left for review: {url}. Its updated dependencies could not be read (failure)."
    assert summary(MERGE="skipped", TOOLCHAIN_STEP="failure") == (
        f"Left for review: {url}. Whether it moves the build toolchain, what that runs, or an indirect dependency could not be read (failure)."
    )
    assert summary(MERGE="skipped", HELD="drizzle-orm 0.45.4 to 0.46.0") == (
        f"Left for review: {url} updates drizzle-orm 0.45.4 to 0.46.0. Below 1.0, npm's ^ treats a minor update as breaking, "
        "and below 0.1 a patch too (a version that cannot be read, shown as it came or as ?, counts as below 0.1), so such an update waits for a person."
    )
    assert summary(MERGE="skipped", UPDATE_TYPE="version-update:semver-major") == (
        f"Left for review: {url} is version-update:semver-major, maintainer changes: false, description truncated: false. "
        "Only a patch or minor update whose maintainers did not change and whose description is complete is merged."
    )
    assert summary(MERGE="skipped", TRUNCATED="true").startswith(f"Left for review: {url} is version-update:semver-minor, maintainer changes: false, description truncated: true.")
    assert summary(MERGE="skipped", BASE_CURRENT="false", TESTED_BASE="2" * 40, MAIN_HEAD="3" * 40) == (
        f"Left for review: {url} was tested on main at {'2' * 40}, but main is now at {'3' * 40}, so it was not merged: "
        "a squash onto the newer main would be untested. It waits for a rebase onto main, whose checks run again. "
        "Comment @dependabot rebase on it; Dependabot rebases by itself only on conflict."
    )
    assert summary(MERGE="skipped", BASE_CURRENT="") == (
        f"Left for review: {url}. Whether main moved since its checks ran could not be read (the step's log says why), so it was not merged."
    )
    assert summary(MERGE="failure") == f"Left for review: GitHub did not merge {url} (failure). The merge step's log says why."


# --- The daily audit --------------------------------------------------------------------------------------------------


def test_the_audit_runs_every_day_off_the_hour_and_on_demand(flows):
    on = flows["audit.yml"].value["on"]
    assert set(on) == {"schedule", "workflow_dispatch"}
    [entry] = on["schedule"]
    minute, _hour, day, month, weekday = entry["cron"].split(" ")
    assert (day, month, weekday) == ("*", "*", "*")
    assert minute != "0"


def test_the_audit_checks_each_ecosystem_that_ships_strictly(flows):
    jobs = flows["audit.yml"].value["jobs"]
    assert set(jobs) == {"npm", "python", "images"}
    npm = [candidate.get("run") for candidate in jobs["npm"]["steps"] if "run" in candidate]
    assert npm == ["npm ci --ignore-scripts", "npm run audit -- --strict"]
    python = [candidate.get("run") for candidate in jobs["python"]["steps"] if "run" in candidate]
    assert python[0] == "pip install --require-hashes -r requirements-dev.lock"
    for lock_file in ("requirements.lock", "requirements-dev.lock"):
        assert (
            'pip-audit --strict --disable-pip --require-hashes --progress-spinner off '
            f'--cache-dir "$RUNNER_TEMP/pip-audit" -r {lock_file}'
        ) in python


def test_the_audit_scans_both_published_images_as_a_release_does(flows):
    # The release's own steps, from the checkout to its last scan, and nothing after them: both platforms of one
    # uncached build, each scanned by its digest, and no credential to publish with.
    images = flows["audit.yml"].value["jobs"]["images"]
    release = flows["release.yml"].value["jobs"]["build-and-publish"]
    assert images["strategy"]["matrix"]["include"] == [
        {key: value for key, value in entry.items() if key != "image"} for entry in release["strategy"]["matrix"]["include"]
    ]
    assert images["services"] == release["services"]
    scans = scan_steps(release)
    assert len(scans) == 2
    assert images["steps"] == release["steps"][: release["steps"].index(scans[-1]) + 1]


def scan_steps(job):
    return [candidate for candidate in job["steps"] if str(candidate.get("name", "")).startswith("Scan the ")]


# --- The release ------------------------------------------------------------------------------------------------------


def test_the_release_runs_only_for_a_version_tag_and_runs_no_package_manager_beside_its_token(flows):
    release = flows["release.yml"].value
    assert release["on"] == {"push": {"tags": ["v*.*.*"]}}
    for job_name, job in release["jobs"].items():
        for candidate in job.get("steps", []):
            assert not RUNS_PACKAGE_CODE.search(candidate.get("run", "")), (job_name, candidate.get("name"))


SCANNED = "localhost:5000/slink-${{ matrix.name }}@${{ steps.build.outputs.digest }}"
# Trivy as a container pinned by digest, given nothing of the runner's but the host network, to reach the job's
# registry: no file, no variable, no token.
SCANNER = re.compile(
    r"docker run --rm --network host (?P<image>aquasec/trivy:(?P<version>\d+\.\d+\.\d+)@sha256:[0-9a-f]{64}) "
    r'image --platform (?P<platform>linux/[a-z0-9]+) --image-src remote --exit-code 1 --ignore-unfixed --severity CRITICAL,HIGH "\$IMAGE"'
)
# Actions handed the job's token by default: trivy-action passes it to setup-trivy, whose checkout leaves it on disk.
TOKEN_BY_DEFAULT = ("aquasecurity/trivy-action", "aquasecurity/setup-trivy")


def test_the_release_publishes_the_digest_it_scanned_on_both_platforms_from_one_uncached_build(flows):
    # The #77 review, round 1: the release scanned a fresh amd64 build, then built again to push, from the Actions
    # cache, for amd64 and arm64, so a cached `apt-get upgrade` layer could ship while the scan read 0/0, and arm64 was
    # never scanned. Now one build of both platforms, with no cache, goes to the job's own registry, and each platform
    # is scanned there by digest before that digest is copied to GHCR. Round 2: trivy-action handed the job's token to
    # setup-trivy, whose checkout left it on disk from the first scan on, with the scanner on PATH for every later
    # step, publish included. So the scanner is a container pinned by digest, and no GHCR login exists before both
    # scans: before the login run only the checkout, the builder, the build and the scans.
    job = flows["release.yml"].value["jobs"]["build-and-publish"]
    steps = job["steps"]
    [registry] = job["services"].values()
    assert re.fullmatch(r"registry:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}", registry["image"])
    assert registry["ports"] == ["127.0.0.1:5000:5000"]  # the runner's loopback only
    [buildx] = [candidate for candidate in steps if uses(candidate, "docker/setup-buildx-action")]
    assert list(buildx["with"]) == ["driver-opts"]
    # On the runner's network, to reach the job's registry, with BuildKit itself pinned by digest.
    options = buildx["with"]["driver-opts"].split()
    assert len(options) == 2 and options[0] == "network=host"
    assert re.fullmatch(r"image=moby/buildkit:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}", options[1]), options
    # One build, so no second one, unscanned, can be what is pushed.
    [build] = [candidate for candidate in steps if uses(candidate, "docker/build-push-action")]
    given = build["with"]
    assert build["id"] == "build"
    assert given["platforms"] == "linux/amd64,linux/arm64"
    assert (given["push"], given["no-cache"]) == ("true", "true")
    assert given["tags"] == "localhost:5000/slink-${{ matrix.name }}:candidate"
    assert not {"cache-from", "cache-to", "load", "outputs"} & set(given)
    scans = scan_steps(job)
    found = [SCANNER.fullmatch(scan.get("run", "").strip()) for scan in scans]
    assert found and all(found), [scan.get("run") for scan in scans]
    assert [match["platform"] for match in found] == given["platforms"].split(",")
    assert len({match["image"] for match in found}) == 1
    assert tuple(int(part) for part in found[0]["version"].split(".")) >= (0, 70, 0)
    for scan in scans:
        assert scan["env"] == {"IMAGE": SCANNED}
    [login] = [candidate for candidate in steps if uses(candidate, "docker/login-action")]
    before = steps[: steps.index(login)]
    assert [str(candidate.get("uses", "run")).split("@")[0] for candidate in before] == [
        "actions/checkout",
        "docker/setup-buildx-action",
        "docker/build-push-action",
        "run",
        "run",
    ]
    assert before[3:] == scans
    publish = step(job, name="Publish the scanned digest")
    [attest] = [candidate for candidate in steps if uses(candidate, "actions/attest-build-provenance")]
    order = [steps.index(candidate) for candidate in (build, *scans, login, publish, attest)]
    assert order == sorted(order), [candidate.get("name") for candidate in steps]
    assert publish["env"] == {
        "SOURCE": SCANNED,
        "TARGET": "${{ matrix.image }}:${{ github.ref_name }}",
        "DIGEST": "${{ steps.build.outputs.digest }}",
    }
    assert attest["with"]["subject-digest"] == "${{ steps.build.outputs.digest }}"
    # Nothing restored from, or saved to, the Actions cache: the scans fetch Trivy's database afresh in their container.
    for candidate in steps:
        assert not {"cache-from", "cache-to", "cache-binary"} & set(candidate.get("with") or {}), candidate.get("name")


def test_no_workflow_uses_an_action_that_leaves_the_jobs_token_on_disk(flows):
    found = [
        (name, job_name, candidate.get("uses"))
        for name, workflow in flows.items()
        for job_name, job in workflow.value["jobs"].items()
        for candidate in job.get("steps", [])
        if any(uses(candidate, action) for action in TOKEN_BY_DEFAULT)
    ]
    assert found == []


@requires_jq
def test_the_release_tags_only_the_scanned_digest_and_fails_if_the_registry_names_another(flows, tmp_path):
    publish = step(flows["release.yml"].value["jobs"]["build-and-publish"], name="Publish the scanned digest")
    scanned = "sha256:" + "a" * 64
    target = "ghcr.io/northglass-labs/slink-api:v1.2.3"
    create = f"buildx imagetools create --tag {target} localhost:5000/slink-api@{scanned}"
    inspect = f"buildx imagetools inspect {target} --format {{{{json .Manifest}}}}"

    def index(digest):
        return json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json", "digest": digest})

    def publish_with(routes, digest=scanned):
        path = fake_command(tmp_path, "docker", routes)
        env = {"SOURCE": f"localhost:5000/slink-api@{digest}", "TARGET": target, "DIGEST": digest, "PATH": path}
        result = run_step(tmp_path, publish["run"], env)
        calls = Path(path.split(":")[0], "calls")
        return result["status"], calls.read_text().splitlines() if calls.exists() else []

    assert publish_with({create: "", inspect: index(scanned)}) == (0, [create, inspect])
    assert publish_with({create: "", inspect: index("sha256:" + "b" * 64)})[0] != 0
    assert publish_with({create: None, inspect: index(scanned)})[0] != 0
    assert publish_with({create: "", inspect: None})[0] != 0
    assert publish_with({create: "", inspect: "not json"})[0] != 0
    assert publish_with({create: "", inspect: json.dumps({"digest": ""})})[0] != 0
    # A digest that is not one copies nothing.
    for digest in ("", "sha256:", "sha256:" + "A" * 64, "latest"):
        assert publish_with({create: "", inspect: index(digest)}, digest) == (1, []), digest


# --- Dependabot -------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def dependabot(wp):
    value, problems = wp.read_yaml((ROOT / ".github" / "dependabot.yml").read_text())
    assert problems == []
    return value["updates"]


def update_for(dependabot, ecosystem, directory):
    [found] = [entry for entry in dependabot if entry["package-ecosystem"] == ecosystem and entry["directory"] == directory]
    return found


def test_dependabot_covers_every_ecosystem_that_ships(dependabot):
    assert sorted((entry["package-ecosystem"], entry["directory"]) for entry in dependabot) == [
        ("docker", "/backend"),
        ("docker", "/frontend"),
        ("docker-compose", "/"),
        ("github-actions", "/"),
        ("npm", "/frontend"),
        ("pip", "/backend"),
    ]


def test_dependabot_proposes_daily_after_a_three_day_cooldown(dependabot):
    # Version updates wait three days, so a bad or malicious publish has time to be caught and withdrawn; security
    # updates, a repository setting, do not wait.
    for entry in dependabot:
        assert entry["schedule"] == {"interval": "daily"}, entry["package-ecosystem"]
        assert entry["cooldown"] == {"default-days": "3"}, entry["package-ecosystem"]


def matches(pattern, name):
    return re.fullmatch(".*".join(re.escape(part) for part in pattern.split("*")), name) is not None


def test_npm_groups_stay_small_so_dependabot_does_not_cut_a_description_short(dependabot):
    # The merge job leaves an update whose description was cut short for review; GitHub cuts at 65,536 characters,
    # which a group of eight updates passed. Each dependency joins the first group it matches.
    npm = update_for(dependabot, "npm", "/frontend")
    groups = list(npm["groups"].items())
    assert groups[-1] == ("major", {"patterns": ["*"], "update-types": ["major"]})
    minor_and_patch = groups[:-1]
    for name, group in minor_and_patch:
        assert group["update-types"] == ["minor", "patch"], name
    assert minor_and_patch[-1][1]["patterns"] == ["*"]
    package = json.loads((ROOT / "frontend" / "package.json").read_text())
    members = {name: [] for name, _ in minor_and_patch}
    for dependency_name in {**package["dependencies"], **package["devDependencies"]}:
        group = next(name for name, group in minor_and_patch if any(matches(pattern, dependency_name) for pattern in group["patterns"]))
        members[group].append(dependency_name)
    for name, dependencies in members.items():
        assert len(dependencies) <= 5, (name, dependencies)
    assert npm["groups"]["vite"]["patterns"] == ["vite", "@vitejs/*", "tailwindcss", "@tailwindcss/*"]
    assert int(npm["open-pull-requests-limit"]) > len(groups)


def test_dependabot_keeps_the_holds_ci_depends_on(dependabot):
    npm = update_for(dependabot, "npm", "/frontend")
    assert {"dependency-name": "typescript", "versions": [">=6.1.0"]} in npm["ignore"]
    assert update_for(dependabot, "docker", "/frontend")["ignore"] == [{"dependency-name": "node", "update-types": ["version-update:semver-major"]}]
    assert update_for(dependabot, "docker", "/backend")["ignore"] == [
        {"dependency-name": "python", "update-types": ["version-update:semver-major", "version-update:semver-minor"]}
    ]


def test_actions_updates_come_grouped_and_wait_for_review(dependabot):
    actions = update_for(dependabot, "github-actions", "/")
    assert actions["groups"] == {
        "minor-and-patch": {"patterns": ["*"], "update-types": ["minor", "patch"]},
        "major": {"patterns": ["*"], "update-types": ["major"]},
    }
