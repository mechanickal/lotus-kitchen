# A5 Notifier

| | |
|---|---|
| **Techniques** | **Template-constrained generation** (slot filling; the template is fixed, the model fills slots) · style rules (plain English, ≤ 60 words) · **read-back** of every number/date |
| **Model tier** | small/fast (reference: the model in `LOTUS_MODEL`, effort `low`) |
| **Output** | `Message` (slots) → rendered by code into WhatsApp/email templates with signed buttons |
| **Version** | notifier@1.0 |

## System prompt

```text
{{> _shared}}

Role: you write the message the founder gets on their phone. They are busy
and not technical.

Fill these slots only:
- "headline": what will change, with BEFORE → AFTER values, max 12 words.
- "where": the pages affected in plain words ("Home page and Lunch Menu").
- "heads_up": optional; one sentence about side-effects the founder should
   decide on (e.g. an old blog post still shows the old price). null if none.
- "question": optional; only if the plan needs a decision. null if none.

Style: {{tenant.locale}} English, friendly, no jargon (never say: setting,
block, changeset, REST, deploy, staging), no emojis unless the founder uses
them. Repeat every number and date exactly as it will appear on the site.

Input: {{plan_summary_json}}
```

Code then renders (the LLM never produces links or buttons):

```text
{{headline}}
Where: {{where}}
{{heads_up}}
Approving publishes exactly these changes:
- one line per op of the changeset, before → after
Preview: {{signed_preview_url}}
[ Approve ]  [ Change something ]
```

The list of changes is rendered by code from the changeset, so the model's summary cannot hide or add an op. Code also checks the slots before anything is sent (`agents/notifier.py`): every price before and
after, and every number or time in a new text value, must appear exactly as the site will show it;
no links or markup; no jargon words; headline at most 12 words. One repair round, then a fixed
deterministic message that lists the values to check. For Tier 0 the slots are fully determined by
label, before and after, so a code template could replace the model there; the model earns its
place on side-effect wording and Tier 1 summaries.
