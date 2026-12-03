#!/usr/bin/env python3
"""S11 复核交换材料包 全场景验收脚本（stdlib only）。

按任务叙述顺序驱动 HTTP 接口：
A. 选定预测导出材料包（模型类别/原文依据/凭单）→ 幂等重取/原包查证 → 重复下载一致
   → 打开核对版本/类别/原文 → 独立工作台领取凭单取得资格 → 同案另一预测身份不一致
   → 另一专员先完成生效更正 → 迟到离线决定被冲突拒收且不改写首份结果 → 资格可查
B. 回包丢失后列表/重取原包并重新下载 → 另一案件凭单正常接续办结
另覆盖多前缀别名与预测行动作入口。
"""
from __future__ import annotations

import hashlib
import json
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:8000"
FAILURES: list[str] = []
CHECKS = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    tag = "PASS" if cond else "FAIL"
    print(f"[{tag}] {name}" + (f" -- {detail}" if detail and not cond else ""))
    if not cond:
        FAILURES.append(f"{name} {detail}")


def call(method: str, path: str, body=None, raw: bool = False):
    # 允许查询串里直接写中文（如 status=已确认），按 URL 规则百分号编码。
    path = urllib.parse.quote(path, safe="/?&=:%+")
    url = BASE + path
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = resp.read()
            status = resp.status
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        status = exc.code
        hdrs = {k.lower(): v for k, v in exc.headers.items()}
    if raw:
        return status, payload, hdrs
    try:
        return status, json.loads(payload.decode("utf-8")), hdrs
    except Exception:
        return status, payload.decode("utf-8", "replace"), hdrs


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def main() -> int:
    # ============ 场景 A：冲突案例 CASE-S11-A / PRED-S11-A1 ============
    status, health, _ = call("GET", "/api/health")
    check("健康检查", status == 200 and health.get("ok") is True, str(health))

    # 1. 导出选定的一笔预测（记录 id=4 = PRED-S11-A1）
    status, res, _ = call("POST", "/api/exchange/packages", {
        "prediction_id": 4, "operator": "导出专员-林岚", "idempotency_key": "s11-exp-a-001",
    })
    check("导出材料包接口 200", status == 200, f"status={status}")
    check("导出返回 ok", isinstance(res, dict) and res.get("ok") is True, str(res)[:300])
    pkg_a = res.get("package") if isinstance(res, dict) else None
    # create 返回是扁平 + package？路由 content={"ok":True,"message":...,"**result"}，result 含 package?
    # service.create_package 返回 package_view(...)，其本身就是包视图（含 package_id 等，无 package 嵌套）。
    pkg_a = pkg_a or res
    pid_a = pkg_a.get("package_id")
    voucher_a = (pkg_a.get("voucher") or {}).get("voucher_code")
    check("生成材料包编号", bool(pid_a), str(res)[:300])
    check("生成归因交换凭单", bool(voucher_a), str(pkg_a.get("voucher")))
    mat = pkg_a.get("material") or {}
    sel = mat.get("选定预测") or {}
    ev = mat.get("原文依据") or {}
    check("材料保留模型类别", sel.get("模型类别") == "物流延误-丢件赔付", str(sel))
    check("材料保留模型版本", sel.get("模型版本") == "ATTR-CLS-v2.4.1", str(sel))
    check("材料保留原文依据", "蓝牙耳机" in ev.get("原文", "") and "驿站查无此件" in ev.get("原文", ""), str(ev)[:200])
    check("材料保留导出时解释", "丢件赔付" in mat.get("导出时解释", ""), mat.get("导出时解释", "")[:200])
    check("凭单绑定指定预测", (mat.get("归因交换凭单") or {}).get("绑定预测编号") == "PRED-S11-A1",
          str(mat.get("归因交换凭单")))
    check("材料含完整性哈希", bool((mat.get("完整性") or {}).get("内容哈希")), str(mat.get("完整性")))

    # 2. 相同幂等键重试（导出中断重取）→ 同一原包
    status, res2, _ = call("POST", "/api/exchange/packages", {
        "prediction_id": 4, "idempotency_key": "s11-exp-a-001",
    })
    pid_a_retry = res2.get("package_id") or (res2.get("package") or {}).get("package_id")
    check("幂等键重试回到原包", res2.get("reused") is True and pid_a_retry == pid_a,
          f"{pid_a} vs {pid_a_retry} reused={res2.get('reused')}")

    # 3. 无键重复导出 / 中断后按预测重取 → 仍回到最早原包
    status, res3, _ = call("POST", "/api/exchange/packages", {"prediction_id": "PRED-S11-A1"})
    pid_a_nat = res3.get("package_id") or (res3.get("package") or {}).get("package_id")
    check("按预测重取支持原包查证", res3.get("reused") is True and pid_a_nat == pid_a,
          f"{pid_a} vs {pid_a_nat}")

    # 4. 已发出材料包可重新查到导出时实际包含的解释
    status, detail, _ = call("GET", f"/api/exchange/packages/{pid_a}")
    dpk = detail.get("package") or {}
    dmat = dpk.get("material") or {}
    check("包详情可重查冻结解释", "驿站查无此件" in ((dmat.get("原文依据") or {}).get("原文") or "")
          and bool(dmat.get("导出时解释")), str(detail)[:300])
    check("包详情含凭单与领取列表", bool(dpk.get("voucher")) and isinstance(dpk.get("claims"), list), str(dpk)[:200])

    # 5. 下载材料文件，两次字节一致且与记录哈希一致（重新下载仍是原始材料）
    s1, b1, h1 = call("GET", f"/api/exchange/packages/{pid_a}/material", raw=True)
    s2, b2, h2 = call("GET", f"/api/exchange/packages/{pid_a}/download", raw=True)
    check("材料下载 200", s1 == 200 and s2 == 200, f"{s1}/{s2}")
    check("两次下载字节完全一致", b1 == b2 and sha(b1) == dpk.get("file_sha256"),
          f"{sha(b1)[:16]} vs {dpk.get('file_sha256','')[:16]}")
    check("下载响应带材料哈希头", h1.get("x-material-sha256") == dpk.get("file_sha256"), str(h1.get("x-material-sha256")))
    downloaded = json.loads(b1.decode("utf-8"))
    check("下载文件即材料信封", downloaded.get("材料包编号") == pid_a)

    # 6. 打开已打包材料核对实际模型版本/类别/原文（回传文件校验）
    status, ver, _ = call("POST", "/api/exchange/material/verify", {"material": downloaded})
    check("材料校验通过", ver.get("verified") is True, str(ver)[:400])
    cc = ver.get("current_cross_check") or {}
    mismatches = [f for f in cc.get("fields", []) if not f.get("一致")]
    check("核对实际模型版本/类别/原文全部一致", cc.get("found") and not mismatches,
          f"mismatches={mismatches}")
    check("回传材料与库内原包同一", ver.get("original_material_identical") is True, str({k: ver.get(k) for k in ('file_hash_matches_original','original_material_identical')}))

    status, opened, _ = call("GET", f"/api/exchange/packages/{pid_a}/open")
    check("open 接口核对一致", opened.get("ok") and (opened.get("verification") or {}).get("consistent") is True,
          str(opened)[:400])

    # 7. 接收独立工作台领取凭单（断线前）
    wb1 = "WB-INDEP-01"
    status, claim_res, _ = call("POST", f"/api/exchange/vouchers/{voucher_a}/claim", {
        "workbench_id": wb1, "workbench_name": "独立接收工作台-甲",
    })
    check("凭单领取 ok", claim_res.get("ok") is True, str(claim_res)[:400])
    claim_a = claim_res.get("claim") or {}
    qlf = claim_res.get("qualification") or claim_a.get("qualification") or {}
    claim_id_a = claim_a.get("claim_id")
    check("生成领取记录", bool(claim_id_a), str(claim_res)[:300])
    check("领取取得绑定该预测的办理资格",
          qlf.get("绑定预测编号") == "PRED-S11-A1" and qlf.get("授权工作台") == wb1
          and qlf.get("资格类型") == "归因交换复核办理资格", str(qlf))
    review_task_id = claim_res.get("review_id") or claim_a.get("review_id")
    check("领取任务录入人工复核模块", bool(review_task_id), str(claim_res)[:300])
    status, rv_list, _ = call("GET", "/api/review?size=200")
    task_rows = [r for r in rv_list.get("items", []) if r.get("id") == review_task_id]
    check("人工复核列表含凭单领取任务且关联包/凭单",
          bool(task_rows) and task_rows[0].get("材料包编号") == pid_a
          and task_rows[0].get("凭单编号") == voucher_a
          and task_rows[0].get("交换预测编号") == "PRED-S11-A1",
          str(task_rows[:1]))

    # 重复领取（同一工作台）幂等
    status, claim_rep, _ = call("POST", f"/api/exchange/vouchers/{voucher_a}/claim", {"workbench_id": wb1})
    check("同工作台重复领取返回原记录", claim_rep.get("reused") is True
          and (claim_rep.get("claim") or {}).get("claim_id") == claim_id_a, str(claim_rep)[:200])

    # 8. 凭单用于同案另一预测 PRED-S11-A2 (id=5) → 身份不一致
    status, mis, _ = call("POST", f"/api/exchange/vouchers/{voucher_a}/decisions", {
        "workbench_id": wb1, "prediction_id": 5, "decision": "维持",
    })
    check("同案另一预测交回被指身份不一致", mis.get("ok") is False
          and mis.get("code") == "IDENTITY_MISMATCH_SAME_CASE", str(mis)[:400])
    check("身份不一致文案含两个预测编号",
          "PRED-S11-A1" in mis.get("message", "") and "PRED-S11-A2" in mis.get("message", ""),
          mis.get("message", ""))
    status, mis2, _ = call("POST", "/api/exchange/consume", {
        "voucher_code": voucher_a, "workbench_id": wb1, "prediction_id": "PRED-S11-A2",
    })
    check("consume 对同案另一预测同样拦截", mis2.get("ok") is False
          and str(mis2.get("code", "")).startswith("IDENTITY_MISMATCH"), str(mis2)[:300])
    status, idchk, _ = call("POST", f"/api/exchange/vouchers/{voucher_a}/identity-check",
                             {"workbench_id": wb1, "prediction_id": 4})
    check("正确预测身份核对通过", idchk.get("identity_match") is True, str(idchk)[:200])

    # 9. 另一位专员先完成同一案例的更正（走既有人工复核接口）
    status, rv_create, _ = call("POST", "/api/review", {"values": {
        "预测编号": "PRED-S11-A1",
        "复核人员": "复核专员-周珩",
        "复核意见": "核对原文、驿站记录与签收轨迹，确认包裹丢件，维持丢件赔付归因并生效",
        "最终类别": "物流延误-丢件赔付（生效更正）",
    }})
    check("专员登记复核 ok", rv_create.get("ok") is True, str(rv_create)[:300])
    specialist_review_id = (rv_create.get("entry") or {}).get("id")
    status, rv_action, _ = call("POST", f"/api/review/{specialist_review_id}/actions", {"action": "确认复核"})
    check("专员确认复核成功", rv_action.get("ok") is True, str(rv_action)[:400])
    status, pred4, _ = call("GET", "/api/prediction/4")
    check("生效复核回写预测状态/类别", pred4.get("status") == "已确认"
          and pred4.get("预测类别") == "物流延误-丢件赔付（生效更正）", str({k: pred4.get(k) for k in ('status','预测类别')}))

    # 10. 接收工作台断线后联网，迟到的旧动作（离线决定回执）交回
    status, late, _ = call("POST", f"/api/exchange/vouchers/{voucher_a}/decisions", {
        "workbench_id": wb1,
        "decision": "更正",
        "final_category": "物流延误-派送异常（迟到旧动作）",
        "opinion": "接收台离线期间作出的旧决定，联网补交",
        "offline": True,
    })
    check("迟到旧交回被冲突拒收", late.get("ok") is False and late.get("code") == "EFFECTIVE_REVIEW_EXISTS",
          str(late)[:500])
    check("冲突响应关联首份生效复核", (late.get("existing_review") or {}).get("id") == specialist_review_id,
          str(late.get("existing_review"))[:200])
    check("冲突响应带回实际领取材料/资格", bool((late.get("claim") or {}).get("claim_id"))
          and bool((late.get("claim") or {}).get("qualification")), str(late)[:400])

    # 11. 首份生效结果仍可查看且未被旧包改写
    status, rv_detail, _ = call("GET", f"/api/review/{specialist_review_id}")
    check("首份生效复核仍为已确认且类别未被改写",
          rv_detail.get("status") == "已确认"
          and rv_detail.get("最终类别") == "物流延误-丢件赔付（生效更正）",
          str({k: rv_detail.get(k) for k in ('status','最终类别','复核意见')}))
    status, pred4b, _ = call("GET", "/api/prediction/4")
    check("预测类别未被迟到旧包改写", pred4b.get("预测类别") == "物流延误-丢件赔付（生效更正）",
          pred4b.get("预测类别"))
    status, rv_all, _ = call("GET", "/api/review?size=200&status=已确认")
    ids_confirmed = [r["id"] for r in rv_all.get("items", [])]
    check("生效复核列表包含首份结果", specialist_review_id in ids_confirmed, str(ids_confirmed))

    # 12. 离线接收台实际取得的办理资格仍可核对
    status, claims, _ = call("GET", f"/api/exchange/claims?workbench_id={wb1}")
    wb_claims = [c for c in claims.get("items", []) if c.get("claim_id") == claim_id_a]
    check("按工作台查到领取/资格记录", bool(wb_claims), str(claims)[:300])
    q = wb_claims[0].get("qualification") or {} if wb_claims else {}
    check("资格内容绑定真正领取的材料与预测",
          q.get("绑定材料包") == pid_a and q.get("绑定凭单") == voucher_a
          and q.get("绑定预测编号") == "PRED-S11-A1", str(q))
    status, claim_one, _ = call("GET", f"/api/exchange/claims/{claim_id_a}")
    check("领取记录详情可查", (claim_one.get("claim") or {}).get("workbench_id") == wb1, str(claim_one)[:200])

    # 13. 迟到回执已登记为冲突拒收决定，原包哈希不变
    status, decs, _ = call("GET", f"/api/exchange/decisions?voucher_code={voucher_a}")
    rej = [d for d in decs.get("items", []) if d.get("status") == "冲突拒收"]
    check("迟到决定留痕为冲突拒收", bool(rej) and rej[0].get("code") == "EFFECTIVE_REVIEW_EXISTS", str(decs)[:300])
    s3, b3, _ = call("GET", f"/api/exchange/packages/{pid_a}/material", raw=True)
    check("冲突后重新下载仍是原始材料", s3 == 200 and sha(b3) == dpk.get("file_sha256") == sha(b1),
          f"{sha(b3)[:16]} vs {sha(b1)[:16]}")

    # 14. 非领取工作台交回 → 核对真正领取的材料
    status, wrong_wb, _ = call("POST", f"/api/exchange/vouchers/{voucher_a}/decisions", {
        "workbench_id": "WB-INDEP-99", "decision": "维持",
    })
    check("非实际领取工作台交回被拒", wrong_wb.get("ok") is False
          and wrong_wb.get("code") == "CLAIM_WORKBENCH_MISMATCH", str(wrong_wb)[:300])

    # ============ 场景 B：回包丢失 + 另一案件正常接续 ============
    # 导出 B 案预测 id=6，模拟“导出回包丢失”：用幂等键发起后，客户端靠列表/重取恢复。
    status, res_b1, _ = call("POST", "/api/exchange/packages", {
        "prediction_id": "PRED-S11-B1", "operator": "导出专员-林岚", "idempotency_key": "s11-exp-b-lost",
    })
    pid_b = res_b1.get("package_id")
    voucher_b = (res_b1.get("voucher") or {}).get("voucher_code")
    check("B案材料包已导出", bool(pid_b) and bool(voucher_b), str(res_b1)[:300])

    # 回包丢失：重新查询材料包列表（按预测编号）找回原包
    status, plist, _ = call("GET", "/api/exchange/packages?prediction_code=PRED-S11-B1")
    found = [p for p in plist.get("items", []) if p.get("package_id") == pid_b]
    check("回包丢失后列表可找回原包", plist.get("total", 0) >= 1 and bool(found), str(plist)[:300])
    # 幂等重取同样回到原包
    status, res_b2, _ = call("POST", "/api/exchange/packages", {
        "prediction_id": 6, "idempotency_key": "s11-exp-b-lost",
    })
    check("B案中断重取原包一致", res_b2.get("package_id") == pid_b and res_b2.get("reused") is True,
          f"{pid_b} vs {res_b2.get('package_id')}")
    # 下载原有材料文件
    s4, b4, _ = call("GET", f"/api/exchange/packages/{pid_b}/material", raw=True)
    mat_b = json.loads(b4.decode("utf-8"))
    voucher_b_from_file = (mat_b.get("归因交换凭单") or {}).get("凭单编号")
    check("重新下载B案原始材料且凭单一致", s4 == 200 and voucher_b_from_file == voucher_b,
          f"{voucher_b} vs {voucher_b_from_file}")
    check("B案材料含另一案件原文/类别", "200元话费" in (mat_b.get("原文依据") or {}).get("原文", "")
          and (mat_b.get("选定预测") or {}).get("模型类别") == "账单费用-充值到账异常",
          str(mat_b.get("选定预测")))

    # 在另一个仍可办理的案件上，用凭单正常接续：领取 → 交回更正决定
    wb2 = "WB-INDEP-02"
    status, claim_b, _ = call("POST", f"/api/exchange/vouchers/{voucher_b}/claim", {
        "workbench_id": wb2, "workbench_name": "独立接收工作台-乙",
    })
    check("B案凭单领取成功", claim_b.get("ok") is True, str(claim_b)[:300])
    status, decide_b, _ = call("POST", f"/api/exchange/vouchers/{voucher_b}/decisions", {
        "workbench_id": wb2,
        "decision": "更正",
        "final_category": "账单费用-充值到账异常（差额退补100元）",
        "opinion": "离线核对运营商到账流水：200元充值仅到账100元，同意差额退补并办结",
        "offline": True,
    })
    check("B案凭单正常接续办结", decide_b.get("ok") is True, str(decide_b)[:500])
    check("B案办结生成生效复核", bool((decide_b.get("review") or {}).get("id"))
          and (decide_b.get("review") or {}).get("status") == "已确认", str(decide_b.get("review"))[:200])
    check("B案凭单状态已办结", (decide_b.get("voucher") or {}).get("status") == "已办结",
          str(decide_b.get("voucher"))[:200])
    status, pred6, _ = call("GET", "/api/prediction/6")
    check("B案预测随办结回写已确认/更正类别", pred6.get("status") == "已确认"
          and pred6.get("预测类别") == "账单费用-充值到账异常（差额退补100元）",
          str({k: pred6.get(k) for k in ('status','预测类别')}))
    status, rv_b, _ = call("GET", "/api/review?size=200")
    linked_b = [r for r in rv_b.get("items", []) if r.get("凭单编号") == voucher_b]
    check("人工复核可查B案交换办结记录", any(r.get("status") == "已确认" for r in linked_b),
          str([(r.get('id'), r.get('status'), r.get('凭单编号')) for r in linked_b]))

    # B 案凭单已办结后，其他工作台不能再领
    status, claim_other, _ = call("POST", f"/api/exchange/vouchers/{voucher_b}/claim",
                                  {"workbench_id": "WB-INDEP-03"})
    check("已办结凭单不可被其他工作台领取", claim_other.get("ok") is False, str(claim_other)[:200])

    # ============ 入口别名与通用行动作 ============
    for prefix in ("/api/exchange", "/api/export/exchange", "/api/review/exchange", "/api/export"):
        st, ov, _ = call("GET", f"{prefix}/overview")
        check(f"别名前缀 {prefix}/overview 可用", st == 200 and isinstance(ov, dict) and ov.get("ok") is True,
              f"status={st} body={str(ov)[:120]}")
    st, ep, _ = call("GET", "/api/export/packages?size=10")
    check("/api/export/packages 别名列表", st == 200 and isinstance(ep.get("items"), list), str(ep)[:150])

    # 预测行通用动作入口（前端行内按钮走 POST /api/prediction/{id}/actions）
    st, act, _ = call("POST", "/api/prediction/6/actions", {"action": "导出交换材料包"})
    check("预测行动作导出材料包（已存在→原包复用）",
          act.get("ok") is True and act.get("code") == "EXCHANGE_PACKAGE_CREATED"
          and (act.get("entry") or {}).get("交换材料包", {}).get("材料包编号") == pid_b,
          str(act)[:400])

    # 任意原始样例预测（id=1，占位数据）也能导出，材料三件套齐全
    st, pkg_old, _ = call("POST", "/api/prediction/1/actions", {"action": "导出交换材料包"})
    check("原始预测行动作导出成功", pkg_old.get("ok") is True, str(pkg_old)[:300])
    old_pid = (pkg_old.get("entry") or {}).get("交换材料包", {}).get("材料包编号")
    st, old_detail, _ = call("GET", f"/api/exchange/packages/{old_pid}")
    omat = (old_detail.get("package") or {}).get("material") or {}
    check("任意预测材料含类别/原文/凭单",
          bool((omat.get("选定预测") or {}).get("模型类别"))
          and bool((omat.get("原文依据") or {}).get("原文"))
          and bool((omat.get("归因交换凭单") or {}).get("凭单编号")), str(omat)[:300])

    # 不存在的预测
    st, nf, _ = call("POST", "/api/exchange/packages", {"prediction_id": 99999})
    check("不存在预测返回业务错误", nf.get("ok") is False and nf.get("code") == "PREDICTION_NOT_FOUND", str(nf)[:200])
    st, nf2, _ = call("GET", "/api/exchange/packages/PKG-NOPE")
    check("不存在包详情 404", st == 404 and nf2.get("code") == "PACKAGE_NOT_FOUND", f"status={st}")

    # 概览计数
    st, ov2, _ = call("GET", "/api/exchange/overview")
    check("交换概览计数合理", ov2.get("counts", {}).get("packages", 0) >= 3
          and ov2["counts"]["rejected_decisions"] >= 1
          and ov2["counts"]["accepted_decisions"] >= 1, str(ov2.get("counts")))

    print(f"\n==== {CHECKS - len(FAILURES)}/{CHECKS} checks passed ====")
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print(" -", f)
        return 1
    print("ALL SCENARIO CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
