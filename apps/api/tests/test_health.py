import asyncio

import httpx2

from app.api.routes.health import get_health
from app.main import app


async def test_health_handler_returns_ok() -> None:
    assert await get_health() == {"status": "ok"}


async def test_health_endpoint_returns_ok_over_http() -> None:
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await asyncio.wait_for(client.get("/api/v1/health"), timeout=5)

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_route_is_in_openapi() -> None:
    operation = app.openapi()["paths"]["/api/v1/health"]["get"]

    assert operation["operationId"] == "getHealth"
    assert "200" in operation["responses"]
