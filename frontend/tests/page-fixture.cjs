const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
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

module.exports = { mount, task, frontend, read, page };
