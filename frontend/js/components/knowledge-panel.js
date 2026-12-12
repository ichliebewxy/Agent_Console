window.NebulaNestApp.components.KnowledgePanel = {
  props: { documents: Array, documentsLoading: Boolean, loadDocuments: Function },
  emits: ["delete", "notify"],
  data() {
    return { selectedFile: null, isUploading: false, uploadProgress: "" };
  },
  methods: {
    getFileIcon: messageFormatters.getFileIcon,
    handleFileSelect(event) {
      const [file] = event.target.files || [];
      if (!file) return;
      this.selectedFile = null;
      this.uploadProgress = "";
      const ext = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
      const allowed = [".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".csv", ".txt"];
      if (!allowed.includes(ext)) {
        this.$emit("notify", `不支持的文件类型：${ext}`);
        event.target.value = "";
        return;
      }
      if (file.size > 50 * 1024 * 1024) {
        this.$emit("notify", "文件大小不能超过 50 MB");
        event.target.value = "";
        return;
      }
      this.selectedFile = file;
    },

    async uploadDocument() {
      if (!this.selectedFile) return;
      this.isUploading = true;
      this.uploadProgress = "正在上传、解析并写入知识库…";
      try {
        const formData = new FormData();
        formData.append("file", this.selectedFile);
        const response = await fetch("/documents/upload", { method: "POST", body: formData });
        const payload = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(payload.detail || "无法写入知识库");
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
    <section class="panel-view knowledge-view" aria-labelledby="documents-title">
      <div class="section-head">
        <div>
          <h3 id="documents-title">本地文档</h3>
          <p>本地 Milvus 结合 BGE 向量和 BM25 关键词检索文档</p>
        </div>
        <button class="secondary-action inline" :disabled="documentsLoading" @click="loadDocuments">
          <i class="fas fa-rotate" aria-hidden="true"></i>刷新
        </button>
      </div>

      <div class="upload-band">
        <input ref="fileInput" type="file" accept=".pdf,.doc,.docx,.ppt,.pptx,.xls,.xlsx,.csv,.txt" @change="handleFileSelect" hidden>
        <button class="primary-action" :disabled="isUploading" @click="$refs.fileInput.click()">
          <i class="fas fa-cloud-arrow-up" aria-hidden="true"></i>{{ selectedFile ? '重新选择' : '选择文件' }}
        </button>
        <span v-if="selectedFile" class="selected-file" :title="selectedFile.name">{{ selectedFile.name }}</span>
        <span v-else>支持 PDF、Word、PowerPoint、Excel、CSV 和 TXT，单个文件不超过 50 MB</span>
        <button v-if="selectedFile" class="secondary-action inline" :disabled="isUploading" @click="uploadDocument">
          <i class="fas fa-upload" aria-hidden="true"></i>{{ isUploading ? '处理中' : '上传并入库' }}
        </button>
        <p v-if="uploadProgress" role="status">{{ uploadProgress }}</p>
      </div>

      <table class="table-list" aria-label="已入库的文档" :aria-busy="documentsLoading">
        <thead>
          <tr class="table-row head">
            <th scope="col">文件名</th><th scope="col">类型</th>
            <th scope="col">片段数</th><th scope="col">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="documentsLoading">
            <td colspan="4" class="muted-row" role="status">正在读取文档…</td>
          </tr>
          <tr v-else-if="!documents.length">
            <td colspan="4" class="muted-row">还没有文档，上传后可用 /kb 查证问题</td>
          </tr>
          <tr v-for="doc in documents" :key="doc.filename" class="table-row">
            <td><div class="document-name">
              <i :class="getFileIcon(doc.file_type || doc.filename)" aria-hidden="true"></i>
              <span :title="doc.filename">{{ doc.filename }}</span>
            </div></td>
            <td>{{ doc.file_type || '文档' }}</td>
            <td>{{ doc.chunk_count }}</td>
            <td><button class="icon-danger" @click="$emit('delete', doc.filename)" :aria-label="'删除文档 ' + doc.filename" title="删除">
              <i class="fas fa-trash" aria-hidden="true"></i>
            </button></td>
          </tr>
        </tbody>
      </table>
    </section>
  `,
};
