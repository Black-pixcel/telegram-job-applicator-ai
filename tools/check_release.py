"""Review a clean export before staging. Report only file locations and categories."""
import ast
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = set("""
.env.example .gitignore README.md requirements.txt pytest.ini .github/workflows/ci.yml
docs/PIPELINE.md docs/LICENSING.md tools/check_release.py vacancy_pipeline/source_funnel.sql
""".split())
for directory, modules in {
    "vacancy_pipeline": """__init__ action_storage assessment_policy batching benchmark config dedup
        demo diagnostics document_content external_cache external_content external_links models
        pipeline profile source_evidence source_profiles source_statistics storage synthetic telegram_sources util""",
    "vacancy_pipeline/ai": "__init__ base costs fake process profiles quotas usage",
    "tests": "__init__ conftest fixtures test_demo test_evidence test_history test_ledger test_policy",
}.items():
    EXPECTED.update(f"{directory}/{name}.py" for name in modules.split())

PATTERNS = {
    "local path": r'/(?:Users|home|private/tmp|Volumes)/[^\s]+|[a-z]:\\+Users\\+',
    "email": r'[\w.+-]+@[\w.-]+\.[a-z]{2,}',
    "phone": r'(?<!\w)\+\d[ (\d)-]{9,17}\d',
    "direct contact": r'(?:t\.me|linkedin\.com/in)/[a-z0-9_-]{4,}',
    "credential": r'\b(?:sk-[\w-]{17,}|gh[pousr]_[\w]{22,}|github_pat_[\w]{20,}|AIza[\w-]{26,}|'
                  r'ya29\.[\w.-]{18,}|\d{7,12}:[\w-]{30,}|1[\w-]{310,}={0,2})|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY',
    "secret assignment": r"""\b(?:token|session|api[_-]?(?:hash|key)|password|client_secret|authorization)['"]?\s*[:=]\s*['"]?[\w.+/-]{12,}""",
}
BLOCKED = {"requests", "socket", "smtplib", "http", "httpx", "aiohttp", "subprocess",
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
            if path.is_symlink() or rel not in EXPECTED:
                yield rel, "unexpected file or symlink"
                continue
            seen.add(rel)
            try:
                body = path.read_text(encoding="utf-8")
            except UnicodeError:
                yield rel, "binary"
                continue
            for category, pattern in PATTERNS.items():
                if re.search(pattern, body, re.I):
                    yield rel, category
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
