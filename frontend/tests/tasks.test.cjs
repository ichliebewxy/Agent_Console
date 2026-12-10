const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function makeApp(fetch) {
  const context = {window: {clearTimeout() {}, setTimeout() {}}, Vue: {}, fetch, console};
  vm.createContext(context);
  for (const file of ["app-core.js", "chat.js", "formatters.js", "tasks.js"]) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, "../js", file), "utf8"), context);
  }
  const app = context.window.NebulaNestApp;
  return Object.assign(app.data(), app.methods, {notify() {}, persistState() {}, computed: app.computed});
}

const response = data => ({ok: true, json: async () => data});

test("only the selected run can populate the task detail", async () => {
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  const app = makeApp(async url => {
    if (url === "/runs/old") return pending;
    if (url === "/runs/new") return response({state: {run_id: "new"}});
    return response({checkpoints: [{checkpoint_id: url}]});
  });
  const selectingOld = app.selectTask("old");
  await app.selectTask("new");
  release(response({state: {run_id: "old"}}));
  await selectingOld;
  assert.equal(app.taskState.run_id, "new");
  assert.match(app.taskHistory[0].checkpoint_id, /new/);
});

test("cross-session resume uses the selected checkpoint and preserves the open chat", async () => {
  const calls = [];
  const app = makeApp(async (url, init) => {
    calls.push([url, JSON.parse(init.body)]);
    return response({state: {run_id: "run", run_status: "completed", steps: [], artifacts: [], final_response: "交付完成"}});
  });
  app.sessionId = "chat";
  app.isLoading = true;
  app.messages = [{text: "未结束的回复"}];
  await app.recoverWorkflow({session_id: "other", run_id: "run", checkpoint_id: "cp"}, "retry");
  assert.deepEqual(calls, [["/runs/run/resume", {action: "retry", checkpoint_id: "cp"}]]);
  assert.equal(app.messages[0].text, "未结束的回复");
  assert.equal(app.sessionId, "chat");
  assert.equal(app.isLoading, true);
});

test("attention comes first and unfinished check rows cannot be silently dropped", () => {
  const app = makeApp();
  app.taskRuns = [{run_status: "running"}, {run_status: "completed"}, {run_status: "waiting_user"}];
  assert.equal(app.computed.taskGroups.call(app)[0].rows[0].run_status, "waiting_user");
  assert.equal(app.buildAcceptanceChecks(), undefined);
  app.checkDrafts = [{kind: "table_columns", target: "results.csv", columns: ""}];
  assert.throws(() => app.buildAcceptanceChecks(), /列名/);
  app.checkDrafts[0].columns = "name，total";
  assert.deepEqual(JSON.parse(JSON.stringify(app.buildAcceptanceChecks())),
    [{kind: "table_columns", path: "results.csv", columns: ["name", "total"]}]);
});
