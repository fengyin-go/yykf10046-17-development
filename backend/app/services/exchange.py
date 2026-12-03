"""复核交换材料包领域服务。

把“选定一笔预测 → 冻结模型类别/原文依据/解释/归因交换凭单 → 打包成不可变材料文件
→ 接收工作台领取凭单取得办理资格 → 联网交回离线决定”这条链路的业务规则集中在此：

* 材料包导出即冻结，重复下载/重取都回到同一份原始材料（哈希可校验）；
* 凭单与材料包指定的那一次预测身份绑定，同案另一预测使用会指出身份不一致；
* 领取记录与办理资格独立留存，迟到的离线决定必须核对“真正被领取的材料”；
* 同案已有生效复核时，旧包迟到交回只登记为冲突回执，绝不改写首份生效结果。
"""
from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime
from typing import Any

from app.services.exchange_store import ExchangeStore, exchange_store
from app.store import store


MATERIAL_FORMAT = "case-attribution-exchange-material/v1"

# 凭单/包/记录状态
PKG_STATUS_ISSUED = "已发出"
VOUCHER_ISSUED = "已签发"
VOUCHER_CLAIMED = "已领取"
VOUCHER_RETURNED = "已交回"
VOUCHER_SETTLED = "已办结"
VOUCHER_REJECTED = "已冲突拒收"

DECISION_ACCEPTED = "已办结"
DECISION_REJECTED = "冲突拒收"


class ExchangeRuleError(Exception):
    """业务规则不满足：路由层统一转成 {ok:false, code, message}（HTTP 200，与动作接口约定一致）。"""

    def __init__(self, code: str, message: str, extra: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra or {}


class ExchangeNotFoundError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def date_code() -> str:
    return datetime.now().strftime("%Y%m%d")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_hash(core: dict[str, Any]) -> str:
    raw = json.dumps(core, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256_text(raw)


def next_review_id() -> int:
    rows = store.rows("review")
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


class ExchangeService:
    def __init__(self, repo: ExchangeStore | None = None) -> None:
        self.repo = repo or exchange_store

    # ------------------------------------------------------------------
    # 预测 / 案例 / 模型 / 类别解析
    # ------------------------------------------------------------------

    def resolve_prediction(self, ref: Any) -> dict[str, Any]:
        """按记录 id、预测登记编号（PRED-...）或案例编号定位预测。"""
        if ref is None or str(ref).strip() == "":
            raise ExchangeRuleError("PREDICTION_REQUIRED", "请指定要导出交换材料包的那一笔预测（prediction_id）")
        rows = store.rows("prediction")
        text = str(ref).strip()
        if isinstance(ref, int) or text.isdigit():
            row = next((r for r in rows if int(r.get("id", -1)) == int(text)), None)
            if row is not None:
                return row
        row = next((r for r in rows if str(r.get("登记编号", "")).strip() == text), None)
        if row is not None:
            return row
        case_matches = [r for r in rows if str(r.get("案例编号", "")).strip() == text]
        if len(case_matches) == 1:
            return case_matches[0]
        if len(case_matches) > 1:
            codes = [str(r.get("登记编号")) for r in case_matches]
            raise ExchangeRuleError(
                "PREDICTION_AMBIGUOUS",
                f"编号 {text} 是案例编号，对应同案多笔预测 {codes}；请用预测登记编号或记录 id 指定“那一次预测”",
            )
        row = next(
            (r for r in rows if text in str(r.get("登记编号", "")) or text == str(r.get("id", ""))),
            None,
        )
        if row is not None:
            return row
        raise ExchangeRuleError("PREDICTION_NOT_FOUND", f"未找到指定预测：{ref}")

    def _resolve_case(self, pred: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        case_code = str(pred.get("案例编号", "") or "").strip()
        cases = store.rows("case")
        case = next((c for c in cases if str(c.get("登记编号", "")).strip() == case_code), None)
        if case is None and case_code:
            case = next((c for c in cases if case_code in str(c.get("案例描述", ""))), None)
        return case, case_code

    def _resolve_model(self, pred: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        version = str(pred.get("模型版本", "") or "").strip()
        models = store.rows("model")
        model = next(
            (m for m in models
             if str(m.get("版本号", "")).strip() == version
             or str(m.get("登记编号", "")).strip() == version),
            None,
        )
        return model, version

    def _resolve_category(self, pred: dict[str, Any]) -> dict[str, Any] | None:
        category_name = str(pred.get("预测类别", "") or "").strip()
        return next(
            (c for c in store.rows("category")
             if str(c.get("类别名称", "")).strip() == category_name),
            None,
        )

    def _build_evidence(self, pred: dict[str, Any], case: dict[str, Any] | None) -> dict[str, Any]:
        text = str(pred.get("原文依据", "") or "").strip()
        source = "预测记录.原文依据（导出时随预测保留）"
        if not text and case is not None:
            text = str(case.get("案例描述", "") or "").strip()
            source = f"案例登记 {case.get('登记编号', '')}.案例描述"
        if not text:
            text = str(pred.get("附注", "") or "").strip()
            source = "预测记录.附注"
        fragments_raw = str(pred.get("依据片段", "") or "").strip()
        fragments = [item.strip() for item in fragments_raw.split(";") if item.strip()]
        if not fragments and text:
            for marker in ("已签收", "未收到", "驿站", "赔付", "充值", "到账"):
                if marker in text and marker not in fragments:
                    fragments.append(marker)
        return {
            "案例编号": (case or {}).get("登记编号") or pred.get("案例编号"),
            "原文": text,
            "依据片段": fragments,
            "原文来源": source,
        }

    def _build_explanation(
        self,
        pred: dict[str, Any],
        category_row: dict[str, Any] | None,
        evidence: dict[str, Any],
    ) -> str:
        explicit = str(pred.get("判定解释", "") or "").strip()
        if explicit:
            return explicit
        category = str(pred.get("预测类别", "") or "未分类")
        rule = str((category_row or {}).get("判定说明", "") or "").strip()
        fragments = "、".join(evidence.get("依据片段") or []) or "原文关键表述"
        confidence = pred.get("置信度", "")
        tail = f"（置信度 {confidence}）" if confidence != "" else ""
        text = f"模型 {pred.get('模型版本', '')} 依据原文中的{fragments}等依据，判定为「{category}」{tail}。"
        if rule:
            text += f"类别判定口径：{rule}"
        return text

    # ------------------------------------------------------------------
    # 导出材料包
    # ------------------------------------------------------------------

    def create_package(
        self,
        *,
        prediction_ref: Any,
        operator: str | None = None,
        idempotency_key: str | None = None,
        export_ref: str | int | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        ts = now_text()
        day = date_code()

        # 1) 同一导出请求重试：幂等键直接回到原包。
        if idempotency_key:
            cached = self.repo.get_package_by_idempotency(str(idempotency_key))
            if cached is not None:
                self.repo.add_event(
                    "PACKAGE_REFETCH", ts=ts, actor=operator,
                    package_id=cached["package_id"],
                    detail={"reason": "idempotency-key", "key": str(idempotency_key)},
                )
                return self.package_view(cached, reused=True, reuse_reason="相同幂等键的导出中断重取，返回原包")

        # 2) 定位选定预测（导出的是“一笔预测”，不是整表 CSV）。
        pred = self.resolve_prediction(prediction_ref)
        pred_code = str(pred.get("登记编号") or f"PRED-ID-{pred.get('id')}")

        # 3) 同一预测已有原包：中断/重复导出都查证并返回最早那份原始材料。
        original = self.repo.find_package_for_prediction(pred_code)
        if original is not None:
            self.repo.add_event(
                "PACKAGE_REFETCH", ts=ts, actor=operator,
                package_id=original["package_id"],
                detail={"reason": "prediction-original", "prediction_code": pred_code},
            )
            return self.package_view(
                original, reused=True,
                reuse_reason=f"预测 {pred_code} 已导出过材料包，按原包查证返回，材料内容不变",
            )

        case, case_code = self._resolve_case(pred)
        model_row, model_version = self._resolve_model(pred)
        category_row = self._resolve_category(pred)
        evidence = self._build_evidence(pred, case)
        explanation = self._build_explanation(pred, category_row, evidence)

        seq = self.repo.max_package_seq() + 1
        package_id = f"PKG-{day}-{seq:04d}"
        voucher_code = f"VCH-{day}-{seq:04d}-{secrets.token_hex(3).upper()}"
        token = secrets.token_urlsafe(24)

        core: dict[str, Any] = {
            "材料格式": MATERIAL_FORMAT,
            "材料包编号": package_id,
            "导出时间": ts,
            "导出专员": operator or "导出专员",
            "选定预测": {
                "预测记录id": pred.get("id"),
                "预测编号": pred_code,
                "案例编号": pred.get("案例编号"),
                "模型版本": model_version,
                "模型类别": str(pred.get("预测类别", "") or ""),
                "预测置信度": pred.get("置信度"),
                "预测状态": pred.get("status"),
            },
            "模型版本核对": {
                "预测引用版本": model_version,
                "模型登记编号": (model_row or {}).get("登记编号"),
                "版本号": (model_row or {}).get("版本号") or model_version,
                "训练日期": (model_row or {}).get("训练日期"),
                "训练样本数": (model_row or {}).get("训练样本数"),
                "准确率": (model_row or {}).get("准确率"),
                "生产负责人": (model_row or {}).get("负责人"),
                "模型记录存在": model_row is not None,
            },
            "类别核对": {
                "模型类别": str(pred.get("预测类别", "") or ""),
                "类别登记编号": (category_row or {}).get("登记编号"),
                "父级类别": (category_row or {}).get("父级类别"),
                "判定说明": (category_row or {}).get("判定说明"),
                "类别记录存在": category_row is not None,
            },
            "原文依据": evidence,
            "导出时解释": explanation,
            "归因交换凭单": {
                "凭单编号": voucher_code,
                "凭单令牌": token,
                "凭单类型": "归因交换办理凭单",
                "凭单状态": VOUCHER_ISSUED,
                "绑定材料包": package_id,
                "绑定预测编号": pred_code,
                "绑定案例编号": evidence.get("案例编号") or case_code,
                "可办理事项": "接收独立工作台打开材料核对后领取凭单，联网交回该指定预测的人工复核决定",
            },
        }
        content_hash = canonical_hash(core)
        envelope = dict(core)
        envelope["完整性"] = {
            "哈希算法": "sha256",
            "内容哈希": content_hash,
            "说明": "内容哈希覆盖除“完整性”外的材料核心；材料文件字节哈希见材料包记录 file_sha256。",
        }
        material_text = json.dumps(envelope, ensure_ascii=False, indent=2)
        file_hash = sha256_text(material_text)
        material_name = f"复核交换材料包-{package_id}.json"

        pkg_row = {
            "package_id": package_id,
            "idempotency_key": str(idempotency_key) if idempotency_key else None,
            "prediction_id": pred.get("id"),
            "prediction_code": pred_code,
            "case_code": evidence.get("案例编号") or case_code,
            "material": material_text,
            "file_sha256": file_hash,
            "content_sha256": content_hash,
            "material_name": material_name,
            "status": PKG_STATUS_ISSUED,
            "operator": operator or "导出专员",
            "export_ref": str(export_ref) if export_ref is not None else None,
            "note": note,
            "created_at": ts,
        }
        self.repo.insert_package(pkg_row)
        self.repo.insert_voucher({
            "voucher_code": voucher_code,
            "token": token,
            "package_id": package_id,
            "prediction_code": pred_code,
            "case_code": pkg_row["case_code"],
            "model_version": model_version,
            "category": str(pred.get("预测类别", "") or ""),
            "status": VOUCHER_ISSUED,
            "claim_id": None,
            "created_at": ts,
            "claimed_at": None,
            "settled_at": None,
        })
        self.repo.add_event(
            "PACKAGE_EXPORTED", ts=ts, actor=operator or "导出专员",
            package_id=package_id, voucher_code=voucher_code,
            detail={"prediction_code": pred_code, "case_code": pkg_row["case_code"],
                    "category": pkg_row and core["选定预测"]["模型类别"],
                    "model_version": model_version, "file_sha256": file_hash},
        )

        # 同步在“导出报告”模块留一条可查的导出记录，把材料包纳入既有导出台账。
        export_id = self._append_export_ledger(pkg_row, pred, operator, voucher_code)
        if export_id is not None and not pkg_row.get("export_ref"):
            self.repo.update_package(package_id, export_ref=str(export_id))
        return self.package_view(self.repo.get_package(package_id), reused=False)

    def _append_export_ledger(
        self, pkg: dict[str, Any], pred: dict[str, Any], operator: str | None,
        voucher_code: str | None = None,
    ) -> int | None:
        try:
            envelope = self._parse_material(pkg)
            evidence = envelope.get("原文依据") or {}
            selected = envelope.get("选定预测") or {}
            with store.edit("export"):
                rows = store.rows("export")
                export_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1
                rows.append({
                    "id": export_id,
                    "status": "已确认",
                    "pending": False,
                    "abnormal": False,
                    "报告名称": f"复核交换材料包-{pkg['package_id']}",
                    "时间范围": pkg["created_at"][:10],
                    "包含类别": str(pred.get("预测类别", "") or selected.get("模型类别") or ""),
                    "导出格式": "JSON交换材料文件",
                    "登记编号": f"EXP-{pkg['package_id']}",
                    "负责人": operator or pkg.get("operator") or "导出专员",
                    "附注": f"选定预测 {pkg['prediction_code']} 的复核交换材料包，含模型类别/原文依据/归因交换凭单",
                    "材料包编号": pkg["package_id"],
                    "凭单编号": voucher_code,
                    "选定预测编号": pkg["prediction_code"],
                    "模型类别": selected.get("模型类别") or pred.get("预测类别"),
                    "模型版本": selected.get("模型版本") or pred.get("模型版本"),
                    "原文依据": evidence.get("原文") or pred.get("原文依据") or "",
                    "导出时解释": envelope.get("导出时解释") or pred.get("判定解释") or "",
                    "材料文件哈希": pkg.get("file_sha256"),
                })
            return export_id
        except Exception:  # 台账同步失败不应影响材料包本体
            return None

    # ------------------------------------------------------------------
    # 查询 / 打开核对 / 下载
    # ------------------------------------------------------------------

    def require_package(self, package_id: str) -> dict[str, Any]:
        pkg = self.repo.get_package(package_id)
        if pkg is None:
            raise ExchangeNotFoundError("PACKAGE_NOT_FOUND", f"材料包 {package_id} 不存在；可在材料包列表中按预测编号重新查证原包")
        return pkg

    def require_voucher(self, voucher_code: str) -> dict[str, Any]:
        voucher = self.repo.get_voucher(voucher_code)
        if voucher is None:
            raise ExchangeNotFoundError("VOUCHER_NOT_FOUND", f"归因交换凭单 {voucher_code} 不存在")
        return voucher

    def _parse_material(self, pkg: dict[str, Any]) -> dict[str, Any]:
        try:
            return json.loads(pkg["material"])
        except (TypeError, json.JSONDecodeError):
            return {}

    def verify_text(self, material_text: str) -> dict[str, Any]:
        """校验材料文件字节/内容哈希，并返回其中冻结的模型版本、类别与原文。"""
        file_hash = sha256_text(material_text)
        envelope = json.loads(material_text)
        integrity = envelope.get("完整性") or {}
        core = {k: v for k, v in envelope.items() if k != "完整性"}
        content_hash = canonical_hash(core)
        checks = {
            "材料格式正确": envelope.get("材料格式") == MATERIAL_FORMAT,
            "内容哈希一致": integrity.get("内容哈希") == content_hash,
            "文件字节哈希": file_hash,
            "声明内容哈希": integrity.get("内容哈希"),
        }
        selected = envelope.get("选定预测") or {}
        evidence = envelope.get("原文依据") or {}
        return {
            "verified": all(v for k, v in checks.items() if isinstance(v, bool)),
            "checks": checks,
            "package_id": envelope.get("材料包编号"),
            "material_summary": {
                "材料包编号": envelope.get("材料包编号"),
                "导出时间": envelope.get("导出时间"),
                "导出专员": envelope.get("导出专员"),
                "预测编号": selected.get("预测编号"),
                "案例编号": selected.get("案例编号"),
                "模型版本": selected.get("模型版本"),
                "模型类别": selected.get("模型类别"),
                "预测置信度": selected.get("预测置信度"),
                "原文依据": evidence.get("原文"),
                "依据片段": evidence.get("依据片段"),
                "导出时解释": envelope.get("导出时解释"),
                "凭单": (envelope.get("归因交换凭单") or {}).get("凭单编号"),
            },
            "envelope": envelope,
        }

    def verify_material_payload(self, payload: Any) -> dict[str, Any]:
        """打开上传/下载得到的材料文件（JSON 对象）并核对。"""
        if isinstance(payload, dict) and "材料包编号" in payload:
            envelope = payload
        elif isinstance(payload, dict) and isinstance(payload.get("material"), dict):
            envelope = payload["material"]
        elif isinstance(payload, str):
            return self.verify_text(payload)
        else:
            raise ExchangeRuleError("MATERIAL_INVALID", "无法识别的材料文件：请上传导出的 JSON 材料文件或传入材料内容")
        text = json.dumps(envelope, ensure_ascii=False, indent=2)
        result = self.verify_text(text)
        # 与库内原包比对（若材料包编号可查）。
        pkg = self.repo.get_package(result["package_id"] or "")
        if pkg is not None:
            result["stored_package"] = self.package_view(pkg)
            result["file_hash_matches_original"] = pkg["file_sha256"] == sha256_text(text) or pkg["file_sha256"] == result["checks"]["文件字节哈希"]
            result["original_material_identical"] = pkg["material"] == text or pkg["file_sha256"] == result["checks"]["文件字节哈希"]
        result["current_cross_check"] = self.cross_check_current(envelope)
        result["consistent"] = bool(result["verified"]) and all(
            item.get("一致", True) for item in result["current_cross_check"].get("fields", [])
        )
        return result

    def cross_check_current(self, envelope: dict[str, Any]) -> dict[str, Any]:
        """用当前预测/模型/案例记录核对打包时冻结的实际版本、类别与原文。"""
        selected = envelope.get("选定预测") or {}
        pred_code = selected.get("预测编号")
        pred = next(
            (r for r in store.rows("prediction") if str(r.get("登记编号")) == str(pred_code)),
            None,
        )
        fields: list[dict[str, Any]] = []
        if pred is None:
            return {"found": False, "fields": fields, "message": f"当前预测库中找不到 {pred_code}"}
        case, _ = self._resolve_case(pred)
        model_row, _ = self._resolve_model(pred)
        current_text = str(pred.get("原文依据") or (case or {}).get("案例描述") or "")
        frozen_text = str((envelope.get("原文依据") or {}).get("原文") or "")
        comparisons = [
            ("模型版本", selected.get("模型版本"), pred.get("模型版本")),
            ("模型类别", selected.get("模型类别"), pred.get("预测类别")),
            ("原文依据", frozen_text, current_text),
        ]
        for name, frozen, current in comparisons:
            same = str(frozen or "") == str(current or "")
            fields.append({"核对项": name, "打包时": frozen, "当前实际": current, "一致": same})
        if model_row is not None:
            fields.append({
                "核对项": "模型登记版本号",
                "打包时": (envelope.get("模型版本核对") or {}).get("版本号"),
                "当前实际": model_row.get("版本号"),
                "一致": str((envelope.get("模型版本核对") or {}).get("版本号") or "") == str(model_row.get("版本号") or ""),
            })
        return {"found": True, "fields": fields, "consistent": all(f["一致"] for f in fields)}

    def open_package(self, package_id: str) -> dict[str, Any]:
        pkg = self.require_package(package_id)
        verification = self.verify_text(pkg["material"])
        envelope = verification["envelope"]
        cross = self.cross_check_current(envelope)
        return {
            "ok": True,
            "package": self.package_view(pkg),
            "verification": {
                "verified": verification["verified"],
                "checks": verification["checks"],
                "current_cross_check": cross,
                "consistent": cross.get("consistent", False) and verification["verified"],
            },
        }

    def download_material(self, package_id: str) -> tuple[str, str, str]:
        pkg = self.require_package(package_id)
        ts = now_text()
        self.repo.record_download(package_id, ts)
        self.repo.add_event("MATERIAL_DOWNLOADED", ts=ts, package_id=package_id,
                            detail={"file_sha256": pkg["file_sha256"], "download_count_after": pkg["download_count"] + 1})
        return pkg["material"], pkg["material_name"], pkg["file_sha256"]

    def package_view(self, pkg: dict[str, Any], *, reused: bool = False, reuse_reason: str | None = None) -> dict[str, Any]:
        envelope = self._parse_material(pkg)
        voucher = self.repo.get_voucher_by_package(pkg["package_id"])
        claims = self.repo.list_claims(package_id=pkg["package_id"])
        decisions = self.repo.list_decisions(package_id=pkg["package_id"])
        view: dict[str, Any] = {
            "package_id": pkg["package_id"],
            "status": pkg["status"],
            "prediction_id": pkg.get("prediction_id"),
            "prediction_code": pkg["prediction_code"],
            "case_code": pkg.get("case_code"),
            "material_name": pkg["material_name"],
            "file_sha256": pkg["file_sha256"],
            "content_sha256": pkg["content_sha256"],
            "operator": pkg.get("operator"),
            "export_ref": pkg.get("export_ref"),
            "note": pkg.get("note"),
            "created_at": pkg["created_at"],
            "download_count": pkg.get("download_count", 0),
            "last_download_at": pkg.get("last_download_at"),
            "reused": reused,
            "reuse_reason": reuse_reason,
            "model_version": (voucher or {}).get("model_version") or (envelope.get("选定预测") or {}).get("模型版本"),
            "category": (voucher or {}).get("category") or (envelope.get("选定预测") or {}).get("模型类别"),
            "voucher": self.voucher_view(voucher) if voucher else None,
            "claims": [self.claim_view(c) for c in claims],
            "decisions": [self.decision_view(d) for d in decisions],
            "material": envelope,
            "events": [self.event_view(e) for e in self.repo.list_events(package_id=pkg["package_id"], limit=50)],
            "effective_results": self.find_effective_results(pkg["prediction_code"], pkg.get("case_code")),
        }
        return view

    def list_packages(self, *, prediction_code: str | None = None, case_code: str | None = None,
                      status: str | None = None, page: int = 1, size: int = 50) -> dict[str, Any]:
        rows = self.repo.list_packages(prediction_code=prediction_code, case_code=case_code, status=status)
        total = len(rows)
        start = (page - 1) * size
        items = [self.package_view(p) for p in rows[start:start + size]]
        # 列表不带完整材料正文，减少载荷；详情接口再返回完整冻结内容。
        for item in items:
            item["material"] = None
        return {"items": items, "total": total, "page": page, "size": size}

    def voucher_view(self, v: dict[str, Any] | None) -> dict[str, Any] | None:
        if v is None:
            return None
        claim = self.repo.get_claim_by_voucher(v["voucher_code"])
        return {
            "voucher_code": v["voucher_code"],
            "token": v.get("token"),
            "package_id": v["package_id"],
            "prediction_code": v["prediction_code"],
            "case_code": v.get("case_code"),
            "model_version": v.get("model_version"),
            "category": v.get("category"),
            "status": v["status"],
            "claim_id": v.get("claim_id"),
            "created_at": v["created_at"],
            "claimed_at": v.get("claimed_at"),
            "settled_at": v.get("settled_at"),
            "claim": self.claim_view(claim) if claim else None,
        }

    def claim_view(self, c: dict[str, Any]) -> dict[str, Any]:
        return {
            "claim_id": c["claim_id"],
            "voucher_code": c["voucher_code"],
            "package_id": c["package_id"],
            "prediction_code": c["prediction_code"],
            "case_code": c.get("case_code"),
            "workbench_id": c["workbench_id"],
            "workbench_name": c.get("workbench_name"),
            "qualification": c.get("qualification") or {},
            "status": c["status"],
            "material_file_sha256": c.get("material_file_sha256"),
            "review_id": c.get("review_id"),
            "claimed_at": c["claimed_at"],
            "returned_at": c.get("returned_at"),
        }

    def decision_view(self, d: dict[str, Any]) -> dict[str, Any]:
        return dict(d)

    def event_view(self, e: dict[str, Any]) -> dict[str, Any]:
        return e

    # ------------------------------------------------------------------
    # 生效结果核对
    # ------------------------------------------------------------------

    def _prediction_aliases(self, prediction_code: str) -> set[str]:
        aliases = {str(prediction_code)}
        pred = next((r for r in store.rows("prediction")
                     if str(r.get("登记编号")) == str(prediction_code)), None)
        if pred is not None:
            aliases.add(str(pred.get("id")))
            if pred.get("案例编号"):
                aliases.add(str(pred.get("案例编号")))
        return aliases

    def find_effective_review(self, prediction_code: str, case_code: str | None = None) -> dict[str, Any] | None:
        """找到与该预测（或同案）关联的首份已生效复核。"""
        aliases = self._prediction_aliases(prediction_code)
        fallback_case = str(case_code or "")
        candidates: list[dict[str, Any]] = []
        for row in store.rows("review"):
            if row.get("status") != "已确认":
                continue
            linked_pred = str(row.get("交换预测编号") or row.get("关联预测编号") or row.get("预测编号") or "").strip()
            linked_case = str(row.get("关联案例编号") or "").strip()
            hit_pred = linked_pred in aliases or linked_pred == str(prediction_code)
            hit_case = bool(fallback_case) and (linked_case == fallback_case or linked_pred == fallback_case)
            if hit_pred or hit_case:
                candidates.append(row)
        if not candidates:
            return None
        # 最早生效的一份为首份生效结果，旧包迟到交回不得改写它。
        return sorted(candidates, key=lambda r: int(r.get("id", 0)))[0]

    def find_effective_results(self, prediction_code: str, case_code: str | None = None) -> dict[str, Any]:
        review = self.find_effective_review(prediction_code, case_code)
        pred = next((r for r in store.rows("prediction")
                     if str(r.get("登记编号")) == str(prediction_code)), None)
        accepted = [d for d in self.repo.list_decisions(package_id=None)
                    if d["target_prediction_code"] == prediction_code and d["status"] == DECISION_ACCEPTED]
        return {
            "effective_review": review,
            "prediction_status": (pred or {}).get("status"),
            "prediction_category": (pred or {}).get("预测类别"),
            "accepted_exchange_decisions": accepted,
        }

    # ------------------------------------------------------------------
    # 凭单领取（接收独立工作台）
    # ------------------------------------------------------------------

    def _assert_identity(self, voucher: dict[str, Any], prediction_ref: Any) -> dict[str, Any]:
        target = self.resolve_prediction(prediction_ref)
        target_code = str(target.get("登记编号") or f"PRED-ID-{target.get('id')}")
        if target_code == voucher["prediction_code"]:
            return target
        target_case = str(target.get("案例编号") or "")
        bound_case = str(voucher.get("case_code") or "")
        same_case = bool(bound_case) and target_case == bound_case
        if same_case:
            message = (
                f"身份不一致：凭单 {voucher['voucher_code']} 绑定材料包 {voucher['package_id']} "
                f"指定的预测 {voucher['prediction_code']}（案例 {bound_case}），"
                f"不能用于同案另一预测 {target_code}（{target.get('预测类别')}）。"
                f"凭单与预测是一一对应的办理身份，同案换一笔预测必须重新导出材料包。"
            )
            code = "IDENTITY_MISMATCH_SAME_CASE"
        else:
            message = (
                f"身份不一致：凭单 {voucher['voucher_code']} 绑定预测 {voucher['prediction_code']}"
                f"（案例 {bound_case or '未知'}），与指定预测 {target_code}（案例 {target_case or '未知'}）不匹配。"
            )
            code = "IDENTITY_MISMATCH"
        raise ExchangeRuleError(code, message, extra={
            "voucher_code": voucher["voucher_code"],
            "bound_prediction_code": voucher["prediction_code"],
            "bound_case_code": bound_case,
            "submitted_prediction_code": target_code,
            "submitted_case_code": target_case,
            "same_case": same_case,
        })

    def claim_voucher(
        self,
        voucher_code: str,
        *,
        workbench_id: str,
        workbench_name: str | None = None,
        prediction_ref: Any = None,
        operator: str | None = None,
    ) -> dict[str, Any]:
        if not str(workbench_id or "").strip():
            raise ExchangeRuleError("WORKBENCH_REQUIRED", "领取凭单必须提供接收工作台编号 workbench_id")
        voucher = self.require_voucher(voucher_code)
        if prediction_ref is not None:
            self._assert_identity(voucher, prediction_ref)

        ts = now_text()
        # 同一工作台重复领取：返回原领取记录与实际取得的办理资格（可核对）。
        own = self.repo.find_claim(voucher_code, workbench_id)
        if own is not None:
            self.repo.add_event("VOUCHER_CLAIM_REPEAT", ts=ts, actor=workbench_id,
                                package_id=voucher["package_id"], voucher_code=voucher_code,
                                detail={"claim_id": own["claim_id"]})
            return {
                "ok": True, "reused": True,
                "message": f"工作台 {workbench_id} 已领取凭单 {voucher_code}，返回原领取记录与办理资格",
                "claim": self.claim_view(own),
                "qualification": own.get("qualification") or {},
                "voucher": self.voucher_view(self.repo.get_voucher(voucher_code)),
                "review_id": own.get("review_id"),
            }

        other = self.repo.get_claim_by_voucher(voucher_code)
        if other is not None and other["workbench_id"] != workbench_id:
            raise ExchangeRuleError(
                "VOUCHER_ALREADY_CLAIMED",
                f"凭单 {voucher_code} 已被独立工作台 {other['workbench_id']} 领取，办理资格不可转移；"
                f"请由实际领取的工作台交回决定",
                extra={"existing_claim": self.claim_view(other)},
            )
        if voucher["status"] not in (VOUCHER_ISSUED,):
            raise ExchangeRuleError(
                "VOUCHER_NOT_CLAIMABLE",
                f"凭单 {voucher_code} 当前状态为「{voucher['status']}」，不能重复领取",
            )

        pkg = self.require_package(voucher["package_id"])
        day = date_code()
        claim_total = len(self.repo.list_claims()) + 1
        claim_id = f"CLM-{day}-{claim_total:04d}-{secrets.token_hex(2).upper()}"
        qualification_id = f"QLF-{day}-{secrets.token_hex(3).upper()}"
        wb_name = workbench_name or workbench_id
        qualification = {
            "资格编号": qualification_id,
            "资格类型": "归因交换复核办理资格",
            "授权工作台": workbench_id,
            "工作台名称": wb_name,
            "绑定材料包": voucher["package_id"],
            "绑定凭单": voucher_code,
            "绑定预测编号": voucher["prediction_code"],
            "绑定案例编号": voucher.get("case_code"),
            "授权事项": "打开材料核对模型版本/类别/原文后，交回该指定预测的人工复核（含离线决定联网补交）",
            "材料文件哈希": pkg["file_sha256"],
            "授予时间": ts,
            "资格状态": "有效",
        }
        claim = {
            "claim_id": claim_id,
            "voucher_code": voucher_code,
            "package_id": voucher["package_id"],
            "prediction_code": voucher["prediction_code"],
            "case_code": voucher.get("case_code"),
            "workbench_id": workbench_id,
            "workbench_name": wb_name,
            "qualification": qualification,
            "status": "已领取",
            "material_file_sha256": pkg["file_sha256"],
            "claimed_at": ts,
            "returned_at": None,
        }
        self.repo.insert_claim(claim)
        self.repo.update_voucher(voucher_code, status=VOUCHER_CLAIMED, claim_id=claim_id, claimed_at=ts)

        # 人工复核模块录入“包里的凭单领取任务”，与材料包/凭单/预测双向关联。
        review_id = self._append_claim_review(claim, voucher, pkg, ts)
        self.repo.update_claim(claim_id, review_id=review_id)

        self.repo.add_event(
            "VOUCHER_CLAIMED", ts=ts, actor=workbench_id,
            package_id=voucher["package_id"], voucher_code=voucher_code,
            detail={"claim_id": claim_id, "qualification_id": qualification_id,
                    "workbench_name": wb_name, "review_id": review_id,
                    "material_file_sha256": pkg["file_sha256"]},
        )
        saved = self.repo.get_claim(claim_id)
        return {
            "ok": True, "reused": False,
            "message": f"接收工作台 {wb_name} 已领取凭单 {voucher_code}，取得预测 {voucher['prediction_code']} 的归因交换办理资格（{qualification_id}）；领取任务已录入人工复核",
            "claim": self.claim_view(saved),
            "qualification": qualification,
            "voucher": self.voucher_view(self.repo.get_voucher(voucher_code)),
            "review_id": review_id,
        }

    def _append_claim_review(
        self, claim: dict[str, Any], voucher: dict[str, Any], pkg: dict[str, Any], ts: str
    ) -> int | None:
        try:
            with store.edit("review"):
                rows = store.rows("review")
                review_id = next_review_id()
                rows.append({
                    "id": review_id,
                    "status": "待确认",
                    "pending": True,
                    "abnormal": False,
                    "预测编号": voucher["prediction_code"],
                    "复核人员": claim["workbench_name"] or claim["workbench_id"],
                    "复核意见": (
                        f"凭单领取任务：接收独立工作台 {claim['workbench_id']} 已从材料包 {pkg['package_id']} "
                        f"领取归因交换凭单 {voucher['voucher_code']}，核对材料哈希 {pkg['file_sha256'][:12]}…；"
                        f"工作台可能离线，待联网交回该预测的复核决定。"
                    ),
                    "最终类别": "",
                    "登记编号": f"REVI-CLM-{claim['claim_id']}",
                    "负责人": claim["workbench_name"] or claim["workbench_id"],
                    "附注": f"交换凭单领取任务 {claim['claim_id']}",
                    "任务类型": "交换凭单领取",
                    "来源": "复核交换材料包",
                    "材料包编号": pkg["package_id"],
                    "凭单编号": voucher["voucher_code"],
                    "领取记录编号": claim["claim_id"],
                    "领取工作台": claim["workbench_id"],
                    "交换预测编号": voucher["prediction_code"],
                    "关联案例编号": voucher.get("case_code"),
                })
            return review_id
        except Exception:
            return None

    # ------------------------------------------------------------------
    # 离线决定交回
    # ------------------------------------------------------------------

    def return_decision(
        self,
        voucher_code: str,
        *,
        workbench_id: str,
        decision: str | None = "维持",
        final_category: str | None = None,
        opinion: str | None = None,
        prediction_ref: Any = None,
        offline: bool = True,
        review_entry_id: int | None = None,
    ) -> dict[str, Any]:
        ts = now_text()
        voucher = self.require_voucher(voucher_code)
        pkg = self.require_package(voucher["package_id"])

        # 第一道闸：提交目标必须与材料包指定的那次预测身份一致（先于领取/办结判定，
        # 这样“凭单用于同案另一预测”能直接得到身份不一致）。
        if prediction_ref is not None:
            self._assert_identity(voucher, prediction_ref)
        target_code = voucher["prediction_code"]

        if not str(workbench_id or "").strip():
            raise ExchangeRuleError("WORKBENCH_REQUIRED", "交回离线决定必须携带实际领取凭单的工作台编号 workbench_id")

        # 第二道闸：核对“真正被领取的材料”——领取记录属于该工作台、凭单材料哈希未变。
        claim = self.repo.find_claim(voucher_code, workbench_id)
        if claim is None:
            other = self.repo.get_claim_by_voucher(voucher_code)
            if other is not None:
                raise ExchangeRuleError(
                    "CLAIM_WORKBENCH_MISMATCH",
                    f"交回工作台 {workbench_id} 与实际领取凭单的工作台 {other['workbench_id']} 不一致；"
                    f"须核对真正被领取的材料与领取资格",
                    extra={"actual_claim": self.claim_view(other)},
                )
            raise ExchangeRuleError(
                "VOUCHER_NOT_CLAIMED",
                f"凭单 {voucher_code} 尚无领取记录；请先由接收工作台领取凭单，再交回离线决定",
            )
        if claim.get("material_file_sha256") and claim["material_file_sha256"] != pkg["file_sha256"]:
            raise ExchangeRuleError(
                "MATERIAL_HASH_MISMATCH",
                "领取时核对的材料哈希与材料包原始文件不一致，拒绝交回；请重新下载原始材料查证",
            )

        # 第三道闸：同案/该预测是否已有生效办结结果（另一专员可能已先完成更正）。
        existing_review = self.find_effective_review(target_code, voucher.get("case_code"))
        prior_accepted = [
            d for d in self.repo.list_decisions(voucher_code=voucher_code)
            if d["status"] == DECISION_ACCEPTED
        ]
        if existing_review is not None or prior_accepted:
            reason_review = existing_review
            decision_id = self._record_decision(
                voucher=voucher, pkg=pkg, claim=claim, workbench_id=workbench_id,
                target_code=target_code, decision=decision, final_category=final_category,
                opinion=opinion, offline=offline, ts=ts,
                status=DECISION_REJECTED, code="EFFECTIVE_REVIEW_EXISTS",
                message=(
                    f"迟到的离线交回被拒绝：预测 {target_code}（案例 {voucher.get('case_code')}）"
                    f"已有生效复核 #{reason_review.get('id')}（{reason_review.get('复核人员')}："
                    f"{reason_review.get('最终类别') or reason_review.get('复核意见')}，{reason_review.get('status')}）。"
                    f"旧包动作不得改写首份生效结果；该回执已登记为冲突拒收，领取资格记录仍可核对。"
                    if reason_review else
                    f"凭单 {voucher_code} 的决定已受理，不能重复交回"
                ),
                existing_review_id=(reason_review or {}).get("id") if reason_review else prior_accepted[0].get("review_id"),
                review_id=None,
            )
            self.repo.update_claim(
                claim["claim_id"], returned_at=ts,
                qualification={**(claim.get("qualification") or {}), "资格状态": "已交回（因已有生效结果冲突拒收）"},
            )
            self.repo.update_voucher(voucher_code, status=VOUCHER_REJECTED)
            self.repo.add_event(
                "DECISION_REJECTED", ts=ts, actor=workbench_id,
                package_id=pkg["package_id"], voucher_code=voucher_code,
                detail={"decision_id": decision_id, "code": "EFFECTIVE_REVIEW_EXISTS",
                        "existing_review_id": (reason_review or {}).get("id") if reason_review else None,
                        "claim_id": claim["claim_id"]},
            )
            raise ExchangeRuleError(
                "EFFECTIVE_REVIEW_EXISTS",
                self._rejection_message(reason_review, target_code, voucher, workbench_id, decision_id),
                extra={
                    "decision_id": decision_id,
                    "existing_review": reason_review,
                    "claim": self.claim_view(self.repo.get_claim(claim["claim_id"])),
                    "package_id": pkg["package_id"],
                    "voucher_code": voucher_code,
                    "preserved": "首份生效复核保持不变，未被旧包改写",
                },
            )

        # 第四道闸通过：正常接续——把离线决定落成（或办结领取任务对应的）生效复核。
        decision_value = decision or ("更正" if str(final_category or "").strip() else "维持")
        review_id = self._apply_decision_review(
            claim=claim, voucher=voucher, pkg=pkg,
            workbench_id=workbench_id, decision=decision_value,
            final_category=final_category, opinion=opinion, ts=ts,
            review_entry_id=review_entry_id or claim.get("review_id"),
        )
        decision_id = self._record_decision(
            voucher=voucher, pkg=pkg, claim=claim, workbench_id=workbench_id,
            target_code=target_code, decision=decision_value, final_category=final_category,
            opinion=opinion, offline=offline, ts=ts,
            status=DECISION_ACCEPTED, code=None,
            message=f"离线决定已受理并办结关联复核 #{review_id}",
            existing_review_id=None, review_id=review_id,
        )
        self.repo.update_claim(
            claim["claim_id"], status="已交回", returned_at=ts,
            qualification={**(claim.get("qualification") or {}), "资格状态": "已使用-正常办结"},
        )
        self.repo.update_voucher(voucher_code, status=VOUCHER_SETTLED, settled_at=ts)
        self.repo.add_event(
            "DECISION_ACCEPTED", ts=ts, actor=workbench_id,
            package_id=pkg["package_id"], voucher_code=voucher_code,
            detail={"decision_id": decision_id, "review_id": review_id,
                    "decision": decision_value, "final_category": final_category,
                    "offline": offline, "claim_id": claim["claim_id"]},
        )
        review = store.find("review", review_id) if review_id else None
        return {
            "ok": True,
            "message": f"凭单 {voucher_code} 的离线决定已交回并正常接续：预测 {target_code} 的复核已生效（复核 #{review_id}）",
            "decision": self.decision_view(self.repo.get_decision(decision_id)),
            "review": review,
            "claim": self.claim_view(self.repo.get_claim(claim["claim_id"])),
            "qualification": (self.repo.get_claim(claim["claim_id"]) or {}).get("qualification"),
            "voucher": self.voucher_view(self.repo.get_voucher(voucher_code)),
            "package_id": pkg["package_id"],
            "prediction_code": target_code,
        }

    def _rejection_message(self, review: dict[str, Any] | None, target_code: str,
                           voucher: dict[str, Any], workbench_id: str, decision_id: str) -> str:
        if review is not None:
            return (
                f"离线办结回执迟到且与已有生效结果冲突：预测 {target_code} 已有生效复核 #{review.get('id')}"
                f"（复核人 {review.get('复核人员')}，最终类别 {review.get('最终类别') or '—'}）。"
                f"工作台 {workbench_id} 实际领取的凭单 {voucher['voucher_code']} 材料已核对，"
                f"但旧包交回（回执 {decision_id}）不能改写首份生效复核；原结果与领取资格均可继续查证。"
            )
        return f"凭单 {voucher['voucher_code']} 的决定已受理，回执 {decision_id} 重复交回被拒绝。"

    def _record_decision(
        self, *, voucher: dict[str, Any], pkg: dict[str, Any], claim: dict[str, Any] | None,
        workbench_id: str, target_code: str, decision: str | None, final_category: str | None,
        opinion: str | None, offline: bool, ts: str, status: str, code: str | None,
        message: str, existing_review_id: int | None, review_id: int | None,
    ) -> str:
        day = date_code()
        decision_id = f"DEC-{day}-{secrets.token_hex(4).upper()}"
        self.repo.insert_decision({
            "decision_id": decision_id,
            "voucher_code": voucher["voucher_code"],
            "package_id": pkg["package_id"],
            "claim_id": (claim or {}).get("claim_id"),
            "workbench_id": workbench_id,
            "target_prediction_code": target_code,
            "decision": decision,
            "final_category": final_category,
            "opinion": opinion,
            "offline": offline,
            "status": status,
            "code": code,
            "message": message,
            "existing_review_id": existing_review_id,
            "review_id": review_id,
            "created_at": ts,
            "processed_at": ts,
        })
        return decision_id

    def _apply_decision_review(
        self, *, claim: dict[str, Any], voucher: dict[str, Any], pkg: dict[str, Any],
        workbench_id: str, decision: str, final_category: str | None, opinion: str | None,
        ts: str, review_entry_id: int | None,
    ) -> int | None:
        wb_name = claim.get("workbench_name") or workbench_id
        category = final_category or (voucher.get("category") or "")
        review_opinion = opinion or (
            f"接收工作台 {wb_name} 联网交回离线决定：{decision}"
            + (f"，更正类别为「{final_category}」" if final_category else "，维持模型类别")
            + "。"
        )
        with store.edit("review"):
            rows = store.rows("review")
            entry = next((r for r in rows if int(r.get("id", -1)) == int(review_entry_id)), None) if review_entry_id else None
            if entry is None:
                review_id = next_review_id()
                entry = {
                    "id": review_id,
                    "登记编号": f"REVI-EXC-{voucher['voucher_code']}",
                }
                rows.append(entry)
            else:
                review_id = int(entry["id"])
            entry.update({
                "status": "已确认",
                "pending": False,
                "abnormal": False,
                "预测编号": voucher["prediction_code"],
                "复核人员": wb_name,
                "复核意见": review_opinion,
                "最终类别": category,
                "负责人": wb_name,
                "任务类型": "交换凭单离线决定",
                "来源": "复核交换材料包-离线交回",
                "材料包编号": pkg["package_id"],
                "凭单编号": voucher["voucher_code"],
                "领取记录编号": claim.get("claim_id"),
                "领取工作台": workbench_id,
                "交换预测编号": voucher["prediction_code"],
                "关联案例编号": voucher.get("case_code"),
                "办结时间": ts,
                "离线交回": "是",
            })
        # 最终类别回写关联预测（与人工复核领域约定一致）。
        if category:
            with store.edit("prediction"):
                pred_rows = store.rows("prediction")
                pred = next((r for r in pred_rows if str(r.get("登记编号")) == voucher["prediction_code"]), None)
                if pred is not None:
                    pred["status"] = "已确认"
                    pred["pending"] = False
                    if decision == "更正" or final_category:
                        pred["预测类别"] = category
        else:
            with store.edit("prediction"):
                pred_rows = store.rows("prediction")
                pred = next((r for r in pred_rows if str(r.get("登记编号")) == voucher["prediction_code"]), None)
                if pred is not None:
                    pred["status"] = "已确认"
                    pred["pending"] = False
        return review_id

    def consume(
        self, *, voucher_code: str, workbench_id: str, workbench_name: str | None = None,
        prediction_ref: Any = None, decision: str | None = "维持",
        final_category: str | None = None, opinion: str | None = None, offline: bool = True,
    ) -> dict[str, Any]:
        """一次性“用凭单接续办理”：先做身份核对，未领取则自动领取，再交回决定。"""
        voucher = self.require_voucher(voucher_code)
        if prediction_ref is not None:
            self._assert_identity(voucher, prediction_ref)
        claim = self.repo.get_claim_by_voucher(voucher_code)
        if claim is None:
            claimed = self.claim_voucher(
                voucher_code, workbench_id=workbench_id,
                workbench_name=workbench_name, prediction_ref=None,
            )
            claim_review_id = claimed.get("review_id")
        elif claim["workbench_id"] != workbench_id:
            raise ExchangeRuleError(
                "CLAIM_WORKBENCH_MISMATCH",
                f"凭单已由工作台 {claim['workbench_id']} 领取，不能由 {workbench_id} 接续",
                extra={"actual_claim": self.claim_view(claim)},
            )
        else:
            claim_review_id = claim.get("review_id")
        return self.return_decision(
            voucher_code, workbench_id=workbench_id, decision=decision,
            final_category=final_category, opinion=opinion, offline=offline,
            prediction_ref=None, review_entry_id=claim_review_id,
        )

    # ------------------------------------------------------------------
    # 汇总 / 列表
    # ------------------------------------------------------------------

    def overview(self) -> dict[str, Any]:
        packages = self.repo.list_packages(limit=10000)
        vouchers = self.repo.list_vouchers()
        claims = self.repo.list_claims()
        decisions = self.repo.list_decisions()
        return {
            "ok": True,
            "counts": {
                "packages": len(packages),
                "vouchers": len(vouchers),
                "claims": len(claims),
                "decisions": len(decisions),
                "accepted_decisions": sum(1 for d in decisions if d["status"] == DECISION_ACCEPTED),
                "rejected_decisions": sum(1 for d in decisions if d["status"] == DECISION_REJECTED),
                "effective_reviews": sum(
                    1 for r in store.rows("review")
                    if r.get("status") == "已确认" and r.get("来源", "").startswith("复核交换")
                ),
            },
            "package_statuses": {
                status: sum(1 for p in packages if p["status"] == status)
                for status in (PKG_STATUS_ISSUED,)
            },
            "voucher_statuses": {
                status: sum(1 for v in vouchers if v["status"] == status)
                for status in (VOUCHER_ISSUED, VOUCHER_CLAIMED, VOUCHER_RETURNED,
                               VOUCHER_SETTLED, VOUCHER_REJECTED)
            },
            "recent_packages": [
                {k: v for k, v in self.package_view(p).items() if k != "material"}
                for p in packages[:10]
            ],
        }


exchange_service = ExchangeService()
