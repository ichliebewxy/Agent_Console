Object.assign(window.NebulaNestApp.methods, {
  startApprovalWatch(userId, sessionId) {
    if (!window.crypto?.getRandomValues) return { headers: {}, stop() {} };
    const bytes = window.crypto.getRandomValues(new Uint8Array(32));
    const key = Array.from(bytes, n => n.toString(16).padStart(2, "0")).join("");
    const headers = { "X-Approval-Key": key };
    const url = `/sessions/${encodeURIComponent(userId)}/${encodeURIComponent(sessionId)}/approvals`;
    // Keep the random key inside this request's closures, never in persisted UI state.
    const owner = Symbol();
    const controller = new AbortController();
    const signal = controller.signal;
    let timer, warned = false;
    const answered = new Set();
    const decide = async (id, approve) => {
      const item = this.pendingApprovals.find(p => p.owner === owner && p.id === id);
      if (!item || item.busy || signal.aborted) return;
      item.busy = true;
      try {
        const res = await fetch(url + "/" + encodeURIComponent(id), {
          method: "POST", headers: { ...headers, "Content-Type": "application/json" },
          body: JSON.stringify({ approve }), signal,
        });
        if (!res.ok && res.status !== 409) throw new Error("HTTP " + res.status);
        answered.add(id);
        this.pendingApprovals = this.pendingApprovals.filter(p => p.id !== id || p.owner !== owner);
        if (res.status === 409) this.notify("审批已失效，未重复执行。");
      } catch (error) {
        item.busy = false;
        if (!signal.aborted) this.notify("无法确认审批结果，请检查连接。");
      }
    };
    const poll = async () => {
      try {
        const response = await fetch(url, { headers, cache: "no-store", signal });
        if (!response.ok) throw new Error("HTTP " + response.status);
        const { pending } = await response.json();
        if (signal.aborted) return;
        const ids = new Set(pending.map(p => p.id));
        this.pendingApprovals = this.pendingApprovals.filter(p => p.owner !== owner || ids.has(p.id));
        for (const action of pending) {
          if (answered.has(action.id)) continue; // A poll may have begun before the POST.
          const prior = this.pendingApprovals.find(p => p.owner === owner && p.id === action.id);
          if (prior) prior.remaining_seconds = action.remaining_seconds;
          else this.pendingApprovals.push({ ...action, owner, sessionId, busy: false, decide: allow => decide(action.id, allow) });
        }
      } catch (error) {
        if (!signal.aborted && !warned) {
          warned = true;
          this.notify("审批连接暂时不可用，未确认的请求将自动过期。");
        }
      } finally {
        if (!signal.aborted) timer = setTimeout(poll, 900);
      }
    };
    timer = setTimeout(poll, 750);
    return { headers, stop: () => {
      controller.abort();
      clearTimeout(timer);
      this.pendingApprovals = this.pendingApprovals.filter(p => p.owner !== owner);
    } };
  },

  sessionResourcesUrl(userId = this.userId, sessionId = this.sessionId) {
    return `/sessions/${encodeURIComponent(userId)}/${encodeURIComponent(sessionId)}/resources`;
  },

  async loadSessionResources() {
    const userId = this.userId;
    const sessionId = this.sessionId;
    const requestId = this._resourceRequestId = (this._resourceRequestId || 0) + 1;
    this.sessionResourcesLoading = true;
    try {
      const response = await fetch(this.sessionResourcesUrl(userId, sessionId));
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
      if (requestId !== this._resourceRequestId || userId !== this.userId || sessionId !== this.sessionId) return null;
      this.sessionResources = data;
      this.activeWorkspaceDir = data.workspace_dir || null;
      this.activePermissionMode = data.permission_mode || "relaxed";
      this.sessionSkillSelection = data.skills !== null;
      return data;
    } catch (error) {
      if (requestId === this._resourceRequestId && userId === this.userId && sessionId === this.sessionId) {
        this.notify(`加载会话资源失败：${error.message}`);
      }
      return null;
    } finally {
      if (requestId === this._resourceRequestId) this.sessionResourcesLoading = false;
    }
  },

  async saveSessionResources() {
    if (this.isLoading || this.sessionResourcesLoading || this.sessionResourcesSaving) return false;
    const userId = this.userId;
    const sessionId = this.sessionId;
    const resources = this.sessionResources;
    const body = {
      project_id: (resources.project_id || "").trim() || null,
      skills: this.sessionSkillSelection ? (resources.skills || []) : null,
      memory_read_scopes: resources.memory_read_scopes,
      memory_write_scope: resources.memory_write_scope,
      workspace_dir: resources.permission_mode === "sandbox" ? null : (resources.workspace_dir || "").trim() || null,
      permission_mode: resources.permission_mode || "relaxed",
      ...(resources.approve_local_tools ? { approve_local_tools: true } : {}),
    };
    return this.persistSessionResources(body, userId, sessionId);
  },

  async persistSessionResources(body, userId = this.userId, sessionId = this.sessionId) {
    const requestId = this._resourceRequestId = (this._resourceRequestId || 0) + 1;
    this.sessionResourcesSaving = true;
    try {
      const response = await fetch(this.sessionResourcesUrl(userId, sessionId), {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
      if (requestId !== this._resourceRequestId || userId !== this.userId || sessionId !== this.sessionId) return false;
      this.sessionResources = data;
      this.sessionSkillSelection = data.skills !== null;
      this.activeWorkspaceDir = data.workspace_dir || null;
      this.activePermissionMode = data.permission_mode || "relaxed";
      this.notify("当前会话资源配置已保存");
      return true;
    } catch (error) {
      if (userId === this.userId && sessionId === this.sessionId) {
        this.notify(`保存会话资源失败：${error.message}`);
      }
      return false;
    } finally {
      this.sessionResourcesSaving = false;
    }
  },

  async openFolderPicker() {
    if (this.activePermissionMode === "sandbox") return;
    if (this.isLoading || this.sessionResourcesLoading || this.sessionResourcesSaving) return;
    this.showFolderPicker = true;
    this.folderListing = null;
    await this.browseFolder(this.activeWorkspaceDir || "");
  },

  async browseFolder(path = this.folderPathInput) {
    const requestId = this._folderRequestId = (this._folderRequestId || 0) + 1;
    this.folderLoading = true;
    this.folderError = "";
    this.folderPathInput = path;
    try {
      const query = path ? `?path=${encodeURIComponent(path)}` : "";
      const response = await fetch(`/workspace/folders${query}`);
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
      if (requestId !== this._folderRequestId || !this.showFolderPicker) return;
      this.folderListing = data;
      this.folderPathInput = data.path;
    } catch (error) {
      if (requestId === this._folderRequestId) this.folderError = error.message;
    } finally {
      if (requestId === this._folderRequestId) this.folderLoading = false;
    }
  },

  async setWorkspaceFolder(path) {
    if (this.isLoading || this.sessionResourcesLoading || this.sessionResourcesSaving) return;
    const userId = this.userId;
    const sessionId = this.sessionId;
    // Keep the saved Skill/memory policy when switching folders from the chat.
    const resources = await this.loadSessionResources();
    if (!resources || userId !== this.userId || sessionId !== this.sessionId || this.isLoading) return;
    const saved = await this.persistSessionResources({ ...resources, workspace_dir: path || null }, userId, sessionId);
    if (saved) this.showFolderPicker = false;
  },

  onSessionSkillModeChange(enabled) {
    this.sessionSkillSelection = enabled;
    if (this.sessionSkillSelection && !Array.isArray(this.sessionResources.skills)) {
      this.sessionResources.skills = [];
    }
  },
});
