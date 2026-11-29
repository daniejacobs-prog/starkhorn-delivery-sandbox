"""Microsoft Graph access: delegated sign-in (device code) and a small HTTP client.

Only the delegated scopes below are requested, so the app can read your own
mailbox and calendar and nothing else. Tokens are cached in the macOS Keychain.
"""

from __future__ import annotations

import functools
import os
import time
from collections.abc import Iterator
from email.utils import parsedate_to_datetime
from typing import Any

import requests

from .config import Config, data_dir

GRAPH = "https://graph.microsoft.com/v1.0"
SCOPES = ["Mail.Read", "Calendars.Read", "User.Read"]  # MSAL adds offline_access/openid


class GraphError(RuntimeError):
    def __init__(self, status: int, body: str):
        super().__init__(f"Graph error {status}: {body[:300]}")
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
                f"Could not open an encrypted token cache ({exc}). On macOS this uses the Keychain."
            ) from exc
    return msal_extensions.PersistedTokenCache(persistence)


@functools.lru_cache(maxsize=1)
def _app(tenant_id: str, client_id: str):
    import msal

    if not tenant_id or not client_id:
        raise SystemExit("Set graph.tenant_id and graph.client_id in config.toml first.")
    return msal.PublicClientApplication(
        client_id,
        authority=f"https://login.microsoftonline.com/{tenant_id}",
        token_cache=_token_cache(),
    )


def login(cfg: Config) -> str:
    app = _app(cfg.tenant_id, cfg.client_id)
    flow = app.initiate_device_flow(scopes=SCOPES)
    if "user_code" not in flow:
        raise SystemExit(f"Could not start sign-in: {flow.get('error_description', flow)}")
    print(flow["message"], flush=True)
    result = app.acquire_token_by_device_flow(flow)
    if "access_token" not in result:
        raise SystemExit(f"Sign-in failed: {result.get('error_description', result)}")
    return result.get("id_token_claims", {}).get("preferred_username", "unknown")


class TokenProvider:
    """Returns a valid access token, refreshing silently a few minutes before expiry."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._token: str | None = None
        self._expires = 0.0

    def __call__(self) -> str:
        if self._token and time.time() < self._expires - 300:
            return self._token
        app = _app(self.cfg.tenant_id, self.cfg.client_id)
        accounts = app.get_accounts()
        if not accounts:
            raise SystemExit("Not signed in. Run 'mailindex login'.")
        result = app.acquire_token_silent(SCOPES, account=accounts[0])
        if not result or "access_token" not in result:
            raise SystemExit("Sign-in has expired or needs new permissions. Run 'mailindex login'.")
        token: str = result["access_token"]
        self._token, self._expires = token, time.time() + int(result.get("expires_in", 3600))
        return token


def _retry_after(resp, attempt: int) -> float:
    value = resp.headers.get("Retry-After")
    if value:
        try:
            return float(value)
        except ValueError:
            try:
                return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
            except (TypeError, ValueError):
                pass
    return float(2**attempt)


class GraphClient:
    """Thin wrapper with retries on throttling, server errors and dropped connections."""

    PREFER = 'odata.maxpagesize=100, outlook.body-content-type="text", IdType="ImmutableId", outlook.timezone="UTC"'
    RETRY_STATUS = {429, 500, 502, 503, 504}

    def __init__(self, token_provider, session: requests.Session | None = None):
        self._token = token_provider
        self._session = session or requests.Session()

    def _request(self, url: str, params: dict | None, raw: bool):
        if not url.startswith("http"):
            url = GRAPH + url
        last: Exception | None = None
        for attempt in range(6):
            try:
                resp = self._session.get(
                    url,
                    params=params,
                    timeout=300 if raw else 90,
                    headers={"Authorization": f"Bearer {self._token()}", "Prefer": self.PREFER},
                )
            except requests.RequestException as exc:
                last = exc
                time.sleep(min(2**attempt, 60))
                continue
            if resp.status_code in self.RETRY_STATUS:
                last = GraphError(resp.status_code, resp.text)
                time.sleep(min(_retry_after(resp, attempt), 120))
                continue
            if resp.status_code >= 400:
                raise GraphError(resp.status_code, resp.text)
            return resp.content if raw else resp.json()
        if isinstance(last, GraphError):
            raise last
        raise GraphError(0, f"Network failure after retries: {last}")

    def get(self, url: str, params: dict | None = None) -> dict[str, Any]:
        return self._request(url, params, raw=False)

    def get_bytes(self, url: str) -> bytes:
        return self._request(url, None, raw=True)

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
            for f in self.paged(url, {"$top": "100", "includeHiddenFolders": "true"}):
                path = f"{prefix}/{f['displayName']}" if prefix else f["displayName"]
                out.append({"id": f["id"], "displayName": f["displayName"], "path": path})
                if f.get("childFolderCount", 0):
                    walk(f"/me/mailFolders/{f['id']}/childFolders", path)

        walk("/me/mailFolders", "")
        return out

    def calendar_view(self, start_iso: str, end_iso: str) -> list[dict[str, Any]]:
        return list(
            self.paged(
                "/me/calendarView",
                {
                    "startDateTime": start_iso,
                    "endDateTime": end_iso,
                    "$top": "100",
                    "$select": "id,subject,start,end,location,organizer,attendees,webLink,isCancelled",
                },
            )
        )
