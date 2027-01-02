# M3 acceptance evidence: real-model runs, 2027-01-02

AC1 **PASS** in all three runs, AC4 **PASS**. These are the raw outputs of `evals/run.py`, copied from
`evals/results/m3-acceptance-2.1.1-20261228-180914/`. The JSON files are unchanged; a local folder path was removed
from the logs and from `run_eval.py`. Discussion: [EVALS.md](../../EVALS.md) §2.

## Setup

| Item | Value |
|---|---|
| Agent | `bug-analyzer` 2.1.1, prompt `prompts/bug-analyzer/2.1.1.md` |
| Code | `7763051` plus uncommitted changes, later committed as `e955136`. The agent, prompt, dataset, thresholds and eval code in `e955136` have the same SHA-256 as the files that were run. |
| Model | `gemini-3.5-flash-lite` for both the agent (`classifier` alias) and the judge (`judge` alias) |
| Gateway | Throwaway LiteLLM `main-v1.52.0` container on localhost, with the repo's `deploy/litellm/config.yaml` plus `num_retries: 0`, so that the gateway makes no retries of its own |
| Data | Synthetic dataset `bug-analyzer/v3` (16 cases) only; embeddings disabled (fake embedder for the duplicate gates) |
| Controls | Call caps 80 per AC1 run and 160 for AC4; spend caps 0.10 and 0.20 USD estimated; 6.5 s pacing |
| Provider errors | `run_eval.py` starts the normal runner. It retries HTTP 503 up to five times per call (30 s to 8 min apart) and stops on any other provider error. It changes no scoring, prompt, dataset or threshold. |

## Runs

| File | Run | Calls (agent / judge) | 503 retries | Est. USD | Exit | Result |
|---|---|---|---|---|---|---|
| `preflight.json` | Smoke test | 1 / 1 | 0 | 0.00001 | 0 | Both aliases returned 200 |
| `ac1-run1.json` | AC1 run 1 | 34 / 16 | 2 | 0.0427 | 0 | Severity 16/16: **PASS** |
| `ac1-run2.json` | AC1 run 2 | 32 / 16 | 0 | 0.0429 | 0 | Severity 16/16: **PASS** |
| `ac1-run3.json` | AC1 run 3 | 32 / 17 | 1 | 0.0421 | 0 | Severity 16/16: **PASS** |
| `ac4.json` | AC4 | 65 / 32 | 1 | 0.0756 | 0 | The baseline passes every gate, the weakened prompt fails every gate: **PASS** |

Total: 246 calls, about 0.20 USD estimated at the paid price of 0.30 / 2.50 per 1M input / output tokens.

## Gates

| Gate | AC1 run 1 | AC1 run 2 | AC1 run 3 | AC4 baseline | AC4 weakened | Min |
|---|---|---|---|---|---|---|
| Severity | 1.000 | 1.000 | 1.000 | 1.000 | 0.312 | 0.90 |
| Category | 0.938 | 0.938 | 0.875 | 0.938 | 0.062 | 0.70 |
| Signature | 1.000 | 1.000 | 1.000 | 1.000 | 0.000 | 0.90 |
| Grounding | 1.000 | 1.000 | 1.000 | 1.000 | 0.000 | 1.00 |
| Duplicate recall and precision | 1.000 | 1.000 | 1.000 | 1.000 | 0.000 | 1.00 |
| Faithfulness | 1.000 | 1.000 | 1.000 | 0.981 | 0.000 | 0.70 |

Category misses: `11-deprecation-warnings` (`other` for `configuration`) in every run of agent 2.1.1, and
`16-search-fallback-fails` (`integration` for `availability`) in AC1 run 3. All 16 weakened cases produced an output.

## Limits

- The 2.1.1 wording was written after seeing cases 01 and 02, which are in this dataset.
- The agent and the judge are the same model, so faithfulness may be generous. The other gates use no judge.
- AC4 was run once.
