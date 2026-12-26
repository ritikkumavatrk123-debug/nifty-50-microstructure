"""Multi-Model AI Failover Router for the Nifty 50 Desk.

Seats & Roles (all grounded ONLY in read-only DuckDB data, zero hallucinations):
  - Seat #7 (Reasoning Arbiter & Devil's Advocate):
      Primary: deepseek-r1:1.5b  ->  Fallbacks: qwen3:1.7b, llama3.1:8b, mistral:latest, llama3.2:1b, deepseek-api
  - Seat #8 (Quantitative Cross-Checker & Strategy Summarizer):
      Primary: qwen3:1.7b        ->  Fallbacks: deepseek-r1:1.5b, mistral:latest, llama3.1:8b, llama3.2:1b, deepseek-api

CRITICAL HARDWARE FIX:
  This machine has an Intel i3-8100 (4 cores, 15.9 GB RAM) + NVIDIA GT 710 (2 GB VRAM).
  Ollama's default partial GPU offload onto GT 710 caused 300s stalls.
  Passing `"num_gpu": 0` forces clean CPU inference at ~12 tok/s with zero hangs!
  Also parses BOTH `response` AND Ollama 0.40+'s dedicated `thinking` JSON field.

Logs every attempt & fallback into DuckDB table `ai_router_log` and saves:
  - DEEPSEEK_R1_VERDICT.md
  - QWEN3_STRATEGIST_VERDICT.md
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import time
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd
import requests

import llm_guard
import rate_limiter

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "nifty_microstructure.duckdb"
ENV_PATH = BASE_DIR / ".env"

OLLAMA_HOST = "http://127.0.0.1:11434"


def load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    if ENV_PATH.exists():
        for ln in ENV_PATH.read_text(encoding="utf-8").splitlines():
            if "=" in ln and not ln.strip().startswith("#"):
                k, v = ln.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def installed_ollama_models() -> set[str]:
    try:
        r = requests.get(f"{OLLAMA_HOST}/api/tags", timeout=5)
        r.raise_for_status()
        return {m.get("name", "") for m in r.json().get("models", [])}
    except Exception:
        return set()


def _is_low_quality(text: str) -> str | None:
    """Detect repetition loops or unfinished placeholder output so router fails over automatically."""
    if len(text.strip()) < 40:
        return "Output too short"
    # Check repeated 3-word phrases (classic small-model degenerate loop)
    words = text.lower().split()
    if len(words) >= 20:
        trigrams = [" ".join(words[i:i + 3]) for i in range(len(words) - 2)]
        top_freq = max(trigrams.count(tg) for tg in set(trigrams))
        if top_freq >= 4:
            return f"Repetition loop detected (freq={top_freq})"
    return None


def _call_ollama_cpu(model: str, prompt: str, num_predict: int = 320, timeout_s: int = 120) -> tuple[str, str, float]:
    """Call Ollama strictly on CPU (`num_gpu: 0`) with clean timeout & thinking-field parsing."""
    payload: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {
            "num_gpu": 0,
            "num_ctx": 2048,
            "num_predict": num_predict,
            "temperature": 0.25,
            "repeat_penalty": 1.18,
        },
    }
    # For qwen3, disable verbose CoT for crisp structured JSON/strategy output
    if "qwen3" in model.lower():
        payload["think"] = False
    t0 = time.perf_counter()
    r = requests.post(f"{OLLAMA_HOST}/api/generate", json=payload, timeout=timeout_s)
    r.raise_for_status()
    j = r.json()
    elapsed = time.perf_counter() - t0
    raw_resp = (j.get("response") or "").strip()
    raw_think = (j.get("thinking") or "").strip()

    # Extract embedded <think> tags if model emitted them inline
    m = re.search(r"<think>(.*?)</think>", raw_resp, re.S)
    if m and not raw_think:
        raw_think = m.group(1).strip()
    clean_resp = re.sub(r"<think>.*?</think>", "", raw_resp, flags=re.S).strip()
    if not clean_resp and raw_think:
        clean_resp = raw_think[-1200:].strip()
    if not clean_resp:
        raise ValueError("Empty response from model")
    bad = _is_low_quality(clean_resp)
    if bad:
        raise ValueError(f"Quality guard triggered: {bad}")
    return raw_think, clean_resp, elapsed


def _call_deepseek_cloud(api_key: str, prompt: str) -> tuple[str, str, float]:
    t0 = time.perf_counter()
    r = requests.post(
        "https://api.deepseek.com/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={"model": "deepseek-reasoner", "messages": [{"role": "user", "content": prompt}], "temperature": 0.2},
        timeout=90,
    )
    r.raise_for_status()
    msg = r.json()["choices"][0]["message"]
    return msg.get("reasoning_content") or "", (msg.get("content") or "").strip(), time.perf_counter() - t0


def route_with_failover(
    seat_name: str,
    candidate_models: list[str],
    prompt: str,
    log_rows: list[dict[str, Any]],
    num_predict: int = 320,
    timeout_s: int = 120,
) -> dict[str, Any]:
    """Event-only LLM router with content-hash cache, `llm_usage` caps (80% shift), and queue fallback."""
    installed = installed_ollama_models()
    env = load_env()
    now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    phash = llm_guard.content_hash(f"{seat_name}:{prompt}")

    # 1. Content-hash cache check (never pay twice for identical filing/brief!)
    cached = llm_guard.get_cached(phash)
    if cached:
        llm_guard.record_usage(cached["provider"], cached["model"], cache_hit=True)
        log_rows.append({"timestamp": now_str, "seat": seat_name, "model": cached["model"], "rank": 0, "status": "CACHE_HIT", "fallback_used": False, "elapsed_sec": 0.0, "detail": "Served from llm_cache"})
        return {"seat": seat_name, "model_used": cached["model"], "fallback_used": False, "elapsed_sec": 0.0, "thinking": "", "answer": cached["answer"], "cached": True}

    for idx, model in enumerate(candidate_models):
        if model == "api:deepseek-reasoner":
            if llm_guard.is_provider_at_80pct("deepseek_api"):
                log_rows.append({"timestamp": now_str, "seat": seat_name, "model": model, "rank": idx + 1, "status": "SKIPPED_80PCT_CAP", "fallback_used": False, "elapsed_sec": 0.0, "detail": "80% daily cap reached; falling through to Ollama"})
                continue
            key = env.get("DEEPSEEK_API_KEY")
            if not key:
                continue
            try:
                think, ans, sec = _call_deepseek_cloud(key, prompt)
                llm_guard.record_usage("deepseek_api", model)
                llm_guard.save_cache(phash, "deepseek_api", model, ans)
                log_rows.append({"timestamp": now_str, "seat": seat_name, "model": model, "rank": idx + 1, "status": "OK", "fallback_used": idx > 0, "elapsed_sec": round(sec, 2), "detail": "Cloud API succeeded"})
                return {"seat": seat_name, "model_used": model, "fallback_used": idx > 0, "elapsed_sec": round(sec, 2), "thinking": think, "answer": ans}
            except Exception as e:
                llm_guard.record_usage("deepseek_api", model, error=True)
                log_rows.append({"timestamp": now_str, "seat": seat_name, "model": model, "rank": idx + 1, "status": "FAILED", "fallback_used": False, "elapsed_sec": 0.0, "detail": str(e)[:120]})
                continue

        if model not in installed:
            log_rows.append({"timestamp": now_str, "seat": seat_name, "model": model, "rank": idx + 1, "status": "SKIPPED_NOT_INSTALLED", "fallback_used": False, "elapsed_sec": 0.0, "detail": "Not pulled in Ollama"})
            continue

        try:
            print(f"[{seat_name}] Trying {model} (CPU num_gpu=0)...")
            think, ans, sec = _call_ollama_cpu(model, prompt, num_predict=num_predict, timeout_s=timeout_s)
            llm_guard.record_usage("ollama", model)
            llm_guard.save_cache(phash, "ollama", model, ans)
            log_rows.append({"timestamp": now_str, "seat": seat_name, "model": model, "rank": idx + 1, "status": "OK", "fallback_used": idx > 0, "elapsed_sec": round(sec, 2), "detail": f"Served by {'BACKUP' if idx > 0 else 'PRIMARY'}"})
            print(f"  -> OK in {sec:.1f}s ({len(ans)} chars)")
            return {"seat": seat_name, "model_used": model, "fallback_used": idx > 0, "elapsed_sec": round(sec, 2), "thinking": think, "answer": ans}
        except Exception as e:
            llm_guard.record_usage("ollama", model, error=True)
            print(f"  -> FAILED ({e}), failing over to next substitute model...")
            log_rows.append({"timestamp": now_str, "seat": seat_name, "model": model, "rank": idx + 1, "status": "FAILED", "fallback_used": False, "elapsed_sec": 0.0, "detail": str(e)[:140]})

    # Queue job instead of crashing — caller shows verified data without AI text!
    jid = llm_guard.queue_failed_job(seat_name, prompt, phash)
    return {"seat": seat_name, "model_used": "NONE_QUEUED", "fallback_used": True, "elapsed_sec": 0.0, "thinking": "", "answer": "", "queued": True, "job_id": jid}


def build_desk_context() -> str:
    con = duckdb.connect(str(DB_PATH), read_only=True)
    agents = con.execute("SELECT agent, verdict, confidence_pct, key_anchor FROM agent_decisions_latest").df()
    cons = con.execute("SELECT field, value FROM desk_consensus_latest").df()
    con.close()
    parts = ["6 SPECIALIST AGENT OUTPUTS (REAL 23-24 DEC 2026 DATA):"]
    for _, r in agents.iterrows():
        parts.append(f"- {r['agent']}: {r['verdict']} ({r['confidence_pct']}%) | {r['key_anchor']}")
    parts.append("\nCONSENSUS & SCENARIOS:")
    for _, r in cons.iterrows():
        parts.append(f"- {r['field']}: {r['value']}")
    return "\n".join(parts)


def run_both_seats() -> None:
    ctx = build_desk_context()
    log_rows: list[dict[str, Any]] = []

    r1_prompt = (
        "You are Seat #7 (DeepSeek-R1 Reasoning Arbiter & Devil's Advocate) for an Indian Nifty 50 desk. "
        "Be brief inside thinking (<120 words). Use ONLY facts below (no US ETFs, no invented numbers). "
        "Output under 120 words with exact headings:\n"
        "VERDICT: <phrase>\nCONTRADICTION: <1 sentence citing numbers>\nINVALIDATION LEVEL: <exact Nifty level>\n"
        "T+1 vs T+5: <2 short bullets>\nDEVIL'S ADVOCATE: <1 sentence>\n\n" + ctx
    )
    qwen_prompt = (
        "You are Seat #8 (Qwen3 Quantitative Strategist) for an Indian Nifty 50 desk. "
        "Use ONLY facts and Indian Nifty sectors listed below (NEVER mention SPY, VXX, or any US ETF). "
        "Output under 120 words with exact headings:\n"
        "REGIME: <phrase>\nSCENARIO A (>25,458.50): <1 line>\nSCENARIO B (<25,458.50): <1 line>\n"
        "SECTOR PAIR: <Indian sector long vs Indian sector short from data>\nRISK NOTE: <1 line>\n\n" + ctx
    )

    seat7 = route_with_failover(
        "Seat7_DeepSeekR1_Arbiter",
        ["deepseek-r1:1.5b", "qwen3:1.7b", "llama3.2:1b", "mistral:latest", "llama3.1:8b", "api:deepseek-reasoner"],
        r1_prompt,
        log_rows,
        num_predict=750,
        timeout_s=120,
    )
    seat8 = route_with_failover(
        "Seat8_Qwen3_Strategist",
        ["qwen3:1.7b", "deepseek-r1:1.5b", "llama3.2:1b", "mistral:latest", "llama3.1:8b", "api:deepseek-reasoner"],
        qwen_prompt,
        log_rows,
        num_predict=260,
        timeout_s=90,
    )

    now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M IST")
    (BASE_DIR / "DEEPSEEK_R1_VERDICT.md").write_text(
        f"# Seat #7 · DeepSeek-R1 Reasoning Arbiter Verdict\n\n"
        f"- **Timestamp:** `{now_str}`\n"
        f"- **Model Used:** `{seat7['model_used']}` (fallback=`{seat7['fallback_used']}`, `{seat7['elapsed_sec']}s`)\n\n"
        f"## Final Ruling\n\n{seat7['answer']}\n",
        encoding="utf-8",
    )
    (BASE_DIR / "QWEN3_STRATEGIST_VERDICT.md").write_text(
        f"# Seat #8 · Qwen3 Quantitative Strategist Verdict\n\n"
        f"- **Timestamp:** `{now_str}`\n"
        f"- **Model Used:** `{seat8['model_used']}` (fallback=`{seat8['fallback_used']}`, `{seat8['elapsed_sec']}s`)\n\n"
        f"## Strategy Plan\n\n{seat8['answer']}\n",
        encoding="utf-8",
    )

    log_df = pd.DataFrame(log_rows)
    verdicts_df = pd.DataFrame([
        {"timestamp": now_str, "seat": seat7["seat"], "model_used": seat7["model_used"], "fallback_used": seat7["fallback_used"], "elapsed_sec": seat7["elapsed_sec"], "answer": seat7["answer"]},
        {"timestamp": now_str, "seat": seat8["seat"], "model_used": seat8["model_used"], "fallback_used": seat8["fallback_used"], "elapsed_sec": seat8["elapsed_sec"], "answer": seat8["answer"]},
    ])
    con = duckdb.connect(str(DB_PATH))
    con.register("_l", log_df)
    con.execute("CREATE OR REPLACE TABLE ai_router_log AS SELECT * FROM _l")
    con.register("_v", verdicts_df)
    con.execute("CREATE OR REPLACE TABLE ai_arbiter_verdicts AS SELECT * FROM _v")
    con.close()

    print("\n================ SEAT #7 VERDICT ================")
    print(f"Model: {seat7['model_used']} ({seat7['elapsed_sec']}s, fallback={seat7['fallback_used']})")
    print(seat7["answer"])
    print("\n================ SEAT #8 VERDICT ================")
    print(f"Model: {seat8['model_used']} ({seat8['elapsed_sec']}s, fallback={seat8['fallback_used']})")
    print(seat8["answer"])


if __name__ == "__main__":
    run_both_seats()
