window.NebulaNestApp.components.PromptOptimization = {
  data() {
    return { snapshot: null, rounds: 3, saving: false, error: "", timer: null, sequence: 0 };
  },
  computed: {
    job() { return this.snapshot?.job; },
    running() { return ["running", "cancelling"].includes(this.job?.status); },
    budget() { return 24 + 17 * this.rounds; },
    result() { return this.job?.status === "completed" ? this.job.result : null; },
    best() { return this.result?.candidates[this.result.best_index]; },
    decision() {
      const { candidates, best_index, best_test_score, baseline_test_score } = this.result;
      if (!best_index || this.best.validation_score <= candidates[0].validation_score) return "验证集准确率没有提高，保留当前提示词。";
      if (this.best.prompt === candidates[0].prompt) return "最佳规则与起始版本相同，无需更改。";
      if (best_test_score < baseline_test_score) return "留出集准确率下降，无法启用该候选。";
      if (this.snapshot.active_prompt === this.best.prompt) return "最佳提示词已在所有会话中启用。";
      if (this.snapshot.active_prompt !== candidates[0].prompt) return "当前提示词已变更，请重新优化。";
      return "";
    },
  },
  mounted() { this.request(); },
  beforeUnmount() {
    window.clearTimeout(this.timer);
    this.sequence++;
  },
  methods: {
    percent(score) { return (score * 100).toLocaleString("zh-CN", { maximumFractionDigits: 1 }) + "%"; },
    async request(path = "", body = {}) {
      if (this.saving) return;
      window.clearTimeout(this.timer);
      // A cancel request can overtake an in-flight poll.
      const sequence = ++this.sequence;
      this.saving = !!path;
      this.error = "";
      try {
        const response = await fetch("/prompt-optimization" + path, path ? {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
        } : undefined);
        const data = await response.json();
        if (sequence !== this.sequence) return;
        if (!response.ok) throw new Error(data.detail || "HTTP " + response.status);
        this.snapshot = data;
        if (this.running) this.timer = window.setTimeout(() => this.request(), 2000);
      } catch (error) {
        if (sequence === this.sequence) this.error = error.message;
      } finally {
        if (sequence === this.sequence) this.saving = false;
      }
    },
    start() {
      const replace = this.result ? "新任务将替换上次的评测结果。" : "";
      if (window.confirm(`本次最多调用模型 ${this.budget} 次，可能产生费用。${replace}确认开始优化吗？`)) {
        this.request("/runs", { rounds: this.rounds });
      }
    },
    apply() {
      if (!this.decision && window.confirm("确认保存最佳提示词？所有会话的知识库判分将立即使用它。")) {
        this.request("/runs/" + encodeURIComponent(this.job.id) + "/apply");
      }
    },
    reset() {
      if (window.confirm("确认恢复内置提示词？更改将保存并立即用于所有会话。")) this.request("/reset");
    },
  },
  template: `
    <section class="prompt-optimization">
      <div class="section-head">
        <div>
          <h3>优化检索判分提示词</h3>
          <p>判分模型决定是否保留首轮检索结果。GEPA 只改写提示词中的相关性判断规则，按验证集准确率选出最佳版本。</p>
        </div>
        <button class="secondary-action inline" :disabled="saving" @click="request()"><i class="fas fa-rotate"></i>刷新</button>
      </div>
      <p v-if="error" role="alert">{{ error }}。请刷新以核对任务状态。</p>
      <p v-else-if="!snapshot" role="status">正在读取优化配置…</p>
      <template v-if="snapshot">
        <div class="optimization-card">
          <div class="optimization-line">
            <strong>判分模型　{{ snapshot.grade_model }}</strong>
            <strong>反思模型　{{ snapshot.reflection_model }}</strong>
          </div>
          <p>仅使用 32 道公开手册题和已存档的检索片段，训练 16 题，验证和留出各 8 题。不会发送会话内容或上传的文档。</p>
          <details>
            <summary>当前判分规则 · {{ snapshot.is_default ? '内置版本' : '已启用优化版本' }}</summary>
            <pre>{{ snapshot.active_prompt }}</pre>
          </details>
          <p v-if="!snapshot.available" role="alert">{{ snapshot.unavailable_reason }}</p>
          <div v-if="running" class="optimization-line">
            <span role="status">{{ job.status === 'running' ? '优化中' : '正在停止' }} · {{ job.rounds }} 轮 · 已调用 {{ job.calls }} / {{ job.max_calls }} 次</span>
            <progress aria-label="模型调用预算用量" :max="job.max_calls" :value="job.calls"></progress>
            <button class="secondary-action inline" :disabled="saving || job.status === 'cancelling'"
              @click="request('/runs/' + encodeURIComponent(job.id) + '/cancel')">停止优化</button>
          </div>
          <div v-else class="optimization-line">
            <label>优化轮数
              <select v-model.number="rounds" :disabled="saving || !snapshot.available">
                <option v-for="n in 10" :value="n" :key="n">{{ n }}</option>
              </select>
            </label>
            <span>最多 {{ budget }} 次模型调用，可能产生费用</span>
            <button class="primary-action" :disabled="saving || !snapshot.available || !!error" @click="start">开始优化</button>
            <button v-if="!snapshot.is_default" class="secondary-action inline" :disabled="saving || !!error" @click="reset">恢复内置提示词</button>
          </div>
          <p v-if="job?.status === 'failed'" role="alert">优化失败　{{ job.error }}</p>
          <p v-if="job?.status === 'cancelled'" role="status">优化已停止，已调用模型 {{ job.calls }} 次。</p>
        </div>
        <div v-if="result" class="optimization-card" :key="job.id">
          <div class="optimization-line">
            <h4>判分准确率</h4>
            <span>本次设置 {{ job.rounds }} 轮 · 实际调用 {{ job.calls }} 次</span>
          </div>
          <div class="optimization-scores">
            <div>验证集 · 起始 → 最佳<strong>{{ percent(result.candidates[0].validation_score) }} → {{ percent(best.validation_score) }}</strong></div>
            <div>留出集 · 起始 → 最佳<strong>{{ percent(result.baseline_test_score) }} → {{ percent(result.best_test_score) }}</strong></div>
          </div>
          <details v-for="(candidate, i) in result.candidates" :key="i" :open="i === result.best_index">
            <summary>{{ i ? '候选 ' + i + ' · 源自 ' + (candidate.parent ? '候选 ' + candidate.parent : '起始版本') : '起始版本' }}
              · 验证 {{ percent(candidate.validation_score) }} <b v-if="i === result.best_index">最佳</b>
            </summary>
            <pre>{{ candidate.prompt }}</pre>
          </details>
          <p v-if="decision" role="status">{{ decision }}</p>
          <div v-else class="optimization-line">
            <span>请先核对最佳提示词。启用后将保存并立即用于所有会话。</span>
            <button class="primary-action" :disabled="saving || !!error" @click="apply">启用最佳提示词</button>
          </div>
        </div>
      </template>
    </section>
  `,
};
