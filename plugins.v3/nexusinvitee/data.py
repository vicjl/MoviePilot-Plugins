"""
数据管理模块
"""
import os
import json
import time
from threading import RLock
from tempfile import NamedTemporaryFile
from typing import Dict, Any, List, Optional

from .realtime import CacheEvents
from .api_site_policy import API_SITE_OVERRIDES, forced_api_site_keys

try:
    from app.sdk.logging import logger
except ImportError:
    from app.log import logger


class DataManager:
    """
    数据管理类
    """
    _lock = RLock()
    
    def __init__(self, data_path: str):
        """
        初始化数据管理
        :param data_path: 数据目录路径
        """
        self.data_path = data_path
        self.data_file = os.path.join(data_path, "site_data.json")
        self.events = CacheEvents()
    
    def load_data(self) -> Dict[str, Any]:
        """
        从文件加载数据
        :return: 数据字典
        """
        with self._lock:
            if not os.path.exists(self.data_file):
                return {}
        
            try:
                with open(self.data_file, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except Exception as e:
                logger.error(f"读取站点数据文件失败: {str(e)}")
                return {}
    
    def save_data(self, data: Dict[str, Any]) -> bool:
        """
        保存数据到文件 (覆盖保存)
        :param data: 数据字典
        :return: 是否成功
        """
        with self._lock:
            pending_path = None
            try:
                # 确保目录存在
                directory = os.path.dirname(self.data_file)
                os.makedirs(directory, exist_ok=True)

                with NamedTemporaryFile('w', encoding='utf-8', dir=directory, delete=False) as f:
                    pending_path = f.name
                    json.dump(data, f, ensure_ascii=False, indent=2)
                os.replace(pending_path, self.data_file)
                pending_path = None
                try:
                    self.events.publish()
                except Exception as event_error:
                    logger.debug(f"缓存已保存，推送通知失败: {event_error}")
                return True
            except Exception as e:
                logger.error(f"保存站点数据到文件失败: {str(e)}")
                return False
            finally:
                if pending_path:
                    try:
                        os.unlink(pending_path)
                    except OSError as error:
                        logger.debug(f"清理缓存临时文件失败: {error}")

    def get_data(self, key: str) -> Any:
        """
        获取指定键的数据 (新增方法，解决AttributeError)
        """
        all_data = self.load_data()
        return all_data.get(key)

    def set_data(self, key: str, value: Any) -> bool:
        """
        设置指定键的数据 (新增方法，用于保存版本号等单项数据)
        """
        with self._lock:
            all_data = self.load_data()
            all_data[key] = value
            return self.save_data(all_data)

    def set_api_site_forced(self, key: str, forced: bool) -> bool:
        with self._lock:
            cached = self.load_data()
            keys = forced_api_site_keys(cached.get(API_SITE_OVERRIDES))
            if (key in keys) == forced:
                return True
            if forced:
                keys.add(key)
            else:
                keys.discard(key)
            cached[API_SITE_OVERRIDES] = sorted(keys)
            return self.save_data(cached)
    
    def update_site_data(self, site_name: str, site_data: Dict[str, Any]) -> bool:
        """
        更新指定站点的数据
        :param site_name: 站点名称
        :param site_data: 站点数据
        :return: 是否成功
        """
        with self._lock:
            all_data = self.load_data()
        
            if site_name in all_data and isinstance(all_data[site_name], dict):
                old_wrapper = all_data[site_name]
                old_data = old_wrapper.get("data", {})
                if isinstance(old_data, dict):
                    for key in ("pinned", "pinned_bottom"):
                        if key in old_data and key not in site_data:
                            site_data[key] = old_data[key]
                    # Preserve the latest cached members inside the same write lock.
                    if site_data.get("invitees_complete") is False and isinstance(old_data.get("invitees"), list):
                        site_data["invitees"] = old_data["invitees"]
                    old_status = old_data.get("invite_status")
                    if site_data.get("quota_complete") is False and isinstance(old_status, dict):
                        status = site_data.setdefault("invite_status", {})
                        for key in ("permanent_count", "can_invite"):
                            if key in old_status:
                                status.setdefault(key, old_status[key])
                    if site_data.get("bonus_complete") is False:
                        old_bonus = old_status.get("bonus") if isinstance(old_status, dict) else None
                        # Old Gazelle results used an unverified zero as their default.
                        if old_bonus is not None and (old_bonus != 0 or "bonus_complete" in old_data):
                            site_data["invite_status"]["bonus"] = old_bonus
                            if old_status.get("bonus_label"):
                                site_data["invite_status"]["bonus_label"] = old_status["bonus_label"]
        
            # 更新站点数据并添加时间戳
            all_data[site_name] = {
                "data": site_data,
                "last_update": int(time.time())
            }
        
            return self.save_data(all_data)
    
    def get_site_data(self, site_name: Optional[str] = None) -> Dict[str, Any]:
        """
        获取站点数据
        :param site_name: 站点名称，如果为None则返回所有站点数据
        :return: 站点数据
        """
        all_data = self.load_data()
        
        if site_name:
            return all_data.get(site_name, {})
        return all_data
    
    def get_last_update_time(self) -> int:
        """
        获取最后更新时间
        :return: 时间戳
        """
        all_data = self.load_data()
        
        update_times = []
        for site_data in all_data.values():
            # 过滤掉非字典类型（如版本号缓存）
            if isinstance(site_data, dict) and "last_update" in site_data:
                update_times.append(site_data["last_update"])
        
        return max(update_times) if update_times else 0
        
    def clear_all_site_data(self) -> bool:
        """
        清空所有站点数据
        :return: 是否成功
        """
        with self._lock:
            if not os.path.exists(self.data_file):
                return True
            keys = forced_api_site_keys(self.load_data().get(API_SITE_OVERRIDES))
            return self.save_data({API_SITE_OVERRIDES: sorted(keys)} if keys else {})
