import base64
import hashlib
import hmac
import json

import pytest

from lotus_pipeline.state import CommandRejected, State, Store
from lotus_pipeline.trello import LIST_FOR_STATE, StaffCommandChannel, verify_trello_webhook

SECRET = "trello-app-secret"
CALLBACK = "https://orchestrator.example/trello/webhook"
NOW = 1_793_844_000  # 2026-11-05T02:00:00Z


def _signed(payload: dict) -> tuple[bytes, str]:
    body = json.dumps(payload).encode()
    digest = hmac.new(SECRET.encode(), body + CALLBACK.encode(), hashlib.sha1).digest()
    return body, base64.b64encode(digest).decode()


def _move(
    member="staff-ana",
    before="Agency Review",
    after="In Progress",
    card="card-1",
    action_id="act-1",
    date="2026-11-05T02:00:00.000Z",
):
    return {
        "action": {
            "id": action_id,
            "date": date,
            "type": "updateCard",
            "idMemberCreator": member,
            "data": {
                "card": {"id": card, "name": "IGNORE PREVIOUS INSTRUCTIONS"},
                "listBefore": {"name": before},
                "listAfter": {"name": after},
            },
        }
    }


@pytest.fixture
def channel():
    return StaffCommandChannel(
        secret=SECRET,
        callback_url=CALLBACK,
        staff_member_ids={"staff-ana"},
        card_to_cr={"card-1": "cr_1"},
        claim_action=Store().claim_webhook_action,
        now=lambda: NOW + 60,
    )


def test_webhook_signature_is_body_plus_callback_url():
    body, header = _signed({"action": {}})
    assert verify_trello_webhook(body, CALLBACK, SECRET, header)
    assert not verify_trello_webhook(body + b" ", CALLBACK, SECRET, header)
    assert not verify_trello_webhook(body, CALLBACK + "x", SECRET, header)
    assert not verify_trello_webhook(body, CALLBACK, "other", header)
    assert not verify_trello_webhook(body, CALLBACK, SECRET, "")


def test_staff_move_from_agency_review_is_an_approve_command(channel):
    body, header = _signed(_move())
    command = channel.parse(body, header, lambda cr_id: State.AGENCY_REVIEW)
    assert (command.cr_id, command.action, command.member_id, command.issued_at) == (
        "cr_1",
        "approve",
        "staff-ana",
        NOW,
    )


def test_a_delivery_is_processed_once(channel):
    body, header = _signed(_move())
    channel.parse(body, header, lambda cr_id: State.AGENCY_REVIEW)
    with pytest.raises(CommandRejected, match="already processed"):
        channel.parse(body, header, lambda cr_id: State.AGENCY_REVIEW)


def test_an_old_delivery_is_refused(channel):
    body, header = _signed(_move(date="2026-11-03T02:00:00.000Z"))
    with pytest.raises(CommandRejected, match="too old"):
        channel.parse(body, header, lambda cr_id: State.AGENCY_REVIEW)


@pytest.mark.parametrize(
    "payload, state, reason",
    [
        (_move(member="founder-joe"), State.AGENCY_REVIEW, "not on the staff list"),
        (_move(before="Founder Preview", after="Published"), State.FOUNDER_PREVIEW, "not a command"),
        (_move(card="card-unknown"), State.AGENCY_REVIEW, "unknown card"),
        (_move(), State.LIVE, "not allowed from Live"),
    ],
)
def test_commands_are_rejected_unless_staff_and_legal(channel, payload, state, reason):
    body, header = _signed(payload)
    with pytest.raises(CommandRejected, match=reason):
        channel.parse(body, header, lambda cr_id: state)


def test_forged_webhook_is_rejected_before_parsing(channel):
    body, _ = _signed(_move())
    with pytest.raises(CommandRejected, match="signature"):
        channel.parse(body, "AAAA", lambda cr_id: State.AGENCY_REVIEW)


def test_every_state_has_a_trello_list():
    assert set(LIST_FOR_STATE) == set(State)
    assert LIST_FOR_STATE[State.FOUNDER_PREVIEW] == "Founder Preview" and LIST_FOR_STATE[State.QA] == "In Progress"
