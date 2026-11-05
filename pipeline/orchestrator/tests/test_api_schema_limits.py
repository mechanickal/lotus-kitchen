"""Live-API constraints that the offline fixtures cannot catch."""

from typing import Any

import pytest

from lotus_pipeline import schema
from lotus_pipeline.intents import check_intake, normalize_intake

API_UNION_LIMIT = 16  # structured outputs reject schemas with more union-typed parameters


def _unions(node: Any) -> int:
    if isinstance(node, dict):
        own = 1 if isinstance(node.get("type"), list) or "anyOf" in node else 0
        return own + sum(_unions(value) for value in node.values())
    if isinstance(node, list):
        return sum(_unions(item) for item in node)
    return 0


@pytest.mark.parametrize(
    "name", ["INTAKE_API_SCHEMA", "CONTEXT_SCHEMA", "PLAN_SCHEMA", "VERDICT_SCHEMA", "NOTIFIER_SCHEMA"]
)
def test_schemas_sent_to_the_api_stay_under_the_union_limit(name: str) -> None:
    sent = getattr(schema, name) if name == "INTAKE_API_SCHEMA" else schema.api_shape(getattr(schema, name))
    assert _unions(schema.for_api(sent)) <= API_UNION_LIMIT


def _price_request(price: Any) -> dict[str, Any]:
    return {
        "requests": [
            {
                "intent": "update_promo_price",
                "entities": {"promo": "lunch", "price": price},
                "quotes": [],
                "missing": [],
                "clarifying_question": None,
            }
        ],
        "injection_suspected": False,
    }


@pytest.mark.parametrize(("text", "number"), [("8", 8), ("$9.90", 9.9), ("S$12", 12), ("SGD 15", 15), ("1,200", 1200)])
def test_numeric_entities_sent_as_text_become_numbers(text: str, number: float) -> None:
    data = normalize_intake(_price_request(text))
    assert data["requests"][0]["entities"]["price"] == number
    assert check_intake(data) == []


def test_unparseable_numbers_are_left_for_the_repair_round() -> None:
    data = normalize_intake(_price_request("twelve"))
    assert data["requests"][0]["entities"]["price"] == "twelve"
    assert check_intake(data)


def _optional_properties(node: Any) -> int:
    if isinstance(node, dict):
        own = (
            len(set(node.get("properties", {})) - set(node.get("required", []))) if node.get("type") == "object" else 0
        )
        return own + sum(_optional_properties(value) for value in node.values())
    if isinstance(node, list):
        return sum(_optional_properties(item) for item in node)
    return 0


def test_intake_api_schema_has_no_unions_or_optional_properties() -> None:
    api = schema.for_api(schema.INTAKE_API_SCHEMA)
    assert _unions(api) == 0
    assert _optional_properties(api) == 0


def test_intake_api_answer_is_rebuilt_into_the_local_shape() -> None:
    answer = {
        "requests": [
            {
                "intent": "update_promo_price",
                "entities": [
                    {"name": "promo", "value": "lunch"},
                    {"name": "price", "value": "$9.90"},
                    {"name": "currency", "value": " "},
                ],
                "quotes": ["change the lunch promo price to $9.90"],
                "missing": [],
                "clarifying_question": "",
            }
        ],
        "injection_suspected": False,
    }
    data = normalize_intake(answer)
    request = data["requests"][0]
    assert request["entities"] == {"promo": "lunch", "price": 9.9}
    assert request["clarifying_question"] is None
    assert schema.validate(data, schema.INTAKE_SCHEMA) == []
    assert check_intake(data) == []


@pytest.mark.parametrize("name", ["CONTEXT_SCHEMA", "PLAN_SCHEMA", "VERDICT_SCHEMA", "NOTIFIER_SCHEMA"])
def test_api_shapes_have_no_optional_properties_and_few_unions(name: str) -> None:
    api = schema.for_api(schema.api_shape(getattr(schema, name)))
    assert _unions(api) <= 2  # only setting values, where "" is a real value, keep null
    assert _optional_properties(api) == 0
    assert "x-keep-null" not in str(api)


def test_a_setting_cleared_to_empty_keeps_its_empty_value() -> None:
    op = {
        "op": "set_setting",
        "key": "closure",
        "from": "Closed Sunday",
        "to": "",
        "post_id": -1,
        "base_rev": -1,
        "title": "",
        "blocks": [],
        "brief": "",
        "description": "",
        "evidence": ["settings:closure"],
    }
    back = schema.from_api_shape(op, schema.PLAN_OP_SCHEMA)
    assert back["to"] == "" and back["from"] == "Closed Sunday" and back["post_id"] is None


def test_api_shape_round_trips_a_plan() -> None:
    answer = {
        "tier": 0,
        "ops": [
            {
                "op": "set_setting",
                "key": "promo_lunch",
                "from": "10.00",
                "to": "6.00",
                "post_id": -1,
                "base_rev": -1,
                "title": "",
                "blocks": [],
                "brief": "",
                "description": "",
                "evidence": ["settings:promo_lunch"],
            },
            {
                "op": "upsert_post_blocks",
                "key": "",
                "from": None,
                "to": None,
                "post_id": 41,
                "base_rev": 0,
                "title": "",
                "blocks": [
                    {
                        "name": "core/paragraph",
                        "text": "Hi",
                        "level": -1,
                        "items": [],
                        "url": "",
                        "alt": "",
                        "media_id": -1,
                        "citation": "",
                    }
                ],
                "brief": "",
                "description": "",
                "evidence": ["post:41"],
            },
        ],
        "side_effects": [],
        "constraints_applied": [],
        "rationale": "one setting",
        "injection_suspected": False,
    }
    plan = schema.from_api_shape(answer, schema.PLAN_SCHEMA)
    first, second = plan["ops"]
    assert (
        first["key"] == "promo_lunch"
        and first["post_id"] is None
        and first["blocks"] is None
        and first["title"] is None
    )
    assert second["base_rev"] == 0 and second["post_id"] == 41 and second["key"] is None
    assert second["blocks"][0]["level"] is None and second["blocks"][0]["items"] is None
    assert schema.validate(plan, schema.PLAN_SCHEMA) == []
