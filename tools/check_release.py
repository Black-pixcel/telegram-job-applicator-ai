"""Review a clean export before staging. Report only file locations and categories."""
import ast
from hashlib import sha256
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = set("""
.dockerignore
.env.example
.github/workflows/ci.yml
.gitignore
Dockerfile
README.md
compose.yaml
docs/INTEGRATIONS.md
docs/LICENSING.md
docs/PIPELINE.md
integrations/__init__.py
integrations/__main__.py
integrations/codex.py
integrations/external.py
integrations/litellm_backend.py
integrations/litellm_worker.py
integrations/operations.py
integrations/process.py
integrations/system_tools.py
integrations/telegram.py
pytest.ini
requirements-browser.txt
requirements-live.txt
requirements.txt
tests/__init__.py
tests/conftest.py
tests/fixtures.py
tests/test_demo.py
tests/test_evidence.py
tests/test_history.py
tests/test_integrations.py
tests/test_ledger.py
tests/test_policy.py
tests/test_web.py
tools/bench_api.py
tools/browser_smoke.py
tools/check_release.py
vacancy_pipeline/__init__.py
vacancy_pipeline/action_storage.py
vacancy_pipeline/ai/__init__.py
vacancy_pipeline/ai/base.py
vacancy_pipeline/ai/costs.py
vacancy_pipeline/ai/fake.py
vacancy_pipeline/ai/process.py
vacancy_pipeline/ai/profiles.py
vacancy_pipeline/ai/quotas.py
vacancy_pipeline/ai/usage.py
vacancy_pipeline/assessment_policy.py
vacancy_pipeline/batching.py
vacancy_pipeline/benchmark.py
vacancy_pipeline/config.py
vacancy_pipeline/dedup.py
vacancy_pipeline/demo.py
vacancy_pipeline/diagnostics.py
vacancy_pipeline/document_content.py
vacancy_pipeline/external_cache.py
vacancy_pipeline/external_content.py
vacancy_pipeline/external_links.py
vacancy_pipeline/materials.py
vacancy_pipeline/models.py
vacancy_pipeline/pipeline.py
vacancy_pipeline/profile.py
vacancy_pipeline/scenario.py
vacancy_pipeline/server.py
vacancy_pipeline/source_evidence.py
vacancy_pipeline/source_funnel.sql
vacancy_pipeline/source_profiles.py
vacancy_pipeline/source_statistics.py
vacancy_pipeline/storage.py
vacancy_pipeline/synthetic.py
vacancy_pipeline/telegram_sources.py
vacancy_pipeline/util.py
vacancy_pipeline/web/columns.js
vacancy_pipeline/web/index.html
vacancy_pipeline/web/ui.css
vacancy_pipeline/web/ui.js
vacancy_pipeline/workspace.py
""".split())
MEDIA = {}

PATTERNS = {
    "local path": r'/(?:Users|home|private/tmp|Volumes)/[^\s]+|[a-z]:\\+Users\\+',
    "email": r'[\w.+-]+@[\w.-]+\.[a-z]{2,}',
    "phone": r'(?<!\w)\+\d[ (\d)-]{9,17}\d',
    "direct contact": r'(?:t\.me|linkedin\.com/in)/[a-z0-9_-]{4,}',
    "cookie header": r"(?im)^(?:set-cookie|cookie|authorization):[ \t]+\S{8,}",
    "credential": r'\b(?:sk-[\w-]{17,}|gh[pousr]_[\w]{22,}|github_pat_[\w]{20,}|AIza[\w-]{26,}|'
                  r'ya29\.[\w.-]{18,}|\d{7,12}:[\w-]{30,}|1[\w-]{310,}={0,2})|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY',
    "secret assignment": r"""\b(?:token|session|api[_-]?(?:hash|key)|password|client_secret|authorization)['"]?\s*[:=]\s*['"]?[\w.+/-]{12,}""",
}
BLOCKED = {"integrations", "requests", "socket", "smtplib", "http", "httpx", "aiohttp", "subprocess",
           "telethon", "litellm", "openai", "google", "webbrowser", "urllib.request"}


def inspect(root):
    seen = set()
    for base, dirs, files in os.walk(root):
        for name in dirs[:]:
            path = Path(base) / name
            if path.is_symlink():
                yield path.relative_to(root), "symlink"
                dirs.remove(name)
            elif (path == root / ".git" or name in {"__pycache__", ".pytest_cache"}):
                dirs.remove(name)
        for name in files:
            path = Path(base) / name
            rel = path.relative_to(root).as_posix()
            # Finder can recreate metadata immediately. It is excluded from Git, Docker and ZIP.
            if name == ".DS_Store" and not path.is_symlink() and path.is_file():
                continue
            if path.is_symlink() or rel not in EXPECTED:
                yield rel, "unexpected file or symlink"
                continue
            seen.add(rel)
            if rel in MEDIA:
                if sha256(path.read_bytes()).hexdigest() != MEDIA[rel]:
                    yield rel, "unreviewed binary"
                continue
            try:
                body = path.read_text(encoding="utf-8")
            except UnicodeError:
                yield rel, "binary"
                continue
            for category, pattern in PATTERNS.items():
                if re.search(pattern, body, re.I):
                    yield rel, category
            if rel.startswith("vacancy_pipeline/web/") and re.search(
                    r"\b(?:innerHTML|outerHTML|insertAdjacentHTML|eval)\b", body):
                yield rel, "unsafe DOM sink"
            if rel.endswith(".py"):
                compile(body, rel, "exec")
            if rel.startswith("vacancy_pipeline/") and rel.endswith(".py"):
                for node in ast.walk(ast.parse(body, filename=rel)):
                    if isinstance(node, ast.Import):
                        modules = [item.name for item in node.names]
                    elif isinstance(node, ast.ImportFrom) and not node.level:
                        modules = [node.module] + [f"{node.module}.{item.name}" for item in node.names]
                    else:
                        continue
                    if any(m in BLOCKED or m.split(".")[0] in BLOCKED for m in modules):
                        yield rel, "transport or process import"
    for missing in sorted(EXPECTED - seen):
        yield missing, "missing"


if __name__ == "__main__":
    findings = list(inspect(ROOT))
    for location, kind in findings:
        print(location, kind, file=sys.stderr)
    if findings:
        raise SystemExit(1)
    print(f"Release check passed for {len(EXPECTED)} files")
