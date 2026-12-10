"""The repository carries nothing private-shaped.

These checks are the automated half of the rule that the package and its docs are
publishable from the first commit. Contact details, local paths and personal host
details belong in machine-local configuration, never in tracked files.
"""

import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]

SCANNED: list[Path] = [
    REPO / "src",
    REPO / "docs",
    REPO / "skills",
    REPO / "tests",
    REPO / ".github",
    REPO / "README.md",
    REPO / "AGENTS.md",
    REPO / "pyproject.toml",
    REPO / ".pre-commit-config.yaml",
    REPO / ".gitignore",
]

# This file quotes the patterns and names it enforces, so it cannot also be scanned for them.
RULES_FILE = Path(__file__).resolve()

SUFFIXES = {".py", ".md", ".toml", ".json", ".yml", ".yaml", ".txt"}

# Addresses may appear only on reserved example domains. The last label must be letters, so
# a version tag pinned after a repository URL (`package@v0.1.0`) is a reference, not an address.
EMAIL = re.compile(r"[\w.+-]+@([\w-]+\.)+[A-Za-z]{2,}")
EXAMPLE_DOMAINS = ("example.com", "example.org", "example.net", "example.invalid")

# URL userinfo (scheme://user:pass@host) is transport test data, not a contact address.
URL_USERINFO = re.compile(r"://[^/@\s]+@")

# A drive letter followed by a path separator, in either slash style. Percent-style
# environment folders such as %APPDATA% do not match.
WINDOWS_ABSOLUTE = re.compile(r"(?<![\w%])[A-Za-z]:[\\/]")

# Host-specific home directories and the WSL mount of a Windows drive.
POSIX_PERSONAL = re.compile(r"/home/[\w.-]+/|/mnt/[a-z]/|/Users/[\w.-]+/|/root/")

# Agent and tooling harness names: identity strings are configuration, so a tracked file
# never names the harness the tool runs under. "cursor" is a database handle in this
# codebase, so for that one only the brand spelling counts. A generic public-tool command
# (the "openclaw skills" subcommand, which any user of that tool may run) is not identity
# information and is allowed; what stays banned is a reference to the author's own setup.
HARNESS_NAME = re.compile(
    r"\b(openclaw|antigravity|claude|copilot|windsurf|chatgpt|gemini|codex|aider)\b",
    re.IGNORECASE,
)
HARNESS_BRAND = re.compile(r"\bCursor\b")
GENERIC_TOOL_COMMAND = re.compile(r"openclaw skills", re.IGNORECASE)


def harness_name(line: str) -> bool:
    generic = GENERIC_TOOL_COMMAND.sub("", line)
    return bool(HARNESS_NAME.search(generic) or HARNESS_BRAND.search(generic))


def scanned_files() -> list[Path]:
    files: list[Path] = []
    for root in SCANNED:
        if root.is_file():
            if root != RULES_FILE:
                files.append(root)
            continue
        files.extend(
            p
            for p in root.rglob("*")
            if p.is_file() and p.suffix in SUFFIXES and p.resolve() != RULES_FILE
        )
    return files


def non_example_email(line: str) -> bool:
    for match in EMAIL.finditer(URL_USERINFO.sub("://", line)):
        domain = match.group(0).split("@", 1)[1].lower()
        if not any(domain == d or domain.endswith("." + d) for d in EXAMPLE_DOMAINS):
            return True
    return False


def test_source_tree_exists() -> None:
    assert scanned_files(), "nothing to scan: the scanned paths are missing"


def test_a_tag_pinned_install_url_is_not_an_address() -> None:
    """A version pin after a repository URL is a reference; a real address still fails."""
    line = "uv tool install git+https://github.com/600ms/osrs-lookup@v0.1.0"
    assert not non_example_email(line)
    assert non_example_email("Contact: someone@personal-domain.net")


@pytest.mark.parametrize(
    "rule",
    [
        pytest.param(non_example_email, id="no-address-outside-example-domains"),
        pytest.param(
            lambda line: bool(WINDOWS_ABSOLUTE.search(line)), id="no-absolute-windows-path"
        ),
        pytest.param(lambda line: bool(POSIX_PERSONAL.search(line)), id="no-personal-posix-path"),
        pytest.param(harness_name, id="no-harness-name"),
        pytest.param(lambda line: "\u2014" in line, id="no-em-dash"),
    ],
)
def test_tracked_files_carry_nothing_private(rule) -> None:
    offenders = [
        f"{path.relative_to(REPO).as_posix()}:{number}: {line.strip()}"
        for path in scanned_files()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if rule(line)
    ]
    assert offenders == [], "private detail found in tracked files:\n" + "\n".join(offenders)


def test_package_source_has_no_address_at_all() -> None:
    """A contact address must come from configuration, so the package never contains one."""
    offenders = [
        f"{path.relative_to(REPO).as_posix()}:{number}"
        for path in (REPO / "src").rglob("*.py")
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if EMAIL.search(line)
    ]
    assert offenders == [], "address literal found in package source"


def _frontmatter(text: str) -> str:
    """The YAML between column-one ``---`` delimiter lines; both must be present.

    Substring splitting cuts a quoted description containing ``---``. Stripping the line
    first also counts an indented ``---`` inside a block scalar, which cuts a description
    short and lets an unclosed header pass. A ``---`` line at column one is a real YAML
    document boundary; anywhere else it is content.
    """
    lines = text.splitlines()
    assert lines and lines[0].rstrip() == "---", "no opening --- delimiter line"
    for index in range(1, len(lines)):
        if lines[index].rstrip() == "---":
            return "\n".join(lines[1:index])
    raise AssertionError("the frontmatter is never closed with a --- delimiter line")


def test_frontmatter_delimiters_match_as_whole_lines() -> None:
    body = _frontmatter('---\ndescription: "marks like a --- b"\nversion: "0.1.0"\n---\nbody\n')
    assert "marks like a --- b" in body


def test_a_frontmatter_header_with_no_closing_delimiter_is_rejected() -> None:
    with pytest.raises(AssertionError):
        _frontmatter("---\ndescription: look up prices and pages\n")


def test_an_indented_dash_line_inside_a_block_scalar_is_not_a_delimiter() -> None:
    text = '---\ndescription: >\n  ranges like\n   ---\n  and beyond\nversion: "0.1.0"\n---\nbody\n'
    body = _frontmatter(text)
    assert "and beyond" in body, "the description must not be cut at an indented ---"
    assert 'version: "0.1.0"' in body


def test_an_unclosed_header_is_rejected_even_with_an_indented_dash_line() -> None:
    text = "---\ndescription: >\n  ranges like\n   ---\n  and beyond\n"
    with pytest.raises(AssertionError):
        _frontmatter(text)


def test_skill_frontmatter_is_strict_yaml() -> None:
    """Strict YAML, so the unquoted-colon form fails here before it reaches a skill installer."""
    for path in sorted((REPO / "skills").glob("*/SKILL.md")):
        text = path.read_text(encoding="utf-8")
        frontmatter = yaml.safe_load(_frontmatter(text))
        assert isinstance(frontmatter, dict), f"{path} frontmatter is not a mapping"
        assert frontmatter.get("description"), f"{path} frontmatter carries no description"


def test_an_unquoted_colon_in_a_description_fails_the_strict_parse() -> None:
    with pytest.raises(yaml.YAMLError):
        yaml.safe_load("description: look up data: prices and pages\n")


def test_skill_version_matches_package_version() -> None:
    """The skill names the package version it was written against; drift is a release defect."""
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    skill = (REPO / "skills" / "osrs-wiki-lookup" / "SKILL.md").read_text(encoding="utf-8")
    frontmatter = _frontmatter(skill)
    assert f'version: "{pyproject["project"]["version"]}"' in frontmatter


# --- Commit messages ---
#
# A commit message is a publishable surface that cannot be edited once it ships, so it gets
# the tracked-file rules plus the working-note shorthand that only ever belongs in private
# logs. Documentation names the product's real paths and platforms; a message speaks of
# "the user config file" instead.

# A home-relative path of any shape. The documentation must name the product's real paths;
# a message has no reason to.
TILDE_PATH = re.compile(r"(?<![\w])~[/\\]")

# Machine names, which identify the machine they name.
OWNER_HOST = re.compile(r"\bdesktop-[a-z0-9-]+\b", re.IGNORECASE)

# Shorthand for one particular build or machine of an operating system, and references to
# wherever a command happened to run.
HOST_SHORTHAND = re.compile(
    r"\b(wsl\d*|windows-side|this (host|machine|box)|my (host|machine|box))\b", re.IGNORECASE
)

# Working-note vocabulary: internal test campaigns and their numbered entries, internal
# project names, and internal tooling names.
INTERNAL_VOCAB = re.compile(
    r"\b(dogfood\w*|checkpoint|exposure review|ferrous[- ]few"
    r"|(friction|deviation|finding|follow-?up|audit)\s*#?\s*\d+"
    r"|sm-(save|recall|resume|maintain|stash))\b",
    re.IGNORECASE,
)
INTERNAL_CODENAME = re.compile(r"\bShared Memory\b")

MESSAGE_RULES: list[tuple[str, Callable[[str], bool]]] = [
    ("contact address", non_example_email),
    ("windows path", lambda line: bool(WINDOWS_ABSOLUTE.search(line))),
    ("personal path", lambda line: bool(POSIX_PERSONAL.search(line) or TILDE_PATH.search(line))),
    ("host name", lambda line: bool(OWNER_HOST.search(line))),
    ("harness name", harness_name),
    ("host shorthand", lambda line: bool(HOST_SHORTHAND.search(line))),
    (
        "internal vocabulary",
        lambda line: bool(INTERNAL_VOCAB.search(line) or INTERNAL_CODENAME.search(line)),
    ),
    # One style rule joins the private markers: the em-dash is the plainest mark of text a
    # language model wrote, so repository text and commit messages use ordinary punctuation.
    ("writing style", lambda line: "\u2014" in line),
]


def message_violations(message: str) -> list[str]:
    """Private markers in a commit message: one entry per offending line and rule."""
    return [
        f"message line {number} ({label}): {line.strip()}"
        for number, line in enumerate(message.splitlines(), start=1)
        for label, rule in MESSAGE_RULES
        if rule(line)
    ]


@pytest.mark.parametrize(
    "message,label",
    [
        pytest.param("fix(config): read ~/.config/osrs-lookup/config.toml first", "personal path"),
        pytest.param("chore: move the database out of C:\\Users\\dev\\cache.db", "windows path"),
        pytest.param("chore: clear /home/dev/.cache leftovers", "personal path"),
        pytest.param("test: rerun the suite on DESKTOP-ABC123", "host name"),
        pytest.param("test: check the output with the codex runner", "harness name"),
        pytest.param("docs: verification ran on WSL only", "host shorthand"),
        pytest.param(
            "test: dogfooding notes number findings like friction 2", "internal vocabulary"
        ),
        pytest.param("chore: file this in the Shared Memory vault", "internal vocabulary"),
        pytest.param(
            "chore: reach the maintainer at person@personal-domain.net", "contact address"
        ),
        pytest.param("fix: the cache \u2014 and the limiter", "writing style"),
    ],
)
def test_a_commit_message_with_a_private_marker_is_caught(message: str, label: str) -> None:
    """Each known private marker fails the message rules; a weakened denylist turns this red."""
    violations = message_violations(message)
    assert any(f"({label})" in violation for violation in violations), (
        f"no {label} rule caught {message!r}; got {violations}"
    )


@pytest.mark.parametrize(
    "message",
    [
        pytest.param("feat(prices): suggest names for misses on the mapping endpoint too"),
        pytest.param(
            "Merge pull request #12 from 600ms/feat/phase-2-release\n\n"
            "Phase 2 release: license, packaged skill, CI and public docs"
        ),
        pytest.param("fix: serve the skill text from the built package"),
    ],
)
def test_a_commit_message_in_plain_repository_language_passes(message: str) -> None:
    """Ordinary history, including a generated merge message, must not trip the rules."""
    assert message_violations(message) == []


def test_the_generic_skill_installer_command_is_allowed() -> None:
    """A command any user of a public tool can run passes; the author's own setup does not."""
    assert not harness_name("install the skill with `openclaw skills install 600ms/osrs-lookup`")
    assert harness_name("checked by hand in the OpenClaw workspace before publishing")


def _git(repo: Path, *args: str) -> str | None:
    try:
        return subprocess.run(
            ["git", *args], cwd=repo, capture_output=True, text=True, check=True
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None


def _commit_messages(repo: Path, revision_range: str) -> list[tuple[str, str]] | None:
    """Full hash and message per commit in the range, or None when git cannot answer."""
    log = _git(repo, "log", "--format=%H%x1f%B%x1e", revision_range)
    if log is None:
        return None
    records: list[tuple[str, str]] = []
    for record in log.split("\x1e"):
        record = record.strip("\n")
        if not record.strip():
            continue
        sha, _, message = record.partition("\x1f")
        records.append((sha.strip(), message))
    return records


def scanned_commit_messages(repo: Path = REPO) -> list[tuple[str, str]] | None:
    """Every commit message a change carries, or None when git history is unavailable.

    A pull request run checks out a generated merge commit whose message describes
    nothing in the change, so the scan reaches the branch commits under it. A push
    publishes its range in the environment. Anything else scans the tip commit, which is
    all a pre-commit run can see (it runs before the new message exists); the commit-msg
    hook covers that boundary.
    """
    parents = _git(repo, "rev-list", "--parents", "-n", "1", "HEAD")
    if parents:
        parts = parents.split()
        if len(parts) == 3:
            merged = _commit_messages(repo, f"{parts[1]}..HEAD")
            if merged is not None:
                return merged
    before = os.environ.get("GITHUB_BEFORE", "")
    if before and set(before) != {"0"}:
        pushed = _commit_messages(repo, f"{before}..HEAD")
        if pushed is not None:
            return pushed
    return _commit_messages(repo, "-1")


def _git_repo_with_a_branch_commit(tmp_path: Path, branch_message: str) -> Path:
    """A tiny history: a clean base commit, one branch commit, then a generated merge tip."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git = [
        "git",
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "-c",
        "commit.gpgsign=false",
    ]

    def run(*args: str) -> None:
        subprocess.run([*git, *args], cwd=repo, check=True, capture_output=True)

    run("init", "-b", "main")
    (repo / "file.txt").write_text("base\n", encoding="utf-8")
    run("add", "file.txt")
    run("commit", "-m", "chore: start the base")
    run("switch", "-c", "feature")
    (repo / "file.txt").write_text("feature\n", encoding="utf-8")
    run("add", "file.txt")
    run("commit", "-m", branch_message)
    run("switch", "main")
    run("merge", "--no-ff", "-m", "Merge branch 'feature'", "feature")
    return repo


def test_every_commit_of_a_change_is_scanned_not_only_the_tip(tmp_path: Path) -> None:
    """A generated merge tip describes nothing in the change, so a tip-only scan passes a
    leaky branch commit. The scan must reach every commit the change carries."""
    leaky = "fix: read ~/.config/tool/config.toml first"
    repo = _git_repo_with_a_branch_commit(tmp_path, leaky)
    scanned = scanned_commit_messages(repo=repo)
    assert scanned is not None, "git history is present, so messages must be scanned"
    assert any(message_violations(message) for _, message in scanned), (
        "the branch commit message was never scanned"
    )


def test_a_change_in_plain_language_stays_clean_end_to_end(tmp_path: Path) -> None:
    clean = "fix: serve the skill text from the built package"
    repo = _git_repo_with_a_branch_commit(tmp_path, clean)
    scanned = scanned_commit_messages(repo=repo)
    messages = [message for _, message in scanned or []]
    assert clean in messages, "the branch commit message must be part of the scan"


def test_the_message_file_hook_ignores_editor_comment_lines(tmp_path: Path) -> None:
    """An editor session leaves `#` status lines and, with `-v`, a diff past the scissors.
    Those lines are git's, not the author's words, and the diff can carry local paths."""
    message_file = tmp_path / "COMMIT_EDITMSG"
    message_file.write_text(
        "fix: serve the skill text from the built package\n"
        "\n"
        "# Please enter the commit message for your changes.\n"
        "# On branch feat/phase-2-release\n"
        "# Untracked files:\n"
        "#\t.openclaw/\n"
        "# ------------------------ >8 ------------------------\n"
        "diff --git a/x b/x\n"
        "-INSTALL_PYTHON=/home/dev/example/bin/python\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, str(RULES_FILE), "--message-file", str(message_file)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_message_file_hook_still_catches_a_leaky_message(tmp_path: Path) -> None:
    message_file = tmp_path / "COMMIT_EDITMSG"
    message_file.write_text("fix: verification ran on WSL only\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(RULES_FILE), "--message-file", str(message_file)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "host shorthand" in result.stdout


def test_the_pushed_range_is_read_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Continuous integration passes the pushed range in GITHUB_BEFORE; the scan follows
    it rather than falling back to the tip."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git = [
        "git",
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "-c",
        "commit.gpgsign=false",
    ]

    def run(*args: str) -> str:
        done = subprocess.run([*git, *args], cwd=repo, check=True, capture_output=True, text=True)
        return done.stdout

    run("init", "-b", "main")
    (repo / "file.txt").write_text("one\n", encoding="utf-8")
    run("add", "file.txt")
    run("commit", "-m", "chore: start the base")
    first = run("rev-parse", "HEAD").strip()
    (repo / "file.txt").write_text("two\n", encoding="utf-8")
    run("add", "file.txt")
    run("commit", "-m", "fix: serve the skill text from the built package")
    monkeypatch.setenv("GITHUB_BEFORE", first)
    messages = [message.strip() for _, message in scanned_commit_messages(repo=repo) or []]
    assert messages == ["fix: serve the skill text from the built package"]


def test_scanned_commit_messages_carry_nothing_private() -> None:
    """Every message this change carries is scanned at hook runs and in continuous integration."""
    scanned = scanned_commit_messages()
    if scanned is None:
        pytest.skip("this checkout has no git history to scan")
    offenders = [
        f"{sha[:12]}:\n" + "\n".join(violations)
        for sha, message in scanned
        for violations in [message_violations(message)]
        if violations
    ]
    assert offenders == [], (
        "private detail found in commit messages:\n"
        + "\n".join(offenders)
        + "\nRewrite the message (for example an interactive rebase reword) before adding to it."
    )


def _cleaned_message(raw: str) -> str:
    """The message as git will commit it: editor comment lines dropped, nothing past the
    scissors line. With `commit -v` the diff below the scissors can carry local paths that
    are tool output, not the author's words."""
    kept: list[str] = []
    for line in raw.splitlines():
        if line.startswith("# ------------------------ >8 ------------------------"):
            break
        if line.startswith("#"):
            continue
        kept.append(line)
    return "\n".join(kept)


if __name__ == "__main__":
    # commit-msg hook entry: scan the message file the hook is given and report violations.
    if len(sys.argv) == 3 and sys.argv[1] == "--message-file":
        raw = Path(sys.argv[2]).read_text(encoding="utf-8")
        problems = message_violations(_cleaned_message(raw))
        if problems:
            print("private detail found in the commit message:\n" + "\n".join(problems))
            raise SystemExit(1)
        raise SystemExit(0)
    raise SystemExit("usage: python tests/test_repo_hygiene.py --message-file <path>")
