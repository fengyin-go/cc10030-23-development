"""燃料油账对账接口：按票导入供应商油账、差额清单下载、行级报账与费率退回。

路径挂在 /api/fuel_log/recon 下，注册顺序须在通用资源路由之前，
避免被 /api/{module}/{entry_id} 抢先匹配。
"""
from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse

from app.schemas import ReconImportPayload, ReconLineActionPayload
from app.services.fuel_recon import DIFF_HEADER, recon_service

router = APIRouter(prefix="/api/fuel_log/recon", tags=["燃料油账对账"])


@router.post("/import")
def import_recon_file(payload: ReconImportPayload) -> dict[str, Any]:
    """按票导入供应商油账文件；同一油账重复上传不二次形成差额。"""
    batch, message = recon_service.import_file(
        ticket=payload.ticket,
        supplier=payload.supplier,
        content=payload.content,
        filename=payload.filename,
    )
    return {"ok": batch is not None, "message": message, "batch": batch}


@router.get("/batches")
def list_recon_batches() -> dict[str, Any]:
    """全部油账批次及其对账行、过账请求。"""
    return {"items": recon_service.list_batches()}


@router.get("/batches/{batch_id}")
def get_recon_batch(batch_id: int) -> dict[str, Any]:
    batch = recon_service.get_batch(batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail=f"油账批次 {batch_id} 不存在")
    return batch


@router.get("/batches/{batch_id}/differences/export")
def export_difference_list(
    batch_id: int,
    status: str | None = Query(default=None),
) -> StreamingResponse:
    """下载差额清单；带 status=可报账 时即为港代提交结算用的可报账差额单。"""
    rows, error = recon_service.difference_rows(batch_id, status=status)
    if error:
        raise HTTPException(status_code=404, detail=error)
    output = io.StringIO()
    output.write("﻿")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(DIFF_HEADER)
    writer.writerows(rows)
    suffix = "reportable" if status else "all"
    return StreamingResponse(
        iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="fuel_recon_diff_{batch_id}_{suffix}.csv"'
        },
    )


@router.post("/lines/{line_id}/actions")
def run_recon_line_action(line_id: int, payload: ReconLineActionPayload) -> dict[str, Any]:
    """行级动作：报账过账 / 退回费率 / 更正续办。"""
    corrections = {
        key: value
        for key, value in {
            "数量": payload.quantity,
            "单位": payload.unit,
            "供应商单价": payload.unit_price,
        }.items()
        if value is not None
    }
    line, message = recon_service.line_action(line_id, payload.action.strip(), corrections)
    return {"ok": line is not None, "message": message, "line": line}


@router.get("/postings")
def list_postings() -> dict[str, Any]:
    """全部已提交的过账请求。"""
    return {"items": recon_service.list_postings()}
