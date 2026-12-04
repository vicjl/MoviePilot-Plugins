"""Parse HHClub's invitation grids while retaining its existing request flow."""

import re
from urllib.parse import parse_qs, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup, NavigableString, Tag

from ..invite_metadata import column_name, member_email, member_level, rank_palette, supplement_account_bonus
from ..parsing import sanitize_invitees
from ..site_access import classify, failure
from .reference.hhclub import HHClubHandler as _ReferenceHandler

_GRID_CLASS = re.compile(r"(?:^|\s)grid-cols-")
_CONFIRM_ACTION = re.compile(r"(?:^|/)takeconfirm\.php(?:[?#]|$)", re.IGNORECASE)
_EMPTY_LIST = re.compile(r"\s*(?:没有|沒有|暂无|暫無)被邀者[。.!！]?\s*")
_MEMBER_LAYOUT_ERROR = "邀请页未找到可识别的成员列表"
_COLUMN_FIELDS = {
    column_name(label): field
    for field, labels in {
        "username": ("用户名", "用户", "username", "user"),
        "email": ("邮箱", "邮件", "email", "e-mail"),
        "uploaded": ("上传", "上传量", "upload", "uploaded"),
        "downloaded": ("下载", "下载量", "download", "downloaded"),
        "ratio": ("分享率", "ratio"),
        "seeding": ("做种数", "当前做种数", "seeding", "seeding count"),
        "seeding_size": ("做种体积", "当前做种体积", "size", "seeding size"),
        "seed_magic": ("纯做种时魔", "当前纯做种时魔", "seed magic", "magic"),
        "seed_bonus": ("后宫加成", "後宮加成", "bonus", "invitee bonus"),
        "last_seed_report": ("最后做种汇报时间", "最后做种", "last seed", "last seed report"),
        "status": ("状态", "status"),
        "enabled": ("启用", "enabled"),
        "level": ("等级", "level", "class"),
    }.items()
    for label in labels
}


class _MemberListSession:
    """Track the final listing request without retaining every fetched page."""

    def __init__(self, session):
        self.session = session
        self.requests = 0
        self.url = ""
        self.response = None
        self.error = None

    def get(self, url, **kwargs):
        target = urlsplit(url)
        if target.path.rsplit("/", 1)[-1] != "invite.php" or parse_qs(target.query).get("menu") != ["invitee"]:
            return self.session.get(url, **kwargs)
        self.requests += 1
        self.url = url
        self.response = None
        self.error = "获取憨憨成员列表失败"
        self.response = self.session.get(url, **kwargs)
        self.error = classify(self.response)
        if self.error:
            raise requests.RequestException(self.error)
        return self.response


def _columns(header):
    labels = []
    for child in header.children:
        if isinstance(child, Tag):
            labels.append(child.get_text(" ", strip=True))
        elif type(child) is NavigableString and child.strip():
            # HHClub renders 后宫加成 as a direct text node, which is a CSS grid cell.
            labels.append(str(child))
    return [_COLUMN_FIELDS.get(column_name(label)) for label in labels]


def _member(row, columns, site_url, palette):
    cells = row.find_all("div", recursive=False)
    if len(cells) != len(columns):
        return None

    member = {field: cell.get_text(" ", strip=True) for field, cell in zip(columns, cells) if field}
    username_cell = cells[columns.index("username")]
    link = username_cell.select_one('a[href*="userdetails.php"]') or username_cell.find("a", href=True)
    if link is not None:
        member["username"] = link.get_text(strip=True)
        try:
            href = urljoin(site_url, link["href"])
            if urlsplit(href).scheme in ("", "http", "https"):
                member["profile_url"] = href
        except ValueError:
            pass
    if not member["username"]:
        return None
    if "email" in columns:
        member["email"] = member_email(cells[columns.index("email")])
    if not member.get("level"):
        member["level"] = member_level(username_cell, palette)

    disabled = (
        bool({"rowbanned", "banned", "disabled"}.intersection(row.get("class", ())))
        or bool(row.select_one('img.disabled, img[alt="Disabled" i]'))
        or bool(re.search(r"\bbanned\b|\bdisabled\b|禁用|封禁|禁止", member.get("status", ""), re.IGNORECASE))
        or member.get("enabled", "").casefold() in {"no", "否", "未启用", "未啟用"}
    )
    member["enabled"] = "No" if disabled else "Yes"
    if not member.get("status"):
        member["status"] = "已禁用" if disabled else "已确认"
    if member.get("ratio", "").casefold() in {"inf", "inf.", "infinite", "∞"}:
        member["ratio"] = "∞"
    return member


class HHClubHandler(_ReferenceHandler):
    site_schema = "hhclub"

    def parse_invite_page(self, site_info, session):
        listing = _MemberListSession(session)
        result = super().parse_invite_page(site_info, listing)
        if not listing.requests:
            return result

        if listing.error:
            if listing.requests == 1:
                return failure(result, listing.error)
            result.update(invitees_complete=False, invitees_error=f"成员列表分页未完成，{listing.error}")
            return result

        supplement_account_bonus(result, listing.response.text)
        if listing.requests == 1 and result["invitees"]:
            result["invitees_complete"] = True
            return result

        # The inherited pagination logic only returns rows. Verify that its
        # final page was a recognized list before replacing cached members.
        response = listing.response
        final_page = self._parse_hhclub_invitee_page(site_info.get("name", ""), response.url or listing.url, response.text)
        result["invitees_complete"] = final_page["invitees_complete"]
        if final_page.get("invitees_error"):
            result["invitees_error"] = final_page["invitees_error"]
        return result

    def _parse_hhclub_invitee_page(self, site_name, site_url, html_content):
        soup = BeautifulSoup(html_content, "html.parser")
        content = soup.find(id="mainContent") or soup
        for header in content.find_all("div", class_=_GRID_CLASS):
            columns = _columns(header)
            if "username" not in columns or not {"uploaded", "downloaded", "ratio"}.intersection(columns):
                continue
            form = header.find_next_sibling("form", action=_CONFIRM_ACTION)
            if form is not None:
                rows = form.find_all("div", class_=_GRID_CLASS)
            else:
                rows = header.find_next_siblings("div", class_=_GRID_CLASS)
            if not rows:
                continue

            palette = rank_palette(soup)
            members = [_member(row, columns, site_url, palette) for row in rows]
            if all(member is not None for member in members):
                return {"invitees": sanitize_invitees(members), "invitees_complete": True}

        if content.find(string=lambda text: type(text) is NavigableString and bool(_EMPTY_LIST.fullmatch(text))):
            return {"invitees": [], "invitees_complete": True}
        return {"invitees": [], "invitees_complete": False, "invitees_error": _MEMBER_LAYOUT_ERROR}

    def parse_invite_html(self, site_info, html_content):
        site_name = site_info.get("name", "")
        members = self._parse_hhclub_invitee_page(site_name, site_info.get("url", ""), html_content)
        result = {
            "invite_status": {
                **self._parse_hhclub_homepage(site_name, html_content),
                **self._check_hhclub_invite_permission(site_name, html_content),
                "bonus": 0,
                "permanent_invite_price": 0,
                "temporary_invite_price": 0,
            },
            **members,
        }
        return supplement_account_bonus(result, html_content)
