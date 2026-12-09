"""Login and token refresh against bitkasten's Keycloak.

bitkasten signs users in through Keycloak (realm "bitkasten"). The mobile
app uses the public client "bkappmobile" with the redirect URI
"bitkastenApp://portal/inbox" and PKCE; Keycloak accepts that pair from
anyone, which lets a command-line tool run the same authorization code flow
without a browser: it fills in Keycloak's own login form (user name and
password, then the one-time code if the account has two-factor login) and
reads the code from the redirect to the app's scheme.

Only the refresh token is kept. With the scope offline_access it is an
offline token: it has no fixed end of life and lives on as long as it is
used often enough (Keycloak's "offline session idle" timeout, set by the
server), so a daily refresh keeps it alive. Keycloak may rotate it on every
refresh; the caller stores whatever comes back.
"""

from __future__ import annotations

import base64
import hashlib
import html.parser
import json
import secrets
import urllib.parse
from dataclasses import dataclass, field
from typing import Callable

from .web import Client, ForeignRedirect, HttpError

DEFAULT_ISSUER = "https://identity.mein.bitkasten.de/realms/bitkasten"
DEFAULT_CLIENT_ID = "bkappmobile"
DEFAULT_REDIRECT_URI = "bitkastenApp://portal/inbox"
SCOPE = "openid offline_access"


class AuthError(Exception):
    """The login failed or the stored token is no longer accepted: log in again."""


@dataclass
class Tokens:
    access_token: str
    refresh_token: str
    expires_in: int

    @property
    def refresh_type(self) -> str | None:
        """The refresh token's `typ` claim: "Offline" or "Refresh"."""
        return jwt_claims(self.refresh_token).get("typ")


def jwt_claims(token: str) -> dict:
    """The payload of a JWT, unverified: only for reading `typ` and times."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload))
    except (IndexError, ValueError):
        return {}


# --- Keycloak's HTML forms ---------------------------------------------------


@dataclass
class Form:
    action: str
    fields: dict[str, str] = field(default_factory=dict)  # hidden and pre-filled inputs
    inputs: list[str] = field(default_factory=list)  # names of all inputs


class _FormParser(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[Form] = []
        self.errors: list[str] = []
        self._in_error = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form" and a.get("action"):
            self.forms.append(Form(action=a["action"]))
        elif tag == "input" and self.forms and a.get("name"):
            form = self.forms[-1]
            form.inputs.append(a["name"])
            if a.get("type") in ("hidden",) or (a.get("value") and a.get("type") not in ("submit", "password")):
                form.fields[a["name"]] = a.get("value") or ""
        elif tag == "title":
            self._in_title = True
        # Keycloak themes put messages into #input-error*, .alert-error,
        # .kc-feedback-text or .pf-c-alert__title.
        ident = (a.get("id") or "") + " " + (a.get("class") or "")
        if any(k in ident for k in ("input-error", "alert-error", "kc-feedback-text", "alert__title")):
            self._in_error += 1

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in ("span", "div", "p") and self._in_error:
            self._in_error -= 1

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._in_error and data.strip():
            self.errors.append(data.strip())


def parse_page(body: bytes) -> _FormParser:
    p = _FormParser()
    p.feed(body.decode("utf-8", "replace"))
    return p


# --- The flows ---------------------------------------------------------------


@dataclass
class Keycloak:
    issuer: str = DEFAULT_ISSUER
    client_id: str = DEFAULT_CLIENT_ID
    redirect_uri: str = DEFAULT_REDIRECT_URI
    client: Client = field(default_factory=Client)

    @property
    def token_endpoint(self) -> str:
        return f"{self.issuer}/protocol/openid-connect/token"

    @property
    def auth_endpoint(self) -> str:
        return f"{self.issuer}/protocol/openid-connect/auth"

    def login(
        self,
        username: str,
        password: str,
        otp: Callable[[], str],
    ) -> Tokens:
        """Run the authorization code flow through Keycloak's login form.

        `otp` is called only when Keycloak asks for a one-time code.
        """
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(16)
        query = urllib.parse.urlencode(
            {
                "client_id": self.client_id,
                "redirect_uri": self.redirect_uri,
                "response_type": "code",
                "scope": SCOPE,
                "state": state,
                "nonce": secrets.token_urlsafe(16),
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        try:
            _, _, body, url = self.client.request("GET", f"{self.auth_endpoint}?{query}")
            page = parse_page(body)
            form = self._form_with(page, "password", "the login form")
            data = dict(form.fields, username=username, password=password)
            _, _, body, url = self.client.request("POST", urllib.parse.urljoin(url, form.action), data=data)
            page = parse_page(body)
            if any("password" in f.inputs for f in page.forms):
                raise AuthError(_message(page, "user name or password not accepted"))
            form = self._form_with(page, "otp", "the one-time code form")
            data = dict(form.fields, otp=otp().strip())
            _, _, body, url = self.client.request("POST", urllib.parse.urljoin(url, form.action), data=data)
            page = parse_page(body)
            if any("otp" in f.inputs for f in page.forms):
                raise AuthError(_message(page, "one-time code not accepted"))
            raise AuthError(_message(page, f"unexpected page after login: {page.title.strip()!r}"))
        except ForeignRedirect as r:
            location = r.location
        except HttpError as e:
            raise AuthError(f"login failed: {e}") from None

        if not location.startswith(self.redirect_uri):
            raise AuthError("redirect to an unexpected location")
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
        if params.get("state", [None])[0] != state:
            raise AuthError("state mismatch in the redirect")
        if "error" in params:
            raise AuthError(f"Keycloak refused the login: {params['error'][0]}")
        code = params.get("code", [None])[0]
        if not code:
            raise AuthError("no authorization code in the redirect")
        return self._token(
            {
                "grant_type": "authorization_code",
                "client_id": self.client_id,
                "code": code,
                "redirect_uri": self.redirect_uri,
                "code_verifier": verifier,
            }
        )

    def refresh(self, refresh_token: str) -> Tokens:
        tokens = self._token(
            {"grant_type": "refresh_token", "client_id": self.client_id, "refresh_token": refresh_token}
        )
        if not tokens.refresh_token:  # Keycloak without rotation keeps the old one
            tokens.refresh_token = refresh_token
        return tokens

    def _token(self, data: dict) -> Tokens:
        try:
            r = self.client.post_form_json(self.token_endpoint, data)
        except HttpError as e:
            # 400 invalid_grant: token expired, revoked or its session ended.
            if e.status in (400, 401):
                try:
                    err = json.loads(e.body).get("error", "")
                except ValueError:
                    err = ""
                raise AuthError(f"token endpoint refused the grant ({err or e.status}): log in again") from None
            raise
        return Tokens(
            access_token=r["access_token"],
            refresh_token=r.get("refresh_token", ""),
            expires_in=int(r.get("expires_in", 0)),
        )

    @staticmethod
    def _form_with(page: _FormParser, name: str, what: str) -> Form:
        for f in page.forms:
            if name in f.inputs:
                return f
        raise AuthError(_message(page, f"Keycloak did not show {what} (page {page.title.strip()!r})"))


def _message(page: _FormParser, fallback: str) -> str:
    return "; ".join(page.errors) if page.errors else fallback
