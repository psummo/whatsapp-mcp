"""Ponte HTTP verso l'add-on WhatsApp MCP.

Espone /api/whatsapp_mcp/mcp (e /health) su Home Assistant, cosi' raggiungibili
dall'indirizzo Nabu Casa, e inoltra le richieste all'add-on dentro la rete
interna. L'autenticazione e' quella dell'add-on (mcp_token), non quella di HA.
"""

from __future__ import annotations

import logging

import aiohttp
import voluptuous as vol
from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

DOMAIN = "whatsapp_mcp_proxy"
_LOGGER = logging.getLogger(__name__)

CONF_TARGET = "target"
CONFIG_SCHEMA = vol.Schema(
    {DOMAIN: vol.Schema({vol.Required(CONF_TARGET): cv.url})},
    extra=vol.ALLOW_EXTRA,
)

_FORWARD_REQUEST_HEADERS = ("authorization", "content-type", "accept", "mcp-session-id")
_FORWARD_RESPONSE_HEADERS = ("content-type", "mcp-session-id", "cache-control")
_MAX_BODY = 1_000_000
_TIMEOUT = aiohttp.ClientTimeout(total=120)


class _ProxyView(HomeAssistantView):
    requires_auth = False
    cors_allowed = False

    def __init__(self, target: str, name: str, url: str, upstream: str) -> None:
        self.name = name
        self.url = url
        self._target = target.rstrip("/")
        self._upstream = upstream

    async def _forward(self, request: web.Request) -> web.StreamResponse:
        if request.method == "GET" and self._upstream == "/mcp":
            # Niente canale di ascolto (SSE): il server e' senza stato e risponde ai POST.
            return web.Response(status=405, headers={"Allow": "POST"}, text="usa POST")
        hass: HomeAssistant = request.app["hass"]
        session = async_get_clientsession(hass)
        headers = {
            k: v for k, v in request.headers.items() if k.lower() in _FORWARD_REQUEST_HEADERS
        }
        body = await request.read() if request.can_read_body else None
        if body is not None and len(body) > _MAX_BODY:
            return web.Response(status=413, text="payload troppo grande")
        try:
            async with session.request(
                request.method,
                f"{self._target}{self._upstream}",
                params=request.query,
                headers=headers,
                data=body,
                timeout=_TIMEOUT,
            ) as resp:
                payload = await resp.read()
                out = {
                    k: v for k, v in resp.headers.items() if k.lower() in _FORWARD_RESPONSE_HEADERS
                }
                return web.Response(status=resp.status, body=payload, headers=out)
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.warning("Add-on WhatsApp MCP non raggiungibile: %s", err)
            return web.Response(status=502, text="add-on WhatsApp MCP non raggiungibile")

    get = post = delete = _forward


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    target = config[DOMAIN][CONF_TARGET]
    hass.http.register_view(
        _ProxyView(target, "api:whatsapp_mcp:mcp", "/api/whatsapp_mcp/mcp", "/mcp")
    )
    hass.http.register_view(
        _ProxyView(target, "api:whatsapp_mcp:health", "/api/whatsapp_mcp/health", "/health")
    )
    _LOGGER.info("WhatsApp MCP proxy attivo verso %s", target)
    return True
