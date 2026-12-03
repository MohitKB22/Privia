"""AI Model Hub: provider adapters, error normalisation, registry, chain, routing.

Every provider call here goes to an ``httpx.MockTransport``. Nothing contacts a
real service and no real key is needed.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from privia_llm.base import ChatMessage, GenerationOptions, LLMProvider
from privia_llm.chain import ProviderChain
from privia_llm.providers.cloud import (
    GeminiProvider,
    GroqProvider,
    OpenAIProvider,
    OpenRouterProvider,
    provider_error,
)
from privia_llm.providers.heuristic import HeuristicProvider
from privia_llm.registry import PROVIDERS, ProviderRegistry
from privia_llm.router import LLMRouter
from privia_security.policy import PermissionEngine
from privia_security.secrets import EncryptedFileBackend, SecretStore
from privia_shared.config import Settings
from privia_shared.domain import ModelInfo
from privia_shared.enums import ProcessingLocation, Scope
from privia_shared.errors import (
    BadRequestError,
    LLMInvalidOutputError,
    LLMUnavailableError,
    ProviderAuthError,
    ProviderQuotaExhaustedError,
    ProviderRateLimitedError,
)
from tests.llm_fakes import Fake, FakeRegistry

KEY = "testkey-testkey-testkey"
MESSAGES = [ChatMessage("user", "hello")]


def mocked(provider_cls: type, handler: Callable[[httpx.Request], httpx.Response], **kw: Any):
    base = kw.pop("base_url", "https://provider.test/v1")
    provider = provider_cls(kw.pop("model", "m-1"), kw.pop("api_key", KEY), base, **kw)
    provider._client = httpx.AsyncClient(
        base_url=base, headers=provider._headers(), transport=httpx.MockTransport(handler)
    )
    return provider


def completion(text: str = "hi there", model: str = "m-1") -> dict[str, Any]:
    return {
        "model": model,
        "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2},
    }


# --- error normalisation -----------------------------------------------------

GEMINI_PER_MINUTE = json.dumps(
    {
        "error": {
            "code": 429,
            "message": "You exceeded your current quota, please check your plan and billing.",
            "status": "RESOURCE_EXHAUSTED",
            "details": [
                {"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"},
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "4s"},
            ],
        }
    }
)
GEMINI_PER_DAY = GEMINI_PER_MINUTE.replace("PerMinute", "PerDay")


@pytest.mark.parametrize(
    ("status", "body", "headers", "expected"),
    [
        (401, "", {}, ProviderAuthError),
        (403, "", {}, ProviderAuthError),
        (
            400,
            '{"error":{"message":"API key not valid. Please pass a valid API key."}}',
            {},
            ProviderAuthError,
        ),
        (429, GEMINI_PER_MINUTE, {}, ProviderRateLimitedError),
        (429, GEMINI_PER_DAY, {}, ProviderQuotaExhaustedError),
        (
            429,
            "Rate limit reached on tokens per day (TPD): Limit 100000",
            {},
            ProviderQuotaExhaustedError,
        ),
        (
            429,
            "Rate limit reached on requests per minute (RPM): Limit 30",
            {"retry-after": "3"},
            ProviderRateLimitedError,
        ),
        (429, "Rate limit exceeded: free-models-per-day", {}, ProviderQuotaExhaustedError),
        (429, '{"error":{"code":"insufficient_quota"}}', {}, ProviderQuotaExhaustedError),
        (402, "Insufficient credits", {}, ProviderQuotaExhaustedError),
        (503, "upstream overloaded", {}, LLMUnavailableError),
    ],
)
def test_provider_errors_are_normalised(
    status: int, body: str, headers: dict[str, str], expected: type
) -> None:
    error = provider_error("Vendor", status, body, httpx.Headers(headers))
    assert type(error) is expected
    # Every specific error is still an LLMUnavailableError, so every existing
    # handler (the agent degrades to rules on it) keeps working.
    assert isinstance(error, LLMUnavailableError)
    assert body[:20] not in error.message or not body


def test_rate_limit_carries_the_providers_retry_delay() -> None:
    from_body = provider_error("Gemini", 429, GEMINI_PER_MINUTE)
    from_header = provider_error("Groq", 429, "slow down", httpx.Headers({"retry-after": "3"}))
    assert isinstance(from_body, ProviderRateLimitedError)
    assert isinstance(from_header, ProviderRateLimitedError)
    assert from_body.retry_after == 4.0
    assert from_header.retry_after == 3.0


async def test_error_messages_never_contain_the_key_or_the_body() -> None:
    body = f"secret detail echoing {KEY}"
    provider = mocked(GroqProvider, lambda _r: httpx.Response(401, text=body))
    with pytest.raises(ProviderAuthError) as caught:
        await provider.generate(MESSAGES)
    rendered = json.dumps(caught.value.to_dict())
    assert KEY not in rendered and "secret detail" not in rendered


async def test_missing_key_fails_before_any_request() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=completion())

    provider = mocked(GeminiProvider, handler, api_key="")
    with pytest.raises(ProviderAuthError):
        await provider.generate(MESSAGES)
    assert calls == []


# --- adapters ------------------------------------------------------------------


async def test_gemini_uses_the_openai_compatible_endpoint_with_a_bearer_key() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=completion("ok", "gemini-2.5-flash"))

    provider = mocked(
        GeminiProvider,
        handler,
        model="gemini-2.5-flash",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
    )
    result = await provider.generate(MESSAGES, GenerationOptions(max_tokens=50))
    assert seen["url"] == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    assert seen["auth"] == f"Bearer {KEY}"
    assert seen["body"]["model"] == "gemini-2.5-flash"
    assert result.text == "ok"
    assert result.provider == "gemini" and result.location == "cloud"
    assert provider.sends_data_off_device is True


async def test_streaming_yields_deltas_and_stops_at_done() -> None:
    lines = [
        'data: {"choices":[{"delta":{"content":"Hel"}}]}',
        "",
        'data: {"choices":[{"delta":{"content":"lo"}}]}',
        "data: [DONE]",
        'data: {"choices":[{"delta":{"content":"ignored"}}]}',
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["stream"] is True
        return httpx.Response(200, text="\n".join(lines))

    provider = mocked(GroqProvider, handler)
    chunks = [c async for c in provider.stream(MESSAGES)]
    assert chunks == ["Hel", "lo"]


async def test_streaming_errors_are_normalised_too() -> None:
    provider = mocked(
        OpenRouterProvider, lambda _r: httpx.Response(429, text="free-models-per-day")
    )
    with pytest.raises(ProviderQuotaExhaustedError):
        _ = [c async for c in provider.stream(MESSAGES)]


async def test_an_error_event_mid_stream_is_raised_not_swallowed() -> None:
    lines = [
        'data: {"choices":[{"delta":{"content":"Hi"}}]}',
        'data: {"error":{"message":"Rate limit exceeded"}}',
    ]
    provider = mocked(OpenRouterProvider, lambda _r: httpx.Response(200, text="\n".join(lines)))
    received: list[str] = []
    with pytest.raises(ProviderRateLimitedError):
        async for chunk in provider.stream(MESSAGES):
            received.append(chunk)
    assert received == ["Hi"]


async def test_groq_rate_limit_headers_are_kept_for_the_hub() -> None:
    headers = {
        "x-ratelimit-limit-requests": "1000",
        "x-ratelimit-remaining-requests": "998",
        "x-ratelimit-remaining-tokens": "5800",
    }
    provider = mocked(
        GroqProvider, lambda _r: httpx.Response(200, json=completion(), headers=headers)
    )
    await provider.generate(MESSAGES)
    assert provider.last_quota == {
        "requests_limit": "1000",
        "requests_remaining": "998",
        "tokens_remaining": "5800",
    }


async def test_model_lists_are_filtered_to_chat_models() -> None:
    gemini = mocked(
        GeminiProvider,
        lambda _r: httpx.Response(
            200,
            json={
                "data": [
                    {"id": "models/gemini-2.5-flash"},
                    {"id": "models/gemini-embedding-001"},
                    {"id": "models/imagen-4"},
                ]
            },
        ),
    )
    assert [m["id"] for m in await gemini.list_models()] == ["gemini-2.5-flash"]

    openai = mocked(
        OpenAIProvider,
        lambda _r: httpx.Response(
            200,
            json={
                "data": [
                    {"id": "gpt-4o-mini"},
                    {"id": "text-embedding-3-small"},
                    {"id": "whisper-1"},
                ]
            },
        ),
    )
    assert [m["id"] for m in await openai.list_models()] == ["gpt-4o-mini"]

    router = mocked(
        OpenRouterProvider,
        lambda _r: httpx.Response(
            200,
            json={
                "data": [
                    {"id": "meta/llama:free", "context_length": 8192},
                    {"id": "openai/gpt-4o", "context_length": 128000},
                    {"id": "img/model", "architecture": {"output_modalities": ["image"]}},
                ]
            },
        ),
    )
    models = await router.list_models()
    assert models == [
        {"id": "meta/llama:free", "free": True, "context_window": 8192},
        {"id": "openai/gpt-4o", "free": False, "context_window": 128000},
    ]


async def test_openrouter_health_reports_the_providers_own_quota_figures() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/key"):
            return httpx.Response(
                200,
                json={
                    "data": {"label": "private", "limit": None, "usage": 0.5, "is_free_tier": True}
                },
            )
        return httpx.Response(200, json={"data": []})

    info = await mocked(OpenRouterProvider, handler).health_check()
    assert info.available
    assert info.quota == {"limit": None, "usage": 0.5, "is_free_tier": True}
    assert "label" not in (info.quota or {})


async def test_health_check_reports_a_rejected_key_without_raising() -> None:
    info = await mocked(GeminiProvider, lambda _r: httpx.Response(401)).health_check()
    assert info.available is False
    assert "rejected the API key" in info.detail


# --- registry --------------------------------------------------------------------


@pytest.fixture
def store(tmp_path) -> SecretStore:
    return SecretStore(tmp_path, backends=[EncryptedFileBackend(tmp_path)])


def plain_settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **overrides)


def test_keys_come_from_the_secret_store_before_the_environment(store: SecretStore) -> None:
    registry = ProviderRegistry(plain_settings(groq_api_key="envkey-envkey-envkey"), store)
    assert registry.key_source("groq") == "environment"
    registry.set_key("groq", KEY)
    assert registry.key_source("groq") == "secret_store"
    assert registry.provider("groq").api_key == KEY
    registry.delete_key("groq")
    assert registry.key_source("groq") == "environment"


def test_described_providers_never_contain_a_key(store: SecretStore) -> None:
    registry = ProviderRegistry(plain_settings(), store)
    for provider_id in PROVIDERS:
        registry.set_key(provider_id, f"{KEY}-{provider_id}")
    dumped = json.dumps([registry.describe(p) for p in PROVIDERS] + [registry.policy()])
    assert KEY not in dumped
    assert all(registry.describe(p)["configured"] for p in PROVIDERS)


@pytest.mark.parametrize(
    "bad", ["short", "has a space in it 0123", "x" * 600, "tab\tin-key-0123456"]
)
def test_malformed_keys_are_refused(store: SecretStore, bad: str) -> None:
    with pytest.raises(BadRequestError) as caught:
        ProviderRegistry(plain_settings(), store).set_key("gemini", bad)
    assert bad not in caught.value.message


def test_unknown_providers_models_and_modes_are_refused(store: SecretStore) -> None:
    registry = ProviderRegistry(plain_settings(), store)
    with pytest.raises(BadRequestError):
        registry.set_key("mystery", KEY)
    with pytest.raises(BadRequestError):
        registry.set_model("gemini", "bad model name with spaces")
    with pytest.raises(BadRequestError):
        registry.set_mode("whatever")
    with pytest.raises(BadRequestError):
        registry.set_fallback(["groq", "mystery"])


def test_provider_instances_are_reused_until_the_key_or_model_changes(store: SecretStore) -> None:
    registry = ProviderRegistry(plain_settings(), store)
    registry.set_key("gemini", KEY)
    first = registry.provider("gemini")
    assert registry.provider("gemini") is first
    registry.set_model("gemini", "gemini-2.5-pro")
    assert registry.provider("gemini").model == "gemini-2.5-pro"
    registry.set_key("gemini", KEY + "-rotated")
    assert registry.provider("gemini").api_key == KEY + "-rotated"


def test_backups_are_only_the_ones_the_user_ticked_and_that_have_keys(store: SecretStore) -> None:
    registry = ProviderRegistry(plain_settings(), store)
    for provider_id in ("gemini", "groq", "openrouter"):
        registry.set_key(provider_id, KEY)
    assert registry.fallback == []
    assert registry.fallback_providers(exclude="gemini") == []
    registry.set_fallback(["openai", "groq", "groq"])
    assert registry.fallback == ["openai", "groq"]
    # OpenAI was ticked but has no key, so only Groq can actually be used.
    assert [p.name for p in registry.fallback_providers(exclude="gemini")] == ["groq"]


def test_environment_configuration_still_selects_a_provider() -> None:
    registry = ProviderRegistry(
        plain_settings(cloud_llm_provider="openai", openai_api_key=KEY, cloud_llm_model="gpt-x")
    )
    assert registry.cloud_provider_id == "openai"
    assert registry.model_for("openai") == "gpt-x"
    cloud = registry.active_cloud()
    assert cloud is not None and cloud.name == "openai"


# --- chain -------------------------------------------------------------------------


def quota() -> ProviderQuotaExhaustedError:
    return ProviderQuotaExhaustedError("used up")


def limited(after: float | None = 1.0) -> ProviderRateLimitedError:
    details = {"retry_after_seconds": after} if after is not None else {}
    return ProviderRateLimitedError("slow down", details=details)


async def no_sleep(_seconds: float) -> None:
    return None


async def test_a_used_up_quota_moves_to_the_next_allowed_stage_and_says_so() -> None:
    events: list[dict[str, Any]] = []
    primary, backup = Fake("gemini", [quota()]), Fake("groq", ["answer"])
    chain = ProviderChain([primary, backup], listener=events.append, sleep=no_sleep)
    result = await chain.generate(MESSAGES)
    assert result.text == "groq:answer"
    assert chain.name == "groq"
    assert [e["reason"] for e in events] == ["quota_exhausted"]
    assert "backup you allowed" in events[0]["message"]


async def test_a_short_rate_limit_is_retried_once_on_the_same_provider() -> None:
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    primary, backup = Fake("groq", [limited(1.5), "second try"]), Fake("local", [], cloud=False)
    chain = ProviderChain([primary, backup], sleep=sleep)
    assert (await chain.generate(MESSAGES)).text == "groq:second try"
    assert waits == [1.5] and backup.calls == 0


async def test_a_long_rate_limit_is_not_waited_out() -> None:
    primary, backup = Fake("groq", [limited(120.0)]), Fake("local", ["here"], cloud=False)
    chain = ProviderChain([primary, backup], sleep=no_sleep)
    assert (await chain.generate(MESSAGES)).text == "local:here"
    assert primary.calls == 1


async def test_a_rejected_key_is_never_retried() -> None:
    primary, backup = Fake("gemini", [ProviderAuthError("bad key")]), Fake("local", [], cloud=False)
    events: list[dict[str, Any]] = []
    chain = ProviderChain([primary, backup], listener=events.append, sleep=no_sleep)
    await chain.generate(MESSAGES)
    assert primary.calls == 1
    assert events[0]["reason"] == "auth"
    assert "runs on this device" in events[0]["message"]


async def test_schema_failures_are_not_provider_failures() -> None:
    primary = Fake("gemini", [LLMInvalidOutputError("bad json")])
    backup = Fake("groq", [])
    with pytest.raises(LLMInvalidOutputError):
        await ProviderChain([primary, backup], sleep=no_sleep).generate(MESSAGES)
    assert backup.calls == 0


async def test_the_last_stage_failing_raises_for_the_agent_to_degrade() -> None:
    chain = ProviderChain(
        [Fake("gemini", [quota()]), Fake("local", [LLMUnavailableError()], cloud=False)]
    )
    with pytest.raises(LLMUnavailableError):
        await chain.generate(MESSAGES)


async def test_a_stream_switches_only_before_any_text_was_sent() -> None:
    before = ProviderChain([Fake("gemini", [quota()]), Fake("groq", [["a", "b"]])], sleep=no_sleep)
    assert [c async for c in before.stream(MESSAGES)] == ["a", "b"]

    after = ProviderChain(
        [Fake("gemini", [["partial", LLMUnavailableError("dropped")]]), Fake("groq", [])],
        sleep=no_sleep,
    )
    received: list[str] = []
    with pytest.raises(LLMUnavailableError):
        async for chunk in after.stream(MESSAGES):
            received.append(chunk)
    assert received == ["partial"]
    assert after.name == "gemini"


# --- routing ------------------------------------------------------------------------


def build_router(
    *,
    cloud_on: bool,
    granted: bool,
    mode: str = "local_first",
    fallback: list[str] | None = None,
    local: LLMProvider | None = None,
) -> tuple[LLMRouter, dict[str, Fake]]:
    settings = plain_settings(cloud_processing_enabled=cloud_on)
    fakes = {p: Fake(p, []) for p in ("gemini", "groq", "openrouter")}
    registry = FakeRegistry(settings, fakes, keys={"gemini", "groq", "openrouter"})
    registry.set_cloud_provider("gemini")
    registry.set_mode(mode)
    registry.set_fallback(fallback or [])
    permissions = PermissionEngine()
    if granted:
        permissions.grant(Scope.CLOUD_INFERENCE)
    router = LLMRouter(settings, permissions, local=local or HeuristicProvider(), registry=registry)
    return router, fakes


async def test_a_saved_key_and_selected_mode_alone_never_send_data() -> None:
    router, fakes = build_router(cloud_on=False, granted=True, mode="selected")
    decision = await router.route(session_id="s")
    assert decision.location is ProcessingLocation.LOCAL
    assert all(f.calls == 0 for f in fakes.values())
    assert router.data_leaves_device() is False


async def test_selected_mode_still_needs_the_cloud_permission() -> None:
    router, _ = build_router(cloud_on=True, granted=False, mode="selected")
    assert (await router.route(session_id="s")).location is ProcessingLocation.LOCAL


async def test_selected_mode_uses_the_chosen_cloud_model_when_allowed() -> None:
    router, _ = build_router(cloud_on=True, granted=True, mode="selected")
    decision = await router.route(session_id="s")
    assert decision.location is ProcessingLocation.CLOUD
    assert isinstance(decision.provider, ProviderChain)
    assert [s.name for s in decision.provider.stages] == ["gemini", "offline-planner"]
    assert "Gemini" in decision.reason


async def test_local_first_keeps_a_healthy_local_model_even_with_cloud_allowed() -> None:
    router, fakes = build_router(cloud_on=True, granted=True)
    assert (await router.route(session_id="s")).location is ProcessingLocation.LOCAL
    assert all(f.calls == 0 for f in fakes.values())


async def test_only_ticked_backups_join_the_chain() -> None:
    router, _ = build_router(cloud_on=True, granted=True, mode="selected", fallback=["openrouter"])
    decision = await router.route(session_id="s")
    assert isinstance(decision.provider, ProviderChain)
    # Groq has a key but was not ticked, so it is never used.
    assert [s.name for s in decision.provider.stages] == ["gemini", "openrouter", "offline-planner"]


async def test_cloud_health_does_not_contact_the_provider_while_cloud_is_off() -> None:
    contacted: list[str] = []

    class Watching(Fake):
        async def health_check(self) -> ModelInfo:
            contacted.append(self.name)
            return await super().health_check()

    router, _ = build_router(cloud_on=False, granted=True)
    router.registry.fakes["gemini"] = Watching("gemini", [])  # type: ignore[attr-defined]
    info = await router.cloud_health()
    assert info is not None and info.available is False
    assert contacted == []
