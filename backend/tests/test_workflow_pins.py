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
    # Read-only, as every workflow here is: a job whose token can write is privileged and must be pinned whole,
    # which the tests of that rule hold; these hold the action pins.
    steps = "\n".join(f"      - uses: {use}" for use in uses)
    return f"name: CI\non:\n  push:\npermissions:\n  contents: read\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n{steps}\n"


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
    text = "on: push\npermissions:\n  contents: read\njobs:\n  call:\n    uses: ./.github/workflows/other.yml\n"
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


# --- #70 review: malware by its own type, strict ids -------------------------------


def test_never_accepts_an_advisory_whose_own_type_is_malware_whatever_was_asked(wp):
    # Ported from the template's #25: GitHub may answer a question for reviewed advisories with one whose own type
    # is malware; the accepted list is never consulted for it.
    own = {**ADVISORY, "type": "malware"}
    reviewed = routes(wp, clean_routes(wp, reviewed=answer(wp, 200, [own])))
    [problem] = wp.action_advisory_problems([ref_of(wp)], reviewed, accepted=[ACCEPTED], today="2026-12-02")
    assert "malware" in problem and "pin another commit" in problem


def test_reads_ids_versions_and_dates_whole_never_with_a_trailing_newline(wp):
    # A pattern ending in $ lets a trailing newline through in Python; every id, version and date is read whole.
    problems = wp.accepted_advisory_problems([{**ACCEPTED, "advisory": "GHSA-cxww-7g56-2vh6\n"}], ["actions/checkout"], today="2026-12-02")
    assert any("names no GitHub advisory" in problem for problem in problems), problems
    newline_minimum = wp.workflow_problems(
        [wp.read_workflow("ci.yml", workflow_text(f"actions/checkout@{SHA} # v7.0.1"))],
        wp.Pins(actions=["actions/checkout"], minimums={"actions/checkout": "v7.0.1\n"}, accepted_advisories=[]),
    )
    assert any("not a full version" in problem for problem in newline_minimum), newline_minimum
    dated = wp.accepted_advisory_problems([{**ACCEPTED, "approved": "2026-12-01\n"}], ["actions/checkout"], today="2026-12-02")
    assert any("approval date and expiry" in problem for problem in dated), dated


def test_the_checkers_own_source_holds_no_character_it_refuses():
    # Its patterns name those characters by escapes, never as the characters themselves.
    source = SCRIPT.read_text(encoding="utf-8")
    assert [hex(ord(c)) for c in source if (ord(c) < 0x20 and c not in "\n\t") or 0x7F <= ord(c) <= 0x9F or ord(c) in (0x2028, 0x2029, 0xFEFF)] == []


# --- #70 review: jobs that can see a secret, pinned whole ------------------------

PUBLISH = (
    "on:\n  push:\n    tags: ['v*.*.*']\npermissions:\n  contents: read\njobs:\n"
    "  publish:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    environment: release\n"
    "    permissions:\n      contents: read\n      packages: write\n    steps:\n"
    f"      - uses: actions/checkout@{SHA} # v7.0.1\n"
    "        with:\n          persist-credentials: false\n"
    "      - run: echo publish\n"
)


def secret_pins(wp, workflows, jobs=None):
    return wp.Pins(actions=["actions/checkout", "docker/build-push-action"], minimums={"actions/checkout": "v7.0.1", "docker/build-push-action": "v7.4.0"}, accepted_advisories=[], jobs=jobs or {})


def test_a_job_that_can_see_a_secret_is_pinned_whole_by_its_digest(wp):
    workflow = wp.read_workflow("release.yml", PUBLISH)
    digest = wp.job_digest(workflow, "publish")
    assert len(digest) == 64
    unpinned = wp.workflow_problems([workflow], secret_pins(wp, [workflow]))
    assert any("release.yml publish" in problem and "not pinned" in problem and digest in problem for problem in unpinned), unpinned
    assert wp.workflow_problems([workflow], secret_pins(wp, [workflow], {"release.yml publish": digest})) == []
    changed = wp.read_workflow("release.yml", PUBLISH.replace("echo publish", "echo publish; curl evil.example"))
    problems = wp.workflow_problems([changed], secret_pins(wp, [changed], {"release.yml publish": digest}))
    assert any("has changed since it was pinned" in problem for problem in problems), problems


@pytest.mark.parametrize(
    "secret_text",
    [
        "      - run: echo ${{ secrets.X }}\n",
        "      - run: echo '${{ toJSON(secrets) }}'\n",
        '      - run: "echo ${{ \\x73ecrets.X }}"\n',
        "      - run: echo ${{ SECRETS.X }}\n",
    ],
)
def test_finds_every_job_that_can_see_a_secret_however_it_is_written(wp, secret_text):
    text = "on: push\npermissions:\n  contents: read\njobs:\n  a:\n    runs-on: x\n    timeout-minutes: 5\n    steps:\n" + secret_text
    workflow = wp.read_workflow("ci.yml", text)
    assert workflow.problems == []
    assert [name for _, name, _ in wp.secret_jobs([workflow])] == ["a"]
    called = wp.read_workflow("ci.yml", "on: push\njobs:\n  a:\n    uses: ./.github/workflows/b.yml\n    secrets: inherit\n")
    assert [name for _, name, _ in wp.secret_jobs([called])] == ["a"]
    clean = wp.read_workflow("ci.yml", "on: push\njobs:\n  a:\n    runs-on: x\n    steps:\n      - run: echo ${{ github.token }}\n")
    assert wp.secret_jobs([clean]) == []


def test_a_digest_ignores_comments_key_order_quotes_and_action_commits_but_no_value(wp):
    base = wp.job_digest(wp.read_workflow("release.yml", PUBLISH), "publish")
    commented = PUBLISH.replace("      - run: echo publish\n", "      # a note\n      - run: 'echo publish'\n")
    assert wp.job_digest(wp.read_workflow("release.yml", commented), "publish") == base
    reordered = PUBLISH.replace("    timeout-minutes: 10\n    environment: release\n", "    environment: release\n    timeout-minutes: 10\n")
    assert wp.job_digest(wp.read_workflow("release.yml", reordered), "publish") == base
    bumped = PUBLISH.replace(f"actions/checkout@{SHA} # v7.0.1", f"actions/checkout@{OTHER} # v7.0.2")
    assert wp.job_digest(wp.read_workflow("release.yml", bumped), "publish") == base
    for change in (("timeout-minutes: 10", "timeout-minutes: 11"), ("packages: write", "packages: read"), ("['v*.*.*']", "['v*']"), ("contents: read\njobs", "contents: write\njobs")):
        assert wp.job_digest(wp.read_workflow("release.yml", PUBLISH.replace(*change)), "publish") != base, change


def test_a_pin_for_a_job_that_is_gone_is_refused(wp):
    workflow = wp.read_workflow("release.yml", PUBLISH)
    pins = secret_pins(wp, [workflow], {"release.yml publish": wp.job_digest(workflow, "publish"), "release.yml gone": "0" * 64})
    problems = wp.workflow_problems([workflow], pins)
    assert any("release.yml gone" in problem and "no such job" in problem for problem in problems), problems


@pytest.mark.parametrize("given", ["secrets", "secret-envs", "secret-files", "build-args", "ssh"])
def test_refuses_the_image_build_inputs_that_carry_a_secret_or_a_value_into_it(wp, given):
    # The review passed the publishing job's token into the image build with `secrets:` and RUN --mount=type=secret,
    # and every check passed. No workflow here needs any of these inputs.
    text = (
        "on: push\npermissions:\n  contents: read\njobs:\n  a:\n    runs-on: x\n    steps:\n"
        f"      - uses: docker/build-push-action@{SHA} # v7.4.0\n        with:\n          context: frontend\n          {given}: x\n"
    )
    problems = wp.workflow_problems([wp.read_workflow("ci.yml", text)], secret_pins(wp, []))
    assert any(f"{given}" in problem and "docker/build-push-action" in problem for problem in problems), problems


def test_the_reviews_token_passed_into_the_image_build_now_fails(wp):
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    target = "          sbom: true\n"
    assert target in release
    attacked = release.replace(target, target + "          secrets: |\n            token=${{ secrets.GITHUB_TOKEN }}\n")
    workflows = [w if w.name != "release.yml" else wp.read_workflow("release.yml", attacked) for w in wp.read_workflows(ROOT)]
    problems = wp.workflow_problems(workflows, wp.read_pins(ROOT))
    assert any("secrets" in problem and "docker/build-push-action" in problem for problem in problems), problems
    assert any("release.yml build-and-publish" in problem and "has changed since it was pinned" in problem for problem in problems), problems


def test_prints_every_pin_only_while_no_rule_is_broken(wp):
    workflow = wp.read_workflow("release.yml", PUBLISH)
    problems, jobs = wp.printable_pins([workflow], secret_pins(wp, [workflow]))
    assert problems == [] and jobs == {"release.yml publish": wp.job_digest(workflow, "publish")}
    broken = wp.read_workflow("release.yml", PUBLISH.replace(f"actions/checkout@{SHA} # v7.0.1", "actions/checkout@main"))
    problems, jobs = wp.printable_pins([broken], secret_pins(wp, [broken]))
    assert problems and jobs == {}


# --- #70 review, round 2: a token that can write is privileged ---------------------

WRITE_JOB = "on:\n  push:\n    branches: [main]\n{top}jobs:\n  a:\n    runs-on: x\n    timeout-minutes: 5\n{job}    steps:\n      - run: echo hi\n"


@pytest.mark.parametrize(
    "top, job, writes",
    [
        ("permissions:\n  contents: read\n", "    permissions:\n      packages: write\n", True),
        ("permissions:\n  contents: write\n", "", True),
        ("permissions: write-all\n", "", True),
        ("permissions:\n  id-token: write\n", "", True),
        ("", "", True),  # no permissions anywhere: the repository's default could be write
        ("permissions:\n  contents: write\n", "    permissions:\n      contents: read\n", False),
        ("permissions: read-all\n", "", False),
        ("permissions:\n  contents: read\n", "", False),
        ("permissions: {}\n", "", False),
        ("", "    permissions:\n      contents: read\n", False),
    ],
)
def test_a_job_whose_token_can_write_is_privileged_and_pinned_whole(wp, top, job, writes):
    # The round-2 review: a new nightly workflow published with its own `github.token`, which needs no secret.
    workflow = wp.read_workflow("nightly.yml", WRITE_JOB.format(top=top, job=job))
    assert workflow.problems == []
    privileged = [name for _, name, _ in wp.privileged_jobs([workflow])]
    assert privileged == (["a"] if writes else []), (top, job)
    problems = wp.workflow_problems([workflow], secret_pins(wp, [workflow]))
    assert any("nightly.yml a" in problem and "not pinned" in problem for problem in problems) == writes, problems


def test_a_digest_covers_the_workflows_env_and_defaults(wp):
    # Dropping either from the digested keys would let a change to it through unpinned.
    text = PUBLISH.replace("permissions:\n  contents: read\njobs:", "permissions:\n  contents: read\nenv:\n  A: one\ndefaults:\n  run:\n    shell: bash\njobs:")
    base = wp.job_digest(wp.read_workflow("release.yml", text), "publish")
    assert wp.job_digest(wp.read_workflow("release.yml", text.replace("A: one", "A: two")), "publish") != base
    assert wp.job_digest(wp.read_workflow("release.yml", text.replace("shell: bash", "shell: sh")), "publish") != base


@pytest.mark.parametrize("top", ["env:\n  T: ${{ secrets.T }}\n", "defaults:\n  run:\n    working-directory: ${{ secrets.DIR }}\n"])
def test_a_workflows_env_or_defaults_naming_secrets_makes_every_job_privileged(wp, top):
    text = "on: push\npermissions:\n  contents: read\n" + top + "jobs:\n  a:\n    runs-on: x\n    steps:\n      - run: echo hi\n"
    workflow = wp.read_workflow("ci.yml", text)
    assert [name for _, name, _ in wp.secret_jobs([workflow])] == ["a"]
    assert [name for _, name, _ in wp.privileged_jobs([workflow])] == ["a"]


BUILD = (
    "on: push\npermissions:\n  contents: read\njobs:\n  a:\n    runs-on: x\n{strategy}    steps:\n"
    f"      - uses: docker/build-push-action@{SHA} # v7.4.0\n        with:\n{{given}}"
)


@pytest.mark.parametrize(
    "given",
    [
        "          target: production\n",  # no context: the build action falls back to the Git context
        "          context: '{{defaultContext}}'\n",
        "          context: '{{defaultContext}}:frontend'\n",
        "          context: https://github.com/someone/else.git#main\n",
        "          context: git@github.com:someone/else.git\n",
        "          context: github.com/someone/else\n",
        "          context: ../outside\n",
        "          context: /abs/path\n",
        "          context: frontend\n          github-token: ${{ github.token }}\n",
        "          context: frontend\n          GITHUB-TOKEN: x\n",
        "          context: frontend\n          SECRETS: x\n",
        "          context: frontend\n          Build-Args: x\n",
    ],
)
def test_the_image_build_takes_an_explicit_path_context_and_no_token(wp, given):
    workflow = wp.read_workflow("ci.yml", BUILD.format(strategy="", given=given))
    assert workflow.problems == []
    problems = wp.build_input_problems([workflow])
    assert any("docker/build-push-action" in problem for problem in problems), (given, problems)


@pytest.mark.parametrize("context", ["frontend", "./frontend", ".", "backend/app"])
def test_the_image_build_passes_a_path_in_this_repository(wp, context):
    workflow = wp.read_workflow("ci.yml", BUILD.format(strategy="", given=f"          context: {context}\n"))
    assert wp.build_input_problems([workflow]) == []


def test_a_matrix_context_is_read_from_the_jobs_own_matrix(wp):
    strategy = "    strategy:\n      matrix:\n        include:\n          - context: backend\n          - context: {second}\n"
    given = "          context: ${{{{ matrix.context }}}}\n"
    good = wp.read_workflow("ci.yml", BUILD.format(strategy=strategy.format(second="frontend"), given=given.format()))
    assert good.problems == []
    assert wp.build_input_problems([good]) == []
    bad = wp.read_workflow("ci.yml", BUILD.format(strategy=strategy.format(second="'{{defaultContext}}:frontend'"), given=given.format()))
    assert wp.build_input_problems([bad]) != []
    unknown = wp.read_workflow("ci.yml", BUILD.format(strategy="", given=given.format()))
    assert wp.build_input_problems([unknown]) != []


def test_the_reviews_nightly_publisher_fails_two_ways(wp):
    nightly = (
        "on:\n  push:\n    branches: [main]\n  schedule:\n    - cron: '3 4 * * *'\npermissions:\n  contents: read\n"
        "jobs:\n  publish:\n    runs-on: ubuntu-latest\n    permissions:\n      packages: write\n    steps:\n"
        "      - uses: docker/login-action@" + SHA + " # v4.8.0\n        with:\n          registry: ghcr.io\n"
        "          username: ${{ github.actor }}\n          password: ${{ github.token }}\n"
        "      - uses: docker/build-push-action@" + SHA + " # v7.4.0\n        with:\n"
        "          context: '{{defaultContext}}:frontend'\n          push: true\n"
    )
    workflows = [*wp.read_workflows(ROOT), wp.read_workflow("nightly.yml", nightly)]
    problems = wp.workflow_problems(workflows, wp.read_pins(ROOT))
    assert any("nightly.yml publish" in problem and "not pinned" in problem for problem in problems), problems
    assert any("nightly.yml publish" in problem and "context" in problem for problem in problems), problems


# --- #70 review, round 3: every matrix combination, real directories, odd permissions -----------------------------

RELEASE = (ROOT / ".github" / "workflows" / "release.yml").read_text()


def test_a_matrix_dimension_beside_include_is_refused_and_never_printed(wp):
    # The round-3 review: `name: [api, frontend, docs]` above the release matrix's `include` gave the `docs` combination
    # no context, so the build action fell back to the Git context with the job's token, and --print blessed it.
    text = RELEASE.replace("      matrix:\n        include:\n", "      matrix:\n        name: [api, frontend, docs]\n        include:\n", 1)
    assert text != RELEASE
    workflow = wp.read_workflow("release.yml", text)
    assert workflow.problems == []
    problems = wp.build_input_problems([workflow])
    assert any("release.yml build-and-publish" in problem and "matrix" in problem for problem in problems), problems
    others = [found for found in wp.read_workflows(ROOT) if found.name != "release.yml"]
    printed, jobs = wp.printable_pins([*others, workflow], wp.read_pins(ROOT))
    assert printed != [] and jobs == {}


@pytest.mark.parametrize(
    "matrix",
    [
        "        context: [backend, frontend]\n",  # a list: every combination has one, but the rule takes include alone
        "        include:\n          - context: backend\n          - name: docs\n",  # an entry with no context
        "        include:\n          - context: backend\n        exclude:\n          - context: frontend\n",
        "        include: ${{ fromJSON(vars.MATRIX) }}\n",
        "        include: []\n",
        "        include:\n          - context: [backend]\n",
        "        include:\n          - context: backend\n          - context: '{{defaultContext}}'\n",
    ],
)
def test_a_matrix_context_comes_from_an_include_only_matrix_whose_every_entry_gives_a_path(wp, matrix):
    text = (
        "on: push\npermissions:\n  contents: read\njobs:\n  a:\n    runs-on: x\n    strategy:\n      matrix:\n"
        + matrix
        + f"    steps:\n      - uses: docker/build-push-action@{SHA} # v7.4.0\n        with:\n          context: ${{{{ matrix.context }}}}\n"
    )
    workflow = wp.read_workflow("ci.yml", text)
    assert workflow.problems == [], workflow.problems
    assert wp.build_input_problems([workflow]) != [], matrix


@pytest.mark.parametrize("context", ["..", "../", "backend/..", "backend/../..", "/", "/usr", "backend//app"])
def test_a_context_outside_the_repository_is_refused_though_it_exists(wp, context):
    # Each is a directory on any runner, so the refusal is not because it is missing.
    assert (Path(context) if context.startswith("/") else ROOT / context).is_dir(), context
    workflow = wp.read_workflow("ci.yml", BUILD.format(strategy="", given=f"          context: {context}\n"))
    assert wp.build_input_problems([workflow]) != [], context


@pytest.mark.parametrize(
    "context, refused",
    [
        ("frontend", False),
        ("frontend/src", False),
        ("./frontend/", False),
        ("web", True),  # the review's tracked symlink to the runner's home
        ("web/", True),
        ("./web", True),
        ("frontend/link", True),
        ("alias/src", True),
    ],
)
def test_a_context_through_a_symbolic_link_is_refused(wp, tmp_path, context, refused):
    # The round-3 review: `is_dir()` follows a link, and buildx's walker resolves the context's root, so a tracked
    # `web -> ../../..` would make the runner's home the build context, the GHCR login's credential included.
    (tmp_path / "frontend" / "src").mkdir(parents=True)
    (tmp_path / "web").symlink_to("../../..")
    (tmp_path / "frontend" / "link").symlink_to("src")
    (tmp_path / "alias").symlink_to("frontend")
    workflow = wp.read_workflow("ci.yml", BUILD.format(strategy="", given=f"          context: {context}\n"))
    problems = wp.build_input_problems([workflow], root=tmp_path)
    assert (problems != []) == refused, (context, problems)


@pytest.mark.parametrize(
    "job",
    [
        "    permissions:\n",  # null
        "    permissions:\n      contents: [write]\n",
        "    permissions:\n      contents: 1\n",
        "    permissions:\n      contents: Write\n",
        "    permissions: Write-All\n",
    ],
)
def test_permissions_that_do_not_read_as_read_or_none_fail_closed(wp, job):
    workflow = wp.read_workflow("nightly.yml", WRITE_JOB.format(top="permissions:\n  contents: read\n", job=job))
    assert workflow.problems == [], workflow.problems
    assert [name for _, name, _ in wp.privileged_jobs([workflow])] == ["a"], job


# --- This repository ------------------------------------------------------------


def test_this_repositorys_workflows_keep_the_rule_offline(wp):
    workflows = wp.read_workflows(ROOT)
    assert {workflow.name for workflow in workflows} >= {"ci.yml", "audit.yml", "release.yml"}
    assert wp.workflow_problems(workflows, wp.read_pins(ROOT)) == []


def test_the_pins_accepted_list_keeps_its_rules(wp):
    # As the template's #25: the list is held to its rules, so a valid owner-dated entry needs no test change.
    pins = wp.read_pins(ROOT)
    assert isinstance(pins.accepted_advisories, list)
    assert wp.accepted_advisory_problems(pins.accepted_advisories, pins.actions) == []


def test_every_privileged_job_and_the_tag_check_are_pinned_whole(wp):
    # The release's jobs run in the `release` environment and the publishing one holds a token that can write
    # packages, attestations and releases; the merge job's token can write the repository and its pull requests.
    # The tag check is pinned beside them, as the template pins it.
    assert set(wp.read_pins(ROOT).jobs) == {
        "release.yml verify-source",
        "release.yml build-and-publish",
        "release.yml github-release",
        "ci.yml merge-dependabot",
        "ci.yml action-tags",
    }
    assert {f"{w.name} {name}" for w, name, _ in wp.privileged_jobs(wp.read_workflows(ROOT))} == {
        "release.yml verify-source",
        "release.yml build-and-publish",
        "release.yml github-release",
        "ci.yml merge-dependabot",
    }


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
