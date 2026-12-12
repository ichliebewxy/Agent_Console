const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { JSDOM, VirtualConsole } = require("jsdom");
const { marked } = require("marked");

const frontend = path.resolve(__dirname, "..");
const read = file => fs.readFileSync(path.join(frontend, file), "utf8");
const page = read("index.html");
const resources = {
  permission_mode: "relaxed", skills: null, workspace_dir: null,
  memory_read_scopes: ["user", "session"], memory_write_scope: "session",
};
const task = {
  run_id: "run", session_id: "chat", request: "生成报告", run_status: "waiting_user",
  checkpoint_id: "cp", resumable: true, current_step_id: "write",
  steps: [{ id: "write", title: "写入文件", status: "failed", check_results: [{ passed: false, label: "交付文件" }] }],
  metrics: { tool_calls: 2, elapsed_ms: 30, model_calls: 1, node_count: 1, nodes: [] },
};

// Load the real entry point in its declared script order. No CDN or backend access.
async function mount(t, messages = []) {
  const errors = [], requests = [];
  const log = new VirtualConsole();
  for (const level of ["warn", "error", "jsdomError"]) log.on(level, message => errors.push(String(message)));
  const dom = new JSDOM(page, { url: "http://localhost:8765/", runScripts: "outside-only", virtualConsole: log });
  const { window } = dom;
  const { document } = window;
  t.after(() => {
    window.close();
    assert.deepEqual(errors, []);
  });
  window.localStorage.setItem("nebulanest-user-id", "test");
  window.localStorage.setItem("nebulanest-state-test", JSON.stringify({ sessionId: "chat", messages }));
  window.marked = marked;
  window.hljs = require("highlight.js");
  window.DOMPurify = require("dompurify")(window);
  window.fetch = async (url, init = {}) => {
    const method = init.method || "GET";
    requests.push({ method, url, body: init.body });
    let data;
    if (url.endsWith("/resources")) data = method === "PUT" ? JSON.parse(init.body) : structuredClone(resources);
    else if (url === "/runs?user_id=test") data = { runs: [task] };
    else if (url === "/runs/run") data = { state: task };
    else if (url.startsWith("/runs/run/checkpoints")) data = { checkpoints: [{ checkpoint_id: "cp" }] };
    else if (url === "/runs/run/resume") data = { state: { ...task, run_status: "completed", final_response: "**已交付**" } };
    else if (url.startsWith("/memory/session/")) data = { memories: [{ id: "m", memory: "偏好", metadata: { type: "preference" } }] };
    else if (url === "/runtime-config") data = { config: { skills: [{ name: "docs" }] } };
    else if (url === "/documents") data = { documents: [{ filename: "report.csv", chunk_count: 2 }] };
    else if (url === "/documents/upload") data = { message: "入库成功" };
    else throw new Error("Unexpected request " + url);
    return { ok: true, json: async () => data };
  };

  const context = dom.getInternalVMContext();
  const vue = require("vue/package.json").version;
  assert.ok(page.includes("vue@" + vue + "/dist/vue.global.js"));
  for (const tag of document.querySelectorAll("script[src]")) {
    const src = tag.getAttribute("src").split("?")[0];
    const file = src.includes("/vue.global.js") ? "node_modules/vue/dist/vue.global.js" : src;
    if (file.startsWith("https://")) continue;
    new vm.Script(read(file), { filename: file }).runInContext(context);
  }
  const get = selector => {
    const node = document.querySelector(selector);
    assert.ok(node, selector + " missing. " + errors.join("\n"));
    return node;
  };
  const flush = () => new Promise(resolve => setImmediate(resolve));
  const click = async selector => { get(selector).click(); await flush(); };
  const change = async (selector, value) => {
    const el = get(selector);
    el.value = value;
    el.dispatchEvent(new window.Event("change", { bubbles: true }));
    await flush();
  };
  await flush();
  return { window, get, click, change, requests, flush };
}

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
