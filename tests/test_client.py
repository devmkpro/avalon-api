import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from avalon.client import AvalonClient, AvalonError
from avalon import main


class FakeSocket:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.sent = []
        self.closed = False

    async def send(self, raw):
        packet = json.loads(raw)
        self.sent.append(packet)
        if packet["name"] == "authenticate":
            await self.incoming.put(json.dumps({"name": "timeSync", "msg": 1800000000000}))
            await self.incoming.put(json.dumps({"name": "authenticated", "msg": True, "request_id": packet["request_id"]}))
        elif packet["name"] == "sendMessage":
            await self.incoming.put(json.dumps({"name": "reply", "status": 2000, "request_id": packet["request_id"], "msg": packet["msg"]["body"]}))

    async def recv(self):
        return await self.incoming.get()

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.recv()

    async def close(self):
        self.closed = True


def test_login_headers_authentication_and_correlated_commands(monkeypatch):
    async def scenario():
        socket = FakeSocket()
        observed = {}

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {"code": "success", "ssid": "fresh-ssid"}

        class FakeHttp:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def post(self, url, **kwargs):
                observed["url"] = url
                observed.update(kwargs)
                return Response()

        async def fake_connect(url, **kwargs):
            observed["ws"] = (url, kwargs)
            return socket

        monkeypatch.setattr("avalon.client.httpx.AsyncClient", FakeHttp)
        monkeypatch.setattr("avalon.client.connect", fake_connect)
        client = AvalonClient("example", "secret", cookie_metadata="platform=191; lang=pt_PT")
        await client.connect()
        assert client.connected
        assert observed["json"] == {"identifier": "example", "password": "secret", "token": None, "turnstile_token": None}
        headers = observed["headers"]
        assert headers["Content-Type"] == "application/json; charset=utf-8"
        assert headers["Accept-Encoding"] == "gzip"
        assert headers["Cookie"] == "platform=191; lang=pt_PT"
        assert headers["sentry-trace"].split("-")[0] in headers["baggage"]
        ws_headers = observed["ws"][1]["additional_headers"]
        assert ws_headers["User-Agent"] == "okhttp/4.12.0"
        assert ws_headers["Cookie"].endswith("; ssid=fresh-ssid")
        assert socket.sent[0]["msg"]["protocol"] == 3
        assert socket.sent[0]["msg"]["ssid"] == "fresh-ssid"
        a, b = await asyncio.gather(client.command("a", "1.0", {"a": 1}), client.command("b", "2.0", {"b": 2}))
        assert a["msg"] == {"a": 1} and b["msg"] == {"b": 2}
        assert client.estimated_server_time_ms() >= 1800000000000
        await client.close()
        assert socket.closed and not client.connected

    asyncio.run(scenario())


def test_disconnected_requests_fail():
    async def scenario():
        client = AvalonClient("x", "y")
        with pytest.raises(AvalonError, match="Not connected"):
            await client.command("get-profile", "1.0")
    asyncio.run(scenario())


def test_api_constructs_observed_payloads(monkeypatch):
    calls = []

    async def command(name, version, body=None):
        calls.append((name, version, body))
        return {"name": "response", "status": 2000}

    monkeypatch.setattr(main.client, "command", command)
    with TestClient(main.app) as api:
        assert api.get("/balances").status_code == 200
        assert calls[-1] == ("get-available-balances", "1.0", {"types_ids": [1, 4, 2], "tournaments_statuses_ids": [2, 3]})
        data = {"active_id": 84, "direction": "put", "expired": 1795784847, "expiration_size": 5,
                "price": 1, "profit_percent": 87, "user_balance_id": 1}
        assert api.post("/options/blitz", json=data).status_code == 200
        assert calls[-1] == ("open-option", "2.0", {**data, "option_type_id": 12})
        assert api.post("/options/blitz", json={**data, "direction": "unknown"}).status_code == 422
        assert api.post("/candles", json={"active_id": 84, "size": 5}).status_code == 422
        assert api.post("/candles", json={"active_id": 84, "size": 5, "to": 123, "count": 1}).status_code == 200
        assert calls[-1][0:2] == ("get-candles", "2.0")
