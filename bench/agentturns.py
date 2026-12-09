#!/usr/bin/env python3
"""agentturns.py - an agent's turns, replayed: what a coding agent's user waits for (internal_docs/qwen4-experiments.md,
A9).  A synthetic session like Fieldbook's: a long first prompt (instructions, a dozen tool definitions and the files of a
small project, about --system tokens), then --turns turns, each adding the previous answer, a tool result of 1 to 4K
tokens and a question.  Every request is the whole conversation so far, as an agent sends it, so the engine can reuse
what it read before (llama.cpp's prompt cache, Strata's conversation cache).

    agentturns.py --url URL [--key KEY] [--model M] [--extra JSON] [--system 18000] [--turns 8] [--json FILE]

For each turn: the prompt's size, how much the engine read and reused (its own timings, where it gives them), the time to
the first token, and the answer's speed.  Answers are short (--max-tokens 64) and the model is asked not to think
(--extra sets how), so the time measured is the reading.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import time
import urllib.request

WORDS = ("config parser request handler cache index token buffer stream worker queue schedule retry timeout session "
         "router module export import return value error result client server socket thread lock event state record "
         "field column table query filter limit offset cursor batch commit rollback signal metric trace span").split()


def filler(rnd: random.Random, tokens: int, kind: str) -> str:
    """About `tokens` tokens of code-like text (a word is about 1.3 tokens here)."""
    lines = []
    n = 0
    while n < tokens:
        if kind == "code":
            a, b, c = rnd.choice(WORDS), rnd.choice(WORDS), rnd.choice(WORDS)
            line = f"    def {a}_{b}(self, {c}: int = {rnd.randint(0, 99)}) -> dict:  # {rnd.choice(WORDS)} {rnd.choice(WORDS)}"
        else:
            line = " ".join(rnd.choice(WORDS) for _ in range(12)) + "."
        lines.append(line)
        n += int(len(line.split()) * 1.6)
    return "\n".join(lines)


def tools(rnd: random.Random) -> list[dict]:
    out = []
    for i in range(12):
        name = f"{rnd.choice(WORDS)}_{rnd.choice(WORDS)}_{i}"
        out.append({"type": "function", "function": {"name": name, "description": filler(rnd, 120, "prose"),
                    "parameters": {"type": "object", "properties": {
                        "path": {"type": "string", "description": filler(rnd, 30, "prose")},
                        "limit": {"type": "integer"}}, "required": ["path"]}}})
    return out


def ask(url, key, body):
    req = urllib.request.Request(url + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})})
    t0 = time.time()
    first, text, usage, timings = None, [], {}, {}
    with urllib.request.urlopen(req, timeout=7200) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:") or line[5:].strip() == "[DONE]":
                continue
            try:
                d = json.loads(line[5:].strip())
            except ValueError:
                continue
            usage = d.get("usage") or usage
            timings = d.get("timings") or timings
            for ch in d.get("choices") or []:
                dl = ch.get("delta") or {}
                piece = dl.get("content") or dl.get("reasoning_content") or dl.get("tool_calls") or ""
                if piece and first is None:             # the first output of any kind, a tool call's included
                    first = time.time() - t0
                text.append(dl.get("content") or "")
    return "".join(text), first, time.time() - t0, usage, timings


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--key", default=None)
    ap.add_argument("--model", default="qwen3.8-flash-next")
    ap.add_argument("--extra", default="")
    ap.add_argument("--system", type=int, default=18000)
    ap.add_argument("--turns", type=int, default=8)
    ap.add_argument("--max-tokens", type=int, default=64)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    if not a.key:                    # $OUTCROP_API_KEY, else outcrop's local-tools token (as bench/qualgate.py)
        from pathlib import Path
        a.key = os.environ.get("OUTCROP_API_KEY")
        try:
            a.key = a.key or (Path(os.environ.get("OUTCROP_HOME") or Path.home() / ".outcrop") / "state" / "local_token").read_text().strip()
        except OSError:
            pass
    rnd = random.Random(a.seed)
    extra = json.loads(a.extra) if a.extra else {}
    system = ("You are a coding agent working in the repository below. Use the tools to read and change files. Keep "
              "answers short.\n\n" + "\n\n".join(f"### file src/{rnd.choice(WORDS)}_{i}.py\n{filler(rnd, (a.system - 3000) // 10, 'code')}"
                                                 for i in range(10)))
    tl = tools(rnd)
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": "Find where the request cache is cleared."}]
    rows = []
    for turn in range(a.turns + 1):
        body = {"model": a.model, "messages": msgs, "tools": tl, "stream": True, "max_tokens": a.max_tokens,
                "stream_options": {"include_usage": True}, **extra}
        text, first, wall, usage, timings = ask(a.url, a.key, body)
        read = timings.get("prompt_n")
        reused = timings.get("cache_n")
        prompt = usage.get("prompt_tokens") or ((read or 0) + (reused or 0)) or None
        row = {"turn": turn, "prompt_tokens": prompt, "read": read, "reused": reused, "ttft_s": first, "wall_s": wall,
               "prompt_tok_s": timings.get("prompt_per_second"), "decode_tok_s": timings.get("predicted_per_second")}
        rows.append(row)
        print(f"turn {turn:2d}  prompt {prompt or '?':>7}  read {read if read is not None else '?':>7}  reused "
              f"{reused if reused is not None else '?':>7}  first token {first or 0:7.1f} s  "
              f"({row['prompt_tok_s'] or 0:.0f} tok/s reading)", flush=True)
        msgs.append({"role": "assistant", "content": text or "Looking at the cache module next."})
        msgs.append({"role": "user", "content": f"Tool result (read_file):\n{filler(rnd, rnd.randint(1000, 4000), 'code')}\n\n"
                                                f"Next: what does {rnd.choice(WORDS)}_{rnd.choice(WORDS)} do?"})
    if a.json:
        json.dump({"url": a.url, "extra": extra, "system": a.system, "rows": rows}, open(a.json, "w"), indent=1)
    later = [r["ttft_s"] for r in rows[1:] if r["ttft_s"]]
    print(f"first turn {rows[0]['ttft_s'] or 0:.1f} s to the first token; later turns {min(later or [0]):.1f} to "
          f"{max(later or [0]):.1f} s (median {sorted(later)[len(later) // 2] if later else 0:.1f} s)")


if __name__ == "__main__":
    main()
