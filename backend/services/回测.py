"""回测批调度与权益曲线写入。

写口命运（骨签 quant-03-回测幂等折叠）：
- 幂等占坑在批键（策略_id+品种_id）上动刀，首跑指纹物化进 回测幂等账册；
- 同键二跑拒回刷，不另起完成批、不重写权益曲线，影子写入只读 回测折叠冷档；
- 现行批列表改读首跑集合，冷档分轨可读，读边不同，禁止并成单表回读。
"""
from __future__ import annotations

import random
import sqlite3
from datetime import datetime

from app.config import Config
from app.db import rows_to_list

from services import 品种 as sym_svc
from services import 风控 as risk_svc
from services import 策略 as strat_svc

_IDEM_FIRST = "首跑"
_IDEM_FOLDED = "折叠进首跑"
# 冷档影子 id 走高位偏移序列，与回测批次表自增 id 永不撞号（权益接口据此区分两轨）
_COLD_ID_BASE = 900_000_000


def _batch_code() -> str:
    return "BT" + datetime.now().strftime("%Y%m%d%H%M%S") + str(random.randint(100, 999))


def _next_cold_id(conn) -> int:
    row = conn.execute("SELECT COALESCE(MAX(id), 0) m FROM 回测折叠冷档").fetchone()
    return max(_COLD_ID_BASE + 1, int(row["m"]) + 1)


def idem_fingerprint(strategy_id: int, symbol_id: int) -> str:
    """同键指纹：同品种同策略共享一个批键，批号不改名、只在批键上占坑。"""
    return f"bt-idem|strategy={int(strategy_id)}|symbol={int(symbol_id)}"


def _占用账册(conn, strategy_id: int, symbol_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM 回测幂等账册 WHERE 策略_id=? AND 品种_id=?",
        (strategy_id, symbol_id),
    ).fetchone()


def _首跑明细(conn, ledger: sqlite3.Row) -> dict:
    row = conn.execute("SELECT * FROM 回测批次 WHERE id=?", (ledger["首跑批次_id"],)).fetchone()
    return {k: row[k] for k in row.keys()}


def _折叠冷档(conn, code: str, strategy_id: int, symbol_id: int, first_bid: int,
              start_cap: float) -> int:
    cold_id = _next_cold_id(conn)
    conn.execute(
        """INSERT INTO 回测折叠冷档
               (id, 折叠批次号, 策略_id, 品种_id, 首跑批次_id, 起始资金, 状态, 摘要)
           VALUES (?,?,?,?,?,?, '已折叠', ?)""",
        (
            cold_id,
            code,
            strategy_id,
            symbol_id,
            first_bid,
            start_cap,
            f"同品种同策略重复开跑，折叠进首跑批#{first_bid}，权益曲线同源不重复占用",
        ),
    )
    return cold_id


def list_batches(conn) -> list[dict]:
    """现行批表读首跑集合：只暴露账册占坑的首跑批，附折叠/幂等占坑中文标记。"""
    cur = conn.execute(
        """SELECT b.id, b.批次号, b.策略_id, b.品种_id, b.起始资金, b.结束资金,
                  b.状态, b.胜率, b.最大回撤, b.运行时刻,
                  s.名称 AS 策略名, p.代码 AS 品种代码,
                  l.指纹 AS 幂等指纹, l.折叠数 AS 折叠数, l.首跑批次号 AS 首跑批次号
           FROM 回测批次 b
           JOIN 回测幂等账册 l ON l.首跑批次_id = b.id
           JOIN 策略 s ON s.id = b.策略_id
           JOIN 品种 p ON p.id = b.品种_id
           ORDER BY b.id DESC"""
    )
    items = rows_to_list(cur)
    for it in items:
        folded = int(it.get("折叠数") or 0)
        it["幂等态"] = _IDEM_FIRST
        if folded > 0:
            it["折叠标记"] = f"幂等占坑：同键重复开跑已折叠 {folded} 次进本首跑批"
        else:
            it["折叠标记"] = "幂等占坑：首跑批，暂无重复开跑折叠"
    return items


def list_folded_cold(conn) -> list[dict]:
    """冷档分轨只读：重复批影子可查，回指首跑，不与现行批表混读。"""
    cur = conn.execute(
        """SELECT c.id AS 折叠批次_id, c.折叠批次号, c.策略_id, c.品种_id,
                  c.首跑批次_id, c.起始资金, c.状态, c.折叠时刻, c.摘要,
                  s.名称 AS 策略名, p.代码 AS 品种代码,
                  b.批次号 AS 首跑批次号
           FROM 回测折叠冷档 c
           JOIN 策略 s ON s.id = c.策略_id
           JOIN 品种 p ON p.id = c.品种_id
           JOIN 回测批次 b ON b.id = c.首跑批次_id
           ORDER BY c.id DESC"""
    )
    return rows_to_list(cur)


def run_backtest_batch(conn, strategy_id: int, symbol_id: int, capital: float | None = None) -> dict:
    strat = strat_svc.get_strategy(conn, strategy_id)
    sym = sym_svc.get_symbol(conn, symbol_id)
    if not strat or not sym:
        return {"ok": False, "error": "策略或品种不存在"}
    bars = sym_svc.list_klines(conn, symbol_id, limit=200)
    if len(bars) < 10:
        return {"ok": False, "error": "K线样本不足，请先装载品种"}
    start_cap = float(capital or Config.DEFAULT_CAPITAL)

    # 先查占坑：同键二跑直接折叠，不回刷首跑
    ledger = _占用账册(conn, strategy_id, symbol_id)
    if ledger is not None:
        return _fold_duplicate_run(conn, ledger, strategy_id, symbol_id, start_cap)

    code = _batch_code()
    try:
        # 首跑：先在批键上唯一占坑，争用下只有一个连接能成功
        conn.execute(
            """INSERT INTO 回测批次 (批次号, 策略_id, 品种_id, 起始资金, 状态)
               VALUES (?,?,?,?, '运行中')""",
            (code, strategy_id, symbol_id, start_cap),
        )
        bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        try:
            conn.execute(
                """INSERT INTO 回测幂等账册
                       (策略_id, 品种_id, 首跑批次_id, 首跑批次号, 指纹, 折叠数)
                   VALUES (?,?,?,?,?, 0)""",
                (strategy_id, symbol_id, bid, code, idem_fingerprint(strategy_id, symbol_id)),
            )
        except sqlite3.IntegrityError:
            # 争用落败：另一会话已占坑，本跑折叠进对方首跑，不留下完成批
            conn.execute("DELETE FROM 回测批次 WHERE id=?", (bid,))
            ledger = _占用账册(conn, strategy_id, symbol_id)
            return _fold_duplicate_run(conn, ledger, strategy_id, symbol_id, start_cap)
    except sqlite3.IntegrityError:
        ledger = _占用账册(conn, strategy_id, symbol_id)
        if ledger is not None:
            return _fold_duplicate_run(conn, ledger, strategy_id, symbol_id, start_cap)
        raise

    bid, equity, max_dd, win_rate = _compute_and_persist(conn, strat, bars, bid, start_cap)
    conn.execute(
        """UPDATE 回测批次 SET 结束资金=?, 状态='完成', 胜率=?, 最大回撤=? WHERE id=?""",
        (round(equity, 2), round(win_rate, 4), round(max_dd, 4), bid),
    )
    return {
        "ok": True,
        "幂等态": _IDEM_FIRST,
        "batch_id": bid,
        "batch_code": code,
        "start_capital": start_cap,
        "end_capital": round(equity, 2),
        "win_rate": round(win_rate, 4),
        "max_drawdown": round(max_dd, 4),
    }


def _fold_duplicate_run(conn, ledger: sqlite3.Row, strategy_id: int, symbol_id: int,
                        start_cap: float) -> dict:
    """同键二跑：冷档影子 + 账册折叠计数 + 风控告警，跨表双写同票（同一事务）。"""
    first = _首跑明细(conn, ledger)
    cold_code = _batch_code()
    _折叠冷档(conn, cold_code, strategy_id, symbol_id, first["id"], start_cap)
    conn.execute(
        "UPDATE 回测幂等账册 SET 折叠数 = 折叠数 + 1 WHERE id=?",
        (ledger["id"],),
    )
    risk_svc.raise_alert(
        conn,
        "预警",
        "回测重复开跑",
        f"品种#{symbol_id} 策略#{strategy_id} 重复开跑已折叠进首跑批 {first['批次号']}",
        f"冷档影子批号 {cold_code}，权益曲线同源首跑批#{first['id']}，不重复占用",
    )
    return {
        "ok": True,
        "幂等态": _IDEM_FOLDED,
        "折叠标记": f"同键重复开跑已折叠进首跑批 {first['批次号']}",
        "batch_id": first["id"],
        "batch_code": first["批次号"],
        "start_capital": first["起始资金"],
        "end_capital": first["结束资金"],
        "win_rate": first["胜率"],
        "max_drawdown": first["最大回撤"],
    }


def _compute_and_persist(conn, strat: dict, bars: list[dict], bid: int, start_cap: float):
    equity = start_cap
    peak = start_cap
    max_dd = 0.0
    wins = 0
    trades = 0
    params = strat.get("参数对象") or {}
    fast = int(params.get("fast", 5))
    slow = int(params.get("slow", 20))
    closes = [b["收"] for b in bars]
    for i in range(len(closes)):
        if i >= slow and i > 0:
            ma_f = sum(closes[i - fast : i]) / fast
            ma_s = sum(closes[i - slow : i]) / slow
            signal = 1 if ma_f > ma_s else -1
            ret = (closes[i] - closes[i - 1]) / closes[i - 1] * signal
            equity *= 1 + ret * 0.35
            trades += 1
            if ret > 0:
                wins += 1
        peak = max(peak, equity)
        dd = (peak - equity) / peak if peak else 0
        max_dd = max(max_dd, dd)
        conn.execute(
            """INSERT INTO 权益点 (回测批次_id, 序号, 时间, 净值, 持仓市值)
               VALUES (?,?,?,?,?)""",
            (bid, i + 1, bars[i]["时间"], round(equity, 2), round(equity * 0.3, 2)),
        )
    win_rate = (wins / trades) if trades else 0
    return bid, equity, max_dd, win_rate


def batch_equity_curve(conn, batch_id: int) -> list[dict] | None:
    """权益曲线只认真实首跑批；冷档重复批无曲线（同源首跑），返回 None 由接口转 404。

    冷档影子 id 走 _COLD_ID_BASE 高位序列，与回测批次表自增 id 不撞号：
    命中回测批次表即首跑（账册保证现行批表只存首跑），否则按冷档/不存在处理。
    """
    real = conn.execute("SELECT 1 FROM 回测批次 WHERE id=?", (batch_id,)).fetchone()
    if not real:
        return None
    cur = conn.execute(
        """SELECT 序号, 时间, 净值, 持仓市值 FROM 权益点
           WHERE 回测批次_id=? ORDER BY 序号""",
        (batch_id,),
    )
    return rows_to_list(cur)
