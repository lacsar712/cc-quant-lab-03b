import { api } from "../api.js";
import { drawEquityLine, fmtNum } from "../chart.js";

export const BacktestPanel = {
  name: "BacktestPanel",
  props: { symbolId: Number, strategyId: Number },
  emits: ["toast"],
  data() {
    return {
      batches: [],
      folded: [],
      equity: [],
      capital: 1000000,
      loading: false,
      selectedBatch: null,
    };
  },
  async mounted() {
    await this.reload();
  },
  template: `
  <section>
    <h2>回测批</h2>
    <div class="sim-bar">
      <label>起始资金<input class="num" type="number" v-model.number="capital" /></label>
      <button :disabled="loading || !symbolId || !strategyId" @click="run">运行回测批</button>
      <span v-if="!symbolId || !strategyId">请先在研究台选择品种与策略</span>
    </div>
    <p class="idem-note">幂等占坑：同品种同策略重复开跑折叠进首跑批，批号不改名、权益曲线不重复。</p>
    <table class="data-table" style="margin-top:0.75rem">
      <thead>
        <tr><th>批次号</th><th>策略</th><th>品种</th><th>起始</th><th>结束</th><th>胜率</th><th>回撤</th><th>幂等态</th><th></th></tr>
      </thead>
      <tbody>
        <tr v-for="b in batches" :key="b.id">
          <td class="num">{{ b.批次号 }}</td>
          <td>{{ b.策略名 }}</td>
          <td>{{ b.品种代码 }}</td>
          <td class="num">{{ fmt(b.起始资金) }}</td>
          <td class="num">{{ fmt(b.结束资金) }}</td>
          <td class="num">{{ pct(b.胜率) }}</td>
          <td class="num">{{ pct(b.最大回撤) }}</td>
          <td><span class="idem-tag">{{ b.折叠标记 }}</span></td>
          <td><button @click="loadCurve(b.id)">曲线</button></td>
        </tr>
      </tbody>
    </table>
    <h3 style="margin-top:1rem">折叠冷档（重复开跑·只读分轨）</h3>
    <table class="data-table">
      <thead>
        <tr><th>折叠批号</th><th>策略</th><th>品种</th><th>回指首跑</th><th>状态</th><th>折叠时刻</th></tr>
      </thead>
      <tbody>
        <tr v-for="c in folded" :key="c.折叠批次_id">
          <td class="num">{{ c.折叠批次号 }}</td>
          <td>{{ c.策略名 }}</td>
          <td>{{ c.品种代码 }}</td>
          <td class="num">{{ c.首跑批次号 }}</td>
          <td>已折叠</td>
          <td>{{ c.折叠时刻 }}</td>
        </tr>
        <tr v-if="!folded.length"><td colspan="6">暂无重复开跑折叠</td></tr>
      </tbody>
    </table>
    <div class="chart-box" ref="eqBox" style="min-height:220px;margin-top:0.75rem"></div>
  </section>
  `,
  methods: {
    fmt: fmtNum,
    pct(v) {
      if (v === null || v === undefined) return "—";
      return (Number(v) * 100).toFixed(2) + "%";
    },
    async reload() {
      const [live, cold] = await Promise.all([api.backtestBatches(), api.foldedBatches()]);
      this.batches = live.items || [];
      this.folded = cold.items || [];
    },
    async run() {
      this.loading = true;
      try {
        const res = await api.runBacktest({
          strategy_id: this.strategyId,
          symbol_id: this.symbolId,
          capital: this.capital,
        });
        if (res.幂等态 === "折叠进首跑") {
          this.$emit("toast", `重复开跑已折叠进首跑批 ${res.batch_code}，权益曲线同源不重复`);
        } else {
          this.$emit("toast", `首跑批 ${res.batch_code} 完成，终值 ${fmtNum(res.end_capital)}`);
        }
        await this.reload();
        await this.loadCurve(res.batch_id);
      } catch (e) {
        this.$emit("toast", e.message);
      } finally {
        this.loading = false;
      }
    },
    async loadCurve(id) {
      this.selectedBatch = id;
      const data = await api.batchEquity(id);
      this.equity = data.points || [];
      drawEquityLine(this.$refs.eqBox, this.equity, 720, 220);
    },
  },
};