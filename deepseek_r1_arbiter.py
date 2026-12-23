"""Seat #7: DeepSeek-R1 Reasoning Arbiter & Devil's Advocate for the Nifty 50 Desk.

Inspired directly by DeepSeek-R1 (DeepSeek-AI):
  - Uses explicit Chain-of-Thought (<think>...</think>) self-verification & reflection
    to cross-examine the 6 specialist agents' outputs and detect contradictions,
    horizon mismatches (T+1 vs T+5), and tail risks BEFORE issuing the final desk plan.
  - Strictly grounded in REAL DuckDB data (read-only) — NEVER invents prices or numbers.

Supports (auto-detected, zero hardcoded secrets):
  1. Local Ollama (preferred, 100% free & offline): deepseek-r1:7b / 8b / 1.5b / latest
  2. Official DeepSeek API (optional): set DEEPSEEK_API_KEY in .env

Usage:
  python deepseek_r1_arbiter.py              # auto-picks installed local DeepSeek-R1 model
  python deepseek_r1_arbiter.py --model deepseek-r1:1.5b
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import time
from pathlib import Path
from typing import Any

import duckdb
import requests

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "nifty_microstructure.duckdb"
ENV_PATH = BASE_DIR / ".env"
OUT_MD = BASE_DIR / "DEEPSEEK_R1_VERDICT.md"

OLLAMA_HOST = "http://127.0.0.1:11434"
PREFERRED_LOCAL_MODELS = [
    "deepseek-r1:7b",
    "deepseek-r1:8b",
    "deepseek-r1:14b",
    "deepseek-r1:1.5b",
    "deepseek-r1:latest",
]


def load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    if ENV_PATH.exists():
        for ln in ENV_PATH.read_text(encoding="utf-8").splitlines():
            if "=" in ln and not ln.strip().startswith("#"):
                k, v = ln.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def detect_ollama_deepseek() -> list[str]:
    try:
        r = requests.get(f"{OLLAMA_HOST}/api/tags", timeout=4)
        if r.status_code != 200:
            return []
        names = [m.get("name", "") for m in r.json().get("models", [])]
        return [n for n in names if "deepseek-r1" in n.lower()]
    except Exception:
        return []


def build_reasoning_prompt() -> tuple[str, str]:
    con = duckdb.connect(str(DB_PATH), read_only=True)
    agents = con.execute("SELECT agent, verdict, confidence_pct, key_anchor, actionable_view FROM agent_decisions_latest").df()
    consensus = con.execute("SELECT field, value FROM desk_consensus_latest").df()
    con.close()

    lines = ["=== 6 SPECIALIST AGENT REPORTS (REAL 23-24 DEC 2026 DATA) ==="]
    for _, r in agents.iterrows():
        lines.append(
            f"- {r['agent']}: VERDICT={r['verdict']} ({r['confidence_pct']}%) | "
            f"DATA={r['key_anchor']} | VIEW={r['actionable_view']}"
        )
    lines.append("\n=== PRELIMINARY ORCHESTRATOR CONSENSUS ===")
    for _, r in consensus.iterrows():
        lines.append(f"- {r['field']}: {r['value']}")

    context = "\n".join(lines)
    prompt = f"""You are Seat #7 on an institutional Nifty 50 microstructure desk: the DeepSeek-R1 Reasoning Arbiter & Devil's Advocate.

Read ONLY the verified data below. Do NOT invent any prices, dates, or statistics.
Critically cross-examine the 6 specialist agents:
1. Identify the sharpest contradiction(s) between agents (e.g., Index BULLISH vs GIFT GAP-DOWN vs Derivatives PINNING vs Macro HEADWIND).
2. Separate T+1 (intraday / expiry-pin) horizon from T+5 (swing / FII & macro) horizon.
3. Stress-test the consensus: what single event would PROVE the consensus WRONG?
4. Output a crisp final ruling with these EXACT headings:
   - FINAL ARBITER VERDICT: <one clear phrase>
   - ADJUSTED CONFIDENCE: <0-100%>
   - KEY CONTRADICTION FOUND: <1-2 sentences citing exact numbers above>
   - INVALIDATION LEVEL: <exact Nifty level>
   - T+1 PLAN vs T+5 PLAN: <2 short bullets>
   - DEVIL'S ADVOCATE RISK: <1 short paragraph>

{context}
"""
    return context, prompt


def call_ollama(model: str, prompt: str) -> tuple[str, str]:
    r = requests.post(
        f"{OLLAMA_HOST}/api/generate",
        json={
            "model": model,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.15, "num_predict": 550, "num_ctx": 2048, "num_gpu": 0},
        },
        timeout=150,
    )
    r.raise_for_status()
    j = r.json()
    raw = j.get("response", "") or ""
    thinking = (j.get("thinking") or "").strip()
    m = re.search(r"<think>(.*?)</think>", raw, re.S)
    if m and not thinking:
        thinking = m.group(1).strip()
    answer = re.sub(r"<think>.*?</think>", "", raw, flags=re.S).strip()
    if not answer and thinking:
        answer = thinking[-1200:].strip()
    return thinking, answer


def call_deepseek_api(api_key: str, prompt: str) -> tuple[str, str]:
    r = requests.post(
        "https://api.deepseek.com/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": "deepseek-reasoner",
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
        },
        timeout=120,
    )
    r.raise_for_status()
    msg = r.json()["choices"][0]["message"]
    return msg.get("reasoning_content", "") or "", msg.get("content", "") or ""


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Seat #7 DeepSeek-R1 Reasoning Arbiter.")
    parser.add_argument("--model", type=str, default=None, help="Explicit Ollama model name")
    args = parser.parse_args()

    t0 = time.perf_counter()
    env = load_env()
    installed = detect_ollama_deepseek()
    _, prompt = build_reasoning_prompt()

    provider = ""
    thinking = ""
    answer = ""

    if args.model:
        provider = f"ollama:{args.model}"
        print(f"Running local DeepSeek-R1 arbiter via {provider}...")
        thinking, answer = call_ollama(args.model, prompt)
    elif installed:
        chosen = next((m for m in PREFERRED_LOCAL_MODELS if m in installed), installed[0])
        provider = f"ollama:{chosen}"
        print(f"Running local DeepSeek-R1 arbiter via {provider}...")
        thinking, answer = call_ollama(chosen, prompt)
    elif env.get("DEEPSEEK_API_KEY"):
        provider = "api:deepseek-reasoner"
        print(f"Running cloud DeepSeek-R1 arbiter via {provider}...")
        thinking, answer = call_deepseek_api(env["DEEPSEEK_API_KEY"], prompt)
    else:
        raise SystemExit(
            "No DeepSeek-R1 model found locally in Ollama and no DEEPSEEK_API_KEY in .env.\n"
            "Run: ollama pull deepseek-r1:1.5b   (fast, ~1.1 GB)  OR  ollama pull deepseek-r1:7b  (~4.7 GB)"
        )

    elapsed = time.perf_counter() - t0
    now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M IST")

    md = [
        "# Seat #7 · DeepSeek-R1 Reasoning Arbiter Verdict",
        "",
        f"- **Timestamp:** `{now_str}`",
        f"- **Engine:** `{provider}` (elapsed `{elapsed:.1f}s`)",
        f"- **Role:** Cross-examines all 6 specialist agents via `<think>` Chain-of-Thought self-verification",
        "",
        "## Final Ruling",
        "",
        answer or "(empty answer)",
        "",
    ]
    if thinking:
        md.extend([
            "## Reasoning Trace (`<think>`)",
            "",
            "<details><summary>Expand full Chain-of-Thought trace</summary>",
            "",
            thinking,
            "",
            "</details>",
            "",
        ])
    OUT_MD.write_text("\n".join(md), encoding="utf-8")

    # Save verdict cleanly into DuckDB
    con = duckdb.connect(str(DB_PATH))
    con.execute(
        """
        CREATE OR REPLACE TABLE deepseek_r1_verdict_latest AS
        SELECT ? AS timestamp, ? AS engine, ? AS elapsed_sec, ? AS verdict_markdown, ? AS reasoning_trace
        """,
        [now_str, provider, round(elapsed, 2), answer, thinking],
    )
    con.close()

    print(f"\n=== DEEPSEEK-R1 ARBITER DONE in {elapsed:.1f}s ({provider}) ===")
    print(f"Saved: {OUT_MD} & DuckDB table `deepseek_r1_verdict_latest`")
    print("\n" + answer)


if __name__ == "__main__":
    main()
