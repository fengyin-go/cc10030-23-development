"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None


class ReconImportPayload(BaseModel):
    """供应商油账按票导入：票号 + 供应商 + CSV 文件内容。"""

    ticket: str
    supplier: str
    content: str
    filename: str = ""


class ReconLineActionPayload(BaseModel):
    """油账对账行动作；更正续办时可补录迟到的单位换算数值。"""

    action: str
    quantity: float | None = None
    unit: str | None = None
    unit_price: float | None = None
