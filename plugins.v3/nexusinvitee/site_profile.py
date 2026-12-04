"""Evidence-based HTML inspection; frontend frameworks are not tracker schemas.

This module does not make requests. Its output contains fixed evidence labels,
never page text, account details, script contents or authentication parameters.
"""
import re
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

from bs4 import BeautifulSoup

_LOGIN_PATH = re.compile(r"(?:^|/)(?:login|log-in|signin|sign-in|sign_in|takelogin)(?:\.php)?(?:/|$)", re.IGNORECASE)
_TWO_FACTOR_PATH = re.compile(r"(?:^|/)(?:take2fa\.php|2fa(?:\.php)?|two[-_]factor[-_]challenge)/?$", re.IGNORECASE)
_LOADING_TEXT = re.compile(r"^(?:正在加载|加载中|载入中|loading|please wait)[\s.…!！。]*$", re.IGNORECASE)
DYNAMIC_REASON = "动态页面尚未提供可解析的邀请数据，暂不判定站点结构；请检查浏览器方案，或提供登录后邀请页/API 以适配"
PARSER_REQUIRED_REASON = "动态页面未识别到受支持的站点结构，且无专用解析器，无法定位邀请页面"


def is_zhuque_url(url):
    try:
        return (urlsplit(url or "").hostname or "").rstrip(".") in {"zhuque.in", "www.zhuque.in"}
    except ValueError:
        return False


def is_login_url(url):
    """Inspect route segments, not callback queries, assets or script strings."""
    try:
        parsed = urlsplit(str(url or ""))
        return bool(_LOGIN_PATH.search(unquote(parsed.path)) or
                    (re.search(r"(?:^|/)auth(?:/|$)", parsed.path, re.IGNORECASE) and
                     {key.lower() for key in parse_qs(parsed.query)} & {"callbackurl", "shouldclearauth"}) or
                    (parsed.fragment.startswith(("/", "!/")) and _LOGIN_PATH.search(parsed.fragment.lstrip("!"))))
    except ValueError:
        return False


def _origin(url):
    try:
        parsed = urlsplit(url)
        return parsed.scheme.lower(), (parsed.hostname or "").lower(), parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return None


def _two_factor_evidence(soup, base):
    """Recognize the current gate, never security links or account settings."""
    if _TWO_FACTOR_PATH.search(unquote(urlsplit(base).path)):
        return "two_factor_route"
    for form in soup.select("form"):
        if any(parent.name in ("template", "noscript") or parent.has_attr("hidden") for parent in (form, *form.parents)):
            continue
        fields = form.select('input:not([type="hidden"]):not([type="submit"]):not([type="button"]):not([disabled])')
        if not fields:
            continue
        try:
            target = urljoin(base, str(form.get("action") or base))
            if _origin(target) != _origin(base):
                continue
            if _TWO_FACTOR_PATH.search(unquote(urlsplit(target).path)):
                return "two_factor_form"
        except ValueError:
            continue
    return None


def inspect_html(html, site_url=""):
    """Return independent page state, tracker schema and frontend evidence."""
    body = (html or "")[:600000]
    base = site_url or "https://profile.invalid/"
    soup = BeautifulSoup(body, "html.parser")
    profile = {"kind": "unknown", "schema": None, "frontend": None, "evidence": []}
    evidence = profile["evidence"]
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    host = (urlsplit(base).hostname or "").lower()
    generators = " ".join(str(meta.get("content", "")) for meta in soup.select("meta[name]")
                          if str(meta.get("name", "")).lower() == "generator")
    routes = set()
    for link in soup.select("a[href]"):
        try:
            target = urlsplit(urljoin(base, str(link["href"])))
            if target.scheme not in ("http", "https") or _origin(target.geturl()) != _origin(base):
                continue
        except ValueError:
            continue
        route = target.path.rsplit("/", 1)[-1].lower()
        routes.add(route)
        if route == "user.php" and parse_qs(target.query).get("action", [""])[0].lower() in ("invite", "invites"):
            routes.add("gazelle_invite")
    if is_login_url(site_url):
        evidence.append("login_route")
    if soup.select_one('input[type="password"], input[name="password"]') and not (soup.select_one("#info_block") and "userdetails.php" in routes):
        evidence.append("password_field")
    for form in soup.select("form[action]"):
        if is_login_url(urljoin(base, str(form["action"]))) or str(form["action"]).lower() == "login":
            evidence.append("login_form")
            break
    two_factor = _two_factor_evidence(soup, base)
    if two_factor:
        evidence.append(two_factor)
    for script in soup.select("script[src]"):
        try:
            path = urlsplit(str(script["src"])).path
        except ValueError:
            continue
        if path.startswith("/_next/static/"):
            profile["frontend"] = "nextjs"
            break
    if soup.select_one("script#__NEXT_DATA__"):
        profile["frontend"] = "nextjs"
    if profile["frontend"] is None and soup.select_one('#app, #root, #__next') and soup.select_one('script[type="module"][src], script[src]'):
        profile["frontend"] = "spa"
    if profile["frontend"]:
        evidence.append(profile["frontend"] + "_runtime")
    # Inspect visible content separately from JS bundles/RSC data and boot screens.
    for hidden in soup.select('script, style, noscript, template, [hidden], #app-boot'):
        hidden.decompose()
    text = soup.get_text(" ", strip=True)
    if re.search(r"需要登录|请先?登录|login required|please log in", text, re.IGNORECASE):
        evidence.append("login_prompt")
    if two_factor:
        profile["kind"] = "two_factor"
    elif any(item in evidence for item in ("login_route", "password_field", "login_form", "login_prompt")):
        profile["kind"] = "login"
    access_kind = profile["kind"] if profile["kind"] in ("login", "two_factor") else ""
    if host == "totheglory.im" or host.endswith(".totheglory.im"):
        profile.update(kind=access_kind or "known", schema="ttg")
        evidence.append("ttg_host")
        return profile
    if not access_kind and (not soup.find() or body.lstrip().startswith(("{", "["))):
        profile["kind"] = "invalid"
        evidence.append("no_html_document")
        return profile
    if is_zhuque_url(base):
        profile.update(kind=access_kind or "known", schema="zhuque")
        evidence.append("zhuque_host")
        return profile
    nexus_brand = bool(re.search(r"powered\s+by\s+nexusphp\b", title, re.IGNORECASE) or re.search(r"\bnexusphp\b", generators, re.IGNORECASE))
    # Attribution is visible text, never a reference embedded in scripts.
    nexus_brand = nexus_brand or bool(re.search(r"powered\s+by\s+nexusphp\b", text, re.IGNORECASE))
    nexus_account = bool(soup.select_one("#info_block") and soup.select_one("#nav_block") and "userdetails.php" in routes)
    nexus_routes = len(routes & {"invite.php", "userdetails.php", "torrents.php", "usercp.php"}) >= 2
    nexus_table = bool(soup.select_one(".colhead") and soup.select_one(".rowfollow"))
    if nexus_brand or nexus_account or nexus_routes or nexus_table:
        profile.update(kind=access_kind or "known", schema="nexusphp")
        evidence.extend(label for label, present in (("nexusphp_brand", nexus_brand), ("nexusphp_account", nexus_account),
                                                    ("nexusphp_routes", nexus_routes), ("nexusphp_table", nexus_table)) if present)
        return profile
    footer_text = " ".join(node.get_text(" ", strip=True) for node in soup.select("footer, #footer, .footer"))
    if re.search(r"\bunit3d\b", generators, re.IGNORECASE) or re.search(r"powered\s+by\s+unit3d\b", footer_text, re.IGNORECASE):
        profile.update(kind=access_kind or "known", schema="unit3d")
        evidence.append("unit3d_brand")
    elif re.search(r"\bgazelle\b", generators, re.IGNORECASE) or re.search(r"powered\s+by\s+gazelle\b", footer_text, re.IGNORECASE) or {"gazelle_invite", "torrents.php"}.issubset(routes):
        profile.update(kind=access_kind or "known", schema="gazelle")
        evidence.append("gazelle_brand_or_navigation")
    elif not access_kind and profile["frontend"] and (not text or text == title or _LOADING_TEXT.fullmatch(text) or
                                   _LOADING_TEXT.fullmatch(text.removeprefix(title).strip())):
        profile["kind"] = "dynamic_shell"
        evidence.append("empty_or_loading_application")
    elif not access_kind and profile["frontend"]:
        profile["kind"] = "dynamic_page"
        evidence.append("unrecognized_application_content")
    else:
        evidence.append("no_supported_schema_evidence")
    return profile


def missing_site_parser(profile, parser_available=False, rendered=False):
    """Loaded custom pages need an adapter before authentication can help.

    A boot shell, invalid document or transport failure is not evidence of
    an unsupported layout. The caller checks HTTP/challenge failures first.
    A known schema remains available even when the page itself is a login.
    """
    if parser_available or profile.get("kind") in ("dynamic_shell", "invalid", "two_factor"):
        return None
    custom_loaded = (profile.get("frontend") and profile.get("kind") == "login") or rendered
    if not custom_loaded and not profile.get("schema"):
        return None
    reason = PARSER_REQUIRED_REASON
    if profile.get("schema"):
        reason = f"已识别 {profile['schema']} 站点结构，但当前未加载对应解析器，无法定位邀请页面"
    return {"error": reason, "error_code": "SITE_PARSER_REQUIRED", "parser_required": True,
            "structure_tag": "unknown_structure", "access_state": "unsupported", "site_profile": profile,
            "invitees": [], "invite_status": {"can_invite": False, "reason": reason,
                                                 "permanent_count": 0, "temporary_count": 0}}


def inspect_response(response, fallback_url=""):
    key = (id(response.content), response.encoding, response.url or fallback_url, response.headers.get("Content-Type"))
    cached = getattr(response, "_nexus_profile_cache", None)
    if isinstance(cached, tuple) and cached[0] == key:
        return cached[1]
    profile = inspect_html(response.text, response.url or fallback_url)
    if profile["kind"] not in ("login", "two_factor") and "json" in response.headers.get("Content-Type", "").lower():
        profile.update(kind="invalid", schema=None)
    response._nexus_profile_cache = (key, profile)
    return profile
