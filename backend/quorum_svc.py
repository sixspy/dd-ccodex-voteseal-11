"""法定人数与通过线测算。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from auth import current_user
from db import connect, effective_tally, effective_total_power, row_to_dict
from policies import quorum_ok

router = APIRouter(prefix="/api/quorum", tags=["quorum"])


@router.get("/preview/{proposal_id}")
def preview(proposal_id: int, user=Depends(current_user)):
    """按当前票面与议事会阈值预估是否达法定人数 / 是否通过。"""
    with connect() as conn:
        prop = conn.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,)).fetchone()
        if not prop:
            raise HTTPException(404, "提案不存在")
        council = conn.execute(
            "SELECT * FROM councils WHERE id=?", (prop["council_id"],)
        ).fetchone()
        if not council:
            raise HTTPException(404, "议事会不存在")
        snap = None
        if prop["snapshot_id"]:
            snap = conn.execute(
                "SELECT * FROM power_snapshots WHERE id=?", (prop["snapshot_id"],)
            ).fetchone()
        # 同址双票互斥口径：票面与总分母都按地址去重，禁止同址双票当双倍出席。
        total = effective_total_power(conn, snap)
        yes, no, abstain = effective_tally(conn, prop)
        cast = yes + no + abstain
        reached, passed = quorum_ok(
            yes, no, abstain, total, council["quorum_bps"], council["pass_bps"]
        )
        return {
            "proposal": row_to_dict(prop),
            "council": {
                "id": council["id"],
                "code": council["code"],
                "quorum_bps": council["quorum_bps"],
                "pass_bps": council["pass_bps"],
            },
            "total_power": total,
            "cast_power": cast,
            "turnout_bps": int((cast / total) * 10000) if total > 0 else 0,
            "yes_share_bps": int((yes / cast) * 10000) if cast > 0 else 0,
            "quorum_reached": reached,
            "would_pass": passed,
            "gap_to_quorum": max(0.0, total * council["quorum_bps"] / 10000 - cast),
            "gap_to_pass": max(0.0, cast * council["pass_bps"] / 10000 - yes) if cast else None,
        }


@router.get("/council/{council_id}/matrix")
def council_matrix(council_id: int, user=Depends(current_user)):
    """议事会下各提案的法定人数矩阵，供治理页对照。"""
    with connect() as conn:
        council = conn.execute("SELECT * FROM councils WHERE id=?", (council_id,)).fetchone()
        if not council:
            raise HTTPException(404, "议事会不存在")
        props = conn.execute(
            "SELECT * FROM proposals WHERE council_id=? ORDER BY id DESC",
            (council_id,),
        ).fetchall()
        out = []
        for prop in props:
            snap = None
            if prop["snapshot_id"]:
                snap = conn.execute(
                    "SELECT * FROM power_snapshots WHERE id=?",
                    (prop["snapshot_id"],),
                ).fetchone()
            total = effective_total_power(conn, snap)
            yes, no, abstain = effective_tally(conn, prop)
            reached, passed = quorum_ok(
                yes,
                no,
                abstain,
                total,
                council["quorum_bps"],
                council["pass_bps"],
            )
            out.append(
                {
                    "proposal_id": prop["id"],
                    "code": prop["code"],
                    "status": prop["status"],
                    "yes_power": yes,
                    "no_power": no,
                    "abstain_power": abstain,
                    "total_power": total,
                    "quorum_reached": reached,
                    "would_pass": passed,
                }
            )
        return {
            "council_id": council_id,
            "council_code": council["code"],
            "quorum_bps": council["quorum_bps"],
            "pass_bps": council["pass_bps"],
            "items": out,
        }
