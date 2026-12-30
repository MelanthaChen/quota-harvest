"""Built-in provider HTTP clients (v0.2) -- stdlib urllib only.

One small client per provider the ledger adapters track:

- Gemini API        generateContent            GEMINI_API_KEY (or GOOGLE_API_KEY)
- Groq              chat completions           GROQ_API_KEY
- OpenRouter        chat completions           OPENROUTER_API_KEY
- SambaNova         chat completions           SAMBANOVA_API_KEY
- Cloudflare        Workers AI run endpoint    CLOUDFLARE_API_TOKEN
                                               + CLOUDFLARE_ACCOUNT_ID

Key hygiene (hard rules, same spirit as the rest of the project):

- Keys are read from environment variables ONLY -- never from config
  files, never hardcoded, never logged, never written anywhere.
- Keys travel in request headers, never in URLs.
- Error messages carry the HTTP status and a truncated response body;
  they never include request headers, so a key cannot leak through an
  exception string.

A missing key raises MissingKeyError naming the environment variable
to set -- a clear one-line error, not a traceback.

Every chat() returns a ChatResult with the response text, token usage
when the provider reports it, and the parsed rate-limit headers (see
live_limits.py for how those are persisted and preferred).
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field

DEFAULT_TIMEOUT_SECONDS = 120.0
_BODY_SNIPPET = 300  # chars of an error body kept in an ApiError message

# Providers behind bot filters (Groq sits behind Cloudflare) reject
# urllib's default User-Agent outright (HTTP 403, error code 1010)
# before auth is even checked -- found by the v0.2 live smoke test.
# Always send an identifying UA.
USER_AGENT = "quota-harvest/0.2.0 (+https://github.com/MelanthaChen/quota-harvest)"


class MissingKeyError(Exception):
    """A required API-key environment variable is not set."""

    def __init__(self, provider: str, env_vars: tuple[str, ...]):
        self.provider = provider
        self.env_vars = env_vars
        names = " or ".join(env_vars)
        super().__init__(
            f"{provider}: no API key found -- set {names} in the "
            "environment (keys are never read from files)")


class ApiError(Exception):
    """A provider call failed (HTTP error or transport error)."""


@dataclass
class ChatResult:
    text: str
    model: str | None = None
    usage: dict = field(default_factory=dict)   # prompt/completion/total tokens
    rate_limits: dict = field(default_factory=dict)  # parsed x-ratelimit-* headers


def parse_rate_limit_headers(headers) -> dict:
    """Parse x-ratelimit-* headers into {metric: {limit, remaining, reset}}.

    Groq and OpenRouter send e.g. `x-ratelimit-limit-requests: 1000`,
    `x-ratelimit-remaining-tokens: 199000`, `x-ratelimit-reset-requests:
    1s`. Anything else is ignored. Values that parse as numbers become
    numbers; reset values stay strings (they are durations like "2m30s").
    """
    out: dict[str, dict] = {}
    if headers is None:
        return out
    items = headers.items() if hasattr(headers, "items") else []
    for name, value in items:
        lname = str(name).lower()
        for kind in ("limit", "remaining", "reset"):
            prefix = f"x-ratelimit-{kind}-"
            if not lname.startswith(prefix):
                continue
            metric = lname[len(prefix):]
            if not metric:
                continue
            entry = out.setdefault(metric, {})
            if kind == "reset":
                entry["reset"] = str(value)
            else:
                try:
                    entry[kind] = int(value)
                except (TypeError, ValueError):
                    try:
                        entry[kind] = float(value)
                    except (TypeError, ValueError):
                        pass
            break
    return out


def _usage(prompt=None, completion=None, total=None) -> dict:
    out = {}
    if prompt is not None:
        out["prompt_tokens"] = prompt
    if completion is not None:
        out["completion_tokens"] = completion
    if total is not None:
        out["total_tokens"] = total
    return out


class ChatClient:
    """Base class: env-key handling + one JSON POST helper."""

    provider_id = "base"
    env_vars: tuple[str, ...] = ()
    default_base_url = ""

    def __init__(self, api_key: str | None = None,
                 base_url: str | None = None,
                 timeout: float = DEFAULT_TIMEOUT_SECONDS):
        # An explicit api_key argument wins (tests, embeddings); the
        # normal path reads the environment. Either way the key is only
        # ever held in memory and sent as a header.
        self.api_key = api_key if api_key is not None \
            else self._key_from_env(self.env_vars)
        self.base_url = (base_url or self.default_base_url).rstrip("/")
        self.timeout = timeout

    def _key_from_env(self, env_vars: tuple[str, ...]) -> str:
        for var in env_vars:
            value = os.environ.get(var)
            if value:
                return value
        raise MissingKeyError(self.provider_id, env_vars)

    def _post_json(self, url: str, payload: dict,
                   headers: dict) -> tuple[dict, object]:
        """POST JSON, return (parsed body, response headers).

        Raises ApiError on HTTP/transport failure. The message contains
        the status and a truncated body snippet -- never the request
        headers (which carry the key).
        """
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(url, data=body, method="POST")
        request.add_header("Content-Type", "application/json")
        request.add_header("User-Agent", USER_AGENT)
        for name, value in headers.items():
            request.add_header(name, value)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}, resp.headers
        except urllib.error.HTTPError as exc:
            snippet = ""
            try:
                snippet = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            raise ApiError(
                f"{self.provider_id}: HTTP {exc.code} from provider: "
                f"{snippet[:_BODY_SNIPPET]}") from None
        except urllib.error.URLError as exc:
            raise ApiError(
                f"{self.provider_id}: request failed: {exc.reason}") from None
        except (TimeoutError, OSError) as exc:
            raise ApiError(
                f"{self.provider_id}: request failed: {exc}") from None

    def chat(self, model: str, prompt: str,
             system: str | None = None) -> ChatResult:
        raise NotImplementedError


class OpenAICompatibleClient(ChatClient):
    """Shared shape for Groq / OpenRouter / SambaNova chat completions."""

    def chat(self, model: str, prompt: str,
             system: str | None = None) -> ChatResult:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        data, headers = self._post_json(
            f"{self.base_url}/chat/completions",
            {"model": model, "messages": messages},
            {"Authorization": f"Bearer {self.api_key}"})
        try:
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise ApiError(
                f"{self.provider_id}: unexpected response shape: "
                f"{json.dumps(data)[:_BODY_SNIPPET]}") from None
        usage_raw = data.get("usage") or {}
        usage = _usage(usage_raw.get("prompt_tokens"),
                       usage_raw.get("completion_tokens"),
                       usage_raw.get("total_tokens"))
        return ChatResult(text=text or "", model=data.get("model") or model,
                          usage=usage,
                          rate_limits=parse_rate_limit_headers(headers))


class GroqClient(OpenAICompatibleClient):
    provider_id = "groq"
    env_vars = ("GROQ_API_KEY",)
    default_base_url = "https://api.groq.com/openai/v1"


class OpenRouterClient(OpenAICompatibleClient):
    provider_id = "openrouter"
    env_vars = ("OPENROUTER_API_KEY",)
    default_base_url = "https://openrouter.ai/api/v1"


class SambaNovaClient(OpenAICompatibleClient):
    provider_id = "sambanova"
    env_vars = ("SAMBANOVA_API_KEY",)
    default_base_url = "https://api.sambanova.ai/v1"


class GeminiClient(ChatClient):
    provider_id = "gemini-api"
    env_vars = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
    default_base_url = "https://generativelanguage.googleapis.com/v1beta"

    def chat(self, model: str, prompt: str,
             system: str | None = None) -> ChatResult:
        payload: dict = {"contents": [{"parts": [{"text": prompt}]}]}
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        # The key goes in a header, never in the URL.
        data, headers = self._post_json(
            f"{self.base_url}/models/{model}:generateContent",
            payload, {"x-goog-api-key": self.api_key})
        try:
            parts = data["candidates"][0]["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts)
        except (KeyError, IndexError, TypeError):
            raise ApiError(
                f"{self.provider_id}: unexpected response shape: "
                f"{json.dumps(data)[:_BODY_SNIPPET]}") from None
        meta = data.get("usageMetadata") or {}
        usage = _usage(meta.get("promptTokenCount"),
                       meta.get("candidatesTokenCount"),
                       meta.get("totalTokenCount"))
        return ChatResult(text=text, model=model, usage=usage,
                          rate_limits=parse_rate_limit_headers(headers))


class CloudflareClient(ChatClient):
    provider_id = "cloudflare"
    env_vars = ("CLOUDFLARE_API_TOKEN",)
    account_env_vars = ("CLOUDFLARE_ACCOUNT_ID",)
    default_base_url = "https://api.cloudflare.com/client/v4"

    def __init__(self, api_key: str | None = None,
                 base_url: str | None = None,
                 timeout: float = DEFAULT_TIMEOUT_SECONDS,
                 account_id: str | None = None):
        super().__init__(api_key=api_key, base_url=base_url, timeout=timeout)
        self.account_id = account_id if account_id is not None \
            else self._key_from_env(self.account_env_vars)

    def chat(self, model: str, prompt: str,
             system: str | None = None) -> ChatResult:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        url = (f"{self.base_url}/accounts/{self.account_id}"
               f"/ai/run/{model}")
        data, headers = self._post_json(
            url, {"messages": messages},
            {"Authorization": f"Bearer {self.api_key}"})
        result = data.get("result") or {}
        text = result.get("response") if isinstance(result, dict) else None
        if not isinstance(text, str):
            raise ApiError(
                f"{self.provider_id}: unexpected response shape: "
                f"{json.dumps(data)[:_BODY_SNIPPET]}") from None
        # The run endpoint does not reliably report token usage.
        return ChatResult(text=text, model=model, usage={},
                          rate_limits=parse_rate_limit_headers(headers))


_CLIENT_CLASSES = {
    "gemini-api": GeminiClient,
    "gemini": GeminiClient,
    "groq": GroqClient,
    "openrouter": OpenRouterClient,
    "sambanova": SambaNovaClient,
    "cloudflare": CloudflareClient,
}


def get_client(provider_id: str, **kwargs) -> ChatClient:
    """Build the built-in client for a provider id (window provider ids
    match: gemini-api / groq / openrouter / sambanova / cloudflare)."""
    cls = _CLIENT_CLASSES.get(provider_id)
    if cls is None:
        raise ApiError(
            f"no built-in client for provider {provider_id!r} "
            f"(have: {', '.join(sorted(set(_CLIENT_CLASSES)))})")
    return cls(**kwargs)
