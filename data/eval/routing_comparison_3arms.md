# The comparison of the routes

Real runs of the three arms over the same cohort of cases, over the same ledger, with the deterministic judge of the repository, several runs per case. The mean, the minimum and the maximum are across the runs, and every number carries the runs and the cases behind it: they are a trend and not a statistical significance. The money is the tokens of the trace at the verified prices of the registry, with the cached input at the full input price, so it can only overestimate. The judge of the arms is the deterministic one with the stub of the NLI of the repository, and the client of the exchange runs on the fixtures of the repository: the absolute numbers are not the numbers of the published online report, and the three arms are the ones that are comparable with each other.

Every arm ran 3 runs over the same 31 cases. The digest of the cases is `28f16cabcbb7391112ac6a7bbe6567ec877eeba3207dd1caa3c3933761362351` and the ledger of the arms is `994667ee48fb14a1f59858b2861716e291e9bd235c0817bf9c34904a9e10e91a`.

| The model | Input per million | Output per million | Verified |
| --- | --- | --- | --- |
| openai:gpt-4.1 | 2.00 | 8.00 | 2026-12-08 (provider) |
| openai:gpt-4.1-mini | 0.40 | 1.60 | 2026-11-08 (manual) |

## The arm `one_model`

One model in the four slots of the run: openai:gpt-4.1-mini.

| Slot | The model of the slot |
| --- | --- |
| agent | openai:gpt-4.1-mini |
| triage | openai:gpt-4.1-mini |
| sql | openai:gpt-4.1-mini |
| policy | openai:gpt-4.1-mini |

The accuracy is 0.648 (min 0.6255760368663594, max 0.6820276497695852) over 3 runs of 31 cases, and 17.0 cases per run carried every expected fact (min 16, max 18, of 31).
The money per correct case is 0.007431 dollars (min 0.007208, max 0.007622) over 3 of 3 runs.
The money of one run is 0.126179 dollars (min 0.121948, max 0.129739) over 3 of 3 runs.
The p95 of the latency is 12154.7 ms (min 11140, max 13881) over 3 runs of 31 cases.

## The arm `cascade_v1`

The route of ADR-109: the SQL and the answer on openai:gpt-4.1, the plan and the rewrite of the policy search on openai:gpt-4.1-mini.

| Slot | The model of the slot |
| --- | --- |
| agent | openai:gpt-4.1 |
| triage | openai:gpt-4.1-mini |
| sql | openai:gpt-4.1 |
| policy | openai:gpt-4.1-mini |

The accuracy is 0.6269 (min 0.6094470046082949, max 0.6417050691244239) over 3 runs of 31 cases, and 16.33 cases per run carried every expected fact (min 16, max 17, of 31).
The money per correct case is 0.032073 dollars (min 0.030369, max 0.033866) over 3 of 3 runs.
The money of one run is 0.523294 dollars (min 0.511750, max 0.541860) over 3 of 3 runs.
The p95 of the latency is 8424.7 ms (min 8242, max 8635) over 3 runs of 31 cases.

## The arm `cascade_sql`

The route of ADR-110, chosen by the router: only the SQL on the capable model, the rest on the light one.

| Slot | The model of the slot |
| --- | --- |
| agent | openai:gpt-4.1-mini |
| triage | openai:gpt-4.1-mini |
| sql | openai:gpt-4.1 |
| policy | openai:gpt-4.1-mini |

The accuracy is 0.6503 (min 0.6386328725038403, max 0.6586021505376345) over 3 runs of 31 cases, and 17.0 cases per run carried every expected fact (min 17, max 17, of 31).
The money per correct case is 0.008101 dollars (min 0.007940, max 0.008230) over 3 of 3 runs.
The money of one run is 0.137713 dollars (min 0.134974, max 0.139907) over 3 of 3 runs.
The p95 of the latency is 10619.7 ms (min 8835, max 11747) over 3 runs of 31 cases.

