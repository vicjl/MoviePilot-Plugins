# plugins/nexusinvitee/sites/hdkylin.py
"""
麒麟(HDKylin)站点处理器
"""
import re
from typing import Dict, Any, List, Optional
from urllib.parse import parse_qs, urljoin, urlsplit
import traceback

import requests
from bs4 import BeautifulSoup

try:
    from app.sdk.logging import logger
except ImportError:
    from app.log import logger



from .reference.hdkylin import HdkylinHandler as _ReferenceHandler
from .merge_support import RecordingSession, merge_members, probe_disabled_invitation
from ..invite_metadata import compact_invite_result, supplement_account_bonus
from ..site_access import classify

class HdkylinHandler(_ReferenceHandler):
    site_schema = "hdkylin"

    def parse_invite_page(self, site_info, session):
        recorded = RecordingSession(session)
        result = super().parse_invite_page(site_info, recorded)
        # The vendor's listing branch still contains a TODO, and its send-page
        # parser may replace members with an empty table. Reuse actual listings.
        members = []
        for url, page in recorded.responses:
            parts = urlsplit(url)
            if parts.path.rsplit('/', 1)[-1] != 'invite.php' or 'new' in parse_qs(parts.query).get('type', []):
                continue
            if page.status_code == 200 and classify(page) is None:
                if not result["invite_status"].get("bonus_label"):
                    supplement_account_bonus(result, page.text)
                members = merge_members(members, self._parse_invitee_table(site_info.get('name', ''), page.text, site_info.get('url', '')))
        if members:
            result['invitees'] = merge_members(result.get('invitees', []), members)
            logger.info(f"站点 {site_info.get('name', '')} 从已获取的邀请列表响应解析到 {len(result['invitees'])} 个成员")
        return compact_invite_result(probe_disabled_invitation(self, site_info, recorded, result))

    def _parse_nexusphp_invite_page(self, site_name: str, html_content: str, is_next_page: bool = False) -> Dict[str, Any]:
        """
        统一的解析入口，供API和手动导入使用
        """
        result = {
            "invite_status": {
                "can_invite": False,
                "reason": "",
                "permanent_count": 0,
                "temporary_count": 0,
                "bonus": 0,
                "permanent_invite_price": 0,
                "temporary_invite_price": 0
            },
            "invitees": []
        }

        try:
            # 1. 解析邀请状态
            status = self._parse_invite_status_from_page(site_name, html_content)
            result["invite_status"].update(status)

            # 2. 解析被邀请人
            # 麒麟站没有特殊URL，传入空字符串即可，链接会变成相对路径，前端展示时会尝试修正
            result["invitees"] = self._parse_invitee_table(site_name, html_content, "")
            
            return compact_invite_result(result)
        except Exception as e:
            logger.error(f"站点 {site_name} HTML解析失败: {str(e)}")
            result["invite_status"]["reason"] = f"解析失败: {str(e)}"
            return result

    def _local_parse_invitee_table(self, site_name: str, html_content: str, site_url: str) -> List[Dict[str, Any]]:
        soup = BeautifulSoup(html_content, 'html.parser')
        invitees = []
        invitee_tables = soup.select('table[border="1"]')

        if not invitee_tables:
            return []

        for table in invitee_tables:
            header_row = table.select_one('tr')
            if not header_row: continue
            headers = [cell.get_text(strip=True).lower() for cell in header_row.select('td.colhead, th.colhead, td, th')]

            if not any(keyword in ' '.join(headers) for keyword in ['用户名', '邮箱', 'email', '分享率', 'ratio', 'username', '会员', 'member', '用户']): continue

            rows = table.select('tr:not(:first-child)')
            for row in rows:
                cells = row.select('td')
                if not cells: continue
                if len(cells) == 1 and "没有被邀者" in cells[0].get_text(): return []
                if len(cells) < max(3, len(headers) - 4): continue

                invitee = {}
                is_banned = 'rowbanned' in row.get('class', []) or 'banned' in row.get('class', []) or 'disabled' in row.get('class', [])
                if row.select_one('img.disabled, img[alt="Disabled"], img[src*="disabled"]'): is_banned = True

                for idx, cell in enumerate(cells):
                    if idx >= len(headers): break
                    header = headers[idx]
                    cell_text = cell.get_text(strip=True)

                    if any(k in header for k in ['用户名', 'username', '会员', 'member', '用户']):
                        link = cell.select_one('a')
                        invitee["username"] = link.get_text(strip=True) if link else cell_text
                        if link:
                            if link.get('href') and site_url: 
                                invitee["profile_url"] = urljoin(site_url, link['href'])
                            
                            link_classes = link.get('class', [])
                            for cls in link_classes:
                                if cls.endswith('_Name'):
                                    invitee["level"] = cls.replace('_Name', '')
                                    break
                        
                    elif any(k in header for k in ['邮箱', 'email']): invitee["email"] = cell_text
                    elif any(k in header for k in ['启用', '狀態', 'enabled']): invitee["enabled"] = "No" if cell_text.lower() == 'no' or is_banned else "Yes"
                    elif any(k in header for k in ['上传', 'uploaded', '上傳']): invitee["uploaded"] = cell_text
                    elif any(k in header for k in ['下载', 'downloaded', '下載']): invitee["downloaded"] = cell_text
                    elif any(k in header for k in ['分享率', 'ratio']): invitee["ratio"] = cell_text
                    elif any(k in header for k in ['做种数', 'seeding', '做種數']): invitee["seeding"] = cell_text
                    elif any(k in header for k in ['做种体积', 'size', '做種體積']): invitee["seeding_size"] = cell_text
                    elif any(k in header for k in ['后宫加成', 'bonus', '加成', 'invitee bonus']): invitee["seed_bonus"] = cell_text
                    elif any(k in header for k in ['最后做种汇报', 'report', '最後做種報告', 'last seen', '最后访问']):
                        invitee["last_seed_report"] = cell_text
                    elif any(k in header for k in ['状态', 'status']): invitee["status"] = cell_text

                if "enabled" not in invitee: invitee["enabled"] = "No" if is_banned else "Yes"
                if "status" not in invitee: invitee["status"] = "已禁用" if invitee["enabled"] == "No" else "已确认"

                # 计算分享率健康度
                uploaded = invitee.get("uploaded", "0")
                downloaded = invitee.get("downloaded", "0")
                ratio_str = invitee.get("ratio", "0")
                
                # 简化逻辑，直接复制mteam.py的核心逻辑
                try:
                    is_no_data = False
                    if isinstance(uploaded, str): 
                        is_no_data = uploaded == '0' or uploaded == '' or '0b' in uploaded.lower()
                        if is_no_data and isinstance(downloaded, str):
                            is_no_data = downloaded == '0' or downloaded == '' or '0b' in downloaded.lower()

                    if is_no_data:
                        invitee["ratio_health"] = "neutral"
                        invitee["ratio_label"] = ["无数据", "text-grey"]
                    else:
                        normalized_ratio = str(ratio_str).replace(',', '')
                        if 'inf' in normalized_ratio.lower() or '∞' in normalized_ratio:
                            invitee["ratio_health"] = "excellent"
                            invitee["ratio_label"] = ["无限", "text-success"]
                        else:
                            try:
                                r_val = float(normalized_ratio)
                                if r_val >= 1.0: 
                                    invitee["ratio_health"] = "good"
                                    invitee["ratio_label"] = ["良好", "text-success"]
                                elif r_val >= 0.5:
                                    invitee["ratio_health"] = "warning"
                                    invitee["ratio_label"] = ["较低", "text-warning"]
                                else:
                                    invitee["ratio_health"] = "danger"
                                    invitee["ratio_label"] = ["危险", "text-error"]
                            except:
                                invitee["ratio_health"] = "unknown"
                                invitee["ratio_label"] = ["未知", "text-grey"]
                except: pass

                if invitee.get("username"):
                    invitees.append(invitee)
            break

        return invitees
    def _parse_invitee_table(self, site_name, html_content, site_url):
        return merge_members(super()._parse_invitee_table(site_name, html_content, site_url),
                             self._local_parse_invitee_table(site_name, html_content, site_url))

    def parse_invite_html(self, site_info, html_content):
        result = self._parse_nexusphp_invite_page(site_info.get("name", ""), html_content)
        return supplement_account_bonus(result, html_content)
