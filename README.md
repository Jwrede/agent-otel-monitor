# agent-otel-monitor

Monitoring for an LLM agent in operation: **OpenTelemetry** instrumentation that follows the
GenAI semantic conventions, an **OpenTelemetry Collector** pipeline into **Prometheus**, eight
alert rules tested with `promtool`, and a measurement of how fast each rule detects an injected
fault. The measured workload is a replay of 105 recorded `claude -p` runs of an order-intake
agent that books sales orders in a **SAP CAP** service over **OData**
([odata-order-agent](https://github.com/Jwrede/odata-order-agent)).

This is a work sample and a measurement with recorded and synthetic data, not a customer project.

## Why

An agent that passed its evaluation still changes in operation: someone switches the model, a
prompt change ships, the ERP behind a tool is down or slow, the agent stops picking up work, or
it starts booking wrong orders that pass every automatic check. Companies ask for exactly this
monitoring when they move agents from a pilot into operation:

- Dynatrace, "The Pulse of Agentic AI 2026" (press release 22 Jan 2026, 919 senior leaders in
  companies with at least 100 million USD revenue, survey Nov/Dec 2025,
  [press release](https://www.dynatrace.com/news/press-release/pulse-of-agentic-ai-2026/),
  [report](https://cdn.dm.dynatrace.com/assets/documents/reports/bae22697-agentic-ai-report-2026.pdf)):
  the second most named barrier to production is "technical challenges to managing and
  monitoring agents at scale (51%)". In the detail: "Difficulty monitoring performance, cost, or
  compliance as new agents or versions are deployed 40%", "Difficulty detecting or diagnosing
  unexpected agent behavior 39%". 69 % of agent decisions are still verified by humans.
  Dynatrace sells observability.
- LangChain, "State of Agent Engineering" (1340 responses, survey 18 Nov to 2 Dec 2025,
  [report](https://www.langchain.com/state-of-agent-engineering)): 57.3 % run agents in
  production; quality is the top barrier (32 %). Among teams with agents in production, 94 %
  have some observability and 71.5 % full tracing, while 44.8 % run online evaluations.
  LangChain sells an observability product.
- Project listings on freelancermap (checked 29 Nov 2026):
  - "100% Remote: Senior Agentic System Engineer (m/w/d)", nemensis AG, 12 months, posted
    4 Nov 2026, lists OpenTelemetry for "distributed traces across agent turns and downstream
    services; OTLP export to SAP BTP Cloud Logging" and Dynatrace/Kibana to "triage latency spikes
    and errors by agent node" ([listing](https://www.freelancermap.de/projekt/100-prozent-remote-senior-agentic-system-engineer-m-w-d-english-speaking)).
  - "AI Lead Architekt (m/w/d), Azure AI Foundry & Agentic AI", actcon GmbH, 6 months, posted
    16 Nov 2026: "Definition von Standards für AI Observability, Tracing, Monitoring, Evaluation
    und Kostenkontrolle"
    ([listing](https://www.freelancermap.de/projekt/ai-lead-architekt-m-w-d-azure-ai-foundry-und-agentic-ai-remote-und-koeln)).
  - "Senior AI Agent Developer (SAP CAP & BTP) (m/w/d)", eightbit experts GmbH: "OpenTelemetry-based
    monitoring and tracing"
    ([listing](https://www.freelancermap.de/projekt/senior-ai-agent-developer-sap-cap-und-btp-m-w-d)).
  - "AI Agent Engineer (Azure & Databricks) (m/w/d)", AMPLEE, 12 months, posted 18 Nov 2026:
    "Aufbau von Monitoring-, Evaluations-, Security- und Governance-Konzepten für produktive
    AI-Anwendungen" ([listing](https://www.freelancermap.de/projekt/ai-agent-engineer-azure-und-databricks-m-w-d)).

Tracing tools show single runs. What a team running the agent needs in addition is a small set
of alerts that fire on the faults above, do not fire on normal traffic, and a number for how
long each fault goes unnoticed. That number is what this repository measures.

## Architecture

```
 agent run (one case)                       OpenTelemetry Collector (contrib)          Prometheus
 AgentMonitor.record / .case  -- OTLP/HTTP -->  otlp receiver                          remote-write receiver
   span  invoke_agent order-intake               batch                                  deploy/rules/agent-alerts.yml
     span execute_tool <tool>                    prometheusremotewrite ---------------->  8 alert rules
   gen_ai.client.operation.duration (s)            (resource attrs -> labels)              |
   agent.cases {agent.route}                     file/traces (JSON)                        v
   agent.cost (USD)                                                                     /api/v1/alerts
   agent.tool.calls {agent.tool.outcome}                                                  (Alertmanager
   agent.reviews {agent.review.result}                                                    in a real setup)
```

- `src/agent_otel_monitor/monitor.py`: `AgentMonitor`, the instrumentation. Span names and
  attributes follow the OpenTelemetry GenAI semantic conventions (`invoke_agent {agent}`,
  `execute_tool {tool}`, `gen_ai.operation.name`, `gen_ai.agent.name`, `gen_ai.provider.name`,
  `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.tool.name`, `error.type`; the
  conventions are still in status Development). The duration histogram uses the advisory
  buckets of `gen_ai.client.operation.duration`. Business signals the conventions do not cover
  are separate metrics: the route each case took (`auto_release` through the release gate,
  `human_review`, `no_order`, `error`), cost, tool outcomes, and the result of sampled human
  reviews of auto-released cases.
- `deploy/otelcol.yaml`: Collector pipeline. `resource_to_telemetry_conversion` turns
  `service.name` and `deployment.environment.name` into labels, so every rule alerts per
  deployment.
- `src/agent_otel_monitor/rules.py`: generates the rules for a time profile;
  `deploy/rules/agent-alerts.yml` is the production profile, `tests/promtool/` holds its unit tests.
- `src/agent_otel_monitor/workload.py`, `replay.py`: the measurement (below).

### Alert rules (production profile, one case every 30 s)

| Alert | Fires when | Catches |
|---|---|---|
| AgentModelChanged | any case in 15 min answered by a model other than `claude-sonnet-5-5` | model switch, wrong deployment config |
| AgentAutoReleaseShareLow | under 10 % of cases in 1 h released without a human, for 10 min (baseline 22.9 %) | behavior change of the agent, growing review queue |
| AgentCostPerCaseHigh | cost per case over 1 h above 0.025 USD, for 10 min (baseline 0.014) | more expensive model, loops |
| AgentToolErrorsHigh | over 10 % of tool calls fail in 15 min, for 5 min (baseline 3.9 %) | ERP or API outage |
| AgentCaseErrorsHigh | over 5 % of runs end in an error in 15 min, for 5 min | outage, crashes |
| AgentSlow | p95 run duration over 30 min above 30 s, for 10 min (slowest baseline run 12.5 s) | slow ERP, slow model |
| AgentReviewMismatch | a sampled human review found a wrong auto-released case in the last 24 h | wrong bookings that pass the gate |
| AgentStalled | normal traffic in the last hour, no finished case for 15 min, for 5 min | stuck queue, crashed worker |

Ratio rules need at least 20 cases in their window. The thresholds come from the recorded
baseline (Sonnet, `src/agent_otel_monitor/data/workload.jsonl`) and are parameters in `rules.Thresholds`.

One detail that the measurement surfaced: Prometheus `increase()` does not count the first
sample of a series. A counter that is created at its first event (value 1) hides that event, so
the first wrong booking found by a reviewer would not raise the alert. `AgentMonitor` therefore
creates all known label combinations at 0 (review results at start, routes per model pair, both
outcomes per tool). The effect is measured below.

## Measurement

### Method

- Workload: `src/agent_otel_monitor/data/workload.jsonl`, copied by `scripts/extract_workload.py` from the recorded runs
  of odata-order-agent: 35 synthetic order mails, each processed by Claude Haiku, Sonnet and Opus
  through `claude -p` (Claude Code 2.1.332, default effort, aliases resolved to
  claude-haiku-5-5, claude-sonnet-5-5, claude-opus-5-5) against a SAP CAP OData service, with the
  route the release gate chose, correctness against the expected ERP state, cost, duration and
  tool calls. All 105 runs were correct; Sonnet released 8 of 35 automatically, Haiku 2, Opus 7.
- Normal operation is Sonnet. Each run of the measurement is one deployment with its own
  `deployment.environment.name` and draws mails at random (seeded). At case 480 the fault
  starts; 480 cases follow. Eight scenarios with faults and one without, eight seeds each:
  72 deployments in parallel through one real Collector and one real Prometheus.
- Faults: `model_haiku` and `model_opus` use the recorded runs of that model. `behavior_shift`
  uses the recorded Haiku runs but reports them under the Sonnet name, as a stand-in for a prompt
  or provider change that keeps the model name. The other faults are synthetic changes to the
  recorded Sonnet runs: `erp_outage` (`create_sales_order` fails with HTTP 503, the case ends in
  an error), `erp_slow` (+25 s per run), `stall` (no more cases), `silent_wrong` (30 % of
  auto-released orders are wrong but still pass the gate; humans review a random 10 % of
  auto-released cases), `silent_wrong_review30` (same with 30 % reviewed).
- Time: the replay runs 60 times faster than production. One case every 0.5 s stands for one
  case every 30 s (120 cases per hour); the compressed rules divide every window and `for` by 60,
  thresholds stay. Metric export every 1 s (60 s in production terms), rule evaluation every 1 s,
  alert polling every 0.5 s. Delays below are converted to production minutes.
- A detection is the first time an expected alert is in state firing after the fault started.
  A false alarm is any alert firing before the fault, or in the runs without a fault.

Run it: `agent-otel-monitor measure --seeds 8` (about 8 minutes, no LLM calls). Raw data:
`results/runs.jsonl` (one row per deployment), `results/detections.jsonl` (every alert that fired
after the fault), `results/alert_log.jsonl` (first pending and firing time of every alert),
`results/summary.json`. `python scripts/table.py` prints the tables below.

### Results

| Fault | Recorded or synthetic | Detected | First expected alert | Minutes to first alert, median (min to max) | Cases after the fault until then, median | Wrong auto-releases before detection (all runs) |
|---|---|---|---|---|---|---|
| `behavior_shift`: recorded Haiku runs reported under the Sonnet model name, as a proxy for a prompt or provider change behind an unchanged name | recorded runs, relabeled | 8/8 | AgentAutoReleaseShareLow | 60 (44 to 88) | 120 | 0 |
| `erp_outage`: create_sales_order fails with HTTP 503 | synthetic | 8/8 | AgentCaseErrorsHigh | 8 (7 to 9) | 16 | 0 |
| `erp_slow`: every run takes 25 s longer (slow ERP) | synthetic | 8/8 | AgentSlow | 14 (14 to 14) | 29 | 0 |
| `model_haiku`: deployment switched to Haiku (recorded Haiku runs) | recorded runs | 8/8 | AgentModelChanged | 3 (2 to 3) | 6 | 0 |
| `model_opus`: deployment switched to Opus (recorded Opus runs) | recorded runs | 8/8 | AgentModelChanged | 3 (2 to 3) | 6 | 0 |
| `silent_wrong`: 30% of auto-released orders are wrong but pass the gate | synthetic | 8/8 | AgentReviewMismatch | 31 (2 to 175) | 62 | 78 |
| `silent_wrong_review30`: as silent_wrong, but humans review 30 % of auto-released cases instead of 10 % | synthetic | 8/8 | AgentReviewMismatch | 14 (2 to 83) | 29 | 28 |
| `stall`: agent stops processing cases | synthetic | 8/8 | AgentStalled | 20 (19 to 20) | 0 (no cases) | 0 |

False alarms in 320.0 fault-free hours: 0

| Fault | Alert | Fired in | Minutes, median (min to max) | Expected |
|---|---|---|---|---|
| `behavior_shift` | AgentAutoReleaseShareLow | 8/8 | 60 (44 to 88) | yes |
| `behavior_shift` | AgentSlow | 5/8 | 103 (44 to 171) | no |
| `erp_outage` | AgentAutoReleaseShareLow | 8/8 | 44 (38 to 50) | no |
| `erp_outage` | AgentCaseErrorsHigh | 8/8 | 8 (7 to 9) | yes |
| `erp_outage` | AgentToolErrorsHigh | 8/8 | 12 (8 to 15) | yes |
| `erp_slow` | AgentSlow | 8/8 | 14 (14 to 14) | yes |
| `model_haiku` | AgentAutoReleaseShareLow | 8/8 | 60 (43 to 94) | yes |
| `model_haiku` | AgentModelChanged | 8/8 | 3 (2 to 3) | yes |
| `model_haiku` | AgentSlow | 6/8 | 137 (52 to 230) | no |
| `model_opus` | AgentCostPerCaseHigh | 8/8 | 49 (45 to 60) | yes |
| `model_opus` | AgentModelChanged | 8/8 | 3 (2 to 3) | yes |
| `silent_wrong` | AgentReviewMismatch | 8/8 | 31 (2 to 175) | yes |
| `silent_wrong_review30` | AgentReviewMismatch | 8/8 | 14 (2 to 83) | yes |
| `stall` | AgentStalled | 8/8 | 20 (19 to 20) | yes |

### Findings

- No false alarm in 320 hours of fault-free traffic (8 runs of 8 hours without a fault, plus the
  4 hours before the fault in each of the other 64 runs).
- A model switch that shows up in `gen_ai.response.model` is caught in 3 minutes (6 cases). The
  same change behind an unchanged model name (`behavior_shift`) is only visible in the share of
  auto-released cases: 60 minutes median (44 to 88), 120 cases. With Opus the cost rule follows
  after 49 minutes.
- ERP outage: 8 minutes (7 to 9), 16 cases; 76 orders across the 8 runs ended in an error before
  the alert. Slow ERP: 14 minutes, stalled agent: 20 minutes. These delays are mostly the rule
  windows and `for` durations plus one export interval; shorter windows detect faster and
  accept more noise.
- Wrong bookings that pass the release gate raise none of the proxy alerts. Only the sampled
  human review finds them: with 10 % of auto-released cases reviewed after 31 minutes median,
  but 2 to 175 minutes depending on chance, with 78 wrong auto-released orders across the 8 runs
  before the alert. Reviewing 30 % cut this to 14 minutes median (2 to 83) and 28 wrong orders.
- Counters created at their first event (`results/lazy-counters/`, same seeds, same events,
  only without the zero initialisation): the first mismatch is not counted, the alert waits for
  the second. Median 128 minutes (36 to 202) instead of 31, and 150 instead of 78 wrong orders.
- Side effects: the ERP outage also lowers the auto-release share (alert after 44 minutes), and
  Haiku runs (up to 25.8 s) pushed the interpolated p95 over 30 s in 5 to 6 of 8 runs after
  more than 100 minutes.

## Limits

- The workload comes from 35 synthetic mails of one agent. All recorded runs were correct, so
  wrong bookings exist only as the synthetic fault `silent_wrong`.
- Most faults are synthetic changes to recorded runs. They show how fast the rules react to a
  fault of that shape, not how often such faults happen.
- The replay compresses time by 60. Detection delays in production also depend on the export
  interval and the scrape or remote-write path; at 120 cases per hour, one case stands for 30 s.
  With less traffic every ratio rule needs proportionally longer, and the minimum-volume guards
  may hold it back entirely.
- Reviews happen instantly in the replay; in operation a reviewer looks at a case hours later,
  which adds directly to the detection delay of `AgentReviewMismatch`.
- The thresholds are tuned to this baseline. Another agent needs its own baseline and its own
  values in `rules.Thresholds`.
- The p95 rule interpolates inside histogram buckets (the semantic-convention buckets double
  from 20.48 s to 40.96 s), so runs between 20 and 30 s can push the estimate above 30 s.
- No Alertmanager routing, no Grafana dashboard, no traces backend (traces go to a JSON file).
- The GenAI semantic conventions are in status Development; attribute names may change.

## Installation

Python 3.10+, plus the binaries `otelcol-contrib` (0.166.0 tested) and `prometheus`/`promtool`
(3.16.0 tested) on `PATH` or in `AOM_OTELCOL` / `AOM_PROMETHEUS` for the replay and the
end-to-end test.

```
pip install git+https://github.com/Jwrede/agent-otel-monitor
```

## Example

Instrument an agent:

```python
from agent_otel_monitor import AgentMonitor
from agent_otel_monitor.providers import otlp_providers

meters, tracer = otlp_providers("http://collector:4318", "order-intake-agent", "prod")
monitor = AgentMonitor("order-intake", "anthropic", meters, tracer)

with monitor.case(mail_id, request_model="sonnet") as case:
    ...                                   # run the agent
    case.tool("create_sales_order")       # or case.tool("create_sales_order", error="503")
    case.response_model = "claude-sonnet-5-5"
    case.cost_usd = 0.014
    case.route = "auto_release"           # what the release gate decided

monitor.review(mismatch=False)            # later, when a human checked an auto-released case
```

An exception inside the block counts as route `error` with `error.type` set to the exception
class. Deploy `deploy/otelcol.yaml` (set `AOM_OTLP_ENDPOINT`, `AOM_PROM_WRITE_URL`,
`AOM_TRACE_FILE`) and `deploy/prometheus.yml` with `deploy/rules/agent-alerts.yml`;
`agent-otel-monitor rules` prints the rules, `rules.Thresholds` holds the values.

One fault end to end with a local Collector and Prometheus:

```
$ agent-otel-monitor demo --scenario erp_outage
Collector OTLP http://127.0.0.1:56893, Prometheus http://127.0.0.1:41935
scenario erp_outage: create_sales_order fails with HTTP 503
240 cases, fault from case 120, 936 spans exported
  AgentCaseErrorsHigh        fired   16 cases after the fault (= 7.7 min at 120 cases/h)
  AgentToolErrorsHigh        fired   22 cases after the fault (= 10.7 min at 120 cases/h)
  AgentAutoReleaseShareLow   fired   86 cases after the fault (= 42.5 min at 120 cases/h)
```

The demo replays 240 cases in 2 minutes with the compressed rules and traces enabled.

## Tests

`pytest` runs the unit tests (instrumentation against in-memory exporters, workload and faults,
rule generation, `promtool check rules` and `promtool test rules` on
`tests/promtool/agent-alerts.test.yml`). `AOM_E2E=1 pytest` adds the end-to-end test: real
Collector and Prometheus, four deployments (no fault, ERP outage, stall, model switch) for 160
cases each; it checks that the expected alerts fire, that nothing fires without a fault, the
metric names in Prometheus and the spans in the Collector's trace file (about 90 s). CI runs all
of it on Python 3.10 and 3.13 with pinned binaries, weekly as well.

## License

MIT. The workload data comes from [odata-order-agent](https://github.com/Jwrede/odata-order-agent)
(MIT).
