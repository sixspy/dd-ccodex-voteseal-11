"""voteseal-11 失败测乙：法定人数页把双票当成双倍出席假绿。

复现链起笔：同提案同地址二次投票。
红测口径：同一快照地址对同一提案连投两次，法定人数/通过线口径
必须按去重后的正式票面测算，禁止把同址双票算成双倍出席。
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def ctx(tmp_path_factory):
    import db as dbmod
    from app import app

    original = dbmod.DB_PATH
    dbmod.DB_PATH = tmp_path_factory.mktemp("feat_bal_uniq_fake") / "fake.db"
    dbmod.init_db()
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, dbmod
    dbmod.DB_PATH = original


def login(client, username="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _delegate_power(dbmod, address):
    with dbmod.connect() as conn:
        row = conn.execute("SELECT voting_power FROM delegates WHERE address=?", (address,)).fetchone()
        return float(row["voting_power"]) if row else 0.0


def test_quorum_does_not_count_same_address_twice(ctx):
    client, dbmod = ctx
    headers = login(client)

    # 快照里同址大小写变体：冻结后同址应归一为一行。
    r = client.post(
        "/api/power/delegates",
        headers=headers,
        json={"address": "0xccc3", "display_name": "南苑金库-小写", "voting_power": 600},
    )
    assert r.status_code == 200, r.text

    stamp = time.time_ns()
    r = client.post(
        "/api/snapshots",
        headers=headers,
        json={"code": f"SNAP-UF-{stamp}", "council_id": 2, "block_label": f"uf-{stamp}"},
    )
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    client.post(f"/api/snapshots/{sid}/freeze", headers=headers)

    r = client.post(
        "/api/proposals",
        headers=headers,
        json={
            "code": f"PROP-UF-{stamp}",
            "council_id": 2,
            "title": "同址双票法定人数测",
            "body": "同案双票假绿",
            "calldata_digest": f"cd_uf_{stamp}",
        },
    )
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    client.post(
        f"/api/proposals/{pid}/publish",
        headers=headers,
        json={"snapshot_id": sid, "voting_secs": 600},
    )

    base_power = _delegate_power(dbmod, "0xCCC3")
    assert base_power == 600

    for tag, voter, choice in (("A", "0xccc3", "yes"), ("B", "0xCCC3", "yes")):
        r = client.post(
            "/api/ballots",
            headers=headers,
            json={
                "code": f"BAL-UF-{tag}-{time.time_ns()}",
                "proposal_id": pid,
                "voter": voter,
                "choice": choice,
            },
        )
        # 首票正式；第二票（同址大小写变体）实为同址第二票，必须被拒。
        if tag == "A":
            assert r.status_code == 200, r.text
        else:
            assert r.status_code == 409, r.text

    # 失败测乙核心：法定人数页不得把双票当双倍出席。
    preview = client.get(f"/api/quorum/preview/{pid}", headers=headers).json()
    assert preview["cast_power"] == 600, preview
    assert preview["turnout_bps"] == int((600 / 3200) * 10000), preview
    assert preview["quorum_reached"] is False, preview

    matrix = client.get("/api/quorum/council/2/matrix", headers=headers).json()
    item = next(x for x in matrix["items"] if x["proposal_id"] == pid)
    assert item["yes_power"] == 600, item
    assert item["quorum_reached"] is False, item
    assert item["would_pass"] is False, item

    # 计票服务同口径：只有 600 票权，远未达法定人数，不得判过。
    prop = client.get(f"/api/proposals/{pid}", headers=headers).json()
    assert prop["yes_power"] == 600, prop
