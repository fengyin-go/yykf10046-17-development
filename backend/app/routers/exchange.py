"""复核交换材料包接口。

路由以相对路径定义，在 main 中挂载到多个前缀：
* /api/exchange            （主契约）
* /api/export/exchange     （导出报告模块下的交换子域）
* /api/review/exchange     （人工复核模块下的交换子域）
* /api/export              （/api/export/packages 等贴近导出模块的路径）
业务规则全部在 app.services.exchange，路由层只做参数与响应编排。
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict

from app.services.exchange import (
    ExchangeNotFoundError,
    ExchangeRuleError,
    exchange_service,
)

router = APIRouter(tags=["复核交换材料包"])


class CreatePackageBody(BaseModel):
    model_config = ConfigDict(extra="allow")

    prediction_id: int | str | None = None
    prediction_ref: int | str | None = None
    prediction: int | str | None = None
    operator: str | None = None
    operator_name: str | None = None
    idempotency_key: str | None = None
    idempotencyKey: str | None = None
    export_ref: str | int | None = None
    note: str | None = None


class WorkbenchBody(BaseModel):
    model_config = ConfigDict(extra="allow")

    workbench_id: str | None = None
    workbench: str | None = None
    workbenchId: str | None = None
    workbench_name: str | None = None
    operator: str | None = None
    prediction_id: int | str | None = None
    prediction_ref: int | str | None = None
    prediction: int | str | None = None


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="allow")

    workbench_id: str | None = None
    workbench: str | None = None
    workbenchId: str | None = None
    workbench_name: str | None = None
    decision: str | None = "维持"
    decision_type: str | None = None
    final_category: str | None = None
    category: str | None = None
    opinion: str | None = None
    remark: str | None = None
    prediction_id: int | str | None = None
    prediction_ref: int | str | None = None
    prediction: int | str | None = None
    offline: bool = True


class ConsumeBody(DecisionBody):
    voucher_code: str | None = None
    voucher: str | None = None


class VerifyBody(BaseModel):
    model_config = ConfigDict(extra="allow")

    material: dict[str, Any] | None = None
    package_id: str | None = None


def _body_value(body: BaseModel, *names: str) -> Any:
    """按候选键名取参：兼容英文/中文/驼峰等不同调用约定。"""
    data = body.model_dump()
    extra = getattr(body, "model_extra", None) or {}
    for name in names:
        value = data.get(name)
        if value not in (None, ""):
            return value
        value = extra.get(name)
        if value not in (None, ""):
            return value
    return None


def _pred_ref(body: BaseModel) -> Any:
    return _body_value(body, "prediction_id", "prediction_ref", "prediction",
                       "predictionId", "预测编号", "预测id", "预测记录id")


def _workbench_id(body: BaseModel) -> str:
    value = _body_value(body, "workbench_id", "workbench", "workbenchId", "工作台编号", "领取工作台")
    return str(value or "").strip()


def _rule_error(exc: ExchangeRuleError) -> JSONResponse:
    return JSONResponse(
        status_code=200,
        content={"ok": False, "code": exc.code, "message": exc.message, **exc.extra},
    )


def _not_found(exc: ExchangeNotFoundError) -> JSONResponse:
    return JSONResponse(
        status_code=404,
        content={"ok": False, "code": exc.code, "message": exc.message},
    )


# ---------------------------------------------------------------------------
# 概览
# ---------------------------------------------------------------------------

@router.get("/overview")
def exchange_overview() -> dict[str, Any]:
    return exchange_service.overview()


# ---------------------------------------------------------------------------
# 材料包
# ---------------------------------------------------------------------------

@router.get("/packages")
def list_packages(
    prediction_id: str | None = Query(default=None),
    prediction_code: str | None = Query(default=None),
    case_code: str | None = Query(default=None),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    code = prediction_code or prediction_id
    return exchange_service.list_packages(
        prediction_code=code, case_code=case_code, status=status, page=page, size=size
    )


@router.post("/packages")
def create_package(body: CreatePackageBody) -> JSONResponse:
    try:
        result = exchange_service.create_package(
            prediction_ref=_pred_ref(body),
            operator=body.operator or body.operator_name or _body_value(body, "导出专员"),
            idempotency_key=body.idempotency_key or body.idempotencyKey
            or _body_value(body, "幂等键"),
            export_ref=body.export_ref,
            note=body.note,
        )
    except ExchangeRuleError as exc:
        return _rule_error(exc)
    return JSONResponse(
        status_code=200,
        content={"ok": True,
                 "message": result.get("reuse_reason")
                 or f"已导出选定预测的复核交换材料包 {result['package_id']}",
                 **result},
    )


@router.get("/packages/{package_id}")
def get_package(package_id: str) -> JSONResponse:
    try:
        view = exchange_service.package_view(exchange_service.require_package(package_id))
    except ExchangeNotFoundError as exc:
        return _not_found(exc)
    return JSONResponse(status_code=200, content={"ok": True, "package": view})


@router.get("/packages/{package_id}/open")
def open_package(package_id: str) -> JSONResponse:
    try:
        return JSONResponse(status_code=200, content=exchange_service.open_package(package_id))
    except ExchangeNotFoundError as exc:
        return _not_found(exc)


@router.get("/packages/{package_id}/material")
@router.get("/packages/{package_id}/download")
def download_package_material(package_id: str) -> Response:
    try:
        text, name, file_hash = exchange_service.download_material(package_id)
    except ExchangeNotFoundError as exc:
        return _not_found(exc)
    quoted = quote(f"复核交换材料包-{package_id}.json")
    return Response(
        content=text.encode("utf-8"),
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": (
                f'attachment; filename="exchange-material-{package_id}.json"; '
                f"filename*=UTF-8''{quoted}"
            ),
            "X-Material-Package": package_id,
            "X-Material-Sha256": file_hash,
        },
    )


@router.post("/packages/{package_id}/claim")
@router.post("/packages/{package_id}/pickup")
@router.post("/packages/{package_id}/receive")
def claim_package(package_id: str, body: WorkbenchBody) -> JSONResponse:
    try:
        exchange_service.require_package(package_id)
        voucher = exchange_service.repo.get_voucher_by_package(package_id)
        if voucher is None:
            raise ExchangeNotFoundError("VOUCHER_NOT_FOUND", f"材料包 {package_id} 没有关联凭单")
        result = exchange_service.claim_voucher(
            voucher["voucher_code"],
            workbench_id=_workbench_id(body),
            workbench_name=body.workbench_name,
            prediction_ref=_pred_ref(body),
            operator=body.operator,
        )
    except ExchangeNotFoundError as exc:
        return _not_found(exc)
    except ExchangeRuleError as exc:
        return _rule_error(exc)
    return JSONResponse(status_code=200, content=result)


@router.post("/packages/{package_id}/decisions")
@router.post("/packages/{package_id}/return-decision")
@router.post("/packages/{package_id}/return")
def return_package_decision(package_id: str, body: DecisionBody) -> JSONResponse:
    try:
        voucher = exchange_service.repo.get_voucher_by_package(package_id)
        if voucher is None:
            raise ExchangeNotFoundError("VOUCHER_NOT_FOUND", f"材料包 {package_id} 没有关联凭单")
        result = exchange_service.return_decision(
            voucher["voucher_code"],
            workbench_id=_workbench_id(body),
            decision=body.decision or body.decision_type or ("更正" if body.final_category or body.category else "维持"),
            final_category=body.final_category or body.category,
            opinion=body.opinion or body.remark,
            prediction_ref=_pred_ref(body),
            offline=body.offline,
        )
    except ExchangeNotFoundError as exc:
        return _not_found(exc)
    except ExchangeRuleError as exc:
        return _rule_error(exc)
    return JSONResponse(status_code=200, content=result)


# ---------------------------------------------------------------------------
# 材料文件打开核对（支持把下载到的原始材料文件回传校验）
# ---------------------------------------------------------------------------

@router.post("/material/verify")
def verify_material(body: VerifyBody) -> JSONResponse:
    try:
        if body.package_id and body.material is None:
            result = exchange_service.open_package(body.package_id)
            return JSONResponse(status_code=200, content=result)
        result = exchange_service.verify_material_payload(body.material or {})
    except ExchangeNotFoundError as exc:
        return _not_found(exc)
    except ExchangeRuleError as exc:
        return _rule_error(exc)
    return JSONResponse(status_code=200, content=result)


# ---------------------------------------------------------------------------
# 凭单
# ---------------------------------------------------------------------------

@router.get("/vouchers")
def list_vouchers(package_id: str | None = Query(default=None),
                   status: str | None = Query(default=None)) -> dict[str, Any]:
    rows = exchange_service.repo.list_vouchers(package_id=package_id, status=status)
    return {"items": [exchange_service.voucher_view(v) for v in rows], "total": len(rows)}


@router.get("/vouchers/{voucher_code}")
def get_voucher(voucher_code: str) -> JSONResponse:
    try:
        voucher = exchange_service.require_voucher(voucher_code)
    except ExchangeNotFoundError as exc:
        return _not_found(exc)
    return JSONResponse(status_code=200, content={"ok": True, "voucher": exchange_service.voucher_view(voucher)})


@router.post("/vouchers/{voucher_code}/identity-check")
@router.post("/vouchers/{voucher_code}/verify-identity")
def identity_check_voucher(voucher_code: str, body: WorkbenchBody) -> JSONResponse:
    try:
        voucher = exchange_service.require_voucher(voucher_code)
        pred_ref = _pred_ref(body)
        if pred_ref is None:
            return JSONResponse(status_code=200, content={
                "ok": True, "identity_match": True,
                "bound_prediction_code": voucher["prediction_code"],
                "bound_case_code": voucher.get("case_code"),
                "message": f"凭单绑定预测 {voucher['prediction_code']}，传入 prediction_id 可核对目标预测身份",
            })
        exchange_service._assert_identity(voucher, pred_ref)  # noqa: SLF001
    except ExchangeNotFoundError as exc:
        return _not_found(exc)
    except ExchangeRuleError as exc:
        return _rule_error(exc)
    return JSONResponse(status_code=200, content={
        "ok": True, "identity_match": True,
        "voucher_code": voucher_code,
        "bound_prediction_code": voucher["prediction_code"],
        "message": "凭单与指定预测身份一致",
    })


@router.post("/vouchers/{voucher_code}/claim")
@router.post("/vouchers/{voucher_code}/pickup")
@router.post("/vouchers/{voucher_code}/receive")
def claim_voucher(voucher_code: str, body: WorkbenchBody) -> JSONResponse:
    try:
        result = exchange_service.claim_voucher(
            voucher_code,
            workbench_id=_workbench_id(body),
            workbench_name=body.workbench_name,
            prediction_ref=_pred_ref(body),
            operator=body.operator,
        )
    except ExchangeNotFoundError as exc:
        return _not_found(exc)
    except ExchangeRuleError as exc:
        return _rule_error(exc)
    return JSONResponse(status_code=200, content=result)


@router.post("/vouchers/{voucher_code}/decisions")
@router.post("/vouchers/{voucher_code}/return-decision")
@router.post("/vouchers/{voucher_code}/return")
def return_voucher_decision(voucher_code: str, body: DecisionBody) -> JSONResponse:
    try:
        result = exchange_service.return_decision(
            voucher_code,
            workbench_id=_workbench_id(body),
            decision=body.decision or body.decision_type or ("更正" if body.final_category or body.category else "维持"),
            final_category=body.final_category or body.category,
            opinion=body.opinion or body.remark,
            prediction_ref=_pred_ref(body),
            offline=body.offline,
        )
    except ExchangeNotFoundError as exc:
        return _not_found(exc)
    except ExchangeRuleError as exc:
        return _rule_error(exc)
    return JSONResponse(status_code=200, content=result)


@router.post("/consume")
def consume_voucher(body: ConsumeBody) -> JSONResponse:
    voucher_code = body.voucher_code or body.voucher or _body_value(body, "凭单编号", "voucherCode")
    try:
        result = exchange_service.consume(
            voucher_code=str(voucher_code or ""),
            workbench_id=_workbench_id(body),
            workbench_name=body.workbench_name,
            prediction_ref=_pred_ref(body),
            decision=body.decision or body.decision_type or ("更正" if body.final_category or body.category else "维持"),
            final_category=body.final_category or body.category,
            opinion=body.opinion or body.remark,
            offline=body.offline,
        )
    except ExchangeNotFoundError as exc:
        return _not_found(exc)
    except ExchangeRuleError as exc:
        return _rule_error(exc)
    return JSONResponse(status_code=200, content=result)


# ---------------------------------------------------------------------------
# 领取记录 / 办理资格 / 决定 / 事件
# ---------------------------------------------------------------------------

@router.get("/claims")
def list_claims(
    workbench_id: str | None = Query(default=None),
    voucher_code: str | None = Query(default=None),
    package_id: str | None = Query(default=None),
) -> dict[str, Any]:
    rows = exchange_service.repo.list_claims(
        workbench_id=workbench_id, voucher_code=voucher_code, package_id=package_id
    )
    return {"items": [exchange_service.claim_view(c) for c in rows], "total": len(rows)}


@router.get("/claims/{claim_id}")
def get_claim(claim_id: str) -> JSONResponse:
    claim = exchange_service.repo.get_claim(claim_id)
    if claim is None:
        return _not_found(ExchangeNotFoundError("CLAIM_NOT_FOUND", f"领取记录 {claim_id} 不存在"))
    return JSONResponse(status_code=200, content={"ok": True, "claim": exchange_service.claim_view(claim)})


@router.get("/decisions")
def list_decisions(voucher_code: str | None = Query(default=None),
                   package_id: str | None = Query(default=None)) -> dict[str, Any]:
    rows = exchange_service.repo.list_decisions(voucher_code=voucher_code, package_id=package_id)
    return {"items": [exchange_service.decision_view(d) for d in rows], "total": len(rows)}


@router.get("/events")
def list_events(package_id: str | None = Query(default=None),
                limit: int = Query(default=200, ge=1, le=1000)) -> dict[str, Any]:
    return {"items": exchange_service.repo.list_events(package_id=package_id, limit=limit)}
