"""Gazelle 体系站点的邀请与被邀请人解析。"""
import re
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from . import _ISiteHandler
from ..site_access import classify, failure, get

_BONUS_LABEL = r"(?:[积積]分(?:余额|餘額)?|魔力(?:值|豆)?|bonus(?:\s+(?:points?|credits?|balance))?|(?:seed\s+)?points?|credits?)"
_AMOUNT = r"(?:[0-9]{1,3}(?:[, \u00a0\u2009\u202f][0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
_PROFILE_BALANCE = re.compile(
    rf"({_BONUS_LABEL})\s*[:：]\s*({_AMOUNT})(?:\s+(?:\[\s*)?(?:history|历史|歷史)(?:\s*\])?)?", re.I,
)
_NAV_BALANCE = re.compile(rf"({_BONUS_LABEL})\s*[:：]?\s*[(（]\s*({_AMOUNT})\s*[)）]", re.I)
_OWN_PROFILE_LINKS = "#nav_userinfo a[href], #userinfo_username a.username[href]"
_INVITE_COUNT = re.compile(
    r"(?:available\s+invites?|invites?|可用邀[请請]|邀[请請](?:名[额額])?)\s*"
    r"(?:[:：]\s*|[（(]\s*|\s+)([0-9]{1,9})\s*[)）]?", re.I,
)
_COLUMNS = {
    "username": ("username", "user", "用户名", "用戶名", "用户", "用戶"),
    "email": ("email", "email address", "e-mail", "邮箱", "郵箱", "電子郵件"),
    "uploaded": ("uploaded", "upload", "上传", "上傳", "上传量", "上傳量"),
    "downloaded": ("downloaded", "download", "下载", "下載", "下载量", "下載量"),
    "ratio": ("ratio", "share ratio", "分享率"),
    "join_date": ("joined", "join date", "registered", "注册时间", "註冊時間"),
    "last_seen": ("last seen", "last active", "last access", "最近活动", "最近活動"),
}


def _balance(nodes, *patterns):
    for node in nodes:
        text = node.get_text(" ", strip=True)
        for pattern in patterns:
            if match := pattern.fullmatch(text):
                value = re.sub(r"[,\s]", "", match[2])
                if len(value) <= 64:
                    return {"bonus": float(value) if "." in value else int(value), "bonus_label": match[1]}
    return None


def _profile_url(href, source_url, site_url):
    """Only a same-site user.php link with an account ID can supply statistics."""
    try:
        target, site = urlsplit(urljoin(source_url, href)), urlsplit(site_url)
        query = parse_qs(target.query, keep_blank_values=True)
        ids = query.get("id", [])
        if (target.scheme not in ("http", "https") or not target.hostname or target.username is not None
                or (target.scheme, target.netloc.lower()) != (site.scheme, site.netloc.lower())
                or target.path.rsplit("/", 1)[-1] != "user.php" or "action" in query
                or len(ids) != 1 or not re.fullmatch(r"[1-9][0-9]*", ids[0])):
            return None
        return target._replace(query=f"id={ids[0]}", fragment="").geturl()
    except ValueError:
        return None


def _nav_bonus(soup):
    bonus = _balance(soup.select("#userinfo #nav_bonus"), _NAV_BALANCE, _PROFILE_BALANCE)
    if bonus is not None:
        return bonus
    return _balance(soup.select("#userinfo #userinfo_stats > li"), _NAV_BALANCE, _PROFILE_BALANCE)


def _profile_bonus(soup):
    bonus = _balance(soup.select(".box_userinfo_stats li"), _PROFILE_BALANCE)
    if bonus is not None:
        return bonus
    for heading in soup.select(".sidebar .box > .head"):
        if heading.get_text(" ", strip=True).casefold() == "stats":
            bonus = _balance(heading.parent.select(":scope > ul.stats > li"), _PROFILE_BALANCE)
            if bonus is not None:
                return bonus
    return None


def _owner_bonus(site_url, session, pages):
    # Prefer the account link on the invitation page, then reuse the entry page.
    owner_url = next((
        target for soup, source_url in pages for link in soup.select(_OWN_PROFILE_LINKS)
        if (target := _profile_url(link["href"], source_url, site_url))
    ), None)
    if owner_url:
        profile = next((
            soup for soup, source_url in pages if _profile_url(source_url, source_url, site_url) == owner_url
        ), None)
        if profile is None:
            try:
                response = get(session, site_url, owner_url, allow_redirects=False)
            except requests.RequestException:
                response = None
            if (response is not None and response.status_code == 200
                    and _profile_url(response.url or owner_url, owner_url, site_url) == owner_url
                    and not classify(response)):
                profile = BeautifulSoup(response.text, "html.parser")
        if profile is not None:
            bonus = _profile_bonus(profile)
            if bonus is None:
                bonus = _nav_bonus(profile)
            if bonus is not None:
                return bonus
    return next((value for soup, _ in pages if (value := _nav_bonus(soup)) is not None), None)


class GazelleHandler(_ISiteHandler):
    site_schema = "gazelle"

    @classmethod
    def match(cls, site_url: str) -> bool:
        try:
            host = urlsplit(site_url or "").hostname or ""
        except ValueError:
            return False
        return (any(host == domain or host.endswith(f".{domain}") for domain in ("dicmusic.com", "jpopsuki.eu"))
                or any(domain in host for domain in ("redacted", "orpheus", "opsfet")))

    @staticmethod
    def _result() -> Dict[str, Any]:
        return {"invite_status": {"can_invite": False, "reason": "", "permanent_count": 0,
                                  "temporary_count": 0, "bonus": None,
                                  "permanent_invite_price": 0, "temporary_invite_price": 0},
                "invitees": []}

    @staticmethod
    def _invitees(soup: BeautifulSoup) -> Optional[List[Dict[str, Any]]]:
        for table in soup.select("table.invite_table") or soup.select("table"):
            rows = [row for row in table.find_all("tr") if row.find_parent("table") is table]
            for first, row in enumerate(rows):
                labels = [cell.get_text(" ", strip=True).strip(" ↑↓▲▼").casefold()
                          for cell in row.find_all(["td", "th"], recursive=False)]
                columns = {key: labels.index(label) for key, aliases in _COLUMNS.items()
                           for label in aliases if label in labels}
                if "username" in columns and len(columns) >= 2:
                    break
            else:
                continue
            invitees = []
            for row in rows[first + 1:]:
                cells = row.find_all("td", recursive=False)
                if len(cells) <= max(columns.values()):
                    continue
                record = {key: cells[columns[key]].get_text(" ", strip=True) if key in columns else ""
                          for key in _COLUMNS}
                profile = cells[columns["username"]].select_one('a[href*="user.php?"]')
                if profile:
                    record["username"] = profile.get_text(" ", strip=True)
                    record["profile_url"] = profile["href"]
                if record["username"]:
                    invitees.append({**record, "enabled": "Yes", "status": "已确认"})
            if invitees or "invite_table" in table.get("class", []):
                return invitees
        return None

    def parse_invite_page(self, site_info: Dict[str, Any], session: requests.Session,
                          *, home_response=None) -> Dict[str, Any]:
        result, url = self._result(), site_info.get("url", "")
        try:
            page = get(session, url, "user.php?action=invite")
        except requests.RequestException as err:
            return failure(result, f"访问邀请页面失败：{err}")
        reason = classify(page)
        if reason:
            return failure(result, reason)
        soup = BeautifulSoup(page.text, "html.parser")
        pages = [(soup, page.url or urljoin(url, "user.php?action=invite"))]
        if home_response is not None and home_response.status_code == 200:
            pages.append((BeautifulSoup(home_response.text, "html.parser"), home_response.url or url))
        return self._parse_invite(soup, _owner_bonus(url, session, pages))

    def parse_invite_html(self, site_info, html_content):
        soup = BeautifulSoup(html_content, "html.parser")
        return self._parse_invite(soup, _nav_bonus(soup))

    def _parse_invite(self, soup, bonus):
        result = self._result()
        permanent = None
        for item in soup.select("#nav_invite, #userinfo a[href*='action=invite'], p, .box > .head"):
            count = _INVITE_COUNT.fullmatch(item.get_text(" ", strip=True))
            if count:
                permanent = int(count[1])
                break
        if permanent is None and (count := _INVITE_COUNT.fullmatch(soup.get_text(" ", strip=True))):
            permanent = int(count[1])
        can_send = False
        for field in soup.select("input[name='email']:not([disabled])"):
            form = field.find_parent("form")
            if (form is None or form.get("name") == "invite" or form.select_one("input[value='take_invite']")
                    or (not form.get("action") and not form.get("name") and permanent is not None)):
                can_send = True
                break
        status = result["invite_status"]
        if permanent is None:
            status.pop("permanent_count")
            status["reason"] = "页面未显示剩余邀请名额"
        else:
            status["permanent_count"] = permanent
            status["reason"] = f"可用邀请数: 永久={permanent}" if permanent else "当前没有可用邀请名额"
        if bonus is not None:
            status.update(bonus)
        status["can_invite"] = can_send and permanent != 0
        result["quota_complete"] = permanent is not None
        invitees = self._invitees(soup)
        result["invitees"] = invitees or []
        result["invitees_complete"] = invitees is not None
        result["bonus_complete"] = bonus is not None
        return result
