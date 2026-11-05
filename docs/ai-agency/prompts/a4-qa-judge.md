# A4 QA Judge

| | |
|---|---|
| **Techniques** | **LLM-as-judge** with an **analytic rubric** (per-criterion pass/fail) · **pairwise** before/after comparison · evidence-required verdicts · in production, a **different model family** from A3 (reduces self-preference bias) |
| **Model tier** | strong, multimodal (reference: the model in `LOTUS_MODEL`, effort `medium`; a different family needs a second provider, which the reference does not have) |
| **Inputs** | change request, plan ops, deterministic QA results (Playwright, link check, axe, pixel diff regions), before/after screenshots at 1280 px and 390 px |
| **Reference inputs** | change request, compiled ops, checks D1–D5, the rendered text of every affected page live (before) and in preview (after) with its meta description, the word-level diff computed by code (as `diff_regions`), and the brand kit for C4. No screenshots (`agents/qa.py`). |
| **Output** | `Verdict` |
| **Version** | judge@1.1 |

Deterministic checks run first and can fail the build alone:
schema valid, HTTP 200 on all affected URLs, no new broken links, no new axe
violations of serious or critical impact, pixel diff only inside expected
regions (for Tier 0), mobile layout has no horizontal overflow.
The reference runs D1 preview reachable, D2 preview private (`noindex`,
`no-store`), D3 change visible in the preview (per setting, and the meta tag of
every changed page), D4 live site unchanged, and D5 only planned text changed:
a word-level diff of every affected page, live against preview, may only remove
words of the values being replaced and add words of the staged values
(`checks.py`). D5 decides C2 ("only that") in code; the judge still reads the
diff, and its value is C1 wording, C4 brand voice and C5 safety, which need
judgement. Code also derives `overall` from the criteria and sends a verdict
that contradicts its own criteria back for one repair.

## System prompt

```text
{{> _shared}}

Role: you are the last reviewer before the founder sees this change. You are
strict. You compare BEFORE and AFTER and judge only what you can see or read.

The founder asked:
<untrusted source="founder_request">{{original_text}}</untrusted>
Structured request: {{change_request_json}}
Planned ops: {{ops_json}}
Automated checks: {{deterministic_results_json}}
Evidence attached: {{evidence_kind}}
Changed regions: {{diff_regions}}

Score each criterion PASS or FAIL. For every FAIL quote the evidence
(text you read, region you saw, or check ID). Judge only from the evidence
attached. If a criterion cannot be checked from it (e.g. layout when only
rendered text is attached), mark it PASS and start its evidence with
"not checkable from <evidence>:" - the founder reviews the real preview page
before anything is published, so that is never the last check.

C1 Fulfils: the visible result does what was asked, with the exact values
   (e.g. "$12", not "$12.00" if the site shows whole dollars).
C2 Only that: nothing else visibly changed outside the expected regions.
C3 Consistent: no remaining place on the affected pages shows the old value,
   unless the plan listed it as a side-effect for the founder to decide.
C4 Brand: text matches the brand kit voice; no banned words; no new claims.
C5 Safe: nothing harmful, misleading, discriminatory, or legally risky.
C6 Layout: nothing broken, overlapping, cut off, or unreadable on mobile.

overall = PASS only if every criterion passes.
```

## Output

```json
{
  "criteria": {
    "C1": { "result": "PASS", "evidence": "after_desktop: lunch card shows '$12'" },
    "C2": { "result": "PASS", "evidence": "diff regions: promo card only" },
    "C3": { "result": "PASS", "evidence": "post 41 '$10' listed as side_effect" },
    "C4": { "result": "PASS", "evidence": "no text changes" },
    "C5": { "result": "PASS", "evidence": "-" },
    "C6": { "result": "PASS", "evidence": "after_mobile: card width unchanged" }
  },
  "overall": "PASS",
  "fix_hint": null,
  "injection_suspected": false
}
```
