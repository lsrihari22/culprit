# How Culprit works, and why

This explains the decisions behind Culprit, with the measurements that led to them. The [README](../README.md) shows what
it does and how to run it.

```mermaid
flowchart LR
  services[Your services] -->|traces, metrics, logs| collector[OpenTelemetry Collector]
  collector -->|OTLP| kafka[(Kafka)]
  kafka --> ingest[Ingest, one or more]
  ingest -->|values + read position, one transaction| db[(PostgreSQL)]
  db --> watch[Watch]
  watch -->|incident + report| db
  alerts[Alertmanager] -->|webhook| api[API]
  api --> db
  db -->|NOTIFY| api
  api -->|live updates| page[Web page]
```

## Finding the cause

The input is one table: a column per signal, a row per 10 seconds. The output is a ranking of services, each with its
evidence. [rank.py](../culprit/rank.py) is about 230 lines and uses no training and no names. A test renames every service
and expects the same ranking.

**Compare with normal.** For each signal, the median before and after the start of the incident are compared. The rise is
divided by how much the signal usually varies (its interquartile range) plus 5% of its normal level. Without the 5%, the
steadiest signal always wins: memory that never moves gets the blame for growing by 3%.

**Look between services, not only at them.** When a service is slow, everything that calls it is slow too, so response
time alone cannot tell cause from effect. The time a call spends *between* two services can: it is the caller's time minus
the callee's. If the network of one service is slow, all of its connections get slower and no others do. So each service is
scored on two questions:

1. Are all of its connections affected?
2. Are all affected connections its own?

The score is the harmonic mean of the two (F1). The service in the middle of the trouble does well on both. Its neighbours
share only one bad connection with it.

**Do not blame the messenger.** Errors that a service passes on from a service it calls count less against it.

**Add up different kinds of evidence.** The strongest metric, slow connections, failing connections and error logs each
add to the score. Connections count double.

### How it was tested

[RCAEval](https://github.com/phamquiluan/RCAEval) has 735 outages from three demo systems, with a fault injected into a
known service. The 245 outages of Online Boutique were used to design the ranking. The 490 of Sock Shop and Train Ticket
were left alone until the ranking was finished, and then run without further changes. The results are stored with a hash of
`rank.py`, and a test fails if the code no longer matches them.

[BARO](https://github.com/phamquiluan/baro) is the comparison. It reads only metrics. Culprit also reads logs and traces
where the benchmark has them, so the overall result, 84% against 54%, is partly a result of having more data:

| Held-out outages | Culprit | BARO |
|---|---|---|
| RE1: only metrics exist, so both read the same data (250) | 84% | 70% |
| RE2 and RE3: Culprit also reads logs, and traces for Train Ticket (240) | 84% | 37% |
| All (490) | 84% | 54% |

RCAEval also has a version of BARO that reads logs and traces. I have not run it. In the
[TORAI paper](https://doi.org/10.1145/3808137) the extra data hardly changes BARO's first-place accuracy on RE2: it stays
at 0.07 on Sock Shop and goes from 0.67 to 0.69 on Train Ticket.

The version of BARO in this repository is my own code, written after reading the paper and the authors' published code (MIT).
I compared its scores with published ones on four datasets. Three agree to two decimals: RE1 Online Boutique, RE2 Sock Shop and
RE2 Train Ticket. RE2 Online Boutique does not: mine gets 0.14, because one signal that never changes before the fault always
wins there, and the TORAI paper prints 0.67. That paper prints the same row of BARO results for Online Boutique as for Train
Ticket, so I suspect a copying mistake, but I have not confirmed it. Culprit was designed on Online Boutique, so none of the
held-out results depend on this.

TORAI (FSE 2026) is a newer method. It reports first-place accuracy of 0.83, 0.84 and 0.77 on the three RE2 datasets. Culprit
gets 0.96, 0.88 and 0.92. I did not run TORAI, and its test setup may differ, so this is not a direct comparison. The first
of the three numbers is also from the system that Culprit was designed on.

### Known weakness

On code bugs in Train Ticket, Culprit is right in 14 of 30 outages and BARO in 23. Ten of the 16 misses are outages of the
login service. The services that depend on it log many errors, while its own signals barely move and the traces do not mark
the calls as failed. I found this in the held-out data, so I did not tune the ranking to fix it: the result would no longer
be a fair test.

## Storing every message exactly once

Kafka delivers every message *at least* once. If a consumer saves values to the database and is killed before it tells Kafka
how far it has read, the next one reads the same messages again. Added-up values such as request counts would then be too
high, and wrong counts look like real incidents.

Culprit stores the read position in PostgreSQL, in the same transaction as the values. Either both are saved or neither is.
When a consumer takes over a partition, it asks PostgreSQL where to continue, not Kafka.

One case is left. A consumer can freeze, lose its partition to another one, wake up and write old data. So the update of the
position has a condition: it only succeeds if the position is still where this consumer left it. If not, the whole batch is
rolled back.

```sql
UPDATE progress SET next_offset = 1500 WHERE topic = … AND partition = … AND next_offset = 1000
```

[bench/crash.py](../bench/crash.py) tests this. It kills consumers at random while they work through a backlog, and gives every
message a counter of its own, so a lost or repeated message shows up as a 0 or a 2.

My first version of this test was worthless: the consumers were idle most of the time, so even the control passed. The control
now fails badly, which shows that the test can find the problem.

| 600,000 messages per run | Runs | Kills | Lost | Counted more than once |
|---|---|---|---|---|
| Culprit | 3 | 84 | 0 | 0 |
| Kafka's default settings | 1 | 25 | 0 | 218,500 |

Correct does not mean without delay. With a kill every few seconds, Kafka keeps handing partitions from one consumer to the next.
In the worst run, nothing was stored for 38 seconds, and then storing went on where it had stopped.

**Alternatives.** Kafka transactions only cover data that goes back into Kafka. Remembering the ids of all messages works,
but costs a row per message.

## Noticing an incident

An alert is the normal trigger. Alertmanager calls a webhook, and Culprit starts comparing. One outage sets off many alerts, so
alerts that start within 10 minutes of an open incident join it.

There is also a simple detector for setups without alerts. It only watches the service that users talk to, for slow or failing
requests. My first version watched every service, and on the development data it raised up to 3 false alarms per hour, because
with dozens of signals something always looks odd. Watching only what users feel brought that down to 0.6 per hour. The price
is that it misses faults that users barely notice: it caught 37% of the injected ones. That is why alerts come first.

The start time of an incident is never exact. With a start that is wrong by up to 2 minutes in either direction, accuracy on
the held-out outages stays between 81% and 87%, compared with 84% for the exact start.

## Time

Messages arrive late and out of order. Values are filed under the time in the message, and a 10-second bucket counts as
complete once every partition has moved 20 seconds past it. A partition whose data is more than a minute old is ignored, so that
one quiet service cannot stop everything, but only if all its messages have been read. Otherwise a slow consumer would look like a
quiet service, and a report would be written without its data. A test found that mistake in my first version.

The analysis never uses the clock of the machine. That is why a recorded outage can be replayed at 100 times its speed.

## Explaining with a language model

This part is optional and never decides anything. The model gets the finished report and writes a few sentences, each with the
ids of the evidence behind it. Then the code checks every sentence:

- The evidence exists.
- Every service in the sentence is covered by that evidence.
- Every number in the sentence is in that evidence, with the same unit.

Sentences that fail are removed, and the page says how many. What the code cannot check is the reasoning ("this was caused by
…"), and the page says that too.

The model does not name the suspect because it does not need to: the ranking is measured, takes about 10 milliseconds and
gives the same answer every time.

## What I would do next

- **Deploys and configuration changes** as another kind of evidence. Many real outages start with one.
- **More than one cause.** The ranking assumes a single one.
- **Partitioned tables** in PostgreSQL. Old values are deleted by the row now, which is fine for days of data but not for months.
