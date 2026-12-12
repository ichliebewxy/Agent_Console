// Presentation state belongs to the workspace, never to a saved conversation.
window.NebulaNestApp.mixins = [{
  data() {
    return { railCollapsed: false, compactView: false, contextChoice: null };
  },

  computed: {
    showContext() {
      return this.activeView === "chat" &&
        (this.contextChoice ?? (!this.compactView && this.messages.length > 0));
    },
    permissionLabel() {
      return { sandbox: "Docker 沙箱", restricted: "受限权限", relaxed: "宽松权限" }[this.activePermissionMode];
    },
    shortPermission() {
      return { sandbox: "沙箱", restricted: "受限", relaxed: "宽松" }[this.activePermissionMode];
    },
    sessionTitle() {
      const first = this.messages.find(message => message.isUser && message.text);
      return first ? first.text.slice(0, 60) : "新会话";
    },
  },

  mounted() {
    const media = window.matchMedia?.("(max-width: 1180px)");
    if (media) {
      this.updateLayout(media);
      media.addEventListener("change", this.updateLayout);
      this._layoutMedia = media;
    }
  },
  beforeUnmount() {
    this._layoutMedia?.removeEventListener("change", this.updateLayout);
  },
  watch: {
    sessionId() { this.contextChoice = null; },
    activeView() {
      if (this.compactView) this.contextChoice = null;
    },
  },

  methods: {
    updateLayout(event) {
      this.compactView = event.matches;
      this.contextChoice = null;
    },
    async copySessionId() {
      try {
        await navigator.clipboard.writeText(this.sessionId);
        this.notify("会话 ID 已复制");
      } catch {
        this.notify("无法访问剪贴板，请手动选择会话 ID");
      }
    },
    startChat() {
      if (this.isLoading) return;
      this.handleNewChat();
      this.$nextTick(() => {
        this.resetTextareaHeight();
        this.$refs.textarea?.focus();
      });
    },
  },
}];

// A docked inspector becomes a modal drawer on narrow screens. Native dialogs
// handle keyboard focus and restore it to the triggering control on close.
window.NebulaNestApp.components.WorkspaceOverlay = {
  props: { label: String, docked: Boolean, notice: String },
  emits: ["dismiss"],
  mounted() { this.openDialog(); },
  updated() { this.openDialog(); },
  beforeUnmount() { this.$refs.dialog?.close?.(); },
  methods: {
    openDialog() {
      const dialog = this.$refs.dialog;
      if (dialog && !dialog.open) dialog.showModal?.();
    },
  },
  template: `
    <slot v-if="docked"></slot>
    <dialog v-else ref="dialog" class="workspace-overlay" :aria-label="label"
      @cancel.prevent="$emit('dismiss')" @click.self="$emit('dismiss')">
      <slot></slot>
      <div v-if="notice" class="toast" role="status">{{ notice }}</div>
    </dialog>`,
};
