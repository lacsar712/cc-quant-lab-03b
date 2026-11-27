# 衡尺盘模拟研究台（cc-quant-lab）

离线量化交易研究产品线，不接真实交易所 API。

## 技术栈

- 后端：Quart + Hypercorn（ASGI）
- 前端：`frontend/` 目录 Vue 3 CDN 单页，Hash 路由，视图模块在 `frontend/js/pages/`
- 端口：**8800**
- 登录：**admin** / **123456**（Cookie：`hengchi_session`）

## 主链

1. 装载品种与 K 线样本  
2. 登记策略参数匣  
3. 跑回测批（权益点入库）  
4. 仿真开平仓  
5. 风控尺拦截超额  
6. 盈亏日结  

## 回测幂等折叠（骨签 quant-03-回测幂等折叠）

同一品种同一策略连点两次「运行回测批」不再落下双批：

- **写口占坑**：批键＝`策略_id + 品种_id`，首跑指纹物化进 `回测幂等账册`（批键唯一索引）；
  同键二跑拒回刷，不另起完成批、不重写权益曲线。
- **双轨分读**：首跑留在 `回测批次`（现行批表只暴露首跑集合）；重复开跑影子写入只读
  `回测折叠冷档`（高位影子 id，与真实批不撞号），回指首跑，经 `/api/backtest/folded` 分轨查。
- **同源约束**：批号、权益曲线、仿真引用批同源首跑；冷档重复批无独立权益曲线（接口 404）。
- **争用串行**：双会话同时开跑同键，唯一占坑保证只产生一条完成批，落败方折叠进首跑。
- **可见性**：批列表「幂等态」列与折叠中文、品种树折叠计数、风控告警灯、最近活动均可见折叠态。


## 本地运行

```bash
cd backend
pip install -r requirements.txt
hypercorn app.main:app --bind 0.0.0.0:8800
```

浏览器打开 http://127.0.0.1:8800/login

## Docker

```bash
docker compose up --build
```

## 测试

```bash
cd backend
pip install -r requirements.txt
pytest ../tests -q
```