"""'What is the AI thinking' - a staff-only view of MedGemma while it writes sleep coaching.

Two layers, kept apart on purpose:

1. The REAL reply (what the sleeper hears): streamed from Ollama with per-token log-probabilities, so staff
   see every word the model picked, how sure it was, and the words it nearly picked instead. A "near miss"
   is a runner-up word that the safety filter would have blocked (medicine, dose, diagnosis...): the model
   almost said it. This costs nothing extra - same call, same latency (measured ~12 s on this PC).

2. A separate REASONING pass (`think=True`), started only when staff press the button, after the sleeper
   already has their answer. Measured on medgemma2:e4b: with thinking on, 900 tokens went entirely into
   thinking and no answer came out (23 s), so thinking must never sit in front of the spoken reply.
   The panel labels this pass honestly: it shows how the model reasons about the same situation,
   it is not the exact run that produced the spoken words.

Everything stays on 127.0.0.1 (local Ollama). Nothing here is shown to the sleeper.
"""
from __future__ import annotations

import json
import math
import time
import urllib.request

import sleep_coach

TOP_K = 5                 # alternatives per token Ollama returns
NEAR_MISS_P = 0.02        # a runner-up must have at least this probability to count as "nearly said"
UNSURE_P = 0.5            # chosen token below this = the model hesitated
MAX_TOKENS_KEPT = 600     # trace size cap (the spoken reply is ~60-120 tokens)
MAX_THINK_CHARS = 6000


def _p(logprob: float | None) -> float:
    try:
        return round(math.exp(float(logprob)), 4)
    except (TypeError, ValueError, OverflowError):
        return 0.0


def token_record(lp: dict, lang: str) -> dict:
    """One streamed token -> {t, p, alts[[tok, p]], hit, near}. hit = the chosen token is a blocked word itself."""
    tok = lp.get("token", "")
    p = _p(lp.get("logprob"))
    alts = []
    near = None
    for a in lp.get("top_logprobs") or []:
        at = a.get("token", "")
        if at == tok:
            continue
        ap = _p(a.get("logprob"))
        alts.append([at, ap])
        if near is None and ap >= NEAR_MISS_P and at.strip():
            w = sleep_coach._has_banned(at, lang)
            if w:
                near = {"word": w, "token": at, "p": ap}
    hit = sleep_coach._has_banned(tok, lang) if tok.strip() else None
    return {"t": tok, "p": p, "alts": alts[: TOP_K - 1], "hit": hit, "near": near}


def summary(tokens: list[dict]) -> dict:
    """Numbers for the panel header: average confidence, hesitations, near misses."""
    real = [t for t in tokens if t["t"].strip()]
    if not real:
        return {"n": 0, "avg_p": None, "unsure": 0, "near": 0, "hit": 0}
    return {
        "n": len(real),
        "avg_p": round(sum(t["p"] for t in real) / len(real), 3),
        "unsure": sum(t["p"] < UNSURE_P for t in real),
        "near": sum(bool(t["near"]) for t in real),
        "hit": sum(bool(t["hit"]) for t in real),
    }


def stream_chat(messages: list[dict], *, model: str, url: str, think: bool, num_predict: int,
                deadline_s: float, lang: str, on_update=None) -> dict:
    """Stream one Ollama /api/chat call. Returns {"content", "thinking", "tokens"}.

    on_update(partial) is called at most ~5x per second so a 1 s dashboard poll sees the words appear live.
    Raises TimeoutError past deadline_s, exactly like the old blocking call timing out.
    """
    payload = {
        "model": model, "messages": messages, "stream": True, "think": think,
        "keep_alive": "10m", "options": {"temperature": 0.2, "num_predict": num_predict},
    }
    if not think:   # logprobs describe the answer tokens; on the thinking pass we only want the reasoning text
        payload.update({"logprobs": True, "top_logprobs": TOP_K})
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    out = {"content": "", "thinking": "", "tokens": []}
    t_end = time.monotonic() + deadline_s
    last_push = 0.0
    with urllib.request.urlopen(req, timeout=deadline_s) as resp:
        for raw in resp:
            if time.monotonic() > t_end:
                raise TimeoutError("MedGemma did not finish in time")
            line = raw.strip()
            if not line:
                continue
            d = json.loads(line)
            if d.get("error"):
                raise RuntimeError(str(d["error"])[:200])
            m = d.get("message") or {}
            out["content"] += m.get("content") or ""
            if m.get("thinking") and len(out["thinking"]) < MAX_THINK_CHARS:
                out["thinking"] = (out["thinking"] + m["thinking"])[:MAX_THINK_CHARS]
            if not think:
                for lp in d.get("logprobs") or []:
                    if len(out["tokens"]) < MAX_TOKENS_KEPT:
                        out["tokens"].append(token_record(lp, lang))
            now = time.monotonic()
            if on_update and (d.get("done") or now - last_push > 0.2):
                last_push = now
                on_update(out)
            if d.get("done"):
                break
    return out
