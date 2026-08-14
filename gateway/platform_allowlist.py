"""
Build-level platform allowlist.

Lets a Hermes build (or deployment) restrict which gateway messaging
platforms may be enabled, configured, or instantiated — e.g. a corporate
image locked to Microsoft Teams only.

Two sources, in precedence order:

1. **Build lock file** — ``.hermes_platform_lock`` at the repo root (next to
   ``.install_method`` / ``.hermes_build_sha``).  Written at image build time
   (see the ``HERMES_PLATFORM_LOCK`` build arg in the Dockerfile); the file
   lives on the immutable code path in the published container, so the lock
   cannot be lifted with a runtime env var — only by rebuilding the image.
   When the lock file exists, ``HERMES_PLATFORM_ALLOWLIST`` is ignored
   entirely (it cannot widen a build lock).
2. **``HERMES_PLATFORM_ALLOWLIST`` env var** — comma-separated platform
   names, for deployments that want the same restriction without a custom
   image (bare metal, VPS, compose ``environment:``).

Both sources use the platform names from config.yaml / the platform
registry (``teams``, ``telegram``, …).  The lock file additionally allows
``#`` comments and newline separation.

Internal control-plane pseudo-platforms (``local``, ``api_server``,
``relay``) are always allowed: they carry no external messaging surface —
they serve the dashboard, health probes, and the local TUI connector, all
of which already require operator/shell access.  Everything else, including
the generic ``webhook`` ingress, must be listed explicitly.

A lock file that exists but yields no platform names fails **closed**
(internal platforms only) — an unreadable or empty lock in a locked build
must not silently unlock every platform.
"""

import logging
import os
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Control-plane pseudo-platforms with no external messaging surface.
# See module docstring for why these bypass the allowlist.
INTERNAL_PLATFORMS = frozenset({"local", "api_server", "relay"})

LOCK_FILE_NAME = ".hermes_platform_lock"

ALLOWLIST_ENV_VAR = "HERMES_PLATFORM_ALLOWLIST"

# Module-level cache: the allowlist is a build/deployment property and must
# not change mid-process (a flipping allowlist would tear half-connected
# adapters).  ``None`` sentinel = not computed yet; the cached value itself
# may be ``None`` (unrestricted), hence the tuple wrapper.
_cache: Optional[tuple[Optional[frozenset]]] = None


def _lock_file_path() -> Path:
    """Repo/package root lock file (immutable code path in Docker images)."""
    return Path(__file__).resolve().parent.parent / LOCK_FILE_NAME


def _parse_names(raw: str) -> frozenset:
    """Parse comma/whitespace/newline-separated platform names.

    ``#`` starts a comment (lock-file syntax); names are lowercased.
    """
    names = set()
    for line in raw.splitlines():
        line = line.split("#", 1)[0]
        for token in line.replace(",", " ").split():
            names.add(token.strip().lower())
    names.discard("")
    return frozenset(names)


def _compute_allowlist() -> Optional[frozenset]:
    lock_path = _lock_file_path()
    lock_exists = False
    try:
        lock_exists = lock_path.is_file()
    except OSError:
        pass
    if lock_exists:
        try:
            names = _parse_names(lock_path.read_text(encoding="utf-8"))
        except OSError as e:
            logger.error(
                "Platform lock file %s exists but could not be read (%s) — "
                "failing closed: only internal platforms are allowed.",
                lock_path, e,
            )
            return INTERNAL_PLATFORMS
        if not names:
            logger.error(
                "Platform lock file %s exists but lists no platforms — "
                "failing closed: only internal platforms are allowed.",
                lock_path,
            )
            return INTERNAL_PLATFORMS
        logger.info(
            "Platform build lock active: %s", ", ".join(sorted(names))
        )
        return names | INTERNAL_PLATFORMS

    raw = os.getenv(ALLOWLIST_ENV_VAR, "")
    names = _parse_names(raw)
    if names:
        logger.info(
            "Platform allowlist active (%s): %s",
            ALLOWLIST_ENV_VAR, ", ".join(sorted(names)),
        )
        return names | INTERNAL_PLATFORMS
    return None


def get_platform_allowlist() -> Optional[frozenset]:
    """Return the active platform allowlist, or ``None`` when unrestricted.

    The returned set always includes :data:`INTERNAL_PLATFORMS`.
    """
    global _cache
    if _cache is None:
        _cache = (_compute_allowlist(),)
    return _cache[0]


def is_platform_allowed(name: str) -> bool:
    """Whether platform *name* may be enabled/instantiated in this build."""
    allowlist = get_platform_allowlist()
    if allowlist is None:
        return True
    return str(name).strip().lower() in allowlist


def reset_platform_allowlist_cache() -> None:
    """Drop the cached allowlist (test helper)."""
    global _cache
    _cache = None
