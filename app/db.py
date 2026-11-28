"""SQLite 连接与建表。

雨量一律以 0.1 毫米为最小单位存成非负整数（amount_tenth_mm）。
时间一律存 UTC epoch 整点小时（start_hour / end_hour）。
"""

import os
import sqlite3
import threading

DB_PATH = os.environ.get("RAIN_DB_PATH", "/data/rain.db")

# 进程内串行化所有写事务（SQLite 单库多连接下保证重算的原子与可重复读）
_write_lock = threading.RLock()


def get_db_path() -> str:
    return DB_PATH


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def write_lock():
    return _write_lock


SCHEMA = """
CREATE TABLE IF NOT EXISTS outages (
    station_id   TEXT NOT NULL,
    start_hour   INTEGER NOT NULL,
    end_hour     INTEGER NOT NULL,
    created_at   TEXT NOT NULL,
    PRIMARY KEY (station_id, start_hour),
    CHECK (end_hour > start_hour),
    CHECK (end_hour - start_hour <= 72)
);

CREATE TABLE IF NOT EXISTS tickets (
    ticket_no      TEXT PRIMARY KEY,
    station_id     TEXT NOT NULL,
    start_hour     INTEGER NOT NULL,
    end_hour       INTEGER NOT NULL,
    amount_tenth_mm INTEGER NOT NULL CHECK (amount_tenth_mm >= 0),
    status         TEXT NOT NULL CHECK (status IN ('active', 'revoked')),
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    CHECK (end_hour > start_hour)
);

CREATE TABLE IF NOT EXISTS groups (
    group_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    station_id   TEXT NOT NULL,
    start_hour   INTEGER NOT NULL,
    end_hour     INTEGER NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('feasible', 'infeasible')),
    ticket_nos   TEXT NOT NULL,           -- 逗号分隔的单号
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS results (
    station_id     TEXT NOT NULL,
    hour           INTEGER NOT NULL,
    group_id       INTEGER,
    status         TEXT NOT NULL CHECK (status IN ('unique', 'non_unique', 'infeasible')),
    amount_tenth_mm INTEGER,              -- 仅 unique 时有值
    PRIMARY KEY (station_id, hour),
    FOREIGN KEY (group_id) REFERENCES groups(group_id)
);

CREATE INDEX IF NOT EXISTS idx_tickets_station ON tickets(station_id, status);
CREATE INDEX IF NOT EXISTS idx_groups_station ON groups(station_id);
CREATE INDEX IF NOT EXISTS idx_results_hour ON results(station_id, hour);
"""


def init_db() -> None:
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    conn = connect()
    try:
        conn.executescript(SCHEMA)
    finally:
        conn.close()
