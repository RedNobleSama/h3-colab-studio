// Run with node --test tests/frontend_editing.test.js. No browser or remote services.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const read = name => fs.readFileSync(path.join(__dirname, "../h3_studio/static", name), "utf8");
const script = read("editing.js"), html = read("index.html");
const asset = {source: "asset", id: "abc", title: "山", stamp: "a1", url: "/media/library/a.mp4",
  width: 640, height: 360, frames: 240, duration: 10, has_audio: true};
const job = {...asset, source: "job", title: "海", stamp: "b1", url: "/media/outputs/b.mp4",
  project_id: "p1", width: 360, height: 640, frames: 144, duration: 6, has_subtitles: true};

function element() {
  const classes = new Set();
  return {
    style: {}, children: [], value: "", textContent: "", open: false,
    classList: {toggle: (name, enabled) => enabled ? classes.add(name) : classes.delete(name),
      contains: name => classes.has(name)},
    replaceChildren() { this.children = []; },
    append(...items) { this.children.push(...items); },
    appendChild(item) { this.append(item); },
    add(item) { this.append(item); },
    setAttribute(name, value) { this[name] = value; },
    getAttribute(name) { return this[name]; },
    removeAttribute(name) { delete this[name]; },
    showModal() { this.open = true; },
    close() { this.open = false; this.onclose?.(); },
    pause() {}, load() {}, async play() {},
  };
}

function studio({storage = new Map(), projectId = "p1", sources = [asset, job]} = {}) {
  const controls = {}, calls = [], replies = {}, events = [];
  const byId = id => {
    assert.ok(html.includes('id="' + id + '"'), id);
    return controls[id] ??= element();
  };
  const $ = name => byId("edit" + name);
  const ctx = vm.createContext({
    $: byId, state: {projectId}, confirm: () => true,
    document: {createElement: element, addEventListener(name, fn) { this["on" + name] = fn; }},
    Option: class { constructor(text, value) { Object.assign(this, {text, value}); } },
    sessionStorage: {getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value)},
    cancelAnimationFrame() {}, requestAnimationFrame(fn) { ctx.frame = fn; },
    loadJobs() { events.push("reload"); }, studioUI: {pane(name) { events.push(name); }},
    toast(message, kind) { events.push(kind); },
    async api(url, options = {}) {
      const action = url.slice("/api/editing/".length);
      assert.equal(url, "/api/editing/" + action);
      assert.equal(options.method || "GET", action === "sources" ? "GET" : "POST");
      const data = options.body && JSON.parse(options.body);
      calls.push([action, data]);
      if (replies[action]) return replies[action](data);
      if (action === "sources") return {sources};
      if (action === "export") return {job: {id: "edited"}};
      assert.equal(action, "prepare");
      const clip = sources.find(c => c.source === data.source && c.id === data.id);
      if (!clip) throw new Error("找不到视频");
      return {clip};
    },
  });
  vm.runInContext(script, ctx);
  ctx.studioEditing.init();
  const add = async item => {
    $("Source").value = item.source + ":" + item.id;
    await $("Add").onclick();
  };
  const change = (name, value) => {
    const field = $(name);
    field[typeof value === "boolean" ? "checked" : "value"] = value;
    (field.onchange || field.oninput)();
  };
  const row = (index, label) => $("List").children[index].children.find(b => b.textContent === label);
  return {$, add, change, row, calls, replies, ctx, events, storage};
}

test("按帧分割、移动和静音，仅提交有序选段与当前项目的输出设置", async () => {
  const {$, add, change, row, calls, events} = studio();
  await $("Open").onclick();
  assert.equal($("Export").disabled, true);
  assert.deepEqual($("Source").children.map(g => g.label), ["当前项目", "素材库"]);
  await add(asset);
  change("Start", "1.5");
  assert.equal($("Split").disabled, true);
  change("Seek", "120");
  assert.equal($("Split").disabled, false);
  $("Split").onclick();
  assert.equal($("Start").value, "5");
  change("Mute", true);
  assert.equal($("Video").muted, true);
  await add(job);
  row(2, "↑").onclick();
  row(1, "↑").onclick();
  assert.match($("Total").textContent, /14\.5 秒.*360 × 640/);
  change("Title", "晨光");
  change("Canvas", "portrait_hd");
  change("Fit", "cover");
  change("Subs", false);
  assert.equal($("Video").style.objectFit, "cover");
  await $("Export").onclick();
  assert.deepEqual(calls, [
    ["sources", undefined], ["prepare", {source: "asset", id: "abc"}], ["prepare", {source: "job", id: "abc"}],
    ["export", {project_id: "p1", title: "晨光", canvas: "portrait_hd", fit: "cover", subtitles: false, clips: [
      {source: "job", id: "abc", stamp: "b1", start: 0, end: 144, muted: false},
      {source: "asset", id: "abc", stamp: "a1", start: 36, end: 120, muted: false},
      {source: "asset", id: "abc", stamp: "a1", start: 120, end: 240, muted: true},
    ]}],
  ]);
  assert.equal($("Dialog").open, false);
  assert.deepEqual(events, ["reload", "jobs", "ok"]);
});

test("切换项目和刷新后独立恢复暂存，重复片段只核对一次来源", async () => {
  const {$, add, change, ctx, storage} = studio();
  await $("Open").onclick();
  await add(asset);
  change("Seek", "48");
  $("Split").onclick();
  change("Mute", true);
  change("Title", "项目一");
  $("Dialog").close();
  ctx.state.projectId = "p2";
  await $("Open").onclick();
  assert.equal($("List").children.length, 0);
  await add(job);
  change("Title", "项目二");
  $("Dialog").close();
  ctx.state.projectId = "p1";
  await $("Open").onclick();
  assert.equal($("Title").value, "项目一");
  const page = studio({storage});
  await page.$("Open").onclick();
  assert.equal(page.$("List").children.length, 2);
  assert.equal(page.calls.filter(([action]) => action === "prepare").length, 1);
  page.$("Track").children[1].onclick();
  assert.equal(page.$("Start").value, "2");
  assert.equal(page.$("Mute").checked, true);
  const other = studio({storage, projectId: "p2"});
  await other.$("Open").onclick();
  assert.equal(other.$("Title").value, "项目二");
  assert.equal(other.$("Video").src, job.url);
});

test("暂存的素材被替换或删除时阻止导出，移除失效段后其余选段仍可用", async () => {
  const page = studio();
  await page.$("Open").onclick();
  await page.add(asset);
  await page.add(job);
  for (const sources of [[{...asset, stamp: "a2"}, job], [job]]) {
    const {$, row} = studio({storage: new Map(page.storage), sources});
    await $("Open").onclick();
    assert.match($("Status").textContent, /来源失效/);
    assert.equal($("Trim").disabled, true);
    assert.equal($("Export").disabled, true);
    assert.equal($("Sequence").disabled, true);
    row(0, "移除").onclick();
    assert.equal($("Video").src, job.url);
    assert.equal($("Export").disabled, false);
  }
});

test("加载视频列表失败时关闭空白编辑器，重试后原草稿仍在", async () => {
  const {$, add, change, events, replies} = studio();
  await $("Open").onclick();
  await add(asset);
  change("End", "3");
  change("Title", "保留的草稿");
  $("Dialog").close();
  replies.sources = () => { throw new Error("列表加载失败"); };
  await $("Open").onclick();
  assert.equal($("Dialog").open, false);
  assert.equal(events.at(-1), "err");
  delete replies.sources;
  await $("Open").onclick();
  assert.equal($("Dialog").open, true);
  assert.equal($("Title").value, "保留的草稿");
  assert.equal($("List").children.length, 1);
  assert.equal($("End").value, "3");
});

test("重复点击只添加和提交一次，导出失败后保留选段并允许重试", async () => {
  const {$, add, change, calls, replies, events} = studio({projectId: null});
  await $("Open").onclick();
  await Promise.all([add(asset), add(asset)]);
  assert.equal($("List").children.length, 1);
  change("End", "2.4");
  replies.export = () => { throw new Error("磁盘空间不足"); };
  const first = $("Export").onclick();
  assert.equal($("Controls").disabled, true);
  await Promise.all([first, $("Export").onclick()]);
  assert.equal(calls.length, 3);
  assert.equal("project_id" in calls[2][1], false);
  assert.equal(calls[2][1].clips[0].end, 58);
  assert.equal($("Dialog").open, true);
  assert.match($("Status").textContent, /磁盘空间不足/);
  assert.equal($("Controls").disabled, false);
  assert.equal($("Export").disabled, false);
  assert.deepEqual(events, []);
  delete replies.export;
  await $("Export").onclick();
  assert.deepEqual(calls[3], calls[2]);
  assert.equal($("Dialog").open, false);
});

test("仅剪辑成片提供重新剪辑，替换已有草稿需确认并沿用当前项目", async () => {
  const {$, add, ctx, calls} = studio();
  await $("Open").onclick();
  await add(asset);
  $("Dialog").close();
  const actions = element();
  const recipe = {title: "上一次剪辑", canvas: "square", fit: "cover", subtitles: false,
    clips: [{source: "job", id: "abc", stamp: "b1", start: 12, end: 96, muted: true}]};
  for (const item of [{mode: "text", edit_recipe: recipe}, {mode: "edit"}, {mode: "edit", edit_recipe: {clips: []}},
    {mode: "edit", project_id: "p2", edit_recipe: recipe}]) ctx.studioEditing.addActions(item, actions);
  assert.deepEqual(actions.children.map(b => b.textContent), ["重新剪辑"]);
  ctx.confirm = () => false;
  await actions.children[0].onclick();
  assert.equal($("Dialog").open, false);
  ctx.confirm = () => true;
  await actions.children[0].onclick();
  assert.equal($("Start").value, "0.5");
  assert.equal($("End").value, "4");
  assert.equal($("Video").muted, true);
  await $("Export").onclick();
  assert.deepEqual(calls.at(-1), ["export", {...recipe, project_id: "p1"}]);
});

test("空素材库可直接导入视频，拒绝非视频文件，刷新来源后追加整段", async () => {
  const sources = [];
  const {$, ctx, calls} = studio({sources});
  ctx.$("guideDialog").showModal();
  await ctx.$("guideEdit").onclick();
  assert.equal(ctx.$("guideDialog").open, false);
  assert.equal($("Add").disabled, true);
  assert.equal($("Import").disabled, false);
  $("File").files = [{name: "图.png"}];
  await $("File").onchange();
  assert.match($("Status").textContent, /请选择/);
  const file = {name: "素材.MP4"};
  ctx.importAsset = async input => {
    assert.equal(input, file);
    sources.push({...asset, has_audio: false});
    return asset;
  };
  ctx.loadAssets = async () => {};
  $("File").files = [file];
  await $("File").onchange();
  assert.deepEqual(calls.map(([name]) => name), ["sources", "sources", "prepare"]);
  assert.equal($("Source").value, "asset:abc");
  assert.equal($("Mute").disabled, true);
  assert.equal($("End").value, "10");
  assert.equal($("Export").disabled, false);
});

test("无效起止点回退，连播按选段终点切换，页面隐藏时暂停并取消旧回调", async () => {
  const {$, ctx, add, change} = studio();
  await $("Open").onclick();
  await add(asset);
  change("Seek", "24");
  $("In").onclick();
  change("Seek", "96");
  $("Out").onclick();
  for (const end of ["", "1", "20"]) {
    change("End", end);
    assert.equal($("End").value, "4");
    assert.equal($("Start").value, "1");
    assert.match($("Status").textContent, /至少保留一帧/);
  }
  await add(job);
  change("Mute", true);
  $("Sequence").onclick();
  await Promise.resolve();
  const video = $("Video");
  assert.equal(video.src, asset.url);
  assert.equal(video.currentTime, 1);
  video.currentTime = 4;
  ctx.frame();
  await Promise.resolve();
  assert.equal(video.src, job.url);
  assert.equal(video.muted, true);
  assert.equal(video.currentTime, 0);
  ctx.document.hidden = true;
  ctx.document.onvisibilitychange();
  assert.equal($("Sequence").textContent, "从头连播");
  video.currentTime = 5;
  ctx.frame();
  assert.equal(+$("Seek").value, 0);
});

test("超过十分钟不能导出，缩短后仍可编辑，十六段时禁止继续追加或分割", async () => {
  const long = {...asset, duration: 601, frames: 601 * 24};
  const {$, add, change, ctx} = studio({sources: [long, job]});
  await $("Open").onclick();
  await add(long);
  assert.equal($("Export").disabled, true);
  change("End", "600");
  assert.equal($("Export").disabled, false);
  change("End", "1");
  for (let i = 1; i < 16; i++) await add(job);
  change("Seek", "12");
  assert.equal($("Add").disabled, true);
  assert.equal($("Import").disabled, true);
  assert.equal($("Split").disabled, true);
  ctx.confirm = () => false;
  $("Clear").onclick();
  assert.equal($("List").children.length, 16);
  ctx.confirm = () => true;
  $("Clear").onclick();
  assert.equal($("List").children.length, 0);
  assert.equal($("Export").disabled, true);
});
