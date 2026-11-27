"""品种树与K线样本装载。"""
from __future__ import annotations

import json
from pathlib import Path

from app.config import Config
from app.db import rows_to_list


def list_symbols(conn) -> list[dict]:
    cur = conn.execute(
        """SELECT id, 代码, 名称, 交易所, 合约乘数, 最小跳动, 已装载, 样本起始, 样本结束
           FROM 品种 ORDER BY id"""
    )
    return rows_to_list(cur)


def get_symbol(conn, symbol_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM 品种 WHERE id=?", (symbol_id,)).fetchone()
    if not row:
        return None
    return {k: row[k] for k in row.keys()}


def load_symbol_samples(conn, symbol_id: int) -> dict | None:
    sym = get_symbol(conn, symbol_id)
    if not sym:
        return None
    path = Config.fixtures_dir() / "kline_sample.json"
    extra = 0
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        code = sym["代码"]
        for block in data.get("series", []):
            if block.get("symbol_code") != code:
                continue
            for bar in block.get("bars", []):
                exists = conn.execute(
                    "SELECT id FROM K线 WHERE 品种_id=? AND 时间=?",
                    (symbol_id, bar["time"]),
                ).fetchone()
                if exists:
                    continue
                conn.execute(
                    """INSERT INTO K线 (品种_id, 周期, 时间, 开, 高, 低, 收, 量)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (
                        symbol_id,
                        block.get("period", "1d"),
                        bar["time"],
                        bar["open"],
                        bar["high"],
                        bar["low"],
                        bar["close"],
                        bar.get("volume", 0),
                    ),
                )
                extra += 1
    bounds = conn.execute(
        "SELECT MIN(时间) t0, MAX(时间) t1, COUNT(*) c FROM K线 WHERE 品种_id=?",
        (symbol_id,),
    ).fetchone()
    conn.execute(
        """UPDATE 品种 SET 已装载=1, 样本起始=?, 样本结束=? WHERE id=?""",
        (bounds["t0"], bounds["t1"], symbol_id),
    )
    sym = get_symbol(conn, symbol_id)
    return {"symbol": sym, "loaded_bars": extra, "total_bars": bounds["c"]}


def list_klines(conn, symbol_id: int, limit: int = 120) -> list[dict]:
    cur = conn.execute(
        """SELECT id, 品种_id, 周期, 时间, 开, 高, 低, 收, 量
           FROM K线 WHERE 品种_id=? ORDER BY 时间 DESC LIMIT ?""",
        (symbol_id, limit),
    )
    items = rows_to_list(cur)
    items.reverse()
    return items


def symbol_tree(conn) -> list[dict]:
    items = list_symbols(conn)
    groups: dict[str, list] = {}
    for s in items:
        ex = s["交易所"]
        groups.setdefault(ex, []).append(s)
    tree = [{"exchange": k, "children": v} for k, v in sorted(groups.items())]
    # 品种服务自己的幂等读边：按账册/冷档统计首跑与折叠，禁止把重复批误标首跑
    for group in tree:
        for node in group["children"]:
            stats = conn.execute(
                """SELECT
                       (SELECT COUNT(*) FROM 回测幂等账册 l WHERE l.品种_id = p.id) AS 账册首跑,
                       (SELECT COUNT(*) FROM 回测折叠冷档 c WHERE c.品种_id = p.id) AS 冷档折叠,
                       (SELECT COUNT(*) FROM 回测批次 b
                              WHERE b.品种_id = p.id
                                AND NOT EXISTS (SELECT 1 FROM 回测幂等账册 l
                                                WHERE l.首跑批次_id = b.id)) AS 孤儿批
                   FROM 品种 p WHERE p.id = ?""",
                (node["id"],),
            ).fetchone()
            orphan_n = int(stats["孤儿批"] or 0)
            # 无账册的同键孤儿批（存量双开事故）：每键最小 id 归为首跑，其余归折叠
            orphan_first_n = conn.execute(
                """SELECT COUNT(*) FROM (
                       SELECT 策略_id, MIN(id) m FROM 回测批次 b
                       WHERE b.品种_id=?
                         AND NOT EXISTS (SELECT 1 FROM 回测幂等账册 l
                                         WHERE l.首跑批次_id = b.id)
                       GROUP BY 策略_id
                   )""",
                (node["id"],),
            ).fetchone()[0]
            first_n = int(stats["账册首跑"] or 0) + int(orphan_first_n)
            fold_n = int(stats["冷档折叠"] or 0) + max(0, orphan_n - int(orphan_first_n))
            node["回测首跑数"] = first_n
            node["回测折叠数"] = fold_n
            if fold_n > 0:
                node["幂等标记"] = f"幂等占坑：{fold_n} 次重复开跑已折叠进首跑"
            else:
                node["幂等标记"] = "幂等占坑：暂无重复开跑"
    return tree


def classify_batch_idempotent(conn, batch_id: int) -> str:
    """品种服务侧判定一个批号的幂等身份：首跑 / 重复折叠 / 未占坑。

    既认幂等账册（新链路），也能归并夹具造的存量同键双开事故（无账册孤儿批）：
    同键最小 id 为首跑，其余为重复折叠，杜绝把重复批误标首跑（假绿）。
    """
    ledger = conn.execute(
        "SELECT 1 FROM 回测幂等账册 WHERE 首跑批次_id=?", (batch_id,)
    ).fetchone()
    if ledger:
        return "首跑"
    cold = conn.execute(
        "SELECT 1 FROM 回测折叠冷档 WHERE id=? OR 首跑批次_id=?",
        (batch_id, batch_id),
    ).fetchone()
    if cold:
        return "重复折叠"
    row = conn.execute(
        "SELECT 策略_id, 品种_id FROM 回测批次 WHERE id=?", (batch_id,)
    ).fetchone()
    if row:
        first = conn.execute(
            """SELECT MIN(id) m FROM 回测批次
               WHERE 策略_id=? AND 品种_id=?""",
            (row["策略_id"], row["品种_id"]),
        ).fetchone()["m"]
        if first is not None:
            return "首跑" if first == batch_id else "重复折叠"
    return "未占坑"


def backtest_idempotent_state(conn, symbol_id: int, strategy_id: int) -> dict:
    """同键（品种+策略）的幂等态：返回首跑身份与折叠计数，供品种树/告警灯读边。

    新链路读账册+冷档；存量事故（无账册的同键孤儿批）按最小 id 归并，
    保证只认定一个首跑、重复批计入折叠，不产生假绿。
    """
    ledger = conn.execute(
        "SELECT * FROM 回测幂等账册 WHERE 品种_id=? AND 策略_id=?",
        (symbol_id, strategy_id),
    ).fetchone()
    cold_n = conn.execute(
        "SELECT COUNT(*) c FROM 回测折叠冷档 WHERE 品种_id=? AND 策略_id=?",
        (symbol_id, strategy_id),
    ).fetchone()["c"]
    # 账册之外、同键的存量孤儿批（夹具双开事故）：均视为重复折叠
    orphan_n = conn.execute(
        """SELECT COUNT(*) c FROM 回测批次 b
           WHERE b.品种_id=? AND b.策略_id=?
             AND NOT EXISTS (SELECT 1 FROM 回测幂等账册 l WHERE l.首跑批次_id = b.id)""",
        (symbol_id, strategy_id),
    ).fetchone()["c"]
    if ledger:
        return {
            "品种_id": symbol_id,
            "策略_id": strategy_id,
            "幂等态": "首跑",
            "首跑批次_id": ledger["首跑批次_id"],
            "首跑批次号": ledger["首跑批次号"],
            "折叠数": int(cold_n) + int(orphan_n),
        }
    # 存量事故归并：同键孤儿批最小 id 视为首跑，其余视为重复折叠
    orphans = conn.execute(
        """SELECT id, 批次号 FROM 回测批次
           WHERE 品种_id=? AND 策略_id=? ORDER BY id ASC""",
        (symbol_id, strategy_id),
    ).fetchall()
    if not orphans:
        return {
            "品种_id": symbol_id,
            "策略_id": strategy_id,
            "幂等态": "未占坑",
            "首跑批次_id": None,
            "首跑批次号": None,
            "折叠数": 0,
        }
    first = orphans[0]
    return {
        "品种_id": symbol_id,
        "策略_id": strategy_id,
        "幂等态": "首跑",
        "首跑批次_id": first["id"],
        "首跑批次号": first["批次号"],
        "折叠数": int(cold_n) + (len(orphans) - 1),
    }