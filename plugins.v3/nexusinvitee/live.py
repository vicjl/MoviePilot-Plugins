"""Cache revisions and typed JSON contracts for the federated interface."""
import hashlib
import json
from typing import Any

from pydantic import BaseModel, Field


class LiveRuntime(BaseModel):
    refreshing: bool = False
    updated_at: str = ""
    run_message: str = ""
    run_failed: bool = False


class ApiSitePolicy(BaseModel):
    key: str
    site_id: str
    name: str
    forced: bool


class LiveState(LiveRuntime):
    revision: str
    focused_users: list[str] = Field(default_factory=list)
    api_sites: list[ApiSitePolicy] = Field(default_factory=list)


class LivePage(LiveState):
    page: list[dict[str, Any]]
    members: dict[str, dict[str, Any]] = Field(default_factory=dict)


class LiveForm(BaseModel):
    conf: list[dict[str, Any]]
    config: dict[str, Any]


class LiveDashboard(BaseModel):
    dashboard: Any


class LiveStateResponse(BaseModel):
    success: bool = True
    message: str = ""
    data: LiveState


class LivePageResponse(BaseModel):
    success: bool = True
    message: str = ""
    data: LivePage


class LiveFormResponse(BaseModel):
    success: bool = True
    message: str = ""
    data: LiveForm


class LiveDashboardResponse(BaseModel):
    success: bool = True
    message: str = ""
    data: LiveDashboard = Field(default_factory=lambda: LiveDashboard(dashboard=None))


def cache_revision(data, version):
    serialized = json.dumps([version, data], ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


