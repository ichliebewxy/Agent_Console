Object.assign(window.NebulaNestApp.methods, {
  handleKeyDown(event) {
    if (event.key === "Enter" && !event.shiftKey && !this.isComposing) {
      event.preventDefault();
      this.handleSend();
    }
  },

  handleStop() {
    if (this.abortController) this.abortController.abort();
  },

  async handleSend() {
    try {
      await this.submitChat(this.userInput.trim(), this.buildAcceptanceChecks(), true);
    } catch (error) {
      this.notify(error.message);
    }
  },

  async submitChat(text, checks, fromComposer = false) {
    if (!text || this.isLoading || this.isComposing || this.sessionResourcesLoading || this.sessionResourcesSaving) return;

    this.messages.push({ id: this.createId(), text, isUser: true });
    if (fromComposer) this.userInput = "";
    this.isLoading = true;
    this.persistState();
    this.$nextTick(() => {
      this.resetTextareaHeight();
      this.scrollToBottom();
    });

    this.messages.push({
      id: this.createId(),
      text: "",
      isUser: false,
      isThinking: true,
      thinkingText: "主 Agent 正在规划并选择小 Agent...",
      plan: null,
      workflow: null,
      ragTrace: null,
      ragSteps: [],
      toolSteps: [],
      flowSteps: [],
      artifacts: [],
      streamGroupId: this.createId(),
    });
    const botMsgIdx = this.messages.length - 1;
    this.abortController = new AbortController();
    let accepted = false;
    const watch = this.startApprovalWatch?.(this.userId, this.sessionId);

    try {
      const response = await fetch("/chat/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...watch?.headers },
        body: JSON.stringify({ message: text, user_id: this.userId, session_id: this.sessionId, acceptance_checks: checks }),
        signal: this.abortController.signal,
      });
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(Array.isArray(error.detail) ? error.detail.map(row => row.msg).join(" · ") : error.detail || "HTTP " + response.status);
      }
      accepted = true;
      if (fromComposer) {
        this.checkDrafts = [];
        this.checksOpen = false;
      }
      if (!response.body) throw new Error("浏览器不支持流式响应");
      await this.readSseStream(response.body, botMsgIdx);
    } catch (error) {
      if (fromComposer && !accepted && !this.userInput) this.userInput = text;
      const botMessage = this.activeAssistantMessage(botMsgIdx);
      botMessage.isThinking = false;
      botMessage.text = error.name === "AbortError"
        ? (botMessage.text || "已终止本次回答。")
        : `请求失败：${error.message}\n\n已保留当前状态，你可以稍后重试。`;
    } finally {
      watch?.stop();
      this.isLoading = false;
      this.abortController = null;
      this.persistState();
      this.$nextTick(() => this.scrollToBottom());
    }
  },

  async readSseStream(body, botMsgIdx) {
    const reader = body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let eventEndIndex;
      while ((eventEndIndex = buffer.indexOf("\n\n")) !== -1) {
        const eventStr = buffer.slice(0, eventEndIndex);
        buffer = buffer.slice(eventEndIndex + 2);
        this.consumeSseEvent(eventStr, botMsgIdx);
      }
      this.$nextTick(() => this.scrollToBottom());
    }
  },

  consumeSseEvent(eventStr, botMsgIdx) {
    if (!eventStr.startsWith("data: ")) return;
    const dataStr = eventStr.slice(6);
    if (dataStr === "[DONE]") return;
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
    for (let index = botMsgIdx; index < this.messages.length; index += 1) {
      const message = this.messages[index];
      if (message === target || message.streamGroupId !== root.streamGroupId) continue;
      target.ragSteps.push(...(message.ragSteps || []));
      target.toolSteps.push(...(message.toolSteps || []));
      target.flowSteps.push(...(message.flowSteps || []));
      message.ragSteps = [];
      message.toolSteps = [];
      message.flowSteps = [];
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

  async handleHistory() {
    this.showHistorySidebar = true;
    try {
      const response = await fetch(`/sessions/${this.userId}`);
      if (!response.ok) throw new Error("Failed to load sessions");
      const data = await response.json();
      this.sessions = data.sessions || [];
    } catch (error) {
      this.notify(`加载历史失败：${error.message}`);
    }
  },

  async deleteSession(sessionId) {
    if (this.deletingSessionId || (this.isLoading && sessionId === this.sessionId)) return;
    if (!window.confirm("确定删除该会话及其记忆和产物吗？此操作不可恢复。")) return;
    this.deletingSessionId = sessionId;
    try {
      const response = await fetch(`/sessions/${encodeURIComponent(this.userId)}/${encodeURIComponent(sessionId)}`, {
        method: "DELETE",
      });
      if (!response.ok && response.status !== 404) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.detail || `HTTP ${response.status}`);
      }
      this.sessions = this.sessions.filter((session) => session.session_id !== sessionId);
      if (sessionId === this.sessionId) this.handleNewChat();
      this.notify("会话已删除");
    } catch (error) {
      this.notify(`删除会话失败：${error.message}`);
    } finally {
      this.deletingSessionId = null;
    }
  },

  async loadSession(sessionId) {
    if (this.isLoading) {
      this.notify("请先停止或等待当前回答完成");
      return;
    }
    const userId = this.userId;
    const requestId = ++this.historyRequestId;
    if (this.sessionId !== sessionId) {
      this.checkDrafts = [];
      this.checksOpen = false;
    }
    this.sessionId = sessionId;
    this.activeView = "chat";
    this.showHistorySidebar = false;
    this.messages = [];
    this.persistState();
    try {
      const response = await fetch(`/sessions/${encodeURIComponent(userId)}/${encodeURIComponent(sessionId)}`);
      if (!response.ok) throw new Error("Failed to load session messages");
      const data = await response.json();
      if (requestId !== this.historyRequestId || userId !== this.userId || sessionId !== this.sessionId) return;
      this.messages = (data.messages || []).map((msg) => ({
        id: this.createId(),
        text: msg.content,
        isUser: msg.type === "human",
        plan: msg.plan || null,
        workflow: msg.workflow || null,
        acceptance: msg.acceptance || null,
        metrics: msg.metrics || msg.workflow?.metrics || null,
        ragTrace: msg.rag_trace || null,
        ragSteps: [],
        toolSteps: [],
        flowSteps: [],
        artifacts: msg.artifacts || [],
      }));
      this.persistState();
      this.$nextTick(() => this.scrollToBottom());
    } catch (error) {
      if (requestId === this.historyRequestId && userId === this.userId && sessionId === this.sessionId) {
        this.notify(`加载会话失败：${error.message}`);
      }
    }
  },

});
