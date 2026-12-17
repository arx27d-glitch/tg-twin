"""Minimal client for any OpenAI-compatible /chat/completions endpoint."""

import asyncio
import json
import urllib.error
import urllib.request


class LLMError(RuntimeError):
    def __init__(self, message: str, retry: bool = False) -> None:
        super().__init__(message)
        self.retry = retry


class LLM:
    def __init__(self, base_url: str, api_key: str, model: str, fallback: str = "") -> None:
        self.fallback = fallback
        self.url = f"{base_url}/chat/completions"
        self.api_key = api_key
        self.model = model

    def _post(self, system: str, user: str, model: str | None = None) -> str:
        body = {
            "model": model or self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        headers = {"Content-Type": "application/json", "User-Agent": "tg-twin/1.0"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(self.url, json.dumps(body).encode(), headers)
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                data = json.load(response)
            text = data["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            retry = exc.code == 429 or exc.code >= 500
            raise LLMError(f"AI API error {exc.code}: {detail}", retry) from exc
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"AI API fail: {exc!r}", isinstance(exc, OSError)) from exc
        if not isinstance(text, str) or not text.strip():
            raise LLMError("AI ne khaali jawab diya")
        return text.strip()

    async def complete(self, system: str, user: str) -> str:
        """Retry temporary failures, then try the fallback model once."""
        models = [self.model, self.model, self.model] + ([self.fallback] if self.fallback else [])
        for attempt, model in enumerate(models):
            try:
                return await asyncio.to_thread(self._post, system, user, model)
            except LLMError as exc:
                if not exc.retry or attempt == len(models) - 1:
                    raise
                await asyncio.sleep(2**attempt)
        raise AssertionError("unreachable")
