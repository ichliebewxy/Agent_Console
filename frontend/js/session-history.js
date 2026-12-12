// Session creation, history switching and deletion share one request sequence.
Object.assign(window.NebulaNestApp.methods, {
  handleNewChat() {
    if (this.isLoading) {
      this.notify("请先停止或等待当前回答完成");
      return;
    }
    this.historyRequestId += 1;
    this.messages = [];
    this.userInput = "";
    this.checkDrafts = [];
    this.checksOpen = false;
    this.sessionId = "session_" + Date.now();
    this.activeView = "chat";
    this.showHistorySidebar = false;
    this.persistState();
  },

  handleClearChat() {
    return this.deleteSession(this.sessionId);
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
