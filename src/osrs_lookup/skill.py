"""The companion skill: print the canonical text, or check a placed copy against it.

The repository file ``skills/osrs-wiki-lookup/SKILL.md`` is the single source. The build maps
that copy into the package, so every install carries it. A placed copy is never written to:
the check is report-only, and the exit code says whether the copies agree.
"""

import difflib
import re
from importlib import resources
from pathlib import Path

from pydantic import BaseModel

from osrs_lookup.errors import UsageError

# The skill file, as its path parts inside the package and relative to the repository root.
SKILL_PARTS = ("skills", "osrs-wiki-lookup", "SKILL.md")
SKILL_RELPATH = Path(*SKILL_PARTS)

DIFFERENCE_LIMIT = 5


class SkillCheck(BaseModel):
    """The comparison of a placed skill copy with the canonical text."""

    identical: bool
    package_version: str | None
    placed_version: str | None
    relation: str
    differences: list[str]


def _bundled_skill():
    """The skill file bundled inside the installed package, if this install carries one."""
    return resources.files("osrs_lookup").joinpath(*SKILL_PARTS)


def _checkout_skill() -> Path | None:
    """The repository copy, for an install made from a checkout (editable ones included)."""
    path = Path(__file__).resolve().parents[2] / SKILL_RELPATH
    return path if path.exists() else None


def skill_path() -> Path:
    """The canonical file in this install: the bundled copy, else the repository copy.

    The build maps the repository file into the package, so an install from a wheel reads the
    bundled copy and needs no checkout. An install made from a checkout reads the repository
    file instead.
    """
    bundled = _bundled_skill()
    if isinstance(bundled, Path) and bundled.is_file():
        return bundled
    checkout = _checkout_skill()
    if checkout is not None:
        return checkout
    raise UsageError(f"the skill file cannot be found in this install: {SKILL_RELPATH.as_posix()}")


def canonical_skill_bytes() -> bytes:
    """The canonical skill text, exactly as the canonical file holds it."""
    try:
        bundled = _bundled_skill()
        if bundled.is_file():
            return bundled.read_bytes()
        checkout = _checkout_skill()
        if checkout is not None:
            return checkout.read_bytes()
    except OSError as exc:
        raise UsageError(f"the skill file cannot be read: {exc}") from exc
    raise UsageError(f"the skill file cannot be found in this install: {SKILL_RELPATH.as_posix()}")


def _normalize(raw: bytes) -> str:
    """Decode and drop line-ending noise, so CRLF and LF copies compare equal."""
    return raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


# The frontmatter's version key, here under ``metadata`` and so indented.
_VERSION = re.compile(r'^[ \t]*version:\s*["\']?([^"\'\s]+)["\']?\s*$', re.MULTILINE)


def stated_version(text: str) -> str | None:
    """The version the skill frontmatter states, or None when it is missing or malformed."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    end = next((i for i, line in enumerate(lines[1:], start=1) if line.strip() == "---"), None)
    if end is None:
        return None
    match = _VERSION.search("\n".join(lines[1:end]))
    return match.group(1) if match else None


def _ordered(version: str) -> tuple[int, ...] | None:
    try:
        return tuple(int(part) for part in version.split("."))
    except ValueError:
        return None


def _relation(placed: str | None, package: str | None) -> str:
    """Which copy states the newer version: older, newer, or simply different."""
    if placed is None or package is None:
        return "different"
    if placed == package:
        return "same"
    left, right = _ordered(placed), _ordered(package)
    if left is None or right is None or len(left) != len(right):
        return "different"
    return "older" if left < right else "newer"


def _differences(placed_lines: list[str], package_lines: list[str]) -> list[str]:
    """The first differing lines, as placed versus package, plus one summary note."""
    notes: list[str] = []
    matcher = difflib.SequenceMatcher(None, placed_lines, package_lines)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        placed = " ".join(placed_lines[i1:i2]) or "(absent)"
        package = " ".join(package_lines[j1:j2]) or "(absent)"
        numbers = f"placed line {i1 + 1} / package line {j1 + 1}"
        notes.append(f"{numbers}: {placed!r} versus {package!r}")
    more = len(notes) - DIFFERENCE_LIMIT
    if more > 0:
        notes = notes[:DIFFERENCE_LIMIT] + [f"and {more} more differences"]
    return notes


def compare(placed_raw: bytes, canonical_raw: bytes | None = None) -> SkillCheck:
    """Compare a placed copy with the canonical skill text, ignoring line endings."""
    canonical_raw = canonical_skill_bytes() if canonical_raw is None else canonical_raw
    placed_text = _normalize(placed_raw)
    canonical_text = _normalize(canonical_raw)
    package_version = stated_version(canonical_text)
    placed_version = stated_version(placed_text)
    if placed_text == canonical_text:
        return SkillCheck(
            identical=True,
            package_version=package_version,
            placed_version=placed_version,
            relation="same",
            differences=[],
        )
    relation = _relation(placed_version, package_version)
    differences = _differences(placed_text.splitlines(), canonical_text.splitlines())
    return SkillCheck(
        identical=False,
        package_version=package_version,
        placed_version=placed_version,
        relation=relation,
        differences=differences,
    )


def summarize(check: SkillCheck) -> str:
    """A short readable verdict for a placed copy in text mode."""
    package = check.package_version or "unknown"
    placed = check.placed_version or "unknown"
    if check.identical:
        return f"The placed skill matches the package ({package})."
    if check.relation == "older":
        return f"The placed skill ({placed}) is older than the package ({package})."
    if check.relation == "newer":
        return f"The placed skill ({placed}) is newer than the package ({package})."
    return f"The placed skill ({placed}) and the package ({package}) differ; versions say no more."
