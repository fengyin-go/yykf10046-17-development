"""导出报告领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

除通用状态流转外，导出报告记录可执行「导出交换材料包」：当记录的附注/包含类别/
报告名称中带有预测编号（如 PRED-S11-A1）或记录 id 时，转由复核交换领域服务
为该选定预测打包材料；预测行上的同名动作走 prediction 服务的专用入口。
"""
from __future__ import annotations

import re
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class ExportService(BaseModuleService):
    MODULE = "export"
    ENTITY = "导出报告"
    OPERATION_TERM = "确认导出"
    ACTION_HOLD = None
    LIST_FIELDS = ["报告名称", "时间范围", "包含类别", "导出格式", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["报告名称", "时间范围", "包含类别"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认导出": "已确认", "提交确认": "待确认", "撤回记录": "已撤回",
                     "导出交换材料包": None}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str):
        if action == "导出交换材料包":
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档", "EXPORT_NOT_FOUND"
            ref = self._prediction_ref_from_entry(entry)
            if ref is None:
                return None, (
                    "该导出报告未关联选定预测：请在「预测结果」行执行「导出交换材料包」，"
                    "或在「复核交换台」选择一笔预测后导出"
                ), "PREDICTION_REQUIRED"
            from app.services.exchange import ExchangeRuleError, exchange_service

            try:
                result = exchange_service.create_package(
                    prediction_ref=ref,
                    operator=str(entry.get("负责人") or "导出专员"),
                )
            except ExchangeRuleError as exc:
                return None, exc.message, exc.code
            voucher = result.get("voucher") or {}
            entry["交换材料包"] = {
                "材料包编号": result["package_id"],
                "凭单编号": voucher.get("voucher_code"),
                "是否原包复用": bool(result.get("reused")),
            }
            message = result.get("reuse_reason") or (
                f"已为关联预测 {result.get('prediction_code')} 导出复核交换材料包 {result['package_id']}，"
                f"凭单 {voucher.get('voucher_code')}"
            )
            return entry, message, "EXCHANGE_PACKAGE_CREATED"
        return super().run_action(entry_id, action)

    @staticmethod
    def _prediction_ref_from_entry(entry: dict[str, Any]) -> Any:
        """从导出记录的文本字段里识别预测编号（PRED-...）或纯数字预测记录 id。"""
        for field in ("附注", "包含类别", "报告名称", "登记编号"):
            value = str(entry.get(field) or "").strip()
            if not value:
                continue
            match = re.search(r"PRED-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", value)
            if match:
                return match.group(0)
            if value.isdigit():
                return int(value)
        return None
