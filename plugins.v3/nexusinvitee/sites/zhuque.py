"""朱雀 TNode 邀请历史及当前账号资料。"""
import math
import time
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from ..site_access import classify, failure
from ..site_profile import is_zhuque_url
from ..utils import SiteHelper
from . import _ISiteHandler


def _uint(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 20:
        return int(value)
    return None


def _invite_status(quota, sendable):
    status = {"temporary_count": 0}
    if quota is not None:
        status["permanent_count"] = quota
        status["can_invite"] = quota > 0 or sendable
        status["reason"] = f"可用邀请 {quota} 个，最低发送等级为元婴"
    else:
        status["reason"] = "页面未显示可用邀请名额"
    if sendable:
        status.update(can_invite=True, reason="有已创建且尚可发送的邀请，最低发送等级为元婴")
    return status


def _api_data(session, site_url, path, token):
    try:
        response = session.get(urljoin(site_url, path), headers={
            "X-CSRF-TOKEN": token, "Accept": "application/json",
        }, timeout=(10, 30), allow_redirects=False)
    except requests.RequestException as exc:
        raise ValueError(f"朱雀接口请求失败（{type(exc).__name__}）") from exc
    if response.status_code != 200:
        raise ValueError(classify(response) or f"朱雀接口未返回数据（HTTP {response.status_code}），请检查站点 Cookie")
    try:
        payload = response.json()
    except ValueError:
        raise ValueError(classify(response) or "朱雀接口未返回 JSON，请检查站点 Cookie") from None
    if not isinstance(payload, dict) or payload.get("status") != 200:
        raise ValueError("朱雀接口未授权或未成功返回，请检查站点 Cookie 和访问权限")
    if not isinstance(payload.get("data"), dict):
        raise TypeError("朱雀接口缺少数据")
    return payload["data"]


def _member(row):
    user = row.get("user")
    if user is None:
        return None
    if not isinstance(user, dict):
        raise TypeError("朱雀邀请历史中的受邀用户格式异常")
    name = user.get("username")
    if not isinstance(name, str) or not name.strip():
        if not user:
            return None
        raise ValueError("朱雀邀请历史缺少受邀用户名")
    member = {"username": name.strip(), "enabled": "Yes", "status": "已注册"}
    if user.get("banned") in (1, "1"):
        member.update(enabled="No", status="已封禁", disabled_icon=True)
    elif user.get("status") in (0, "0"):
        member.update(enabled="No", status="待激活", disabled_icon=False)
    if isinstance(row.get("email"), str):
        member["email"] = row["email"].strip()
    uid = _uint(user.get("id"))
    if uid:
        member.update(id=str(uid), profile_url=f"/user/info/{uid}")
    rank = user.get("class") or user.get("_class")
    if isinstance(rank, dict) and isinstance(rank.get("name"), str):
        member["level"] = rank["name"]
    upload, download = _uint(user.get("upload")), _uint(user.get("download"))
    for key, amount in (("uploaded", upload), ("downloaded", download)):
        if amount is not None:
            member[key] = SiteHelper.format_size(amount)
    if upload is not None and download is not None:
        if download:
            member["ratio"] = f"{upload / download:.3f}"
        elif upload:
            member["ratio"] = "∞"
    for key, field in (("join_date", "regTime"), ("last_seen", "lastActivity")):
        stamp = _uint(user.get(field))
        if stamp:
            member[key] = SiteHelper.format_timestamp(stamp)
    return member


def _invite_result(data):
    history = data.get("history")
    if not isinstance(history, list):
        raise TypeError("朱雀邀请接口缺少邀请历史")
    members = []
    sendable = False
    now = int(time.time())
    lifetime = _uint(data.get("invalidTime"))
    for row in history:
        if not isinstance(row, dict) or not any(key in row for key in ("user", "create_time", "send_time", "email", "secret")):
            raise ValueError("朱雀邀请历史格式异常")
        member = _member(row)
        if member is not None:
            members.append(member)
        elif not row.get("email") and not row.get("send_time") and lifetime:
            created = _uint(row.get("create_time"))
            if created and 0 <= now - created <= lifetime:
                sendable = True
    quota = _uint(data.get("num"))
    return {"invite_status": _invite_status(quota, sendable), "invitees": members,
            "quota_complete": quota is not None, "invitees_complete": True, "bonus_complete": False}


class ZhuqueHandler(_ISiteHandler):
    site_schema = "zhuque"
    match = staticmethod(is_zhuque_url)

    def parse_invite_html(self, site_info, html_content):
        soup = BeautifulSoup(html_content, "html.parser")
        summary = {}
        for label in soup.select(".ant-descriptions-item-label"):
            value = label.find_next_sibling(class_="ant-descriptions-item-content")
            if value:
                summary[label.get_text(strip=True)] = value.get_text(" ", strip=True)
        quota = _uint(summary.get("可用邀请"))
        members = []
        complete = sendable = False
        for header in soup.select("table > thead > tr"):
            columns = {cell.get_text(strip=True): i for i, cell in enumerate(header.find_all("th", recursive=False))}
            if not {"受邀用户", "发送时间", "受邀邮箱"}.issubset(columns):
                continue
            table = header.find_parent("table")
            rows = table.select(":scope > tbody > tr")
            for row in rows:
                if row.get("aria-hidden") == "true" or "ant-table-measure-row" in row.get("class", []):
                    continue
                if "ant-table-placeholder" in row.get("class", []) or row.select_one(".ant-empty"):
                    complete = True
                    continue
                cells = row.find_all("td", recursive=False)
                if len(cells) <= max(columns.values()):
                    complete = False
                    break
                complete = True
                recipient = cells[columns["受邀用户"]]
                # TNode's Username component appends badges after the account name.
                name = recipient.select_one(".ant-space-item span") or recipient
                username = name.get_text(" ", strip=True)
                if username in ("", "-", "—"):
                    if "操作" in columns and any(a.get_text(strip=True) == "发送" for a in cells[columns["操作"]].select("a")):
                        sendable = True
                    continue
                member = {"username": username, "status": "已注册", "enabled": "Yes"}
                for title, key in (("受邀邮箱", "email"), ("上传量", "uploaded"), ("下载量", "downloaded")):
                    if title in columns:
                        text = cells[columns[title]].get_text(" ", strip=True)
                        if text not in ("", "-", "—"):
                            member[key] = text
                members.append(member)
            break
        result = {"invite_status": _invite_status(quota, sendable), "invitees": members,
                  "quota_complete": quota is not None, "invitees_complete": complete, "bonus_complete": False}
        if quota is None and not complete:
            return failure(result, "未找到完整的朱雀邀请数据，请导入登录后已加载的邀请页 HTML")
        return result

    def parse_invite_page(self, site_info, session, *, home_response=None):
        url = site_info["url"]
        try:
            if home_response is None:
                home_response = session.get(url, timeout=(10, 30))
            reason = classify(home_response)
            if reason:
                raise ValueError(reason)
            soup = BeautifulSoup(home_response.text, "html.parser")
            meta = soup.select_one('meta[name="x-csrf-token"][content]')
            token = meta["content"].strip() if meta else ""
            if not token:
                raise ValueError("朱雀页面缺少 CSRF 令牌，请检查站点地址和 Cookie")
            data = _api_data(session, url, "/api/invite/get", token)
            result = _invite_result(data)
        except (ValueError, TypeError, requests.RequestException) as exc:
            reason = f"访问朱雀页面失败（{type(exc).__name__}）" if isinstance(exc, requests.RequestException) else str(exc)
            return failure({"invite_status": {"can_invite": False}, "invitees": []}, reason)

        # The account balance is independent of a successfully read invitation list.
        try:
            owner = _api_data(session, url, "/api/user/getMainInfo", token)
            bonus = float(owner["bonus"])
            if not isinstance(owner["bonus"], bool) and math.isfinite(bonus) and bonus >= 0:
                result["invite_status"].update(bonus=bonus, bonus_label="灵石")
                result["bonus_complete"] = True
        except (KeyError, ValueError, TypeError, OverflowError):
            pass
        return result
