const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const { JSDOM } = require("jsdom");
const { mount, task, frontend, read, page } = require("./page-fixture.cjs");

test("component scripts and ordered stylesheets all exist and load exactly once", () => {
  const scripts = Array.from(new JSDOM(page).window.document.scripts, tag => tag.getAttribute("src").split("?")[0]);
  const sheets = Array.from(read("style.css").matchAll(/@import url\("([^"?]+)/g), m => m[1]);
  for (const [folder, files, ext] of [["js/components", scripts, ".js"], ["js", scripts, ".js"], ["css", sheets, ".css"]]) {
    for (const name of fs.readdirSync(path.join(frontend, folder)).filter(name => name.endsWith(ext))) {
      const filename = folder + "/" + name;
      assert.equal(files.filter(src => src === filename).length, 1, filename);
    }
  }
});

test("chat message and task center share checks, recovery actions and metrics", async t => {
  const { get, click, requests } = await mount(t, [
    { isUser: true, text: "<i>question</i>" },
    { isUser: false, text: "未完成", plan: task, workflow: task, metrics: task.metrics,
      ragTrace: { retrieved_chunks: [{ filename: "ref.txt", text: "evidence" }] },
      toolSteps: [{ call_id: "call", phase: "result", tool_name: "write_file", result: "ok" }] },
  ]);
  assert.equal(get(".from-user .message-bubble").textContent, "<i>question</i>");
  assert.match(get(".from-agent .check-results").textContent, /失败/);
  assert.match(get(".context-sources").textContent, /ref.txt/);
  assert.match(get(".tool-call-card").textContent, /write_file/);
  await click(".from-agent .workflow-actions button");
  assert.deepEqual(JSON.parse(requests.find(r => r.url === "/runs/run/resume").body), { action: "retry", checkpoint_id: "cp" });
  assert.equal(get(".from-agent .message-bubble strong").textContent, "已交付");
  await click('[aria-label="打开任务中心"]');
  await click(".task-row");
  assert.match(get(".task-detail .run-metrics").textContent, /工具 2 次/);
  assert.match(get(".task-detail .check-results").textContent, /交付文件/);
  await click(".task-detail .workflow-actions button");
  assert.equal(requests.filter(r => r.url === "/runs/run/resume").length, 2);
});

test("RAG citations follow final chunk IDs in both message and sidebar", async t => {
  const { get, window } = await mount(t, [
    { text: "见 [3]、[1]、[5] 和 [4]", ragTrace: {
      answer_status: "answered", answer_reason: "supported", citation_ids: [3, 0, "2", 1.5, 6, 1, 3, 5, 4],
      initial_retrieved_chunks: [{ filename: "old.txt" }],
      retrieved_chunks: ["one", "unused", "three", "four", "five"].map(name => ({ filename: name + ".txt", text: name })),
    } },
  ]);
  for (const selector of [".sources", ".context-sources"]) {
    const names = [...get(selector).querySelectorAll("strong")].map(el => el.textContent);
    assert.deepEqual(names, ["[3] three.txt", "[1] one.txt", "[5] five.txt", "[4] four.txt"]);
  }
  assert.doesNotMatch(window.document.body.textContent, /unused|old.txt/);
});

test("RAG abstentions, outages and invalid citations never present candidates as sources", async t => {
  const { window } = await mount(t, [
    { answer_status: "answered", citation_ids: [false, "1", -1, 2] },
    { answer_status: "answered" },
    { answer_status: "abstained", answer_reason: "no_candidates" },
    { answer_status: "abstained", answer_reason: "insufficient_evidence" },
    { answer_status: "abstained", answer_reason: "private-provider-message", citation_ids: [1] },
    { answer_status: "unavailable", answer_reason: "invalid_citation" },
    { answer_status: "unavailable", answer_reason: "invalid_output" },
    { answer_status: "unavailable", answer_reason: "model_unavailable" },
    { answer_status: "unavailable", answer_reason: "retrieval_failed", citation_ids: [1] },
  ].map(state => ({
    text: "回复", ragTrace: { ...state, retrieved_chunks: [{ filename: "ignored.txt" }] },
  })));
  const { document } = window;
  assert.equal(document.querySelector(".sources, .context-sources"), null);
  assert.doesNotMatch(document.body.textContent, /ignored.txt|private-provider-message/);
  const notices = [...document.querySelectorAll(".from-agent [role=status]")].map(el => el.textContent);
  assert.equal(notices.length, 7);
  const expected = [/未找到/, /证据不足/, /证据不足/, /引用/, /模型返回/, /回答服务/, /知识库暂不可用/];
  notices.forEach((text, i) => assert.match(text, expected[i]));
});

test("configuration, memory and document panels preserve their requests and form state", async t => {
  const { get, click, change, requests, window, flush } = await mount(t);
  await click('[aria-label="打开运行配置"]');
  await change(".session-resource-fields select", "sandbox");
  await click(".session-resource-fields input[type=checkbox]");
  await click(".session-resource-fields .primary-action");
  const saved = JSON.parse(requests.find(r => r.method === "PUT").body);
  assert.equal(saved.permission_mode, "sandbox");
  assert.equal(saved.approve_local_tools, true);
  assert.equal(saved.workspace_dir, null);
  await click('[aria-label="打开长期记忆"]');
  await change(".memory-scope-selector select", "session");
  assert.match(requests.at(-1).url, /\/chat\/session\?limit=100$/);
  assert.match(get(".memory-row").textContent, /偏好/);
  await click('.nav-list [aria-label="打开知识库"]');
  assert.match(get(".table-list").textContent, /report.csv/);
  const input = get(".upload-band input");
  Object.defineProperty(input, "files", { value: [new window.File(["a,b"], "a.csv")] });
  input.dispatchEvent(new window.Event("change"));
  await flush();
  await click(".upload-band .secondary-action");
  assert.equal(requests.find(r => r.url === "/documents/upload").body.get("file").name, "a.csv");
  assert.match(get(".upload-band").textContent, /入库成功/);
});
