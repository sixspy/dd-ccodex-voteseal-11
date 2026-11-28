"""审计查询。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from auth import current_user
from db import canon_addr, connect, rows_to_list

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("")
def list_audit(limit: int = 100, user=Depends(current_user)):
    limit = max(1, min(limit, 500))
    with connect() as conn:
        return rows_to_list(
            conn.execute(
                "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        )


@router.get("/contention")
def list_contention(
    proposal_id: int | None = None,
    address: str | None = None,
    limit: int = 200,
    user=Depends(current_user),
):
    """「同址双票互斥」争用/拒写痕：只读败方痕迹，不含正式票面。"""
    limit = max(1, min(limit, 500))
    sql = [
        "SELECT id, 'contention' AS kind, code, proposal_id, address, reason, detail, created_at",
        "FROM ballot_contention WHERE 1=1",
    ]
    params: list = []
    if proposal_id is not None:
        sql.append("AND proposal_id=?")
        params.append(proposal_id)
    if address is not None:
        sql.append("AND address=?")
        params.append(canon_addr(address))
    sql.append("ORDER BY created_at DESC LIMIT ?")
    params.append(limit)
    with connect() as conn:
        return rows_to_list(conn.execute(" ".join(sql), tuple(params)).fetchall())
