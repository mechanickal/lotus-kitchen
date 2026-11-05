import sqlite3

import pytest

from lotus_pipeline.state import TRANSITIONS, IllegalTransition, Record, State, Store

HAPPY_PATH = [
    State.PLANNED,
    State.STAGED,
    State.QA,
    State.FOUNDER_PREVIEW,
    State.PUBLISHING,
    State.LIVE,
    State.ROLLED_BACK,
]


def _record(cr_id="cr_000000000001"):
    return Record(
        cr_id=cr_id, tenant_id="t", text="x", source="founder_text", state=State.RECEIVED, created_at=1, updated_at=1
    )


def test_happy_path_is_legal_and_fully_audited():
    store, record = Store(), _record()
    store.create(record, actor="founder")
    for at, target in enumerate(HAPPY_PATH, start=2):
        store.transition(record, target, actor="lotus_bot", at=at, detail={"step": target.value})
    assert store.get(record.cr_id).state is State.ROLLED_BACK
    moves = [(e.from_state, e.to_state) for e in store.audit(record.cr_id) if e.action == "transition"]
    sources = ["Received", *[s.value for s in HAPPY_PATH[:-1]]]
    assert moves == list(zip(sources, [s.value for s in HAPPY_PATH], strict=True))
    assert [state for state, _ in store.checkpoints(record.cr_id)] == [s.value for s in HAPPY_PATH]


@pytest.mark.parametrize(
    "path",
    [
        [State.STAGED],  # Received -> Staged skips planning
        [State.PLANNED, State.FOUNDER_PREVIEW],  # no preview without staging + QA
        [State.PLANNED, State.STAGED, State.QA, State.FOUNDER_PREVIEW, State.LIVE],  # no Live without Publishing
        [State.PLANNED, State.AGENCY_REVIEW, State.PUBLISHING],  # staff cannot publish
        [State.PLANNED, State.AGENCY_REVIEW, State.CANCELLED, State.PLANNED],  # terminal
    ],
)
def test_illegal_transitions_raise_and_change_nothing(path):
    store, record = Store(), _record()
    store.create(record, actor="founder")
    with pytest.raises(IllegalTransition):
        for target in path:
            store.transition(record, target, actor="x", at=2, detail={})
    assert store.get(record.cr_id).state is record.state


def test_terminal_states_have_no_exits():
    assert TRANSITIONS[State.CANCELLED] == TRANSITIONS[State.EXPIRED] == TRANSITIONS[State.ROLLED_BACK] == frozenset()


def test_audit_and_checkpoints_are_append_only():
    store, record = Store(), _record()
    store.create(record, actor="founder")
    store.transition(record, State.PLANNED, actor="lotus_bot", at=2, detail={})
    for statement in ("UPDATE audit SET actor = 'mallory'", "DELETE FROM audit", "DELETE FROM checkpoints"):
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            store._db.execute(statement)


def test_store_survives_reopen(tmp_path):
    path = str(tmp_path / "pipeline.sqlite3")
    store, record = Store(path), _record()
    store.create(record, actor="founder")
    store.transition(record, State.CLARIFYING, actor="lotus_bot", at=2, detail={"question": "Which promo?"})
    store.close()
    reopened = Store(path)
    assert reopened.get(record.cr_id).state is State.CLARIFYING
    assert reopened.audit(record.cr_id)[-1].detail == {"question": "Which promo?"}
