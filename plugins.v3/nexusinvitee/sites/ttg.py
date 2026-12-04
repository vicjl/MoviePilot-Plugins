"""TTG（totheglory.im）邀请页解析。"""
from __future__ import annotations

import re
from typing import Any

import requests
from bs4 import BeautifulSoup

from ..invite_metadata import account_bonus_fields, invite_refusal
from ..site_access import classify, failure, get
from . import _ISiteHandler


class TtgHandler(_ISiteHandler):
    site_schema = "ttg"

    @classmethod
    def match(cls, site_url: str) -> bool:
        return "totheglory.im" in (site_url or "").lower()

    def parse_invite_page(self, site_info: dict[str, Any], session: requests.Session) -> dict[str, Any]:
        url = site_info.get("url", "")
        result = {"invite_status": self._invite_status(), "invitees": []}
        try:
            page = get(session, url, "invite.php")
        except requests.RequestException as err:
            detail = getattr(err, "_nexus_diagnostic", None) or str(err)
            return failure(result, f"访问邀请页面失败：{detail}")
        reason = classify(page)
        if reason:
            return failure(result, reason)

        result["invite_status"] = self._invite_status(BeautifulSoup(page.text, "html.parser"))
        result["bonus_complete"] = result["invite_status"]["bonus"] is not None
        try:
            recall = get(session, url, "inviterecover.php")
        except requests.RequestException:
            result.update(invitees_complete=False, invitees_error="邀请回收页请求失败")
            return result

        reason = classify(recall)
        if reason:
            result.update(invitees_complete=False, invitees_error=f"邀请回收页：{reason}")
            return result

        members = self._parse_members(BeautifulSoup(recall.text, "html.parser"))
        if members is None:
            result.update(invitees_complete=False, invitees_error="邀请回收页未找到可识别的成员表")
        else:
            result.update(invitees_complete=True, invitees=members)
        return result

    def parse_invite_html(self, site_info, html_content):
        soup = BeautifulSoup(html_content, "html.parser")
        members = self._parse_members(soup)
        status = self._invite_status(soup)
        return {"invite_status": status, "invitees": members or [], "invitees_complete": members is not None,
                "bonus_complete": status["bonus"] is not None}

    @staticmethod
    def _invite_status(soup=None):
        status = {"can_invite": False, "reason": "", "permanent_count": 0, "temporary_count": 0,
                  "bonus": None, "permanent_invite_price": 0, "temporary_invite_price": 0}
        if soup is None:
            return status
        scope = soup.select_one("#info_block, #userinfo, td.bottom") or soup
        count = re.search(r"(?:邀请|invites?)\s*[:：]\s*(\d+)", scope.get_text(" "), re.IGNORECASE)
        permanent = int(count.group(1)) if count else 0
        reason = invite_refusal(soup)
        status.update(permanent_count=permanent, can_invite=not reason and permanent > 0)
        if reason:
            status["reason"] = reason
        elif permanent:
            status["reason"] = f"可用邀请数: 永久={permanent}"
        else:
            status["reason"] = "当前没有可用邀请名额" if count else "站点邀请页未显示可用名额"
        status.update(account_bonus_fields(soup))
        return status

    @staticmethod
    def _parse_members(soup):
        from .nexusphp import NexusPhpHandler

        # Reuse the scoped parser's table signal to distinguish an empty list from a missing list.
        members = NexusPhpHandler._parse_member_table(soup)
        if members is not None:
            return members

        # Older TTG pages expose only a numbered name list.
        for table in soup.select("table"):
            rows = [row for row in table.select("tr") if row.find_parent("table") is table]
            if not rows:
                continue
            headers = [cell.get_text(strip=True).casefold() for cell in rows[0].find_all(["th", "td"], recursive=False)]
            user_index = next((i for i, label in enumerate(headers) if label in {"用户名", "username"}), None)
            if user_index is None or not set(headers) & {"编号", "id", "uid"}:
                continue
            members = []
            for row in rows[1:]:
                cells = row.find_all(["td", "th"], recursive=False)
                if user_index < len(cells) and (name := cells[user_index].get_text(strip=True)):
                    members.append({"username": name, "email": "", "uploaded": "", "downloaded": "",
                                    "ratio": "", "enabled": "Yes", "status": "已确认"})
            return members
        return None
