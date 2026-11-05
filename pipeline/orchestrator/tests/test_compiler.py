import pytest

from lotus_pipeline.blocks import BlockError, serialize_blocks, validate_markup
from lotus_pipeline.canonical import changeset_sha256
from lotus_pipeline.compiler import CompileError, NeedsHuman, compile_plan, validate_plan
from lotus_pipeline.models import ContentTarget, Plan, PlanOp, Targets


def _plan(*ops, tier=0):
    return Plan(tier=tier, ops=list(ops))


def _set(key, to, frm="stale"):
    return PlanOp(op="set_setting", key=key, from_=frm, to=to, evidence=[f"settings:{key}"])


def test_from_comes_from_the_live_read_not_the_plan(catalog, site, wp):
    site.option["promo_lunch"] = "11.00"
    compiled = compile_plan(_plan(_set("promo_lunch", "12.00", frm="10.00")), catalog, wp.get_settings(), wp)
    assert compiled.ops == [{"op": "set_setting", "key": "promo_lunch", "from": "11.00", "to": "12.00"}]
    assert compiled.sha256 == changeset_sha256(compiled.ops)


def test_noop_ops_are_dropped_and_empty_plans_rejected(catalog, wp):
    live = wp.get_settings()
    compiled = compile_plan(
        _plan(_set("hours", live["hours"]), _set("hero_title", "Winter Warmers")), catalog, live, wp
    )
    assert [op["key"] for op in compiled.ops] == ["hero_title"] and compiled.unchanged == [0]
    with pytest.raises(CompileError, match="no_effective_change"):
        compile_plan(_plan(_set("hours", live["hours"])), catalog, live, wp)


def test_values_outside_the_catalog_are_rejected(catalog, wp):
    with pytest.raises(CompileError) as error:
        compile_plan(
            _plan(_set("promo_lunch", "abc"), _set("cta_url", "javascript:alert(1)")), catalog, wp.get_settings(), wp
        )
    assert [(i.op_index, i.reason) for i in error.value.issues] == [(0, "bad_format"), (1, "url_not_allowed")]


@pytest.mark.parametrize("kind", ["create_draft", "escalate", "set_featured_image"])
def test_ops_lotus_v1_cannot_stage_need_a_human(catalog, wp, kind):
    with pytest.raises(NeedsHuman):
        compile_plan(_plan(PlanOp(op=kind, evidence=["x"]), tier=1), catalog, wp.get_settings(), wp)


def test_post_meta_and_blocks_read_live_post_state(catalog, wp):
    meta = PlanOp(
        op="set_post_meta", post_id=7, key="lotus_meta_desc", to="Autumn lunch at Lotus Kitchen.", evidence=["post:7"]
    )
    blocks = PlanOp(
        op="upsert_post_blocks",
        post_id=41,
        blocks=[
            {"name": "core/paragraph", "text": "Lunch is back."},
            {"name": "core/shortcode", "text": '[lotus_promo type="lunch"]'},
        ],
        evidence=["post:41"],
    )
    compiled = compile_plan(_plan(meta, blocks, tier=1), catalog, wp.get_settings(), wp)
    assert compiled.ops[0]["from"] == "Weekday lunch at Lotus Kitchen on Orchard Road: hawker favourites, refined."
    assert compiled.ops[1]["base_rev"] == 141
    assert compiled.ops[1]["content"].startswith("<!-- wp:paragraph --><p>Lunch is back.</p>")


def test_meta_description_limits(catalog, wp):
    long = PlanOp(op="set_post_meta", post_id=7, key="lotus_meta_desc", to="x" * 156, evidence=["post:7"])
    with pytest.raises(CompileError, match="too_long"):
        compile_plan(_plan(long, tier=1), catalog, wp.get_settings(), wp)
    # WordPress would store "Autumn lunch", not the text the founder approved, so the plugin refuses it.
    spaced = PlanOp(op="set_post_meta", post_id=7, key="lotus_meta_desc", to="Autumn  lunch", evidence=["post:7"])
    with pytest.raises(CompileError, match="not_stored_verbatim"):
        compile_plan(_plan(spaced, tier=1), catalog, wp.get_settings(), wp)


def test_validate_plan_enforces_evidence_and_known_targets(catalog):
    targets = Targets(
        queries=["q"], content=[ContentTarget(7, "page", "Lunch Menu", "/lunch-menu/", "", "", 107, ["post:7"])]
    )
    plan = Plan(
        tier=0,
        ops=[
            PlanOp(op="set_setting", key="promo_lunch", to="12.00", evidence=[]),
            PlanOp(op="set_setting", key="admin_email", to="x", evidence=["settings:admin_email"]),
            PlanOp(op="set_post_meta", post_id=99, key="lotus_meta_desc", to="x", evidence=["post:99"]),
        ],
    )
    issues = "\n".join(validate_plan(plan, catalog, targets))
    assert "no evidence, no op" in issues and "must cite settings:promo_lunch" in issues
    assert "'admin_email' is not a live catalog setting" in issues
    assert "99 was not found by the context agent" in issues
    assert "plan says 0 but its ops need tier 1" in issues


def test_serialized_blocks_pass_the_markup_validator():
    markup = serialize_blocks(
        [
            {"name": "core/heading", "text": "Durian <mochi>", "level": 3},
            {"name": "core/list", "items": ["Creamy", "Weekends only"]},
            {"name": "core/quote", "text": "So good", "citation": "A regular"},
            {"name": "core/image", "media_id": 12, "url": "/wp-content/uploads/mochi.jpg", "alt": "Durian mochi"},
            {"name": "core/separator"},
        ]
    )
    assert "&lt;mochi&gt;" in markup and "\n" not in markup
    assert validate_markup(markup) == []


@pytest.mark.parametrize(
    "block",
    [
        {"name": "core/html", "text": "<b>x</b>"},
        {"name": "core/shortcode", "text": "[contact-form-7 id=1]"},
        {"name": "core/image", "media_id": 1, "url": "https://evil.com/x.png"},
        {"name": "core/paragraph", "text": ""},
    ],
)
def test_serializer_refuses_unsafe_blocks(block):
    with pytest.raises(BlockError):
        serialize_blocks([block])


@pytest.mark.parametrize(
    "markup, reason",
    [
        ("<p>freeform</p>", "freeform_html"),
        ("<!-- wp:paragraph --><p>x</p><!-- /wp:paragraph --><p>loose</p>", "freeform_html"),
        ("<!-- wp:html --><div>x</div><!-- /wp:html -->", "block_not_allowed:core/html"),
        ("<!-- wp:paragraph --><p>x</p><script>alert(1)</script><!-- /wp:paragraph -->", "script_not_allowed"),
        ('<!-- wp:paragraph --><p onclick="x()">x</p><!-- /wp:paragraph -->', "event_handler_not_allowed"),
        ('<!-- wp:paragraph --><p style="color:red">x</p><!-- /wp:paragraph -->', "style_not_allowed"),
        ("<!-- wp:paragraph --><p>x<style>p{color:red}</style></p><!-- /wp:paragraph -->", "style_not_allowed"),
        ('<!-- wp:paragraph {"style":{"color":{"text":"red"}}} --><p>x</p><!-- /wp:paragraph -->', "style_not_allowed"),
        (
            '<!-- wp:paragraph --><p><a href="javascript:x()">x</a></p><!-- /wp:paragraph -->',
            "javascript_url_not_allowed",
        ),
        ("<!-- wp:paragraph --><p>x</p>", "unbalanced_blocks"),
        ("", "no_blocks"),
    ],
)
def test_markup_validator_rejects_contract_violations(markup, reason):
    assert reason in validate_markup(markup)
