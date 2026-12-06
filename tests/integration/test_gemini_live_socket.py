"""The Gemini Live client over a real WebSocket, against a local mock server.

The mock speaks Google's wire format on 127.0.0.1; nothing leaves the machine.
"""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from websockets.asyncio.server import ServerConnection, serve

from privia_speech.live import GeminiLiveClient, LiveError

KEY = "testkey-socket-testkey-socket"


class MockLive:
    def __init__(self, *, reject_key: bool = False) -> None:
        self.reject_key = reject_key
        self.received: list[dict[str, Any]] = []
        self.paths: list[str] = []

    async def handler(self, connection: ServerConnection) -> None:
        self.paths.append(connection.request.path if connection.request else "")
        setup = json.loads(await connection.recv())
        self.received.append(setup)
        if self.reject_key:
            await connection.close(1007, "API key not valid. Please pass a valid API key.")
            return
        await connection.send(json.dumps({"setupComplete": {}}))
        async for raw in connection:
            message = json.loads(raw)
            self.received.append(message)
            if "realtimeInput" in message and "audio" in message["realtimeInput"]:
                pcm = base64.b64decode(message["realtimeInput"]["audio"]["data"])
                reply = {
                    "serverContent": {
                        "modelTurn": {
                            "parts": [
                                {
                                    "inlineData": {
                                        "mimeType": "audio/pcm;rate=24000",
                                        "data": base64.b64encode(pcm[::-1]).decode(),
                                    }
                                }
                            ]
                        },
                        "turnComplete": True,
                    }
                }
                await connection.send(json.dumps(reply))


@pytest.fixture
async def mock_live() -> AsyncIterator[tuple[MockLive, str]]:
    mock = MockLive()
    async with serve(mock.handler, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        yield mock, f"ws://127.0.0.1:{port}/live"


async def test_a_round_trip_over_a_real_socket(mock_live: tuple[MockLive, str]) -> None:
    mock, url = mock_live
    client = GeminiLiveClient(KEY, "gemini-3.1-flash-live-preview", url=url)
    await client.connect()
    await client.send_audio(b"\x01\x02\x03\x04")
    kinds = []
    async for event in client.events():
        kinds.append(event.kind)
        if event.kind == "audio":
            assert event.audio == b"\x04\x03\x02\x01"
            assert event.sample_rate == 24_000
        if event.kind == "turn_complete":
            break
    await client.close()
    assert kinds == ["audio", "turn_complete"]
    assert mock.received[0]["setup"]["model"] == "models/gemini-3.1-flash-live-preview"
    assert mock.paths[0] == f"/live?key={KEY}"


async def test_a_rejected_key_closes_with_a_clear_message() -> None:
    mock = MockLive(reject_key=True)
    async with serve(mock.handler, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        client = GeminiLiveClient(KEY, url=f"ws://127.0.0.1:{port}/live")
        with pytest.raises(LiveError) as caught:
            await client.connect()
    assert caught.value.kind == "auth"
    assert KEY not in str(caught.value)


async def test_an_unreachable_server_never_reports_the_key() -> None:
    client = GeminiLiveClient(KEY, url="ws://127.0.0.1:9/live")
    with pytest.raises(LiveError) as caught:
        await client.connect()
    assert caught.value.kind == "network"
    assert KEY not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__context__ is None
