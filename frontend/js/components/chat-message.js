window.NebulaNestApp.components.ChatMessage = {
  components: runDetails,
  props: { msg: Object, index: Number, isLoading: Boolean, isRecovering: Boolean, latestGoal: Boolean },
  emits: ["recover", "retry"],
  methods: { ...messageFormatters, ...markdownMethods },
  computed: {
    calls() {
      return this.toolCallGroups(this.msg);
    },
    showCallDetails() {
      return !this.msg.text || this.calls.some(call => call.status !== "success");
    },
  },
  template: `
    <article :class="['message', msg.isUser ? 'from-user' : 'from-agent']">
      <div class="message-role">
        <img v-if="!msg.isUser" src="assets/agent-console-logo.png" width="24" height="24" alt="">
        <span>{{ msg.isUser ? '你' : 'Agent Console' }}</span>
      </div>

      <div v-if="!msg.isUser && shouldShowAgentTrace(msg)" class="message-bubble thinking">
        <div v-if="msg.isThinking && !msg.text" class="thinking-line" role="status">
          <span class="activity-node" aria-hidden="true"></span>
          {{ activeThinkingLabel(msg) }}
        </div>
        <details v-if="msg.ragSteps?.length" class="activity-log" :open="msg.isThinking && !msg.text">
          <summary>检索过程 <small>{{ msg.ragSteps.length }} 步</small></summary>
          <ol class="activity-list rag-steps">
            <li v-for="(step, sIdx) in msg.ragSteps" :key="sIdx">
              <span class="activity-node" aria-hidden="true"></span>
              <div class="step-copy">
                <b>{{ step.label }}</b>
                <small v-if="step.detail">{{ step.detail }}</small>
              </div>
            </li>
          </ol>
        </details>
      </div>

      <aside
        v-if="!msg.isUser && hasPlan(msg)"
        class="plan-panel"
        aria-label="任务计划"
      >
        <div class="plan-heading">
          <span class="plan-icon"><i class="fas fa-list-check"></i></span>
          <strong>执行计划</strong>
          <span
            v-if="msg.workflow && msg.workflow.run_status"
            :class="['workflow-badge', msg.workflow.run_status]"
          >{{ workflowStatusLabel(msg.workflow.run_status) }}</span>
          <small>{{ planStepStats(msg) }}</small>
        </div>
        <ol class="activity-list plan-list">
          <li
            v-for="(step, pIdx) in planSteps(msg)"
            :key="step.id || pIdx"
            :class="['plan-step', step.status]"
            :title="planStatusLabel(step.status)"
          >
            <span class="activity-node" role="img" :aria-label="planStatusLabel(step.status)">
              <i :class="planStatusIcon(step.status)" aria-hidden="true"></i>
            </span>
            <div class="plan-copy">
              <b>{{ step.title }}</b>
              <small v-if="step.detail">{{ step.detail }}</small>
              <small v-if="step.result" class="plan-result">{{ step.result }}</small>
              <check-results :checks="step.acceptance_checks" :results="step.check_results"></check-results>
            </div>
          </li>
        </ol>
        <div
          v-if="msg.workflow && msg.workflow.run_status === 'waiting_user'"
          class="workflow-recovery"
        >
          <p>{{ (msg.workflow.last_error && msg.workflow.last_error.message) || '当前步骤未通过验证，请选择后续操作。' }}</p>
          <recovery-actions :state="msg.workflow" :busy="isLoading || isRecovering"
            @recover="$emit('recover', {...msg.workflow, steps: planSteps(msg)}, $event)"></recovery-actions>
        </div>
        <div v-if="planReflections(msg).length" class="plan-reflections">
          <div v-for="(refl, rIdx) in planReflections(msg)" :key="rIdx" class="plan-reflection">
            <i class="fas fa-rotate"></i>
            <span>{{ refl.reason || (refl.decision === 'complete' ? '目标已达成，结束执行' : refl.decision === 'stop' ? '遇到阻塞，停止执行' : '继续执行') }}</span>
          </div>
        </div>
      </aside>

      <details
        v-if="!msg.isUser && calls.length"
        class="activity-log tool-activity-bubble"
        aria-label="工具调用"
        :open="showCallDetails"
      >
        <summary>工具调用 <small>{{ calls.length }} 次</small></summary>
        <div
          class="activity-list tool-call-list"
          :data-tool-message-id="msg.id || index"
          role="log"
          tabindex="0"
          aria-label="工具调用记录"
          aria-live="polite"
          aria-relevant="additions text"
        >
          <article v-for="(call, cIdx) in calls" :key="call.callId" :class="['tool-call-card', call.status]">
            <header>
              <span class="activity-node" aria-hidden="true"><i :class="call.statusIcon"></i></span>
              <strong>{{ call.toolName }}</strong>
              <small>#{{ cIdx + 1 }} · {{ call.statusLabel }}</small>
            </header>
            <div class="tool-call-exchange">
              <div class="tool-call-payload request">
                <span>参数</span>
                <pre tabindex="0">{{ call.request || '无参数' }}</pre>
              </div>
              <div
                v-if="call.hasResult"
                :class="['tool-call-payload', 'response', { error: call.status === 'error', limit: call.status === 'limit' }]"
              >
                <span>{{ call.status === 'error' ? '失败原因' : (call.status === 'limit' ? '限制信息' : '结果') }}</span>
                <pre tabindex="0">{{ call.result || (call.status === 'error' ? '工具执行失败，未返回错误详情' : '无返回内容') }}</pre>
              </div>
              <div v-else class="tool-call-pending">等待工具返回</div>
            </div>
          </article>
        </div>
      </details>

      <div v-if="msg.isUser || msg.text" class="message-bubble" v-html="msg.isUser ? escapeHtml(msg.text) : parseMarkdown(msg.text)"></div>
      <aside v-if="msg.acceptance" class="plan-panel" aria-label="交付验收">
        <div class="plan-heading"><strong>{{ msg.acceptance.kind === 'goal' ? 'Goal 验收' : '交付验收' }}</strong>
          <span :class="['workflow-badge', msg.acceptance.status]">{{ workflowStatusLabel(msg.acceptance.status) }}</span></div>
        <check-results :results="msg.acceptance.check_results"></check-results>
        <div v-if="msg.acceptance.status === 'waiting_user' && (msg.acceptance.kind !== 'goal' || latestGoal)" class="workflow-actions">
          <button type="button" :disabled="isLoading" @click="$emit('retry', msg.acceptance)">重新执行并验收</button>
        </div>
      </aside>

      <div v-if="!msg.isUser && msg.artifacts && msg.artifacts.length" class="artifact-panel">
        <div class="artifact-title">
          <strong>{{ msg.workflow ? '交付文件' : '会话文件' }}</strong>
          <small>{{ msg.artifacts.length }} 个</small>
        </div>
        <div class="artifact-list">
          <a
            v-for="artifact in msg.artifacts"
            :key="artifact.path"
            :href="artifact.download_url"
            :download="artifact.name"
            class="artifact-link"
            :title="'下载 ' + artifact.path"
          >
            <i :class="getFileIcon(artifact.name)"></i>
            <span>
              <b>{{ artifact.name }}</b>
              <small><span>{{ artifact.path }}</span>{{ formatFileSize(artifact.size) }}</small>
            </span>
            <i class="fas fa-download"></i>
          </a>
        </div>
      </div>

      <run-metrics v-if="!msg.isUser && msg.metrics" :stats="msg.metrics" :steps="msg.plan?.steps"></run-metrics>
      <p v-if="msg.ragTrace?.answer_status === 'abstained'" class="muted-row" role="status">{{ answerNotice(msg.ragTrace) }}</p>
      <p v-else-if="msg.ragTrace?.answer_status === 'unavailable'" class="task-error" role="status">{{ answerNotice(msg.ragTrace) }}</p>
      <p v-else-if="msg.ragTrace?.retrieval_mode === 'failed'" class="task-error" role="status">知识库暂不可用，本轮无法核实引用。</p>
      <p v-else-if="msg.ragTrace?.retrieval_mode === 'partial'" class="muted-row">部分检索失败，仅展示可用结果。</p>
      <p v-else-if="msg.ragTrace?.retrieval_mode?.endsWith('_empty')" class="muted-row">知识库未找到相关片段。</p>
      <details v-if="!msg.isUser && sourceChunks(msg).length" class="trace-panel">
        <summary>检索与调用轨迹</summary>
        <div class="trace-grid">
          <span>工具</span><b>{{ msg.ragTrace.tool_name || '未使用' }}</b>
          <span>召回模式</span><b>{{ msg.ragTrace.retrieval_mode || '未知' }}</b>
          <span>评分模型</span><b>{{ msg.ragTrace.grade_model || '-' }}</b>
          <span>评分路由</span><b>{{ msg.ragTrace.grade_score || '-' }} / {{ msg.ragTrace.grade_route || '-' }}</b>
          <span>重排模型</span><b>{{ msg.ragTrace.rerank_model || (msg.ragTrace.rerank_enabled ? '已配置' : '未启用') }}</b>
          <span>重排状态</span><b>{{ msg.ragTrace.rerank_applied ? '已应用' : msg.ragTrace.rerank_attempted ? '已回退' : '未应用' }}{{ msg.ragTrace.rerank_error ? ' / ' + msg.ragTrace.rerank_error : '' }}</b>
          <template v-if="msg.ragTrace.sparse_version"><span>稀疏索引</span><b>v{{ msg.ragTrace.sparse_version }}</b></template>
          <span>候选数</span><b>{{ msg.ragTrace.candidate_count || '-' }} / {{ msg.ragTrace.candidate_k || '-' }}</b>
          <span>叶子层级</span><b>{{ msg.ragTrace.leaf_retrieve_level || '-' }}</b>
          <span>Auto-merge</span><b>{{ msg.ragTrace.auto_merge_applied ? '已应用' : '未应用' }}{{ msg.ragTrace.auto_merge_replaced_chunks ? ' / ' + msg.ragTrace.auto_merge_replaced_chunks : '' }}</b>
        </div>
        <div v-if="sourceChunks(msg).length" class="sources">
          <h4>引用片段</h4>
          <div v-for="(chunk, cIdx) in sourceChunks(msg)" :key="cIdx" class="source-row">
            <div>
              <strong>{{ sourceName(chunk, 'Unknown') }}</strong>
              <span>{{ formatSourceMeta(chunk) }}</span>
            </div>
            <p>{{ chunk.text }}</p>
          </div>
        </div>
      </details>
    </article>
  `,
};
