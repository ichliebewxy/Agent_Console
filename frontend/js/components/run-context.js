window.NebulaNestApp.components.RunContext = {
  props: { latestAgentMessage: Object, isLoading: Boolean },
  emits: ["close"],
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
          id: `activity-${index}`,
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
      if (!this.latestAgentMessage) return null;
      const checks = this.latestAgentMessage.acceptance?.check_results;
      if (checks?.length) return Math.round(100 * checks.filter(c => c.passed).length / checks.length);
      if (!steps.length) return null;
      const done = steps.filter(step => ["done", "skipped"].includes(step.status)).length;
      return Math.round(done / steps.length * 100);
    },
    contextProgressText() {
      if (!this.latestAgentMessage) return "等待任务";
      const checks = this.latestAgentMessage.acceptance?.check_results;
      if (checks?.length) return checks.filter(c => c.passed).length + " / " + checks.length + " 项验收";
      if (!this.contextPlanSteps.length) return "";
      const complete = this.contextPlanSteps.filter((step) => ["done", "skipped"].includes(step.status)).length;
      return `${complete} / ${this.contextPlanSteps.length} 步`;
    },
    contextStatusText() {
      if (this.isLoading) return "执行中";
      const answer = this.latestAgentMessage?.ragTrace?.answer_status;
      if (answer === "abstained") return "证据不足";
      if (answer === "unavailable") return "服务异常";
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
        <h2>当前任务</h2>
        <span :class="['context-state', { 'live-state': isLoading }]">{{ contextStatusText }}</span>
        <button class="topbar-icon" type="button" aria-label="关闭任务详情" @click="$emit('close')"><i class="fas fa-xmark"></i></button>
      </header>
      <div v-if="!latestAgentMessage" class="context-empty">
        <i class="fas fa-list-check"></i>
        <h3>等待任务</h3>
        <p>开始对话后，可在这里查看执行步骤、工具调用和引用来源</p>
      </div>
      <template v-else>
        <section class="context-section" v-if="contextProgressPercent !== null">
          <div class="progress-top">
            <h3>{{ contextProgressText }}</h3>
            <b>{{ contextProgressPercent }}%</b>
          </div>
          <div class="progress-track" role="progressbar" aria-label="任务进度" :aria-valuenow="contextProgressPercent" aria-valuemin="0" aria-valuemax="100">
            <span :style="{ transform: 'scaleX(' + contextProgressPercent / 100 + ')' }"></span>
          </div>
          <ol class="context-timeline" v-if="contextPlanSteps.length">
            <li v-for="(step, index) in contextPlanSteps" :key="step.id || index" :class="['context-step', step.status]">
              <span class="context-marker" role="img" :aria-label="planStatusLabel(step.status)"><i :class="planStatusIcon(step.status)"></i></span>
              <div>
                <strong>{{ step.title }}</strong>
                <small v-if="step.detail || step.result">{{ step.result || step.detail }}</small>
              </div>
            </li>
          </ol>
        </section>

        <section v-if="contextSources.length" class="context-section">
          <h3>引用来源</h3>
          <div class="context-sources">
            <article v-for="(source, index) in contextSources" :key="(source.filename || 'source') + '-' + index">
              <i :class="getFileIcon(source.file_type || source.filename)"></i>
              <div>
                <strong :title="source.filename">{{ sourceName(source, '未知来源') }}</strong>
                <small>{{ formatSourceMeta(source) || '知识库片段' }}</small>
              </div>
            </article>
          </div>
        </section>

        <section class="context-section">
          <h3>本次运行</h3>
          <dl class="context-metrics">
            <div><dt>计划步骤</dt><dd>{{ planSteps(latestAgentMessage).length }}</dd></div>
            <div><dt>工具调用</dt><dd>{{ contextToolCount }}</dd></div>
            <div><dt>引用来源</dt><dd>{{ contextSources.length }}</dd></div>
          </dl>
        </section>
      </template>
    </aside>`,
};
