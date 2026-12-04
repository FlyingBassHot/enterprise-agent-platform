"""Read a public web page as clean text.

Unlike platform_http_request (allowlist-first), this tool is for public web
research. It still blocks loopback/private/link-local targets, revalidates every
redirect, and caps response size and text length.
"""

from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from lxml import html as lxml_html

from app.core.config import get_settings
from app.core.contracts import ToolContext
from app.core.exceptions import ToolError
from app.modules.tool.builtin.http import _charset, _host_allowed, _resolve_addresses

_MAX_REDIRECTS = 3
DEFAULT_HEADERS = {
    "accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
    "user-agent": "enterprise-agent-platform/0.1 (+platform_web_fetch)",
}
_DROP_TAGS = ("script", "style", "noscript", "svg", "template", "iframe")


def build_client(timeout_seconds: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout_seconds),
        follow_redirects=False,
    )


async def _validate_url(url: str) -> str:
    settings = get_settings()
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        raise ToolError("Only http and https URLs are allowed")
    host = (parts.hostname or "").lower()
    if not host:
        raise ToolError("URL must include a host")
    if parts.username or parts.password:
        raise ToolError("URL credentials are not allowed")
    allowlist = list(settings.web_fetch_allowed_hosts)
    if allowlist and not _host_allowed(host, allowlist):
        raise ToolError(f"Host '{host}' is not in APP_WEB_FETCH_ALLOWED_HOSTS")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        addresses = await _resolve_addresses(host, port)
    except OSError as exc:
        raise ToolError(f"Could not resolve host '{host}': {exc}") from exc
    benchmark = ipaddress.ip_network("198.18.0.0/15")
    blocked = sorted(
        {
            str(address)
            for address in addresses
            if not address.is_global
            and not (
                settings.web_fetch_allow_benchmark_ips
                and address in benchmark
            )
        }
    )
    if blocked:
        raise ToolError(f"Refusing non-public address(es) for '{host}': {', '.join(blocked)}")
    return url


def _extract_html(raw: str, base_url: str) -> tuple[str, str, list[str]]:
    document = lxml_html.fromstring(raw)
    for node in document.xpath("//" + "|//".join(_DROP_TAGS)):
        node.drop_tree()
    title = " ".join((document.findtext(".//title") or "").split())
    candidates = document.xpath("//main") or document.xpath("//article")
    root = candidates[0] if candidates else document.body
    text = " ".join(root.text_content().split()) if root is not None else ""
    links: list[str] = []
    for href in document.xpath("//a/@href"):
        absolute = urljoin(base_url, href.strip())
        if absolute.startswith(("http://", "https://")) and absolute not in links:
            links.append(absolute)
        if len(links) >= 20:
            break
    return title, text, links


async def web_fetch_tool(arguments: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    settings = get_settings()
    url = str(arguments.get("url") or "").strip()
    if not url:
        raise ToolError("url is required")
    max_chars = int(arguments.get("max_chars") or settings.web_fetch_max_chars)
    max_chars = max(500, min(30000, max_chars))
    byte_limit = max(1, int(settings.web_fetch_max_kb)) * 1024
    timeout = float(settings.web_fetch_timeout_seconds)

    current = url
    final_url = url
    content_type = ""
    payload = bytearray()
    truncated = False
    for _ in range(_MAX_REDIRECTS + 1):
        current = await _validate_url(current)
        async with build_client(timeout) as client:
            async with client.stream("GET", current, headers=DEFAULT_HEADERS) as response:
                content_type = response.headers.get("content-type", "")
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if not location:
                        raise ToolError("Redirect response had no Location header")
                    current = urljoin(current, location)
                    continue
                if response.status_code >= 400:
                    raise ToolError(
                        f"Web page returned {response.status_code}: {current}"
                    )
                async for chunk in response.aiter_bytes():
                    room = byte_limit - len(payload)
                    if len(chunk) > room:
                        payload.extend(chunk[:room])
                        truncated = True
                        break
                    payload.extend(chunk)
                final_url = str(response.url)
        break
    else:
        raise ToolError("Too many redirects")

    if not content_type.startswith(("text/", "application/xhtml")):
        raise ToolError(f"Unsupported content type: {content_type or 'unknown'}")
    raw = payload.decode(_charset(content_type), errors="replace")
    if "html" in content_type or raw.lstrip().startswith("<"):
        try:
            title, text, links = _extract_html(raw, final_url)
        except Exception as exc:  # noqa: BLE001 - malformed HTML
            raise ToolError(f"Failed to parse HTML: {exc}") from exc
    else:
        title, text, links = "", " ".join(raw.split()), []
    return {
        "url": url,
        "final_url": final_url,
        "title": title,
        "content_type": content_type,
        "text": text[:max_chars],
        "links": links,
        "truncated": truncated or len(text) > max_chars,
    }


__all__ = ["build_client", "web_fetch_tool"]
