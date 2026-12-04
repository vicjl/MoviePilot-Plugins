"""UNIT3D 体系站点邀请页解析。"""
import re
from typing import Any, Dict, Optional
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from . import _ISiteHandler
from ..site_access import classify, failure, get


_QUOTA = re.compile(
    r"(?:you have\s+(\d{1,12})\s+invite tokens?|你有\s*(\d{1,12})\s*[个個]\s*(?:邀请码|邀請碼)|"
    r"(?:invites?|邀[请請](?:名[额額])?)\s*[:：]\s*(\d{1,12}))", re.I
)
_EMAIL = re.compile(r"[^\s<>@]+@[^\s<>@]+")
_EMPTY = {"", "-", "—", "n/a", "无", "無"}
_HEADERS = {
    "email": {"email", "e-mail", "电子邮件", "電子郵件", "电子邮箱", "邮箱", "電郵"},
    "recipient": {"accepted by", "接受者", "接收者"},
    "accepted": {"accepted at", "接受于", "接受於", "接受时间", "接受時間"},
    "deleted": {"deleted on", "deleted at", "删除日期", "刪除日期"},
}


def _result():
    return {"invite_status": {"reason": "", "temporary_count": 0, "bonus": 0,
                              "permanent_invite_price": 0, "temporary_invite_price": 0}, "invitees": []}


def _quota(soup):
    for node in soup.select("h2, h3, p, li, dt, dd") or [soup]:
        text = node.get_text(" ", strip=True)
        match = _QUOTA.fullmatch(text)
        if match:
            return int(match[match.lastindex])
    return None


def _value(cell):
    if cell is None:
        return ""
    time = cell.find("time")
    text = (time.get("datetime") if time else "") or cell.get_text(" ", strip=True)
    return "" if text.strip().casefold() in _EMPTY else text.strip()


def _invitation(row, columns, site_url):
    cells = row.find_all("td", recursive=False)
    if not cells or max(columns.values()) >= len(cells):
        return None
    fields = {name: cells[i] for name, i in columns.items()}
    email = _value(fields["email"])
    if not _EMAIL.fullmatch(email):
        return None
    recipient = _value(fields.get("recipient"))
    accepted = _value(fields.get("accepted"))
    withdrawn = _value(fields.get("deleted"))
    status = "已撤回" if withdrawn else "已接受" if recipient or accepted else "已发送"
    member = {"username": recipient or email, "email": email, "uploaded": "", "downloaded": "",
              "ratio": "", "enabled": "Yes" if status == "已接受" else "No", "disabled_icon": False, "status": status}
    if recipient and (link := fields["recipient"].find("a", href=True)):
        try:
            profile = urlsplit(urljoin(site_url, link["href"]))
            base = urlsplit(site_url)
            if (profile.scheme in {"http", "https"} and profile.netloc.casefold() == base.netloc.casefold()
                    and re.fullmatch(r"/users/[^/]+/?", profile.path)):
                member["profile_url"] = profile.geturl()
        except ValueError:
            pass
    return member


class Unit3dHandler(_ISiteHandler):
    site_schema = "unit3d"
    _DOMAINS = ("aither.cc", "hawke.uno", "blutopia.", "fearnopeer.com", "reelflix.xyz",
                "onlyencodes.cc", "upload.cx", "lst.gg", "seedpool.org", "cinematik.net")

    @classmethod
    def match(cls, site_url: str) -> bool:
        return any(domain in (site_url or "").lower() for domain in cls._DOMAINS)

    @staticmethod
    def _username(html: str) -> Optional[str]:
        soup = BeautifulSoup(html, "html.parser")
        node = soup.select_one("a.top-nav__username, a.top-nav__username--highresolution, "
                               "a[href*='/general-settings'], a[href*='/hub/settings']")
        if node and node.get("href"):
            matched = re.search(r"/users/([^/?#]+)", node["href"])
            if matched:
                return matched.group(1)
        return None

    def parse_invite_page(self, site_info: Dict[str, Any], session: requests.Session) -> Dict[str, Any]:
        result = _result()
        url = site_info.get("url", "")
        try:
            home = get(session, url, "/")
        except requests.RequestException as err:
            return failure(result, f"访问首页失败：{err}")
        reason = classify(home)
        if reason:
            return failure(result, reason)
        username = self._username(home.text)
        if not username:
            return failure(result, "页面里找不到当前登录用户，Cookie 可能已失效")
        invite_page = None
        last_error = ""
        for path in (f"/users/{username}/invites", f"/users/{username}/hub/invites", "/invites"):
            try:
                candidate = get(session, url, path)
            except requests.RequestException as err:
                last_error = f"访问邀请页面失败：{err}"
                continue
            reason = classify(candidate)
            if candidate.status_code == 200 and reason is None:
                invite_page = candidate
                break
            if reason and candidate.status_code != 404:
                last_error = reason
        if invite_page is None:
            return failure(result, last_error or "该 UNIT3D 站点未开放邀请页面")
        return self.parse_invite_html(site_info, invite_page.text)

    def parse_invite_html(self, site_info, html_content):
        soup = BeautifulSoup(html_content, "html.parser")
        result = _result()
        count = _quota(soup)
        known_table = False
        incomplete = False
        for table in soup.find_all("table"):
            headers = [th.get_text(" ", strip=True).casefold() for th in table.select("tr:first-child > th")]
            columns = {field: i for i, header in enumerate(headers)
                       for field, aliases in _HEADERS.items() if header in aliases}
            identified = "email" in columns and bool(columns.keys() & {"recipient", "accepted"})
            if not identified and (headers or count is None):
                continue
            known_table |= identified
            for row in table.select("tr"):
                if not identified:
                    cells = row.find_all("td", recursive=False)
                    if len(cells) != 2 or _value(cells[1]).casefold() not in {"pending", "待接受", "待确认", "待確認"}:
                        continue
                    columns = {"email": 0}
                member = _invitation(row, columns, site_info.get("url") or "")
                if member:
                    result["invitees"].append(member)
                    known_table = True
                elif identified and row.find("td") and not row.find("td", colspan=True):
                    incomplete = True
        if count is None and not known_table:
            return failure(result, "未找到可识别的邀请记录或邀请名额")
        result["quota_complete"] = count is not None
        if count is None:
            result["invite_status"]["reason"] = "此页未显示可用邀请名额"
        else:
            result["invite_status"].update(permanent_count=count, can_invite=count > 0,
                                           reason=f"可用邀请数: 永久={count}" if count else "当前没有可用邀请名额")
        if incomplete or not known_table or soup.select_one('nav.pagination a[rel~="next"], nav.pagination a[rel~="prev"]'):
            result.update(invitees_complete=False, invitees_error="当前页面未包含完整成员列表")
        return result
