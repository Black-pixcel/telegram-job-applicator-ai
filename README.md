# Telegram Job Applicator AI · Offline screening and source analytics

How much unique coverage does a job feed add when several channels repost the same vacancy?

This Python project follows a post from ingestion through structured screening to a source-level decision. It keeps evidence for each publication while reusing work for identical content. A small SQLite example makes the difference between **messages, analyses and jobs** visible.

This is an offline edition extracted from a larger Telegram workflow. It runs the original storage, batching, validation, assessment and source statistics code with an in-process fixture backend. No account, previous database or model key is needed. The live readers, external transports, model clients, document generation, UI and delivery adapters are excluded. AI tools assisted development, testing and preparation of this edition.

## Run locally

Use CPython 3.13 on macOS or Linux with SQLite JSON functions, a local temporary directory supporting WAL, and system time zone data. From the repository root, in a clean Python environment, run

```sh
python -m venv ../vacancy-venv
. ../vacancy-venv/bin/activate
python -m pip install --only-binary=:all: -r requirements.txt
python -m pip check
python -m vacancy_pipeline.demo
python -m pytest -q --tb=short
python -m vacancy_pipeline.benchmark --copies 10 --repeats 5
```

Package installation requires access to a package index or a local wheel collection. The demo, tests and benchmark work offline after installation. The demo creates and removes a temporary history, profile and diagnostics directory each time. No environment file is read. The optional [.env.example](.env.example) contains shell settings only. Run `python tools/check_release.py` on a **clean source tree**, before adding local files.

## What the example shows

The [fixture](vacancy_pipeline/synthetic.py) has three sources. The same engineering role appears twice in Daily Data and once in SQL Digest. A meetup notice produces an analysis with zero jobs.

| Source | Posts | Role mentions | Distinct jobs | Jobs lost if removed alone |
| --- | ---: | ---: | ---: | ---: |
| Daily Data | 3 | 3 | 2 | 1 |
| SQL Digest | 2 | 1 | 1 | 0 |
| Campus | 1 | 1 | 1 | 1 |

Across sources, six posts produce **four analyses and three distinct jobs**. Fixture scores yield one suitable job, one for review and one rejection. Removing SQL Digest preserves all three jobs in this sample. Removing both feeds that carry the engineering job would lose it. A historical overlap is insufficient evidence to unsubscribe from a live feed.

## Architecture

```mermaid
flowchart LR
    A[Synthetic posts] --> B[SQLite posts and revisions]
    B --> C[Content identity and batching]
    C --> D[Local fixture responses]
    D --> E[Schema and evidence checks]
    E --> F[Assessment policy]
    F --> G[Analyses and vacancy facts]
    G --> H[SQL source funnel]
    G --> I[Overlap and exclusion simulation]
    H --> J[Console summary]
    I --> J
    K[Concurrent test requests] --> L[Separate SQLite quota ledger]
```

## Code review guide

| Question | Implementation | Evidence |
| --- | --- | --- |
| What survives a failed write or an edit? | [Page transactions](vacancy_pipeline/storage.py), [identity](vacancy_pipeline/dedup.py) | [Failure injection and replay](tests/test_history.py) |
| What if a response invents a status or links the wrong role? | [Validation](vacancy_pipeline/batching.py), [source checks](vacancy_pipeline/source_evidence.py) | [Evidence regressions](tests/test_evidence.py) |
| How are uncertainty and hard constraints handled? | [Assessment rules](vacancy_pipeline/assessment_policy.py) | [Policy tests](tests/test_policy.py) |
| Can two workers spend the same remaining budget? | [Ledger](vacancy_pipeline/ai/usage.py), [decimal pricing](vacancy_pipeline/ai/costs.py) | [Concurrent synthetic reservations](tests/test_ledger.py) |
| Why are channel totals non-additive? | [SQL](vacancy_pipeline/source_funnel.sql), [source metrics](vacancy_pipeline/source_statistics.py) | [Expected counts](tests/test_demo.py) |

[Pipeline, metric definitions and benchmark methodology](docs/PIPELINE.md) · [Licensing review](docs/LICENSING.md)

## Limits

- Responses are fixed labels keyed by synthetic text. They cannot measure model accuracy, API cost or live latency. No action can be sent from the supplied entry points.
- The demo covers one screening stage. Shared schemas retain compatibility fields, including document and provider names. Eligibility checks do not generate files. The ledger is exercised separately in tests.
- The storage design assumes local filesystem semantics. A single SQLite writer and pairwise overlap computation constrain scaling. Concurrency across hosts has not been validated.
- Some rules and diagnostics are Russian. The sample has limited language and salary coverage. Matching scores are rule inputs, not calibrated probabilities.
- The local release checker is a narrow inventory and pattern check. It cannot prove the absence of sensitive information, review Git history or provide a security sandbox.
