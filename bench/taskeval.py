#!/usr/bin/env python3
"""taskeval.py - time to a correct answer: a fixed set of machine-checked tasks, for comparing models that think for very
different lengths (internal_docs/qwen4-experiments.md, A8).

    taskeval.py generate --url URL [--key KEY] [--extra JSON] [--max-tokens N] [--only a,b] --out answers.json
    taskeval.py grade answers.json [answers2.json ...]

`generate` runs where the model is (it needs only the standard library): each task's request, streamed, with its answer,
its thinking, its tool calls, its token counts and its times.  It never runs anything the model wrote.
`grade` runs elsewhere: code answers are run against hidden tests inside bubblewrap with no network and a time limit;
the rest are checked by rule.  It prints, per file, the pass rate, the output tokens and the wall time, overall and by
kind, and the time to a correct answer (the time of the tasks passed, and of all, over the tasks passed).

`--extra` is merged into every request (thinking control differs by engine and model): for example
'{"chat_template_kwargs": {"enable_thinking": true}}' for Flash-Next on Strata, or '{"reasoning_effort": "low"}'.
Sampling is left to the server's defaults (each model at its recommended settings).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.request

# ------------------------------------------------------------------------------------------------------------- tasks
CODE = [
    ("parse_duration", "Write a Python function `parse_duration(s: str) -> int` that turns strings like '1h30m', '45s', "
     "'2h', '1h0m5s' and '90m' into a number of seconds. Units are h, m and s, each at most once, in that order. Raise "
     "ValueError for an empty string, an unknown unit, a unit out of order or twice, or a missing number.",
     """
assert parse_duration('1h30m') == 5400
assert parse_duration('45s') == 45
assert parse_duration('2h') == 7200
assert parse_duration('1h0m5s') == 3605
assert parse_duration('90m') == 5400
for bad in ['', 'h', '5x', '1m2h', '1h1h', '10']:
    try:
        parse_duration(bad)
    except ValueError:
        pass
    else:
        raise AssertionError('accepted ' + repr(bad))
"""),
    ("merge_intervals", "Write a Python function `merge_intervals(xs)` that takes a list of [start, end] pairs (ints, start "
     "<= end, in any order) and returns the merged list sorted by start, merging pairs that overlap or touch "
     "(e.g. [1,3] and [3,5] become [1,5]). Do not modify the input.",
     """
xs = [[8,10],[1,3],[2,6],[15,18],[6,7]]
keep = [list(x) for x in xs]
assert merge_intervals(xs) == [[1,7],[8,10],[15,18]]
assert xs == keep
assert merge_intervals([]) == []
assert merge_intervals([[1,3],[3,5]]) == [[1,5]]
assert merge_intervals([[5,5],[1,2]]) == [[1,2],[5,5]]
assert merge_intervals([[1,10],[2,3],[4,5]]) == [[1,10]]
"""),
    ("roman", "Write two Python functions: `to_roman(n: int) -> str` for 1 <= n <= 3999 (standard subtractive notation) "
     "and `from_roman(s: str) -> int`, which raises ValueError for any string that is not the canonical numeral of a "
     "number in that range (e.g. 'IIII', 'VX', 'IC', '' and lowercase are invalid).",
     """
for n in range(1, 4000):
    assert from_roman(to_roman(n)) == n, n
assert to_roman(1994) == 'MCMXCIV' and to_roman(3999) == 'MMMCMXCIX' and to_roman(4) == 'IV'
for bad in ['IIII', 'VX', 'IC', '', 'iv', 'MMMM', 'IIV', 'XM']:
    try:
        from_roman(bad)
    except ValueError:
        pass
    else:
        raise AssertionError('accepted ' + repr(bad))
"""),
    ("lru", "Write a Python class `LRUCache` with `__init__(self, capacity: int)`, `get(self, key)` returning the value or "
     "-1, and `put(self, key, value)`. When over capacity it evicts the least recently used key; both get (of a present "
     "key) and put count as a use. Use only the standard library.",
     """
c = LRUCache(2)
c.put(1, 1); c.put(2, 2)
assert c.get(1) == 1
c.put(3, 3)
assert c.get(2) == -1
c.put(4, 4)
assert c.get(1) == -1 and c.get(3) == 3 and c.get(4) == 4
c.put(3, 30)
c.put(5, 5)
assert c.get(4) == -1 and c.get(3) == 30 and c.get(5) == 5
"""),
    ("toposort", "Write a Python function `topo_order(deps: dict[str, list[str]]) -> list[str]` where deps maps each item "
     "to the items it depends on (which may not appear as keys themselves). Return every item, each after all of its "
     "dependencies; among items that are ready at the same time, take them in alphabetical order. Raise ValueError if "
     "there is a cycle.",
     """
assert topo_order({'b': ['a'], 'c': ['a', 'b'], 'a': []}) == ['a', 'b', 'c']
assert topo_order({'x': ['z', 'y'], 'y': []}) == ['y', 'z', 'x']
assert topo_order({}) == []
assert topo_order({'d': [], 'c': [], 'b': ['d'], 'a': ['c']}) == ['c', 'a', 'd', 'b']
try:
    topo_order({'a': ['b'], 'b': ['a']})
except ValueError:
    pass
else:
    raise AssertionError('no cycle found')
"""),
    ("spiral", "Write a Python function `spiral(m)` that returns the elements of a rectangular matrix (a list of equal-length "
     "lists, possibly empty) in clockwise spiral order starting at the top left.",
     """
assert spiral([[1,2,3],[4,5,6],[7,8,9]]) == [1,2,3,6,9,8,7,4,5]
assert spiral([[1,2,3,4],[5,6,7,8],[9,10,11,12]]) == [1,2,3,4,8,12,11,10,9,5,6,7]
assert spiral([]) == [] and spiral([[]]) == []
assert spiral([[1],[2],[3]]) == [1,2,3]
assert spiral([[1,2]]) == [1,2]
"""),
    ("rle", "Write two Python functions: `rle_encode(s: str) -> str`, which writes each run as its length then the "
     "character (e.g. 'aaabccdddd' -> '3a1b2c4d'; runs may be longer than 9; the text never contains digits), and "
     "`rle_decode(s: str) -> str`, its exact inverse. An empty string encodes to an empty string.",
     """
assert rle_encode('aaabccdddd') == '3a1b2c4d'
assert rle_encode('') == '' and rle_decode('') == ''
for s in ['a'*12 + 'b', 'xxyyyz', 'z'*120 + 'q', 'abc', ' ' * 11 + '!!']:
    assert rle_decode(rle_encode(s)) == s, s
assert rle_encode('a'*12) == '12a'
"""),
    ("brackets", "Write a Python function `balanced(s: str) -> bool` that is True when every (), [] and {} in s is closed in "
     "the right order; other characters are ignored, except that brackets inside double-quoted strings (\"...\", with \\\" "
     "as an escaped quote) do not count.",
     """
assert balanced('([]{})') and balanced('') and balanced('a(b)c')
assert not balanced('(]') and not balanced('((') and not balanced(')(')
assert balanced('("(")') and balanced('"]"') and not balanced('"(" )')
assert balanced('("a\\\\"(b")')
assert not balanced('{"x": [1, 2}')
"""),
    ("business_days", "Write a Python function `business_days(start: str, end: str) -> int` taking ISO dates "
     "('YYYY-MM-DD') that counts the weekdays (Monday to Friday) from start to end inclusive. If end is before start, "
     "return the negative of business_days(end, start).",
     """
assert business_days('2026-12-07', '2026-12-11') == 5
assert business_days('2026-12-07', '2026-12-13') == 5
assert business_days('2026-12-12', '2026-12-13') == 0
assert business_days('2026-12-11', '2026-12-07') == -5
assert business_days('2026-01-01', '2026-12-31') == 261
assert business_days('2026-12-09', '2026-12-09') == 1
"""),
    ("wrap", "Write a Python function `wrap(text: str, width: int) -> list[str]` that word-wraps text greedily: words are "
     "separated by any whitespace, lines hold as many words as fit (joined by single spaces) within width; a word longer "
     "than width goes on a line of its own, unbroken. Return [] for text with no words.",
     """
assert wrap('the quick brown fox jumps over the lazy dog', 10) == ['the quick', 'brown fox', 'jumps over', 'the lazy', 'dog']
assert wrap('   ', 5) == []
assert wrap('a verylongword b', 4) == ['a', 'verylongword', 'b']
assert wrap('one\\ntwo  three', 7) == ['one two', 'three']
"""),
]

EXACT = [
    ("math_trains", "Two trains leave stations 300 km apart at 09:00, heading toward each other at 70 km/h and 80 km/h. A "
     "bird flies back and forth between them at 120 km/h from the moment they leave until they meet. How many km does "
     "the bird fly? End your answer with a line 'ANSWER: <number>'.", "240"),
    ("math_mod", "What is the remainder when 7^2026 is divided by 1000? End your answer with a line 'ANSWER: <number>'.",
     str(pow(7, 2026, 1000))),
    ("math_combinatorics", "How many 7-character strings over the letters A, B and C contain no two adjacent identical "
     "letters and start with A? End your answer with a line 'ANSWER: <number>'.", str(2 ** 6)),
    ("math_dates", "A meeting is every 9 days starting Monday 2026-12-07 (that is the first). What weekday is the 30th "
     "meeting? End your answer with a line 'ANSWER: <weekday>'.", "Wednesday"),
    ("math_sum", "What is the sum of all positive integers below 10000 that are divisible by 7 or 11 but not by both? End "
     "your answer with a line 'ANSWER: <number>'.",
     str(sum(n for n in range(1, 10000) if (n % 7 == 0) != (n % 11 == 0)))),
    ("logic_liars", "Three people, A, B and C, each either always tells the truth or always lies. A says 'B is a liar.' B "
     "says 'C is a liar.' C says 'A and B are both liars.' Who tells the truth? End your answer with a line 'ANSWER: <the "
     "truth-tellers' letters in alphabetical order, e.g. AC>'.", "B"),
    ("logic_order", "Five runners finished a race. Dana finished before Eli but after Ann. Bo finished last. Cy finished "
     "right after Ann. Dana did not finish second. What was the finishing order? End your answer with a line 'ANSWER: <names, "
     "first to last, comma-separated>'.", "Ann, Cy, Dana, Eli, Bo"),
    ("logic_weigh", "You have 12 coins, one of which is counterfeit and either heavier or lighter. What is the minimum "
     "number of weighings on a balance scale that always finds the counterfeit and whether it is heavier or lighter? End "
     "your answer with a line 'ANSWER: <number>'.", "3"),
]

INSTR = [
    ("instr_bullets", "List exactly five benefits of regular exercise as five lines, each starting with '- ' followed by a "
     "verb, each ending with a period, and nothing else in your reply."),
    ("instr_json", "Reply with only a JSON object (no code fence, no other text) with exactly three keys: 'city' (the "
     "capital of Australia, a string), 'year' (the year 1913, a number) and 'primes' (a list of the first three prime "
     "numbers, as numbers)."),
    ("instr_lower", "In fewer than 30 words, all in lowercase letters with no capital letters at all, explain what a "
     "hash table is."),
]

TOOLS = [
    ("tool_weather", "What's the weather going to be in Lisbon tomorrow, in Celsius?",
     [{"type": "function", "function": {"name": "get_forecast", "description": "Weather forecast for a city",
       "parameters": {"type": "object", "properties": {
           "city": {"type": "string"}, "days_ahead": {"type": "integer", "description": "0 is today"},
           "units": {"type": "string", "enum": ["celsius", "fahrenheit"]}},
           "required": ["city", "days_ahead", "units"]}}}],
     {"name": "get_forecast", "args": {"city": "lisbon", "days_ahead": 1, "units": "celsius"}}),
    ("tool_calc", "Convert 250 US dollars to euros and to yen.",
     [{"type": "function", "function": {"name": "convert", "description": "Convert an amount between currencies",
       "parameters": {"type": "object", "properties": {
           "amount": {"type": "number"}, "from": {"type": "string", "description": "ISO code"},
           "to": {"type": "string", "description": "ISO code"}}, "required": ["amount", "from", "to"]}}}],
     {"name": "convert", "args_any": [{"amount": 250, "from": "USD", "to": "EUR"}, {"amount": 250, "from": "USD", "to": "JPY"}]}),
]


def long_task() -> tuple[str, str, str]:
    """A fact in a ~12K-token document of records."""
    rows = []
    import random
    rnd = random.Random(42)
    key = None
    for i in range(1, 801):
        code = "".join(rnd.choice("ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(6))
        city = rnd.choice(["Porto", "Lyon", "Graz", "Turku", "Cork", "Brno", "Ghent", "Split"])
        rows.append(f"Record {i}: shipment {code} left {city} with {rnd.randint(2, 900)} crates of {rnd.choice(['tiles', 'tea', 'rope', 'salt', 'glass'])}.")
        if i == 517:
            key = code
    doc = "\n".join(rows)
    q = (f"{doc}\n\nWhich shipment code is in record 517? End your answer with a line 'ANSWER: <code>'.")
    return "long_record", q, key


ALL = ([("code", n, p, t) for n, p, t in CODE] + [("exact", n, p, a) for n, p, a in EXACT]
       + [("instr", n, p, None) for n, p in INSTR] + [("tool", n, p, (tools, want)) for n, p, tools, want in TOOLS])


# --------------------------------------------------------------------------------------------------------- generate
def default_key():
    """$OUTCROP_API_KEY, else the local-tools token outcrop keeps in ~/.outcrop/state/local_token (none if neither)."""
    from pathlib import Path
    k = os.environ.get("OUTCROP_API_KEY")
    if k:
        return k
    try:
        return (Path(os.environ.get("OUTCROP_HOME") or Path.home() / ".outcrop") / "state" / "local_token").read_text().strip() or None
    except OSError:
        return None


def ask(url, key, body, timeout=3600):
    req = urllib.request.Request(url + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})})
    t0 = time.time()
    first = None
    content, reasoning, calls, usage, timings, finish = [], [], {}, {}, {}, None
    with urllib.request.urlopen(req, timeout=timeout) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                d = json.loads(data)
            except ValueError:
                continue
            usage = d.get("usage") or usage
            timings = d.get("timings") or timings
            for ch in d.get("choices") or []:
                dl = ch.get("delta") or {}
                if dl.get("content") or dl.get("reasoning_content") or dl.get("tool_calls"):
                    first = first or time.time() - t0
                if dl.get("content"):
                    content.append(dl["content"])
                if dl.get("reasoning_content"):
                    reasoning.append(dl["reasoning_content"])
                for tc in dl.get("tool_calls") or []:
                    i = tc.get("index", 0)
                    c = calls.setdefault(i, {"name": "", "arguments": ""})
                    fn = tc.get("function") or {}
                    c["name"] += fn.get("name") or ""
                    c["arguments"] += fn.get("arguments") or ""
                finish = ch.get("finish_reason") or finish
    return {"content": "".join(content), "reasoning": "".join(reasoning), "tool_calls": [calls[k] for k in sorted(calls)],
            "usage": usage, "timings": timings, "finish": finish, "ttft_s": first, "wall_s": time.time() - t0}


def generate(a) -> None:
    a.key = a.key or default_key()
    extra = json.loads(a.extra) if a.extra else {}
    only = set(a.only.split(",")) if a.only else None
    tasks = list(ALL)
    ln, lq, lk = long_task()
    tasks.append(("long", ln, lq, lk))
    out = {"url": a.url, "extra": extra, "started": time.time(), "tasks": []}
    for kind, name, prompt, ref in tasks:
        if only and name not in only:
            continue
        body = {"model": a.model, "messages": [{"role": "user", "content": prompt}], "stream": True,
                "max_tokens": a.max_tokens, "stream_options": {"include_usage": True}, **extra}
        if kind == "tool":
            body["tools"] = ref[0]
        try:
            r = ask(a.url, a.key, body)
        except Exception as e:                 # noqa: BLE001 - a failed request is a failed task, recorded
            r = {"error": f"{type(e).__name__}: {e}"}
        rec = {"kind": kind, "name": name, **r}
        if kind in ("exact", "long"):
            rec["expect"] = ref
        if kind == "tool":
            rec["expect"] = ref[1]
        out["tasks"].append(rec)
        u = r.get("usage") or {}
        print(f"{name:20s} {r.get('wall_s', 0):7.1f} s  out {u.get('completion_tokens', '?')}  finish {r.get('finish')}"
              f"{'  ERROR ' + r['error'] if 'error' in r else ''}", flush=True)
        json.dump(out, open(a.out, "w"), indent=1)


# ------------------------------------------------------------------------------------------------------------ grade
def code_of(text: str) -> str:
    blocks = re.findall(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
    return max(blocks, key=len) if blocks else text


def run_sandboxed(src: str, timeout: int = 20) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "t.py")
        open(p, "w").write(src)
        cmd = ["bwrap", "--unshare-all", "--die-with-parent", "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
               "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/bin", "/bin", "--proc", "/proc", "--dev", "/dev",
               "--tmpfs", "/tmp", "--ro-bind", p, "/t.py", "/usr/bin/python3", "-I", "/t.py"]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return False, "timeout"
        return r.returncode == 0, (r.stderr or r.stdout)[-300:]


def final_answer(text: str) -> str:
    m = re.findall(r"ANSWER:\s*(.+)", text)
    return m[-1].strip().strip("*").strip() if m else ""


def norm(s: str) -> str:
    return re.sub(r"[\s*_`]", "", s).lower().replace(",", "")


def check(t: dict, code_tests: dict) -> tuple[bool, str]:
    if "error" in t:
        return False, t["error"]
    text = t.get("content") or ""
    k, n = t["kind"], t["name"]
    if k == "code":
        ok, why = run_sandboxed(code_of(text) + "\n\n" + code_tests[n] + "\nprint('PASS')\n")
        return ok, "" if ok else why
    if k in ("exact", "long"):
        got = final_answer(text)
        return norm(got) == norm(t["expect"]), f"got {got!r}"
    if k == "tool":
        want = t["expect"]
        calls = t.get("tool_calls") or []
        if not calls:
            return False, "no tool call"
        try:
            args = [json.loads(c["arguments"] or "{}") for c in calls if c["name"] == want["name"]]
        except ValueError:
            return False, "arguments not JSON"
        low = lambda d: {kk: (v.lower() if isinstance(v, str) else v) for kk, v in d.items()}  # noqa: E731
        if "args" in want:
            return any(all(low(a).get(kk) == vv for kk, vv in want["args"].items()) for a in args), f"{args}"
        got = [low(a) for a in args]
        return all(any(all(g.get(kk) == (vv.lower() if isinstance(vv, str) else vv) for kk, vv in w.items()) for g in got)
                   for w in want["args_any"]), f"{args}"
    if n == "instr_bullets":
        lines = [ln for ln in text.strip().splitlines() if ln.strip()]
        return (len(lines) == 5 and all(ln.startswith("- ") and ln.rstrip().endswith(".") for ln in lines)), text[:120]
    if n == "instr_json":
        try:
            o = json.loads(text.strip())
        except ValueError:
            return False, "not JSON"
        return (isinstance(o, dict) and set(o) == {"city", "year", "primes"} and str(o["city"]).lower() == "canberra"
                and o["year"] == 1913 and o["primes"] == [2, 3, 5]), json.dumps(o)[:120]
    if n == "instr_lower":
        return (text.strip() != "" and text == text.lower() and len(text.split()) < 30), text[:120]
    return False, "unknown task"


def grade(files: list[str]) -> None:
    tests = {n: t for n, _, t in CODE}
    for f in files:
        d = json.load(open(f))
        rows = []
        for t in d["tasks"]:
            ok, why = check(t, tests)
            u = t.get("usage") or {}
            rows.append((t["kind"], t["name"], ok, u.get("completion_tokens") or 0, t.get("wall_s") or 0.0, why))
        n = len(rows)
        passed = [r for r in rows if r[2]]
        wall = sum(r[4] for r in rows)
        toks = sum(r[3] for r in rows)
        print(f"\n== {f}  ({json.dumps(d.get('extra'))})")
        print(f"   passed {len(passed)}/{n}   output tokens {toks:,}   wall {wall / 60:.1f} min   "
              f"time per correct answer {wall / max(1, len(passed)):.0f} s")
        for kind in ("code", "exact", "instr", "tool", "long"):
            rs = [r for r in rows if r[0] == kind]
            if rs:
                print(f"   {kind:6s} {sum(r[2] for r in rs)}/{len(rs)}   {sum(r[3] for r in rs):>8,} tokens   "
                      f"{sum(r[4] for r in rs) / 60:5.1f} min")
        for r in rows:
            if not r[2]:
                print(f"   FAIL {r[1]:20s} {r[5][:140]!r}")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate")
    g.add_argument("--url", required=True)
    g.add_argument("--key", default=None)
    g.add_argument("--model", default="qwen3.8-flash-next")
    g.add_argument("--extra", default="")
    g.add_argument("--max-tokens", type=int, default=16384)
    g.add_argument("--only", default="")
    g.add_argument("--out", required=True)
    r = sub.add_parser("grade")
    r.add_argument("files", nargs="+")
    a = ap.parse_args()
    generate(a) if a.cmd == "generate" else grade(a.files)


if __name__ == "__main__":
    main()
