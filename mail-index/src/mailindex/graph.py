"""Microsoft Graph access: delegated sign-in (device code) and a small HTTP client.

Only the delegated scopes below are requested, so the app can read your own
mailbox and nothing else. Tokens are cached in the macOS Keychain.
"""

from __future__ import annotations

import os
import time
from typing import Any, Iterator

import requests

from .config import Config, data_dir

GRAPH = "https://graph.microsoft.com/v1.0"
SCOPES = ["Mail.Read", "User.Read"]  # MSAL adds offline_access/openid itself


class GraphError(RuntimeError):
    def __init__(self, status: int, body: str):
        super().__init__(f"Graph error {status}: {body[:500]}")
        self.status = status
        self.body = body


def _token_cache():
    import msal_extensions

    location = str(data_dir() / "token_cache.bin")
    try:
        persistence = msal_extensions.build_encrypted_persistence(location)
    except Exception as exc:  # no Keychain / libsecret available
        if os.environ.get("MAILINDEX_ALLOW_PLAINTEXT_TOKEN_CACHE") == "1":
            persistence = msal_extensions.FilePersistence(location)
        else:
            raise SystemExit(
                "Could not open an encrypted token cache "
                f"({exc}). On macOS this uses the Keychain."
            ) from exc
    return msal_extensions.PersistedTokenCache(persistence)


def _app(cfg: Config):
    import msal

    if not cfg.tenant_id or not cfg.client_id:
        raise SystemExit("Set graph.tenant_id and graph.client_id in config.toml first.")
    return msal.PublicClientApplication(
        cfg.client_id,
        authority=f"https://login.microsoftonline.com/{cfg.tenant_id}",
        token_cache=_token_cache(),
    )


def login(cfg: Config) -> str:
    """Interactive device-code sign-in. Returns the signed-in account name."""
    app = _app(cfg)
    flow = app.initiate_device_flow(scopes=SCOPES)
    if "user_code" not in flow:
        raise SystemExit(f"Could not start sign-in: {flow.get('error_description', flow)}")
    print(flow["message"], flush=True)
    result = app.acquire_token_by_device_flow(flow)
    if "access_token" not in result:
        raise SystemExit(f"Sign-in failed: {result.get('error_description', result)}")
    return result.get("id_token_claims", {}).get("preferred_username", "unknown")


def access_token(cfg: Config) -> str:
    app = _app(cfg)
    accounts = app.get_accounts()
    if not accounts:
        raise SystemExit("Not signed in. Run 'mailindex login'.")
    result = app.acquire_token_silent(SCOPES, account=accounts[0])
    if not result or "access_token" not in result:
        raise SystemExit("Sign-in has expired. Run 'mailindex login' again.")
    return result["access_token"]


class GraphClient:
    """Thin wrapper with retry on throttling. `token_provider` returns a bearer token."""

    PREFER = 'odata.maxpagesize=50, outlook.body-content-type="text", IdType="ImmutableId"'

    def __init__(self, token_provider, session: requests.Session | None = None):
        self._token_provider = token_provider
        self._session = session or requests.Session()

    def get(self, url: str, params: dict | None = None) -> dict[str, Any]:
        if not url.startswith("http"):
            url = GRAPH + url
        for attempt in range(6):
            resp = self._session.get(
                url,
                params=params,
                headers={
                    "Authorization": f"Bearer {self._token_provider()}",
                    "Prefer": self.PREFER,
                },
                timeout=60,
            )
            if resp.status_code in (429, 503, 504):
                wait = int(resp.headers.get("Retry-After", 2 ** attempt))
                time.sleep(min(wait, 120))
                continue
            if resp.status_code >= 400:
                raise GraphError(resp.status_code, resp.text)
            return resp.json()
        raise GraphError(429, "Throttled repeatedly by Microsoft Graph")

    def get_bytes(self, url: str) -> bytes:
        """Raw content (e.g. a large attachment's $value)."""
        if not url.startswith("http"):
            url = GRAPH + url
        for attempt in range(6):
            resp = self._session.get(url, headers={"Authorization": f"Bearer {self._token_provider()}"},
                                     timeout=300)
            if resp.status_code in (429, 503, 504):
                time.sleep(min(int(resp.headers.get("Retry-After", 2 ** attempt)), 120))
                continue
            if resp.status_code >= 400:
                raise GraphError(resp.status_code, resp.text)
            return resp.content
        raise GraphError(429, "Throttled repeatedly by Microsoft Graph")

    def paged(self, url: str, params: dict | None = None) -> Iterator[dict[str, Any]]:
        page = self.get(url, params)
        while True:
            yield from page.get("value", [])
            nxt = page.get("@odata.nextLink")
            if not nxt:
                return
            page = self.get(nxt)

    def list_folders(self) -> list[dict[str, Any]]:
        """All mail folders, depth first, each with a slash-separated path."""
        out: list[dict[str, Any]] = []

        def walk(url: str, prefix: str) -> None:
            for f in self.paged(url, {"$top": "100", "includeHiddenFolders": "false"}):
                path = f"{prefix}/{f['displayName']}" if prefix else f["displayName"]
                out.append({"id": f["id"], "displayName": f["displayName"], "path": path})
                if f.get("childFolderCount", 0):
                    walk(f"/me/mailFolders/{f['id']}/childFolders", path)

        walk("/me/mailFolders", "")
        return out
