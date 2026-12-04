"""Configuration for ordered browser challenge recovery."""
from pathlib import Path

DEFAULTS = {
    "challenge_enabled": True,
    "challenge_order": "moviepilot,browserless",
    "challenge_moviepilot_enabled": True,
    "challenge_browserless_enabled": False,
    "challenge_timeout": 90,
    "challenge_max_attempts": 3,
    "challenge_extra_markers": "",
    "challenge_proxy": "",
    "challenge_browserless_url": "",
    "challenge_browserless_token": "",
    "challenge_browserless_version": "v2",
}
PROVIDERS = ("moviepilot", "browserless")


def normalize_config(config=None):
    config = config or {}
    selection = config.get("challenge_order")
    result = {}
    for key, default in DEFAULTS.items():
        value = config.get(key, default)
        if isinstance(default, bool):
            value = value.lower() in ("true", "1", "yes", "on") if isinstance(value, str) else bool(value)
        elif isinstance(default, int):
            try:
                value = int(value)
            except (ValueError, TypeError, OverflowError):
                value = default
            value = max(15, min(180, value)) if key == "challenge_timeout" else max(1, min(10, value))
        else:
            value = str(value or "").strip()
        result[key] = value
    order = selection if isinstance(selection, list) else result["challenge_order"].lower().replace("，", ",").split(",")
    order = [str(item).strip().lower() for item in order]
    order = ["moviepilot" if item.strip() == "mp" else item.strip() for item in order]
    if isinstance(selection, list):
        for name in PROVIDERS:
            result[f"challenge_{name}_enabled"] = name in order
    result["challenge_order"] = ",".join(dict.fromkeys([item.strip() for item in order if item.strip() in PROVIDERS] + list(PROVIDERS)))
    if result["challenge_browserless_version"] not in ("v1", "v2"):
        result["challenge_browserless_version"] = "v2"
    return result


def form_values(config=None):
    result = normalize_config(config)
    result["challenge_order"] = [name for name in result["challenge_order"].split(",") if result[f"challenge_{name}_enabled"]]
    return result


def enabled_providers(config):
    config = normalize_config(config)
    if not config["challenge_enabled"]:
        return []
    return [name for name in config["challenge_order"].split(",") if config[f"challenge_{name}_enabled"]]


def form_section():
    def field(model, label, *, secret=False, hint="", number=False, items=None):
        props = {"model": model, "label": label, "hint": hint, "persistent-hint": bool(hint)}
        if secret:
            props["type"] = "password"
            props["autocomplete"] = "new-password"
        elif number:
            props["type"] = "number"
        if items:
            props["items"] = items
        return {"component": "VCol", "props": {"cols": 12, "md": 6}, "content": [
            {"component": "VSelect" if items else "VTextField", "props": props}]}

    sorter = Path(__file__).with_name("challenge_sort.js").read_text(encoding="utf-8")

    def section(name, content):
        return {"component": "VRow", "props": {"show": "{{ challenge_enabled && challenge_" + name + "_enabled }}"}, "content": content}

    return {"component": "VCard", "props": {"title": "访问验证与浏览器回退", "variant": "outlined", "class": "mb-4 pa-2", "data-nexus-challenge": "settings"}, "content": [
        {"component": "VSwitch", "props": {"model": "challenge_enabled", "label": "启用遇盾回退（默认开启）"}},
        {"component": "div", "props": {"show": "{{ challenge_enabled }}"}, "content": [
            {"component": "VSelect", "props": {
                "model": "challenge_order", "label": "启用方案与执行顺序", "multiple": True, "chips": True, "closable-chips": True,
                "hint": "下拉选择要启用的方案，按标签从前到后执行。拖动标签排序；键盘可用 Alt + 方向键。", "persistent-hint": True,
                "items": [{"title": label, "value": name} for name, label in (("moviepilot", "MoviePilot 浏览器仿真"), ("browserless", "Browserless"))],
                "onUpdate:modelValue": "(value) => { model.challenge_order = value; ['moviepilot','browserless'].forEach(name => { model['challenge_' + name + '_enabled'] = value.includes(name); }); }",
                "onVnodeMounted": sorter,
                "onVnodeUpdated": "(vnode) => { if (vnode.el.__nexusSort) vnode.el.__nexusSort.update(); }",
                "onVnodeBeforeUnmount": "(vnode) => { if (vnode.el.__nexusSort) vnode.el.__nexusSort.destroy(); }",
            }},
            {"component": "p", "props": {"class": "text-caption text-medium-emphasis my-3"}, "text": "遇到验证页或仅有启动外壳的动态页面时，按所选顺序使用浏览器，失败则保留旧数据。默认使用 MP 已配置的浏览器仿真；Browserless 需选中并填写地址才调用。明确登录页直接提示更新认证，不会自动登录、发送或购买邀请。浏览器服务会接收必要的站点 Cookie 与认证请求头。"},
        ]},
        section("moviepilot", [{"component": "VCol", "props": {"cols": 12}, "content": [
            {"component": "p", "props": {"class": "text-caption"}, "text": "MoviePilot：沿用宿主已配置的浏览器仿真或 FlareSolverr，无需在此重复填写。"}]}]),
        section("browserless", [
            field("challenge_browserless_url", "Browserless 服务地址", hint="填一个基础地址即可：自建如 http://browserless:3000；云服务如 https://production-sfo.browserless.io。自动补齐 /function，也接受完整 Function 地址和 ws(s) 连接地址。"),
            field("challenge_browserless_token", "Browserless Token（可选）", secret=True, hint="云服务需 Token；也可保留地址中的 ?token=…，独立填写时优先使用此处。自建未设鉴权可留空。"),
            field("challenge_browserless_version", "Browserless Function 版本", items=[{"title": "V2（export default）", "value": "v2"}, {"title": "V1（module.exports）", "value": "v1"}]),
        ]),
        {"component": "VExpansionPanels", "props": {"show": "{{ challenge_enabled }}", "variant": "accordion", "class": "mt-3"}, "content": [
            {"component": "VExpansionPanel", "content": [
                {"component": "VExpansionPanelTitle", "text": "高级设置"},
                {"component": "VExpansionPanelText", "content": [{"component": "VRow", "content": [
                    field("challenge_timeout", "每个方案超时（秒）", number=True, hint="15–180，默认90；MP 导航也受宿主超时限制。"),
                    field("challenge_max_attempts", "每站每次刷新最多回退轮数", number=True, hint="1–10，默认3，防止分页反复启动浏览器。"),
                    field("challenge_extra_markers", "额外验证页特征（可选）", hint="用逗号分隔、至少3个字符，仅填写验证页独有标记。"),
                    field("challenge_proxy", "回退与后续请求使用的代理", secret=True, hint="留空沿用站点/MP代理。浏览器服务需能访问该代理，并保持同一出口与 UA。"),
                ]}]},
            ]},
        ]},
    ]}
