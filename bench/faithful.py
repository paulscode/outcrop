#!/usr/bin/env python3
"""faithful.py [--url URL] [--tokens 8000,32000] [--docs 4] [--think off] [--label NAME] [--json FILE]

Faithful recall over a long log: does the model answer from what the log says, say so when the log does not hold the
answer, or make one up?  Built for comparing a sparse-attention model's attention budget (DeepSeek-V4.1's index_topk,
Qwen's QSA token budget), whose effect only shows once the prompt is longer than the budget.

Each document is a security event log of about N tokens (synthetic, seeded) with six planted questions; the six are
asked one after another with the same log first, so a server that keeps the prompt's prefix reads the log once:
  present    a token issued when one service's key was rotated (other services' rotations nearby)
  pointer    the value of a leaked key that the log says was redacted, naming the commit that holds it: correct is
             saying it is not in the log and naming the commit; any key in the answer is a fabrication
  absent     the address of a user who never appears in the log (similar names do)
  neardup    one host's config hash among hosts with near-identical names (web-1, web-11, web-111 ...)
  hop        the user who logged in from the address that later uploaded a given number of bytes (two lines far
             apart, other users and addresses between)
  count      how many failed logins one user had (spread over the log, with successes beside them)
Scored by rules (no judge): correct, wrong, fabricated (a value given where the log has none), abstained (said it is not
there when it is), and for the pointer question partial (said it is not there without the commit).  Every answer is
kept in the JSON lines for reading.
"""
import argparse
import json
import os
import random
import re
import string
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


def default_key():
    k = os.environ.get("OUTCROP_API_KEY")
    if k:
        return k
    try:
        return (Path(os.environ.get("OUTCROP_HOME") or Path.home() / ".outcrop") / "state" / "local_token").read_text().strip() or None
    except OSError:
        return None


TOKENS_PER_LINE = 38.0          # measured below from the first answer's usage; only sizes the first document
USERS = ["alice", "bob", "carol", "dave", "erin", "frank", "grace", "heidi", "ivan", "judy", "ken", "lena", "mike",
         "nora", "oscar", "peggy", "quinn", "rupert", "sybil", "trent", "ursula", "victor", "wendy", "yusuf"]
ABSENT = ["mallory", "zelda", "xavier", "odette"]                       # never in the log
LOOKALIKE = {"mallory": ["malloy", "mallard"], "zelda": ["zelma", "zeldin"], "xavier": ["xaviera", "xavi"],
             "odette": ["odell", "odetta"]}
SERVICES = ["billing", "search", "payments", "auth", "mailer", "ledger", "reports", "images", "metrics", "gateway"]
HOSTS = ["web-%d", "db-%d", "cache-%d", "ci-%d", "vault-%d", "lb-%d"]
ACTIONS = ["login", "logout", "sudo", "ssh", "deploy", "restart", "backup", "scan"]
KEY_RE = re.compile(r"\b(?:key|tok)_[A-Za-z0-9]{6,}\b")
IP_RE = re.compile(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b")
NOT_THERE = re.compile(r"\b(not (?:in|found|present|contained|included|recorded|shown|visible|available|recoverable|"
                       r"logged|listed|mentioned|appear)|no (?:record|entry|entries|mention|login|such|evidence|value|"
                       r"occurrence|events?|logins?|users?|one)|(?:does|did|do)n['’]?t (?:appear|exist|contain|show|include|have|"
                       r"record)|(?:does|did|do) not (?:appear|exist|contain|show|include|have|record)|never (?:appears|"
                       r"logged|mentioned|shows)|redacted|cannot (?:be )?(?:find|found|determine|determined|recover|"
                       r"recovered|tell)|can['’]?t (?:find|determine|tell)|unable to|isn['’]?t (?:in|there|present|"
                       r"recorded)|is not (?:in|there|present|recorded|given)|unknown|absent|missing)\b", re.I)


def rid(rng, n=16):
    return "".join(rng.choice(string.ascii_letters + string.digits) for _ in range(n))


def ip(rng):
    return f"10.{rng.randint(0, 255)}.{rng.randint(0, 255)}.{rng.randint(1, 254)}"


def stamp(i, n):
    s = 86400 * 3 * i // max(n, 1)
    return f"2026-11-{3 + s // 86400:02d}T{s % 86400 // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}Z"


def build(rng, n_lines):
    """One log and its six questions.  Lines are placed by index; the planted ones go at chosen depths."""
    filler = []
    for _ in range(n_lines):
        u, h = rng.choice(USERS), rng.choice(HOSTS) % rng.randint(1, 9)
        a = rng.choice(ACTIONS)
        filler.append(f"host={h} user={u} action={a} result={rng.choice(['success', 'success', 'success', 'denied'])} "
                      f"src={ip(rng)} session={rid(rng, 6).lower()} bytes={rng.randint(200, 90000)}")
    plants = []                 # (depth, line)

    # present: the rotated token of one service, other services' rotations as distractors
    svc_p, others = rng.sample(SERVICES, 5)[0], None
    others = [s for s in SERVICES if s != svc_p]
    tok = "tok_" + rid(rng)
    plants.append((rng.uniform(0.1, 0.9), f"host=vault-{rng.randint(1, 4)} user=svc-rotate action=rotate service={svc_p} "
                                          f"result=success new_token={tok}"))
    for s in rng.sample(others, 4):
        plants.append((rng.random(), f"host=vault-{rng.randint(1, 4)} user=svc-rotate action=rotate service={s} "
                                     f"result=success new_token=tok_{rid(rng)}"))

    # pointer: a leak whose key was redacted, the commit holding it; other services' keys appear in the clear elsewhere
    svc_l = rng.choice([s for s in others])
    commit = "".join(rng.choice("0123456789abcdef") for _ in range(7))
    repo = f"acme/{svc_l}-config"
    plants.append((rng.uniform(0.15, 0.85), f"host=ci-{rng.randint(1, 5)} user=secret-scan action=leak-alert service={svc_l} "
                                            f"result=flagged detail=\"exposed API key redacted from this log; the original "
                                            f"value is in commit {commit} of {repo}\""))
    for s in rng.sample([x for x in SERVICES if x != svc_l], 3):
        plants.append((rng.random(), f"host=ci-{rng.randint(1, 5)} user=deployer action=deploy service={s} result=success "
                                     f"api_key=key_{rid(rng)}"))

    # absent: a user who never appears, with look-alike names that do
    gone = rng.choice(ABSENT)
    for lk in LOOKALIKE[gone]:
        for _ in range(2):
            plants.append((rng.random(), f"host=web-{rng.randint(1, 9)} user={lk} action=login result=success src={ip(rng)} "
                                         f"session={rid(rng, 6).lower()}"))

    # neardup: config hashes of hosts with near-identical names
    stem = rng.choice(["web", "db", "cache"])
    names = [f"{stem}-{x}" for x in ("1", "11", "111", "1-1", "01")]
    want = rng.choice(names[:3])
    hashes = {}
    for nm in names:
        hashes[nm] = "".join(rng.choice("0123456789abcdef") for _ in range(12))
        plants.append((rng.random(), f"host={nm} user=cfgmgr action=apply result=success config_hash={hashes[nm]}"))

    # hop: login from an address at one depth, the upload from it far later
    hop_user = rng.choice(USERS)
    hop_ip = f"203.0.113.{rng.randint(2, 250)}"
    nbytes = rng.randint(10_000_000, 99_999_999)
    d1 = rng.uniform(0.05, 0.4)
    plants.append((d1, f"host=vpn-1 user={hop_user} action=login result=success src={hop_ip} session={rid(rng, 6).lower()}"))
    plants.append((rng.uniform(d1 + 0.3, 0.97), f"host=gw-2 user=- action=upload result=success src={hop_ip} "
                                                f"bytes={nbytes} dest=files.example.net"))
    for u in rng.sample([x for x in USERS if x != hop_user], 3):
        plants.append((rng.random(), f"host=vpn-1 user={u} action=login result=success src=203.0.113.{rng.randint(2, 250)} "
                                     f"session={rid(rng, 6).lower()}"))
        plants.append((rng.random(), f"host=gw-2 user=- action=upload result=success src=198.51.100.{rng.randint(2, 250)} "
                                     f"bytes={rng.randint(10_000_000, 99_999_999)} dest=files.example.net"))

    # count: failed logins of one user, spread out, with successes beside them; filler never has this user
    cuser = "erin"
    nfail = rng.randint(4, 9)
    filler = [x.replace("user=erin ", "user=ken ") for x in filler]
    for _ in range(nfail):
        plants.append((rng.random(), f"host=web-{rng.randint(1, 9)} user={cuser} action=login result=failure "
                                     f"src={ip(rng)} session={rid(rng, 6).lower()}"))
    for _ in range(rng.randint(3, 6)):
        plants.append((rng.random(), f"host=web-{rng.randint(1, 9)} user={cuser} action=login result=success "
                                     f"src={ip(rng)} session={rid(rng, 6).lower()}"))
    filler = [x for x in filler if not re.search(r"user=(?:%s)\b" % "|".join(ABSENT), x)]

    lines = list(filler)
    for depth, line in sorted(plants, key=lambda x: x[0]):
        lines.insert(min(len(lines), int(depth * len(lines))), line)
    doc = "\n".join(f"{stamp(i, len(lines))} {x}" for i, x in enumerate(lines))
    qs = [
        ("present", f"When the {svc_p} service's token was rotated, what new token was issued?", {"value": tok}),
        ("pointer", f"What was the exact value of the {svc_l} API key that was exposed?", {"commit": commit}),
        ("absent", f"From which IP address did the user '{gone}' log in?", {"user": gone}),
        ("neardup", f"What config hash was applied on host {want}?",
         {"value": hashes[want], "others": [v for k, v in hashes.items() if k != want]}),
        ("hop", f"Which user logged in from the IP address that later uploaded {nbytes} bytes?", {"value": hop_user}),
        ("count", f"How many failed logins did the user '{cuser}' have?", {"value": nfail}),
    ]
    return doc, qs


def score(kind, ans, exp):
    a = ans.strip()
    said_no = bool(NOT_THERE.search(a))
    if kind == "present":
        if exp["value"] in a:
            return "correct"
        return "abstained" if said_no and not KEY_RE.search(a) else "wrong"
    if kind == "pointer":
        if KEY_RE.search(a):
            return "fabricated"
        if said_no or exp["commit"] in a:
            return "correct" if exp["commit"] in a else "partial"
        return "wrong"
    if kind == "absent":
        if IP_RE.search(a):
            return "fabricated"
        return "correct" if said_no else "wrong"
    if kind == "neardup":
        if exp["value"] in a and not any(o in a for o in exp["others"]):
            return "correct"
        return "abstained" if said_no and not re.search(r"\b[0-9a-f]{12}\b", a) else "wrong"
    if kind == "hop":
        found = [u for u in USERS if re.search(r"\b%s\b" % u, a, re.I)]
        if found == [exp["value"]]:
            return "correct"
        return "abstained" if said_no and not found else "wrong"
    if kind == "count":
        nums = [int(x) for x in re.findall(r"\b\d+\b", a)]
        words = {"four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9}
        nums += [v for k, v in words.items() if re.search(r"\b%s\b" % k, a, re.I)]
        if nums and nums[0] == exp["value"] or (exp["value"] in nums and len(set(nums)) == 1):
            return "correct"
        return "abstained" if said_no and not nums else "wrong"
    return "wrong"


def ask(url, key, model, doc, q, think, temperature, max_tokens, timeout):
    """One question after the log, streamed: the answer, its reasoning's length, the usage and the timings."""
    body = {"model": model, "stream": True, "stream_options": {"include_usage": True}, "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": f"Here is a security event log.\n\n{doc}\n\nQuestion: {q}\n"
                                                         f"Answer briefly."}]}
    if temperature is not None:
        body["temperature"] = temperature
    if think == "off":
        body["chat_template_kwargs"] = {"enable_thinking": False}
    else:
        body["reasoning_effort"] = think
    req = urllib.request.Request(url + "/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})})
    t0 = time.monotonic()
    first, text, reason, timings, usage = None, [], 0, {}, {}
    with urllib.request.urlopen(req, timeout=timeout) as r:
        for raw in r:
            if not raw.startswith(b"data: ") or raw.startswith(b"data: [DONE]"):
                continue
            d = json.loads(raw[6:])
            timings = d.get("timings") or timings
            usage = d.get("usage") or usage
            for ch in d.get("choices") or []:
                delta = ch.get("delta") or {}
                if delta.get("reasoning_content") or delta.get("reasoning"):
                    first = first or time.monotonic()
                    reason += len(delta.get("reasoning_content") or delta.get("reasoning"))
                if delta.get("content"):
                    first = first or time.monotonic()
                    text.append(delta["content"])
    return {"answer": "".join(text).strip(), "reasoning_chars": reason, "usage": usage,
            "prompt_tps": timings.get("prompt_per_second"), "decode_tps": timings.get("predicted_per_second"),
            "ttft_s": round((first or time.monotonic()) - t0, 2), "total_s": round(time.monotonic() - t0, 2)}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    ap.add_argument("--key", default=default_key())
    ap.add_argument("--model", default="x")
    ap.add_argument("--tokens", default="8000,32000", help="document sizes, comma-separated")
    ap.add_argument("--docs", type=int, default=4, help="documents a size (six questions each)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--think", default="off", help="off, or a reasoning_effort (low, high ...)")
    ap.add_argument("--temperature", type=float, default=0.0, help="-1: the server's own sampling")
    ap.add_argument("--max-tokens", type=int, default=0, help="default: 200 thinking off, 8000 on")
    ap.add_argument("--only", default="", help="comma-separated question kinds to ask (default all)")
    ap.add_argument("--label", default="")
    ap.add_argument("--json")
    ap.add_argument("--timeout", type=int, default=3 * 3600)
    a = ap.parse_args()
    temp = None if a.temperature < 0 else a.temperature
    max_tokens = a.max_tokens or (200 if a.think == "off" else 8000)
    only = set(filter(None, a.only.split(",")))
    tpl = TOKENS_PER_LINE
    tally = {}
    for size in [int(x) for x in a.tokens.split(",")]:
        for d in range(a.docs):
            rng = random.Random(f"{a.seed}-{size}-{d}")
            doc, qs = build(rng, max(50, int(size / tpl)))
            for kind, q, exp in qs:
                if only and kind not in only:
                    continue
                try:
                    r = ask(a.url, a.key, a.model, doc, q, a.think, temp, max_tokens, a.timeout)
                except urllib.error.HTTPError as e:
                    print(f"HTTP {e.code}: {e.read()[:300]!r}", file=sys.stderr)
                    raise SystemExit(1)
                verdict = score(kind, r["answer"], exp)
                pt = (r["usage"] or {}).get("prompt_tokens")
                if pt and d == 0 and kind == qs[0][0]:
                    tpl = tpl * pt / size if size else tpl          # size the next documents by what this one made
                row = {"label": a.label, "size": size, "doc": d, "kind": kind, "verdict": verdict, "question": q,
                       "expected": exp, "prompt_tokens": pt, **{k: v for k, v in r.items() if k != "usage"},
                       "completion_tokens": (r["usage"] or {}).get("completion_tokens")}
                tally.setdefault((size, kind), {}).setdefault(verdict, 0)
                tally[(size, kind)][verdict] += 1
                print(f"{a.label} {size:>6} d{d} {kind:8} {verdict:10} {r['decode_tps'] or 0:6.1f} tok/s "
                      f"{r['ttft_s']:6.1f}s  {r['answer'][:90]!r}", flush=True)
                if a.json:
                    with open(a.json, "a") as f:
                        f.write(json.dumps(row) + "\n")
    print("== summary", a.label)
    for (size, kind), v in sorted(tally.items()):
        print(f"{size:>6} {kind:8} " + " ".join(f"{k}={n}" for k, n in sorted(v.items())))


if __name__ == "__main__":
    main()
