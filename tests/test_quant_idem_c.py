# -*- coding: utf-8 -*-
"""争用失败测（骨签 quant-03-回测幂等折叠）：双会话争批键。

两个连接同时对同键（同策略同品种）开跑，幂等账册的唯一占坑
必须串行化：只许一条完成批，另一条折叠进首跑，禁止各留完成批。
修复前无占坑约束，本测先红。
"""
import threading

import pytest

from app.db import connect
from services import 回测 as bt_svc


def _双会话争键(db_path: str, sid: int, sym_id: int):
    结果 = {}
    屏障 = threading.Barrier(2)

    def 开跑(标签):
        conn = connect(db_path)
        try:
            屏障.wait()
            结果[标签] = bt_svc.run_backtest_batch(conn, sid, sym_id, 500000)
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - 争用异常也要记录，不能静默双成
            结果[标签] = {"ok": False, "error": repr(exc)}
            conn.rollback()
        finally:
            conn.close()

    t1 = threading.Thread(target=开跑, args=("甲",))
    t2 = threading.Thread(target=开跑, args=("乙",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    return 结果


def test_双会话争键只产生一条完成批(monkeypatch, tmp_path):
    db = tmp_path / "idem_c.db"
    monkeypatch.setenv("DATABASE_PATH", str(db))
    from app.db import init_db
    from app.seed import seed_database

    init_db(str(db))
    seed_database(str(db))
    prep = connect(str(db))
    sid = prep.execute("SELECT id FROM 策略 ORDER BY id LIMIT 1").fetchone()[0]
    sym_id = prep.execute("SELECT id FROM 品种 ORDER BY id LIMIT 1").fetchone()[0]
    prep.close()

    结果 = _双会话争键(str(db), sid, sym_id)
    assert set(结果) == {"甲", "乙"}
    # 两次开跑都要给出明确命运，不允许异常逃逸
    assert all(r.get("ok") for r in 结果.values()), 结果

    ids = {r["batch_id"] for r in 结果.values()}
    # 硬判据：争用下只允许一个物理完成批
    assert len(ids) == 1, f"双会话各留完成批 {ids}，占坑未串行化"
    态 = {r.get("幂等态") for r in 结果.values()}
    assert 态 == {"首跑", "折叠进首跑"}

    check = connect(str(db))
    try:
        完成 = check.execute(
            "SELECT COUNT(*) c FROM 回测批次 WHERE 策略_id=? AND 品种_id=? AND 状态='完成'",
            (sid, sym_id),
        ).fetchone()["c"]
        assert 完成 == 1
        冷档 = check.execute(
            "SELECT COUNT(*) c FROM 回测折叠冷档 WHERE 策略_id=? AND 品种_id=?",
            (sid, sym_id),
        ).fetchone()["c"]
        assert 冷档 == 1
    finally:
        check.close()
