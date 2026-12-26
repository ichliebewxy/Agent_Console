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

const seed = { available: true, grade_model: "grade", reflection_model: "reflect", active_prompt: "seed", is_default: true, job: null };
const running = { id: "run-1", rounds: 2, calls: 1, max_calls: 58, status: "running" };
const candidate = "<img src=x onerror=alert(1)>";
const result = {
  candidates: [{ prompt: "seed", validation_score: .5, parent: null }, { prompt: candidate, validation_score: .875, parent: 0 }],
  best_index: 1, baseline_test_score: .75, best_test_score: .875,
};
const done = { ...seed, job: { ...running, status: "completed", calls: 50, result } };

async function openOptimization(t, initial) {
  const ui = await mount(t);
  await ui.click('.nav-list [aria-label="打开知识库"]');
  const calls = [];
  const { window } = ui;
  let poll;
  const api = { reply: initial, calls, poll: () => poll };
  window.fetch = async (url, options = {}) => {
    calls.push([url, options.method || "GET", options.body && JSON.parse(options.body)]);
    const reply = api.reply;
    return { ok: true, json: async () => reply };
  };
  window.setTimeout = callback => { poll = callback; return 1; };
  window.clearTimeout = () => { poll = null; };
  window.confirm = () => true;
  await ui.click(".knowledge-views button:last-child");
  assert.deepEqual(calls, [["/prompt-optimization", "GET", undefined]]);
  return { ...ui, api };
}

test("GEPA previews cost, polls the run, displays plain text and confirms global prompt changes", async t => {
  const { get, click, change, window, flush, api } = await openOptimization(t, seed);
  await change(".prompt-optimization select", "2");
  assert.match(get(".optimization-card").textContent, /58 次/);
  window.confirm = () => false;
  await click(".optimization-card .primary-action");
  assert.equal(api.calls.length, 1);
  api.reply = { ...seed, job: running };
  window.confirm = () => true;
  await click(".optimization-card .primary-action");
  assert.deepEqual(api.calls.at(-1), ["/prompt-optimization/runs", "POST", { rounds: 2 }]);
  assert.equal(get(".optimization-card progress").max, 58);
  api.reply = done;
  await api.poll()();
  await flush();
  assert.equal(api.poll(), null);
  assert.match(get(".optimization-scores").textContent, /50% → 87.5%/);
  assert.match(get(".optimization-scores").textContent, /75% → 87.5%/);
  assert.equal(get(".optimization-card details[open] pre").textContent, candidate);
  assert.equal(window.document.querySelector(".optimization-card img"), null);
  window.confirm = () => false;
  await click(".optimization-card:last-child .primary-action");
  assert.equal(api.calls.at(-1)[1], "GET");
  window.confirm = () => true;
  api.reply = { ...done, is_default: false, active_prompt: candidate };
  await click(".optimization-card:last-child .primary-action");
  assert.deepEqual(api.calls.at(-1), ["/prompt-optimization/runs/run-1/apply", "POST", {}]);
  assert.equal(get(".optimization-card pre").textContent, candidate);
  api.reply = seed;
  await click(".optimization-card .secondary-action");
  assert.deepEqual(api.calls.at(-1), ["/prompt-optimization/reset", "POST", {}]);
  assert.equal(get(".optimization-card pre").textContent, "seed");
});

test("a late GEPA poll cannot replace a cancellation or restart polling after leaving", async t => {
  const { api, get, click, flush } = await openOptimization(t, { ...seed, job: running });
  let finish;
  api.reply = new Promise(resolve => { finish = resolve; });
  const stale = api.poll()();
  api.reply = { ...seed, job: { ...running, status: "cancelling" } };
  await click(".optimization-card .secondary-action");
  assert.deepEqual(api.calls.at(-1), ["/prompt-optimization/runs/run-1/cancel", "POST", {}]);
  finish(done);
  await stale;
  await flush();
  assert.match(get(".optimization-card").textContent, /正在停止/);
  assert.equal(get(".optimization-card .secondary-action").disabled, true);
  await click(".knowledge-views button:first-child");
  assert.equal(api.poll(), null);
});

test("GEPA blocks unavailable runs and candidates that regress on held-out questions", async t => {
  const { api, click, get, window } = await openOptimization(t, { ...seed, available: false, unavailable_reason: "缺少配置" });
  assert.match(get(".optimization-card [role=alert]").textContent, /缺少配置/);
  assert.equal(get(".optimization-card .primary-action").disabled, true);
  api.reply = { ...done, job: { ...done.job, result: { ...result, best_test_score: .5 } } };
  await click(".prompt-optimization .section-head button");
  assert.match(get(".optimization-card:last-child").textContent, /留出集准确率下降/);
  assert.equal(window.document.querySelector(".optimization-card:last-child .primary-action"), null);
});
