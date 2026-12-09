"""Check the project before you hand it in, and optionally copy a clean version.
Run from the kenari-planner folder:
   python tools/check_submission.py                                  # check only
   python tools/check_submission.py --copy-to ../kenari-planner-submit   # check, then copy the clean files there

Checks:
  1. required files are present
  2. nothing that must stay private would be handed in: .env, the database, caches
  3. no secret inside the files that would be handed in (OpenAI keys, passwords, session secret)
  4. .gitignore and .dockerignore keep .env and data/ out
The copy contains only the files that pass. Your own folder is never changed."""
import argparse
import os
import re
import shutil
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

REQUIRED = ["README.md", "requirements.txt", "Dockerfile", "docker-compose.yml", "docker-compose.testday.yml",
            ".env.example", ".gitignore", ".dockerignore", "dashboard.py", "run.py", "live.py",
            "dashboard/index.html", "dashboard/login.html", "planner/service.py", "planner/parser_llm.py",
            "tools/evaluate.py", "tools/cost_estimate.py", "tools/smoke_test.py",
            "docs/DESIGN.md", "docs/EVALUATION.md", "docs/COST_ESTIMATE.md", "docs/DEMO_SCRIPT.md",
            "docs/DEVELOPMENT_LOG.md", "tools/make_rehearsal.py", "tools/demo_inject.py"]
SKIP_DIRS = {"data", "__pycache__", ".git", ".venv", "venv", "env", ".idea", ".vscode", ".pytest_cache", "node_modules"}
SKIP_FILES = {".env", ".DS_Store", "Thumbs.db"}
SKIP_EXT = {".pyc", ".pyo", ".db", ".sqlite", ".sqlite3", ".log", ".zip"}
TEXT_EXT = {".py", ".md", ".txt", ".html", ".yml", ".yaml", ".json", ".example", ".cfg", ".ini", ".toml", ""}
SECRETS = [
    (re.compile(r"sk-[A-Za-z0-9_\-]{20,}"), "OpenAI-style API key"),
]
# KEY=value lines (env style) are checked in every file except Python code, where they are variable names
ENV_SECRETS = [
    (re.compile(r"^[ \t]*(?:set[ \t]+)?OPENAI_API_KEY[ \t]*=[ \t]*[^\s#]+", re.M), "OPENAI_API_KEY with a value"),
    (re.compile(r"^[ \t]*(?:set[ \t]+)?DASHBOARD_SECRET[ \t]*=[ \t]*[^\s#<]+", re.M), "DASHBOARD_SECRET with a value"),
]
EXAMPLE_USERS = "planner:viewer:change-me,lead:approver:change-me-too"


def walk():
    """(relative path, skipped reason or None) for every file in the project."""
    for d, dirs, files in os.walk(ROOT):
        rel_d = os.path.relpath(d, ROOT)
        keep = []
        for x in dirs:
            if x in SKIP_DIRS:
                yield os.path.normpath(os.path.join(rel_d, x)) + os.sep, "folder left out"
            else:
                keep.append(x)
        dirs[:] = keep
        for f in files:
            rel = os.path.normpath(os.path.join(rel_d, f))
            ext = os.path.splitext(f)[1].lower()
            if f in SKIP_FILES:
                yield rel, "private file left out"
            elif ext in SKIP_EXT:
                yield rel, f"{ext} file left out"
            else:
                yield rel, None


def scan_secrets(rel):
    path = os.path.join(ROOT, rel)
    if os.path.splitext(rel)[1].lower() not in TEXT_EXT or os.path.getsize(path) > 2_000_000:
        return []
    text = open(path, encoding="utf-8", errors="replace").read()
    hits = []
    rules = SECRETS + ([] if rel.endswith(".py") else ENV_SECRETS)
    for rx, what in rules:
        for m in rx.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            hits.append(f"{rel}:{line}: {what}")
    for m in re.finditer(r"^[ \t]*(?:set[ \t]+)?DASHBOARD_USERS[ \t]*=[ \t]*(\S+)", text, re.M):
        if m.group(1) != EXAMPLE_USERS and not rel.endswith(".py"):
            hits.append(f"{rel}:{text.count(chr(10), 0, m.start()) + 1}: DASHBOARD_USERS with real passwords")
    return hits


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--copy-to", default=None, help="copy the clean project into this NEW folder")
    a = ap.parse_args()
    problems, notes = [], []

    for r in REQUIRED:
        if not os.path.isfile(os.path.join(ROOT, r)):
            problems.append(f"missing required file: {r}")

    files, left_out = [], []
    for rel, why in walk():
        (left_out if why else files).append((rel, why))
    for rel, _ in files:
        problems += [f"secret in a file that would be handed in: {h}" for h in scan_secrets(rel)]

    for ign, needed in ((".gitignore", (".env", "data/")), (".dockerignore", (".env", "data/"))):
        p = os.path.join(ROOT, ign)
        lines = open(p, encoding="utf-8").read().split() if os.path.isfile(p) else []
        for n in needed:
            if n not in lines:
                problems.append(f"{ign} does not list {n}")

    if os.path.isfile(os.path.join(ROOT, ".env")):
        notes.append(".env exists here (fine): it is left out of the copy and must never be committed or zipped")
    if not os.path.isdir(os.path.join(ROOT, "scenarios", "own")):
        notes.append("scenarios/own/ is missing: run  python tools/make_scenarios.py")
    if not os.path.isfile(os.path.join(ROOT, "eval", "results.md")):
        notes.append("eval/results.md is missing: run  python tools/evaluate.py --llm --variants 5")

    print(f"Project: {ROOT}")
    print(f"Files to hand in: {len(files)}   left out: {len(left_out)}")
    for rel, why in left_out:
        print(f"  left out  {rel}  ({why})")
    for n in notes:
        print(f"  note      {n}")
    if problems:
        print("\nPROBLEMS (fix before handing in):")
        for p in problems:
            print(f"  - {p}")
        sys.exit(1)
    print("\nOK: no secrets found, required files present, private files left out.")

    if a.copy_to:
        dest = os.path.abspath(a.copy_to)
        if os.path.exists(dest):
            sys.exit(f"{dest} already exists: choose a new folder name (nothing was copied)")
        for rel, _ in files:
            os.makedirs(os.path.dirname(os.path.join(dest, rel)), exist_ok=True)
            shutil.copy2(os.path.join(ROOT, rel), os.path.join(dest, rel))
        print(f"Copied {len(files)} files to {dest}")


if __name__ == "__main__":
    main()