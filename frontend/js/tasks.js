const workflowNodes = {
  prepare_context: "准备会话上下文",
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
    return this.checkDrafts.map(({kind, target, columns, minRows, uniqueBy}) => {
      target = target.trim();
      if (!target) throw new Error(kind === "test_exit_code" ? "请填写测试命令" : "请填写交付文件路径");
      if (kind === "test_exit_code") return {kind, command: target};
      if (kind === "file_exists" || kind === "file_nonempty") return {kind, path: target};
      const names = columns.split(/[,，]/).map(c => c.trim()).filter(Boolean);
      if (!names.length) throw new Error("请填写表格需要包含的列名");
      if (kind === "table_data") {
        const count = minRows ?? 1;
        if (!Number.isInteger(count) || count < 1 || count > 100000) throw new Error("最少行数应为 1 到 100000 的整数");
        return {kind, path: target, columns: names, min_rows: count, unique_by: uniqueBy?.trim() || null};
      }
      return {kind, path: target, columns: names};
    });
  },
  retryAcceptance(acceptance) {
    if (acceptance.kind === "goal") return this.submitChat("/goal retry " + acceptance.goal_id);
    return this.submitChat(acceptance.request, acceptance.acceptance_checks);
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
    if (action === "retry" && state.last_error?.unknown_effect &&
        !window.confirm("上次写入结果未知。请先到目标系统核对。确认之前的操作没有执行，并再次提交吗？")) return;
    const payload = {action, checkpoint_id: state.checkpoint_id};
    if (action === "modify") {
      const current = state.steps?.find(s => s.id === state.current_step_id || s.status === "failed");
      const detail = window.prompt("请输入修改后的步骤说明", current?.detail || "");
      if (detail === null) return;
      payload.detail = detail.trim();
    }
    this.taskActionId = runId;
    const watch = this.startApprovalWatch?.(state.user_id || this.userId, state.session_id || this.sessionId);
    try {
      const {state: updated} = await taskRequest("/runs/" + encodeURIComponent(runId) + "/resume", {
        method: "POST", headers: {"Content-Type": "application/json", ...watch?.headers}, body: JSON.stringify(payload),
      });
      const msg = this.messages.find(m => m.workflow?.run_id === runId);
      if (msg) {
        msg.workflow = updated;
        msg.plan = {...msg.plan, objective: updated.objective, steps: updated.steps};
        msg.text = updated.final_response || updated.last_error?.message || msg.text;
        msg.artifacts = updated.artifacts || [];
        msg.ragTrace = updated.rag_trace;
        msg.metrics = updated.metrics || null;
      }
      this.notify(this.workflowStatusLabel(updated.run_status));
    } catch (error) {
      this.notify("恢复失败：" + error.message);
    } finally {
      watch?.stop();
      this.taskActionId = "";
      if (this.activeView === "tasks") {
        if (this.taskRunId === runId) await this.selectTask(runId);
        await this.refreshTasks();
      }
      this.persistState();
    }
  },
});
