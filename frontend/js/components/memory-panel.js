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
          <h3>已保存的记忆</h3>
          <p>可查看的范围由当前会话配置决定。自动提取的记忆按配置写入。</p>
        </div>
        <button class="secondary-action inline" :disabled="memoriesLoading" @click="$emit('refresh')">
          <i class="fas fa-rotate" aria-hidden="true"></i>刷新
        </button>
      </div>

      <label class="memory-scope-selector">当前范围
        <select v-model="selectedScope">
          <option v-for="scope in scopes" :key="scope" :value="scope">{{ scope === 'user' ? '用户' : scope === 'project' ? '项目' : '当前会话' }}</option>
        </select>
      </label>
      <div class="memory-composer">
        <textarea v-model="memoryForm.memory" rows="3" aria-label="记忆内容" placeholder="在当前范围添加一条事实或偏好"></textarea>
        <div class="memory-composer-actions">
          <label class="check-line"><input v-model="memoryForm.infer" type="checkbox"> 由模型提取结构化记忆，不勾选则保留原文</label>
          <button class="primary-action" :disabled="!memoryForm.memory.trim() || memoriesAdding" @click="$emit('add')">
            <i class="fas fa-plus" aria-hidden="true"></i>{{ memoriesAdding ? '添加中' : '添加记忆' }}
          </button>
        </div>
      </div>

      <div class="memory-list" :aria-busy="memoriesLoading">
        <p v-if="memoriesLoading" class="muted-row" role="status">正在读取记忆…</p>
        <p v-else-if="!memories.length" class="muted-row">当前范围还没有记忆，可在上方添加或切换范围</p>
        <article v-for="(mem, index) in memories" :key="mem.id" class="memory-row">
          <div class="memory-row-main">
            <p>{{ mem.memory }}</p>
            <small v-if="mem.metadata?.type || mem.updated_at">
              <span v-if="mem.metadata?.type">{{ memoryTypeLabel(mem.metadata.type) }}</span>
              <time v-if="mem.updated_at" :datetime="mem.updated_at">{{ new Date(mem.updated_at).toLocaleString() }}</time>
            </small>
          </div>
          <div class="memory-row-actions">
            <button class="icon-edit" @click="$emit('edit', mem)" :aria-label="'编辑第 ' + (index + 1) + ' 条记忆'" title="编辑">
              <i class="fas fa-pen" aria-hidden="true"></i>
            </button>
            <button class="icon-danger" @click="$emit('delete', mem.id)" :aria-label="'删除第 ' + (index + 1) + ' 条记忆'" title="删除">
              <i class="fas fa-trash" aria-hidden="true"></i>
            </button>
          </div>
        </article>
      </div>

      <div v-if="memories.length" class="memory-footer">
        <button v-if="memoriesHasMore && memoryLimit < 10000" class="secondary-action inline" :disabled="memoriesLoading" @click="$emit('more')">加载更多记忆</button>
        <span v-else-if="memoriesHasMore" class="muted-row">已达到 10000 条显示上限</span>
        <button class="danger-action" @click="$emit('clear')"><i class="fas fa-trash" aria-hidden="true"></i>清空当前范围记忆</button>
      </div>
    </section>
  `,
};
