"""AI Model Hub through the HTTP API.

Provider traffic is served by ``httpx.MockTransport``; no real key or network.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from privia_llm.providers.cloud import _CloudProvider

pytestmark = pytest.mark.e2e

KEY = "testkey-gemini-testkey-gemini"


def grant(client: Any, scope: str) -> None:
    response = client.post("/api/v1/permissions", json={"scope": scope, "grant": True})
    assert response.status_code == 200, response.text


@pytest.fixture
def fake_providers(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    """Route every cloud provider's HTTP calls to a scripted transport."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path.endswith("/models"):
            return httpx.Response(
                200,
                json={"data": [{"id": "models/gemini-2.5-flash"}, {"id": "models/gemini-2.5-pro"}]},
            )
        if path.endswith("/chat/completions"):
            return httpx.Response(
                200,
                json={
                    "model": "gemini-2.5-flash",
                    "choices": [{"message": {"content": "From the cloud."}}],
                },
            )
        return httpx.Response(404)

    def client(self: _CloudProvider) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                headers=self._headers(),
                transport=httpx.MockTransport(handler),
            )
        return self._client

    monkeypatch.setattr(_CloudProvider, "_get_client", client)
    return seen


def test_the_hub_lists_providers_without_contacting_them(api_client, fake_providers) -> None:
    state = api_client.get("/api/v1/models/providers").json()
    ids = [p["id"] for p in state["providers"]]
    assert ids == ["gemini", "groq", "openrouter", "openai", "anthropic"]
    assert all(p["configured"] is False for p in state["providers"])
    assert state["routing"] == {"mode": "local_first", "cloud_provider": None, "fallback": []}
    assert state["cloud_enabled"] is False and state["data_leaving_device"] is False
    gemini = state["providers"][0]
    assert "human reviewers" in gemini["privacy_note"]
    assert fake_providers == []


def test_a_saved_key_is_never_returned_logged_or_stored_in_plain_text(
    api_client, fake_providers, settings
) -> None:
    saved = api_client.put("/api/v1/models/providers/gemini/key", json={"api_key": KEY})
    assert saved.status_code == 200, saved.text
    assert KEY not in saved.text
    gemini = next(p for p in saved.json()["providers"] if p["id"] == "gemini")
    assert gemini["configured"] is True and gemini["key_source"] == "secret_store"
    # The first key saved selects that provider, but sends nothing yet.
    assert saved.json()["routing"]["cloud_provider"] == "gemini"
    assert saved.json()["cloud_enabled"] is False
    assert fake_providers == []

    for path in ("/api/v1/models/providers", "/api/v1/status", "/api/v1/privacy", "/api/v1/audit"):
        assert KEY not in api_client.get(path).text, path
    exported = api_client.get("/api/v1/privacy/export")
    assert KEY not in exported.text

    # Not in the database file, not in any log, not in plain text on disk.
    data_dir = Path(settings.data_dir)
    for file in [*data_dir.rglob("*"), Path(str(settings.database_path))]:
        if file.is_file():
            assert KEY.encode() not in file.read_bytes(), file


def test_malformed_keys_are_refused_without_echoing_them(api_client) -> None:
    bad = "not a key with spaces"
    response = api_client.put("/api/v1/models/providers/groq/key", json={"api_key": bad})
    assert response.status_code == 400
    assert bad not in response.text
    unknown = api_client.put("/api/v1/models/providers/mystery/key", json={"api_key": KEY})
    assert unknown.status_code == 400
    assert KEY not in unknown.text


def test_testing_a_key_lists_models_and_fixes_an_unavailable_choice(
    api_client, fake_providers
) -> None:
    api_client.put("/api/v1/models/providers/gemini/key", json={"api_key": KEY})
    api_client.put("/api/v1/models/providers/gemini/model", json={"model": "gemini-0-retired"})
    result = api_client.post("/api/v1/models/providers/gemini/test").json()
    assert [m["id"] for m in result["models"]] == ["gemini-2.5-flash", "gemini-2.5-pro"]
    assert result["health"]["available"] is True
    assert result["provider"]["model"] == "gemini-2.5-flash"
    assert "gemini-0-retired" in result["health"]["detail"]
    # Only model listing was sent: no conversation, and the key only as auth.
    assert {r.url.path.rsplit("/", 1)[-1] for r in fake_providers} == {"models"}
    assert all(r.headers["authorization"] == f"Bearer {KEY}" for r in fake_providers)
    assert KEY not in json.dumps(result)


def test_switching_to_a_cloud_model_does_not_turn_cloud_on(api_client, fake_providers) -> None:
    refused = api_client.put("/api/v1/models/active", json={"provider": "groq", "model": "x"})
    assert refused.status_code == 400

    api_client.put("/api/v1/models/providers/gemini/key", json={"api_key": KEY})
    state = api_client.put(
        "/api/v1/models/active", json={"provider": "gemini", "model": "gemini-2.5-pro"}
    ).json()
    assert state["routing"]["mode"] == "selected"
    assert state["cloud_enabled"] is False and state["data_leaving_device"] is False

    reply = api_client.post("/api/v1/chat", json={"message": "hi"})
    assert reply.status_code == 200, reply.text
    assert reply.json()["processing_location"] == "local"
    assert fake_providers == []


def test_cloud_answers_only_after_the_switch_and_the_permission(api_client, fake_providers) -> None:
    assert api_client.post("/api/v1/privacy", json={"cloud_processing": True}).status_code == 400

    api_client.put("/api/v1/models/providers/gemini/key", json={"api_key": KEY})
    api_client.put(
        "/api/v1/models/active", json={"provider": "gemini", "model": "gemini-2.5-flash"}
    )
    assert api_client.post("/api/v1/privacy", json={"cloud_processing": True}).status_code == 200

    without_permission = api_client.post("/api/v1/chat", json={"message": "hi"}).json()
    assert without_permission["processing_location"] == "local"
    assert fake_providers == []

    grant(api_client, "cloud:inference")
    with_permission = api_client.post("/api/v1/chat", json={"message": "hi"}).json()
    assert with_permission["processing_location"] == "cloud"
    assert with_permission["model_used"] == "gemini:gemini-2.5-flash"
    assert any(r.url.path.endswith("/chat/completions") for r in fake_providers)

    actions = [e["action"] for e in api_client.get("/api/v1/audit").json()["events"]]
    assert "cloud.request" in actions


def test_backups_are_an_explicit_ordered_opt_in(api_client) -> None:
    assert (
        api_client.put("/api/v1/models/routing", json={"fallback": ["mystery"]}).status_code == 400
    )
    assert api_client.put("/api/v1/models/routing", json={"mode": "always"}).status_code == 400
    state = api_client.put(
        "/api/v1/models/routing", json={"fallback": ["groq", "openrouter"], "mode": "local_first"}
    ).json()
    assert state["routing"]["fallback"] == ["groq", "openrouter"]
    refused = api_client.put("/api/v1/models/routing", json={"cloud_provider": "openai"})
    assert refused.status_code == 400


def test_removing_a_key(api_client) -> None:
    api_client.put("/api/v1/models/providers/groq/key", json={"api_key": KEY})
    state = api_client.delete("/api/v1/models/providers/groq/key").json()
    groq = next(p for p in state["providers"] if p["id"] == "groq")
    assert groq["configured"] is False
