"""Talking to Xtream Codes providers."""
import os
from pathlib import Path
from urllib.parse import quote

import httpx

from . import config


class XtreamError(Exception):
    pass


def norm_base(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if url and not url.startswith(("http://", "https://")):
        url = "http://" + url
    for suffix in ("/player_api.php", "/get.php", "/xmltv.php"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
    return url


def stream_url(provider, stream_id) -> str:
    base = norm_base(provider["base_url"])
    user = quote(provider["username"], safe="")
    pw = quote(provider["password"], safe="")
    ext = provider["stream_ext"] or "ts"
    return f"{base}/live/{user}/{pw}/{stream_id}.{ext}"


def _client(timeout: float = 60) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=True,
        headers={"User-Agent": config.USER_AGENT},
    )


async def _api(client: httpx.AsyncClient, provider, action: str | None = None):
    params = {"username": provider["username"], "password": provider["password"]}
    if action:
        params["action"] = action
    url = f"{norm_base(provider['base_url'])}/player_api.php"
    try:
        resp = await client.get(url, params=params)
    except httpx.HTTPError as exc:
        raise XtreamError(f"Could not reach provider: {exc.__class__.__name__}: {exc}") from exc
    if resp.status_code != 200:
        raise XtreamError(f"Provider answered HTTP {resp.status_code}")
    try:
        return resp.json()
    except ValueError as exc:
        raise XtreamError("Provider did not answer with JSON (check the server URL)") from exc


async def test_login(provider) -> dict:
    """Returns account info (status, expiry, connections) or raises XtreamError."""
    async with _client(30) as client:
        data = await _api(client, provider)
    info = (data or {}).get("user_info") if isinstance(data, dict) else None
    if not info:
        raise XtreamError("Login failed (no account info returned)")
    if str(info.get("auth", "1")) == "0":
        raise XtreamError("Login failed: wrong username or password")
    return {
        "status": info.get("status"),
        "exp_date": info.get("exp_date"),
        "max_connections": info.get("max_connections"),
        "active_cons": info.get("active_cons"),
    }


async def fetch_live(provider) -> tuple[list[dict], list[dict]]:
    """Returns (categories, streams) for live TV, in the provider's own order."""
    async with _client(120) as client:
        cats = await _api(client, provider, "get_live_categories")
        streams = await _api(client, provider, "get_live_streams")
    if not isinstance(cats, list) or not isinstance(streams, list):
        raise XtreamError("Unexpected answer from provider (wrong username or password?)")
    return cats, streams


async def download_epg(provider, dest: Path) -> int:
    """Downloads the provider's XMLTV guide to dest. Returns bytes written."""
    url = f"{norm_base(provider['base_url'])}/xmltv.php"
    params = {"username": provider["username"], "password": provider["password"]}
    tmp = dest.with_suffix(dest.suffix + ".part")
    written = 0
    try:
        async with _client(600) as client:
            async with client.stream("GET", url, params=params) as resp:
                if resp.status_code != 200:
                    raise XtreamError(f"EPG download answered HTTP {resp.status_code}")
                with open(tmp, "wb") as fh:
                    async for chunk in resp.aiter_bytes(1 << 16):
                        fh.write(chunk)
                        written += len(chunk)
    except httpx.HTTPError as exc:
        tmp.unlink(missing_ok=True)
        raise XtreamError(f"EPG download failed: {exc.__class__.__name__}: {exc}") from exc
    if written < 100:
        tmp.unlink(missing_ok=True)
        raise XtreamError("EPG download was empty")
    os.replace(tmp, dest)
    return written
