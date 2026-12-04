"""Shared offline HTML import entry point for local UI and V3 handlers."""
import requests
from bs4 import BeautifulSoup

from .invite_metadata import compact_invite_result
from .module_loader import ModuleLoader
from .parsing import sanitize_invitees
from .site_access import challenge_info, classify, detect_schema, failure
from .site_profile import DYNAMIC_REASON, inspect_response, missing_site_parser


def parse_manual_html(site_info, html_content, handlers=None):
    if not isinstance(html_content, str) or not html_content.strip():
        return {"error": "HTML 内容为空", "invite_status": {}, "invitees": []}
    page = requests.Response()
    page.status_code = 200
    page.encoding = "utf-8"
    page.url = site_info.get("url", "")
    page._content = html_content.encode("utf-8")
    profile = inspect_response(page)
    handlers = handlers or ModuleLoader.load_site_handlers()
    schema = detect_schema(html_content, site_info.get("url", ""))
    handler = ModuleLoader.get_handler_for_schema(schema, handlers)
    if handler is None:
        handler = ModuleLoader.get_handler_for_site(site_info.get("url", ""), handlers)
    parser_available = profile["schema"] == "nexusphp" or (handler is not None and hasattr(handler, "parse_invite_html") and getattr(handler, "site_schema", "") != "nexusphp")
    reason = classify(page)
    missing_parser = missing_site_parser(profile, parser_available=parser_available, rendered=bool(profile["frontend"]))
    if missing_parser and not challenge_info(page) and page.status_code < 400:
        return missing_parser
    if reason:
        return failure({"invite_status": {"can_invite": False}, "invitees": []}, reason)
    if profile["kind"] in ("dynamic_shell", "dynamic_page"):
        reason = DYNAMIC_REASON + "；导入文件只有前端页面，手动导入不会执行 JavaScript"
        return {"error": reason, "structure_tag": "dynamic_unresolved", "site_profile": profile,
                "invite_status": {"can_invite": False, "reason": reason}, "invitees": []}
    if handler is None or not hasattr(handler, "parse_invite_html"):
        from .sites.nexusphp import NexusPhpHandler
        handler = NexusPhpHandler()
    result = handler.parse_invite_html(site_info, html_content)
    if not isinstance(result, dict):
        return {"error": "解析器返回了无效数据", "invite_status": {}, "invitees": []}
    result["invitees"] = sanitize_invitees(result.get("invitees", []))
    status = result.get("invite_status", {})
    if not result["invitees"] and not status.get("permanent_count") and not status.get("temporary_count"):
        soup = BeautifulSoup(html_content, "html.parser")
        text = soup.get_text(" ", strip=True)
        if hasattr(handler, "_validate_nexusphp_structure") and not handler._validate_nexusphp_structure(soup):
            if not any(word in text for word in ("邀请", "Invite", "invite")):
                result["error"] = "未能提取有效的邀请页面数据，请检查 HTML 内容"
    return compact_invite_result(result)
