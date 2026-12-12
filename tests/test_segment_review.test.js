// Offline tests for the standalone review dialog. No DOM or network dependencies.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const script = fs.readFileSync(path.join(__dirname, "../h3_studio/static/review.js"), "utf8");

class Element {
  children = [];
  setAttribute() {}
  removeAttribute() {}
  pause() {}
  load() {}
  appendChild(el) { this.children.push(el); }
  replaceChildren() { this.children = []; }
  querySelector(name) { return this[name] ??= new Element(); }
  showModal() { this.open = true; }
  close() { this.open = false; this.onclose(); }
}

function setup(changes = {}) {
  const body = new Element(), actions = new Element(), calls = [];
  const ctx = vm.createContext({
    window: {}, document: { body, createElement: () => new Element() },
    confirm: () => true, toast() {}, async loadJobs() {},
    async api(url, opts) { calls.push({ url, ...JSON.parse(opts.body) }); },
    changeJob(job, button, action) { calls.push({ id: job.id, action }); },
  });
  vm.runInContext(script, ctx);
  const review = ctx.window.studioReview;
  review.init();
  const job = {
    id: "sample", segmented: true, review_revision: 7, colab_url: "https://worker.invalid",
    status: "review", segment_index: 0,
    segments: [
      { seconds: 8, prompt: "slow pan", file: "a.mov", seed: 0,
        versions: [{ prompt: "wide shot", file: "旧版 1.mp4", seed: 44 }] },
      { seconds: 8, prompt: "sunset", file: "b.mp4", seed: 1 },
    ], ...changes,
  };
  review.addActions(job, actions);
  const dialog = body.children[0];
  return { button: actions.children[0], calls, dialog, ctx, field: key => dialog.querySelector("[data-review=" + key + "]") };
}

test("审核后可改用旧版，按服务器的审核版本和文件确认", async () => {
  const { button, dialog, field, calls } = setup();
  button.onclick();
  assert.equal(dialog.open, true);
  field("version").value = "1";
  field("version").onchange();
  assert.equal(field("prompt").value, "wide shot");
  assert.equal(field("video").src, "/media/outputs/" + encodeURIComponent("旧版 1.mp4"));
  const pending = field("approve").onclick();
  await field("approve").onclick();
  await pending;
  assert.deepEqual(calls, [{ url: "/api/jobs/sample/review", action: "approve", file: "旧版 1.mp4",
    revision: 7, segment_index: 0, colab_url: "https://worker.invalid" }]);
  assert.equal(dialog.open, false);
});

test("重拍成片的指定段，校验种子并保留编辑内容直到提交成功", async () => {
  const { button, field, calls, ctx, dialog } = setup({ status: "done" });
  button.onclick();
  assert.equal(field("approve").hidden, true);
  field("segment").value = "1";
  field("segment").onchange();
  assert.equal(field("prompt").value, "sunset");
  field("prompt").value = "new ending";
  field("seed").value = "-2";
  await field("retake").onclick();
  assert.equal(calls.length, 0);
  field("seed").value = "0";
  const api = ctx.api;
  ctx.api = async () => { throw new Error("stale"); };
  await field("retake").onclick();
  assert.equal(field("error").textContent, "stale");
  assert.equal(dialog.open, true);
  ctx.api = api;
  await field("retake").onclick();
  assert.deepEqual(calls, [{ url: "/api/jobs/sample/review", action: "retake", revision: 7, segment_index: 1,
    prompt: "new ending", seed: 0, colab_url: "https://worker.invalid" }]);
});

test("最后一段本地拼接和恢复审核均不发送算力地址", async () => {
  const { button, field, ctx, calls } = setup({ segment_index: 1 });
  ctx.confirm = () => assert.fail("Local assembly does not spend GPU time");
  button.onclick();
  await field("approve").onclick();
  assert.equal(calls[0].action, "approve");
  assert.equal(calls[0].colab_url, undefined);
  const paused = setup({ status: "cancelled", retry_stage: "review" });
  paused.button.onclick();
  assert.deepEqual(paused.calls, [{ id: "sample", action: "retry" }]);
});
