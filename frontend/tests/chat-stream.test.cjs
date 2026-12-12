const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const bytes = text => new TextEncoder().encode(text);
const event = (type, fields) => "data: " + JSON.stringify({ type, ...fields }) + "\n\n";
const content = value => event("content", { content: value });
const done = "data: [DONE]\n\n";

function stream(...chunks) {
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(typeof chunk === "string" ? bytes(chunk) : chunk);
      controller.close();
    },
  });
}

function setup(fetch) {
  const context = vm.createContext({ window: {}, Vue: {}, TextDecoder, AbortController, console, fetch });
  for (const file of ["app-core.js", "chat.js", "chat-stream.js"]) {
    const src = fs.readFileSync(path.join(__dirname, "../js", file), "utf8");
    vm.runInContext(src, context, { filename: file });
  }
  const app = context.window.NebulaNestApp;
  let id = 0;
  return Object.assign(app.data(), app.methods, {
    $refs: {}, $nextTick: callback => callback(), persistState() {}, createId: () => ++id,
    watched: 0, stopped: 0,
    startApprovalWatch() {
      this.watched++;
      return { headers: {}, stop: () => this.stopped++ };
    },
  });
}

function assertFinished(app, body) {
  assert.equal(app.isLoading, false);
  assert.equal(app.abortController, null);
  assert.equal(app.messages.at(-1).isThinking, false);
  assert.equal(app.watched, 1);
  assert.equal(app.stopped, 1);
  if (body) assert.equal(body.locked, false);
}

test("single-byte chunks preserve UTF-8 and chronological steps across assistant segments", async () => {
  const wire = event("rag_step", { step: { label: "召回" } }) + content("第一段🌏") +
    event("content_boundary") + event("tool_step", { step: { label: "写入" } }) + content("第二段✅") +
    event("trace", { rag_trace: { retrieval_mode: "hybrid" } }) + event("metrics", { metrics: { model_calls: 2 } }) +
    event("artifacts", { artifacts: [{ path: "结果.csv" }] }) + done;
  const body = stream(...Array.from(bytes(wire), byte => Uint8Array.of(byte)));
  const app = setup(async () => ({ ok: true, body }));
  await app.submitChat("开始");
  const [, first, last] = app.messages;
  assert.equal(first.text, "第一段🌏");
  assert.equal(last.text, "第二段✅");
  assert.equal(first.flowSteps.length, 0);
  assert.equal(last.flowSteps.map(row => row.label).join("|"), "召回|写入");
  assert.equal(last.ragTrace.retrieval_mode, "hybrid");
  assert.equal(last.metrics.model_calls, 2);
  assert.equal(last.artifacts[0].path, "结果.csv");
  assertFinished(app, body);
});

test("CRLF delimiters split across chunks and multi-line SSE data survive keep-alives", async () => {
  const body = stream(": keepalive\r\n\r", "\nid: 7\r\ndata:{\"type\":\"content\",\r",
    "\ndata: \"content\":\"测试\"}\r\n\r", "\ndata: [DONE]\r\n\r\n");
  const app = setup(async () => ({ ok: true, body }));
  await app.submitChat("开始");
  assert.equal(app.messages.at(-1).text, "测试");
  assertFinished(app, body);
});

test("[DONE] closes an empty reply and ignores trailing frames in this and later chunks", async () => {
  let cancelled = false;
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(bytes(event("metrics", { metrics: { model_calls: 1 } }) + done + content("迟到")));
      controller.enqueue(bytes(event("artifacts", { artifacts: [{ path: "stale.csv" }] })));
      controller.close();
    },
    cancel() { cancelled = true; },
  });
  const app = setup(async () => ({ ok: true, body }));
  await app.submitChat("开始");
  const last = app.messages.at(-1);
  assert.equal(last.text, "");
  assert.equal(last.metrics.model_calls, 1);
  assert.equal(last.artifacts.length, 0);
  assert.equal(cancelled, true);
  assertFinished(app, body);
});

test("unexpected EOF preserves completed frames and flags incomplete delivery", async () => {
  const body = stream(content("已生成一半"), 'data: {"type":"artifacts","artifacts":[');
  const app = setup(async () => ({ ok: true, body }));
  await app.submitChat("开始");
  assert.match(app.messages.at(-1).text, /^已生成一半[\s\S]*不完整/);
  assert.equal(app.messages.at(-1).artifacts.length, 0);
  assertFinished(app, body);
});

test("server error is shown once, with or without trailing accounting and [DONE]", async () => {
  for (const tail of ["", event("metrics", { metrics: { model_errors: 1 } }) + done]) {
    const body = stream(content("已有内容") + event("error", { content: "上游拒绝" }) + tail);
    const app = setup(async () => ({ ok: true, body }));
    await app.submitChat("开始");
    assert.equal(app.messages.at(-1).text, "已有内容\n\n工具或模型返回错误：上游拒绝");
    if (tail) assert.equal(app.messages.at(-1).metrics.model_errors, 1);
    assertFinished(app, body);
  }
});

test("transport errors append diagnostics without erasing the partial response", async () => {
  let reads = 0;
  const body = new ReadableStream({
    pull(controller) {
      if (!reads++) controller.enqueue(bytes(content("阶段性结果")));
      else controller.error(new TypeError("connection lost"));
    },
  });
  const app = setup(async () => ({ ok: true, body }));
  await app.submitChat("开始");
  assert.match(app.messages.at(-1).text, /^阶段性结果[\s\S]*connection lost/);
  assertFinished(app, body);
});

test("stop aborts a pending stream read, retains partial text and closes approval polling", async () => {
  let body, signal;
  const app = setup(async (_url, init) => {
    signal = init.signal;
    body = new ReadableStream({
      start(controller) {
        controller.enqueue(bytes(content("部分结果")));
        signal.addEventListener("abort", () => controller.error(signal.reason), { once: true });
      },
    });
    return { ok: true, body };
  });
  const pending = app.submitChat("开始");
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(app.messages.at(-1).text, "部分结果");
  app.handleStop();
  await pending;
  assert.equal(signal.aborted, true);
  assert.equal(app.messages.at(-1).text, "部分结果");
  assertFinished(app, body);
});

test("pre-stream rejection restores the composer and preserves unsent acceptance checks", async () => {
  const app = setup(async () => ({ ok: false, status: 422, json: async () => ({ detail: [{ msg: "要求无效" }] }) }));
  app.userInput = "原始问题";
  app.checksOpen = true;
  app.checkDrafts = [{ id: 5, target: "out.csv" }];
  await app.submitChat(app.userInput, [{ kind: "invalid" }], true);
  assert.equal(app.userInput, "原始问题");
  assert.equal(app.checksOpen, true);
  assert.equal(app.checkDrafts[0].target, "out.csv");
  assert.match(app.messages.at(-1).text, /要求无效/);
  assertFinished(app);
});
