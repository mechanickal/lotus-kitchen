# A4 QA Judge

| | |
|---|---|
| **Techniques** | **LLM-as-judge** with an **analytic rubric** (per-criterion pass/fail) · **pairwise** before/after comparison · evidence-required verdicts · run on a **different model family** than A3 (reduces self-preference bias) |
| **Model tier** | strong, multimodal |
| **Inputs** | change request, plan ops, deterministic QA results (Playwright, link check, axe, pixel diff regions), before/after screenshots at 1280 px and 390 px |
| **Output** | `Verdict` |
| **Version** | judge@1.1 |

Deterministic checks run first and can fail the build alone:
schema valid, HTTP 200 on all affected URLs, no new broken links, no new axe
violations of serious or critical impact, pixel diff only inside expected
regions (for Tier 0), mobile layout has no horizontal overflow.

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
Screenshots: [before_desktop] [after_desktop] [before_mobile] [after_mobile]
Changed regions: {{diff_regions}}

Score each criterion PASS or FAIL. For every FAIL quote the evidence
(text you read, region you saw, or check ID).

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
