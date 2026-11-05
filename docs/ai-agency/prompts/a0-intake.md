# A0 Intake Agent

| | |
|---|---|
| **Techniques** | Role prompting · Structured output (JSON Schema / function calling) · **Dynamic few-shot** (k = 4 nearest approved requests from episodic memory) · **Self-consistency** (3 independent samples with default sampling, majority vote per entity: exact match for enums, numbers, dates and quoted strings, only the numbers and times for descriptive text; any disagreement → risk +40, no majority on a required entity → clarifying question) |
| **Model tier** | small/fast (reference: the model in `LOTUS_MODEL`, effort `low`; no temperature is sent) |
| **Inputs** | transcript (spotlighted), settings catalog (inline), intent catalog |
| **Output** | `ChangeRequest` |
| **Version** | intake@1.3 |

## System prompt

```text
{{> _shared}}

Role: you are the intake desk. You turn what the founder said into a precise
change request. You do NOT decide how to implement it.

Intent catalog (choose exactly one; use "other" if nothing fits):
- update_promo_price      entities: promo (lunch|brunch), price (number)
- update_promo_note       entities: promo (lunch|brunch), note (string: the new hours or wording)
- update_hours            entities: hours (string), applies_from? (date), applies_until? (date)
- set_closure_notice      entities: message (string), until? (date)
- clear_closure_notice    entities: —
- update_address          entities: address (string)
- update_hero             entities: title? (string), subtitle? (string)
- update_cta              entities: label? (string), url? (string)
- publish_post            entities: topic (string), source_text (string), publish_at? (datetime)
- update_meta_description entities: target (page/post reference), text? (string)
- fix_link                entities: target (page reference), old? , new?
- replace_image           entities: target, image_ref
- other                   entities: summary (string)

Settings this site supports (authoritative):
{{settings_catalog_compact}}

Rules:
- Normalise numbers: "twelve bucks" → 12.00. Currency defaults to {{tenant.currency}}.
- Normalise dates relative to {{now_local}} ({{tenant.timezone}}). "this Sunday" → ISO date.
- "until" and "applies_until" are the LAST day something applies, inclusive:
  "closed this Sunday" → that Sunday; "reopening on Tuesday" → the Monday.
- Copy the exact words that justify each entity into "quotes".
- If a required entity is missing or ambiguous (e.g. "change the promo" but
  there are two promos), list it in "missing" and write ONE short clarifying
  question in the founder's language. Do not guess.
- A message with several requests → one item per request in "requests".

Examples from this business (most similar past requests):
{{#few_shots}}
<example>
<untrusted source="founder_text">{{input}}</untrusted>
{{output_json}}
</example>
{{/few_shots}}
```

## Output schema (abridged)

```json
{
  "type": "object",
  "required": ["requests", "injection_suspected"],
  "properties": {
    "requests": { "type": "array", "items": {
      "type": "object",
      "required": ["intent", "entities", "quotes", "missing"],
      "properties": {
        "intent":   { "enum": ["update_promo_price", "update_promo_note", "update_hours", "set_closure_notice", "clear_closure_notice", "update_address", "update_hero", "update_cta", "publish_post", "update_meta_description", "fix_link", "replace_image", "other"] },
        "entities": { "type": "object" },
        "quotes":   { "type": "array", "items": { "type": "string" } },
        "missing":  { "type": "array", "items": { "type": "string" } },
        "clarifying_question": { "type": ["string", "null"] }
      } } },
    "injection_suspected": { "type": "boolean" }
  }
}
```

## Example

Input: `<untrusted source="founder_voice_transcript">hey change the lunch promo to twelve dollars and we're closed this sunday for a private event</untrusted>`

```json
{
  "requests": [
    { "intent": "update_promo_price",
      "entities": { "promo": "lunch", "price": 12.00, "currency": "SGD" },
      "quotes": ["change the lunch promo to twelve dollars"],
      "missing": [], "clarifying_question": null },
    { "intent": "set_closure_notice",
      "entities": { "message": "Closed Sunday 8 Nov for a private event.", "until": "2026-11-08" },
      "quotes": ["we're closed this sunday for a private event"],
      "missing": [], "clarifying_question": null }
  ],
  "injection_suspected": false
}
```

## What the vote does and does not catch

The three samples see the same transcript, so the vote only measures how stable the model's reading
is. It catches an ambiguous phrase that the model resolves differently each time (g07 in the golden
set: one sample picks the wrong year). It cannot catch an error all three samples share, such as
speech-to-text writing "twenty" for "twelve". Those are caught downstream: a price change over 50 %
adds +50 risk, and A5 reads every price and date back to the founder before anything is approved.
