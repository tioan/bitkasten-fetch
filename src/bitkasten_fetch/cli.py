"""bitkasten-fetch: copy new documents from a bitkasten archive into a folder.

    bitkasten-fetch login    interactive, once: user name, password, one-time code
    bitkasten-fetch fetch    refresh the token, download files not fetched yet
    bitkasten-fetch status   what the state directory knows, no secrets

Exit codes: 0 done, 1 error, 2 a new login is needed.
"""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .api import DEFAULT_BASE_URL, Archive, Document
from .auth import DEFAULT_CLIENT_ID, DEFAULT_ISSUER, DEFAULT_REDIRECT_URI, AuthError, Keycloak, Tokens, jwt_claims
from .metrics import Run, parse_label
from .store import Store, write_atomic
from .web import Client

EXIT_ERROR = 1
EXIT_AUTH = 2

log = logging.getLogger("bitkasten-fetch")


def default_state_dir() -> Path:
    env = os.environ.get("BITKASTEN_FETCH_STATE_DIR")
    if env:
        return Path(env)
    # The XDG Base Directory spec treats an unset, empty or relative value
    # as unset.
    base = os.environ.get("XDG_STATE_HOME", "")
    if not os.path.isabs(base):
        base = os.path.join(os.path.expanduser("~"), ".local", "state")
    return Path(base) / "bitkasten-fetch"


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def safe_filename(name: str, content_type: str) -> str:
    """A file name without path separators or control characters."""
    name = unicodedata.normalize("NFC", os.path.basename(name.replace("\\", "/")))
    name = re.sub(r"[\x00-\x1f\x7f/]", "_", name).strip(" .") or "document"
    if "pdf" in content_type.lower() and not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name[:200]


def unique_path(directory: Path, name: str, identifier: str) -> Path:
    path = directory / name
    if not path.exists():
        return path
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    tag = re.sub(r"[^A-Za-z0-9]", "", identifier)[:8] or "dup"
    return directory / (f"{stem}-{tag}.{ext}" if ext else f"{stem}-{tag}")


def keycloak(args) -> Keycloak:
    return Keycloak(issuer=args.issuer, client_id=args.client_id, redirect_uri=args.redirect_uri, client=Client())


# --- login -------------------------------------------------------------------


def cmd_login(args) -> int:
    store = Store(args.state_dir)
    if args.stdin:
        # From a password manager, e.g.
        #   { op read op://…/password; op item get … --otp; } | bitkasten-fetch login --stdin --username …
        if not args.username:
            raise SystemExit("--stdin needs --username")
        username = args.username
        password = sys.stdin.readline().rstrip("\n")

        def otp() -> str:
            code = sys.stdin.readline().strip()
            if not code:
                raise AuthError("Keycloak asks for a one-time code, but stdin has no second line")
            return code

    else:
        username = args.username or input("bitkasten user name: ").strip()
        password = getpass.getpass("Password: ")

        def otp() -> str:
            return input("One-time code: ")

    with store.lock():
        tokens = keycloak(args).login(username, password, otp)
        store.write_token(tokens.refresh_token)
        state = store.read_state()
        state["login_time"] = time.time()
        store.write_state(state)
    kind = tokens.refresh_type
    print(f"Logged in; stored a {kind or 'unknown'} token in {store.token_file}.")
    if kind != "Offline":
        print(
            "Warning: not an offline token - it ends with the login session, "
            "so the timer will need a new login soon.",
            file=sys.stderr,
        )
    return 0


# --- fetch -------------------------------------------------------------------


class Session:
    """Holds the access token and refreshes it before it runs out."""

    def __init__(self, kc: Keycloak, store: Store):
        self.kc = kc
        self.store = store
        self.tokens: Tokens | None = None
        self.expires_at = 0.0

    def token(self) -> str:
        if self.tokens is None or time.time() > self.expires_at - 30:
            refresh = self.tokens.refresh_token if self.tokens else self.store.read_token()
            if not refresh:
                raise AuthError(f"no token in {self.store.token_file}: run `bitkasten-fetch login`")
            self.tokens = self.kc.refresh(refresh)
            # Store at once: with rotation the old token is already spent.
            if self.tokens.refresh_token != refresh:
                self.store.write_token(self.tokens.refresh_token)
            self.expires_at = time.time() + max(self.tokens.expires_in, 60)
        return self.tokens.access_token


def cmd_fetch(args) -> int:
    store = Store(args.state_dir)
    target: Path = args.target_dir
    run = Run()
    state: dict = {}
    code = EXIT_ERROR
    try:
        with store.lock():
            state = store.read_state()
            run.login_timestamp_seconds = state.get("login_time", 0)
            run.last_success_timestamp_seconds = state.get("last_success", 0)
            run.downloaded_total = state.get("downloaded_total", 0)
            known: dict = state["documents"]

            session = Session(keycloak(args), store)
            session.token()
            run.auth_ok = 1
            run.offline_token = int(session.tokens.refresh_type == "Offline")

            archive = Archive(session.kc.client, session.token(), args.base_url)
            owner = archive.owner()
            docs: list[Document] = list(archive.documents(owner))
            run.documents = len(docs)
            new = [d for d in docs if d.identifier not in known]
            log.info("%d files in the archive, %d new", len(docs), len(new))

            if not args.dry_run and not args.mark_fetched:
                target.mkdir(parents=True, exist_ok=True)
            for doc in new:
                if args.dry_run:
                    print(f"would fetch: {doc.folder}/{doc.name}")
                    continue
                entry = {"name": doc.name, "archived_on": doc.archived_on, "recorded": now_iso()}
                if not args.mark_fetched:
                    archive.token = session.token()
                    body = archive.download(owner, doc)
                    path = unique_path(target, safe_filename(doc.name, doc.content_type), doc.identifier)
                    # ".part" first: consumers (paperless) skip unknown
                    # extensions, so they never see a half-written file.
                    part = path.with_name(path.name + ".part")
                    write_atomic(part, body, args.file_mode)
                    os.replace(part, path)
                    entry["file"] = path.name
                    run.downloaded += 1
                    run.downloaded_total += 1
                    log.info("fetched %s", path.name)
                    time.sleep(args.delay)
                known[doc.identifier] = entry
                state["downloaded_total"] = run.downloaded_total
                store.write_state(state)

            if not args.dry_run:
                state["last_success"] = run.last_success_timestamp_seconds = time.time()
                store.write_state(state)
            run.last_run_ok = 1
            code = 0
    except AuthError as e:
        log.error("%s", e)
        run.auth_ok = 0
        code = EXIT_AUTH
    except Exception as e:  # noqa: BLE001 - reported, metrics still written
        log.error("fetch failed: %s", e)
        if args.verbose:
            raise
    finally:
        run.last_run_timestamp_seconds = time.time()
        if args.metrics_file:
            run.write(args.metrics_file, args.metrics_prefix, dict(args.metrics_label))
    return code


# --- status ------------------------------------------------------------------


def cmd_status(args) -> int:
    store = Store(args.state_dir)
    state = store.read_state()
    token = store.read_token()

    def ts(v):
        return datetime.fromtimestamp(v, timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ") if v else "never"

    print(f"state directory:  {store.dir}")
    print(f"token:            {jwt_claims(token).get('typ', 'unreadable') if token else 'none - run login'}")
    print(f"logged in:        {ts(state.get('login_time'))}")
    print(f"last success:     {ts(state.get('last_success'))}")
    print(f"documents known:  {len(state['documents'])}")
    print(f"downloaded total: {state.get('downloaded_total', 0)}")
    return 0 if token else EXIT_AUTH


# --- main --------------------------------------------------------------------


def _label(text: str) -> tuple[str, str]:
    try:
        return parse_label(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bitkasten-fetch", description=__doc__.splitlines()[0])
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging, tracebacks")
    p.add_argument("--state-dir", type=Path, default=default_state_dir(), help="token and state (default: %(default)s)")
    p.add_argument("--base-url", default=DEFAULT_BASE_URL, help="bitkasten API (default: %(default)s)")
    p.add_argument("--issuer", default=DEFAULT_ISSUER, help="Keycloak realm URL (default: %(default)s)")
    p.add_argument("--client-id", default=DEFAULT_CLIENT_ID, help="OIDC client (default: %(default)s)")
    p.add_argument("--redirect-uri", default=DEFAULT_REDIRECT_URI, help="OIDC redirect URI (default: %(default)s)")
    sub = p.add_subparsers(dest="command", required=True)

    login = sub.add_parser("login", help="log in interactively and store an offline token")
    login.add_argument("--username", help="bitkasten user name (asked if not given)")
    login.add_argument(
        "--stdin",
        action="store_true",
        help="read the password and then the one-time code as lines from stdin (from a password manager)",
    )
    login.set_defaults(func=cmd_login)

    fetch = sub.add_parser("fetch", help="download files not fetched yet")
    fetch.add_argument("--target-dir", type=Path, required=True, help="where new files go")
    fetch.add_argument("--metrics-file", type=Path, help="write Prometheus textfile metrics here")
    fetch.add_argument("--metrics-prefix", default="", help="prefix for the metric names, e.g. 'lab_'")
    fetch.add_argument(
        "--metrics-label",
        action="append",
        default=[],
        type=_label,
        metavar="KEY=VALUE",
        help="label on every metric, e.g. account=alice (repeatable)",
    )
    fetch.add_argument("--file-mode", type=lambda s: int(s, 8), default=0o640, help="mode of new files (default: 0640)")
    fetch.add_argument("--delay", type=float, default=0.2, help="seconds between two downloads (default: 0.2)")
    mode = fetch.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="list new files, download and record nothing")
    mode.add_argument("--mark-fetched", action="store_true", help="record all current files as fetched, download nothing")
    fetch.set_defaults(func=cmd_fetch)

    status = sub.add_parser("status", help="show the state, no secrets")
    status.set_defaults(func=cmd_status)
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
        stream=sys.stderr,
    )
    try:
        return args.func(args)
    except AuthError as e:
        log.error("%s", e)
        return EXIT_AUTH
    except KeyboardInterrupt:
        return 130
    except Exception as e:  # noqa: BLE001
        if args.verbose:
            raise
        log.error("%s", e)
        return EXIT_ERROR
