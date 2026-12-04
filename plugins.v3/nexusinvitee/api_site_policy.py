"""Identify MoviePilot's account-data API sites and their refresh permissions."""
from functools import lru_cache
from hashlib import sha256
from importlib import import_module
from pkgutil import iter_modules
from urllib.parse import urlsplit


API_SITE_OVERRIDES = "_global_api_site_overrides"
API_SITE_SKIP_MESSAGE = "API 站点已跳过解析，请在数据页的 API 站点管理中确认开启。"
API_SITE_EXCLUDED_MESSAGE = "站点位于排除列表，已跳过刷新。"

# Built-in API-key parsers in MoviePilot v2 and v3. Installed declarations take precedence.
_KNOWN_API_SCHEMAS = frozenset({
    "mtorrent", "yema", "hddolby", "rousipro", "sunnypt",
    "hdarea", "colapt", "piggo", "fluxtorrent",
})
_PARSER_PACKAGE = "app.modules.indexer.parser"


def _schema_name(schema):
    return str(getattr(schema, "value", schema) or "").strip().casefold()


@lru_cache(maxsize=1)
def _parser_request_modes():
    """Read the same parser namespace as MP without reloading its running modules."""
    modes = {}
    try:
        package = import_module(_PARSER_PACKAGE)
    except Exception:
        # Older or partial hosts can still use the built-in schema list.
        return modes
    for candidate in iter_modules(getattr(package, "__path__", ())):
        if candidate.name.startswith("_"):
            continue
        try:
            module = import_module(f"{_PARSER_PACKAGE}.{candidate.name}")
        except Exception:
            # An unavailable optional parser does not block discovery of the others.
            continue
        for name, parser in vars(module).items():
            if name.startswith("_") or not isinstance(parser, type):
                continue
            schema = _schema_name(getattr(parser, "schema", None))
            if schema:
                modes.setdefault(schema, getattr(parser, "request_mode", "cookie"))
    return modes


def uses_account_api(site):
    schema = _schema_name(site.get("schema"))
    if not schema:
        return False
    modes = _parser_request_modes()
    if schema in modes:
        return modes[schema] == "apikey"
    return schema in _KNOWN_API_SCHEMAS


def api_site_key(site):
    """Bind consent to the configured MP site ID and hostname."""
    identifier = site.get("id")
    address = str(site.get("url") or site.get("domain") or "").strip()
    if identifier in (None, "") or not address:
        return ""
    if "://" not in address and not address.startswith("//"):
        address = "//" + address
    try:
        hostname = (urlsplit(address).hostname or "").rstrip(".")
    except ValueError:
        return ""
    if not hostname:
        return ""
    return sha256(f"{identifier}:{hostname}".encode("utf-8")).hexdigest()


def forced_api_site_keys(value):
    if isinstance(value, list):
        return {key for key in value if isinstance(key, str) and key}
    return set()


def api_site_rows(indexers, cached):
    forced = forced_api_site_keys(cached.get(API_SITE_OVERRIDES))
    rows = []
    for site in indexers:
        if uses_account_api(site):
            key = api_site_key(site)
            identifier = site.get("id")
            rows.append({"key": key, "site_id": str(identifier) if identifier is not None else "",
                         "name": str(site.get("name") or "未命名站点"), "forced": key in forced})
    return rows
