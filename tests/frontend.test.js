// Run offline with: node --test tests/frontend.test.js
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../h3_studio/static/app.js"), "utf8");

// Minimal element doubles for the controller. No browser or network needed.
class Element {
  get value() { return this._value ?? ""; }
  set value(value) { this._value = String(value); }
  checked = false;
  children = [];
  dataset = {};
  style = {};
  classList = {
    contains(name) { return !!this[name]; },
    add(name) { this[name] = true; },
    remove(name) { this[name] = false; },
    toggle(name, value) { this[name] = !!value; },
  };
  focus() { this.focused = true; }
  click() { this.onclick?.(); }
  showModal() { this.open = true; }
  close() { this.open = false; this.onclose?.(); }
  pause() { this.playing = false; }
  play() { this.playing = true; }
  load() {}
  removeAttribute(key) { delete this[key]; }
  addEventListener(event, handler) { this["on" + event] = handler; }
  querySelector(selector) {
    return this.children.find(child => child.tagName === selector) || (this[selector] ??= new Element());
  }
  get options() { return this.children; }
  add(option) { this.appendChild(option); }
  replaceChildren(...children) {
    this.children = [];
    this.append(...children);
    this.value = this.children[0]?.value || "";
  }
  append(...children) {
    for (const child of children) {
      this.appendChild(typeof child === "string" ? Object.assign(new Element(), { textContent: child }) : child);
    }
  }
  appendChild(child) { this.insertBefore(child, null); }
  insertBefore(child, ref) {
    child.remove();
    this.children.splice(ref ? this.children.indexOf(ref) : this.children.length, 0, child);
    child.parent = this;
  }
  remove() {
    if (this.parent) this.parent.children.splice(this.parent.children.indexOf(this), 1);
    this.parent = null;
  }
  set innerHTML(markup) { this.markup = markup; this.children = []; }
}

async function studio({workspace = false, assets = [], cache = new Map(), references = false} = {}) {
  const elements = {};
  const $ = (id) => elements[id] ??= new Element();
  function createElement(tagName) {
    const el = new Element();
    el.tagName = tagName;
    Object.defineProperty(el, "id", {
      set(id) { this._id = id; elements[id] = this; },
      get() { return this._id; },
    });
    return el;
  }
  $("secondsInput").value = "10";
  $("engineInput").value = "enhanced";
  $("imgEngineInput").value = "h3_image";
  $("imgAspectInput").value = "auto";
  $("imgSizeInput").value = "1.3K";
  $("sdStepsInput").value = "25";
  $("sdCfgInput").value = "7";
  $("sdDenoiseInput").value = "0.7";
  $("sdLoraWeight").value = "1";
  const calls = [];
  const responses = { "/api/config": { config: { colab_url: "", rewriter: {provider: "gemini", gemini: {has_key:true}} } } };
  const ctx = vm.createContext({
    document: { getElementById: $, querySelectorAll: () => [], createElement },
    AbortController, crypto: require("node:crypto").webcrypto,
    setInterval() {}, setTimeout() {}, clearInterval() {}, clearTimeout() {},
    confirm: message => message.includes("将把描述") && !message.includes("替换现有分镜"),
    async fetch(url, { method = "GET", body, headers }) {
      const call = { url, method, body: typeof body === "string" ? JSON.parse(body) : body };
      if (body && typeof body !== "string") call.type = headers?.["Content-Type"];
      calls.push(call);
      const reply = await (typeof responses[url] === "function" ? responses[url](call) : responses[url]) || {};
      return { ok: true, json: async () => reply };
    },
  });
  if (workspace) {
    responses["/api/assets"] = { assets };
    responses["/api/projects"] = { projects: [] };
    ctx.window = new Element();
    ctx.sessionStorage = {
      getItem: key => cache.get(key) ?? null,
      setItem: (key, value) => cache.set(key, value),
    };
    ctx.Option = class extends Element {
      constructor(label, value) { super(); this.textContent = label; this.value = value; }
    };
    for (const file of ["packages.js", "projects.js", "cast.js"]) {
      vm.runInContext(fs.readFileSync(path.join(__dirname, "../h3_studio/static", file), "utf8"), ctx);
    }
  }
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../h3_studio/static/studio.js"), "utf8"), ctx);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../h3_studio/static/writer.js"), "utf8"), ctx);
  if (references) vm.runInContext(fs.readFileSync(path.join(__dirname, "../h3_studio/static/references.js"), "utf8"), ctx);
  vm.runInContext(source, ctx);
  await new Promise(setImmediate);
  calls.length = 0;
  const state = vm.runInContext("state", ctx);
  const setUrl = (url) => { $("colabUrlInput").value = url; $("colabUrlInput").oninput(); };
  return { ctx, $, calls, responses, state, setUrl, cache };
}

test("每次提交和释放显存都使用当前地址，失败的连接检测不覆盖缓存", async () => {
  const { ctx, $, calls, responses, state, setUrl } = await studio();
  setUrl("https://a.invalid");
  responses["/api/colab/check"] = { url: "https://a.invalid", gpu: "A" };
  await ctx.checkColab();
  setUrl("https://b.invalid");
  assert.equal(state.colabInfo, null);
  responses["/api/colab/check"] = { ok: false, error: "offline" };
  await ctx.checkColab();
  assert.equal(state.config.colab_url, "https://a.invalid");
  setUrl("https://a.invalid");
  responses["/api/generate/video"] = responses["/api/generate/image"] = { job: { task: "demo" } };
  $("secondsNumberInput").value = "150";
  await ctx.doGenerate();
  state.mode = "image";
  setUrl("https://c.invalid");
  await ctx.doGenerate();
  await $("btnFreeMem").onclick();
  const mutations = calls.filter((c) => c.method === "POST").slice(2);
  assert.deepEqual(mutations.map((c) => [c.url, c.body.colab_url]), [
    ["/api/generate/video", "https://a.invalid"],
    ["/api/generate/image", "https://c.invalid"],
    ["/api/colab/free", "https://c.invalid"],
  ]);
  assert.equal(mutations[0].body.seconds, 150);
});

test("旧地址的迟到响应不会点亮新地址的连接状态", async () => {
  const { ctx, state, responses, setUrl } = await studio();
  setUrl("https://a.invalid");
  let finish;
  responses["/api/colab/check"] = new Promise((resolve) => { finish = resolve; });
  const old = ctx.checkColab();
  setUrl("https://b.invalid");
  responses["/api/colab/check"] = { url: "https://b.invalid", gpu: "B" };
  await ctx.checkColab();
  finish({ url: "https://a.invalid", gpu: "A" });
  await old;
  assert.equal(state.colabInfo.gpu, "B");
  assert.equal(state.config.colab_url, "https://b.invalid");
});

test("自动检测未响应时，手动检测能立即取代它，重复点击不会重复请求", async () => {
  const {ctx, $, state, responses, calls, setUrl} = await studio();
  const url = "https://worker.invalid";
  setUrl(url);
  responses["/api/colab/check"] = new Promise(() => {});
  const automatic = ctx.checkColab(false);
  const old = state.colabProbe;
  assert.equal($("btnCheckColab").disabled, false);
  assert.equal($("colabCheckProgress").textContent, "自动检测");
  let finish;
  responses["/api/colab/check"] = new Promise(resolve => { finish = resolve; });
  const manual = ctx.checkColab();
  await automatic;
  assert.ok(old.controller.signal.aborted);
  assert.equal($("btnCheckColab").disabled, true);
  assert.equal($("workerLabel").textContent, "检测中");
  await ctx.checkColab();
  await ctx.checkColab(false);
  assert.deepEqual(calls.map(c=>c.url), ["/api/colab/check", "/api/colab/check/cancel", "/api/colab/check"]);
  assert.match(old.id, /^[a-f0-9]{32}$/);
  assert.deepEqual(calls[1].body, {check_id:old.id});
  assert.notEqual(calls[2].body.check_id, old.id);
  finish({url, gpu:"L4"});
  await manual;
  assert.equal(state.colabInfo.gpu, "L4");
  assert.equal($("workerLabel").textContent, "Colab 已连接");
  assert.equal($("colabCheckRow").hidden, true);
  assert.equal($("btnCheckColab").disabled, false);
});

test("检测进度来自服务端，取消或编辑口令后不等待远端，迟到回执不会覆盖输入", async () => {
  const {ctx, $, calls, responses, state, setUrl} = await studio();
  setUrl("https://worker.invalid");
  const token = $("workerToken");
  token.value = "original-secret";
  const pending = [];
  responses["/api/colab/check"] = () => new Promise(resolve => pending.push(resolve));
  const first = ctx.checkColab();
  const probe = state.colabProbe;
  responses["/api/colab/check/status?check_id=" + probe.id] = {stage:"节点清单"};
  probe.started -= 2000;
  await ctx.updateColabProgress(probe);
  assert.equal($("colabCheckProgress").textContent, "节点清单");
  assert.equal($("colabCheckClock").textContent, "2 / 28 秒");
  $("btnCancelColab").onclick();
  await first;
  assert.equal(token.value, "original-secret");
  assert.equal(state.colabProbe, null);
  assert.equal($("btnCheckColab").disabled, false);
  const second = ctx.checkColab();
  token.value = "changed-secret";
  token.oninput();
  await second;
  pending.forEach(resolve => resolve({url:"https://stale.invalid", gpu:"stale"}));
  await new Promise(setImmediate);
  assert.equal(state.colabInfo, null);
  assert.equal(state.config.colab_url, "");
  assert.equal($("colabUrlInput").value, "https://worker.invalid");
  assert.equal(token.value, "changed-secret");
  assert.equal(calls.filter(c => c.url.endsWith("/cancel")).length, 2);
  assert.ok(calls.filter(c => c.url !== "/api/colab/check").every(c => !JSON.stringify(c).includes("secret")));
});

test("工作台未返回时，检测及诊断到 28 秒会解锁按钮，可马上重试", async () => {
  const {ctx, $, calls, responses, state, setUrl} = await studio();
  setUrl("https://worker.invalid");
  const timers = new Set();
  ctx.setTimeout = (callback, ms) => {
    if (ms === 28000) timers.add(callback);
    return callback;
  };
  ctx.clearTimeout = handle => timers.delete(handle);
  ctx.setInterval = callback => callback;
  ctx.clearInterval = handle => assert.equal(typeof handle, "function");
  responses["/api/colab/check"] = responses["/api/colab/diagnose"] = new Promise(() => {});
  const manual = ctx.checkColab();
  assert.equal(timers.size, 1);
  [...timers][0]();
  await manual;
  assert.equal(timers.size, 0);
  assert.equal(state.colabProbe, null);
  assert.equal($("btnCheckColab").disabled, false);
  assert.equal($("btnDiagnoseNet").disabled, false);
  assert.match($("gpuSummary").markup, /28 秒.*工作台未及时响应/);
  const diagnostic = $("btnDiagnoseNet").onclick();
  const probe = state.colabProbe;
  assert.match(probe.id, /^[a-f0-9]{32}$/);
  assert.deepEqual(calls.at(-1).body, {colab_url:"https://worker.invalid", check_id:probe.id});
  responses["/api/colab/check/status?check_id=" + probe.id] = {stage:"TLS 握手"};
  probe.started -= 1000;
  await ctx.updateColabProgress(probe);
  assert.equal($("colabCheckProgress").textContent, "TLS 握手");
  [...timers][0]();
  await diagnostic;
  assert.equal(timers.size, 0);
  assert.equal($("btnDiagnoseNet").disabled, false);
  assert.match($("networkReport").textContent, /网络诊断.*28 秒/);
  assert.equal(calls.filter(c => c.url.endsWith("/cancel")).length, 2);
  assert.deepEqual(calls.at(-1).body, {check_id:probe.id});
  responses["/api/colab/check"] = {url:"https://worker.invalid", gpu:"L4"};
  await ctx.checkColab();
  assert.equal(state.colabInfo.gpu,"L4");
  assert.equal($("networkReport").hidden, true);
  assert.equal(timers.size, 0);
});

test("手动检测能中止网络诊断，旧阶段和报告即使迟到也不会覆盖检测进度", async () => {
  const {ctx, $, responses, state, setUrl} = await studio();
  const url = "https://worker.invalid";
  setUrl(url);
  let report, stage, result;
  responses["/api/colab/diagnose"] = new Promise(resolve => { report = resolve; });
  const diagnostic = $("btnDiagnoseNet").onclick();
  const probe = state.colabProbe;
  probe.started -= 1100;
  responses["/api/colab/check/status?check_id=" + probe.id] = new Promise(resolve => { stage = resolve; });
  const update = ctx.updateColabProgress(probe);
  responses["/api/colab/check"] = new Promise(resolve => { result = resolve; });
  const manual = ctx.checkColab();
  await diagnostic;
  assert.ok(probe.controller.signal.aborted);
  stage({stage:"旧阶段"});
  report({report:{tls_ok:true}});
  await update;
  assert.equal($("colabCheckProgress").textContent, "正在连接");
  assert.equal($("networkReport").hidden, true);
  result({url, gpu:"L4"});
  await manual;
  assert.equal(state.colabInfo.gpu, "L4");
});

test("网络诊断结果不会被后台任务轮询覆盖", async () => {
  const {ctx, $, responses, setUrl} = await studio();
  setUrl("https://worker.invalid");
  responses["/api/colab/diagnose"] = {report:{dns_ok:true, dns_ms:3, tls_ok:false, tls_error:"TLS EOF"}};
  await $("btnDiagnoseNet").onclick();
  ctx.studioUI.connection(null);
  assert.equal($("networkReport").hidden, false);
  assert.match($("networkReport").textContent, /DNS.*正常.*3 ms.*TLS EOF/s);
  setUrl("https://new.invalid");
  assert.equal($("networkReport").hidden, true);
});

test("改写过期时可以取消提交，保留手动输入", async () => {
  const { ctx, $, calls, responses, setUrl } = await studio();
  setUrl("https://a.invalid");
  responses["/api/rewrite"] = { prompt: "old" };
  await ctx.doRewrite();
  $("promptInput").value = "new";
  await ctx.doGenerate();
  assert.equal(calls.length, 1);
  $("finalPromptInput").value = "edited";
  $("finalPromptInput").oninput();
  responses["/api/generate/video"] = { job: {} };
  await ctx.doGenerate();
  assert.equal(calls[1].body.final_prompt, "edited");
});

test("轮询不重叠，更新其他任务时保留已有视频，删除需确认", async () => {
  const { ctx, $, calls, responses } = await studio();
  const done = { id: "done", status: "done", local_file: "out.mp4", clip_file: "clip.mp4" };
  let finish;
  responses["/api/jobs"] = new Promise((resolve) => { finish = resolve; });
  const first = ctx.loadJobs();
  await ctx.loadJobs(true);
  assert.equal(calls.length, 1);
  finish({ jobs: [done] });
  await first;
  const list = $("jobList").children;
  const video = list[0];
  const active = { id: "live", status: "running", progress: { percent: 50 } };
  responses["/api/jobs"] = { jobs: [active, done] };
  await ctx.loadJobs();
  assert.equal(list[1], video);
  active.progress.percent++;
  await ctx.loadJobs();
  assert.equal(list[1], video);
  const actions = video.querySelector(".job-actions").children;
  let message;
  ctx.confirm = (text) => { message = text; return false; };
  responses["/api/editing/usage"] = {total: 1, drafts: [{name: "开场", current: 2, history: 3, named: 1}],
    active_exports: 1, incomplete: false};
  await actions.find((a) => a.textContent === "删除").onclick();
  assert.match(message, /out\.mp4\nclip\.mp4/);
  assert.match(message, /后期草稿也会被删除/);
  assert.match(message, /「开场」当前 2 段 · 历史 3 版 · 已命名 1 版/);
  assert.match(message, /1 个本地导出任务/);
  assert.deepEqual(calls.filter(c => c.method !== "GET"), [
    {method: "POST", url: "/api/editing/usage", body: {source: "job", id: "done"}},
  ]);
});

test("轻微波动保留状态，持续中断后引导查找，重试期间保留新地址", async () => {
  const {ctx, $, responses, calls} = await studio();
  const job = {id:"network", status:"running", sync_notice:"TLS <test>", sync_failures:1, sync_since:100,
    retry_after:104, segments:[{frames:96}], segment_index:0, colab_url:"https://offline.invalid"};
  responses["/api/jobs"] = {jobs:[job]};
  const card = () => $("jobList").children[0];
  const actions = () => card().querySelector(".job-actions").children;
  await ctx.loadJobs();
  assert.match(card().markup, /进度延迟/);
  assert.match(card().markup, /TLS &lt;test&gt;/);
  assert.match(card().markup, /上次状态 · 生成中/);
  assert.ok(!actions().some(a => ["换地址继续生成", "仅移除本地记录"].includes(a.textContent)));
  delete job.sync_notice;
  Object.assign(job,{sync_error:"任务队列 · TLS EOF",sync_failures:3,retry_after:128});
  await ctx.loadJobs();
  assert.match(card().markup, /同步中断/);
  assert.ok(actions().some(a => a.textContent === "查找原任务"));
  const field = actions().find(a => a.className === "retry-url");
  field.value = "https://new.invalid";
  Object.assign(job,{sync_failures:4,retry_after:160});
  await ctx.loadJobs();
  assert.equal(field, actions().find(a => a.className === "retry-url"));
  assert.match(card().querySelector(".sync-timing").textContent,/连续 4 次/);
  assert.ok(calls.every(c => c.method === "GET"));
});

test("同步恢复后仅对已保存的地址复查一次，未保存的口令不会外发", async () => {
  const {ctx, $, state, calls, setUrl, responses} = await studio();
  const url = "https://a.invalid";
  state.config.colab_url = url;
  setUrl(url);
  const alerts = {[url]:"interrupted"};
  ctx.studioHistory = {info: () => ({sync_alerts:alerts})};
  responses["/api/colab/check"] = {ok:true, url, gpu:"Test"};
  ctx.renderColabStatus(null,"上次检测失败");
  delete alerts[url];
  ctx.studioUI.connection(null);
  ctx.studioUI.connection(null);
  await new Promise(setImmediate);
  assert.deepEqual(calls.map(c => c.url),["/api/colab/check"]);
  assert.equal(calls[0].body.save,false);
  assert.equal($("workerLabel").textContent, "Colab 已连接");
  $("workerToken").value = "new";
  alerts[url] = "interrupted";
  ctx.renderColabStatus(null,"上次检测失败");
  delete alerts[url];
  ctx.studioUI.connection(null);
  assert.equal(calls.length,1);
});

test("顶部状态只反映当前地址，本机失联优先于远端警告", async () => {
  const {ctx, $, state, setUrl} = await studio();
  const a = "https://a.invalid", b = "https://b.invalid";
  const alerts = {[a]:"interrupted"};
  ctx.studioHistory = {info: () => ({sync_alerts:alerts})};
  setUrl(b);
  ctx.renderColabStatus({url:b, gpu:"test"});
  assert.equal($("workerLabel").textContent, "Colab 已连接");
  setUrl(a);
  ctx.renderColabStatus({url:a, gpu:"test"});
  assert.equal($("workerLabel").textContent, "同步中断");
  assert.equal($("workerRecovery").hidden,false);
  state.jobsOffline = true;
  ctx.renderColabStatus({url:a});
  assert.equal($("workerLabel").textContent,"工作台未响应");
  assert.equal($("workerRecovery").hidden,true);
  state.jobsOffline = false;
  delete alerts[a];
  ctx.renderColabStatus({url:a});
  assert.equal($("workerLabel").textContent, "Colab 已连接");
});

test("失联和取消失败有明确提示，移除记录与重试不会重新生成", async () => {
  const { ctx, $, calls, responses } = await studio();
  const job = { id: "job", status: "running", sync_error: "timeout" };
  responses["/api/jobs"] = { jobs: [job] };
  const card = () => $("jobList").children[0];
  const action = (name) => card().querySelector(".job-actions").children.find((a) => a.textContent === name);
  await ctx.loadJobs();
  assert.match(card().markup, /timeout/);
  responses["/api/jobs/job/cancel"] = { ok: false, error: "无法取消" };
  await action("中止任务").onclick();
  assert.equal($("toasts").children.at(-1).textContent, "无法取消");
  assert.equal(action("中止任务").disabled, false);
  job.cancel_requested = true;
  await ctx.loadJobs();
  assert.ok(action("等待中止确认").disabled);
  ctx.confirm = () => true;
  await action("仅移除本地记录").onclick();
  assert.ok(calls.some((c) => c.method === "DELETE" && c.url === "/api/jobs/job?forget=1"));
  responses["/api/jobs"] = { jobs: [{ id: "retry", status: "error", remote_output: { filename: "test.mp4" } }] };
  await ctx.loadJobs();
  await action("重试下载").onclick();
  assert.ok(calls.some((c) => c.method === "POST" && c.url === "/api/jobs/retry/retry"));
  assert.ok(!calls.some((c) => c.url.includes("/api/generate/")));
});

test("提交结果待确认时按新地址查找原任务，不重发生成请求或中止未知任务", async () => {
  const { ctx, $, calls, responses, setUrl } = await studio();
  setUrl("https://new.invalid");
  const job = { id: "unknown", status: "unconfirmed", colab_url: "https://old.invalid", submission_uncertain: true };
  responses["/api/jobs"] = { jobs: [job] };
  await ctx.loadJobs();
  const card = () => $("jobList").children[0];
  const action = (name) => card().querySelector(".job-actions").children.find((a) => a.textContent === name);
  assert.match(card().markup, /待确认/);
  assert.ok(action("仅移除本地记录"));
  assert.equal(action("中止任务"), undefined);
  assert.equal(action("继续生成"), undefined);
  let message;
  ctx.confirm = (text) => { message = text; return true; };
  $("workerToken").value = "unsaved";
  await action("查找原任务").onclick();
  assert.ok(calls.every((c) => c.method === "GET"));
  $("workerToken").value = "";
  await action("查找原任务").onclick();
  assert.match(message, /new.invalid/);
  const posts = calls.filter((c) => c.method !== "GET");
  assert.equal(posts.length, 1);
  assert.equal(posts[0].url, "/api/jobs/unknown/locate");
  assert.equal(posts[0].body.colab_url, "https://new.invalid");
  Object.assign(job, { status: "error", submission_id: "uuid", segment_index: 0,
    segments: [{}, {}], retry_stage: "generate" });
  await ctx.loadJobs();
  await action("查找原任务").onclick();
  assert.match(message, /自动生成剩余 1 段/);
  assert.ok(action("继续生成"));
});

test("删除素材时确认，后端拒绝删除时保留引用", async () => {
  const { ctx, $, calls, responses, state } = await studio();
  state.assets = [{ id: "v", name: "source.mp4", kind: "video" }];
  state.tray = [{ id: "v", extend: true }];
  ctx.renderAssets();
  const button = $("assetList").children[0].querySelector(".asset-del");
  responses["/api/editing/usage"] = {ok: false, error: "unknown endpoint"};
  const messages = [];
  ctx.confirm = message => { messages.push(message); return messages.length === 2; };
  await button.onclick({ stopPropagation() {} });
  assert.equal(messages.length, 1);
  assert.match(messages[0], /无法核对本机剪辑/);
  assert.deepEqual(calls, [{method: "POST", url: "/api/editing/usage", body: {source: "asset", id: "v"}}]);
  responses["/api/assets/v"] = { ok: false, error: "素材正在使用" };
  await button.onclick({ stopPropagation() {} });
  assert.deepEqual(calls.map(c => c.method), ["POST", "POST", "DELETE"]);
  assert.equal(state.tray[0].id, "v");
  assert.equal($("toasts").children.at(-1).textContent, "素材正在使用");
});

test("删除视频的剪辑核对只触发一次，列出旧版本和核对不全，不影响图片删除", async () => {
  const {ctx, $, state, responses, calls} = await studio();
  state.assets = [{id: "v", name: "剧场.mp4", kind: "video"}, {id: "p", name: "剧照.png", kind: "image"}];
  ctx.renderAssets();
  const [film, photo] = $("assetList").children.map(card => card.querySelector(".asset-del"));
  let reply;
  responses["/api/editing/usage"] = new Promise(resolve => { reply = resolve; });
  const messages = [];
  ctx.confirm = message => { messages.push(message); return false; };
  const ev = {stopPropagation() {}};
  const first = film.onclick(ev);
  assert.equal(film.disabled, true);
  await film.onclick(ev);
  assert.equal(calls.length, 1);
  reply({total: 5, drafts: [{name: "未关联项目的剪辑", current: 0, history: 2, named: 1}],
    active_exports: 0, incomplete: true});
  await first;
  assert.equal(film.disabled, false);
  assert.equal(messages.length, 1);
  assert.match(messages[0], /未关联项目的剪辑」历史 2 版 · 已命名 1 版/);
  assert.match(messages[0], /还有 4 份草稿/);
  assert.match(messages[0], /未能核对/);
  await photo.onclick(ev);
  assert.match(messages[1], /剧照.png/);
  assert.doesNotMatch(messages[1], /剪辑/);
  assert.equal(calls.length, 1);
});

test("拼接失败后可以直接下载独立续片，拼接成功后两份文件均可下载", async () => {
  const { ctx, $, responses } = await studio();
  const job = { id: "ext", status: "error", extend: {}, clip_file: "test_clip.mp4", remote_output: {} };
  responses["/api/jobs"] = { jobs: [job] };
  const links = () => $("jobList").children[0].querySelector(".job-actions").children
    .filter((a) => a.download).map((a) => a.href);
  await ctx.loadJobs();
  assert.deepEqual(links(), ["/media/outputs/test_clip.mp4"]);
  Object.assign(job, { status: "done", local_file: "test_full.mp4" });
  await ctx.loadJobs();
  assert.deepEqual(links(), ["/media/outputs/test_full.mp4", "/media/outputs/test_clip.mp4"]);
});

test("能力标签显示缺失依赖，图片请求不夹带隐藏的音视频引用", async () => {
  const { ctx, $, state } = await studio();
  ctx.renderColabStatus({ capabilities: { enhanced: false, missing: { enhanced: ["SelfLiftH3Sampler"] } } });
  assert.match($("capBadges").children[1].title, /SelfLiftH3Sampler/);
  state.mode = "image";
  state.assets = [{ id: "v", kind: "video" }, { id: "p", kind: "image" }];
  state.tray = [{ id: "v" }, { id: "p" }];
  assert.deepEqual(ctx.collectRequestPayload().tray.map((t) => t.id), ["p"]);
});

function enableSegments(ctx, $, seconds) {
  ctx.syncSecondsUI(seconds);
  $("segmentedInput").checked = true;
  $("segmentedInput").onchange();
}

test("长视频在增强模式默认分段，可主动关闭，首尾帧也支持分段", async () => {
  const { ctx, $, calls, responses, setUrl } = await studio();
  setUrl("https://worker.invalid");
  ctx.syncSecondsUI(150);
  assert.equal(ctx.collectRequestPayload().segmented, true);
  $("segmentedInput").checked = false;
  $("segmentedInput").onchange();
  assert.equal(ctx.collectRequestPayload().segmented, undefined);
  assert.equal($("segmentOption").classList.hidden, false);
  enableSegments(ctx, $, 150);
  assert.match($("segmentCount").textContent, /11 段/);
  $("finalPromptInput").value = "shared";
  responses["/api/generate/video"] = { job: {} };
  await ctx.doGenerate();
  assert.equal(calls[0].url, "/api/generate/video");
  assert.equal(calls[0].body.segmented, true);
  assert.equal(calls[0].body.segment_prompts, undefined);
  assert.equal(calls[0].body.final_prompt, "shared");
  $("engineInput").value = "lite";
  $("engineInput").onchange();
  assert.equal($("segmentedInput").checked, false);
  $("engineInput").value = "enhanced";
  enableSegments(ctx, $, 28);
  assert.match($("segmentCount").textContent, /2 段/);
  ctx.syncSecondsUI(15);
  assert.equal($("segmentedInput").checked, false);
  enableSegments(ctx, $, 16);
  ctx.setMode("frames");
  assert.equal($("segmentOption").classList.hidden, false);
  assert.equal(ctx.collectRequestPayload().segmented, true);
});

test("分镜可逐段编辑，旧改写不混入，描述变化或空分镜时阻止提交", async () => {
  const { ctx, $, calls, responses, setUrl } = await studio();
  setUrl("https://worker.invalid");
  ctx.setMode("text");
  $("promptInput").value = "sunrise";
  responses["/api/rewrite"] = { prompt: "short scene" };
  await ctx.doRewrite();
  enableSegments(ctx, $, 16);
  assert.match($("btnRewrite").textContent, /AI 分镜/);
  responses["/api/rewrite"] = {
    segments: [{ prompt: "one", seconds: 8 }, { prompt: "two", seconds: 8 }],
  };
  await ctx.doRewrite();
  assert.equal(calls[1].body.segmented, true);
  assert.equal(calls[1].body.final_prompt, "");
  const input = $("storyboardList").children[1].children[0];
  input.value = " ";
  input.oninput();
  await ctx.doGenerate();
  assert.equal(calls.length, 2);
  input.value = "edited";
  input.oninput();
  $("promptInput").value = "new scene";
  $("promptInput").oninput();
  assert.equal($("storyboardWarning").classList.hidden, false);
  await ctx.doGenerate();
  assert.equal(calls.length, 2);
  $("promptInput").value = "sunrise";
  responses["/api/generate/video"] = { job: {} };
  await ctx.doGenerate();
  assert.deepEqual(calls[2].body.segment_prompts, ["one", "edited"]);
  assert.equal(calls[2].body.final_prompt, "");
  $("btnClearStoryboard").onclick();
  await ctx.doGenerate();
  assert.equal(calls[4].body.segment_prompts, undefined);
  assert.equal(calls[4].body.final_prompt, "");
  assert.equal(calls[4].body.prompt, "sunrise");
});

test("延伸分段保留原片，分镜请求途中修改时长不会套用旧结果", async () => {
  const { ctx, $, state, calls, responses, setUrl } = await studio();
  setUrl("https://worker.invalid");
  state.tray = [{ id: "video", extend: true }];
  ctx.renderTray();
  enableSegments(ctx, $, 20);
  assert.equal($("extendDurationHint").classList.hidden, false);
  let finish;
  responses["/api/rewrite"] = new Promise((resolve) => { finish = resolve; });
  const pending = ctx.doRewrite();
  await ctx.doGenerate();
  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0].body.tray, state.tray);
  ctx.syncSecondsUI(24);
  finish({ segments: [{ prompt: "a", seconds: 10 }, { prompt: "b", seconds: 10 }] });
  await pending;
  assert.equal(state.storyboard, null);
  assert.match($("rewriteStatus").textContent, /已变化/);
});

test("分段任务按阶段启用中止、续跑和本地重试，并显示已完成分段", async () => {
  const { ctx, $, calls, responses } = await studio();
  const job = {
    id: "multi", status: "preparing", segment_index: 1, colab_url: "https://a.invalid",
    segments: [{ prompt: "first", seconds: 9, file: "first clip.mp4" }, { prompt: "second", seconds: 9 }],
  };
  responses["/api/jobs"] = { jobs: [job] };
  const card = () => $("jobList").children[0];
  const actions = () => card().querySelector(".job-actions").children;
  const action = (label) => actions().find((a) => a.textContent === label);
  const address = () => actions().find((a) => a.className === "retry-url");
  const retries = () => calls.filter((c) => c.url === "/api/jobs/multi/retry");
  await ctx.loadJobs();
  assert.ok(action("中止任务"));
  assert.equal(action("删除"), undefined);
  assert.match(card().markup, /first%20clip.mp4/);
  action("查看分镜").onclick();
  assert.match($("promptModalBody").textContent, /第 2 段.*\nsecond/);
  job.status = "submitting";
  await ctx.loadJobs();
  assert.equal(action("中止任务"), undefined);
  assert.equal(action("删除"), undefined);
  Object.assign(job, { status: "cancelled", retry_stage: "generate", submission_uncertain: true });
  await ctx.loadJobs();
  let message;
  ctx.confirm = (msg) => { message = msg; return false; };
  await action("删除").onclick();
  assert.match(message, /未被其他版本使用的分段.*其他版本仍使用的分段会保留/);
  await action("继续生成").onclick();
  assert.match(message, /重复生成/);
  assert.equal(retries().length, 0);
  ctx.confirm = () => true;
  await action("继续生成").onclick();
  assert.deepEqual(retries()[0].body, {});
  address().value = "https://b.invalid";
  await action("继续生成").onclick();
  assert.deepEqual(retries()[1].body, { colab_url: "https://b.invalid" });
  Object.assign(job, { status: "error", retry_stage: "join" });
  await ctx.loadJobs();
  assert.equal(address(), undefined);
  await action("重试拼接").onclick();
  assert.deepEqual(retries()[2].body, {});
  Object.assign(job, { status: "running", sync_error: "offline" });
  await ctx.loadJobs();
  address().value = "a.invalid/";
  await action("换地址继续生成").onclick();
  assert.equal(retries().length, 3);
  address().value = "https://c.invalid";
  ctx.confirm = (msg) => { message = msg; return true; };
  await action("换地址继续生成").onclick();
  assert.match(message, /可能仍在运行/);
  assert.deepEqual(retries()[3].body, { colab_url: "https://c.invalid" });
});

test("手动分镜可只填分段，保持帧数精度且不调用外部模型", async () => {
  const { ctx, $, calls, responses, state, setUrl } = await studio();
  setUrl("https://worker.invalid");
  ctx.setMode("text");
  assert.equal($("btnManualStoryboard").classList.hidden, true);
  enableSegments(ctx, $, 150);
  assert.equal($("btnManualStoryboard").classList.hidden, false);
  $("btnManualStoryboard").onclick();
  assert.deepEqual(Array.from(state.storyboard.segments, (s) => s.seconds * 24),
    [328, 328, 328, 327, 327, 327, 327, 327, 327, 327, 327]);
  const prompts = $("storyboardList").children.map((label, i) => {
    const input = label.children[0];
    input.value = "shot " + i;
    input.oninput();
    return input.value;
  });
  $("btnManualStoryboard").onclick(); // Reject replacing the edited storyboard.
  await ctx.doRewrite();
  responses["/api/generate/video"] = { job: {} };
  await ctx.doGenerate();
  assert.equal(calls[0].url, "/api/generate/video");
  assert.deepEqual(calls[0].body.segment_prompts, prompts);
  assert.equal(calls[0].body.prompt, "");
  assert.equal(calls.some((c) => c.url === "/api/rewrite"), false);
});

test("手动分镜按原描述的首次引用顺序编号，并保留原始素材标签", async () => {
  const { ctx, $, calls, responses, state, setUrl } = await studio();
  setUrl("https://worker.invalid");
  enableSegments(ctx, $, 16);
  state.tray = ["a", "b", "v", "s"].map((id) => ({ id }));
  state.assets = state.tray.map(({id}, i) => ({id, kind: ["image", "image", "video", "audio"][i]}));
  const original = "@图片2 @音频1 @图片1 @Image2 @视频1";
  $("promptInput").value = original;
  $("btnManualStoryboard").onclick();
  assert.equal(state.storyboard.segments[0].prompt, "<Picture 1> <Audio 1> <Picture 2> <Picture 1> <Video 1>");
  $("btnClearStoryboard").onclick();
  $("finalPromptInput").value = "Make @图片1 wave";
  $("btnManualStoryboard").onclick();
  assert.equal(state.storyboard.segments[0].prompt, "Make <Picture 2> wave");
  const input = $("storyboardList").children[1].children[0];
  input.value = "@图片2";
  input.oninput();
  await ctx.doGenerate();
  assert.equal(calls.length, 0);
  input.value = "Follow <Picture 1>";
  input.oninput();
  responses["/api/generate/video"] = { job: {} };
  await ctx.doGenerate();
  assert.equal(calls[0].body.prompt, original);
  assert.deepEqual(calls[0].body.segment_prompts, ["Make <Picture 2> wave", "Follow <Picture 1>"]);
});

test("重试单段重拍提示保留范围、首帧上传和目标地址，取消不请求 GPU", async () => {
  const {ctx, $, calls, responses} = await studio();
  const job = {id: "one", status: "error", segment_index: 1, colab_url: "https://worker.invalid",
    retry_stage: "generate", retake_only: true, match_next: true, segments: [{}, {}, {}]};
  responses["/api/jobs"] = {jobs: [job]};
  await ctx.loadJobs();
  const actions = $("jobList").children[0].querySelector(".job-actions").children;
  let message;
  ctx.confirm = value => { message = value; return false; };
  await actions.find(a => a.textContent === "继续生成").onclick();
  assert.match(message, /只重拍第 2 段.*上传下一段的首帧/);
  assert.match(message, /worker.invalid/);
  assert.equal(ctx.automaticRemaining(job), 0);
  assert.equal(calls.some(c => c.url.includes("/retry")), false);
});

test("短片可在原地址明确重拍，普通重试下载不提交地址", async () => {
  const { ctx, $, calls, responses } = await studio();
  const job = { id: "short", colab_url: "https://old.invalid", status: "error", retry_stage: "download",
    invalid_video: true, segment_index: 1, segments: [{file: "one.mp4"}, {}], remote_output: {filename: "two.mp4"} };
  responses["/api/jobs"] = { jobs: [job] };
  await ctx.loadJobs();
  const actions = $("jobList").children[0].querySelector(".job-actions").children;
  const generate = actions.find((a) => a.textContent === "重新生成本段");
  const retries = () => calls.filter((c) => c.url === "/api/jobs/short/retry");
  ctx.confirm = (text) => { assert.match(text, /先重试下载/); return false; };
  await generate.onclick();
  assert.equal(retries().length, 0);
  await actions.find((a) => a.textContent === "重试下载").onclick();
  assert.deepEqual(retries()[0].body, {});
  ctx.confirm = () => true;
  await generate.onclick();
  assert.equal(retries()[1].body.colab_url, job.colab_url);
});

test("中间段可在原地址重试下载并继续，也可确认换地址重新生成本段", async () => {
  const { ctx, $, calls, responses } = await studio();
  const job = {
    id: "multi", status: "error", retry_stage: "download", colab_url: "https://old.invalid",
    segments: [{}, {}, {}], segment_index: 1,
  };
  responses["/api/jobs"] = { jobs: [job] };
  await ctx.loadJobs();
  const actions = $("jobList").children[0].querySelector(".job-actions").children;
  const retry = actions.find((a) => a.textContent === "重试下载");
  const regenerate = actions.find((a) => a.textContent === "换地址重新生成本段");
  const input = actions.find((a) => a.className === "retry-url");
  const retries = () => calls.filter((c) => c.url === "/api/jobs/multi/retry");
  let message;
  ctx.confirm = (text) => { message = text; return false; };
  await retry.onclick();
  assert.match(message, /自动生成后续 1 段/);
  input.value = "https://old.invalid";
  await regenerate.onclick();
  assert.ok(input.focused);
  input.value = "https://new.invalid";
  await regenerate.onclick();
  assert.match(message, /重新生成当前段/);
  assert.equal(retries().length, 0);
  ctx.confirm = () => true;
  await retry.onclick();
  assert.deepEqual(retries()[0].body, {});
  await regenerate.onclick();
  assert.deepEqual(retries()[1].body, { colab_url: "https://new.invalid" });
});

test("算力端检测发现续写节点不兼容时不启动第一段", async () => {
  const { ctx, $, calls, state, setUrl } = await studio();
  setUrl("https://worker.invalid");
  enableSegments(ctx, $, 16);
  $("promptInput").value = "海上日出";
  state.colabInfo = { capabilities: { motion_context: false, missing: { motion_context: ["MiniMaxH3MotionContextTrim"] } } };
  await ctx.doGenerate();
  assert.equal(calls.length, 0);
  assert.match($("toasts").children.at(-1).textContent, /MiniMaxH3MotionContextTrim/);
  setUrl("https://new-worker.invalid");
  assert.equal(state.colabInfo, null);
});

function chooseImageEngine($, engine) {
  $("imgEngineInput").value = engine;
  $("imgEngineInput").onchange();
}

test("MiniMax H3 Image 保持默认。SDXL 与 SD 1.5 不依赖连接检测，三种改写草稿独立", async () => {
  const { ctx, $, calls, responses, setUrl } = await studio();
  ctx.setMode("image");
  setUrl("https://worker.invalid");
  $("promptInput").value = "雨夜";
  responses["/api/rewrite"] = { prompt: "H3-Image prompt" };
  await ctx.doRewrite();
  assert.equal(calls[0].body.engine, "h3_image");
  assert.equal(calls[0].body.image_size, "1.3K");
  chooseImageEngine($, "sdxl");
  assert.equal($("finalPromptInput").value, "");
  assert.equal($("imgSizeParam").classList.hidden, true);
  assert.equal($("sdDenoiseParam").classList.hidden, true);
  assert.equal($("sdNegativeField").classList.hidden, false);
  responses["/api/rewrite"] = { prompt: "cinematic rainy night" };
  await ctx.doRewrite();
  assert.equal(calls[1].body.engine, "sdxl");
  $("sdNegativeInput").value = "watermark";
  responses["/api/generate/image"] = { job: { engine: "sdxl" } };
  await ctx.doGenerate();
  assert.deepEqual(calls[2].body, {
    mode: "image", engine: "sdxl", checkpoint: "sd_xl_base_1.0.safetensors",
    prompt: "雨夜", final_prompt: "cinematic rainy night", negative_prompt: "watermark",
    aspect: "auto", steps: 25, cfg: 7, seed: -1, tray: [], colab_url: "https://worker.invalid",
  });
  chooseImageEngine($, "sd15");
  assert.equal($("finalPromptInput").value, "");
  assert.equal(ctx.collectRequestPayload().checkpoint, "v1-5-pruned-emaonly.safetensors");
  chooseImageEngine($, "h3_image");
  assert.equal($("finalPromptInput").value, "H3-Image prompt");
  assert.equal(ctx.collectRequestPayload().negative_prompt, undefined);
  chooseImageEngine($, "sdxl");
  assert.equal($("finalPromptInput").value, "cinematic rainy night");
});

test("SD 单图模式保留已有引用，多图时阻止生成与改写，校验步数、CFG 和降噪强度", async () => {
  const { ctx, $, state, calls, responses, setUrl } = await studio();
  setUrl("https://worker.invalid");
  state.assets = [{ id: "a", kind: "image" }, { id: "b", kind: "image" }];
  state.tray = [{ id: "a" }, { id: "b" }];
  ctx.setMode("image");
  chooseImageEngine($, "sd15");
  assert.equal($("sdTrayWarning").classList.hidden, false);
  await ctx.doGenerate();
  await ctx.doRewrite();
  assert.equal(calls.length, 0);
  assert.equal(state.tray.length, 2);
  state.tray.pop();
  ctx.renderTray();
  assert.equal($("sdDenoiseParam").classList.hidden, false);
  ctx.onAssetClick(state.assets[1]);
  assert.equal(state.tray.length, 1);
  for (const [id, val] of [["sdDenoiseInput", "0"], ["sdStepsInput", "101"], ["sdCfgInput", ""]]) {
    const old = $(id).value;
    $(id).value = val;
    await ctx.doGenerate();
    $(id).value = old;
  }
  assert.equal(calls.length, 0);
  $("sdCfgInput").value = "0";
  $("sdStepsInput").value = "100";
  $("imgSeedInput").value = "0";
  $("promptInput").value = "rain";
  responses["/api/generate/image"] = { job: {} };
  await ctx.doGenerate();
  assert.deepEqual(calls[0].body.tray, [{ id: "a" }]);
  assert.equal(calls[0].body.denoise, 0.7);
  assert.equal(calls[0].body.cfg, 0);
  assert.equal(calls[0].body.seed, 0);
  assert.equal(calls[0].body.steps, 100);
});

test("检测可选择子目录自定义模型，过滤异系列默认文件，换地址后清除旧列表", async () => {
  const { ctx, $, calls, responses, setUrl } = await studio();
  setUrl("https://worker.invalid");
  ctx.setMode("image");
  chooseImageEngine($, "sdxl");
  const file = "My Models/XL <custom>.safetensors";
  responses["/api/colab/check"] = {
    capabilities: { sd_image: true, sdxl: false, sd15: true, sd_checkpoints: [file, "v1-5-pruned-emaonly.safetensors"] },
  };
  await ctx.checkColab();
  const select = $("sdCheckpointInput");
  assert.equal(select.children.length, 2);
  assert.equal(select.children[1].textContent, file);
  await ctx.doGenerate();
  assert.equal(calls.length, 1);
  select.value = file;
  $("promptInput").value = "test";
  responses["/api/generate/image"] = { job: {} };
  await ctx.doGenerate();
  assert.equal(calls[1].body.checkpoint, file);
  setUrl("https://other.invalid");
  assert.equal(select.children.length, 1);
  assert.equal(ctx.collectRequestPayload().checkpoint, "sd_xl_base_1.0.safetensors");
});

test("SD 成品展示参数，设为视频首帧先确认替换，保留原尾帧", async () => {
  const { ctx, $, state, calls, responses } = await studio();
  ctx.setMode("image");
  chooseImageEngine($, "sd15");
  state.firstId = "original";
  state.lastId = "last";
  state.assets = [{ id: "original", kind: "image" }, { id: "last", kind: "image" }];
  const job = {
    id: "img", status: "done", mode: "image", engine: "sd15", task: "I2I", local_file: "img.png",
    width: 512, height: 512, seed: 1234, checkpoint: "SD15/<custom>.safetensors", cfg: 7,
    steps: 25, denoise: 0.42, negative_prompt: "watermark", final_prompt: "night street",
  };
  responses["/api/jobs"] = { jobs: [job] };
  responses["/api/jobs/img/to-library"] = { asset: { id: "new", kind: "image", name: "frame.png" } };
  await ctx.loadJobs();
  const card = $("jobList").children[0];
  assert.match(card.markup, /SD 1.5/);
  assert.match(card.markup, /&lt;custom&gt;/);
  const action = (label) => card.querySelector(".job-actions").children.find((a) => a.textContent === label);
  action("提示词与参数").onclick();
  assert.match($("promptJobParams").textContent, /CFG 7.*降噪 0.42/);
  assert.match($("promptJobParams").textContent, /watermark/);
  assert.equal($("promptModalBody").textContent, "night street");
  await action("用作视频首帧").onclick();
  assert.equal(state.firstId, "original");
  assert.equal(calls.length, 1);
  ctx.confirm = () => true;
  await action("用作视频首帧").onclick();
  assert.equal(state.mode, "frames");
  assert.equal(state.firstId, "new");
  assert.equal(state.lastId, "last");
  assert.equal($("aspectInput").value, "auto");
  assert.equal(state.assets.length, 3);
  assert.equal(calls[1].url, "/api/jobs/img/to-library");
  assert.equal(calls.length, 2);
});

test("一键设置视频首帧时保留用户手动选择的画幅", async () => {
  const { ctx, $, responses } = await studio();
  $("aspectInput").value = "4:3";
  $("aspectInput").onchange();
  ctx.setMode("image");
  responses["/api/jobs/sd/to-library"] = { asset: { id: "source", kind: "image", name: "sdxl.png" } };
  await ctx.addOutput({ id: "sd" }, new Element(), true);
  assert.equal(ctx.collectRequestPayload().first_id, "source");
  assert.equal(ctx.collectRequestPayload().aspect, "4:3");
});

test("SD 人物成品进入参考生视频，不沿用生图底图、描述、改写或已有首尾帧", async () => {
  const { ctx, $, calls, responses, state, setUrl } = await studio();
  setUrl("https://gpu.invalid");
  state.firstId = "first";
  state.lastId = "last";
  ctx.setMode("image");
  chooseImageEngine($, "sdxl");
  state.assets = [{ id: "base", kind: "image" }];
  ctx.onAssetClick(state.assets[0]);
  $("promptInput").value = "人物肖像";
  $("finalPromptInput").value = "portrait";
  const job = { id: "sd", status: "done", mode: "image", engine: "sdxl", task: "I2I", local_file: "p.png" };
  const asset = { id: "hero", kind: "image", name: "portrait", thumb: "p.jpg" };
  responses["/api/jobs"] = { jobs: [job] };
  responses["/api/jobs/sd/to-library"] = { asset };
  await ctx.loadJobs();
  const actions = $("jobList").children[0].querySelector(".job-actions").children;
  await actions.find((button) => button.textContent === "用作人物参考").onclick();
  assert.deepEqual(calls[1].body, { character: true });
  assert.equal(calls.length, 2);
  assert.equal(state.mode, "ref");
  assert.equal(state.characterId, "hero");
  assert.equal($("characterThumb").src, "/media/thumbs/p.jpg");
  assert.equal($("characterReference").classList.hidden, false);
  assert.equal($("promptInput").value, "");
  assert.equal($("finalPromptInput").value, "");
  ctx.onAssetClick(asset);
  $("promptInput").value = "走进花房";
  responses["/api/generate/video"] = { job: { task: "Ref2VA" } };
  await ctx.doGenerate();
  const video = calls[2];
  assert.equal(video.url, "/api/generate/video");
  assert.equal(video.body.colab_url, "https://gpu.invalid");
  assert.equal(video.body.character_id, "hero");
  assert.deepEqual(video.body.tray, [{ id: "hero" }]);
  assert.equal(video.body.first_id, null);
  assert.equal(video.body.last_id, null);
  assert.equal(video.body.prompt, "走进花房");
  ctx.setMode("frames");
  assert.equal(ctx.collectRequestPayload().character_id, undefined);
  assert.equal(ctx.collectRequestPayload().first_id, "first");
  assert.equal(ctx.collectRequestPayload().last_id, "last");
  ctx.setMode("image");
  assert.equal($("characterReference").classList.hidden, true);
  const image = ctx.collectRequestPayload();
  assert.equal(image.prompt, "人物肖像");
  assert.equal(image.final_prompt, "portrait");
  assert.equal(image.character_id, undefined);
  assert.equal(image.tray[0].id, "base");
  $("btnClearTray").onclick();
  ctx.setMode("ref");
  assert.equal(ctx.collectRequestPayload().character_id, "hero");
  assert.equal($("promptInput").value, "走进花房");
});

test("素材库可设为人物，其他图从 2 开始，替换人物时分镜过期，移除不丢失描述", async () => {
  const { ctx, $, calls, state, setUrl } = await studio();
  setUrl("https://gpu.invalid");
  state.assets = ["hero", "cafe", "friend"].map((id) => ({ id, kind: "image", thumb: id + ".jpg" }));
  ctx.renderAssets();
  const select = (i) => $("assetList").children[i].children[0].onclick({ stopPropagation() {} });
  ctx.onAssetClick(state.assets[0]);
  select(0);
  ctx.onAssetClick(state.assets[1]);
  assert.equal($("trayItems").children.length, 1);
  assert.match($("trayItems").children[0].markup, /@图片2/);
  $("promptInput").value = "走进 @图片2";
  enableSegments(ctx, $, 20);
  $("btnManualStoryboard").onclick();
  assert.equal(state.storyboard.segments[0].prompt, "走进 <Picture 2>");
  assert.equal(ctx.manualPrompt("@图片2", "@图片1 微笑"), "<Picture 1> 微笑");
  assert.equal($("storyboardWarning").classList.hidden, true);
  select(2);
  assert.equal(state.characterId, "hero"); // cancelled
  ctx.confirm = () => true;
  select(2);
  assert.equal(state.characterId, "friend");
  assert.equal($("storyboardWarning").classList.hidden, false);
  await ctx.doGenerate();
  assert.equal(calls.length, 0);
  $("btnRemoveCharacter").onclick();
  assert.equal(ctx.collectRequestPayload().character_id, undefined);
  assert.equal($("promptInput").value, "走进 @图片1"); // Same scene, moved from slot 2 to slot 1.
  assert.equal($("characterReference").classList.hidden, true);
  assert.match($("trayItems").children[0].markup, /@图片1/);
  select(0);
  $("btnClearTray").onclick();
  assert.equal(state.characterId, null);
  assert.equal(state.tray.length, 0);
});

test("人物入库期间继续编辑时保留当前草稿，切换人物后旧改写不覆盖输入", async () => {
  const { ctx, $, responses, state } = await studio();
  ctx.setMode("image");
  let complete;
  responses["/api/jobs/late/to-library"] = new Promise((resolve) => { complete = resolve; });
  const pending = ctx.useCharacterOutput({ id: "late" }, new Element());
  $("promptInput").value = "新描述";
  complete({ asset: { id: "hero", kind: "image" } });
  await pending;
  assert.equal(state.mode, "image");
  assert.equal(state.characterId, null);
  assert.equal(state.assets.length, 1);
  ctx.selectCharacter(state.assets[0]);
  $("promptInput").value = "向观众挥手";
  responses["/api/rewrite"] = new Promise((resolve) => { complete = resolve; });
  const rewrite = ctx.doRewrite();
  $("btnRemoveCharacter").onclick();
  ctx.onAssetClick(state.assets[0]);
  complete({ prompt: "outdated description" });
  await rewrite;
  assert.equal($("finalPromptInput").value, "");
  assert.match($("rewriteStatus").textContent, /创作内容已变化/);
});

test("参考生视频的 SD 人物入口采用可用模型，创建人物后恢复原有视频描述", async () => {
  for (const [caps, expected] of [[null, "sdxl"], [{ sdxl: false, sd15: true }, "sd15"]]) {
    const { $, ctx, calls, state, responses } = await studio();
    state.colabInfo = { capabilities: caps };
    $("promptInput").value = "主角转身";
    $("btnCreateCharacter").onclick();
    assert.equal($("characterStart").classList.hidden, true);
    assert.equal(ctx.collectRequestPayload().engine, expected);
    assert.equal($("promptInput").value, "");
    assert.equal(calls.length, 0);
    $("promptInput").value = "a studio portrait";
    const portrait = { id: "subject", name: "actor", kind: "image", thumb: "sample.jpg" };
    responses["/api/jobs/done/to-library"] = { asset: portrait };
    await ctx.useCharacterOutput({ id: "done" }, new Element());
    assert.equal($("promptInput").value, "主角转身");
    assert.equal(ctx.collectRequestPayload().character_id, portrait.id);
    assert.equal($("characterStart").classList.hidden, true);
    $("btnRemoveCharacter").onclick();
    assert.equal($("characterStart").classList.hidden, false);
  }
});

test("人物图换位时主描述按图片 ID 保持相同场景和角色，不改视频音频编号", async () => {
  const { ctx, $, state } = await studio();
  state.assets = ["scene", "person", "sky"].map((id) => ({id, kind: "image"}));
  state.tray = state.assets.map(({ id }) => ({ id }));
  $("promptInput").value = "@圖片2 走进 @Image 1，@图片3 @视频1 @音频1";
  ctx.setMode("image");
  $("promptInput").value = "portrait";
  ctx.selectCharacter(state.assets[1]);
  assert.equal($("promptInput").value, "@圖片1 走进 @Image 2，@图片3 @视频1 @音频1");
  assert.deepEqual(Array.from(ctx.collectRequestPayload().tray, (x) => x.id), ["person", "scene", "sky"]);
  $("btnRemoveCharacter").onclick();
  assert.equal($("promptInput").value, "主角 走进 @Image 1，@图片2 @视频1 @音频1");
  ctx.setMode("image");
  assert.equal($("promptInput").value, "portrait");
});

test("批量 SD 一次提交，实时对比，选择已完成候选图后不自动提交视频", async () => {
  const { ctx, $, responses, calls, state, setUrl } = await studio();
  setUrl("https://worker.invalid");
  $("btnCreateCharacter").onclick();
  $("promptInput").value = "florist";
  $("sdCountInput").value = "3";
  $("sdCountInput").onchange();
  assert.match($("btnGenerate").textContent, /3 张/);
  assert.equal($("sdCountHint").classList.hidden, false);
  const jobs = [3, 2, 1].map((i) => ({
    id: "img" + i, mode: "image", engine: "sdxl", status: "queued", task: "T2I",
    seed: 4 + i, batch_id: "set", batch_index: i, batch_count: 3,
  }));
  responses["/api/generate/image"] = { job: jobs[2], jobs };
  responses["/api/jobs"] = { jobs };
  await ctx.doGenerate();
  assert.equal(calls[0].body.count, 3);
  assert.equal($("sdCountInput").value, "1");
  assert.equal(ctx.collectRequestPayload().count, undefined);
  const action = $("jobList").children[0].querySelector(".job-actions").children.find((b) => b.textContent === "对比本组");
  action.onclick();
  assert.equal($("batchDialog").open, true);
  assert.equal($("batchCandidates").children.length, 3);
  assert.match($("batchCandidates").children[0].markup, /排队中/);
  Object.assign(jobs[1], { status: "done", local_file: "p 2.png" });
  await ctx.loadJobs();
  assert.match($("batchTitle").textContent, /1\/3/);
  const chosen = $("batchCandidates").children[1];
  assert.match(chosen.markup, /p%202.png/);
  responses["/api/jobs/img2/to-library"] = { asset: { id: "chosen", kind: "image", thumb: "p2.jpg" } };
  await chosen.querySelector("button").onclick();
  assert.equal($("batchDialog").open, false);
  assert.equal(state.mode, "ref");
  assert.equal(state.characterId, "chosen");
  assert.deepEqual(calls.filter((c) => c.method === "POST").map((c) => c.url),
    ["/api/generate/image", "/api/jobs/img2/to-library"]);
});

test("部分候选提交失败时有持续提示，不自动重试，非 SD 引擎不传数量", async () => {
  const { ctx, $, responses, calls, setUrl } = await studio();
  setUrl("https://worker.invalid");
  $("btnCreateCharacter").onclick();
  $("promptInput").value = "portrait";
  $("sdCountInput").value = "4";
  chooseImageEngine($, "h3_image");
  assert.equal(ctx.collectRequestPayload().count, undefined);
  assert.equal($("sdCountParam").classList.hidden, true);
  chooseImageEngine($, "sd15");
  const job = { id: "img", mode: "image", engine: "sd15", status: "queued", batch_id: "b", batch_index: 1, batch_count: 4 };
  responses["/api/generate/image"] = { job, jobs: [job], batch_error: "已确认提交 1/4 张。请核对队列。" };
  responses["/api/jobs"] = { jobs: [job] };
  await ctx.doGenerate();
  assert.equal(calls.filter((c) => c.method === "POST").length, 1);
  assert.equal($("sdBatchNotice").classList.hidden, false);
  assert.match($("sdBatchNotice").textContent, /1\/4/);
  ctx.showBatch(job);
  assert.match($("batchCandidates").children[3].markup, /暂无任务记录/);
});

test("人物档案可以命名、筛选、沿用、移除。修改外观使旧分镜失效，名称仅留在本地", async () => {
  const { ctx, $, responses, calls, state } = await studio();
  const hero = { id: "person", kind: "image", name: "hero.png", thumb: "hero.jpg" };
  state.assets = [hero, { id: "scene", kind: "image", name: "street.png" }];
  ctx.selectCharacter(hero);
  $("promptInput").value = "走进店里";
  enableSegments(ctx, $, 20);
  $("btnManualStoryboard").onclick();
  $("btnEditCharacter").onclick();
  assert.equal($("profileDialog").open, true);
  const submit = () => $("profileForm").onsubmit({preventDefault() {}});
  $("profileName").value = " ";
  await submit();
  assert.equal(calls.length, 0);
  const profile = { name: "小岚<test>", description: "短发，圆眼镜" };
  $("profileName").value = profile.name;
  $("profileDescription").value = profile.description;
  const path = "/api/assets/person/character";
  responses[path] = { asset: { ...hero, character_profile: profile } };
  await submit();
  assert.deepEqual(calls[0], { url: path, method: "POST", body: profile });
  assert.equal($("profileDialog").open, false);
  assert.equal($("characterTitle").textContent, profile.name);
  assert.equal($("characterDescription").textContent, profile.description);
  assert.equal($("storyboardWarning").classList.hidden, false);
  const payload = ctx.collectRequestPayload();
  assert.equal(payload.expected_character_description, profile.description);
  assert.ok(!JSON.stringify(payload).includes(profile.name));
  state.assetFilter = "character";
  $("btnRemoveCharacter").onclick();
  assert.equal($("assetList").children.length, 1);
  assert.match($("assetList").children[0].markup, /小岚&lt;test&gt;/);
  $("assetList").children[0].onclick();
  assert.equal(state.characterId, "person");
  $("btnRemoveCharacter").onclick();
  state.jobs = [{id:"film", mode:"ref", status:"done", task:"Ref2VA", character_id:"person", character_name:profile.name}];
  ctx.renderJobs();
  const video = $("jobList").children[0];
  assert.match(video.markup, /小岚&lt;test&gt;/);
  video.querySelector(".job-actions").children.find((b) => b.textContent === "沿用人物").onclick();
  assert.equal(state.characterId, "person");
  $("btnEditCharacter").onclick();
  assert.equal($("profileName").value, profile.name);
  responses[path] = {asset: hero};
  ctx.confirm = () => true;
  await $("btnDeleteProfile").onclick();
  assert.equal(calls[1].method, "DELETE");
  assert.equal(state.characterId, "person");
  assert.equal(state.assets.length, 2);
  assert.equal(ctx.collectRequestPayload().expected_character_description, "");
  assert.equal($("assetList").children.length, 0);
});

function workspaceAssets() {
  const image = id => ({ id, kind: "image", name: id + ".png", thumb: id + ".jpg" });
  return [
    {...image("lead"), character_profile: {name: "小岚", description: "短发", views: {left: "side"}, voice_id: "voice"}},
    {...image("guest"), character_profile: {name: "店主", description: "围裙"}},
    {...image("third"), character_profile: {name: "旅人", description: "长发"}},
    image("side"), image("base"), image("cafe"),
    {id: "voice", kind: "audio", name: "对白.wav", file: "voice 1.wav"},
  ];
}

function addCostar($, id) {
  $("costarSelect").value = id;
  $("costarSelect").onchange();
  $("addCostar").onclick();
}

function localProjects(responses) {
  let saved;
  responses["/api/projects"] = ({method, body}) => {
    if (method === "GET") return {projects: saved ? [saved] : []};
    saved = {...body, id: "abc", revision: (body.revision || 0) + 1};
    return {project: saved};
  };
  responses["/api/projects/abc"] = () => ({project: saved});
}

const packageApi = "/api/project-packages/";
const packageAssets = [
  {id: "lead", kind: "image", name: "人物.png", size: 2048, character: "小岚", recipe: true},
  {id: "voice", kind: "audio", name: "对白.wav", size: 1024},
];
const packageVideos = [
  {id: "clip", title: "参考视频 · 15 秒", size: 4096, has_draft: true, has_subtitles: false},
  {id: "post", title: "本地后期 · 15 秒", size: 2048, has_draft: false, has_subtitles: true},
];

function planVideos({body}) {
  const videos = packageVideos.filter(v => body.video_ids.includes(v.id))
    .map(({id, ...video}) => ({...video, has_draft: video.has_draft && body.include_drafts}));
  const draft = videos.some(v => v.has_draft);
  return {name: body.name, stamp: draft ? "with-audio" : "without-audio", available_videos: packageVideos,
    videos, assets: draft ? packageAssets : [packageAssets[0]]};
}

function choosePackage({$, responses}, changes = {}) {
  responses[packageApi + "inspect"] = {ok: true, name: "旅行", ready: true, assets: [], ticket: "preview", ...changes};
  const input = $("packageFile");
  input.value = "旅行.zip";
  input.files = [new Blob(["mock zip"])];
  return input.onchange({target: input});
}

test("项目包使用当前未保存编辑，按预览勾选原文件，下载链接不携带连接信息", async () => {
  const {ctx, $, responses, calls, state, setUrl} = await studio({workspace: true, assets: workspaceAssets()});
  localProjects(responses);
  $("projectName").value = "旅行";
  await $("saveProject").onclick();
  calls.length = 0;
  setUrl("https://private.invalid");
  $("workerToken").value = "worker-secret";
  $("setGeminiKey").value = "model-secret";
  $("projectName").value = "旅行/新版";
  ctx.selectCharacter(state.assets[0]);
  $("promptInput").value = "未保存的夜景";
  responses[packageApi + "plan"] = {name: "旅行/新版", stamp: "reviewed", assets: packageAssets};
  responses[packageApi + "export"] = {ticket: "download-once", size: 4096};
  const links = [];
  ctx.document.body = new Element();
  const create = ctx.document.createElement;
  ctx.document.createElement = tag => {
    const item = create(tag);
    if (tag === "a") item.onclick = () => links.push([item.href, item.download, item.parent === ctx.document.body]);
    return item;
  };
  await $("packageExport").onclick();
  const planned = calls[0].body;
  assert.equal(planned.name, "旅行/新版");
  assert.equal(planned.project_id, "abc");
  assert.equal("id" in planned || "revision" in planned, false);
  assert.deepEqual(planned.video_ids, []);
  assert.equal(planned.include_drafts, true);
  assert.match($("packageVideoHint").textContent, /暂无已完成/);
  assert.equal(planned.draft.media.video.prompt, "未保存的夜景");
  assert.equal(planned.draft.characterId, "lead");
  assert.doesNotMatch(JSON.stringify(planned), /private\.invalid|worker-secret|model-secret/);
  assert.equal($("packageAll").checked, true);
  assert.match($("packageCount").textContent, /2 \/ 2.*3\.0 KiB/);
  const [lead, voice] = $("packageItems").children;
  assert.match(lead.children[1].children[1].textContent, /人物 小岚.*SD 配方/);
  $("packageAll").checked = false;
  $("packageAll").onchange();
  assert.equal(voice.children[0].checked, false);
  lead.children[0].checked = true;
  lead.children[0].onchange();
  assert.equal($("packageAll").indeterminate, true);
  assert.match($("packageCount").textContent, /1 \/ 2.*2\.0 KiB/);
  assert.match($("packageNote").textContent, /未勾选/);
  $("promptInput").value = "预览后变化";
  await $("packageAction").onclick();
  assert.deepEqual(calls.map(call => call.url), [packageApi + "plan", packageApi + "export"]);
  assert.deepEqual(calls[1].body, {...planned, stamp: "reviewed", include: ["lead"]});
  assert.deepEqual(links, [[packageApi + "download/download-once", "旅行_新版.zip", true]]);
  assert.equal(ctx.document.body.children.length, 0);
  assert.equal($("promptInput").value, "预览后变化");
  assert.equal(state.projectId, "abc");
});

test("项目包成片默认留在本机，勾选后逐次核对并按后期草稿补入音频", async () => {
  const {ctx, $, calls, responses} = await studio({workspace: true});
  localProjects(responses);
  $("projectName").value = "旅拍";
  await $("saveProject").onclick();
  calls.length = 0;
  responses[packageApi + "plan"] = planVideos;
  responses[packageApi + "export"] = {ticket: "download-once", size: 4096};
  ctx.document.body = new Element();
  await $("packageExport").onclick();
  const [clip, post] = $("packageVideoItems").children.map(row => row.children[0]);
  assert.equal(clip.checked || post.checked, false);
  assert.equal($("packageDraftsRow").classList.contains("hidden"), true);
  assert.match($("packageVideoCount").textContent, /0 \/ 2/);
  assert.match($("packageVideoItems").children[1].children[1].children[1].textContent, /成片字幕/);
  $("packageAll").checked = false;
  $("packageAll").onchange();
  clip.checked = true;
  await clip.onchange();
  assert.deepEqual(calls.at(-1).body.video_ids, ["clip"]);
  assert.equal($("packageDraftsRow").classList.contains("hidden"), false);
  assert.equal($("packageIncludeDrafts").checked, true);
  assert.equal($("packageItems").children.length, 2);
  assert.equal($("packageItems").children[0].children[0].checked, false);
  const audio = $("packageItems").children[1].children[0];
  assert.equal(audio.checked, true);
  assert.match($("packageTotal").textContent, /5\.0 KiB/);
  audio.checked = false;
  audio.onchange();
  $("packageIncludeDrafts").checked = false;
  await $("packageIncludeDrafts").onchange();
  assert.equal(calls.at(-1).body.include_drafts, false);
  assert.equal($("packageItems").children.length, 1);
  assert.match($("packageTotal").textContent, /4\.0 KiB/);
  post.checked = true;
  await post.onchange();
  assert.deepEqual(calls.at(-1).body.video_ids, ["clip", "post"]);
  $("packageIncludeDrafts").checked = true;
  await $("packageIncludeDrafts").onchange();
  assert.equal($("packageItems").children[1].children[0].checked, false);
  assert.equal($("packageVideoItems").children[0].children[0], clip);
  assert.match($("packageTotal").textContent, /6\.0 KiB/);
  const checked = calls.at(-1).body;
  await $("packageAction").onclick();
  assert.deepEqual(calls.at(-1).body, {...checked, stamp: "with-audio", include: []});
  $("packageClose").onclick();
  await $("packageExport").onclick();
  assert.deepEqual(calls.at(-1).body.video_ids, []);
  assert.equal($("packageTotal").textContent, "");
});

test("导出成片仅按需预览当前项目的一个本地视频，切换或关闭释放播放器且不勾选", async () => {
  const page = await studio({workspace: true});
  const {$, calls, responses, state} = page;
  localProjects(responses);
  $("projectName").value = "旅拍";
  await $("saveProject").onclick();
  state.jobs = [
    {id: "clip", project_id: "other", status: "done", local_file: "another.mp4"},
    {id: "clip", project_id: "abc", status: "done", local_file: "成片 1.mp4"},
    {id: "post", project_id: "abc", status: "done", local_file: "成片 2.mp4"},
  ];
  responses[packageApi + "plan"] = planVideos;
  calls.length = 0;
  await $("packageExport").onclick();
  const player = $("packagePlayer");
  let releases = 0;
  player.load = () => { releases++; };
  assert.equal(player.src, undefined);
  const [clip, post] = $("packageVideoItems").children.map(row => row.children);
  assert.equal(clip[1].textContent, "预览");
  clip[1].click();
  assert.equal(player.src, "/media/outputs/" + encodeURIComponent("成片 1.mp4"));
  assert.equal(player.classList.contains("hidden"), false);
  assert.equal(!!player.playing, false);
  player.play();
  post[1].click();
  assert.equal(releases, 1);
  assert.equal(clip[1].textContent, "预览");
  assert.equal(post[1].textContent, "收起");
  assert.equal(player.playing, false);
  assert.equal(player.src, "/media/outputs/" + encodeURIComponent("成片 2.mp4"));
  player.onerror();
  assert.match($("packagePlayerError").textContent, /无法预览/);
  post[1].click();
  assert.equal(releases, 2);
  assert.equal(player.src, undefined);
  assert.equal($("packagePlayerError").textContent, "");
  clip[1].click();
  assert.equal(clip[0].children[0].checked || post[0].children[0].checked, false);
  assert.equal(calls.length, 1);
  $("packageClose").onclick();
  assert.equal(releases, 3);
  assert.equal(player.src, undefined);
  assert.equal(player.classList.contains("hidden"), true);
  state.jobs[1].local_file = "https://example.invalid/out.mp4";
  state.jobs[2].project_id = "other";
  await $("packageExport").onclick();
  assert.ok($("packageVideoItems").children.every(row => row.tagName === "label"));
  $("packageClose").onclick();
  await choosePackage(page, {videos: packageVideos});
  assert.ok($("packageVideoItems").children.every(row => row.children.length === 1));
  assert.equal(player.src, undefined);
});

test("后期音频缺失时禁止沿用旧清单，可取消草稿或取消成片后继续打包", async () => {
  const {$, calls, responses} = await studio({workspace: true});
  localProjects(responses);
  $("projectName").value = "旅拍";
  await $("saveProject").onclick();
  calls.length = 0;
  responses[packageApi + "plan"] = call => call.body.video_ids.length && call.body.include_drafts ?
    {ok: false, error: "配音素材已移除"} : planVideos(call);
  await $("packageExport").onclick();
  const clip = $("packageVideoItems").children[0].children[0];
  clip.checked = true;
  const pending = clip.onchange();
  assert.equal(clip.disabled, true);
  assert.equal($("packageIncludeDrafts").disabled, true);
  await clip.onchange();
  await pending;
  assert.match($("packageStatus").textContent, /配音素材已移除/);
  assert.equal($("packageAction").classList.contains("hidden"), true);
  await $("packageAction").onclick();
  assert.equal(calls.length, 2);
  assert.equal(clip.disabled, false);
  assert.equal($("packageIncludeDrafts").disabled, false);
  $("packageIncludeDrafts").checked = false;
  await $("packageIncludeDrafts").onchange();
  assert.equal($("packageAction").classList.contains("hidden"), false);
  assert.deepEqual(calls.at(-1).body.video_ids, ["clip"]);
  $("packageIncludeDrafts").checked = true;
  await $("packageIncludeDrafts").onchange();
  clip.checked = false;
  await clip.onchange();
  assert.deepEqual(calls.at(-1).body.video_ids, []);
  assert.equal($("packageAction").classList.contains("hidden"), false);
  assert.equal($("packageStatus").textContent, "");
});

test("省略 SD 配方会重新核对清单，切换期间保留用户取消勾选的原件", async () => {
  const {ctx, $, calls, responses} = await studio({workspace: true, assets: workspaceAssets()});
  ctx.document.body = new Element();
  const full = {name: "旅拍", stamp: "full", assets: packageAssets};
  responses[packageApi + "plan"] = full;
  responses[packageApi + "export"] = {ticket: "download-once", size: 4096};
  await $("packageExport").onclick();
  assert.equal($("packageRecipeRow").classList.contains("hidden"), false);
  const option = $("packageItems").children[0].children[0];
  option.checked = false;
  option.onchange();
  responses[packageApi + "plan"] = {...full, stamp: "light", assets: [{...packageAssets[0], recipe: false}]};
  $("packageOmitRecipes").checked = true;
  await $("packageOmitRecipes").onchange();
  assert.equal(calls[1].body.omit_sd_recipes, true);
  assert.equal($("packageItems").children.length, 1);
  assert.equal($("packageItems").children[0].children[0].checked, false);
  assert.match($("packageInfo").textContent, /已省略素材配方/);
  await $("packageAction").onclick();
  assert.deepEqual(calls[2].body, {...calls[1].body, stamp: "light", include: []});
});

test("未命名纯文字草稿可预览导出，导入预览缺原件时隐藏操作并清除上次选择", async () => {
  const page = await studio({workspace: true});
  const {$, calls, responses} = page;
  responses[packageApi + "plan"] = {name: "未命名项目", stamp: "text", assets: []};
  await $("packageExport").onclick();
  assert.equal(calls[0].body.name, "未命名项目");
  assert.equal("project_id" in calls[0].body, false);
  assert.match($("packageVideoHint").textContent, /保存项目后/);
  assert.match($("packageVideoHint").textContent, /另存项目/);
  assert.equal($("packageVideoItems").children.length, 0);
  assert.equal($("projectName").value, "");
  assert.equal($("packageSelectRow").classList.contains("hidden"), true);
  assert.equal($("packageAction").classList.contains("hidden"), false);
  $("packageClose").onclick();
  await choosePackage(page, {ticket: null, ready: false, assets: [{...packageAssets[0], status: "missing"}]});
  assert.equal($("packageVideos").classList.contains("hidden"), true);
  assert.equal(calls[1].type, "application/zip");
  assert.equal(calls[1].body, $("packageFile").files[0]);
  assert.equal($("packageFile").value, "");
  assert.match($("packageStatus").textContent, /缺失的原文件/);
  assert.equal($("packageItems").children[0].children.at(-1).textContent, "缺原文件");
  assert.equal($("packageAction").classList.contains("hidden"), true);
  await $("packageAction").onclick();
  $("packageCancel").onclick();
  assert.deepEqual(calls.map(c => c.url), [packageApi + "plan", packageApi + "inspect"]);
});

test("项目包核对时防止重复上传，取消就撤销本次导入凭据", async () => {
  const page = await studio({workspace: true});
  const {$, calls} = page;
  const pending = choosePackage(page, {assets: [{...packageAssets[0], status: "reuse"}]});
  let prevented = false;
  $("packageDialog").oncancel({preventDefault() { prevented = true; }});
  assert.equal(prevented, true);
  assert.equal($("packageCancel").disabled, true);
  await $("packageFile").onchange({target: $("packageFile")});
  await pending;
  assert.equal($("packageItems").children[0].children.at(-1).textContent, "复用本机");
  $("packageCancel").onclick();
  assert.equal($("packageDialog").open, false);
  assert.equal($("packageItems").children.length, 0);
  assert.deepEqual(calls.map(c => [c.method, c.url]), [["POST", packageApi + "inspect"], ["DELETE", packageApi + "preview"]]);
});

function importedProject(tray = []) {
  return {id: "travel", name: "旅行副本", revision: 1, draft: {mode: "ref", version: 1,
    media: {video: {prompt: "来自项目包", tray}}}};
}

const packageEdit = {title: "<b>夜色</b>", clips: 4, frames: 300, sources: 3};
const timelineAsset = {id: "scene", kind: "video", name: "街道.mp4", size: 2048, edit_source: true};
function planEdit(call) {
  const report = planVideos(call);
  report.available_edit = {...packageEdit, external: 1};
  if (!call.body.include_edit) return report;
  report.edit = packageEdit;
  report.assets = [...report.assets, timelineAsset];
  const index = call.body.video_ids.indexOf("post");
  if (index < 0) report.videos.push({...packageVideos[1], edit_source: true});
  else report.videos[index].edit_source = true;
  report.videos.push({title: "外部成片", size: 1024, edit_source: true, external: true});
  return report;
}

async function editPackagePage() {
  const page = await studio({workspace: true});
  const {ctx, $, calls, responses} = page;
  localProjects(responses);
  $("projectName").value = "新剪辑";
  await $("saveProject").onclick();
  ctx.document.body = new Element();
  responses[packageApi + "plan"] = planEdit;
  responses[packageApi + "export"] = {ticket: "download", size: 5120};
  calls.length = 0;
  return page;
}

test("命名版本需要主动勾选，取消携带剪辑时清空，旧窗口的关闭事件不会清除新清单", async () => {
  const {ctx, $, calls, responses} = await editPackagePage();
  const versions = [7, 3].map(revision => ({...packageEdit, current: revision === 7,
    label: "<strong>候选 " + revision + "</strong>", revision, saved_at: 1765000000}));
  responses[packageApi + "plan"] = call => {
    const report = planEdit(call);
    report.available_edit_versions = versions;
    const chosen = call.body.edit_versions || [];
    if (chosen.length) report.edit_versions = versions.filter(v => chosen.includes(v.revision));
    if (chosen.includes(3)) report.videos.push({title: "老素材", size: 1024, edit_source: true, version_source: true});
    return report;
  };
  await $("packageExport").onclick();
  assert.ok($("packageVersions").classList.hidden);
  const edit = $("packageIncludeEdit");
  edit.checked = true;
  await edit.onchange();
  assert.equal(calls.at(-1).body.edit_versions, undefined);
  assert.equal($("packageVersions").classList.hidden, false);
  const item = i => $("packageVersionItems").children[i];
  assert.equal(item(1).children[1].children[0].textContent, "<strong>候选 3</strong>");
  const old = item(1).children[0];
  old.checked = true;
  await old.onchange();
  assert.deepEqual(calls.at(-1).body.edit_versions, [3]);
  assert.equal($("packageVersionAll").indeterminate, true);
  assert.match($("packageVersionTitle").textContent, /1 \/ 2/);
  assert.match($("packageEditVideos").children[2].children[0].children[1].textContent, /历史版本原片/);
  $("packageVersionAll").checked = true;
  await $("packageVersionAll").onchange();
  assert.deepEqual(calls.at(-1).body.edit_versions, [7, 3]);
  edit.checked = false;
  await edit.onchange();
  assert.equal(calls.at(-1).body.edit_versions, undefined);
  assert.equal($("packageVersionItems").children.length, 0);
  $("packageDialog").open = false;
  await $("packageExport").onclick();
  $("packageDialog").onclose();
  edit.checked = true;
  await edit.onchange();
  assert.equal(item(1).children[0].checked, false);
  assert.equal(calls.at(-1).body.edit_versions, undefined);
  assert.equal(ctx.document.body.children.length, 0);
});

test("剪辑草稿默认不导出，选择时提示完整原片、外部引用和字幕，重复勾选同一成片只计算一次大小", async () => {
  const {ctx, $, calls} = await editPackagePage();
  const saves = [];
  ctx.studioEditDrafts = {async flushFor(id) {saves.push(id); return true;}};
  await $("packageExport").onclick();
  const option = $("packageIncludeEdit");
  assert.deepEqual(saves, ["abc"]);
  assert.equal(option.checked, false);
  assert.equal(!!calls[0].body.include_edit, false);
  assert.equal($("packageEdit").classList.contains("hidden"), false);
  assert.match($("packageEditSummary").textContent, /<b>夜色<\/b>.*4 段.*12.5 秒.*3 份原视频/);
  assert.match($("packageEditExternal").textContent, /1 条成片.*其他项目/);
  assert.match($("packageEditNote").textContent, /完整原视频.*成片字幕.*剪掉.*静音/);
  assert.equal($("packageEditVideos").children.length, 0);
  option.checked = true;
  const planning = option.onchange();
  assert.equal(option.disabled, true);
  await planning;
  assert.equal(option.disabled, false);
  assert.equal(calls.at(-1).body.include_edit, true);
  assert.deepEqual(calls.at(-1).body.video_ids, []);
  assert.equal($("packageEditVideos").children.length, 2);
  const automatic = i => $("packageEditVideos").children[i].children[0].children[1].textContent;
  assert.match(automatic(0), /自动加入.*成片字幕/);
  assert.match(automatic(1), /非本项目/);
  assert.match($("packageItems").children[1].children[1].children[1].textContent, /剪辑原视频/);
  assert.match($("packageTotal").textContent, /7.0 KiB/);
  const original = $("packageItems").children[1].children[0];
  original.checked = false;
  original.onchange();
  assert.match($("packageNote").textContent, /须有内容相同/);
  const post = $("packageVideoItems").children[1].children[0];
  post.checked = true;
  await post.onchange();
  assert.deepEqual(calls.at(-1).body.video_ids, ["post"]);
  assert.equal($("packageEditVideos").children.length, 1);
  assert.match(automatic(0), /非本项目/);
  assert.equal($("packageVideoItems").children[1].children[1].children[2].textContent, "剪辑原视频");
  assert.match($("packageTotal").textContent, /5.0 KiB/);
  await $("packageAction").onclick();
  assert.deepEqual(calls.at(-1).body, {...calls.at(-2).body, include: ["lead"], stamp: "without-audio"});
  assert.deepEqual(saves, ["abc", "abc", "abc", "abc"]);
  option.checked = false;
  await option.onchange();
  assert.equal(!!calls.at(-1).body.include_edit, false);
  assert.deepEqual(calls.at(-1).body.video_ids, ["post"]);
  assert.equal($("packageEditVideos").children.length, 0);
  assert.match($("packageTotal").textContent, /4.0 KiB/);
});

test("无项目时不打包未关联剪辑，保存失败或草稿损坏时仍能导出普通项目", async () => {
  const page = await studio({workspace: true});
  const {ctx, $, responses, calls} = page;
  localProjects(responses);
  responses[packageApi + "plan"] = planEdit;
  ctx.studioEditDrafts = {flushFor() {assert.fail("Unassigned edits must stay local");}};
  await $("packageExport").onclick();
  assert.equal($("packageEdit").classList.contains("hidden"), true);
  $("packageCancel").onclick();
  $("projectName").value = "我的项目";
  await $("saveProject").onclick();
  ctx.studioEditDrafts.flushFor = async () => false;
  await $("packageExport").onclick();
  assert.match($("packageEditSummary").textContent, /未保存/);
  assert.equal($("packageEditRow").classList.contains("hidden"), true);
  assert.equal($("packageAction").classList.contains("hidden"), false);
  $("packageCancel").onclick();
  ctx.studioEditDrafts.flushFor = async () => true;
  responses[packageApi + "plan"] = call => ({...planVideos(call), available_edit: {error: "原视频丢失"}});
  await $("packageExport").onclick();
  assert.match($("packageEditSummary").textContent, /原视频丢失/);
  assert.equal($("packageAction").classList.contains("hidden"), false);
  assert.equal(!!calls.at(-1).body.include_edit, false);
});

test("剪辑原片过期或未确认保存时禁止使用旧清单，取消剪辑选项后恢复", async () => {
  const {ctx, $, calls, responses} = await editPackagePage();
  await $("packageExport").onclick();
  const option = $("packageIncludeEdit");
  responses[packageApi + "plan"] = call => call.body.include_edit ? {ok: false, error: "视频已变化"} : planEdit(call);
  option.checked = true;
  await option.onchange();
  assert.match($("packageStatus").textContent, /视频已变化/);
  assert.equal($("packageAction").classList.contains("hidden"), true);
  assert.equal(option.disabled, false);
  await $("packageAction").onclick();
  responses[packageApi + "plan"] = planEdit;
  option.checked = false;
  await option.onchange();
  assert.equal($("packageAction").classList.contains("hidden"), false);
  option.checked = true;
  await option.onchange();
  assert.equal($("packageAction").classList.contains("hidden"), false);
  ctx.studioEditDrafts = {flushFor: async () => false};
  await $("packageAction").onclick();
  assert.match($("packageStatus").textContent, /未保存/);
  assert.equal($("packageAction").classList.contains("hidden"), true);
  assert.ok(calls.every(c => c.url === packageApi + "plan"));
  option.checked = false;
  await option.onchange();
  assert.equal($("packageAction").classList.contains("hidden"), false);
});

test("导入含剪辑的项目包后可直接续剪，仍先确认切换当前项目，不重复导入", async () => {
  const page = await studio({workspace: true});
  const {ctx, $, state, responses, calls} = page;
  const opened = [];
  ctx.studioEditing = {openDraft() {opened.push(state.projectId);}};
  $("promptInput").value = "保留编辑";
  $("projectDialog").showModal();
  const report = planEdit({body: {name: "原项目", video_ids: [], include_edit: true}});
  await choosePackage(page, {edit: report.edit, videos: report.videos, assets: [{...timelineAsset, status: "new"}]});
  assert.match($("packageEditSummary").textContent, /12.5 秒/);
  assert.match($("packageEditNote").textContent, /片段顺序.*切点.*静音/);
  assert.equal($("packageEditRow").classList.contains("hidden"), true);
  assert.equal($("packageOpenEdit").classList.contains("hidden"), true);
  const project = importedProject();
  responses[packageApi + "import"] = {project};
  responses["/api/projects"] = {projects: [project]};
  await $("packageAction").onclick();
  assert.match($("packageNote").textContent, /本地剪辑/);
  assert.equal($("packageOpenEdit").classList.contains("hidden"), false);
  assert.equal($("packageAction").classList.contains("btn-primary"), false);
  assert.equal($("packageTitle").textContent, "项目已导入");
  assert.equal($("packageEdit").classList.contains("hidden"), true);
  assert.equal($("packageAction").textContent, "打开导入的项目");
  ctx.confirm = () => false;
  await $("packageOpenEdit").onclick();
  assert.deepEqual(opened, []);
  assert.equal($("packageDialog").open, true);
  ctx.confirm = () => true;
  await $("packageOpenEdit").onclick();
  assert.deepEqual(opened, ["travel"]);
  assert.equal($("packageDialog").open, false);
  assert.equal($("projectDialog").open, false);
  assert.equal($("studioGrid").dataset.pane, "jobs");
  assert.equal(calls.filter(c => c.url === packageApi + "import").length, 1);
  await choosePackage(page);
  assert.equal($("packageOpenEdit").classList.contains("hidden"), true);
  assert.equal($("packageAction").classList.contains("btn-primary"), true);
  assert.equal($("packageEdit").classList.contains("hidden"), true);
});

test("预览导入成片和后期草稿，确认后独立刷新任务，保留未保存的编辑", async () => {
  const page = await studio({workspace: true});
  const {$, state, calls, responses} = page;
  $("promptInput").value = "正在创作";
  const videos = packageVideos.map(({id, ...video}) => video);
  videos[0].title = "<b>原片</b>";
  await choosePackage(page, {videos});
  assert.match($("packageVideoCount").textContent, /2 条.*6\.0 KiB/);
  assert.match($("packageVideoHint").textContent, /任务与成品/);
  assert.equal($("packageVideoItems").children[0].children[0].children[0].textContent, "<b>原片</b>");
  assert.match($("packageVideoItems").children[0].children[0].children[1].textContent, /后期草稿/);
  assert.match($("packageVideoItems").children[1].children[0].children[1].textContent, /成片字幕/);
  assert.doesNotMatch($("packageCount").textContent, /纯文字草稿/);
  assert.equal($("packageDraftsRow").classList.contains("hidden"), true);
  assert.equal(calls.length, 1);
  const project = importedProject();
  responses[packageApi + "import"] = {project};
  responses["/api/projects"] = {projects: [project]};
  let finish;
  responses["/api/jobs"] = new Promise(resolve => { finish = resolve; });
  await $("packageAction").onclick();
  assert.equal(calls.filter(c => c.url === "/api/jobs").length, 1);
  assert.equal($("projectSelect").options[1].value, "travel");
  assert.match($("packageInfo").textContent, /2 条成片/);
  assert.match($("packageAction").textContent, /打开导入的项目/);
  assert.equal($("packageVideos").classList.contains("hidden"), true);
  finish({jobs: [{id: "restored", project_id: project.id, status: "done", mode: "restored", local_file: "clip.mp4"}]});
  await new Promise(setImmediate);
  assert.equal(state.jobs[0].id, "restored");
  assert.equal($("promptInput").value, "正在创作");
  assert.equal(state.projectId, null);
  assert.deepEqual(calls.filter(c => c.method !== "GET").map(c => c.url), [packageApi + "inspect", packageApi + "import"]);
});

test("导入另存新项目并保留工作区，用户确认切换后才打开导入的项目", async () => {
  const page = await studio({workspace: true});
  const {ctx, $, state, calls, responses} = page;
  localProjects(responses);
  $("projectName").value = "本机短片";
  await $("saveProject").onclick();
  calls.length = 0;
  $("promptInput").value = "未保存的台词";
  $("projectDialog").showModal();
  await choosePackage(page);
  $("packageName").value = "  ";
  await $("packageAction").onclick();
  assert.equal($("packageName").focused, true);
  assert.equal(calls.length, 1);
  $("packageName").value = " 旅行副本 ";
  const project = importedProject();
  responses[packageApi + "import"] = {project};
  responses["/api/projects"] = {projects: [project]};
  const importing = $("packageAction").onclick();
  await $("packageAction").onclick();
  await importing;
  assert.deepEqual(calls[1].body, {ticket: "preview", name: "旅行副本"});
  assert.equal($("projectSelect").options[1].value, "travel");
  assert.equal(state.projectId, "abc");
  assert.equal($("promptInput").value, "未保存的台词");
  assert.match($("packageAction").textContent, /打开导入的项目/);
  let warning;
  ctx.confirm = text => { warning = text; return false; };
  await $("packageAction").onclick();
  assert.match(warning, /还未保存/);
  assert.equal($("packageDialog").open, true);
  assert.equal($("promptInput").value, "未保存的台词");
  ctx.confirm = () => true;
  await $("packageAction").onclick();
  assert.equal(state.projectId, "travel");
  assert.equal($("promptInput").value, "来自项目包");
  assert.equal($("packageDialog").open, false);
  assert.equal($("projectDialog").open, false);
  assert.equal($("studioGrid").dataset.pane, "composer");
  assert.deepEqual(calls.map(c => c.url), [packageApi + "inspect", packageApi + "import", "/api/assets", "/api/projects"]);
});

test("导入后关联素材被移除，拒绝忽略缺失项时仍留在核对窗口", async () => {
  const page = await studio({workspace: true});
  const {ctx, $, state, responses} = page;
  await choosePackage(page, {assets: [{...packageAssets[0], status: "new"}]});
  responses[packageApi + "import"] = {project: importedProject([{id: "lead", kind: "image"}])};
  let warning;
  ctx.confirm = text => { warning = text; return false; };
  await $("packageAction").onclick();
  await $("packageAction").onclick();
  assert.match(warning, /关联素材已移除/);
  assert.equal(state.projectId, null);
  assert.equal($("packageDialog").open, true);
  assert.doesNotMatch($("projectStatus").textContent, /已打开/);
});

test("项目已导入但刷新素材失败时不再提交，关闭不重复撤销已用凭据", async () => {
  const page = await studio({workspace: true});
  const {$, calls, responses} = page;
  $("promptInput").value = "保留草稿";
  await choosePackage(page);
  responses[packageApi + "import"] = {project: importedProject()};
  responses["/api/assets"] = {ok: false, error: "读取失败"};
  await $("packageAction").onclick();
  assert.match($("packageStatus").textContent, /无需重新导入/);
  assert.equal($("packageAction").classList.contains("hidden"), true);
  await $("packageAction").onclick();
  $("packageCancel").onclick();
  assert.equal($("promptInput").value, "保留草稿");
  assert.deepEqual(calls.filter(c => c.method !== "GET").map(c => c.url), [packageApi + "inspect", packageApi + "import"]);
});

test("项目存取还原图像和视频草稿、分镜及逐段审核，连接和密钥不进入草稿", async () => {
  const {ctx, $, state, calls, cache, responses, setUrl} = await studio({workspace: true, assets: workspaceAssets()});
  localProjects(responses);
  setUrl("https://private.invalid");
  $("workerToken").value = "worker-secret";
  $("setGeminiKey").value = "model-secret";
  $("projectName").value = "咖啡店";
  ctx.setMode("image");
  chooseImageEngine($, "sdxl");
  ctx.onAssetClick(state.assets.find(a => a.id === "base"));
  $("promptInput").value = "人物肖像";
  $("finalPromptInput").value = "portrait";
  $("sdNegativeInput").value = "blur";
  $("sdCountInput").value = "4";
  ctx.studioCast.modelOption($("sdCheckpointInput"), "portraitXL.safetensors");
  ctx.studioCast.modelOption($("sdLora"), "sdxl/outfit.safetensors");
  $("sdLoraWeight").value = "0.35";
  ctx.setMode("ref");
  ctx.selectCharacter(state.assets[0]);
  addCostar($, "guest");
  ctx.onAssetClick(state.assets.find(a => a.id === "cafe"));
  $("promptInput").value = "@图片1 和 @图片2 走进 @图片3";
  enableSegments(ctx, $, 30);
  $("reviewInput").checked = true;
  $("btnManualStoryboard").onclick();
  const middle = $("storyboardList").children[1].querySelector("textarea");
  middle.value = "The two sit down.";
  middle.oninput();
  const ending = $("storyboardList").children[2].querySelector("textarea");
  assert.equal(ending.value, "");
  ending.value = "They take a sip.";
  ending.oninput();
  await $("saveProject").onclick();
  assert.equal(state.projectId, "abc");
  assert.equal($("projectSelect").options[1].value, "abc");
  const record = calls.find(c => c.url === "/api/projects" && c.method === "POST").body;
  assert.equal(record.draft.storyboard.segments[1].prompt, middle.value);
  for (const text of [JSON.stringify(record), ...cache.values()]) {
    assert.doesNotMatch(text, /private\.invalid|worker-secret|model-secret|workerToken|colabUrlInput|setGeminiKey/);
  }
  $("newProject").onclick();
  assert.equal(state.projectId, null);
  assert.equal(state.storyboard, null);
  assert.equal($("reviewInput").checked, false);
  setUrl("https://new.invalid");
  $("workerToken").value = "new-secret";
  $("projectSelect").value = "abc";
  await $("projectSelect").onchange();
  assert.equal($("colabUrlInput").value, "https://new.invalid");
  assert.equal($("workerToken").value, "new-secret");
  assert.equal($("storyboardWarning").classList.hidden, true);
  assert.equal($("storyboardList").children[1].querySelector("textarea").value, middle.value);
  $("workerToken").value = "";
  responses["/api/generate/video"] = {job: {task: "Ref2VA"}};
  await ctx.doGenerate();
  const video = calls.find(c => c.url === "/api/generate/video").body;
  assert.equal(video.project_id, "abc");
  assert.equal(video.seconds, 30);
  assert.equal(video.review, true);
  assert.equal(video.segmented, true);
  assert.deepEqual(video.tray.map(t => t.id), ["lead", "guest", "cafe"]);
  assert.deepEqual(video.segment_prompts, ["<Picture 1> 和 <Picture 2> 走进 <Picture 3>", middle.value, ending.value]);
  ctx.setMode("image");
  const image = ctx.collectRequestPayload();
  assert.equal(image.engine, "sdxl");
  assert.equal(image.prompt, "人物肖像");
  assert.equal(image.final_prompt, "portrait");
  assert.equal(image.negative_prompt, "blur");
  assert.equal(image.tray[0].id, "base");
  assert.equal(image.count, undefined);
  assert.equal(image.lora_name, "sdxl/outfit.safetensors");
  assert.equal(image.lora_strength, 0.35);
  assert.equal(image.checkpoint, "portraitXL.safetensors");
});

test("分镜中途切换到 SD 后刷新，再回到视频时仍然分段审核", async () => {
  const first = await studio({workspace: true});
  first.$("promptInput").value = "穿过花店";
  enableSegments(first.ctx, first.$, 30);
  first.$("reviewInput").checked = true;
  first.$("btnManualStoryboard").onclick();
  first.ctx.setMode("image");
  chooseImageEngine(first.$, "sdxl");
  first.ctx.window.onpagehide();
  const {ctx, $, state} = await studio({workspace: true, cache: first.cache});
  assert.equal(state.mode, "image");
  ctx.setMode("ref");
  assert.equal(ctx.collectRequestPayload().review, true);
  assert.equal(state.storyboard.segments.length, 3);
  assert.equal($("storyboardWarning").classList.hidden, true);
  ctx.setMode("image");
  ctx.setMode("text");
  assert.equal(ctx.collectRequestPayload().segmented, true);
  assert.equal($("storyboardWarning").classList.hidden, false);
});

test("标签页草稿刷新后保留项目版本和首尾帧，未保存改动可取消切换", async () => {
  const first = await studio({workspace: true, assets: workspaceAssets()});
  localProjects(first.responses);
  first.ctx.setMode("frames");
  first.ctx.onAssetClick(first.state.assets[0]);
  first.ctx.onAssetClick(first.state.assets[1]);
  first.$("projectName").value = "街景";
  await first.$("saveProject").onclick();
  first.$("promptInput").value = "从近景拉远";
  first.ctx.window.onpagehide();
  const {ctx, $, state, responses, calls} = await studio({workspace: true, assets: workspaceAssets(), cache: first.cache});
  assert.equal(state.projectId, "abc");
  assert.equal(state.mode, "frames");
  $("newProject").onclick(); // Decline to discard the unsaved change.
  const request = ctx.collectRequestPayload();
  assert.equal(request.prompt, "从近景拉远");
  assert.equal(request.first_id, "lead");
  assert.equal(request.last_id, "guest");
  localProjects(responses);
  await $("saveProject").onclick();
  assert.equal(calls[0].body.id, "abc");
  assert.equal(calls[0].body.revision, 1);
  assert.match($("projectStatus").textContent, /v2/);
});

test("项目筛选同步刷新任务和算力估算，删除项目保留任务", async () => {
  const {ctx, $, state, responses, calls} = await studio({workspace: true});
  localProjects(responses);
  $("projectName").value = "计时";
  await $("saveProject").onclick();
  state.jobs = [
    {id: "a", mode: "text", status: "done", project_id: "abc", worker_seconds: 1800},
    {id: "b", mode: "text", status: "queued", project_id: "abc"},
    {id: "c", mode: "text", status: "done", worker_seconds: 3600},
  ];
  $("hourRate").value = "10";
  $("projectOnly").checked = true;
  $("projectOnly").onchange();
  assert.deepEqual($("jobList").children.map(el => el.dataset.jobId), ["a", "b"]);
  assert.match($("usageLabel").textContent, /¥5\.00/);
  assert.match($("usageNotes").textContent, /1\/2/);
  ctx.confirm = () => true;
  await $("removeProject").onclick();
  assert.equal(calls.find(c => c.method === "DELETE").url, "/api/projects/abc?revision=1");
  assert.equal(state.projectId, null);
  assert.equal($("projectOnly").checked, false);
  assert.equal($("jobList").children.length, 3);
  assert.match($("usageLabel").textContent, /¥15\.00/);
});

test("批量视频复用项目与人物快照，阻止口令未验证、分段和重复提交", async () => {
  const {ctx, $, state, calls, responses, setUrl} = await studio({workspace: true, assets: workspaceAssets()});
  localProjects(responses);
  ctx.confirm = () => true;
  setUrl("https://worker.invalid");
  ctx.selectCharacter(state.assets[0]);
  addCostar($, "guest");
  $("projectName").value = "旅行";
  $("finalPromptInput").value = "single shot";
  $("videoTakes").value = "  开门  \n\n  向镜头挥手  ";
  await $("saveProject").onclick();
  calls.length = 0;
  $("workerToken").value = "secret";
  await $("queueVideos").onclick();
  $("workerToken").value = "";
  enableSegments(ctx, $, 25);
  await $("queueVideos").onclick();
  assert.equal(calls.length, 0);
  ctx.syncSecondsUI(8);
  let reply;
  responses["/api/generate/videos"] = new Promise(resolve => { reply = resolve; });
  const submission = $("queueVideos").onclick();
  await $("queueVideos").onclick();
  assert.equal(calls.length, 1);
  const {url, body} = calls[0];
  assert.equal(url, "/api/generate/videos");
  assert.equal(body.project_id, "abc");
  assert.equal(body.colab_url, "https://worker.invalid");
  assert.equal(body.seconds, 8);
  assert.equal(body.final_prompt, "");
  assert.deepEqual(body.prompts, ["开门", "向镜头挥手"]);
  assert.equal(body.character_id, "lead");
  assert.deepEqual(body.co_star_ids, ["guest"]);
  assert.deepEqual(body.expected_cast, [["lead", "短发", {left: "side"}, "voice"], ["guest", "围裙", {}, null]]);
  reply({jobs: [{}], batch_error: "第 2 条待确认"});
  await submission;
  assert.equal($("queueVideos").disabled, false);
  assert.match($("videoBatchStatus").textContent, /第 2 条待确认/);
  assert.equal(calls.filter(c => c.method === "POST").length, 1);
});

test("主配角增减重排场景标签，附图和声音绑定可编辑并使旧分镜过期", async () => {
  const {ctx, $, state, calls, responses} = await studio({workspace: true, assets: workspaceAssets()});
  ctx.selectCharacter(state.assets[0]);
  ctx.onAssetClick(state.assets.find(a => a.id === "cafe"));
  $("promptInput").value = "@图片1 走进 @图片2";
  addCostar($, "guest");
  addCostar($, "third");
  assert.equal($("costarSelect").disabled, true);
  assert.equal($("promptInput").value, "@图片1 走进 @图片4");
  assert.match($("castSummary").textContent, /3 位人物、1 张附图、1 段声音/);
  assert.ok($("castExtras").children[0].children.some(el => el.href === "/media/library/voice%201.wav"));
  $("castExtras").children[1].children.find(el => el.textContent === "移除配角").onclick();
  assert.equal($("promptInput").value, "@图片1 走进 @图片3");
  assert.equal(ctx.collectRequestPayload().co_star_ids[0], "third");
  enableSegments(ctx, $, 22);
  $("btnManualStoryboard").onclick();
  assert.equal($("storyboardWarning").classList.hidden, true);
  $("btnEditCharacter").onclick();
  assert.equal($("link-left").value, "side");
  assert.equal($("link-voice").value, "voice");
  assert.deepEqual($("link-voice").options.map(o => o.value), ["", "voice"]);
  assert.ok(!$("link-outfit").options.some(o => ["lead", "voice"].includes(o.value)));
  $("link-voice").value = "";
  $("link-outfit").value = "base";
  const profile = {name: "小岚", description: "短发", views: {left: "side", outfit: "base"}, voice_id: null};
  responses["/api/assets/lead/character"] = {asset: {...state.assets[0], character_profile: profile}};
  await $("profileForm").onsubmit({preventDefault() {}});
  assert.deepEqual(calls[0].body, profile);
  assert.equal($("storyboardWarning").classList.hidden, false);
  assert.match($("castSummary").textContent, /2 位人物、2 张附图、0 段声音/);
});

test("共同主角按资产保留角色设定，移除已提及的角色禁止把台词转给下一位", async () => {
  const {ctx, $, state, calls, responses} = await studio({workspace:true, assets:workspaceAssets()});
  localProjects(responses);
  ctx.confirm = () => true;
  ctx.selectCharacter(state.assets[0]);
  $("costarSelect").value = "base";
  $("addLead").onclick();
  addCostar($, "guest");
  assert.equal(JSON.stringify(ctx.collectRequestPayload().cast_roles),
    JSON.stringify([{role:"lead"}, {role:"lead"}, {role:"support"}]));
  ctx.setMode("ref", "lead", ["base","guest"], [{role:"support"}, {role:"lead",action:"送花"}, {role:"lead",voice:"温和"}]);
  $("promptInput").value = "@图片2 送花，@图片3 说「谢谢」。";
  assert.ok(ctx.syncPromptReferences());
  enableSegments(ctx, $, 20);
  $("btnManualStoryboard").onclick();
  const original = state.storyboard.source;
  $("projectName").value = "两人戏份";
  await $("saveProject").onclick();
  const project = calls.find(c => c.url === "/api/projects" && c.method === "POST").body;
  assert.equal(project.draft.castRoles[1].action, "送花");
  $("btnRemoveCharacter").onclick();
  assert.equal(state.characterId, "base");
  assert.equal(state.castRoles[0].action, "送花");
  assert.equal($("promptInput").value, "@图片1 送花，@图片2 说「谢谢」。");
  assert.equal($("storyboardWarning").classList.hidden, false);
  $("btnRemoveCharacter").onclick();
  assert.equal(state.characterId, "guest");
  assert.equal(state.castRoles[0].voice, "温和");
  assert.equal(ctx.syncPromptReferences(), false);
  assert.equal($("promptRefsWarning").classList.hidden, false);
  $("projectSelect").value = "abc";
  await $("projectSelect").onchange();
  assert.equal(ctx.rewriteSource(ctx.collectRequestPayload()), original);
  assert.deepEqual(JSON.parse(JSON.stringify(state.castRoles)), project.draft.castRoles);
  state.castRoles[1].action = "收花";
  assert.notEqual(ctx.rewriteSource(ctx.collectRequestPayload()), original);
  ctx.setMode("text");
  assert.equal(ctx.collectRequestPayload().cast_roles, undefined);
  ctx.setMode("ref");
  $("btnClearTray").onclick();
  assert.equal(state.castRoles, null);
});

test("复用 SD 原始描述时不留下优先级更高的重复提示词", async () => {
  const {ctx, $, state, calls, responses, setUrl} = await studio({workspace:true, assets:workspaceAssets()});
  ctx.confirm = () => true;
  state.assets[0].sd_recipe = {
    engine:"sdxl", task:"T2I", aspect:"3:4", prompt:"green dress", final_prompt:"green dress  ",
    steps:26, cfg:5, seed:42, checkpoint:"style.safetensors", tray:[],
  };
  ctx.selectCharacter(state.assets[0]);
  $("btnEditCharacter").onclick();
  $("reuseRecipe").onclick();
  assert.equal($("finalPromptInput").value, "");
  assert.equal($("finalPromptDetails").open, false);
  assert.match($("promptSource").textContent, /主描述/);
  $("promptInput").value = "red jacket";
  $("promptInput").oninput();
  responses["/api/generate/image"] = {job:{task:"T2I"}};
  setUrl("https://worker.invalid");
  await ctx.doGenerate();
  const {body} = calls.find(call => call.url === "/api/generate/image");
  assert.equal(body.prompt, "red jacket");
  assert.equal(body.final_prompt, "");
});

test("提交区指向实际采用的主描述、最终提示词或分镜", async () => {
  const {ctx, $, state} = await studio();
  $("promptInput").value = "开门\n倒茶\n关门";
  $("promptInput").oninput();
  assert.match($("promptSource").textContent, /主描述/);
  $("finalPromptInput").value = "a person";
  $("finalPromptInput").oninput();
  assert.match($("promptSource").textContent, /最终提示词/);
  $("promptSource").click();
  assert.equal($("finalPromptDetails").open, true);
  assert.equal($("finalPromptInput").focused, true);
  state.rewriteSource = "old single shot";
  enableSegments(ctx, $, 30);
  assert.match($("promptSource").textContent, /主描述/);
  assert.equal(ctx.collectRequestPayload().final_prompt, "");
  $("finalPromptInput").oninput();
  assert.match($("promptSource").textContent, /共用提示词/);
  assert.equal(ctx.collectRequestPayload().final_prompt, "a person");
  $("btnClearFinalPrompt").click();
  $("btnManualStoryboard").click();
  assert.match($("promptSource").textContent, /分镜/);
  $("promptSource").click();
  assert.equal($("storyboardList").children[0].querySelector("textarea").focused, true);
  $("btnClearStoryboard").click();
  assert.match($("promptSource").textContent, /主描述/);
});

test("AI 批量描述按原图 ID 跟随 SD 主角、配角和场景图变动", async () => {
  const {ctx, $, state, calls, responses, setUrl} = await studio({workspace:true, assets:workspaceAssets()});
  ctx.confirm = () => true;
  setUrl("https://worker.invalid");
  ctx.onAssetClick(state.assets.find(a => a.id === "side"));
  ctx.onAssetClick(state.assets.find(a => a.id === "cafe"));
  $("promptInput").value = "在 @图片2";
  $("takesCount").value = "2";
  responses["/api/prompt-draft"] = {prompt:"走进 @图片2\n走出 @图片2"};
  await $("writeTakes").onclick();
  ctx.setMode("image");
  ctx.selectCharacter(state.assets[0]);
  assert.equal($("videoTakes").value, "走进 @图片3\n走出 @图片3");
  addCostar($, "guest");
  assert.equal($("videoTakes").value, "走进 @图片4\n走出 @图片4");
  $("trayItems").children[0].querySelector(".btn-icon").onclick();
  assert.equal($("videoTakes").value, "走进 @图片3\n走出 @图片3");
  responses["/api/generate/videos"] = {jobs:[{}, {}]};
  await $("queueVideos").onclick();
  const {body} = calls.find(c => c.url === "/api/generate/videos");
  assert.deepEqual(body.tray.map(item => item.id), ["lead","guest","cafe"]);
  assert.deepEqual(body.prompts, ["走进 @图片3","走出 @图片3"]);
  assert.equal(body.prompt, "");
  assert.equal(body.final_prompt, "");
});

test("批量引用失效时保留文字和原绑定，跨项目恢复后仍须核对才能换图", async () => {
  const {ctx, $, state, calls, responses, setUrl} = await studio({workspace:true, assets:workspaceAssets()});
  ctx.confirm = () => true;
  localProjects(responses);
  setUrl("https://worker.invalid");
  const cafe = state.assets.find(a => a.id === "cafe");
  ctx.onAssetClick(cafe);
  ctx.onAssetClick(state.assets.find(a => a.id === "side"));
  const original = "走进 @圖片1\n离开 @Image 1";
  $("videoTakes").value = original;
  $("videoTakes").oninput();
  $("trayItems").children[0].querySelector(".btn-icon").onclick();
  assert.equal($("takesWarning").classList.hidden, false);
  assert.equal($("videoTakes").value, original);
  $("projectName").value = "场景";
  await $("saveProject").onclick();
  $("newProject").onclick();
  $("projectSelect").value = "abc";
  await $("projectSelect").onchange();
  assert.equal($("videoTakes").value, original);
  assert.equal($("takesWarning").classList.hidden, false);
  calls.length = 0;
  await $("queueVideos").onclick();
  await $("writeTakes").onclick();
  assert.equal(calls.length, 0);
  ctx.onAssetClick(cafe);
  assert.equal($("takesWarning").classList.hidden, true);
  assert.equal($("videoTakes").value, "走进 @圖片2\n离开 @Image 2");
  ctx.setMode("frames");
  await $("queueVideos").onclick();
  assert.equal(calls.length, 0);
  ctx.setMode("ref");
  ctx.selectCharacter(state.assets[0]);
  $("trayItems").children[1].querySelector(".btn-icon").onclick();
  ctx.onAssetClick(state.assets.find(a => a.id === "base"));
  ctx.confirm = () => false;
  $("relinkTakes").click();
  assert.equal($("takesWarning").classList.hidden, false);
  ctx.confirm = () => true;
  $("relinkTakes").click();
  assert.equal($("takesWarning").classList.hidden, true);
  responses["/api/generate/videos"] = {jobs:[{}, {}]};
  await $("queueVideos").onclick();
  const {body} = calls.find(c => c.url === "/api/generate/videos");
  assert.equal(body.tray[2].id, "base");
  assert.deepEqual(body.prompts, ["走进 @圖片3","离开 @Image 3"]);
});

test("手动修正失效的批量编号时按当前素材顺序解释新输入的编号", async () => {
  const {ctx, $, state} = await studio({workspace:true, assets:workspaceAssets()});
  for (const id of ["side", "cafe", "base"]) ctx.onAssetClick(state.assets.find(a => a.id === id));
  $("videoTakes").value = "第一行 @图片1\n第二行 @图片1";
  $("videoTakes").oninput();
  $("trayItems").children[0].querySelector(".btn-icon").onclick();
  assert.equal($("takesWarning").classList.hidden, false);
  $("videoTakes").value = "第一行 @图片2\n第二行 @图片2";
  $("videoTakes").oninput();
  assert.equal($("takesWarning").classList.hidden, true);
  assert.equal($("videoTakes").value, "第一行 @图片2\n第二行 @图片2");
  ctx.selectCharacter(state.assets[0]);
  assert.equal($("videoTakes").value, "第一行 @图片3\n第二行 @图片3");
});

test("批量编号分别跟踪图像、音频和视频，延伸原片不占视频编号", async () => {
  const assets = workspaceAssets().concat(["clip1", "clip2"].map(id => ({id, name:id, kind:"video"})));
  const {ctx, $, state} = await studio({workspace:true, assets});
  for (const id of ["cafe", "clip1", "clip2", "voice"]) ctx.onAssetClick(state.assets.find(a => a.id === id));
  $("videoTakes").value = "场景 @图片1，声音 @音频1\n动作 @Video2";
  $("videoTakes").oninput();
  const extend = $("trayItems").children[1].querySelector(".ref-extend");
  extend.checked = true;
  extend.onchange();
  assert.equal($("videoTakes").value, "场景 @图片1，声音 @音频1\n动作 @Video1");
  $("trayItems").children[3].querySelector(".btn-icon").onclick();
  assert.equal($("takesWarning").classList.hidden, false);
  assert.match($("takesIssue").textContent, /@音频1/);
});

test("人物档案恢复原 SD 图生图配方，不提交任务，缺失底图不覆盖当前编辑", async () => {
  const {ctx, $, state, calls} = await studio({workspace: true, assets: workspaceAssets()});
  ctx.confirm = () => true;
  state.assets[0].sd_recipe = {
    engine: "sd15", task: "I2I", aspect: "3:4", prompt: "肖像", final_prompt: "portrait",
    negative_prompt: "blur", steps: 31, cfg: 5.5, seed: 0, denoise: 0.35,
    checkpoint: "custom.safetensors", lora_name: "sd15/coat.safetensors", lora_strength: 0, tray: [{id: "base"}],
  };
  ctx.selectCharacter(state.assets[0]);
  $("promptInput").value = "视频草稿";
  $("btnEditCharacter").onclick();
  assert.equal($("reuseRecipe").classList.hidden, false);
  $("reuseRecipe").onclick();
  const request = ctx.collectRequestPayload();
  for (const [key, value] of Object.entries(state.assets[0].sd_recipe)) {
    if (!["task", "tray"].includes(key)) assert.equal(request[key], value, key);
  }
  assert.equal(request.tray[0].id, "base");
  assert.equal(request.count, undefined);
  ctx.setMode("ref");
  assert.equal($("promptInput").value, "视频草稿");
  state.assets = state.assets.filter(a => a.id !== "base");
  $("btnEditCharacter").onclick();
  $("reuseRecipe").onclick();
  assert.equal(state.mode, "ref");
  assert.equal($("promptInput").value, "视频草稿");
  assert.equal(calls.length, 0);
});

test("场景标记仅改素材，选入参考后保留原 ID，取消标记仍可使用原图", async () => {
  const {ctx, $, state, responses, calls} = await studio({workspace: true, assets: workspaceAssets()});
  const image = state.assets.find(a => a.id === "cafe");
  const path = "/api/assets/cafe/scene";
  const mark = card => card.children.find(el => el.textContent.endsWith("场景")).onclick({stopPropagation() {}});
  ctx.prompt = () => "咖啡店";
  responses[path] = {asset: {...image, scene_name: "咖啡店"}};
  await mark($("assetList").children[state.assets.indexOf(image)]);
  assert.equal(calls[0].body.name, "咖啡店");
  assert.equal(state.tray.length, 0);
  state.assetFilter = "scene";
  ctx.renderAssets();
  const card = $("assetList").children[0];
  assert.match(card.markup, /咖啡店/);
  card.onclick();
  ctx.prompt = () => "";
  responses[path] = {asset: image};
  await mark(card);
  assert.equal(calls[1].body.name, "");
  assert.equal($("assetList").children.length, 0);
  assert.equal(ctx.collectRequestPayload().tray[0].id, "cafe");
});

test("SD LoRA 只列兼容模型，提交保留强度 0，切换算力清空旧选择", async () => {
  const {ctx, $, calls, responses, setUrl} = await studio({workspace: true});
  setUrl("https://worker.invalid");
  ctx.setMode("image");
  chooseImageEngine($, "sdxl");
  responses["/api/colab/check"] = {capabilities: {
    sdxl: true, sd_image: true, sd_loras: ["sdxl/look.safetensors", "sd15/other.safetensors"],
  }};
  await ctx.checkColab();
  assert.deepEqual($("sdLora").options.map(o => o.value), ["", "sdxl/look.safetensors"]);
  $("sdLora").value = "sdxl/look.safetensors";
  $("sdLora").onchange();
  assert.equal($("sdLoraWeightParam").classList.hidden, false);
  $("promptInput").value = "portrait";
  $("sdLoraWeight").value = "0";
  responses["/api/generate/image"] = {job: {}};
  await ctx.doGenerate();
  const image = calls.find(c => c.url === "/api/generate/image").body;
  assert.equal(image.lora_name, "sdxl/look.safetensors");
  assert.equal(image.lora_strength, 0);
  setUrl("https://another.invalid");
  assert.equal(ctx.collectRequestPayload().lora_name, undefined);
  assert.equal($("sdLoraWeightParam").classList.hidden, true);
});

test("对照必须选择非零 LoRA，隐藏风格和切换底模后不带旧权重", async () => {
  const {ctx, $, setUrl} = await studio({workspace: true});
  setUrl("https://worker.invalid");
  ctx.setMode("image");
  chooseImageEngine($, "sdxl");
  ctx.studioCast.loras({sd_loras:["lead.safetensors", "ink.safetensors"]});
  $("sdCountInput").value = "compare";
  $("sdCountInput").onchange();
  assert.match(ctx.sdInputError(ctx.collectRequestPayload()), /LoRA/);
  $("sdLora").value = "lead.safetensors";
  $("sdLora").onchange();
  $("sdStyleLora").value = "ink.safetensors";
  $("sdStyleLora").onchange();
  $("sdStyleLoraWeight").value = "0";
  assert.match(ctx.sdInputError(ctx.collectRequestPayload()), /不能为 0/);
  $("sdStyleLoraWeight").value = "0.35";
  const payload = ctx.collectRequestPayload();
  assert.equal(payload.count, 2);
  assert.equal(payload.compare_loras, true);
  assert.equal(payload.style_lora_strength, .35);
  $("sdLora").value = "";
  $("sdLora").onchange();
  assert.equal($("sdStyleLora").value, "");
  assert.equal($("sdStyleLoraWeightParam").classList.hidden, true);
  chooseImageEngine($, "sd15");
  assert.equal(ctx.collectRequestPayload().style_lora_name, undefined);
});

test("30 秒示例完全离线，未连接时显示连接引导，替换示例可取消", async () => {
  const { ctx, $, calls, state } = await studio();
  $("exampleStory").click();
  assert.equal(state.mode, "text");
  assert.equal(state.storyboard.segments.length, 3);
  const example = new Set(state.storyboard.segments.map(s => s.prompt));
  assert.equal(example.size, 3);
  assert.match($("timeline").markup, /20–30 秒/);
  assert.match($("storyboardList").children[1].textContent, /10–20 秒/);
  $("promptInput").value = "我的计划";
  $("exampleStory").click();
  assert.equal($("promptInput").value, "我的计划");
  await ctx.doGenerate();
  assert.equal($("workerDialog").open, true);
  assert.equal(calls.length, 0);
});

test("文字视频点素材后保留原描述和分镜，显式确认更新，首尾帧和纯文字不带隐藏素材", async () => {
  const {ctx, $, state} = await studio();
  const asset = {kind:"image", id:"cafe", name:"cafe.png", thumb:"cafe-thumb.png"};
  state.assets = [asset];
  $("exampleStory").click();
  const story = $("promptInput").value;
  ctx.onAssetClick(asset);
  assert.equal(state.mode, "ref");
  assert.equal($("promptInput").value, story);
  assert.equal(ctx.collectRequestPayload().tray[0].id, "cafe");
  assert.equal($("storyboardWarning").classList.hidden, false);
  assert.equal($("keepStoryboard").classList.hidden, false);
  ctx.confirm = () => true;
  $("keepStoryboard").onclick();
  assert.equal($("storyboardWarning").classList.hidden, true);
  ctx.setMode("text");
  assert.equal(ctx.collectRequestPayload().tray.length, 0);
  ctx.setMode("frames");
  state.frameTarget = "lastId";
  ctx.onAssetClick(asset);
  const payload = ctx.collectRequestPayload();
  assert.equal(payload.tray.length, 0);
  assert.equal(payload.last_id, "cafe");
  assert.equal(payload.first_id, null);
  assert.equal(payload.segmented, true);
  $("btnManualStoryboard").onclick();
  assert.equal($("storyboardWarning").classList.hidden, true);
  state.lastId = null;
  ctx.renderFrames();
  assert.equal($("storyboardWarning").classList.hidden, false);
  ctx.syncSecondsUI(31);
  assert.equal($("keepStoryboard").classList.hidden, true);
});

test("描述按行直接提交，参考标签按全文映射，手动分镜保留空段并识别相同动作", async () => {
  const {ctx, $, state, setUrl, calls, responses} = await studio();
  setUrl("https://worker.invalid");
  state.tray = [{id:"a"}, {id:"b"}];
  state.assets = state.tray.map(({id}) => ({id, kind: "image"}));
  $("promptInput").value = "@图片2 入场\n@图片1 打招呼\n@图片2 坐下";
  ctx.syncSecondsUI(30);
  $("reviewInput").checked = true;
  $("reviewInput").onchange();
  assert.match($("btnGenerate").textContent, /第 1 段/);
  responses["/api/generate/video"] = {job:{}};
  await ctx.doGenerate();
  assert.deepEqual(calls[0].body.segment_prompts, ["<Picture 1> 入场","<Picture 2> 打招呼","<Picture 1> 坐下"]);
  assert.equal(calls[0].body.review, true);
  assert.equal(calls.some(c => c.url === "/api/rewrite"), false);
  $("promptInput").value = "他走进店里。他走进店里。";
  $("btnManualStoryboard").onclick();
  assert.match($("beatHint").textContent, /动作可能重复/);
  assert.equal(state.storyboard.segments[2].prompt, "");
  await ctx.doGenerate();
  assert.ok($("storyboardList").children[2].children[0].focused);
  assert.equal(calls.filter(c => c.url === "/api/generate/video").length, 1);
});

test("修改改写服务不会沿用已输入的密钥，预设只填表，取消授权不发请求", async () => {
  const {ctx, $, state, calls} = await studio();
  state.config.rewriter = {provider:"gemini"};
  ctx.confirm = () => false;
  $("setOpenaiBase").value = "https://api.example.net/v1";
  $("setOpenaiKey").value = "dummy";
  $("useDeepSeek").click();
  assert.equal($("setProvider").value, "openai");
  assert.equal($("setOpenaiBase").value, "https://api.deepseek.com");
  assert.equal($("setOpenaiModel").value, "deepseek-flash");
  assert.equal($("setOpenaiKey").value, "");
  $("btnClearOpenaiKey").click();
  $("setOpenaiKey").value = "replacement";
  $("setOpenaiKey").oninput();
  assert.equal(state.clearOpenaiKey, false);
  await ctx.doRewrite();
  assert.equal(calls.length, 0);
});

test("首尾帧和文字视频切换到生图不带入隐藏底图，长示例跟随所选时长", async () => {
  for (const mode of ["frames", "text"]) {
    const {ctx, $, state} = await studio();
    state.assets = [{id:"a", kind:"image", name:"A"}];
    state.tray = [{id:"a"}];
    ctx.setMode(mode);
    ctx.syncSecondsUI(60);
    $("useExample").click();
    assert.equal(new Set($("promptInput").value.split("\n")).size, 5);
    ctx.setMode("image");
    assert.equal(ctx.collectRequestPayload().tray.length, 0);
    ctx.setMode("ref");
    assert.equal(ctx.collectRequestPayload().tray[0].id, "a");
  }
});

function connectWriter(ctx, state, confirm = () => true) {
  state.config.rewriter = {provider: "openai", openai: {
    base_url: "https://llm.invalid/v1", model: "test-vision", has_key: true
  }};
  ctx.confirm = confirm;
}

test("AI 从零写描述须确认服务和输入，结果只填草稿，点击取消不发送", async () => {
  const {ctx, $, calls, state, responses, setUrl} = await studio();
  setUrl("https://worker.invalid");
  $("workerToken").value = "private-token";
  ctx.setMode("text");
  let notice;
  connectWriter(ctx, state, message => { notice = message; return false; });
  await $("writeIdea").onclick();
  assert.equal(calls.length, 0);
  assert.match(notice, /llm.invalid/);
  ctx.confirm = () => true;
  responses["/api/prompt-draft"] = {prompt:"清晨，阳光透过树林。"};
  await $("writeIdea").onclick();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].body.kind, "description");
  assert.equal(calls[0].body.expected_url, "https://llm.invalid/v1");
  assert.equal(calls[0].body.expected_model, "test-vision");
  assert.equal(calls[0].body.consent, true);
  assert.equal(calls[0].body.prompt, "");
  assert.doesNotMatch(JSON.stringify(calls[0].body), /private-token|worker\.invalid/);
  assert.equal($("promptInput").value, "清晨，阳光透过树林。");
  assert.equal($("btnGenerate").disabled || false, false);
});

test("请求期间修改描述、切换模式或修改收件端，不覆盖用户输入，也不递交任务", async () => {
  const {ctx, $, calls, state, responses, setUrl} = await studio();
  connectWriter(ctx, state);
  setUrl("https://worker.invalid");
  for (const change of [
    () => { $("promptInput").value = "用户的新想法"; },
    () => ctx.setMode("frames"),
    () => { state.config.rewriter.openai.base_url = "https://changed.invalid"; },
  ]) {
    let resolve;
    responses["/api/prompt-draft"] = new Promise(r => { resolve = r; });
    const pending = $("writeIdea").onclick();
    await $("writeIdea").onclick();
    await ctx.doGenerate();
    change();
    resolve({prompt:"过时结果"});
    await pending;
    assert.equal($("promptInput").value, "用户的新想法");
    assert.match($("rewriteStatus").textContent, /变化/);
    assert.equal($("writeIdea").disabled, false);
  }
  assert.deepEqual(calls.map(c => c.url), Array(3).fill("/api/prompt-draft"));
});

test("SD 同写正负词只用一次请求，异常不替换任一栏，负面词可单独按文本生成", async () => {
  const {ctx, $, calls, state, responses} = await studio();
  connectWriter(ctx, state);
  ctx.setMode("image");
  chooseImageEngine($, "sdxl");
  assert.equal($("pairOption").classList.hidden, false);
  $("writePair").checked = true;
  $("writePair").onchange();
  responses["/api/prompt-draft"] = {prompt:"sunny morning", negative_prompt:"fog, blur"};
  await ctx.doRewrite();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].body.kind, "pair");
  assert.equal($("finalPromptInput").value, "sunny morning");
  assert.equal($("sdNegativeInput").value, "fog, blur");
  assert.equal($("imageAdvanced").open, true);
  responses["/api/prompt-draft"] = {prompt:"bad replacement"};
  await ctx.doRewrite();
  assert.equal(calls[1].body.final_prompt, "sunny morning");
  assert.equal($("finalPromptInput").value, "sunny morning");
  assert.equal($("sdNegativeInput").value, "fog, blur");
  responses["/api/prompt-draft"] = {prompt:"watermark"};
  await $("writeNegative").onclick();
  assert.equal(calls[2].body.tray, undefined);
  assert.equal(calls[2].body.final_prompt, "sunny morning");
  assert.equal($("sdNegativeInput").value, "watermark");
  assert.equal($("finalPromptInput").value, "sunny morning");
});

test("空白描述直接 AI 分镜、单段改写、共用提示词与批量描述相互独立", async () => {
  const {ctx, $, calls, state, responses} = await studio();
  connectWriter(ctx, state);
  ctx.setMode("text");
  ctx.syncSecondsUI(30);
  responses["/api/rewrite"] = {segments: ["开门", "倒茶", "喝茶"].map(prompt => ({prompt, seconds:10}))};
  await ctx.doRewrite();
  assert.equal(calls[0].body.from_scratch, true);
  assert.equal(calls[0].body.consent, true);
  const middle = $("storyboardList").children[1];
  responses["/api/prompt-draft"] = {prompt:"她端起茶壶，倒出热茶。"};
  await middle.querySelector("button").onclick();
  assert.equal(calls[1].body.previous, "开门");
  assert.equal(calls[1].body.following, "喝茶");
  assert.equal(calls[1].body.index, 1);
  assert.equal(calls[1].body.segment_prompts, undefined);
  assert.deepEqual(Array.from(state.storyboard.segments, s => s.prompt), ["开门","她端起茶壶，倒出热茶。","喝茶"]);
  $("btnClearStoryboard").onclick();
  responses["/api/prompt-draft"] = {prompt:"清晨的茶馆，晨光从窗边照进来。"};
  await $("writeShared").onclick();
  assert.match(ctx.collectRequestPayload().final_prompt, /茶馆/);
  ctx.syncSecondsUI(10);
  $("takesCount").value = "2";
  responses["/api/prompt-draft"] = {prompt:"开门\n泡茶"};
  await $("writeTakes").onclick();
  assert.equal(calls.at(-1).body.count, 2);
  assert.equal($("videoTakes").value, "开门\n泡茶");
  assert.equal(calls.length, 4);
});

function toggleControl($, id, enabled = true) {
  $(id).checked = enabled;
  $(id).onchange();
}

test("分段审核三选一，改为短片、Lite 或生图时不夹带连续镜头规则", async () => {
  const {ctx, $, state, calls, setUrl, responses} = await studio();
  setUrl("https://worker.invalid");
  ctx.setMode("text");
  ctx.syncSecondsUI(30);
  $("promptInput").value = "进店\n点单\n坐下";
  const payload = () => ctx.collectRequestPayload();
  assert.equal(payload().review, undefined);
  assert.equal(payload().review_on_warning, undefined);
  toggleControl($, "reviewWarningInput");
  assert.match($("reviewHint").textContent, /卡帧、循环/);
  assert.equal(payload().review_on_warning, true);
  assert.equal(payload().review, undefined);
  toggleControl($, "reviewInput");
  assert.equal(payload().review_on_warning, undefined);
  assert.equal(payload().review, true);
  toggleControl($, "autoReviewInput");
  assert.equal(payload().review, undefined);
  toggleControl($, "reviewWarningInput");
  $("continuityNotes").value = "  右手端杯\n侧面来光。  ";
  $("continuityNotes").oninput();
  assert.equal(payload().long_take, undefined);
  assert.equal(payload().continuity_notes, "右手端杯\n侧面来光。");
  toggleControl($, "longTakeInput");
  assert.match($("continuitySummary").textContent, /已填要求/);
  assert.match($("reviewHint").textContent, /跳切/);
  responses["/api/generate/video"] = {job:{}};
  await ctx.doGenerate();
  assert.equal(calls[0].body.long_take, true);
  assert.equal(calls[0].body.review_on_warning, true);
  assert.equal(calls[0].body.continuity_notes, "右手端杯\n侧面来光。");
  toggleControl($, "autoDirectInput");
  ctx.syncSecondsUI(150);
  assert.match($("directorCalls").textContent, /10 次/);
  const hidden = () => {
    assert.equal(state.segmented, false);
    assert.equal($("reviewOption").classList.hidden, true);
    for (const key of ["long_take", "continuity_notes", "auto_direct", "director_consent", "review", "review_on_warning"]) {
      assert.equal(payload()[key], undefined);
    }
  };
  $("engineInput").value = "lite";
  $("engineInput").onchange();
  hidden();
  $("engineInput").value = "enhanced";
  ctx.syncSecondsUI(10);
  hidden();
  ctx.syncSecondsUI(30);
  ctx.setMode("image");
  hidden();
  ctx.setMode("text");
  assert.equal(payload().long_take, true);
  assert.equal(payload().review_on_warning, true);
});

test("AI 导演逐次确认剪辑点画面、分镜、模型和费用，取消不提交，切换服务重新确认", async () => {
  const {ctx, $, state, calls, responses, setUrl} = await studio();
  setUrl("https://worker.invalid");
  $("exampleStory").click();
  toggleControl($, "reviewWarningInput");
  toggleControl($, "autoDirectInput");
  const notices = [];
  let accepted = false;
  connectWriter(ctx, state, message => { notices.push(message); return accepted; });
  state.config.rewriter.openai.api_key = "private-key";
  assert.equal(ctx.collectRequestPayload().director_consent, undefined);
  assert.equal(ctx.collectRequestPayload().auto_direct, undefined);
  await ctx.doGenerate();
  assert.equal(calls.length, 0);
  for (const pattern of [/3 帧/, /相邻两段分镜/, /连续性要求/, /llm.invalid/, /test-vision/, /2 次/, /费用/, /重拍另计/]) {
    assert.match(notices[0], pattern);
  }
  accepted = true;
  responses["/api/generate/video"] = {job:{}};
  await ctx.doGenerate();
  const request = calls[0].body;
  assert.equal(request.review_on_warning, true);
  assert.equal(request.auto_direct, true);
  assert.deepEqual(request.director_consent, {provider:"openai", base_url:"https://llm.invalid/v1", model:"test-vision"});
  assert.doesNotMatch(JSON.stringify([request, notices]), /private-key/);
  state.config.rewriter = {provider:"gemini", gemini:{model:"gemini-test", has_key:true}};
  toggleControl($, "reviewInput");
  await ctx.doGenerate();
  assert.match(notices[2], /Google Gemini.*gemini-test/);
  assert.equal(calls[2].body.review, true);
  assert.equal(calls[2].body.review_on_warning, undefined);
  assert.deepEqual(calls[2].body.director_consent, {provider:"gemini", model:"gemini-test"});
  state.config.rewriter.gemini.has_key = false;
  await ctx.doGenerate();
  assert.match($("toasts").children.at(-1).textContent, /API Key/);
  assert.equal(notices.length, 3);
  assert.equal(calls.length, 4);
});

test("项目与标签页草稿仅保存导演偏好，恢复后按当前服务再次确认", async () => {
  const {ctx, $, state, calls, responses, setUrl, cache} = await studio({workspace:true});
  localProjects(responses);
  connectWriter(ctx, state);
  setUrl("https://worker.invalid");
  $("projectName").value = "杯子";
  $("continuityNotes").value = "右手拿杯，袖口两颗扣子。";
  toggleControl($, "longTakeInput");
  toggleControl($, "autoDirectInput");
  toggleControl($, "reviewWarningInput");
  $("exampleStory").click();
  responses["/api/generate/video"] = {job:{}};
  await ctx.doGenerate();
  await $("saveProject").onclick();
  const saved = calls.find(c => c.url === "/api/projects" && c.method === "POST").body;
  assert.equal(saved.draft.autoDirect, true);
  assert.equal(saved.draft.longTake, true);
  assert.equal(saved.draft.reviewOnWarning, true);
  ctx.window.onpagehide();
  for (const text of [JSON.stringify(saved), ...cache.values()]) {
    assert.doesNotMatch(text, /llm.invalid|worker.invalid|test-vision|director_consent|director_target|expected_provider/);
  }
  const fresh = await studio({workspace:true, cache});
  assert.equal(fresh.$("continuityNotes").value, "右手拿杯，袖口两颗扣子。");
  assert.equal(fresh.$("storyboardWarning").classList.hidden, true);
  assert.equal(fresh.$("continuityOptions").open, true);
  fresh.setUrl("https://worker.invalid");
  fresh.state.config.rewriter.gemini.model = "new-model";
  fresh.ctx.confirm = msg => { assert.match(msg, /new-model/); return false; };
  await fresh.ctx.doGenerate();
  assert.equal(fresh.calls.length, 0);
  $("newProject").onclick();
  for (const id of ["longTakeInput", "reviewWarningInput", "autoDirectInput"]) assert.equal($(id).checked, false);
  assert.equal($("continuityNotes").value, "");
  $("projectSelect").value = "abc";
  await $("projectSelect").onchange();
  for (const id of ["longTakeInput", "reviewWarningInput", "autoDirectInput"]) assert.equal($(id).checked, true);
});

test("连续性要求参与 AI 分镜和单段草稿，改动后请先核对，草稿不授权自动续写", async () => {
  const {ctx, $, state, calls, responses, setUrl} = await studio();
  setUrl("https://worker.invalid");
  ctx.setMode("text");
  ctx.syncSecondsUI(30);
  toggleControl($, "longTakeInput");
  toggleControl($, "autoDirectInput");
  $("continuityNotes").value = "主角向右走。";
  const notices = [];
  connectWriter(ctx, state, msg => { notices.push(msg); return true; });
  responses["/api/rewrite"] = {segments: ["开门", "倒茶", "喝茶"].map(prompt => ({prompt, seconds:10}))};
  await ctx.doRewrite();
  const shot = $("storyboardList").children[1].querySelector("button");
  responses["/api/prompt-draft"] = {prompt:"她端起茶壶，倒出热茶。"};
  await shot.onclick();
  assert.equal(calls.length, 2);
  for (const request of calls) {
    assert.equal(request.body.continuity_notes, "主角向右走。");
    assert.equal(request.body.long_take, true);
    assert.equal(request.body.auto_direct, undefined);
    assert.equal(request.body.director_consent, undefined);
  }
  for (const notice of notices) {
    assert.match(notice, /连续镜头设置与要求/);
    assert.doesNotMatch(notice, /额外调用/);
  }
  $("continuityNotes").value = "主角穿绿裙。";
  $("continuityNotes").oninput();
  assert.equal($("storyboardWarning").classList.hidden, false);
  await shot.onclick();
  await ctx.doGenerate();
  assert.equal(calls.length, 2);
  $("keepStoryboard").onclick();
  assert.equal($("storyboardWarning").classList.hidden, true);
  toggleControl($, "longTakeInput", false);
  assert.equal($("storyboardWarning").classList.hidden, false);
  toggleControl($, "longTakeInput", true);
  toggleControl($, "autoDirectInput", false);
  assert.equal($("storyboardWarning").classList.hidden, true);
  responses["/api/generate/video"] = {job:{}};
  await ctx.doGenerate();
  assert.equal(calls[2].body.continuity_notes, "主角穿绿裙。");
  assert.equal(calls[2].body.segment_prompts[1], "她端起茶壶，倒出热茶。");
  assert.equal(calls[2].body.auto_direct, undefined);
});

test("连续性要求拒绝编号、台词标签和过长文字，避免误发给模型", async () => {
  const {ctx, $, state, calls, setUrl} = await studio();
  connectWriter(ctx, state);
  setUrl("https://worker.invalid");
  ctx.syncSecondsUI(30);
  for (const text of ["@图片1", "<Subject 1>", "<Picture 2>", "<d>早</d>", "字".repeat(501)]) {
    $("continuityNotes").value = text;
    await ctx.doGenerate();
    await ctx.doRewrite();
    await $("writeIdea").onclick();
    assert.equal($("continuityOptions").open, true);
    assert.equal($("continuityNotes").focused, true);
  }
  assert.equal(calls.length, 0);
});

test("调整连续性设置后不套用正在返回的旧分镜", async () => {
  const {ctx, $, state, responses} = await studio();
  connectWriter(ctx, state);
  ctx.syncSecondsUI(30);
  let done;
  responses["/api/rewrite"] = new Promise(resolve => { done = resolve; });
  const pending = ctx.doRewrite();
  toggleControl($, "longTakeInput");
  done({segments: ["开门", "倒茶", "喝茶"].map(prompt => ({prompt, seconds:10}))});
  await pending;
  assert.equal(state.storyboard, null);
  assert.match($("rewriteStatus").textContent, /已变化/);
});

test("AI 导演工作时可停止后续，暂停显示原因，查看分镜支持原稿和实际稿对照", async () => {
  const {ctx, $, calls, responses} = await studio();
  const job = {
    id:"movie", status:"directing", mode:"text", segment_index:0, auto_direct:true, long_take:true,
    director_target:{provider:"gemini", model:"test-model"}, continuity_notes:"深色袖口",
    segments:[{seconds:8,prompt:"进店",file:"first.mp4"}, {seconds:8,prompt:"落座"}]
  };
  responses["/api/jobs"] = {jobs:[job]};
  const card = () => $("jobList").children[0];
  const action = label => card().querySelector(".job-actions").children.find(a => a.textContent === label);
  await ctx.loadJobs();
  assert.equal(action("删除"), undefined);
  assert.match(card().markup, /AI 导演衔接中/);
  assert.match(card().markup, /连续长镜头/);
  ctx.confirm = text => { assert.match(text, /计费/); return false; };
  await action("停止后续").onclick();
  assert.equal(calls.length, 1);
  ctx.confirm = () => true;
  await action("停止后续").onclick();
  assert.equal(calls[1].url, "/api/jobs/movie/cancel");
  Object.assign(job, {status:"review", review_reason:"director_error", review_message:"未能衔接，<已保留>原稿。"});
  await ctx.loadJobs();
  assert.match(card().markup, /AI 导演已暂停/);
  assert.match(card().markup, /&lt;已保留&gt;/);
  Object.assign(job, {review_reason:"warning", review_message:"请核对动作。"});
  await ctx.loadJobs();
  assert.match(card().markup, /异常待审核/);
  assert.match(card().markup, /请核对动作/);
  Object.assign(job, {status:"done", review_message:undefined, review_reason:undefined});
  Object.assign(job.segments[1], {original_prompt:"落座", prompt:"向左转身后坐下"});
  await ctx.loadJobs();
  action("查看分镜").onclick();
  assert.match($("promptJobParams").textContent, /深色袖口/);
  assert.match($("promptJobParams").textContent, /test-model/);
  assert.equal($("comparePrompts").classList.hidden, false);
  assert.doesNotMatch($("promptModalBody").textContent, /落座/);
  $("comparePrompts").click();
  assert.match($("promptModalBody").textContent, /原稿\n落座\n\n当前分镜\n向左转身后坐下/);
  $("comparePrompts").click();
  assert.doesNotMatch($("promptModalBody").textContent, /落座/);
  responses["/api/jobs"] = {jobs:[{id:"other", status:"done", mode:"text", prompt:"其它任务"}]};
  await ctx.loadJobs();
  action("提示词").onclick();
  assert.equal($("comparePrompts").classList.hidden, true);
  assert.equal($("promptModalBody").textContent, "其它任务");
});

test("恢复自动导演会提示额外费用，重拍段下载后先停下供审核", async () => {
  const {ctx, $, calls, responses} = await studio();
  const job = {id:"lost", status:"error", retry_stage:"download", remote_output:{filename:"part.mp4"},
    auto_direct:true, director_target:{provider:"openai",base_url:"https://ai.invalid",model:"vision"},
    segment_index:0, segments:[{},{}], colab_url:"https://worker.invalid"};
  responses["/api/jobs"] = {jobs:[job]};
  const action = label => $("jobList").children[0].querySelector(".job-actions").children.find(a => a.textContent === label);
  await ctx.loadJobs();
  const notices = [];
  ctx.confirm = msg => { notices.push(msg); return false; };
  await action("重试下载").onclick();
  await action("查找原任务").onclick();
  assert.equal(notices.length, 2);
  for (const msg of notices) assert.match(msg, /ai.invalid.*vision.*计费/);
  assert.ok(calls.every(c => c.method === "GET"));
  job.pause_after_retake = true;
  await ctx.loadJobs();
  await action("重试下载").onclick();
  assert.equal(notices.length, 2);
  assert.ok(calls.some(c => c.url === "/api/jobs/lost/retry"));
});

test("任务轮询复用 ETag，未变化时不读响应体、不重绘，隐藏页面暂停轮询", async () => {
  const { ctx, state, $ } = await studio();
  const sent = [];
  let renders = 0, parsed = 0;
  const render = ctx.renderJobs;
  ctx.renderJobs = () => { ++renders; render(); };
  ctx.fetch = async (url, options) => {
    assert.equal(url, "/api/jobs");
    const tag = options.headers["If-None-Match"];
    sent.push(tag);
    if (tag) return { status: 304, ok: false, async json() { ++parsed; } };
    return {
      ok: true, status: 200, headers: { get: () => '"v1"' },
      async json() { ++parsed; return { jobs: [{ id: "done", status: "done" }] }; },
    };
  };
  await ctx.loadJobs();
  const saved = state.jobs;
  await ctx.loadJobs(true);
  assert.equal(state.jobs, saved);
  assert.equal(parsed, 1);
  assert.equal(renders, 1);
  assert.equal($("jobsCount").textContent, "1 条记录");
  ctx.document.hidden = true;
  await ctx.loadJobs(true);
  await ctx.loadJobs();
  assert.equal(renders, 2);
  assert.deepEqual(sent, [undefined, '"v1"', undefined]);
});

test("轮询中触发主动刷新时补一次完整读取，失败后不留过期状态", async () => {
  const { ctx, $ } = await studio();
  const sent = [];
  let finish;
  ctx.fetch = async (_url, options) => {
    sent.push(options.headers["If-None-Match"]);
    if (sent.length === 2) return new Promise(resolve => { finish = resolve; });
    if (sent.length === 4) throw new Error("offline");
    return { ok: true, headers: { get: () => '"v2"' }, json: async () => ({ jobs: [] }) };
  };
  await ctx.loadJobs();
  const polling = ctx.loadJobs(true);
  await ctx.loadJobs();
  await ctx.loadJobs();
  assert.equal(sent.length, 2);
  finish({ status: 304, ok: false });
  await polling;
  assert.deepEqual(sent, [undefined, '"v2"', undefined]);
  await ctx.loadJobs(true);
  assert.match($("jobsCount").textContent, /刷新失败/);
  await ctx.loadJobs(true);
  assert.deepEqual(sent.slice(-2), ['"v2"', undefined]);
  assert.equal($("jobsCount").textContent, "0 条记录");
});

const refsApi = "/api/references/check";
const videoApi = "/api/generate/video";

function mockReport(warning = false) {
  return {max_files: 12, max_seconds: 15, takes: [{
    peak_files: 2, durations: {video: 19}, warnings: warning ? ["建议减少至少 4 秒。"] : [],
    references: [
      {id: "v", name: "a.mp4", label: "<Video 1>", tag: "@视频2", kind: "video", seconds: 12},
      {id: "b", name: "b.mp4", label: "<Video 2>", tag: "@视频1", kind: "video", seconds: 7},
    ],
  }]};
}

async function referenceStudio() {
  const v = {id: "v", kind: "video", name: "a.mp4", file: "v_a.mp4", duration: 12};
  const b = {id: "b", kind: "video", name: "b.mp4", file: "b_b.mp4", duration: 7};
  const env = await studio({workspace: true, references: true, assets: [v, b]});
  const {ctx, $, state, setUrl, responses} = env;
  ctx.confirm = () => true;
  setUrl("https://worker.invalid");
  state.tray = [{id: "b"}, {id: "v"}];
  $("promptInput").value = "@视频2 接 @视频1";
  ctx.renderTray();
  responses[refsApi] = mockReport(true);
  responses[videoApi] = {job: {task: "Ref2VA"}};
  return env;
}

test("断开算力也能预览实际引用，核对时只发送本地所需字段", async () => {
  const {calls, $, setUrl} = await referenceStudio();
  setUrl("");
  $("finalPromptInput").value = "private final prompt";
  const preview = $("checkRefs").onclick();
  await new Promise(setImmediate);
  assert.equal($("refsDialog").open, true);
  assert.equal($("refsSubmit").classList.contains("hidden"), true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, refsApi);
  assert.equal(calls[0].body.prompt, "@视频2 接 @视频1");
  assert.equal(calls[0].body.final_prompt, undefined);
  assert.equal(calls[0].body.colab_url, undefined);
  const row = $("refsList").children[0].children[2];
  assert.equal(row.children[0].children[0].textContent, "@视频2 → <Video 1>");
  $("refsDialog").close();
  await preview;
  assert.equal(calls.length, 1);
});

test("超限时先核对，关闭即取消，确认后仅提交一次", async () => {
  const {ctx, calls, $} = await referenceStudio();
  for (const accept of [false, true]) {
    calls.length = 0;
    const pending = ctx.doGenerate();
    await new Promise(setImmediate);
    assert.equal($("refsDialog").open, true);
    assert.equal($("refsSubmit").classList.contains("hidden"), false);
    await ctx.doGenerate();
    assert.deepEqual(calls.map(c => c.url), [refsApi]);
    if (accept) $("refsSubmit").onclick();
    else $("refsDialog").close();
    await pending;
    assert.equal(calls.filter(c => c.url === videoApi).length, Number(accept));
    assert.equal($("btnGenerate").disabled, false);
  }
});

test("核对期间更换算力地址或素材时不会误发，预检失败也不上传", async () => {
  const {ctx, calls, state, responses, setUrl} = await referenceStudio();
  let finish;
  responses[refsApi] = new Promise(resolve => { finish = resolve; });
  const pending = ctx.doGenerate();
  setUrl("https://other.invalid");
  finish(mockReport());
  await pending;
  responses[refsApi] = () => { state.tray.pop(); return mockReport(); };
  await ctx.doGenerate();
  state.tray.push({id: "v"});
  responses[refsApi] = {ok: false, error: "素材不存在"};
  await ctx.doGenerate();
  assert.deepEqual(calls.map(c => c.url), [refsApi, refsApi, refsApi]);
  responses[refsApi] = mockReport();
  await ctx.doGenerate();
  assert.equal(calls.find(c => c.url === videoApi).body.colab_url, "https://other.invalid");
});

test("从提示进入截取会取消上传，按可用时长预填，显式替换延续批量编号", async () => {
  const {ctx, calls, $, responses, state} = await referenceStudio();
  $("videoTakes").value = "@视频1\n@视频2";
  ctx.syncTakeReferences();
  const pending = ctx.doGenerate();
  await new Promise(setImmediate);
  $("refsList").children[0].children[2].children[1].onclick({stopPropagation() {}});
  await pending;
  assert.equal($("trimDialog").open, true);
  assert.equal($("trimEnd").value, "8");
  assert.equal($("trimReplace").checked, false);
  const player = $("trimPlayer").children[0];
  player.currentTime = 2;
  $("trimSetStart").onclick();
  assert.equal($("trimStart").value, "2");
  await $("trimPlay").onclick();
  assert.equal(player.playing, true);
  player.currentTime = 8.1;
  player.ontimeupdate();
  assert.equal(player.playing, false);
  $("trimEnd").value = 3;
  $("trimEnd").oninput();
  assert.equal($("trimSave").disabled, true);
  $("trimEnd").value = 8;
  $("trimEnd").oninput();
  $("trimReplace").checked = true;
  const url = "/api/assets/v/trim";
  responses[url] = {asset: {id: "new", file: "new.mp4", name: "new", kind: "video", duration: 6}};
  await Promise.all([$("trimSave").onclick(), $("trimSave").onclick()]);
  assert.deepEqual(calls.map(c => c.url), [refsApi, url]);
  assert.deepEqual(calls.at(-1).body, {start: 2, end: 8});
  assert.equal(state.assets.length, 3);
  assert.equal(state.tray[1].id, "new");
  assert.equal(state.takeRefs.Video[1], "new");
  assert.equal($("videoTakes").value, "@视频1\n@视频2");
  assert.equal(ctx.syncTakeReferences(), true);
  assert.equal(player.src, undefined);
});

test("人物声音不自动替换，截取失败保留范围可重试", async () => {
  const {ctx, $, state, responses} = await referenceStudio();
  const sound = {id: "a", name: "voice.wav", file: "voice.wav", kind: "audio", duration: 19};
  const portrait = {id: "hero", kind: "image", name: "hero", character_profile: {name: "A", voice_id: "a"}};
  state.assets = [sound, portrait];
  state.characterId = portrait.id;
  state.tray = [{id: "a"}];
  ctx.renderAssets();
  $("assetList").children[0].children[0].onclick({stopPropagation() {}});
  assert.equal($("trimReplaceRow").classList.contains("hidden"), true);
  assert.equal($("trimEnd").value, "15");
  $("trimReplace").checked = true;
  const url = "/api/assets/a/trim";
  responses[url] = {ok: false, error: "文件不可读"};
  await $("trimSave").onclick();
  assert.equal($("trimError").textContent, "文件不可读");
  assert.equal($("trimDialog").open, true);
  assert.equal($("trimSave").disabled, false);
  responses[url] = {asset: {...sound, id: "new", duration: 15}};
  await $("trimSave").onclick();
  assert.equal($("trimDialog").open, false);
  assert.equal(state.tray[0].id, "a");
  assert.equal(portrait.character_profile.voice_id, "a");
});

test("批量引用按行检查，单条警告取消整批，预检通过后原样提交", async () => {
  const {calls, $, responses} = await referenceStudio();
  $("videoTakes").value = "  @视频2\n\n  全部素材 ";
  const report = mockReport();
  report.takes.push(mockReport(true).takes[0]);
  responses[refsApi] = report;
  const queued = $("queueVideos").onclick();
  await new Promise(setImmediate);
  assert.equal($("refsList").children.length, 2);
  assert.equal($("refsList").children[1].open, true);
  assert.deepEqual(calls[0].body.prompts, ["@视频2", "全部素材"]);
  assert.equal(calls[0].body.prompt, undefined);
  $("refsDialog").close();
  await queued;
  assert.equal(calls.length, 1);
  responses[refsApi].takes[1].warnings = [];
  responses[videoApi + "s"] = {jobs: [{}, {}]};
  await $("queueVideos").onclick();
  assert.deepEqual(calls.find(c => c.url === videoApi + "s").body.prompts, calls[0].body.prompts);
});

test("主描述按 ID 调整编号，移除后拦住生成和改写，重新选回可修复", async () => {
  const {ctx, $, state, calls} = await referenceStudio();
  $("promptInput").value = "跟随 @Video 2";
  $("promptInput").oninput();
  const extend = $("trayItems").children[0].querySelector(".ref-extend");
  extend.checked = true;
  extend.onchange();
  assert.equal($("promptInput").value, "跟随 @Video 1");
  $("trayItems").children[1].querySelector(".btn-icon").onclick();
  assert.equal($("promptRefsWarning").classList.hidden, false);
  assert.match($("promptRefsIssue").textContent, /@Video 1/);
  const unextend = $("trayItems").children[0].querySelector(".ref-extend");
  unextend.checked = false;
  unextend.onchange();
  assert.equal($("promptRefsWarning").classList.hidden, false);
  await ctx.doGenerate();
  await ctx.doRewrite();
  await $("writeIdea").onclick();
  await $("checkRefs").onclick();
  assert.equal(calls.length, 0);
  ctx.onAssetClick(state.assets.find(a => a.id === "v"));
  assert.equal($("promptInput").value, "跟随 @Video 2");
  assert.equal($("promptRefsWarning").classList.hidden, true);
});

test("主描述保留未解决的引用，重开项目和切换模式不会悄悄替换素材", async () => {
  const {ctx, $, calls, responses} = await referenceStudio();
  localProjects(responses);
  $("promptInput").value = "放大 @视频1";
  $("promptInput").oninput();
  $("trayItems").children[0].querySelector(".btn-icon").onclick();
  $("projectName").value = "素材检查";
  await $("saveProject").onclick();
  $("newProject").click();
  $("projectSelect").value = "abc";
  await $("projectSelect").onchange();
  ctx.setMode("image");
  ctx.setMode("ref");
  calls.length = 0;
  await ctx.doGenerate();
  assert.equal(calls.length, 0);
  assert.equal($("promptRefsWarning").classList.hidden, false);
  ctx.confirm = () => false;
  $("relinkPrompt").click();
  assert.equal($("promptRefsWarning").classList.hidden, false);
  ctx.confirm = () => true;
  $("relinkPrompt").click();
  assert.equal($("promptRefsWarning").classList.hidden, true);
  responses[refsApi] = mockReport();
  await ctx.doGenerate();
  assert.deepEqual(calls.find(c => c.url === videoApi).body.tray.map(t => t.id), ["v"]);
});

test("单段最终提示词包含未转换的 @ 标签时不上传其他素材", async () => {
  const {ctx, $, calls} = await referenceStudio();
  $("promptInput").value = "";
  $("finalPromptInput").value = "match @视频2";
  await ctx.doGenerate();
  assert.equal(calls.length, 0);
  assert.equal($("finalPromptDetails").open, true);
  assert.equal($("finalPromptInput").focused, true);
});

test("剪辑另存时创建独立项目，切换到新项目并保留当前创作内容，列表刷新失败不重复提交", async () => {
  const {ctx, $, state, calls, responses, cache} = await studio({workspace: true});
  state.projectId = "old";
  $("projectName").value = "旧项目";
  $("promptInput").value = "镜头跟随主角";
  const edit = {title: "开场", clips: [{id: "first"}]};
  responses["/api/projects"] = ({method}) => {
    if (method === "GET") throw new Error("刷新失败");
    return {project: {id: "new", revision: 1, name: "新剪辑"}};
  };
  await ctx.studioProjects.createWithEdit("新剪辑", edit);
  const posts = calls.filter(c => c.url === "/api/projects" && c.method === "POST");
  assert.equal(posts.length, 1);
  assert.deepEqual(posts[0].body.edit, edit);
  assert.equal(posts[0].body.id, undefined);
  assert.equal(posts[0].body.draft.media.video.prompt, "镜头跟随主角");
  assert.equal(state.projectId, "new");
  assert.equal($("projectName").value, "新剪辑");
  assert.match($("projectStatus").textContent, /已另存/);
  const stored = JSON.parse(cache.get("h3.workspace.v1"));
  assert.equal(stored.id, "new");
  assert.equal(stored.dirty, false);
  assert.equal(JSON.parse(stored.serialized).edit, undefined);
});

test("首次配对前原地址不可达时，提示核对地址和口令", async () => {
  const {ctx, $, responses} = await studio();
  responses["/api/colab/sync"] = {enabled:true, state:"unpaired", url:"https://a.trycloudflare.com"};
  await ctx.refreshTunnelSync();
  assert.match($("tunnelStatus").textContent, /尚未配对.*地址和口令/);
});

test("自动换址只跟随已配对的原地址，保留用户输入及未保存的口令", async () => {
  const {ctx, $, state, responses, calls} = await studio();
  const old = "https://a.trycloudflare.com", url = "https://b.app.lhr.life";
  state.config.colab_url = old;
  responses["/api/colab/sync"] = {enabled:true, state:"ready", previous:[old], url, changed_at:1};
  responses["/api/colab/check"] = {url, gpu:"L4", has_colab_token:true, capabilities:{}};
  $("colabUrlInput").value = "https://manual.invalid";
  await ctx.refreshTunnelSync();
  assert.equal($("colabUrlInput").value, "https://manual.invalid");
  $("colabUrlInput").value = old;
  $("workerToken").value = "draft";
  await ctx.refreshTunnelSync();
  assert.equal($("workerToken").value, "draft");
  assert.equal($("colabUrlInput").value, old);
  $("workerToken").value = "";
  await ctx.refreshTunnelSync();
  assert.equal($("colabUrlInput").value, url);
  assert.equal(state.config.colab_url, url);
  assert.match($("tunnelStatus").textContent, /备用通道就绪/);
  const checks = calls.filter(c=>c.url.endsWith("/check"));
  assert.equal(checks.length, 1);
  const {check_id, ...fields} = checks[0].body;
  assert.match(check_id, /^[a-f0-9]{32}$/);
  assert.deepEqual(fields, {colab_url:url,save:false});
});

test("已验证的新隧道会立即取代旧地址上未响应的自动检测", async () => {
  const {ctx, $, state, responses, calls} = await studio();
  const old = "https://old.trycloudflare.com", url = "https://new.app.lhr.life";
  $("colabUrlInput").value = state.config.colab_url = old;
  responses["/api/colab/sync"] = {enabled:true, state:"ready", previous:[old], url};
  responses["/api/colab/check"] = new Promise(() => {});
  const first = ctx.checkColab(false);
  responses["/api/colab/check"] = {url, gpu:"L4"};
  await ctx.refreshTunnelSync();
  await first;
  assert.equal($("colabUrlInput").value, url);
  assert.equal(state.colabInfo.gpu, "L4");
  assert.equal(calls.filter(c=>c.url.endsWith("/cancel")).length, 1);
  assert.deepEqual(calls.filter(c=>c.url.endsWith("/check")).map(c=>c.body.colab_url), [old, url]);
});
