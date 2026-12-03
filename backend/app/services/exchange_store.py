"""复核交换材料包的持久化仓储。

材料包是“导出即冻结”的不可变凭证：material 保存导出时打包的原始材料文件文本，
之后任何重复下载都返回同一份字节；凭单、领取记录、离线交回决定各自落表，
保证冲突判定与办理资格核对有完整、可查的轨迹。
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from app.store import store


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class ExchangeStore:
    """与主仓库共用同一个 sqlite 文件，但使用独立的交换领域表。"""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else store.path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS ex_packages (
                    package_id TEXT PRIMARY KEY,
                    idempotency_key TEXT UNIQUE,
                    prediction_id INTEGER,
                    prediction_code TEXT NOT NULL,
                    case_code TEXT,
                    material TEXT NOT NULL,
                    file_sha256 TEXT NOT NULL,
                    content_sha256 TEXT NOT NULL,
                    material_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    operator TEXT,
                    export_ref TEXT,
                    note TEXT,
                    created_at TEXT NOT NULL,
                    download_count INTEGER NOT NULL DEFAULT 0,
                    last_download_at TEXT
                );
                CREATE TABLE IF NOT EXISTS ex_vouchers (
                    voucher_code TEXT PRIMARY KEY,
                    token TEXT NOT NULL,
                    package_id TEXT NOT NULL,
                    prediction_code TEXT NOT NULL,
                    case_code TEXT,
                    model_version TEXT,
                    category TEXT,
                    status TEXT NOT NULL,
                    claim_id TEXT,
                    created_at TEXT NOT NULL,
                    claimed_at TEXT,
                    settled_at TEXT
                );
                CREATE TABLE IF NOT EXISTS ex_claims (
                    claim_id TEXT PRIMARY KEY,
                    voucher_code TEXT NOT NULL,
                    package_id TEXT NOT NULL,
                    prediction_code TEXT NOT NULL,
                    case_code TEXT,
                    workbench_id TEXT NOT NULL,
                    workbench_name TEXT,
                    qualification TEXT NOT NULL,
                    status TEXT NOT NULL,
                    review_id INTEGER,
                    material_file_sha256 TEXT,
                    claimed_at TEXT NOT NULL,
                    returned_at TEXT
                );
                CREATE TABLE IF NOT EXISTS ex_decisions (
                    decision_id TEXT PRIMARY KEY,
                    voucher_code TEXT NOT NULL,
                    package_id TEXT NOT NULL,
                    claim_id TEXT,
                    workbench_id TEXT,
                    target_prediction_code TEXT,
                    decision TEXT,
                    final_category TEXT,
                    opinion TEXT,
                    offline INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL,
                    code TEXT,
                    message TEXT,
                    existing_review_id INTEGER,
                    review_id INTEGER,
                    created_at TEXT NOT NULL,
                    processed_at TEXT
                );
                CREATE TABLE IF NOT EXISTS ex_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    actor TEXT,
                    event_type TEXT NOT NULL,
                    package_id TEXT,
                    voucher_code TEXT,
                    detail TEXT
                );
                """
            )

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    # ---------- 材料包 ----------

    def insert_package(self, pkg: dict[str, Any]) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                """INSERT INTO ex_packages (
                    package_id, idempotency_key, prediction_id, prediction_code,
                    case_code, material, file_sha256, content_sha256, material_name,
                    status, operator, export_ref, note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    pkg["package_id"], pkg.get("idempotency_key"), pkg.get("prediction_id"),
                    pkg["prediction_code"], pkg.get("case_code"), pkg["material"],
                    pkg["file_sha256"], pkg["content_sha256"], pkg["material_name"],
                    pkg["status"], pkg.get("operator"), pkg.get("export_ref"),
                    pkg.get("note"), pkg["created_at"],
                ),
            )

    def update_package(self, package_id: str, **fields: Any) -> None:
        if not fields:
            return
        columns = ", ".join(f"{key}=?" for key in fields)
        with closing(self.connect()) as db, db:
            db.execute(
                f"UPDATE ex_packages SET {columns} WHERE package_id=?",
                (*fields.values(), package_id),
            )

    def get_package(self, package_id: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM ex_packages WHERE package_id=?", (package_id,)
            ).fetchone()
        return dict(row) if row else None

    def get_package_by_idempotency(self, key: str) -> dict[str, Any] | None:
        if not key:
            return None
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM ex_packages WHERE idempotency_key=?", (key,)
            ).fetchone()
        return dict(row) if row else None

    def find_package_for_prediction(self, prediction_code: str) -> dict[str, Any] | None:
        """同一预测的原始包：中断重取/重复导出都回到最早那份原包。"""
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM ex_packages WHERE prediction_code=? ORDER BY rowid ASC LIMIT 1",
                (prediction_code,),
            ).fetchone()
        return dict(row) if row else None

    def list_packages(
        self,
        *,
        prediction_code: str | None = None,
        case_code: str | None = None,
        status: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM ex_packages WHERE 1=1"
        params: list[Any] = []
        if prediction_code:
            sql += " AND prediction_code=?"
            params.append(prediction_code)
        if case_code:
            sql += " AND case_code=?"
            params.append(case_code)
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY rowid DESC LIMIT ?"
        params.append(limit)
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(sql, params).fetchall()]

    def record_download(self, package_id: str, ts: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "UPDATE ex_packages SET download_count=download_count+1, last_download_at=? "
                "WHERE package_id=?",
                (ts, package_id),
            )

    def max_package_seq(self) -> int:
        with closing(self.connect()) as db:
            row = db.execute("SELECT COUNT(*) AS c FROM ex_packages").fetchone()
        return int(row["c"])

    # ---------- 凭单 ----------

    def insert_voucher(self, voucher: dict[str, Any]) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                """INSERT INTO ex_vouchers (
                    voucher_code, token, package_id, prediction_code, case_code,
                    model_version, category, status, claim_id, created_at,
                    claimed_at, settled_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    voucher["voucher_code"], voucher["token"], voucher["package_id"],
                    voucher["prediction_code"], voucher.get("case_code"),
                    voucher.get("model_version"), voucher.get("category"),
                    voucher["status"], voucher.get("claim_id"), voucher["created_at"],
                    voucher.get("claimed_at"), voucher.get("settled_at"),
                ),
            )

    def get_voucher(self, voucher_code: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM ex_vouchers WHERE voucher_code=?", (voucher_code,)
            ).fetchone()
        return dict(row) if row else None

    def get_voucher_by_package(self, package_id: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM ex_vouchers WHERE package_id=? ORDER BY rowid ASC LIMIT 1",
                (package_id,),
            ).fetchone()
        return dict(row) if row else None

    def list_vouchers(
        self, *, package_id: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM ex_vouchers WHERE 1=1"
        params: list[Any] = []
        if package_id:
            sql += " AND package_id=?"
            params.append(package_id)
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY rowid DESC"
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(sql, params).fetchall()]

    def update_voucher(self, voucher_code: str, **fields: Any) -> None:
        if not fields:
            return
        columns = ", ".join(f"{key}=?" for key in fields)
        with closing(self.connect()) as db, db:
            db.execute(
                f"UPDATE ex_vouchers SET {columns} WHERE voucher_code=?",
                (*fields.values(), voucher_code),
            )

    # ---------- 领取记录 / 办理资格 ----------

    def insert_claim(self, claim: dict[str, Any]) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                """INSERT INTO ex_claims (
                    claim_id, voucher_code, package_id, prediction_code, case_code,
                    workbench_id, workbench_name, qualification, status, review_id,
                    material_file_sha256, claimed_at, returned_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    claim["claim_id"], claim["voucher_code"], claim["package_id"],
                    claim["prediction_code"], claim.get("case_code"),
                    claim["workbench_id"], claim.get("workbench_name"),
                    _dumps(claim["qualification"]), claim["status"], claim.get("review_id"),
                    claim.get("material_file_sha256"), claim["claimed_at"],
                    claim.get("returned_at"),
                ),
            )

    def get_claim(self, claim_id: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM ex_claims WHERE claim_id=?", (claim_id,)).fetchone()
        return self._claim_to_dict(row) if row else None

    def get_claim_by_voucher(self, voucher_code: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM ex_claims WHERE voucher_code=? ORDER BY rowid ASC LIMIT 1",
                (voucher_code,),
            ).fetchone()
        return self._claim_to_dict(row) if row else None

    def find_claim(self, voucher_code: str, workbench_id: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM ex_claims WHERE voucher_code=? AND workbench_id=? "
                "ORDER BY rowid ASC LIMIT 1",
                (voucher_code, workbench_id),
            ).fetchone()
        return self._claim_to_dict(row) if row else None

    def list_claims(
        self,
        *,
        workbench_id: str | None = None,
        voucher_code: str | None = None,
        package_id: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM ex_claims WHERE 1=1"
        params: list[Any] = []
        if workbench_id:
            sql += " AND workbench_id=?"
            params.append(workbench_id)
        if voucher_code:
            sql += " AND voucher_code=?"
            params.append(voucher_code)
        if package_id:
            sql += " AND package_id=?"
            params.append(package_id)
        sql += " ORDER BY rowid DESC"
        with closing(self.connect()) as db:
            return [self._claim_to_dict(row) for row in db.execute(sql, params).fetchall()]

    def update_claim(self, claim_id: str, **fields: Any) -> None:
        if not fields:
            return
        if "qualification" in fields and not isinstance(fields["qualification"], str):
            fields["qualification"] = _dumps(fields["qualification"])
        columns = ", ".join(f"{key}=?" for key in fields)
        with closing(self.connect()) as db, db:
            db.execute(
                f"UPDATE ex_claims SET {columns} WHERE claim_id=?",
                (*fields.values(), claim_id),
            )

    @staticmethod
    def _claim_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        raw = data.get("qualification")
        try:
            data["qualification"] = json.loads(raw) if raw else {}
        except (TypeError, json.JSONDecodeError):
            data["qualification"] = {"raw": raw}
        return data

    # ---------- 交回决定 ----------

    def insert_decision(self, decision: dict[str, Any]) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                """INSERT INTO ex_decisions (
                    decision_id, voucher_code, package_id, claim_id, workbench_id,
                    target_prediction_code, decision, final_category, opinion,
                    offline, status, code, message, existing_review_id, review_id,
                    created_at, processed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    decision["decision_id"], decision["voucher_code"],
                    decision["package_id"], decision.get("claim_id"),
                    decision.get("workbench_id"), decision.get("target_prediction_code"),
                    decision.get("decision"), decision.get("final_category"),
                    decision.get("opinion"), 1 if decision.get("offline", True) else 0,
                    decision["status"], decision.get("code"), decision.get("message"),
                    decision.get("existing_review_id"), decision.get("review_id"),
                    decision["created_at"], decision.get("processed_at"),
                ),
            )

    def get_decision(self, decision_id: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM ex_decisions WHERE decision_id=?", (decision_id,)
            ).fetchone()
        return dict(row) if row else None

    def list_decisions(
        self, *, voucher_code: str | None = None, package_id: str | None = None
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM ex_decisions WHERE 1=1"
        params: list[Any] = []
        if voucher_code:
            sql += " AND voucher_code=?"
            params.append(voucher_code)
        if package_id:
            sql += " AND package_id=?"
            params.append(package_id)
        sql += " ORDER BY rowid DESC"
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(sql, params).fetchall()]

    # ---------- 事件审计 ----------

    def add_event(
        self,
        event_type: str,
        *,
        ts: str,
        actor: str | None = None,
        package_id: str | None = None,
        voucher_code: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO ex_events (ts, actor, event_type, package_id, voucher_code, detail) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (ts, actor, event_type, package_id, voucher_code,
                 _dumps(detail or {})),
            )

    def list_events(self, *, package_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        sql = "SELECT * FROM ex_events WHERE 1=1"
        params: list[Any] = []
        if package_id:
            sql += " AND package_id=?"
            params.append(package_id)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with closing(self.connect()) as db:
            rows = [dict(row) for row in db.execute(sql, params).fetchall()]
        for row in rows:
            try:
                row["detail"] = json.loads(row.get("detail") or "{}")
            except json.JSONDecodeError:
                pass
        return rows


exchange_store = ExchangeStore()
