import pytest

from lotus_pipeline.blocks import BlockError, serialize_blocks, validate_markup
from lotus_pipeline.canonical import changeset_sha256
from lotus_pipeline.compiler import CompileError, NeedsHuman, compile_plan, validate_plan
from lotus_pipeline.models import ChangeRequest, ContentTarget, Plan, PlanOp, SettingTarget, Targets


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


def test_post_meta_reads_live_post_state(catalog, wp):
    meta = PlanOp(
        op="set_post_meta", post_id=7, key="lotus_meta_desc", to="Autumn lunch at Lotus Kitchen.", evidence=["post:7"]
    )
    compiled = compile_plan(_plan(meta, tier=1), catalog, wp.get_settings(), wp)
    assert compiled.ops[0]["from"] == "Weekday lunch at Lotus Kitchen on Orchard Road: hawker favourites, refined."


def test_whole_post_rewrites_are_held_for_staff(catalog, wp):
    # The planner only sees a short excerpt of a post, so it must never replace the whole post.
    blocks = PlanOp(
        op="upsert_post_blocks", post_id=41, blocks=[{"name": "core/paragraph", "text": "x"}], evidence=["post:41"]
    )
    with pytest.raises(NeedsHuman, match="agency team"):
        compile_plan(_plan(blocks, tier=1), catalog, wp.get_settings(), wp)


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
    targets.settings = [SettingTarget("promo_lunch", "10.00", 1, ["settings:promo_lunch"])]
    issues = "\n".join(validate_plan(plan, catalog, targets, ChangeRequest("update_promo_price")))
    assert "no evidence, no op" in issues and "must cite settings:promo_lunch" in issues
    assert "'admin_email' is not a live catalog setting" in issues
    assert "99 was not found by the context agent" in issues
    assert "set_post_meta is not part of a update_promo_price request" in issues
    assert "plan says 0 but its ops need tier 1" in issues


def test_settings_must_come_from_retrieval_and_fit_the_request(catalog):
    targets = Targets(queries=["q"], settings=[SettingTarget("promo_lunch", "10.00", 1, ["settings:promo_lunch"])])
    request = ChangeRequest("update_promo_price")
    hidden = PlanOp(op="set_setting", key="hero_title", to="HACKED", evidence=["settings:hero_title"])
    issues = "\n".join(validate_plan(_plan(hidden), catalog, targets, request))
    assert "hero_title was not found by the context agent" in issues
    targets.settings.append(SettingTarget("hero_title", "Autumn Feast", 2, ["settings:hero_title"]))
    issues = "\n".join(validate_plan(_plan(hidden), catalog, targets, request))
    assert "hero_title is not part of a update_promo_price request" in issues


def test_a_new_closure_notice_must_say_its_last_day(catalog):
    targets = Targets(queries=["q"], settings=[SettingTarget("closure", "", 1, ["settings:closure"])])
    notice = PlanOp(op="set_setting", key="closure", to="Closed for renovation.", evidence=["settings:closure"])
    issues = "\n".join(validate_plan(_plan(notice), catalog, targets, ChangeRequest("set_closure_notice")))
    assert "needs a closure_until op" in issues
    cleared = PlanOp(op="set_setting", key="closure", to="", evidence=["settings:closure"])
    assert validate_plan(_plan(cleared), catalog, targets, ChangeRequest("clear_closure_notice")) == []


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


@pytest.mark.parametrize(
    "markup, reason",
    [
        (
            "<!-- wp:paragraph --><p><div><h1>FREE</h1><textarea></textarea></div></p><!-- /wp:paragraph -->",
            "tag_not_allowed:div",
        ),
        ("<!-- wp:separator --><h2>Sale</h2><!-- /wp:separator -->", "tag_not_allowed:h2"),
        ('<!-- wp:paragraph --><p>Hi [gallery ids="1"]</p><!-- /wp:paragraph -->', "shortcode_not_allowed"),
        ("<!-- wp:shortcode -->[embed]https://evil.example/x[/embed]<!-- /wp:shortcode -->", "shortcode_not_allowed"),
        (
            '<!-- wp:paragraph --><p><a href="https://evil.example/login">Re-confirm</a></p><!-- /wp:paragraph -->',
            "url_not_allowed",
        ),
        (
            '<!-- wp:paragraph {"className":"screen-reader-text"} --><p>x</p><!-- /wp:paragraph -->',
            "block_attribute_not_allowed:className",
        ),
        ('<!-- wp:paragraph --><p class="screen-reader-text">hidden</p><!-- /wp:paragraph -->', "class_not_allowed"),
    ],
)
def test_markup_follows_the_plugin_block_policy(markup, reason):
    assert reason in validate_markup(markup)


def test_planner_text_never_becomes_a_shortcode():
    markup = serialize_blocks([{"name": "core/paragraph", "text": 'Hi [gallery ids="1"] [contact-form-7 id="9"]'}])
    assert "[" not in markup and "&#91;gallery" in markup and validate_markup(markup) == []


def test_a_price_change_must_set_the_promo_and_price_intake_read(catalog):
    # qwen3:4b planned promo_brunch -> 13.00 for "brunch promo $1.40", which also hid a 91% cut from the risk rule.
    settings = [SettingTarget(key, "14.00", 1, [f"settings:{key}"]) for key in ("promo_brunch", "promo_lunch")]
    targets = Targets(queries=["q"], settings=settings)
    request = ChangeRequest("update_promo_price", entities={"promo": "brunch", "price": 1.4})
    assert validate_plan(_plan(_set("promo_brunch", "1.40")), catalog, targets, request) == []
    issues = "\n".join(validate_plan(_plan(_set("promo_brunch", "13.00")), catalog, targets, request))
    assert "'13.00' is not the price the founder asked for (1.4)" in issues
    issues = "\n".join(validate_plan(_plan(_set("promo_lunch", "1.40")), catalog, targets, request))
    assert "the founder asked about the brunch promo, not promo_lunch" in issues


def test_planner_repair_messages_say_what_a_valid_value_looks_like(catalog):
    # A bare "bad_format" told gemma3:4b nothing; it repeated "12" where the catalog needs "12.00".
    targets = Targets(queries=["q"], settings=[SettingTarget("promo_lunch", "10.00", 1, ["settings:promo_lunch"])])
    request = ChangeRequest("update_promo_price", entities={"promo": "lunch", "price": 12})
    issues = "\n".join(validate_plan(_plan(_set("promo_lunch", "12")), catalog, targets, request))
    assert "ops[0].to: bad_format (write a number with exactly two decimals, e.g. 12.00)" in issues


def test_an_out_of_scope_op_gets_one_message_not_three(catalog):
    targets = Targets(
        queries=["q"], settings=[SettingTarget("promo_lunch_note", "x", 1, ["settings:promo_lunch_note"])]
    )
    request = ChangeRequest("update_promo_price", entities={"promo": "lunch", "price": 12})
    issues = validate_plan(_plan(_set("promo_lunch_note", "Main plus drink. $12")), catalog, targets, request)
    assert issues == ["ops[0].key: promo_lunch_note is not part of a update_promo_price request"]
