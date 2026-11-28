"""pytest 公共夹具：每个测试用独立临时 SQLite 库 + FastAPI TestClient。"""

import os
import tempfile

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(monkeypatch):
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    monkeypatch.setenv("RAIN_DB_PATH", tmp.name)
    # 延迟导入，确保 app.db 读取到被 monkeypatch 后的环境变量
    from app import db
    from app.main import app

    monkeypatch.setattr(db, "DB_PATH", tmp.name)
    db.init_db()
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    for suffix in ("", "-wal", "-shm"):
        try:
            os.unlink(tmp.name + suffix)
        except OSError:
            pass


@pytest.fixture()
def outage(client):
    def _register(station="ST001", start="2026-01-01T00:00:00Z", end="2026-01-03T00:00:00Z"):
        r = client.post("/outages", json={"station_id": station, "start": start, "end": end})
        assert r.status_code == 201, r.text
        return r.json()
    return _register
