# M3 acceptance evidence: real-model runs, 2026-12-02

These are the raw outputs of `evals/run.py`, copied unchanged from `evals/results/acceptance-2026-12-02/`.

## Setup

| Item | Value |
|---|---|
| Model | `gemini-3.5-flash-lite` for both the agent (`classifier` alias) and the judge (`judge` alias). Provider ID verified through the models API (`3.5-flash-lite-07-2026`). |
| Gateway | Throwaway LiteLLM `main-v1.52.0` container on localhost, using the repo's `deploy/litellm/config.yaml` |
| Tier | Google Gemini API **Free Tier** (no billing linked; confirmed by the project owner). USD amounts are estimates at the Standard paid price of 0.30 / 2.50 per 1M input / output tokens; nothing was billed. |
| Data | Synthetic dataset `bug-analyzer/v1` (14 cases) only; embeddings disabled (fake embedder for the duplicate gates) |
| Controls | Call caps 50 (AC1) and 100 (AC4); spend cap 0.50 USD estimated; 6.5 s pacing; a 429 stops the run with no retry; no paid fallback |

## Runs

| File | Code | Run | Calls (agent / judge) | Est. USD | Exit | Result |
|---|---|---|---|---|---|---|
| `preflight.json` | `79e5e66`, plus the uncommitted alias switch later committed as `b3be65c` | Smoke test | 1 / 1 | 0.00001 | 0 | Both aliases returned 200 from `gemini-3.5-flash-lite` |
| `ac1-live.json` | Same as above | AC1, 14 cases | 28 / 14 | 0.0308 | 1 | Severity 12/14 = 0.857 < 0.90: **FAIL** |
| `ac4.json` | `b3be65c` | AC4 run 1 | 70 / 14 | 0.0573 | 2 | Baseline 12/14. All 14 weakened cases failed `OUTPUT_SCHEMA_INVALID` because of a runtime defect, fixed in `579b490`. **NOT VERIFIED.** |
| `ac4-run2.json` | `579b490` | AC4 run 2 | 56 / 27 | 0.0545 | 1 | Baseline 11/14 (FAIL). Weakened prompt caught. **FAIL**, because the baseline must pass first. |

Total: 211 calls, about 0.14 USD estimated at paid prices; 0 USD billed.

## Baseline severity misses (expected → actual)

| Case | AC1 | AC4 run 1 | AC4 run 2 |
|---|---|---|---|
| `05-cart-render-typeerror` | medium → high | medium → high | medium → high |
| `14-pricing-typeerror-jsonl` | medium → high | medium → high | medium → high |
| `02-checkout-keyerror-repeat` | ok | ok | high → critical |

## Gates in all baseline runs

- **Signature, grounding and the duplicate gates:** 1.0 in every run.
- **Category accuracy:** 0.786, above the 0.70 minimum.
- **G-Eval faithfulness:** 0.99 to 1.0, provisional. The agent and the judge are the same model, so self-preference bias is possible.

## AC4 run 2, weakened prompt

| Gate | Score |
|---|---|
| Severity | 0.462 |
| Category | 0.077 |
| Signature | 0.0 |
| Grounding | 0.0 |
| Faithfulness | 0.0 |

One case (`12-mailer-missing-config`) produced no output. Exit 1: the degradation is caught.
