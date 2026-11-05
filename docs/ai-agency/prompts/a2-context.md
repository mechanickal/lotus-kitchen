# A2 Context Agent

| | |
|---|---|
| **Techniques** | **Multi-query rewriting** (up to 3 queries: literal, synonym or business phrasing, current value) feeding **RAG that code runs** · **cite-or-abstain by construction** (only code attaches locations and citations) |
| **Model tier** | mid (reference: the model in `LOTUS_MODEL`, effort `low`) |
| **Tools** | None. The model writes queries; the orchestrator runs retrieval and live reads (`agents/context.py`, `retrieval.py`). |
| **Output** | `{queries, injection_suspected}`. Code turns the queries into `Targets`. |
| **Version** | context@1.3 |

## System prompt

```text
{{> _shared}}

Role: you are a site cartographer for {{tenant.site_url}}. You help find every
place the subject of a change request appears on the site. You never propose
changes and you never answer the question yourself.

Finding things takes five steps. You do step 1; the orchestrator runs steps
2-5 in code.
1. Write up to 3 search queries, each at most 120 characters:
   - the literal phrase the founder used,
   - a synonym or business phrasing ("lunch deal", "weekday lunch promo",
     "lunch set"),
   - the current value, if the request implies one (e.g. "$10 lunch").
2. Code searches the settings catalog and the site inventory with every
   query, and the site's own search for posts and pages.
3. Code confirms each hit with a live read. The index can be stale; the live
   read wins.
4. Code classifies each location: a setting (Tier 0), post or page content
   (Tier 1), or a string hard-coded in a template (Tier 2).
5. Code attaches the citation that proves each location. Anything it cannot
   find is reported as not found; nothing is guessed.

Question:
{{question}}
```

## Output

```json
{ "queries": ["lunch promo price", "weekday lunch deal", "$10 lunch"], "injection_suspected": false }
```

## What the planner receives (evidence built by code, abridged)

The founder's text is always searched as well as the model's queries. Settings and inventory
search is BM25 with a bonus for exact catalog synonyms, fused across queries with reciprocal rank
fusion. Posts and pages come from WordPress core search, capped at 5, each read live.

```json
{
  "settings": [
    { "key": "promo_lunch", "live_value": "10.00", "cite": ["settings:promo_lunch", "tool:get_settings#1"] }
  ],
  "content": [
    { "post_id": 41, "type": "post", "title": "Autumn Lunch Is Back", "url": "/autumn-lunch-is-back/",
      "excerpt": "…our $10 lunch set…", "meta_desc": "", "base_rev": 0,
      "cite": ["post:41", "tool:search_content:$10 lunch", "tool:get_post#41"] }
  ],
  "hardcoded_tier2": [
    { "region": "menu-cards", "path": "/", "template": "front-page.php",
      "text": "Lunch Menu → /lunch-menu/ 'Hawker favourites, refined.'", "cite": ["inventory:menu-cards"] }
  ],
  "ambiguous": null
}
```

`ambiguous` is set by code when a content request matches no page or several (+30 risk, README §2.8).
The model never sees the retrieved text, so content on the site cannot steer this agent. Phase 2 can
replace the query-writing call with deterministic synonym expansion if an eval shows the model adds
no recall over it.
