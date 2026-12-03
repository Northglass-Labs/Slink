"""The workflow pins check (scripts/workflow_pins.py): every action pinned to a
commit with its full version in a comment, on the repository's list, at or above
its minimum version; and, online, each version's tag is that commit and GitHub's
advisory database has nothing for it.

Ported from the maintainers' template (its scripts/release/lib/workflows.mjs and
tests), including the cases its reviews found. The template's job digests are
left out: no job here can see a deploy secret.
"""

import importlib.util
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.no_db

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "workflow_pins.py"


def load():
    spec = importlib.util.spec_from_file_location("workflow_pins", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["workflow_pins"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def wp():
    return load()


SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"
OTHER = "0123456789abcdef0123456789abcdef01234567"


def workflow_text(*uses: str) -> str:
    steps = "\n".join(f"      - uses: {use}" for use in uses)
    return f"name: CI\non:\n  push:\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n{steps}\n"


def pins(wp, actions=None, accepted=None):
    actions = actions if actions is not None else {"actions/checkout": "v7.0.1"}
    return wp.Pins(
        actions=list(actions),
        minimums=dict(actions),
        accepted_advisories=[] if accepted is None else accepted,
    )


def problems_for(wp, text, **kwargs):
    return wp.workflow_problems([wp.read_workflow("ci.yml", text)], pins(wp, **kwargs))


# --- Reading a workflow as YAML ---------------------------------------------


def test_reads_each_uses_with_the_comment_on_its_line(wp):
    workflow = wp.read_workflow("ci.yml", workflow_text(f"actions/checkout@{SHA} # v7.0.1"))
    assert workflow.problems == []
    assert [(use.value, use.comment) for use in workflow.uses] == [(f"actions/checkout@{SHA}", "v7.0.1")]
    assert workflow.value["on"] == {"push": None}
    assert list(workflow.value["jobs"]) == ["build"]


def test_reads_uses_however_yaml_writes_the_key(wp):
    # A reader of text missed what the parser reads: a quoted key, an escaped key,
    # a flow mapping. Each is still a `uses` and is held to the rule.
    text = (
        "on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n"
        '      - "uses": actions/checkout@main\n'
        '      - "u\\x73es": actions/checkout@v7\n'
        "      - {uses: evil/action@main}\n"
    )
    workflow = wp.read_workflow("ci.yml", text)
    assert workflow.problems == []
    assert [use.value for use in workflow.uses] == ["actions/checkout@main", "actions/checkout@v7", "evil/action@main"]
    problems = wp.workflow_problems([workflow], pins(wp))
    assert len([problem for problem in problems if "not an action pinned to a commit" in problem]) == 3


@pytest.mark.parametrize(
    "text, what",
    [
        ("on: push\njobs: &j\n  a:\n    runs-on: x\n    steps: []\n", "anchor"),
        ("on: push\nx: &a 1\njobs:\n  a:\n    runs-on: *a\n    steps: []\n", "alias"),
        ("on: push\nbase: {runs-on: x}\njobs:\n  a:\n    <<: {runs-on: x}\n    steps: []\n", "merge key"),
        ("on: push\njobs:\n  a:\n    runs-on: !!str x\n    steps: []\n", "explicit tag"),
        ("on: push\njobs:\n  a:\n    ? [x]\n    : y\n    steps: []\n", "not text"),
        ("on: push\njobs:\n  a:\n    runs-on: x\n    runs-on: y\n    steps: []\n", "twice"),
        ("on: push\njobs:\n  a: {}\n---\non: push\n", "documents"),
        ("on: push\njobs: [\n", "YAML"),
    ],
)
def test_refuses_what_a_workflow_never_needs(wp, text, what):
    workflow = wp.read_workflow("ci.yml", text)
    assert workflow.problems, what
    assert any(what in problem for problem in workflow.problems), workflow.problems
    assert workflow.uses == []


@pytest.mark.parametrize("character", ["\u0085", "\u2028", "\u2029", "\u0007", "\u001b"])
def test_refuses_characters_yaml_readers_disagree_on(wp, character):
    # NEL, LS and PS are a line break to PyYAML and libyaml and none to the
    # YAML 1.2 readers: a comment to one is a key to another.
    text = f"on: push\njobs:\n  a:\n    runs-on: x # note{character}shell: evil\n    steps: []\n"
    workflow = wp.read_workflow("ci.yml", text)
    assert any(f"U+{ord(character):04X}" in problem for problem in workflow.problems), workflow.problems


def test_refuses_a_lone_carriage_return_and_a_late_byte_order_mark(wp):
    assert wp.read_workflow("ci.yml", "on: push\rjobs: {}\n").problems
    assert wp.read_workflow("ci.yml", "on: push\njobs:\n  a:\n    runs-on: \ufeffx\n").problems
    assert not wp.read_workflow("ci.yml", "\ufeffon: push\njobs:\n  a:\n    runs-on: x\n    steps: []\n").problems
    assert not wp.read_workflow("ci.yml", "on: push\r\njobs:\r\n  a:\r\n    runs-on: x\r\n    steps: []\r\n").problems


@pytest.mark.parametrize("value", ["", " [a, b]", " {x: y}"])
def test_refuses_a_uses_that_is_not_text(wp, value):
    # Nothing the checker cannot read passes it: an empty, listed or mapped `uses` is refused, never skipped.
    text = f"on: push\njobs:\n  a:\n    runs-on: x\n    steps:\n      - uses:{value}\n"
    workflow = wp.read_workflow("ci.yml", text)
    assert any("a uses that is not text" in problem for problem in workflow.problems), workflow.problems
    assert any("a uses that is not text" in problem for problem in wp.workflow_problems([workflow], pins(wp)))


def test_refuses_a_workflow_with_no_jobs(wp):
    assert any("no jobs" in problem for problem in wp.read_workflow("ci.yml", "on: push\n").problems)


# --- The action pins, offline -----------------------------------------------


def test_passes_an_action_pinned_to_a_commit_with_its_full_version(wp):
    assert problems_for(wp, workflow_text(f"actions/checkout@{SHA} # v7.0.1")) == []


@pytest.mark.parametrize(
    "uses",
    [
        "actions/checkout@v7.0.1",
        "actions/checkout@main",
        f"actions/checkout@{SHA[:12]}",
        f"actions/checkout@{SHA.upper()}",
        "./local-action",
        "docker://alpine:3.20",
        f"actions/check\u043eut@{SHA}",  # a Cyrillic letter in the name
    ],
)
def test_refuses_an_action_not_pinned_to_a_commit(wp, uses):
    problems = problems_for(wp, workflow_text(f"{uses} # v7.0.1"))
    assert any("not an action pinned to a commit" in problem for problem in problems), problems


def test_allows_a_workflow_of_this_repository_called_as_a_job(wp):
    text = "on: push\njobs:\n  call:\n    uses: ./.github/workflows/other.yml\n"
    assert problems_for(wp, text) == []


@pytest.mark.parametrize("comment", ["", "# v7", "# v7.0", "# 7.0.1", "# v7.0.1-beta", "# latest"])
def test_refuses_a_pin_without_its_full_version_in_the_comment(wp, comment):
    problems = problems_for(wp, workflow_text(f"actions/checkout@{SHA} {comment}".rstrip()))
    assert any("full version" in problem for problem in problems), problems


def test_refuses_an_action_that_is_not_on_the_list(wp):
    problems = problems_for(wp, workflow_text(f"someone/action@{SHA} # v1.0.0"))
    assert any("not on this repository's list" in problem for problem in problems), problems


def test_refuses_an_action_with_no_minimum_and_a_pin_below_its_minimum(wp):
    no_minimum = wp.workflow_problems(
        [wp.read_workflow("ci.yml", workflow_text(f"actions/checkout@{SHA} # v7.0.1"))],
        wp.Pins(actions=["actions/checkout"], minimums={}, accepted_advisories=[]),
    )
    assert any("no minimum version" in problem for problem in no_minimum), no_minimum
    # The review's downgrade: an old version's tag really is its commit, so only the minimum stops it.
    below = problems_for(wp, workflow_text(f"actions/checkout@{OTHER} # v4.1.2"))
    assert any("below the minimum version v7.0.1" in problem for problem in below), below
    assert problems_for(wp, workflow_text(f"actions/checkout@{OTHER} # v7.0.0")) != []
    assert problems_for(wp, workflow_text(f"actions/checkout@{OTHER} # v6.9.9")) != []


def test_passes_dependabots_bump_upward_and_leaves_its_commit_to_the_tag_check(wp):
    assert problems_for(wp, workflow_text(f"actions/checkout@{OTHER} # v7.0.2")) == []
    assert problems_for(wp, workflow_text(f"actions/checkout@{OTHER} # v8.0.0")) == []
    assert problems_for(wp, workflow_text(f"actions/checkout@{OTHER} # v7.10.0")) == []


def test_refuses_one_action_pinned_two_ways(wp):
    text = workflow_text(f"actions/checkout@{SHA} # v7.0.1", f"actions/checkout@{OTHER} # v7.0.2")
    problems = problems_for(wp, text)
    assert any("one commit and one version for an action" in problem for problem in problems), problems


def test_refuses_the_triggers_that_run_a_pull_requests_code_with_secrets(wp):
    for trigger in ("pull_request_target", "workflow_run"):
        text = f"on:\n  {trigger}:\njobs:\n  a:\n    runs-on: x\n    steps: []\n"
        problems = problems_for(wp, text)
        assert any(trigger in problem for problem in problems), problems


def test_refuses_unsecure_commands(wp):
    text = "on: push\nenv:\n  ACTIONS_ALLOW_UNSECURE_COMMANDS: true\njobs:\n  a:\n    runs-on: x\n    steps: []\n"
    assert any("ACTIONS_ALLOW_UNSECURE_COMMANDS" in problem for problem in problems_for(wp, text))


def test_lists_each_action_once_for_the_online_checks(wp):
    workflows = [
        wp.read_workflow("a.yml", workflow_text(f"actions/checkout@{SHA} # v7.0.1", f"actions/setup-node@{OTHER} # v7.1.0")),
        wp.read_workflow("b.yml", workflow_text(f"actions/checkout@{SHA} # v7.0.1", "./.github/workflows/c.yml")),
    ]
    refs = wp.action_refs(workflows)
    assert [(ref.action, ref.sha, ref.version) for ref in refs] == [
        ("actions/checkout", SHA, "v7.0.1"),
        ("actions/setup-node", OTHER, "v7.1.0"),
    ]


# --- The tag check, online --------------------------------------------------


def answer(wp, status, body=None, **headers):
    return wp.Answer(status=status, json=body, **headers)


def ref_of(wp, action="actions/checkout", sha=SHA, version="v7.0.1"):
    return wp.ActionRef(action=action, sha=sha, version=version)


def routes(wp, table):
    calls = []

    def api(path):
        calls.append(path)
        if path not in table:
            raise AssertionError(f"unexpected request {path}")
        value = table[path]
        if isinstance(value, Exception):
            raise value
        return value

    api.calls = calls
    return api


TAG = "/repos/actions/checkout/git/ref/tags/v7.0.1"


def test_passes_a_lightweight_tag_that_is_the_pinned_commit(wp):
    api = routes(wp, {TAG: answer(wp, 200, {"object": {"type": "commit", "sha": SHA}})})
    assert wp.action_tag_problems([ref_of(wp)], api) == []


def test_peels_an_annotated_tag_to_its_commit(wp):
    api = routes(
        wp,
        {
            TAG: answer(wp, 200, {"object": {"type": "tag", "sha": "a" * 40}}),
            "/repos/actions/checkout/git/tags/" + "a" * 40: answer(wp, 200, {"object": {"type": "commit", "sha": SHA}}),
        },
    )
    assert wp.action_tag_problems([ref_of(wp)], api) == []


def test_fails_a_commit_that_is_not_the_tags(wp):
    # A fork's commit shares the action repository's object store and runs under its name.
    api = routes(wp, {TAG: answer(wp, 200, {"object": {"type": "commit", "sha": OTHER}})})
    [problem] = wp.action_tag_problems([ref_of(wp)], api)
    assert f"is the commit {OTHER}, not {SHA}" in problem


def test_fails_closed_on_a_missing_tag_and_on_any_answer_it_cannot_read(wp):
    assert "has no tag v7.0.1" in wp.action_tag_problems([ref_of(wp)], routes(wp, {TAG: answer(wp, 404, {})}))[0]
    for unreadable in (answer(wp, 200, None), answer(wp, 200, {"object": {}}), answer(wp, 500, {}), answer(wp, 200, [])):
        problems = wp.action_tag_problems([ref_of(wp)], routes(wp, {TAG: unreadable}))
        assert problems and "fails closed" in problems[0], problems
    problems = wp.action_tag_problems([ref_of(wp)], routes(wp, {TAG: RuntimeError("rate limited (429), gave up after 4 tries")}))
    assert "could not be asked" in problems[0] and "fails closed" in problems[0]


def test_asks_about_an_action_in_a_folder_by_its_repository(wp):
    api = routes(wp, {"/repos/github/codeql-action/git/ref/tags/v4.31.0": answer(wp, 200, {"object": {"type": "commit", "sha": SHA}})})
    assert wp.action_tag_problems([ref_of(wp, "github/codeql-action/init", SHA, "v4.31.0")], api) == []


# --- The advisory check, online ---------------------------------------------


def advisories_route(pinned, kind):
    from urllib.parse import quote

    return f"/advisories?ecosystem=actions&affects={quote(pinned, safe='')}&type={kind}&per_page=100"


def clean_routes(wp, pinned="actions/checkout@7.0.1", **override):
    table = {advisories_route(pinned, kind): answer(wp, 200, []) for kind in ("reviewed", "malware", "unreviewed")}
    for kind, value in override.items():
        table[advisories_route(pinned, kind)] = value
    return table


ADVISORY = {
    "ghsa_id": "GHSA-cxww-7g56-2vh6",
    "severity": "high",
    "summary": "Arbitrary file write\nmore",
    "withdrawn_at": None,
    "vulnerabilities": [{"first_patched_version": "4.1.3"}],
}


def test_passes_a_version_no_advisory_affects(wp):
    assert wp.action_advisory_problems([ref_of(wp)], routes(wp, clean_routes(wp))) == []


def test_fails_on_any_advisory_not_withdrawn_naming_the_fixed_version(wp):
    api = routes(wp, clean_routes(wp, reviewed=answer(wp, 200, [ADVISORY, {**ADVISORY, "ghsa_id": "GHSA-2222-3333-4444", "withdrawn_at": "2026-01-01T00:00:00Z"}])))
    [problem] = wp.action_advisory_problems([ref_of(wp)], api)
    assert "GHSA-cxww-7g56-2vh6 (high, reviewed)" in problem
    assert "first fixed in 4.1.3" in problem
    assert "Arbitrary file write." in problem or "Arbitrary file write" in problem
    assert "\n" not in problem


def test_fails_closed_when_the_advisory_database_cannot_be_read(wp):
    for unreadable in (answer(wp, 500, {}), answer(wp, 200, {"message": "x"}), answer(wp, 200, [1]), RuntimeError("network error (boom)")):
        problems = wp.action_advisory_problems([ref_of(wp)], routes(wp, clean_routes(wp, unreviewed=unreadable)))
        assert problems and "fails closed" in problems[0], problems


ACCEPTED = {
    "advisory": "GHSA-cxww-7g56-2vh6",
    "action": "actions/checkout",
    "approved": "2026-12-01",
    "expires": "2026-12-20",
    "why": "No fixed version yet; the job runs no artifact.",
}


def test_accepts_an_advisory_the_owner_accepted_until_its_expiry_and_never_malware(wp):
    reviewed = routes(wp, clean_routes(wp, reviewed=answer(wp, 200, [ADVISORY])))
    assert wp.action_advisory_problems([ref_of(wp)], reviewed, accepted=[ACCEPTED], today="2026-12-02") == []
    assert wp.action_advisory_problems([ref_of(wp)], reviewed, accepted=[ACCEPTED], today="2026-12-20") == []
    assert wp.action_advisory_problems([ref_of(wp)], reviewed, accepted=[ACCEPTED], today="2026-12-21") != []
    # For another action, it accepts nothing.
    elsewhere = {**ACCEPTED, "action": "actions/setup-node"}
    assert wp.action_advisory_problems([ref_of(wp)], reviewed, accepted=[elsewhere], today="2026-12-02") != []
    malware = routes(wp, clean_routes(wp, malware=answer(wp, 200, [ADVISORY])))
    [problem] = wp.action_advisory_problems([ref_of(wp)], malware, accepted=[ACCEPTED], today="2026-12-02")
    assert "malware" in problem and "pin another commit" in problem


@pytest.mark.parametrize(
    "entry, what",
    [
        ({**ACCEPTED, "advisory": "GHSA-0000-0000-0000"}, "names no GitHub advisory"),
        ({**ACCEPTED, "action": "someone/else"}, "not on this repository's list"),
        ({**ACCEPTED, "approved": "2026-02-30"}, "approval date and expiry"),
        ({**ACCEPTED, "expires": "2027-01-15"}, "30 days at most"),
        ({**ACCEPTED, "expires": "2026-12-01"}, "30 days at most"),
        ({**ACCEPTED, "approved": "2026-12-05", "expires": "2026-12-20"}, "a date still to come"),
        ({**ACCEPTED, "why": " "}, "gives no reason"),
        ({**ACCEPTED, "why": "known malware, tolerated"}, "is for malware"),
        ({**ACCEPTED, "extra": 1}, "which no one reviewed"),
        ("GHSA-cxww-7g56-2vh6", "not a mapping"),
    ],
)
def test_the_accepted_list_keeps_its_rules(wp, entry, what):
    problems = wp.accepted_advisory_problems([entry], ["actions/checkout"], today="2026-12-02")
    assert any(what in problem for problem in problems), problems


def test_an_accepted_list_that_is_not_a_list_fails_and_an_expired_entry_only_warns(wp):
    assert wp.accepted_advisory_problems(ACCEPTED, ["actions/checkout"], today="2026-12-02")
    expired = {**ACCEPTED, "approved": "2026-11-01", "expires": "2026-11-20"}
    assert wp.accepted_advisory_problems([expired], ["actions/checkout"], today="2026-12-02") == []
    [warning] = wp.accepted_advisory_warnings([expired], ["actions/checkout"], today="2026-12-02")
    assert "expired on 2026-11-20" in warning
    assert wp.accepting_entries([expired], today="2026-12-02") == []


# --- Asking GitHub again -----------------------------------------------------


class Clock:
    def __init__(self):
        self.time = 1_800_000_000.0
        self.slept = []

    def now(self):
        return self.time

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.time += seconds


def scripted(wp, *answers, clock=None, per_call=0.0):
    queue = list(answers)
    seen = []

    def api(path, timeout):
        seen.append(timeout)
        if clock is not None:
            clock.time += per_call
        value = queue.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    api.seen = seen
    return api


def test_asks_again_on_a_rate_limit_a_server_error_and_a_network_error(wp):
    clock = Clock()
    api = scripted(
        wp,
        answer(wp, 429, {}),
        answer(wp, 502, {}),
        OSError("connection reset"),
        answer(wp, 200, {"ok": True}),
    )
    got = wp.retrying(api, now=clock.now, sleep=clock.sleep)("/x")
    assert got.status == 200
    assert clock.slept == [1, 2, 4]


def test_passes_on_a_plain_403_and_a_404_at_once(wp):
    for status in (403, 404, 422):
        clock = Clock()
        got = wp.retrying(scripted(wp, answer(wp, status, {})), now=clock.now, sleep=clock.sleep)("/x")
        assert got.status == status
        assert clock.slept == []


def test_waits_what_retry_after_asks_up_to_a_minute(wp):
    clock = Clock()
    api = scripted(wp, answer(wp, 403, {}, retry_after="7"), answer(wp, 429, {}, retry_after="600"), answer(wp, 200, {}))
    wp.retrying(api, now=clock.now, sleep=clock.sleep)("/x")
    assert clock.slept == [7, 60]


def test_waits_for_the_primary_limit_to_reset_or_gives_up_when_it_is_far(wp):
    clock = Clock()
    soon = str(int(clock.time) + 20)
    api = scripted(wp, answer(wp, 403, {}, rate_limit_remaining="0", rate_limit_reset=soon), answer(wp, 200, {}))
    wp.retrying(api, now=clock.now, sleep=clock.sleep)("/x")
    assert clock.slept == [21]
    clock = Clock()
    far = str(int(clock.time) + 3600)
    api = scripted(wp, answer(wp, 429, {}, rate_limit_remaining="0", rate_limit_reset=far))
    with pytest.raises(RuntimeError, match="more than 1 min away"):
        wp.retrying(api, now=clock.now, sleep=clock.sleep)("/x")


def test_gives_up_after_four_tries_naming_what_github_last_answered(wp):
    clock = Clock()
    api = scripted(wp, *[answer(wp, 502, {})] * 4)
    with pytest.raises(RuntimeError, match=r"server error \(502\), gave up after 4 tries"):
        wp.retrying(api, now=clock.now, sleep=clock.sleep)("/x")


def test_every_request_of_a_run_shares_one_budget(wp):
    clock = Clock()
    api = scripted(wp, *[answer(wp, 429, {}, retry_after="60")] * 20, clock=clock, per_call=1.0)
    call = wp.retrying(api, now=clock.now, sleep=clock.sleep)
    for _ in range(3):
        with pytest.raises(RuntimeError, match="gave up"):
            call("/x")
    assert clock.time - 1_800_000_000.0 <= wp.GITHUB_API_BUDGET_S
    with pytest.raises(RuntimeError, match=r"rate limited \(429\), gave up after 6 min"):
        call("/y")
    assert all(timeout <= wp.GITHUB_API_TIMEOUT_S for timeout in api.seen)


def test_asks_again_without_the_token_when_github_refuses_it(wp):
    # CI's own token was refused (403) for one public action's tag in its first run (aquasecurity/trivy-action),
    # though GitHub answers anyone without a token. A public action needs none: a refusal that is no rate limit is
    # asked again without it, once. A rate limit is passed on, for `retrying` to wait out.
    calls = []

    def fetch(answers):
        def call(path, timeout, token):
            calls.append(token)
            return answers[token]

        return call

    calls.clear()
    got = wp.github_api_once("/repos/a/b/git/ref/tags/v1.0.0", 5, token="t", fetch=fetch({"t": answer(wp, 403, {}), None: answer(wp, 200, {"ok": 1})}))
    assert (got.status, calls) == (200, ["t", None])
    calls.clear()
    got = wp.github_api_once("/x", 5, token="t", fetch=fetch({"t": answer(wp, 401, {}), None: answer(wp, 404, {})}))
    assert (got.status, calls) == (404, ["t", None])
    for limited in (answer(wp, 403, {}, rate_limit_remaining="0"), answer(wp, 403, {}, retry_after="5"), answer(wp, 429, {})):
        calls.clear()
        got = wp.github_api_once("/x", 5, token="t", fetch=fetch({"t": limited}))
        assert (got.status, calls) == (limited.status, ["t"])
    calls.clear()
    got = wp.github_api_once("/x", 5, token="t", fetch=fetch({"t": answer(wp, 200, {})}))
    assert calls == ["t"]
    calls.clear()
    got = wp.github_api_once("/x", 5, token=None, fetch=fetch({None: answer(wp, 403, {})}))
    assert (got.status, calls) == (403, [None])


def test_ends_inside_the_action_tags_jobs_timeout(wp):
    assert wp.GITHUB_API_BUDGET_S + wp.GITHUB_API_TIMEOUT_S < 10 * 60
    assert not math.isinf(wp.GITHUB_API_BUDGET_S)


# --- This repository ------------------------------------------------------------


def test_this_repositorys_workflows_keep_the_rule_offline(wp):
    workflows = wp.read_workflows(ROOT)
    assert {workflow.name for workflow in workflows} >= {"ci.yml", "audit.yml", "release.yml"}
    assert wp.workflow_problems(workflows, wp.read_pins(ROOT)) == []


def test_the_pins_accept_no_advisory_by_default(wp):
    assert wp.read_pins(ROOT).accepted_advisories == []


def test_the_pins_list_exactly_the_actions_the_workflows_use(wp):
    used = {ref.action for ref in wp.action_refs(wp.read_workflows(ROOT))}
    assert set(wp.read_pins(ROOT).actions) == used


def test_the_command_prints_one_json_line_and_exits_by_its_verdict():
    done = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True, cwd=ROOT, check=False)
    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout.strip().splitlines()[-1])
    assert report["ok"] is True
    assert "action-tags" in report["tags"]
    usage = subprocess.run([sys.executable, str(SCRIPT), "--bogus"], capture_output=True, text=True, cwd=ROOT, check=False)
    assert usage.returncode == 1
    assert json.loads(usage.stdout.strip())["ok"] is False
