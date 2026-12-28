# Verification guide

## Design choices

| Problem | Implementation and trade-off | Reproduce |
| --- | --- | --- |
| Interrupted ingestion | Store.save_page groups revisions and cursor movement. Page transactions hold a writer lock. | tests/test_history.py injects a cursor failure, replays an unchanged page and edits one post. |
| Duplicate posts and evolving assessments | Content identity is separate from vacancy and fact identity. Conservative matching can retain variants. | tests/test_history.py and tests/test_demo.py cover provenance, score changes and SQL counts. |
| Partial batches | A fixed fixture omits a single ID. The production batch validator retains valid work. Retry state adds storage and branching. | tests/test_web.py verifies eight batches, 84 tasks and one retry. Inspect Processing. |
| Concurrency and uncertainty | A separate ledger serializes reservations and retains uncertain charges. This sacrifices availability until reconciliation. | tests/test_ledger.py simulates simultaneous contenders and unknown outcomes. |
| Efficient list reads | The session materializes one row per role and indexes fit and ID. Reviews join at read time. The initial projection costs time and space. Filtering by substring can still scan the table. | tools/bench_api.py counts statements with SQLite tracing. |
| Reproducible documents | The candidate, facts and templates are fixed. The selected facts and proposed first task change with the track. This cannot evaluate free-form generation. | tests/test_web.py checks three roles, eligibility, content and DOCX metadata. |
| Local trust | Demo and live code have independent entry points. The server does not import transports. | tests/test_integrations.py exercises denials, mock responses, address checks and simulated permits. |

## Local measurements

One local session on macOS arm64, CPython 3.13.2, SQLite 3.51.2. Each row reports the median of five measured runs after one warm-up. There were no network or LLM calls in the timed sections. Hardware, OS scheduling and filesystem state affect timings.

| Workload | Size | Median | SQL statements per request |
| --- | ---: | ---: | ---: |
| Fresh CLI history | 60 posts | 39.472 ms | Unmeasured |
| Fresh CLI history | 600 posts | 321.036 ms | Unmeasured |
| First page of 40 listings | 100 rows | 1.311 ms | 2 |
| First page of 40 listings | 1,000 rows | 1.378 ms | 2 |
| First page of 40 listings | 10,000 rows | 1.896 ms | 2 |

```sh
python -m vacancy_pipeline.benchmark --copies 10 --repeats 5
python -m vacancy_pipeline.benchmark --copies 100 --repeats 5
python tools/bench_api.py
```

The CLI benchmark uses groups of six synthetic posts and verifies counts and output equality. It includes temporary history creation, processing, analytics and cleanup. The API benchmark times FastAPI TestClient requests, including server serialization, against an already populated listing projection. It counts the total and page statements. It excludes building the projection, loopback TCP, browser rendering, external data and provider latency. It cannot establish an improvement over the original private endpoint, which returned a different payload.

## Browser acceptance

Start a fresh local demo in one terminal. In another terminal with the same environment, run

```sh
python -m pip install -r requirements-browser.txt
python -m playwright install chromium
python tools/browser_smoke.py --width 1280
python tools/browser_smoke.py --width 1440
```

This scenario changes a demo review, then clears demo reviews and preferences. It intercepts requests outside the local origin, checks dashboard counts, filtering, the original post, previews, overlap, the processing table and the post-reset state. Use a dedicated instance. PDF and DOCX downloads are tested at the API layer. The recording option captures a shorter read-only tour.

## Pillow and offline document generation

The core environment pins Pillow 13.0.0 for ReportLab. [CVE-2026-137940](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9) affects Pillow through 13.0.0. The upstream advisory identifies 13.1.0 as patched. On 2026-12-28 the latest stable PyPI release was 13.0.0. Recheck the advisory and update the pin once a compatible fixed wheel is available.

The failure requires integer division or modulo in Pillow ImageMath. The supported demo has no image upload, image arithmetic or user-supplied templates. The [document route](../vacancy_pipeline/server.py) selects a stored fictional role, document kind and output format. The [renderer](../vacancy_pipeline/materials.py) uses curated text, escapes PDF paragraphs and writes DOCX paragraphs directly. Review notes and filters do not supply document content. Dashboard screenshots are documentation assets.

The [document tests](../tests/test_web.py) check that editing a note leaves the selected content unchanged and both documents render in all three formats with ImageMath imports blocked. Reassess this boundary before accepting images, user templates or other input formats. Keep dependency alerts enabled.

## Release gate

Use a clean checkout and run `python tools/check_release.py` before staging. It checks an explicit file inventory, hashes of visually reviewed media, selected credential patterns, Python compilation, direct network adapter imports in demo code and common unsafe DOM sinks. This does not inspect prior Git history, replace a dependency audit or prove the absence of secrets. Review every staged file and any changes to the checker itself. The [CI workflow](../.github/workflows/ci.yml) checks the offline health response from the Docker host, runs the browser scenario and verifies container removal after shutdown.
