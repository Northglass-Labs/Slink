#!/usr/bin/env python3
"""python scripts/workflow_pins.py [--online]

Checks every workflow's actions against .github/workflow-pins.json and prints
one JSON line. Exits 1 with every problem, one sentence each. An accepted
advisory past its expiry is a warning, not a problem.

  (none)    Offline. Every action is pinned to a commit with its full version in
            a comment (owner/name@<40 hex> # vX.Y.Z, as Dependabot writes it),
            is on the pins' list, is at or above the minimum version the pins
            set for it, and has one commit and one version wherever it is used.
            No workflow is started by pull_request_target or workflow_run, and
            none names ACTIONS_ALLOW_UNSECURE_COMMANDS. Workflows are read as
            YAML, and what YAML readers disagree on is refused outright.
  --online  The offline check, then GitHub's API (GH_TOKEN is sent when set; a
            public action needs none, so a request whose token GitHub refuses
            is asked again without it): each version's tag must be its pinned
            commit, an annotated tag peeled, since a fork's commit shares the
            action repository's object store and would run under its name; and
            GitHub's advisory database (reviewed, malware and unreviewed
            advisories) must have nothing for any pinned version, but an
            advisory the owner accepted in the pins' acceptedAdvisories for that
            action, through its expiry day (30 days at most), and never malware.
            Each request is made again on a rate limit, a server error or a
            network error, four tries at most, every request of a run sharing
            one budget of 6 min; giving up, the check fails closed.

  --print   Every job held to a pin, with its digest as the workflows now
            stand, for a person to review and pin; none while any rule is
            broken, so a re-pin cannot bless what the rules refuse.

Jobs that can see a secret (an environment, or any mention of `secrets`) are
pinned whole in the pins' "jobs" by the SHA-256 of the job as parsed and of
its workflow's on, env, defaults, permissions and concurrency, with each
action's commit left out; so is the action-tags job. A changed job fails until
a person reviews it and pins it again. docker/build-push-action is never given
an input that carries a secret, an SSH agent or a value into the image build.

Ported from the maintainers' application template, whose reviews found the
cases its tests hold (backend/tests/test_workflow_pins.py). Left out: its
allow-list of what a job that can see a secret may run; here the release jobs
run only actions and the runner's own programs, and
backend/tests/test_workflows.py holds them to running no package manager or
interpreter.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

import yaml

ROOT = Path(__file__).resolve().parents[1]

PINS_FILE = ".github/workflow-pins.json"

# NEL, LS and PS are a line break to PyYAML and libyaml and none to the YAML 1.2
# readers GitHub's tools use, so a comment to one is a key to another; also a
# byte-order mark past the start, every other control character but tab, LF and
# CR, and a CR that no LF follows.
STRAY = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029]|\r(?!\n)|(?<!^)\ufeff")

PINNED_ACTION = re.compile(r"^([\w.-]+/[\w.-]+(?:/[\w.-]+)*)@([0-9a-f]{40})$", re.ASCII)
VERSION = re.compile(r"^v\d+\.\d+\.\d+$", re.ASCII)
LOCAL_WORKFLOW = re.compile(r"^\./\.github/workflows/[^/@\s]+$")

# Triggers that run a workflow with the base repository's secrets and a write
# token on what a pull request or another run controls. No workflow here needs one.
UNSAFE_EVENTS = ("pull_request_target", "workflow_run")

API_ATTEMPTS = 4
API_MAX_WAIT_S = 60
GITHUB_API_BUDGET_S = 6 * 60
GITHUB_API_TIMEOUT_S = 30

GHSA = re.compile(r"^GHSA(?:-[23456789cfghjmpqrvwx]{4}){3}$")
DIGEST = re.compile(r"[0-9a-f]{64}")
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$", re.ASCII)
ACCEPTED_DAYS = 30
MALWARE = re.compile(r"\bmalware\b", re.IGNORECASE)
ADVISORY_TYPES = ("reviewed", "malware", "unreviewed")
ENTRY_KEYS = ("advisory", "action", "approved", "expires", "why")


@dataclass
class Uses:
    value: str
    comment: str


@dataclass
class Workflow:
    name: str
    value: dict
    uses: list
    problems: list


@dataclass
class Pins:
    actions: list
    minimums: dict
    accepted_advisories: object
    # "<file> <job>" to the SHA-256 of the job as a person reviewed it (`job_digest`).
    jobs: dict = field(default_factory=dict)


@dataclass
class ActionRef:
    action: str
    sha: str
    version: str


@dataclass
class Answer:
    status: int
    json: object = None
    retry_after: str | None = None
    rate_limit_remaining: str | None = None
    rate_limit_reset: str | None = None


def first_line(text) -> str:
    return str(text).split("\n")[0]


# --- Reading YAML ---------------------------------------------------------------------------------------------------


class _Reader:
    """Builds plain values from PyYAML's events: every scalar is the text YAML gives it, never a type a resolver
    guesses (YAML 1.1 reads `on` as true), and what no workflow needs is refused rather than resolved."""

    def __init__(self, events, lines):
        self.events = events
        self.at = 0
        self.lines = lines
        self.problems = []
        self.uses = []

    def peek(self):
        return self.events[self.at]

    def take(self):
        event = self.events[self.at]
        self.at += 1
        return event

    def comment_after(self, event) -> str:
        end = event.end_mark
        if end.line >= len(self.lines):
            return ""
        match = re.match(r"\s+#(.*)$", self.lines[end.line][end.column :])
        return match.group(1).strip() if match else ""

    def node(self):
        event = self.take()
        if isinstance(event, yaml.AliasEvent):
            self.problems.append(f"it uses the YAML alias *{event.anchor}")
            return None
        if getattr(event, "anchor", None):
            self.problems.append(f"it uses the YAML anchor &{event.anchor}")
        if getattr(event, "tag", None) is not None:
            self.problems.append(f"it gives a value the explicit tag {event.tag}")
        if isinstance(event, yaml.ScalarEvent):
            # An empty plain value (`push:`) is null, as YAML 1.2 reads it; every other scalar is its text.
            return None if event.value == "" and event.style is None else event.value
        if isinstance(event, yaml.SequenceStartEvent):
            items = []
            while not isinstance(self.peek(), yaml.SequenceEndEvent):
                items.append(self.node())
            self.take()
            return items
        if isinstance(event, yaml.MappingStartEvent):
            mapping = {}
            while not isinstance(self.peek(), yaml.MappingEndEvent):
                key_event = self.peek()
                key = self.node()
                value_event = self.peek()
                value = self.node()
                if not isinstance(key_event, yaml.ScalarEvent) or not isinstance(key, str):
                    self.problems.append("it has a key that is not text")
                    continue
                if key == "<<":
                    self.problems.append("it uses a YAML merge key (<<)")
                if key in mapping:
                    self.problems.append(f"it has the key {key} twice in one mapping")
                mapping[key] = value
                if key == "uses":
                    if isinstance(value_event, yaml.ScalarEvent) and isinstance(value, str):
                        self.uses.append(Uses(value=value, comment=self.comment_after(value_event)))
                    else:
                        self.problems.append("it has a uses that is not text")
            self.take()
            return mapping
        self.problems.append(f"it holds a YAML event this reader does not know ({type(event).__name__})")
        return None


def _parse(text: str):
    """(value, problems, uses) for one YAML text; value is None when it could not be read."""
    stray = STRAY.search(text)
    if stray:
        before = text[: stray.start()]
        line = before.count("\n") + 1
        column = stray.start() - before.rfind("\n")
        return (
            None,
            [
                f"it holds U+{ord(stray.group(0)[0]):04X} at line {line}, column {column}: a character YAML readers "
                "disagree on (NEL, LS and PS are a line break to one and not to another), a byte-order mark past the "
                "start, a control character or a lone carriage return"
            ],
            [],
        )
    source = text[1:] if text.startswith("\ufeff") else text
    try:
        events = list(yaml.parse(source, Loader=yaml.SafeLoader))
    except yaml.YAMLError as error:
        return None, [f"YAML reads it with an error ({first_line(error)})"], []
    documents = sum(isinstance(event, yaml.DocumentStartEvent) for event in events)
    if documents != 1:
        return None, [f"it holds {documents} YAML documents, where a workflow is one"], []
    reader = _Reader(events, source.split("\n"))
    reader.take()  # the stream's start
    reader.take()  # the document's start
    value = reader.node()
    if reader.problems:
        return None, reader.problems, []
    return value, [], reader.uses


def read_yaml(text: str):
    """(value, problems) for one YAML file read as a workflow is."""
    value, problems, _ = _parse(text)
    return value, problems


def read_workflow(name: str, text: str) -> Workflow:
    value, reasons, uses = _parse(text)

    def refuse(what):
        return f"{name}: {what}, so what it runs could not be judged: write the workflow without it"

    if reasons:
        return Workflow(name=name, value={}, uses=[], problems=[refuse(reason) for reason in reasons])
    if not isinstance(value, dict):
        return Workflow(name=name, value={}, uses=[], problems=[refuse("it is not a mapping at its top")])
    problems = []
    jobs = value.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        problems.append(refuse("it lists no jobs"))
    for job_name, job in (jobs if isinstance(jobs, dict) else {}).items():
        if not isinstance(job, dict):
            problems.append(refuse(f"its job {job_name} is not a mapping"))
        elif "steps" in job:
            if not isinstance(job["steps"], list):
                problems.append(refuse(f"the steps of its job {job_name} are not a list"))
            else:
                problems += [
                    refuse(f"step {index + 1} of its job {job_name} is not a mapping")
                    for index, step in enumerate(job["steps"])
                    if not isinstance(step, dict)
                ]
        elif "uses" not in job:
            problems.append(refuse(f"its job {job_name} has neither steps nor uses"))
    return Workflow(name=name, value=value, uses=uses, problems=problems)


def read_workflows(root: Path) -> list:
    folder = Path(root) / ".github" / "workflows"
    if not folder.is_dir():
        return []
    return [
        read_workflow(path.name, path.read_text(encoding="utf-8"))
        for path in sorted(folder.iterdir())
        if path.suffix in (".yml", ".yaml")
    ]


def read_pins(root: Path) -> Pins:
    data = json.loads((Path(root) / PINS_FILE).read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or not {"actions", "acceptedAdvisories"} <= set(data) <= {"actions", "acceptedAdvisories", "jobs"}
        or not isinstance(data["actions"], list)
        or not isinstance(data.get("jobs", []), list)
    ):
        raise ValueError(
            f'{PINS_FILE} must hold "actions" (a list of {{ action, minimum }}), "acceptedAdvisories" and "jobs" '
            "(a list of { job, digest }), and nothing else"
        )
    jobs = {}
    for entry in data.get("jobs", []):
        if not isinstance(entry, dict) or set(entry) != {"job", "digest"} or not isinstance(entry["job"], str) or not DIGEST.fullmatch(str(entry["digest"])):
            raise ValueError(f"{PINS_FILE}: each job is {{ job, digest }}, the job as \"<file> <job>\" and its SHA-256 in hex: {json.dumps(entry)}")
        if entry["job"] in jobs:
            raise ValueError(f"{PINS_FILE}: {entry['job']} is pinned twice")
        jobs[entry["job"]] = entry["digest"]
    actions, minimums = [], {}
    for entry in data["actions"]:
        if not isinstance(entry, dict) or set(entry) != {"action", "minimum"} or not all(isinstance(entry[key], str) for key in entry):
            raise ValueError(f"{PINS_FILE}: each action is {{ action, minimum }}, both text: {json.dumps(entry)}")
        actions.append(entry["action"])
        minimums[entry["action"]] = entry["minimum"]
    return Pins(actions=actions, minimums=minimums, accepted_advisories=data["acceptedAdvisories"], jobs=jobs)


# --- The rule, offline ----------------------------------------------------------------------------------------------


def _texts(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [text for item in value for text in _texts(item)]
    if isinstance(value, dict):
        return [text for key, item in value.items() for text in (key, *_texts(item))]
    return []


def _events(on):
    if isinstance(on, str):
        return [on]
    if isinstance(on, list):
        return [event for event in on if isinstance(event, str)]
    if isinstance(on, dict):
        return list(on)
    return []


def _version_parts(version: str):
    return [int(part) for part in version[1:].split(".")]


def _is_below(version: str, minimum: str) -> bool:
    return _version_parts(version) < _version_parts(minimum)


def action_pin_problems(workflows, actions, minimums) -> list:
    problems = []
    seen = {}
    for workflow in workflows:
        for use in workflow.uses:
            value = use.value.strip()
            if LOCAL_WORKFLOW.fullmatch(value):
                continue
            pinned = PINNED_ACTION.fullmatch(value)
            if not pinned:
                problems.append(
                    f"{workflow.name}: it uses {json.dumps(use.value)}, which is not an action pinned to a commit "
                    "(owner/name@<40 hex digits>): a tag or a branch moves, and a local or container action is code no pin holds"
                )
                continue
            action, sha = pinned.group(1), pinned.group(2)
            if action not in actions:
                problems.append(
                    f"{workflow.name}: it uses {action}, which is not on this repository's list of actions "
                    f'({PINS_FILE}, "actions": {", ".join(actions) or "none"})'
                )
            comment = use.comment
            if not VERSION.fullmatch(comment):
                had = f"the comment {json.dumps('# ' + comment)}" if comment else "no comment"
                problems.append(
                    f"{workflow.name}: its {action}@{sha} has {had}, where it names its full version (# vX.Y.Z), "
                    "which CI's tag check holds the commit to"
                )
                continue
            minimum = minimums.get(action)
            if minimum is None or not VERSION.fullmatch(minimum):
                what = "no minimum version" if minimum is None else f"the minimum {json.dumps(minimum)}, not a full version (vX.Y.Z),"
                problems.append(
                    f"{workflow.name}: {action} has {what} in {PINS_FILE}: each action has one, at or below the version "
                    "pinned now, and a pin below it fails"
                )
            elif _is_below(comment, minimum):
                problems.append(
                    f"{workflow.name}: its {action}@{sha} # {comment} is below the minimum version {minimum} that "
                    f"{PINS_FILE} sets for it: a downgrade, which the tag check passes (an old version's tag is its "
                    "commit), brings back what later versions fixed. Pin the action at or above it; lowering the "
                    "minimum is a deliberate edit of the pins, never a way to make this pass"
                )
            seen.setdefault(action, set()).add(f"{sha} # {comment}")
    for action, pins in seen.items():
        if len(pins) > 1:
            problems.append(f"{action} is pinned as {' and as '.join(sorted(pins))}: one commit and one version for an action, wherever it is used")
    return problems


# --- Jobs that can see a secret, pinned whole (template ADR-012) ---------------------------------------------------

# The keys of a workflow that reach every job: what runs it, and what each job starts with.
WORKFLOW_KEYS = ("on", "env", "defaults", "permissions", "concurrency")

# Inputs of docker/build-push-action that carry a secret, an SSH agent or a value into the image build. The review
# of #70 passed the publishing job's token into the build with `secrets:` and a RUN --mount=type=secret, and every
# check passed. No workflow here needs any of them. GitHub reads an action's inputs in any letter case.
REFUSED_BUILD_INPUTS = ("secrets", "secret-envs", "secret-files", "build-args", "ssh", "github-token")

# A build context in this repository: a plain relative path, no `..` segment, to a directory that exists. The action
# builds a missing context, `{{defaultContext}}` (with or without a subdirectory) or a Git or URL context from Git,
# and passes the job's token to BuildKit as a secret to fetch it (the round-2 review).
PATH_CONTEXT = re.compile(r"(?!/)[A-Za-z0-9._/-]+")
MATRIX_VALUE = re.compile(r"\$\{\{\s*matrix\.([A-Za-z0-9_-]+)\s*\}\}")

_ABSENT = object()

SECRETS = re.compile(r"\bsecrets\b", re.IGNORECASE)


def _canonical(value, key: str = "") -> str:
    """A parsed value written as JSON with its keys sorted, and each action's commit written as `<sha>`: what a job's
    digest is taken over. Dependabot moves an action's commit; CI's tag check holds it to its version."""
    if key == "uses" and isinstance(value, str):
        return json.dumps(re.sub(r"@[0-9a-f]{40}$", "@<sha>", value), ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ",".join(_canonical(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(f"{json.dumps(name, ensure_ascii=False)}:{_canonical(value[name], name)}" for name in sorted(value)) + "}"
    return json.dumps(value, ensure_ascii=False)


def job_digest(workflow: Workflow, job_name: str) -> str:
    """The digest a repository pins for a job: the SHA-256 (hex) of the job as parsed (every key, and every step with
    all its keys) and of its workflow's `on`, `env`, `defaults`, `permissions` and `concurrency`, with each action's
    commit left out. A comment, the order of keys and a quote change nothing; any value does."""
    top = {key: workflow.value[key] for key in WORKFLOW_KEYS if key in workflow.value}
    job = workflow.value.get("jobs", {}).get(job_name)
    return hashlib.sha256(_canonical({"workflow": top, "job": job}).encode("utf-8")).hexdigest()


def secret_jobs(workflows) -> list:
    """Every job that can see a secret, with why: it declares an environment (whose secrets reach it), any value or
    key of it names `secrets` in any letter case (after YAML has decoded its escapes: `secrets.X`, `toJSON(secrets)`,
    `secrets: inherit`), or its workflow's env or defaults do. The job's own token (`github.token`) does not count:
    every runner holds it, with the job's permissions."""
    found = []
    for workflow in workflows:
        top = [text for key in ("env", "defaults") for text in _texts(workflow.value.get(key))]
        for name, job in (workflow.value.get("jobs") or {}).items():
            if not isinstance(job, dict):
                continue
            if "environment" in job:
                found.append((workflow, name, "it declares an environment"))
            elif any(SECRETS.search(text) for text in _texts(job)):
                found.append((workflow, name, "it names secrets"))
            elif any(SECRETS.search(text) for text in top):
                found.append((workflow, name, "its workflow's env or defaults name secrets"))
    return found


def _can_write(permissions) -> bool:
    """Whether a job's token can write, by its effective `permissions`: absent (the repository's default could be
    write), `write-all`, or any scope at `write`; or anything else than read or none, which fails closed."""
    if permissions is _ABSENT or permissions is None:
        return True
    if isinstance(permissions, str):
        return permissions.strip().lower() != "read-all"
    if isinstance(permissions, dict):
        return any(not isinstance(level, str) or level.strip().lower() not in ("read", "none") for level in permissions.values())
    return True


def privileged_jobs(workflows) -> list:
    """Every job that is privileged, with why: one that can see a secret (`secret_jobs`), and one whose own token can
    write, by its job-level permissions, else its workflow's, else the repository's default, which could be write.
    The job's own token is the publishing credential of a workflow that writes packages or releases."""
    secret = {(workflow.name, name): why for workflow, name, why in secret_jobs(workflows)}
    found = []
    for workflow in workflows:
        for name, job in (workflow.value.get("jobs") or {}).items():
            if not isinstance(job, dict):
                continue
            if (workflow.name, name) in secret:
                found.append((workflow, name, secret[(workflow.name, name)]))
                continue
            permissions = job.get("permissions", _ABSENT) if "permissions" in job else workflow.value.get("permissions", _ABSENT)
            if _can_write(permissions):
                found.append((workflow, name, "its token can write"))
    return found


def job_pin_problems(workflows, pins: Pins) -> list:
    """Every privileged job (one that can see a secret or whose token can write), and any other job the pins name (the
    tag check), held to its pin; and every pin held to a job that exists."""
    problems = []
    jobs = {f"{workflow.name} {name}": (workflow, name) for workflow in workflows for name in (workflow.value.get("jobs") or {})}
    must = {f"{workflow.name} {name}" for workflow, name, _ in privileged_jobs(workflows)}
    for where in sorted(must | set(pins.jobs)):
        if where not in jobs:
            problems.append(f"{where} is pinned in {PINS_FILE} (\"jobs\"), but there is no such job: remove the pin")
            continue
        digest = job_digest(*jobs[where])
        pinned = pins.jobs.get(where)
        if pinned is None:
            problems.append(
                f"{where}: it can see a secret or its token can write, and is not pinned. Such a job is reviewed whole, then pinned in {PINS_FILE} "
                f"(\"jobs\") by its digest, now {digest}: python scripts/workflow_pins.py --print prints every pin once no "
                "rule is broken"
            )
        elif pinned != digest:
            problems.append(
                f"{where}: it has changed since it was pinned (pinned {pinned}, now {digest}). Review the whole job, every "
                "key of it and of its steps, and its workflow's on, env, defaults, permissions and concurrency, then pin "
                f"it again in {PINS_FILE} (\"jobs\"): a change the maintainers approve (python scripts/workflow_pins.py "
                "--print prints every pin once no rule is broken)"
            )
    return problems


def _matrix_values(job: dict, key: str):
    """(values, problem): what a job's own matrix gives `key`, in every combination. Only a matrix of `include` alone,
    a list of entries each giving `key`, is read: any other key (a dimension, `exclude`) makes combinations of its own,
    and one could give no context, which the build action fills from Git with the job's token (the round-3 review)."""
    strategy = job.get("strategy")
    matrix = strategy.get("matrix") if isinstance(strategy, dict) else None
    include = matrix.get("include") if isinstance(matrix, dict) else None
    if not isinstance(matrix, dict) or set(matrix) != {"include"} or not isinstance(include, list) or not include:
        return [], (
            f"takes its context from the matrix value {key}, but the job's matrix is not `include` alone, a list of "
            "entries each giving it: another key makes combinations of its own, and one could have no context"
        )
    if not all(isinstance(entry, dict) and key in entry for entry in include):
        return [], f"takes its context from the matrix value {key}, which an entry of the job's matrix does not give"
    return [entry[key] for entry in include], ""


def _context_problem(value, root: Path):
    """What is wrong with one build context, or "" for a plain relative path to a directory in this repository."""
    if not isinstance(value, str) or not PATH_CONTEXT.fullmatch(value) or "//" in value:
        return f"its context {json.dumps(value)} is not a plain relative path in this repository"
    parts = [part for part in value.split("/") if part not in ("", ".")]
    if ".." in parts:
        return f"its context {json.dumps(value)} leaves this repository"
    # Each component read with lstat: is_dir() follows a link, and the build's walker resolves the context's root, so a
    # tracked link out of the checkout would hand the build whatever it points at (the round-3 review).
    current = Path(root)
    for part in parts:
        current = current / part
        if current.is_symlink():
            return f"its context {json.dumps(value)} passes through a symbolic link, {json.dumps(part)}, which the build would follow"
        if not current.is_dir():
            return f"its context {json.dumps(value)} is no directory in this repository"
    return ""


def build_input_problems(workflows, root: Path = ROOT) -> list:
    """docker/build-push-action, in every workflow: an explicit context that is a directory of this repository, with
    no symbolic link on the way (a matrix value only from an `include`-only matrix whose every entry gives one), and no
    input that carries a secret, an SSH agent, a value or the job's token into the image build. Inputs are read in any
    letter case, as GitHub reads them."""
    problems = []
    for workflow in workflows:
        for name, job in (workflow.value.get("jobs") or {}).items():
            steps = job.get("steps") if isinstance(job, dict) else None
            for index, step in enumerate(steps if isinstance(steps, list) else []):
                if not isinstance(step, dict) or not str(step.get("uses", "")).strip().startswith("docker/build-push-action@"):
                    continue
                where = f"{workflow.name} {name}, step {index + 1}: docker/build-push-action"
                given = step.get("with") if isinstance(step.get("with"), dict) else {}
                for key in sorted(given):
                    if str(key).lower() in REFUSED_BUILD_INPUTS:
                        problems.append(
                            f"{where} is given `{key}`, which carries a secret, an SSH agent, a value or the job's token "
                            "into the image build; no workflow here needs it"
                        )
                contexts = [value for key, value in given.items() if str(key).lower() == "context"]
                if not contexts:
                    problems.append(
                        f"{where} has no context: it would build from the Git context and pass the job's token into the "
                        "build to fetch it. Name a directory of this repository"
                    )
                    continue
                for context in contexts:
                    matrix = MATRIX_VALUE.fullmatch(context.strip()) if isinstance(context, str) else None
                    values, problem = _matrix_values(job, matrix.group(1)) if matrix else ([context], "")
                    if problem:
                        problems.append(f"{where} {problem}")
                    for value in values:
                        what = _context_problem(value, root)
                        if what:
                            problems.append(f"{where}: {what}; a missing, default, Git or URL context builds from Git with the job's token")
    return problems


def printable_pins(workflows, pins: Pins):
    """(problems, jobs): every job held to a pin, with its digest as the workflows now stand, for a person to review and
    pin; none at all while any rule is broken, whose problems are given instead. A re-pin can bless a change a person
    reviewed, never one the rules refuse."""
    names = {f"{workflow.name} {name}": (workflow, name) for workflow in workflows for name in (workflow.value.get("jobs") or {})}
    wanted = {f"{workflow.name} {name}" for workflow, name, _ in privileged_jobs(workflows)} | {where for where in pins.jobs if where in names}
    jobs = {where: job_digest(*names[where]) for where in sorted(wanted)}
    problems = workflow_problems(workflows, Pins(pins.actions, pins.minimums, pins.accepted_advisories, jobs))
    return (problems, {}) if problems else ([], jobs)


def workflow_problems(workflows, pins: Pins, today: str | None = None) -> list:
    problems = [problem for workflow in workflows for problem in workflow.problems]
    problems += action_pin_problems(workflows, pins.actions, pins.minimums)
    problems += accepted_advisory_problems(pins.accepted_advisories, pins.actions, today)
    problems += job_pin_problems(workflows, pins)
    problems += build_input_problems(workflows)
    for workflow in workflows:
        if any("ACTIONS_ALLOW_UNSECURE_COMMANDS" in text.upper() for text in _texts(workflow.value)):
            problems.append(f"{workflow.name}: it names ACTIONS_ALLOW_UNSECURE_COMMANDS, which lets a step's output set any later step's env and PATH")
        for event in _events(workflow.value.get("on")):
            if event in UNSAFE_EVENTS:
                problems.append(
                    f"{workflow.name}: {event} starts it, which runs a workflow with the base repository's secrets and a "
                    "write token on what a pull request or another run controls; no workflow here needs that"
                )
    return problems


def action_refs(workflows) -> list:
    refs = {}
    for workflow in workflows:
        for use in workflow.uses:
            pinned = PINNED_ACTION.fullmatch(use.value.strip())
            if pinned and VERSION.fullmatch(use.comment):
                ref = ActionRef(action=pinned.group(1), sha=pinned.group(2), version=use.comment)
                refs[f"{ref.action}@{ref.sha} # {ref.version}"] = ref
    return sorted(refs.values(), key=lambda ref: (ref.action, ref.version))


# --- The accepted advisories ----------------------------------------------------------------------------------------


def _day_number(value):
    if not isinstance(value, str) or not DAY.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value).toordinal()
    except ValueError:
        return None


def _today_utc() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _entry_problem(entry, actions, today: int) -> str:
    if not isinstance(entry, dict):
        return "is not a mapping of advisory, action, approved, expires and why"
    extra = [key for key in entry if key not in ENTRY_KEYS]
    approved = _day_number(entry.get("approved"))
    expires = _day_number(entry.get("expires"))
    if not (isinstance(entry.get("advisory"), str) and GHSA.fullmatch(entry["advisory"])):
        return "names no GitHub advisory (GHSA-xxxx-xxxx-xxxx)"
    if not isinstance(entry.get("action"), str) or entry["action"] not in actions:
        return "names an action not on this repository's list"
    if approved is None or expires is None:
        return "has no owner's approval date and expiry, each a date written YYYY-MM-DD"
    if expires <= approved or expires - approved > ACCEPTED_DAYS:
        return f"expires {entry['expires']}, where an acceptance lasts {ACCEPTED_DAYS} days at most from the owner's approval ({entry['approved']})"
    if approved > today:
        return f"is approved for {entry['approved']}, a date still to come"
    if not isinstance(entry.get("why"), str) or entry["why"].strip() == "":
        return "gives no reason (why)"
    if MALWARE.search(entry["why"]):
        return "is for malware, by its reason: no entry covers malware, as the pinned commit itself is hostile; pin another commit"
    if extra:
        return f"has {', '.join(extra)}, which no one reviewed"
    return ""


def _entry_name(index: int, entry) -> str:
    named = f" ({entry.get('advisory')} for {entry.get('action')})" if isinstance(entry, dict) else ""
    return f"{PINS_FILE} acceptedAdvisories[{index}]{named}"


def accepted_advisory_problems(entries, actions, today: str | None = None) -> list:
    """Each entry is { advisory, action, approved, expires, why }: a GHSA id, an action on the list, the owner's
    approval date (not after today), an expiry after it and 30 days at most after it, and a reason that is not
    malware. One past its expiry is a warning, never a problem here: it accepts nothing online."""
    if not isinstance(entries, list):
        return [f"{PINS_FILE} acceptedAdvisories is not a list: write [] for none, or a list of {{ advisory, action, approved, expires, why }}"]
    day = _day_number(today or _today_utc())
    found = []
    for index, entry in enumerate(entries):
        what = _entry_problem(entry, actions, day)
        if what:
            found.append(f"{_entry_name(index, entry)} {what}")
    return found


def accepted_advisory_warnings(entries, actions, today: str | None = None) -> list:
    if not isinstance(entries, list):
        return []
    day = _day_number(today or _today_utc())
    return [
        f"{_entry_name(index, entry)} expired on {entry['expires']} and accepts nothing: remove it, or the owner approves it again with new dates"
        for index, entry in enumerate(entries)
        if isinstance(entry, dict) and _entry_problem(entry, actions, day) == "" and _day_number(entry["expires"]) < day
    ]


def accepting_entries(entries, today: str | None = None) -> list:
    day = _day_number(today or _today_utc())
    return [
        {"advisory": entry["advisory"], "action": entry["action"], "expires": entry["expires"]}
        for entry in (entries if isinstance(entries, list) else [])
        if isinstance(entry, dict)
        and _entry_problem(entry, [str(entry.get("action"))], day) == ""
        and _day_number(entry["expires"]) >= day
    ]


# --- The online checks ----------------------------------------------------------------------------------------------


def action_tag_problems(refs, api) -> list:
    """Whether each action's commit is its version's tag, as GitHub's API answers; fails closed on any answer or error
    it cannot read."""
    problems = []
    for ref in refs:
        owner, repository = ref.action.split("/")[:2]
        where = f"{ref.action}@{ref.sha} # {ref.version}"
        try:
            answer = api(f"/repos/{owner}/{repository}/git/ref/tags/{quote(ref.version, safe='')}")
            if answer.status == 404:
                problems.append(f"{where}: {owner}/{repository} has no tag {ref.version}")
                continue
            target = answer.json.get("object") if isinstance(answer.json, dict) else None
            target = target if isinstance(target, dict) else None
            depth = 0
            while answer.status == 200 and target is not None and target.get("type") == "tag" and depth < 5:
                answer = api(f"/repos/{owner}/{repository}/git/tags/{target.get('sha')}")
                target = answer.json.get("object") if isinstance(answer.json, dict) else None
                target = target if isinstance(target, dict) else None
                depth += 1
            if answer.status != 200 or target is None or target.get("type") != "commit" or not isinstance(target.get("sha"), str):
                problems.append(
                    f"{where}: GitHub's answer for the tag {ref.version} could not be read (status {answer.status}), so "
                    "the commit was not checked: the check fails closed"
                )
            elif target["sha"] != ref.sha:
                problems.append(
                    f"{where}: the tag {ref.version} of {owner}/{repository} is the commit {target['sha']}, not {ref.sha}; "
                    "a commit of a fork runs under the action's name, so a workflow names the tag's commit"
                )
        except Exception as error:  # noqa: BLE001 - every failure fails closed, named
            problems.append(f"{where}: GitHub could not be asked about the tag {ref.version} ({first_line(error)}): the check fails closed")
    return problems


def action_advisory_problems(refs, api, accepted=None, today: str | None = None) -> list:
    """Any advisory GitHub's database has for a pinned version, but one an accepted entry covers (never malware); fails
    closed on any answer or error it cannot read."""
    accepting = {f"{entry['advisory']} {entry['action']}" for entry in accepting_entries(accepted or [], today)}
    problems = []
    for ref in refs:
        where = f"{ref.action}@{ref.sha} # {ref.version}"
        pinned = f"{'/'.join(ref.action.split('/')[:2])}@{ref.version[1:] if ref.version.startswith('v') else ref.version}"
        for kind in ADVISORY_TYPES:
            path = f"/advisories?ecosystem=actions&affects={quote(pinned, safe='')}&type={kind}&per_page=100"
            try:
                answer = api(path)
                if answer.status != 200 or not isinstance(answer.json, list) or not all(isinstance(item, dict) for item in answer.json):
                    problems.append(
                        f"{where}: GitHub's advisory database could not be read for {pinned} ({kind}, status {answer.status}): the check fails closed"
                    )
                    continue
                for advisory in answer.json:
                    if advisory.get("withdrawn_at") is not None:
                        continue
                    ghsa, severity = advisory.get("ghsa_id"), advisory.get("severity")
                    # Malware by the kind asked for, or by the advisory's own kind, whatever was asked (template #25).
                    if kind == "malware" or advisory.get("type") == "malware":
                        problems.append(
                            f"{where}: GitHub's advisory database has {ghsa} ({severity}, malware) for {pinned}: "
                            f"{first_line(advisory.get('summary'))}. The pinned commit itself is hostile: pin another commit. "
                            f"An accepted entry never covers malware: {PINS_FILE}'s acceptedAdvisories is not consulted for it"
                        )
                        continue
                    if f"{ghsa} {ref.action}" in accepting:
                        continue
                    fixed = [
                        vulnerability.get("first_patched_version")
                        for vulnerability in (advisory.get("vulnerabilities") or [])
                        if isinstance(vulnerability, dict) and isinstance(vulnerability.get("first_patched_version"), str)
                    ]
                    fixed_in = f" (first fixed in {', '.join(fixed)})" if fixed else ""
                    problems.append(
                        f"{where}: GitHub's advisory database has {ghsa} ({severity}, {kind}) for {pinned}: "
                        f"{first_line(advisory.get('summary'))}. Pin a version it does not affect{fixed_in}, "
                        f"and raise the minimum in {PINS_FILE}"
                    )
            except Exception as error:  # noqa: BLE001 - every failure fails closed, named
                problems.append(
                    f"{where}: GitHub's advisory database could not be asked about {pinned} ({kind}: {first_line(error)}): the check fails closed"
                )
    return problems


def _span(seconds: float) -> str:
    return f"{int(seconds // 60)} min" if seconds % 60 == 0 else f"{round(seconds)} s"


def _retry_after_seconds(value, now: float) -> float:
    text = value.strip() if isinstance(value, str) else ""
    if text == "":
        return 0
    try:
        seconds = float(text)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(text).timestamp() - now
        except (TypeError, ValueError, IndexError):
            return 0
    return seconds if math.isfinite(seconds) and seconds > 0 else 0


def _retry_of(answer: Answer, attempt: int, now: float):
    """(reason, wait) when an answer is asked again, None when it is passed on: a rate limit (a 403 or 429 with
    x-ratelimit-remaining 0, a 429, or a 403 with Retry-After) or a server error. The wait is the backoff (1, 2, 4 s)
    at least, longer when Retry-After asks or the primary limit resets later, and a minute at most; a reset further
    away is not waited for."""
    backoff = 2 ** (attempt - 1)
    remaining = answer.rate_limit_remaining.strip() if isinstance(answer.rate_limit_remaining, str) else ""
    if answer.status in (403, 429) and remaining == "0":
        text = answer.rate_limit_reset.strip() if isinstance(answer.rate_limit_reset, str) else ""
        reset = int(text) if re.fullmatch(r"\d+", text, re.ASCII) else None
        at = f", resets at {datetime.fromtimestamp(reset, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}" if reset is not None else ""
        until = reset - now + 1 if reset is not None else 0
        return (f"rate limited ({answer.status}, x-ratelimit-remaining 0{at})", math.inf if until > API_MAX_WAIT_S else max(backoff, until))
    secondary = answer.status == 403 and isinstance(answer.retry_after, str) and answer.retry_after.strip() != ""
    if answer.status != 429 and not secondary and answer.status < 500:
        return None
    reason = f"server error ({answer.status})" if answer.status >= 500 else f"rate limited ({answer.status})"
    return (reason, min(max(backoff, _retry_after_seconds(answer.retry_after, now)), API_MAX_WAIT_S))


def retrying(api, attempts: int = API_ATTEMPTS, budget: float = GITHUB_API_BUDGET_S, now=time.time, sleep=time.sleep):
    """GitHub's API through `api(path, timeout)`, each request asked again on a rate limit, a server error or a network
    error, `attempts` tries at most, every request sharing one budget from the first: a wait that would end past it is
    not begun, and no request is made, or given more time than is left, once it is spent. Giving up, it raises an error
    naming what GitHub last answered, and each check fails closed on it."""
    state = {"deadline": None, "last": "no answer in time"}

    def call(path: str) -> Answer:
        if state["deadline"] is None:
            state["deadline"] = now() + budget
        attempt = 1
        while True:
            left = state["deadline"] - now()
            if left <= 0:
                raise RuntimeError(f"{state['last']}, gave up after {_span(budget)}")
            try:
                answer = api(path, min(GITHUB_API_TIMEOUT_S, left))
                retry = _retry_of(answer, attempt, now())
                if retry is None:
                    return answer
            except Exception as error:  # noqa: BLE001 - a network error is asked again
                retry = (f"network error ({first_line(error)})", 2 ** (attempt - 1))
            reason, wait = retry
            state["last"] = reason
            if attempt >= attempts:
                raise RuntimeError(f"{reason}, gave up after {attempts} tries")
            if math.isinf(wait):
                raise RuntimeError(f"{reason}, gave up: the reset is more than {_span(API_MAX_WAIT_S)} away")
            if now() + wait >= state["deadline"]:
                raise RuntimeError(f"{reason}, gave up after {_span(budget)}")
            sleep(wait)
            attempt += 1

    return call


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102 - refuse, as the template's fetch does
        raise urllib.error.HTTPError(req.full_url, code, f"redirect refused ({code})", headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirects)


_FROM_ENVIRONMENT = object()


def _refused(answer: Answer) -> bool:
    """A 401 or 403 that is no rate limit: the token itself was refused."""
    remaining = answer.rate_limit_remaining.strip() if isinstance(answer.rate_limit_remaining, str) else ""
    retry_after = answer.retry_after.strip() if isinstance(answer.retry_after, str) else ""
    return answer.status in (401, 403) and remaining != "0" and retry_after == ""


def github_api_once(path: str, timeout: float, token=_FROM_ENVIRONMENT, fetch=None) -> Answer:
    """GET on GitHub's REST API, once, with GH_TOKEN when it is set. A token GitHub refuses (a 401 or 403 that is no
    rate limit) is not needed for a public action, and CI's own token was refused for one organization's public tags
    though GitHub answers anyone: such a request is asked once more without it. A rate limit is passed on as it is,
    for `retrying` to wait out."""
    token = os.environ.get("GH_TOKEN") if token is _FROM_ENVIRONMENT else token
    fetch = fetch or _fetch
    answer = fetch(path, timeout, token or None)
    if token and _refused(answer):
        return fetch(path, timeout, None)
    return answer


def _fetch(path: str, timeout: float, token) -> Answer:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "workflow-pins"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(f"https://api.github.com{path}", headers=headers)
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            status, body, got = response.status, response.read(), response.headers
    except urllib.error.HTTPError as error:
        status, got = error.code, error.headers
        try:
            body = error.read()
        except Exception:  # noqa: BLE001 - an unreadable body is no JSON
            body = b""
    try:
        parsed = json.loads(body)
    except ValueError:
        parsed = None
    return Answer(
        status=status,
        json=parsed,
        retry_after=got.get("retry-after") if got else None,
        rate_limit_remaining=got.get("x-ratelimit-remaining") if got else None,
        rate_limit_reset=got.get("x-ratelimit-reset") if got else None,
    )


# --- The command ----------------------------------------------------------------------------------------------------


def _command_text(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _fail(problems) -> int:
    print(json.dumps({"ok": False, "problems": problems}))
    for problem in problems:
        sys.stderr.write(f"workflow-pins: {problem}\n")
    return 1


def main(argv=None, root: Path = ROOT) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if len(argv) > 1 or (argv and argv[0] not in ("--online", "--print")):
            raise ValueError("Usage: python scripts/workflow_pins.py [--online | --print]")
        online = argv == ["--online"]
        workflows = read_workflows(root)
        pins = read_pins(root)
        if argv == ["--print"]:
            # Every pin, as the workflows now stand, for a person to review and write into the pins: none while any
            # rule is broken. It writes nothing; pinning again is a change the maintainers approve.
            problems, jobs = printable_pins(workflows, pins)
            if problems:
                return _fail(problems)
            print(json.dumps({"ok": True, "jobs": [{"job": where, "digest": digest} for where, digest in jobs.items()]}))
            return 0
        problems = workflow_problems(workflows, pins)
        refs = action_refs(workflows)
        warnings = accepted_advisory_warnings(pins.accepted_advisories, pins.actions)
        for warning in warnings:
            sys.stderr.write(f"workflow-pins: warning: {warning}\n")
            if os.environ.get("GITHUB_ACTIONS") == "true":
                print(f"::warning title=An accepted advisory has expired::{_command_text(warning)}")
        accepting = accepting_entries(pins.accepted_advisories)
        if online and not problems:
            api = retrying(github_api_once)
            problems += action_tag_problems(refs, api)
            problems += action_advisory_problems(refs, api, accepted=pins.accepted_advisories)
        if problems:
            return _fail(problems)
        print(
            json.dumps(
                {
                    "ok": True,
                    "workflows": len(workflows),
                    "actions": [f"{ref.action}@{ref.sha} # {ref.version}" for ref in refs],
                    "tags": "each version's tag is its pinned commit"
                    if online
                    else "not checked here: CI's action-tags job asks GitHub that each version's tag is its pinned commit (--online)",
                    "advisories": (
                        "no advisory in GitHub's database affects any pinned version"
                        + (", but those the owner has accepted until a date (accepted)" if accepting else "")
                    )
                    if online
                    else "not checked here: CI's action-tags job asks GitHub's advisory database about each pinned version (--online)",
                    "accepted": [f"{entry['advisory']} for {entry['action']} until {entry['expires']}" for entry in accepting],
                    "warnings": warnings,
                    "pins": PINS_FILE,
                }
            )
        )
        return 0
    except Exception as error:  # noqa: BLE001 - every failure is reported as one
        return _fail([str(error)])


if __name__ == "__main__":
    sys.exit(main())
