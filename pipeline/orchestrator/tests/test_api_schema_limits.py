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
    assert _unions(schema.for_api(getattr(schema, name))) <= API_UNION_LIMIT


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
