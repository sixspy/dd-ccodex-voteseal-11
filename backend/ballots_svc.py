"""投票。"""
from __future__ import annotations

import sqlite3
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from auth import current_user, require_roles
from db import audit, canon_addr, connect, dedup_tally, row_to_dict, rows_to_list
from locks import ballot_uniq_guard, record_ballot_contention
from policies import assert_proposal_status

router = APIRouter(prefix="/api/ballots", tags=["ballots"])


class BallotIn(BaseModel):
    code: str
    proposal_id: int
    voter: str
    choice: str = Field(pattern="^(yes|no|abstain)$")
    note: str = ""


@router.get("")
def list_ballots(proposal_id: int | None = None, user=Depends(current_user)):
    with connect() as conn:
        if proposal_id:
            rows = conn.execute(
                "SELECT * FROM ballots WHERE proposal_id=? ORDER BY id", (proposal_id,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM ballots ORDER BY id DESC LIMIT 200").fetchall()
        return rows_to_list(rows)


def _contend(conn, body: BallotIn, address: str, reason: str, actor: str) -> None:
    """败方零正式：只落争用/拒写痕，不改写正式票面。"""
    record_ballot_contention(conn, body.proposal_id, address, body.code, reason, actor)
    conn.commit()


@router.post("")
def cast_ballot(body: BallotIn, user=Depends(require_roles("admin", "delegate"))):
    address = canon_addr(body.voter)
    with connect() as conn:
        prop = conn.execute("SELECT * FROM proposals WHERE id=?", (body.proposal_id,)).fetchone()
        assert_proposal_status(prop, "voting")
        if prop["voting_ends_at"] and time.time() > prop["voting_ends_at"]:
            raise HTTPException(409, "投票已截止")

        # 「同址双票互斥」：同提案同归一地址同一时刻只放行一路正式写。
        with ballot_uniq_guard(conn, body.proposal_id, address, body.code, user["username"]) as ok:
            if not ok:
                _contend(conn, body, address, "争用：同址并发第二票不许落正式", user["username"])
                raise HTTPException(409, "同址双票互斥：同提案同地址已有一笔正式票")

            # 先到者：同提案同归一地址已有正式票则整笔拒写，只留争用痕。
            if conn.execute(
                "SELECT 1 FROM ballots WHERE proposal_id=? AND lower(trim(voter))=?",
                (body.proposal_id, address),
            ).fetchone():
                _contend(conn, body, address, "拒写：同址第二次投票不许覆盖选择", user["username"])
                raise HTTPException(409, "同址双票互斥：该地址对同提案已投正式票")

            row = conn.execute(
                "SELECT * FROM snapshot_rows WHERE snapshot_id=? AND lower(trim(address))=?",
                (prop["snapshot_id"], address),
            ).fetchone()
            if not row or row["power"] <= 0:
                # 资格失败不属于「同址双票互斥」，只走普通审计，不污染争用痕。
                audit(conn, user["username"], "ballot.reject", body.code, "快照中无投票权")
                conn.commit()
                raise HTTPException(409, "快照中无投票权")
            power = float(row["power"])
            try:
                conn.execute(
                    "INSERT INTO ballots(code,proposal_id,voter,choice,power,created_at,note) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (body.code, body.proposal_id, address, body.choice, power, time.time(), body.note),
                )
            except sqlite3.IntegrityError as exc:
                # 唯一闸兜底：即便互斥失效，正式票也不得双落。
                conn.rollback()
                if "code" in str(exc):
                    # 票号撞车与本址双票无关，不得套「同址双票互斥」痕。
                    raise HTTPException(409, "票号已存在")
                _contend(conn, body, address, "拒写：唯一闸拦截同址双票", user["username"])
                raise HTTPException(409, "同址双票互斥：该地址对同提案已投正式票")
            # 正式票面按去重口径重算，绝不叠加同址第二笔。
            yes, no, abstain = dedup_tally(conn, body.proposal_id)
            conn.execute(
                "UPDATE proposals SET yes_power=?, no_power=?, abstain_power=? WHERE id=?",
                (yes, no, abstain, body.proposal_id),
            )
            audit(conn, user["username"], "ballot.cast", body.code, f"{body.choice}:{power}")
            conn.commit()
        return row_to_dict(conn.execute("SELECT * FROM ballots WHERE code=?", (body.code,)).fetchone())
