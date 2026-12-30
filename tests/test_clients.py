"""Built-in provider clients, exercised against a local stub HTTP
server (tests/conftest.py). No real external API calls, ever."""
import json

import pytest

from quota_harvest.clients import (
    ApiError, CloudflareClient, GeminiClient, GroqClient, MissingKeyError,
    OpenRouterClient, SambaNovaClient, get_client, parse_rate_limit_headers)

GROQ_HEADERS = {
    "x-ratelimit-limit-requests": "1000",
    "x-ratelimit-remaining-requests": "999",
    "x-ratelimit-limit-tokens": "200000",
    "x-ratelimit-remaining-tokens": "199850",
    "x-ratelimit-reset-requests": "1s",
}


def _openai_payload(text="hello from the stub"):
    return {"choices": [{"message": {"content": text}}],
            "model": "stub-model",
            "usage": {"prompt_tokens": 100, "completion_tokens": 50,
                      "total_tokens": 150}}


# ------------------------------------------------------------------- groq

def test_groq_chat_parses_text_usage_and_rate_limits(stub_api):
    stub_api.responder = lambda path, body: (200, GROQ_HEADERS,
                                             _openai_payload())
    client = GroqClient(api_key="test-key", base_url=stub_api.url)
    result = client.chat("gpt-oss-120b", "Say hello")
    assert result.text == "hello from the stub"
    assert result.usage == {"prompt_tokens": 100, "completion_tokens": 50,
                             "total_tokens": 150}
    assert result.rate_limits["requests"] == {
        "limit": 1000, "remaining": 999, "reset": "1s"}
    assert result.rate_limits["tokens"]["remaining"] == 199850
    # The request was an OpenAI-shaped chat completion with a Bearer key.
    sent = stub_api.requests[0]
    assert sent["path"] == "/chat/completions"
    assert sent["headers"]["Authorization"] == "Bearer test-key"
    # Bot-filtered providers (Groq behind Cloudflare) reject urllib's
    # default UA with 403/1010 -- the client must identify itself.
    assert sent["headers"]["User-Agent"].startswith("quota-harvest/")
    payload = json.loads(sent["body"])
    assert payload["model"] == "gpt-oss-120b"
    assert payload["messages"][-1]["content"] == "Say hello"


def test_openrouter_and_sambanova_share_the_shape(stub_api):
    stub_api.responder = lambda path, body: (200, {}, _openai_payload("or"))
    client = OpenRouterClient(api_key="k", base_url=stub_api.url + "/api/v1")
    assert client.chat("some/model:free", "hi").text == "or"
    assert stub_api.requests[0]["path"] == "/api/v1/chat/completions"

    stub_api.responder = lambda path, body: (200, {}, _openai_payload("sn"))
    client = SambaNovaClient(api_key="k", base_url=stub_api.url)
    assert client.chat("gpt-oss-120b", "hi").text == "sn"


# ----------------------------------------------------------------- gemini

def test_gemini_chat_parses_generate_content(stub_api):
    def responder(path, body):
        return 200, {}, {
            "candidates": [{"content": {"parts": [{"text": "gemini "},
                                                  {"text": "says hi"}]}}],
            "usageMetadata": {"promptTokenCount": 12,
                              "candidatesTokenCount": 3,
                              "totalTokenCount": 15}}
    stub_api.responder = responder
    client = GeminiClient(api_key="gem-key", base_url=stub_api.url)
    result = client.chat("gemini-2.5-flash", "prompt text")
    assert result.text == "gemini says hi"
    assert result.usage["total_tokens"] == 15
    sent = stub_api.requests[0]
    assert sent["path"] == "/models/gemini-2.5-flash:generateContent"
    # Key travels as a header, never in the URL.
    headers = {k.lower(): v for k, v in sent["headers"].items()}
    assert headers["x-goog-api-key"] == "gem-key"
    assert "gem-key" not in sent["path"]
    payload = json.loads(sent["body"])
    assert payload["contents"][0]["parts"][0]["text"] == "prompt text"


def test_gemini_accepts_google_api_key_env(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GOOGLE_API_KEY", "google-key")
    client = GeminiClient()
    assert client.api_key == "google-key"


# ------------------------------------------------------------- cloudflare

def test_cloudflare_chat_parses_run_response(stub_api):
    stub_api.responder = lambda path, body: (
        200, {}, {"result": {"response": "cf text"}, "success": True})
    client = CloudflareClient(api_key="cf-token", base_url=stub_api.url,
                              account_id="acct-123")
    result = client.chat("@cf/meta/llama-3.3-70b", "hi")
    assert result.text == "cf text"
    sent = stub_api.requests[0]
    assert sent["path"] == "/accounts/acct-123/ai/run/@cf/meta/llama-3.3-70b"
    assert sent["headers"]["Authorization"] == "Bearer cf-token"


def test_cloudflare_missing_account_id_names_env_var(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok")
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    with pytest.raises(MissingKeyError) as excinfo:
        CloudflareClient()
    assert "CLOUDFLARE_ACCOUNT_ID" in str(excinfo.value)


# -------------------------------------------------------------- key rules

def test_missing_key_names_the_env_var(monkeypatch):
    for var in ("GROQ_API_KEY", "OPENROUTER_API_KEY", "SAMBANOVA_API_KEY",
                "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(MissingKeyError) as excinfo:
        GroqClient()
    assert "GROQ_API_KEY" in str(excinfo.value)
    with pytest.raises(MissingKeyError) as excinfo:
        get_client("openrouter")
    assert "OPENROUTER_API_KEY" in str(excinfo.value)
    with pytest.raises(MissingKeyError) as excinfo:
        GeminiClient()
    assert "GEMINI_API_KEY" in str(excinfo.value)


def test_env_key_is_used_when_present(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "from-env")
    assert GroqClient().api_key == "from-env"


def test_get_client_unknown_provider():
    with pytest.raises(ApiError) as excinfo:
        get_client("fake")
    assert "no built-in client" in str(excinfo.value)


# ------------------------------------------------------------------ errors

def test_http_error_is_a_clean_api_error_without_the_key(stub_api):
    stub_api.responder = lambda path, body: (
        500, {}, {"error": {"message": "boom"}})
    client = GroqClient(api_key="super-secret-key", base_url=stub_api.url)
    with pytest.raises(ApiError) as excinfo:
        client.chat("m", "hi")
    message = str(excinfo.value)
    assert "500" in message and "boom" in message
    assert "super-secret-key" not in message


def test_unexpected_response_shape_is_an_api_error(stub_api):
    stub_api.responder = lambda path, body: (200, {}, {"nope": True})
    client = GroqClient(api_key="k", base_url=stub_api.url)
    with pytest.raises(ApiError):
        client.chat("m", "hi")


# --------------------------------------------------------- header parsing

def test_parse_rate_limit_headers():
    headers = {
        "X-RateLimit-Limit-Requests": "1000",
        "x-ratelimit-remaining-requests": "998",
        "X-Ratelimit-Reset-Requests": "2m30s",
        "Content-Type": "application/json",
    }
    parsed = parse_rate_limit_headers(headers)
    assert parsed == {"requests": {"limit": 1000, "remaining": 998,
                                   "reset": "2m30s"}}
    assert parse_rate_limit_headers({}) == {}
    assert parse_rate_limit_headers(None) == {}
