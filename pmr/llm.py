"""Model calls: Anthropic and OpenAI only, both optional (SPEC §1.21).

Every call asks for JSON that follows a schema, is cached on disk by a hash of everything sent, and is
logged with its token counts. A missing key, an API error or a refusal all return None: the caller
then marks its text unavailable. Nothing here can stop a run.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from pathlib import Path

import anthropic
import openai

KEYS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"  # a policy decline is re-run on another Claude model by the API
Part = str | tuple[bytes, str]  # text, or (image bytes, media type)


class LLM:
    def __init__(self, cache_dir: Path, models: dict) -> None:
        self.cache_dir = cache_dir
        # PMR_ANTHROPIC_MODEL / PMR_OPENAI_MODEL / PMR_EMBEDDING_MODEL override the template without a code change
        self.models = {k: os.environ.get(f"PMR_{k.upper()}_MODEL", v) for k, v in models.items() if isinstance(v, str)}
        self.prices = models.get("prices", {})
        self.calls: list[dict] = []
        self._clients: dict = {}
        self._state_readings = False  # set once the API has refused the fallback beta

    def has(self, provider: str) -> bool:
        return bool(os.environ.get(KEYS[provider], "").strip())

    def primary(self) -> str | None:
        """The provider that writes and reads: Claude when its key is set, else GPT, else none."""
        return next((p for p in KEYS if self.has(p)), None)

    def other(self) -> str | None:
        """The provider that checks: the second one when its key is set, so the check is independent; else the same."""
        return next((p for p in reversed(KEYS) if self.has(p)), None)

    def _client(self, provider: str):
        if provider not in self._clients:
            self._clients[provider] = anthropic.Anthropic() if provider == "anthropic" else openai.OpenAI()
        return self._clients[provider]

    def _cached(self, purpose: str, provider: str, model: str, payload: list, fn):
        """Run fn() -> (result, input tokens, output tokens) unless this exact request has been answered before."""
        key = hashlib.sha256(json.dumps([provider, model, payload], sort_keys=True).encode()).hexdigest()
        path = self.cache_dir / f"{key}.json"
        log = {"purpose": purpose, "provider": provider, "model": model, "request": key[:12]}
        self.calls.append(log)
        if path.exists():
            log["cached"] = True
            return json.loads(path.read_text(encoding="utf-8"))
        if not self.has(provider):
            log["skipped"] = f"{KEYS[provider]} is not set"
            return None
        started = time.monotonic()
        try:
            result, log["input_tokens"], log["output_tokens"] = fn()
        except (anthropic.APIError, openai.APIError, json.JSONDecodeError) as exc:
            # The SDKs have already retried what can be retried; whatever is left degrades the same way.
            log["error"] = f"{type(exc).__name__}: {exc}"[:300]
            return None
        finally:
            log["seconds"] = round(time.monotonic() - started, 2)
        price = self.prices.get(model)
        if price:
            log["usd"] = round((log["input_tokens"] * price[0] + log["output_tokens"] * price[1]) / 1e6, 4)
        if result is None:
            log["error"] = "the model declined or ran out of output"
            return None
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result), encoding="utf-8")
        return result

    def ask(self, purpose: str, system: str, parts: list[Part], schema: dict, provider: str | None = None,
            effort: str = "medium") -> dict | None:
        provider = provider or self.primary() or "anthropic"
        model = self.models[provider]
        payload = [system, schema, effort] + [p if isinstance(p, str) else hashlib.sha256(p[0]).hexdigest() for p in parts]
        b64 = lambda data: base64.standard_b64encode(data).decode()  # noqa: E731

        def claude():
            content = [{"type": "text", "text": p} if isinstance(p, str) else
                       {"type": "image", "source": {"type": "base64", "media_type": p[1], "data": b64(p[0])}} for p in parts]
            kw = dict(model=model, max_tokens=16000, system=system, messages=[{"role": "user", "content": content}],
                      output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}})
            client = self._client("anthropic")
            try:
                r = client.messages.create(**kw) if self._state_readings else \
                    client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **kw)
            except anthropic.BadRequestError:  # the fallback beta is not offered to every account: stop asking for it
                self._state_readings = True
                r = client.messages.create(**kw)
            text = next((b.text for b in r.content if b.type == "text"), None)
            ok = r.stop_reason == "end_turn" and text
            return (json.loads(text) if ok else None), r.usage.input_tokens, r.usage.output_tokens

        def gpt():
            content = [{"type": "input_text", "text": p} if isinstance(p, str) else
                       {"type": "input_image", "detail": "high", "image_url": f"data:{p[1]};base64,{b64(p[0])}"} for p in parts]
            r = self._client("openai").responses.create(
                model=model, instructions=system, input=[{"role": "user", "content": content}],
                text={"format": {"type": "json_schema", "name": "answer", "schema": schema, "strict": True}})
            return (json.loads(r.output_text) if r.output_text else None), r.usage.input_tokens, r.usage.output_tokens

        return self._cached(purpose, provider, model, payload, claude if provider == "anthropic" else gpt)

    def embed(self, texts: list[str]) -> list[list[float]] | None:
        model = self.models["embedding"]

        def call():
            r = self._client("openai").embeddings.create(model=model, input=texts)
            return [d.embedding for d in r.data], r.usage.total_tokens, 0

        return self._cached("embed passages", "openai", model, texts, call)

    def summary(self) -> dict:
        live = [c for c in self.calls if "input_tokens" in c]
        return {"models": self.models, "keys": {p: self.has(p) for p in KEYS}, "calls": len(self.calls),
                "from_cache": sum(1 for c in self.calls if c.get("cached")), "live_calls": len(live),
                "input_tokens": sum(c["input_tokens"] for c in live), "output_tokens": sum(c["output_tokens"] for c in live),
                "estimated_usd": round(sum(c.get("usd", 0) for c in live), 4),
                "seconds": round(sum(c.get("seconds", 0) for c in live), 1), "log": self.calls}
