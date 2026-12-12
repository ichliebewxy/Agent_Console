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
          <h3>工具与权限</h3>
          <p>工具配置保存到 <code>backend/config.json</code> 后，主 Agent 自动重新加载工具</p>
        </div>
        <button class="secondary-action inline" :disabled="configLoading" @click="$emit('refresh')">
          <i class="fas fa-arrows-rotate" aria-hidden="true"></i>{{ configLoading ? '刷新中' : '重新解析' }}
        </button>
      </div>

      <div v-if="runtimeConfig" class="config-stats">
        <article><small>MCP 服务</small><strong>{{ Object.keys(runtimeConfig.mcpServers || {}).length }}</strong></article>
        <article><small>MCP 工具</small><strong>{{ Object.values(runtimeConfig.mcpServers || {}).reduce((sum, item) => sum + ((item.tools || []).length), 0) }}</strong></article>
        <article><small>技能</small><strong>{{ (runtimeConfig.skills || []).length }}</strong></article>
        <article><small>最近解析</small><strong class="config-time">{{ runtimeConfig.discovery && runtimeConfig.discovery.updated_at ? new Date(runtimeConfig.discovery.updated_at).toLocaleString() : '尚未解析' }}</strong></article>
      </div>

      <section class="config-card session-resource-card">
        <header><h4>当前会话 <code>{{ sessionId }}</code></h4>
          <p>选择可用的技能和记忆范围。新记忆默认写入当前会话。</p>
        </header>
        <form class="config-form" @submit.prevent="$emit('save-session')" v-if="!sessionResourcesLoading">
          <fieldset class="session-resource-fields" :disabled="isLoading || sessionResourcesSaving">
          <label v-if="sessionResources.permission_mode !== 'sandbox'">运行文件夹（留空使用会话目录）
            <input v-model="sessionResources.workspace_dir" placeholder="如 D:\\work 或 /home/app">
          </label>
          <label>文件与命令权限
            <select v-model="sessionResources.permission_mode">
              <option value="relaxed">宽松 · 本地路径与常规命令</option>
              <option value="restricted">受限 · 工作目录与命令白名单</option>
              <option value="sandbox">Docker 沙箱 · 离线运行命令</option>
            </select>
          </label>
          <p v-if="sessionResources.permission_mode === 'sandbox'">保存后解除本地目录绑定并禁用 MCP 工具。命令在临时副本中运行，改动随容器销毁。请用文件工具保存交付物。</p>
          <div class="wide">
            <label class="check-line"><input v-model="sessionResources.approve_local_tools" type="checkbox"> 执行命令或写入文件前逐次确认</label>
            <p>MCP 调用和需要授权的 OpenCLI 操作始终需要人工确认，90 秒内未确认则拒绝执行</p>
          </div>
          <label>项目 ID（启用项目记忆时填写）<input v-model="sessionResources.project_id" pattern="[A-Za-z0-9][A-Za-z0-9_.-]*" placeholder="例如 crm"></label>
          <div>
            <label class="check-line"><input type="checkbox" :checked="sessionSkillSelection" @change="$emit('skill-selection', $event.target.checked)"> 单独选择会话技能</label>
            <p>不勾选时继承用户和项目的技能设置</p>
          </div>
          <div v-if="sessionSkillSelection" class="wide tool-chips">
            <label v-for="skill in (runtimeConfig && runtimeConfig.skills || [])" :key="skill.name" class="check-line"><input v-model="sessionResources.skills" :value="skill.name" type="checkbox"> {{ skill.name }}</label>
          </div>
          <div><strong>可读取的记忆范围</strong><div class="tool-chips">
            <label v-for="scope in ['user', 'project', 'session']" :key="scope" class="check-line">
              <input v-model="sessionResources.memory_read_scopes" :value="scope" type="checkbox" :disabled="scope === 'project' && !sessionResources.project_id">
              {{ scope === 'user' ? '用户' : scope === 'project' ? '项目' : '会话' }}
            </label>
          </div></div>
          <label>新记忆写入范围<select v-model="sessionResources.memory_write_scope"><option value="session">当前会话</option><option value="user">当前用户</option><option value="project" :disabled="!sessionResources.project_id">当前项目</option></select></label>
          <button class="primary-action" type="submit">{{ sessionResourcesSaving ? '保存中' : '保存会话配置' }}</button>
          </fieldset>
        </form>
        <p v-else class="muted-row" role="status">正在读取会话配置…</p>
      </section>

      <div class="config-grid">
        <section class="config-card">
          <header><h4>MCP 服务</h4><p>启动时解析工具定义，主 Agent 可直接调用已发现的工具</p></header>
          <form class="config-form" @submit.prevent="$emit('add-server')">
            <label>名称<input v-model="mcpForm.name" required pattern="[A-Za-z0-9_.-]+" placeholder="github"></label>
            <label>传输方式
              <select v-model="mcpForm.transport"><option value="streamable_http">streamable_http</option><option value="sse">sse</option><option value="stdio">stdio</option></select>
            </label>
            <label v-if="mcpForm.transport !== 'stdio'" class="wide">URL<input v-model="mcpForm.url" required placeholder="https://example.com/mcp"></label>
            <label v-else>启动命令<input v-model="mcpForm.command" required placeholder="npx"></label>
            <label v-if="mcpForm.transport === 'stdio'">命令参数<input v-model="mcpForm.args" placeholder="-y package-name"></label>
            <label class="wide">请求头（JSON）<textarea v-model="mcpForm.headers" rows="3" spellcheck="false"></textarea></label>
            <label v-if="mcpForm.transport === 'stdio'" class="wide">环境变量（JSON）<textarea v-model="mcpForm.env" rows="3" spellcheck="false"></textarea></label>
            <label class="check-line"><input v-model="mcpForm.enabled" type="checkbox"> 启用并参与发现</label>
            <button class="primary-action" type="submit">保存并解析</button>
          </form>
          <div class="config-items">
            <article v-for="(server, name) in (runtimeConfig && runtimeConfig.mcpServers || {})" :key="name" class="config-item">
              <header><div><strong>{{ name }}</strong><small>{{ server.transport }} · {{ server.enabled ? '已启用' : '未启用' }}</small></div>
                <button class="icon-danger" @click="$emit('delete-server', name)" :aria-label="'删除服务 ' + name" title="删除"><i class="fas fa-trash" aria-hidden="true"></i></button>
              </header>
              <p>{{ formatMcpEndpoint(server) }}</p>
              <p v-if="server.error" class="config-error">发现失败：{{ server.error }}</p>
              <div v-else class="tool-chips"><span v-for="tool in (server.tools || [])" :key="tool.runtime_name" :title="tool.description">{{ tool.runtime_name }}</span><em v-if="!(server.tools || []).length">暂无工具</em></div>
            </article>
          </div>
        </section>

        <section class="config-card">
          <header><h4>技能目录</h4><p>子 Agent 根据描述选择技能，按需加载 SKILL.md</p></header>
          <form class="config-form" @submit.prevent="$emit('add-skill')">
            <label class="wide">名称<input v-model="skillForm.name" required pattern="[a-z0-9-]+" placeholder="my-skill"></label>
            <label class="wide">描述<input v-model="skillForm.description" required placeholder="说明功能以及何时使用"></label>
            <label class="wide">SKILL.md 指令<textarea v-model="skillForm.instructions" required rows="3" placeholder="说明执行步骤、输入和预期输出"></textarea></label>
            <label class="check-line"><input v-model="skillForm.overwrite" type="checkbox"> 覆盖同名技能</label>
            <button class="primary-action" type="submit">添加技能</button>
          </form>
          <div class="config-items">
            <article v-for="skill in (runtimeConfig && runtimeConfig.skills || [])" :key="skill.name" class="config-item">
              <header><div><strong>{{ skill.name }}</strong><small>{{ skill.path }} · {{ skill.resources }} 项资源</small></div>
                <button class="icon-danger" @click="$emit('delete-skill', skill.name)" :aria-label="'删除技能 ' + skill.name" title="删除"><i class="fas fa-trash" aria-hidden="true"></i></button>
              </header>
              <p>{{ skill.description }}</p>
            </article>
          </div>
          <div v-if="runtimeConfig && runtimeConfig.discovery && runtimeConfig.discovery.skill_errors && runtimeConfig.discovery.skill_errors.length" class="config-items">
            <article v-for="item in runtimeConfig.discovery.skill_errors" :key="item.path" class="config-item config-error"><strong>Skill 解析失败</strong><p>{{ item.path }}：{{ item.error }}</p></article>
          </div>
        </section>
      </div>

      <section v-if="runtimeConfig && runtimeConfig.permissions" class="config-card permission-card">
        <header><h4>Bash 命令审查</h4><p>宽松模式允许常规命令、绝对路径和组合命令。受限模式限制目录并使用命令白名单。系统破坏与外部写操作仍按下方规则审查，所有决定写入审计记录。</p></header>
        <div class="permission-columns">
          <div><strong>拒绝规则</strong><span v-for="rule in runtimeConfig.permissions.bash.deny" :key="rule.id"><b>{{ rule.id }}</b>{{ rule.description }}</span></div>
          <div><strong>需明确授权</strong><span v-for="rule in (runtimeConfig.permissions.bash.authorize || [])" :key="rule.id"><b>{{ rule.id }}</b>{{ rule.description }}</span></div>
          <div><strong>允许规则</strong><span v-for="rule in runtimeConfig.permissions.bash.allow" :key="rule.id"><b>{{ rule.id }}</b>{{ rule.description }}</span></div>
        </div>
      </section>
    </section>
  `,
};
