"""资源争用锁。"""
from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user
from db import audit, canon_addr, connect, row_to_dict, rows_to_list

router = APIRouter(prefix="/api/locks", tags=["locks"])

# 「同址双票互斥」锁键：以提案 + 归一地址为唯一资源，后到者只许留争用痕。
UNIQ_LOCK_NAME = "同址双票互斥"


def uniq_lock_key(proposal_id: int, address: str) -> str:
    return f"{UNIQ_LOCK_NAME}:{proposal_id}:{canon_addr(address)}"


class LockBody(BaseModel):
    resource_key: str
    reason: str = ""


def try_acquire(conn, resource_key: str, holder: str, reason: str = "") -> bool:
    existing = conn.execute(
        "SELECT * FROM resource_locks WHERE resource_key=?", (resource_key,)
    ).fetchone()
    if existing and existing["holder"] != holder:
        return False
    if existing:
        return True
    conn.execute(
        "INSERT INTO resource_locks(resource_key,holder,reason,created_at) VALUES(?,?,?,?)",
        (resource_key, holder, reason, time.time()),
    )
    return True


def release(conn, resource_key: str, holder: str | None = None) -> None:
    if holder:
        conn.execute(
            "DELETE FROM resource_locks WHERE resource_key=? AND holder=?",
            (resource_key, holder),
        )
    else:
        conn.execute("DELETE FROM resource_locks WHERE resource_key=?", (resource_key,))


def record_ballot_contention(
    conn,
    proposal_id: int,
    address: str,
    code: str,
    reason: str,
    actor: str,
) -> None:
    """败方零正式：只落争用/拒写痕（争用表 + 审计），不动正式票面。"""
    addr = canon_addr(address)
    detail = (
        f"{UNIQ_LOCK_NAME} 提案={proposal_id} 地址={addr} "
        f"票号={code} {reason}"
    )
    conn.execute(
        "INSERT INTO ballot_contention(code,proposal_id,address,reason,detail,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (code, proposal_id, addr, reason, detail, time.time()),
    )
    audit(conn, actor, "ballot.contend", code, detail)


@contextmanager
def ballot_uniq_guard(conn, proposal_id: int, address: str, code: str, actor: str):
    """「同址双票互斥」：同提案同归一地址同一时刻只放行一路正式写。

    以 UNIQUE(resource_key) 做原子互斥；后到者不落正式票面，
    只由调用方写争用痕。放行时 yield True，争用时 yield False。
    无论正常放行、拒写还是抛错，互斥锁都在本请求内核销，
    不得遗留堵死同址后续核验。
    """
    key = uniq_lock_key(proposal_id, address)
    try:
        conn.execute(
            "INSERT INTO resource_locks(resource_key,holder,reason,created_at) "
            "VALUES(?,?,?,?)",
            (key, actor, UNIQ_LOCK_NAME, time.time()),
        )
    except sqlite3.IntegrityError:
        conn.rollback()
        yield False
        return
    try:
        yield True
    finally:
        release(conn, key, actor)
        conn.commit()


@router.get("")
def list_locks(user=Depends(current_user)):
    with connect() as conn:
        return rows_to_list(conn.execute("SELECT * FROM resource_locks ORDER BY id DESC").fetchall())


@router.post("/acquire")
def acquire_lock(body: LockBody, user=Depends(current_user)):
    with connect() as conn:
        ok = try_acquire(conn, body.resource_key, user["username"], body.reason)
        if not ok:
            row = conn.execute(
                "SELECT * FROM resource_locks WHERE resource_key=?", (body.resource_key,)
            ).fetchone()
            raise HTTPException(409, f"资源已被占用：{row['holder']}")
        audit(conn, user["username"], "lock.acquire", body.resource_key, body.reason)
        conn.commit()
        return {"ok": True, "resource_key": body.resource_key}


@router.post("/release")
def release_lock(body: LockBody, user=Depends(current_user)):
    with connect() as conn:
        release(conn, body.resource_key, user["username"])
        audit(conn, user["username"], "lock.release", body.resource_key, body.reason)
        conn.commit()
        return {"ok": True}
