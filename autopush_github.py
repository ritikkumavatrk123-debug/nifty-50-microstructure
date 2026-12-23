"""Safe, secret-checked auto-commit & auto-push script for GitHub.

Checks:
  1. Verifies `.env` is NOT tracked and scans every modified/untracked text file
     for any secret value currently stored in `.env`. Aborts immediately if a leak is found!
  2. Skips cleanly if working tree has no changes.
  3. Commits with timestamp and pushes to `origin main`.
  4. Appends concise log line to `data/autopush_history.log` (gitignored).
"""

from __future__ import annotations

import argparse
import datetime as dt
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
LOG_PATH = BASE_DIR / "data" / "autopush_history.log"


def run_git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=BASE_DIR,
        capture_output=True,
        text=True,
        check=check,
    )


def log_line(msg: str) -> None:
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S IST")
    line = f"[{ts}] {msg}"
    print(line)
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def load_env_secrets() -> list[str]:
    secrets: list[str] = []
    if not ENV_PATH.exists():
        return secrets
    for ln in ENV_PATH.read_text(encoding="utf-8").splitlines():
        if "=" in ln and not ln.strip().startswith("#"):
            _, val = ln.split("=", 1)
            val = val.strip()
            if len(val) >= 12:
                secrets.append(val)
    return secrets


def scan_for_secrets(secrets: list[str]) -> list[str]:
    leaks: list[str] = []
    # Confirm .env itself is never tracked
    tracked_env = run_git("ls-files", ".env", check=False).stdout.strip()
    if tracked_env:
        leaks.append(".env is tracked by git!")
    if not secrets:
        return leaks

    # Check staged + untracked files (excluding .env)
    status_out = run_git("status", "--porcelain", "-uall").stdout.splitlines()
    for row in status_out:
        rel = row[3:].strip().strip('"')
        if not rel or rel == ".env" or rel.endswith(".duckdb") or rel.endswith(".parquet") or rel.endswith(".xlsx") or rel.endswith(".pdf"):
            continue
        fp = BASE_DIR / rel
        if not fp.is_file():
            continue
        try:
            txt = fp.read_text(encoding="utf-8", errors="ignore")
            for sec in secrets:
                if sec in txt:
                    leaks.append(f"{rel} contains secret starting with {sec[:6]}...")
        except Exception:
            pass
    return leaks


def main() -> None:
    parser = argparse.ArgumentParser(description="Safe auto-commit & push to GitHub.")
    parser.add_argument("--dry-run", action="store_true", help="Check status and secrets without pushing.")
    parser.add_argument("--message", type=str, default=None, help="Optional custom commit message.")
    args = parser.parse_args()

    status = run_git("status", "--porcelain").stdout.strip()
    if not status:
        log_line("NO_CHANGES: working tree is clean, nothing to push.")
        return

    secrets = load_env_secrets()
    leaks = scan_for_secrets(secrets)
    if leaks:
        log_line(f"ABORTED_SECRET_DETECTED: {'; '.join(leaks)}")
        sys.exit(2)

    changed_count = len(status.splitlines())
    if args.dry_run:
        log_line(f"DRY_RUN_OK: {changed_count} changed paths, 0 secret leaks.")
        return

    run_git("add", "-A")
    # Re-verify .env is not staged after `git add -A`
    if run_git("diff", "--cached", "--name-only", ".env", check=False).stdout.strip():
        run_git("reset", "HEAD", ".env", check=False)
        log_line("ABORTED_SECRET_DETECTED: .env somehow entered staging!")
        sys.exit(2)

    msg = args.message or f"Auto-update: {dt.datetime.now().strftime('%Y-%m-%d %H:%M IST')} ({changed_count} paths)"
    commit_res = run_git("commit", "-m", msg, check=False)
    if commit_res.returncode != 0:
        log_line(f"COMMIT_SKIPPED: {commit_res.stdout.strip() or commit_res.stderr.strip()}")
        return

    push_res = run_git("push", "origin", "main", check=False)
    if push_res.returncode != 0:
        log_line(f"PUSH_FAILED: {push_res.stderr.strip()}")
        sys.exit(push_res.returncode)

    sha = run_git("rev-parse", "--short", "HEAD").stdout.strip()
    log_line(f"PUSH_OK: {sha} -> origin/main ({changed_count} paths, 0 secret leaks)")


if __name__ == "__main__":
    main()
