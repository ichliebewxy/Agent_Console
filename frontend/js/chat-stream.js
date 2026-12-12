// Decode SSE frames and update the current assistant message segment.
Object.assign(window.NebulaNestApp.methods, {
  async readSseStream(body, botMsgIdx) {
    const reader = body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let serverError = false;
    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) {
          // Route errors may close the stream immediately after the error frame.
          if (serverError) return;
          throw new Error("流式连接提前结束，回答可能不完整。");
        }
        buffer += decoder.decode(value, { stream: true });
        const frames = buffer.split(/\r?\n\r?\n/);
        buffer = frames.pop();
        for (const frame of frames) {
          const kind = this.consumeSseEvent(frame, botMsgIdx);
          if (kind === "[DONE]") {
            // The response is complete even if the transport stays open.
            reader.cancel().catch(() => {});
            return;
          }
          if (kind === "error") serverError = true;
        }
        if (frames.length) this.$nextTick(() => this.scrollToBottom());
      }
    } finally {
      reader.releaseLock();
    }
  },

  consumeSseEvent(eventStr, botMsgIdx) {
    const dataStr = eventStr.split(/\r?\n/)
      .filter(line => line.startsWith("data:"))
      .map(line => line.replace(/^data: ?/, ""))
      .join("\n");
    if (!dataStr || dataStr === "[DONE]") return dataStr;
    try {
      const data = JSON.parse(dataStr);
      if (data.type === "content_boundary") {
        this.startNextAssistantSegment(botMsgIdx);
      } else if (data.type === "content") {
        const botMessage = this.activeAssistantMessage(botMsgIdx);
        botMessage.isThinking = false;
        botMessage.text += data.content;
      } else if (data.type === "trace") {
        this.mergeStreamTrace(botMsgIdx, data.rag_trace);
      } else if (data.type === "metrics") {
        this.activeAssistantMessage(botMsgIdx).metrics = data.metrics;
      } else if (data.type === "rag_step") {
        const botMessage = this.activeAssistantMessage(botMsgIdx);
        botMessage.ragSteps.push(data.step);
        botMessage.flowSteps = botMessage.flowSteps || [];
        botMessage.flowSteps.push(data.step);
      } else if (data.type === "tool_step") {
        const botMessage = this.activeAssistantMessage(botMsgIdx);
        botMessage.toolSteps = botMessage.toolSteps || [];
        botMessage.flowSteps = botMessage.flowSteps || [];
        botMessage.toolSteps.push(data.step);
        botMessage.flowSteps.push(data.step);
        this.scrollToolActivityToEnd(botMessage.id);
      } else if (data.type === "artifacts") {
        const botMessage = this.activeAssistantMessage(botMsgIdx);
        botMessage.artifacts = data.artifacts || [];
      } else if (data.type === "acceptance") {
        const botMessage = this.activeAssistantMessage(botMsgIdx);
        botMessage.acceptance = data.acceptance;
        if (data.response !== undefined) botMessage.text = data.response;
        botMessage.isThinking = false;
      } else if (data.type === "memory_extraction") {
        this.watchMemoryExtraction(data.job_id);
      } else if (data.type === "plan") {
        const botMessage = this.activeAssistantMessage(botMsgIdx);
        if (!botMessage.plan) botMessage.plan = { objective: "", steps: [], reflections: [] };
        if (data.run_id) botMessage.plan.runId = data.run_id;
        botMessage.plan.objective = data.objective || botMessage.plan.objective;
        if (Array.isArray(data.steps)) botMessage.plan.steps = data.steps;
      } else if (data.type === "workflow") {
        const botMessage = this.activeAssistantMessage(botMsgIdx);
        botMessage.workflow = {
          ...(botMessage.workflow || {}),
          run_id: data.run_id || (botMessage.workflow && botMessage.workflow.run_id),
          run_status: data.status || (botMessage.workflow && botMessage.workflow.run_status),
          resumable: data.resumable,
          session_id: this.sessionId,
          checkpoint_id: data.checkpoint_id || botMessage.workflow?.checkpoint_id,
          last_error: data.last_error || data.interrupts?.[0]?.error,
          interrupts: data.interrupts || (botMessage.workflow && botMessage.workflow.interrupts) || [],
        };
      } else if (data.type === "plan_step") {
        const botMessage = this.activeAssistantMessage(botMsgIdx);
        botMessage.flowSteps = botMessage.flowSteps || [];
        botMessage.flowSteps.push(data.step);
      } else if (data.type === "execute") {
        const botMessage = this.activeAssistantMessage(botMsgIdx);
        if (!botMessage.plan) botMessage.plan = { objective: "", steps: [], reflections: [] };
        const target = (botMessage.plan.steps || []).find((s) => s.id === data.step_id);
        if (target) {
          target.status = data.status;
          if (data.result !== undefined) target.result = data.result;
          if (Array.isArray(data.check_results)) target.check_results = data.check_results;
        }
      } else if (data.type === "reflect") {
        const botMessage = this.activeAssistantMessage(botMsgIdx);
        if (!botMessage.plan) botMessage.plan = { objective: "", steps: [], reflections: [] };
        botMessage.plan.reflections = botMessage.plan.reflections || [];
        botMessage.plan.reflections.push({
          decision: data.decision,
          reason: data.reason,
          adjusted: data.adjusted,
        });
      } else if (data.type === "error") {
        const botMessage = this.activeAssistantMessage(botMsgIdx);
        botMessage.isThinking = false;
        botMessage.text += `\n\n工具或模型返回错误：${data.content}`;
      }
      this.persistState();
      return data.type;
    } catch (error) {
      console.warn("SSE parse error", error);
    }
  },

  activeAssistantMessage(botMsgIdx) {
    const root = this.messages[botMsgIdx];
    if (!root || !root.streamGroupId) return root;
    for (let index = this.messages.length - 1; index >= botMsgIdx; index -= 1) {
      if (this.messages[index].streamGroupId === root.streamGroupId) return this.messages[index];
    }
    return root;
  },

  scrollToolActivityToEnd(messageId) {
    this.$nextTick(() => {
      if (!this.$refs.chatContainer) return;
      const scroller = Array.from(
        this.$refs.chatContainer.querySelectorAll("[data-tool-message-id]")
      ).find((element) => element.dataset.toolMessageId === String(messageId));
      if (!scroller) return;
      const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      scroller.scrollTo({
        top: scroller.scrollHeight,
        behavior: reduceMotion ? "auto" : "smooth",
      });
    });
  },

  mergeStreamTrace(botMsgIdx, ragTrace) {
    const root = this.messages[botMsgIdx];
    const target = this.activeAssistantMessage(botMsgIdx);
    if (!root || !target || !root.streamGroupId) {
      if (target) target.ragTrace = ragTrace;
      return;
    }
    const group = this.messages.slice(botMsgIdx).filter(msg => msg.streamGroupId === root.streamGroupId);
    for (const key of ["ragSteps", "toolSteps", "flowSteps"]) {
      target[key] = group.flatMap(msg => msg[key] || []);
      for (const msg of group) {
        if (msg !== target) msg[key] = [];
      }
    }
    target.ragTrace = ragTrace;
  },

  startNextAssistantSegment(botMsgIdx) {
    const current = this.activeAssistantMessage(botMsgIdx);
    if (!current || !current.text.trim()) return;
    this.messages.push({
      id: this.createId(),
      text: "",
      isUser: false,
      isThinking: false,
      thinkingText: "",
      plan: null,
      workflow: null,
      ragTrace: null,
      ragSteps: [],
      toolSteps: [],
      flowSteps: [],
      artifacts: [],
      streamGroupId: current.streamGroupId,
    });
  },
});
