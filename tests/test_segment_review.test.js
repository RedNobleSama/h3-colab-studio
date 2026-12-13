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
  return { job, review, button: actions.children[0], actions, calls, dialog, ctx, field: key => dialog.querySelector("[data-review=" + key + "]") };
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

const singleTake = {
  parent_id: "parent", retake_from: 1, retake_only: true, match_next: true, original_take_file: "old.mp4",
  segment_index: 1, segments: [
    { seconds: 8, file: "entry.mp4", prompt: "entry", seed: 11 },
    { seconds: 6.25, file: "main.mp4", prompt: "pick up", seed: 12,
      versions: [{ file: "old.mp4", prompt: "pick up a cup", seed: 9 }] },
    { seconds: 8, file: "end.mp4", prompt: "exit", seed: 3 },
  ],
};

test("单段 AI 重拍词仅附相邻分镜文字，说明发送范围并留在可编辑草稿", async () => {
  const {actions, field, ctx, calls} = setup(singleTake);
  ctx.studioWriter = { request({read, disclosure, apply}) {
    assert.match(disclosure, /相邻.*仅文字/);
    assert.deepEqual({...read()}, {kind: "retake", original: "pick up", text: "pick up",
      seconds: 6.25, previous: "entry", following: "exit"});
    apply({prompt: "lift the cup"});
  }};
  actions.children[1].onclick();
  await field("writeRetake").onclick();
  assert.equal(field("prompt").value, "lift the cup");
  assert.equal(calls.length, 0);
});

test("成片重拍默认从所选段起，切为单段可单独授权下一段首帧，确认前显示用量与发送地址", async () => {
  const {actions, field, ctx, calls} = setup({...singleTake, status: "done"});
  assert.equal(actions.children[0].textContent, "仅重拍第 2 段");
  actions.children[1].onclick();
  assert.equal(field("scope").hidden, false);
  assert.equal(field("onward").checked, true);
  assert.equal(field("matchBox").hidden, true);
  field("segment").value = "1";
  field("segment").onchange();
  assert.match(field("note").textContent, /2 段（14.25 秒）.*GPU/);
  field("only").checked = true;
  field("only").onchange();
  assert.match(field("note").textContent, /GPU 只重拍第 2 段（6.25 秒）.*其余原分镜/);
  assert.equal(field("matchBox").hidden, false);
  assert.equal(field("match").checked, false);
  field("url").value = "https://new.invalid";
  field("match").checked = true;
  ctx.confirm = text => {
    assert.match(text, /GPU 只重拍第 2 段（6.25 秒）/);
    assert.match(text, /上传第 3 段的首帧（1 张图）/);
    assert.ok(text.includes("https://new.invalid"));
    return false;
  };
  await field("retake").onclick();
  assert.equal(calls.length, 0);
  ctx.confirm = () => true;
  const pending = field("retake").onclick();
  for (const key of ["onward", "only", "match", "segment"]) assert.equal(field(key).disabled, true);
  await pending;
  assert.deepEqual(calls, [{url: "/api/jobs/sample/review", action: "retake", revision: 7, segment_index: 1,
    prompt: "pick up", seed: -1, colab_url: "https://new.invalid", retake_only: true, match_next: true}]);
});

test("切换分段清除首帧授权，末段和从此处重拍均不上传下段首帧", async () => {
  for (const single of [true, false]) {
    const {actions, field, ctx, calls} = setup({...singleTake, status: "done"});
    actions.children[1].onclick();
    field("only").checked = true;
    field("only").onchange();
    field("match").checked = true;
    field("segment").value = "1";
    field("segment").onchange();
    assert.equal(field("match").checked, false);
    field("match").checked = true;
    if (single) {
      field("segment").value = "2";
      field("segment").onchange();
    } else {
      field("only").checked = false;
      field("onward").onchange();
    }
    assert.equal(field("matchBox").hidden, true);
    ctx.confirm = text => { assert.doesNotMatch(text, /上传|首帧/); return true; };
    await field("retake").onclick();
    assert.equal(calls[0].retake_only, single ? true : undefined);
    assert.equal(calls[0].match_next, single ? false : undefined);
  }
});

test("剪辑器入口锁定原片分镜与单段模式，只在明确确认后提交，失效入口返回 false", async () => {
  const {review, job, field, calls, dialog, ctx} = setup({...singleTake, status: "done"});
  assert.equal(review.openSingle({...job, status: "review"}, 1), false);
  assert.equal(review.openSingle(job, 3), false);
  assert.equal(review.openSingle({...job, segments: [{}]}, 0), false);
  assert.equal(review.openSingle(job, 1), true);
  assert.equal(review.openSingle(job, 0), false);
  assert.equal(dialog.open, true);
  assert.equal(field("segment").value, "1");
  assert.equal(field("segment").disabled, true);
  assert.equal(field("scope").hidden, true);
  assert.equal(field("matchBox").hidden, false);
  assert.match(field("note").textContent, /整条新版.*换用新版/);
  assert.equal(calls.length, 0);
  ctx.studioWriter = {request({busy}) { busy(true); busy(false); }};
  await field("writeRetake").onclick();
  assert.equal(field("segment").disabled, true);
  await field("retake").onclick();
  assert.equal(calls[0].segment_index, 1);
  assert.equal(calls[0].retake_only, true);
  assert.equal(calls[0].match_next, false);
});

test("单段审核可核对前后接缝、选择原成片版本，通过只做本地拼接", async () => {
  const {actions, field, calls, ctx} = setup(singleTake);
  actions.children[1].onclick();
  assert.equal(field("nextBox").hidden, true);
  assert.equal(field("matchBox").hidden, true);
  assert.equal(field("scope").hidden, true);
  assert.match(field("approve").textContent, /本地拼接/);
  assert.equal(field("version").children[1].textContent, "原成片版本");
  field("version").value = "1";
  field("version").onchange();
  assert.deepEqual(field("cuts").children.map(c => c.children[0].src), ["previous", "start", "end", "next"]
    .map(slot => "/api/jobs/sample/cut-preview?index=1&file=old.mp4&slot=" + slot));
  field("url").value = "";
  ctx.confirm = () => assert.fail("Only local assembly is needed");
  await field("suggest").onclick();
  await field("approve").onclick();
  assert.deepEqual(calls, [{url: "/api/jobs/sample/review", action: "approve", revision: 7, segment_index: 1,
    file: "old.mp4"}]);
});

test("单段审核再次重拍沿用后段参考授权，逐次确认且不重发新建分支参数", async () => {
  const {actions, field, calls, ctx} = setup(singleTake);
  actions.children[1].onclick();
  ctx.confirm = text => { assert.match(text, /上传第 3 段的首帧/); return true; };
  await field("retake").onclick();
  assert.deepEqual(calls, [{url: "/api/jobs/sample/review", action: "retake", revision: 7, segment_index: 1,
    prompt: "pick up", seed: -1, colab_url: "https://worker.invalid"}]);
});

test("单段重拍失败可直接找回原成片版本，仍需审核，不触发首帧上传", async () => {
  const segments = singleTake.segments.map((part, i) => i === 1 ? {...part, file: undefined} : part);
  const {actions, field, calls, ctx} = setup({...singleTake, status: "error", retry_stage: "generate", segments});
  assert.equal(actions.children[1].textContent, "找回旧版");
  actions.children[1].onclick();
  assert.equal(field("version").children[0].textContent, "原成片版本");
  assert.equal(field("urlBox").hidden, true);
  assert.equal(field("retake").hidden, true);
  assert.equal(field("matchBox").hidden, true);
  assert.equal(field("approve").textContent, "恢复此版到待审核");
  ctx.confirm = () => assert.fail("Restore must stay local");
  await field("approve").onclick();
  assert.deepEqual(calls, [{url: "/api/jobs/sample/review", action: "restore", revision: 7, segment_index: 1,
    file: "old.mp4"}]);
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
    expected_model: "vision-test",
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

test("AI 写重拍词仅用所选版文字与时长，保留下一段草稿，各版本可分别撤销", async () => {
  const { button, field, calls, ctx } = setup();
  const inputs = [];
  ctx.studioWriter = { async request({ button, read, disclosure, busy, apply }) {
    assert.equal(button, field("writeRetake"));
    assert.match(disclosure, /原提示词.*当前草稿.*本段时长/);
    inputs.push({ ...read() });
    busy(true);
    assert.equal(field("version").disabled, true);
    assert.equal(field("suggest").disabled, true);
    assert.equal(field("approve").disabled, true);
    assert.equal(field("retake").disabled, true);
    await field("writeRetake").onclick();
    apply({ prompt: "<b>AI draft " + inputs.length + "</b>" });
    busy(false);
  } };
  button.onclick();
  assert.equal(field("writeRetake").hidden, false);
  field("next").value = "untouched continuation";
  field("prompt").value = "improve the pan";
  await field("writeRetake").onclick();
  assert.equal(field("prompt").value, "<b>AI draft 1</b>");
  assert.equal(field("prompt").innerHTML, undefined);
  assert.equal(field("undoRetake").hidden, false);
  assert.equal(field("suggest").disabled, false);
  field("version").value = "1";
  field("version").onchange();
  assert.equal(field("undoRetake").hidden, true);
  field("prompt").value = "revise the old take";
  await field("writeRetake").onclick();
  assert.deepEqual(inputs, [
    { kind: "retake", original: "slow pan", text: "improve the pan", seconds: 8 },
    { kind: "retake", original: "wide shot", text: "revise the old take", seconds: 8 },
  ]);
  assert.equal(field("next").value, "untouched continuation");
  assert.equal(calls.length, 0);
  field("undoRetake").onclick();
  assert.equal(field("prompt").value, "revise the old take");
  field("version").value = "0";
  field("version").onchange();
  assert.equal(field("prompt").value, "<b>AI draft 1</b>");
  field("undoRetake").onclick();
  assert.equal(field("prompt").value, "improve the pan");
});

test("末段审核和成片重拍可写重拍词，手改后点击重拍才提交", async () => {
  for (const status of ["review", "done"]) {
    const { button, field, ctx, calls } = setup({ status, segment_index: 1, segments: [
      { seconds: 8, prompt: "first", file: "a.mov", seed: 0 },
      { seconds: 4.5, prompt: "ending", file: "b.mp4", seed: 1 },
    ] });
    ctx.studioWriter = { request({ read, apply }) {
      assert.deepEqual({ ...read() }, { kind: "retake", original: "ending", text: "ending", seconds: 4.5 });
      apply({ prompt: "a slower ending" });
    } };
    button.onclick();
    if (status === "done") {
      field("segment").value = "1";
      field("segment").onchange();
    }
    assert.equal(field("writeRetake").hidden, false);
    assert.equal(field("nextBox").hidden, true);
    await field("writeRetake").onclick();
    assert.equal(calls.length, 0);
    field("prompt").value += " without dialogue";
    field("prompt").oninput();
    await field("retake").onclick();
    assert.deepEqual(calls, [{ url: "/api/jobs/sample/review", action: "retake", revision: 7, segment_index: 1,
      prompt: "a slower ending without dialogue", seed: -1, colab_url: "https://worker.invalid" }]);
  }
});

test("写重拍词失败或取消时保留手稿，找回旧版时不可改写", async () => {
  const { button, field, calls, ctx } = setup();
  button.onclick();
  field("prompt").value = "manual";
  ctx.studioWriter = { request() {} };
  await field("writeRetake").onclick();
  assert.equal(field("prompt").value, "manual");
  ctx.studioWriter.request = ({ error }) => error("service unavailable");
  await field("writeRetake").onclick();
  assert.equal(field("error").textContent, "service unavailable");
  assert.equal(field("prompt").value, "manual");
  assert.equal(field("undoRetake").hidden, true);
  assert.equal(calls.length, 0);

  const restore = setup({ status: "cancelled", segments: [
    { seconds: 8, versions: [{ prompt: "previous", file: "old.mp4", seed: 42 }] },
  ] });
  restore.ctx.studioWriter = { request: () => assert.fail("restore is read-only") };
  restore.button.onclick();
  assert.equal(restore.field("writeRetake").hidden, true);
  await restore.field("writeRetake").onclick();
});

test("待审核时按剪辑点显示衔接画面，换版本、读图失败和关闭不会串图", () => {
  const { button, field, calls, dialog } = setup({ id: "clip-1", segment_index: 1, segments: [
    { seconds: 8, file: "a.mp4", prompt: "enter" },
    { seconds: 7, file: "b.mp4", prompt: "exit", versions: [{ file: "旧版 &1.mp4", prompt: "old" }] },
  ] });
  button.onclick();
  const strip = field("cuts");
  assert.equal(strip.hidden, false);
  const root = "/api/jobs/clip-1/cut-preview?index=1&file=";
  const sources = () => strip.children.map(el => el.children[0].src);
  assert.deepEqual(sources(), ["previous", "start", "end"].map(k => root + "b.mp4&slot=" + k));
  const [previous, start, end] = strip.children;
  start.children[0].onload();
  start.onclick();
  assert.equal(field("video").hidden, true);
  assert.match(start.children[1].textContent, /返回视频/);
  start.onclick();
  assert.equal(field("video").hidden, false);
  previous.children[0].onerror();
  assert.equal(previous.disabled, true);
  assert.match(previous.children[1].textContent, /不可用/);
  start.onclick();
  field("version").value = "1";
  field("version").onchange();
  assert.equal(field("video").hidden, false);
  assert.deepEqual(sources(), ["previous", "start", "end"].map(k =>
    root + encodeURIComponent("旧版 &1.mp4") + "&slot=" + k));
  end.children[0].onerror();
  assert.equal(strip.children[2].children[1].textContent, "本段结尾");
  assert.equal(calls.length, 0);
  dialog.close();
  assert.equal(strip.children.length, 0);
});

test("首段仅延伸时展示原片结尾，已完成或待恢复的任务不请求对照图", () => {
  for (const [job, count] of [[{}, 2], [{ extend: { source_id: "asset" } }, 3], [{ status: "done" }, 0],
    [{ status: "error", segments: [{ seconds: 8, versions: [{ file: "take.mp4", prompt: "old" }] }] }, 0]]) {
    const { button, field } = setup(job);
    button.onclick();
    assert.equal(field("cuts").hidden, count === 0);
    assert.equal(field("cuts").children.length, count);
    if (job.extend) assert.equal(field("cuts").children[0].children[1].textContent, "原片结尾");
  }
});

const director = {
  auto_direct: true, review: false, review_on_warning: true, review_reason: "warning",
  director_target: {provider: "openai", model: "scene-test", base_url: "https://vision.invalid/v1"},
  long_take: true, continuity_notes: "Red coat",
};

test("异常暂停后明确说明余下段数、算力与 AI 发送内容，重拍只重做本段", async () => {
  const { button, field, calls, ctx } = setup({ ...director, review_message: "<b>疑似循环</b>", segments: [
    { seconds: 8, file: "a.mp4", prompt: "enter" }, { seconds: 8, prompt: "wave" }, { seconds: 8, prompt: "exit" },
  ] });
  button.onclick();
  assert.equal(field("reason").textContent, "<b>疑似循环</b>");
  assert.equal(field("reason").innerHTML, undefined);
  assert.equal(field("director").hidden, false);
  assert.equal(field("skip").checked, false);
  assert.match(field("approve").textContent, /恢复自动/);
  let message;
  ctx.confirm = text => { message = text; return false; };
  await field("approve").onclick();
  for (const info of ["剩余 2 段", "GPU", "最多调用 2 次", "scene-test", "https://vision.invalid/v1",
    "3 帧", "可能收费", "连续镜头设置", "连续性要点"]) assert.ok(message.includes(info), info);
  await field("retake").onclick();
  assert.match(message, /重拍第 1 段.*暂停等待审核/);
  assert.doesNotMatch(message, /剩余|AI 导演/);
  assert.equal(calls.length, 0);
  ctx.confirm = () => true;
  await field("approve").onclick();
  assert.equal(calls[0].keep_next_prompt, undefined);
  assert.equal(calls[0].disable_director, undefined);
});

test("导演失败默认保留原稿，明确取消跳过才重试，也能关闭后续自动续写", async () => {
  for (const action of ["keep", "retry", "disable"]) {
    const { button, field, ctx, calls } = setup({ ...director, review_reason: "director_error" });
    let message;
    ctx.confirm = text => { message = text; return true; };
    button.onclick();
    assert.equal(field("skip").checked, true);
    if (action === "retry") {
      field("skip").checked = false;
      field("skip").onchange();
    }
    if (action === "disable") {
      field("disableDirector").checked = true;
      field("disableDirector").onchange();
      assert.equal(field("skip").disabled, true);
    }
    await field("approve").onclick();
    assert.equal(calls[0].keep_next_prompt, action !== "retry");
    assert.equal(calls[0].disable_director, action === "disable" ? true : undefined);
    assert.equal(message.includes("可能收费"), action === "retry");
    assert.equal(calls[0].director_target, undefined);
  }
});

test("动作冲突暂停后通过默认用原稿，手动取消跳过才会再次请求看图", async () => {
  for (const retry of [false, true]) {
    const {button, field, calls} = setup({...director, review_reason:"action_conflict"});
    button.onclick();
    assert.match(field("reason").textContent, /复核本段动作/);
    assert.equal(field("skip").checked, true);
    if (retry) {
      field("skip").checked = false;
      field("skip").onchange();
    }
    await field("approve").onclick();
    assert.equal(calls.length, 1);
    assert.equal(calls[0].keep_next_prompt, !retry);
  }
});

test("手改或手动 AI 续写会保护草稿并跳过本次自动导演，即使返回内容等同原稿", async () => {
  for (const mode of ["edit", "manual"]) {
    const { button, field, ctx, calls } = setup(director);
    configure(ctx);
    button.onclick();
    if (mode === "edit") {
      field("next").value = "pink sky";
      field("next").oninput();
      assert.equal(field("skip").checked, true);
      field("reset").onclick();
      assert.equal(field("skip").checked, false);
      field("next").value = "pink sky";
      field("next").oninput();
    } else {
      const api = ctx.api;
      ctx.api = async (url, opts) => { await api(url, opts); return { prompt: "sunset" }; };
      ctx.confirm = message => { assert.match(message, /连续镜头设置、连续性要点/); return true; };
      await field("suggest").onclick();
    }
    assert.equal(field("skip").checked, true);
    assert.equal(field("skip").disabled, true);
    ctx.confirm = message => { assert.match(message, /跳过本次/); return true; };
    await field("approve").onclick();
    assert.equal(calls.at(-1).keep_next_prompt, true);
    assert.equal(calls.at(-1).next_prompt, mode === "edit" ? "pink sky" : undefined);
  }
});

test("连续性设置随重拍词传给改写服务，末段通过只做本地拼接", async () => {
  const { button, field, ctx, calls } = setup({ ...director, segment_index: 1 });
  ctx.studioWriter = { request({ read, disclosure }) {
    assert.equal(read().long_take, true);
    assert.equal(read().continuity_notes, director.continuity_notes);
    assert.match(disclosure, /连续镜头设置、连续性要点/);
  } };
  button.onclick();
  assert.equal(field("director").hidden, true);
  await field("writeRetake").onclick();
  ctx.confirm = () => assert.fail("No external calls after last clip");
  await field("approve").onclick();
  assert.equal(calls[0].keep_next_prompt, undefined);
  assert.equal(calls[0].disable_director, undefined);
  assert.equal(calls[0].colab_url, undefined);
});

test("已完成分段任务按需载入衔接总览，关闭时释放临时地址且可转入选择重拍", async () => {
  const {ctx, actions, dialog} = setup({status: "done", extend: {frames: 24}});
  const els = {}, calls = [];
  const $ = ctx.$ = key => els[key] ??= Object.assign(new Element(), {classList: {add() {}, remove() {}}});
  ctx.AbortController = AbortController;
  ctx.URL = {createObjectURL: () => "blob:sheet", revokeObjectURL: url => calls.push(url)};
  ctx.fetch = async url => {
    calls.push(url);
    return {ok: true, blob: async () => ({})};
  };
  assert.equal(actions.children[1].textContent, "衔接总览");
  assert.equal(calls.length, 0);
  await actions.children[1].onclick();
  assert.equal($("seamsSave").href, "blob:sheet");
  assert.match($("seamsStatus").textContent, /延伸原片/);
  $("seamsRetake").onclick();
  assert.equal(dialog.open, true);
  assert.equal($("seamsImage").children.length, 0);
  assert.deepEqual(calls, ["/api/jobs/sample/seams.jpg", "blob:sheet"]);
});

test("各个版本的本段动作修改相互独立，下一段动作可以单独编辑", async () => {
  const {button, field, job, calls} = setup({action_logic:true});
  job.segments[0].action_note = "当前版拿稳杯子";
  job.segments[0].versions[0].action_note = "旧版托住杯底";
  job.segments[1].action_note = "放下杯子";
  button.onclick();
  assert.equal(field("interaction").value, "当前版拿稳杯子");
  field("interaction").value = "另一个动作";
  field("version").value = "1";
  field("version").onchange();
  assert.equal(field("interaction").value, "旧版托住杯底");
  assert.equal(field("nextAction").value, "放下杯子");
  field("nextAction").value = "杯子稳稳留在托盘里";
  field("nextAction").oninput();
  await field("approve").onclick();
  assert.equal(calls[0].next_action_note, "杯子稳稳留在托盘里");
  assert.equal(calls[0].file, "旧版 1.mp4");
  assert.equal(calls[0].action_note, undefined);
});
