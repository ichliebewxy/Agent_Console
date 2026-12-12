// Composer controls and the lifetime of one chat request.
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
      if (error.name === "AbortError") {
        botMessage.text ||= "已终止本次回答。";
      } else {
        const failure = `请求失败：${error.message}\n\n已保留当前状态，你可以稍后重试。`;
        botMessage.text = botMessage.text ? botMessage.text + "\n\n" + failure : failure;
      }
    } finally {
      watch?.stop();
      this.activeAssistantMessage(botMsgIdx).isThinking = false;
      this.isLoading = false;
      this.abortController = null;
      this.persistState();
      this.$nextTick(() => this.scrollToBottom());
    }
  },

  autoResize(event) {
    const textarea = event.target;
    textarea.style.height = "auto";
    textarea.style.height = `${Math.min(textarea.scrollHeight, 180)}px`;
    this.persistState();
  },

  resetTextareaHeight() {
    if (this.$refs.textarea) this.$refs.textarea.style.height = "auto";
  },

  useSuggestion(text) {
    this.userInput = text;
    this.$nextTick(() => {
      const el = this.$refs.textarea;
      if (!el) return;
      el.focus();
      el.style.height = "auto";
      el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
    });
  },
});
