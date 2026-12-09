"""A stand-in for bitkasten's Keycloak and archive API, for the tests.

Serves both on one origin:

    issuer    http://127.0.0.1:<port>/realms/bitkasten
    base URL  http://127.0.0.1:<port>

All data is made up. Run on its own for the NixOS test:

    python3 mock_bitkasten.py --port 8080 --seed-refresh-token seed
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import secrets
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REALM = "/realms/bitkasten"
ARCHIVE = "/bkarchive/api/bk-archive-connector-client"
OWNER = "ownerA1"
USERNAME = "alice"
PASSWORD = "correct horse"
OTP = "123456"
CLIENT_ID = "bkappmobile"
REDIRECT_URI = "bitkastenApp://portal/inbox"


def jwt(claims: dict) -> str:
    def enc(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()

    return f"{enc({'alg': 'none'})}.{enc(claims)}.sig"


def pdf(identifier: str) -> bytes:
    return b"%PDF-1.4\n% made-up test document " + identifier.encode() + b"\n%%EOF\n"


def default_folders() -> dict:
    def f(i, name, sender="Example Employer GmbH", kind="Payslip"):
        return {
            "identifier": i,
            "name": name,
            "itemType": "FILE",
            "sender": sender,
            "type": kind,
            "archivedOn": "2026-01-21T08:00:00Z",
            "contentType": "application/pdf",
            "pageCount": 1,
            "hasDocumentAudit": False,
            "signed": False,
        }

    return {
        "root": {
            "folderName": "Archiv",
            "items": [
                f("doc0001", "Payslip_2026-01.pdf"),
                f("doc0002", "Payslip_2026-02.pdf"),
                {"identifier": "sub1", "name": "2025", "itemType": "FOLDER"},
            ],
        },
        "sub1": {"folderName": "2025", "items": [f("doc0003", "Payslip_2025-12")]},
        "clip": {"folderName": "ZWISCHENABLAGE", "items": []},
    }


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.otp_required = True
        self.rotate = True
        self.offline = True
        self.fail_api = False
        self.sessions: dict[str, dict] = {}  # cookie -> auth request
        self.codes: dict[str, dict] = {}
        self.refresh_tokens: set[str] = set()
        self.access_tokens: set[str] = set()
        self.folders = default_folders()
        self.roots = [
            {"identifier": "root", "name": "Archiv", "systemDir": False, "type": "Ordner"},
            {"identifier": "clip", "name": "ZWISCHENABLAGE", "systemDir": True, "type": "Ordner"},
        ]
        self.downloads: list[str] = []
        self.refreshes = 0

    def new_refresh(self) -> str:
        t = jwt({"typ": "Offline" if self.offline else "Refresh", "azp": CLIENT_ID, "jti": secrets.token_hex(8)})
        self.refresh_tokens.add(t)
        return t

    def token_response(self) -> dict:
        access = secrets.token_hex(16)
        self.access_tokens.add(access)
        return {"access_token": access, "expires_in": 300, "refresh_token": self.new_refresh(), "token_type": "Bearer"}


def login_page(action: str, error: str = "") -> str:
    err = f'<span id="input-error" class="kc-feedback-text">{html.escape(error)}</span>' if error else ""
    return (
        "<html><head><title>Anmelden</title></head><body>"
        f'<form id="kc-form-login" action="{html.escape(action)}" method="post">'
        '<input name="username" type="text" value=""><input name="password" type="password">'
        '<input type="hidden" name="credentialId" value=""><input type="submit" value="Anmelden">'
        f"</form>{err}</body></html>"
    )


def otp_page(action: str, error: str = "") -> str:
    err = f'<span id="input-error-otp-code">{html.escape(error)}</span>' if error else ""
    return (
        "<html><head><title>Anmelden</title></head><body>"
        f'<form id="kc-otp-login-form" action="{html.escape(action)}" method="post">'
        '<input id="otp" name="otp" autocomplete="off" type="text">'
        f'<input type="submit" value="Anmelden"></form>{err}</body></html>'
    )


class Handler(BaseHTTPRequestHandler):
    state: State  # set on the subclass by serve()

    def log_message(self, *args):
        pass

    # helpers
    def send(self, status: int, body: bytes | str, ctype="text/html; charset=utf-8", headers=None):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def json(self, status: int, data):
        self.send(status, json.dumps(data), "application/json")

    def form(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(n).decode()).items()}

    def session(self) -> tuple[str | None, dict | None]:
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "KC_SESSION" and v in self.state.sessions:
                return v, self.state.sessions[v]
        return None, None

    def authorized(self) -> bool:
        auth = self.headers.get("Authorization") or ""
        return auth.startswith("Bearer ") and auth[7:] in self.state.access_tokens

    # routes
    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        s = self.state
        with s.lock:
            if url.path == f"{REALM}/protocol/openid-connect/auth":
                if q.get("client_id") != CLIENT_ID or q.get("redirect_uri") != REDIRECT_URI:
                    return self.send(400, "Invalid parameter: redirect_uri")
                if q.get("code_challenge_method") != "S256" or "offline_access" not in q.get("scope", ""):
                    return self.send(400, "bad request")
                sid = secrets.token_hex(8)
                s.sessions[sid] = dict(q, step="password")
                action = f"{REALM}/login-actions/authenticate?session_code={sid}&execution=e1"
                return self.send(200, login_page(action), headers={"Set-Cookie": f"KC_SESSION={sid}; Path=/"})
            if url.path.startswith(("/bkauth", "/bkarchive")) and not self.authorized():
                return self.send(401, b"", "application/json")
            if url.path.startswith("/bkarchive") and s.fail_api:
                return self.json(500, {"status": 500})
            if url.path == "/bkauth/api/account":
                return self.json(200, {"id": 1, "smartId": OWNER, "user": {"login": USERNAME}})
            if url.path == f"{ARCHIVE}/root-level-folders-for/{OWNER}":
                return self.json(200, s.roots)
            prefix = f"{ARCHIVE}/get-folder-by-identifier/{OWNER}/"
            if url.path.startswith(prefix):
                fid = url.path[len(prefix) :]
                if fid not in s.folders:
                    return self.json(404, {"status": 404})
                f = s.folders[fid]
                return self.json(200, {"identifier": fid, "folderName": f["folderName"], "items": f["items"]})
            prefix = f"{ARCHIVE}/document/{OWNER}/"
            if url.path.startswith(prefix) and url.path.endswith("/download"):
                did = url.path[len(prefix) : -len("/download")]
                s.downloads.append(did)
                return self.send(200, pdf(did), "application/pdf", {"Content-Disposition": "attachment"})
        self.send(404, "not found")

    def do_POST(self):
        url = urllib.parse.urlsplit(self.path)
        s = self.state
        with s.lock:
            if url.path == f"{REALM}/login-actions/authenticate":
                sid, sess = self.session()
                if not sess:
                    return self.send(400, "no session")
                data = self.form()
                action = f"{REALM}/login-actions/authenticate?session_code={sid}&execution=e2"
                if sess["step"] == "password":
                    if data.get("username") != USERNAME or data.get("password") != PASSWORD:
                        return self.send(200, login_page(action, "Invalid username or password."))
                    if s.otp_required:
                        sess["step"] = "otp"
                        return self.send(200, otp_page(action))
                elif sess["step"] == "otp":
                    if data.get("otp") != OTP:
                        return self.send(200, otp_page(action, "Invalid authenticator code."))
                code = secrets.token_hex(12)
                s.codes[code] = sess
                loc = f"{sess['redirect_uri']}?" + urllib.parse.urlencode(
                    {"state": sess["state"], "session_state": sid, "code": code}
                )
                return self.send(302, "", headers={"Location": loc})
            if url.path == f"{REALM}/protocol/openid-connect/token":
                data = self.form()
                if data.get("client_id") != CLIENT_ID:
                    return self.json(401, {"error": "invalid_client"})
                if data.get("grant_type") == "authorization_code":
                    sess = s.codes.pop(data.get("code", ""), None)
                    verifier = data.get("code_verifier", "")
                    challenge = (
                        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
                    )
                    if not sess or sess["code_challenge"] != challenge or data.get("redirect_uri") != REDIRECT_URI:
                        return self.json(400, {"error": "invalid_grant"})
                    return self.json(200, s.token_response())
                if data.get("grant_type") == "refresh_token":
                    token = data.get("refresh_token", "")
                    if token not in s.refresh_tokens:
                        return self.json(400, {"error": "invalid_grant", "error_description": "Session not active"})
                    s.refreshes += 1
                    r = s.token_response()
                    if s.rotate:
                        s.refresh_tokens.discard(token)
                    else:
                        s.refresh_tokens.discard(r.pop("refresh_token"))
                    return self.json(200, r)
                return self.json(400, {"error": "unsupported_grant_type"})
        self.send(404, "not found")


def serve(port: int = 0, state: State | None = None) -> tuple[ThreadingHTTPServer, State]:
    state = state or State()
    handler = type("BoundHandler", (Handler,), {"state": state})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    return server, state


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--seed-refresh-token", action="append", default=[])
    args = p.parse_args()
    server, state = serve(args.port)
    state.refresh_tokens.update(args.seed_refresh_token)
    server.serve_forever()


if __name__ == "__main__":
    main()
