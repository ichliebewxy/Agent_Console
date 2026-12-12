window.NebulaNestApp.components.TaskCenter = {
  components: runDetails,
  props: {
    taskRunId: String, taskGroups: Array, taskHistory: Array, taskState: Object, currentTaskStep: Object,
    taskListLoading: Boolean, taskListError: String, taskDetailLoading: Boolean, taskDetailError: String,
    taskActionId: String, sessionId: String, isLoading: Boolean,
  },
  emits: ["refresh", "select", "open-session", "recover"],
  methods: {
    ...messageFormatters,
    taskStatus(state) {
      if (state.resumable && state.run_status !== "waiting_user") return "待恢复";
      return this.workflowStatusLabel(state.run_status);
    },
    checkpointLabel(checkpoint) {
      return checkpoint.next?.map(n => workflowNodes[n] || n).join("、") || this.workflowStatusLabel(checkpoint.run_status);
    },
  },
  template: `
    <section :class="['panel-view', 'task-center', {selected: taskRunId, empty: !taskRunId && !taskGroups.length}]">
      <div class="task-index">
        <header class="section-head"><h3>全部工作流</h3>
          <button class="secondary-action inline" type="button" :disabled="taskListLoading" @click="$emit('refresh')">刷新</button>
        </header>
        <p v-if="taskListError" class="task-error" role="alert">任务加载失败 · {{ taskListError }}</p>
        <div v-else-if="!taskGroups.length" class="task-empty" role="status">
          <strong>{{ taskListLoading ? '正在读取任务…' : '还没有工作流任务' }}</strong>
          <p v-if="!taskListLoading" class="muted-row">在对话中发起多步骤任务后，可在这里查看进度、验收结果和交付文件</p>
        </div>
        <section v-for="group in taskGroups" :key="group.label" class="task-group">
          <h4>{{ group.label }} <small>{{ group.rows.length }}</small></h4>
          <button v-for="run in group.rows" :key="run.run_id" type="button" class="task-row" :aria-pressed="taskRunId === run.run_id" @click="$emit('select', run.run_id)">
            <strong :title="run.request || run.run_id">{{ run.request || run.run_id }}</strong>
            <span><b :class="['workflow-badge', run.run_status]">{{ taskStatus(run) }}</b><span>{{ run.current_step_title }}</span></span>
            <small>{{ run.session_id }}<time v-if="run.updated_at" :datetime="run.updated_at">{{ new Date(run.updated_at).toLocaleString() }}</time></small>
          </button>
        </section>
      </div>
      <article class="task-detail" aria-label="任务详情" :aria-busy="taskDetailLoading">
        <button v-if="taskRunId" class="secondary-action inline task-back" @click="$emit('select', '')">返回任务列表</button>
        <p v-if="taskDetailError" class="task-error" role="alert">{{ taskDetailError }} <button class="secondary-action inline" @click="$emit('select', taskRunId)">重新加载</button></p>
        <p v-else-if="!taskState" class="muted-row task-empty">{{ taskDetailLoading ? '正在读取检查点…' : '从左侧选择任务，查看步骤和交付文件' }}</p>
        <template v-if="taskState && !taskDetailError">
          <header><span :class="['workflow-badge', taskState.run_status]">{{ taskStatus(taskState) }}</span>
            <h3>{{ taskState.request || taskState.objective }}</h3>
            <button class="task-session" type="button" :disabled="isLoading" @click="$emit('open-session', taskState.session_id)">打开所属会话 · {{ taskState.session_id }}</button>
          </header>
          <button v-if="taskState.parent_run_id" type="button" class="task-session" @click="$emit('select', taskState.parent_run_id)">查看分叉来源 · {{ taskState.parent_run_id.slice(0, 8) }}</button>
          <run-metrics v-if="taskState.metrics?.node_count" :stats="taskState.metrics" :steps="taskState.steps" expanded></run-metrics>
          <section v-if="taskState.resumable || currentTaskStep" class="task-recovery" :class="{resumable: taskState.resumable}">
            <h4>{{ taskState.resumable ? '恢复位置' : '当前步骤' }}</h4>
            <p>{{ currentTaskStep?.title || checkpointLabel(taskState) }}</p>
            <p v-if="taskState.last_error" class="task-error">{{ taskState.last_error.message }}</p>
            <recovery-actions v-if="taskState.resumable" :state="taskState" :busy="!!taskActionId || (isLoading && sessionId === taskState.session_id)" @recover="$emit('recover', taskState, $event)"></recovery-actions>
            <small v-if="taskActionId === taskState.run_id" role="status">正在恢复执行…</small>
          </section>
          <section><h4>执行步骤</h4>
            <p v-if="!taskState.steps.length" class="muted-row">正在生成计划</p>
            <ol class="task-steps"><li v-for="s in taskState.steps" :key="s.id"><div>
              <strong>{{ s.title }}</strong> <small>{{ planStatusLabel(s.status) }}</small>
              <check-results :results="s.check_results" :checks="s.acceptance_checks"></check-results>
            </div></li></ol>
          </section>
          <section><h4>已交付文件 <small>{{ taskState.artifacts?.length || 0 }}</small></h4>
            <p v-if="!taskState.artifacts?.length" class="muted-row">暂无已提交的文件</p>
            <a v-for="f in taskState.artifacts" :key="f.path" class="task-file" :href="f.download_url" :download="f.name">
              <i class="fas fa-download" aria-hidden="true"></i>{{ f.path }} <small>{{ formatFileSize(f.size) }}</small></a>
          </section>
          <details class="task-checkpoints"><summary>检查点记录 <small>{{ taskHistory.length }}</small></summary>
            <ol><li v-for="cp in taskHistory" :key="cp.checkpoint_id">
              <span>{{ cp.checkpoint_id === taskState.checkpoint_id ? '当前检查点' : '#' + cp.sequence }}</span>
              <div><strong>{{ checkpointLabel(cp) }}</strong><small>{{ cp.step_title }} · {{ new Date(cp.created_at).toLocaleString() }}</small></div>
            </li></ol>
          </details>
        </template>
      </article>
    </section>
  `,
};
