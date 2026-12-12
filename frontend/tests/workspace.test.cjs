const assert = require("node:assert/strict");
const test = require("node:test");
const { mount } = require("./page-fixture.cjs");

test("examples focus an editable draft and starting over clears the task checks", async t => {
  const { window, get, click, requests } = await mount(t);
  assert.equal(window.document.querySelector(".context-panel"), null);
  await click(".empty-suggestions button");
  const input = get(".composer textarea");
  assert.match(input.value, /知识库/);
  assert.equal(window.document.activeElement, input);
  assert.equal(get(".send").disabled, false);
  assert.ok(!requests.some(request => request.url === "/chat/stream"));

  await click(".checks-toggle");
  await click(".check-editor > button");
  assert.equal(get(".checks-toggle b").textContent, "1");
  await click(".new-chat");
  assert.equal(input.value, "");
  assert.equal(window.document.activeElement, input);
  assert.equal(window.document.querySelector(".check-editor, .checks-toggle b"), null);
  assert.equal(get(".send").disabled, true);
});

test("rail and task details reflect visibility and never invent an idle progress bar", async t => {
  const { window, get, click } = await mount(t);
  await click(".rail-toggle");
  assert.equal(get(".rail-toggle").getAttribute("aria-expanded"), "false");
  await click(".context-toggle");
  assert.match(get(".context-empty").textContent, /等待任务/);
  assert.equal(window.document.querySelector('[role="progressbar"]'), null);
  await click('[aria-label="关闭任务详情"]');
  assert.equal(get(".context-toggle").getAttribute("aria-expanded"), "false");
  assert.equal(window.document.querySelector(".context-panel"), null);
});

test("task details distinguish unsupported answers from a service outage", async t => {
  for (const [status, label] of [["abstained", "证据不足"], ["unavailable", "服务异常"]]) {
    const { get, window } = await mount(t, [{ text: "回复", ragTrace: { answer_status: status } }]);
    assert.equal(get(".context-state").textContent, label);
    assert.equal(window.document.querySelector('[role="progressbar"], .context-sources'), null);
  }
});

test("a history failure stays visible inside the modal", async t => {
  const { window, get, click } = await mount(t);
  window.fetch = async () => ({ ok: false });
  await click('[aria-label="打开历史会话"]');
  assert.match(get('dialog [role="status"]').textContent, /加载历史失败/);
  assert.equal(window.document.querySelectorAll(".toast").length, 1);
});

test("an invalid replacement cannot accidentally upload the previous file", async t => {
  const { get, click, window, flush } = await mount(t);
  await click(".knowledge-link");
  const input = get(".upload-band input");
  const choose = async name => {
    Object.defineProperty(input, "files", { configurable: true, value: [new window.File(["a"], name)] });
    input.dispatchEvent(new window.Event("change"));
    await flush();
  };
  await choose("report.csv");
  assert.equal(get(".selected-file").textContent, "report.csv");
  await choose("report.exe");
  assert.equal(window.document.querySelector(".selected-file, .upload-band .secondary-action"), null);
  assert.match(get(".toast").textContent, /不支持/);
});
