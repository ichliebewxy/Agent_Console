window.NebulaNestApp.components.KnowledgePanel = {
  components: { PromptOptimization: window.NebulaNestApp.components.PromptOptimization },
  props: { active: Boolean, documents: Array, documentsLoading: Boolean, loadDocuments: Function },
  emits: ["delete", "notify"],
  data() {
    return { optimizing: false, selectedFile: null, isUploading: false, uploadProgress: "" };
  },
  methods: {
    getFileIcon: messageFormatters.getFileIcon,
    handleFileSelect(event) {
      const [file] = event.target.files || [];
      if (!file) return;
      const ext = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
      const allowed = [".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".csv", ".txt"];
      if (!allowed.includes(ext)) {
        this.$emit("notify", `不支持的文件类型：${ext}`);
        event.target.value = "";
        return;
      }
      if (file.size > 50 * 1024 * 1024) {
        this.$emit("notify", "文件大小不能超过 50MB");
        event.target.value = "";
        return;
      }
      this.selectedFile = file;
      this.uploadProgress = "";
    },

    async uploadDocument() {
      if (!this.selectedFile) return;
      this.isUploading = true;
      this.uploadProgress = "正在上传、解析并写入知识库...";
      try {
        const formData = new FormData();
        formData.append("file", this.selectedFile);
        const response = await fetch("/documents/upload", { method: "POST", body: formData });
        const payload = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(payload.detail || "Upload failed");
        this.uploadProgress = payload.message || "处理完成";
        this.selectedFile = null;
        if (this.$refs.fileInput) this.$refs.fileInput.value = "";
        await this.loadDocuments();
      } catch (error) {
        this.uploadProgress = `上传失败：${error.message}`;
      } finally {
        this.isUploading = false;
      }
    },
  },
  template: `
    <section class="panel-view">
      <div class="knowledge-views" role="group" aria-label="知识库视图">
        <button :aria-pressed="!optimizing" @click="optimizing = false">文档管理</button>
        <button :aria-pressed="optimizing" @click="optimizing = true">GEPA 提示词优化</button>
      </div>
      <prompt-optimization v-if="active && optimizing"></prompt-optimization>
      <div class="section-head" v-show="!optimizing">
        <div>
          <h3>文档管理</h3>
          <p>本地 Milvus 使用 BGE 稠密向量和 BM25 稀疏向量做混合召回。</p>
        </div>
        <button class="secondary-action inline" @click="loadDocuments"><i class="fas fa-rotate"></i>刷新</button>
      </div>

      <div class="upload-band" v-show="!optimizing">
        <input ref="fileInput" type="file" accept=".pdf,.doc,.docx,.ppt,.pptx,.xls,.xlsx,.csv,.txt" @change="handleFileSelect" hidden>
        <button class="primary-action" @click="$refs.fileInput.click()"><i class="fas fa-cloud-arrow-up"></i>选择文件</button>
        <span v-if="selectedFile">{{ selectedFile.name }}</span>
        <button v-if="selectedFile" class="secondary-action inline" :disabled="isUploading" @click="uploadDocument">
          <i class="fas fa-upload"></i>{{ isUploading ? '处理中' : '入库' }}
        </button>
        <p v-if="uploadProgress">{{ uploadProgress }}</p>
      </div>

      <div class="table-list" v-show="!optimizing">
        <div class="table-row head">
          <span>文件</span><span>类型</span><span>片段</span><span>操作</span>
        </div>
        <div v-if="documentsLoading" class="skeleton-stack" aria-label="正在加载文档">
          <span></span><span></span><span></span>
        </div>
        <div v-else-if="documents.length === 0" class="muted-row">暂无文档</div>
        <div v-for="doc in documents" :key="doc.filename" class="table-row">
          <span><i :class="getFileIcon(doc.file_type || doc.filename)"></i>{{ doc.filename }}</span>
          <span>{{ doc.file_type || 'document' }}</span>
          <span>{{ doc.chunk_count }}</span>
          <span><button class="icon-danger" @click="$emit('delete', doc.filename)" title="删除"><i class="fas fa-trash"></i></button></span>
        </div>
      </div>
    </section>
  `,
};
