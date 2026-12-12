// Shared application state, persistence, navigation and lifecycle.
const { createApp } = Vue;

window.NebulaNestApp = {
  components: {},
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
    views() {
      return {
        chat: { icon: "fa-comments", title: "对话" },
        tasks: { icon: "fa-list-check", title: "任务中心" },
        knowledge: { icon: "fa-folder-tree", title: "知识库" },
        config: { icon: "fa-sliders", title: "配置中心", label: "运行配置" },
        memory: { icon: "fa-brain", title: "长期记忆" },
      };
    },
    viewTitle() { return this.views[this.activeView] || this.views.chat; },
    latestAgentMessage() {
      for (let index = this.messages.length - 1; index >= 0; index -= 1) {
        if (!this.messages[index].isUser) return this.messages[index];
      }
      return null;
    },
  },

  mounted() {
    this.configureMarked();
    this.restoreIdentity();
    this.restoreState();
    this.loadSessionResources();
    if (this.activeView === "tasks") this.startTaskPolling();
    this.$nextTick(() => this.scrollToBottom());
  },

  methods: {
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

    scrollToBottom() {
      if (this.$refs.chatContainer) {
        this.$refs.chatContainer.scrollTop = this.$refs.chatContainer.scrollHeight;
      }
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

    createId() {
      if (window.crypto && typeof window.crypto.randomUUID === "function") {
        return window.crypto.randomUUID();
      }
      return `id_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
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
      if (view === "tasks") this.startTaskPolling();
      else this.stopTaskPolling();
    },
  },
  beforeUnmount() {
    this.stopTaskPolling();
  },
};
