"""Local LLM through Ollama's HTTP API. Optional: every caller must cope with LLMError."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request


class LLMError(Exception):
    pass


class Ollama:
    def __init__(self, host: str, model: str, timeout: float = 300):
        self.host = host.rstrip("/")
        self.model = model
        self.timeout = timeout

    def _post(self, path: str, body: dict, timeout: float | None = None) -> dict:
        req = urllib.request.Request(self.host + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            raise LLMError(f"Ollama returned HTTP {e.code}: {detail}") from e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            raise LLMError(f"Ollama is not reachable at {self.host} ({e}).") from e

    def check(self) -> None:
        """Raise LLMError with a helpful message unless Ollama runs and has the model."""
        try:
            with urllib.request.urlopen(self.host + "/api/tags", timeout=3) as r:
                names = [m["name"] for m in json.loads(r.read()).get("models", [])]
        except Exception as e:
            raise LLMError(f"Ollama is not running at {self.host}. Install it from ollama.com "
                           f"and start it, or turn the LLM off in Settings.") from e
        want = self.model if ":" in self.model else self.model + ":latest"
        if want not in names and self.model not in names:
            raise LLMError(f"The Ollama model {self.model!r} is not installed. Run: ollama pull {self.model}"
                           + (f" (installed: {', '.join(names)})" if names else ""))

    def json_chat(self, system: str, user: str, schema: dict | None = None,
                  max_tokens: int = 300) -> dict:
        """One chat turn that must answer with a JSON object."""
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "format": schema or "json",
            "options": {"temperature": 0.2, "num_predict": max_tokens, "num_ctx": 4096},
            "keep_alive": "10m",
        }
        resp = self._post("/api/chat", body)
        text = ((resp.get("message") or {}).get("content") or "").strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            m = re.search(r"\{.*\}", text, re.S)
            if m:
                try:
                    return json.loads(m.group(0))
                except json.JSONDecodeError:
                    pass
        raise LLMError(f"The model did not answer with JSON: {text[:200]!r}")


# ---- prompts ------------------------------------------------------------------
RATE_SYSTEM = (
    "You find the best moments of a live stream for short vertical clips (TikTok, Shorts, Reels). "
    "You get a transcript window of the streamer talking. Rate how clip-worthy the BEST moment "
    "inside it is: funny, surprising, emotional, a strong opinion, a quotable line, a big reaction. "
    "Boring talk, reading chat, menus and small talk score low. Answer only with JSON."
)
RATE_SCHEMA = {
    "type": "object",
    "properties": {"score": {"type": "integer", "minimum": 0, "maximum": 10},
                   "moment_at": {"type": "number"}, "reason": {"type": "string"}},
    "required": ["score", "reason"],
}

REFINE_SYSTEM = (
    "You cut short vertical clips from live streams. Given a transcript with timestamps (seconds), "
    "choose the start and end of ONE self-contained clip: it must make sense without context, start "
    "right before the setup, and end right after the payoff or reaction. Then write a short hook "
    "title (max 60 characters, no hashtags, in the same language as the transcript) and a one-line "
    "reason in English. Answer only with JSON."
)
REFINE_SCHEMA = {
    "type": "object",
    "properties": {"start": {"type": "number"}, "end": {"type": "number"},
                   "title": {"type": "string"}, "reason": {"type": "string"}},
    "required": ["start", "end", "title", "reason"],
}
