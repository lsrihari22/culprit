# Culprit

**Finds the service that caused an outage, and shows the evidence.** When one service breaks, dozens of others slow down or
fail with it. Culprit reads their OpenTelemetry data, compares it with normal, and names the most likely cause within a
minute.

**[Open the demo](https://lsrihari22.github.io/culprit/)** and step through six recorded outages in the browser. Nothing to install.

Python · Kafka · PostgreSQL · OpenTelemetry · FastAPI · React and TypeScript · Docker

![An incident: the suspects, the calls that got slower, and charts of the evidence](docs/incident.png)

## Results

| Test | Result |
|---|---|
| **Accuracy** on 490 recorded outages that were not used to design it ([RCAEval](https://github.com/phamquiluan/RCAEval)) | First suspect right in **84%**, compared with 54% for [BARO](https://github.com/phamquiluan/baro), a published method that reads only metrics |
| The 250 of those outages where metrics are all there is, so both methods read the same data | **84%**, compared with 70% for BARO |
| True cause among the first three suspects | **97%** |
| First suspect right when the outage has only lasted 1, 2 or 5 minutes | 74%, 78%, 84% |
| **Crash test:** consumers killed at random while storing telemetry | 1.8 million messages, 84 kills: **0 lost, 0 counted twice** |
| The same test with Kafka's default settings | 600,000 messages, 25 kills: 218,500 counted more than once |
| **Throughput** | 42,000 to 59,000 measurements per second with three consumers, 18,000 to 35,000 with one |

In the other 240 outages Culprit also reads logs, and traces where they were recorded, so part of its lead there comes from having
more data. The benchmark has a version of BARO that reads all three, which I have not tested.

Culprit is not better everywhere: on bugs in the code of one of the systems, BARO wins 23 to 14 out of 30. The
[design document](docs/DESIGN.md#known-weakness) explains why, and how the tests were done. Speed was measured on a laptop
(Core i5-10300H, 16 GB, Windows 11) with everything running on it.

## Try it

With Docker. This starts Culprit and plays back a recorded outage, 60 times faster than it happened:

```sh
docker compose up --build --detach
docker compose run --rm api replay train-ticket-order-delay --alert http://api:4430
```

Open <http://localhost:4430>. The incident appears within half a minute.

To cause an outage yourself, add the small shop that comes with Culprit. Wait three minutes so that Culprit knows what normal
looks like, then slow down one service:

```sh
docker compose --profile shop up --build --detach
curl -X POST localhost:8105/fault/slow     # 8105 is "stock". Also: errors, cpu, and none to repair it
```

The incident appears about 30 seconds later. Recordings cannot be played while the shop is running.

## Connect your own services

1. Send OpenTelemetry traces, metrics and logs to a Collector with [this configuration](deploy/collector.yaml). It turns traces
   into a few numbers per connection and writes them to Kafka.
2. Point Alertmanager at Culprit, so that your existing alerts start an investigation:

   ```yaml
   receivers:
     - name: culprit
       webhook_configs:
         - url: http://culprit:4430/api/alerts
           http_config:
             authorization:
               credentials: <your ALERT_TOKEN>
   ```

Culprit has no login. Keep it on a private network.

| Variable | Meaning |
|---|---|
| `DATABASE_URL`, `KAFKA_BOOTSTRAP` | Where PostgreSQL and Kafka are |
| `ALERT_TOKEN` | Secret for the alert webhook. Without it, alerts are refused |
| `ENTRY_SERVICES` | The services users talk to, separated by commas. Found automatically if empty |
| `RETENTION_HOURS` | How long telemetry is kept (72) |
| `EXPLAIN` | `claude` or `ollama` to offer written summaries. Off if empty |
| `EXPLAIN_MODEL`, `OLLAMA_URL` | Another model, or where Ollama runs |

For summaries by Claude, sign in on the machine that runs the API:

```sh
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

Summaries send service names and measurements to the model you choose. Claude Opus 5.6, the default for `claude`, requires
that Anthropic may keep requests for 30 days. If its safety system declines a request, another Claude model answers.

## How it works

```mermaid
flowchart LR
  services[Your services] --> collector[OpenTelemetry Collector] --> kafka[(Kafka)] --> ingest[Ingest]
  ingest -->|values + read position, one transaction| db[(PostgreSQL)]
  db --> watch[Watch: detect, rank, report] --> db
  alerts[Alertmanager] --> api[API] --> db
  api -->|live| page[Web page]
```

- **Ranking.** A slow service makes everything that calls it slow too, so response times alone cannot tell cause from effect.
  Culprit looks at the time calls spend *between* services. If all connections of one service got slower, and no others did,
  it is the one. Metrics, failing calls and error logs add to the evidence. No training, no names, about 10 ms per incident.
- **Exactly-once storage.** Kafka delivers messages again after a crash. The read position is saved in PostgreSQL together with
  the data, so a message is either stored and marked as read, or neither.
- **Checked summaries.** A language model can write up the incident. Every number and service name it uses is checked against the
  evidence, and sentences that fail are removed. In a test with a small local model (qwen3:4b), 6 of 36 sentences were removed.
  I also damaged 79 good sentences on purpose, and the check caught 77.

The [design document](docs/DESIGN.md) has the reasons, the alternatives and the measurements.

## Develop

You need Python 3.12, [uv](https://docs.astral.sh/uv/), Node.js 22, and Kafka and PostgreSQL at the addresses in
[config.py](culprit/config.py).

```sh
uv sync --all-groups --extra claude
uv run culprit setup
uv run pytest                          # tests that need Kafka and PostgreSQL are skipped without them
uv run python -m bench.crash           # the crash test. Add --control for Kafka's default settings, --seeds 1 11 12 for more runs
uv run python -m bench.load 3          # throughput with three consumers

cd web && npm install && npm run dev
```

To repeat the accuracy test, download the RCAEval data (about 3.3 GB) and prepare it first:

```sh
uv run hf download phamquiluan/RCAEval --repo-type dataset --local-dir data
uv run python -m bench.prepare
uv run python -m bench.run held-out
```

| Folder | What is in it |
|---|---|
| [culprit/](culprit) | The product. Start with [rank.py](culprit/rank.py) and [ingest.py](culprit/ingest.py) |
| [bench/](bench) | Accuracy, crash and load tests, and their results |
| [web/](web) | The web page |
| [demo/](demo) | The shop that you can break |
| [examples/](examples) | Six recorded outages from RCAEval (MIT licence) |

## Licence

MIT
