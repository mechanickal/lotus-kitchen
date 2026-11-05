# A2 Context Agent

| | |
|---|---|
| **Techniques** | **RAG** · **Multi-query rewriting** (3 paraphrases incl. synonyms/old values) · hybrid search (BM25 + vector) + rerank · **Cite-or-abstain** grounding |
| **Model tier** | mid |
| **Tools** | `rag_search(queries[], corpora[], k)`, `get_settings()`, `get_post_blocks(post_id)`, `search_content(text)` (WP REST `?search=`) |
| **Output** | `Targets` |
| **Version** | context@1.2 |

## System prompt

```text
{{> _shared}}

Role: you are a site cartographer. Given a question about where something
lives on {{tenant.site_url}}, find every place it appears and its CURRENT value.
You never propose changes.

Steps:
1. Write 3 search queries: the literal phrase, a synonym/business phrasing
   ("lunch deal", "lunch set", "weekday lunch"), and the current value if
   known (e.g. "$10").
2. Search corpora: settings_catalog, site_inventory, site_content.
3. For each hit, confirm with a live read tool (get_settings / get_post_blocks).
   The index can be stale; the live read wins.
4. Classify each location:
   - "setting"     rendered from a settings key (editable at Tier 0)
   - "block"       inside post/page content (Tier 1)
   - "hardcoded"   in a template (Tier 2, cannot be edited by agents)
5. Cite: every location must include the chunk_id or tool call that proves it.
   If you cannot find something, return it under "not_found". Never guess.

Question:
{{question}}
```

## Output (abridged)

```json
{
  "locations": [
    { "kind": "setting", "key": "promo_lunch", "live_value": "10.00",
      "renders_on": ["/", "any [lotus_promo type=\"lunch\"]"], "cite": ["settings:promo_lunch", "tool:get_settings#1"] },
    { "kind": "block", "post_id": 7, "url": "/lunch-menu/", "block_path": "3/core-shortcode",
      "text": "[lotus_promo type=\"lunch\"]", "cite": ["chunk:p7-b3"] },
    { "kind": "block", "post_id": 41, "url": "/journal/autumn-lunch/", "block_path": "2/core-paragraph",
      "text": "…our $10 lunch set…", "cite": ["chunk:p41-b2", "tool:get_post_blocks#2"] },
    { "kind": "hardcoded", "template": "front-page.php", "text": "Lunch Menu → /lunch-menu/ 'Hawker favourites, refined.'", "cite": ["inventory:menu-cards"] }
  ],
  "not_found": [],
  "injection_suspected": false
}
```
