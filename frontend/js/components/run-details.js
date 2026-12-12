// Shared result, usage and recovery controls for messages and the task center.
const runDetails = {
  RunMetrics: {
    props: {stats: Object, steps: Array, expanded: Boolean},
    computed: {
      rows() {
        return (this.stats.nodes || []).filter(r =>
          ["plan", "execute_agent", "validate_step", "retry_step", "commit_step", "reflect"].includes(r.node) ||
          r.model_calls || r.tool_calls || r.error_kind);
      },
    },
    methods: {
      name(row) {
        const step = this.steps?.find(s => s.id === row.step_id);
        return [step?.title, workflowNodes[row.node] || row.node, row.attempt > 1 ? "第 " + row.attempt + " 次" : ""].filter(Boolean).join(" · ");
      },
      time(ms) { return ms < 1000 ? ms + " ms" : (ms / 1000).toFixed(2) + " s"; },
      usage(row) {
        if (!row.reported_calls) return row.model_calls ? "未上报" : "—";
        const total = row.input_tokens + row.output_tokens;
        return (row.reported_calls < row.model_calls ? "≥ " : "") + total.toLocaleString("zh-CN");
      },
    },
    template: `<details class="run-metrics" :open="expanded">
      <summary>运行指标 <span>{{ time(stats.elapsed_ms) }} · 模型 {{ stats.model_calls }} 次 · 工具 {{ stats.tool_calls }} 次</span></summary>
      <div class="usage-grid">
        <div>Token 合计<strong>{{ usage(stats) }}</strong></div>
        <div>复用回执<strong>{{ stats.replayed }}</strong></div>
        <div>工具错误<strong>{{ stats.tool_errors }}</strong></div>
        <div v-if="stats.estimated_cost != null">预估费用<strong>{{ stats.estimated_cost }}</strong></div>
      </div>
      <p v-if="stats.model_calls">用量上报 {{ stats.reported_calls }}/{{ stats.model_calls }}
        <template v-if="stats.reported_calls"> · 输入 {{ stats.input_tokens }} · 输出 {{ stats.output_tokens }}</template>
        <template v-if="stats.model_errors"> · 模型失败 {{ stats.model_errors }} 次</template></p>
      <p v-for="(n, model) in stats.models" :key="model">{{ model }} × {{ n }}</p>
      <p v-if="stats.approvals_granted || stats.approvals_denied">人工审批 · 通过 {{ stats.approvals_granted }} · 未通过 {{ stats.approvals_denied }} · 等待 {{ time(stats.approval_ms) }}</p>
      <p v-if="Object.keys(stats.tools || {}).length">工具累计 {{ time(stats.tool_ms) }}<template v-if="stats.approval_ms">（含审批等待）</template> · {{ Object.entries(stats.tools).map(([k,n]) => k + ' × ' + n).join('、') }}</p>
      <div v-if="rows.length" class="usage-table" tabindex="0" role="region" aria-label="分阶段用量">
        <table><thead><tr><th>阶段</th><th>耗时</th><th>Token</th><th>工具</th></tr></thead>
          <tbody><tr v-for="(r, i) in rows" :key="i"><td>{{ name(r) }}<small v-if="r.error_kind" class="task-error"> {{ r.error_kind }}</small></td>
            <td>{{ time(r.elapsed_ms) }}</td><td>{{ usage(r) }}</td><td>{{ r.tool_calls }}</td></tr></tbody></table>
      </div>
      <p v-if="stats.nodes">耗时按已记录节点累加，不含等待人工处理的时间。<span v-if="stats.node_count > stats.nodes.length">仅列最近 {{ stats.nodes.length }} 个节点中的关键阶段。</span></p>
    </details>`,
  },
  CheckResults: {
    props: ["results", "checks"],
    computed: {
      rows() {
        if (this.results?.length) return this.results;
        return (this.checks || []).map(c => ({
          label: c.kind === "test_exit_code" ? c.command : [c.path, ...(c.columns || [])].join(" · "),
          detail: "待验收",
        }));
      },
    },
    template: `<ul v-if="rows.length" class="check-results" aria-label="验收结果">
      <li v-for="(row, index) in rows" :key="index" :class="{failed: row.passed === false, passed: row.passed === true}">
        <strong>{{ row.passed === true ? '通过' : row.passed === false ? '失败' : '待验收' }}</strong>
        <span>{{ row.label }}<small v-if="row.passed !== undefined">{{ row.detail }}</small></span>
      </li></ul>`,
  },
  RecoveryActions: {
    props: ["state", "busy"],
    emits: ["recover"],
    computed: {
      actions() {
        if (!this.state) return [];
        if (this.state.run_status === "waiting_user") {
          return this.state.interrupts?.[0]?.actions || ["retry", "modify", "skip", "abort"];
        }
        return this.state.resumable ? ["retry"] : [];
      },
    },
    methods: {
      label(action) {
        if (action === "retry" && this.state.last_error?.unknown_effect) return "核对后重试";
        return {retry: this.state.run_status === "waiting_user" ? "重做此步骤" : "从检查点继续",
          modify: "修改后重试", skip: "跳过", abort: "终止"}[action];
      },
    },
    template: `<div v-if="actions.length" class="workflow-actions">
      <button v-for="a in actions" :key="a" type="button" :class="{danger: a === 'abort'}"
        :disabled="busy" @click="$emit('recover', a)">{{ label(a) }}</button></div>`,
  },
};
