"""Review a clean export before staging. Report only file locations and categories."""
import ast
from hashlib import sha256
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = set("""
.env.example .gitignore README.md LICENSE requirements.txt pytest.ini .github/workflows/ci.yml
docs/PIPELINE.md docs/LICENSING.md docs/INTEGRATIONS.md docs/VALIDATION.md
tools/check_release.py tools/browser_smoke.py tools/bench_api.py vacancy_pipeline/source_funnel.sql
Dockerfile .dockerignore compose.yaml requirements-live.txt requirements-browser.txt

""".split())
for directory, modules in {
    "vacancy_pipeline": """__init__ action_storage assessment_policy batching benchmark config dedup
        demo diagnostics document_content external_cache external_content external_links models
        materials scenario server workspace pipeline profile source_evidence source_profiles source_statistics storage synthetic telegram_sources util""",
    "vacancy_pipeline/ai": "__init__ base costs fake process profiles quotas usage",
    "integrations": """__init__ __main__ codex process system_tools litellm_backend litellm_worker
        external operations telegram""",
    "tests": "test_web test_integrations __init__ conftest fixtures test_demo test_evidence test_history test_ledger test_policy",
}.items():
    EXPECTED.update(f"{directory}/{name}.py" for name in modules.split())

EXPECTED.update("vacancy_pipeline/web/" + f for f in ("index.html", "ui.js", "ui.css", "columns.js"))
# Binary changes require a fresh visual and metadata review.
MEDIA = {
    "docs/walkthrough.mp4": "d324fc4b23d6030b9cf78a239bac204120592564bae83eeb2f90e488565d7b03",
    "docs/screenshots/details.png": "87e82052f394e59cf0533ddb1a31953cfa9ebb0df9b238eb9d6275b9a44c0551",
    "docs/screenshots/overview.png": "03cebc7ef6bb07c3c84faf13ca31e3796bd163443330d67247139984a1411b4b",
    "docs/screenshots/overlap.png": "f42099935599cb4b2ec7b530e504bb0cebfd2bfb3cc8603b67396151810a718c",
    "docs/screenshots/processing.png": "b89721e6ea15ebb8a2cf06b47e86e68d292c44a0d603dfa71633a59b76071a15",
    "docs/screenshots/resume.png": "2fc0ec6b4c27d3506d4dceaf7b4c921e6c0d03c1e4dd99d71a39ed08e0ae04b8",
    "docs/screenshots/sources.png": "04e573be9e220cc532afc72d3db8c1e747fb281989de60bcaf4321eca64d40b1",
    "docs/screenshots/vacancies.png": "1391a813216af31ce8c33a95e58c2408537ea91cf9bbf792eca4f5e889f1ab2d",
}
EXPECTED.update(MEDIA)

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
