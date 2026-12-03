"""人工复核领域服务：复核确认后最终类别回写关联预测，纠错触发标注更新。

交换材料包产生的“凭单领取任务”复核记录带交换关联字段；对它执行“确认复核”
等价于接收工作台联网交回离线决定，业务规则（身份一致、领取核对、已有生效结果
不得被旧包改写）统一由 app.services.exchange 裁决。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class ReviewService(BaseModuleService):
    MODULE = "review"
    ENTITY = "人工复核"
    OPERATION_TERM = "确认复核"
    LIST_FIELDS = ["预测编号", "复核人员", "复核意见", "最终类别", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["预测编号", "复核人员", "复核意见"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认复核": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def find_prediction(self, pred_id: str) -> dict[str, Any] | None:
        """按预测记录 id、预测登记编号或案例编号查找关联预测。"""
        text = str(pred_id or "").strip()
        if not text:
            return None
        rows = store.rows("prediction")
        if text.isdigit():
            row = next((r for r in rows if int(r.get("id", -1)) == int(text)), None)
            if row is not None:
                return row
        row = next((r for r in rows if str(r.get("登记编号", "")).strip() == text), None)
        if row is not None:
            return row
        # 兼容既有约定：复核.预测编号 存的是预测所属案例编号时，取该案例第一笔预测。
        return next((row for row in rows if str(row.get("案例编号", "")) == text), None)

    def run_action(self, entry_id: int, action: str):
        # 交换凭单领取任务的确认 = 接收工作台交回离线决定，交给交换领域裁决，
        # 避免在普通复核事务里绕过冲突/身份校验直接改状态。
        if action == "确认复核":
            entry = store.find(self.MODULE, entry_id)
            if entry is not None and entry.get("交换凭单编号"):
                return self._confirm_exchange_task(entry)
        return super().run_action(entry_id, action)

    def _confirm_exchange_task(self, entry: dict[str, Any]):
        from app.services.exchange import ExchangeRuleError, exchange_service

        voucher_code = str(entry.get("交换凭单编号") or "")
        workbench_id = str(entry.get("领取工作台") or entry.get("复核人员") or "")
        final_category = str(entry.get("最终类别") or "").strip() or None
        opinion = str(entry.get("复核意见") or "").strip() or None
        try:
            result = exchange_service.return_decision(
                voucher_code,
                workbench_id=workbench_id,
                decision="更正" if final_category else "维持",
                final_category=final_category,
                opinion=opinion,
                review_entry_id=int(entry["id"]),
            )
        except ExchangeRuleError as exc:
            return None, exc.message, exc.code
        return entry, result.get("message") or "交换凭单离线决定已办结", "EXCHANGE_DECISION_ACCEPTED"

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if target == "已确认":
            pred = self.find_prediction(str(entry.get("预测编号", "")))
            if pred is None:
                return None, f"未找到预测编号 {entry.get('预测编号')} 的关联预测"
            pred["status"] = "已确认"
            pred["pending"] = False
            final_category = str(entry.get("最终类别", "") or "").strip()
            if final_category:
                # 复核确认后最终类别回写关联预测（同一写事务内，提交时持久化）。
                pred["预测类别"] = final_category
        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"
