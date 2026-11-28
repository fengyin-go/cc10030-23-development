"""燃料油账对账领域服务：接收供应商油账文件，按票对账、差额报账与过账。

业务链路：
- 港口代理按票导入供应商油账文件（CSV），系统逐行对照费率核算模块的
  已审定费率单计算差额，形成差额清单；
- 差额 = (供应商单价 - 核准单价) × 数量，已核准数值一律按实际单位核对；
- 费率未审定、单位待换算或费率冲突的行保持「待核」，仍可辨认；
- 可报账行关联原油单（燃料记录）提交过账请求后变为「已报账」，
  原油单随之提交结算；
- 同一油账（供应商+票号）重复上传不会二次形成差额。
"""
from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Any

from app.services.cross_module import approved_fuel_tariff
from app.services.fuel_log import FuelLogService
from app.services.tariff import TariffService
from app.store import store

BATCH_TABLE = "_fuel_recon_batch"
LINE_TABLE = "_fuel_recon_line"
POSTING_TABLE = "_fuel_posting"

STATUS_PENDING = "待核"        # 费率未审定 / 单位待换算 / 费率冲突
STATUS_REPORTABLE = "可报账"   # 已按已审定费率算出差额
STATUS_RETURNED = "费率退回"   # 费率已退回修订，待更正后续办
STATUS_SETTLED = "已报账"      # 已关联原油单提交过账请求

LINE_ACTIONS = ("报账过账", "退回费率", "更正续办")

# 供应商油账文件（CSV）需要的列
FILE_COLUMNS = ["行号", "燃料类型", "数量", "单位", "供应商单价", "燃料记录编号"]

DIFF_HEADER = [
    "票号", "行号", "燃料类型", "数量", "单位", "供应商单价",
    "核准单价", "差额", "状态", "待核原因", "燃料记录编号",
]


def _next_id(table: str) -> int:
    return max((int(row.get("id", 0)) for row in store.rows(table)), default=0) + 1


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class FuelReconService:
    """供应商油账按票对账：导入、差额、报账过账、费率退回与更正续办。"""

    # ---------- 导入 ----------

    def import_file(
        self,
        ticket: str,
        supplier: str,
        content: str,
        filename: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        ticket = str(ticket or "").strip()
        supplier = str(supplier or "").strip()
        if not ticket or not supplier:
            return None, "票号与供应商不能为空"

        # 幂等：同一油账重复上传不二次形成差额
        for batch in store.rows(BATCH_TABLE):
            if batch.get("票号") == ticket and batch.get("供应商") == supplier:
                return self.get_batch(int(batch["id"])), (
                    f"油账 {ticket}（{supplier}）已导入，重复上传未二次形成差额"
                )

        rows, error = self._parse_file(content)
        if error:
            return None, error

        batch = {
            "id": _next_id(BATCH_TABLE),
            "票号": ticket,
            "供应商": supplier,
            "文件名": filename or f"{ticket}.csv",
            "导入时间": _now(),
            "状态": "待对账",
        }
        store.rows(BATCH_TABLE).append(batch)

        for parsed in rows:
            line = {
                "id": _next_id(LINE_TABLE),
                "batch_id": batch["id"],
                "票号": ticket,
                **parsed,
                "核准单价": "",
                "差额": "",
                "状态": STATUS_PENDING,
                "待核原因": "",
            }
            store.rows(LINE_TABLE).append(line)
            self._evaluate(line)

        self._refresh_batch_status(batch)
        reportable = sum(1 for line in self._lines_of(batch["id"]) if line["状态"] == STATUS_REPORTABLE)
        pending = sum(1 for line in self._lines_of(batch["id"]) if line["状态"] == STATUS_PENDING)
        return self.get_batch(batch["id"]), (
            f"油账 {ticket} 已导入 {len(rows)} 行：可报账 {reportable} 行，待核 {pending} 行"
        )

    def _parse_file(self, content: str) -> tuple[list[dict[str, Any]], str]:
        text = str(content or "").lstrip("﻿")
        if not text.strip():
            return [], "油账文件内容为空"
        reader = csv.reader(io.StringIO(text))
        try:
            header = [cell.strip() for cell in next(reader)]
        except StopIteration:
            return [], "油账文件内容为空"
        missing = [col for col in FILE_COLUMNS if col not in header]
        if missing:
            return [], f"油账文件缺少列：{'、'.join(missing)}（需要：{'、'.join(FILE_COLUMNS)}）"
        index = {col: header.index(col) for col in FILE_COLUMNS}

        parsed: list[dict[str, Any]] = []
        for row_no, raw in enumerate(reader, start=2):
            if not raw or not any(cell.strip() for cell in raw):
                continue

            def cell(col: str) -> str:
                pos = index[col]
                return raw[pos].strip() if pos < len(raw) else ""

            label = cell("行号") or chr(ord("A") + len(parsed))
            fuel_type = cell("燃料类型")
            if not fuel_type:
                return [], f"第 {row_no} 行燃料类型为空"
            try:
                quantity = float(cell("数量"))
                if quantity <= 0:
                    raise ValueError
            except ValueError:
                return [], f"第 {row_no} 行（{label}）数量「{cell('数量')}」不是正数"
            unit = cell("单位")
            if not unit:
                return [], f"第 {row_no} 行（{label}）单位为空"
            try:
                unit_price = float(cell("供应商单价"))
                if unit_price < 0:
                    raise ValueError
            except ValueError:
                return [], f"第 {row_no} 行（{label}）供应商单价「{cell('供应商单价')}」不是有效数值"
            fuel_log_ref = cell("燃料记录编号")
            if not fuel_log_ref.isdigit() or store.find("fuel_log", int(fuel_log_ref)) is None:
                return [], f"第 {row_no} 行（{label}）关联的原油单（燃料记录 {fuel_log_ref or '空'}）不存在"

            parsed.append({
                "行号": label,
                "燃料类型": fuel_type,
                "数量": quantity,
                "单位": unit,
                "供应商单价": unit_price,
                "燃料记录编号": int(fuel_log_ref),
            })
        if not parsed:
            return [], "油账文件没有可导入的数据行"
        return parsed, ""

    # ---------- 对账 ----------

    def _evaluate(self, line: dict[str, Any]) -> None:
        """按费率核算模块的已审定费率重算单行差额。"""
        tariff, reason = approved_fuel_tariff(line["燃料类型"])
        if tariff is None:
            line["状态"] = STATUS_PENDING
            line["待核原因"] = reason
            line["核准单价"] = ""
            line["差额"] = ""
            return
        tariff_unit = str(tariff.get("计费单位", "")).strip()
        if tariff_unit != str(line["单位"]).strip():
            # 已核准的数值必须按实际单位录入：单位不一致时保持待核
            line["状态"] = STATUS_PENDING
            line["待核原因"] = (
                f"单位待换算：油账按{line['单位']}填报，核准费率按{tariff_unit}录入"
            )
            line["核准单价"] = ""
            line["差额"] = ""
            return
        try:
            rate = float(str(tariff.get("标准费率", "")).strip())
        except ValueError:
            line["状态"] = STATUS_PENDING
            line["待核原因"] = "已审定费率单的标准费率不是有效数值，需退回修订"
            line["核准单价"] = ""
            line["差额"] = ""
            return
        line["核准单价"] = rate
        line["差额"] = round((float(line["供应商单价"]) - rate) * float(line["数量"]), 2)
        line["状态"] = STATUS_REPORTABLE
        line["待核原因"] = ""

    def _lines_of(self, batch_id: int) -> list[dict[str, Any]]:
        return [
            line for line in store.rows(LINE_TABLE)
            if int(line.get("batch_id", 0)) == int(batch_id)
        ]

    def _refresh_batch_status(self, batch: dict[str, Any]) -> None:
        lines = self._lines_of(batch["id"])
        if lines and all(line["状态"] == STATUS_SETTLED for line in lines):
            batch["状态"] = "已完结"
        elif any(line["状态"] in (STATUS_PENDING, STATUS_RETURNED) for line in lines):
            batch["状态"] = "部分待核"
        else:
            batch["状态"] = "可对账"

    # ---------- 查询 ----------

    def list_batches(self) -> list[dict[str, Any]]:
        return [self._batch_view(batch) for batch in store.rows(BATCH_TABLE)]

    def get_batch(self, batch_id: int) -> dict[str, Any] | None:
        batch = store.find(BATCH_TABLE, batch_id)
        return self._batch_view(batch) if batch else None

    def _batch_view(self, batch: dict[str, Any]) -> dict[str, Any]:
        view = dict(batch)
        view["lines"] = [dict(line) for line in self._lines_of(batch["id"])]
        view["postings"] = [
            dict(posting) for posting in store.rows(POSTING_TABLE)
            if posting.get("票号") == batch.get("票号")
        ]
        return view

    def list_postings(self) -> list[dict[str, Any]]:
        return [dict(row) for row in store.rows(POSTING_TABLE)]

    def difference_rows(
        self, batch_id: int, status: str | None = None
    ) -> tuple[list[list[Any]], str]:
        batch = store.find(BATCH_TABLE, batch_id)
        if batch is None:
            return [], f"油账批次 {batch_id} 不存在"
        lines = self._lines_of(batch_id)
        if status:
            lines = [line for line in lines if line["状态"] == status]
        rows = [
            [line.get(col, "") for col in DIFF_HEADER]
            for line in sorted(lines, key=lambda item: int(item["id"]))
        ]
        return rows, ""

    # ---------- 行动作 ----------

    def line_action(
        self,
        line_id: int,
        action: str,
        corrections: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        line = store.find(LINE_TABLE, line_id)
        if line is None:
            return None, f"对账行 {line_id} 不存在"
        if action == "报账过账":
            return self._settle(line)
        if action == "退回费率":
            return self._return_rate(line)
        if action == "更正续办":
            return self._correct_and_reevaluate(line, corrections or {})
        return None, f"动作「{action}」不属于油账对账可执行范围（可选：{'、'.join(LINE_ACTIONS)}）"

    def _settle(self, line: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        if line["状态"] == STATUS_SETTLED:
            return dict(line), f"第{line['行号']}行差额已报账，过账请求已存在，未重复提交"
        if line["状态"] != STATUS_REPORTABLE:
            return None, (
                f"第{line['行号']}行（{line['燃料类型']}）待核未消，不能过账："
                f"{line['待核原因'] or '尚未完成对账'}"
            )
        # 燃料结算须关联原油单
        fuel_log = store.find("fuel_log", int(line["燃料记录编号"]))
        if fuel_log is None:
            return None, f"燃料结算须关联原油单：燃料记录 {line['燃料记录编号']} 不存在"

        posting = {
            "id": _next_id(POSTING_TABLE),
            "票号": line["票号"],
            "行号": line["行号"],
            "燃料记录编号": line["燃料记录编号"],
            "差额": line["差额"],
            "状态": "已提交",
            "提交时间": _now(),
        }
        store.rows(POSTING_TABLE).append(posting)

        if fuel_log.get("status") != "已结算":
            FuelLogService().run_action(int(fuel_log["id"]), "提交结算")

        line["状态"] = STATUS_SETTLED
        batch = store.find(BATCH_TABLE, int(line["batch_id"]))
        if batch:
            self._refresh_batch_status(batch)
        return dict(line), (
            f"第{line['行号']}行差额 {line['差额']} 元已报账，"
            f"过账请求 {posting['id']} 已提交（关联原油单 {line['燃料记录编号']}）"
        )

    def _return_rate(self, line: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        if line["状态"] == STATUS_SETTLED:
            return None, f"第{line['行号']}行已报账，不能退回费率"
        if line["状态"] == STATUS_REPORTABLE:
            return None, f"第{line['行号']}行费率已审定且差额可报账，无需退回"
        if line["状态"] == STATUS_RETURNED:
            return dict(line), f"第{line['行号']}行费率已退回，待更正后续办"

        line["状态"] = STATUS_RETURNED
        # 同步把费率核算模块中待审定的费率单退回修订，便于更正后重新审定
        returned = 0
        tariff_service = TariffService()
        for tariff in store.rows("tariff"):
            if (
                str(tariff.get("服务项目", "")).strip() == line["燃料类型"]
                and tariff.get("status") == "待审定"
            ):
                tariff_service.run_action(int(tariff["id"]), "退回修订")
                returned += 1
        batch = store.find(BATCH_TABLE, int(line["batch_id"]))
        if batch:
            self._refresh_batch_status(batch)
        note = f"，{returned} 张费率单已退回修订" if returned else ""
        return dict(line), f"第{line['行号']}行（{line['燃料类型']}）费率已退回{note}，待更正后续办"

    def _correct_and_reevaluate(
        self, line: dict[str, Any], corrections: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str]:
        if line["状态"] == STATUS_SETTLED:
            return None, f"第{line['行号']}行已报账，无需更正"
        if line["状态"] == STATUS_REPORTABLE:
            return dict(line), f"第{line['行号']}行已可报账，差额 {line['差额']} 元"

        # 补录迟到的单位换算等更正数值；已核准数值必须按实际单位录入
        applied: list[str] = []
        if corrections.get("数量") is not None:
            try:
                quantity = float(corrections["数量"])
                if quantity <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                return None, "更正的数量必须是正数"
            line["数量"] = quantity
            applied.append("数量")
        if corrections.get("单位") is not None:
            unit = str(corrections["单位"]).strip()
            if not unit:
                return None, "更正的单位不能为空"
            line["单位"] = unit
            applied.append("单位")
        if corrections.get("供应商单价") is not None:
            try:
                unit_price = float(corrections["供应商单价"])
                if unit_price < 0:
                    raise ValueError
            except (TypeError, ValueError):
                return None, "更正的供应商单价必须是非负数值"
            line["供应商单价"] = unit_price
            applied.append("供应商单价")

        self._evaluate(line)
        batch = store.find(BATCH_TABLE, int(line["batch_id"]))
        if batch:
            self._refresh_batch_status(batch)

        prefix = f"已更正{'、'.join(applied)}，" if applied else ""
        if line["状态"] == STATUS_REPORTABLE:
            return dict(line), (
                f"{prefix}已沿原油账 {line['票号']} 继续办理：第{line['行号']}行"
                f"差额 {line['差额']} 元，可报账"
            )
        return dict(line), f"{prefix}第{line['行号']}行仍待核：{line['待核原因']}"


recon_service = FuelReconService()
