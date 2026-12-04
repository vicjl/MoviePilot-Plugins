"""
NexusPHP站点邀请系统管理插件
"""
import pytz
import os
import re
import json
import math
import time
import threading
from functools import partial
from typing import Any, List, Dict, Tuple, Optional
from datetime import datetime, timedelta
import traceback

import requests
from starlette.responses import StreamingResponse
from urllib.parse import urljoin
from bs4 import BeautifulSoup
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

try:
    from app.sdk.config import settings
except ImportError:
    from app.core.config import settings
from app.plugins import _PluginBase
try:
    from app.sdk.logging import logger
except ImportError:
    from app.log import logger
from app.schemas import Response
from app.schemas.types import NotificationType, EventType
from app.db.site_oper import SiteOper
from app.helper.sites import SitesHelper

from .data import DataManager
from .utils import NotificationHelper
from .module_loader import ModuleLoader
from .parsing import sanitize_invitees, invitee_account_state, size_to_bytes
from .invite_metadata import compact_invite_reason, compact_invite_result, supplement_account_bonus
from .overview import dashboard_icon, dashboard_styles, summarize_overview
from .presentation import (DARK_METRIC_STYLE, REMOVED_SITE_REASON, cached_field, focused_usernames,
                           is_offline_reason, member_key, member_store, metric_ink)
from .site_access import challenge_info, classify as classify_site_response, detect_schema
from .manual import parse_manual_html
from .challenge import ChallengeSession
from .challenge_config import form_section as challenge_form, form_values as challenge_form_values, normalize_config as normalize_challenge_config
from .formatting import compact_stat, format_bonus
from .structure import apply_failure_state, is_unknown_structure
from .site_profile import DYNAMIC_REASON, inspect_response, missing_site_parser
from .http_diagnostics import DiagnosticSession, response_context
from .session_auth import install_site_cookies
from .live import cache_revision, LiveStateResponse, LivePageResponse, LiveFormResponse, LiveDashboardResponse
from .api_site_policy import (API_SITE_OVERRIDES, API_SITE_SKIP_MESSAGE, API_SITE_EXCLUDED_MESSAGE,
                              api_site_key, api_site_rows, forced_api_site_keys, uses_account_api)

_PLUGIN_PACKAGE = __package__ or __name__.rsplit('.', 1)[0]
UNSUPPORTED_SITE_LABEL = "非NexusPHP/无特定解析器"
_REFRESH_FAILURE = re.compile(
    r"访问邀请页面失败|无法获取用户ID|未登录或Cookie已失效|初始化失败|网络错误|发生错误|"
    r"解析站点.*时发生意外错误|站点信息不完整|API认证失败|HTTP \d+", re.I,
)

class Prescription():
    def __init__(self):
        self._cache = {}
    
    def _tag(self,site_name,key,value):
        if site_name not in self._cache:
            self._cache[site_name] = {}
        self._cache[site_name][key] = value
    def setP(self,site_name,value):
        self._tag(site_name,"p",value)
    def setT(self,site_name,value):
        self._tag(site_name,"t",value)
    def setCBP(self,site_name,value):
        self._tag(site_name,"cbp",value)
    def setCBT(self,site_name,value):
        self._tag(site_name,"cbt",value)
    def setCanInvite(self,site_name,value):
        self._tag(site_name,"can_invite",value)
    def setMTBuyable(self,site_name,value):
        self._tag(site_name,"mt_buyable",value)

    def _export(self):
        med_list = []
        total_remain = 0
        total_can_buy = 0
        
        for k in self._cache:
            site_name = k
            site_remain = self._cache[k].get('p', 0) + self._cache[k].get('t', 0)
            site_can_buy = 0 
            if 'cbp' in self._cache[k]:
                site_can_buy += self._cache[k].get("cbp", 0) + self._cache[k].get("cbt", 0)
            if 'mt_buyable' in self._cache[k]:
                site_can_buy += self._cache[k].get("mt_buyable", 0)
            
            if (site_remain + site_can_buy > 0 and 
                self._cache[k].get('can_invite', False)):
                site_content = {
                    "site": site_name,
                    "remain": site_remain,
                    "can_buy": site_can_buy
                }
                med_list.append(site_content)
                total_remain += site_remain
                total_can_buy += site_can_buy
                
        return {
            "total": {
                "remain": total_remain,
                "can_buy": total_can_buy
            },
            "details": sorted(med_list, key=lambda x: (-x['remain'], -x['can_buy'], x['site']))
        }
    
    def get_csv_content(self):
        med_data = self._export()
        if not med_data["details"]:
            return ""
        
        import io
        import csv
        
        output = io.StringIO()
        output.write('\ufeff')
        writer = csv.writer(output)
        writer.writerow(["站点", "剩余邀请", "可购买邀请"])
        for site in med_data["details"]:
            writer.writerow([site['site'], site['remain'], site['can_buy']])
        writer.writerow([])
        writer.writerow(["总计", med_data['total']['remain'], med_data['total']['can_buy']])
        return output.getvalue()

    def getComponent(self):
        med_data = self._export()
        if not med_data["details"]:
            return None
        
        # 优化布局：更紧凑的展示
        return {
            "component": "VCard",
            "props": {"variant": "outlined", "class": "mt-4 border-opacity-50", "style": "border-color: rgba(var(--v-border-color), 0.15)"},
            "content": [
                {
                    "component": "VExpansionPanels",
                    "props": {"variant": "accordion"},
                    "content": [
                        {
                            "component": "VExpansionPanel",
                            "props": {"elevation": 0},
                            "content": [
                                {
                                    "component": "VExpansionPanelTitle",
                                    "props": {"class": "py-2", "style": "min-height: 48px;"},
                                    "content": [
                                        {"component": "VIcon", "props": {"start": True, "icon": "mdi-pill", "color": "teal", "data-nexus-heading-icon": "药单统计"}},
                                        {"component": "span", "props": {"class": "text-subtitle-1 font-weight-bold mr-4"}, "text": "药单统计"},
                                        # 将统计摘要直接放在标题栏
                                        {"component": "VChip", "props": {"size": "x-small", "color": "primary", "variant": "flat", "class": "mr-2", "title": f"剩余邀请：{med_data['total']['remain']}"}, "text": f"剩余: {compact_stat(med_data['total']['remain'])}"},
                                        {"component": "VChip", "props": {"size": "x-small", "color": "success", "variant": "flat", "class": "mr-2", "title": f"可买邀请：{med_data['total']['can_buy']}"}, "text": f"可买: {compact_stat(med_data['total']['can_buy'])}"},
                                        {"component": "VSpacer"},
                                        {"component": "VBtn", "props": {"size": "small", "variant": "text", "color": "primary", "prepend-icon": "mdi-download", "onclick": "if(window.NexusPrescription) window.NexusPrescription.download(this)"}, "text": "导出"}
                                    ]
                                },
                                {
                                    "component": "VExpansionPanelText",
                                    "props": {"class": "pa-0"},
                                    "content": [
                                        {
                                            "component": "VTable",
                                            "props": {"density": "compact", "hover": True},
                                            "content": [
                                                {"component": "thead", "content": [{"component": "tr", "content": [
                                                    {"component": "th", "text": "站点", "props": {"class": "text-left"}},
                                                    {"component": "th", "text": "剩余邀请", "props": {"class": "text-center"}},
                                                    {"component": "th", "text": "可购买", "props": {"class": "text-center"}}
                                                ]}]},
                                                {"component": "tbody", "content": [
                                                    {"component": "tr", "content": [
                                                        {"component": "td", "props": {"class": "font-weight-bold text-grey-darken-3"}, "text": site["site"]},
                                                        {"component": "td", "props": {"class": "text-center"}, "content": [{"component": "span", "props": {"class": "text-primary font-weight-bold" if site["remain"] > 0 else "text-grey"}, "text": str(site["remain"])}]},
                                                        {"component": "td", "props": {"class": "text-center"}, "content": [{"component": "span", "props": {"class": "text-success font-weight-bold" if site["can_buy"] > 0 else "text-grey"}, "text": str(site["can_buy"])}]}
                                                    ]} for site in med_data["details"]
                                                ]}
                                            ]
                                        }
                                    ]
                                }
                            ]
                        }
                    ]
                }
            ]
        }


def get_nested_value(data_dict: dict, key_path: List[str], default: Any = None) -> Any:
    """
    递归获取嵌套字典中的值
    :param data_dict: 要查询的字典
    :param key_path: 键路径列表
    :param default: 默认返回值
    :return: 找到的值或默认值
    """
    if not data_dict or not isinstance(data_dict, dict):
        return default
    
    if len(key_path) == 1:
        return data_dict.get(key_path[0], default)
    
    next_dict = data_dict.get(key_path[0], {})
    return get_nested_value(next_dict, key_path[1:], default)


def _concurrency_limit(value):
    try:
        return max(1, min(50, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 10


class nexusinvitee(_PluginBase):
    # 插件名称
    plugin_name = "后宫管理系统"
    # 插件描述
    plugin_desc = "集中管理 PT 站点的邀请名额与成员状态，支持实时刷新、站点置顶与沉底"
    # 插件图标
    plugin_icon = "https://raw.githubusercontent.com/madrays/MoviePilot-Plugins/main/icons/nexusinvitee.png"
    # 插件版本
    plugin_version = "4.0.0"
    # 插件作者
    plugin_author = "madrays,VicQ"
    # 作者主页
    author_url = "https://github.com/madrays"
    # 插件配置项ID前缀
    plugin_config_prefix = "nexusinvitee_"
    # 加载顺序
    plugin_order = 21
    # 可使用的用户级别
    auth_level = 2

    # 私有属性
    _enabled = False
    _notify = False
    _cron = "0 9 * * *"  # 默认每天早上9点检查一次
    _onlyonce = False
    _nexus_sites = []  # 支持多选的站点列表
    _concurrency = 10


    _manual_import_active = False
    _manual_site_id = None
    _manual_html_content = ""

    # 站点助手
    sites: SitesHelper = None
    siteoper: SiteOper = None
    
    # 配置和数据管理器
    data_manager: DataManager = None
    
    # 通知助手
    notify_helper: NotificationHelper = None
    
    # 站点处理器列表
    _site_handlers = []

    # 定时器
    _scheduler: Optional[BackgroundScheduler] = None

    presc : Prescription = None

    def init_plugin(self, config=None):
        """
        插件初始化
        """
        previous_config = dict(config or {})
        config = {key: value for key, value in previous_config.items()
                  if not key.startswith(("challenge_yescaptcha_", "challenge_nocaptcha_"))}
        config.pop(API_SITE_OVERRIDES, None)
        # Retire only exclusions explicitly owned by the old automatic feature.
        automatic = {str(value) for value in config.pop("auto_exclude_site_ids", [])}
        if automatic:
            config["exclude_site_ids"] = [value for value in config.get("exclude_site_ids", []) if str(value) not in automatic]
        self._config_snapshot = dict(config)
        # 动态重载模块
        self.__reload_modules()
        self._challenge_config = normalize_challenge_config(config)
        self._config_snapshot.update(self._challenge_config)
        if self._config_snapshot != previous_config:
            super().update_config(self._config_snapshot)
        
        self.sites = SitesHelper()
        self.siteoper = SiteOper()
        self.presc = Prescription()
        
        data_path = self.get_data_path()
        if not os.path.exists(data_path):
            try:
                os.makedirs(data_path)
            except Exception as e:
                logger.error(f"创建数据目录失败: {str(e)}")
        
        self.data_manager = DataManager(data_path)
        self.notify_helper = NotificationHelper(self)
        self._site_handlers = ModuleLoader.load_site_handlers()
        logger.info(f"加载了 {len(self._site_handlers)} 个站点处理器")

        self.stop_service()
        self._live_events = self.data_manager.events

        # --- 处理配置 ---
        if config is not None:
            self._enabled = config.get("enabled", False)
            self._notify = config.get("notify", False)
            self._cron = config.get("cron", "0 9 * * *")
            self._onlyonce = config.get("onlyonce", False)
            # 新增配置项
            self._concurrency = _concurrency_limit(config.get("concurrency", 10))
            self._skip_structure_check = config.get("skip_structure_check", True)
            self._force_check_sites = config.get("force_check_sites", [])
            self._exclude_sites = [] # 排除列表
            
            self._nexus_sites = []
            if "site_ids" in config:
                for site_id in config.get("site_ids", []):
                    try:
                        if isinstance(site_id, str) and site_id.isdigit():
                            self._nexus_sites.append(int(site_id))
                        elif isinstance(site_id, int):
                            self._nexus_sites.append(site_id)
                    except: pass
            
            if "exclude_site_ids" in config:
                for site_id in config.get("exclude_site_ids", []):
                    try:
                        if isinstance(site_id, str) and site_id.isdigit():
                            self._exclude_sites.append(int(site_id))
                        elif isinstance(site_id, int):
                            self._exclude_sites.append(site_id)
                    except: pass

        else:
            self._concurrency = 10
            self._skip_structure_check = True
            self._force_check_sites = []
            self._exclude_sites = []
        
        # 正常启动逻辑
        if self._enabled:
            if not self._nexus_sites:
                logger.info("未选择任何站点，将使用所有站点")
            else:
                logger.info(f"后宫管理系统初始化完成，已选择 {len(self._nexus_sites)} 个站点")

        # 立即运行一次
        if self._onlyonce:
            try:
                self._scheduler = BackgroundScheduler(timezone=settings.TZ)
                logger.debug("立即运行一次开关已开启，将在3秒后执行刷新")
                self._scheduler.add_job(func=self.refresh_all_sites, trigger='date',
                                      run_date=datetime.now(pytz.timezone(settings.TZ)) + timedelta(seconds=3),
                                      name="后宫管理系统")
                self._onlyonce = False
                self.__update_config()
                if self._scheduler and self._scheduler.get_jobs():
                    self._scheduler.start()
            except Exception as e:
                logger.error(f"启动一次性任务失败: {str(e)}")

    def _send_import_notification(self, success: bool, message: str):
        """
        发送手动导入结果通知
        """
        try:
            title = "后宫管理 - 手动导入结果"
            icon = "✅" if success else "❌"
            text = f"{icon} {message}\n\n🕙 {time.strftime('%H:%M:%S')}"
            
            self.post_message(
                mtype=NotificationType.SiteMessage,
                title=title,
                text=text
            )
        except Exception:
            pass

    def __reload_modules(self):
        """
        动态重载所有模块，确保更新时能加载最新代码
        """
        try:
            import sys
            import importlib
            
            # 记录开始重载
            logger.debug("后宫管理系统开始动态重载模块...")
            
            # 1. 清理模块缓存 - 从sys.modules中删除相关模块
            modules_to_reload = []
            package_name = _PLUGIN_PACKAGE
            for module_name in list(sys.modules.keys()):
                if module_name.startswith(f'{package_name}.') and module_name != package_name:
                    modules_to_reload.append(module_name)
                    # 从sys.modules中删除模块以强制重新导入
                    del sys.modules[module_name]
            
            # 2. 重新导入核心模块
            logger.debug("重新导入核心模块...")
            importlib.import_module(f'{package_name}.data')
            importlib.import_module(f'{package_name}.utils')
            importlib.import_module(f'{package_name}.module_loader')
            
            # 3. 更新全局引用以确保使用的是最新版本
            logger.debug("更新全局模块引用...")
            global DataManager, NotificationHelper, ModuleLoader, parse_manual_html, sanitize_invitees, classify_site_response, detect_schema
            global ChallengeSession, challenge_form, challenge_form_values, normalize_challenge_config, cache_revision
            global LiveStateResponse, LivePageResponse, LiveFormResponse, LiveDashboardResponse
            global challenge_info, compact_stat, format_bonus, is_unknown_structure, apply_failure_state
            global DiagnosticSession, response_context, DYNAMIC_REASON, inspect_response, missing_site_parser
            global install_site_cookies, size_to_bytes, dashboard_icon, dashboard_styles, summarize_overview
            global compact_invite_reason, compact_invite_result, supplement_account_bonus
            global api_site_key, api_site_rows, forced_api_site_keys, uses_account_api
            try:
                from .overview import dashboard_icon, dashboard_styles, summarize_overview
                from .data import DataManager
                from .utils import NotificationHelper
                from .module_loader import ModuleLoader
                from .manual import parse_manual_html
                from .parsing import sanitize_invitees, size_to_bytes
                from .invite_metadata import compact_invite_reason, compact_invite_result, supplement_account_bonus
                from .site_access import challenge_info, classify as classify_site_response, detect_schema
                from .challenge import ChallengeSession
                from .challenge_config import form_section as challenge_form, form_values as challenge_form_values, normalize_config as normalize_challenge_config
                from .formatting import compact_stat, format_bonus
                from .structure import apply_failure_state, is_unknown_structure
                from .site_profile import DYNAMIC_REASON, inspect_response, missing_site_parser
                from .http_diagnostics import DiagnosticSession, response_context
                from .session_auth import install_site_cookies
                from .live import cache_revision, LiveStateResponse, LivePageResponse, LiveFormResponse, LiveDashboardResponse
                from .api_site_policy import api_site_key, api_site_rows, forced_api_site_keys, uses_account_api
                logger.debug("核心模块引用更新成功")
            except Exception as e:
                logger.error(f"更新核心模块引用失败: {str(e)}")
            
            # 记录完成信息
            logger.debug(f"已重载 {len(modules_to_reload)} 个模块")
        except Exception as e:
            logger.error(f"动态重载模块失败: {str(e)}")
            import traceback
            logger.error(f"错误详情: {traceback.format_exc()}")


    def __update_config(self):
        """Persist immediate-run resets without dropping local settings or extensions."""
        config = dict(getattr(self, "_config_snapshot", {}))
        config.update({
            "enabled": self._enabled, "notify": self._notify, "cron": self._cron,
            "onlyonce": self._onlyonce, "site_ids": self._nexus_sites,
            "exclude_site_ids": getattr(self, "_exclude_sites", []),
            "concurrency": _concurrency_limit(getattr(self, "_concurrency", 10)),
            "skip_structure_check": getattr(self, "_skip_structure_check", True),
            "force_check_sites": getattr(self, "_force_check_sites", []),
        })
        self._config_snapshot = dict(config)
        super().update_config(config)

    def get_state(self) -> bool:
        """
        获取插件状态
        """
        return self._enabled

    def get_command(self) -> List[Dict[str, Any]]:
        """
        注册插件命令
        """
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        """
        获取插件API
        """
        apis = [{
            "path": "/live_events",
            "endpoint": self.live_events,
            "methods": ["GET"],
            "summary": "订阅缓存变化",
            "response_model": None,
            "response_class": StreamingResponse,
            "responses": {200: {"description": "缓存变化事件流", "content": {"text/event-stream": {"schema": {"type": "string"}}}}},
        }, {
            "path": "/live_snapshot",
            "endpoint": self.live_snapshot,
            "methods": ["GET"],
            "summary": "读取当前页面快照",
            "response_model": LivePageResponse,
        }, {
            "path": "/live_form",
            "endpoint": self.live_form,
            "methods": ["GET"],
            "summary": "读取设置表单",
            "response_model": LiveFormResponse,
        }, {
            "path": "/live_dashboard",
            "endpoint": self.live_dashboard,
            "methods": ["GET"],
            "summary": "读取仪表盘",
            "response_model": LiveDashboardResponse,
        }, {
            "path": "/live_state",
            "endpoint": self.live_state,
            "methods": ["GET"],
            "summary": "读取缓存版本",
            "response_model": LiveStateResponse,
            "description": "仅检查本地缓存变化，不访问站点或验证服务",
        }, {
            "path": "/config",
            "endpoint": self.get_config,
            "methods": ["GET"],
            "summary": "获取配置",
            "description": "获取后宫管理系统配置数据",
        }, {
            "path": "/update_config",
            "endpoint": self.update_config,
            "methods": ["POST"],
            "summary": "更新配置",
            "description": "更新后宫管理系统配置数据",
        }, {
            "path": "/get_invitees",
            "endpoint": self.get_invitees,
            "methods": ["GET"],
            "summary": "获取被邀请人列表",
            "description": "获取所有站点的被邀请人列表及状态",
        }, {
            "path": "/refresh_data",
            "endpoint": self.refresh_data,
            "methods": ["GET"],
            "summary": "刷新数据",
            "description": "强制刷新所有站点数据",
        }, {
            "path": "/run_once",
            "endpoint": self.run_once,
            "methods": ["POST"],
            "response_model": Response,
            "summary": "按当前设置立即运行一次",
        }, {
            "path": "/refresh_site",
            "endpoint": self.refresh_site_action,
            "methods": ["POST"],
            "auth": "bear",
            "summary": "刷新单个站点",
            "description": "强制刷新指定站点的数据",
        }, {
            "path": "/update_api_site_policy",
            "endpoint": self.update_api_site_policy,
            "methods": ["POST"],
            "response_model": Response,
            "summary": "更新 API 站点解析授权",
        }, {
            "path": "/import_manual",
            "endpoint": self.import_manual_action,
            "methods": ["POST"],
            "auth": "bear",
            "summary": "导入数据",
            "description": "手动导入站点邀请页面HTML内容",
        }, {
            "path": "/recognize",
            "endpoint": self.recognize_site_action,
            "methods": ["POST"],
            "auth": "bear",
            "summary": "识别站点",
            "description": "根据HTML内容识别站点",
        }, {
            "path": "/toggle_pin",
            "endpoint": self.toggle_pin_action,
            "methods": ["POST"],
            "auth": "bear",
            "summary": "切换置顶",
            "description": "切换站点的置顶状态",
        }, {
            "path": "/toggle_pin_bottom",
            "endpoint": self.toggle_pin_bottom_action,
            "methods": ["POST"],
            "auth": "bear",
            "summary": "切换沉底",
            "description": "切换站点的沉底（放在最后）状态",
        }, {
            "path": "/toggle_focus",
            "endpoint": self.toggle_focus_action,
            "methods": ["POST"],
            "auth": "bear",
            "summary": "切换关注",
            "description": "切换成员关注状态",
        }, {
            "path": "/download_csv",
            "endpoint": self.export_csv_action,
            "methods": ["GET"],
            "summary": "下载CSV",
            "description": "导出所有站点成员数据为CSV格式",
        }, {
            "path": "/download_prescription",
            "endpoint": self.export_prescription_action,
            "methods": ["GET"],
            "summary": "下载药单",
            "description": "导出药单文本文件",
        }]

        for api in apis:
            api["auth"] = "bear"
        return apis

    @staticmethod
    def get_render_mode() -> Tuple[str, str]:
        return "vue", "dist/assets"

    def _runtime_state(self, cached):
        label = "尚未全量运行"
        try:
            stamp = cached.get("_global_run_time")
            if stamp:
                label = time.strftime("%y-%m-%d %H:%M", time.localtime(float(stamp)))
        except (TypeError, ValueError, OverflowError, OSError):
            pass
        return {"refreshing": bool(getattr(self, "_refreshing", False) or getattr(self, "_run_once_pending", False)),
                "updated_at": label, "run_message": getattr(self, "_run_once_message", ""),
                "run_failed": bool(getattr(self, "_run_once_failed", False))}

    def run_once(self) -> Response:
        guard = self.__dict__.setdefault('_run_once_guard', threading.Lock())
        if not guard.acquire(blocking=False):
            return Response(success=False, message="已有全量任务正在运行，请稍候")
        if getattr(self, '_refreshing', False):
            guard.release()
            return Response(success=False, message="已有全量任务正在运行，请稍候")
        self._run_once_pending = True
        self._run_once_message = ""
        self._run_once_failed = False

        def publish():
            try:
                self.data_manager.events.publish()
            except Exception as error:
                logger.debug(f"全量运行状态推送失败: {type(error).__name__}")

        def work():
            try:
                result = self.refresh_all_sites() or {}
                good, bad = result.get('success', 0), result.get('error', 0)
                skipped = result.get('api_skipped', 0)
                skip_note = f"，跳过 API 站点 {skipped} 个" if skipped else ""
                self._run_once_failed = bad > 0
                self._run_once_message = result.get('message') or f"全量运行完成：成功 {good} 个，失败 {bad} 个{skip_note}"
            except Exception:
                self._run_once_failed = True
                self._run_once_message = "全量运行失败，请查看插件日志"
                logger.error(traceback.format_exc())
            finally:
                self._run_once_pending = False
                guard.release()
                publish()

        try:
            publish()
            self._run_once_thread = threading.Thread(target=work, name='nexusinvitee-run-once', daemon=True)
            self._run_once_thread.start()
        except Exception:
            self._run_once_pending = False
            guard.release()
            return Response(success=False, message="任务提交失败，请查看插件日志")
        return Response(success=True, message="已提交全量运行，将遵循当前站点、排除和跳过设置")

    def _live_cache_state(self, cached, indexers):
        api_sites = api_site_rows(indexers, cached)
        site_links = [(site.get("id"), site.get("name"), site.get("url")) for site in indexers]
        return {
            "revision": cache_revision([cached, site_links, api_sites], self.plugin_version),
            "focused_users": focused_usernames(cached),
            "api_sites": api_sites,
            **self._runtime_state(cached),
        }

    def live_state(self) -> LiveStateResponse:
        indexers = self.sites.get_indexers()
        cached = self.data_manager.get_site_data()
        return LiveStateResponse(data=self._live_cache_state(cached, indexers))

    async def live_events(self):
        return StreamingResponse(
            self.data_manager.events.stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )

    def live_snapshot(self) -> LivePageResponse:
        indexers = self.sites.get_indexers()
        with self.data_manager._lock:
            cached = self.data_manager.get_site_data()
            return LivePageResponse(data={
                **self._live_cache_state(cached, indexers),
                "page": self.get_page(site_data=cached, indexers=indexers),
                "members": member_store(cached),
            })

    def live_form(self) -> LiveFormResponse:
        form, values = self.get_form()
        return LiveFormResponse(data={"conf": form, "config": {**getattr(self, "_config_snapshot", {}), **values}})

    def live_dashboard(self, key: str = "nexusinvitee_dashboard") -> LiveDashboardResponse:
        return LiveDashboardResponse(data={"dashboard": self.get_dashboard(key)})

    def get_dashboard_meta(self) -> Optional[List[Dict[str, str]]]:
        """
        获取插件仪表盘元信息
        """
        return [{
            "key": "nexusinvitee_dashboard",
            "name": "后宫管理系统"
        }]

    def toggle_focus_action(self, request: dict) -> Response:
        """按用户名切换全局关注状态。"""
        try:
            username = request.get("username")
            if not isinstance(username, str) or not username:
                return Response(success=False, message="参数不完整: 缺少用户名")
            with self.data_manager._lock:
                focus_list = self.data_manager.get_data("_global_focus_list")
                if not isinstance(focus_list, list):
                    focus_list = []
                is_focused = username not in focus_list
                if is_focused:
                    focus_list = [*focus_list, username]
                else:
                    focus_list = [name for name in focus_list if name != username]
                if not self.data_manager.set_data("_global_focus_list", focus_list):
                    return Response(success=False, message="保存关注状态失败，请重试")
            message = f"已关注成员: {username} (所有站点)" if is_focused else f"已取消关注成员: {username}"
            return Response(success=True, message=message, data={"is_focused": is_focused})
        except Exception as e:
            return Response(success=False, message=f"操作失败: {str(e)}")

    @staticmethod
    def _match_import_site(sites, html):
        candidates = []
        for site in sites:
            address = str(site.get("url") or "").strip()
            host = address.split("//")[-1].split("/")[0]
            if host and (address in html or host in html):
                candidates.append(site)
        return max(candidates, key=lambda row: len(row.get("url") or ""), default=None)

    def recognize_site_action(self, request: dict) -> Response:
        """
        [API] 仅识别站点，不保存
        """
        try:
            manual_html_content = request.get("manual_html_content")
            if not manual_html_content or not str(manual_html_content).strip():
                return Response(success=False, message="内容为空")

            html_content = str(manual_html_content)
            all_sites = self.sites.get_indexers()
            
            site_info = self._match_import_site(all_sites, html_content)
            if site_info is None:
                return Response(success=False, message="未匹配到已知站点")

            return Response(success=True, data={
                "site_id": site_info.get("id"),
                "site_name": site_info.get("name")
            })

        except Exception as e:
            return Response(success=False, message=f"识别出错: {str(e)}")
    
    def _parse_size(self, size_str: str) -> float:
        """转换为以 1024 为进位的 GB，无单位的旧缓存仍按 GB 读取。"""
        if not isinstance(size_str, str):
            return 0.0

        size_str = size_str.replace(",", "").strip()
        size_bytes = size_to_bytes(size_str)
        try:
            size_gb = size_bytes / 1024 ** 3 if size_bytes is not None else float(size_str)
        except ValueError:
            return 0.0
        return size_gb if math.isfinite(size_gb) else 0.0

    def get_dashboard(self, key: str, **kwargs) -> Optional[Tuple[Dict[str, Any], Dict[str, Any], List[dict]]]:
        """
        获取插件仪表盘页面
        """
        if key != "nexusinvitee_dashboard":
            return None
            
        try:
            site_data = self.data_manager.get_site_data()
            indexers = self.sites.get_indexers()
            sites, stats = summarize_overview(site_data, indexers)
            api_sites = api_site_rows(indexers, site_data)
            updated = max((row.get("last_update") or 0 for row in site_data.values() if isinstance(row, dict)), default=0)
            last_update = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(updated)) if updated else "未知"
            col_config = {"cols": 16, "md": 12}
            global_config = {"refresh": 3600, "title": "后宫总览", "subtitle": f"更新时间: {last_update}", "border": False}

            api_summary = None
            if api_sites:
                forced_count = sum(row["forced"] for row in api_sites)
                api_summary = {"component": "div", "props": {"class": "nexus-api-summary"}, "content": [
                    {"component": "div", "props": {"class": "nexus-api-counts"}, "content": [
                        {"component": "span", "text": f"API 站点 {len(api_sites)}"},
                        {"component": "span", "text": f"强制解析 {forced_count}"},
                    ]},
                ]}
            elements = [
                {"component": "style", "text": DARK_METRIC_STYLE + dashboard_styles()},
                {"component": "div", "props": {"class": "nexus-dashboard-metrics"}, "content": [
                    {"component": "VCardText", "props": {"class": "nexus-overview"},
                     "content": [self._overview_groups(stats, site_footer=api_summary, dashboard=True)]},
                ]},
            ]
            if not sites or (api_sites and all(row.awaiting for row in sites.values())):
                elements.append({"component": "VAlert", "props": {"type": "info", "variant": "tonal",
                                 "text": "暂无邀请数据。" if api_sites else "暂无站点数据，请进行配置，然后运行一次。"}})

            return col_config, global_config, elements
            
        except Exception as e:
            logger.error(f"生成仪表盘失败: {str(e)}")
            return {
                "cols": 12,
                "md": 6
            }, {
                "refresh": 3600,
                "title": "后宫管理系统",
                "subtitle": "发生错误"
            }, [{
                "component": "VAlert",
                "props": {
                    "type": "error",
                    "variant": "tonal",
                    "text": f"生成仪表盘失败: {str(e)}"
                }
        }]

    @staticmethod
    def _api_sites_form(api_sites):
        note = "API 站点默认跳过解析。请在数据页的 API 站点管理中确认强制解析。"
        if not api_sites:
            note = "当前 MoviePilot 未配置通过 API 获取用户数据的站点。"
        content = [{"component": "VCardText", "props": {"class": "text-body-2 pb-2"}, "text": note}]
        if api_sites:
            content.append({
                "component": "div",
                "props": {"role": "list", "class": "nexus-api-site-grid",
                          "style": "display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,14rem),1fr));gap:4px 12px;padding:0 16px 12px"},
                "content": [{
                    "component": "div",
                    "props": {"role": "listitem",
                              "style": "display:flex;align-items:center;justify-content:space-between;min-width:0;gap:8px;padding:6px 0;border-bottom:1px solid rgba(var(--v-border-color),.12)"},
                    "content": [
                        {"component": "span", "props": {"style": "min-width:0;overflow-wrap:anywhere"}, "text": row["name"]},
                        {"component": "VChip", "props": {"size": "small", "variant": "tonal",
                            "style": "flex-shrink:0", "color": "primary" if row["forced"] else "secondary"},
                         "text": "强制解析" if row["forced"] else "跳过解析"},
                    ],
                } for row in api_sites],
            })
        return {
            "component": "VCard",
            "props": {"title": "API 站点", "variant": "outlined", "class": "mb-4 pa-2"},
            "content": content,
        }

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        """
        配置页面
        """
        # 1. 常规站点选项
        site_options = []
        all_indexers = self.sites.get_indexers()
        cached_data = self.data_manager.get_site_data()
        api_sites = api_site_rows(all_indexers, cached_data)
        api_ids = {row["site_id"] for row in api_sites}
        for site in all_indexers:
            site_options.append({"title": site.get("name", ""), "value": site.get("id")})
        
        # 2. 强制检测例外列表选项
        force_check_options = []
        current_force_ids = getattr(self, '_force_check_sites', [])
        if not isinstance(current_force_ids, list):
            current_force_ids = []
        current_force_ids = [value for value in current_force_ids if str(value) not in api_ids]
        current_force_ids_str = {str(value) for value in current_force_ids}
        try:
            for site in all_indexers:
                site_name = site.get("name", "")
                site_id = site.get("id")
                if str(site_id) in api_ids:
                    continue
                if str(site_id) in current_force_ids_str or is_unknown_structure(cached_data.get(site_name)):
                    title = site_name
                    if str(site_id) not in current_force_ids_str:
                        title = f"⚠️ {site_name} (检测为非Nexus结构)"
                    force_check_options.append({"title": title, "value": site_id})
                    
        except Exception as e:
            logger.error(f"生成强制检测列表失败: {e}")
            force_check_options = [option for option in site_options if str(option["value"]) not in api_ids]

        return [
            {
                'component': 'VForm',
                'content': [
                    {
                        'component': 'VCard',
                        'props': {'variant': 'flat', 'class': 'mb-4'},
                        'content': [
                             {
                                'component': 'VRow',
                                'content': [
                                    {'component': 'VCol', 'props': {'cols': 12, 'md': 4}, 'content': [{'component': 'VSwitch', 'props': {'model': 'enabled', 'label': '启用插件'}}]},
                                    {'component': 'VCol', 'props': {'cols': 12, 'md': 4}, 'content': [{'component': 'VSwitch', 'props': {'model': 'notify', 'label': '发送通知', 'color': 'info'}}]},
                                    {'component': 'VCol', 'props': {'cols': 12, 'md': 4}, 'content': [{'component': 'VSwitch', 'props': {'model': 'onlyonce', 'label': '立即运行一次', 'color': 'warning'}}]}
                                ]
                            }
                        ]
                    },
                    {
                        'component': 'VCard',
                        'props': {'title': '管理范围与频率', 'variant': 'outlined', 'class': 'mb-4 pa-2'},
                        'content': [
                            {'component': 'VRow', 'content': [
                                {'component': 'VCol', 'props': {'cols': 12, 'md': 6}, 'content': [{'component': 'VSelect', 'props': {'model': 'site_ids', 'label': '包含站点 (Include)', 'items': site_options, 'multiple': True, 'chips': True, 'clearable': True, 'hint': '仅刷新选中的站点。留空则刷新所有站点。', 'persistent-hint': True}}]},
                                {'component': 'VCol', 'props': {'cols': 12, 'md': 6}, 'content': [{'component': 'VSelect', 'props': {'model': 'exclude_site_ids', 'label': '排除列表 (Exclude)', 'items': site_options, 'multiple': True, 'chips': True, 'clearable': True, 'color': 'error', 'hint': '仅手动选择的站点会被排除，优先级最高；未知结构站点由“跳过未知结构站点”单独控制。', 'persistent-hint': True}}]}
                            ]},
                            {'component': 'VRow', 'content': [
                                {'component': 'VCol', 'props': {'cols': 12, 'md': 6}, 'content': [{'component': 'VTextField', 'props': {'model': 'concurrency', 'label': '刷新并发数', 'type': 'number', 'hint': '默认10。如果网络不稳定，请调小此数值。', 'persistent-hint': True}}]},
                                {'component': 'VCol', 'props': {'cols': 12, 'md': 6}, 'content': [{'component': 'VCronField', 'props': {'model': 'cron', 'label': '执行周期'}}]}
                            ]}
                        ]
                    },
                    {
                        'component': 'VCard',
                        'props': {'title': '非Nexus结构/解析设置', 'variant': 'outlined', 'class': 'mb-4 pa-2'},
                        'content': [
                            {'component': 'VCardText', 'props': {'class': 'text-caption text-grey'}, 'text': '针对非标准NexusPHP站点或无特定解析器的站点设置。'},
                            {'component': 'VRow', 'content': [
                                 {'component': 'VCol', 'props': {'cols': 12, 'md': 5}, 'content': [{'component': 'VSwitch', 'props': {'model': 'skip_structure_check', 'label': '跳过未知结构站点', 'hint': '默认开启。全量刷新会跳过仍无对应解析器的未知结构站点，匹配到解析器时自动重试。也可单站刷新或使用强制检测列表。', 'persistent-hint': True}}]},
                                 {'component': 'VCol', 'props': {'cols': 12, 'md': 7}, 'content': [{'component': 'VSelect', 'props': {'model': 'force_check_sites', 'label': '强制检测列表', 'items': force_check_options, 'multiple': True, 'chips': True, 'clearable': True, 'hint': '即使开启“跳过未知结构站点”，仍会尝试解析所选站点。手动排除不受影响。', 'persistent-hint': True}}]}
                            ]}
                        ]
                    },
                    self._api_sites_form(api_sites),
                    challenge_form(),
                    {
                        'component': 'VDivider', 'props': {'class': 'my-4'}
                    },
                    {
                        'component': 'VRow',
                        'content': [
                             {'component': 'VCol', 'props': {'cols': 12}, 'content': [{'component': 'VSwitch', 'props': {'model': 'clear_data', 'label': '⚠️ 清除所有后宫数据', 'color': 'error', 'hint': '选中并保存后，将清空所有已保存的后宫数据！请谨慎操作。', 'persistent-hint': True}}]}
                        ]
                    }
                ]
            }
        ], {
            "enabled": self._enabled,
            "notify": self._notify,
            "cron": self._cron,
            "onlyonce": self._onlyonce,
            "site_ids": self._nexus_sites,
            "exclude_site_ids": getattr(self, '_exclude_sites', []),
            "concurrency": getattr(self, '_concurrency', 10),
            "skip_structure_check": getattr(self, '_skip_structure_check', True),
            "force_check_sites": current_force_ids,
            "clear_data": False,
            **challenge_form_values(getattr(self, "_config_snapshot", {})),
        }

    def _is_nexusphp(self, site_url: str) -> bool:
        """
        判断是否为NexusPHP站点
        """
        # 简单判断，后续可以添加更多特征
        return "php" in site_url.lower()

    def update_api_site_policy(self, request: dict) -> Response:
        """Record or revoke the data page's per-site opt-in."""
        key = request.get("key")
        forced = request.get("forced")
        if not isinstance(key, str) or not key or type(forced) is not bool:
            return Response(success=False, message="缺少有效的 API 站点或解析状态。")
        if forced and request.get("confirmed") is not True:
            return Response(success=False, message="开启强制解析需要在数据页二次确认。")

        indexers = self.sites.get_indexers()
        manager = self.data_manager
        with manager._lock:
            rows = api_site_rows(indexers, manager.get_site_data())
            if not any(row["key"] == key for row in rows):
                return Response(success=False, message="API 站点配置已变更，请重新打开管理列表。")
            if not manager.set_api_site_forced(key, forced):
                return Response(success=False, message="保存解析状态失败，请重试。")
            rows = api_site_rows(indexers, manager.get_site_data())
        message = "强制解析已开启，将在下次刷新时生效。" if forced else "已恢复跳过解析。"
        return Response(success=True, message=message, data={"api_sites": rows})

    def _api_refresh_skip(self, site):
        if not uses_account_api(site):
            return ""
        if str(site.get("id")) in {str(value) for value in getattr(self, "_exclude_sites", [])}:
            return API_SITE_EXCLUDED_MESSAGE
        keys = forced_api_site_keys(self.data_manager.get_data(API_SITE_OVERRIDES))
        return "" if api_site_key(site) in keys else API_SITE_SKIP_MESSAGE

    def _store_refresh_result(self, site_name, site_url, site_data, *, manual=False, parser_attempt=None):
        """Apply one fetch result to the latest cache while holding the write lock."""
        with self.data_manager._lock:
            status = site_data.get("invite_status") or {}
            reason = compact_invite_reason(status.get("reason", ""))
            empty = ("invitees_complete" not in site_data and not site_data.get("invitees")
                     and not status.get("permanent_count") and not status.get("temporary_count"))
            cached = {}
            if empty or "error" in site_data or _REFRESH_FAILURE.search(reason):
                entry = self.data_manager.get_site_data(site_name)
                cached = entry.get("data") or {}
            if "error" in site_data:
                error = str(site_data.get("error") or "未知原因导致刷新失败")
            elif _REFRESH_FAILURE.search(reason):
                error = reason
            elif (empty and cached.get("invitees")
                  and ("邀请" not in reason or any(word in reason for word in ("失败", "异常", "错误", "无法", "HTTP")))):
                error = f"数据异常，已拦截覆盖 (Reason: {reason})"
            else:
                error = ""

            if error:
                if parser_attempt:
                    if is_unknown_structure(site_data):
                        site_data.update(structure_tag="unknown_structure", unsupported_parser_attempt=parser_attempt)
                    else:
                        site_data.setdefault("structure_tag", "access_pending")
                label = "手动刷新失败" if manual else "刷新失败"
                clean_error = error.replace("[刷新失败]", "").strip()
                updated = dict(cached) if cached else {"invitees": [], "last_success_time": 0, "last_update": 0}
                old_status = updated.get("invite_status") or {"can_invite": False, "permanent_count": 0, "temporary_count": 0}
                updated["invite_status"] = {**old_status, "reason": f"[{time.strftime('%H:%M')} {label}] {clean_error}"}
                updated.update(error=error, fetch_failed=True)
                apply_failure_state(updated, site_data)
            else:
                updated = site_data
                stamp = time.time()
                updated.update(last_success_time=stamp, last_update=stamp)
                if manual:
                    updated["is_manual"] = False
                if not updated.get("structure_tag"):
                    handler = ModuleLoader.get_handler_for_site(site_url, self._site_handlers)
                    updated["structure_tag"] = "specific_handler" if handler and getattr(handler, "site_schema", "") != "nexusphp" else "nexusphp"

            if not self.data_manager.update_site_data(site_name, updated):
                return error + "；缓存保存失败" if error else "保存站点数据失败，请检查数据目录后重试"
            return error

    def refresh_site_action(self, request: dict) -> Response:
        """
        [API] 刷新单个站点数据
        """
        try:
            site_id = request.get("site_id")
            if not site_id:
                return Response(success=False, message="未指定站点ID")

            # 1. 查找站点配置
            target_site = None
            all_sites = self.sites.get_indexers()
            for site in all_sites:
                if str(site.get("id")) == str(site_id):
                    target_site = site
                    break
            
            if not target_site:
                return Response(success=False, message="未找到对应的站点配置")

            site_name = target_site.get("name")
            site_url = target_site.get("url", "")
            skip_reason = self._api_refresh_skip(target_site)
            if skip_reason:
                logger.info(f"跳过站点 {site_name}：{skip_reason}")
                return Response(success=False, message=skip_reason)
            logger.debug(f"手动请求刷新站点: {site_name}")

            # 2. 加载必要的处理器
            if not self._site_handlers:
                self._site_handlers = ModuleLoader.load_site_handlers()

            # 3. 执行获取逻辑
            if uses_account_api(target_site):
                site_data = self._get_site_invite_data(site_name, site_id=site_id)
            else:
                site_data = self._get_site_invite_data(site_name)
            if site_data.get("refresh_skipped"):
                return Response(success=False, message=site_data["refresh_skipped"])

            error = self._store_refresh_result(site_name, site_url, site_data, manual=True)
            if error:
                logger.warning(f"站点 {site_name} 手动刷新失败：{error}")
                return Response(success=False, message=f"刷新失败: {error}")
            if site_data.get("invitees_error"):
                message = f"邀请状态已更新，{site_data['invitees_error']}"
                logger.warning(f"站点 {site_name}：{message}")
            else:
                message = f"刷新成功！已更新数据 ({len(site_data.get('invitees', []))}名成员)"
                logger.info(f"站点 {site_name}：{message}")
            return Response(success=True, message=message)
        except Exception as error:
            logger.error(f"手动刷新站点出错：{type(error).__name__}")
            return Response(success=False, message=f"系统错误：{type(error).__name__}")

    def export_prescription_action(self, apikey: str = None) -> Response:
        """
        [API] 导出药单
        """
        try:
            if apikey is not None and apikey != settings.API_TOKEN:
                 return Response(success=False, message="API令牌错误或未授权")
            
            if not self.presc:
                return Response(success=False, message="药单组件未初始化")

            content = self.presc.get_csv_content()
            if not content:
                 return Response(success=False, message="暂无药单数据")

            timestamp = time.strftime("%Y%m%d_%H%M%S")
            filename = f"邀请数量清单_{timestamp}.csv"

            return Response(success=True, data={
                "filename": filename,
                "content": content,
                "count": 1
            })

        except Exception as e:
            logger.error(f"导出药单失败: {str(e)}")
            return Response(success=False, message=f"导出失败: {str(e)}")

    def _get_data_analysis_component(self, cached_data, *, indexers=None):
        """
        生成后宫数据分析组件
        修改：返回 Panel 列表而非组件，支持链接跳转，修复相对路径
        """
        if not cached_data:
            return []

        site_url_map = {}
        try:
            for site in (self.sites.get_indexers() if indexers is None else indexers):
                site_url_map[site.get("name")] = site.get("url", "")
        except:
            pass

        # --- 1. 数据统计 ---
        stats = {
            "levels": {},
            "emails": {},
            "users_traffic": [],
            "total_users": 0
        }

        for site_name, cache in cached_data.items():
            if not isinstance(cache, dict): continue

            site_data = cache.get("data", {})
            invitees = cached_field(site_data, "invitees", list)

            # 获取当前站点基础URL
            base_url = site_url_map.get(site_name, "")

            for u in invitees:
                stats["total_users"] += 1
                username = u.get("username", "未知")
                
                # A. 基础
                lvl = u.get("level") or u.get("class") or u.get("rank") or "未知"
                stats["levels"][lvl] = stats["levels"].get(lvl, 0) + 1
                
                email = u.get("email", "")
                if "@" in email:
                    domain = email.split("@")[-1].lower()
                    stats["emails"][domain] = stats["emails"].get(domain, 0) + 1
                
                # B. 流量
                up_str = u.get("uploaded", "0")
                down_str = u.get("downloaded", "0")
                up_raw = self._parse_size(up_str)
                down_raw = self._parse_size(down_str)
                
                # C. 链接补全
                profile_url = u.get("profile_url", "")
                if profile_url and not profile_url.startswith("http") and base_url:
                    profile_url = urljoin(base_url, profile_url)

                stats["users_traffic"].append({
                    "name": username,
                    "site": site_name,
                    "profile_url": profile_url,
                    "up_raw": up_raw,
                    "down_raw": down_raw,
                    "up_str": up_str,
                    "down_str": down_str
                })

        if stats["total_users"] == 0: return []

        # --- 2. 辅助绘图函数 ---
        def build_rank_list(title, sorted_data, value_key, label_key, color, icon, unit_suffix=""):
            top_10 = sorted_data[:10]
            max_val = top_10[0][value_key] if top_10 else 1
            
            list_items = []
            for item in top_10:
                val = item[value_key]
                pct = (val / max_val) * 100 if max_val > 0 else 0
                display_val = item.get(label_key, f"{val:.2f}")
                
                # 构建用户名显示组件
                name_component = {"component": "span", "props": {"class": "font-weight-bold mr-1"}, "text": item['name']}
                if item.get('profile_url'):
                    name_component = {
                        "component": "a", 
                        "props": {
                            "href": item['profile_url'], 
                            "target": "_blank", 
                            "class": "font-weight-bold mr-1 text-decoration-none text-primary",
                            "style": "border-bottom: 1px dashed rgba(var(--v-theme-primary), 0.5);"
                        }, 
                        "text": item['name']
                    }

                list_items.append({
                    "component": "div", "props": {"class": "mb-3"},
                    "content": [
                        {"component": "div", "props": {"class": "d-flex justify-space-between text-caption mb-1"}, "content": [
                            {"component": "div", "content": [
                                name_component,
                                {"component": "VChip", "props": {"size": "x-small", "variant": "tonal", "color": "grey"}, "text": item['site']}
                            ]},
                            {"component": "span", "props": {"class": "font-weight-bold"}, "text": f"{display_val} {unit_suffix}"}
                        ]},
                        {"component": "VProgressLinear", "props": {
                            "model-value": pct, "color": color, "height": 8, "rounded": True,
                            "aria-label": f"{item['name']}的{title}相对榜首比例",
                        }}
                    ]
                })
            return {
                "component": "VCard", "props": {"variant": "outlined", "class": "h-100 pa-3"},
                "content": [
                    {"component": "div", "props": {"class": "text-subtitle-2 font-weight-bold mb-3 d-flex align-center"}, "content": [
                        {"component": "VIcon", "props": {"color": color, "size": "small", "class": "mr-2"}, "text": icon},
                        {"component": "span", "text": title}
                    ]},
                    {"component": "div", "content": list_items if list_items else [{"component": "div", "text": "暂无数据"}]}
                ]
            }

        def build_dist_list(title, data_dict, color_func):
            sorted_items = sorted(data_dict.items(), key=lambda x: x[1], reverse=True)[:8]
            list_items = []
            for k, v in sorted_items:
                pct = (v / stats["total_users"]) * 100
                color = color_func(k)
                list_items.append({
                    "component": "div", "props": {"class": "mb-3"},
                    "content": [
                        {"component": "div", "props": {"class": "d-flex justify-space-between text-caption mb-1"}, "content": [
                            {"component": "span", "props": {"class": "font-weight-bold"}, "text": k},
                            {"component": "span", "text": f"{v}人 ({pct:.1f}%)"}
                        ]},
                        {"component": "VProgressLinear", "props": {
                            "model-value": pct, "color": color, "height": 6, "rounded": True,
                            "aria-label": f"{title} · {k}占比",
                        }}
                    ]
                })
            return {
                "component": "VCard", "props": {"variant": "outlined", "class": "h-100 pa-3"},
                "content": [
                    {"component": "div", "props": {"class": "text-subtitle-2 font-weight-bold mb-3"}, "text": title},
                    {"component": "div", "content": list_items}
                ]
            }

        # --- 3. 准备数据 ---
        upload_rank = sorted(stats["users_traffic"], key=lambda x: x["up_raw"], reverse=True)
        download_rank = sorted(stats["users_traffic"], key=lambda x: x["down_raw"], reverse=True)

        # --- 4. 构建面板 ---
        panels = []
        
        # 面板1：流量排行
        panels.append({
            "component": "VExpansionPanel",
            "content": [
                {"component": "VExpansionPanelTitle", "content": [
                    {"component": "VIcon", "props": {"icon": "mdi-rocket-launch", "color": "blue", "class": "mr-2", "data-nexus-heading-icon": "流量排行"}},
                    {"component": "span", "text": "流量排行榜 (Top 10)"}
                ]},
                {"component": "VExpansionPanelText", "content": [{"component": "VRow", "props": {"dense": True}, "content": [
                    {"component": "VCol", "props": {"cols": 12, "md": 6}, "content": [build_rank_list("上传量", upload_rank, "up_raw", "up_str", "blue", "mdi-upload")]},
                    {"component": "VCol", "props": {"cols": 12, "md": 6}, "content": [build_rank_list("下载量", download_rank, "down_raw", "down_str", "green", "mdi-download")]}
                ]}]}
            ]
        })
        
        # 面板2：基础分布
        panels.append({
            "component": "VExpansionPanel",
            "content": [
                {"component": "VExpansionPanelTitle", "content": [
                    {"component": "VIcon", "props": {"icon": "mdi-account-group", "color": "indigo", "class": "mr-2", "data-nexus-heading-icon": "成员分布"}},
                    {"component": "span", "text": "成员分布概览"}
                ]},
                {"component": "VExpansionPanelText", "content": [{"component": "VRow", "props": {"dense": True}, "content": [
                    {"component": "VCol", "props": {"cols": 12, "md": 6}, "content": [build_dist_list("等级分布", stats["levels"], lambda x: "indigo")]},
                    {"component": "VCol", "props": {"cols": 12, "md": 6}, "content": [build_dist_list("邮箱后缀", stats["emails"], lambda x: "deep-purple")]}
                ]}]}
            ]
        })

        # 直接返回 panels 列表，以便在 get_page 中合并
        return panels

    def _get_analysis_component(self, cached_data, *, focus_list=None):
        """
        生成后宫分析组件 (交互逻辑优化版：全选状态下点击子项自动切换为单选)
        *修复：关注按钮图标不显示的问题*
        """
        if not cached_data:
            return []

        if focus_list is None:
            focus_list = set(focused_usernames(self.data_manager.get_site_data()))

        # ================= 数据预处理 =================
        user_map = {}
        email_map = {}
        
        stats_counter = {
            "normal": 0, "banned": 0, "inactive": 0, "multi_user": 0, "multi_email": 0
        }
        site_counter = {} 

        # 1. 遍历数据
        for site_name, cache in cached_data.items():
            if not isinstance(cache, dict): continue

            site_data = cache.get("data", {})
            invitees = cached_field(site_data, "invitees", list)

            # 初始化站点计数
            if site_name not in site_counter:
                site_counter[site_name] = 0

            for member_index, person in enumerate(invitees):
                username = person.get('username', '未知').strip()
                email = person.get('email', '').strip()
                level = person.get('level') or person.get('class') or person.get('rank') or person.get('group') or '-'
                is_banned = invitee_account_state(person) == 'disabled'
                is_inactive = invitee_account_state(person) == 'inactive'
                
                if not username: continue

                if username not in user_map:
                    user_map[username] = {
                        "emails": set(),
                        "sites": [],
                        "has_ban": False,
                        "ban_sites": [],
                        "inactive_sites": [],
                        "levels": {}, 
                        "member_keys": [],
                    }
                
                if email:
                    user_map[username]["emails"].add(email)
                    if email not in email_map:
                        email_map[email] = set()
                    email_map[email].add(username)

                user_map[username]["member_keys"].append(member_key(site_name, member_index))
                user_map[username]["sites"].append({
                    "site": site_name,
                    "banned": is_banned,
                    "inactive": is_inactive,
                    "level": level
                })
                
                user_map[username]["levels"][site_name] = level

                if is_banned:
                    user_map[username]["has_ban"] = True
                    user_map[username]["ban_sites"].append(site_name)
                if is_inactive:
                    user_map[username]["inactive_sites"].append(site_name)

        # 2. 生成行数据
        table_rows = []
        
        sorted_users = sorted(user_map.items(), key=lambda x: (
            not x[1]['has_ban'],
            all(len(email_map.get(e, set())) <= 1 for e in x[1]['emails']),
            len(x[1]['emails']) <= 1,
            -len(x[1]['sites'])
        ))

        related_groups = {}
        for idx, (username, info) in enumerate(sorted_users):
            emails = list(info['emails'])
            has_multi_email = len(emails) > 1
            
            # Do not repeat a potentially huge same-email name list in every
            # row. The full group remains searchable by its email address.
            group_key = tuple(sorted(emails))
            if group_key not in related_groups:
                group = set().union(*(email_map[email] for email in emails)) if emails else set()
                related_groups[group_key] = (max(0, len(group) - 1), group if len(group) <= 6 else tuple(sorted(group)[:6]))
            related_count, group_preview = related_groups[group_key]
            related_usernames = {name for name in group_preview if name != username}
            if related_count > 5:
                related_usernames = sorted(related_usernames)[:3]
            
            primary_status = "normal"
            sort_weight = 4
            
            if info['has_ban']:
                primary_status = "banned"
                sort_weight = 1
                stats_counter["banned"] += 1
            elif info['inactive_sites']:
                primary_status = "inactive"
                sort_weight = 2
                stats_counter["inactive"] += 1
            elif related_usernames:
                primary_status = "multi_user"
                sort_weight = 2
                stats_counter["multi_user"] += 1
            elif has_multi_email:
                primary_status = "multi_email"
                sort_weight = 3
                stats_counter["multi_email"] += 1
            else:
                stats_counter["normal"] += 1
            
            user_site_names = []
            site_chips = []
            
            is_focused_user = username in focus_list

            for site_info in info['sites']:
                site_name = site_info['site']
                if site_name in site_counter:
                    site_counter[site_name] += 1
                user_site_names.append(site_name)
                
                site_color = "error" if site_info['banned'] else "warning" if site_info['inactive'] else "success"
                site_icon = "mdi-cancel" if site_info['banned'] else "mdi-account-clock-outline" if site_info['inactive'] else "mdi-check-circle"
                
                chip_text = f"{site_name}"
                if site_info['level'] and site_info['level'] != '-':
                     chip_text += f" ({site_info['level']})"

                site_chips.append({
                    "component": "VChip",
                    "props": {
                        "color": site_color, 
                        "size": "small", 
                        "class": "mr-1 mb-1 font-weight-bold", 
                        "variant": "tonal", 
                        "prepend-icon": site_icon
                    },
                    "text": chip_text
                })

            anomaly_content = []
            if info['has_ban']:
                banned_str = ",".join(info['ban_sites'])
                anomaly_content.append({
                    "component": "VChip",
                    "props": {"color": "error", "size": "small", "class": "mr-1 mb-1 font-weight-bold"},
                    "text": f"{banned_str} 被Ban"
                })
            if info['inactive_sites']:
                inactive_sites = ",".join(info['inactive_sites'])
                anomaly_content.append({
                    "component": "VChip",
                    "props": {"color": "warning", "size": "small", "variant": "tonal", "class": "mr-1 mb-1 font-weight-bold"},
                    "text": f"{inactive_sites} 未启用"
                })
            if related_usernames:
                anomaly_content.append({
                    "component": "VChip",
                    "props": {"color": "deep-orange", "size": "small", "variant": "outlined", "class": "mr-1 mb-1 font-weight-bold"},
                    "text": "多用户名"
                })
                related_text = f"同邮: {','.join(related_usernames)}"
                if related_count > 5:
                    related_text += f" 等{related_count}人（搜索邮箱可查看全部）"
                anomaly_content.append({"component": "div", "props": {"class": "text-caption text-error font-weight-bold"}, "text": related_text})
            if has_multi_email:
                anomaly_content.append({
                    "component": "VChip",
                    "props": {"color": "warning", "size": "small", "class": "mr-1 mb-1 font-weight-bold"},
                    "text": "多邮箱"
                })
            if primary_status == "normal":
                anomaly_content.append({
                    "component": "VChip",
                    "props": {"color": "success", "size": "small", "variant": "tonal", "class": "font-weight-bold"},
                    "text": "正常"
                })

            search_keywords = f"{username.lower()} {' '.join(e.lower() for e in emails)}"
            site_keywords = ",".join(user_site_names)

            focus_icon = "mdi-star" if is_focused_user else "mdi-star-outline"
            focus_color = "amber" if is_focused_user else "grey"
            
            dummy_site = user_site_names[0] if user_site_names else ""

            table_rows.append({
                "component": "tr",
                "props": {
                    "class": "analysis-row",
                    "data-idx": idx,
                    "data-search": search_keywords,
                    "data-status": primary_status,
                    "data-sites": site_keywords,
                    "data-weight": sort_weight,
                    "data-nexus-member-keys": info['member_keys'],
                    "data-nexus-sites": user_site_names
                },
                "content": [
                    {"component": "td", "props": {"style": "width: 50px; text-align: center;"}, "content": [
                        {"component": "VBtn", "props": {
                            "icon": True, 
                            "variant": "text",
                            "density": "compact",
                            "size": "small",
                            "color": focus_color,
                            "data-nexus-focus-user": username, "data-nexus-focus-site": dummy_site,
                            "aria-pressed": str(bool(is_focused_user)).lower(),
                            "onclick": f"if(window.NexusFocus) window.NexusFocus.toggle({json.dumps(dummy_site)}, {json.dumps(username)}, this)"
                        }, "content": [
                             {"component": "VIcon", "text": focus_icon},
                             {"component": "VTooltip", "props": {"activator": "parent", "location": "top"}, "text": f"关注/取关 {username}"}
                        ]}
                    ]},
                    {"component": "td", "props": {"class": "text-body-2 font-weight-bold"}, "text": username},
                    {"component": "td", "content": [{"component": "div", "props": {"class": "text-body-2"}, "text": e} for e in emails]},
                    {"component": "td", "content": site_chips}, 
                    {"component": "td", "content": anomaly_content},
                ]
            })

        valid_status_vals = []
        status_opts_def = [
            {"val": "banned", "count": stats_counter['banned']},
            {"val": "inactive", "count": stats_counter['inactive']},
            {"val": "multi_user", "count": stats_counter['multi_user']},
            {"val": "multi_email", "count": stats_counter['multi_email']},
            {"val": "normal", "count": stats_counter['normal']}
        ]
        for opt in status_opts_def:
            if opt['count'] > 0:
                valid_status_vals.append(opt['val'])
        
        valid_site_vals = [s for s, c in site_counter.items() if c > 0]
        
        js_status_arr = json.dumps(valid_status_vals)
        js_site_arr = json.dumps(valid_site_vals)

        if not table_rows:
            return []

        table_rows.append({
            "component": "tr",
            "props": {"id": "analysis-empty-row", "style": "display: none;"},
            "content": [{
                "component": "td",
                "props": {"colspan": "5", "class": "text-center py-8 text-grey"},
                "content": [
                    {"component": "VIcon", "props": {"icon": "mdi-magnify-remove-outline", "size": "x-large", "class": "mb-2"}},
                    {"component": "div", "text": "暂无匹配数据，请调整筛选条件"}
                ]
            }]
        })

        js_logic = f"""
            var priorAnalysisState = window.NexusAnalysis && window.NexusAnalysis.state;
            if (!window.NexusAnalysis || window.NexusAnalysis.viewVersion !== 3) {{
                window.NexusAnalysis = {{
                    viewVersion: 3,
                    state: {{
                        allOptions: {{ 
                            status: {js_status_arr}, 
                            sites: {js_site_arr} 
                        }},
                        activeFilters: {{ 
                            status: {js_status_arr}, 
                            sites: {js_site_arr} 
                        }},
                        sort: {{ col: -1, dir: 0 }}
                    }},
                    
                    toggleFilter: function(type, value) {{
                        var current = this.state.activeFilters[type];
                        var allOpts = this.state.allOptions[type];
                        
                        if (value === 'ALL') {{
                            if (current.length === allOpts.length) {{
                                this.state.activeFilters[type] = [];
                            }} else {{
                                this.state.activeFilters[type] = [].concat(allOpts);
                            }}
                        }} else {{
                            if (current.length === allOpts.length) {{
                                this.state.activeFilters[type] = [value];
                            }} else {{
                                if (current.includes(value)) {{
                                    this.state.activeFilters[type] = current.filter(function(v){{ return v !== value; }});
                                }} else {{
                                    this.state.activeFilters[type].push(value);
                                }}
                            }}
                        }}
                        this.render();
                    }},
                    
                    render: function() {{
                        var state = this.state;
                        var signature = JSON.stringify([state.activeFilters, state.allOptions]);
                        if (this._chipSignature !== signature) {{
                        this._chipSignature = signature;
                        document.querySelectorAll('.analysis-filter-chip').forEach(function(chip) {{
                            var type = chip.getAttribute('data-type');
                            var val = chip.getAttribute('data-val');
                            var orgColor = chip.getAttribute('data-org-color') || 'primary';
                            
                            var activeList = state.activeFilters[type];
                            var allOpts = state.allOptions[type];
                            var isActive = false;
                            
                            if (val === 'ALL') {{
                                isActive = (activeList.length === allOpts.length && allOpts.length > 0);
                            }} else {{
                                isActive = activeList.includes(val);
                            }}
                            chip.setAttribute('aria-pressed', String(isActive));
                            
                            chip.classList.remove('v-chip--variant-flat', 'v-chip--variant-outlined', 'v-chip--variant-tonal');
                            chip.classList.remove('text-' + orgColor, 'bg-' + orgColor, 'text-grey', 'text-white');
                            
                            if (isActive) {{
                                chip.classList.add('v-chip--variant-flat');
                                chip.classList.add('bg-' + orgColor);
                                chip.classList.add('text-white');
                                chip.classList.add('elevation-2');
                                chip.style.opacity = '1';
                                chip.style.filter = 'grayscale(0%)';
                            }} else {{
                                chip.classList.add('v-chip--variant-outlined');
                                chip.classList.add('text-grey'); 
                                chip.classList.remove('elevation-2');
                                chip.style.opacity = '0.7';
                                chip.style.filter = 'grayscale(100%)';
                            }}
                        }});
                        }}
                        
                        if (window.NexusAnalysisView) {{ window.NexusAnalysisView.render(state); return; }}
                        var searchInput = document.getElementById('analysis-search-input');
                        var searchVal = (searchInput ? searchInput.value : '').toLowerCase();
                        var rows = document.querySelectorAll('.analysis-row');
                        var visibleCount = 0;
                        
                        rows.forEach(function(row) {{
                            var status = row.getAttribute('data-status');
                            var sites = row.getAttribute('data-sites').split(',');
                            var searchData = row.getAttribute('data-search');
                            
                            var matchSearch = !searchVal || searchData.includes(searchVal);
                            var matchStatus = state.activeFilters.status.includes(status);
                            var matchSites = sites.some(function(s){{ return state.activeFilters.sites.includes(s); }});
                            
                            if (matchSearch && matchStatus && matchSites) {{
                                row.style.display = '';
                                visibleCount++;
                            }} else {{
                                row.style.display = 'none';
                            }}
                        }});
                        
                        var emptyRow = document.getElementById('analysis-empty-row');
                        if (emptyRow) {{
                            emptyRow.style.display = (visibleCount === 0) ? '' : 'none';
                        }}
                    }},
                    
                    sort: function(colIdx, th) {{
                        var tableBody = document.querySelector(".analysis-table table tbody");
                        if (!tableBody) return;
                        
                        var dir = this.state.sort.dir;
                        if (this.state.sort.col !== colIdx) {{
                            dir = 1; 
                        }} else {{
                            dir = (dir + 1) % 3; 
                        }}
                        this.state.sort = {{ col: colIdx, dir: dir }};
                        
                        document.querySelectorAll('.analysis-sort-th').forEach(function(header) {{
                            header.style.backgroundColor = '';
                            header.classList.remove('text-primary');
                            var title = header.getAttribute('data-title');
                            var textSpan = header.querySelector('.header-text');
                            if(textSpan && title) textSpan.textContent = title;
                        }});
                        
                        if (dir !== 0) {{
                            th.style.backgroundColor = 'rgba(var(--v-theme-primary), 0.1)'; 
                            if (!th.style.backgroundColor) th.style.backgroundColor = 'rgba(0, 0, 0, 0.05)';
                            th.classList.add('text-primary');
                            var arrow = (dir === 1) ? ' ⬆' : ' ⬇';
                            var textSpan = th.querySelector('.header-text');
                            if(textSpan) textSpan.textContent += arrow;
                        }}
                        
                        if (window.NexusAnalysisView) {{ window.NexusAnalysisView.render(this.state); return; }}
                        var rows = Array.from(document.querySelectorAll('.analysis-row'));
                        var emptyRow = document.getElementById('analysis-empty-row');
                        
                        if(emptyRow && emptyRow.parentNode) emptyRow.parentNode.removeChild(emptyRow);
                        
                        rows.sort(function(a, b) {{
                            if (dir === 0) return parseInt(a.getAttribute('data-idx')) - parseInt(b.getAttribute('data-idx'));
                            var valA, valB;
                            if (colIdx === 4) {{
                                valA = parseInt(a.getAttribute('data-weight'));
                                valB = parseInt(b.getAttribute('data-weight'));
                            }} else {{
                                valA = a.children[colIdx].textContent.trim().toLowerCase();
                                valB = b.children[colIdx].textContent.trim().toLowerCase();
                            }}
                            if (valA < valB) return dir === 1 ? -1 : 1;
                            if (valA > valB) return dir === 1 ? 1 : -1;
                            return 0;
                        }});
                        
                        rows.forEach(function(row) {{ tableBody.appendChild(row); }});
                        if(emptyRow) tableBody.appendChild(emptyRow);
                    }}
                }};
                if (priorAnalysisState) window.NexusAnalysis.state = priorAnalysisState;
            }}
            
            var nextOptions = {{status: {js_status_arr}, sites: {js_site_arr}}};
            ['status', 'sites'].forEach(function(type) {{
                var state = window.NexusAnalysis.state;
                var wasAll = state.activeFilters[type].length === state.allOptions[type].length;
                state.activeFilters[type] = wasAll ? nextOptions[type].slice() : state.activeFilters[type].filter(function(value) {{ return nextOptions[type].includes(value); }});
                state.allOptions[type] = nextOptions[type];
            }});
            if(window.NexusAnalysis) {{ window.NexusAnalysis._chipSignature = null; window.NexusAnalysis.render(); }}
        """.replace('\n', ' ')
        
        js_injector = {
            "component": "div",
            "props": {"style": "display: none;"},
            "content": [{
                "component": "img",
                "props": {
                    "src": "data:image/png;base64,AA==",
                    "onerror": js_logic
                }
            }]
        }

        status_chips = []
        status_chips.append({
            "component": "VChip",
            "props": {
                "color": "primary", "variant": "flat", "size": "small",
                "class": "mr-2 mb-2 cursor-pointer analysis-filter-chip font-weight-bold",
                "data-type": "status", "data-val": "ALL", "data-org-color": "primary",
                "onclick": "if(window.NexusAnalysis) window.NexusAnalysis.toggleFilter('status', 'ALL')"
            },
            "text": "全选"
        })
        
        status_opts_def_ui = [
            {"label": f"🚫 被Ban ({stats_counter['banned']})", "val": "banned", "color": "error"},
            {"label": f"未启用 ({stats_counter['inactive']})", "val": "inactive", "color": "warning"},
            {"label": f"🎭 多ID ({stats_counter['multi_user']})", "val": "multi_user", "color": "deep-orange"},
            {"label": f"📧 多邮箱 ({stats_counter['multi_email']})", "val": "multi_email", "color": "warning"},
            {"label": f"✅ 正常 ({stats_counter['normal']})", "val": "normal", "color": "success"},
        ]
        for opt in status_opts_def_ui:
            if stats_counter[opt['val']] == 0 and opt['val'] != 'normal': continue
            status_chips.append({
                "component": "VChip",
                "props": {
                    "color": opt["color"], "variant": "flat", "size": "small",
                    "class": "mr-2 mb-2 cursor-pointer analysis-filter-chip font-weight-bold",
                    "data-type": "status", "data-val": opt['val'], "data-org-color": opt["color"],
                    "onclick": f"if(window.NexusAnalysis) window.NexusAnalysis.toggleFilter('status', '{opt['val']}')"
                },
                "text": opt["label"]
            })
            
        site_filter_chips = []
        site_filter_chips.append({
            "component": "VChip",
            "props": {
                "color": "primary", "variant": "flat", "size": "small",
                "class": "mr-2 mb-2 cursor-pointer analysis-filter-chip font-weight-bold",
                "data-type": "sites", "data-val": "ALL", "data-org-color": "primary",
                "onclick": "if(window.NexusAnalysis) window.NexusAnalysis.toggleFilter('sites', 'ALL')"
            },
            "text": "全选"
        })
        
        for site, count in site_counter.items():
            if count == 0: continue
            site_filter_chips.append({
                "component": "VChip",
                "props": {
                    "color": "primary", "variant": "flat", "size": "small",
                    "class": "mr-2 mb-2 cursor-pointer analysis-filter-chip font-weight-bold",
                    "data-type": "sites", "data-val": site, "data-org-color": "primary",
                    "onclick": f"if(window.NexusAnalysis) window.NexusAnalysis.toggleFilter('sites', {json.dumps(site, ensure_ascii=False)})"
                },
                "text": f"{site} ({count})"
            })

        headers = [
            {"text": "关注", "idx": 0},
            {"text": "用户名", "idx": 1},
            {"text": "邮箱", "idx": 2},
            {"text": "站点分布", "idx": 3},
            {"text": "异常检测", "idx": 4}
        ]
        
        header_content = []
        for h in headers:
            header_content.append({
                "component": "th",
                "props": {
                    "class": "analysis-sort-th", 
                    "style": "cursor: pointer; user-select: none; min-width: 80px; transition: background-color 0.2s;", 
                    "data-title": h["text"],
                    "onclick": f"if(window.NexusAnalysis) window.NexusAnalysis.sort({h['idx']}, this)",
                    "title": "点击排序"
                },
                "content": [
                    {"component": "div", "props": {"class": "d-flex align-center"}, "content": [
                        {"component": "span", "text": h["text"], "props": {"class": "header-text text-body-2 font-weight-bold"}}
                    ]}
                ]
            })

        return [
            {
                "component": "VExpansionPanel",
                "content": [
                    {
                        "component": "VExpansionPanelTitle",
                        "content": [
                            {"component": "VIcon", "props": {"icon": "mdi-google-analytics", "color": "deep-purple", "class": "mr-2", "data-nexus-heading-icon": "后宫筛选"}},
                            {"component": "span", "text": "后宫筛选"}
                        ]
                    },
                    {
                        "component": "VExpansionPanelText",
                        "props": {"class": "pa-0"},
                        "content": [
                            js_injector,
                            # 控制栏
                            {
                                "component": "div",
                                "props": {"class": "pa-3 nexus-analysis-filter"},
                                "content": [
                                    {
                                        "component": "VRow",
                                        "props": {"align": "center", "dense": True},
                                        "content": [
                                            {
                                                "component": "VCol",
                                                "props": {"cols": 12, "md": 4},
                                                "content": [{
                                                    "component": "VTextField",
                                                    "props": {
                                                        "id": "analysis-search-input",
                                                        "placeholder": "搜索用户名或邮箱...",
                                                        "density": "compact", "variant": "outlined", "bg-color": "surface", "aria-label": "搜索用户名或邮箱",
                                                        "prepend-inner-icon": "mdi-magnify", "hide-details": True, "clearable": True,
                                                        "oninput": "if(window.NexusAnalysis) window.NexusAnalysis.render()", 
                                                        "onclear": "setTimeout(function(){if(window.NexusAnalysis) window.NexusAnalysis.render()}, 100)"
                                                    }
                                                }]
                                            },
                                            {
                                                "component": "VCol",
                                                "props": {"cols": 12, "md": 8},
                                                "content": [
                                                    {"component": "div", "props": {"class": "d-flex align-center flex-wrap"}, "content": [
                                                        {"component": "span", "props": {"class": "text-caption mr-2 font-weight-bold text-grey-darken-1"}, "text": "状态:"},
                                                    ] + status_chips}
                                                ]
                                            }
                                        ]
                                    },
                                    {
                                        "component": "div", 
                                        "props": {"class": "mt-2 d-flex align-center flex-wrap"},
                                        "content": [
                                            {"component": "span", "props": {"class": "text-caption mr-2 font-weight-bold text-grey-darken-1"}, "text": "站点:"}
                                        ] + site_filter_chips
                                    }
                                ]
                            },
                            # 表格
                            {
                                "component": "VTable",
                                "props": {"density": "compact", "hover": True, "class": "analysis-table"},
                                "content": [
                                    {"component": "thead", "content": [{"component": "tr", "content": header_content}]},
                                    {"component": "tbody", "content": table_rows}
                                ]
                            }
                        ]
                    }
                ]
            }
        ]

    def toggle_pin_action(self, request: dict) -> Response:
        return self._toggle_site_position(request.get("site_name"), "pinned", "pinned_bottom", "置顶")

    def _toggle_site_position(self, site_name, field, opposite, label):
        if not isinstance(site_name, str) or not site_name:
            return Response(success=False, message="未指定站点名称")
        try:
            manager = self.data_manager
            with manager._lock:
                entry = manager.get_site_data(site_name)
                # API sites are visible before their first refresh. Store only the position then.
                if not isinstance(entry, dict) or (not entry and not any(
                    site.get("name") == site_name and uses_account_api(site) for site in self.sites.get_indexers()
                )):
                    return Response(success=False, message=f"未找到站点 {site_name} 的数据")
                current = dict(entry.get("data") or {})
                selected = not current.get(field, False)
                current[field] = selected
                if selected:
                    current[opposite] = False
                if not manager.set_data(site_name, {**entry, "data": current}):
                    return Response(success=False, message=f"保存{label}状态失败，请重试")

            action = f"已设置{label}" if selected else f"已取消{label}"
            return Response(success=True, message=f"【{site_name}】{action}")

        except Exception as e:
            logger.error(f"切换{label}状态失败: {str(e)}")
            return Response(success=False, message=f"操作失败: {str(e)}")

    def _build_stat_col_mini(self, label, value, icon, color):
        """
        辅助：构建小号统计块
        """
        return {
            "component": "VCol",
            "props": {"cols": 6},
            "content": [{
                "component": "div",
                "props": {"style": "text-align: center;"},
                "content": [
                    {"component": "div", "props": {"class": "text-caption text-grey-darken-2 font-weight-bold"}, "text": label},
                    {"component": "div", "props": {"class": "font-weight-black text-body-1", "style": f"color: rgb(var(--v-theme-{color})) !important" if "rgb" not in color else f"color: {color} !important"}, "content": [
                        {"component": "VIcon", "props": {"size": "x-small", "class": "mr-1", "color": color}, "text": icon},
                        {"component": "span", "text": str(value)}
                    ]}
                ]
            }]
        }

    def toggle_pin_bottom_action(self, request: dict) -> Response:
        return self._toggle_site_position(request.get("site_name"), "pinned_bottom", "pinned", "沉底")

    def import_manual(self, site_id: str, html_content: str) -> Response:
        """Parse and persist the supplied invitation page using the configured site."""
        if not html_content or not str(html_content).strip():
            return Response(success=False, message="导入失败：HTML内容为空")
        try:
            html_content = str(html_content)
            sites = self.sites.get_indexers()
            if site_id and str(site_id) not in ("auto", "None"):
                site = next((row for row in sites if str(row.get("id")) == str(site_id) or row.get("name") == str(site_id)), None)
                if site is None:
                    return Response(success=False, message=f"未找到指定的站点信息 (ID: {site_id})")
            else:
                site = self._match_import_site(sites, html_content)
                if site is None:
                    return Response(success=False, message="自动识别失败：HTML中未找到已知站点的URL特征，请手动选择站点。")

            name = site.get("name")
            result = parse_manual_html(site, html_content, self._site_handlers)
            if result.get("error"):
                return Response(success=False, message=str(result["error"]))
            status = result.setdefault("invite_status", {})
            count = len(result.get("invitees", []))
            if not (count or status.get("permanent_count") or status.get("temporary_count") or status.get("reason")):
                return Response(success=False, message=f"未能从【{name}】的 HTML 中提取邀请数据，请确认所选文件是邀请页面。")
            if not status.get("reason"):
                status["reason"] = "手动导入数据" if status.get("can_invite") else "手动导入数据 (未检测到名额)"
            stamp = time.time()
            result.update(is_manual=True, manual_time=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stamp)), last_success_time=stamp)
            if not self.data_manager.update_site_data(name, result):
                return Response(success=False, message="导入失败：无法保存站点数据，请检查数据目录后重试。")
            message = f"已导入【{name}】的邀请数据，共 {count} 名成员。"
            logger.info(message)
            return Response(success=True, message=message)
        except Exception as error:
            logger.error(f"手动导入失败：{type(error).__name__}")
            return Response(success=False, message=f"手动导入失败：{type(error).__name__}")

    def get_page(self, *, site_data=None, indexers=None) -> List[dict]:
        """
        详情页面 
        """
        try:
            # 1. 初始化
            page_content = []

            try:
                plugin_id = self.__class__.__name__
            except:
                plugin_id = "nexusinvitee"

            sys_token = ""  # Host client supplies session authentication.

            if site_data is None:
                site_data = self.data_manager.get_site_data()
            if indexers is None:
                indexers = self.sites.get_indexers()
            sites, stats = summarize_overview(site_data, indexers)
            cached_data = {name: row for name, row in site_data.items() if isinstance(row, dict)}
            site_options = [{"title": site.get("name"), "value": site.get("id")} for site in indexers]

            focus_list = set(focused_usernames(site_data))
            prescription = Prescription()

            # 2. JS 逻辑
            import_js = f"""
            window.NexusRequest = async function(url, options) {{
                const client = window.NexusApiClient || window.MoviePilotAPI;
                if (!client) throw new Error('请更新前端：宿主未提供 MoviePilotAPI');
                const target = new URL(url, window.location.origin);
                target.searchParams.delete('token');
                target.searchParams.delete('apikey');
                const endpoint = target.pathname.split('/api/v1/').pop() + target.search;
                const method = ((options && options.method) || 'GET').toUpperCase();
                const mutation = /[/](refresh_site|import_manual|toggle_pin|toggle_pin_bottom|toggle_focus)([?]|$)/.test(endpoint);
                if (mutation && window.NexusLive) window.NexusLive.mutation(true);
                try {{
                    const raw = method === 'GET' ? await client.get(endpoint) :
                        await client.post(endpoint, options && options.body ? JSON.parse(options.body) : {{}});
                    const payload = raw && raw.status && raw.data !== undefined ? raw.data : raw;
                    return {{ status: 200, ok: true, json: async () => payload }};
                }} finally {{
                    if (mutation && window.NexusLive) window.NexusLive.mutation(false);
                }}
            }};
            window.NexusImport = {{
                loading: false,
                pluginId: "{plugin_id}",
                apiToken: "{sys_token}", 
                
                handleFile: function(input) {{
                    if (input.files && input.files[0]) {{
                        var file = input.files[0];
                        var reader = new FileReader();
                        var that = this;
                        reader.onload = function(e) {{
                            var content = e.target.result;
                            var textArea = document.getElementById('import-html-content');
                            if(textArea) {{
                                textArea.value = content;
                                textArea.dispatchEvent(new Event('input'));
                                that.detect(content);
                            }}
                        }};
                        reader.readAsText(file, 'UTF-8');
                    }}
                }},

                detect: function(content) {{
                    if (!content || content.length < 50) return;
                    var msgBox = document.getElementById('import-msg-box');
                    msgBox.style.display = 'block';
                    msgBox.className = 'v-alert v-theme--light bg-info v-alert--density-default v-alert--variant-tonal';
                    msgBox.innerHTML = '<div class="v-alert__content">🔍 正在分析站点...</div>';
                    
                    var apiUrl = '/api/v1/plugin/' + this.pluginId + '/recognize?token=' + this.apiToken;
                    window.NexusRequest(apiUrl, {{
                        method: 'POST',
                        headers: {{ 'Content-Type': 'application/json' }},
                        body: JSON.stringify({{ manual_html_content: content }})
                    }}).then(r => r.json()).then(data => {{
                        if (data.success && data.data) {{
                            var siteId = data.data.site_id;
                            var siteName = data.data.site_name;
                            var select = document.getElementById('import-site-select');
                            if(select) {{
                                select.value = siteId;
                                select.dispatchEvent(new Event('change'));
                                select.dispatchEvent(new Event('input'));
                            }}
                            msgBox.className = 'v-alert v-theme--light bg-success v-alert--density-default v-alert--variant-tonal';
                            msgBox.innerHTML = '<div class="v-alert__content">✅ 已识别为: <strong>' + siteName + '</strong></div>';
                            document.getElementById('import-submit-btn').dataset.detectedId = siteId;
                        }} else {{
                            msgBox.className = 'v-alert v-theme--light bg-warning v-alert--density-default v-alert--variant-tonal';
                            msgBox.innerHTML = '<div class="v-alert__content">⚠️ 未能自动识别站点，请手动选择</div>';
                        }}
                    }}).catch(e => {{ console.error(e); msgBox.style.display = 'none'; }});
                }},

                submit: function() {{
                    if (this.loading) return;
                    var siteSelect = document.getElementById('import-site-select');
                    var siteId = siteSelect.value || document.getElementById('import-submit-btn').dataset.detectedId;
                    var htmlContent = document.getElementById('import-html-content').value;
                    var btn = document.getElementById('import-submit-btn');
                    var msgBox = document.getElementById('import-msg-box');
                    
                    if (!htmlContent) {{ alert('请粘贴HTML内容'); return; }}
                    if (!siteId) {{ alert('未选择站点'); return; }}

                    this.loading = true;
                    var originalHtml = btn.innerHTML; 
                    btn.disabled = true;
                    btn.innerText = '正在导入...';
                    msgBox.style.display = 'none';
                    
                    var apiUrl = '/api/v1/plugin/' + this.pluginId + '/import_manual?token=' + this.apiToken;
                    window.NexusRequest(apiUrl, {{
                        method: 'POST',
                        headers: {{ 'Content-Type': 'application/json' }},
                        body: JSON.stringify({{ manual_site_id: siteId, manual_html_content: htmlContent, apikey: this.apiToken }})
                    }}).then(r => r.json()).then(data => {{
                        this.loading = false;
                        btn.disabled = false;
                        btn.innerHTML = originalHtml; 
                        msgBox.style.display = 'block';
                        if (data.success) {{
                            msgBox.className = 'v-alert v-theme--light bg-success v-alert--density-default v-alert--variant-tonal';
                            msgBox.innerHTML = '<div class="v-alert__content">' + (data.message || '✅ 导入成功') + '<div class="mt-2 text-caption font-weight-bold" style="opacity: 0.8">关闭导入窗口后自动同步数据</div></div>';
                            document.getElementById('import-html-content').value = '';
                        }} else {{
                            msgBox.className = 'v-alert v-theme--light bg-error v-alert--density-default v-alert--variant-tonal';
                            msgBox.innerHTML = '<div class="v-alert__content">❌ ' + (data.message || '失败') + '</div>';
                        }}
                    }}).catch(err => {{
                        this.loading = false; btn.disabled = false; btn.innerHTML = originalHtml;
                        msgBox.style.display = 'block'; msgBox.className = 'v-alert v-theme--light bg-error v-alert--density-default v-alert--variant-tonal';
                        msgBox.innerHTML = '<div class="v-alert__content">❌ 异常: ' + err.message + '</div>';
                    }});
                }}
            }};

            window.NexusRefresh = {{
                pluginId: "{plugin_id}",
                apiToken: "{sys_token}",
                
                showToast: function(message, type) {{
                    if (window.NexusLive && window.NexusLive.notify) {{ window.NexusLive.notify(message, type); return; }}
                    var oldToast = document.getElementById('nexus-toast');
                    if(oldToast) document.body.removeChild(oldToast);
                    
                    var toast = document.createElement('div');
                    toast.id = 'nexus-toast';
                    var bgColor = type === 'success' ? '#4caf50' : '#f44336';
                    var icon = type === 'success' ? '✅' : '❌';
                    if (type === 'loading') {{ bgColor = '#2196F3'; icon = '🔄'; }}
                    
                    toast.style.cssText = 'position: fixed; top: 20%; left: 50%; transform: translateX(-50%); z-index: 10000; background-color: #323232; color: #ffffff; padding: 16px 24px; border-radius: 8px; box-shadow: 0 4px 12px rgba(0,0,0,0.3); font-family: sans-serif; min-width: 300px; text-align: center;';
                    
                    toast.innerHTML = '<div style="font-size: 16px; margin-bottom: 8px; font-weight: bold;">' + icon + ' ' + message + '</div>' + 
                                      '<div style="font-size: 13px; color: #ffab40;">数据将自动同步</div>';
                    document.body.appendChild(toast);
                    
                    setTimeout(function() {{
                        toast.style.transition = 'opacity 0.5s';
                        toast.style.opacity = '0';
                        setTimeout(function() {{ if(toast.parentNode) toast.parentNode.removeChild(toast); }}, 500);
                    }}, 3000);
                }},

                refresh: function(siteId, btn) {{
                    if (!siteId) {{ this.showToast('未找到站点ID', 'error'); return; }}
                    
                    btn.loading = true;
                    // 立即反馈
                    this.showToast('刷新请求已发送，请稍候...', 'loading');
                    
                    var that = this;
                    var apiUrl = '/api/v1/plugin/' + this.pluginId + '/refresh_site?token=' + this.apiToken;
                    
                    window.NexusRequest(apiUrl, {{
                        method: 'POST',
                        headers: {{ 'Content-Type': 'application/json' }},
                        body: JSON.stringify({{ site_id: siteId }})
                    }})
                    .then(r => r.json())
                    .then(data => {{
                        btn.loading = false;
                        if (data.success) {{
                            that.showToast(data.message || '刷新成功', 'success');
                        }} else {{
                            that.showToast('刷新失败: ' + data.message, 'error');
                        }}
                    }})
                    .catch(e => {{
                        btn.loading = false;
                        that.showToast('请求异常: ' + e.message, 'error');
                    }});
                }}
            }};

            window.NexusPin = {{
                pluginId: "{plugin_id}",
                apiToken: "{sys_token}",
                toggle: function(siteName, btn) {{
                    var apiUrl = '/api/v1/plugin/' + this.pluginId + '/toggle_pin?token=' + this.apiToken;
                    btn.disabled = true;
                    
                    window.NexusRequest(apiUrl, {{
                        method: 'POST',
                        headers: {{ 'Content-Type': 'application/json' }},
                        body: JSON.stringify({{ site_name: siteName }})
                    }})
                    .then(r => r.json())
                    .then(data => {{
                        btn.disabled = false;
                        if (data.success) {{
                            if (window.NexusRefresh && window.NexusRefresh.showToast) {{
                                window.NexusRefresh.showToast(data.message, 'success');
                            }}
                        }} else {{
                            alert('操作失败: ' + data.message);
                        }}
                    }})
                    .catch(e => {{
                        btn.disabled = false;
                        alert('网络异常');
                    }});
                }},
                toggleBottom: function(siteName, btn) {{
                    var apiUrl = '/api/v1/plugin/' + this.pluginId + '/toggle_pin_bottom?token=' + this.apiToken;
                    btn.disabled = true;
                    
                    window.NexusRequest(apiUrl, {{
                        method: 'POST',
                        headers: {{ 'Content-Type': 'application/json' }},
                        body: JSON.stringify({{ site_name: siteName }})
                    }})
                    .then(r => r.json())
                    .then(data => {{
                        btn.disabled = false;
                        if (data.success) {{
                            if (window.NexusRefresh && window.NexusRefresh.showToast) {{
                                window.NexusRefresh.showToast(data.message, 'success');
                            }}
                        }} else {{
                            alert('操作失败: ' + data.message);
                        }}
                    }})
                    .catch(e => {{
                        btn.disabled = false;
                        alert('网络异常');
                    }});
                }}
            }};
            
            window.NexusFocus = {{
                pluginId: "{plugin_id}",
                apiToken: "{sys_token}",
                toggle: function(siteName, username, btn) {{
                    var apiUrl = '/api/v1/plugin/' + this.pluginId + '/toggle_focus?token=' + this.apiToken;
                    
                    window.NexusRequest(apiUrl, {{
                        method: 'POST',
                        headers: {{ 'Content-Type': 'application/json' }},
                        body: JSON.stringify({{ site_name: siteName, username: username }})
                    }})
                    .then(r => r.json())
                    .then(data => {{
                        if (data.success) {{
                            if (window.NexusRefresh && window.NexusRefresh.showToast) {{
                                window.NexusRefresh.showToast(data.message, 'success');
                            }}
                        }} else {{
                            alert('操作失败: ' + data.message);
                        }}
                    }})
                    .catch(e => {{
                        alert('网络异常');
                    }});
                }}
            }};

            window.NexusExport = {{
                pluginId: "{plugin_id}",
                apiToken: "{sys_token}",
                download: function(btn) {{
                    var originalHtml = btn.innerHTML; 
                    btn.disabled = true;
                    try {{
                       var span = btn.querySelector('.v-btn__content');
                       if(span) span.innerText = "生成中...";
                       else btn.innerText = "生成中...";
                    }} catch(e) {{ btn.innerText = "生成中..."; }}
                    
                    var apiUrl = '/api/v1/plugin/' + this.pluginId + '/download_csv?apikey=' + this.apiToken;
                    window.NexusRequest(apiUrl, {{ method: 'GET' }})
                    .then(r => {{
                        if (r.status === 401 || r.status === 403) throw new Error("鉴权失败");
                        return r.json();
                    }})
                    .then(data => {{
                        btn.disabled = false;
                        btn.innerHTML = originalHtml; 
                        if (data.success && data.data) {{
                            var content = data.data.content;
                            var filename = data.data.filename || 'export.csv';
                            var blob = new Blob([content], {{ type: 'text/csv;charset=utf-8;' }});
                            var url = URL.createObjectURL(blob);
                            var link = document.createElement("a");
                            link.setAttribute("href", url);
                            link.setAttribute("download", filename);
                            link.style.visibility = 'hidden';
                            document.body.appendChild(link);
                            link.click();
                            document.body.removeChild(link);
                        }} else {{
                            alert('导出失败: ' + (data.message || '未知错误'));
                        }}
                    }})
                    .catch(e => {{
                        console.error(e);
                        btn.disabled = false;
                        btn.innerHTML = originalHtml;
                        alert('错误: ' + e.message);
                    }});
                }}
            }};

            window.NexusPrescription = {{
                pluginId: "{plugin_id}",
                apiToken: "{sys_token}",
                download: function(btn) {{
                    var originalHtml = btn.innerHTML;
                    btn.disabled = true;
                    try {{
                       var span = btn.querySelector('.v-btn__content');
                       if(span) span.innerText = "准备中...";
                       else btn.innerText = "准备中...";
                    }} catch(e) {{ btn.innerText = "准备中..."; }}
                    
                    var apiUrl = '/api/v1/plugin/' + this.pluginId + '/download_prescription?apikey=' + this.apiToken;
                    window.NexusRequest(apiUrl, {{ method: 'GET' }})
                    .then(r => {{
                        if (r.status === 401 || r.status === 403) throw new Error("鉴权失败");
                        return r.json();
                    }})
                    .then(data => {{
                        btn.disabled = false;
                        btn.innerHTML = originalHtml;
                        if (data.success && data.data) {{
                            var content = data.data.content;
                            var filename = data.data.filename || 'prescription.csv';
                            var blob = new Blob([content], {{ type: 'text/csv;charset=utf-8;' }});
                            var url = URL.createObjectURL(blob);
                            var link = document.createElement("a");
                            link.setAttribute("href", url);
                            link.setAttribute("download", filename);
                            link.style.visibility = 'hidden';
                            document.body.appendChild(link);
                            link.click();
                            document.body.removeChild(link);
                        }} else {{
                            alert('导出失败: ' + (data.message || '未知错误'));
                        }}
                    }})
                    .catch(e => {{
                        console.error(e);
                        btn.disabled = false;
                        btn.innerHTML = originalHtml;
                        alert('错误: ' + e.message);
                    }});
                }}
            }};
            """

            # 增加CSS：category-box样式
            page_content.append({"component": "div", "props": {"style": "display:none"}, "content": [{"component": "script", "text": import_js}]})
            page_content.append({"component": "style", "text": DARK_METRIC_STYLE + """
                .nexus-card { 
                    border: 1px solid rgba(var(--v-border-color), 0.15); 
                    transition: all 0.2s ease-in-out; 
                    border-radius: 12px;
                } 
                .nexus-card:hover { 
                    transform: translateY(-2px); 
                    box-shadow: 0 6px 16px -4px rgba(var(--v-theme-primary), 0.15); 
                } 
                .nexus-category-box {
                    border: 1px solid rgba(var(--v-border-color), 0.12);
                    border-radius: 12px !important;
                    overflow: hidden;
                    background: rgb(var(--v-theme-surface));
                    transition: box-shadow 0.2s;
                }
                .nexus-category-box:hover {
                    box-shadow: 0 2px 8px rgba(0,0,0,0.05);
                }
                .nexus-category-header {
                    background: rgba(var(--v-theme-surface-variant), 0.04);
                }
                .nexus-stat-col { padding: 4px; } 
                .nexus-stat-box { background: rgba(var(--v-theme-surface-variant), 0.08); border-radius: 8px; padding: 8px 0; text-align: center; } 
                .reason-box { border-radius: 6px; padding: 6px 10px; font-size: 0.75rem; display: flex; align-items: center; font-weight: 500; margin-bottom: 4px; } 
                .status-indicators { display: flex; align-items: center; gap: 4px; } 
                .status-icon-wrapper { display: flex; align-items: center; justify-content: center; cursor: help; opacity: 0.9; margin-right: 8px; } 
                .dialog-table th { white-space: nowrap !important; height: 48px !important; } 
                .dialog-table td { padding: 0 16px !important; height: 48px !important; white-space: nowrap !important; }
            """})

            import_btn = {
                "component": "VBtn",
                "props": {"prepend-icon": "mdi-file-upload", "variant": "tonal", "color": "primary", "class": "ml-2 my-1"},
                "text": "手动导入站点数据",
                "content": [{"component": "VDialog", "props": {"activator": "parent", "max-width": "800px"}, "content": [{"component": "VCard", "content": [{"component": "VCardTitle", "text": "手动导入站点数据"}, {"component": "VCardText", "content": [{"component": "VAlert", "props": {"type": "info", "variant": "tonal", "class": "mb-4", "text": "下载邀请页面的HTML文件，手动上传,也可右键站点的邀请页面，查看源代码，全部粘贴到下方。会自动识别站点，识别成功后点击确认即可导入。若无法识别或识别有误，请手动选择。"}}, {"component": "VAutocomplete", "props": {"id": "import-site-select", "label": "目标站点（自动识别成功可不选）", "items": site_options, "variant": "outlined", "class": "mb-2", "clearable": True}}, {"component": "VFileInput", "props": {"label": "上传HTML文件", "accept": ".html,.htm,.txt", "variant": "outlined", "prepend-icon": "mdi-file-code", "onchange": "if(window.NexusImport) window.NexusImport.handleFile(this)", "class": "mb-2"}}, {"component": "VTextarea", "props": {"id": "import-html-content", "label": "HTML源代码", "placeholder": "在此粘贴代码...", "rows": 8, "variant": "outlined", "onchange": "if(window.NexusImport) window.NexusImport.detect(this.value)"}}, {"component": "div", "props": {"id": "import-msg-box", "style": "display:none", "class": "mb-2"}}]}, {"component": "VCardActions", "content": [{"component": "span", "props": {"class": "text-caption text-grey ml-4"}, "text": "点击遮罩空白处或按ESC关闭"}, {"component": "VSpacer"}, {"component": "VBtn", "props": {"id": "import-submit-btn", "color": "primary", "variant": "flat", "onclick": "if(window.NexusImport) window.NexusImport.submit()"}, "text": "确认导入"}]}]}]}]
            }
            export_btn = {
                "component": "VBtn",
                "props": {"prepend-icon": "mdi-file-download", "variant": "tonal", "color": "success", "class": "ml-2 my-1", "onclick": "if(window.NexusExport) window.NexusExport.download(this)"},
                "text": "导出后宫信息"
            }

            # 分类初始化
            categorized_data = {
                "pinned": [],           # 置顶
                "has_harem": [],        # 有后宫
                "no_harem": [],         # 无后宫
                "pinned_bottom": [],    # 沉底
                "api": [],              # API 站点
                "non_nexus": [],        # 非Nexus/未知结构 (新功能)
                "offline": []           # 离线
            }
            
            # --- 关注数据统计 ---
            focused_stats = {
                "members": 0, "sites": set(), "uploaded": 0.0, "downloaded": 0.0,
                "banned": 0, "warning": 0, "details": []
            }

            for site_name, overview in sites.items():
                site_cache_data = overview.data
                site_info = overview.site
                site_url = site_info.get("url", "") if site_info else ""
                invitees = overview.members
                invite_status = overview.status

                # --- 聚合关注数据 ---
                for u in invitees:
                    u_name = (u.get("username") or "").strip()
                    if u_name and u_name in focus_list:
                        focused_stats["members"] += 1
                        focused_stats["sites"].add(site_name)
                        focused_stats["uploaded"] += self._parse_size(u.get("uploaded", "0"))
                        focused_stats["downloaded"] += self._parse_size(u.get("downloaded", "0"))
                        
                        u_status = "正常"
                        if invitee_account_state(u) == 'disabled':
                            focused_stats["banned"] += 1
                            u_status = "封禁"
                        elif invitee_account_state(u) == 'inactive':
                            u_status = "未启用"
                        elif u.get('ratio_health') in ['warning', 'danger']:
                            focused_stats["warning"] += 1
                            u_status = "警告"

                        # 构造详情数据
                        u_detail = u.copy()
                        u_detail["username"] = u_name
                        u_detail["_site_name"] = site_name
                        u_detail["_status"] = u_status
                        if u_detail.get("profile_url") and not u_detail["profile_url"].startswith("http"):
                             u_detail["profile_url"] = urljoin(site_url, u_detail["profile_url"])
                        focused_stats["details"].append(u_detail)
                
                site_last_ts = overview.last_success
                site_last_update_str = time.strftime("%y-%m-%d %H:%M", time.localtime(site_last_ts)) if site_last_ts else "从未刷新成功"
                is_manual = overview.manual
                is_pinned = site_cache_data.get("pinned", False)
                is_pinned_bottom = site_cache_data.get("pinned_bottom", False)
                current_perm, current_temp = overview.permanent, overview.temporary

                current_bonus = invite_status.get("bonus")
                if current_bonus is None:
                    current_bonus = cached_field(site_cache_data, "user_stats", dict).get("bonus")
                bonus_val = 0.0
                try: bonus_val = float(str(current_bonus).replace(',', '').strip()) if current_bonus else 0
                except: pass

                calc_cbp = invite_status.get("cbp", 0)
                calc_cbt = invite_status.get("cbt", 0)
                perm_price = invite_status.get("permanent_invite_price", 0)
                temp_price = invite_status.get("temporary_invite_price", 0)
                if "cbp" not in invite_status and perm_price > 0 and bonus_val > 0: calc_cbp = int(bonus_val / perm_price)
                if "cbt" not in invite_status and temp_price > 0 and bonus_val > 0: calc_cbt = int(bonus_val / temp_price)
                buyable = invite_status.get("mt_buyable", calc_cbp + calc_cbt)

                reason = overview.reason
                can_invite = not (overview.offline or overview.api_skipped) and invite_status.get("can_invite", False)
                if can_invite:
                    prescription.setP(site_name, current_perm)
                    prescription.setT(site_name, current_temp)
                    prescription.setMTBuyable(site_name, buyable)
                    prescription.setCanInvite(site_name, True)

                if overview.unsupported and not reason:
                    reason = str(site_cache_data.get("error") or "")
                elif overview.failed and not reason and not is_manual:
                    reason = "数据已陈旧，可能刷新失败或站点不可达"
                bonus_display = ("0" if current_bonus == 0 and "bonus_complete" in site_cache_data
                                 else format_bonus(current_bonus))
                bonus_full = str(current_bonus) if current_bonus is not None else "-"
                if current_bonus is not None and site_cache_data.get("bonus_complete") is False:
                    bonus_full += "（上次记录）"

                card_data = {
                    "site_name": site_name, 
                    "quota_complete": site_cache_data.get("quota_complete") is not False,
                    "bonus_full": bonus_full,
                    "bonus_label": invite_status.get("bonus_label") or "魔力",
                    "site_id": site_info.get("id") if site_info else None, 
                    "site_url": site_url, "last_update": "尚未刷新" if overview.awaiting else site_last_update_str,
                    "api_skipped": overview.api_skipped, "awaiting_api_data": overview.awaiting,
                    "is_stale": overview.stale, "is_manual": is_manual, 
                    "is_pinned": is_pinned, "is_pinned_bottom": is_pinned_bottom,
                    "can_invite": can_invite, "reason": reason, "is_unsupported": overview.unsupported,
                    "invitees_error": site_cache_data.get("invitees_error", ""),
                    "stats": {
                        "perm": "—" if site_cache_data.get("quota_complete") is False and "permanent_count" not in invite_status else current_perm,
                        "temp": current_temp, "members": len(invitees),
                        "bonus": bonus_display, "buyable": buyable
                    },
                    "invitees": invitees, "banned_count": overview.banned, "low_ratio_count": overview.warning,
                    "manual_time": site_cache_data.get("manual_time", ""),
                    "_is_failed": overview.failed,
                    "_ts": site_last_ts,
                }
                
                # Assign the highest-priority category once, independently of panel order.
                if overview.offline:
                    categorized_data["offline"].append(card_data)
                elif is_pinned:
                    categorized_data["pinned"].append(card_data)
                elif overview.unsupported:
                    categorized_data["non_nexus"].append(card_data)
                elif overview.api_site:
                    categorized_data["api"].append(card_data)
                elif is_pinned_bottom: 
                    categorized_data["pinned_bottom"].append(card_data)
                elif invitees: 
                    categorized_data["has_harem"].append(card_data)
                else: 
                    categorized_data["no_harem"].append(card_data)

            # --- 构建关注成员卡片 ---
            if focused_stats["members"] > 0:
                def format_size(size):
                    if size > 1024: return f"{size/1024:.1f}TB"
                    return f"{size:.1f}GB"
                
                # 构建详情弹窗行
                focused_rows = []
                focused_stats["details"].sort(key=lambda x: x.get('username', ''))
                
                for u in focused_stats["details"]:
                    status_chip = None
                    if u["_status"] == "封禁": status_chip = {"color": "error", "text": "封禁", "size": "x-small", "variant": "flat"}
                    elif u["_status"] == "未启用": status_chip = {"color": "warning", "text": "未启用", "size": "x-small", "variant": "tonal"}
                    elif u["_status"] == "警告": status_chip = {"color": "warning", "text": "警告", "size": "x-small", "variant": "flat"}
                    else: status_chip = {"color": "success", "text": "正常", "size": "x-small", "variant": "tonal"}
                    
                    focused_rows.append({
                        "component": "tr",
                        "content": [
                            {"component": "td", "content": [{"component": "VBtn", "props": {"icon": True, "size": "x-small", "variant": "text", "color": "yellow-darken-3", "onclick": f"if(window.NexusFocus) window.NexusFocus.toggle({json.dumps(u['_site_name'])}, {json.dumps(u.get('username'))}, this)"}, "content": [{"component": "VIcon", "text": "mdi-star-off"}, {"component": "VTooltip", "props": {"activator": "parent", "location": "top"}, "text": "取消关注"}]}]},
                            {"component": "td", "props": {"class": "font-weight-bold"}, "text": u["_site_name"]},
                            {"component": "td", "content": [{"component": "a", "props": {"href": u.get("profile_url", "#"), "target": "_blank", "class": "text-decoration-none font-weight-bold text-primary"}, "text": u.get("username", "未知")}]},
                            {"component": "td", "text": u.get("level") or "-"},
                            {"component": "td", "text": u.get("uploaded", "-")},
                            {"component": "td", "text": u.get("downloaded", "-")},
                            {"component": "td", "props": {"class": "font-weight-bold"}, "text": str(u.get("ratio", "-"))},
                            {"component": "td", "content": [{"component": "VChip", "props": status_chip, "text": status_chip["text"]}]}
                        ]
                    })
                
                focus_dialog = [{
                    "component": "VCard",
                    "content": [
                        {"component": "VCardTitle", "props": {"class": "d-flex align-center pa-4 bg-amber-lighten-5"}, "content": [{"component": "VIcon", "props": {"color": "yellow-darken-3", "class": "mr-3"}, "text": "mdi-star"}, {"component": "span", "text": f"关注成员列表 ({len(focused_rows)}条记录)"}, {"component": "VSpacer"}, {"component": "VBtn", "props": {"icon": "mdi-close", "variant": "text", "density": "compact", "onclick": "document.querySelector('.v-overlay__scrim').click()"}, "text": ""} ]},
                        {"component": "VCardText", "props": {"class": "pa-0"}, "content": [{
                            "component": "VTable", "props": {"density": "compact", "fixed-header": True, "height": "500px"},
                            "content": [
                                {"component": "thead", "content": [{"component": "tr", "content": [{"component": "th", "text": "操作"}, {"component": "th", "text": "站点"}, {"component": "th", "text": "用户"}, {"component": "th", "text": "等级"}, {"component": "th", "text": "上传"}, {"component": "th", "text": "下载"}, {"component": "th", "text": "分享率"}, {"component": "th", "text": "状态"}]}]},
                                {"component": "tbody", "content": focused_rows}
                            ]
                        }]}
                    ]
                }]
                
                focus_card = {
                    "component": "VCard",
                    "props": {"class": "nexus-card h-100 d-flex flex-column", "variant": "flat", "style": "border: 1px solid #FFC107; background: #FFFDE7;"},
                    "content": [
                        {"component": "div", "props": {"class": "d-flex align-center px-4 py-3 border-b", "style": "border-color: rgba(255, 193, 7, 0.2) !important; background: rgba(255, 193, 7, 0.05);"}, "content": [
                            {"component": "div", "props": {"class": "text-h6 font-weight-black text-amber-darken-4 mr-2"}, "text": "关注成员"},
                            {"component": "VSpacer"},
                            {"component": "VIcon", "props": {"color": "yellow-darken-3", "size": "small"}, "text": "mdi-star"}
                        ]},
                        {"component": "div", "props": {"class": "pa-2 flex-grow-1 d-flex flex-column justify-center"}, "content": [
                            {"component": "VRow", "props": {"dense": True, "justify": "center", "class": "ma-0 mb-1"}, "content": [
                                self._build_stat_col_mini("总记录", focused_stats['members'], "mdi-account-star", "yellow-darken-3"),
                                self._build_stat_col_mini("涉及站点", len(focused_stats['sites']), "mdi-domain", "orange-darken-3"),
                            ]},
                            {"component": "VRow", "props": {"dense": True, "justify": "center", "class": "ma-0"}, "content": [
                                self._build_stat_col_mini("总上传", format_size(focused_stats['uploaded']), "mdi-upload", "blue"),
                                self._build_stat_col_mini("总下载", format_size(focused_stats['downloaded']), "mdi-download", "green"),
                            ]},
                             {"component": "VRow", "props": {"dense": True, "justify": "center", "class": "ma-0 mt-1"}, "content": [
                                self._build_stat_col_mini("封禁", focused_stats['banned'], "mdi-cancel", "red"),
                                self._build_stat_col_mini("警告", focused_stats['warning'], "mdi-alert", "deep-orange"),
                            ]}
                        ]},
                        {"component": "VDivider", "props": {"style": "border-color: rgba(255, 193, 7, 0.2)"}},
                        {"component": "div", "props": {"class": "px-3 py-2 d-flex justify-end"}, "content": [
                            {"component": "VBtn", "props": {"size": "small", "variant": "text", "color": "amber-darken-4", "append-icon": "mdi-chevron-right"}, "text": "查看列表", "content": [
                                {"component": "VDialog", "props": {"activator": "parent", "max-width": "1000px", "scrollable": True}, "content": focus_dialog}
                            ]}
                        ]}
                    ]
                }
                
                categorized_data["pinned"].insert(0, {"_is_focus_card": True, "card": focus_card})

            analysis_panels = []
            chart_panels = self._get_data_analysis_component(cached_data, indexers=indexers)
            if chart_panels: analysis_panels.extend(chart_panels)
            filter_panels = self._get_analysis_component(cached_data, focus_list=focus_list) 
            if filter_panels: analysis_panels.extend(filter_panels)
            
            overview_card_content = []
            overview_card_content.append({
                "component": "details",
                "props": {"class": "nexus-guide", "data-nexus-key": "guide"},
                "content": [
                    {"component": "summary", "text": "使用提示"},
                    {"component": "p", "text": "首次使用请先完成站点设置并运行一次。\n卡片中的站点名可打开站点首页，成员名可打开用户资料。\n后台缓存变化后会自动同步；输入或导入期间暂缓更新，结束后继续。\n置顶与沉底互斥，取消后恢复原分类。刷新按钮仅重新获取当前站点。\n数据仅供参考，可能有误，以实际站点信息为准。"},
                ],
            })

            overview_card_content.extend([
                {"component": "VCardTitle", "props": {"class": "px-4 pt-4 nexus-overview-header"}, "content": [
                    {"component": "div", "props": {"class": "d-flex flex-wrap align-center justify-space-between"}, "content": [
                         {"component": "div", "props": {"class": "d-flex align-center mb-2"}, "content": [
                              {"component": "span", "props": {"class": "text-h6 font-weight-bold mr-4"}, "text": "后宫总览"},
                         ]},
                         {"component": "div", "props": {"class": "d-flex align-center mb-2 nexus-overview-actions"}, "content": [
                              export_btn, import_btn
                         ]}
                    ]}
                ]},
                {"component": "VCardText", "content": [
                    self._overview_groups(stats, site_footer={"component": "NexusApiSiteManager"})
                ]}
            ])
            
            if analysis_panels:
                overview_card_content.append({"component": "VDivider", "props": {"class": "my-2"}})
                overview_card_content.append({
                    "component": "VExpansionPanels", 
                    "props": {"variant": "accordion", "class": "mt-2", "multiple": True}, 
                    "content": analysis_panels
                })

            page_content.append({"component": "VCard", "props": {"class": "mb-4 nexus-card nexus-overview", "variant": "flat", "data-nexus-key": "overview"}, "content": overview_card_content})

            drug_comp = prescription.getComponent()
            if drug_comp:
                props = drug_comp.setdefault("props", {})
                props["class"] = f"{props.get('class', '')} mb-6 nexus-prescription".strip()
                props["data-nexus-key"] = "prescription"
                page_content.append(drug_comp)

            def render_collapsible_section(title, icon, color, subtitle="", count=0, grid_content=None, is_expanded=True):
                if not grid_content: return None
                return {
                    "component": "VExpansionPanels",
                    "props": {"model-value": [0] if is_expanded else [], "multiple": True, "variant": "default", "class": "mb-6", "data-nexus-key": title, "data-nexus-section": title},
                    "content": [{
                        "component": "VExpansionPanel",
                        "props": {"value": 0, "elevation": 0, "class": "nexus-category-box"},
                        "content": [
                            {
                                "component": "VExpansionPanelTitle", 
                                "props": {"class": "nexus-category-header px-4 py-3"},
                                "content": [
                                    {"component": "VAvatar", "props": {"color": color, "variant": "tonal", "size": "36", "class": "mr-3", "rounded": "lg"}, "content": [{"component": "VIcon", "props": {"color": color, "size": "20", "data-nexus-heading-icon": title}, "text": icon}]}, 
                                    {"component": "div", "content": [{"component": "div", "props": {"class": "d-flex align-center"}, "content": [{"component": "h3", "props": {"class": "text-body-1 font-weight-bold mr-2"}, "text": title}, {"component": "VChip", "props": {"size": "x-small", "color": color, "variant": "tonal"}, "text": str(count)}]}, {"component": "div", "props": {"class": "text-caption text-grey"}, "text": subtitle}]}
                                ]
                            },
                            {
                                "component": "VExpansionPanelText",
                                "props": {"class": "pa-4 pt-4"},
                                # Bypass the two panel-only defaults providers;
                                # keep host defaults stable for every site card.
                                "content": [{"component": "VDefaultsProvider", "props": {"reset": 2}, "content": [grid_content]}]
                            }
                        ]
                    }]
                }

            def render_grid(data_list, custom_sort_func=None):
                if not data_list: return None
                
                cols = []
                normal_items = [item for item in data_list if not item.get("_is_focus_card")]
                focus_cards = [item for item in data_list if item.get("_is_focus_card")]

                if custom_sort_func:
                    normal_items = sorted(normal_items, key=custom_sort_func)
                else:
                    normal_items = sorted(normal_items, key=lambda x: (-x['stats']['members'], x['site_name'].lower()))
                
                final_list = focus_cards + normal_items

                for item in final_list:
                    if item.get("_is_focus_card"):
                         cols.append({"component": "VCol", "props": {"cols": 12, "md": 6, "lg": 4, "xl": 3, "data-nexus-key": "focus-card"}, "content": [item["card"]]})
                    else:
                         cols.append({"component": "VCol", "props": {"cols": 12, "md": 6, "lg": 4, "xl": 3, "data-nexus-key": item["site_name"]}, "content": [self._build_site_card(item)]})
                return {"component": "VRow", "props": {"dense": True}, "content": cols}

            def no_harem_sort_key(item):
                s1 = 1 if item.get('_is_failed') else 0
                s2 = 0 if item.get('can_invite') else 1
                s3 = 1 if (s1 == 1 and item.get('is_unsupported')) else 0
                s4 = 0 if s1 == 0 else -item.get('_ts', 0)
                s5 = item.get('site_name', '').lower()
                return (s1, s2, s3, s4, s5)

            # --- 渲染逻辑调整 ---
            # 1. 置顶站点
            if categorized_data["pinned"]:
                pin_count = len(categorized_data["pinned"])
                pinned_desc = "关注的站点"
                if focused_stats["members"] > 0: 
                    pin_count -= 1 
                    pinned_desc = "关注的成员及站点"
                
                grid = render_grid(categorized_data["pinned"])
                page_content.append(render_collapsible_section("已置顶站点", "mdi-pin", metric_ink("amber"), pinned_desc, pin_count, grid, is_expanded=True))
            
            # 2. 有后宫站点
            if categorized_data["has_harem"]:
                grid = render_grid(categorized_data["has_harem"])
                page_content.append(render_collapsible_section("有后宫站点", "mdi-account-group", metric_ink("indigo"), "已成功邀请成员的站点", len(categorized_data["has_harem"]), grid, is_expanded=True))
            
            # 3. 无后宫站点
            if categorized_data["no_harem"]:
                grid = render_grid(categorized_data["no_harem"], custom_sort_func=no_harem_sort_key)
                page_content.append(render_collapsible_section("无后宫站点", "mdi-account-off", metric_ink("blue"), "暂无邀请成员的站点", len(categorized_data["no_harem"]), grid, is_expanded=True))

            # 4. 沉底站点 (新分类)
            if categorized_data["pinned_bottom"]:
                grid = render_grid(categorized_data["pinned_bottom"], custom_sort_func=no_harem_sort_key)
                page_content.append(render_collapsible_section("其他站点", "mdi-arrow-collapse-down", metric_ink("purple"), "已设为后排显示的站点", len(categorized_data["pinned_bottom"]), grid, is_expanded=True))

            if categorized_data["api"]:
                grid = render_grid(categorized_data["api"], custom_sort_func=no_harem_sort_key)
                page_content.append(render_collapsible_section("API 站点", "mdi-api", metric_ink("teal"), "MoviePilot 通过 API 获取用户数据", len(categorized_data["api"]), grid))

            # 非NexusPHP/未知结构站点
            if categorized_data["non_nexus"]:
                grid = render_grid(categorized_data["non_nexus"], custom_sort_func=no_harem_sort_key)
                page_content.append(render_collapsible_section(UNSUPPORTED_SITE_LABEL, "mdi-code-json", metric_ink("teal"), "无法使用通用NexusPHP解析的站点", len(categorized_data["non_nexus"]), grid, is_expanded=True))

            # 已离线站点 (默认收起)
            if categorized_data["offline"]:
                grid = render_grid(categorized_data["offline"])
                page_content.append(render_collapsible_section("已离线或删除的站点", "mdi-delete-clock", metric_ink("rose"), "不再维护", len(categorized_data["offline"]), grid, is_expanded=False))

            if stats["sites"] == 0:
                page_content.append({"component": "VAlert", "props": {"type": "warning", "text": "暂无数据，请先配置站点并刷新", "variant": "tonal", "class": "mt-4"}})

            self.presc = prescription
            return page_content

        except Exception as e:
            logger.error(f"生成页面失败: {str(e)}")
            import traceback
            logger.error(traceback.format_exc())
            return [{"component": "VAlert", "props": {"type": "error", "text": f"页面生成错误: {str(e)}", "variant": "tonal"}}]

    def _build_site_card(self, data: dict) -> dict:
        """
        构建单个站点的卡片 (优化：按钮尺寸调小，视觉微调)
        """
        site_name = data['site_name']
        site_id = data.get('site_id')
        site_url = data.get('site_url', '')
        
        last_update = data.get('last_update', '未知')
        is_stale = data.get('is_stale', False)
        is_manual = data.get('is_manual', False) 
        is_pinned = data.get('is_pinned', False)
        is_pinned_bottom = data.get('is_pinned_bottom', False)
        reason = str(data.get('reason') or '')
        
        stats = data.get('stats', {})
        invitees = data.get('invitees', [])
        
        banned_count = data.get('banned_count', 0)
        low_ratio_count = data.get('low_ratio_count', 0)
        can_invite = data['can_invite']
        api_skipped = data.get('api_skipped', False)
        awaiting_api_data = data.get('awaiting_api_data', False)

        # --- 状态指示器逻辑 ---
        # 1. 是否可发邀
        invite_icon = "mdi-email-check" if can_invite else "mdi-email-lock" 
        invite_color = "success" if can_invite else "grey-darken-1"
        invite_tooltip = "当前可以发送邀请" if can_invite else "当前无法发送邀请"
        if api_skipped:
            invite_tooltip = "已跳过解析，邀请状态未核验"
        elif awaiting_api_data:
            invite_tooltip = "邀请状态未核验"
        elif not data.get("quota_complete", True):
            invite_tooltip = "本页未显示剩余邀请名额"

        is_offline = is_offline_reason(reason)
        is_unsupported = data.get('is_unsupported', False)
        has_refresh_result = not (is_offline or is_unsupported or api_skipped or awaiting_api_data)
        is_refresh_failed = has_refresh_result and (is_stale or "刷新失败" in reason or "错误" in reason)
        
        # 2. 刷新状态
        if is_offline:
            refresh_icon = "mdi-cloud-off-outline"
            refresh_color = "grey-darken-1"
            refresh_tooltip = "站点已离线/删除"
        elif is_unsupported:
            refresh_icon = "mdi-code-json"
            refresh_color = "teal"
            refresh_tooltip = UNSUPPORTED_SITE_LABEL
        elif api_skipped or awaiting_api_data:
            refresh_icon = "mdi-skip-next-outline" if api_skipped else "mdi-clock-outline"
            refresh_color = "grey-darken-1"
            refresh_tooltip = "API 站点 · 跳过解析" if api_skipped else "尚未获取邀请数据"
        elif is_refresh_failed:
            refresh_icon = "mdi-cloud-alert"
            refresh_color = "error"
            refresh_tooltip = "最近一次刷新失败"
        elif is_manual:
             refresh_icon = "mdi-file-upload"
             refresh_color = "info"
             refresh_tooltip = "手动导入数据"
        else:
            refresh_icon = "mdi-cloud-check"
            refresh_color = "success"
            refresh_tooltip = "数据同步正常"

        highlight_stale = is_stale and has_refresh_result and not is_manual
        time_color = "text-error font-weight-bold" if highlight_stale else "text-grey"
        time_icon = "mdi-clock-alert" if highlight_stale else "mdi-clock-outline"

        # Member tables are mounted and paged on demand by the Vue dialog.

        # --- Reason Box ---
        reason_content_ui = []
        if is_offline:
            reason_content_ui.append(self._build_reason_box(reason, "mdi-delete-off", "grey", "grey-darken-1"))
        elif is_unsupported:
            detail = re.sub(r'^\[(?:\d{2}:\d{2}\s+)?(?:手动)?刷新失败\]\s*', '', reason)
            reason_content_ui.append(self._build_reason_box(detail or UNSUPPORTED_SITE_LABEL, "mdi-code-json", "info", "on-surface"))
        elif is_refresh_failed:
            clean_reason = reason
            time_head_match = re.match(r'\[\d{2}:\d{2}\s*刷新失败\]', reason)
            if not time_head_match: clean_reason = f"[刷新失败] {reason}"
            if len(clean_reason) > 50: clean_reason = clean_reason[:45] + "..."
            reason_content_ui.append(self._build_reason_box(clean_reason, "mdi-network-off", "error", "error", full_text=reason))
        if api_skipped and not is_offline:
            reason_content_ui.append(self._build_reason_box(API_SITE_SKIP_MESSAGE, "mdi-skip-next-outline", "secondary", "on-surface"))
        if is_manual:
             manual_time = data.get('manual_time', '未知时间')
             manual_text = f"数据来源：手动导入 ({manual_time})"
             reason_content_ui.append(self._build_reason_box(manual_text, "mdi-file-edit-outline", "info", "info-darken-1"))
        if not can_invite and has_refresh_result and not is_refresh_failed:
             reason_content_ui.append(self._build_reason_box(reason, "mdi-lock-outline", "warning", "warning-darken-1"))
        if data.get("invitees_error") and has_refresh_result and not is_refresh_failed:
            text = "成员获取失败，显示上次记录" if invitees else "成员获取失败，暂无缓存"
            reason_content_ui.append(self._build_reason_box(text, "mdi-account-alert-outline", "warning",
                                                            "warning-darken-1", full_text=data["invitees_error"]))

        def stat_item(label, value, icon, tone, full_value=None, *, abbreviate=False):
            color = metric_ink(tone)
            caption = {"component": "span", "text": label}
            if abbreviate and re.fullmatch(r"[A-Za-z]+(?:\s+[A-Za-z]+)+", label):
                caption.update(text="".join(word[0].upper() for word in label.split()), props={"title": label})
            if full_value is None and label == "永久" and not data.get("quota_complete", True):
                full_value = "页面未提供名额" if value == "—" else f"{value}（上次记录）"
            full_value = str(value if full_value is None else full_value)
            return {
                "component": "VCol",
                "props": {"cols": 4, "class": "nexus-stat-col"},
                "content": [{
                    "component": "div",
                    "props": {"class": "nexus-stat-box"},
                    "content": [
                        {"component": "div", "props": {"class": "nexus-stat-value", "title": full_value,
                            "aria-label": f"{label}：{full_value}", "style": f"color: {color}"}, "text": compact_stat(value)},
                        {"component": "div", "props": {"class": "nexus-stat-label"}, "content": [
                             {"component": "VIcon", "props": {"color": color, "size": "10", "class": "mr-1"}, "text": icon},
                             caption
                        ]},
                    ]
                }]
            }
            
        name_area_content = [
             {
                 "component": "a", 
                 "props": {
                     "href": site_url if site_url else "#",
                     "title": site_name, 
                     "target": "_blank",
                     "class": "text-subtitle-1 font-weight-black text-high-emphasis text-decoration-none",
                 }, 
                 "text": site_name
             }
        ]
        if is_manual:
             name_area_content.append({"component": "VChip", "props": {"size": "x-small", "color": "info", "variant": "flat", "class": "ml-2"}, "text": "手动"})

        # 置顶按钮
        pin_icon = "mdi-pin" if is_pinned else "mdi-pin-outline"
        pin_color = "orange-darken-2" if is_pinned else "grey-lighten-1"
        pin_tooltip = "取消置顶" if is_pinned else "置顶站点"
        
        pin_btn = {
            "component": "VBtn",
            "props": {
                "icon": True, 
                "variant": "text", 
                "density": "comfortable", 
                "size": "small", # 恢复小尺寸
                "class": "ml-1",
                "data-nexus-action": "pin", "data-nexus-site": site_name,
                "aria-label": f"{site_name}：{pin_tooltip}", "aria-pressed": str(bool(is_pinned)).lower(),
                "onclick": f"if(window.NexusPin) window.NexusPin.toggle({json.dumps(site_name)}, this)"
            },
            "content": [
                {"component": "VIcon", "props": {"color": pin_color}, "text": pin_icon},
                {"component": "VTooltip", "props": {"activator": "parent", "location": "top"}, "text": pin_tooltip}
            ]
        }

        # 沉底按钮
        pin_bottom_icon = "mdi-arrow-collapse-down" if is_pinned_bottom else "mdi-arrow-down"
        pin_bottom_color = "brown" if is_pinned_bottom else "grey-lighten-1"
        pin_bottom_tooltip = "恢复正常" if is_pinned_bottom else "沉底显示"

        pin_bottom_btn = {
            "component": "VBtn",
            "props": {
                "icon": True, 
                "variant": "text", 
                "density": "comfortable",
                "size": "small", # 恢复小尺寸
                "class": "ml-1",
                "data-nexus-action": "bottom", "data-nexus-site": site_name,
                "aria-label": f"{site_name}：{pin_bottom_tooltip}", "aria-pressed": str(bool(is_pinned_bottom)).lower(),
                "onclick": f"if(window.NexusPin) window.NexusPin.toggleBottom({json.dumps(site_name)}, this)"
            },
            "content": [
                {"component": "VIcon", "props": {"color": pin_bottom_color}, "text": pin_bottom_icon},
                {"component": "VTooltip", "props": {"activator": "parent", "location": "top"}, "text": pin_bottom_tooltip}
            ]
        }
        
        # 刷新按钮
        refresh_btn = {}
        if site_id:
            refresh_btn = {
                "component": "VBtn",
                "props": {
                    "icon": True, 
                    "variant": "text", 
                    "density": "comfortable", 
                    "size": "small", # 恢复小尺寸
                    "class": "ml-1",
                    "data-nexus-action": "refresh", "data-nexus-site": site_name, "data-nexus-id": site_id,
                    "aria-label": f"{site_name}：刷新站点",
                    "onclick": f"if(window.NexusRefresh) window.NexusRefresh.refresh({json.dumps(str(site_id))}, this)"
                },
                "content": [
                    {"component": "VIcon", "props": {"color": "primary"}, "text": "mdi-refresh"},
                    {"component": "VTooltip", "props": {"activator": "parent", "location": "top"}, "text": "刷新此站点"}
                ]
            }
            if api_skipped:
                refresh_btn["props"]["disabled"] = True
        
        return {
            "component": "VCard",
            "props": {"class": "nexus-card nexus-site-card h-100 d-flex flex-column", "variant": "flat", "data-nexus-card": site_name},
            "content": [
                # 1. 头部
                {
                    "component": "div",
                    "props": {"class": "d-flex align-center px-4 py-3 border-b nexus-site-header"},
                    "content": [
                        {"component": "div", "props": {"class": "text-truncate mr-2 d-flex align-center nexus-site-name", "style": "flex: 1; min-width: 0;"}, "content": name_area_content},
                        {"component": "div", "props": {"class": "status-indicators d-flex align-center nexus-site-toolbar"}, "content": [
                            # 修改后的右上角图标：是否可邀
                            {"component": "div", "props": {"class": "status-icon-wrapper"}, "content": [
                                {"component": "VIcon", "props": {"color": invite_color, "size": "small"}, "text": invite_icon},
                                {"component": "VTooltip", "props": {"activator": "parent", "location": "top"}, "text": invite_tooltip}
                            ]},
                            {"component": "div", "props": {"class": "status-icon-wrapper"}, "content": [
                                {"component": "VIcon", "props": {"color": refresh_color, "size": "small"}, "text": refresh_icon},
                                {"component": "VTooltip", "props": {"activator": "parent", "location": "top"}, "text": refresh_tooltip}
                            ]},
                            {"component": "div", "props": {"class": "mx-1", "style": "border-left: 1px solid #e0e0e0; height: 16px;"}},
                            refresh_btn,
                            pin_bottom_btn, 
                            pin_btn
                        ]}
                    ]
                },
                # 2. 统计区
                {"component": "div", "props": {"class": "px-4 py-3 flex-grow-1 text-body-2 text-medium-emphasis"},
                 "text": "暂无邀请数据"} if awaiting_api_data else
                {
                    "component": "div",
                    "props": {"class": "pa-2 flex-grow-1 d-flex flex-column justify-center nexus-site-body"},
                    "content": [
                        {"component": "VRow", "props": {"dense": True, "justify": "center", "class": "ma-0 mb-1"}, "content": [
                            stat_item("永久", stats['perm'], "mdi-infinity", "purple"),
                            stat_item("临时", stats['temp'], "mdi-timer-sand", "rose"),
                            stat_item("成员", stats['members'], "mdi-account-group", "teal"),
                        ]},
                        {"component": "VRow", "props": {"dense": True, "justify": "center", "class": "ma-0"}, "content": [
                            stat_item(str(data.get("bonus_label") or "魔力").strip(), stats['bonus'], "mdi-creation", "amber",
                                      data.get("bonus_full"), abbreviate=True),
                            stat_item("可买", stats['buyable'], "mdi-cart-plus", "blue"),
                            {
                                "component": "VCol",
                                "props": {"cols": 4, "class": "nexus-stat-col"},
                                "content": [{
                                    "component": "div",
                                    "props": {"class": "nexus-stat-box"},
                                    "content": [
                                        {"component": "div", "props": {"class": "nexus-stat-value"}, "content": [
                                            {"component": "span", "props": {"class": "text-error"}, "text": str(banned_count)},
                                            {"component": "span", "props": {"class": "text-grey mx-1", "style": "font-size: 0.8em"}, "text": "/"},
                                            {"component": "span", "props": {"class": "text-warning"}, "text": str(low_ratio_count)}
                                        ]},
                                        {"component": "div", "props": {"class": "nexus-stat-label"}, "content": [
                                             {"component": "VIcon", "props": {"color": "deep-orange", "size": "10", "class": "mr-1"}, "text": "mdi-alert"},
                                             {"component": "span", "text": "封/警"}
                                        ]},
                                    ]
                                }]
                            },
                        ]}
                    ]
                },
                {"component": "div", "props": {"class": "px-3 pb-1"}, "content": reason_content_ui} if reason_content_ui else {},
                {"component": "VDivider"},
                {
                    "component": "div",
                    "props": {"class": "px-3 py-2 d-flex justify-space-between align-center nexus-site-footer"},
                    "content": [
                        {"component": "div", "props": {"class": f"text-caption {time_color} ml-1 d-flex align-center"}, "content": [
                            {"component": "VIcon", "props": {"size": "x-small", "class": "mr-1"}, "text": time_icon},
                            {"component": "span", "text": last_update}
                        ]},
                        {"component": "NexusMemberDetails", "props": {"site": site_name, "siteUrl": site_url,
                            "memberKeys": [member_key(site_name, index) for index in range(len(invitees))]}}
                    ]
                }
            ]
        }

    def _build_reason_box(self, text, icon, color_theme, text_color_theme, full_text=None):
        """
        辅助方法：生成统一风格的提示框
        """
        inner_content = [
            {"component": "VIcon", "props": {"size": "x-small", "class": "mr-1", "color": "inherit"}, "text": icon},
            {"component": "span", "text": text}
        ]
        
        if full_text and full_text != text:
             inner_content.append({"component": "VTooltip", "props": {"activator": "parent", "location": "top"}, "text": full_text})
        
        return {
            "component": "div",
            "props": {
                "class": "reason-box cursor-help" if full_text else "reason-box", 
                "style": f"background-color: rgba(var(--v-theme-{color_theme}), 0.12); color: rgb(var(--v-theme-{text_color_theme}));"
            },
            "content": inner_content
        }

    def _overview_groups(self, stats, *, site_footer, dashboard=False):
        id_prefix = "nexus-dashboard" if dashboard else "nexus-overview"
        stat_col = partial(self._build_stat_col, dashboard=dashboard)
        return {"component": "div", "props": {"class": "nexus-overview-groups"}, "content": [
            self._build_stat_group("sites", "站点信息", [
                stat_col("mdi-domain", metric_ink("blue"), stats["sites"], "站点"),
                stat_col("mdi-check-circle", metric_ink("green"), stats["success"], "刷新成功"),
                stat_col("mdi-alert-circle", metric_ink("red"), stats["failed"], "刷新失败"),
                stat_col("mdi-cloud-off-outline", metric_ink("indigo"), stats["offline"], "离线",
                                     icon_kind="已离线或删除的站点"),
                stat_col("mdi-code-json", metric_ink("teal"), stats["unsupported"], "无解析器",
                                     icon_kind=UNSUPPORTED_SITE_LABEL),
            ], footer=site_footer, id_prefix=id_prefix),
            self._build_stat_group("members", "成员信息", [
                stat_col("mdi-human-queue", metric_ink("teal"), stats["invitees"], "成员"),
                stat_col("mdi-alert-circle", metric_ink("amber"), stats["low_ratio"], "警告"),
                stat_col("mdi-account-cancel", metric_ink("red"), stats["banned"], "封禁"),
                stat_col("mdi-database-off", metric_ink("indigo"), stats["no_data"], "无数据"),
            ], id_prefix=id_prefix),
            self._build_stat_group("invites", "邀请信息", [
                stat_col("mdi-ticket-confirmation", metric_ink("purple"), stats["perm"], "永久"),
                stat_col("mdi-ticket", metric_ink("rose"), stats["temp"], "临时"),
            ], id_prefix=id_prefix),
        ]}

    def _build_stat_group(self, key, title, stats, *, id_prefix, footer=None):
        heading_id = f"{id_prefix}-{key}"
        content = [
            {"component": "h3", "props": {"class": "nexus-overview-group-title", "id": heading_id},
             "text": title},
            {"component": "VRow", "props": {"class": "nexus-overview-stats", "style": f"--nexus-stat-columns: {len(stats)}"},
             "content": stats},
        ]
        if footer:
            content.append(footer)
        return {
            "component": "section",
            "props": {"class": "nexus-overview-group", "aria-labelledby": heading_id,
                      "data-nexus-key": heading_id},
            "content": content,
        }

    def _build_stat_col(self, icon, color, value, label, *, icon_kind=None, dashboard=False):
        """
        辅助方法：构建顶部统计列
        """
        return {
            "component": "VCol",
            "props": {"cols": "auto", "class": "flex-grow-1 nexus-overview-stat", "data-nexus-tone": "error" if value and label in ("刷新失败", "封禁") else "warning" if value and label == "警告" else "normal"},
            "content": [{
                "component": "div",
                "props": {"class": "text-center"},
                "content": [
                    dashboard_icon(icon_kind or label, color) if dashboard else
                    {"component": "VIcon", "props": {"size": "32", "color": color, "class": "mb-1", "data-nexus-stat-icon": icon_kind or label}, "text": icon},
                    {"component": "div", "props": {"class": "text-h5 font-weight-bold nexus-overview-value", "title": str(value), "aria-label": f"{label}：{value}", "style": f"color: {color}" if color.startswith(("#", "var(")) else f"color: rgb(var(--v-theme-{color}))"}, "text": compact_stat(value)},
                    {"component": "div", "props": {"class": "text-caption text-grey-darken-1"}, "text": label}
                ]
            }]
        }

    def stop_service(self):
        """
        停止现有服务
        """
        if getattr(self, "_live_events", None) is not None:
            self._live_events.close()
            self._live_events = None
        try:
            if hasattr(self, '_scheduler') and self._scheduler:
                self._scheduler.remove_all_jobs()
                if self._scheduler.running:
                    self._scheduler.shutdown()
                self._scheduler = None
                logger.info("后宫管理系统服务已停止")
        except Exception as e:
            logger.error(f"停止后宫管理系统服务失败: {str(e)}")

    def _get_site_invite_data(self, site_name, *, site_id=None):
        """
        获取站点邀请页面数据
        """
        session = None
        try:
            # 获取站点信息
            site_info = None
            for indexer in self.sites.get_indexers():
                if indexer.get("name") == site_name and (site_id is None or str(indexer.get("id")) == str(site_id)):
                    site_info = indexer
                    break
                    
            if not site_info:
                logger.error(f"站点 {site_name} 信息不存在")
                return {
                    "error": "站点信息不存在",
                    "invite_status": {
                        "can_invite": False,
                        "permanent_count": 0,
                        "temporary_count": 0,
                        "reason": "站点信息不存在"
                    }
                }
                
            skip_reason = self._api_refresh_skip(site_info)
            if skip_reason:
                logger.info(f"跳过站点 {site_name}：{skip_reason}")
                return {"refresh_skipped": skip_reason}

            site_url = site_info.get("url", "").strip()
            site_cookie = site_info.get("cookie", "").strip()
            ua = site_info.get("ua", "").strip()
            site_id = site_info.get("id", "")
            
            is_mteam = False
            site_url_lower = site_url.lower()
            mteam_features = ["m-team", "api.m-team.cc", "api.m-team.io"]
            for feature in mteam_features:
                if feature in site_url_lower:
                    is_mteam = True
                    break
            
            if is_mteam:
                api_key = site_info.get("apikey", "").strip()
                token = site_info.get("token", "").strip()
                
                if not all([site_url, api_key, token, ua]):
                    missing_fields = []
                    if not site_url:
                        missing_fields.append("站点URL")
                    if not api_key:
                        missing_fields.append("API Key")
                    if not token:
                        missing_fields.append("Authorization Token")
                    if not ua:
                        missing_fields.append("User-Agent")
                        
                    error_msg = f"M-Team API认证信息不完整: {', '.join(missing_fields)}"
                    logger.error(f"站点 {site_name} {error_msg}")
                    return {
                        "error": error_msg,
                        "invite_status": {
                            "can_invite": False,
                            "permanent_count": 0,
                            "temporary_count": 0,
                            "reason": error_msg
                        }
                    }
            elif not all([site_url, site_cookie, ua]):
                missing_fields = []
                if not site_url:
                    missing_fields.append("站点URL")
                if not site_cookie:
                    missing_fields.append("Cookie")
                if not ua:
                    missing_fields.append("User-Agent")
                    
                error_msg = f"站点信息不完整: {', '.join(missing_fields)}"
                logger.error(f"站点 {site_name} {error_msg}")
                return {
                    "error": error_msg,
                    "invite_status": {
                        "can_invite": False,
                        "permanent_count": 0,
                        "temporary_count": 0,
                        "reason": error_msg
                    }
                }

            # 先验证此站点是否在用户选择的站点列表中
            if self._nexus_sites and str(site_id) not in [str(x) for x in self._nexus_sites]:
                logger.warning(f"站点 {site_name} 不在用户选择的站点列表中，跳过处理")
                return {
                    "error": "站点未被选择",
                    "invite_status": {
                        "can_invite": False,
                        "permanent_count": 0,
                        "temporary_count": 0,
                        "reason": "站点未被选择"
                    }
                }

            # 构建请求Session
            diagnostics = DiagnosticSession(requests.Session(), site_name)
            session = diagnostics
            recovery_config = normalize_challenge_config(getattr(self, "_config_snapshot", {}))
            if recovery_config["challenge_enabled"]:
                session = ChallengeSession(session, site_info, recovery_config)
            
            # 根据站点类型设置不同的请求头
            if is_mteam:
                session.headers.update({
                    "Content-Type": "application/json",
                    "User-Agent": ua,
                    "Accept": "application/json, text/plain, */*",
                    "Authorization": token,
                    "API-Key": api_key,
                    "Referer": site_url
                })
                
                # 测试API认证是否有效
                test_url = site_url
                test_response = session.get(test_url, timeout=(10, 30))
                if test_response.status_code >= 400:
                    blocked = bool(challenge_info(test_response) or getattr(test_response, "_nexus_challenge_error", None))
                    error_msg = classify_site_response(test_response) if blocked else f"API认证失败，请检查Token是否有效，状态码: {test_response.status_code}"
                    logger.error(f"站点 {site_name} API访问测试失败: {error_msg} | {response_context(test_response, 'GET', test_url)}")
                    return {
                        "challenge_blocked": blocked,
                        "error": error_msg,
                        "invite_status": {
                            "can_invite": False,
                            "permanent_count": 0,
                            "temporary_count": 0,
                            "reason": error_msg
                        }
                    }
            else:
                # 普通站点使用Cookie认证
                session.headers.update({
                    'User-Agent': ua,
                    'Cookie': site_cookie,
                    'Referer': site_url,
                    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                    'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
                    'Cache-Control': 'no-cache',
                    'Pragma': 'no-cache'
                })
                install_site_cookies(diagnostics._session, site_url, site_cookie)
                
                # 尝试验证Cookie有效性
                test_url = site_url
                test_response = session.get(test_url, timeout=(10, 30))
                profile = inspect_response(test_response, site_url)
                dynamic_entry = profile["kind"] in ("dynamic_shell", "dynamic_page")
                domain_handler = ModuleLoader.get_handler_for_site(site_url, self._site_handlers)
                has_specific_handler = domain_handler is not None and getattr(domain_handler, "site_schema", "") != "nexusphp"
                blocked = bool(challenge_info(test_response) or getattr(test_response, "_nexus_challenge_error", None))
                logger.debug(f"站点 {site_name} 入口检查: {response_context(test_response, 'GET', test_url)} | 页面={profile['kind']} | 前端={profile['frontend'] or '未识别'} | 结构={profile['schema'] or '未确认'} | 依据={','.join(profile['evidence'])}")
                parser_available = has_specific_handler or profile["schema"] == "nexusphp" or ModuleLoader.get_handler_for_schema(profile["schema"], self._site_handlers) is not None
                missing_parser = missing_site_parser(profile, parser_available=parser_available)
                if missing_parser and not blocked and test_response.status_code < 400:
                    logger.warning(f"站点 {site_name} 解析器匹配失败: {missing_parser['error']} | {response_context(test_response, 'GET', test_url)}")
                    return missing_parser
                access_reason = classify_site_response(test_response)
                if dynamic_entry and not has_specific_handler and not blocked and (test_response.status_code < 400 or test_response.status_code == 404):
                    logger.info(f"站点 {site_name} 检测到动态前端，使用已启用浏览器方案渲染；不猜测 PHP 或 API 路径")
                    diagnostics.stage = "动态页面渲染"
                    if isinstance(session, ChallengeSession):
                        test_response, access_reason = session.render_page(test_response)
                    else:
                        access_reason = DYNAMIC_REASON + "（浏览器回退已关闭）"
                    profile = inspect_response(test_response, site_url)
                    logger.debug(f"站点 {site_name} 渲染检查: {response_context(test_response, 'GET', test_url)} | 页面={profile['kind']} | 结构={profile['schema'] or '未确认'} | 依据={','.join(profile['evidence'])}")
                    blocked = bool(challenge_info(test_response) or getattr(test_response, "_nexus_challenge_error", None))
                    parser_available = has_specific_handler or profile["schema"] == "nexusphp" or ModuleLoader.get_handler_for_schema(profile["schema"], self._site_handlers) is not None
                    missing_parser = missing_site_parser(profile, parser_available=parser_available, rendered=True)
                    if missing_parser and not blocked and test_response.status_code < 400:
                        logger.warning(f"站点 {site_name} 渲染后无可用解析器: {missing_parser['error']} | {response_context(test_response, 'GET', test_url)}")
                        return missing_parser
                    access_reason = access_reason or classify_site_response(test_response)
                    if not access_reason and not profile["schema"]:
                        access_reason = DYNAMIC_REASON
                if access_reason:
                    if test_response.status_code == 404 and profile["kind"] not in ("login", "two_factor", "dynamic_shell", "dynamic_page"):
                        access_reason += "；站点入口未找到，尚未进入邀请解析。请核对 MP 中可实际访问的站点地址；404 本身不能判定网站结构"
                    access_reason += " | " + response_context(test_response, 'GET', test_url)
                    initial_response = getattr(test_response, "_nexus_initial_response", None)
                    if initial_response is not None:
                        access_reason += " | 初始普通请求: " + response_context(initial_response, 'GET', test_url)
                    logger.error(f"站点 {site_name} 访问验证失败: {access_reason}")
                    return {
                        "challenge_blocked": blocked,
                        "access_state": profile["kind"] if profile["kind"] in ("login", "two_factor") else ("dynamic" if dynamic_entry else "http_error"),
                        "site_profile": profile,
                        "error": access_reason,
                        "invite_status": {
                            "can_invite": False,
                            "permanent_count": 0,
                            "temporary_count": 0,
                            "reason": access_reason
                        }
                    }

            # 使用站点处理器
            
            # 根据站点类型选择不同的处理器
            schema = None if is_mteam or profile["schema"] == "nexusphp" else profile["schema"]
            fingerprint_handler = ModuleLoader.get_handler_for_schema(schema, self._site_handlers)
            if is_mteam:
                from .sites.mteam import MTeamHandler
                handler = MTeamHandler()
            elif fingerprint_handler:
                handler = fingerprint_handler
            else:
                # 查找匹配的处理器
                handler = domain_handler
                if not handler:
                    # 如果找不到合适的处理器，使用通用NexusPHP处理器
                    from .sites.nexusphp import NexusPhpHandler
                    handler = NexusPhpHandler()

            if not is_mteam and getattr(handler, "site_schema", "") == "nexusphp" and profile["schema"] != "nexusphp":
                reason = "非NexusPHP站点 (结构不匹配)，且无特定解析器"
                tag = "unknown_structure"
                if profile["kind"] == "invalid":
                    reason, tag = "站点未返回有效 HTML，暂不判定站点结构", "access_pending"
                return {"error": reason, "structure_tag": tag, "site_profile": profile,
                        "access_state": "invalid" if tag == "access_pending" else "unsupported",
                        "invitees": [], "invite_status": {"can_invite": False, "reason": reason,
                                                             "permanent_count": 0, "temporary_count": 0}}
            
            handler_schema = getattr(handler, "site_schema", "")
            diagnostics.stage = f"{handler_schema or type(handler).__name__} 解析"
            logger.debug(f"站点 {site_name} 处理器: {type(handler).__name__}，插件版本: {self.plugin_version}，页面指纹: {schema or '无非NexusPHP指纹'}")
            # 使用处理器解析邀请页面
            if handler_schema in ("nexusphp", "gazelle", "zhuque"):
                site_data = handler.parse_invite_page(site_info, session, home_response=test_response)
            else:
                site_data = handler.parse_invite_page(site_info, session)
                if (handler_schema in ("hhclub", "hdkylin", "butterfly", "xiangdao") and not site_data.get("error")
                        and not site_data.get("invite_status", {}).get("bonus_label")):
                    supplement_account_bonus(site_data, test_response.text)
            # These parsers fetch an optional balance after their required invitation list.
            if (isinstance(session, ChallengeSession) and session.challenge_error
                    and site_data.get("invitees_complete") is not False
                    and not (handler_schema in ("gazelle", "zhuque") and "error" not in site_data)):
                site_data["challenge_blocked"] = True
                site_data["error"] = session.challenge_error
                site_data.setdefault("invite_status", {})["reason"] = session.challenge_error
                if site_data.get("structure_tag") == "unknown_structure":
                    site_data.pop("structure_tag")
            site_data.setdefault("structure_tag", "nexusphp" if handler_schema == "nexusphp" else "specific_handler")
            if isinstance(site_data, dict) and isinstance(site_data.get("invitees"), list):
                site_data["invitees"] = sanitize_invitees(site_data["invitees"])
            compact_invite_result(site_data)
            
            
            # 检查站点数据结构是否正确
            if "invite_status" in site_data:
                # 检查临时邀请数量
                temp_count = site_data["invite_status"].get("temporary_count", 0)
                if temp_count > 0:
                    logger.debug(f"站点 {site_name} 有 {temp_count} 个临时邀请")
                
                # 确保不可邀请原因也被正确处理和显示
                if not site_data["invite_status"].get("can_invite", False):
                    reason = site_data["invite_status"].get("reason", "")
                    if reason:
                        logger.debug(f"站点 {site_name} 不可邀请原因: {reason}")
            
            return site_data

        except Exception as e:
            detail = getattr(e, '_nexus_diagnostic', None) or str(e)
            logger.error(f"获取站点 {site_name} 邀请数据失败: {detail}")
            return {
                "error": f"获取站点邀请数据失败: {detail}",
                "invite_status": {
                    "can_invite": False,
                    "permanent_count": 0,
                    "temporary_count": 0,
                    "reason": f"获取站点邀请数据失败: {detail}"
                }
            }

        finally:
            if session is not None:
                session.close()

    def get_invitees(self, apikey: str = None, site_name: str = None) -> dict:
        """
        获取后宫成员API接口
        """
        if apikey and apikey != settings.API_TOKEN:
            return {"code": 1, "message": "API令牌错误!"}
            
        try:
            # 从数据文件获取站点数据
            site_data = {} if site_name == API_SITE_OVERRIDES else self.data_manager.get_site_data(site_name)
            if not site_name:
                site_data.pop(API_SITE_OVERRIDES, None)
            
            # 获取最后更新时间
            last_update = self.data_manager.get_last_update_time()
            
            if not site_data:
                if site_name:
                    return {"code": 1, "message": f"站点 {site_name} 数据不存在"}
                else:
                    return {"code": 1, "message": "暂无站点数据"}

            return {
                "code": 0,
                "message": "获取成功",
                "data": {
                    "sites": site_data,
                    "last_update": last_update
            }
            }
        except Exception as e:
            logger.error(f"获取后宫成员失败: {str(e)}")
            return {"code": 1, "message": f"获取后宫成员失败: {str(e)}"}

    def refresh_data(self, apikey: str = None) -> dict:
        """
        强制刷新所有站点数据API接口
        """
        if apikey and apikey != settings.API_TOKEN:
            return {"code": 1, "message": "API令牌错误!"}

        try:

            result = self.refresh_all_sites()
            api_skipped = result.get("api_skipped", 0) if result else 0
            skip_note = f"，跳过 API 站点 {api_skipped} 个" if api_skipped else ""

            if result and result.get("success", 0) > 0:
                # 获取最新的更新时间和站点数据
                site_data = self.data_manager.get_site_data()
                site_data.pop(API_SITE_OVERRIDES, None)
                last_update = self.data_manager.get_last_update_time()

                return {
                    "code": 0,
                    "message": f"增量数据刷新成功: {result.get('success')}个站点, 失败: {result.get('error')}个站点{skip_note}",
                    "data": {
                        "last_update": last_update,
                        "site_count": len(site_data),
                        "success": result.get("success", 0),
                        "error": result.get("error", 0)
                    }
                }
            elif result and result.get("error", 0) == 0:
                message = f"没有需要刷新的站点{skip_note or '，已按当前设置跳过'}"
                return {"code": 0, "message": result.get("message") or message, "data": {"success": 0, "error": 0}}
            else:
                return {"code": 1, "message": "数据刷新失败，没有成功刷新的站点"}
            
        except Exception as e:
            logger.error(f"强制刷新数据失败: {str(e)}")
            return {"code": 1, "message": f"强制刷新数据失败: {str(e)}"}

    def export_csv_action(self, apikey: str = None) -> Response:
        """
        [API] 导出所有数据
        """
        try:
            if apikey is not None and apikey != settings.API_TOKEN:
                 return Response(success=False, message="API令牌错误或未授权")

            import io
            import csv
            
            try:
                site_data_map = self.data_manager.get_site_data()
            except Exception as e:
                return Response(success=False, message=f"读取数据失败: {e}")

            if not site_data_map:
                return Response(success=False, message="暂无数据可导出")

            output = io.StringIO()
            output.write('\ufeff')
            
            writer = csv.writer(output)
            headers = [
                "站点名称", "用户名", "等级", "邮箱", "状态", "分享率", 
                "上传量", "下载量", "做种数", "做种体积", "魔力/积分", 
                "最后活动/查看", "注册日期", "健康度"
            ]
            writer.writerow(headers)

            count = 0
            
            for site_name, cache in site_data_map.items():
                if not cache: continue
                # 关键修复：跳过非字典
                if not isinstance(cache, dict): continue
                
                site_cache_data = cache.get("data", {})
                if not site_cache_data: continue
                
                invitees = cached_field(site_cache_data, "invitees", list)
                if not invitees: continue

                for u in invitees:
                    if not isinstance(u, dict): continue

                    state = invitee_account_state(u)
                    status = "封禁" if state == 'disabled' else "未启用" if state == 'inactive' else "正常"
                    level = u.get("level") or u.get("class") or u.get("rank") or u.get("group") or "-"
                    last_seen = u.get("last_seed_report") or u.get("last_seen") or "-"
                    bonus = u.get("seed_bonus") or u.get("bonus") or "-"
                    
                    health = "正常"
                    if u.get('ratio_health') == 'danger': health = "危险"
                    elif u.get('ratio_health') == 'warning': health = "警告"
                    elif status == "封禁": health = "封禁"

                    row = [
                        site_name,
                        u.get("username", "未知"),
                        level,
                        u.get("email", "-"),
                        status,
                        str(u.get("ratio", "-")),
                        u.get("uploaded", "-"),
                        u.get("downloaded", "-"),
                        u.get("seeding", "-"),
                        u.get("seeding_size", "-"),
                        str(bonus),
                        last_seen,
                        u.get("join_date", "-"),
                        health
                    ]
                    writer.writerow(row)
                    count += 1

            csv_content = output.getvalue()
            output.close()
            
            timestamp = time.strftime("%Y%m%d_%H%M%S")
            filename = f"后宫成员信息_{timestamp}.csv"

            return Response(success=True, data={
                "filename": filename,
                "content": csv_content,
                "count": count
            })

        except Exception as e:
            logger.error(f"导出CSV失败: {str(e)}")
            return Response(success=False, message=f"导出失败: {str(e)}")

    def import_manual_action(self, request: dict) -> Response:
        return self.import_manual(request.get("manual_site_id"), request.get("manual_html_content"))

    def toggle_pin(self, site_name: str = None, apikey: str = None) -> Response:
        """
        切换站点置顶状态
        """
        try:
            if not site_name:
                return Response(success=False, message="未指定站点")
            
            logger.info(f"接收到置顶请求: 站点={site_name}")
            
            # 获取当前站点数据
            site_data = self.data_manager.get_site_data(site_name)
            if not site_data:
                return Response(success=False, message="站点数据不存在")
            
            # 切换 pinned 状态
            current_pinned = site_data.get("pinned", False)
            site_data["pinned"] = not current_pinned
            
            # 保存数据
            self.data_manager.update_site_data(site_name, site_data)
            
            action = "取消置顶" if current_pinned else "置顶"
            logger.info(f"站点 {site_name} 已{action}")
            return Response(success=True, message=f"站点 {site_name} 已{action}")
            
        except Exception as e:
            logger.error(f"切换置顶状态失败: {str(e)}")
            return Response(success=False, message=f"操作失败: {str(e)}")

    def _get_user_id(self, session: requests.Session, site_info: Dict[str, Any]) -> str:
        """
        从站点获取用户ID
        :param session: 请求会话
        :param site_info: 站点信息
        :return: 用户ID
        """
        try:
            site_url = site_info.get("url", "").strip()
            site_name = site_info.get("name", "")
            
            # 访问个人页面提取ID
            profile_url = urljoin(site_url, "index.php")
            response = session.get(profile_url, timeout=(5, 15))
            response.raise_for_status()
            html_content = response.text
            
            # 尝试从多种常见格式中提取用户ID
            # 方法1：从class="searchrecord td"中提取
            soup = BeautifulSoup(html_content, 'html.parser')
            
            # 查找欢迎语中的用户名和ID链接
            welcome_text = soup.select_one('.welcome')
            if welcome_text:
                user_link = welcome_text.select_one('a[href*="userdetails.php"]')
                if user_link:
                    href = user_link.get('href', '')
                    id_match = re.search(r'id=(\d+)', href)
                    if id_match:
                        return id_match.group(1)
            
            # 方法2：从个人资料链接中提取
            for pattern in [
                r'userdetails\.php\?id=(\d+)',
                r'getusertorrentlistajax\.php\?userid=(\d+)',
                r'<input[^>]*name=["\']passkey["\'][^>]*value=["\']([a-zA-Z0-9]+)["\']',
                r'passkey=([a-zA-Z0-9]+)',
                r'usercp\.php\?action=personal&userid=(\d+)',
                r'id=(\d+)',
                r'uid=(\d+)'
            ]:
                matches = re.search(pattern, html_content)
                if matches:
                    return matches.group(1)
            
            # 方法3：尝试通过访问具体的用户资料页面
            try:
                user_link = None
                # 找到包含用户名的链接
                for a_tag in soup.select('a[href*="userdetails.php"], a[href*="user.php"]'):
                    if a_tag.get_text().strip():
                        user_link = a_tag
                        break
                
                if user_link:
                    href = user_link.get('href', '')
                    if 'id=' in href:
                        id_match = re.search(r'id=(\d+)', href)
                        if id_match:
                            return id_match.group(1)
                    
                    # 访问用户链接，从重定向或内容中提取用户ID
                    user_response = session.get(urljoin(site_url, href), timeout=(5, 15))
                    user_response.raise_for_status()
                    user_content = user_response.text
                    
                    # 在返回的内容中搜索用户ID
                    for pattern in [r'userdetails\.php\?id=(\d+)', r'passkey=([a-zA-Z0-9]+)', r'id=(\d+)', r'uid=(\d+)']:
                        matches = re.search(pattern, user_content)
                        if matches:
                            return matches.group(1)
            except Exception as e:
                logger.warning(f"通过用户资料页面获取用户ID失败: {str(e)}")
            
            # 方法4：尝试从邀请页面获取
            try:
                invite_url = urljoin(site_url, "invite.php")
                invite_response = session.get(invite_url, timeout=(5, 15))
                invite_response.raise_for_status()
                invite_content = invite_response.text
                
                # 搜索邀请页面中的用户ID
                for pattern in [r'id=(\d+)', r'uid=(\d+)', r'user(?:id|_id)=(\d+)']:
                    matches = re.search(pattern, invite_content)
                    if matches:
                        return matches.group(1)
            except Exception as e:
                logger.warning(f"通过邀请页面获取用户ID失败: {str(e)}")
            
            # 未能从任何途径获取用户ID
            logger.error(f"无法从站点 {site_name} 获取用户ID")
            return ""
            
        except Exception as e:
            logger.error(f"获取用户ID失败: {str(e)}")
            return ""

    def refresh_all_sites(self) -> Dict[str, Any]:
        """
        刷新所有站点数据
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed

        guard = self.__dict__.setdefault('_full_refresh_guard', threading.Lock())
        if not guard.acquire(blocking=False):
            return {"success": 0, "error": 0, "message": "刷新已在进行中"}
        if getattr(self, '_refreshing', False):
            guard.release()
            return {"success": 0, "error": 0, "message": "刷新已在进行中"}
        self._refreshing = True
        started = time.monotonic()
        try:
            
            # Record upgrades without overriding the user's structure-skip setting.
            last_run_version = self.data_manager.get_data("plugin_version_cache")
            
            is_version_changed = str(last_run_version) != str(self.plugin_version)
            if is_version_changed:
                logger.info(f"插件版本变更 ({last_run_version} -> {self.plugin_version})，全量刷新将按当前解析器检查未知结构站点")
                self.data_manager.set_data("plugin_version_cache", self.plugin_version)
            
            self._site_handlers = ModuleLoader.load_site_handlers()
            all_mp_sites = self.sites.get_indexers()
            
            selected_sites = []
            if not self._nexus_sites:
                selected_sites = all_mp_sites
            else:
                nexus_sites_str = [str(x) for x in self._nexus_sites]
                for site in all_mp_sites:
                    if str(site.get("id")) in nexus_sites_str:
                        selected_sites.append(site)
            
            existing_data = self.data_manager.get_site_data()
            
            active_site_names = {site.get("name") for site in all_mp_sites}
            for name, wrapper in existing_data.items():
                if name in active_site_names or not isinstance(wrapper, dict):
                    continue
                cached = wrapper.get("data") or {}
                if not cached or is_offline_reason((cached.get("invite_status") or {}).get("reason")):
                    continue
                with self.data_manager._lock:
                    current = self.data_manager.get_site_data(name)
                    data = current.get("data") or {}
                    status = data.get("invite_status") or {}
                    if not data or is_offline_reason(status.get("reason")):
                        continue
                    offline = {**data, "invite_status": {**status, "reason": REMOVED_SITE_REASON},
                               "last_success_time": data.get("last_success_time", current.get("last_update", 0)) or 0}
                    if self.data_manager.update_site_data(name, offline):
                        logger.info(f"站点 {name} 已离线，已保留历史数据")
                    else:
                        logger.warning(f"站点 {name} 离线状态未能保存")

            if not selected_sites:
                return {"success": 0, "error": 0, "message": "没有发现可供刷新的站点"}
            
            # 过滤逻辑：智能跳过
            sites_to_process = []
            parser_attempts = {}
            api_skipped_count = 0
            api_site_overrides = forced_api_site_keys(existing_data.get(API_SITE_OVERRIDES))
            
            force_list_ids = {str(sid) for sid in getattr(self, '_force_check_sites', [])}
            exclude_list_ids = {str(sid) for sid in getattr(self, '_exclude_sites', [])}
            skip_enabled = getattr(self, '_skip_structure_check', True)

            for site in selected_sites:
                site_name = site.get("name")
                site_id_str = str(site.get("id"))
                cached_site = existing_data.get(site_name, {})
                cached_info = cached_site.get("data", {}) if isinstance(cached_site, dict) else {}
                # Manual exclusions remain authoritative. Structure tags only
                # control skipping and never modify this list.
                if site_id_str in exclude_list_ids:
                    logger.debug(f"跳过站点 {site_name}：在排除列表中")
                    continue

                is_api_site = uses_account_api(site)
                if is_api_site and api_site_key(site) not in api_site_overrides:
                    api_skipped_count += 1
                    logger.debug(f"跳过站点 {site_name}：{API_SITE_SKIP_MESSAGE}")
                    continue

                if not is_api_site and skip_enabled and site_id_str not in force_list_ids and is_unknown_structure(cached_info):
                    try:
                        handler = ModuleLoader.get_handler_for_cached_site(
                            str(site.get("url") or "").strip(), cached_info, self._site_handlers,
                        )
                    except Exception as exc:
                        logger.warning(f"站点 {site_name} 无法预匹配解析器: {type(exc).__name__}")
                        continue
                    if handler is None:
                        logger.debug(f"跳过站点 {site_name}：未知结构且仍无对应解析器")
                        continue
                    handler_class = type(handler)
                    attempt = f"{self.plugin_version}:{handler_class.__module__}.{handler_class.__qualname__}"
                    if cached_info.get("unsupported_parser_attempt") == attempt:
                        logger.debug(f"跳过站点 {site_name}：当前解析器已确认不支持该结构")
                        continue
                    parser_attempts[site_name] = attempt
                    logger.info(f"站点 {site_name} 匹配到解析器 {handler_class.__name__}，本轮恢复刷新")
                
                sites_to_process.append(site)

            logger.info(f"开始刷新数据，计划处理 {len(sites_to_process)} 个站点 (总数 {len(selected_sites)})")
            
            success_count = 0
            error_count = 0
            error_details = []
            
            def fetch_site_data_task(site_info):
                name = site_info.get("name", "")
                if uses_account_api(site_info):
                    data = self._get_site_invite_data(name, site_id=site_info.get("id"))
                else:
                    data = self._get_site_invite_data(name)
                return name, data, site_info.get("url", "")

            concurrency = getattr(self, '_concurrency', 10)
            concurrency = _concurrency_limit(concurrency) 

            with ThreadPoolExecutor(max_workers=concurrency) as executor:
                future_to_site = {executor.submit(fetch_site_data_task, site): site for site in sites_to_process}
                
                for future in as_completed(future_to_site):
                    try:
                        site_name, site_data, site_url = future.result()
                        if site_data.get("refresh_skipped"):
                            api_skipped_count += 1
                            continue
                        error = self._store_refresh_result(site_name, site_url, site_data, parser_attempt=parser_attempts.get(site_name))
                        if error:
                            logger.error(f"站点 {site_name} 刷新失败：{error}")
                            error_count += 1
                            error_details.append({"site_name": site_name, "msg": error})
                        else:
                            success_count += 1
                            if site_data.get("invitees_error"):
                                logger.warning(f"站点 {site_name} 邀请状态已更新，{site_data['invitees_error']}")
                            else:
                                logger.info(f"站点 {site_name} 刷新成功，成员 {len(site_data.get('invitees', []))} 人")
                    except Exception as exc:
                        site_name = future_to_site[future].get("name") or "未知站点"
                        detail = getattr(exc, "_nexus_diagnostic", None) or type(exc).__name__
                        logger.error(f"站点 {site_name} 刷新任务异常：{detail}")
                        error_count += 1
                        error_details.append({"site_name": site_name, "msg": detail})

            if not self.data_manager.set_data("_global_run_time", time.time()):
                logger.warning("全量刷新结束，但运行时间未能保存")
            skipped = len(selected_sites) - success_count - error_count
            logger.info(f"全量刷新结束：成功 {success_count}，失败 {error_count}，跳过 {skipped}（API {api_skipped_count}），耗时 {time.monotonic() - started:.1f} 秒")

            if self._notify:
                self._send_refresh_notification(success_count, error_count, error_details)
            
            result = {"success": success_count, "error": error_count}
            if api_skipped_count:
                result["api_skipped"] = api_skipped_count
            return result
            
        finally:
            self._refreshing = False
            guard.release()

    def _send_refresh_notification(self, success_count, error_count, error_details:List=None):
        """
        发送刷新结果通知
        """
        try:
            # 从data_manager获取站点数据
            cached_data = {}
            site_data = self.data_manager.get_site_data()
            for site_name, site_info in site_data.items():
                # 过滤掉非字典数据（如 plugin_version_cache 字符串）
                if not isinstance(site_info, dict):
                    continue
                cached_data[site_name] = site_info
                
            # 计算所有站点统计信息
            total_invitees = 0
            total_low_ratio = 0
            total_banned = 0
            total_no_data = 0

            for site_name, cache in cached_data.items():
                # 二次确认
                if not isinstance(cache, dict): continue

                site_cache_data = cache.get("data", {})
                invitees = cached_field(site_cache_data, "invitees", list)

                # 统计各项数据
                total_invitees += len(invitees)

                # 统计用户状态 - 使用ratio_health字段
                banned_count = sum(1 for i in invitees if invitee_account_state(i) == 'disabled')
                low_ratio_count = sum(1 for i in invitees if i.get('ratio_health') in ['warning', 'danger'])
                no_data_count = sum(1 for i in invitees if i.get('ratio_health') == 'neutral')

                # 累加到总数
                total_banned += banned_count
                total_low_ratio += low_ratio_count
                total_no_data += no_data_count

            
            title = "后宫管理系统 - 增量刷新结果"
            if success_count > 0 or error_count > 0:
                text = f"刷新完成: ✅ 成功 {success_count} 个，❌ 失败 {error_count} 个站点\n"
                if error_details is not None and len(error_details) > 0:
                    text += "\n🔻失败详情🔻:\n"
                    for item in error_details:
                        text += f"🔻 [{item['site_name']}]: {item['msg']}\n"
                    text += "\n"
                
                text += f"👨‍👩‍👧‍👦 总邀请人数: {total_invitees}人\n"
                text += f"⚠️ 分享率低于1.0: {total_low_ratio}人\n"
                text += f"🚫 已禁用用户: {total_banned}人\n"
                text += f"🔄 无数据用户: {total_no_data}人\n\n"
                
                # 添加刷新时间
                text += f"🕙 {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(time.time()))}"
                
                # 使用post_message发送通知
                self.post_message(
                    mtype=NotificationType.SiteMessage,
                    title=title,
                    text=text
                )
                logger.debug(f"已发送刷新通知：{title}")
        except Exception as e:
            logger.error(f"发送通知失败: {str(e)}")

    def get_service(self) -> List[Dict[str, Any]]:
        """
        注册插件公共服务
        """
        if self._enabled and self._cron:
            try:
                # 检查是否为5位cron表达式
                if str(self._cron).strip().count(" ") == 4:
                    return [{
                        "id": "nexusinvitee",
                        "name": "后宫管理系统",
                        "trigger": CronTrigger.from_crontab(self._cron),
                        "func": self.refresh_all_sites,
                        "kwargs": {}
                    }]
                else:
                    logger.error("cron表达式格式错误")
                    return []
            except Exception as err:
                logger.error(f"定时任务配置错误：{str(err)}")
                return []
        return []
        
    @staticmethod
    def get_api_handlers():
        """
        获取API接口
        """
        return {
            "/get_invitees": {"func": nexusinvitee.get_invitees, "methods": ["GET"], "desc": "获取所有站点邀请数据"},
            "/refresh": {"func": nexusinvitee.refresh_data, "methods": ["GET"], "desc": "强制刷新站点数据"}
        }

    def update_config(self, request: dict) -> Response:
        """
        API 更新配置接口
        """
        try:
            # 1. 提取特殊操作
            clear_data = request.get("clear_data", False)
            
            # 如果需要清除数据
            if clear_data:
                logger.warning("用户请求清除所有后宫数据...")
                if not self.data_manager.clear_all_site_data():
                    return Response(success=False, message="清除后宫数据失败，请查看插件日志。")
                logger.info("后宫数据已清空")
                
                # 强制将 clear_data 置回 False，防止循环清除
                request["clear_data"] = False

            # 2. 构造完整配置字典
            config = dict(getattr(self, "_config_snapshot", {}))
            config.update({key: value for key, value in request.items() if key.startswith("challenge_") and not key.startswith(("challenge_yescaptcha_", "challenge_nocaptcha_"))})
            config.update(normalize_challenge_config(config))
            config.update({
                "enabled": request.get("enabled", self._enabled),
                "notify": request.get("notify", self._notify),
                "cron": request.get("cron", self._cron),
                "onlyonce": request.get("onlyonce", False),
                "site_ids": request.get("site_ids", self._nexus_sites),
                "exclude_site_ids": request.get("exclude_site_ids", getattr(self, "_exclude_sites", [])),
                "concurrency": _concurrency_limit(request.get("concurrency", getattr(self, "_concurrency", 10))),
                "skip_structure_check": request.get("skip_structure_check", getattr(self, "_skip_structure_check", True)),
                "force_check_sites": request.get("force_check_sites", getattr(self, "_force_check_sites", [])),
                # 获取手动导入参数
                "manual_import_active": request.get("manual_import_active", False),
                "manual_site_id": request.get("manual_site_id"),
                "manual_html_content": request.get("manual_html_content")
            })
            
            # 3. 调用父类保存配置
            super().update_config(config)
            
            # 4. 重新初始化插件 (这将触发 init_plugin 中的导入逻辑)
            self.stop_service()
            self.init_plugin(config)
            
            return Response(success=True, message="配置已更新并处理" + (" (数据已清除)" if clear_data else ""))
        except Exception as e:
            logger.error(f"更新配置失败: {str(e)}")
            return Response(success=False, message=f"更新配置失败: {str(e)}")

    def _process_manual_import(self, site_id: str, html_content: str) -> Tuple[bool, str]:
        result = self.import_manual(site_id, html_content)
        return result.success, result.message

    def _calculate_statistics(self, invitees):
        """
        计算用户统计数据
        """
        banned_count = sum(1 for i in invitees if invitee_account_state(i) == 'disabled')
        low_ratio_count = sum(1 for i in invitees if i.get('ratio_health') in ['warning', 'danger'])
        no_data_count = sum(1 for i in invitees if i.get('ratio_health') == 'neutral')

        return {
            'banned': banned_count,
            'low_ratio': low_ratio_count,
            'no_data': no_data_count
        }

    def get_config(self, apikey: str = None) -> Response:
        """
        获取配置
        """
        if apikey is not None and apikey != settings.API_TOKEN:
            return Response(success=False, message="API令牌错误!")
        
        try:
            # 直接返回当前配置，不再从文件读取
            config = {
                "enabled": self._enabled,
                "notify": self._notify,
                "cron": self._cron,
                "onlyonce": self._onlyonce,
                "site_ids": self._nexus_sites
            }
            return Response(success=True, message="获取成功", data=config)
        except Exception as e:
            logger.error(f"获取配置失败: {str(e)}")
            return Response(success=False, message=f"获取配置失败: {str(e)}")


# 插件类导出
plugin_class = nexusinvitee 
