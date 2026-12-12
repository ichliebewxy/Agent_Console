// Presentation helpers shared by the chat, task center and context sidebar.
const messageFormatters = {
  activeThinkingLabel(msg) {
    const steps = this.agentFlowSteps(msg);
    if (steps.length) {
      return steps[steps.length - 1].label;
    }
    return msg.thinkingText || "正在规划与检索...";
  },

  agentFlowSteps(msg) {
    if (!msg) return [];
    if (Array.isArray(msg.flowSteps) && msg.flowSteps.length) return msg.flowSteps;
    return [
      ...(Array.isArray(msg.ragSteps) ? msg.ragSteps : []),
      ...(Array.isArray(msg.toolSteps) ? msg.toolSteps : []),
    ];
  },

  sourceChunks(msg) {
    const trace = msg.ragTrace || {};
    if (trace.answer_status != null || trace.answer_reason != null || trace.citation_ids != null) {
      const chunks = trace.retrieved_chunks;
      if (trace.answer_status !== "answered" || trace.retrieval_mode === "failed" ||
          !Array.isArray(chunks) || !Array.isArray(trace.citation_ids)) return [];
      // Citation numbers refer to the final ranking, including after query expansion.
      return [...new Set(trace.citation_ids)]
        .filter(id => Number.isInteger(id) && id > 0 && id <= chunks.length && chunks[id - 1]?.filename)
        .map(id => ({ ...chunks[id - 1], citationId: id }));
    }
    // Older saved sessions have no answer decision or explicit citation list.
    if (trace.retrieval_stage === "expanded" || trace.retrieval_mode === "failed") {
      return trace.retrieved_chunks || trace.expanded_retrieved_chunks || [];
    }
    for (const key of ["expanded_retrieved_chunks", "initial_retrieved_chunks", "retrieved_chunks"]) {
      if (Array.isArray(trace[key]) && trace[key].length) return trace[key];
    }
    return [];
  },

  sourceName(source, fallback) {
    const name = source.filename || fallback;
    return source.citationId ? `[${source.citationId}] ${name}` : name;
  },

  answerNotice(trace) {
    if (trace.answer_reason === "invalid_output") return "无法核实模型返回的答案，请稍后重试。";
    if (trace.answer_reason === "invalid_citation") return "无法核实模型引用的片段，请稍后重试。";
    if (trace.answer_status === "abstained") {
      if (trace.answer_reason === "no_candidates") return "知识库未找到相关片段。";
      return "知识库证据不足，无法确认答案。";
    }
    if (trace.answer_reason === "model_unavailable") return "回答服务暂不可用，请稍后重试。";
    return "知识库暂不可用，本轮无法核实引用。";
  },

  formatSourceMeta(source) {
    const meta = [];
    if (source.file_type) meta.push(source.file_type);
    if (source.page_number) meta.push(`页 ${source.page_number}`);
    if (source.rerank_score !== undefined && source.rerank_score !== null) {
      meta.push(`rerank ${Number(source.rerank_score).toFixed(3)}`);
    }
    if (source.retrieval_source) meta.push(source.retrieval_source);
    return meta.join(" / ");
  },

  getFileIcon(fileType) {
    const type = (fileType || "").toLowerCase();
    if (type.includes("pdf")) return "fas fa-file-pdf file-pdf";
    if (type.includes("doc") || type.includes("word")) return "fas fa-file-word file-word";
    if (type.includes("ppt")) return "fas fa-file-powerpoint file-ppt";
    if (type.includes("xls") || type.includes("csv") || type.includes("excel")) return "fas fa-file-excel file-excel";
    if (type.includes("txt") || type.includes("text")) return "fas fa-file-lines file-text";
    return "fas fa-file file-default";
  },

  formatFileSize(bytes) {
    const value = Number(bytes || 0);
    if (value < 1024) return `${value} B`;
    if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
    return `${(value / (1024 * 1024)).toFixed(1)} MB`;
  },

  shouldShowAgentTrace(msg) {
    if (!msg || msg.isUser) return false;
    if (msg.isThinking) return true;
    return Array.isArray(msg.ragSteps) && msg.ragSteps.length > 0;
  },

  toolCallGroups(msg) {
    const groups = new Map();
    for (const [index, step] of (msg && Array.isArray(msg.toolSteps) ? msg.toolSteps : []).entries()) {
      const callId = step.call_id || `${step.tool_name || "tool"}-${index}`;
      if (!groups.has(callId)) {
        groups.set(callId, {
          callId,
          toolName: step.tool_name || "未知工具",
          request: "",
          result: "",
          hasResult: false,
          status: "running",
          statusLabel: "执行中",
          statusIcon: "fas fa-spinner fa-spin",
        });
      }
      const group = groups.get(callId);
      if (step.detail) group.request = step.detail.replace(/^参数\s*[:：]\s*/, "");
      if (["result", "error", "limit"].includes(step.phase)) {
        group.hasResult = true;
        group.result = step.result ?? "";
      }
      if (step.phase === "result") {
        group.status = "success";
        group.statusLabel = "已完成";
        group.statusIcon = "fas fa-check";
      } else if (step.phase === "error") {
        group.status = "error";
        group.statusLabel = "失败";
        group.statusIcon = "fas fa-xmark";
      } else if (step.phase === "limit") {
        group.status = "limit";
        group.statusLabel = "达到上限";
        group.statusIcon = "fas fa-ban";
      }
    }
    return Array.from(groups.values());
  },

  hasPlan(msg) {
    return !!(msg && msg.plan && Array.isArray(msg.plan.steps) && msg.plan.steps.length);
  },

  planSteps(msg) {
    return msg && msg.plan && Array.isArray(msg.plan.steps) ? msg.plan.steps : [];
  },

  planReflections(msg) {
    return msg && msg.plan && Array.isArray(msg.plan.reflections) ? msg.plan.reflections : [];
  },

  planStepStats(msg) {
    const steps = this.planSteps(msg);
    const done = steps.filter((s) => s.status === "done").length;
    const failed = steps.filter((s) => s.status === "failed").length;
    return done + "/" + steps.length + " 已完成" + (failed ? " · " + failed + " 失败" : "");
  },

  planStatusIcon(status) {
    const map = {
      pending: "fas fa-circle",
      in_progress: "fas fa-spinner fa-spin",
      done: "fas fa-check",
      failed: "fas fa-xmark",
      skipped: "fas fa-minus",
    };
    return map[status] || "fas fa-circle";
  },

  planStatusLabel(status) {
    const map = {
      pending: "待执行",
      in_progress: "执行中",
      done: "已完成",
      failed: "失败",
      skipped: "已跳过",
    };
    return map[status] || status;
  },

  workflowStatusLabel(status) {
    const map = {
      planning: "规划中",
      running: "执行中",
      waiting_user: "等待处理",
      rolling_back: "回滚中",
      failed: "已终止",
      completed: "已完成",
      active: "进行中",
      fused: "已达轮次上限",
      impossible: "无法完成",
    };
    return map[status] || status || "";
  },
};
Object.assign(window.NebulaNestApp.methods, messageFormatters);
