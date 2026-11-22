"""Slips seen from small local models (qwen3:4b on Ollama) that the deterministic layers now absorb."""

import json
from datetime import datetime

from lotus_pipeline.agents.intake import IntakeAgent
from lotus_pipeline.agents.planner import RATIONALE_MAX, trim_rationale
from lotus_pipeline.catalog import Catalog
from lotus_pipeline.config import FixedClock, Tenant
from lotus_pipeline.intents import check_intake, intake_api_shape, normalize_intake
from lotus_pipeline.models import validate
from lotus_pipeline.prompts import PromptLibrary
from lotus_pipeline.retrieval import EpisodicMemory
from lotus_pipeline.schema import INTAKE_API_SCHEMA, INTAKE_SCHEMA


def test_few_shot_examples_are_shown_in_the_shape_the_model_must_reply_in():
    # Shown as {"price": 16} while the schema demanded name/value pairs, qwen3:4b never extracted
    # the price from "change the lunch promo price to $6" (it wrote "", "default" or a regex).
    memory = EpisodicMemory.from_seed(tenant="lotus-kitchen")
    agent = IntakeAgent(
        provider=None,
        prompts=PromptLibrary(),
        catalog=Catalog.load(tenant="lotus-kitchen"),
        memory=memory,
        tenant=Tenant(),
        clock=FixedClock(datetime.fromisoformat("2026-11-05T10:00:00+08:00")),
    )
    shots = agent._prompt_context("make the brunch promo $16")["few_shots"]
    assert shots
    for shot in shots:
        shown = json.loads(shot["output_json"])
        assert validate(shown, INTAKE_API_SCHEMA) == []
        assert all(isinstance(pair["value"], str) for r in shown["requests"] for pair in r["entities"])
    # Every stored example survives the round trip back to the internal shape.
    for example in memory.examples.values():
        assert normalize_intake(intake_api_shape(json.loads(json.dumps(example.output)))) == example.output


def _answer(missing, question):
    return {
        "requests": [
            {
                "intent": "update_promo_price",
                "entities": [{"name": "promo", "value": "lunch"}, {"name": "price", "value": "6.00"}],
                "quotes": ["change the lunch promo price to $6"],
                "missing": missing,
                "clarifying_question": question,
            }
        ],
        "injection_suspected": False,
    }


def test_an_entity_given_a_value_is_not_missing_when_there_is_nothing_to_ask():
    data = normalize_intake(_answer(["price"], ""))
    assert data["requests"][0]["missing"] == [] and data["requests"][0]["entities"]["price"] == 6
    assert validate(data, INTAKE_SCHEMA) == [] and check_intake(data) == []


def test_a_clarifying_question_still_wins():
    data = normalize_intake(_answer(["price"], "Is that $6 or $16?"))
    assert data["requests"][0]["missing"] == ["price"]


def test_a_truly_missing_entity_without_a_question_is_still_an_error():
    answer = _answer(["price"], "")
    answer["requests"][0]["entities"] = [{"name": "promo", "value": "lunch"}, {"name": "price", "value": ""}]
    assert check_intake(normalize_intake(answer)) == ["requests[0]: missing entities need a clarifying_question"]


def test_an_over_long_rationale_is_cut_at_a_word_not_failed():
    long = "word " * 200
    data = trim_rationale({"rationale": long, "ops": []})
    assert len(data["rationale"]) <= RATIONALE_MAX and data["rationale"].endswith("word…")
    assert trim_rationale({"rationale": "short"})["rationale"] == "short"


def test_the_word_null_in_a_nullable_text_field_means_no_value():
    # qwen3:4b sent "question": "null", and the founder's message showed a line reading "null".
    from lotus_pipeline.schema import NOTIFIER_SCHEMA, from_api_shape

    slots = {"headline": "Lunch promo: $10 → $6", "where": "Home page", "heads_up": "None", "question": "null"}
    back = from_api_shape(slots, NOTIFIER_SCHEMA)
    assert back["heads_up"] is None and back["question"] is None and back["headline"] == slots["headline"]
