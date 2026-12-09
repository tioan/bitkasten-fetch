"""Prometheus text format for node_exporter's textfile collector."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .store import write_atomic

METRICS = {
    "last_run_timestamp_seconds": ("gauge", "Unix time the last run ended."),
    "last_run_ok": ("gauge", "1 if the last run completed, 0 if it failed."),
    "auth_ok": ("gauge", "1 if the stored token was accepted, 0 if a new login is needed."),
    "last_success_timestamp_seconds": ("gauge", "Unix time of the last completed run, 0 if none."),
    "login_timestamp_seconds": ("gauge", "Unix time of the interactive login the token comes from, 0 if none."),
    "offline_token": ("gauge", "1 if the stored refresh token is an offline token."),
    "documents": ("gauge", "Files in the archive at the last completed listing."),
    "downloaded": ("gauge", "Files downloaded by the last run."),
    "downloaded_total": ("counter", "Files downloaded since the state directory was created."),
}


@dataclass
class Run:
    last_run_timestamp_seconds: float = 0
    last_run_ok: int = 0
    auth_ok: int = 0
    last_success_timestamp_seconds: float = 0
    login_timestamp_seconds: float = 0
    offline_token: int = 0
    documents: int = 0
    downloaded: int = 0
    downloaded_total: int = 0

    def render(self, prefix: str = "") -> str:
        lines = []
        for key, (kind, help_text) in METRICS.items():
            name = f"{prefix}bitkasten_fetch_{key}"
            value = getattr(self, key)
            # Whole seconds; "%g" would round a Unix time to 6 digits.
            lines += [f"# HELP {name} {help_text}", f"# TYPE {name} {kind}", f"{name} {int(value)}"]
        return "\n".join(lines) + "\n"

    def write(self, path: Path, prefix: str = "") -> None:
        write_atomic(path, self.render(prefix).encode(), 0o644)
