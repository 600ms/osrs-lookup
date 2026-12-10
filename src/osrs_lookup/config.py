import os
import re
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, replace
from importlib.metadata import PackageNotFoundError, metadata
from pathlib import Path

from osrs_lookup import __version__
from osrs_lookup.errors import ConfigError

ENV_PREFIX = "OSRS_LOOKUP_"

DEFAULT_MAX_REQUESTS = 20
DEFAULT_WINDOW_MINUTES = 15
DEFAULT_MIN_INTERVAL = 1.0
MIN_INTERVAL_FLOOR = 0.5

CONTACT_PLACEHOLDER = "<contact>"

# Default client strings are refused: they identify a library, not a person.
DEFAULT_LIBRARY_PREFIXES = (
    "python-requests",
    "python-urllib",
    "python-httpx",
    "requests",
    "httpx",
    "httpx2",
    "httpcore",
    "aiohttp",
    "undici",
    "node-fetch",
    "axios",
    "got",
    "curl",
    "wget",
    "go-http-client",
    "okhttp",
    "java",
    "mozilla",
)

PROJECT_URL_FALLBACK = "https://github.com/600ms/osrs-lookup"


@dataclass(frozen=True)
class Settings:
    """Every setting the gateway needs. Values come from the environment or the user config."""

    user_agent: str
    cache_path: Path
    max_requests: int = DEFAULT_MAX_REQUESTS
    window_minutes: int = DEFAULT_WINDOW_MINUTES
    session: str = "default"
    min_interval: float = DEFAULT_MIN_INTERVAL
    api_token: str | None = None

    @property
    def window_seconds(self) -> float:
        return self.window_minutes * 60.0

    def with_max_requests(self, value: int) -> "Settings":
        if value < 0:
            raise ConfigError("--max-requests must be 0 or greater")
        return replace(self, max_requests=value)


def is_windows(platform: str | None = None) -> bool:
    return (platform or sys.platform) == "win32"


def user_config_path(platform: str | None = None) -> Path:
    """The OS-local user config file. It is never beside the install and never in a repository."""
    if is_windows(platform):
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "osrs-lookup" / "config.toml"


def default_cache_path(platform: str | None = None) -> Path:
    if is_windows(platform):
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "osrs-lookup" / "cache.db"


def project_url() -> str:
    try:
        for value in metadata("osrs-lookup").get_all("Project-URL", []):
            name, _, url = value.partition(",")
            if name.strip().lower() == "homepage":
                return url.strip()
    except PackageNotFoundError:
        pass
    return PROJECT_URL_FALLBACK


def _token_part(value: str) -> str:
    """Contact and caller text cannot break the User-Agent format."""
    cleaned = "".join(ch for ch in value if ch not in "();<>\r\n")
    return cleaned.strip()


def assemble_user_agent(contact: str, caller_tag: str | None = None) -> str:
    agent = f"osrs-lookup/{__version__} ({project_url()}; Contact: {_token_part(contact)}"
    if caller_tag:
        agent += f"; caller: {_token_part(caller_tag)}"
    return agent + ")"


def validate_user_agent(agent: str) -> str:
    """Return the agent unchanged, or raise ConfigError explaining why it is refused."""
    stripped = agent.strip()
    if not stripped:
        raise ConfigError("the User-Agent is empty: set OSRS_LOOKUP_CONTACT")
    if CONTACT_PLACEHOLDER in stripped.lower() or "<your" in stripped.lower():
        raise ConfigError("the User-Agent still contains a placeholder contact")
    if "@" not in stripped and "contact" not in stripped.lower():
        raise ConfigError("the User-Agent must say how to reach you: set OSRS_LOOKUP_CONTACT")
    product = re.split(r"[(;]", stripped, maxsplit=1)[0].strip().lower()
    if any(product.startswith(prefix) for prefix in DEFAULT_LIBRARY_PREFIXES):
        raise ConfigError(
            f"the User-Agent is a default client string ({product!r}); set a real contact"
        )
    return stripped


def _read_user_config(path: Path) -> dict:
    try:
        with path.open("rb") as handle:
            document = tomllib.load(handle)
    except FileNotFoundError:
        return {}
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"the user config file {path} is not valid TOML: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"the user config file {path} cannot be read: {exc}") from exc
    values = {key: document.get(key) for key in ("contact", "caller_tag", "api_token")}
    for key, value in values.items():
        if value is not None and not isinstance(value, str):
            raise ConfigError(f"{key} in the user config file must be a string")
    return {key: value for key, value in values.items() if value}


def _env_int(environ: Mapping[str, str], name: str, default: int, minimum: int) -> int:
    raw = environ.get(ENV_PREFIX + name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{ENV_PREFIX}{name} must be a whole number") from exc
    if value < minimum:
        raise ConfigError(f"{ENV_PREFIX}{name} must be at least {minimum}")
    return value


def _env_float(environ: Mapping[str, str], name: str, default: float, floor: float) -> float:
    raw = environ.get(ENV_PREFIX + name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{ENV_PREFIX}{name} must be a number of seconds") from exc
    return max(value, floor)


def load_settings(
    environ: Mapping[str, str] | None = None,
    *,
    config_file: Path | None = None,
    platform: str | None = None,
) -> Settings:
    """Resolve settings. Precedence is environment, then user config, then fail closed.

    ``config_file`` and ``platform`` exist for tests and for callers with unusual layouts.
    """
    env = os.environ if environ is None else environ
    file_config = _read_user_config(config_file or user_config_path(platform))

    if env.get(ENV_PREFIX + "USER_AGENT", "").strip():
        user_agent = validate_user_agent(env[ENV_PREFIX + "USER_AGENT"])
    else:
        contact = (env.get(ENV_PREFIX + "CONTACT") or file_config.get("contact") or "").strip()
        if not contact:
            raise ConfigError(
                "no contact is configured: set OSRS_LOOKUP_CONTACT or the contact key in the "
                "user config file"
            )
        caller_tag = env.get(ENV_PREFIX + "CALLER_TAG") or file_config.get("caller_tag")
        user_agent = validate_user_agent(assemble_user_agent(contact, caller_tag))

    cache_override = env.get(ENV_PREFIX + "CACHE", "").strip()
    api_token = env.get(ENV_PREFIX + "API_TOKEN") or file_config.get("api_token") or None

    return Settings(
        user_agent=user_agent,
        cache_path=Path(cache_override) if cache_override else default_cache_path(platform),
        max_requests=_env_int(env, "MAX_REQUESTS", DEFAULT_MAX_REQUESTS, minimum=0),
        window_minutes=_env_int(env, "WINDOW_MINUTES", DEFAULT_WINDOW_MINUTES, minimum=1),
        session=env.get(ENV_PREFIX + "SESSION", "").strip() or "default",
        min_interval=_env_float(env, "MIN_INTERVAL", DEFAULT_MIN_INTERVAL, MIN_INTERVAL_FLOOR),
        api_token=api_token,
    )
