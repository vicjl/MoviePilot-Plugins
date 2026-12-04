"""Scope imported Cookie headers and preserve them through native redirects."""
import re
from http.cookiejar import DefaultCookiePolicy
from http.cookies import CookieError, SimpleCookie
from urllib.parse import urlsplit

import requests
from requests.auth import AuthBase
from requests.cookies import RequestsCookieJar, create_cookie, get_cookie_header

_SEED = "_nexus_imported_cookie"
_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


def cookie_pairs(value):
    if isinstance(value, str):
        return {name.strip(): content.strip() for item in value.split(";") if "=" in item
                for name, content in [item.split("=", 1)] if name.strip()}
    return dict(value or {}) if isinstance(value, dict) else {}


def _policy():
    return DefaultCookiePolicy(strict_ns_domain=DefaultCookiePolicy.DomainStrictNonDomain)


class SiteCookieAuth(AuthBase):
    """Prepare scoped jar cookies instead of replaying a stale global header.

    Requests invokes auth after constructing the PreparedRequest cookie jar;
    its ordinary redirect copies then preserve this host-only policy.
    """
    def __call__(self, request):
        request._cookies.set_policy(_policy())
        request.headers.pop("Cookie", None)
        request.prepare_cookies(request._cookies)
        return request


def _valid_pair(name, value):
    return isinstance(name, str) and _NAME.fullmatch(name) and isinstance(value, str) and not any(c in value for c in ("\r", "\n", ";"))


def install_site_cookies(session, url, header):
    """Initialize only real Requests jars; never log the supplied credentials."""
    jar = getattr(session, "cookies", None)
    parsed = urlsplit(url)
    if not isinstance(jar, RequestsCookieJar) or parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    pairs = {name: value for name, value in cookie_pairs(header).items() if _valid_pair(name, value)}
    if not pairs:
        return False
    jar.set_policy(_policy())
    for name, value in pairs.items():
        cookie = create_cookie(name, value, domain=parsed.hostname.lower(), path="/", secure=parsed.scheme == "https" or name.startswith(("__Secure-", "__Host-")), rest={_SEED: True})
        cookie.domain_specified = False
        jar.set_cookie(cookie)
    session.auth = SiteCookieAuth()
    session.headers.pop("Cookie", None)

    def refresh_imported(response, **_kwargs):
        # A server may rotate/delete the imported value using an explicit
        # Domain attribute. Remove only superseded imports before Requests
        # makes its redirect copy, so stale duplicates cannot win.
        original = getattr(response.raw, "_original_response", None)
        message = getattr(original, "msg", None)
        if message is None:
            return response
        host = (urlsplit(response.url).hostname or "").lower()
        for line in message.get_all("Set-Cookie", []):
            updated = SimpleCookie()
            try:
                updated.load(line)
            except CookieError:
                continue
            for name, incoming in updated.items():
                domain = (incoming["domain"] or host).lstrip(".").lower()
                if not (host == domain or (len(domain.split(".")) >= 2 and host.endswith("." + domain))):
                    continue
                path = incoming["path"] or (urlsplit(response.url).path.rsplit("/", 1)[0] or "/")
                for current_jar in (jar, getattr(response.request, "_cookies", None)):
                    if not isinstance(current_jar, RequestsCookieJar):
                        continue
                    for old in list(current_jar):
                        if (old.has_nonstandard_attr(_SEED) and old.name == name and old.path == path
                                and (old.domain == domain or old.domain.endswith("." + domain))):
                            current_jar.clear(old.domain, old.path, old.name)
        return response

    session.hooks.setdefault("response", []).append(refresh_imported)
    return True


def scoped_cookie_header(session, target):
    """None means legacy session; an empty string is an intentionally empty jar."""
    if not isinstance(getattr(session, "auth", None), SiteCookieAuth):
        return None
    jar = getattr(session, "cookies", None)
    if not isinstance(jar, RequestsCookieJar):
        return None
    jar.set_policy(_policy())
    return get_cookie_header(jar, requests.Request("GET", target).prepare()) or ""


def snapshot_cookies(session):
    jar = getattr(session, "cookies", None)
    return jar.copy() if isinstance(jar, RequestsCookieJar) else None


def restore_cookies(session, snapshot):
    jar = getattr(session, "cookies", None)
    if isinstance(jar, RequestsCookieJar) and snapshot is not None:
        jar.clear()
        jar.update(snapshot)


def commit_browser_cookies(session, target, cookies):
    """Commit accepted browser cookies only after the response was validated."""
    jar = getattr(session, "cookies", None)
    if not isinstance(jar, RequestsCookieJar):
        return
    parsed = urlsplit(target)
    host = (parsed.hostname or "").lower()
    for item in cookies:
        name, value = item.get("name"), item.get("value")
        domain = str(item.get("domain") or host).lower()
        plain = domain.lstrip(".")
        if not _valid_pair(name, value) or not (plain == host or (len(plain.split(".")) >= 2 and host.endswith("." + plain))):
            continue
        path = item.get("path") or "/"
        if not isinstance(path, str) or not path.startswith("/") or any(c in path for c in ("\r", "\n")):
            continue
        if name.startswith("__Host-") and (path != "/" or domain.startswith(".") or plain != host):
            continue
        expires = item.get("expires", item.get("expiry"))
        expires = int(expires) if isinstance(expires, (int, float)) and 0 < expires < 253402300800 else None
        for old in list(jar):
            if old.name == name and old.path == path and (old.has_nonstandard_attr(_SEED) or old.domain.lstrip(".") == plain):
                jar.clear(old.domain, old.path, old.name)
        cookie = create_cookie(name, value, domain=domain, path=path,
                               secure=bool(item.get("secure", parsed.scheme == "https")) or name.startswith(("__Secure-", "__Host-")), expires=expires)
        cookie.domain_specified = domain.startswith(".") or plain != host
        jar.set_cookie(cookie)
