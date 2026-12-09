"""Small urllib helpers: one opener with a cookie jar, JSON and form calls.

Standard library only, so the tool runs anywhere Python 3.11+ does.
"""

from __future__ import annotations

import http.cookiejar
import json
import urllib.error
import urllib.parse
import urllib.request

from . import __version__

USER_AGENT = f"bitkasten-fetch/{__version__} (+https://github.com/tioan/bitkasten-fetch)"
TIMEOUT = 60


class HttpError(Exception):
    """A non-2xx answer, with the status and a short excerpt of the body."""

    def __init__(self, method: str, url: str, status: int, body: bytes):
        self.status = status
        self.body = body
        # Only the path: query strings may carry codes or state.
        path = urllib.parse.urlsplit(url).path
        super().__init__(f"{method} {path}: HTTP {status}")


class ForeignRedirect(Exception):
    """A redirect to a non-HTTP location (the app's custom scheme)."""

    def __init__(self, location: str):
        self.location = location
        super().__init__("redirect to a non-HTTP location")


class _RedirectHandler(urllib.request.HTTPRedirectHandler):
    # urllib refuses redirects to other schemes with a generic HTTPError
    # before redirect_request() is called; catch them first, so the login
    # can read the authorization code from bitkastenApp://...?code=...
    def _check(self, headers):
        location = headers.get("Location") or headers.get("URI")
        if location and urllib.parse.urlsplit(location).scheme not in ("http", "https", ""):
            raise ForeignRedirect(location)

    def http_error_302(self, req, fp, code, msg, headers):
        self._check(headers)
        return super().http_error_302(req, fp, code, msg, headers)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


class Client:
    """An opener with cookies (for the login form) and default headers."""

    def __init__(self) -> None:
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookies), _RedirectHandler()
        )

    def request(
        self,
        method: str,
        url: str,
        *,
        data: dict | None = None,
        headers: dict | None = None,
    ) -> tuple[int, dict, bytes, str]:
        """Returns (status, headers, body, final url); raises HttpError on >= 400."""
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        req = urllib.request.Request(url, data=body, method=method)
        req.add_header("User-Agent", USER_AGENT)
        if body is not None:
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with self.opener.open(req, timeout=TIMEOUT) as resp:
                return resp.status, dict(resp.headers), resp.read(), resp.geturl()
        except urllib.error.HTTPError as e:
            raise HttpError(method, url, e.code, e.read()) from None

    def get_json(self, url: str, token: str):
        _, _, body, _ = self.request(
            "GET", url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}
        )
        return json.loads(body)

    def get_bytes(self, url: str, token: str) -> tuple[dict, bytes]:
        _, headers, body, _ = self.request("GET", url, headers={"Authorization": f"Bearer {token}"})
        return headers, body

    def post_form_json(self, url: str, data: dict):
        _, _, body, _ = self.request("POST", url, data=data, headers={"Accept": "application/json"})
        return json.loads(body)
