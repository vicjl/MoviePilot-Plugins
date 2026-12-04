"""
M-Team站点处理
"""
import time
from typing import Dict, Any, List
import requests
import re

try:
    from app.sdk.logging import logger
except ImportError:
    from app.log import logger



from .reference.mteam import MTeamHandler as _ReferenceHandler
from .merge_support import RecordingSession, apply_nexus_policies, merge_members, merge_result
from ..challenge import ChallengeSession

class MTeamHandler(_ReferenceHandler):
    site_schema = "mteam"

    def _get_user_profile(self, api_base_url, session, site_name):
        if not isinstance(session, ChallengeSession):
            return super()._get_user_profile(api_base_url, session, site_name)
        api_key = session.headers.get("x-api-key")
        if not api_key:
            return {}
        try:
            # The supplied base bypasses session.post here. Keep its header contract
            # while routing this read-only API through the enabled recovery session.
            response = session.post(api_base_url.rstrip("/") + "/member/profile", headers={
                "User-Agent": session.headers.get("User-Agent", "Mozilla/5.0"),
                "Accept": "application/json, text/plain, */*", "x-api-key": api_key,
                "Content-Type": None, "Authorization": None,
            }, timeout=(10, 30))
            data = response.json() if response.status_code == 200 else {}
            return data.get("data", {}) if str(data.get("code")) == "0" else {}
        except Exception:
            logger.warning(f"站点 {site_name} 用户资料读取未完成，保留原有缓存")
            return {}

    def _local_process_invitees(self, invitees: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        处理被邀请人信息
        """
        result = []
        
        for invitee in invitees:
            if not isinstance(invitee, dict):
                    continue
                
            # 计算分享率
            uploaded = float(invitee.get("uploaded", 0))
            downloaded = float(invitee.get("downloaded", 0))
            ratio_str = "0"
            
            if downloaded > 0:
                ratio_val = round(uploaded / downloaded, 3)
                ratio_str = f"{ratio_val:.3f}"
            elif uploaded > 0:
                ratio_str = "∞"
            
            # 获取状态
            status = invitee.get("status", "")
            if status == "CONFIRMED":
                status = "已确认"
            elif status == "PENDING":
                status = "待确认"
            
            # 【关键修改】：计算健康度，确保init.py的统计能识别
            ratio_health, ratio_health_label = self._calculate_ratio_health(ratio_str, uploaded, downloaded)

            # 创建用户记录
            user = {
                "username": invitee.get("username", ""),
                "email": invitee.get("email", ""),
                "uploaded": self._format_size(uploaded),
                "downloaded": self._format_size(downloaded),
                "ratio": ratio_str,
                "status": status,
                "enabled": "Yes" if status == "已确认" else "No",
                "uid": invitee.get("uid", ""),
                "seed_bonus": "0",
                "seeding": "0",
                "seeding_size": "0 B",
                "seed_magic": "0",
                "last_seen": "",
                # 添加健康度字段
                "ratio_health": ratio_health,
                "ratio_health_label": ratio_health_label
            }
            result.append(user)
            
        return result

    def _process_invitees(self, invitees):
        custom = self._local_process_invitees(invitees)
        result = merge_members(super()._process_invitees(invitees), custom)
        by_username = {row.get("username"): row for row in custom}
        for row in result:
            local = by_username.get(row.get("username"), {})
            for key in ("ratio", "ratio_health", "ratio_health_label"):
                if key in local:
                    row[key] = local[key]
        return result
