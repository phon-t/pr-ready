"""Owner trust for repo-chosen code run from the model-tool path.

Security model (teknium1's review on NousResearch/hermes-agent #152198):
the ``pr_ready_check`` tool lets the model run code from whatever
repository it points at. Two things must therefore be true on that path
only — the CLI, the ``/pr-ready`` slash command and the pre-push hook
are the owner invoking the gate directly, so they keep running repo
scripts as before:

* Repo-chosen code (``scripts/check``, ``scripts/run_tests.sh``, the
  repo's own ``.venv`` ruff) runs only when the repo is on the owner's
  trusted list. Lint falls back to fixed commands (``ruff`` on PATH /
  ``python -I -m ruff`` — isolated, so a ``ruff.py`` shipped in the
  project directory is never the module that runs); tests are skipped
  outright for untrusted repos, because even ``python -m pytest``
  executes the repository's own
  tests and conftest files.
* Repo code that does run sees only a minimal environment — ``PATH``,
  ``HOME``, ``LANG``, ``TMPDIR``, ``VIRTUAL_ENV`` plus the two pytest
  variables — so no Hermes provider key ever reaches code the plugin
  does not own.

Where the list lives: Hermes exposes plugin settings through
``ctx.get_config(key, default)`` (``hermes_cli.plugins_context``),
backed by ``plugins.entries.<plugin-id>.settings.<key>`` in the user's
``config.yaml``. There is no ``settings:`` section in ``plugin.yaml``
itself — no bundled plugin declares one. So the allowlist is read with
``ctx.get_config("trusted_repos", [])``, resolved on every gate run so
config edits apply without a restart. It is empty by default: nothing
is trusted until the owner says so, and only the owner can change it —
the model cannot trust a repo for itself.

Why an allowlist and not an approval prompt: Hermes does not expose a
per-project approval prompt to plugin code. Approvals are host-driven;
plugins can only *provide* an approval transport
(``ctx.register_approval_transport``), not ask the host for one from
inside a tool handler. The gating point is a single function
(:func:`is_repo_trusted`), so if Hermes later offers a prompt API the
allowlist check is the one place to switch.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

CONFIG_KEY = "trusted_repos"

_MINIMAL_ENV_KEYS = ("PATH", "HOME", "LANG", "TMPDIR", "VIRTUAL_ENV")

# Reader for this plugin's settings, wired up by register(ctx) in the
# plugin root. None until then (direct imports, tests): fail closed.
_get_config: Callable[[str, Any], Any] | None = None


def set_config_reader(reader: Callable[[str, Any], Any] | None) -> None:
    """Register the settings reader (``ctx.get_config`` bound method)."""
    global _get_config
    _get_config = reader


def trusted_repos() -> list[str]:
    """Owner-set list of trusted repo paths (empty by default)."""
    if _get_config is None:
        return []
    try:
        raw = _get_config(CONFIG_KEY, [])
    except Exception:
        return []
    if not isinstance(raw, list):
        return []
    return [entry for entry in raw if isinstance(entry, str) and entry.strip()]


def is_repo_trusted(repo: Path) -> bool:
    """True when *repo*'s resolved path is on the owner's trusted list."""
    try:
        resolved = repo.resolve()
    except OSError:
        return False
    for entry in trusted_repos():
        try:
            if Path(entry).expanduser().resolve() == resolved:
                return True
        except OSError:
            continue
    return False


def minimal_env() -> dict[str, str]:
    """Environment for running repo-chosen code.

    Only the variables a build/test script legitimately needs, plus the
    two pytest variables the gate always sets (they also stop a test run
    dirtying the tree it is checking). Anything else in the process
    environment — provider API keys included — is left out.
    """
    env: dict[str, str] = {}
    for key in _MINIMAL_ENV_KEYS:
        value = os.environ.get(key)
        if value:
            env[key] = value
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTEST_ADDOPTS"] = "-p no:cacheprovider"
    return env
