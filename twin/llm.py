"""Minimal client for any OpenAI-compatible /chat/completions endpoint."""

import asyncio
import json
import urllib.error
import urllib.request


class LLMError(RuntimeError):
    pass


class LLM:
    def __init__(self, base_url: str, api_key: str, model: str) -> None:
        self.url = f"{base_url}/chat/completions"
        self.api_key = api_key
        self.model = model

    def _post(self, system: str, user: str) -> str:
        body = {
            "model": self.model,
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
            raise LLMError(f"AI API error {exc.code}: {detail}") from exc
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"AI API fail: {exc!r}") from exc
        if not isinstance(text, str) or not text.strip():
            raise LLMError("AI ne khaali jawab diya")
        return text.strip()

    async def complete(self, system: str, user: str) -> str:
        return await asyncio.to_thread(self._post, system, user)
