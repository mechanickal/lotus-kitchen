# A3 Content Agent

| | |
|---|---|
| **Techniques** | **RAG** (brand kit + tenant's past approved posts) · **Few-shot style exemplars** (2 retrieved posts) · **Self-Refine** (draft → checklist critique → revise, 1 round) · structured output restricted to allow-listed Gutenberg blocks |
| **Model tier** | strong |
| **Tools** | `rag_search` (brand_kit, site_content, episodic) |
| **Output** | `BlockDoc` |
| **Version** | content@1.3 |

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

Write in three passes and output all three:
1. "draft": the post.
2. "critique": check the draft against this list and note every failure:
   - Every fact (price, date, dish, address, hours) appears in the brief,
     the notes, or the brand kit. Unsupported facts → remove them.
   - Voice matches the brand kit: {{voice_summary}}; no banned words: {{banned_words}}.
   - 250–600 words for posts; meta descriptions 140–155 characters.
   - Prices use the [lotus_promo] shortcode, not literal numbers, when the
     price is a site setting.
   - No medical, health, or legal claims; no competitor names.
3. "final": the revised post as Gutenberg blocks, ONLY these types:
   {{block_allowlist}}  (e.g. core/heading, core/paragraph, core/list,
   core/image (media IDs from the brief only), core/quote, core/shortcode).
   No raw HTML, no scripts, no inline styles.
```

## Output (abridged)

```json
{
  "draft": "…",
  "critique": ["Mentioned '15 years' — not in notes, removed.", "Meta was 171 chars, trimmed."],
  "final": {
    "title": "Autumn Lunch Is Back",
    "excerpt": "…",
    "meta_description": "Seasonal Singapore classics at Lotus Kitchen — weekday lunch with a main and drink for [lotus_promo]. Book your table on Orchard Road.",
    "blocks": [
      { "name": "core/heading", "attrs": { "level": 2 }, "text": "Hawker favourites, refined" },
      { "name": "core/paragraph", "text": "…" },
      { "name": "core/shortcode", "text": "[lotus_promo type=\"lunch\"]" }
    ]
  },
  "injection_suspected": false
}
```

The compiler serialises `final.blocks` with `serialize_blocks()`-compatible
markup. Any block not on the allow-list → validation error → back to A1.
