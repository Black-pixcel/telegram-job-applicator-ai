# Data pipeline and metric contracts

## Follow one role

1. [Synthetic inputs](../vacancy_pipeline/synthetic.py) produce three observations of the same engineering vacancy with distinct source and message pairs. The fictional profile contains no personal identifiers.
2. [Store.save_page](../vacancy_pipeline/storage.py) writes messages, revisions, scan counts and cursor in one transaction. A repeated unchanged observation can be tracked without scheduling a new revision. An edit moves the current pointer and preserves old rows.
3. [Pipeline](../vacancy_pipeline/pipeline.py) groups identical inputs with [post_identity](../vacancy_pipeline/dedup.py). Formatting entities and destinations matter. For context-sensitive channels the source and publication time also matter. The cache version includes profile metadata, the request contract and policy. Change the fixture version if labels change in an experiment with persistent storage.
4. [Batches](../vacancy_pipeline/batching.py) constructs requests with post IDs. [FakeBackend](../vacancy_pipeline/ai/fake.py) returns predefined responses. Validation correlates IDs, checks schemas and identifies invalid slots. A digest may contain several roles. A missing role must not silently shift evidence onto its neighbour.
5. [Policy](../vacancy_pipeline/assessment_policy.py) checks the proposed decision against evidence and preferences. A score near a threshold can require review. Unverified closure is distinct from confirmed closure. Document eligibility is a separate predicate.
6. [SQL](../vacancy_pipeline/source_funnel.sql) counts current posts using left joins to keep notices. [Source statistics](../vacancy_pipeline/source_statistics.py) computes cross-source membership and hypothetical losses. The example uses the all-history current view at one fixed observation date. A saved run snapshot and a recomputed current view answer different questions.
7. The [entry point](../vacancy_pipeline/demo.py) prints only totals and per-source metrics and closes the temporary store.

## Grain and reconciliation

| Object | One row represents | Important constraint |
| --- | --- | --- |
| posts | One source/message pair | Pointer to the current revision |
| revisions | One captured post version | Earlier content can remain after an edit |
| source_post_reads | A run observing one message in a source | Re-observation can reuse a revision |
| analyses | One keyed result | Several posts can reuse it |
| assessments | One position in an analysis | A digest can contribute many rows |
| facts | One version of job facts | Links to a vacancy identity |
| vacancy_sources | One assessment and revision pair | Evidence can come from several sources |

For each feed, role mentions count joined assessment rows. Distinct jobs count vacancy IDs. Summing per-feed distinct counts gives four memberships in the example. The union has three jobs. A post with no roles contributes one post and zero mentions. The independent SQL uses current revision links and has no time filter. Reconcile it with the all-history view only on a complete, single-snapshot example like this one.

For feeds A and B, Jaccard is intersection size divided by union size. Directed coverage of A divides the same numerator by the size of A. For Daily Data and SQL Digest, these are 1/2, 1/2 and 1/1 in the reverse direction. An empty denominator yields an absent value. Exclusion loses a job if all its observed sources are excluded. Relevant coverage uses suitable jobs as its denominator. A failed scan, a short window or a mistaken merge can bias all these metrics. Inspect scan completeness, compare windows and sample questionable matches before acting.

## Reproducibility and failure modes

Run `python -m vacancy_pipeline.benchmark --copies 10 --repeats 5` from the root. Each group changes the fictional employer and preserves the internal duplicates. One warm-up precedes the timed samples. Each repeat includes construction, temporary database creation, ingestion, fixture screening, analytics and cleanup. Import and interpreter startup are outside the timer. The command checks expected totals and equality of all repeated summaries, then prints individual wall times, median and environment details. Compare identical arguments on the same machine and filesystem. CI has a small correctness run without a timing threshold.

The ledger tests use fictional tariffs, a controlled clock for quota windows and temporary SQLite files. A transaction reserves a budget before a simulated attempt. An uncertain outcome retains its reservation until reconciliation. There is no provider in the test. The demo does not charge the ledger. This separates accounting tests from throughput measurements.

## Interactive workspace

The six-post example above remains available through the CLI. The [web scenario](../vacancy_pipeline/scenario.py) uses seed 42. It supplies 72 distinct job texts, 44 reposts and 12 non-job notices. Four job descriptions intentionally omit requirements. Title, location, conditions, skills and scores are fixture inputs. The backend omits one matching response on its first attempt. The pipeline then processes the missing ID in a separate request.

```mermaid
flowchart TD
    A[Batch] --> B[Correlate IDs and validate roles]
    B --> C[Persist accepted items]
    B --> D{Missing or invalid item?}
    D -->|Yes and attempts remain| E[Queue only affected items]
    E --> B
    D -->|Limit reached| F[Record unresolved state]
    D -->|No| G[Finish batch]
    C --> H[Apply policy and preserve source lineage]
    H --> I[Build indexed listing view]
```

[Workspace](../vacancy_pipeline/workspace.py) builds the listing projection once per session. Its query assumes one synthetic fact version per vacancy. It is unsuitable for querying arbitrary historical versions without an explicit version-selection rule. The original revision bridge retains individual reposts. Source exclusion metrics use distinct memberships. A feed can contain many suitable roles yet contribute few exclusive ones.

The [document path](../vacancy_pipeline/materials.py) selects evidence from the fictional candidate by track. The server checks eligibility before returning a draft. It never loads a user template or writes a file supplied by a web request. The review status and notes use optimistic version checks in a single event-loop process. Reset replaces the complete temporary workspace and increments the session generation to reject stale edits from another tab.
