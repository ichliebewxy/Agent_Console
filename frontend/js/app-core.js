const { createApp } = Vue;

window.NebulaNestApp = {
  data() {
    return {
      messages: [],
      userInput: "",
      isLoading: false,
      activeView: "chat",
      checkDrafts: [],
      checksOpen: false,
      taskRuns: [],
      taskRunId: "",
      taskState: null,
      taskHistory: [],
      taskListLoading: false,
      taskDetailLoading: false,
      taskListError: "",
      taskDetailError: "",
      taskActionId: "",
      abortController: null,
      userId: "user_" + Math.random().toString(36).slice(2, 11),
      sessionId: "session_" + Date.now(),
      sessions: [],
      historyRequestId: 0,
      deletingSessionId: null,
      runtimeConfig: null,
      configLoading: false,
      sessionResources: { project_id: null, skills: null, memory_read_scopes: ["user", "session"], memory_write_scope: "session", workspace_dir: null, permission_mode: "relaxed" },
      sessionSkillSelection: false,
      sessionResourcesLoading: false,
      pendingApprovals: [],
      sessionResourcesSaving: false,
      activeWorkspaceDir: null,
      activePermissionMode: "relaxed",
      showFolderPicker: false,
      folderPathInput: "",
      folderListing: null,
      folderLoading: false,
      folderError: "",
      mcpForm: {
        name: "",
        transport: "streamable_http",
        url: "",
        command: "",
        args: "",
        headers: "{}",
        env: "{}",
        enabled: true,
      },
      skillForm: {
        name: "",
        description: "",
        instructions: "",
        overwrite: false,
      },
      documents: [],
      documentsLoading: false,
      selectedFile: null,
      isUploading: false,
      uploadProgress: "",
      memories: [],
      memoryLimit: 100,
      memoryListKey: null,
      memoriesHasMore: false,
      memoryScope: "user",
      memoriesLoading: false,
      memoriesAdding: false,
      memoryForm: {
        memory: "",
        infer: false,
      },
      showHistorySidebar: false,
      isComposing: false,
      toast: "",
    };
  },

  computed: {
    stateKey() {
      return `nebulanest-state-${this.userId}`;
    },
    viewTitle() {
      const titles = {
        chat: { eyebrow: "主 Agent 协调检索、工具与执行计划", title: "研究与分析" },
        tasks: { eyebrow: "跨会话查看工作流、交付验收与恢复点", title: "任务中心" },
        knowledge: { eyebrow: "管理本地文档与混合检索索引", title: "知识库" },
        config: { eyebrow: "管理 MCP、Skills 与命令权限", title: "配置中心" },
        memory: { eyebrow: "查看和维护跨会话的用户上下文", title: "长期记忆" },
      };
      return titles[this.activeView] || titles.chat;
    },
    latestAgentMessage() {
      for (let index = this.messages.length - 1; index >= 0; index -= 1) {
        if (!this.messages[index].isUser) return this.messages[index];
      }
      return null;
    },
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
          id: step.call_id || `activity-${index}`,
          title: step.label || step.tool_name || "执行步骤",
          detail: step.result || step.detail || "",
          status,
        };
      });
    },
    contextSources() {
      return this.latestAgentMessage ? this.sourceChunks(this.latestAgentMessage).slice(0, 3) : [];
    },
    contextToolCount() {
      return this.latestAgentMessage ? this.toolCallGroups(this.latestAgentMessage).length : 0;
    },
    contextProgressPercent() {
      const steps = this.contextPlanSteps;
      if (!this.latestAgentMessage) return 0;
      const checks = this.latestAgentMessage.acceptance?.check_results;
      if (checks?.length) return Math.round(100 * checks.filter(c => c.passed).length / checks.length);
      if (!steps.length) return this.isLoading ? 28 : 100;
      const complete = steps.filter((step) => ["done", "skipped"].includes(step.status)).length;
      const active = steps.some((step) => step.status === "in_progress") ? 0.45 : 0;
      return Math.min(100, Math.round(((complete + active) / steps.length) * 100));
    },
    contextProgressText() {
      if (!this.latestAgentMessage) return "等待任务";
      const checks = this.latestAgentMessage.acceptance?.check_results;
      if (checks?.length) return checks.filter(c => c.passed).length + " / " + checks.length + " 项验收";
      if (!this.contextPlanSteps.length) return this.isLoading ? "正在分析" : "已完成";
      const complete = this.contextPlanSteps.filter((step) => ["done", "skipped"].includes(step.status)).length;
      return `${complete} / ${this.contextPlanSteps.length}`;
    },
    contextStatusText() {
      if (this.isLoading) return "执行中";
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

  mounted() {
    this.configureMarked();
    this.restoreIdentity();
    this.restoreState();
    this.loadSessionResources();
    this.syncShellContext();
    if (this.activeView === "tasks") this.startTaskPolling();
    this.$nextTick(() => this.scrollToBottom());
  },

  methods: {
    configureMarked() {
      marked.setOptions({
        highlight(code, lang) {
          const language = hljs.getLanguage(lang) ? lang : "plaintext";
          return hljs.highlight(code, { language }).value;
        },
        langPrefix: "hljs language-",
        breaks: true,
        gfm: true,
      });
      if (window.DOMPurify) {
        DOMPurify.addHook("afterSanitizeAttributes", (node) => {
          for (const attribute of ["href", "src"]) {
            if (!node.hasAttribute(attribute)) continue;
            try {
              const url = new URL(node.getAttribute(attribute), window.location.href);
              const allowed = attribute === "href"
                ? ["http:", "https:", "mailto:"].includes(url.protocol)
                : ["http:", "https:"].includes(url.protocol);
              if (!allowed) node.removeAttribute(attribute);
            } catch (_) {
              node.removeAttribute(attribute);
            }
          }
        });
      }
    },

    restoreIdentity() {
      const savedUserId = localStorage.getItem("nebulanest-user-id");
      if (savedUserId) {
        this.userId = savedUserId;
      } else {
        localStorage.setItem("nebulanest-user-id", this.userId);
      }
    },

    restoreState() {
      const raw = localStorage.getItem(this.stateKey);
      if (!raw) return;
      try {
        const saved = JSON.parse(raw);
        this.sessionId = saved.sessionId || this.sessionId;
        const restoredView = saved.activeView || "chat";
        this.activeView = ["chat", "tasks", "knowledge", "config", "memory"].includes(restoredView)
          ? restoredView
          : "chat";
        this.userInput = saved.userInput || "";
        this.checkDrafts = Array.isArray(saved.checkDrafts) ? saved.checkDrafts : [];
        this.taskRunId = saved.taskRunId || "";
        this.messages = Array.isArray(saved.messages) ? saved.messages : [];
      } catch (error) {
        console.warn("State restore failed", error);
      }
    },

    persistState() {
      const state = {
        sessionId: this.sessionId,
        activeView: this.activeView,
        userInput: this.userInput,
        checkDrafts: this.checkDrafts,
        taskRunId: this.taskRunId,
        messages: this.messages.slice(-80),
      };
      localStorage.setItem(this.stateKey, JSON.stringify(state));
    },

    notify(message, duration = 2400) {
      this.toast = message;
      window.clearTimeout(this._toastTimer);
      this._toastTimer = window.setTimeout(() => {
        this.toast = "";
      }, duration);
    },

    syncShellContext() {
      const shell = document.getElementById("app");
      if (shell) shell.classList.toggle("has-context", this.activeView === "chat");
    },

    switchView(view) {
      this.activeView = view;
      this.showHistorySidebar = false;
      if (view === "knowledge") this.loadDocuments();
      if (view === "config") {
        this.loadRuntimeConfig();
        this.loadSessionResources();
      }
      if (view === "memory") this.loadMemories();
      this.persistState();
    },

    parseMarkdown(text) {
      if (!window.DOMPurify) return this.escapeHtml(text);
      return DOMPurify.sanitize(marked.parse(text || ""), {
        USE_PROFILES: { html: true },
        FORBID_TAGS: ["style", "iframe", "object", "embed", "form", "input", "button", "textarea", "select", "option"],
        FORBID_ATTR: ["style", "target", "srcset"],
        ALLOW_DATA_ATTR: false,
      });
    },

    createId() {
      if (window.crypto && typeof window.crypto.randomUUID === "function") {
        return window.crypto.randomUUID();
      }
      return `id_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
    },

    escapeHtml(text) {
      const div = document.createElement("div");
      div.textContent = text || "";
      return div.innerHTML;
    },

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

    autoResize(event) {
      const textarea = event.target;
      textarea.style.height = "auto";
      textarea.style.height = `${Math.min(textarea.scrollHeight, 180)}px`;
      this.persistState();
    },

    resetTextareaHeight() {
      if (this.$refs.textarea) this.$refs.textarea.style.height = "auto";
    },

    scrollToBottom() {
      if (this.$refs.chatContainer) {
        this.$refs.chatContainer.scrollTop = this.$refs.chatContainer.scrollHeight;
      }
    },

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
  },

  watch: {
    sessionId() {
      this._resourceRequestId = (this._resourceRequestId || 0) + 1;
      this.showFolderPicker = false;
      this.activeWorkspaceDir = null;
      this.activePermissionMode = "relaxed";
      this.sessionResources = { project_id: null, skills: null, memory_read_scopes: ["user", "session"], memory_write_scope: "session", workspace_dir: null, permission_mode: "relaxed" };
      this.sessionSkillSelection = false;
      this.loadSessionResources();
    },
    messages: {
      deep: true,
      handler() {
        this.persistState();
        this.$nextTick(() => this.scrollToBottom());
      },
    },
    userInput() {
      this.persistState();
    },
    checkDrafts: {deep: true, handler() { this.persistState(); }},
    activeView(view) {
      this.persistState();
      this.syncShellContext();
      if (view === "tasks") this.startTaskPolling();
      else this.stopTaskPolling();
    },
  },
  beforeUnmount() {
    this.stopTaskPolling();
  },
};
