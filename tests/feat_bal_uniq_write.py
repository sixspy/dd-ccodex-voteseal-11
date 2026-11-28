"""voteseal-11 失败测甲：同提案同地址两行正式选票并存。

复现链起笔：同提案同地址二次投票。
红测口径（甲路径）：同一快照地址对同一提案连投两次，
第二票必须整笔拒写、正式票面零增、只留「同址双票互斥」争用/拒写痕。
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
LOCK_NAME = "同址双票互斥"


@pytest.fixture(scope="module")
def ctx(tmp_path_factory):
    import db as dbmod
    from app import app

    original = dbmod.DB_PATH
    dbmod.DB_PATH = tmp_path_factory.mktemp("feat_bal_uniq_write") / "write.db"
    dbmod.init_db()
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, dbmod
    dbmod.DB_PATH = original


def login(client, username="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def register_case_variant(client, headers, address, power):
    """现场再现：同一地址以大小写变体再次登记，污染快照来源。"""
    r = client.post(
        "/api/power/delegates",
        headers=headers,
        json={"address": address, "display_name": f"{address} 变体", "voting_power": power},
    )
    assert r.status_code == 200, r.text


def make_snapshot(client, headers):
    stamp = time.time_ns()
    r = client.post(
        "/api/snapshots",
        headers=headers,
        json={"code": f"SNAP-UW-{stamp}", "council_id": 1, "block_label": f"uw-{stamp}"},
    )
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    r = client.post(f"/api/snapshots/{sid}/freeze", headers=headers)
    assert r.status_code == 200, r.text
    return sid


def make_voting_proposal(client, headers, snapshot_id):
    stamp = time.time_ns()
    r = client.post(
        "/api/proposals",
        headers=headers,
        json={
            "code": f"PROP-UW-{stamp}",
            "council_id": 1,
            "title": "同址双票互斥写入测",
            "body": "同提案同地址二次投票",
            "calldata_digest": f"cd_uw_{stamp}",
        },
    )
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    r = client.post(
        f"/api/proposals/{pid}/publish",
        headers=headers,
        json={"snapshot_id": snapshot_id, "voting_secs": 600},
    )
    assert r.status_code == 200, r.text
    return pid


def cast(client, headers, code, pid, voter, choice):
    return client.post(
        "/api/ballots",
        headers=headers,
        json={"code": code, "proposal_id": pid, "voter": voter, "choice": choice},
    )


def test_same_address_second_ballot_rejected_with_zero_increment(ctx):
    client, _dbmod = ctx
    headers = login(client)

    register_case_variant(client, headers, "0xbbb2", 800)
    sid = make_snapshot(client, headers)
    pid = make_voting_proposal(client, headers, sid)

    first_code = f"BAL-UW-A-{time.time_ns()}"
    r = cast(client, headers, first_code, pid, "0xBBB2", "yes")
    assert r.status_code == 200, r.text
    assert r.json()["power"] == 800

    second_code = f"BAL-UW-B-{time.time_ns()}"
    r = cast(client, headers, second_code, pid, "0xbbb2", "no")
    assert r.status_code == 409, r.text

    # 失败测甲核心：同提案同地址不得两行正式选票并存，第二票不得覆盖选择。
    ballots = client.get(f"/api/ballots?proposal_id={pid}", headers=headers).json()
    same_addr = [b for b in ballots if b["voter"].strip().lower() == "0xbbb2"]
    assert len(same_addr) == 1, ballots
    assert {b["code"] for b in ballots} == {first_code}
    assert same_addr[0]["choice"] == "yes"

    # 正式票面零增：第二票不落正、不重算、不双计。
    prop = client.get(f"/api/proposals/{pid}", headers=headers).json()
    assert prop["yes_power"] == 800, prop
    assert prop["no_power"] == 0, prop
    assert prop["abstain_power"] == 0, prop

    # 快照服务：同址归一后只写一行，总算力不得被大小写变体放大。
    snap = client.get(f"/api/snapshots/{sid}", headers=headers).json()
    snap_rows = [x for x in snap["rows"] if x["address"].strip().lower() == "0xbbb2"]
    assert len(snap_rows) == 1, snap["rows"]
    assert snap["total_power"] == 3200, snap

    # 审计服务：败方只留争用/拒写痕，写清地址与提案号。
    traces = client.get(
        f"/api/audit/contention?proposal_id={pid}&address=0xbbb2", headers=headers
    ).json()
    assert traces, "第二票拒写后必须留「同址双票互斥」痕"
    assert any(
        second_code in (t.get("detail") or "")
        and f"提案={pid}" in (t.get("detail") or "")
        and "0xbbb2" in (t.get("detail") or "").lower()
        and "拒写" in (t.get("detail") or "")
        for t in traces
    ), traces

    # 锁服务：互斥锁须在请求内核销，不得遗留堵死同址后续核验。
    locks = client.get("/api/locks", headers=headers).json()
    assert not [x for x in locks if x["resource_key"].startswith(LOCK_NAME)], locks
