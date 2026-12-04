"""Discover and select the installed site handlers."""
from pathlib import Path
import importlib
import inspect
from typing import List, Type, Dict, Any, Optional

try:
    from app.sdk.logging import logger
except ImportError:
    from app.log import logger
from .sites import _ISiteHandler
from .structure import cached_site_schema

# MoviePilot V2/V3 的插件完整模块名不同，动态导入不能写死顶级 plugins 包。
_PLUGIN_PACKAGE = __package__ or __name__.rsplit('.', 1)[0]


class ModuleLoader:
    @staticmethod
    def load_site_handlers() -> List[Type[_ISiteHandler]]:
        handlers = []
        sites_dir = Path(__file__).with_name("sites")
        if not sites_dir.is_dir():
            logger.error("站点处理器目录不存在")
            return []
        
        for file in sorted(sites_dir.glob("*.py")):
            if file.name == "__init__.py":
                continue
            try:
                module = importlib.import_module(f".sites.{file.stem}", package=_PLUGIN_PACKAGE)
                handlers.extend(cls for _, cls in inspect.getmembers(module, inspect.isclass)
                                if cls.__module__ == module.__name__ and issubclass(cls, _ISiteHandler))
            except Exception as error:
                logger.error(f"加载站点处理器 {file.stem} 失败：{error}")
        return handlers
    
    @staticmethod
    def get_handler_for_site(site_url: str, handlers: List[Type[_ISiteHandler]]) -> _ISiteHandler:
        """
        获取匹配站点的处理器实例
        :param site_url: 站点URL
        :param handlers: 处理器类列表
        :return: 处理器实例
        """
        # 通用 NexusPHP 的宽松域名匹配不能抢先于专用模板。
        ordered = sorted(handlers, key=lambda handler: getattr(handler, "site_schema", "") == "nexusphp")
        for handler_class in ordered:
            if handler_class.match(site_url):
                return handler_class()
        
        # 如果没有找到匹配的处理器，返回None
        return None

    @staticmethod
    def get_handler_for_schema(schema: str, handlers: List[Type[_ISiteHandler]]) -> _ISiteHandler:
        """按首页页面指纹识别出的站点体系选择处理器。"""
        if not schema:
            return None
        for handler_class in handlers:
            if getattr(handler_class, "site_schema", "") == schema:
                return handler_class()
        return None

    @staticmethod
    def get_handler_for_cached_site(
        site_url: str, cached: Dict[str, Any], handlers: List[Type[_ISiteHandler]],
    ) -> Optional[_ISiteHandler]:
        """Match a stored fingerprint or configured address before a bulk retry."""
        schema = cached_site_schema(cached)
        if schema and schema != "nexusphp":
            handler = ModuleLoader.get_handler_for_schema(schema, handlers)
            if handler is not None:
                return handler
        handler = ModuleLoader.get_handler_for_site(site_url, handlers)
        if handler is not None and getattr(handler, "site_schema", "") != "nexusphp":
            return handler
        return None
