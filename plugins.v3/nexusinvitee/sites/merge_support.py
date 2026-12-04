"""Keep local member metadata while using the reference V3 network/parsers."""
import copy
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup

from ..challenge import ChallengeSession
from ..http_diagnostics import response_context
from ..invite_metadata import account_bonus_fields, compact_invite_result, invite_refusal
from ..site_access import (
    COOKIE_EXPIRED_REASON,
    TWO_FACTOR_REQUIRED_REASON,
    challenge_info,
    classify,
    failure,
)
from ..site_profile import inspect_response

try:
    from app.sdk.logging import logger
except ImportError:
    from app.log import logger


_EMPTY = (None, "", "-", "--", "未知", "N/A")
_LOCAL_FIELDS = {"level", "join_date", "last_seen", "seed_bonus", "seeding", "seeding_size", "seed_magic"}
_UNRESOLVED_SEND_REASONS = {"", "无法发送邀请，请手动查看原因", "发送邀请", "邀请"}


def merge_members(reference, local):
    """Join by member identity without dropping either parser's useful columns."""
    result = []
    indexes = {}
    for rows, custom in ((reference, False), (local, True)):
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            key = str(row.get("username") or row.get("email") or row.get("profile_url") or row.get("uid") or "").strip()
            if not key:
                continue
            if key not in indexes:
                indexes[key] = len(result)
                result.append(copy.deepcopy(row))
                continue
            existing = result[indexes[key]]
            for name, value in row.items():
                if value in _EMPTY:
                    continue
                if existing.get(name) in _EMPTY or (custom and name in _LOCAL_FIELDS and value not in {"0", "0 B", "0.00 B", 0}):
                    existing[name] = copy.deepcopy(value)
    return result


def merge_result(reference, local):
    reference = copy.deepcopy(reference or {})
    local = local or {}
    # Bonus-shop results have no invite_status wrapper.
    if "invite_status" not in reference and "invite_status" not in local:
        for key, value in local.items():
            if key not in reference or reference.get(key) in (None, "", 0):
                reference[key] = value
        return reference
    status = reference.setdefault("invite_status", {})
    custom_status = local.get("invite_status", {})
    for key, value in custom_status.items():
        if key == "can_invite" and key in status and status.get("reason"):
            continue
        if key not in status or status.get(key) in (None, "", 0):
            status[key] = value
    reference["invitees"] = merge_members(reference.get("invitees"), local.get("invitees"))
    if reference.get("invitees") or status.get("permanent_count") or status.get("temporary_count"):
        reference.pop("error", None)
    elif local.get("error") and not status.get("reason"):
        reference["error"] = local["error"]
        status["reason"] = local["error"]
    return reference


class RecordingSession:
    """Delegate every request, retaining only this site's responses for local policies."""

    def __init__(self, session):
        self.session = session
        self.responses = []
        self.home_response = None

    def __getattr__(self, name):
        return getattr(self.session, name)

    def get(self, url, *args, **kwargs):
        target = urlsplit(url)
        if target.path.rsplit("/", 1)[-1] == "invite.php" and ("type", "new") in parse_qsl(target.query):
            for previous, _ in reversed(self.responses):
                source = urlsplit(previous)
                if ((source.scheme, source.netloc, source.path) == (target.scheme, target.netloc, target.path)
                        and ("type", "new") not in parse_qsl(source.query)):
                    headers = requests.structures.CaseInsensitiveDict(kwargs.get("headers") or {})
                    headers.setdefault("Referer", previous)
                    kwargs["headers"] = headers
                    break
        response = self.session.get(url, *args, **kwargs)
        # Browser-recovered responses may have no PreparedRequest. Retain only
        # the navigation source needed to render this same page later.
        referer = requests.structures.CaseInsensitiveDict(kwargs.get("headers") or {}).get("Referer")
        if isinstance(referer, str):
            response._nexus_request_referer = referer
        if "page=" not in url:
            self.responses.append((url, response))
        return response


def apply_nexus_policies(handler, site_info, session, result):
    """Apply account rank and shop restrictions to the parsed invite status."""
    status = result.setdefault("invite_status", {})
    user_id = None
    invite_html = ""
    shop_html = ""
    fields = {}
    for url, response in session.responses:
        if response.status_code != 200:
            continue
        if "invite.php" in url:
            if not fields.get("bonus_label"):
                candidate = account_bonus_fields(BeautifulSoup(response.text, "html.parser"))
                if not fields or candidate.get("bonus") == fields["bonus"]:
                    fields.update(candidate)
            match = re.search(r"[?&]id=(\d+)", url)
            if match and user_id is None:
                user_id = match.group(1)
                invite_html = response.text
        if "mybonus.php" in url:
            shop_html = response.text
    if not fields.get("bonus_label") and session.home_response is not None and session.home_response.status_code == 200:
        home = account_bonus_fields(BeautifulSoup(session.home_response.text, "html.parser"))
        if not fields or home.get("bonus") == fields["bonus"]:
            fields.update(home)
    shop = handler._local_parse_bonus_shop(site_info.get("name", ""), shop_html) if shop_html else {}
    if shop.get("bonus_complete") and (not fields or shop["bonus"] == fields["bonus"]):
        fields["bonus"] = shop["bonus"]
        if shop.get("bonus_label"):
            fields.setdefault("bonus_label", shop["bonus_label"])
    status["bonus"] = fields.get("bonus")
    status.update(fields)
    result["bonus_complete"] = bool(fields)
    if shop_html:
        refusal = shop.get("purchase_refusal_reason")
        minimum = shop.get("min_class_required")
        if minimum and user_id:
            rank = handler._extract_current_user_rank(BeautifulSoup(invite_html, "html.parser"), user_id)
            if handler._get_rank_index(rank) < handler._get_rank_index(minimum):
                refusal = f"等级不足 (当前: {rank or '未知等级'}, 需: {minimum})"
        if refusal:
            status["can_invite"] = False
            status["reason"] = refusal
            status.update(cbp=0, cbt=0, mt_buyable=0)
        else:
            bonus = status.get("bonus") or 0
            permanent = status.get("permanent_invite_price", 0)
            temporary = status.get("temporary_invite_price", 0)
            status["cbp"] = int(bonus / permanent) if permanent else 0
            status["cbt"] = int(bonus / temporary) if temporary else 0
            status["mt_buyable"] = status["cbp"] + status["cbt"]
    if user_id and "pterclub.net" in site_info.get("url", "").lower():
        url = urljoin(site_info["url"], f"userdetails.php?id={user_id}")
        matches = [response for saved_url, response in session.responses if saved_url == url]
        response = matches[-1] if matches else session.get(url, timeout=(10, 30))
        if response.status_code == 200:
            soup = BeautifulSoup(response.text, "html.parser")
            if not soup.select_one('img[src*="pic/user_class/vip.png"], img[title*="挪威森林猫 VIP"], .VIP_Name'):
                status["can_invite"] = False
                status["reason"] = "需要 VIP (挪威森林猫) 等级才能发送邀请"
    return compact_invite_result(probe_disabled_invitation(handler, site_info, session, result))


def probe_disabled_invitation(handler, site_info, session, result):
    """Read the known NexusPHP send page once; never submit an invitation."""
    saved = list(session.responses)
    origin = urlsplit(site_info.get('url', ''))

    def use_send_page(page, requested_url, allow_browser=True):
        if page.status_code != 200:
            return compact_invite_result(result)
        final = urlsplit(page.url or requested_url)
        if (final.scheme, final.netloc) != (origin.scheme, origin.netloc):
            return compact_invite_result(result)
        reason = classify(page)
        if reason:
            result['access_state'] = 'login' if reason == COOKIE_EXPIRED_REASON else 'challenge'
            result['challenge_blocked'] = bool(challenge_info(page))
            result['site_profile'] = inspect_response(page)
            logger.warning(f"站点 {site_info.get('name', '')} 邀请页访问受限: {reason} | {response_context(page, 'GET', requested_url)}")
            return failure(result, reason)
        site_name = site_info.get('name', '')
        soup = BeautifulSoup(page.text, 'html.parser')
        explicit = invite_refusal(soup)
        available_form = soup.select_one(
            ':is(form[action*="takeinvite.php"], form[action*="invite.php"][action*="type=new"]) '
            ':is(input[type="submit"], button[type="submit"], button:not([type])):not([disabled])'
        )
        logger.debug(
            f"站点 {site_name} 邀请发送页解析: {response_context(page, 'GET', requested_url)}"
            f" | 编码={page.encoding or '自动'} | 正文字节数={len(page.content)}"
            f" | 提示表格={len(soup.select('td.embedded > h2 + table td.text'))}"
            f" | 明确限制={'有' if explicit else '无'} | 可用表单={'有' if available_form else '无'}"
        )
        current = result.setdefault('invite_status', {})
        if explicit and not available_form:
            current.update(can_invite=False, reason=explicit)
            logger.debug(f"站点 {site_name} 已从发送邀请页正文读取限制")
            return compact_invite_result(result)

        parsed = handler._parse_nexusphp_invite_page(site_name, page.text)
        status = parsed.get('invite_status', {})
        reason = status.get('reason') or ''
        if explicit and reason in _UNRESOLVED_SEND_REASONS:
            current.update(can_invite=False, reason=explicit)
        elif reason not in _UNRESOLVED_SEND_REASONS:
            permitted = status.get('can_invite') and (available_form or not re.match(r'(?:可用邀请数|永久[=：:])', reason))
            if explicit or permitted or re.search(r'只有|仅限|或以上|及以上|等级|等級|权限|关闭|不足|没有.*邀请|不能|不可|无法|不允许|上限|未达|不够', reason):
                current.update(can_invite=bool(status.get('can_invite')), reason=reason)

        if not available_form and (current.get('reason') or '') in _UNRESOLVED_SEND_REASONS:
            browser = session.session
            if (allow_browser and origin.hostname in ("uhddolby.com", "www.uhddolby.com")
                    and isinstance(browser, ChallengeSession) and browser.providers):
                logger.info(f"站点 {site_name} 发送页未提供可解析原因，使用已启用浏览器方案读取同一发送页")
                rendered, render_error = browser.render_page(page)
                if render_error:
                    logger.warning(f"站点 {site_name} 发送邀请页浏览器读取未完成: {render_error}")
                    access_reason = classify(rendered)
                    if access_reason in (COOKIE_EXPIRED_REASON, TWO_FACTOR_REQUIRED_REASON):
                        result['site_profile'] = inspect_response(rendered)
                        return failure(result, access_reason)
                else:
                    return use_send_page(rendered, requested_url, allow_browser=False)
            logger.debug(f"站点 {site_name} 发送邀请页未解析到具体限制")
        return compact_invite_result(result)

    for url, response in saved:
        parts = urlsplit(url)
        if parts.path.rsplit('/', 1)[-1] != 'invite.php' or (parts.scheme, parts.netloc) != (origin.scheme, origin.netloc):
            continue
        query = parse_qsl(parts.query, keep_blank_values=True)
        if any(key == 'type' and value == 'new' for key, value in query):
            return use_send_page(response, url)  # Reuse the fetched send response.
    for url, response in saved:
        parts = urlsplit(url)
        if response.status_code != 200 or parts.path.rsplit('/', 1)[-1] != 'invite.php':
            continue
        soup = BeautifulSoup(response.text, 'html.parser')
        disabled = soup.select_one('#invitenav [disabled], #invitenav .disabled, form[action*="invite.php"] [disabled], a[href*="invite.php"][aria-disabled="true"]')
        unresolved = result.get('invite_status', {}).get('reason') == '无法发送邀请，请手动查看原因'
        if not disabled and not unresolved:
            continue
        if (parts.scheme, parts.netloc) != (origin.scheme, origin.netloc):
            continue
        query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key not in ('type', 'page')]
        if not any(key == 'id' and value.isdigit() for key, value in query):
            continue
        target = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query + [('type', 'new')]), ''))
        try:
            page = session.get(target, timeout=(10, 30))
        except requests.RequestException:
            return compact_invite_result(result)
        return use_send_page(page, target)
    return compact_invite_result(result)
