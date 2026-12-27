"""Minimal stdlib client for the Gemini Interactions API (structured JSON output).

Uses ``urllib`` only so the Pi needs no extra dependencies. The API key is read
from ``GEMINI_RAW_API_KEY`` or ``GEMINI_API_KEY`` and is never logged.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

API_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
API_REVISION = "2026-05-20"
DEFAULT_TIMEOUT_S = 60.0


class GeminiError(RuntimeError):
    """Raised for transport, HTTP, or response-shape failures (never contains secrets)."""


def resolve_api_key(env: dict[str, str] | None = None) -> str | None:
    """Return the Gemini key from the environment, falling back to ``.env`` / ``genui/.env``."""
    if env is None:
        from genui.config import load_default_dotenv

        source: dict[str, str] = {**load_default_dotenv(), **os.environ}
    else:
        source = env
    for name in ("GEMINI_RAW_API_KEY", "GEMINI_API_KEY"):
        val = (source.get(name) or "").strip()
        if val and not val.startswith("your_"):
            return val
    return None


@dataclass
class GeminiClient:
    api_key: str
    model_id: str
    timeout_s: float = DEFAULT_TIMEOUT_S
    url: str = API_URL
    thinking_level: str | None = "low"
    calls: list[dict[str, Any]] = field(default_factory=list)

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            self.url,
            data=json.dumps(body).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": self.api_key,
                "Api-Revision": API_REVISION,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = ""
            with contextlib.suppress(Exception):
                detail = json.loads(exc.read().decode("utf-8")).get("error", {}).get("message", "")
            raise GeminiError(f"HTTP {exc.code}: {self._scrub(detail)[:300]}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GeminiError(f"network error: {type(exc).__name__}") from None
        except json.JSONDecodeError:
            raise GeminiError("response was not JSON") from None

    def _scrub(self, text: str) -> str:
        return text.replace(self.api_key, "***") if self.api_key else text

    @staticmethod
    def _output_text(payload: dict[str, Any]) -> str:
        texts: list[str] = []
        for step in payload.get("steps") or []:
            if step.get("type") != "model_output":
                continue
            for part in step.get("content") or []:
                if part.get("type") == "text" and isinstance(part.get("text"), str):
                    texts.append(part["text"])
        if not texts:  # tolerate older ``outputs`` shape
            for part in payload.get("outputs") or []:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    texts.append(part["text"])
        if not texts:
            raise GeminiError(f"no text output (status={payload.get('status')!r})")
        return "".join(texts)

    def generate_json(
        self,
        system_instruction: str,
        prompt: str,
        schema: dict[str, Any],
        *,
        audio_path: Path | None = None,
    ) -> Any:
        """Run one structured-output interaction and return the parsed JSON value."""
        input_value: Any = prompt
        if audio_path is not None:
            input_value = [
                {"type": "text", "text": prompt},
                {
                    "type": "audio",
                    "mime_type": "audio/wav",
                    "data": base64.b64encode(audio_path.read_bytes()).decode("ascii"),
                },
            ]
        body: dict[str, Any] = {
            "model": self.model_id,
            "system_instruction": system_instruction,
            "input": input_value,
            "response_format": {"type": "text", "mime_type": "application/json", "schema": schema},
            "store": False,
        }
        if self.thinking_level:
            body["generation_config"] = {"thinking_level": self.thinking_level}
        try:
            payload = self._post(body)
        except GeminiError as exc:
            if (
                "generation_config" in body
                and str(exc).startswith("HTTP 400")
                and "thinking" in str(exc).lower()
            ):
                body.pop("generation_config", None)
                payload = self._post(body)
            else:
                raise
        self.calls.append({"model": self.model_id, "status": payload.get("status")})
        text = self._output_text(payload).strip()
        if text.startswith("```"):
            text = text.strip("`").removeprefix("json").strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise GeminiError(f"model returned invalid JSON: {exc.msg}") from None
