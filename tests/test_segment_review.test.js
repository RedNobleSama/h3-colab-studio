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

function configure(ctx, rw = {
  provider: "openai", openai: { model: "vision-test", base_url: "http://localhost:8000/v1/", has_key: false },
}) {
  ctx.state = { config: { rewriter: rw } };
}

test("随版本显示画面提醒，保留本段重拍编辑和下一段草稿，审批才写入", async () => {
  const warning = "<b>约 3 秒画面重复</b>";
  const { button, field, calls } = setup({ segments: [
    { seconds: 8, prompt: "start", file: "new.mp4", seed: 7, continuity: { warning },
      versions: [{ prompt: "earlier", file: "old.mp4", seed: 4 }] },
    { seconds: 7, prompt: "sunset" },
  ] });
  button.onclick();
  assert.equal(field("warning").textContent, warning);
  assert.equal(field("warning").innerHTML, undefined);
  assert.equal(field("nextBox").hidden, false);
  assert.equal(field("next").value, "sunset");
  field("next").value = "  dusk  ";
  field("next").oninput();
  field("prompt").value = "different start";
  field("seed").value = "99";
  field("version").value = "1";
  field("version").onchange();
  assert.equal(field("warning").hidden, true);
  assert.equal(field("next").value, "  dusk  ");
  assert.match(field("draft").textContent, /保留/);
  field("version").value = "0";
  field("version").onchange();
  assert.equal(field("prompt").value, "different start");
  assert.equal(field("seed").value, "99");
  assert.equal(field("warning").hidden, false);
  assert.equal(calls.length, 0);
  await field("approve").onclick();
  assert.deepEqual(calls, [{ url: "/api/jobs/sample/review", action: "approve", file: "new.mp4",
    revision: 7, segment_index: 0, colab_url: "https://worker.invalid", next_prompt: "dusk" }]);
});

test("续写前列明端点、发送内容及费用，可取消；调用只指定所选版本和草稿，结果可以撤销", async () => {
  const { button, field, calls, ctx, dialog } = setup();
  configure(ctx);
  button.onclick();
  field("version").value = "1";
  field("version").onchange();
  field("next").value = "keep the light low";
  field("next").oninput();
  let message;
  ctx.confirm = text => { message = text; return false; };
  await field("suggest").onclick();
  for (const part of ["OpenAI 兼容接口", "vision-test", "http://localhost:8000/v1/chat/completions",
    "3 帧", "本段原提示词", "下一段草稿", "可能收费"]) assert.ok(message.includes(part));
  assert.equal(calls.length, 0);
  assert.equal(field("next").value, "keep the light low");

  ctx.confirm = () => true;
  const api = ctx.api;
  const suggestion = "<script>bad()</script> Keep the last pose";
  ctx.api = async (url, opts) => {
    assert.equal(opts.method, "POST");
    await api(url, opts);
    return { prompt: suggestion };
  };
  const pending = field("suggest").onclick();
  assert.equal(field("version").disabled, true);
  assert.equal(field("next").disabled, true);
  assert.equal(field("approve").disabled, true);
  await Promise.all([pending, field("suggest").onclick(), field("approve").onclick()]);
  assert.equal(dialog.open, true);
  assert.deepEqual(calls, [{
    url: "/api/jobs/sample/suggest-next", provider: "openai", base_url: "http://localhost:8000/v1/",
    consent: true, file: "旧版 1.mp4", segment_index: 0, revision: 7, next_prompt: "keep the light low",
  }]);
  assert.equal(field("next").value, suggestion);
  assert.equal(field("next").innerHTML, undefined);
  assert.equal(field("next").disabled, false);
  assert.equal(field("version").disabled, false);
  assert.equal(field("undo").hidden, false);
  field("undo").onclick();
  assert.equal(field("next").value, "keep the light low");
  field("reset").onclick();
  assert.equal(field("next").value, "sunset");
  assert.equal(field("undo").hidden, true);
  assert.equal(field("reset").disabled, true);
});

test("Gemini 续写草稿可再手改，通过时仅提交最终文字", async () => {
  const { button, field, calls, ctx } = setup();
  configure(ctx, { provider: "gemini", gemini: { has_key: true, model: "gemini-test" } });
  button.onclick();
  const prompts = [];
  ctx.confirm = text => { prompts.push(text); return true; };
  const api = ctx.api;
  ctx.api = async (url, opts) => { await api(url, opts); return { prompt: "sunset shot" }; };
  await field("suggest").onclick();
  assert.match(prompts[0], /Google Gemini.*gemini-test/);
  assert.match(prompts[0], /https:\/\/generativelanguage\.googleapis\.com/);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].provider, "gemini");
  assert.equal(calls[0].base_url, undefined);
  assert.equal(field("next").value, "sunset shot");
  field("next").value += " from behind";
  field("next").oninput();
  await field("approve").onclick();
  assert.equal(calls[1].next_prompt, "sunset shot from behind");
  assert.equal(calls[1].action, "approve");
});

test("续写失败可继续手改，空稿不会通过，关闭和重拍提醒放弃草稿", async () => {
  const { button, field, ctx, calls, dialog } = setup();
  configure(ctx);
  button.onclick();
  const api = ctx.api;
  field("next").value = "  ";
  await field("approve").onclick();
  await field("suggest").onclick();
  assert.equal(calls.length, 0);
  field("next").value = "draft";
  ctx.api = async () => { throw new Error("model unavailable"); };
  await field("suggest").onclick();
  assert.equal(field("error").textContent, "model unavailable");
  assert.equal(field("next").disabled, false);
  assert.equal(field("next").value, "draft");
  field("next").value += " retry";
  field("next").oninput();
  assert.equal(field("error").textContent, "");
  ctx.api = api;
  ctx.confirm = message => { assert.match(message, /草稿/); return false; };
  field("close").onclick();
  assert.equal(dialog.open, true);
  await field("retake").onclick();
  assert.equal(calls.length, 0);
  ctx.confirm = () => true;
  await field("retake").onclick();
  assert.equal(calls[0].next_prompt, undefined);
  assert.equal(calls[0].action, "retake");
});

test("最后一段、成片重拍、恢复旧版均隐藏下一段编辑且不调用续写", async () => {
  for (const opts of [{ segment_index: 1 }, { status: "done" }, { status: "cancelled", segments: [
    { seconds: 8, versions: [{ prompt: "previous", file: "old.mp4", seed: 42 }] },
    { seconds: 8, prompt: "end" },
  ] }]) {
    const { button, field, calls, ctx } = setup(opts);
    configure(ctx);
    button.onclick();
    assert.equal(field("nextBox").hidden, true);
    await field("suggest").onclick();
    assert.equal(calls.length, 0);
  }
});
