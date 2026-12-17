"""Settings store: SQLite (stdlib), objects with origin file|ui, encrypted secrets,
configuration snapshot. See docs/architecture.md sections 3.5, 3.9, 16."""

from ttywall.settings.db import Database, SchemaTooNew, StoreUnusable
from ttywall.settings.secrets import MasterKeyError, NeedsReentry, SecretBox
from ttywall.settings.snapshot import build_snapshot
from ttywall.settings.store import LockedError, SettingsStore

__all__ = ["Database", "LockedError", "MasterKeyError", "NeedsReentry", "SchemaTooNew", "SecretBox", "SettingsStore", "StoreUnusable",
           "build_snapshot"]
