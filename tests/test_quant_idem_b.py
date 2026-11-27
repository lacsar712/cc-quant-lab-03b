# -*- coding: utf-8 -*-
"""失败测乙（骨签 quant-03-回测幂等折叠）：品种服务侧。

品种树/品种幂等读边必须自己按幂等账册区分首跑与重复批，
不能把同键重复批误标成首跑（假绿）。本测直接打品种服务读边，先红。
注意：与失败测甲分属不同服务，回测服务改绿救不了本测。

模块导入推迟到函数内：conftest 的 client 夹具靠 monkeypatch 设置进程级
DATABASE_PATH，文件顶部提前 import app.* 会在 env 就位前缓存模块、串库。
"""
import pytest


def _库(tmp_path):
    # 显式传库路径，不写进程级 DATABASE_PATH，避免污染 async client 的 env
    from app.db import connect, init_db
    from app.seed import seed_database

    db = tmp_path / "idem_b.db"
    init_db(str(db))
    seed_database(str(db))
    return connect(str(db))


def test_品种服务正确区分首跑与重复批(tmp_path):
    from services import 夹具 as fix_svc
    from services import 品种 as sym_svc
    from services import 回测 as bt_svc

    conn = _库(tmp_path)
    sid = conn.execute("SELECT id FROM 策略 ORDER BY id LIMIT 1").fetchone()[0]
    sym_id = conn.execute("SELECT id FROM 品种 ORDER BY id LIMIT 1").fetchone()[0]

    # 先跑一次真首跑（经回测服务），再造一次同键双开事故
    first = bt_svc.run_backtest_batch(conn, sid, sym_id, 500000)
    assert first["ok"]
    accident = fix_svc.seed_double_run_accident(conn, sid, sym_id, 500000)
    assert accident["ok"]
    conn.commit()

    态 = sym_svc.backtest_idempotent_state(conn, sym_id, sid)
    # 品种服务只能认定一个首跑，事故双批须判为重复，不得误标首跑
    assert 态["首跑批次_id"] == first["batch_id"]
    assert 态["幂等态"] == "首跑"
    assert 态["折叠数"] >= 2
    for 冷id in accident["batches"]:
        assert 冷id["id"] != first["batch_id"]
        assert sym_svc.classify_batch_idempotent(conn, 冷id["id"]) == "重复折叠"
    assert sym_svc.classify_batch_idempotent(conn, first["batch_id"]) == "首跑"


def test_品种树带出幂等折叠态且不把重复批计作首跑(tmp_path):
    from services import 夹具 as fix_svc
    from services import 品种 as sym_svc

    conn = _库(tmp_path)
    sid = conn.execute("SELECT id FROM 策略 ORDER BY id LIMIT 1").fetchone()[0]
    sym_id = conn.execute("SELECT id FROM 品种 ORDER BY id LIMIT 1").fetchone()[0]
    accident = fix_svc.seed_double_run_accident(conn, sid, sym_id, 500000)
    assert accident["ok"]
    conn.commit()

    tree = sym_svc.symbol_tree(conn)
    node = next(c for g in tree for c in g["children"] if c["id"] == sym_id)
    # 同键双开：首跑计数 1，折叠计数 1，禁止把两批都算首跑
    assert node["回测首跑数"] == 1
    assert node["回测折叠数"] == 1


async def test_品种幂等接口可见折叠中文(client):
    resp = await client.post("/api/login", json={"username": "admin", "password": "123456"})
    assert resp.status_code == 200
    syms = (await (await client.get("/api/symbols")).get_json())["items"]
    strats = (await (await client.get("/api/strategies")).get_json())["items"]
    symbol_id, strategy_id = syms[0]["id"], strats[0]["id"]
    for _ in range(2):
        r = await client.post(
            "/api/backtest/run",
            json={"strategy_id": strategy_id, "symbol_id": symbol_id, "capital": 500000},
        )
        assert r.status_code == 200
    tree = (await (await client.get("/api/symbols/tree")).get_json())["tree"]
    node = next(c for g in tree for c in g["children"] if c["id"] == symbol_id)
    assert node["回测首跑数"] == 1
    assert node["回测折叠数"] == 1
    assert "折叠" in node["幂等标记"]
