"""LLM adapters shared by the CLI and the repo-local demo."""

import json
import os
from typing import Dict, List, Optional
from urllib import error, request

from agent import AutoScopeAgent, clean_env_value

try:
    from openai import OpenAI
except ImportError:  # pragma: no cover - optional dependency
    OpenAI = None


DEFAULT_KIMI_TIMEOUT_SECONDS = 15


def _resolve_timeout_seconds() -> int:
    raw_value = (
        clean_env_value(os.environ.get("AUTOSCOPE_LLM_TIMEOUT_SECONDS", ""))
        or clean_env_value(os.environ.get("KIMI_TIMEOUT_SECONDS", ""))
    )
    if not raw_value:
        return DEFAULT_KIMI_TIMEOUT_SECONDS
    try:
        parsed = int(float(raw_value))
    except ValueError:
        return DEFAULT_KIMI_TIMEOUT_SECONDS
    return parsed if parsed > 0 else DEFAULT_KIMI_TIMEOUT_SECONDS


class KimiAdapter:
    DEFAULT_BASE_URLS = (
        "https://api.moonshot.cn/v1",
        "https://api.moonshot.ai/v1",
    )
    DEFAULT_TEMPERATURE = 1

    def __init__(
        self,
        api_key: str,
        model: str = "kimi-k2.5",
        base_url: Optional[str] = None,
        timeout: int = 60,
    ):
        self._api_key = clean_env_value(api_key)
        self._model = model
        self._timeout = timeout
        configured_base = clean_env_value(base_url).rstrip("/")
        self._base_urls = (configured_base,) if configured_base else self.DEFAULT_BASE_URLS
        self._openai_client = None
        if OpenAI is not None:
            self._openai_client = OpenAI(
                api_key=self._api_key,
                base_url=self._base_urls[0],
                timeout=self._timeout,
            )

    def complete(self, messages: List[Dict]) -> str:
        if self._openai_client is not None:
            response = self._openai_client.chat.completions.create(
                model=self._model,
                messages=messages,
                temperature=self.DEFAULT_TEMPERATURE,
                timeout=self._timeout,
            )
            return response.choices[0].message.content or ""

        payload = {
            "model": self._model,
            "messages": messages,
            "temperature": self.DEFAULT_TEMPERATURE,
        }
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        last_error = None
        for base_url in self._base_urls:
            req = request.Request(
                url=f"{base_url}/chat/completions",
                data=body,
                headers=headers,
                method="POST",
            )
            try:
                with request.urlopen(req, timeout=self._timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                return data["choices"][0]["message"]["content"]
            except error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")
                last_error = RuntimeError(
                    f"Kimi request failed with HTTP {exc.code} via {base_url}: {detail}"
                )
                if exc.code in {400, 401, 403, 404, 422}:
                    break
            except Exception as exc:  # pragma: no cover - network path
                last_error = RuntimeError(f"Kimi request failed via {base_url}: {exc}")
        raise last_error or RuntimeError("Kimi request failed for an unknown reason.")


def build_default_agent(force_heuristic: bool = False, verbose: bool = False) -> AutoScopeAgent:
    if force_heuristic:
        if verbose:
            print("Running in heuristic mode by request.")
        return AutoScopeAgent()

    api_key = clean_env_value(os.environ.get("MOONSHOT_API_KEY", ""))
    if not api_key:
        if verbose:
            print("MOONSHOT_API_KEY not set, running in heuristic mode.")
        return AutoScopeAgent()

    model = clean_env_value(os.environ.get("KIMI_MODEL", "kimi-k2.5")) or "kimi-k2.5"
    base_url = (
        clean_env_value(os.environ.get("KIMI_BASE_URL", ""))
        or clean_env_value(os.environ.get("MOONSHOT_BASE_URL", ""))
        or None
    )
    timeout = _resolve_timeout_seconds()
    if verbose:
        print(f"Using Kimi model: {model} (timeout: {timeout}s)", flush=True)
    return AutoScopeAgent(
        llm_client=KimiAdapter(api_key=api_key, model=model, base_url=base_url, timeout=timeout)
    )
