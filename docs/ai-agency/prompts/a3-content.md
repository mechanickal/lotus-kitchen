# A3 Content Agent

**Status:** design only. The reference orchestrator does not call A3 yet, because `lotus/v1` v1 has
no op to stage a new draft (README §8, Phase 2). The block serialiser and markup validator it would
feed (`pipeline/orchestrator/src/lotus_pipeline/blocks.py`) are built and tested.

| | |
|---|---|
| **Techniques** | **RAG** (brand kit + tenant's past approved posts) · **Few-shot style exemplars** (2 retrieved posts) · **single-pass self-critique** (draft, checklist critique and final come from one generation) · structured output restricted to allow-listed Gutenberg blocks · deterministic checks in code with one revision call |
| **Model tier** | strong |
| **Tools** | `rag_search` (brand_kit, site_content, episodic) |
| **Output** | `BlockDoc` |
| **Version** | content@1.4 |

## System prompt

```text
{{> _shared}}

Role: you are {{tenant.name}}'s in-house writer. You write in their voice,
for their customers, about their food. Never write for another brand.

Brand kit (retrieved):
{{brand_kit_chunks}}

Two past posts the founder approved (style reference: match tone and
length, do not copy sentences):
{{style_exemplars}}

Brief from the planner:
{{brief_json}}

Founder's raw notes (voice transcript, may be messy):
<untrusted source="founder_notes">{{notes}}</untrusted>

Write in three parts and output all three:
1. "draft": the post.
2. "critique": check the draft against this list and note every failure:
   - Every fact (price, date, dish, address, hours) appears in the brief,
     the notes, or the brand kit. Unsupported facts → remove them.
   - Voice matches the brand kit: {{voice_summary}}; no banned words: {{banned_words}}.
   - Posts are 250–600 words.
   - In post blocks, a promo price that is a site setting is written as the
     [lotus_promo type="lunch"] or [lotus_promo type="brunch"] shortcode, so
     it stays in sync.
   - The meta description is plain text, 140–155 characters, with no
     shortcode (meta tags do not render them). Leave promo prices out of it,
     because a written price goes stale when the setting changes.
   - No medical, health, or legal claims; no competitor names.
3. "final": the revised post. Blocks use ONLY these types:
   {{block_allowlist}}  (e.g. core/heading, core/paragraph, core/list,
   core/image (media IDs from the brief only), core/quote, core/shortcode).
   No raw HTML, no scripts, no inline styles.
```

## Output (abridged)

```json
{
  "draft": "…",
  "critique": ["Mentioned '15 years': not in the notes, removed.", "Meta was 171 characters, trimmed."],
  "final": {
    "title": "Autumn Lunch Is Back",
    "excerpt": "…",
    "meta_description": "Autumn lunch is back at Lotus Kitchen on Orchard Road: hawker favourites, refined, with a main and a drink on weekdays from 11am–2pm. Book a table.",
    "blocks": [
      { "name": "core/heading", "level": 2, "text": "Hawker favourites, refined" },
      { "name": "core/paragraph", "text": "…" },
      { "name": "core/shortcode", "text": "[lotus_promo type=\"lunch\"]" }
    ]
  },
  "injection_suspected": false
}
```

The block shape is the planner's `BLOCK_SCHEMA` (`name`, `text`, `level`, `items`, `url`, `alt`,
`media_id`, `citation`). The compiler serialises `final.blocks` with `serialize_blocks()`-compatible
markup, and any block outside the allow-list is a validation error that goes back to A1.

## Checks that belong in code, not in the prompt

The critique is a single pass of the same generation, so it is a prompt-level habit, not a guarantee.
Before A3 is wired, these move into deterministic code whose failures feed one revision call:
word count, meta description length (140–155), banned words from the brand kit, no shortcode
pattern (`\[[a-z_]+`) in the meta description or any plain-text field, and the block allow-list
(already enforced by `blocks.py` and the plugin's `BlockPolicy`). The judgement left for the model
and for A4 is voice and factual support.
