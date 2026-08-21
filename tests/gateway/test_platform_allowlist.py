"""Tests for the build-level platform allowlist (gateway/platform_allowlist.py).

Covers the three enforcement layers:

1. ``gateway.platform_allowlist`` itself — source precedence (lock file over
   env var), parsing, fail-closed lock files, internal-platform passthrough.
2. ``gateway.config._apply_platform_allowlist`` — config-load force-disable.
3. ``gateway.platform_registry`` — blocked platforms are invisible and their
   deferred loaders never run.
"""

import pytest

from gateway import platform_allowlist
from gateway.platform_allowlist import (
    INTERNAL_PLATFORMS,
    get_platform_allowlist,
    is_platform_allowed,
    reset_platform_allowlist_cache,
)


@pytest.fixture(autouse=True)
def _clean_allowlist(monkeypatch, tmp_path):
    """Isolate every test: no env allowlist, lock file under tmp_path."""
    monkeypatch.delenv("HERMES_PLATFORM_ALLOWLIST", raising=False)
    monkeypatch.setattr(
        platform_allowlist,
        "_lock_file_path",
        lambda: tmp_path / ".hermes_platform_lock",
    )
    reset_platform_allowlist_cache()
    yield
    reset_platform_allowlist_cache()


def _write_lock(tmp_path, content):
    (tmp_path / ".hermes_platform_lock").write_text(content, encoding="utf-8")
    reset_platform_allowlist_cache()


# ---------------------------------------------------------------------------
# Source resolution and parsing
# ---------------------------------------------------------------------------

class TestAllowlistSources:
    def test_unrestricted_by_default(self):
        assert get_platform_allowlist() is None
        assert is_platform_allowed("telegram")
        assert is_platform_allowed("teams")

    def test_env_var_allowlist(self, monkeypatch):
        monkeypatch.setenv("HERMES_PLATFORM_ALLOWLIST", "teams, msgraph_webhook")
        reset_platform_allowlist_cache()
        assert is_platform_allowed("teams")
        assert is_platform_allowed("msgraph_webhook")
        assert not is_platform_allowed("telegram")
        assert not is_platform_allowed("discord")
        assert not is_platform_allowed("webhook")

    def test_lock_file_allowlist(self, tmp_path):
        _write_lock(tmp_path, "teams,msgraph_webhook\n")
        assert is_platform_allowed("teams")
        assert not is_platform_allowed("slack")

    def test_lock_file_ignores_env_cannot_widen(self, monkeypatch, tmp_path):
        _write_lock(tmp_path, "teams\n")
        monkeypatch.setenv("HERMES_PLATFORM_ALLOWLIST", "teams,telegram,discord")
        reset_platform_allowlist_cache()
        assert is_platform_allowed("teams")
        assert not is_platform_allowed("telegram")
        assert not is_platform_allowed("discord")

    def test_empty_lock_file_fails_closed(self, tmp_path):
        _write_lock(tmp_path, "# comment only, no names\n\n")
        assert get_platform_allowlist() == INTERNAL_PLATFORMS
        assert not is_platform_allowed("teams")
        assert not is_platform_allowed("telegram")

    def test_lock_file_comments_newlines_and_case(self, tmp_path):
        _write_lock(tmp_path, "# corporate build\nTeams  # chat\nMSGRAPH_WEBHOOK\n")
        assert is_platform_allowed("teams")
        assert is_platform_allowed("TEAMS")
        assert is_platform_allowed("msgraph_webhook")
        assert not is_platform_allowed("signal")

    def test_internal_platforms_always_allowed(self, monkeypatch):
        monkeypatch.setenv("HERMES_PLATFORM_ALLOWLIST", "teams")
        reset_platform_allowlist_cache()
        for name in INTERNAL_PLATFORMS:
            assert is_platform_allowed(name)

    def test_cache_and_reset(self, monkeypatch):
        assert get_platform_allowlist() is None
        monkeypatch.setenv("HERMES_PLATFORM_ALLOWLIST", "teams")
        # Cached: env change alone must not flip a live process...
        assert get_platform_allowlist() is None
        # ...until explicitly reset.
        reset_platform_allowlist_cache()
        assert get_platform_allowlist() is not None


# ---------------------------------------------------------------------------
# Config-load enforcement
# ---------------------------------------------------------------------------

class TestConfigEnforcement:
    def test_apply_platform_allowlist_disables_blocked(self, monkeypatch):
        from gateway.config import (
            GatewayConfig,
            Platform,
            PlatformConfig,
            _apply_platform_allowlist,
        )

        monkeypatch.setenv("HERMES_PLATFORM_ALLOWLIST", "teams")
        reset_platform_allowlist_cache()

        config = GatewayConfig()
        config.platforms[Platform.TELEGRAM] = PlatformConfig(enabled=True)
        config.platforms[Platform.SIGNAL] = PlatformConfig(enabled=True)
        config.platforms[Platform.API_SERVER] = PlatformConfig(enabled=True)
        config.platforms[Platform("teams")] = PlatformConfig(enabled=True)

        _apply_platform_allowlist(config)

        assert not config.platforms[Platform.TELEGRAM].enabled
        assert not config.platforms[Platform.SIGNAL].enabled
        # Internal control-plane platform untouched.
        assert config.platforms[Platform.API_SERVER].enabled
        assert config.platforms[Platform("teams")].enabled

    def test_apply_platform_allowlist_noop_when_unrestricted(self):
        from gateway.config import (
            GatewayConfig,
            Platform,
            PlatformConfig,
            _apply_platform_allowlist,
        )

        config = GatewayConfig()
        config.platforms[Platform.TELEGRAM] = PlatformConfig(enabled=True)
        _apply_platform_allowlist(config)
        assert config.platforms[Platform.TELEGRAM].enabled


# ---------------------------------------------------------------------------
# Registry enforcement
# ---------------------------------------------------------------------------

def _entry(name):
    from gateway.platform_registry import PlatformEntry

    return PlatformEntry(
        name=name,
        label=name.title(),
        adapter_factory=lambda cfg: object(),
        check_fn=lambda: True,
        source="builtin",
    )


class TestRegistryEnforcement:
    def test_blocked_platform_invisible(self, monkeypatch):
        from gateway.platform_registry import PlatformRegistry

        monkeypatch.setenv("HERMES_PLATFORM_ALLOWLIST", "teams")
        reset_platform_allowlist_cache()

        registry = PlatformRegistry()
        registry.register(_entry("teams"))
        registry.register(_entry("telegram"))

        assert registry.get("teams") is not None
        assert registry.get("telegram") is None
        assert not registry.is_registered("telegram")
        assert registry.is_registered("teams")
        names = {e.name for e in registry.all_entries()}
        assert names == {"teams"}

    def test_blocked_deferred_loader_never_runs(self, monkeypatch):
        from gateway.platform_registry import PlatformRegistry

        monkeypatch.setenv("HERMES_PLATFORM_ALLOWLIST", "teams")
        reset_platform_allowlist_cache()

        registry = PlatformRegistry()
        loaded = []
        registry.register_deferred("discord", lambda: loaded.append("discord"))

        assert registry.get("discord") is None
        registry.all_entries()  # _resolve_all must skip blocked names
        assert loaded == []

    def test_create_adapter_blocked(self, monkeypatch):
        from gateway.platform_registry import PlatformRegistry

        monkeypatch.setenv("HERMES_PLATFORM_ALLOWLIST", "teams")
        reset_platform_allowlist_cache()

        registry = PlatformRegistry()
        registry.register(_entry("slack"))
        assert registry.create_adapter("slack", object()) is None

    def test_unrestricted_registry_unchanged(self):
        from gateway.platform_registry import PlatformRegistry

        registry = PlatformRegistry()
        registry.register(_entry("telegram"))
        assert registry.get("telegram") is not None
        assert registry.create_adapter("telegram", object()) is not None
