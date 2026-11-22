"""Trello as a projection of orchestrator state, plus a signed staff command channel.

Trello is never the queue (README section 1.2 #1). The orchestrator pushes each
state change to a card; a staff member moving a card comes back as a webhook,
which is accepted only if its HMAC verifies, the acting member is on the staff
list, and the implied transition is legal from the current state. Card text
is never read, so nothing typed on the board can reach a prompt.

Trello signs a delivery but puts no timestamp or nonce in the signature, so a
captured delivery would verify again later. Each action id is therefore
processed once, actions older than a few minutes are refused, and the command
carries the action's time so the pipeline can refuse an approval given before
the plan now under review existed.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from .state import CommandRejected, Record, State, can_transition

# README section 2.4 table; Cancelled and Expired share a "Closed" list.
LIST_FOR_STATE: dict[State, str] = {
    State.RECEIVED: "New Request",
    State.CLARIFYING: "New Request",
    State.AGENCY_REVIEW: "Agency Review",
    State.PLANNED: "In Progress",
    State.STAGED: "In Progress",
    State.QA: "In Progress",
    State.FOUNDER_PREVIEW: "Founder Preview",
    State.PUBLISHING: "In Progress",
    State.LIVE: "Published",
    State.ROLLED_BACK: "Rolled Back",
    State.CANCELLED: "Closed",
    State.EXPIRED: "Closed",
}
# Card moves staff may make, as (from list, to list) -> command.
STAFF_MOVES: dict[tuple[str, str], str] = {
    ("Agency Review", "In Progress"): "approve",
    ("Agency Review", "Closed"): "cancel",
}
COMMAND_TARGET = {"approve": State.STAGED, "cancel": State.CANCELLED, "replan": State.PLANNED}
# Trello retries a failed delivery a few times within minutes; anything older is a replay.
MAX_ACTION_AGE_SECONDS = 15 * 60


def verify_trello_webhook(body: bytes, callback_url: str, secret: str, header: str) -> bool:
    """X-Trello-Webhook = base64(HMAC-SHA1(app secret, raw body + callback URL))."""
    digest = hmac.new(secret.encode("utf-8"), body + callback_url.encode("utf-8"), hashlib.sha1).digest()
    return hmac.compare_digest(base64.b64encode(digest).decode("ascii"), header or "")


class Projector(Protocol):
    def project(self, record: Record) -> None: ...


@dataclass
class InMemoryTrello:
    """Fake board for tests and demos: card per change request, list per state."""

    cards: dict[str, str] = field(default_factory=dict)  # cr_id -> list name
    history: list[tuple[str, str]] = field(default_factory=list)
    labels: dict[str, str] = field(default_factory=dict)  # cr_id -> tenant (the client's lane on a shared board)

    def project(self, record: Record) -> None:
        self.labels.setdefault(record.cr_id, record.tenant_id)
        target = LIST_FOR_STATE[record.state]
        if self.cards.get(record.cr_id) != target:
            self.cards[record.cr_id] = target
            self.history.append((record.cr_id, target))


class TrelloHttpProjector:
    """Thin Trello REST client: one card per change request, moved between lists.

    `list_ids` maps the list names above to Trello list ids. Credentials go in
    the Authorization header so they never appear in URLs or proxy logs.
    `label_ids` maps tenant ids to Trello label ids: on the agency's one shared board each
    client's cards carry that client's label, which is what staff filter their lanes by.
    """

    API = "https://api.trello.com/1"

    def __init__(
        self,
        api_key: str,
        token: str,
        list_ids: dict[str, str],
        timeout: float = 10.0,
        label_ids: dict[str, str] | None = None,
    ):
        self._auth = f'OAuth oauth_consumer_key="{api_key}", oauth_token="{token}"'
        self._list_ids = list_ids
        self._label_ids = label_ids or {}
        self._timeout = timeout
        self.card_ids: dict[str, str] = {}

    def project(self, record: Record) -> None:
        list_id = self._list_ids[LIST_FOR_STATE[record.state]]
        card_id = self.card_ids.get(record.cr_id)
        if card_id is None:
            title = f"{record.cr_id}: {record.request.intent if record.request else 'new request'}"
            fields = {"idList": list_id, "name": title}
            if record.tenant_id in self._label_ids:
                fields["idLabels"] = self._label_ids[record.tenant_id]
            card = self._call("POST", "/cards", fields)
            self.card_ids[record.cr_id] = card["id"]
        else:
            self._call("PUT", f"/cards/{card_id}", {"idList": list_id})

    def _call(self, method: str, path: str, payload: dict[str, str]) -> dict[str, Any]:
        request = urllib.request.Request(
            self.API + path,
            data=json.dumps(payload).encode(),
            method=method,
            headers={"Authorization": self._auth, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=self._timeout) as response:
            return json.loads(response.read())


@dataclass(frozen=True)
class StaffCommand:
    cr_id: str
    action: str
    member_id: str
    issued_at: int  # when the staff member acted (Trello action date, unix seconds)


class StaffCommandChannel:
    """Turns a verified Trello webhook into a staff command, or rejects it.

    `claim_action(action_id, now)` must record the id durably and return False if it was
    recorded before (Store.claim_webhook_action does).
    """

    def __init__(
        self,
        *,
        secret: str,
        callback_url: str,
        staff_member_ids: set[str],
        card_to_cr: dict[str, str],
        claim_action: Callable[[str, int], bool],
        now: Callable[[], int],
    ):
        self._secret = secret
        self._callback_url = callback_url
        self._staff = staff_member_ids
        self._card_to_cr = card_to_cr
        self._claim_action = claim_action
        self._now = now

    def parse(self, body: bytes, signature_header: str, state_of: Callable[[str], State]) -> StaffCommand:
        if not verify_trello_webhook(body, self._callback_url, self._secret, signature_header):
            raise CommandRejected("bad webhook signature")
        action = json.loads(body).get("action", {})
        action_id, issued_at = action.get("id"), _unix(action.get("date"))
        if not isinstance(action_id, str) or not action_id or issued_at is None:
            raise CommandRejected("webhook action has no id or date")
        now = self._now()
        if now - issued_at > MAX_ACTION_AGE_SECONDS:
            raise CommandRejected("webhook action is too old (a replayed delivery?)")
        member_id = action.get("idMemberCreator", "")
        if member_id not in self._staff:
            raise CommandRejected(f"member {member_id!r} is not on the staff list")
        data = action.get("data", {})
        move = (data.get("listBefore", {}).get("name"), data.get("listAfter", {}).get("name"))
        command = STAFF_MOVES.get(move)
        if action.get("type") != "updateCard" or command is None:
            raise CommandRejected(f"card move {move} is not a command")
        cr_id = self._card_to_cr.get(data.get("card", {}).get("id", ""))
        if cr_id is None:
            raise CommandRejected("unknown card")
        current = state_of(cr_id)
        if not can_transition(current, COMMAND_TARGET[command]):
            raise CommandRejected(f"{command} is not allowed from {current.value}")
        if not self._claim_action(action_id, now):
            raise CommandRejected(f"webhook action {action_id} was already processed")
        return StaffCommand(cr_id=cr_id, action=command, member_id=member_id, issued_at=issued_at)


def _unix(value: Any) -> int | None:
    """Trello action dates look like "2026-11-05T02:00:00.000Z"."""
    if not isinstance(value, str):
        return None
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None
