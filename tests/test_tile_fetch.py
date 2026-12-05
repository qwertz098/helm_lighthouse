"""Tile pictures: redirects stay on the device unless HELM_TILE_REDIRECTS_ANY_HOST is set."""
import asyncio

import httpx

from app.routers import dashboard

ROUTES = {
    "http://device/": (301, {"location": "https://device/ui/"}),
    "https://device/ui/": (200, b"page"),
    "http://device/away": (302, {"location": "http://other-host/secret"}),
    "http://other-host/secret": (200, b"secret"),
    "http://device/loop": (302, {"location": "/loop"}),
    "http://device/js": (302, {"location": "javascript:alert(1)"}),
}


def _handler(request: httpx.Request) -> httpx.Response:
    status, value = ROUTES.get(str(request.url), (404, b""))
    if isinstance(value, dict):
        return httpx.Response(status, headers=value)
    return httpx.Response(status, content=value)


def _get(url: str):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler), follow_redirects=False) as c:
            return await dashboard._get(c, url, 1024)
    return asyncio.run(run())


def test_redirect_on_same_host_is_followed(monkeypatch):
    monkeypatch.delenv("HELM_TILE_REDIRECTS_ANY_HOST", raising=False)
    assert _get("http://device/") == (b"page", "https://device/ui/")


def test_redirect_to_other_host_is_refused_by_default(monkeypatch):
    monkeypatch.delenv("HELM_TILE_REDIRECTS_ANY_HOST", raising=False)
    assert _get("http://device/away") is None


def test_redirect_to_other_host_with_option(monkeypatch):
    monkeypatch.setenv("HELM_TILE_REDIRECTS_ANY_HOST", "1")
    assert _get("http://device/away") == (b"secret", "http://other-host/secret")


def test_redirect_loop_and_odd_schemes_end(monkeypatch):
    monkeypatch.setenv("HELM_TILE_REDIRECTS_ANY_HOST", "1")
    assert _get("http://device/loop") is None
    assert _get("http://device/js") is None
