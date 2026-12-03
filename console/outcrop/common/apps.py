"""Which app sent a request, from its User-Agent and SDK headers.  Standard library only."""
from __future__ import annotations

import re

# X-Outcrop-App: <name>/<version>, for an app that cannot choose the User-Agent of the requests made for it: Fieldbook
# adds it to every request of the coding agent it runs (DeepSeek Harness's settings can add a header, not change its
# User-Agent).  Only the names listed here are taken from it, and anything else in the header is ignored, so the header
# puts no text of the client's on the Requests page.  The User-Agent still can: one no pattern below knows is shown as
# its first 32 characters before a "/".  The header is a label, as a User-Agent is: it grants nothing, and what a
# request may do is decided by its token alone (gateway/app.py Gateway.decide).
_NAMED = {"fieldbook": "Fieldbook"}

# (pattern on the User-Agent, app name); the first match wins
_UA = [
    (r"^deepseek-harness/", "DeepSeek Harness"),
    (r"claude-cli|claude-code|ClaudeCode", "Claude Code"),
    (r"open-webui|OpenWebUI", "Open WebUI"),
    (r"LibreChat", "LibreChat"),
    (r"HomeAssistant|home-assistant", "Home Assistant"),
    (r"\bn8n\b", "n8n"),
    (r"Continue", "Continue"),
    (r"\bCline\b", "Cline"),
    (r"aider", "Aider"),
    (r"\bZed\b", "Zed"),
    (r"Obsidian", "Obsidian"),
    (r"Raycast", "Raycast"),
    (r"Enchanted", "Enchanted"),
    (r"Jan/|janhq", "Jan"),
    (r"LangChain|langchain", "LangChain"),
    (r"ollama-python", "ollama-python"),
    (r"ollama-js", "ollama-js"),
    (r"^OpenAI/Python", "openai-python"),
    (r"^OpenAI/JS", "openai-node"),
    (r"^Anthropic/Python", "anthropic-python"),
    (r"^Anthropic/JS", "anthropic-node"),
    (r"outcrop-console", "Console"),
    (r"strata-bench|quickbench|qualgate|apitest|longctx", "bench"),
    (r"outcrop", "outcrop"),
    (r"Prometheus", "Prometheus"),
    (r"Grafana", "Grafana"),
    (r"^curl/", "curl"),
    (r"^Wget", "wget"),
    (r"python-httpx", "httpx"),
    (r"python-requests", "requests"),
    (r"aiohttp", "aiohttp"),
    (r"Python-urllib", "urllib"),
    (r"^Go-http-client", "Go"),
    (r"node-fetch|undici|^node$", "Node.js"),
    (r"okhttp", "OkHttp"),
    (r"Mozilla/5\.0", "Browser"),
]
_UA_RE = [(re.compile(p, re.I), name) for p, name in _UA]


def recognize(user_agent: str | None, headers: dict | None = None) -> str:
    """The app's name; headers: the request's, with lower-case names."""
    h = headers or {}
    named = _NAMED.get((h.get("x-outcrop-app") or "").split("/", 1)[0].strip().lower())
    if named:
        return named
    ua = (user_agent or "").strip()
    for rx, name in _UA_RE:
        if rx.search(ua):
            return name
    lang = h.get("x-stainless-lang")
    if lang:
        pkg = h.get("x-stainless-package-version", "")
        return f"SDK ({lang}{' ' + pkg if pkg else ''})"
    if not ua:
        return "unknown"
    return ua.split("/", 1)[0][:32] or "unknown"
