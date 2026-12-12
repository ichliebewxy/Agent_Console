window.NebulaNestApp.components.MemoryPanel = {
  props: {
    scopes: Array, memoryScope: String, memoryForm: Object, memoryLimit: Number,
    memories: Array, memoriesHasMore: Boolean, memoriesLoading: Boolean, memoriesAdding: Boolean,
  },
  emits: ["refresh", "scope", "add", "edit", "delete", "more", "clear"],
  computed: {
    selectedScope: {
      get() { return this.memoryScope; },
      set(scope) { this.$emit("scope", scope); },
    },
  },
  methods: {
    memoryTypeLabel(type) {
      return ({ profile: "用户信息", preference: "偏好", project: "长期项目", feedback: "反馈纠正" })[type] || type;
    },
  },
  template: `
    <section class="panel-view memory-view">
      <div class="section-head">
        <div>
          <h3>长期记忆</h3>
          <p>按当前会话配置读取用户、项目或会话记忆。自动保存的新记忆写入配置指定的范围。</p>
        </div>
        <button class="secondary-action inline" @click="$emit('refresh')"><i class="fas fa-rotate"></i>刷新</button>
      </div>

      <label class="memory-scope-selector">查看范围
        <select v-model="selectedScope">
          <option v-for="scope in scopes" :key="scope" :value="scope">{{ scope === 'user' ? '用户' : scope === 'project' ? '项目' : '当前会话' }}</option>
        </select>
      </label>
      <div class="memory-composer">
        <textarea v-model="memoryForm.memory" rows="2" placeholder="手动添加当前范围的事实或偏好"></textarea>
        <div class="memory-composer-actions">
          <label class="check-line"><input v-model="memoryForm.infer" type="checkbox"> 由 LLM 抽取为结构化记忆（否则原文照存）</label>
          <button class="primary-action" :disabled="!memoryForm.memory.trim() || memoriesAdding" @click="$emit('add')">
            <i class="fas fa-plus"></i>{{ memoriesAdding ? '添加中' : '添加记忆' }}
          </button>
        </div>
      </div>

      <div class="memory-list">
        <div v-if="memoriesLoading" class="skeleton-stack" aria-label="正在加载记忆"><span></span><span></span><span></span></div>
        <div v-else-if="memories.length === 0" class="muted-row">该范围暂无记忆，可以手动添加。</div>
        <article v-for="mem in memories" :key="mem.id" class="memory-row">
          <div class="memory-row-main">
            <p>{{ mem.memory }}</p>
            <small v-if="mem.metadata && mem.metadata.type">{{ memoryTypeLabel(mem.metadata.type) }}</small>
            <small v-if="mem.updated_at">{{ new Date(mem.updated_at).toLocaleString() }}</small>
          </div>
          <div class="memory-row-actions">
            <button class="icon-edit" @click="$emit('edit', mem)" title="编辑"><i class="fas fa-pen"></i></button>
            <button class="icon-danger" @click="$emit('delete', mem.id)" title="删除"><i class="fas fa-trash"></i></button>
          </div>
        </article>
      </div>

      <div v-if="memories.length" class="memory-footer">
        <button v-if="memoriesHasMore && memoryLimit < 10000" class="secondary-action inline" :disabled="memoriesLoading" @click="$emit('more')">加载更多记忆</button>
        <span v-else-if="memoriesHasMore" class="muted-row">已达到 10000 条显示上限</span>
        <button class="danger-action" @click="$emit('clear')"><i class="fas fa-trash"></i>清空当前范围记忆</button>
      </div>
    </section>
  `,
};
