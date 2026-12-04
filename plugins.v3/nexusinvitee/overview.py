"""Cached site, member and invitation metrics shared by the page and dashboard."""
import json
import time
from functools import lru_cache
from pathlib import Path

from .api_site_policy import (
    API_SITE_OVERRIDES,
    api_site_key,
    forced_api_site_keys,
    uses_account_api,
)
from .parsing import invitee_account_state
from .presentation import REMOVED_SITE_REASON, cached_field, is_offline_reason
from .structure import is_unknown_structure

_ASSETS = Path(__file__).with_name("assets")


@lru_cache(maxsize=1)
def dashboard_styles():
    # Native and previously loaded dashboard renderers do not import the new CSS bundle.
    return (_ASSETS / "overview.css").read_text(encoding="utf-8").replace(".nexus-metrics-root", ".nexus-dashboard-metrics")


@lru_cache(maxsize=1)
def _icon_catalog():
    return json.loads((_ASSETS / "stat-icons.json").read_text(encoding="utf-8"))["icons"]


def dashboard_icon(kind, color):
    """Both host renderers support a span with trusted, shipped SVG artwork."""
    artwork = _icon_catalog()[kind]
    prefix = f"nexus-dashboard-{artwork['name']}-"
    motion = artwork["animated"].replace("__NEXUS_ICON__", prefix + "motion-")
    still = artwork["static"].replace("__NEXUS_ICON__", prefix + "still-")
    return {
        "component": "span",
        "props": {"class": "v-icon nexus-stat-symbol", "style": f"color: {color}", "aria-hidden": "true",
                  "data-nexus-stat-icon": kind, "data-nexus-icon-role": kind, "data-nexus-icon-active": ""},
        "html": f'<span class="nexus-symbol-motion">{motion}</span><span class="nexus-symbol-static">{still}</span>',
    }


class SiteOverview:
    def __init__(self, cache, site, *, api_site, api_skipped, now):
        self.data = cache.get("data") or {}
        self.site = site
        self.api_site = api_site
        self.api_skipped = api_skipped
        self.status = cached_field(self.data, "invite_status", dict)
        self.members = cached_field(self.data, "invitees", list)
        self.permanent = self.status.get("permanent_count") or 0
        self.temporary = self.status.get("temporary_count") or 0
        self.banned = sum(invitee_account_state(member) == "disabled" for member in self.members)
        self.warning = sum(member.get("ratio_health") in ("warning", "danger") for member in self.members)
        self.no_data = sum(member.get("ratio_health") == "neutral" for member in self.members)
        self.last_success = self.data.get("last_success_time") or 0
        self.stale = not self.last_success or now - self.last_success > 90000
        self.manual = self.data.get("is_manual", False)
        self.reason = str(self.status.get("reason") or "")
        if site is None and self.data and not is_offline_reason(self.reason):
            self.reason = REMOVED_SITE_REASON
        self.offline = is_offline_reason(self.reason)
        self.unsupported = not self.offline and is_unknown_structure(self.data)
        self.awaiting = api_site and not (self.status or self.members or self.unsupported or self.data.get("error"))
        self.failed = not (self.offline or api_skipped or self.awaiting) and (self.stale or "失败" in self.reason)

    def refresh_bucket(self):
        if self.offline:
            return "offline"
        if self.unsupported:
            return "unsupported"
        if self.failed and not self.manual:
            return "failed"
        if not (self.api_skipped or self.awaiting):
            return "success"
        return None


def summarize_overview(cache, indexers):
    by_name = {}
    for site in indexers:
        by_name.setdefault(site.get("name"), site)
    entries = {name: value for name, value in cache.items() if isinstance(value, dict)}
    api_names = {name for name, site in by_name.items() if name and uses_account_api(site)}
    for name in api_names:
        entries.setdefault(name, {})
    forced = forced_api_site_keys(cache.get(API_SITE_OVERRIDES))
    now = time.time()
    totals = dict.fromkeys(("sites", "invitees", "perm", "temp", "banned", "low_ratio", "no_data",
                            "success", "failed", "offline", "unsupported"), 0)
    sites = {}
    for name, entry in entries.items():
        site = by_name.get(name)
        api = name in api_names
        item = SiteOverview(entry, site, api_site=api, api_skipped=api and api_site_key(site) not in forced, now=now)
        sites[name] = item
        totals["invitees"] += len(item.members)
        totals["perm"] += item.permanent
        totals["temp"] += item.temporary
        totals["banned"] += item.banned
        totals["low_ratio"] += item.warning
        totals["no_data"] += item.no_data
        bucket = item.refresh_bucket()
        if bucket:
            totals[bucket] += 1
    totals["sites"] = len(sites)
    return sites, totals
