"""HMAC-signed client for the lotus/v1 WordPress endpoint (stdlib urllib only).

Signed calls run as the low-privilege lotus_bot user. Public reads (search,
post meta, latest revision id, front-end pages) use core REST or plain GETs and
never carry credentials. After staging, the client checks that WordPress hashed
the changeset to the same SHA-256 the orchestrator computed: an approval token
is only ever minted for a hash both sides agree on.

A tenant's WordPress is less trusted than the orchestrator, so the client only
ever fetches URLs on the configured site: the preview URL is built from the
returned token, links from core REST must be on the site's origin, and
redirects are followed only within it. Page text later reaches an LLM prompt.
"""

from __future__ import annotations

import html
import json
import re
import secrets
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote, urlencode, urljoin, urlsplit

from .canonical import changeset_sha256
from .compiler import PostState
from .models import StagedChangeset
from .signing import HEADER_KEY_ID, HEADER_NONCE, HEADER_SIGNATURE, HEADER_TIMESTAMP, KEY_ID, sign

API = "/lotus/v1"
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 3
_TAGS = re.compile(r"<[^>]+>")
_PREVIEW_TOKEN = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]  # lower-case names
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8")) if self.body else None

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class Transport(Protocol):
    def __call__(self, method: str, url: str, headers: dict[str, str], body: bytes) -> HttpResponse: ...


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Redirects come back as 3xx responses; WordPressClient.fetch() decides which to follow."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class UrllibTransport:
    """Real HTTP. Honours HTTPS_PROXY and SSL_CERT_FILE; TLS verification is always on."""

    def __init__(self, timeout: float = 15.0):
        self.timeout = timeout
        context = ssl.create_default_context()
        self._opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context), _NoRedirects())

    def __call__(self, method: str, url: str, headers: dict[str, str], body: bytes) -> HttpResponse:
        request = urllib.request.Request(url, data=body or None, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                return HttpResponse(response.status, _lower(response.headers.items()), _read_capped(response))
        except urllib.error.HTTPError as error:
            return HttpResponse(error.code, _lower(error.headers.items()), _read_capped(error))
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            raise TransportError(0, "lotus_unreachable", f"{method} {url}: {error}") from error


class WordPressError(RuntimeError):
    def __init__(self, status: int, code: str, message: str, data: dict[str, Any] | None = None):
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.data = data or {}


class InvalidChangeset(WordPressError):
    """400 lotus_invalid: the server-side validator rejected one or more ops."""

    @property
    def errors(self) -> list[dict[str, Any]]:
        return list(self.data.get("errors", []))


class SignatureRejected(WordPressError):
    """401: lotus_stale, lotus_replay or lotus_bad_signature."""


class ApprovalRejected(WordPressError):
    """403: lotus_approval_invalid or lotus_approval_replay."""


class Conflict(WordPressError):
    """409: lotus_conflict (site drifted since staging) or lotus_bad_state."""


class NotConfigured(WordPressError):
    """503 lotus_not_configured: a secret is missing on the site (or lotus_bot_conflict: the bot account is not ours)."""


class Busy(WordPressError):
    """503 lotus_busy: another publish or rollback holds the lock. Nothing was applied; retry."""


class HashMismatch(WordPressError):
    """WordPress hashed the changeset differently from the orchestrator."""


class TransportError(WordPressError):
    """WordPress could not be reached, or the response was lost. The outcome of a write is unknown."""


class OffSiteUrl(WordPressError):
    """A URL to fetch is not on the configured site (SSRF guard)."""


_ERRORS: dict[int, type[WordPressError]] = {
    400: InvalidChangeset,
    401: SignatureRejected,
    403: ApprovalRejected,
    409: Conflict,
    503: NotConfigured,
}
_ERRORS_BY_CODE: dict[str, type[WordPressError]] = {"lotus_busy": Busy}


@dataclass(frozen=True)
class ContentRef:
    post_id: int
    subtype: str
    title: str
    url: str


@dataclass(frozen=True)
class PostSnapshot:
    post_id: int
    subtype: str
    title: str
    url: str
    text: str
    meta_desc: str
    latest_revision: int


class WordPressClient:
    def __init__(
        self,
        site_url: str,
        secret: str,
        *,
        key_id: str = KEY_ID,
        rest_style: str = "pretty",
        transport: Transport | None = None,
        clock: Callable[[], float] = time.time,
        nonce_factory: Callable[[], str] = lambda: secrets.token_hex(16),
    ):
        if rest_style not in ("pretty", "plain"):
            raise ValueError("rest_style must be 'pretty' (/wp-json/...) or 'plain' (?rest_route=...)")
        self.site_url = site_url.rstrip("/")
        self._secret = secret
        self._key_id = key_id
        self._rest_style = rest_style
        self._transport = transport or UrllibTransport()
        self._clock = clock
        self._nonce = nonce_factory
        self._subtypes: dict[int, str] = {}

    # --- signed lotus/v1 calls ---------------------------------------------------

    def get_settings(self) -> dict[str, str]:
        return dict(self._signed("GET", f"{API}/settings")["settings"])

    def stage_changeset(self, cr_id: str, ops: list[dict[str, Any]]) -> StagedChangeset:
        expected = changeset_sha256(ops)
        data = self._signed("POST", f"{API}/changesets", {"cr_id": cr_id, "ops": ops})
        if data.get("sha256") != expected:
            raise HashMismatch(200, "lotus_hash_mismatch", f"server hashed {data.get('sha256')}, expected {expected}")
        token = str(data.get("preview_token", ""))
        if not _PREVIEW_TOKEN.fullmatch(token):
            raise WordPressError(201, "lotus_bad_response", "staging did not return a preview token")
        return StagedChangeset(
            id=data["id"],
            sha256=data["sha256"],
            ops=ops,
            preview_url=f"{self.site_url}/?lotus_preview={token}",  # never the URL the site sent back
            expires_at=int(data["expires_at"]),
            status=data["status"],
        )

    def get_changeset(self, cs_id: str) -> dict[str, Any]:
        return self._signed("GET", f"{API}/changesets/{cs_id}")

    def publish(self, cs_id: str, approval_token: str) -> dict[str, Any]:
        return self._signed("POST", f"{API}/changesets/{cs_id}/publish", {"approval_token": approval_token})

    def rollback(self, cs_id: str) -> dict[str, Any]:
        return self._signed("POST", f"{API}/changesets/{cs_id}/rollback", {})

    # --- public reads (no credentials) --------------------------------------------

    def search_content(self, query: str, per_page: int = 10) -> list[ContentRef]:
        params = {"search": query, "per_page": str(per_page), "type": "post"}
        results = self._public_json("/wp/v2/search", params)
        refs = []
        for item in results:
            if item.get("subtype") in ("page", "post"):
                self._subtypes[int(item["id"])] = item["subtype"]
                refs.append(
                    ContentRef(int(item["id"]), item["subtype"], _plain(item.get("title", "")), item.get("url", ""))
                )
        return refs

    def get_post(self, post_id: int) -> PostSnapshot:
        """Public view of a page or post (searched posts know their type; others try both)."""
        candidates = [self._subtypes[post_id]] if post_id in self._subtypes else ["page", "post"]
        for subtype in candidates:
            try:
                data = self._public_json(f"/wp/v2/{subtype}s/{post_id}", {})
                break
            except WordPressError as exc:
                if exc.status != 404 or subtype == candidates[-1]:
                    raise
        self._subtypes[post_id] = subtype
        links = data.get("_links", {}).get("predecessor-version", [])
        return PostSnapshot(
            post_id=post_id,
            subtype=subtype,
            title=_plain(data.get("title", {}).get("rendered", "")),
            url=data.get("link", ""),
            text=_plain(data.get("content", {}).get("rendered", "")),
            meta_desc=str((data.get("meta") or {}).get("lotus_meta_desc", "")),
            latest_revision=int(links[0]["id"]) if links else 0,
        )

    def post_state(self, post_id: int) -> PostState:
        snapshot = self.get_post(post_id)
        return PostState(meta_desc=snapshot.meta_desc, latest_revision=snapshot.latest_revision)

    def fetch(self, url: str) -> HttpResponse:
        """Unauthenticated GET of a front-end URL on this site (previews, smoke tests)."""
        for _ in range(MAX_REDIRECTS + 1):
            if not self.on_site(url):
                raise OffSiteUrl(0, "lotus_off_site_url", f"refusing to fetch {url!r}: not on {self.site_url}")
            response = self._transport("GET", url, {"Accept": "text/html"}, b"")
            location = response.headers.get("location")
            if response.status not in (301, 302, 303, 307, 308) or not location:
                return response
            url = urljoin(url, location)
        raise OffSiteUrl(0, "lotus_redirect_loop", f"more than {MAX_REDIRECTS} redirects from {url!r}")

    def on_site(self, url: str) -> bool:
        """Same scheme, host and port as the configured site URL."""
        site, target = urlsplit(self.site_url), urlsplit(url)
        return (target.scheme, target.netloc.lower()) == (site.scheme, site.netloc.lower())

    # --- plumbing ---------------------------------------------------------------------

    def rest_url(self, route: str, params: dict[str, str] | None = None) -> str:
        params = params or {}
        if self._rest_style == "pretty":
            query = f"?{urlencode(params)}" if params else ""
            return f"{self.site_url}/wp-json{route}{query}"
        extra = f"&{urlencode(params)}" if params else ""
        return f"{self.site_url}/?rest_route={quote(route, safe='/')}{extra}"

    def _signed(self, method: str, route: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = b"" if payload is None else json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        timestamp = str(int(self._clock()))
        nonce = self._nonce()
        headers = {
            "Accept": "application/json",
            HEADER_KEY_ID: self._key_id,
            HEADER_TIMESTAMP: timestamp,
            HEADER_NONCE: nonce,
            HEADER_SIGNATURE: sign(self._secret, method, route, timestamp, nonce, body),
        }
        if payload is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        return _decode(self._transport(method, self.rest_url(route), headers, body))

    def _public_json(self, route: str, params: dict[str, str]) -> Any:
        return _decode(self._transport("GET", self.rest_url(route, params), {"Accept": "application/json"}, b""))


def _decode(response: HttpResponse) -> Any:
    try:
        data = response.json()
    except (UnicodeDecodeError, json.JSONDecodeError):
        data = None
    if 200 <= response.status < 300:
        if data is None:
            raise WordPressError(response.status, "lotus_bad_response", "expected a JSON body")
        return data
    error = data if isinstance(data, dict) else {}
    code = str(error.get("code", "http_error"))
    cls = _ERRORS_BY_CODE.get(code) or _ERRORS.get(response.status, WordPressError)
    raise cls(response.status, code, str(error.get("message", "")), error.get("data"))


def _read_capped(response: Any) -> bytes:
    body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise TransportError(0, "lotus_response_too_large", f"response larger than {MAX_RESPONSE_BYTES} bytes")
    return body


def _plain(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("rendered", "")
    return " ".join(html.unescape(_TAGS.sub(" ", str(value))).split())


def _lower(items: Any) -> dict[str, str]:
    return {name.lower(): value for name, value in items}
