"""预测结果领域服务：低置信度自动标记需要人工复核，关联模型版本和分类树。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class PredictionService(BaseModuleService):
    MODULE = "prediction"
    ENTITY = "预测结果"
    OPERATION_TERM = "确认预测"
    LIST_FIELDS = ["案例编号", "预测类别", "置信度", "模型版本", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["案例编号", "预测类别", "置信度"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认预测": "已确认", "提交确认": "待确认", "撤回记录": "已撤回",
                     "导出交换材料包": None}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str):
        """“导出交换材料包”是选定一笔预测后的跨域操作，交给交换领域服务完成。

        在通用写事务之外执行，避免交换表写入与模块事务的写锁互相等待；
        重复/中断导出由交换服务按幂等键与原包规则回到原始材料包。
        """
        if action == "导出交换材料包":
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档", "PREDICTION_NOT_FOUND"
            from app.services.exchange import ExchangeRuleError, exchange_service

            try:
                result = exchange_service.create_package(
                    prediction_ref=entry_id,
                    operator=str(entry.get("负责人") or "导出专员"),
                )
            except ExchangeRuleError as exc:
                return None, exc.message, exc.code
            voucher = result.get("voucher") or {}
            entry["交换材料包"] = {
                "材料包编号": result["package_id"],
                "凭单编号": voucher.get("voucher_code"),
                "是否原包复用": bool(result.get("reused")),
                "复用说明": result.get("reuse_reason"),
                "材料下载": f"/api/exchange/packages/{result['package_id']}/material",
            }
            message = result.get("reuse_reason") or (
                f"已为预测 {entry.get('登记编号')} 导出复核交换材料包 {result['package_id']}，"
                f"内含模型类别、原文依据与归因交换凭单 {voucher.get('voucher_code')}"
            )
            return entry, message, "EXCHANGE_PACKAGE_CREATED"
        return super().run_action(entry_id, action)

    def _check_confidence_threshold(self, confidence: float) -> bool:
        """检查置信度是否低于阈值，低于阈值需要人工复核。"""
        rules = store.rows("confidence")
        for rule in rules:
            if rule.get("status") == "已确认":
                threshold = float(rule.get("最低阈值", 50))
                if confidence < threshold:
                    return True
        return False

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if action == "导出交换材料包":
            return None, "导出交换材料包请通过预测行的专用操作或 /api/exchange/packages 调用"
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if target == "已确认":
            conf = float(entry.get("置信度", 100))
            if self._check_confidence_threshold(conf):
                entry["abnormal"] = True
        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        return entry, f"{self.ENTITY}已{action}"
