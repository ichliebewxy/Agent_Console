window.NebulaNestApp.components.RunContext = {
  props: { latestAgentMessage: Object, isLoading: Boolean },
  methods: messageFormatters,
  computed: {
    contextPlanSteps() {
      const msg = this.latestAgentMessage;
      if (!msg) return [];

      const planned = this.planSteps(msg);
      if (planned.length) return planned;

      return this.agentFlowSteps(msg).slice(-5).map((step, index, steps) => {
        let status = "done";
        if (step.phase === "error" || step.status === "failed") status = "failed";
        else if (this.isLoading && index === steps.length - 1) status = "in_progress";
        return {
          id: step.call_id || `activity-${index}`,
          title: step.label || step.tool_name || "执行步骤",
          detail: step.result || step.detail || "",
          status,
        };
      });
    },
    contextSources() {
      if (!this.latestAgentMessage) return [];
      const sources = this.sourceChunks(this.latestAgentMessage);
      return this.latestAgentMessage.ragTrace?.answer_status ? sources : sources.slice(0, 3);
    },
    contextToolCount() {
      return this.latestAgentMessage ? this.toolCallGroups(this.latestAgentMessage).length : 0;
    },
    contextProgressPercent() {
      const steps = this.contextPlanSteps;
      if (!this.latestAgentMessage) return 0;
      const checks = this.latestAgentMessage.acceptance?.check_results;
      if (checks?.length) return Math.round(100 * checks.filter(c => c.passed).length / checks.length);
      if (!steps.length) return this.isLoading ? 28 : 100;
      const complete = steps.filter((step) => ["done", "skipped"].includes(step.status)).length;
      const active = steps.some((step) => step.status === "in_progress") ? 0.45 : 0;
      return Math.min(100, Math.round(((complete + active) / steps.length) * 100));
    },
    contextProgressText() {
      if (!this.latestAgentMessage) return "等待任务";
      const checks = this.latestAgentMessage.acceptance?.check_results;
      if (checks?.length) return checks.filter(c => c.passed).length + " / " + checks.length + " 项验收";
      if (!this.contextPlanSteps.length) return this.isLoading ? "正在分析" : "已完成";
      const complete = this.contextPlanSteps.filter((step) => ["done", "skipped"].includes(step.status)).length;
      return `${complete} / ${this.contextPlanSteps.length}`;
    },
    contextStatusText() {
      if (this.isLoading) return "执行中";
      const workflowStatus = this.latestAgentMessage && this.latestAgentMessage.workflow
        ? this.latestAgentMessage.workflow.run_status
        : "";
      if (workflowStatus) return this.workflowStatusLabel(workflowStatus);
      if (this.latestAgentMessage?.acceptance) return this.workflowStatusLabel(this.latestAgentMessage.acceptance.status);
      if (this.contextPlanSteps.some((step) => step.status === "failed")) return "需处理";
      if (this.contextPlanSteps.some((step) => ["pending", "in_progress"].includes(step.status))) return "待继续";
      return this.latestAgentMessage ? "已完成" : "就绪";
    },
  },
  template: `
    <aside class="context-panel" aria-label="当前任务详情">
      <header class="context-head">
        <div>
          <span class="context-kicker">运行上下文</span>
          <h2>当前任务</h2>
        </div>
        <span :class="['context-state', { running: isLoading }]">
          <i class="fas fa-circle"></i>{{ contextStatusText }}
        </span>
      </header>

      <section class="context-card progress-card">
        <div class="progress-top">
          <div><span>任务进度</span><strong>{{ contextProgressText }}</strong></div>
          <b>{{ contextProgressPercent }}%</b>
        </div>
        <div class="progress-track" role="progressbar" :aria-valuenow="contextProgressPercent" aria-valuemin="0" aria-valuemax="100">
          <span :style="{ width: contextProgressPercent + '%' }"></span>
        </div>

        <div v-if="contextPlanSteps.length" class="context-timeline">
          <article v-for="(step, index) in contextPlanSteps" :key="step.id || index" :class="['context-step', step.status]">
            <span class="context-marker"><i :class="planStatusIcon(step.status)"></i></span>
            <div>
              <strong>{{ step.title }}</strong>
              <small v-if="step.detail || step.result">{{ step.result || step.detail }}</small>
            </div>
          </article>
        </div>
        <div v-else class="context-empty">
          <i class="fas fa-sparkles"></i>
          <p>发送消息后，这里会汇总计划、来源和工具调用。</p>
        </div>
      </section>

      <section v-if="contextSources.length" class="context-section">
        <h3>引用来源</h3>
        <div class="context-sources">
          <article v-for="(source, index) in contextSources" :key="(source.filename || 'source') + '-' + index">
            <span class="source-icon"><i :class="getFileIcon(source.file_type || source.filename)"></i></span>
            <div>
              <strong>{{ sourceName(source, '未知来源') }}</strong>
              <small>{{ formatSourceMeta(source) || '知识库片段' }}</small>
            </div>
          </article>
        </div>
      </section>

      <section class="context-section">
        <h3>本次运行</h3>
        <div class="context-metrics">
          <article><span>计划步骤</span><strong>{{ contextPlanSteps.length }}</strong></article>
          <article><span>工具调用</span><strong>{{ contextToolCount }}</strong></article>
          <article><span>引用来源</span><strong>{{ contextSources.length }}</strong></article>
          <article><span>运行模式</span><strong>{{ isLoading ? '实时' : '就绪' }}</strong></article>
        </div>
      </section>
    </aside>
  `,
};
