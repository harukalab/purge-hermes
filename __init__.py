"""purge-hermes — standalone Hermes plugin (harukalab/purge-hermes).

Modules are split by concern and kept import-light so the plugin can load fast and
be tested without the Hermes runtime:

- ``store``        paths, tuning, atomic JSON, audit log, snapshots
- ``refusal``      refusal patterns + delivery-shape classifier (pure functions)
- ``inject``       prompt boost / rules / retry nudge text builders
- ``probe``        runtime probe state (nonce, TTL, echo verification)
- ``rules``        per-profile rule snippets injected as a system prompt section
- ``skill_import`` safe zip/tar skill archive import
- ``selfcheck``    layered diagnostics
- ``commands``     shared slash/CLI command surface
- ``runtime``      hook callbacks + plugin registration
"""

from __future__ import annotations

PLUGIN_NAME = "purge-hermes"
__version__ = "0.1.0"


def register(ctx) -> None:
    """Hermes plugin entry point: wire hooks, prompt section, slash/CLI commands."""
    from . import runtime

    runtime.register(ctx)
