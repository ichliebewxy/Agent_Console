const workflowNodes = {
  __start__: "开始规划", init_run: "初始化任务", plan: "生成计划", select_step: "选择下一步",
  begin_step_transaction: "准备步骤", execute_agent: "执行步骤", validate_step: "验收步骤",
  retry_step: "自动重试", commit_step: "保存步骤产物", reflect: "评估进度", compensate: "回滚步骤",
  recovery_gate: "等待恢复选择", finalize_success: "完成任务", finalize_failed: "终止任务",
};

async function taskRequest(url, options) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "HTTP " + response.status);
  return data;
}

window.NebulaNestApp.components = {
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
        return {retry: this.state.run_status === "waiting_user" ? "重做此步骤" : "从检查点继续",
          modify: "修改后重试", skip: "跳过", abort: "终止"}[action];
      },
    },
    template: `<div v-if="actions.length" class="workflow-actions">
      <button v-for="a in actions" :key="a" type="button" :class="{danger: a === 'abort'}"
        :disabled="busy" @click="$emit('recover', a)">{{ label(a) }}</button></div>`,
  },
};

Object.assign(window.NebulaNestApp.computed, {
  latestGoalCard() {
    return this.messages.findLast(m => m.acceptance?.kind === "goal");
  },
  taskGroups() {
    const groups = [{label: "等我处理", rows: []}, {label: "运行中", rows: []}, {label: "已结束", rows: []}];
    for (const row of this.taskRuns) {
      const attention = row.run_status === "waiting_user" || row.resumable;
      const finished = ["completed", "failed"].includes(row.run_status);
      groups[attention ? 0 : finished ? 2 : 1].rows.push(row);
    }
    return groups.filter(group => group.rows.length);
  },
  currentTaskStep() {
    return this.taskState?.steps?.find(s => s.id === this.taskState.current_step_id);
  },
});

Object.assign(window.NebulaNestApp.methods, {
  buildAcceptanceChecks() {
    if (!this.checkDrafts.length) return undefined;
    return this.checkDrafts.map(({kind, target, columns}) => {
      target = target.trim();
      if (!target) throw new Error(kind === "test_exit_code" ? "请填写测试命令" : "请填写交付文件路径");
      if (kind === "test_exit_code") return {kind, command: target};
      if (kind === "file_exists") return {kind, path: target};
      const names = columns.split(/[,，]/).map(c => c.trim()).filter(Boolean);
      if (!names.length) throw new Error("请填写表格需要包含的列名");
      return {kind, path: target, columns: names};
    });
  },
  retryAcceptance(acceptance) {
    if (acceptance.kind === "goal") return this.submitChat("/goal retry " + acceptance.goal_id);
    return this.submitChat(acceptance.request, acceptance.acceptance_checks);
  },
  taskStatus(state) {
    if (state.resumable && state.run_status !== "waiting_user") return "待恢复";
    return this.workflowStatusLabel(state.run_status);
  },
  checkpointLabel(checkpoint) {
    return checkpoint.next?.map(n => workflowNodes[n] || n).join("、") || this.workflowStatusLabel(checkpoint.run_status);
  },
  stopTaskPolling() {
    window.clearTimeout(this._taskTimer);
    this.taskListLoading = false;
    this.taskDetailLoading = false;
    this._taskListSequence = (this._taskListSequence || 0) + 1;
    this._taskDetailSequence = (this._taskDetailSequence || 0) + 1;
  },
  startTaskPolling() {
    this.stopTaskPolling();
    this.refreshTasks();
  },
  async refreshTasks() {
    if (this.activeView !== "tasks") return;
    window.clearTimeout(this._taskTimer);
    const seq = this._taskListSequence = (this._taskListSequence || 0) + 1;
    this.taskListLoading = true;
    try {
      const data = await taskRequest("/runs?user_id=" + encodeURIComponent(this.userId));
      if (seq !== this._taskListSequence) return;
      this.taskListError = "";
      this.taskRuns = data.runs || [];
      const selected = this.taskRuns.find(r => r.run_id === this.taskRunId);
      if (this.taskRunId && !selected) this.selectTask("");
      if (selected && (!this.taskState || this.taskDetailError || this.taskState.run_status !== selected.run_status
          || this.taskState.resumable !== !!selected.resumable
          || (selected.checkpoint_id && this.taskState.checkpoint_id !== selected.checkpoint_id))) {
        await this.selectTask(selected.run_id);
      }
    } catch (error) {
      if (seq === this._taskListSequence) this.taskListError = error.message;
    } finally {
      if (seq === this._taskListSequence) {
        this.taskListLoading = false;
        this._taskTimer = window.setTimeout(() => this.refreshTasks(), 5000);
      }
    }
  },
  async selectTask(runId) {
    const seq = this._taskDetailSequence = (this._taskDetailSequence || 0) + 1;
    if (this.taskRunId !== runId) {
      this.taskState = null;
      this.taskHistory = [];
    }
    this.taskRunId = runId;
    this.persistState();
    this.taskDetailError = "";
    this.taskDetailLoading = !!runId;
    if (!runId) return;
    const url = "/runs/" + encodeURIComponent(runId);
    try {
      const [{state}, {checkpoints}] = await Promise.all([
        taskRequest(url), taskRequest(url + "/checkpoints?compact=true"),
      ]);
      if (seq !== this._taskDetailSequence) return;
      this.taskState = state;
      this.taskHistory = checkpoints;
    } catch (error) {
      if (seq === this._taskDetailSequence) this.taskDetailError = error.message;
    } finally {
      if (seq === this._taskDetailSequence) this.taskDetailLoading = false;
    }
  },
  async recoverWorkflow(state, action) {
    const runId = state.run_id;
    if (this.taskActionId || (this.isLoading && state.session_id === this.sessionId)) return;
    const payload = {action, checkpoint_id: state.checkpoint_id};
    if (action === "modify") {
      const current = state.steps?.find(s => s.id === state.current_step_id || s.status === "failed");
      const detail = window.prompt("请输入修改后的步骤说明", current?.detail || "");
      if (detail === null) return;
      payload.detail = detail.trim();
    }
    this.taskActionId = runId;
    try {
      const {state: updated} = await taskRequest("/runs/" + encodeURIComponent(runId) + "/resume", {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
      });
      const msg = this.messages.find(m => m.workflow?.run_id === runId);
      if (msg) {
        msg.workflow = updated;
        msg.plan = {...msg.plan, objective: updated.objective, steps: updated.steps};
        msg.text = updated.final_response || updated.last_error?.message || msg.text;
        msg.artifacts = updated.artifacts || [];
        msg.ragTrace = updated.rag_trace;
      }
      this.notify(this.workflowStatusLabel(updated.run_status));
    } catch (error) {
      this.notify("恢复失败：" + error.message);
    } finally {
      this.taskActionId = "";
      if (this.activeView === "tasks") {
        if (this.taskRunId === runId) await this.selectTask(runId);
        await this.refreshTasks();
      }
      this.persistState();
    }
  },
});
