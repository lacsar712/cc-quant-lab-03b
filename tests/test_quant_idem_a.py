# -*- coding: utf-8 -*-
"""失败测甲（骨签 quant-03-回测幂等折叠）：回测服务侧。

同一品种同一策略连点两次开跑会落下双批、权益曲线重复。
现行批列表把同键双批都当正常完成批展示——本测先红。
契约：批列表只暴露首跑集合，折叠/幂等占坑中文标记须在列表可见；
重复批沉只读冷档，禁止双双完成、禁止并成单表回读。
"""
import pytest

pytestmark = pytest.mark.asyncio


async def _login(client):
    resp = await client.post("/api/login", json={"username": "admin", "password": "123456"})
    assert resp.status_code == 200


async def _同键双开事故(client):
    syms = (await (await client.get("/api/symbols")).get_json())["items"]
    strats = (await (await client.get("/api/strategies")).get_json())["items"]
    symbol_id = syms[0]["id"]
    strategy_id = strats[0]["id"]
    run_a = await client.post(
        "/api/backtest/run",
        json={"strategy_id": strategy_id, "symbol_id": symbol_id, "capital": 500000},
    )
    run_b = await client.post(
        "/api/backtest/run",
        json={"strategy_id": strategy_id, "symbol_id": symbol_id, "capital": 500000},
    )
    return symbol_id, strategy_id, run_a, run_b


async def test_同键双批不得在批列表双双显示完成(client):
    await _login(client)
    symbol_id, strategy_id, run_a, run_b = await _同键双开事故(client)
    assert run_a.status_code == 200
    assert run_b.status_code == 200

    items = (await (await client.get("/api/backtest/batches")).get_json())["items"]
    同键 = [b for b in items if b["策略_id"] == strategy_id and b["品种_id"] == symbol_id]

    # 硬判据：同键双批在现行列表里只剩一行，禁止双双完成
    assert len(同键) == 1, f"同键出现 {len(同键)} 个完成批，未做幂等折叠"
    首跑 = 同键[0]
    assert 首跑["状态"] == "完成"
    # 折叠/幂等占坑中文必须在列表可见
    assert 首跑.get("幂等态") == "首跑"
    assert 首跑.get("折叠数") == 1
    assert "折叠" in 首跑.get("折叠标记", "")


async def test_重复批沉入只读冷档且不重复占用权益曲线(client):
    await _login(client)
    symbol_id, strategy_id, run_a, run_b = await _同键双开事故(client)
    首跑id = (await run_a.get_json())["batch_id"]

    # 冷档分轨可读：重复批可在折叠冷档查到，且回指首跑
    cold = (await (await client.get("/api/backtest/folded")).get_json())["items"]
    同键冷 = [c for c in cold if c["策略_id"] == strategy_id and c["品种_id"] == symbol_id]
    assert len(同键冷) == 1
    冷 = 同键冷[0]
    assert 冷["首跑批次_id"] == 首跑id
    assert 冷["状态"] == "已折叠"

    # 双写不同轨：冷档重复批没有自己的权益曲线，权益曲线只认首跑批
    冷曲线 = await client.get(f"/api/backtest/batches/{冷['折叠批次_id']}/equity")
    assert 冷曲线.status_code == 404
    首曲线 = (await (await client.get(f"/api/backtest/batches/{首跑id}/equity")).get_json())["points"]
    assert len(首曲线) > 0


async def test_二跑响应明示折叠进首跑而非另起完成批(client):
    await _login(client)
    symbol_id, strategy_id, run_a, run_b = await _同键双开事故(client)
    ja = await run_a.get_json()
    jb = await run_b.get_json()
    assert ja.get("幂等态") == "首跑"
    assert jb.get("幂等态") == "折叠进首跑"
    assert jb["batch_id"] == ja["batch_id"]
    assert jb["batch_code"] == ja["batch_code"]
