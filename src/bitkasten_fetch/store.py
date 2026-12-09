"""The state directory: the refresh token, what was fetched, a run lock.

    <state>/refresh-token   the offline token, mode 0600
    <state>/state.json      fetched document ids, login and success times
    <state>/lock            flock(2) so login and a timer run never overlap
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
from pathlib import Path


def write_atomic(path: Path, data: bytes, mode: int = 0o600) -> None:
    """Write via a temporary file in the same directory and rename."""
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)  # O_CREAT's mode is masked by the umask
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


class Store:
    def __init__(self, directory: Path):
        self.dir = directory
        self.token_file = directory / "refresh-token"
        self.state_file = directory / "state.json"

    def ensure(self) -> None:
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)

    @contextlib.contextmanager
    def lock(self):
        self.ensure()
        with open(self.dir / "lock", "a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError(f"another bitkasten-fetch holds {self.dir / 'lock'}") from None
            yield

    def read_token(self) -> str | None:
        try:
            return self.token_file.read_text().strip() or None
        except FileNotFoundError:
            return None

    def write_token(self, token: str) -> None:
        self.ensure()
        write_atomic(self.token_file, token.encode() + b"\n", 0o600)

    def read_state(self) -> dict:
        try:
            state = json.loads(self.state_file.read_text())
        except FileNotFoundError:
            state = {}
        state.setdefault("documents", {})
        return state

    def write_state(self, state: dict) -> None:
        self.ensure()
        write_atomic(self.state_file, json.dumps(state, indent=1, sort_keys=True).encode() + b"\n", 0o600)
