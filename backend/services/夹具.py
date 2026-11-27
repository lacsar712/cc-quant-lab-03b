"""夹具 JSON 读取与导入辅助。"""
from __future__ import annotations

import json
import random
from datetime import datetime
from pathlib import Path

from app.config import Config


def list_fixtures() -> list[dict]:
    folder = Config.fixtures_dir()
    if not folder.is_dir():
        return []
    out = []
    for p in sorted(folder.glob("*.json")):
        out.append({"name": p.name, "bytes": p.stat().st_size})
    return out


def read_fixture(name: str) -> dict:
    path = Config.fixtures_dir() / name
    if not path.is_file() or ".." in name:
        return {"ok": False, "error": "文件不存在"}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {"ok": True, "name": name, "data": data}


def symbol_catalog_fixture() -> dict:
    path = Config.fixtures_dir() / "symbols.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {
        "catalog": "offline-demo",
        "items": [
            {"code": "IF主连", "name": "沪深300股指期货"},
            {"code": "AU主连", "name": "黄金期货"},
        ],
    }


def _事故批号(序: int) -> str:
    return "BT" + datetime.now().strftime("%Y%m%d%H%M%S") + str(random.randint(100, 999)) + f"X{序}"


def seed_double_run_accident(conn, strategy_id: int, symbol_id: int, capital: float = 500000.0) -> dict:
    """造事故：同一品种同一策略连点两次开跑，各写各批且双双完成。

    两批同键（策略_id+品种_id 相同），各自落一组重复权益点，
    且不经过幂等占坑/冷档，等价于修复前的双开跑现场。返回两批明细。
    """
    bars = conn.execute(
        "SELECT 时间, 收 FROM K线 WHERE 品种_id=? ORDER BY 时间 ASC LIMIT 30",
        (symbol_id,),
    ).fetchall()
    if not bars:
        return {"ok": False, "error": "K线样本不足，无法造双开批事故"}
    batches = []
    for seq in (1, 2):
        code = _事故批号(seq)
        conn.execute(
            """INSERT INTO 回测批次 (批次号, 策略_id, 品种_id, 起始资金, 结束资金, 状态, 胜率, 最大回撤)
               VALUES (?,?,?,?,?, '完成', 0.5, 0.12)""",
            (code, strategy_id, symbol_id, capital, round(capital * (1 + 0.01 * seq), 2)),
        )
        bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        equity = capital
        for i, bar in enumerate(bars):
            equity *= 1 + (0.0008 if i % 2 == 0 else -0.0006)
            conn.execute(
                """INSERT INTO 权益点 (回测批次_id, 序号, 时间, 净值, 持仓市值)
                   VALUES (?,?,?,?,?)""",
                (bid, i + 1, bar["时间"], round(equity, 2), round(equity * 0.3, 2)),
            )
        row = conn.execute("SELECT * FROM 回测批次 WHERE id=?", (bid,)).fetchone()
        batches.append({k: row[k] for k in row.keys()})
    return {
        "ok": True,
        "key": {"strategy_id": strategy_id, "symbol_id": symbol_id},
        "batches": batches,
    }