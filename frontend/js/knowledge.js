Object.assign(window.NebulaNestApp.methods, {
  async loadDocuments() {
    this.documentsLoading = true;
    try {
      const response = await fetch("/documents");
      if (!response.ok) throw new Error("Failed to load documents");
      const data = await response.json();
      this.documents = data.documents || [];
    } catch (error) {
      this.notify(`文档列表加载失败：${error.message}`);
    } finally {
      this.documentsLoading = false;
    }
  },

  async deleteDocument(filename) {
    if (!confirm(`确定删除 ${filename} 的向量数据吗？`)) return;
    try {
      const response = await fetch(`/documents/${encodeURIComponent(filename)}`, { method: "DELETE" });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload.detail || "Delete failed");
      this.notify(payload.message || "删除完成");
      await this.loadDocuments();
    } catch (error) {
      this.notify(`删除失败：${error.message}`);
    }
  },
});
