"""Request diagnostics without cookies, payloads or credential-bearing URLs."""
import re
import time
from urllib.parse import parse_qsl, quote, unquote, urlsplit, urlunsplit

import requests

try:
    from app.sdk.logging import logger
except ImportError:
    from app.log import logger


_ROUTE_ACTIONS = {"invite", "invites", "view", "profile", "index", "info", "bonus", "user", "edit", "list"}
_PRIVATE_SEGMENTS = {"token", "apikey", "api-key", "api_key", "passkey", "password", "secret", "auth"}


def _line(value, limit=120):
    return re.sub(r"[\x00-\x1f\x7f]", " ", str(value))[:limit]


def safe_url(value):
    """Keep host/path and useful routing parameters; mask all other values."""
    if not isinstance(value, str) or not value:
        return "[地址未知]"
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            return "[无效地址]"
        host = parsed.hostname
        if ":" in host:
            host = f"[{host}]"
        if parsed.port:
            host += f":{parsed.port}"
        parts, previous = [], ""
        for part in parsed.path.split("/"):
            decoded = unquote(part)
            private = previous in _PRIVATE_SEGMENTS or bool(re.search(r"[A-Za-z0-9_-]{40,}|[A-Fa-f0-9]{32}|[^/\s]+@[^/\s]+", decoded))
            parts.append("***" if private else _line(part, 160))
            previous = decoded.lower()
        query = []
        for key, content in parse_qsl(parsed.query, keep_blank_values=True):
            name = key.lower()
            visible = (
                (name == "action" and content.lower() in _ROUTE_ACTIONS)
                or (name == "page" and content.isdigit() and len(content) <= 6)
                or (name == "type" and content == "new" and parsed.path.rsplit("/", 1)[-1] == "invite.php")
            )
            label = key if re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", key) else "param"
            query.append(f"{quote(label)}={quote(content, safe='') if visible else '***'}")
        return _line(urlunsplit((parsed.scheme.lower(), host, "/".join(parts), "&".join(query), "")), 700)
    except (ValueError, TypeError, UnicodeError):
        return "[无效地址]"


def response_context(response, method="GET", url=""):
    """Describe the original request and each redirect, using prepared URLs."""
    history = getattr(response, "history", None)
    history = history if isinstance(history, (list, tuple)) else []
    first = history[0] if history else response
    request = getattr(first, "request", None)
    request_url = getattr(request, "url", None)
    request_method = getattr(request, "method", None)
    request_url = request_url if isinstance(request_url, str) else url or getattr(first, "url", "")
    request_method = request_method if isinstance(request_method, str) else method
    message = f"{_line(request_method, 12)} {safe_url(request_url)} | HTTP {getattr(response, 'status_code', '?')}"
    if getattr(response, "_nexus_status_source", None) == "flaresolverr_reported":
        message = f"{_line(request_method, 12)} {safe_url(request_url)} | FlareSolverr报告状态 {getattr(response, 'status_code', '?')}（非源站实测状态码）"
    final_url = getattr(response, "url", None)
    if history:
        chain = [f"{getattr(step, 'status_code', '?')} {safe_url(getattr(step, 'url', ''))}" for step in [*history, response]]
        message += " | 重定向: " + " -> ".join(chain)
    elif isinstance(final_url, str) and final_url and final_url != request_url:
        label = "服务报告地址" if getattr(response, "_nexus_status_source", None) == "flaresolverr_reported" else "最终地址"
        message += " | " + label + ": " + safe_url(final_url)
    return message


class DiagnosticSession:
    """Delegate transport unchanged, including sessions wrapped for challenges."""

    def __init__(self, session, site_name):
        self._session = session
        self.site_name = _line(site_name)
        self.stage = "站点访问检查"
        self._sequence = 0

    def __getattr__(self, name):
        return getattr(self._session, name)

    def request(self, method, url, *args, **kwargs):
        method = method.upper()
        self._sequence += 1
        prefix = f"站点 {self.site_name} [HTTP #{self._sequence} / {_line(self.stage)}]"
        started = time.perf_counter()
        try:
            response = getattr(self._session, method.lower())(url, *args, **kwargs)
        except requests.RequestException as error:
            elapsed = (time.perf_counter() - started) * 1000
            detail = f"{prefix} {method} {safe_url(url)} | {type(error).__name__} | {elapsed:.0f}ms"
            error._nexus_diagnostic = detail
            logger.warning(detail)
            raise
        elapsed = (time.perf_counter() - started) * 1000
        message = f"{prefix} {response_context(response, method, url)} | {elapsed:.0f}ms"
        if response.status_code >= 400:
            logger.warning(message)
        else:
            logger.debug(message)
        return response

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url, data=None, json=None, **kwargs):
        if data is not None:
            kwargs["data"] = data
        if json is not None:
            kwargs["json"] = json
        return self.request("POST", url, **kwargs)

    def head(self, url, **kwargs):
        return self.request("HEAD", url, **kwargs)

    def close(self):
        self._session.close()
