"""The skill command: byte-exact printing, report-only checking, and no side effects.

Every test runs without a configured contact and without a user config file, and with the
gateway unreachable, because neither form of the command may build a Gateway or write a file.
"""

import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from osrs_lookup import skill as skill_module
from osrs_lookup.cli import app
from osrs_lookup.models import Envelope

REPO = Path(__file__).resolve().parents[1]
CANONICAL = REPO / "skills" / "osrs-wiki-lookup" / "SKILL.md"

DOC_TEST_COMMANDS = ("prices", "search", "category", "page", "bucket", "cache", "mcp")


@pytest.fixture
def clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No OSRS_LOOKUP_ variable; every OS's config and cache homes point into the test's
    space; the gateway is unreachable."""
    for key in list(os.environ):
        if key.upper().startswith("OSRS_LOOKUP_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    (tmp_path / "appdata").mkdir()
    (tmp_path / "localappdata").mkdir()
    (tmp_path / "xdg-config").mkdir()
    (tmp_path / "xdg-cache").mkdir()

    def build(settings: object):
        raise AssertionError("the skill commands must not build a gateway")

    monkeypatch.setattr("osrs_lookup.cli.Gateway", build)
    return tmp_path


def invoke(*args: str) -> object:
    return CliRunner().invoke(app, list(args), catch_exceptions=False)


def envelope_of(result) -> Envelope:
    return Envelope.model_validate_json(result.stdout.strip())


def place(
    tmp_path: Path, replacements: dict[str, str] | None = None, name: str = "SKILL.md"
) -> Path:
    """Copy the canonical skill, optionally replacing exact substrings."""
    text = CANONICAL.read_text(encoding="utf-8")
    for old, new in (replacements or {}).items():
        assert old in text, f"the skill text no longer holds {old!r}"
        text = text.replace(old, new)
    path = tmp_path / "placed" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    return path


def snapshot(root: Path) -> dict[str, bytes | None]:
    return {
        str(path.relative_to(root)): path.read_bytes() if path.is_file() else None
        for path in sorted(root.rglob("*"))
        if path != root
    }


# -- skill -------------------------------------------------------------------------


def test_skill_prints_the_file_byte_for_byte(tmp_path: Path) -> None:
    """Subprocess: the whole environment is the developer's, minus contacts and config homes."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("OSRS_LOOKUP_")
    }
    appdata = tmp_path / "appdata"
    localappdata = tmp_path / "localappdata"
    appdata.mkdir()
    localappdata.mkdir()
    env["APPDATA"] = str(appdata)
    env["LOCALAPPDATA"] = str(localappdata)
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg-config")
    env["XDG_CACHE_HOME"] = str(tmp_path / "xdg-cache")
    result = subprocess.run(
        [sys.executable, "-c", "from osrs_lookup.cli import app; app()", "skill"],
        capture_output=True,
        env=env,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0
    assert result.stderr == b""
    assert result.stdout == CANONICAL.read_bytes()


def test_skill_prints_no_extra_newline_in_process(clean: Path) -> None:
    result = invoke("skill")
    assert result.exit_code == 0
    assert result.stdout_bytes == CANONICAL.read_bytes()
    assert result.stderr == ""


def test_skill_resolves_the_repository_file() -> None:
    assert skill_module.skill_path() == CANONICAL
    assert skill_module.canonical_skill_bytes() == CANONICAL.read_bytes()


# -- skill --check -----------------------------------------------------------------


def test_check_identical_exits_0(clean: Path) -> None:
    placed = place(clean)
    result = invoke("skill", "--check", str(placed), "--json")
    assert result.exit_code == 0
    envelope = envelope_of(result)
    assert envelope.ok is True
    assert envelope.data["identical"] is True
    assert envelope.data["relation"] == "same"
    assert envelope.data["differences"] == []


def test_check_body_difference_exits_2(clean: Path) -> None:
    placed = place(clean, {"Local sources first": "Somewhere else first"})
    result = invoke("skill", "--check", str(placed), "--json")
    assert result.exit_code == 2
    envelope = envelope_of(result)
    assert envelope.ok is True
    assert envelope.data["identical"] is False
    assert envelope.data["package_version"] == envelope.data["placed_version"]
    assert envelope.data["differences"], "a difference must be reported"
    assert any("versus" in difference for difference in envelope.data["differences"])

    text = invoke("skill", "--check", str(placed))
    assert text.exit_code == 2
    assert "differ" in text.stdout
    assert "Local sources first" in text.stdout


def test_check_older_placed_copy_exits_2(clean: Path) -> None:
    from osrs_lookup import __version__ as package_version

    placed = place(clean, {f'version: "{package_version}"': 'version: "0.0.0"'})
    result = invoke("skill", "--check", str(placed), "--json")
    assert result.exit_code == 2
    data = envelope_of(result).data
    assert data["identical"] is False
    assert data["relation"] == "older"
    assert data["package_version"] == package_version
    assert data["placed_version"] == "0.0.0"

    text = invoke("skill", "--check", str(placed))
    assert text.exit_code == 2
    assert "older" in text.stdout


def test_check_newer_placed_copy_exits_2(clean: Path) -> None:
    from osrs_lookup import __version__ as package_version

    placed = place(clean, {f'version: "{package_version}"': 'version: "99.0.0"'})
    text = invoke("skill", "--check", str(placed))
    assert text.exit_code == 2
    assert "newer" in text.stdout


def test_check_line_endings_only_is_identical(clean: Path) -> None:
    text = CANONICAL.read_text(encoding="utf-8")
    path = clean / "placed" / "crlf.md"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
    result = invoke("skill", "--check", str(path), "--json")
    assert result.exit_code == 0
    assert envelope_of(result).data["identical"] is True


def test_check_missing_file_is_a_usage_error(clean: Path) -> None:
    result = invoke("skill", "--check", str(clean / "placed" / "absent.md"), "--json")
    assert result.exit_code == 2
    envelope = envelope_of(result)
    assert envelope.ok is False
    assert envelope.error is not None
    assert envelope.error.code == "usage_error"

    text = invoke("skill", "--check", str(clean / "placed" / "absent.md"))
    assert text.exit_code == 2
    assert "usage_error" in text.stderr


# -- nothing is written, and no contact is needed ----------------------------------


@pytest.mark.parametrize("args", [("skill",), ("skill", "--check", "{placed}", "--json")])
def test_neither_command_writes_a_file(clean: Path, args: tuple[str, ...]) -> None:
    placed = place(clean)
    watched = [
        clean,
        Path(os.environ["APPDATA"]),
        Path(os.environ["LOCALAPPDATA"]),
        Path(os.environ["XDG_CONFIG_HOME"]),
        Path(os.environ["XDG_CACHE_HOME"]),
    ]
    before = {root: snapshot(root) for root in watched}
    result = invoke(*[arg.replace("{placed}", str(placed)) for arg in args])
    assert result.exit_code in (0, 2)
    after = {root: snapshot(root) for root in watched}
    assert after == before


def test_neither_command_needs_a_contact(clean: Path) -> None:
    placed = place(clean)
    assert invoke("skill").exit_code == 0
    assert invoke("skill", "--check", str(placed), "--json").exit_code == 0


# -- the skill documents the command surface ---------------------------------------


def test_skill_documents_the_commands() -> None:
    """The commands the skill teaches must exist; here, the reverse check: they must be taught."""
    text = CANONICAL.read_text(encoding="utf-8")
    missing = [name for name in DOC_TEST_COMMANDS if f"osrs-lookup {name}" not in text]
    assert missing == [], "commands absent from the skill: " + ", ".join(missing)


# -- an install from a built wheel ------------------------------------------------------


def test_an_install_from_a_built_wheel_carries_the_skill(tmp_path: Path) -> None:
    """Build a wheel, install it away from the checkout, and the skill still prints and checks.

    The installed package has no repository to fall back on, so this proves the built
    distribution carries the skill text and states the package version. The commands run
    through the installed console script, which proves the entry point works too.
    """
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is needed to build and install the wheel")
    dist = tmp_path / "dist"
    build = subprocess.run(
        [uv, "build", "--wheel", "--out-dir", str(dist)],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert build.returncode == 0, build.stderr
    wheels = sorted(dist.glob("*.whl"))
    assert len(wheels) == 1, f"expected one wheel in {dist}"

    venv = tmp_path / "venv"
    made = subprocess.run([uv, "venv", str(venv)], capture_output=True, text=True, timeout=300)
    assert made.returncode == 0, made.stderr
    scripts = venv / ("Scripts" if os.name == "nt" else "bin")
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    cli = scripts / ("osrs-lookup.exe" if os.name == "nt" else "osrs-lookup")
    installed = subprocess.run(
        [uv, "pip", "install", "--python", str(python), str(wheels[0])],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert installed.returncode == 0, installed.stderr

    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("OSRS_LOOKUP_")
    }
    for name in ("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
        home = tmp_path / name.lower()
        home.mkdir()
        env[name] = str(home)

    def run(*args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [str(cli), *args],
            capture_output=True,
            cwd=tmp_path,  # outside the checkout, so nothing local can be read
            env=env,
            timeout=300,
        )

    printed = run("skill")
    assert printed.returncode == 0, printed.stderr
    assert printed.stderr == b""
    assert printed.stdout == CANONICAL.read_bytes()

    frontmatter = printed.stdout.decode("utf-8").split("---", 2)[1]
    metadata = frontmatter.split("\nmetadata:\n", 1)[1].splitlines()
    assert '  source: "https://github.com/600ms/osrs-lookup"' in metadata
    stated = skill_module.stated_version(printed.stdout.decode("utf-8"))
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    assert stated == pyproject["project"]["version"], "skill version must match the package"

    placed = tmp_path / "placed" / "SKILL.md"
    placed.parent.mkdir()
    placed.write_bytes(printed.stdout)
    checked = run("skill", "--check", str(placed), "--json")
    assert checked.returncode == 0, checked.stderr
    data = Envelope.model_validate_json(checked.stdout.decode("utf-8").strip()).data
    assert data["identical"] is True
    assert data["package_version"] == data["placed_version"] == stated
