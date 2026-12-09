"""Prometheus text format for node_exporter's textfile collector."""

from __future__ import annotations

import re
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

    def render(self, prefix: str = "", labels: dict[str, str] | None = None) -> str:
        selector = render_labels(labels or {})
        lines = []
        for key, (kind, help_text) in METRICS.items():
            name = f"{prefix}bitkasten_fetch_{key}"
            value = getattr(self, key)
            # Whole seconds; "%g" would round a Unix time to 6 digits.
            lines += [f"# HELP {name} {help_text}", f"# TYPE {name} {kind}", f"{name}{selector} {int(value)}"]
        return "\n".join(lines) + "\n"

    def write(self, path: Path, prefix: str = "", labels: dict[str, str] | None = None) -> None:
        write_atomic(path, self.render(prefix, labels).encode(), 0o644)


LABEL_NAME = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")


def parse_label(text: str) -> tuple[str, str]:
    """KEY=VALUE from the command line, KEY a valid Prometheus label name."""
    key, sep, value = text.partition("=")
    if not sep or not LABEL_NAME.fullmatch(key) or key.startswith("__"):
        raise ValueError(f"not a label KEY=VALUE: {text!r}")
    return key, value


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render_labels(labels: dict[str, str]) -> str:
    if not labels:
        return ""
    return "{" + ",".join(f'{k}="{_escape(v)}"' for k, v in sorted(labels.items())) + "}"
