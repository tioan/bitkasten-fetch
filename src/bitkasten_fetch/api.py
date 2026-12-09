"""bitkasten's REST API as the web client at mein.bitkasten.de uses it.

Not documented by bitkasten; these are the calls the web app makes
(observed December 2026, gateway "bkapigateway" 4.0.0):

    GET /bkauth/api/account
        the account; `smartId` is the owner id of the archive
    GET /bkarchive/api/bk-archive-connector-client/root-level-folders-for/{owner}
        the top folders (the user's archive and system folders)
    GET /bkarchive/api/bk-archive-connector-client/get-folder-by-identifier/{owner}/{id}
        one folder: `items` with identifier, name, itemType, sender, type,
        archivedOn, contentType
    GET /bkarchive/api/bk-archive-connector-client/document/{owner}/{id}/download
        the file itself
"""

from __future__ import annotations

import logging
import urllib.parse
from dataclasses import dataclass
from typing import Iterator

from .web import Client, HttpError

DEFAULT_BASE_URL = "https://mein.bitkasten.de"
ARCHIVE = "/bkarchive/api/bk-archive-connector-client"

log = logging.getLogger(__name__)


@dataclass
class Document:
    identifier: str
    name: str
    folder: str
    sender: str = ""
    type: str = ""
    archived_on: str = ""
    content_type: str = ""


def _q(s: str) -> str:
    return urllib.parse.quote(str(s), safe="")


class Archive:
    def __init__(self, client: Client, token: str, base_url: str = DEFAULT_BASE_URL):
        self.client = client
        self.token = token
        self.base = base_url.rstrip("/")

    def _get(self, path: str):
        return self.client.get_json(self.base + path, self.token)

    def owner(self) -> str:
        owner = self._get("/bkauth/api/account").get("smartId")
        if not owner:
            raise RuntimeError("the account has no smartId (archive owner id)")
        return owner

    def documents(self, owner: str) -> Iterator[Document]:
        """Every file in every folder, depth first."""
        seen: set[str] = set()
        roots = self._get(f"{ARCHIVE}/root-level-folders-for/{_q(owner)}")
        stack = [(r["identifier"], r.get("name") or "") for r in roots]
        while stack:
            folder_id, folder_name = stack.pop()
            if folder_id in seen:
                continue
            seen.add(folder_id)
            try:
                folder = self._get(f"{ARCHIVE}/get-folder-by-identifier/{_q(owner)}/{_q(folder_id)}")
            except HttpError as e:
                if e.status == 404:  # a folder removed between two calls
                    log.warning("folder vanished while listing: %s", e)
                    continue
                raise
            name = folder.get("folderName") or folder_name
            for item in folder.get("items") or []:
                if item.get("itemType") == "FILE":
                    yield Document(
                        identifier=item["identifier"],
                        name=item.get("name") or item["identifier"],
                        folder=name,
                        sender=item.get("sender") or "",
                        type=item.get("type") or "",
                        archived_on=item.get("archivedOn") or "",
                        content_type=item.get("contentType") or "",
                    )
                elif item.get("identifier"):
                    # Sub-folders: anything that is not a file.
                    stack.append((item["identifier"], item.get("name") or ""))

    def download(self, owner: str, doc: Document) -> bytes:
        headers, body = self.client.get_bytes(
            f"{self.base}{ARCHIVE}/document/{_q(owner)}/{_q(doc.identifier)}/download", self.token
        )
        ctype = next((v for k, v in headers.items() if k.lower() == "content-type"), "")
        if "pdf" in (doc.content_type + ctype).lower() and not body.startswith(b"%PDF-"):
            raise RuntimeError(f"download of {doc.identifier} is not a PDF ({ctype or 'no content type'})")
        return body
