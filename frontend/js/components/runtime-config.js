window.NebulaNestApp.components.RuntimeConfig = {
  // The parent owns form drafts because the save handlers also replace them after successful requests.
  props: {
    sessionId: String, sessionResources: Object, sessionSkillSelection: Boolean,
    isLoading: Boolean, sessionResourcesLoading: Boolean, sessionResourcesSaving: Boolean,
    runtimeConfig: Object, configLoading: Boolean, mcpForm: Object, skillForm: Object,
  },
  emits: ["refresh", "save-session", "skill-selection", "add-server", "delete-server", "add-skill", "delete-skill"],
  methods: {
    formatMcpEndpoint(server) {
      if (!server) return "";
      if (server.url) return server.url;
      return [server.command, ...(server.args || [])].filter(Boolean).join(" ");
    },
  },
  template: `
    <section class="panel-view config-view">
      <div class="section-head">
        <div>
          <h3>MCP、Skills 与权限配置</h3>
          <p>内容持久化到 backend/config.json；保存后会重新发现工具并热加载主 Agent。</p>
        </div>
        <button class="secondary-action inline" :disabled="configLoading" @click="$emit('refresh')">
          <i class="fas fa-arrows-rotate"></i>{{ configLoading ? '刷新中' : '重新解析' }}
        </button>
      </div>

      <div v-if="runtimeConfig" class="config-stats">
        <article><small>MCP Servers</small><strong>{{ Object.keys(runtimeConfig.mcpServers || {}).length }}</strong></article>
        <article><small>MCP Tools</small><strong>{{ Object.values(runtimeConfig.mcpServers || {}).reduce((sum, item) => sum + ((item.tools || []).length), 0) }}</strong></article>
        <article><small>Skills</small><strong>{{ (runtimeConfig.skills || []).length }}</strong></article>
        <article><small>最近解析</small><strong class="config-time">{{ runtimeConfig.discovery && runtimeConfig.discovery.updated_at ? new Date(runtimeConfig.discovery.updated_at).toLocaleString() : '尚未解析' }}</strong></article>
      </div>

      <section class="config-card session-resource-card">
        <header><div><h4>当前会话资源：{{ sessionId }}</h4><p>选择本会话可加载的 Skill，以及记忆的读取和写入范围。初始配置将新记忆写入本会话。</p></div></header>
        <form class="config-form" @submit.prevent="$emit('save-session')" v-if="!sessionResourcesLoading">
          <fieldset class="session-resource-fields" :disabled="isLoading || sessionResourcesSaving">
          <label v-if="sessionResources.permission_mode !== 'sandbox'" class="wide">运行文件夹（留空即可不选文件夹运行）<input v-model="sessionResources.workspace_dir" placeholder="例如 D:\\work\\my-project，或 /home/user/project"></label>
          <label class="wide">文件与命令权限<select v-model="sessionResources.permission_mode"><option value="relaxed">宽松：本地路径访问与常规命令</option><option value="restricted">受限：工作目录内与命令白名单</option><option value="sandbox">Docker 沙箱：离线运行命令</option></select></label>
          <p class="wide" v-if="sessionResources.permission_mode === 'sandbox'">保存后解除本地目录绑定。命令在临时副本中执行，改动随容器销毁。请用文件工具保存交付物。此模式禁用 MCP 工具。</p>
          <label class="check-line wide"><input v-model="sessionResources.approve_local_tools" type="checkbox"> 执行命令或写入文件前逐次确认</label>
          <p class="wide">MCP 调用和需要授权的 OpenCLI 操作始终需要人工确认，90 秒内未确认将拒绝执行。</p>
          <label class="wide">项目 ID（启用项目记忆时填写）<input v-model="sessionResources.project_id" pattern="[A-Za-z0-9][A-Za-z0-9_.-]*" placeholder="例如 crm"></label>
          <label class="check-line wide"><input type="checkbox" :checked="sessionSkillSelection" @change="$emit('skill-selection', $event.target.checked)"> 为当前会话单独选择 Skills（不勾选时继承用户和项目设置）</label>
          <div v-if="sessionSkillSelection" class="wide tool-chips">
            <label v-for="skill in (runtimeConfig && runtimeConfig.skills || [])" :key="skill.name" class="check-line"><input v-model="sessionResources.skills" :value="skill.name" type="checkbox"> {{ skill.name }}</label>
          </div>
          <div class="wide"><strong>读取记忆</strong><div class="tool-chips">
            <label v-for="scope in ['user', 'project', 'session']" :key="scope" class="check-line"><input v-model="sessionResources.memory_read_scopes" :value="scope" type="checkbox" :disabled="scope === 'project' && !sessionResources.project_id"> {{ scope }}</label>
          </div></div>
          <label>新记忆写入范围<select v-model="sessionResources.memory_write_scope"><option value="session">当前会话</option><option value="user">当前用户</option><option value="project" :disabled="!sessionResources.project_id">当前项目</option></select></label>
          <button class="primary-action" type="submit">{{ sessionResourcesSaving ? '保存中' : '保存会话配置' }}</button>
          </fieldset>
        </form>
      </section>

      <div class="config-grid">
        <section class="config-card">
          <header><div><h4>MCP Servers</h4><p>启动时解析工具 schema，主 Agent 直接获得已发现工具。</p></div></header>
          <form class="config-form" @submit.prevent="$emit('add-server')">
            <label>名称<input v-model="mcpForm.name" required pattern="[A-Za-z0-9_.-]+" placeholder="github"></label>
            <label>Transport
              <select v-model="mcpForm.transport"><option value="streamable_http">streamable_http</option><option value="sse">sse</option><option value="stdio">stdio</option></select>
            </label>
            <label v-if="mcpForm.transport !== 'stdio'" class="wide">URL<input v-model="mcpForm.url" required placeholder="https://example.com/mcp"></label>
            <label v-else>Command<input v-model="mcpForm.command" required placeholder="npx"></label>
            <label v-if="mcpForm.transport === 'stdio'">Args<input v-model="mcpForm.args" placeholder="-y package-name"></label>
            <label class="wide">Headers JSON<textarea v-model="mcpForm.headers" rows="3" spellcheck="false"></textarea></label>
            <label v-if="mcpForm.transport === 'stdio'" class="wide">Env JSON<textarea v-model="mcpForm.env" rows="3" spellcheck="false"></textarea></label>
            <label class="check-line"><input v-model="mcpForm.enabled" type="checkbox"> 启用并参与发现</label>
            <button class="primary-action" type="submit">保存并解析</button>
          </form>
          <div class="config-items">
            <article v-for="(server, name) in (runtimeConfig && runtimeConfig.mcpServers || {})" :key="name" class="config-item">
              <header><div><strong>{{ name }}</strong><small>{{ server.transport }} · {{ server.enabled ? 'enabled' : 'disabled' }}</small></div><button class="icon-danger" @click="$emit('delete-server', name)" title="删除"><i class="fas fa-trash"></i></button></header>
              <p>{{ formatMcpEndpoint(server) }}</p>
              <p v-if="server.error" class="config-error">发现失败：{{ server.error }}</p>
              <div v-else class="tool-chips"><span v-for="tool in (server.tools || [])" :key="tool.runtime_name" :title="tool.description">{{ tool.runtime_name }}</span><em v-if="!(server.tools || []).length">暂无工具</em></div>
            </article>
          </div>
        </section>

        <section class="config-card">
          <header><div><h4>Skills Catalog</h4><p>Skills 小 Agent 读取 catalog 后自行选择并按需加载正文。</p></div></header>
          <form class="config-form" @submit.prevent="$emit('add-skill')">
            <label>名称<input v-model="skillForm.name" required pattern="[a-z0-9-]+" placeholder="my-skill"></label>
            <label class="wide">描述<input v-model="skillForm.description" required placeholder="说明功能以及何时使用"></label>
            <label class="wide">SKILL.md 指令<textarea v-model="skillForm.instructions" required rows="8" placeholder="# Workflow&#10;&#10;Use imperative instructions..."></textarea></label>
            <label class="check-line"><input v-model="skillForm.overwrite" type="checkbox"> 覆盖同名 Skill</label>
            <button class="primary-action" type="submit">添加 Skill</button>
          </form>
          <div class="config-items">
            <article v-for="skill in (runtimeConfig && runtimeConfig.skills || [])" :key="skill.name" class="config-item">
              <header><div><strong>{{ skill.name }}</strong><small>{{ skill.path }} · {{ skill.resources }} resources</small></div><button class="icon-danger" @click="$emit('delete-skill', skill.name)" title="删除"><i class="fas fa-trash"></i></button></header>
              <p>{{ skill.description }}</p>
            </article>
          </div>
          <div v-if="runtimeConfig && runtimeConfig.discovery && runtimeConfig.discovery.skill_errors && runtimeConfig.discovery.skill_errors.length" class="config-items">
            <article v-for="item in runtimeConfig.discovery.skill_errors" :key="item.path" class="config-item config-error"><strong>Skill 解析失败</strong><p>{{ item.path }}：{{ item.error }}</p></article>
          </div>
        </section>
      </div>

      <section v-if="runtimeConfig && runtimeConfig.permissions" class="config-card permission-card">
        <header><div><h4>Bash 自动审查</h4><p>默认宽松权限允许常规命令、绝对路径及组合命令；受限权限使用目录限制和命令白名单。系统破坏与外部写操作仍按以下规则审查，所有决策记录到审计。</p></div></header>
        <div class="permission-columns">
          <div><strong>拒绝规则</strong><span v-for="rule in runtimeConfig.permissions.bash.deny" :key="rule.id"><b>{{ rule.id }}</b>{{ rule.description }}</span></div>
          <div><strong>需明确授权</strong><span v-for="rule in (runtimeConfig.permissions.bash.authorize || [])" :key="rule.id"><b>{{ rule.id }}</b>{{ rule.description }}</span></div>
          <div><strong>允许规则</strong><span v-for="rule in runtimeConfig.permissions.bash.allow" :key="rule.id"><b>{{ rule.id }}</b>{{ rule.description }}</span></div>
        </div>
      </section>
    </section>
  `,
};
