import asyncio
import contextlib
import json
import time
import uuid
from typing import Any

import httpx
from websockets.asyncio.client import connect
from websockets.extensions.permessage_deflate import ClientPerMessageDeflateFactory

LOGIN_URL = "https://auth.trade.avalonbroker.com/api/v2/login"
SOCKET_URL = "wss://ws.trade.avalonbroker.com/echo/websocket"
USER_AGENT = "io.avalonbroker%2F8.67.4%283499%29%28Android+windows_x86_64%2FSubsystem+for+Android%28TM%29%2F13%2F161%29%7D"


class AvalonError(Exception):
    pass


class AvalonClient:
    def __init__(self, identifier: str, password: str, timeout: float = 20,
                 login_token: str | None = None, turnstile_token: str | None = None,
                 cookie_metadata: str = "platform=191; platform_version=8.67.4; device_locale=pt_PT; lang=pt_PT"):
        self.identifier = identifier
        self.password = password
        self.timeout = timeout
        self.login_token = login_token or None
        self.turnstile_token = turnstile_token or None
        self.cookie_metadata = cookie_metadata
        self.socket = None
        self.reader = None
        self.pending: dict[str, asyncio.Future] = {}
        self.listeners: set[asyncio.Queue] = set()
        self.server_time_ms: int | None = None
        self.time_received_monotonic: float | None = None
        self.connect_lock = asyncio.Lock()
        self.send_lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self.socket is not None and self.reader is not None and not self.reader.done()

    def estimated_server_time_ms(self) -> int | None:
        if self.server_time_ms is None or self.time_received_monotonic is None:
            return None
        return self.server_time_ms + int((time.monotonic() - self.time_received_monotonic) * 1000)

    async def connect(self) -> None:
        async with self.connect_lock:
            if self.connected:
                return
            if not self.identifier or not self.password:
                raise AvalonError("Configure AVALON_IDENTIFIER and AVALON_PASSWORD in .env")
            payload = {"identifier": self.identifier, "password": self.password,
                       "token": self.login_token, "turnstile_token": self.turnstile_token}
            try:
                trace_id = uuid.uuid4().hex
                async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as http:
                    response = await http.post(LOGIN_URL, json=payload, headers={
                        "Accept": "application/json, */*", "User-Agent": USER_AGENT,
                        "Content-Type": "application/json; charset=utf-8",
                        "Connection": "Keep-Alive", "Accept-Encoding": "gzip",
                        "sentry-trace": f"{trace_id}-{uuid.uuid4().hex[:16]}",
                        "baggage": "sentry-environment=production,"
                                   "sentry-public_key=629586f8b2189214a0c9a4e5d2cf181e,"
                                   "sentry-release=io.avalonbroker%408.67.4%2B3499,"
                                   f"sentry-trace_id={trace_id}",
                        "Cookie": self.cookie_metadata})
                    response.raise_for_status()
                    result = response.json()
                if not isinstance(result, dict) or result.get("code") != "success" or not result.get("ssid"):
                    raise AvalonError("Login was rejected or requires additional verification")
                ssid = result["ssid"]
                ws = await connect(SOCKET_URL, additional_headers={
                    "User-Agent": "okhttp/4.12.0", "Accept-Encoding": "gzip",
                    "Cookie": f"{self.cookie_metadata}; ssid={ssid}"},
                    extensions=[ClientPerMessageDeflateFactory(client_max_window_bits=None)],
                    open_timeout=self.timeout, max_size=16 * 1024 * 1024)
                request_id = str(uuid.uuid4())
                await ws.send(json.dumps({"name": "authenticate", "request_id": request_id,
                                          "msg": {"ssid": ssid, "protocol": 3,
                                                  "client_session_id": str(uuid.uuid4())}}))
                async with asyncio.timeout(self.timeout):
                    while True:
                        packet = json.loads(await ws.recv())
                        self._track_time(packet)
                        if packet.get("request_id") == request_id and packet.get("name") == "authenticated":
                            if packet.get("msg") is not True:
                                raise AvalonError("WebSocket authentication rejected")
                            break
                self.socket = ws
                self.reader = asyncio.create_task(self._read_loop(ws))
            except AvalonError:
                if 'ws' in locals():
                    await ws.close()
                raise
            except Exception as exc:
                if 'ws' in locals():
                    await ws.close()
                raise AvalonError(f"Connection failed ({type(exc).__name__})") from exc

    def _track_time(self, packet: dict[str, Any]) -> None:
        value = packet.get("msg")
        if packet.get("name") == "timeSync" and isinstance(value, (int, float)):
            self.server_time_ms = int(value)
            self.time_received_monotonic = time.monotonic()

    async def _read_loop(self, ws: Any) -> None:
        try:
            async for raw in ws:
                try:
                    packet = json.loads(raw)
                    if not isinstance(packet, dict):
                        continue
                except (ValueError, TypeError):
                    continue
                self._track_time(packet)
                pending = self.pending.get(packet.get("request_id"))
                if pending is not None and not pending.done():
                    pending.set_result(packet)
                for queue in tuple(self.listeners):
                    if queue.full():
                        with contextlib.suppress(asyncio.QueueEmpty):
                            queue.get_nowait()
                    queue.put_nowait(packet)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            if self.socket is ws:
                self.socket = None
            for future in list(self.pending.values()):
                if not future.done():
                    future.set_exception(AvalonError("WebSocket disconnected"))

    async def close(self) -> None:
        ws, reader = self.socket, self.reader
        self.socket = None
        self.reader = None
        self.server_time_ms = None
        self.time_received_monotonic = None
        if ws is not None:
            await ws.close()
        if reader is not None:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader

    async def send(self, packet: dict[str, Any], wait: bool = True) -> dict[str, Any]:
        if not self.connected:
            raise AvalonError("Not connected; call POST /session/connect")
        request_id = str(uuid.uuid4()) if wait else None
        packet = dict(packet)
        packet["local_time"] = int(time.time() * 1000)
        if request_id:
            packet["request_id"] = request_id
        future = asyncio.get_running_loop().create_future() if wait else None
        if future is not None:
            self.pending[request_id] = future
        try:
            async with self.send_lock:
                if not self.connected:
                    raise AvalonError("WebSocket disconnected")
                await self.socket.send(json.dumps(packet, ensure_ascii=False, separators=(",", ":")))
            if future is None:
                return {"sent": True}
            try:
                return await asyncio.wait_for(future, timeout=self.timeout)
            except asyncio.TimeoutError as exc:
                raise AvalonError("Response timed out; the request outcome is unknown") from exc
        finally:
            if request_id:
                self.pending.pop(request_id, None)

    async def command(self, name: str, version: str, body: dict | None = None) -> dict:
        return await self.send({"name": "sendMessage", "msg": {
            "name": name, "version": version, "body": body if body is not None else {}}})

    async def subscription(self, name: str, version: str, filters: dict | None = None,
                           microservice: str | None = None, unsubscribe: bool = False) -> dict:
        msg: dict[str, Any] = {"name": name, "version": version}
        if filters is not None:
            msg["params"] = {"routingFilters": filters}
        if microservice is not None:
            msg["microserviceName"] = microservice
        return await self.send({"name": "unsubscribeMessage" if unsubscribe else "subscribeMessage",
                                "msg": msg}, wait=False)
