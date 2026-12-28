# Optional adapters and trust boundaries

The browser always opens the offline workspace. There is no live toggle, credential loader, account browser or path from an assessment to a sender. The separate Python package is intended for a local operator. It is excluded from the Docker build context.

```mermaid
flowchart TD
    P[Screening pipeline] --> F[FakeBackend]
    F --> V[Batch validation and assessment]
    O[Interactive operator] --> G[Opt-in and confirmation]
    G --> L[Local attempt limiter]
    L --> R[AIRequest]
    R --> C[Isolated Codex CLI]
    R --> T[LiteLLM worker]
    C --> A[AIResponse]
    T --> A
    A --> K[Validate one PostResult]
    K --> S[Print role count and stop]
```

## Safe first steps

From the checkout with the core requirements installed, run

```sh
python -m integrations read --dry-run
python -m integrations fetch --dry-run
python -m integrations litellm --dry-run
python -m integrations codex --dry-run
python -m integrations gmail --dry-run
python -m integrations telegram --dry-run
```

Dry-run checks the action name and exits before looking up credentials, creating state or initializing a transport. It performs no connectivity check. For optional use, install `requirements-live.txt` in a separate environment alongside the core requirements. Direct dependencies are pinned. The optional transitive set and account-specific permissions have not been validated end to end.

The CLI reads process variables only. [.env.example](../.env.example) lists the names with blanks and disabled switches. Do not put secrets in the repository, command-line arguments, public logs or screenshots. Use a temporary environment supplied by a trusted local secret manager. No dotenv loader is included.

## Operations

Every real CLI operation requires `--execute`, a terminal, `PORTFOLIO_LIVE=yes` and a typed confirmation. Only run it with permission and after reviewing the selected provider and destination. The programmatic entry point is [operate](../integrations/operations.py). Internal adapter functions are trusted library code, not an access-control boundary for someone who can execute Python.

| Action | Additional configuration | Scope |
| --- | --- | --- |
| read | TELEGRAM_API_ID, TELEGRAM_API_HASH, TELEGRAM_STRING_SESSION, PORTFOLIO_CHANNEL | Up to 20 posts from one public broadcast channel using a pre-authorized session. No login flow or account changes. The library returns message payloads with entity offsets. The CLI prints a count. |
| fetch | PORTFOLIO_HTTPS_URL | One public HTTPS page on port 443. The library returns bounded text. The CLI prints a length. |
| codex | PORTFOLIO_MODEL_CALL=yes, PORTFOLIO_MODEL, authorized local Codex CLI, optionally CODEX_TEXT_HOME | One submitted post. Requires compatible CLI flags and a bundled model supporting the requested settings. Local probes precede inference. Subscription quotas may be consumed. |
| litellm | PORTFOLIO_MODEL_CALL=yes, PORTFOLIO_MODEL, corresponding provider key | One schema-constrained attempt with SDK retries disabled. Route prefixes include gemini, openai, anthropic, openrouter and deepseek. Choose an available schema-capable model yourself. Provider support varies. |
| telegram | Telegram session variables, PORTFOLIO_SEND=yes, PORTFOLIO_RECIPIENT and PORTFOLIO_RECIPIENT_ID | One plain-text message to a human username without the leading at sign. The numeric ID must match. No bots, attachments or link preview. |
| gmail | GMAIL_ACCESS_TOKEN, PORTFOLIO_SEND=yes and PORTFOLIO_RECIPIENT | One plain-text message using a user-provided OAuth access token authorized to send. No token refresh, inbox lookup, attachment or batch mode. |

The live examples deliberately stop after one operation. Read results never feed a model automatically. Model output cannot select a destination. Live documents and bulk dispatch are excluded. The web templates support fictional candidates only.

## Risk controls and remaining limits

- One attempt per minute and three per rolling day per group, with a shared delivery group and a shared model group. The limiter stores only group names and timestamps in `~/.vacancy-portfolio/limits.sqlite3`. A failed or uncertain dispatch consumes a slot. Check provider history before any retry. This local limit is per home directory and depends on the clock. It is neither an account-wide guarantee nor a monetary cap.
- The offline tests of the original [cost ledger](../vacancy_pipeline/ai/usage.py) are separate from the optional single-operation limiter. The CLI does not enforce dollar budgets. Set independent provider limits before any real inference. The LiteLLM request caps output tokens. The Codex wrapper bounds runtime and response bytes, which cannot guarantee billed usage.
- HTTPS reads require TLS 1.2 or newer and refuse to run with SSLKEYLOGFILE set. They validate all resolved addresses, connect to a vetted address, verify the peer and TLS hostname, and reject redirects and compressed or unsupported content. Only bounded HTML and plain text are parsed. No scripts, external PDF/DOCX parsers or browser fallback are used. Review [OWASP SSRF guidance](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html) before changing these controls.
- The API validates hosts, requires matching origin and custom headers for writes, bounds requests and uses parameterized SQL with an internal ordering map. Client code inserts text through DOM APIs. Fixed routes serve a small static asset list and in-memory documents. These measures assume a trusted local machine. See [OWASP guidance on cross-site requests](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html).
- Provider input is untrusted. Codex uses an isolated working directory, disabled tools and read-only sandbox settings. The SDK receives a restricted environment. Structured output checks cannot guarantee semantic truth or resist every prompt injection. Review outputs independently and avoid sensitive inputs.
