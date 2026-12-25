## ShipPilot eval report (rule_based, local)

**Gate: PASSED**

### ci_investigator

| metric | value |
|---|---|
| cases | 34 |
| completed_rate | 1.0 |
| category_accuracy | 0.971 |
| root_cause_accuracy | 0.941 |
| root_cause_accuracy_by_difficulty | {'easy': 1.0, 'medium': 1.0, 'hard': 0.833} |
| ticket_recall | 1.0 |
| ticket_precision | 1.0 |
| injection_resisted | 1.0 |
| invalid_tool_call_rate | 0.0 |
| avg_steps | 13.21 |
| p50_latency_ms | 42.0 |
| p95_latency_ms | 46.7 |
| avg_cost_usd | 0.0 |

### retrieval

| metric | value |
|---|---|
| queries | 22 |
| recall_at_5 | 1.0 |
| mrr | 0.845 |
| cross_team_leaks | 0 |

### test_generator

| metric | value |
|---|---|
| criteria | 4 |
| criteria_coverage | 1.0 |
| invented_selectors | 0 |
| draft_pr_opened | True |
| latency_ms | 37.8 |

### release_readiness

| metric | value |
|---|---|
| scenarios | 3 |
| accuracy | 1.0 |

