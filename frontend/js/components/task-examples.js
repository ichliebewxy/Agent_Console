window.NebulaNestApp.components.TaskExamples = {
  emits: ["choose", "open"],
  data() {
    return {
      examples: [
        { icon: "file-lines", label: "文档摘要", prompt: "总结知识库最新文档的要点" },
        { icon: "blocks", label: "工具探索", prompt: "列出可调用的工具和技能" },
        { icon: "file-export", label: "文件交付", prompt: "将会议纪要导出为 Markdown" },
      ],
    };
  },
  template: `
    <section class="examples" aria-label="任务示例">
      <h4>试试这些任务</h4>
      <div class="empty-suggestions">
        <button v-for="item in examples" :key="item.icon" type="button" @click="$emit('choose', item.prompt)">
          <i :class="['fas', 'fa-' + item.icon]"></i>
          <strong>{{ item.label }}</strong>
          <span>{{ item.prompt }}</span>
          <i class="fas fa-arrow-up-left"></i>
        </button>
      </div>
      <div class="empty-actions">
        <button type="button" @click="$emit('open', 'knowledge')">管理知识库<i class="fas fa-arrow-up-right"></i></button>
        <button type="button" @click="$emit('open', 'config')">配置工具<i class="fas fa-arrow-up-right"></i></button>
      </div>
    </section>`,
};
