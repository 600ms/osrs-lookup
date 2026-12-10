"""Contact resolution and refusal: env, then user config, then fail closed."""

import pytest

from osrs_lookup import __version__
from osrs_lookup.config import (
    DEFAULT_MAX_REQUESTS,
    MIN_INTERVAL_FLOOR,
    Settings,
    assemble_user_agent,
    default_cache_path,
    load_settings,
    user_config_path,
    validate_user_agent,
)
from osrs_lookup.errors import EXIT_USAGE, ConfigError

CONTACT = "tester@example.com"


def test_assembled_user_agent_has_the_prescribed_format() -> None:
    agent = assemble_user_agent(CONTACT)
    assert (
        agent
        == f"osrs-lookup/{__version__} (https://github.com/600ms/osrs-lookup; Contact: {CONTACT})"
    )


def test_caller_tag_is_optional_and_appended() -> None:
    assert assemble_user_agent(CONTACT, "my-bot").endswith(f"; Contact: {CONTACT}; caller: my-bot)")


def test_contact_text_cannot_break_the_user_agent_format() -> None:
    agent = assemble_user_agent("a@example.com); Spoof: x", "bot) (fake")
    assert agent.count("(") == 1 and agent.count(")") == 1 and agent.count(";") == 2
    assert agent.endswith("Contact: a@example.com Spoof: x; caller: bot fake)")


def test_contact_from_user_config_file(tmp_path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('contact = "file@example.com"\ncaller_tag = "bot"\n', encoding="utf-8")
    settings = load_settings({}, config_file=config)
    assert "Contact: file@example.com" in settings.user_agent
    assert "caller: bot" in settings.user_agent


def test_environment_beats_user_config(tmp_path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('contact = "file@example.com"\n', encoding="utf-8")
    env = {"OSRS_LOOKUP_CONTACT": "env@example.com"}
    assert "Contact: env@example.com" in load_settings(env, config_file=config).user_agent


def test_user_agent_override_replaces_the_whole_string(tmp_path) -> None:
    env = {"OSRS_LOOKUP_USER_AGENT": "my-tool/1.0 (https://example.com; Contact: me@example.com)"}
    assert (
        load_settings(env, config_file=tmp_path / "none.toml").user_agent
        == env["OSRS_LOOKUP_USER_AGENT"]
    )


def test_fails_closed_with_no_contact_and_no_network(tmp_path) -> None:
    with pytest.raises(ConfigError) as excinfo:
        load_settings({}, config_file=tmp_path / "none.toml")
    assert excinfo.value.exit_code == EXIT_USAGE


def test_missing_user_config_file_is_a_normal_state(tmp_path) -> None:
    with pytest.raises(ConfigError, match="no contact"):
        load_settings({}, config_file=tmp_path / "absent.toml")
    assert load_settings(
        {"OSRS_LOOKUP_CONTACT": CONTACT}, config_file=tmp_path / "absent.toml"
    ).user_agent


@pytest.mark.parametrize(
    "agent",
    [
        "osrs-lookup/1.0 (<contact>)",
        "osrs-lookup/1.0 (Contact: <your-email>)",
        "python-requests/2.32.3",
        "python-urllib/3.11",
        "httpx/0.28.1",
        "httpx2/2.18.1",
        "aiohttp/3.9.1",
        "undici",
        "curl/8.5.0",
        "Wget/1.21",
        "Go-http-client/2.0",
        "okhttp/4.12",
        "Java/17",
        "Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/120 Safari/537.36",
    ],
)
def test_refuses_default_and_placeholder_user_agents(tmp_path, agent: str) -> None:
    with pytest.raises(ConfigError):
        validate_user_agent(agent)
    with pytest.raises(ConfigError):
        load_settings({"OSRS_LOOKUP_USER_AGENT": agent}, config_file=tmp_path / "none.toml")


@pytest.mark.parametrize("agent", ["", "   ", "\t\n"])
def test_refuses_an_empty_user_agent(agent: str) -> None:
    with pytest.raises(ConfigError, match="empty"):
        validate_user_agent(agent)


def test_refuses_a_user_agent_with_no_way_to_reach_the_owner() -> None:
    with pytest.raises(ConfigError, match="reach"):
        validate_user_agent("osrs-lookup/1.0 (https://example.com)")


def test_invalid_toml_is_a_config_error(tmp_path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("contact = ", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid TOML"):
        load_settings({}, config_file=config)


def test_non_string_config_value_is_a_config_error(tmp_path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("contact = 42\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="must be a string"):
        load_settings({}, config_file=config)


def test_numeric_knob_errors_are_config_errors(tmp_path) -> None:
    with pytest.raises(ConfigError, match="MAX_REQUESTS"):
        load_settings({"OSRS_LOOKUP_CONTACT": CONTACT, "OSRS_LOOKUP_MAX_REQUESTS": "two"})
    with pytest.raises(ConfigError, match="MAX_REQUESTS"):
        load_settings({"OSRS_LOOKUP_CONTACT": CONTACT, "OSRS_LOOKUP_MAX_REQUESTS": "-1"})
    with pytest.raises(ConfigError, match="WINDOW_MINUTES"):
        load_settings({"OSRS_LOOKUP_CONTACT": CONTACT, "OSRS_LOOKUP_WINDOW_MINUTES": "0"})


def test_min_interval_never_drops_below_the_floor(tmp_path) -> None:
    env = {"OSRS_LOOKUP_CONTACT": CONTACT, "OSRS_LOOKUP_MIN_INTERVAL": "0.1"}
    assert load_settings(env, config_file=tmp_path / "none.toml").min_interval == MIN_INTERVAL_FLOOR


def test_other_knobs_and_overrides(tmp_path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('contact = "a@example.com"\napi_token = "secret-token"\n', encoding="utf-8")
    env = {
        "OSRS_LOOKUP_CACHE": str(tmp_path / "elsewhere" / "cache.db"),
        "OSRS_LOOKUP_MAX_REQUESTS": "7",
        "OSRS_LOOKUP_WINDOW_MINUTES": "10",
        "OSRS_LOOKUP_SESSION": "ci",
    }
    settings = load_settings(env, config_file=config)
    assert settings.cache_path == tmp_path / "elsewhere" / "cache.db"
    assert (settings.max_requests, settings.window_minutes, settings.session) == (7, 10, "ci")
    assert settings.api_token == "secret-token"
    assert settings.window_seconds == 600.0


def test_defaults(tmp_path) -> None:
    settings = load_settings({"OSRS_LOOKUP_CONTACT": CONTACT}, config_file=tmp_path / "none.toml")
    assert settings.max_requests == DEFAULT_MAX_REQUESTS
    assert settings.min_interval == 1.0
    assert settings.api_token is None


def test_max_requests_override_rejects_negative_values(settings: Settings) -> None:
    assert settings.with_max_requests(3).max_requests == 3
    with pytest.raises(ConfigError):
        settings.with_max_requests(-1)


def test_user_config_path_is_os_local(tmp_path, monkeypatch) -> None:
    roaming = tmp_path / "roaming"
    xdg = tmp_path / "xdg-config"
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    assert user_config_path("win32") == roaming / "osrs-lookup" / "config.toml"
    assert user_config_path("linux") == xdg / "osrs-lookup" / "config.toml"


def test_default_cache_path_is_os_local(tmp_path, monkeypatch) -> None:
    local = tmp_path / "local"
    xdg = tmp_path / "xdg-cache"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("XDG_CACHE_HOME", str(xdg))
    assert default_cache_path("win32") == local / "osrs-lookup" / "cache.db"
    assert default_cache_path("linux") == xdg / "osrs-lookup" / "cache.db"
