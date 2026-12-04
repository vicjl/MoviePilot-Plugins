"""Classify access failures before unsupported-site detection or opt-in recovery."""
import json
import re
from typing import Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from .site_profile import inspect_html, inspect_response

CF_CHALLENGE_REASON = "检测到 Cloudflare 验证页，请在站点中正常完成验证后更新 Cookie"
COOKIE_EXPIRED_REASON = "当前请求未通过站点登录认证，请检查 Cookie、登录域名及站点认证方式"
TWO_FACTOR_REQUIRED_REASON = "站点要求二次验证（2FA），当前会话尚未获准访问邀请页；请在站点完成验证后更新 MP 的 Cookie"
_CF_MARKERS = ("just a moment", "checking your browser", "cf-browser-verification",
               "attention required! | cloudflare")
_CF_ACTIVE_SCRIPT = re.compile(
    r'\b_cf_chl_opt\s*=|/cdn-cgi/challenge-platform/[^\s"\'<>]*orchestrate/',
    re.IGNORECASE,
)


def _cloudflare_evidence(response, body):
    # The background JavaScript detector also lives under challenge-platform.
    if response.headers.get("cf-mitigated", "").lower() == "challenge":
        return "cf_mitigated"
    if _CF_ACTIVE_SCRIPT.search(body) or "__cf_chl_rt_tk" in body:
        return "cf_interstitial_script"
    if any(marker in body for marker in _CF_MARKERS):
        return "cf_interstitial_marker"
    return None


def challenge_info(response, extra_markers=()):
    """Recognize active challenge pages, not an ordinary 403 or a footer brand."""
    _fix_encoding(response)
    body = (response.text or "")[:300000]
    lower = body.lower()
    if isinstance(extra_markers, str):
        extra_markers = re.split(r"[,，\n]", extra_markers)
    soup = None
    kind = None
    cloudflare = _cloudflare_evidence(response, lower)
    if cloudflare:
        kind = "cloudflare"
    elif any(marker in lower for marker in ("safelinechallenge", "safeline-challenge", "sl-challenge", "sl_challenge", "/.safeline/challenge/", "challenge.safeline", "雷池人机", "雷池验证")):
        kind = "safeline"
    elif any(marker in lower for marker in ("__jsl_clearance", "acw_sc__v2", "aliyun_waf", "x5sec", "正在进行浏览器安全检查")):
        kind = "javascript"
    elif inspect_response(response)["kind"] == "two_factor":
        # A second authentication factor is not a generic WAF/captcha page.
        return None
    elif re.search(r"<title[^>]*>[^<]*(?:人机|安全验证|访问验证|security check|verify you are human|browser verification|请稍候)", lower):
        kind = "generic"
    elif any(str(marker).strip().lower() in lower for marker in extra_markers if len(str(marker).strip()) >= 3):
        kind = "generic"
    elif lower.lstrip().startswith("{"):
        try:
            payload = json.loads(body)
            message = " ".join(str(payload.get(key, "")) for key in ("message", "msg", "error", "code"))
            if re.search(r"captcha[ _-]?required|human verification|人机验证|人机校验|安全验证|需要完成验证", message, re.I):
                kind = "generic"
        except (ValueError, TypeError, AttributeError):
            pass
    else:
        soup = BeautifulSoup(body, "html.parser") if "sitekey" in lower else None
        # An invitation form may contain a widget while its member table is readable.
        if soup and not soup.select_one("#info_block, #nav_block, .rowfollow") and "powered by nexusphp" not in lower:
            for selector, candidate in ((".cf-turnstile[data-sitekey]", "turnstile"), (".h-captcha[data-sitekey]", "hcaptcha"), (".g-recaptcha[data-sitekey]", "recaptcha")):
                if soup.select_one(selector):
                    kind = candidate
                    break
    if kind is None:
        return None
    soup = soup or BeautifulSoup(body, "html.parser")
    widget = soup.select_one("[data-sitekey]")
    form = widget.find_parent("form") if widget else None
    business_form = form and any(re.search(r"password|username|email|invite|buy|purchase", str(field.get("name") or field.get("type") or ""), re.I)
                                 for field in form.select("input,button,select,textarea"))
    return {"kind": kind, "evidence": cloudflare or "page_marker",
            "sitekey": widget.get("data-sitekey", "") if widget else "",
            "action": widget.get("data-action", "") if widget else "",
            "cdata": widget.get("data-cdata", "") if widget else "",
            "rqdata": widget.get("data-rqdata", "") if widget else "",
            "data_s": widget.get("data-s", "") if widget else "",
            "invisible": widget.get("data-size") == "invisible" if widget else False,
            "enterprise": "recaptcha/enterprise.js" in lower,
            "token_application_allowed": not business_form,
            "explicit": "render=explicit" in lower}


def challenge_reason(response):
    info = challenge_info(response)
    if not info:
        return None
    if info["kind"] == "cloudflare":
        return CF_CHALLENGE_REASON
    labels = {"safeline": "雷池/SafeLine", "javascript": "JS/5秒盾", "turnstile": "Turnstile", "hcaptcha": "hCaptcha", "recaptcha": "reCAPTCHA", "generic": "人机/安全验证"}
    return f"检测到 {labels[info['kind']]} 验证页，已启用的浏览器/验证码方案未能完成，请人工验证后更新 Cookie"


def failure(result: dict, reason: str) -> dict:
    """Use the local refresh error protocol so failed fetches retain old members."""
    result["error"] = reason
    result["invite_status"]["reason"] = reason
    if reason == TWO_FACTOR_REQUIRED_REASON:
        result.update(access_state="two_factor", challenge_blocked=False)
        result["invite_status"]["can_invite"] = False
    if isinstance(reason, str) and reason.startswith("检测到") and "验证" in reason:
        result["challenge_blocked"] = True
    return result


def get(session: requests.Session, base_url: str, path: str, **kwargs) -> requests.Response:
    """所有专用处理器统一使用的相对路径请求。"""
    response = session.get(urljoin(base_url, path.lstrip("/")), timeout=(10, 30), **kwargs)
    _fix_encoding(response)
    return response


def _fix_encoding(response: requests.Response) -> None:
    """修正未声明编码的旧 PT 页面，避免中文表头解析失败。"""
    if (response.encoding or "").lower() not in ("", "iso-8859-1", "ascii"):
        return
    match = re.search(rb'charset=["\']?\s*([\w-]+)', response.content[:4096], re.IGNORECASE)
    if match:
        try:
            response.encoding = match.group(1).decode("ascii")
            return
        except UnicodeDecodeError:
            pass
    response.encoding = response.apparent_encoding or "utf-8"


def classify(response: requests.Response) -> Optional[str]:
    """将防护页、Cookie 失效和 HTTP 错误转换为用户可处理的原因。"""
    if getattr(response, "_nexus_challenge_error", None):
        return response._nexus_challenge_error
    blocked = challenge_reason(response)
    if blocked:
        return blocked
    kind = inspect_response(response)["kind"]
    if kind == "two_factor":
        return TWO_FACTOR_REQUIRED_REASON
    if kind == "login":
        return COOKIE_EXPIRED_REASON
    if response.status_code >= 500:
        return f"站点服务异常（HTTP {response.status_code}）"
    if response.status_code == 403:
        return "站点返回 403，可能是 Cookie 已失效或触发访问限制"
    if response.status_code >= 400:
        return f"请求失败（HTTP {response.status_code}）"
    return None


def detect_schema(html: str, site_url: str) -> Optional[str]:
    """Compatibility API: no non-Nexus fingerprint still returns None."""
    schema = inspect_html(html, site_url)["schema"]
    return None if schema == "nexusphp" else schema
