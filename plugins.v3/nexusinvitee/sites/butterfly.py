# plugins/nexusinvitee/sites/butterfly.py
"""
蝶粉站点处理
"""
import re
from typing import Dict, Any, List, Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

try:
    from app.sdk.logging import logger
except ImportError:
    from app.log import logger



from .reference.butterfly import ButterflyHandler as _ReferenceHandler
from ..invite_metadata import supplement_account_bonus
from .merge_support import RecordingSession, apply_nexus_policies, merge_members, merge_result

class ButterflyHandler(_ReferenceHandler):
    site_schema = "butterfly"

    def _local_parse_nexusphp_invite_page(self, site_name: str, html_content: str, is_next_page: bool = False, is_send_page: bool = False, site_url: str = "") -> Dict[str, Any]:
        """
        解析蝶粉站点HTML，兼容手动导入接口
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
        
        soup = BeautifulSoup(html_content, 'html.parser')
        
        # 1. 解析邀请状态 (非翻页模式)
        if not is_next_page and not is_send_page:
            # 尝试从 info_block 获取
            info_block = soup.select_one('#info_block')
            if info_block:
                invite_link = info_block.select_one('a[href*="invite.php"]')
                if invite_link:
                    parent_text = invite_link.parent.get_text()
                    invite_pattern = re.compile(r'(?:邀请|探视权|invite|邀請|查看权|查看權).*?(?:\[.*?\]|发送|查看).*?:?\s*(\d+)(?:\s*\((\d+)\))?', re.IGNORECASE)
                    invite_match = invite_pattern.search(parent_text)
                    
                    if invite_match:
                        if invite_match.group(1): result["invite_status"]["permanent_count"] = int(invite_match.group(1))
                        if len(invite_match.groups()) > 1 and invite_match.group(2): result["invite_status"]["temporary_count"] = int(invite_match.group(2))
                        
                        if result["invite_status"]["permanent_count"] > 0 or result["invite_status"]["temporary_count"] > 0:
                            result["invite_status"]["can_invite"] = True
                            result["invite_status"]["reason"] = f"可用邀请数: 永久={result['invite_status']['permanent_count']}, 临时={result['invite_status']['temporary_count']}"
                    
                    # 备用正则
                    else:
                        after_text = ""
                        next_sib = invite_link.next_sibling
                        while next_sib and not after_text.strip():
                            if isinstance(next_sib, str): after_text = next_sib
                            next_sib = next_sib.next_sibling if hasattr(next_sib, 'next_sibling') else None
                        
                        if after_text:
                            after_match = re.search(r'(?::)?\s*(\d+)(?:\s*\((\d+)\))?', after_text)
                            if after_match:
                                if after_match.group(1): result["invite_status"]["permanent_count"] = int(after_match.group(1))
                                if len(after_match.groups()) > 1 and after_match.group(2): result["invite_status"]["temporary_count"] = int(after_match.group(2))
                                
                                if result["invite_status"]["permanent_count"] > 0 or result["invite_status"]["temporary_count"] > 0:
                                    result["invite_status"]["can_invite"] = True
                                    result["invite_status"]["reason"] = f"可用邀请数: 永久={result['invite_status']['permanent_count']}, 临时={result['invite_status']['temporary_count']}"

            # 检查禁用按钮
            form_disabled = soup.select_one('input[disabled][value*="貴賓 或以上等級才可以"]')
            if form_disabled:
                result["invite_status"]["can_invite"] = False
                result["invite_status"]["reason"] = form_disabled.get('value', '')
            
            # 检查 Sorry 提示
            sorry_title = soup.find('h2', string=lambda t: t and ('對不起' in t or '对不起' in t or 'Sorry' in t))
            if sorry_title:
                text_td = None
                for parent in sorry_title.parents:
                    if parent.name == 'table':
                        text_td = parent.select_one('td.text') or parent.select_one('td')
                        break
                if text_td:
                    error_text = text_td.get_text(strip=True)
                    if '邀請數量不足' in error_text:
                        result["invite_status"]["can_invite"] = True # 数量不足算可邀
                    else:
                        result["invite_status"]["can_invite"] = False
                    result["invite_status"]["reason"] = error_text

            # 检查表单是否存在
            if not result["invite_status"]["reason"]:
                invite_form = soup.select_one('form[action*="takeinvite.php"]')
                if invite_form:
                    submit_btn = invite_form.select_one('input[type="submit"]:not([disabled])')
                    if submit_btn:
                        result["invite_status"]["can_invite"] = True
                        result["invite_status"]["reason"] = "可以发送邀请"

        # 2. 解析发送页面特殊逻辑
        if is_send_page:
            h2_sorry = soup.find('h2', string=lambda t: t and ('對不起' in t or 'Sorry' in t))
            if h2_sorry:
                text_cell = None
                for parent in h2_sorry.parents:
                    if parent.name == 'table':
                        text_cell = parent.select_one('td.text') or parent.select_one('td')
                        break
                if text_cell:
                    error_msg = text_cell.get_text(strip=True)
                    if '邀請數量不足' in error_msg:
                        result["invite_status"]["can_invite"] = True
                    else:
                        result["invite_status"]["can_invite"] = False
                    result["invite_status"]["reason"] = error_msg
            elif not result["invite_status"]["reason"]:
                 if soup.select_one('form[action*="takeinvite.php"]'):
                     result["invite_status"]["can_invite"] = True
                     result["invite_status"]["reason"] = "可以发送邀请"

        # 3. 解析用户表格 (核心修复)
        border_tables = soup.select('table[border="1"]')
        if border_tables:
            table = border_tables[0]
            header_row = table.select_one('tr')
            if header_row:
                header_cells = header_row.select('td.colhead, th.colhead, td, th')
                headers = [cell.get_text(strip=True).lower() for cell in header_cells]
                
                data_rows = table.select('tr.rowfollow')
                processed_usernames = set()
                
                for row in data_rows:
                    cells = row.select('td')
                    if len(cells) < len(headers): continue
                    
                    invitee = {}
                    is_banned = False
                    
                    row_classes = row.get('class', [])
                    if any(cls in ['rowbanned', 'banned'] for cls in row_classes): is_banned = True
                    
                    for idx, header in enumerate(headers):
                        if idx >= len(cells): break
                        cell = cells[idx]
                        cell_text = cell.get_text(strip=True)
                        
                        if idx == 0 or any(kw in header for kw in ['用户名', '用戶名', 'username']):
                            link = cell.select_one('a')
                            if cell.select_one('img.disabled, img[alt="Disabled"]'): is_banned = True
                            
                            if link:
                                invitee["username"] = link.get_text(strip=True)
                                if "Disabled" in cell_text: is_banned = True
                                href = link.get('href', '')
                                if href and site_url: invitee["profile_url"] = urljoin(site_url, href)
                            else:
                                invitee["username"] = cell_text
                                
                        elif any(kw in header for kw in ['郵箱', '邮箱', 'email']): invitee["email"] = cell_text
                        elif any(kw in header for kw in ['啟用', '启用', 'enabled']):
                            invitee["enabled"] = "No" if cell_text.lower() == 'no' or '禁' in cell_text else "Yes"
                            if invitee["enabled"] == "No": is_banned = True
                        elif any(kw in header for kw in ['上傳', 'uploaded']): invitee["uploaded"] = cell_text
                        elif any(kw in header for kw in ['下載', 'downloaded']): invitee["downloaded"] = cell_text
                        elif any(kw in header for kw in ['分享率', 'ratio']):
                            ratio_text = cell_text
                            if ratio_text.lower() in ['inf.', 'inf', '∞']:
                                invitee["ratio"] = "∞"
                                invitee["ratio_value"] = 1e20
                            elif not ratio_text or ratio_text == '---':
                                invitee["ratio"] = "0"
                                invitee["ratio_value"] = 0
                            else:
                                if cell.select_one('font'): ratio_text = cell.select_one('font').get_text(strip=True)
                                invitee["ratio"] = ratio_text
                                try:
                                    normalized = ratio_text.replace(',', '')
                                    invitee["ratio_value"] = float(normalized)
                                except: invitee["ratio_value"] = 0
                                
                        elif any(kw in header for kw in ['做种数', 'seeding']): invitee["seeding"] = cell_text
                        elif any(kw in header for kw in ['做种体积', 'size']): invitee["seeding_size"] = cell_text
                        elif any(kw in header for kw in ['纯做种时魔', 'magic']): invitee["seed_magic"] = cell_text
                        elif any(kw in header for kw in ['后宫加成', 'bonus']): invitee["seed_bonus"] = cell_text
                        elif any(kw in header for kw in ['最后做种', 'report', 'last seed']): invitee["last_seed_report"] = cell_text
                        elif any(kw in header for kw in ['状态', 'status']):
                            invitee["status"] = cell_text
                            if any(w in cell_text.lower() for w in ['banned', 'disabled', '禁止', '封禁']): is_banned = True
                            
                    if invitee.get("username") and invitee["username"] not in processed_usernames:
                        processed_usernames.add(invitee["username"])
                        if "enabled" not in invitee: invitee["enabled"] = "No" if is_banned else "Yes"
                        if "status" not in invitee: invitee["status"] = "已禁用" if is_banned else "已確認"
                        
                        # 数据状态
                        up = str(invitee.get("uploaded", "0")).lower()
                        down = str(invitee.get("downloaded", "0")).lower()
                        is_no_data = (up in ['0', '', '0b'] or '0.00' in up) and (down in ['0', '', '0b'] or '0.00' in down)
                        if is_no_data: invitee["data_status"] = "无数据"
                        
                        # 健康度
                        if "ratio_value" in invitee:
                            if is_no_data: 
                                invitee["ratio_health"] = "neutral"
                                invitee["ratio_label"] = ["无数据", "grey"]
                            elif invitee["ratio_value"] >= 1e20:
                                invitee["ratio_health"] = "excellent"
                                invitee["ratio_label"] = ["无限", "green"]
                            elif invitee["ratio_value"] >= 1.0:
                                invitee["ratio_health"] = "good"
                                invitee["ratio_label"] = ["良好", "green"]
                            elif invitee["ratio_value"] >= 0.5:
                                invitee["ratio_health"] = "warning"
                                invitee["ratio_label"] = ["较低", "orange"]
                            else:
                                invitee["ratio_health"] = "danger"
                                invitee["ratio_label"] = ["危险", "red"]
                        else:
                            invitee["ratio_health"] = "unknown"
                            invitee["ratio_label"] = ["未知", "grey"]
                        
                        result["invitees"].append(invitee)

        return result

    def parse_invite_page(self, site_info, session):
        self._site_url = site_info.get("url", "")
        return super().parse_invite_page(site_info, session)

    def _parse_butterfly_invite_page(self, site_name, html_content, is_next_page=False, is_send_page=False):
        primary = super()._parse_butterfly_invite_page(site_name, html_content, is_next_page, is_send_page)
        custom = self._local_parse_nexusphp_invite_page(
            site_name, html_content, is_next_page, is_send_page, getattr(self, "_site_url", ""))
        return merge_result(primary, custom)

    def _parse_nexusphp_invite_page(self, site_name, html_content, is_next_page=False, is_send_page=False, site_url=""):
        self._site_url = site_url
        return self._parse_butterfly_invite_page(site_name, html_content, is_next_page, is_send_page)

    def parse_invite_html(self, site_info, html_content):
        result = self._parse_nexusphp_invite_page(site_info.get("name", ""), html_content, site_url=site_info.get("url", ""))
        return supplement_account_bonus(result, html_content)
