"""voteseal-11 失败测丙：两路「同址双票互斥」无锁双成。

复现链起笔：同提案同地址二次投票。
红测口径：同址并发双票只许一路成功，另一路必须争用拒写；
秘书只核地址与争用痕，验收只看同址互斥。
本模块点名压测：race_ballot_unique。
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]

UNIQ_LOCK_KEY = "同址双票互斥"


@pytest.fixture(scope="module")
def ctx(tmp_path_factory):
    import db as dbmod
    from app import app

    original = dbmod.DB_PATH
    dbmod.DB_PATH = tmp_path_factory.mktemp("feat_bal_uniq_race") / "race.db"
    dbmod.init_db()
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, dbmod
    dbmod.DB_PATH = original


def login(client, username="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def race_ballot_unique(client, sessions, proposal_id, voter, choices=None):
    """同址并发双票压测：同一时刻多路会话对同一提案同一地址投票。

    各路以大小写变体投票（现场根因），归一口径下仍属同址。
    返回每路的 (tag, status_code, body_text)。
    """
    results = []
    barrier = threading.Barrier(len(sessions))
    lock = threading.Lock()
    variants = [voter, voter.lower(), voter.upper(), voter.swapcase()]
    choices = choices or ["yes"] * len(sessions)

    def worker(i, tag, headers):
        barrier.wait()
        body = {
            "code": f"BAL-RC-{tag}-{time.time_ns()}",
            "proposal_id": proposal_id,
            "voter": variants[i % len(variants)],
            "choice": choices[i % len(choices)],
        }
        try:
            r = client.post("/api/ballots", headers=headers, json=body)
            outcome = (tag, r.status_code, r.text)
        except Exception as exc:  # 网络层异常也必须算作未取得正式票
            outcome = (tag, "EXC", repr(exc))
        with lock:
            results.append(outcome)

    threads = [
        threading.Thread(target=worker, args=(i, tag, h))
        for i, (tag, h) in enumerate(sessions)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return sorted(results, key=lambda x: x[0])


def test_same_address_concurrent_second_ballot_contends(ctx):
    client, _dbmod = ctx
    admin = login(client)
    delegate = login(client, "delegate", "delegate123")

    stamp = time.time_ns()
    r = client.post(
        "/api/snapshots",
        headers=admin,
        json={"code": f"SNAP-UR-{stamp}", "council_id": 1, "block_label": f"ur-{stamp}"},
    )
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    assert client.post(f"/api/snapshots/{sid}/freeze", headers=admin).status_code == 200

    voter = "0xCCC3"
    rounds = 5
    for rnd in range(rounds):
        # 每轮新提案：同址对同一提案只能有一笔正式票，复用会污染下一轮。
        r = client.post(
            "/api/proposals",
            headers=admin,
            json={
                "code": f"PROP-UR-{stamp}-{rnd}",
                "council_id": 1,
                "title": "同址并发双票互斥",
                "body": "同址双票互斥压测",
                "calldata_digest": f"cd_ur_{stamp}_{rnd}",
            },
        )
        assert r.status_code == 200, r.text
        pid = r.json()["id"]
        assert (
            client.post(
                f"/api/proposals/{pid}/publish",
                headers=admin,
                json={"snapshot_id": sid, "voting_secs": 600},
            ).status_code
            == 200
        )

        results = race_ballot_unique(
            client,
            [("admin", admin), ("delegate", delegate)],
            pid,
            voter,
        )
        codes = [status for _tag, status, _body in results]
        # 同址并发只许一路成功；另一路必须争用拒写，绝不许双双正式。
        assert codes.count(200) == 1, (rnd, results)
        assert codes.count(409) == 1, (rnd, results)

        prop = client.get(f"/api/proposals/{pid}", headers=admin).json()
        same_addr = [b for b in prop["ballots"] if b["voter"].strip().lower() == voter.lower()]
        assert len(same_addr) == 1, (rnd, prop["ballots"])
        assert prop["yes_power"] == 600, (rnd, prop)

        # 秘书只核地址与争用痕：争用/拒写痕必须写清地址与提案号。
        traces = client.get(
            f"/api/audit/contention?proposal_id={pid}&address={voter}", headers=admin
        ).json()
        assert traces, (rnd, results)
        assert any(
            UNIQ_LOCK_KEY in (t.get("detail") or "")
            and voter.lower() in (t.get("detail") or "").lower()
            and f"提案={pid}" in (t.get("detail") or "")
            for t in traces
        ), (rnd, traces)

        # 争用痕不得遗留持锁：互斥锁须在请求内核销，避免堵死后续地址核验。
        locks = client.get("/api/locks", headers=admin).json()
        assert not [x for x in locks if x["resource_key"].startswith(UNIQ_LOCK_KEY)], (rnd, locks)
