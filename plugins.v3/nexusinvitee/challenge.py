"""Browser challenge recovery for one site's existing read-only request session.

Provider calls use a separate HTTP session. Credentials are never logged or saved
to the site cache; the login Cookie is merged, never replaced by clearance alone.
"""
import json
import re
import threading
import time
from collections.abc import Mapping
from urllib.parse import urlencode, urljoin, urlsplit

import requests
from requests.structures import CaseInsensitiveDict

from .challenge_browser import (
    BrowserRecoveryError,
    browserless_request,
    moviepilot_page,
    safe_browser_diagnostics,
)
from .challenge_config import enabled_providers, normalize_config
from .http_diagnostics import response_context
from .session_auth import (
    commit_browser_cookies,
    cookie_pairs,
    restore_cookies,
    scoped_cookie_header,
    snapshot_cookies,
)
from .site_access import (
    COOKIE_EXPIRED_REASON,
    TWO_FACTOR_REQUIRED_REASON,
    challenge_info,
    classify,
)
from .site_profile import DYNAMIC_REASON, inspect_html, inspect_response

try:
    from app.sdk.logging import logger
except ImportError:
    from app.log import logger


_LIMITER = threading.BoundedSemaphore(2)
_READ_POSTS = ("/member/profile", "/invite/getUserInviteHistory")


class RecoveryError(Exception):
    """Only locally generated codes may be exposed in errors or logs."""


class TwoFactorRequired(RecoveryError):
    """Keep the actual authentication response without accepting its cookies."""

    def __init__(self, response):
        super().__init__("TWO_FACTOR_REQUIRED")
        self.response = response


def _proxy_url(value):
    if not value:
        return ""
    value = str(value).strip()
    parsed = urlsplit(value if "://" in value else "http://" + value)
    try:
        valid = parsed.scheme in ("http", "https", "socks5", "socks5h") and parsed.hostname and parsed.port
    except ValueError:
        valid = False
    if not valid:
        raise RecoveryError("PROXY_INVALID")
    return parsed.geturl()


def _response(data, url):
    if not isinstance(data, dict) or not isinstance(data.get("body"), str) or not data["body"].strip():
        raise RecoveryError("EMPTY_BROWSER_RESULT")
    result = requests.Response()
    result.status_code = int(data.get("status", 200))
    result.url = str(data.get("url") or url)
    result.encoding = "utf-8"
    result._content = data["body"].encode("utf-8")
    result.headers["Content-Type"] = data.get("contentType") or "text/html; charset=utf-8"
    if data.get("status_source") == "flaresolverr_reported":
        result._nexus_status_source = "flaresolverr_reported"
    return result


class ChallengeSession:
    def __init__(self, session, site_info, config=None):
        self._session = session
        self.site_info = site_info
        self.config = normalize_config(config)
        self.providers = enabled_providers(self.config)
        self._rounds = 0
        self._failures = {}
        self._failed_origins = set()
        self._tls = None
        self._has_clearance = False
        self._deadline = 0
        self._closed = False
        self._rendered_pages = set()
        self.proxy = self.config["challenge_proxy"]
        if not self.proxy and isinstance(getattr(session, "proxies", None), dict):
            self.proxy = session.proxies.get("https") or session.proxies.get("http") or ""
        if not self.proxy and site_info.get("proxy"):
            try:
                try:
                    from app.sdk.config import settings
                except ImportError:
                    from app.core.config import settings
                configured = getattr(settings, "PROXY", {})
                self.proxy = (configured.get("https") or configured.get("http")) if isinstance(configured, dict) else ""
                self.proxy = self.proxy or getattr(settings, "PROXY_HOST", "") or ""
            except ImportError:
                pass
        # Do not interpret or apply recovery-only settings while disabled.
        self.proxy = _proxy_url(self.proxy) if self.providers and self.proxy else ""
        if self.providers and self.proxy:
            session.proxies.update(http=self.proxy, https=self.proxy)

    def __getattr__(self, name):
        return getattr(self._session, name)

    @property
    def challenge_error(self):
        return next(iter(self._failures.values()), None)

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            if self._tls is not None:
                self._tls.close()
        except Exception:
            pass
        finally:
            try:
                self._session.close()
            except Exception:
                pass

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url, data=None, json=None, **kwargs):
        if data is not None:
            kwargs["data"] = data
        if json is not None:
            kwargs["json"] = json
        return self.request("POST", url, **kwargs)

    def _raw(self, method, url, kwargs):
        if self._tls is not None:
            options = dict(kwargs)
            headers = CaseInsensitiveDict(self._session.headers)
            headers.update(options.pop("headers", {}) or {})
            self._scope_cookie_header(headers, url)
            options["headers"] = {key: value for key, value in headers.items() if value is not None}
            options.setdefault("proxies", dict(self._session.proxies))
            return self._tls.request(method, url, **options)
        return getattr(self._session, method.lower())(url, **kwargs)

    def _scope_cookie_header(self, headers, target):
        scoped = scoped_cookie_header(self._session, target)
        if scoped is not None:
            if scoped:
                headers["Cookie"] = scoped
            else:
                headers.pop("Cookie", None)

    def request(self, method, url, **kwargs):
        method = method.upper()
        if self._has_clearance:
            kwargs = self._retry_headers(kwargs)
        original = self._raw(method, url, kwargs)
        info = challenge_info(original, self.config["challenge_extra_markers"])
        safe_method = method == "GET" or (method == "POST" and urlsplit(url).path.rstrip("/").endswith(_READ_POSTS))
        if not info or not safe_method:
            return original
        logger.debug(f"触发浏览器验证回退: {response_context(original)} | 验证类型={info['kind']} | 验证依据={info['evidence']}")
        target = requests.Request(method, url, params=kwargs.get("params")).prepare().url
        origin = (urlsplit(target).scheme, urlsplit(target).netloc)
        if origin[0] not in ("http", "https"):
            return original
        if not self.providers:
            reason = "检测到验证页，未启用任何回退方案，保留旧数据"
            self._failures[target] = reason
            original._nexus_challenge_error = reason
            return original
        if self._has_clearance:
            recovered = self._try_tls(method, url, kwargs)
            if recovered is not None:
                return recovered
        reason = None
        if self._rounds >= self.config["challenge_max_attempts"] or origin in self._failed_origins:
            reason = "本次刷新已达到验证回退次数或该站已尝试失败，保留旧数据"
        elif not _LIMITER.acquire(timeout=self.config["challenge_timeout"]):
            reason = "浏览器验证队列等待超时，保留旧数据"
        else:
            try:
                self._rounds += 1
                recovered, reason = self._recover(method, target, url, kwargs, info)
                if recovered is not None:
                    self._failures.pop(target, None)
                    if reason == TWO_FACTOR_REQUIRED_REASON:
                        recovered._nexus_initial_response = original
                    return recovered
            finally:
                _LIMITER.release()
        reason = reason or "所有已启用验证方案均失败，保留旧数据"
        self._failures[target] = reason
        self._failed_origins.add(origin)
        original._nexus_challenge_error = reason
        return original

    def _browser_input(self, method, target, kwargs):
        headers = CaseInsensitiveDict(self._session.headers)
        headers.update(kwargs.get("headers") or {})
        pairs = cookie_pairs(headers.get("Cookie", ""))
        jar = getattr(self._session, "cookies", None)
        if isinstance(jar, requests.cookies.RequestsCookieJar):
            for cookie in jar:
                if self._cookie_domain(cookie.domain, target):
                    pairs[cookie.name] = cookie.value
        scoped = scoped_cookie_header(self._session, target)
        if scoped is not None:
            pairs = cookie_pairs(scoped)
            if scoped:
                headers["Cookie"] = scoped
            else:
                headers.pop("Cookie", None)
        body = None
        if "json" in kwargs:
            body = json.dumps(kwargs["json"], ensure_ascii=False)
            headers.setdefault("Content-Type", "application/json")
        elif isinstance(kwargs.get("data"), dict):
            body = urlencode(kwargs["data"])
            headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        elif kwargs.get("data") is not None:
            body = kwargs["data"]
            if isinstance(body, bytes):
                body = body.decode("utf-8")
        # Never forward connection/host framing to a different browser transport.
        for key in ("Host", "Content-Length", "Connection"):
            headers.pop(key, None)
        return {"url": target, "method": method, "headers": {key: value for key, value in headers.items() if value is not None}, "body": body,
                "cookies": [{"name": key, "value": value, "url": target} for key, value in pairs.items()],
                "ua": headers.get("User-Agent", ""), "timeout": self.config["challenge_timeout"]}

    def render_page(self, original):
        """Render one dynamic entry per refresh using only enabled providers.

        A missing route is not a challenge. Do not guess PHP/API endpoints,
        submit forms, retry raw HTML, or turn a render failure into unsupported.
        """
        target = original.url or self.site_info.get("url", "")
        reason = classify(original)
        if reason in (COOKIE_EXPIRED_REASON, TWO_FACTOR_REQUIRED_REASON) or challenge_info(original):
            return original, reason
        if not self.providers:
            return original, DYNAMIC_REASON + "（未启用可用浏览器方案）"
        if target in self._rendered_pages or self._rounds >= self.config["challenge_max_attempts"]:
            return original, DYNAMIC_REASON + "（本次刷新已达到浏览器尝试上限）"
        self._rendered_pages.add(target)
        if not _LIMITER.acquire(timeout=self.config["challenge_timeout"]):
            return original, DYNAMIC_REASON + "（浏览器队列等待超时）"
        errors = []
        last_response = original
        prepared_headers = getattr(getattr(original, "request", None), "headers", None)
        navigation_headers = {}
        referer = getattr(original, "_nexus_request_referer", None)
        if not isinstance(referer, str) and isinstance(prepared_headers, Mapping):
            referer = CaseInsensitiveDict(prepared_headers).get("Referer")
        if isinstance(referer, str) and referer:
            navigation_headers["Referer"] = referer
        try:
            self._rounds += 1
            for provider in self.providers:
                self._deadline = time.monotonic() + self.config["challenge_timeout"]
                request = {**self._browser_input("GET", target, {"headers": navigation_headers}), "render": True}
                old_headers = self._session.headers.copy()
                old_cookies = snapshot_cookies(self._session)
                old_clearance = self._has_clearance
                try:
                    result = self._run_provider(provider, request, {})
                    if isinstance(result, dict) and isinstance(result.get("body"), str):
                        candidate = _response(result, target)
                        candidate_profile = inspect_html(candidate.text, candidate.url)
                        logger.debug(f"动态页面渲染 {provider}: {response_context(candidate, 'GET', target)} | 页面={candidate_profile['kind']} | 结构={candidate_profile['schema'] or '未确认'}")
                        if urlsplit(candidate.url).netloc != urlsplit(target).netloc or urlsplit(candidate.url).scheme != urlsplit(target).scheme:
                            raise RecoveryError("BROWSER_REDIRECTED_TO_DIFFERENT_ORIGIN")
                        candidate._nexus_initial_response = original
                        details = safe_browser_diagnostics(result.get("diagnostics"))
                        candidate._nexus_browser_diagnostics = details
                        last_response = candidate
                        if details:
                            logger.debug("动态页面浏览器诊断: " + json.dumps(details, ensure_ascii=False, separators=(",", ":")))
                        access_reason = classify(candidate)
                        if access_reason in (COOKIE_EXPIRED_REASON, TWO_FACTOR_REQUIRED_REASON):
                            self._session.headers.clear()
                            self._session.headers.update(old_headers)
                            restore_cookies(self._session, old_cookies)
                            self._has_clearance = old_clearance
                            return candidate, access_reason
                        if candidate_profile["kind"] == "dynamic_shell":
                            raise RecoveryError("BROWSER_APPLICATION_NOT_READY")
                    candidate = self._accept_result(result, target)
                    if candidate is None:
                        raise RecoveryError("BROWSER_RETURNED_NO_RENDERED_PAGE")
                    candidate._nexus_initial_response = original
                    candidate._nexus_browser_diagnostics = safe_browser_diagnostics(result.get("diagnostics"))
                    return candidate, None
                except Exception as error:
                    self._session.headers.clear()
                    self._session.headers.update(old_headers)
                    restore_cookies(self._session, old_cookies)
                    self._has_clearance = old_clearance
                    code = str(error) if isinstance(error, (RecoveryError, BrowserRecoveryError)) else type(error).__name__
                    errors.append(f"{provider}: {code}")
                    logger.warning(f"动态页面渲染 {provider} 未完成（{code}）")
        finally:
            _LIMITER.release()
        return last_response, DYNAMIC_REASON + "（" + "; ".join(errors) + "）"

    def _recover(self, method, target, raw_url, kwargs, info):
        errors = []
        for provider in self.providers:
            self._deadline = time.monotonic() + self.config["challenge_timeout"]
            request = self._browser_input(method, target, kwargs)
            old_headers = self._session.headers.copy()
            old_cookies = snapshot_cookies(self._session)
            old_clearance = self._has_clearance
            try:
                result = self._run_provider(provider, request, info)
                candidate = self._accept_result(result, target)
                if candidate is not None and not result.get("warmup_only"):
                    return candidate, None
                retry_options = self._retry_headers(kwargs)
                retry = self._raw(method, raw_url, retry_options)
                if not challenge_info(retry, self.config["challenge_extra_markers"]) and classify(retry) is None:
                    return retry, None
                if classify(retry) == COOKIE_EXPIRED_REASON:
                    self._session.headers.clear()
                    self._session.headers.update(old_headers)
                    restore_cookies(self._session, old_cookies)
                    self._has_clearance = old_clearance
                    return None, COOKIE_EXPIRED_REASON
                if classify(retry) == TWO_FACTOR_REQUIRED_REASON:
                    self._session.headers.clear()
                    self._session.headers.update(old_headers)
                    restore_cookies(self._session, old_cookies)
                    self._has_clearance = old_clearance
                    return retry, TWO_FACTOR_REQUIRED_REASON
                retry = self._try_tls(method, raw_url, retry_options)
                if retry is not None:
                    return retry, None
                raise RecoveryError("CHALLENGE_STILL_PRESENT")
            except Exception as error:
                self._session.headers.clear()
                self._session.headers.update(old_headers)
                restore_cookies(self._session, old_cookies)
                self._has_clearance = old_clearance
                if isinstance(error, TwoFactorRequired):
                    return error.response, TWO_FACTOR_REQUIRED_REASON
                if isinstance(error, RecoveryError) and str(error) == "COOKIE_EXPIRED_AFTER_BROWSER":
                    return None, COOKIE_EXPIRED_REASON
                code = str(error) if isinstance(error, (RecoveryError, BrowserRecoveryError)) else type(error).__name__
                errors.append(f"{provider}: {code}")
                logger.warning(f"站点验证回退 {provider} 未完成（{code}）")
        return None, "检测到验证页，已启用方案未完成（" + "; ".join(errors) + "），保留旧数据"

    def _run_provider(self, provider, request, info):
        if provider == "moviepilot":
            warmup = request["method"] != "GET"
            if request["method"] != "GET":
                # Obtain same-origin clearance, then replay only an allowlisted read API.
                request = {**request, "url": urljoin(request["url"], "/")}
            result = moviepilot_page(request["url"], request["headers"].get("Cookie", ""), request["ua"], self.proxy, request["timeout"], service_call=self._service_json, markers=self.config["challenge_extra_markers"], render=request.get("render", False), referer=CaseInsensitiveDict(request["headers"]).get("Referer", ""))
            return {**result, "warmup_only": warmup}
        if provider == "browserless":
            return self._browserless(request)
        raise RecoveryError("BROWSER_PROVIDER_UNSUPPORTED")

    def _browserless(self, request):
        endpoint = self.config["challenge_browserless_url"]
        if not endpoint:
            raise RecoveryError("BROWSERLESS_NOT_CONFIGURED")
        request = {**request, "markers": [marker.strip() for marker in re.split(r"[,，\n]", self.config["challenge_extra_markers"]) if len(marker.strip()) >= 3]}
        url, payload = browserless_request(endpoint, self.config["challenge_browserless_token"], request,
                                          self.config["challenge_browserless_version"], self.proxy)
        result = self._service_json(url, payload)
        if isinstance(result.get("data"), dict):
            result = result["data"]
        if result.get("error"):
            raise RecoveryError("BROWSERLESS_VERIFICATION_FAILED")
        return result


    def _service_json(self, url, payload, headers=None, cleanup=False):
        remaining = 5 if cleanup else self._deadline - time.monotonic()
        if remaining <= 0:
            raise RecoveryError("PROVIDER_TIMEOUT")
        service = requests.Session()
        try:
            response = service.post(url, json=payload, headers=headers or {}, timeout=max(1, remaining))
            if response.status_code >= 400:
                raise RecoveryError(f"PROVIDER_HTTP_{int(response.status_code)}")
            data = response.json()
            if not isinstance(data, dict):
                raise RecoveryError("PROVIDER_JSON_INVALID")
            return data
        finally:
            service.close()

    @staticmethod
    def _cookie_domain(domain, url):
        host = urlsplit(url).hostname or ""
        domain = (domain or host).lstrip(".").lower()
        return domain == host or (len(domain.split(".")) >= 2 and host.endswith("." + domain))

    def _accept_result(self, result, target):
        if not isinstance(result, dict) or result.get("error"):
            raise RecoveryError("BROWSER_OR_SOLVER_FAILED")
        cookies = result.get("cookies") or []
        if isinstance(cookies, str):
            cookies = cookie_pairs(cookies)
        if isinstance(cookies, dict):
            cookies = [{"name": key, "value": value} for key, value in cookies.items()]
        candidate = None
        if result.get("body") is not None:
            candidate = _response(result, target)
            if urlsplit(candidate.url).hostname != urlsplit(target).hostname:
                raise RecoveryError("BROWSER_REDIRECTED_TO_DIFFERENT_HOST")
            classification = classify(candidate)
            gate = challenge_info(candidate, self.config["challenge_extra_markers"])
            if gate or classification:
                profile = inspect_response(candidate)
                verification = f"验证类型={gate['kind']} | 验证依据={gate['evidence']}" if gate else "验证类型=无"
                logger.warning(f"浏览器结果访问检查未通过: {response_context(candidate)} | {verification} | 页面={profile['kind']} | 结构={profile['schema'] or '未确认'} | 依据={','.join(profile['evidence'])}")
            if classification == COOKIE_EXPIRED_REASON:
                raise RecoveryError("COOKIE_EXPIRED_AFTER_BROWSER")
            if classification == TWO_FACTOR_REQUIRED_REASON:
                raise TwoFactorRequired(candidate)
            if gate or classification is not None:
                raise RecoveryError("BROWSER_RESULT_STILL_BLOCKED_OR_LOGGED_OUT")
        scoped = scoped_cookie_header(self._session, target)
        pairs = cookie_pairs(scoped if scoped is not None else self._session.headers.get("Cookie", ""))
        accepted = []
        count = 0
        for cookie in cookies:
            if not isinstance(cookie, dict) or not self._cookie_domain(cookie.get("domain"), target):
                continue
            name, value = cookie.get("name"), cookie.get("value")
            if not isinstance(name, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name) or not isinstance(value, str) or any(c in value for c in ("\r", "\n", ";")):
                continue
            pairs[name] = value
            accepted.append(cookie)
            count += 1
        if candidate is None and not count:
            raise RecoveryError("SOLVER_RETURNED_NO_USABLE_COOKIES")
        commit_browser_cookies(self._session, target, accepted)
        if pairs:
            self._session.headers["Cookie"] = "; ".join(f"{key}={value}" for key, value in pairs.items())
        ua = result.get("ua")
        if isinstance(ua, str) and ua and "\r" not in ua and "\n" not in ua:
            self._session.headers["User-Agent"] = ua
        self._has_clearance = self._has_clearance or bool(count)
        if candidate is not None:
            return candidate
        return None

    def _retry_headers(self, kwargs):
        options = dict(kwargs)
        if options.get("headers"):
            headers = CaseInsensitiveDict(options["headers"])
            for name in ("Cookie", "User-Agent"):
                if name in headers and name in self._session.headers:
                    headers[name] = self._session.headers[name]
            options["headers"] = dict(headers)
        return options

    def _try_tls(self, method, url, kwargs):
        """Clearance can be bound to TLS as well as UA/IP; reuse MP's optional dependency."""
        if self._tls is not None:
            return None
        try:
            from curl_cffi import requests as curl_requests
        except ImportError:
            return None
        session = curl_requests.Session(impersonate="chrome")
        options = self._retry_headers(kwargs)
        headers = CaseInsensitiveDict(self._session.headers)
        headers.update(options.pop("headers", {}) or {})
        self._scope_cookie_header(headers, url)
        options["headers"] = {key: value for key, value in headers.items() if value is not None}
        options.setdefault("proxies", dict(self._session.proxies))
        try:
            result = session.request(method, url, **options)
            if not challenge_info(result, self.config["challenge_extra_markers"]) and classify(result) is None:
                self._tls = session
                return result
        except Exception:
            pass
        session.close()
        return None
