import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import textwrap

import pytest

pytestmark = pytest.mark.no_db

ROOT = Path(__file__).resolve().parents[2]


def read(path: str) -> str:
    return (ROOT / path).read_text()


# What no public doc may hold: a home directory, an agent's scratch folder or other
# local path, a private network address or name, or a mail address but the
# project's contact, GitHub's noreply addresses and example placeholders.
PRIVATE_DETAIL = re.compile(
    r"/Users/|/home/[a-z]|~/|\$HOME/|\$\{HOME\}|/private/tmp/|/private/var/|/var/folders/|[A-Za-z]:\\Users|"
    r"\b192\.168\.\d|\b10\.\d+\.\d+\.\d+|\b172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+|"
    r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+|\bfd7a:115c:a1e0:|"
    r"\.ts\.net\b|\.home\.arpa\b|\.(?:local|lan|internal)\b(?![.-])",
    re.IGNORECASE,
)
MAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
ALLOWED_MAIL = re.compile(
    r"hello@northglass\.io|[A-Za-z0-9._%+-]+@users\.noreply\.github\.com|[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)*example\.(?:com|org|net)",
    re.IGNORECASE,
)


def private_details(text):
    found = [match.group(0) for match in PRIVATE_DETAIL.finditer(text)]
    found += [match.group(0) for match in MAIL.finditer(text) if not ALLOWED_MAIL.fullmatch(match.group(0))]
    return found


def tracked_docs():
    """Every Markdown file the repository tracks; outside a Git checkout, every one under the root but build output."""
    listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--", "*.md"], capture_output=True, text=True, check=False)
    if listed.returncode == 0 and listed.stdout:
        return [ROOT / name for name in listed.stdout.split("\0") if name]
    skipped = {"node_modules", ".venv", ".git", "dist", ".pytest_cache"}
    return [path for path in ROOT.rglob("*.md") if not skipped & set(path.relative_to(ROOT).parts)]


def test_agent_instructions_delivery_doc_and_progress_record_are_in_the_tree():
    # AGENTS.md is the cross-agent and contributor source; CLAUDE.md only imports it.
    assert (ROOT / "AGENTS.md").is_file()
    assert "@AGENTS.md" in read("CLAUDE.md").splitlines()
    assert (ROOT / "docs/DELIVERY.md").is_file()
    assert (ROOT / ".claude/context/progress.md").is_file()
    assert list((ROOT / "docs/adr").glob("0001-*.md"))
    gitignore = read(".gitignore").splitlines()
    # The rest of .claude/context/ stays local; the progress record is tracked.
    assert ".claude/context/" not in gitignore
    assert ".claude/context/*" in gitignore
    assert "!.claude/context/progress.md" in gitignore


def test_no_tracked_doc_holds_a_private_detail():
    docs = tracked_docs()
    names = {path.relative_to(ROOT).as_posix() for path in docs}
    assert {"AGENTS.md", "CLAUDE.md", "README.md", "CONTRIBUTING.md", "docs/DELIVERY.md", ".claude/context/progress.md"} <= names
    found = {path.relative_to(ROOT).as_posix(): private_details(path.read_text()) for path in docs}
    assert {name: details for name, details in found.items() if details} == {}


@pytest.mark.parametrize(
    "text",
    [
        "see /Users/someone/Projects/x",
        "mail someone@gmail.com",
        "write to someone@company.co.uk",
        "ssh 192.168.0.10",
        "host dev.tail1234.ts.net",
        "files in ~/Projects",
        "the box at 100.101.102.103",
        "an agent's /private/tmp/claude-501/scratch file",
        "macOS's /var/folders/ab/xyz/T file",
        "under $HOME/Projects",
        "under ${HOME}/Projects",
        "the bridge at 172.20.1.5",
        "tailnet fd7a:115c:a1e0::1",
        "nas.home.arpa",
        "router.lan",
        "db.internal",
    ],
)
def test_the_private_detail_check_finds_what_it_is_for(text):
    assert private_details(text)


@pytest.mark.parametrize(
    "text",
    [
        "hello@northglass.io, https://github.com/Northglass-Labs/Slink",
        "12345+someone@users.noreply.github.com",
        "admin@example.com and ops@mail.example.org",
        "172.15.0.1 and 172.32.0.1 are public",
        "the CLAUDE.local.md file",
    ],
)
def test_the_private_detail_check_passes_what_is_public(text):
    assert private_details(text) == []


def test_sensitive_runtime_outputs_and_local_environments_are_ignored():
    gitignore = read(".gitignore")
    for expected in (
        ".venv/",
        ".coverage",
        "deploy/k8s/secret.env",
        "nginx/certs/*.pem",
        "nginx/certs/*.key",
        "backups/",
        "*.sql.gz",
        "*.sql.gz.age",
    ):
        assert expected in gitignore


@pytest.mark.parametrize("context", ["backend", "frontend"])
def test_docker_context_is_allowlisted(context):
    dockerignore = read(f"{context}/.dockerignore")
    assert dockerignore.splitlines()[0].strip() == "**"
    assert "!Dockerfile" in dockerignore
    assert "__pycache__" not in dockerignore


def test_container_bases_are_digest_pinned_and_frontend_serves_on_unprivileged_port():
    backend = read("backend/Dockerfile")
    frontend = read("frontend/Dockerfile")

    # Literal FROM lines (not ARG defaults) so Dependabot's docker ecosystem
    # can refresh the digests.
    assert re.search(r"^FROM python:\S+@sha256:[0-9a-f]{64} AS base$", backend, re.M)
    assert re.search(r"^FROM node:\S+@sha256:[0-9a-f]{64} AS node-base$", frontend, re.M)
    assert re.search(r"^FROM nginxinc/nginx-unprivileged:\S+@sha256:[0-9a-f]{64} AS nginx-base$", frontend, re.M)
    assert not re.search(r"^ARG \w+_BASE=", backend + frontend, re.M)
    assert 'CMD ["echo", "Build complete"]' not in frontend
    assert "EXPOSE 8080" in frontend
    assert "USER 101" in frontend or "nginx-unprivileged" in frontend
    production_stage = backend.split("FROM base AS production", 1)[1]
    assert "COPY --chown=appuser:appgroup . ." not in production_stage
    assert "/data/archive" in production_stage
    assert '"--workers", "4"' not in production_stage


def test_production_python_dependencies_exclude_test_tools():
    production = read("backend/requirements.in")
    development = read("backend/requirements-dev.in")

    assert "pytest" not in production.lower()
    assert "-r requirements.in" in development.splitlines()
    assert "pytest==" in development
    assert "--hash=sha256:" in read("backend/requirements.txt")
    assert "--hash=sha256:" in read("backend/requirements-dev.txt")


def test_the_images_install_the_compiled_locks_from_wheels_only():
    # Nothing of a package runs when pip installs a wheel. A source distribution would run its build backend, with
    # build dependencies pip fetches without a hash, so a release that ships only one fails the build, for a person.
    dockerfile = read("backend/Dockerfile")
    for lock in ("requirements.txt", "requirements-dev.txt"):
        assert f"COPY {lock} .\nRUN pip install --no-cache-dir --require-hashes --only-binary :all: -r {lock}\n" in dockerfile, lock


LOCKS = ["backend/requirements.txt", "backend/requirements-dev.txt", "scripts/requirements.txt", "scripts/requirements-audit.txt"]


@pytest.mark.parametrize("lock, source", list(zip(LOCKS, ["requirements.in", "requirements-dev.in", "requirements.in", "requirements-audit.in"])))
def test_each_lock_is_compiled_by_pip_compile_with_hashes_for_python_3_12(lock, source):
    # Dependabot compiles a lock again with the pip-tools it carries, keeps this header, and passes --generate-hashes
    # and --strip-extras again because the lock shows each, and --allow-unsafe only when the lock pins pip, setuptools
    # or distribute: only the auditor's lock does, so an update that brings one into another lock leaves it out, and
    # CI's hash-checked install fails until a person compiles that lock again (ADR 0002). It takes the Python version
    # from the first of a Pipfile, a pyproject.toml that names one, and this header's "autogenerated by pip-compile with
    # Python 3.12" line (wherever it falls); neither of the first two exists beside the locks, so the header decides. A
    # person runs the command it names (CONTRIBUTING.md, "Dependency locks").
    for first in ("Pipfile", "pyproject.toml"):
        assert not (ROOT / lock).parent.joinpath(first).exists(), first
    lines = read(lock).splitlines()
    assert lines[:4] == ["#", "# This file is autogenerated by pip-compile with Python 3.12", "# by the following command:", "#"]
    assert lines[5] == "#" and lines[4].startswith("#    pip-compile ")
    command = lines[4].removeprefix("#    ").split()
    assert command[-1] == source
    assert {"--allow-unsafe", "--generate-hashes", "--strip-extras", f"--output-file={lock.rsplit('/', 1)[1]}"} <= set(command[1:-1])
    assert not [option for option in command if "index-url" in option or "find-links" in option]


def locked_versions(lock):
    """Each package a hash lock pins: its normalized name, with every (version, marker) it is pinned at."""
    found = {}
    for line in read(lock).splitlines():
        match = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==(\S+?)(?:\s*;\s*(.*?))?\s*\\$", line)
        if match:
            name = re.sub(r"[-_.]+", "-", match.group(1)).lower()
            found.setdefault(name, []).append((match.group(2), match.group(3) or ""))
    return found


def declared(source):
    from packaging.requirements import Requirement

    requirements = []
    for line in read(source).splitlines():
        text = line.split("#", 1)[0].strip()
        if text and not text.startswith("-r "):
            requirements.append(Requirement(text))
    return requirements


@pytest.mark.parametrize(
    "lock, sources",
    [
        ("backend/requirements.txt", ["backend/requirements.in"]),
        ("backend/requirements-dev.txt", ["backend/requirements.in", "backend/requirements-dev.in"]),
        ("scripts/requirements.txt", ["scripts/requirements.in"]),
        ("scripts/requirements-audit.txt", ["scripts/requirements-audit.in"]),
    ],
)
def test_each_hash_lock_satisfies_what_its_requirements_declare(lock, sources):
    # CI and the images install the compiled locks. Dependabot edits requirements*.in and compiles the locks again;
    # a person runs the command in each lock's header (CONTRIBUTING.md, "Dependency locks"). A lock that no longer
    # satisfies its sources ships versions nobody declared (2026-11: FastAPI 0.135.2 shipped against a declared
    # 0.165.0).
    pinned = locked_versions(lock)
    unsatisfied = []
    for source in sources:
        for requirement in declared(source):
            name = re.sub(r"[-_.]+", "-", requirement.name).lower()
            versions = pinned.get(name, [])
            if not versions or not all(requirement.specifier.contains(version, prereleases=True) for version, _ in versions):
                unsatisfied.append(f"{requirement} (locked: {', '.join(version for version, _ in versions) or 'nothing'})")
    assert unsatisfied == [], f"{lock} does not satisfy {', '.join(sources)}: {'; '.join(unsatisfied)}"


def unhashed_entries(text):
    """The entries of a hash lock with no sha256 hash of their own: each is a block from its `name==version` line to
    the next."""
    blocks = re.split(r"\n(?=[A-Za-z0-9])", text)
    entries = [block for block in blocks if re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[^\]]*\])?==\S", block)]
    return [block.split()[0] for block in entries if not re.search(r"^\s+--hash=sha256:[0-9a-f]{64}\b", block, re.M)]


def test_the_hash_check_names_an_entry_without_one():
    hashed = "    --hash=sha256:" + "a" * 64 + "\n"
    text = "# header\nalpha==1.0 \\\n" + hashed + "    # via x\nbeta==2.0\n    # via y\ngamma[extra]==3.0 \\\n" + hashed
    assert unhashed_entries(text) == ["beta==2.0"]


@pytest.mark.parametrize("lock", LOCKS)
def test_every_locked_package_carries_its_hashes(lock):
    # --require-hashes refuses an unhashed entry only at install time; this names it first.
    assert locked_versions(lock), lock
    assert unhashed_entries(read(lock)) == []


def test_pip_audit_has_a_lock_of_its_own_and_none_of_the_backends():
    # The #79 review: the auditor ran beside the development tools, so one that merged itself could load in its
    # interpreter. It now has scripts/requirements-audit.txt, which the merge job never merges, and CI and the daily
    # audit run it in an environment of its own (test_workflows.py).
    assert [requirement.name.lower() for requirement in declared("scripts/requirements-audit.in")] == ["pip-audit"]
    assert "pip-audit" in locked_versions("scripts/requirements-audit.txt")
    for source in ("backend/requirements.in", "backend/requirements-dev.in"):
        assert "pip-audit" not in [requirement.name.lower() for requirement in declared(source)], source
    assert "pip-audit" not in locked_versions("backend/requirements-dev.txt")


def test_the_pins_check_installs_its_own_lock_alone():
    # scripts/workflow_pins.py reads the workflows with PyYAML, from a lock of its own that the merge job never merges
    # (Dependabot's /scripts updates wait for review). An installed package can run whenever Python starts (a .pth
    # file), so a backend update that merged itself must not be installed in the job that checks every workflow.
    assert [requirement.name.lower() for requirement in declared("scripts/requirements.in")] == ["pyyaml"]
    assert set(locked_versions("scripts/requirements.txt")) == {"pyyaml"}


def tracked_files():
    listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, text=True, check=False)
    assert listed.returncode == 0, listed.stderr
    return [ROOT / name for name in listed.stdout.split("\0") if name]


def test_nothing_names_the_uv_locks_the_compiled_ones_replaced():
    # requirements*.lock gave way to pip-compile's requirements*.txt (ADR 0002). A command or doc naming one would
    # install or describe a file that is gone. The progress record and the ADRs are history, and keep the old names.
    history = {".claude/context/progress.md", "backend/tests/test_release_hygiene.py"}
    stale = []
    for path in tracked_files():
        name = path.relative_to(ROOT).as_posix()
        if name in history or name.startswith("docs/adr/") or not path.is_file():
            continue
        text = path.read_text(errors="replace")
        if re.search(r"requirements(-dev)?\.lock\b", text):
            stale.append(name)
    assert stale == []
    assert not (ROOT / "backend" / "requirements.lock").exists()
    assert not (ROOT / "backend" / "requirements-dev.lock").exists()


# Go's unicode.IsSpace, which BuildKit's parser trims with: Python's own whitespace differs (it adds \x1c to \x1f).
GO_SPACE = "".join(map(chr, [0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x20, 0x85, 0xA0, 0x1680, *range(0x2000, 0x200B), 0x2028, 0x2029, 0x202F, 0x205F, 0x3000]))
# BuildKit's directive pattern, with Go's \s (ASCII only); directive names in any letter case.
DIRECTIVE = re.compile(r"#[\t\n\f\r ]*([a-zA-Z][a-zA-Z0-9]*)[\t\n\f\r ]*=[\t\n\f\r ]*(.+?)[\t\n\f\r ]*")


def _escape_character(lines):
    """The escape character, as BuildKit's directive parser finds it: directives are read from the top until the first
    line that is not one (a blank line, a comment, an instruction or an unknown directive), each line trimmed of
    leading whitespace; a repeated or unknown escape character fails the build, and fails here too."""
    escape, seen = "\\", set()
    for line in lines:
        match = DIRECTIVE.fullmatch(line.lstrip(GO_SPACE))
        if not match or match.group(1).lower() not in ("escape", "syntax", "check"):
            break
        name = match.group(1).lower()
        if name in seen:
            raise ValueError(f"only one {name} parser directive can be used")
        seen.add(name)
        if name == "escape":
            if match.group(2) not in ("\\", "`"):
                raise ValueError(f"invalid escape character {match.group(2)!r}")
            escape = match.group(2)
    return escape


def dockerfile_instructions(text):
    """A Dockerfile's instructions as BuildKit's parser reads them (frontend/dockerfile/parser): lines end only at a
    newline, each trimmed of a trailing carriage return, and the first of the file of a byte-order mark. An instruction
    starts at a line that is neither blank nor a comment, trimmed of its leading whitespace. A line ending in the escape
    character (and any spaces or tabs after it) continues on the next: the escape character is dropped and the next
    line appended with nothing inserted, its leading whitespace kept; blank and comment lines inside an instruction are
    skipped. The escape character is a backslash, or the one a `# escape=` directive at the top names."""
    lines = [line.rstrip("\r") for line in text.split("\n")]
    if lines and lines[0].startswith(chr(0xFEFF)):
        lines[0] = lines[0][1:]
    continues = re.compile(re.escape(_escape_character(lines)) + r"[ \t]*\Z")
    instructions, index = [], 0
    while index < len(lines):
        line = lines[index].lstrip(GO_SPACE)
        index += 1
        if line.startswith("#"):
            line = ""
        ended = not continues.search(line)
        line = continues.sub("", line)
        if ended and line == "":
            continue
        while not ended and index < len(lines):
            following = lines[index]
            index += 1
            bare = following.lstrip(GO_SPACE)
            if bare.startswith("#") or bare == "":
                continue
            ended = not continues.search(following)
            line += continues.sub("", following)
        instructions.append(line)
    return instructions




# In any letter case: BuildKit falls back to a lowercase `dockerfile`, and `file:` takes any name.
BUILD_FILE = re.compile(r"(?:^|/)(?:dockerfile|containerfile)(?:\.[^/]*)?$|\.(?:dockerfile|containerfile)$", re.I)


def is_build_file(name):
    """Whether a path is named like a file an image build reads."""
    return bool(BUILD_FILE.search(name))


def build_files():
    """Every Dockerfile, Containerfile and *.Dockerfile the repository tracks."""
    listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, text=True, check=False)
    names = [name for name in listed.stdout.split("\0") if name] if listed.returncode == 0 and listed.stdout else [
        path.relative_to(ROOT).as_posix() for path in ROOT.rglob("*") if path.is_file() and "node_modules" not in path.parts
    ]
    return [ROOT / name for name in names if is_build_file(name)]


@pytest.mark.parametrize(
    "name, build",
    [
        ("Dockerfile", True),
        ("backend/Dockerfile", True),
        ("x/dockerfile", True),  # BuildKit falls back to a lowercase dockerfile
        ("x/DOCKERFILE.dev", True),
        ("x/Containerfile", True),
        ("x/app.Dockerfile", True),
        ("x/app.dockerfile", True),
        ("x/Dockerfile.prod", True),
        ("x/notes.md", False),
        ("x/MyDockerfileHelper.py", False),
    ],
)
def test_a_build_file_is_named_like_one_in_any_letter_case(name, build):
    assert is_build_file(name) == build, name


# The mounts a build may make, by an allowlist: BuildKit expands an ARG in a mount's options and unquotes them (CSV and
# its word lexer) before it reads the type, so `type=$T` or `type="secret"` is a secret mount to it (the round-3
# reviews). A mount's options may hold only letters, digits and . _ / = , : @ + -, and must end at a space, a tab or
# the end of the instruction: anything else (a `$`, a quote, a backtick, a backslash, a control or non-ASCII
# character) fails, since BuildKit may read it, or where the word ends, differently. So does a mount without exactly
# one literal type of cache, bind or tmpfs (BuildKit lowercases keys and types, and keeps the last type), or one not
# given as --mount=<options>.
MOUNT_TYPES = ("cache", "bind", "tmpfs")
MOUNT_OPTIONS = re.compile(r"[A-Za-z0-9._/=,:@+-]*")


def mount_problems(instruction):
    """Every `--mount` in an instruction that is not a literal cache, bind or tmpfs mount, with why."""
    problems = []
    for match in re.finditer(r"--mount", instruction, re.I):
        rest = instruction[match.end():]
        if not rest.startswith("="):
            problems.append(f"{instruction[match.start():match.start() + 40]!r}: not given as --mount=<options>")
            continue
        options = MOUNT_OPTIONS.match(rest, 1).group(0)
        after = rest[1 + len(options):2 + len(options)]
        if after not in ("", " ", "\t"):
            problems.append(f"--mount={options}{after!r}: only letters, digits and . _ / = , : @ + - may be in a mount's options")
            continue
        types = [value for key, _, value in (option.partition("=") for option in options.split(",")) if key.strip().lower() == "type"]
        if len(types) != 1 or types[0].strip().lower() not in MOUNT_TYPES:
            problems.append(f"{match.group(0)}: not exactly one type, of {', '.join(MOUNT_TYPES)}")
    return problems


@pytest.mark.parametrize(
    "text",
    [
        "FROM x\nRUN --mount=type=secret,id=t cat /run/secrets/t\n",
        "FROM x\nRUN --mount=type=Secret,id=t cat /run/secrets/t\n",
        "FROM x\nRUN --MOUNT=TYPE=SECRET,ID=t cat /run/secrets/t\n",
        "FROM x\nRUN --mount=id=t,type=secret cat /run/secrets/t\n",
        "FROM x\nRUN --mount=type=SSH git clone x\n",
        "FROM x\nRUN \\\n  --mount=type=secret,id=t \\\n  cat /run/secrets/t\n",
        "FROM x\nRUN \\\n  # a comment inside\n  --mount=type=secret,id=t cat\n",
        "# escape=`\nFROM x\nRUN `\n  --mount=type=secret,id=t cat\n",
        # The round-3 reviews: BuildKit expands an ARG in a mount's options, and unquotes them, before it reads the type.
        "FROM x\nARG T=secret\nRUN --mount=type=$T,id=t cat /run/secrets/t\n",
        "FROM x\nARG T=secret\nRUN --mount=type=${T},id=t cat /run/secrets/t\n",
        "FROM x\nARG M=type=secret,id=t\nRUN --mount=$M cat /run/secrets/t\n",
        'FROM x\nRUN --mount=type="secret",id=t cat /run/secrets/t\n',
        "FROM x\nRUN --mount=type='secret',id=t cat /run/secrets/t\n",
        "FROM x\nRUN --mount=type=se\\cret,id=t cat /run/secrets/t\n",
        "FROM x\nRUN --mount=id=t cat /run/secrets/t\n",  # no type: the check does not guess BuildKit's default
        "FROM x\nRUN --mount=type=cache,type=secret,id=t cat /run/secrets/t\n",
        "FROM x\nRUN --mount=type=cache,target=/x --mount=type=secret,id=t cat /run/secrets/t\n",
        "FROM x\nRUN --mount type=secret,id=t cat /run/secrets/t\n",
    ],
)
def test_the_mount_check_refuses_every_mount_but_a_literal_cache_bind_or_tmpfs(text):
    assert any(mount_problems(instruction) for instruction in dockerfile_instructions(text)), dockerfile_instructions(text)


@pytest.mark.parametrize(
    "text",
    [
        # The final bypass review: BuildKit strips the escape character and appends the next line with nothing
        # inserted, skips empty and comment lines inside an instruction, and its mount parser keeps the last type.
        "FROM x\nRUN --mount=type=cache,target=/root/.npm,\\\ntype=secret,id=t npm run build\n",
        "FROM x\nRUN --mount=type=cache,target=/root/.npm,\\\n\ntype=secret,id=t npm run build\n",
        "FROM x\nRUN --mount=type=cache,target=/root/.npm,\\\n   \t\ntype=secret,id=t npm run build\n",
        "FROM x\nRUN --mount=type=cache,target=/root/.npm,\\\n  # a comment\ntype=secret,id=t npm run build\n",
        "FROM x\r\nRUN --mount=type=cache,target=/root/.npm,\\\r\n\r\ntype=secret,id=t npm run build\r\n",
        "FROM x\nRUN --mount=type=cache,target=/root/.npm,\\  \t\ntype=secret,id=t npm run build\n",
        "# escape=`\nFROM x\nRUN --mount=type=cache,target=/root/.npm,`\n\ntype=secret,id=t npm run build\n",
    ],
)
def test_the_mount_check_joins_continuation_lines_as_buildkit_does(text):
    assert any(mount_problems(instruction) for instruction in dockerfile_instructions(text)), dockerfile_instructions(text)


@pytest.mark.parametrize(
    "text",
    [
        # BuildKit ends a line only at a newline, and a flag's word only at its own whitespace: these are one line and
        # one mount option to it, and were two, or a shorter option, to the check.
        "FROM x\nRUN --mount=type=cache,target=/x\x1c,type=secret,id=t cat\n",
        "FROM x\nRUN --mount=type=cache,target=/x\x85,type=secret,id=t cat\n",
        "FROM x\nRUN --mount=type=cache,target=/x\x0b,type=secret,id=t cat\n",
        "FROM x\nRUN --mount=type=cache,target=/x\xa0,type=secret,id=t cat\n",
    ],
)
def test_the_mount_check_reads_lines_and_options_as_buildkit_does(text):
    assert any(mount_problems(instruction) for instruction in dockerfile_instructions(text)), dockerfile_instructions(text)


def test_a_byte_order_mark_does_not_hide_the_escape_directive():
    text = chr(0xFEFF) + "# escape=`\nFROM x\nRUN --mount=type=cache,target=/x,`\ntype=secret,id=t cat\n"
    assert any(mount_problems(instruction) for instruction in dockerfile_instructions(text)), dockerfile_instructions(text)


def test_continuation_lines_keep_their_leading_whitespace_as_buildkit_does():
    # The next line's own spaces end the mount's word, so what follows is the command, not more options.
    text = "FROM x\nRUN --mount=type=cache,target=/root/.npm \\\n    npm ci\n"
    assert dockerfile_instructions(text) == ["FROM x", "RUN --mount=type=cache,target=/root/.npm     npm ci"]
    assert not any(mount_problems(instruction) for instruction in dockerfile_instructions(text))


def test_parser_directives_end_at_the_first_line_that_is_not_one():
    # BuildKit reads directives only at the top, until a line that is not one: after a blank line, or after an
    # unknown directive, `# escape=` is a comment, and the escape character stays a backslash.
    for text in ("\n# escape=`\nFROM x\nRUN a \\\n  b\n", "# unknown=1\n# escape=`\nFROM x\nRUN a \\\n  b\n"):
        assert dockerfile_instructions(text)[-1] == "RUN a   b", text
    assert dockerfile_instructions("# syntax=x\n# escape=`\nFROM x\nRUN a `\n  b\n")[-1] == "RUN a   b"


@pytest.mark.parametrize(
    "text",
    [
        "FROM x\nRUN --mount=type=cache,target=/root/.npm npm ci\n",
        "FROM x\nRUN --mount=type=bind,source=package.json,target=/app/package.json npm ci\n",
        "FROM x\nRUN --mount=type=tmpfs,target=/tmp make\n",
        "FROM x\nRUN --MOUNT=TYPE=CACHE,target=/x make\n",
        "FROM x\nRUN --mount=type=cache,target=/a --mount=type=tmpfs,target=/b make\n",
        "FROM x\nRUN echo no mounts here\n",
    ],
)
def test_the_mount_check_passes_a_literal_cache_bind_or_tmpfs_mount(text):
    assert not any(mount_problems(instruction) for instruction in dockerfile_instructions(text))


@pytest.mark.parametrize(
    "mount",
    [
        "type=cache,target=/root/$A",
        "type=cache,target=/root/${A}",
        'type=cache,target="/root/x"',
        "type=cache,target='/root/x'",
        "type=cache,target=/root/`x`",
        "type=cache,target=/root/x\\y",
        "type=cache,id=$ID,target=/root/.npm",
    ],
)
def test_the_character_ban_alone_refuses_a_cache_mount_with_a_dollar_quote_backtick_or_backslash(mount):
    # The correctness delta: every earlier case met the literal-type check first. Each of these has one literal type,
    # cache, so only the character ban refuses it.
    problems = mount_problems(f"RUN --mount={mount} npm ci")
    assert problems != [], mount
    assert all("only letters, digits" in problem for problem in problems), problems


def test_no_build_file_mounts_anything_but_a_literal_cache_bind_or_tmpfs():
    # The #70 review passed the release's token into the image build with RUN --mount=type=Secret, and its third round
    # with an ARG and a quoted type.
    files = build_files()
    assert {path.relative_to(ROOT).as_posix() for path in files} >= {"backend/Dockerfile", "frontend/Dockerfile"}
    for path in files:
        found = [i for i in dockerfile_instructions(path.read_text()) if mount_problems(i)]
        assert found == [], path


DIGEST = "0123456789abcdef" * 4


# A `# syntax=` directive picks the image that parses and runs the build, which could mount anything (the round-3
# review): only docker/dockerfile, pinned by digest. BuildKit's DetectSyntax drops a byte-order mark and a #! line,
# then reads the directives with `#`, or `//`, as the comment (the correctness delta). Here every line that looks like
# one, with either comment, in any letter case, trimmed of leading whitespace, is held, wherever it is.
SYNTAX_LINE = re.compile(r"(?:#|//)[\t\n\f\r ]*syntax[\t\n\f\r ]*=[\t\n\f\r ]*(.*?)[\t\n\f\r ]*", re.I)
ALLOWED_FRONTEND = re.compile(r"(?:docker\.io/)?docker/dockerfile(?::[A-Za-z0-9._-]+)?@sha256:[0-9a-f]{64}")


def syntax_problems(text):
    """The syntax lines of a Dockerfile that name anything but docker/dockerfile pinned by digest."""
    found = []
    for line in text.removeprefix(chr(0xFEFF)).split("\n"):
        match = SYNTAX_LINE.fullmatch(line.rstrip("\r").lstrip(GO_SPACE))
        if match and not ALLOWED_FRONTEND.fullmatch(match.group(1)):
            found.append(match.group(1))
    return found


@pytest.mark.parametrize(
    "line",
    [
        "# syntax=docker/dockerfile:1",
        "#syntax=docker/dockerfile:1.7",
        "# SYNTAX = docker/dockerfile:1",
        f"# syntax=evil/frontend@sha256:{DIGEST}",
        f"# syntax=docker/dockerfile-upstream:master@sha256:{DIGEST}",
        f"# syntax=ghcr.io/docker/dockerfile:1@sha256:{DIGEST}",
        "# syntax=docker/dockerfile:1@sha256:0123",
        f"# syntax=docker/dockerfile:1@sha256:{DIGEST.upper()}",
    ],
)
def test_a_syntax_line_names_docker_dockerfile_pinned_by_digest_or_fails(line):
    # The round-3 review: a frontend image runs inside the build, and could mount anything.
    assert syntax_problems(f"{line}\nFROM x\nRUN make\n") != [], line


@pytest.mark.parametrize(
    "line",
    [
        f"# syntax=docker/dockerfile:1.7@sha256:{DIGEST}",
        f"# syntax=docker/dockerfile@sha256:{DIGEST}",
        f"# syntax=docker.io/docker/dockerfile:1@sha256:{DIGEST}",
        "# a comment",
    ],
)
def test_a_syntax_line_pinned_by_digest_passes(line):
    assert syntax_problems(f"{line}\nFROM x\n") == []


@pytest.mark.parametrize(
    "text",
    [
        # The correctness delta: BuildKit's DetectSyntax drops a byte-order mark (and a #! line) before it reads the
        # directives, so this names a frontend; it also reads `//` as the comment.
        chr(0xFEFF) + "# syntax=evil/frontend\nFROM x\n",
        chr(0xFEFF) + "#syntax=docker/dockerfile:1\nFROM x\n",
        "// syntax=evil/frontend\nFROM x\n",
        chr(0xFEFF) + "// syntax=evil/frontend\nFROM x\n",
        "#!/usr/bin/env docker\n# syntax=evil/frontend\nFROM x\n",
        "   # syntax=evil/frontend\nFROM x\n",  # not read by BuildKit with leading spaces, but refused all the same
        "# syntax=evil/frontend\r\nFROM x\r\n",
    ],
)
def test_a_syntax_line_is_read_as_buildkit_reads_it(text):
    assert syntax_problems(text) != [], repr(text[:40])


def test_a_syntax_line_after_a_byte_order_mark_or_with_slashes_pinned_by_digest_passes():
    assert syntax_problems(chr(0xFEFF) + f"# syntax=docker/dockerfile:1.7@sha256:{DIGEST}\nFROM x\n") == []
    assert syntax_problems(f"// syntax=docker/dockerfile:1.7@sha256:{DIGEST}\nFROM x\n") == []


def test_no_build_file_names_a_frontend_but_docker_dockerfile_pinned_by_digest():
    for path in build_files():
        assert syntax_problems(path.read_text()) == [], path


def test_the_development_lock_pins_what_production_ships():
    # CI tests with the development lock and the image ships the production lock:
    # a package pinned differently would be tested at one version and shipped at another.
    production = locked_versions("backend/requirements.txt")
    development = locked_versions("backend/requirements-dev.txt")
    different = {name: (versions, development.get(name)) for name, versions in production.items() if development.get(name) != versions}
    assert different == {}


def test_the_frontend_image_installs_without_install_scripts():
    # Only fsevents, a macOS file watcher, declares an install script
    # (frontend/package.json "installScripts"); the build needs none.
    frontend = read("frontend/Dockerfile")
    assert "RUN npm ci --ignore-scripts\n" in frontend
    assert not re.search(r"^RUN npm ci\s*$", frontend, re.M)


def test_compose_production_resets_dev_ports_and_forces_production_mode():
    base = read("docker-compose.yml")
    production = read("docker-compose.prod.yml")

    assert "POSTGRES_PASSWORD:-slink" not in base
    assert '127.0.0.1:5434:5432' in base
    assert '127.0.0.1:8000:8000' in base
    assert '127.0.0.1:5180:5173' in base
    assert production.count("ports: !reset []") >= 3
    assert "APP_ENV: production" in production
    assert "SECURE_COOKIES: \"true\"" in production
    assert 'TRUSTED_PROXY_CIDRS: "172.30.50.10/32"' in production
    assert "internal: true" in production
    assert "nginxinc/nginx-unprivileged" in production
    assert '443:8443' in production
    assert '"curl", "--fail"' in production
    assert production.count("read_only: true") >= 3
    assert "archive:/data/archive" in production
    assert production.count("volumes: !override") >= 2
    assert "frontend-build" not in production


def test_effective_compose_publishes_only_tls_edge():
    if shutil.which("docker") is None:
        pytest.skip("Docker Compose is unavailable")
    environment = {
        **os.environ,
        "POSTGRES_PASSWORD": "test-only-database-password",
        "DATABASE_URL": (
            "postgresql+asyncpg://slink:"
            "test-only-database-password@db:5432/slink"
        ),
    }
    command = [
        "docker",
        "compose",
        "-f",
        str(ROOT / "docker-compose.yml"),
        "-f",
        str(ROOT / "docker-compose.prod.yml"),
        "config",
        "--format",
        "json",
    ]
    result = subprocess.run(
        command,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    services = json.loads(result.stdout)["services"]
    assert not services["api"].get("ports")
    assert not services["db"].get("ports")
    assert not services["frontend"].get("ports")
    assert services["nginx"]["ports"][0]["published"] == "443"
    assert services["frontend"].get("volumes") in (None, [])
    assert [volume["target"] for volume in services["api"]["volumes"]] == [
        "/data/archive"
    ]


def test_kustomize_requires_local_secret_and_uses_runnable_frontend():
    kustomization = read("deploy/k8s/kustomization.yaml")
    frontend = read("deploy/k8s/deployment-frontend.yaml")
    api = read("deploy/k8s/deployment-api.yaml")
    postgres = read("deploy/k8s/postgres-statefulset.yaml")
    archive = read("deploy/k8s/archive-pvc.yaml")
    config = read("deploy/k8s/configmap.yaml")

    assert "- secret.env" in kustomization
    assert "- secret.env.example" not in kustomization
    assert "- archive-pvc.yaml" in kustomization
    assert "job-migrate.yaml" not in kustomization
    assert not (ROOT / "deploy/k8s/job-migrate.yaml").exists()
    assert ":latest" not in kustomization + frontend + api
    assert "containerPort: 8080" in frontend
    assert "port: 8080" in frontend
    assert 'APP_ENV: "production"' in config
    assert "kind: PersistentVolumeClaim" in archive
    assert "claimName: slink-archive" in api
    for workload in (frontend, api, postgres):
        assert "automountServiceAccountToken: false" in workload
        assert "seccompProfile:" in workload
        assert "type: RuntimeDefault" in workload


def test_helm_requires_external_secret_and_immutable_image_references():
    values = read("deploy/helm/slink/values.yaml")
    helpers = read("deploy/helm/slink/templates/_helpers.tpl")
    helmignore = read("deploy/helm/slink/.helmignore")
    chart_lock = read("deploy/helm/slink/Chart.lock")
    api = read("deploy/helm/slink/templates/deployment-api.yaml")
    frontend = read("deploy/helm/slink/templates/deployment-frontend.yaml")
    migrate = read("deploy/helm/slink/templates/job-migrate.yaml")
    archive = read("deploy/helm/slink/templates/pvc-archive.yaml")

    assert not (ROOT / "deploy/helm/slink/templates/secret.yaml").exists()
    assert 'tag: "latest"' not in values
    assert "digest:" in values
    assert "existingSecret" in helpers
    assert "required" in helpers or "fail" in helpers
    assert "api.replicas must remain 1" in helpers
    assert "readOnlyRootFilesystem: true" in values
    assert "seccompProfile:" in values
    assert "type: RuntimeDefault" in values
    assert "archive:" in values and "persistence:" in values
    assert "kind: PersistentVolumeClaim" in archive
    assert "existingClaim" in archive
    for workload in (api, frontend, migrate):
        assert "automountServiceAccountToken: false" in workload
    assert "charts/*.tgz" not in helmignore
    assert "version: 15.5.38" in chart_lock
    assert re.search(r"digest: sha256:[0-9a-f]{64}", chart_lock)


def test_workflow_actions_are_full_sha_pinned():
    workflows = "\n".join(
        path.read_text() for path in sorted((ROOT / ".github/workflows").glob("*.yml"))
    )
    uses = re.findall(r"^\s*-?\s*uses:\s*([^\s#]+)", workflows, flags=re.MULTILINE)
    assert uses
    for action in uses:
        assert re.search(r"@[0-9a-f]{40}$", action), action


def test_ci_scans_git_history_and_current_tree_with_verified_tool():
    workflow = read(".github/workflows/ci.yml")
    assert "fetch-depth: 0" in workflow
    assert "gitleaks git" in workflow
    assert "gitleaks dir" in workflow
    assert "--no-git" not in workflow
    assert "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb" in workflow
    assert "sudo install" not in workflow
    assert "HELM_IMAGE=" in workflow
    assert "dependency build" in workflow
    assert "template slink /chart" in workflow
    assert "kubectl kustomize" in workflow
    assert "api.replicas=2" in workflow
    assert "kind: PersistentVolumeClaim" in workflow
    assert "automountServiceAccountToken: false" in workflow
    assert "type: RuntimeDefault" in workflow
    assert "npm run audit" in workflow
    assert '/bin/pip-audit" --strict --disable-pip --require-hashes' in workflow
    assert "ruff check app tests" in workflow
    assert "bandit -q -r app -ll" in workflow
    assert "--cov-fail-under=65" in workflow


# git's own empty tree: as GIT_ATTR_SOURCE, no .gitattributes applies.
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
# The finding the history below brings, for the fake gitleaks to look for.
FINDING = "finding-marker-0123"


def ci_step(name):
    """A CI step by its name: its env (a quoted YAML value without its quotes), its script, its `if` and its text."""
    workflow = read(".github/workflows/ci.yml")
    start = workflow.index(f"      - name: {name}\n")
    end = workflow.find("\n      - ", start + 1)
    following = workflow.find("\n  # ", start + 1)
    end = min(at for at in (end, following, len(workflow)) if at != -1)
    step = workflow[start:end] + "\n"
    env = {}
    block = re.search(r"^        env:\n((?:          .*\n)+)", step, flags=re.MULTILINE)
    for key, value in re.findall(r"^          ([A-Z][A-Z0-9_]*): *(.*)$", block.group(1) if block else "", flags=re.MULTILINE):
        quoted = len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'"
        env[key] = value[1:-1] if quoted else value
    run = re.search(r"^        run: \|\n((?:          .*\n|\n)+)", step, flags=re.MULTILINE)
    script = textwrap.dedent(run.group(1)) if run else re.search(r"^        run: (.*)$", step, flags=re.MULTILINE).group(1)
    condition = re.search(r"^        if: (.*)$", step, flags=re.MULTILINE)
    return env, script, condition.group(1) if condition else None, step


def history_scan_step():
    """The CI step that scans the Git history: its env and its script."""
    env, script, _, _ = ci_step("Scan complete Git history")
    return env, script


def history_with_finding(root):
    """A repository whose second commit brings the finding in backend/app/leak.py; main points at it.
    Made with git's plumbing, so no commit hook runs."""
    root.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "Slink tests", "GIT_AUTHOR_EMAIL": "tests@example.com",
           "GIT_COMMITTER_NAME": "Slink tests", "GIT_COMMITTER_EMAIL": "tests@example.com"}

    def git(*args, stdin=None):
        return subprocess.run(["git", *args], cwd=root, input=stdin, env=env, check=True,
                              capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    readme = git("hash-object", "-w", "--stdin", stdin="base\n")
    leak = git("hash-object", "-w", "--stdin", stdin=f'TOKEN = "{FINDING}"\n')
    base = git("commit-tree", git("mktree", stdin=f"100644 blob {readme}\tREADME.md\n"), "-m", "clean base")
    app = git("mktree", stdin=f"100644 blob {leak}\tleak.py\n")
    backend = git("mktree", stdin=f"040000 tree {app}\tapp\n")
    tree = git("mktree", stdin=f"100644 blob {readme}\tREADME.md\n040000 tree {backend}\tbackend\n")
    git("update-ref", "refs/heads/main", git("commit-tree", tree, "-p", base, "-m", "a finding"))
    return root


def place_attributes(repo, home, place, pattern):
    """Puts `pattern` where git reads attributes: the checkout (root or nested), .git/info/attributes, the global
    file git reads by default, or a file the global config names. `home` is the HOME git runs with."""
    for path in (repo / ".gitattributes", repo / "backend/app/.gitattributes", repo / ".git/info/attributes"):
        path.unlink(missing_ok=True)
    shutil.rmtree(home, ignore_errors=True)
    (home / ".config/git").mkdir(parents=True)
    targets = {"checkout": repo / ".gitattributes", "nested": repo / "backend/app/.gitattributes",
               "info": repo / ".git/info/attributes", "global": home / ".config/git/attributes",
               "configured": home / "attributes"}
    if place is None:
        return
    targets[place].parent.mkdir(parents=True, exist_ok=True)
    targets[place].write_text(pattern + "\n")
    if place == "configured":
        (home / ".gitconfig").write_text(f"[core]\n\tattributesFile = {targets[place]}\n")


def run_history_scan(repo, place=None, pattern=None, path_prefix=None):
    """Runs the step's script in `repo`, as the runner does (bash -e, the step's env), with the attributes placed.
    The step runs the binary the install put at /tmp/gitleaks; here a fake takes its place, which reads the
    history as gitleaks 8 does (git log -p -U0 --full-history --all) and notes whether the finding shows."""
    env_values, script = history_scan_step()
    work = repo.parent
    home = work / "home"
    place_attributes(repo, home, place, pattern)
    fake = work / "gitleaks"
    fake.write_text(
        "#!/bin/bash\n"
        f'touch "{work}/ran"\n'
        f'git -C . log -p -U0 --full-history --all > "{work}/log"\n'
        f'grep -q -F -- "{FINDING}" "{work}/log" && {{ touch "{work}/found"; exit 1; }}\n'
        "exit 0\n"
    )
    fake.chmod(0o755)
    for note in ("ran", "found"):
        (work / note).unlink(missing_ok=True)
    path = os.environ.get("PATH", "")
    env = {"PATH": f"{path_prefix}:{path}" if path_prefix else path, "HOME": str(home),
           "XDG_CONFIG_HOME": str(home / ".config"), **env_values}
    result = subprocess.run(["bash", "-e", "-c", script.replace("/tmp/gitleaks", str(fake))], cwd=repo, env=env,
                            capture_output=True, text=True)
    return result, (work / "ran").exists(), (work / "found").exists()


def shown_without_the_step(repo, place, pattern):
    """The control: whether a plain git log -p, under those attributes, shows the finding."""
    home = repo.parent / "home"
    place_attributes(repo, home, place, pattern)
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}
    log = subprocess.run(["git", "log", "-p", "-U0", "--full-history", "--all"], cwd=repo, env=env,
                         capture_output=True, text=True, check=True)
    return FINDING in log.stdout


def test_history_scan_reads_every_diff_with_no_attributes_from_any_place(tmp_path):
    # gitleaks reads the history through git log -p, and git applies attributes to what it prints: a -diff or
    # binary line, in a pull request's own checkout or in a place a runner keeps, makes a file's diff "Binary
    # files differ", and the finding goes unscanned.
    repo = history_with_finding(tmp_path / "repo")
    result, ran, found = run_history_scan(repo)
    assert (result.returncode, ran, found) == (1, True, True), result.stdout + result.stderr
    cases = [("checkout", "*.py -diff"), ("checkout", "backend/** binary"), ("nested", "* -diff"),
             ("info", "backend/** -diff"), ("global", "backend/** -diff"), ("configured", "backend/app/*.py binary")]
    for place, pattern in cases:
        assert not shown_without_the_step(repo, place, pattern), f"the control, {place}: {pattern}"
        result, ran, found = run_history_scan(repo, place, pattern)
        assert found, f"{place}: {pattern}: {result.stdout}{result.stderr}"
    env, _ = history_scan_step()
    assert env["GIT_ATTR_SOURCE"] == EMPTY_TREE
    # The system-wide file takes root to write, so it cannot be placed here: the step tells git not to read it.
    assert env["GIT_ATTR_NOSYSTEM"] == "1"
    assert (env["GIT_CONFIG_COUNT"], env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"]) == (
        "1", "core.attributesFile", "/dev/null")


def test_history_scan_stops_where_git_ignores_the_attribute_source(tmp_path):
    # git before 2.41 ignores GIT_ATTR_SOURCE: the step must then stop, never scan with the checkout's attributes.
    older = tmp_path / "older"
    older.mkdir()
    (older / "git").write_text(f'#!/bin/bash\nunset GIT_ATTR_SOURCE\nexec "{shutil.which("git")}" "$@"\n')
    (older / "git").chmod(0o755)
    repo = history_with_finding(tmp_path / "repo")
    result, ran, _ = run_history_scan(repo, path_prefix=older)
    assert result.returncode != 0
    assert not ran
    assert "GIT_ATTR_SOURCE" in result.stdout + result.stderr


RULES_STEP = "Take the scan rules from the base (pull requests)"
BASE_RULES = {".gitleaks.toml": '[extend]\nuseDefault = true\n\n[allowlist]\ndescription = "reviewed on main"\n',
              ".gitleaksignore": "reviewed1234:docs/example.md:generic-api-key:1\n"}
# A pull request's own rules, as its merge checkout holds them: an ignore entry of its own, and a config that
# allowlists every path.
PR_RULES = {".gitleaks.toml": '[extend]\nuseDefault = true\n\n[allowlist]\npaths = [".*"]\n',
            ".gitleaksignore": "reviewed1234:docs/example.md:generic-api-key:1\nown5678:backend/app/leak.py:generic-api-key:1\n"}


def repository_with_bases(root):
    """A repository with two base commits, one holding the reviewed rules and one with none. Made with git's
    plumbing, so no commit hook runs. Returns (repo, base with rules, base without)."""
    root.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "Slink tests", "GIT_AUTHOR_EMAIL": "tests@example.com",
           "GIT_COMMITTER_NAME": "Slink tests", "GIT_COMMITTER_EMAIL": "tests@example.com"}

    def git(*args, stdin=None):
        return subprocess.run(["git", *args], cwd=root, input=stdin, env=env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def tree(files):
        lines = [f"100644 blob {git('hash-object', '-w', '--stdin', stdin=text)}\t{name}" for name, text in files.items()]
        return git("mktree", stdin="\n".join(lines) + "\n")

    git("init", "-q")
    with_rules = git("commit-tree", tree({**BASE_RULES, "README.md": "base\n"}), "-m", "base with rules")
    without = git("commit-tree", tree({"README.md": "base\n"}), "-m", "base without rules")
    return root, with_rules, without


def take_rules(repo, base_sha, checkout):
    """Runs the rules step's script in `repo`, its checkout holding `checkout`'s files (a path, or {"to": target}
    for a link), as the runner does (bash -e, the step's env)."""
    env_values, script, _, _ = ci_step(RULES_STEP)
    for name in BASE_RULES:
        path = repo / name
        if path.is_symlink() or path.exists():
            path.unlink()
    for name, content in checkout.items():
        if isinstance(content, dict):
            (repo / name).symlink_to(content["to"])
        else:
            (repo / name).write_text(content)
    env = {"PATH": os.environ.get("PATH", ""), **env_values, "BASE_SHA": base_sha}
    return subprocess.run(["bash", "-e", "-c", script], cwd=repo, env=env, capture_output=True, text=True)


def kept(repo):
    """The rules files the checkout holds after the step, None for one that is not there."""
    return {name: (repo / name).read_text() if (repo / name).exists() else None for name in BASE_RULES}


def test_pull_request_scans_take_their_rules_from_the_base(tmp_path):
    # A pull request's checkout is its own merge, and gitleaks reads .gitleaks.toml and .gitleaksignore from it:
    # with its own, a pull request could allowlist the secret it brings. Both scans use the base's instead.
    _, _, condition, step = ci_step(RULES_STEP)
    assert condition == "github.event_name == 'pull_request'"
    assert "BASE_SHA: ${{ github.event.pull_request.base.sha }}" in step
    workflow = read(".github/workflows/ci.yml")
    rules_at = workflow.index(f"- name: {RULES_STEP}")
    assert rules_at < workflow.index("- name: Scan complete Git history")
    assert rules_at < workflow.index("- name: Scan current tree and untracked build inputs")

    repo, with_rules, without = repository_with_bases(tmp_path / "repo")
    result = take_rules(repo, with_rules, PR_RULES)
    assert result.returncode == 0, result.stdout + result.stderr
    assert kept(repo) == BASE_RULES
    # A base with no rules: none, so gitleaks' own defaults, never the pull request's.
    result = take_rules(repo, without, PR_RULES)
    assert result.returncode == 0, result.stdout + result.stderr
    assert kept(repo) == {".gitleaks.toml": None, ".gitleaksignore": None}
    # A link in a rules file's place is replaced, never written through.
    outside = tmp_path / "outside"
    outside.write_text("untouched\n")
    result = take_rules(repo, with_rules, {".gitleaksignore": {"to": str(outside)}})
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (repo / ".gitleaksignore").is_symlink()
    assert kept(repo)[".gitleaksignore"] == BASE_RULES[".gitleaksignore"]
    assert outside.read_text() == "untouched\n"
    # A base that is not a full commit stops the step.
    for base in ("", "abc", "not a commit"):
        result = take_rules(repo, base, PR_RULES)
        assert result.returncode != 0, base


def test_both_scans_ignore_gitleaks_allow_comments():
    # A gitleaks:allow comment would let any change allowlist its own line: the scans read past them.
    _, history, _, _ = ci_step("Scan complete Git history")
    _, tree, _, _ = ci_step("Scan current tree and untracked build inputs")
    assert re.search(r"/tmp/gitleaks git --redact --verbose --ignore-gitleaks-allow \.$", history, flags=re.MULTILINE)
    assert re.search(r"/tmp/gitleaks dir --redact --verbose --ignore-gitleaks-allow \.$", tree, flags=re.MULTILINE)


def test_release_requires_reviewed_main_and_emits_provenance_and_sbom():
    workflow = read(".github/workflows/release.yml")
    assert "environment: release" in workflow
    assert "merge-base --is-ancestor" in workflow
    assert "sbom: true" in workflow
    assert "provenance: mode=max" in workflow
    assert "attest-build-provenance" in workflow
    # The release scans what it publishes with Trivy, a container pinned by digest (test_workflows.py holds how).
    assert re.search(r"docker run --rm --network host aquasec/trivy:\S+@sha256:[0-9a-f]{64} image .*--exit-code 1", workflow)
    assert "${{ matrix.image }}:latest" not in workflow


def test_backup_is_owner_only_client_encrypted_and_portable():
    backup = read("scripts/backup.sh")
    restore = read("scripts/restore.sh")

    assert "umask 077" in backup
    assert "BACKUP_AGE_RECIPIENT" in backup
    assert ".sql.gz.age" in backup
    assert "mapfile" not in backup
    assert "PG_CONN_URL" not in backup
    assert "--sse" in backup
    assert "BACKUP_AGE_IDENTITY_FILE" in restore
    assert "age --decrypt" in restore
    assert "PG_CONN_URL" not in restore
    assert "check_private_file" in backup
    assert "check_private_file" in restore
    assert "SLINK_COMPOSE_DATABASE" in backup
    assert "SLINK_COMPOSE_DATABASE" in restore


def test_setup_and_user_cli_do_not_put_credentials_in_argv():
    setup = read("setup.sh")
    create_user = read("backend/app/utils/create_user.py")

    assert "source .env" not in setup
    assert "alembic upgrade head" not in setup
    curl_lines = "\n".join(
        line for line in setup.splitlines() if "curl" in line or line.lstrip().startswith("-d ")
    )
    for secret_name in (
        "ADMIN_PASSWORD",
        "CS_CLIENT_SECRET",
        "OTX_API_KEY",
        "PUSHOVER_API_TOKEN",
        "PUSHOVER_USER_KEY",
    ):
        assert secret_name not in curl_lines
    assert "getpass" in create_user
    assert "<password>" not in create_user
    assert os.access(ROOT / "setup.sh", os.X_OK)
    assert os.access(ROOT / "scripts/backup.sh", os.X_OK)
    assert os.access(ROOT / "scripts/restore.sh", os.X_OK)


def stage_instructions(text, stage):
    """The instructions of one stage of a Dockerfile, as BuildKit reads them, whitespace runs as one space."""
    instructions = [" ".join(instruction.split()) for instruction in dockerfile_instructions(text)]
    start = next(i for i, instruction in enumerate(instructions) if re.fullmatch(rf"FROM \S+ AS {re.escape(stage)}", instruction, re.I))
    end = next((i for i in range(start + 1, len(instructions)) if instructions[i].upper().startswith("FROM ")), len(instructions))
    return instructions[start + 1 : end]


UPGRADE = "RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*"


def test_the_shipped_images_take_the_distributions_security_updates_and_run_unprivileged():
    # The first scan of the images on the newest bases (2026-12-03) still failed on fixable findings in the base images'
    # own packages, which their maintainers had not yet rebuilt with: libzstd1 in python:3.12-slim, libbrotli1 and
    # sixty more in nginx-unprivileged's trixie image. Each build brings them to the distribution's security updates.
    backend = (ROOT / "backend" / "Dockerfile").read_text()
    frontend = (ROOT / "frontend" / "Dockerfile").read_text()
    assert UPGRADE in stage_instructions(backend, "base")
    api = stage_instructions(backend, "production")
    assert [i for i in api if i.upper().startswith("USER ")][-1] == "USER 1000:1000"
    web = stage_instructions(frontend, "production")
    users = [i for i in web if i.upper().startswith("USER ")]
    assert users == ["USER root", "USER 101:101"]
    assert web.index("USER root") < web.index(UPGRADE) < web.index("USER 101:101")
