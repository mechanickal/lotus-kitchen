"""In-process fake of a WordPress site running the Lotus theme and the lotus/v1 mu-plugin.

It implements the lotus/v1 contract (signature checks, staging, preview,
publish, rollback, drift conflicts) plus the few public core REST reads the
orchestrator uses, so the whole pipeline runs offline in unit tests and evals.
It is a test double: the real PHP plugin is tested separately against a real
WordPress install. It plugs into WordPressClient as its HTTP transport.
"""

from __future__ import annotations

import copy
import hashlib
import html
import json
import re
import secrets
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from . import approval, theme
from .blocks import ALLOWED_SHORTCODE, validate_markup
from .canonical import CanonicalError, canonical_json, changeset_sha256
from .catalog import Catalog, is_plain_text, survives_sanitize_text_field
from .config import Clock, Tenant, unix
from .signing import MAX_SKEW_SECONDS, NONCE_PATTERN, NONCE_TTL_SECONDS, signature_matches
from .wp_client import HttpResponse, WordPressClient

PREVIEW_TTL_SECONDS = 24 * 3600
META_KEY = "lotus_meta_desc"
OP_FIELDS = {
    "set_setting": {"op", "key", "from", "to"},
    "set_post_meta": {"op", "post_id", "key", "from", "to"},
    "upsert_post_blocks": {"op", "post_id", "base_rev", "content"},
}
# get_search_stopwords() from WordPress core.
WP_SEARCH_STOPWORDS = frozenset(
    "about an are as at be by com for from how in is it of on or that the this to was what when where who will with www".split()
)
_ROUTES = [
    ("GET", re.compile(r"/lotus/v1/settings"), "_settings"),
    ("POST", re.compile(r"/lotus/v1/changesets"), "_stage"),
    ("GET", re.compile(r"/lotus/v1/changesets/(cs_[0-9a-f]{12})"), "_changeset"),
    ("POST", re.compile(r"/lotus/v1/changesets/(cs_[0-9a-f]{12})/publish"), "_publish"),
    ("POST", re.compile(r"/lotus/v1/changesets/(cs_[0-9a-f]{12})/rollback"), "_rollback"),
]
_BLOCK_COMMENT = re.compile(r"<!--\s+/?wp:[^>]*-->")


@dataclass
class FakePost:
    id: int
    type: str
    slug: str
    title: str
    content: str
    meta_desc: str = ""
    revisions: list[int] = field(default_factory=list)

    @property
    def latest_revision(self) -> int:
        return self.revisions[-1] if self.revisions else 0


@dataclass
class FakeChangeset:
    id: str
    cr_id: str
    sha256: str
    ops: list[dict[str, Any]]
    token_hash: str
    created_at: int
    expires_at: int
    status: str = "staged"
    published_at: int | None = None
    snapshot: dict[str, Any] = field(default_factory=dict)
    audit: list[dict[str, Any]] = field(default_factory=list)
    base_hashes: dict[int, str] = field(default_factory=dict)  # post content when staged
    published_hashes: dict[int, str] = field(default_factory=dict)  # post content just after publish


def _p(text: str) -> str:
    return f"<!-- wp:paragraph --><p>{text}</p><!-- /wp:paragraph -->"


def _promo(kind: str) -> str:
    return f'<!-- wp:shortcode -->[lotus_promo type="{kind}"]<!-- /wp:shortcode -->'


def seed_posts(name: str = "Lotus Kitchen") -> list[FakePost]:
    """The demo pages from site-inventory.json, plus one post that hard-codes "$10".
    `name` is the restaurant's name, so a second demo tenant's fake site is not about Lotus Kitchen."""
    posts = [
        FakePost(
            7,
            "page",
            "lunch-menu",
            "Lunch Menu",
            _p("Hawker favourites, refined. Our weekday lunch menu pairs a main with a drink.") + _promo("lunch"),
            "Weekday lunch at Lotus Kitchen on Orchard Road: hawker favourites, refined.",
            [107],
        ),
        FakePost(
            8,
            "page",
            "weekend-brunch",
            "Weekend Brunch",
            _p("Slow mornings, big tables. Our weekend brunch menu is made for sharing.") + _promo("brunch"),
            "Weekend brunch at Lotus Kitchen: shared plates and slow mornings.",
            [108],
        ),
        FakePost(9, "page", "desserts", "Desserts", _p("Our dessert menu: mochi, tiramisu, lava cake."), "", [109]),
        FakePost(10, "page", "book", "Book a Table", _p("Book a table at Lotus Kitchen on Orchard Road."), "", [110]),
        FakePost(
            41,
            "post",
            "autumn-lunch-is-back",
            "Autumn Lunch Is Back",
            _p("Autumn lunch is back at Lotus Kitchen: our $10 lunch set comes with a main and a kopi."),
            "",
            [141],
        ),
    ]
    if name != "Lotus Kitchen":
        for post in posts:
            post.content = post.content.replace("Lotus Kitchen", name)
            post.meta_desc = post.meta_desc.replace("Lotus Kitchen", name)
    return posts


class FakeWordPress:
    def __init__(
        self,
        *,
        catalog: Catalog,
        clock: Clock,
        pipeline_secret: str | None,
        approval_secret: str | None,
        tenant: Tenant | None = None,
        settings: dict[str, str] | None = None,
        posts: list[FakePost] | None = None,
    ):
        self.catalog = catalog
        self.clock = clock
        self.tenant = tenant or Tenant()
        self.home_url = self.tenant.site_url.rstrip("/")
        self._pipeline_secret = pipeline_secret
        self._approval_secret = approval_secret
        self.option: dict[str, str] = dict(settings or {})  # lotus_settings_live
        self.posts = {post.id: post for post in (posts if posts is not None else seed_posts(self.tenant.name))}
        self.changesets: dict[str, FakeChangeset] = {}
        self.publish_log: list[dict[str, Any]] = []
        self._nonces: dict[str, int] = {}
        self._used_jtis: set[str] = set()
        self._next_revision = 200

    # --- transport entry point ------------------------------------------------------

    def __call__(self, method: str, url: str, headers: dict[str, str], body: bytes) -> HttpResponse:
        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        path = parts.path or "/"
        if path.startswith("/wp-json/"):
            route = path[len("/wp-json") :]
        elif "rest_route" in query:
            route = query.pop("rest_route")
        else:
            return self._front(path, query) if method == "GET" else _error(405, "method_not_allowed", "")
        if route.startswith("/lotus/v1/"):
            return self._lotus(method, route, {k.lower(): v for k, v in headers.items()}, body)
        if route.startswith("/wp/v2/") and method == "GET":
            return self._core(route, query)
        return _error(404, "rest_no_route", "No route was found matching the URL and request method.")

    # --- state helpers ------------------------------------------------------------------

    def live_settings(self) -> dict[str, str]:
        return {**self.catalog.defaults(), **self.option}

    def _now(self) -> int:
        return unix(self.clock)

    def _today(self) -> date:
        return self.tenant.local_now(self.clock).date()

    # --- lotus/v1 -----------------------------------------------------------------------

    def _lotus(self, method: str, route: str, headers: dict[str, str], body: bytes) -> HttpResponse:
        found = [
            (m, handler) for verb, pattern, handler in _ROUTES if verb == method and (m := pattern.fullmatch(route))
        ]
        if not found:
            return _error(404, "rest_no_route", "No route was found matching the URL and request method.")
        match, handler = found[0]
        if not self._pipeline_secret:
            return _error(503, "lotus_not_configured", "LOTUS_PIPELINE_SECRET is not defined.")
        denied = self._authenticate(method, route, headers, body)
        if denied:
            return denied
        try:
            payload = json.loads(body) if body else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            return _invalid([{"op_index": -1, "field": "body", "reason": "not_json"}])
        return getattr(self, handler)(payload, *match.groups())

    def _authenticate(self, method: str, route: str, headers: dict[str, str], body: bytes) -> HttpResponse | None:
        timestamp, nonce = headers.get("x-lotus-timestamp", ""), headers.get("x-lotus-nonce", "")
        signature = headers.get("x-lotus-signature", "")
        if headers.get("x-lotus-key-id") != "default" or not timestamp.isdigit() or not NONCE_PATTERN.fullmatch(nonce):
            return _error(401, "lotus_bad_signature", "Missing or malformed signature headers.")
        now = self._now()
        if abs(now - int(timestamp)) > MAX_SKEW_SECONDS:
            return _error(401, "lotus_stale", "Request timestamp is outside the allowed window.")
        if not signature_matches(self._pipeline_secret, method, route, timestamp, nonce, body, signature):
            return _error(401, "lotus_bad_signature", "Signature does not match.")
        # Only a correctly signed request may consume a nonce (same order as the PHP plugin).
        self._nonces = {n: at for n, at in self._nonces.items() if now - at <= NONCE_TTL_SECONDS}
        if nonce in self._nonces:
            return _error(401, "lotus_replay", "Nonce already used.")
        self._nonces[nonce] = now
        return None

    def _settings(self, payload: dict[str, Any]) -> HttpResponse:
        return _json(200, {"schema_version": self.catalog.schema_version, "settings": self.live_settings()})

    def _stage(self, payload: Any) -> HttpResponse:
        if not isinstance(payload, dict):
            return _invalid([{"op_index": -1, "field": "body", "reason": "not_an_object"}])
        cr_id, ops = payload.get("cr_id"), payload.get("ops")
        errors = []
        if not isinstance(cr_id, str) or not cr_id:
            errors.append({"op_index": -1, "field": "cr_id", "reason": "required"})
        if not isinstance(ops, list) or not 1 <= len(ops) <= 20:
            errors.append({"op_index": -1, "field": "ops", "reason": "between 1 and 20 ops required"})
            ops = []
        for index, op in enumerate(ops):
            errors.extend(self._op_errors(index, op))
        if not errors:
            try:
                canonical_json(ops)
            except CanonicalError as exc:
                errors.append({"op_index": -1, "field": "ops", "reason": str(exc)})
        if errors:
            return _invalid(errors)
        conflicts = self._conflicts(ops)
        if conflicts:
            return _conflict(conflicts)

        now, token = self._now(), secrets.token_hex(32)
        changeset = FakeChangeset(
            id=f"cs_{secrets.token_hex(6)}",
            cr_id=cr_id,
            sha256=changeset_sha256(ops),
            ops=copy.deepcopy(ops),
            token_hash=hashlib.sha256(token.encode()).hexdigest(),
            created_at=now,
            expires_at=now + PREVIEW_TTL_SECONDS,
            base_hashes=self._content_hashes(ops),
        )
        changeset.audit.append({"at": now, "actor": "lotus_bot", "action": "staged", "detail": {"cr_id": cr_id}})
        self.changesets[changeset.id] = changeset
        return _json(
            201,
            {
                "id": changeset.id,
                "sha256": changeset.sha256,
                "status": "staged",
                "preview_token": token,
                "preview_url": f"{self.home_url}/?lotus_preview={token}",
                "expires_at": changeset.expires_at,
            },
        )

    def _changeset(self, payload: Any, cs_id: str) -> HttpResponse:
        changeset = self.changesets.get(cs_id)
        if changeset is None:
            return _error(404, "lotus_not_found", "Unknown changeset.")
        return _json(
            200,
            {
                "id": changeset.id,
                "cr_id": changeset.cr_id,
                "sha256": changeset.sha256,
                "status": changeset.status,
                "ops": changeset.ops,
                "created_at": changeset.created_at,
                "published_at": changeset.published_at,
            },
        )

    def _publish(self, payload: Any, cs_id: str) -> HttpResponse:
        changeset = self.changesets.get(cs_id)
        if changeset is None:
            return _error(404, "lotus_not_found", "Unknown changeset.")
        if not self._approval_secret:
            return _error(503, "lotus_not_configured", "LOTUS_APPROVAL_SECRET is not defined.")
        token = payload.get("approval_token") if isinstance(payload, dict) else None
        try:
            claims = approval.verify(
                token if isinstance(token, str) else "",
                self._approval_secret,
                tid=self.tenant.tenant_id,
                aud=self.tenant.site_id,
                cs_id=changeset.id,
                cs_sha256=changeset.sha256,
                now=self._now(),
            )
        except approval.ApprovalError as exc:
            return _error(403, "lotus_approval_invalid", str(exc))
        # Same order as the plugin: the token is spent only once every check has passed.
        if claims.jti in self._used_jtis:
            return _error(403, "lotus_approval_replay", "Approval token already used.")
        if changeset.status != "staged":
            return _error(409, "lotus_bad_state", f"Changeset is {changeset.status}.")
        if self._now() >= changeset.expires_at:
            return _error(409, "lotus_preview_expired", "The preview has expired; stage the change again.")
        conflicts = self._conflicts(changeset.ops, changeset.base_hashes)
        if conflicts:
            return _conflict(conflicts)
        self._used_jtis.add(claims.jti)

        changeset.snapshot = self._apply(changeset.ops)
        changeset.published_hashes = self._content_hashes(changeset.ops)
        now = self._now()
        changeset.status, changeset.published_at = "published", now
        changeset.audit.append(
            {"at": now, "actor": f"founder:{claims.sub}", "action": "published", "detail": {"jti": claims.jti}}
        )
        self.publish_log.append({"cs": changeset.id, "sub": claims.sub, "jti": claims.jti, "at": now})
        return _json(200, {"id": changeset.id, "status": "published", "applied_at": now})

    def _rollback(self, payload: Any, cs_id: str) -> HttpResponse:
        changeset = self.changesets.get(cs_id)
        if changeset is None:
            return _error(404, "lotus_not_found", "Unknown changeset.")
        if changeset.status != "published":
            return _error(409, "lotus_bad_state", f"Changeset is {changeset.status}.")
        drifted = self._rollback_conflicts(changeset)
        if drifted:
            return _conflict(drifted, "The site changed after this changeset was published.")
        self._restore(changeset.snapshot)
        changeset.status = "rolled_back"
        changeset.audit.append({"at": self._now(), "actor": "lotus_bot", "action": "rolled_back", "detail": {}})
        return _json(200, {"id": changeset.id, "status": "rolled_back"})

    # --- validation, drift, apply ----------------------------------------------------------

    def _op_errors(self, index: int, op: Any) -> list[dict[str, Any]]:
        def err(field_name: str, reason: str) -> dict[str, Any]:
            return {"op_index": index, "field": field_name, "reason": reason}

        if not isinstance(op, dict) or op.get("op") not in OP_FIELDS:
            return [err("op", "unknown_op")]
        unexpected = set(op) - OP_FIELDS[op["op"]]
        missing = OP_FIELDS[op["op"]] - set(op)
        errors = [err(name, "unexpected_field") for name in sorted(unexpected)]
        errors += [err(name, "required") for name in sorted(missing)]
        if errors:
            return errors
        if op["op"] == "set_setting":
            if not isinstance(op["from"], str):
                errors.append(err("from", "not_a_string"))
            reasons = self.catalog.validate(op["key"], op["to"])
            return errors + [err("key" if reason == "unknown_key" else "to", reason) for reason in reasons]
        if not _is_int(op["post_id"]) or op["post_id"] not in self.posts:
            return [err("post_id", "unknown_post")]
        if op["op"] == "set_post_meta":
            if op["key"] != META_KEY:
                errors.append(err("key", "unknown_key"))
            if not isinstance(op["from"], str):
                errors.append(err("from", "not_a_string"))
            to = op["to"]
            if not isinstance(to, str):
                errors.append(err("to", "not_a_string"))
            elif len(to) > 155:
                errors.append(err("to", "too_long"))
            elif not is_plain_text(to):
                errors.append(err("to", "html_not_allowed"))
            elif not survives_sanitize_text_field(to):
                errors.append(err("to", "not_stored_verbatim"))
            return errors
        if not _is_int(op["base_rev"]) or op["base_rev"] < 0:
            errors.append(err("base_rev", "not_an_integer"))
        if not isinstance(op["content"], str):
            return errors + [err("content", "not_a_string")]
        return errors + [err("content", reason) for reason in validate_markup(op["content"])]

    def _conflicts(self, ops: list[dict[str, Any]], base_hashes: dict[int, str] | None = None) -> list[dict[str, Any]]:
        """Ops whose "from" / base_rev / staged content no longer match the site, in the plugin's error shape."""
        live = self.live_settings()
        conflicts = []
        for index, op in enumerate(ops):
            if op["op"] == "set_setting":
                field_name, current = "from", live.get(op["key"])
            elif op["op"] == "set_post_meta":
                field_name, current = "from", self.posts[op["post_id"]].meta_desc
            else:
                field_name, current = "base_rev", self.posts[op["post_id"]].latest_revision
            if op[field_name] != current:
                reason = f"changed on the site since planning; live value is {json.dumps(current, ensure_ascii=False)}"
                conflicts.append({"op_index": index, "field": field_name, "reason": reason})
            elif op["op"] == "upsert_post_blocks" and (base_hashes or {}).get(op["post_id"]) not in (
                None,
                _sha256(self.posts[op["post_id"]].content),
            ):
                reason = "the post content changed on the site since staging"
                conflicts.append({"op_index": index, "field": "base_rev", "reason": reason})
        return conflicts

    def _rollback_conflicts(self, changeset: FakeChangeset) -> list[dict[str, Any]]:
        """Targets that no longer hold what the changeset published (a later change would be undone)."""
        live = self.live_settings()
        drifted = []
        for index, op in enumerate(changeset.ops):
            if op["op"] == "set_setting":
                changed, field_name = live.get(op["key"]) != op["to"], "to"
            elif op["op"] == "set_post_meta":
                changed, field_name = self.posts[op["post_id"]].meta_desc != op["to"], "to"
            else:
                current = _sha256(self.posts[op["post_id"]].content)
                changed, field_name = changeset.published_hashes.get(op["post_id"]) != current, "content"
            if changed:
                reason = "changed on the site since this changeset was published"
                drifted.append({"op_index": index, "field": field_name, "reason": reason})
        return drifted

    def _content_hashes(self, ops: list[dict[str, Any]]) -> dict[int, str]:
        return {
            op["post_id"]: _sha256(self.posts[op["post_id"]].content) for op in ops if op["op"] == "upsert_post_blocks"
        }

    def _apply(self, ops: list[dict[str, Any]]) -> dict[str, Any]:
        snapshot: dict[str, Any] = {"settings": {}, "meta": {}, "content": {}}
        live = self.live_settings()
        for op in ops:
            if op["op"] == "set_setting":
                snapshot["settings"].setdefault(op["key"], live[op["key"]])
                self.option[op["key"]] = op["to"]
            elif op["op"] == "set_post_meta":
                post = self.posts[op["post_id"]]
                snapshot["meta"].setdefault(post.id, post.meta_desc)
                post.meta_desc = op["to"]
            else:
                post = self.posts[op["post_id"]]
                snapshot["content"].setdefault(post.id, post.content)
                self._update_content(post, op["content"])
        return snapshot

    def _restore(self, snapshot: dict[str, Any]) -> None:
        self.option.update(snapshot["settings"])
        for post_id, meta in snapshot["meta"].items():
            self.posts[post_id].meta_desc = meta
        for post_id, content in snapshot["content"].items():
            self._update_content(self.posts[post_id], content)

    def _update_content(self, post: FakePost, content: str) -> None:
        """wp_update_post(): new content plus a native revision."""
        post.content = content
        self._next_revision += 1
        post.revisions.append(self._next_revision)

    # --- preview + front end ------------------------------------------------------------------

    def _preview(self, token: str) -> FakeChangeset | None:
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        now = self._now()
        for changeset in self.changesets.values():
            if (
                changeset.status == "staged"
                and secrets.compare_digest(changeset.token_hash, token_hash)
                and now < changeset.expires_at
            ):
                return changeset
        return None

    def _front(self, path: str, query: dict[str, str]) -> HttpResponse:
        changeset = self._preview(query["lotus_preview"]) if query.get("lotus_preview") else None
        settings = self.live_settings()
        meta = {post_id: post.meta_desc for post_id, post in self.posts.items()}
        content = {post_id: post.content for post_id, post in self.posts.items()}
        if changeset:
            for op in changeset.ops:
                if op["op"] == "set_setting":
                    settings[op["key"]] = op["to"]
                elif op["op"] == "set_post_meta":
                    meta[op["post_id"]] = op["to"]
                else:
                    content[op["post_id"]] = op["content"]
        headers = {"content-type": "text/html; charset=UTF-8"}
        if changeset:
            headers |= {"x-robots-tag": "noindex", "cache-control": "no-store"}

        if path.rstrip("/") == "":
            return HttpResponse(200, headers, self._page(settings, None, "", "").encode())
        post = next((p for p in self.posts.values() if p.slug == path.strip("/")), None)
        if post is None:
            return HttpResponse(404, headers, self._page(settings, "Not found", "", "").encode())
        body = self._render_blocks(content[post.id], settings)
        return HttpResponse(200, headers, self._page(settings, post.title, body, meta[post.id]).encode())

    def _render_blocks(self, markup: str, settings: dict[str, str]) -> str:
        def promo(match: re.Match[str]) -> str:
            key = f"promo_{match.group(1)}"
            return f'<strong class="price">{html.escape(theme.price(settings[key], self.catalog.settings[key].default))}</strong>'

        return ALLOWED_SHORTCODE.sub(promo, _BLOCK_COMMENT.sub("", markup))

    def _page(self, settings: dict[str, str], title: str | None, body: str, meta_desc: str) -> str:
        e = html.escape
        meta = f'<meta name="description" content="{e(meta_desc)}">' if meta_desc else ""
        notice = ""
        if theme.closure_active(settings["closure"], settings["closure_until"], self._today()):
            notice = f'<p class="notice">{e(settings["closure"])}</p>'
        if title is None:
            cta = settings["cta_url"]
            href = f"{self.home_url}{cta}" if cta.startswith("/") else cta
            main = (
                f'<section class="hero"><h1>{e(settings["hero_title"])}</h1><p class="lede">{e(settings["hero_sub"])}</p>'
                f'<a class="btn" href="{e(href)}">{e(settings["cta_label"])}</a></section>'
                '<div class="promos">'
                f'<div class="card"><h3>Weekday Lunch Promo</h3><div class="price">{e(self._price(settings, "promo_lunch"))}</div>'
                f"<p>{e(settings['promo_lunch_note'])}</p></div>"
                f'<div class="card"><h3>Weekend Brunch Promo</h3><div class="price">{e(self._price(settings, "promo_brunch"))}</div>'
                f"<p>{e(settings['promo_brunch_note'])}</p></div></div>"
                f'<div class="visit"><h2>Visit us</h2><p>{e(settings["address"])}</p><p>{e(settings["hours"])}</p>{notice}</div>'
            )
        else:
            main = f"<article><h1>{e(title)}</h1>{body}</article>"
        footer = f"<footer><p>{e(settings['hours'])}</p>{notice}<p>{e(settings['address'])}</p></footer>"
        return f"<!doctype html><html><head><title>{e(self.tenant.name)}</title>{meta}</head><body>{main}{footer}</body></html>"

    def _price(self, settings: dict[str, str], key: str) -> str:
        return theme.price(settings[key], self.catalog.settings[key].default)

    # --- public core REST -----------------------------------------------------------------------

    def _core(self, route: str, query: dict[str, str]) -> HttpResponse:
        if route == "/wp/v2/search":
            return _json(200, self._search(query.get("search", ""), int(query.get("per_page", "10"))))
        match = re.fullmatch(r"/wp/v2/(pages|posts)/(\d+)", route)
        post = self.posts.get(int(match.group(2))) if match else None
        if post is None or f"{post.type}s" != match.group(1):
            return _error(404, "rest_post_invalid_id", "Invalid post ID.")
        data: dict[str, Any] = {
            "id": post.id,
            "type": post.type,
            "slug": post.slug,
            "link": f"{self.home_url}/{post.slug}/",
            "title": {"rendered": html.escape(post.title)},
            "content": {"rendered": self._render_blocks(post.content, self.live_settings())},
            "meta": {META_KEY: post.meta_desc},
            "_links": {},
        }
        if post.revisions:
            data["_links"]["predecessor-version"] = [{"id": post.latest_revision}]
        return _json(200, data)

    def _search(self, text: str, per_page: int) -> list[dict[str, Any]]:
        terms = [t.strip("\"',.!?").lower() for t in text.split()]
        terms = [t for t in terms if t and t not in WP_SEARCH_STOPWORDS]
        if not terms:
            return []
        results = []
        for post in self.posts.values():
            haystack = f"{post.title} {_BLOCK_COMMENT.sub(' ', post.content)}".lower()
            if all(term in haystack for term in terms):
                url = f"{self.home_url}/{post.slug}/"
                results.append({"id": post.id, "title": post.title, "url": url, "type": "post", "subtype": post.type})
        return results[:per_page]


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _json(status: int, data: Any) -> HttpResponse:
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    return HttpResponse(status, {"content-type": "application/json; charset=UTF-8"}, body)


def _error(status: int, code: str, message: str, data: dict[str, Any] | None = None) -> HttpResponse:
    return _json(status, {"code": code, "message": message, "data": {"status": status, **(data or {})}})


def _invalid(errors: list[dict[str, Any]]) -> HttpResponse:
    return _error(400, "lotus_invalid", "The changeset is invalid.", {"errors": errors})


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _conflict(
    conflicts: list[dict[str, Any]], message: str = "The site changed after this changeset was planned."
) -> HttpResponse:
    return _error(409, "lotus_conflict", message, {"errors": conflicts})


def connect(site: FakeWordPress, pipeline_secret: str) -> WordPressClient:
    """A real WordPressClient whose HTTP transport is the in-process fake site."""
    return WordPressClient(site.home_url, pipeline_secret, transport=site, clock=lambda: site.clock.now().timestamp())


def save_site(site: FakeWordPress) -> dict[str, Any]:
    """Serialisable state, so CLI demos can approve or roll back in a later process."""
    return {
        "option": site.option,
        "posts": [asdict(post) for post in site.posts.values()],
        "changesets": [asdict(changeset) for changeset in site.changesets.values()],
        "publish_log": site.publish_log,
        "used_jtis": sorted(site._used_jtis),
        "next_revision": site._next_revision,
    }


def load_site(site: FakeWordPress, data: dict[str, Any]) -> None:
    site.option = dict(data["option"])
    site.posts = {post["id"]: FakePost(**post) for post in data["posts"]}
    site.changesets = {cs["id"]: _load_changeset(cs) for cs in data["changesets"]}
    site.publish_log = list(data["publish_log"])
    site._used_jtis = set(data["used_jtis"])
    site._next_revision = data["next_revision"]


def _load_changeset(data: dict[str, Any]) -> FakeChangeset:
    changeset = FakeChangeset(**data)
    # JSON object keys are strings; post ids in snapshots and hashes are ints.
    for part in ("meta", "content"):
        if part in changeset.snapshot:
            changeset.snapshot[part] = {int(k): v for k, v in changeset.snapshot[part].items()}
    changeset.base_hashes = {int(k): v for k, v in changeset.base_hashes.items()}
    changeset.published_hashes = {int(k): v for k, v in changeset.published_hashes.items()}
    return changeset
