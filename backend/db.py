"""SQLite 初始化与种子。"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

from models import DOMAIN, PRODUCT_NAME, SKELETON, SUB_DIRECTION, USERS

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
DB_PATH = DATA / "app.db"
FIXTURES = ROOT / "fixtures"
FRONTEND = ROOT / "frontend"

PRODUCT_META = {
    "name": PRODUCT_NAME,
    "skeleton": SKELETON,
    "domain": DOMAIN,
    "sub": SUB_DIRECTION,
}


def connect() -> sqlite3.Connection:
    DATA.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def canon_addr(value: str | None) -> str:
    """地址归一：同址大小写变体视为同一票权主体。"""
    return (value or "").strip().lower()


def dedup_tally(conn: sqlite3.Connection, proposal_id: int) -> tuple[float, float, float]:
    """按地址去重后的正式票面：每个地址只认最早一笔正式选票。"""
    rows = conn.execute(
        "SELECT choice, power FROM ballots WHERE id IN ("
        "SELECT MIN(id) FROM ballots WHERE proposal_id=? GROUP BY lower(trim(voter)))",
        (proposal_id,),
    ).fetchall()
    yes = no = abstain = 0.0
    for row in rows:
        if row["choice"] == "yes":
            yes += float(row["power"])
        elif row["choice"] == "no":
            no += float(row["power"])
        elif row["choice"] == "abstain":
            abstain += float(row["power"])
    return yes, no, abstain


def dedup_total_power(conn: sqlite3.Connection, snapshot_id: int | None) -> float:
    """快照总算力按地址去重，禁止同址多行放大分母。"""
    if not snapshot_id:
        return 0.0
    row = conn.execute(
        "SELECT COALESCE(SUM(power), 0) total FROM ("
        "SELECT MAX(power) power FROM snapshot_rows WHERE snapshot_id=? "
        "GROUP BY lower(trim(address)))",
        (snapshot_id,),
    ).fetchone()
    return float(row["total"]) if row else 0.0


def effective_total_power(conn: sqlite3.Connection, snap) -> float:
    """快照总票权口径：有行时按地址去重；无行时回落到已存 total_power。"""
    if snap is None:
        return 0.0
    sid = snap["id"]
    has_row = conn.execute(
        "SELECT 1 FROM snapshot_rows WHERE snapshot_id=? LIMIT 1", (sid,)
    ).fetchone()
    if has_row:
        return dedup_total_power(conn, sid)
    return float(snap["total_power"])


def effective_tally(conn: sqlite3.Connection, prop) -> tuple[float, float, float]:
    """正式票面口径：有选票行时按地址去重测算；无选票行时回落到已存票面。

    回落分支保护种子/历史提案（只存合计、未存逐票），避免法定人数页把它们清零。
    """
    has_ballot = conn.execute(
        "SELECT 1 FROM ballots WHERE proposal_id=? LIMIT 1", (prop["id"],)
    ).fetchone()
    if has_ballot:
        return dedup_tally(conn, prop["id"])
    return float(prop["yes_power"]), float(prop["no_power"]), float(prop["abstain_power"])


SCHEMA = """
CREATE TABLE IF NOT EXISTS councils(
  id INTEGER PRIMARY KEY,
  code TEXT UNIQUE NOT NULL,
  title TEXT NOT NULL,
  chain_id INTEGER NOT NULL,
  quorum_bps INTEGER NOT NULL,
  pass_bps INTEGER NOT NULL,
  timelock_secs INTEGER NOT NULL,
  status TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS delegates(
  id INTEGER PRIMARY KEY,
  address TEXT UNIQUE NOT NULL,
  display_name TEXT NOT NULL,
  voting_power REAL NOT NULL,
  status TEXT NOT NULL,
  joined_at REAL NOT NULL,
  note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS delegations(
  id INTEGER PRIMARY KEY,
  code TEXT UNIQUE NOT NULL,
  from_address TEXT NOT NULL,
  to_address TEXT NOT NULL,
  amount REAL NOT NULL,
  status TEXT NOT NULL,
  created_at REAL NOT NULL,
  note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS power_snapshots(
  id INTEGER PRIMARY KEY,
  code TEXT UNIQUE NOT NULL,
  council_id INTEGER NOT NULL REFERENCES councils(id),
  block_label TEXT NOT NULL,
  status TEXT NOT NULL,
  total_power REAL NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  frozen_at REAL,
  note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS snapshot_rows(
  id INTEGER PRIMARY KEY,
  snapshot_id INTEGER NOT NULL REFERENCES power_snapshots(id),
  address TEXT NOT NULL,
  power REAL NOT NULL,
  UNIQUE(snapshot_id, address)
);
CREATE TABLE IF NOT EXISTS proposals(
  id INTEGER PRIMARY KEY,
  code TEXT UNIQUE NOT NULL,
  council_id INTEGER NOT NULL REFERENCES councils(id),
  snapshot_id INTEGER REFERENCES power_snapshots(id),
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  calldata_digest TEXT NOT NULL,
  status TEXT NOT NULL,
  author TEXT NOT NULL,
  yes_power REAL NOT NULL DEFAULT 0,
  no_power REAL NOT NULL DEFAULT 0,
  abstain_power REAL NOT NULL DEFAULT 0,
  published_at REAL,
  voting_ends_at REAL,
  created_at REAL NOT NULL,
  note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS ballots(
  id INTEGER PRIMARY KEY,
  code TEXT UNIQUE NOT NULL,
  proposal_id INTEGER NOT NULL REFERENCES proposals(id),
  voter TEXT NOT NULL,
  choice TEXT NOT NULL,
  power REAL NOT NULL,
  created_at REAL NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  UNIQUE(proposal_id, voter)
);
CREATE TABLE IF NOT EXISTS ballot_contention(
  id INTEGER PRIMARY KEY,
  code TEXT NOT NULL,
  proposal_id INTEGER NOT NULL,
  address TEXT NOT NULL,
  reason TEXT NOT NULL,
  detail TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS timelock_queue(
  id INTEGER PRIMARY KEY,
  code TEXT UNIQUE NOT NULL,
  proposal_id INTEGER NOT NULL REFERENCES proposals(id),
  council_id INTEGER NOT NULL REFERENCES councils(id),
  status TEXT NOT NULL,
  eta_at REAL NOT NULL,
  queued_at REAL NOT NULL,
  executed_at REAL,
  note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS execution_receipts(
  id INTEGER PRIMARY KEY,
  code TEXT UNIQUE NOT NULL,
  proposal_id INTEGER NOT NULL REFERENCES proposals(id),
  queue_id INTEGER REFERENCES timelock_queue(id),
  status TEXT NOT NULL,
  tx_digest TEXT NOT NULL,
  executed_by TEXT NOT NULL,
  created_at REAL NOT NULL,
  note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS veto_records(
  id INTEGER PRIMARY KEY,
  code TEXT UNIQUE NOT NULL,
  proposal_id INTEGER NOT NULL REFERENCES proposals(id),
  queue_id INTEGER REFERENCES timelock_queue(id),
  guardian TEXT NOT NULL,
  reason TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS resource_locks(
  id INTEGER PRIMARY KEY,
  resource_key TEXT UNIQUE NOT NULL,
  holder TEXT NOT NULL,
  reason TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_logs(
  id INTEGER PRIMARY KEY,
  code TEXT UNIQUE NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  target TEXT NOT NULL,
  detail TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions(
  token TEXT PRIMARY KEY,
  username TEXT NOT NULL,
  role TEXT NOT NULL,
  created_at REAL NOT NULL
);
"""


def _load_json(name: str):
    path = FIXTURES / name
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def seed(conn: sqlite3.Connection) -> None:
    if conn.execute("SELECT COUNT(*) c FROM councils").fetchone()["c"] > 0:
        return
    now = time.time()
    # fixtures 内为相对偏移锚点；统一换算到冷启动时刻，避免墙钟漂移导致投票窗过期
    anchor = 1732700000.0

    def _t(v):
        if v is None:
            return None
        return now + (float(v) - anchor)

    for row in _load_json("councils.json"):
        conn.execute(
            "INSERT INTO councils(code,title,chain_id,quorum_bps,pass_bps,timelock_secs,status,note) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                row["code"],
                row["title"],
                row["chain_id"],
                row["quorum_bps"],
                row["pass_bps"],
                row["timelock_secs"],
                row["status"],
                row.get("note", ""),
            ),
        )
    for row in _load_json("delegates.json"):
        conn.execute(
            "INSERT INTO delegates(address,display_name,voting_power,status,joined_at,note) "
            "VALUES(?,?,?,?,?,?)",
            (
                row["address"],
                row["display_name"],
                row["voting_power"],
                row["status"],
                _t(row.get("joined_at", anchor)),
                row.get("note", ""),
            ),
        )
    for row in _load_json("delegations.json"):
        conn.execute(
            "INSERT INTO delegations(code,from_address,to_address,amount,status,created_at,note) "
            "VALUES(?,?,?,?,?,?,?)",
            (
                row["code"],
                row["from_address"],
                row["to_address"],
                row["amount"],
                row["status"],
                _t(row.get("created_at", anchor)),
                row.get("note", ""),
            ),
        )
    for row in _load_json("power_snapshots.json"):
        conn.execute(
            "INSERT INTO power_snapshots(code,council_id,block_label,status,total_power,created_at,frozen_at,note) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                row["code"],
                row["council_id"],
                row["block_label"],
                row["status"],
                row.get("total_power", 0),
                _t(row.get("created_at", anchor)),
                _t(row.get("frozen_at")),
                row.get("note", ""),
            ),
        )
    for row in _load_json("snapshot_rows.json"):
        conn.execute(
            "INSERT INTO snapshot_rows(snapshot_id,address,power) VALUES(?,?,?)",
            (row["snapshot_id"], row["address"], row["power"]),
        )
    for row in _load_json("proposals.json"):
        conn.execute(
            "INSERT INTO proposals(code,council_id,snapshot_id,title,body,calldata_digest,status,author,"
            "yes_power,no_power,abstain_power,published_at,voting_ends_at,created_at,note) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                row["code"],
                row["council_id"],
                row.get("snapshot_id"),
                row["title"],
                row["body"],
                row["calldata_digest"],
                row["status"],
                row["author"],
                row.get("yes_power", 0),
                row.get("no_power", 0),
                row.get("abstain_power", 0),
                _t(row.get("published_at")),
                _t(row.get("voting_ends_at")),
                _t(row.get("created_at", anchor)),
                row.get("note", ""),
            ),
        )
    for row in _load_json("ballots.json"):
        conn.execute(
            "INSERT INTO ballots(code,proposal_id,voter,choice,power,created_at,note) "
            "VALUES(?,?,?,?,?,?,?)",
            (
                row["code"],
                row["proposal_id"],
                row["voter"],
                row["choice"],
                row["power"],
                _t(row.get("created_at", anchor)),
                row.get("note", ""),
            ),
        )
    for row in _load_json("timelock_queue.json"):
        conn.execute(
            "INSERT INTO timelock_queue(code,proposal_id,council_id,status,eta_at,queued_at,executed_at,note) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                row["code"],
                row["proposal_id"],
                row["council_id"],
                row["status"],
                _t(row["eta_at"]),
                _t(row.get("queued_at", anchor)),
                _t(row.get("executed_at")),
                row.get("note", ""),
            ),
        )
    for row in _load_json("execution_receipts.json"):
        conn.execute(
            "INSERT INTO execution_receipts(code,proposal_id,queue_id,status,tx_digest,executed_by,created_at,note) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                row["code"],
                row["proposal_id"],
                row.get("queue_id"),
                row["status"],
                row["tx_digest"],
                row["executed_by"],
                _t(row.get("created_at", anchor)),
                row.get("note", ""),
            ),
        )
    for row in _load_json("veto_records.json"):
        conn.execute(
            "INSERT INTO veto_records(code,proposal_id,queue_id,guardian,reason,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (
                row["code"],
                row["proposal_id"],
                row.get("queue_id"),
                row["guardian"],
                row["reason"],
                _t(row.get("created_at", anchor)),
            ),
        )
    for row in _load_json("audit_logs.json"):
        conn.execute(
            "INSERT INTO audit_logs(code,actor,action,target,detail,created_at) VALUES(?,?,?,?,?,?)",
            (
                row["code"],
                row["actor"],
                row["action"],
                row["target"],
                row["detail"],
                _t(row.get("created_at", anchor)),
            ),
        )
    conn.commit()


def _migrate_canon_uniqueness(conn: sqlite3.Connection) -> None:
    """同址双票互斥 / 同址快照行不放大分母：建归一唯一索引前先清历史脏行。

    历史库可能已有大小写变体的同址多行：
    - 正式票保留每张同址最早一条，其余搬进 ballot_contention 争用痕后删除，并重算票面；
    - 快照行保留同址最大算力一条，其余写审计痕后删除，并重算 total_power。
    清退完成后建归一唯一索引，此后数据库层直接拒绝同址双落。
    """
    dup_ballots = conn.execute(
        "SELECT proposal_id, lower(trim(voter)) addr, GROUP_CONCAT(code) codes "
        "FROM ballots GROUP BY 1, 2 HAVING COUNT(*) > 1"
    ).fetchall()
    affected_props: set[int] = set()
    for dup in dup_ballots:
        affected_props.add(dup["proposal_id"])
        keep = conn.execute(
            "SELECT MIN(id) FROM ballots WHERE proposal_id=? AND lower(trim(voter))=?",
            (dup["proposal_id"], dup["addr"]),
        ).fetchone()[0]
        # 只保留最早一笔正式票，余下的同址行作为争用痕迹后删除。
        losers = conn.execute(
            "SELECT code FROM ballots WHERE proposal_id=? AND lower(trim(voter))=? AND id<>?",
            (dup["proposal_id"], dup["addr"], keep),
        ).fetchall()
        for loser in losers:
            detail = (
                f"同址双票互斥 提案={dup['proposal_id']} 地址={dup['addr']} "
                f"票号={loser['code']} 迁移清退重复正式票"
            )
            conn.execute(
                "INSERT INTO ballot_contention(code,proposal_id,address,reason,detail,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (loser["code"], dup["proposal_id"], dup["addr"], "迁移清退", detail, time.time()),
            )
        conn.execute(
            "DELETE FROM ballots WHERE proposal_id=? AND lower(trim(voter))=? AND id<>?",
            (dup["proposal_id"], dup["addr"], keep),
        )

    dup_rows = conn.execute(
        "SELECT snapshot_id, lower(trim(address)) addr FROM snapshot_rows "
        "GROUP BY 1, 2 HAVING COUNT(*) > 1"
    ).fetchall()
    affected_snaps: set[int] = set()
    for dup in dup_rows:
        affected_snaps.add(dup["snapshot_id"])
        keep = conn.execute(
            "SELECT id, power FROM snapshot_rows WHERE snapshot_id=? AND lower(trim(address))=? "
            "ORDER BY power DESC, id ASC LIMIT 1",
            (dup["snapshot_id"], dup["addr"]),
        ).fetchone()
        losers = conn.execute(
            "SELECT power FROM snapshot_rows WHERE snapshot_id=? AND lower(trim(address))=? AND id<>?",
            (dup["snapshot_id"], dup["addr"], keep["id"]),
        ).fetchall()
        for loser in losers:
            audit(
                conn,
                "migration",
                "snapshot.row_dedup",
                f"snapshot:{dup['snapshot_id']}",
                f"地址={dup['addr']} 保留算力={keep['power']} 清退算力={loser['power']}",
            )
        conn.execute(
            "DELETE FROM snapshot_rows WHERE snapshot_id=? AND lower(trim(address))=? AND id<>?",
            (dup["snapshot_id"], dup["addr"], keep["id"]),
        )

    # 清退重复快照行后重算总票权，禁止陈旧分母留在快照表里。
    for sid in affected_snaps:
        conn.execute(
            "UPDATE power_snapshots SET total_power=? WHERE id=?",
            (dedup_total_power(conn, sid), sid),
        )

    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_ballots_proposal_canon_voter "
        "ON ballots(proposal_id, lower(trim(voter)))"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_snapshot_rows_canon_address "
        "ON snapshot_rows(snapshot_id, lower(trim(address)))"
    )

    # 清退重复票后重算受影响提案的正式票面，禁止旧双计残值留在表里。
    for pid in affected_props:
        yes, no, abstain = dedup_tally(conn, pid)
        conn.execute(
            "UPDATE proposals SET yes_power=?, no_power=?, abstain_power=? WHERE id=?",
            (yes, no, abstain, pid),
        )


def init_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        seed(conn)
        _migrate_canon_uniqueness(conn)
        conn.commit()


def row_to_dict(row: sqlite3.Row | None):
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


def rows_to_list(rows) -> list:
    return [row_to_dict(r) for r in rows]


def audit(conn: sqlite3.Connection, actor: str, action: str, target: str, detail: str) -> None:
    # 毫秒+随机，避免同毫秒连写撞 UNIQUE(code)
    code = f"AUD-{int(time.time() * 1000) % 10_000_000:07d}-{os.urandom(3).hex()}"
    conn.execute(
        "INSERT INTO audit_logs(code,actor,action,target,detail,created_at) VALUES(?,?,?,?,?,?)",
        (code, actor, action, target, detail, time.time()),
    )


def require_users():
    return USERS
