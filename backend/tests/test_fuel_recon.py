"""燃料油账对账测试：按票导入、差额报账、费率退回更正、幂等与待核辨认。

场景对应供应商油账 OIL-2026-0001：柴油 A 每吨多报 2 元（费率已审定），
低硫油 B 单位换算迟到且适用费率仍在重新审定。
"""
from __future__ import annotations

import uuid

from app.services.fuel_log import FuelLogService
from app.services.fuel_recon import (
    LINE_TABLE,
    POSTING_TABLE,
    FuelReconService,
)
from app.services.tariff import TariffService
from app.store import store

SUPPLIER = "远洋燃料供应公司"


def _ticket() -> str:
    return f"OIL-TEST-{uuid.uuid4().hex[:8].upper()}"


def _make_fuel_log(fuel_type: str, qty: float, price: float) -> int:
    """登记一条已核验的燃料记录作为原油单。"""
    svc = FuelLogService()
    entry, missing = svc.create_entry({
        "船舶编号": f"FUEL-{uuid.uuid4().hex[:6]}",
        "加油港口": "新加坡港",
        "燃料类型": fuel_type,
        "加油数量": qty,
        "单价": price,
    })
    assert entry is not None, f"原油单登记失败: {missing}"
    svc.run_action(entry["id"], "核验燃料")
    return int(entry["id"])


def _make_tariff(fuel_type: str, rate: str, unit: str = "吨", approve: bool = True) -> int:
    svc = TariffService()
    entry, missing = svc.create_entry({
        "服务项目": fuel_type,
        "计费单位": unit,
        "标准费率": rate,
    })
    assert entry is not None, f"费率单登记失败: {missing}"
    if approve:
        svc.run_action(entry["id"], "审定费率")
    return int(entry["id"])


def _csv(rows: list[str]) -> str:
    return "行号,燃料类型,数量,单位,供应商单价,燃料记录编号\n" + "\n".join(rows) + "\n"


def _lines(batch: dict) -> dict[str, dict]:
    return {line["行号"]: line for line in batch["lines"]}


def _approved_type(rate: str = "5000", unit: str = "吨") -> str:
    """登记一个唯一燃料类型及其已审定费率，避免测试间互相污染。"""
    fuel_type = f"柴油{uuid.uuid4().hex[:4]}"
    _make_tariff(fuel_type, rate, unit=unit)
    return fuel_type


def _pending_type() -> str:
    """登记一个唯一燃料类型，适用费率仍在审定（对应低硫油 B 的情形）。"""
    fuel_type = f"低硫油{uuid.uuid4().hex[:4]}"
    _make_tariff(fuel_type, "待定", approve=False)
    return fuel_type


class TestImportByTicket:
    """按票导入：A 行可报账、B 行因费率未审定保持待核。"""

    def test_import_ab_rows(self):
        type_a = _approved_type("5000")  # A 已找到确切费率
        type_b = _pending_type()         # B 适用费率重新审定中
        log_a = _make_fuel_log(type_a, 2, 5002)
        log_b = _make_fuel_log(type_b, 10, 720)
        svc = FuelReconService()
        batch, msg = svc.import_file(
            _ticket(), SUPPLIER,
            _csv([
                f"A,{type_a},2,吨,5002,{log_a}",
                f"B,{type_b},10,桶,720,{log_b}",
            ]),
        )
        assert batch is not None, msg
        lines = _lines(batch)
        # A：每吨多报 2 元 × 2 吨 = 4 元差额，可单独报账
        assert lines["A"]["状态"] == "可报账"
        assert lines["A"]["差额"] == 4
        assert lines["A"]["核准单价"] == 5000
        # B：低硫油费率重新审定中，保持待核且可辨认
        assert lines["B"]["状态"] == "待核"
        assert "尚未审定" in lines["B"]["待核原因"]
        assert batch["状态"] == "部分待核"

    def test_seed_demo_ticket_ready(self):
        """种子数据开箱即用：柴油费率已审定、低硫油费率待审定。"""
        svc = FuelReconService()
        batch, msg = svc.import_file(
            _ticket(), SUPPLIER,
            _csv(["A,柴油,2,吨,5002,4", "B,低硫油,10,桶,720,5"]),
        )
        assert batch is not None, msg
        lines = _lines(batch)
        assert lines["A"]["差额"] == 4
        assert lines["B"]["状态"] == "待核"

    def test_duplicate_upload_no_double_difference(self):
        """同一油账重复上传不应二次形成差额。"""
        type_a = _approved_type("5000")
        log_a = _make_fuel_log(type_a, 2, 5002)
        ticket = _ticket()
        svc = FuelReconService()
        content = _csv([f"A,{type_a},2,吨,5002,{log_a}"])
        first, _ = svc.import_file(ticket, SUPPLIER, content)
        assert first is not None
        again, msg = svc.import_file(ticket, SUPPLIER, content)
        assert again is not None
        assert again["id"] == first["id"]
        assert "重复" in msg or "已导入" in msg
        assert len(again["lines"]) == 1
        assert sum(1 for row in store.rows(LINE_TABLE) if row["票号"] == ticket) == 1

    def test_import_rejects_unknown_fuel_log(self):
        svc = FuelReconService()
        batch, msg = svc.import_file(
            _ticket(), SUPPLIER, _csv(["A,柴油,2,吨,5002,999999"]),
        )
        assert batch is None
        assert "原油单" in msg


class TestSettleReportableLine:
    """港代核对 A 可单独取得 4 元差额并提交过账。"""

    def test_settle_a_posts_and_settles_fuel_log(self):
        type_a = _approved_type("5000")
        type_b = _pending_type()
        log_a = _make_fuel_log(type_a, 2, 5002)
        log_b = _make_fuel_log(type_b, 10, 720)
        ticket = _ticket()
        svc = FuelReconService()
        batch, _ = svc.import_file(
            ticket, SUPPLIER,
            _csv([f"A,{type_a},2,吨,5002,{log_a}", f"B,{type_b},10,桶,720,{log_b}"]),
        )
        lines = _lines(batch)

        # B 费率未审定，不能过账
        line, msg = svc.line_action(lines["B"]["id"], "报账过账")
        assert line is None
        assert "不能过账" in msg

        # A 单独报账：差额 4 元，关联原油单提交过账请求
        line, msg = svc.line_action(lines["A"]["id"], "报账过账")
        assert line is not None, msg
        assert line["状态"] == "已报账"
        assert line["差额"] == 4
        postings = [p for p in store.rows(POSTING_TABLE) if p["票号"] == ticket]
        assert len(postings) == 1
        assert postings[0]["差额"] == 4
        assert postings[0]["燃料记录编号"] == log_a
        assert postings[0]["状态"] == "已提交"
        # 原油单随之提交结算
        assert store.find("fuel_log", log_a)["status"] == "已结算"
        # B 未受影响，仍待核
        assert store.find(LINE_TABLE, lines["B"]["id"])["状态"] == "待核"

        # 重复报账幂等：不重复提交过账请求
        line2, msg2 = svc.line_action(lines["A"]["id"], "报账过账")
        assert line2 is not None
        assert "未重复" in msg2
        assert len([p for p in store.rows(POSTING_TABLE) if p["票号"] == ticket]) == 1


class TestReturnAndCorrectRate:
    """B 费率退回 → 更正后续办 → 沿原油账继续办理至过账。"""

    def test_full_b_lifecycle(self):
        fuel_type = f"低硫油{uuid.uuid4().hex[:4]}"
        tariff_id = _make_tariff(fuel_type, "待定", approve=False)
        log_b = _make_fuel_log(fuel_type, 10, 720)
        ticket = _ticket()
        svc = FuelReconService()
        batch, _ = svc.import_file(
            ticket, SUPPLIER, _csv([f"B,{fuel_type},10,桶,720,{log_b}"]),
        )
        line_b = _lines(batch)["B"]
        assert line_b["状态"] == "待核"

        # 退回费率：行转为费率退回，待审定费率单同步退回修订
        line, msg = svc.line_action(line_b["id"], "退回费率")
        assert line is not None, msg
        assert line["状态"] == "费率退回"
        assert store.find("tariff", tariff_id)["status"] == "草稿"

        # 更正费率（按实际单位录入核准值）并重新审定
        tariff = store.find("tariff", tariff_id)
        tariff["标准费率"] = "4750"
        tariff["计费单位"] = "吨"
        TariffService().run_action(tariff_id, "审定费率")
        assert store.find("tariff", tariff_id)["status"] == "已审定"

        # 单位换算迟到后补录：10 桶 → 1.5 吨，供应商单价折算 4800 元/吨
        line, msg = svc.line_action(
            line_b["id"], "更正续办",
            {"数量": 1.5, "单位": "吨", "供应商单价": 4800},
        )
        assert line is not None, msg
        assert line["状态"] == "可报账"
        assert line["差额"] == 75.0  # (4800 - 4750) × 1.5
        assert "继续办理" in msg

        # 审定后即可过账
        line, msg = svc.line_action(line_b["id"], "报账过账")
        assert line is not None, msg
        assert line["状态"] == "已报账"
        postings = [p for p in store.rows(POSTING_TABLE) if p["票号"] == ticket]
        assert len(postings) == 1 and postings[0]["差额"] == 75.0
        batch = svc.get_batch(batch["id"])
        assert batch["状态"] == "已完结"

    def test_unapproved_rate_never_posts(self):
        """尚未审定的低硫油费率不能用于 B 过账（退回后仍未审定时亦然）。"""
        fuel_type = f"低硫油{uuid.uuid4().hex[:4]}"
        _make_tariff(fuel_type, "待定", approve=False)
        log_b = _make_fuel_log(fuel_type, 10, 720)
        svc = FuelReconService()
        batch, _ = svc.import_file(
            _ticket(), SUPPLIER, _csv([f"B,{fuel_type},10,桶,720,{log_b}"]),
        )
        line_b = _lines(batch)["B"]
        svc.line_action(line_b["id"], "退回费率")
        # 费率退回后仍未审定：更正续办保持待核，报账过账被拒绝
        line, msg = svc.line_action(line_b["id"], "更正续办", {"单位": "吨"})
        assert line is not None
        assert line["状态"] == "待核"
        line, msg = svc.line_action(line_b["id"], "报账过账")
        assert line is None
        assert "不能过账" in msg


class TestPendingIdentification:
    """费率冲突与单位不符时，待核账目仍可辨认。"""

    def test_rate_conflict_marks_pending(self):
        fuel_type = f"柴油{uuid.uuid4().hex[:4]}"
        _make_tariff(fuel_type, "5000")
        _make_tariff(fuel_type, "5010")  # 第二张已审定费率 → 冲突
        log_a = _make_fuel_log(fuel_type, 2, 5002)
        svc = FuelReconService()
        batch, _ = svc.import_file(
            _ticket(), SUPPLIER, _csv([f"A,{fuel_type},2,吨,5002,{log_a}"]),
        )
        line = _lines(batch)["A"]
        assert line["状态"] == "待核"
        assert "费率冲突" in line["待核原因"]
        assert batch["状态"] == "部分待核"

    def test_unit_mismatch_marks_pending(self):
        """已核准数值按实际单位（吨）录入，油账按桶填报时保持待核。"""
        fuel_type = f"柴油{uuid.uuid4().hex[:4]}"
        _make_tariff(fuel_type, "5000", unit="吨")
        log_a = _make_fuel_log(fuel_type, 10, 720)
        svc = FuelReconService()
        batch, _ = svc.import_file(
            _ticket(), SUPPLIER, _csv([f"A,{fuel_type},10,桶,720,{log_a}"]),
        )
        line = _lines(batch)["A"]
        assert line["状态"] == "待核"
        assert "单位" in line["待核原因"]


class TestDifferenceList:
    """差额清单：全部行与可报账差额单两种口径。"""

    def test_difference_rows_and_reportable_subset(self):
        type_a = _approved_type("5000")
        type_b = _pending_type()
        log_a = _make_fuel_log(type_a, 2, 5002)
        log_b = _make_fuel_log(type_b, 10, 720)
        svc = FuelReconService()
        batch, _ = svc.import_file(
            _ticket(), SUPPLIER,
            _csv([f"A,{type_a},2,吨,5002,{log_a}", f"B,{type_b},10,桶,720,{log_b}"]),
        )
        rows, err = svc.difference_rows(batch["id"])
        assert err == ""
        assert len(rows) == 2
        reportable, _ = svc.difference_rows(batch["id"], status="可报账")
        assert len(reportable) == 1
        # 列序：票号,行号,燃料类型,数量,单位,供应商单价,核准单价,差额,...
        assert reportable[0][1] == "A"
        assert reportable[0][7] == 4
