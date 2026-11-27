import asyncio
import os
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from .client import AvalonClient, AvalonError

load_dotenv(Path(__file__).resolve().parent.parent / ".env", interpolate=False)

client = AvalonClient(
    os.getenv("AVALON_IDENTIFIER", ""), os.getenv("AVALON_PASSWORD", ""),
    timeout=float(os.getenv("AVALON_TIMEOUT", "20")),
    login_token=os.getenv("AVALON_LOGIN_TOKEN"),
    turnstile_token=os.getenv("AVALON_TURNSTILE_TOKEN"),
    cookie_metadata=os.getenv("AVALON_COOKIE_METADATA", "platform=191; platform_version=8.67.4; device_locale=pt_PT; lang=pt_PT"),
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if os.getenv("AVALON_AUTO_CONNECT", "false").lower() == "true":
        await client.connect()
    yield
    await client.close()


app = FastAPI(title="Avalon API", version="1.0.0", lifespan=lifespan)


@app.exception_handler(AvalonError)
async def avalon_error_handler(request, exc):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=503, content={"detail": str(exc)})


async def command(name: str, version: str, body: dict | None = None):
    return await client.command(name, version, body)


class RawCommand(BaseModel):
    name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    body: dict[str, Any] = Field(default_factory=dict)


class Subscription(BaseModel):
    name: str = Field(min_length=1)
    version: str = Field(default="1.0", min_length=1)
    filters: dict[str, Any] | None = None
    microservice: str | None = None


class CandlesRequest(BaseModel):
    active_id: int = Field(gt=0)
    size: int = Field(gt=0)
    to: int | None = Field(default=None, gt=0)
    from_id: int | None = Field(default=None, ge=0)
    to_id: int | None = Field(default=None, ge=0)
    count: int | None = Field(default=None, gt=0)
    format: Literal["compact_json"] = "compact_json"
    split_normalization: bool = True


class PortfolioRequest(BaseModel):
    user_balance_id: int = Field(gt=0)
    instrument_types: list[str] = Field(default_factory=lambda: ["blitz-option", "digital-option", "marginal-forex", "marginal-cfd"])
    limit: int = Field(default=100, gt=0)
    offset: int = Field(default=0, ge=0)


class OrdersRequest(BaseModel):
    user_balance_id: int = Field(gt=0)
    instrument_types: list[str] = Field(default_factory=lambda: ["blitz-option", "digital-option", "marginal-forex", "marginal-cfd"])
    kind: str = "deferred"


class OpenOption(BaseModel):
    active_id: int = Field(gt=0)
    user_balance_id: int = Field(gt=0)
    direction: Literal["call", "put"]
    expired: int = Field(gt=0, description="Server-side Unix expiry timestamp in seconds")
    expiration_size: int = Field(gt=0, description="Duration in seconds; observed: 5 and 10")
    price: float = Field(gt=0, allow_inf_nan=False)
    profit_percent: int = Field(ge=0)
    option_type_id: Literal[12] = 12


class WatchPositions(BaseModel):
    ids: list[str]


@app.get("/health")
async def health():
    return {"connected": client.connected, "server_time_ms": client.estimated_server_time_ms()}


@app.post("/session/connect")
async def session_connect():
    await client.connect()
    return {"connected": client.connected, "server_time_ms": client.estimated_server_time_ms()}


@app.post("/session/disconnect")
async def session_disconnect():
    await client.close()
    return {"connected": False}


@app.get("/profile")
async def profile():
    return await command("get-profile", "1.0")


@app.get("/balances")
async def balances():
    return await command("get-available-balances", "1.0", {"types_ids": [1, 4, 2], "tournaments_statuses_ids": [2, 3]})


@app.get("/assets")
async def assets():
    return await command("get-initialization-data", "4.0")


@app.get("/assets/top")
async def top_assets(instrument_type: str, region_id: int):
    return await command("get-top-assets", "3.0", {"instrument_type": instrument_type, "region_id": region_id})


@app.get("/assets/{active_id}/mood")
async def mood(active_id: int, instrument: str = "blitz-option"):
    return await command("get-traders-mood", "1.0", {"asset_id": active_id, "instrument": instrument})


@app.get("/trading-params")
async def trading_params(instrument_type: str):
    return await command("get-trading-group-params", "2.0", {"instrument_type": instrument_type})


@app.get("/digital/assets")
async def digital_assets():
    return await command("digital-option-instruments.get-underlying-list", "3.0", {"type": "digital-option", "filter_suspended": False})


@app.get("/digital/instruments/{asset_id}")
async def digital_instruments(asset_id: int):
    return await command("digital-option-instruments.get-instruments", "3.0", {"asset_id": asset_id, "instrument_type": "digital-option"})


@app.get("/candles/first/{active_id}")
async def first_candles(active_id: int):
    return await command("get-first-candles", "1.0", {"active_id": active_id, "split_normalization": True})


@app.post("/candles")
async def candles(data: CandlesRequest):
    if data.to is None and (data.from_id is None or data.to_id is None):
        raise HTTPException(422, "Provide 'to' or both 'from_id' and 'to_id'")
    return await command("get-candles", "2.0", data.model_dump(exclude_none=True))


@app.post("/positions")
async def positions(data: PortfolioRequest):
    return await command("get-positions", "4.0", data.model_dump())


@app.post("/history")
async def history(data: PortfolioRequest):
    return await command("get-history-positions", "2.0", data.model_dump())


@app.post("/orders")
async def orders(data: OrdersRequest):
    return await command("portfolio.get-orders", "2.0", data.model_dump())


@app.post("/positions/watch")
async def watch_positions(data: WatchPositions):
    return await command("subscribe-positions", "1.0", data.model_dump())


@app.post("/options/blitz")
async def open_option(data: OpenOption):
    return await command("open-option", "2.0", data.model_dump())


@app.post("/commands")
async def raw_command(data: RawCommand):
    return await command(data.name, data.version, data.body)


@app.post("/subscriptions")
async def subscribe(data: Subscription):
    return await client.subscription(data.name, data.version, data.filters, data.microservice)


@app.post("/subscriptions/cancel")
async def unsubscribe(data: Subscription):
    return await client.subscription(data.name, data.version, data.filters, data.microservice, unsubscribe=True)


@app.websocket("/events")
async def events(websocket: WebSocket):
    await websocket.accept()
    queue: asyncio.Queue = asyncio.Queue(maxsize=500)
    client.listeners.add(queue)
    receiver = asyncio.create_task(websocket.receive())
    try:
        while True:
            item = asyncio.create_task(queue.get())
            done, _ = await asyncio.wait([item, receiver], return_when=asyncio.FIRST_COMPLETED)
            if receiver in done:
                message = receiver.result()
                if message["type"] == "websocket.disconnect":
                    item.cancel()
                    with suppress(asyncio.CancelledError):
                        await item
                    break
                receiver = asyncio.create_task(websocket.receive())
            if item in done:
                await websocket.send_json(item.result())
            else:
                item.cancel()
                with suppress(asyncio.CancelledError):
                    await item
    except WebSocketDisconnect:
        pass
    finally:
        client.listeners.discard(queue)
        receiver.cancel()
        with suppress(asyncio.CancelledError):
            await receiver
