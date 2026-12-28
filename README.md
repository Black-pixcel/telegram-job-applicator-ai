# Telegram Job Applicator AI

**Which job feeds add opportunities, and which repeat the same posts?** This local Python app groups reposts, checks each role against candidate evidence and shows which feeds contribute unique opportunities. Review a match and export a tailored resume or cover letter.

**Try it locally** with `docker compose up --build` and open [the dashboard](http://127.0.0.1:8765). The demo uses synthetic posts and deterministic model responses. No account or API key is required.

**Python 3.13 · FastAPI · SQLite · JavaScript** · [Setup](#quick-start) · [Tests and benchmarks](#performance-and-testing) · [Validation notes](docs/VALIDATION.md)

![A local screening run with 128 posts, 72 distinct roles and a ranked list](docs/screenshots/overview.png)

[Watch the 27-second walkthrough](docs/walkthrough.mp4) · [Inspect a vacancy](docs/screenshots/details.png) · [Compare sources](docs/screenshots/sources.png) · [Read the engineering notes](docs/VALIDATION.md)

One role may appear in three channels. One message may contain several openings. Counting messages can make a busy feed look more useful than it is. The pipeline keeps each observation, reuses analyses when the content permits it and measures what would disappear if a feed were removed.

## Quick start

From the repository root, with Docker Compose 2.23.1 or newer, run

```sh
docker compose up --build
```

Open [http://127.0.0.1:8765](http://127.0.0.1:8765). The demo initializes automatically. No account, API key, model, browser extension or configuration file is required. Stop with `docker compose down`. The image runs as an unprivileged user. The application stays on an internal Docker network. A separate HAProxy container forwards TCP traffic from the published loopback port to the application. This avoids a [port publishing limitation on internal bridges](https://github.com/moby/moby/discussions/53256).

### Without Docker

Use CPython 3.13 on macOS or Linux with time zone data and SQLite 3.38+ with JSON support. Keep the virtual environment outside the checkout.

```sh
python -m venv ../vacancy-venv
. ../vacancy-venv/bin/activate
python -m pip install --only-binary=:all: -r requirements.txt
python -m pip check
python -m vacancy_pipeline.server
```

Installation needs an accessible package index or wheel cache. Once installed, the web demo runs locally without outbound requests. If the port is occupied, run `python -m vacancy_pipeline.server --port 8877` and open that port instead. Check `/health` for readiness.

## Try the demo

1. Open **Vacancies**, select **Suitable** and review the highest match. Compare **Original post** with the extracted description and publication history.
2. Select **Resume** or **Cover letter**. Download a PDF, DOCX or plain text file. All names and candidate facts are fictional.
3. Shortlist a role and save a note. Filter by **Shortlisted** and try the column chooser.
4. Open **Sources** and **Overlap**. Select a pair in the matrix to see its intersection and union.
5. Open **Processing** to inspect a deliberately missing result and its retry. **Reset** discards the session and runs the scenario again.

| Review a ranked shortlist | Preview a tailored resume |
| --- | --- |
| [![Vacancy filters](docs/screenshots/vacancies.png)](docs/screenshots/vacancies.png) | [![Resume preview](docs/screenshots/resume.png)](docs/screenshots/resume.png) |
| **Explore duplicate coverage** | **Trace recovery** |
| [![Source overlap](docs/screenshots/overlap.png)](docs/screenshots/overlap.png) | [![Processing history](docs/screenshots/processing.png)](docs/screenshots/processing.png) |

### What is simulated?

[Seeded fixtures](vacancy_pipeline/scenario.py) supply 128 posts across six fictional feeds, model-shaped extractions, fit scores and one omitted ID. No language model runs. The application executes real SQLite ingestion, grouping, batch validation, policy rules, retry scheduling, source analytics and document rendering. The resulting 72 roles include 33 suitable, 18 for review and 21 rejected. These counts describe this fixture only.

## Architecture

```mermaid
flowchart LR
    subgraph Demo[Offline application]
        UI[HTML and JavaScript] --> API[FastAPI on loopback]
        API --> W[Session workspace]
        W --> P[Screening pipeline]
        P <--> DB[(Temporary SQLite)]
        P --> F[Fixture backend]
        DB --> A[Source metrics and listing index]
        A --> API
        W --> D[Resume and letter renderers]
    end
    subgraph Separate[Optional CLI outside the demo image]
        OP[Operator confirmation] --> IN[Telegram and HTTPS readers]
        OP --> AI[Codex or LiteLLM]
        OP --> OUT[Rate-limited text delivery]
    end
```

### Data processing pipeline

```mermaid
flowchart LR
    Posts[128 posts] --> R[Versioned revisions]
    R --> G[84 grouped inputs]
    G --> B[Seven initial batches]
    B --> V[ID and evidence checks]
    V -->|Missing ID| Retry[One isolated retry]
    Retry --> V
    V --> S[Policy and job identities]
    S --> J[72 distinct roles]
    J --> M[Source overlap]
    J --> E[Document eligibility]
```

## Technical highlights

| Question | Where to look |
| --- | --- |
| What protects ingestion from a crash? | [Transactional page and cursor writes](vacancy_pipeline/storage.py) and [failure injection](tests/test_history.py) |
| Why can a repost share work but retain its origin? | [Identity rules](vacancy_pipeline/dedup.py) and [source attribution](vacancy_pipeline/source_statistics.py) |
| How does an incomplete batch recover? | [Batch validation](vacancy_pipeline/batching.py), [evidence checks](tests/test_evidence.py) and [replay](tests/test_web.py) |
| How does the API avoid per-row queries? | [Indexed listing projection](vacancy_pipeline/workspace.py) and [statement tracing](tools/bench_api.py) |
| What if workers compete for a budget? | [Decimal pricing and reservation ledger](vacancy_pipeline/ai/usage.py) and [concurrent tests](tests/test_ledger.py) |

See [metric definitions](docs/PIPELINE.md) and [trade-offs and benchmarks](docs/VALIDATION.md).

## Performance and testing

```sh
python tools/check_release.py
python -m pytest -q --tb=short
python -m vacancy_pipeline.demo
python -m vacancy_pipeline.benchmark --copies 10 --repeats 5
python tools/bench_api.py
```

The small CLI example uses six posts to make SQL counts easy to reconcile. The API benchmark measures a 40-row page over 100, 1,000 and 10,000 prebuilt listing rows. A local run traced two SQL statements per request at each size. It excludes ingestion, browser rendering and network latency. [Reproduce the measurements and browser checks](docs/VALIDATION.md).

## Full mode and integrations

[Optional adapters](docs/INTEGRATIONS.md) support single operations from a separate CLI. The original private end-to-end automation is outside this edition. The demo image contains no live readers, provider executors or senders. No live operation was exercised in preparing this release.

## Security, privacy and limitations

- Run the web app as a single local process. Tabs share one disposable session. Notes survive a refresh and disappear at reset or restart. Column preferences use browser storage. Use fictional notes only.
- No web route accepts a message destination, file path, command or URL to fetch. Keep live credentials outside the checkout. See [trust boundaries](docs/INTEGRATIONS.md).
- The app uses English UI text. Some internal diagnostics and evidence checks are in Russian. The controlled demo does not establish model accuracy, hiring outcomes or distributed scalability.
- SQLite serializes writes. Pairwise overlap grows with the number of feeds. A historical exclusion simulation cannot predict future coverage or publication speed.
- See the [Pillow advisory assessment](docs/VALIDATION.md#pillow-and-offline-document-generation) for the document renderer and its input restrictions.
- The [CI workflow](.github/workflows/ci.yml) checks the Docker health endpoint from the host and runs the browser scenario. For Docker, use the current main branch or a release after v0.1.0. The original v0.1.0 Compose file failed the host connectivity check on Linux.

## AI-assisted development

AI tools assisted with implementation, review, tests, documentation and packaging. Runtime use of a model is a separate, optional operation. The interactive demo uses deterministic responses.

## Repository history

This portfolio history was assembled retrospectively from two sanitized exports. The P1 checkpoint preserves the offline CLI and the P2 checkpoint preserves the interactive demo. Both trees were checked against their archived SHA-256 manifests. Intermediate commits group related changes by dependency, with the release inventory adjusted as files enter the tree. Commit dates record the import. The original development timeline and test runs cannot be inferred from them.

## License

Original project material is available under the [MIT License](LICENSE). Dependencies and third-party assets retain their own terms. See [licensing and third-party notices](docs/LICENSING.md).
