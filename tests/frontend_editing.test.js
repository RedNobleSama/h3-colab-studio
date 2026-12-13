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
    scrollIntoView(options) { (this.scrolls ??= []).push(options.block); },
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
    sessionStorage: {getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value),
      removeItem: key => storage.delete(key)},
    clearTimeout() {}, setTimeout() {},
    cancelAnimationFrame() {}, requestAnimationFrame(fn) { ctx.frame = fn; },
    loadJobs() { events.push("reload"); }, studioUI: {pane(name) { events.push(name); }},
    toast(message, kind) { events.push(kind); },
    async api(url, options = {}) {
      const action = url.slice("/api/editing/".length);
      assert.equal(url, "/api/editing/" + action);
      assert.equal(options.method || "GET", action === "sources" ? "GET" : "POST");
      const data = options.body && JSON.parse(options.body);
      if (action.startsWith("draft/")) {
        const key = "disk:" + data.project_id;
        if (action === "draft/read") return storage.get(key) ?? {revision: 0, draft: null};
        storage.set(key, {revision: data.revision + 1, draft: data.draft});
        return {...storage.get(key), saved: true};
      }
      calls.push([action, data]);
      if (replies[action]) return replies[action](data);
      if (action === "sources") return {sources};
      if (action === "tasks") return {task: {id: "edited", title: data.title, status: "queued", percent: 0}};
      assert.equal(action, "prepare");
      const clip = sources.find(c => c.source === data.source && c.id === data.id);
      if (!clip) throw new Error("找不到视频");
      return {clip};
    },
  });
  vm.runInContext(read("edit_drafts.js"), ctx);
  vm.runInContext(read("edit_queue.js"), ctx);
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
    ["tasks", {project_id: "p1", title: "晨光", canvas: "portrait_hd", fit: "cover", subtitles: false, clips: [
      {source: "job", id: "abc", stamp: "b1", start: 0, end: 144, muted: false},
      {source: "asset", id: "abc", stamp: "a1", start: 36, end: 120, muted: false},
      {source: "asset", id: "abc", stamp: "a1", start: 120, end: 240, muted: true},
    ]}],
  ]);
  assert.equal($("Dialog").open, false);
  assert.deepEqual(events, ["jobs", "ok"]);
  assert.equal($("Queue").open, true);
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
  replies.tasks = () => { throw new Error("磁盘空间不足"); };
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
  delete replies.tasks;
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
  assert.deepEqual(calls.at(-1), ["tasks", {...recipe, project_id: "p1"}]);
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

test("无效起止点须修正或撤销，连播按选段终点切换，页面隐藏时暂停并取消旧回调", async () => {
  const {$, ctx, add, change} = studio();
  await $("Open").onclick();
  await add(asset);
  change("Seek", "24");
  $("In").onclick();
  change("Seek", "96");
  $("Out").onclick();
  for (const end of ["", "1", "20"]) {
    change("End", end);
    assert.equal($("Export").disabled, true);
    await $("Export").onclick();
    assert.equal($("Dialog").open, true);
    assert.match($("Status").textContent, /至少保留一帧/);
    $("Revert").onclick();
    assert.equal($("End").value, "4");
    assert.equal($("Start").value, "1");
    assert.equal($("Export").disabled, false);
  }
  await add(job);
  change("Mute", true);
  $("Sequence").onclick();
  await Promise.resolve();
  const video = $("Video");
  assert.equal(video.src, asset.url);
  assert.deepEqual($("Frame").scrolls, ["nearest"]);
  assert.equal(video.currentTime, 1);
  video.currentTime = 4;
  ctx.frame();
  await Promise.resolve();
  assert.equal(video.src, job.url);
  assert.deepEqual($("Frame").scrolls, ["nearest"]);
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

test("按分镜打开成片，比较接缝只影响播放，手动裁剪后能撤销并保存", async () => {
  const {$, ctx, replies, calls, storage} = studio();
  const series = {...job, status: "done", local_file: "series.mp4", segmented: true,
    segments: [{frames: 72, prompt: "推门"}, {frames: 72, prompt: "坐下"}]};
  ctx.state.jobs = [series];
  const plan = {title: "分镜剪辑", canvas: "original", fit: "contain", subtitles: true,
    clips: [0, 72].map(start => ({source: "job", id: job.id, stamp: job.stamp, start, end: start + 72, muted: false}))};
  replies.storyboard = ({id}) => {
    assert.equal(id, series.id);
    return {recipe: plan, clip: job};
  };
  replies.scan = () => ({seams: [{right: 1, frames: 24, can_trim: true}]});
  const actions = element();
  ctx.studioEditing.addActions(series, actions);
  assert.equal(actions.children[0].textContent, "按分镜剪辑");
  await actions.children[0].onclick();
  assert.match($("List").children[1].children[0].title, /分镜 2.*坐下/);
  await $("Scan").onclick();
  assert.deepEqual(calls.at(-1), ["scan", {clips: plan.clips}]);
  const controls = $("Matches").children[0].children;
  for (const [option, start] of [["原接缝", 3], ["去重预览", 4]]) {
    controls.find(b => b.textContent === option).onclick();
    await Promise.resolve();
    assert.equal($("Video").currentTime, 1);
    $("Video").currentTime = 3;
    ctx.frame();
    assert.equal($("Video").currentTime, start);
    assert.match($("Total").textContent, /总长 6 秒/);
  }
  assert.deepEqual($("Frame").scrolls, ["nearest", "nearest"]);
  controls.find(b => b.textContent === "裁掉重复").onclick();
  assert.equal($("Seams").hidden, true);
  assert.equal($("Start").value, "4");
  assert.match($("Total").textContent, /总长 5 秒/);
  await ctx.studioEditDrafts.flush();
  assert.equal(storage.get("disk:p1").draft.clips[1].start, 96);
  $("Undo").onclick();
  assert.equal($("Start").value, "3");
  assert.match($("Total").textContent, /总长 6 秒/);
  replies.scan = () => ({seams: [{right: 1, frames: 72, can_trim: false}]});
  await $("Scan").onclick();
  assert.equal($("Matches").children[0].children.some(b => b.textContent === "裁掉重复"), false);
  replies.scan = () => ({seams: [{right: 1, frames: null, can_trim: false}]});
  await $("Scan").onclick();
  assert.match($("ScanNote").textContent, /无法检查/);
});

test("暂时读取失败可原位重试，替换来源须确认，重新关联保留原切点和静音", async () => {
  const {$, add, change, replies, ctx, calls} = studio();
  await $("Open").onclick();
  await add(asset);
  change("Start", "2");
  change("End", "7");
  change("Mute", true);
  $("Dialog").close();
  replies.prepare = () => { throw new Error("读取失败"); };
  await $("Open").onclick();
  assert.match($("Reason").textContent, /暂时/);
  assert.equal($("Export").disabled, true);
  delete replies.prepare;
  await $("Retry").onclick();
  assert.equal($("Mute").checked, true);
  assert.equal($("Start").value, "2");
  assert.equal($("End").value, "7");
  $("Dialog").close();

  replies.prepare = () => ({clip: {...asset, stamp: "new"}});
  await $("Open").onclick();
  assert.match($("Reason").textContent, /已变化/);
  await $("Retry").onclick();
  assert.equal($("Export").disabled, true);
  ctx.confirm = () => false;
  await $("Replace").onclick();
  assert.equal($("Export").disabled, true);
  ctx.confirm = () => true;
  replies.prepare = () => ({clip: {...asset, stamp: "new", frames: 140}});
  await $("Replace").onclick();
  assert.match($("Status").textContent, /短于原终点/);
  assert.equal($("Export").disabled, true);
  replies.prepare = () => ({clip: {...asset, stamp: "new"}});
  await $("Replace").onclick();
  await $("Export").onclick();
  assert.deepEqual(calls.at(-1)[1].clips, [{source: "asset", id: "abc", stamp: "new", start: 48, end: 168, muted: true}]);
});

test("直接输入越界时间时即禁止后台提交，修正后才使用新范围", async () => {
  const {$, add, change, calls} = studio();
  await $("Open").onclick();
  await add(asset);
  change("Start", "2");
  $("End").value = "1";
  $("End").oninput();
  await $("Export").onclick();
  assert.equal(calls.some(([action]) => action === "tasks"), false);
  $("End").value = "3";
  $("End").oninput();
  await $("Export").onclick();
  assert.equal(calls.at(-1)[1].clips[0].end, 72);
});

function retakeStudio() {
  const original = {...job, status: "done", local_file: "old.mp4", segmented: true, extend: {frames: 24},
    segments: [{file: "a.mp4", frames: 48, prompt: "进店"}, {file: "b.mp4", frames: 72, prompt: "微笑"}]};
  const version = {...original, id: "v2", stamp: "new", local_file: "new.mp4", url: "/media/outputs/new.mp4",
    parent_id: original.id, retake_only: true, original_take_file: "b.mp4", retake_from: 1,
    segments: [original.segments[0], {file: "c.mp4", frames: 72, prompt: "挥手"}]};
  const env = studio({sources: [original, version]});
  const {ctx, replies} = env;
  const reviews = [];
  ctx.studioReview = {openSingle(...args) { reviews.push(args); return true; }};
  ctx.state.jobs = [original, version];
  replies.storyboard = ({id}) => {
    const clip = [original, version].find(j => j.id === id);
    const clips = [[0,24], [24,72], [72,144]].map(([start, end]) =>
      ({source: "job", id, stamp: clip.stamp, start, end, muted: false}));
    return {clip, recipe: {clips, title: "咖啡店", canvas: "original", fit: "contain", subtitles: true}};
  };
  const actions = element();
  ctx.studioEditing.addActions(original, actions);
  return {...env, original, version, reviews, split: () => actions.children[0].onclick()};
}

test("延伸原片和跨分镜选段不提供重拍；调整顺序和切点后按原分镜打开并先存草稿", async () => {
  const {$, split, row, change, reviews, storage, original} = retakeStudio();
  await split();
  assert.equal($("Shot").hidden, true);
  $("Track").children[1].onclick();
  change("End", "4");
  assert.equal($("Shot").hidden, true);
  $("Undo").onclick();
  row(2, "↑").onclick();
  change("Start", "3.5");
  change("Mute", true);
  assert.equal($("Shot").hidden, false);
  assert.match($("ShotInfo").textContent, /分镜 2.*完整 3 秒/);
  await $("Retake").onclick();
  assert.equal($("Dialog").open, false);
  assert.deepEqual(reviews, [[original, 1]]);
  const saved = storage.get("disk:p1").draft.clips;
  assert.equal(saved[1].start, 84);
  assert.equal(saved[1].muted, true);
  assert.equal(saved[2].start, 24);
});

test("重拍草稿保存失败或输入无效时留在剪辑窗口", async () => {
  const {$, split, change, ctx, reviews} = retakeStudio();
  await split();
  $("Track").children[2].onclick();
  change("Start", "6");
  assert.equal($("Retake").disabled, true);
  assert.equal($("UseVersion").disabled, true);
  $("Revert").onclick();
  ctx.studioEditDrafts.flush = async () => false;
  await $("Retake").onclick();
  assert.equal(reviews.length, 0);
  assert.equal($("Dialog").open, true);
  assert.match($("Status").textContent, /草稿保存/);
});

test("仅列出当前镜头已通过且实际更换的重拍版，换用时保留当前选段范围和静音，可撤销", async () => {
  const {$, split, ctx, version, original, change, storage, calls} = retakeStudio();
  ctx.state.jobs = [original, {...version, id: "other", parent_id: "other"},
    {...version, id: "other_shot", retake_from: 0}, {...version, id: "old", segments: original.segments},
    {...version, id: "pending", status: "review"}, {...version, id: "normal", retake_only: false}];
  await split();
  $("Track").children[2].onclick();
  assert.equal($("Versions").hidden, true);
  ctx.state.jobs.push(version);
  ctx.studioEditing.refreshRetakes();
  assert.equal($("Versions").hidden, false);
  assert.deepEqual($("Version").children.map(o => o.value), [version.id]);
  change("Start", "4");
  change("End", "5");
  change("Mute", true);
  ctx.confirm = () => false;
  await $("UseVersion").onclick();
  assert.equal($("Video").src, original.url);
  ctx.confirm = () => true;
  await $("UseVersion").onclick();
  assert.equal($("Video").src, version.url);
  assert.equal($("Video").muted, true);
  await ctx.studioEditDrafts.flush();
  const saved = storage.get("disk:p1").draft.clips;
  assert.deepEqual(saved.map(c => c.id), [original.id, original.id, version.id]);
  assert.deepEqual(saved[2], {source: "job", id: version.id, stamp: "new", start: 96, end: 120, muted: true});
  $("Undo").onclick();
  assert.equal($("Video").src, original.url);
  assert.ok(calls.every(([action]) => ["sources", "storyboard"].includes(action)));
});

test("新版分镜帧数改变时拒绝替换并保留原选段", async () => {
  const {$, split, original, replies} = retakeStudio();
  await split();
  $("Track").children[2].onclick();
  const previous = replies.storyboard;
  replies.storyboard = data => {
    const result = previous(data);
    result.recipe.clips[2].start++;
    return result;
  };
  await $("UseVersion").onclick();
  assert.match($("Status").textContent, /切点/);
  assert.equal($("Video").src, original.url);
  assert.equal($("Undo").disabled, true);
});

test("未关联项目的剪辑可另存，保存失败仍保留切点，提交中防止重复创建", async () => {
  const {$, ctx, add, change} = studio({projectId: null});
  await $("Open").onclick();
  assert.equal($("Copy").disabled, true);
  await add(asset);
  change("Start", "2");
  change("Mute", true);
  change("Title", "开场");
  assert.equal($("Copy").disabled, false);
  $("Copy").onclick();
  assert.equal($("CopyName").value, "开场");
  $("CopyCancel").onclick();
  assert.equal($("CopyDialog").open, false);
  assert.equal($("Dialog").open, true);
  $("Copy").onclick();
  const submit = () => $("CopyForm").onsubmit({preventDefault() {}});
  $("CopyName").value = "  ";
  await submit();
  assert.match($("CopyError").textContent, /名称/);
  $("CopyName").value = " 新项目 ";
  ctx.studioProjects = {async createWithEdit() { throw new Error("写入失败"); }};
  await submit();
  assert.match($("CopyError").textContent, /写入失败/);
  assert.equal($("CopyDialog").open, true);
  assert.equal($("CopySubmit").disabled, false);
  const copies = [];
  let finish;
  ctx.studioProjects.createWithEdit = (name, edit) => {
    copies.push([name, edit]);
    return new Promise(resolve => { finish = resolve; });
  };
  const first = submit();
  assert.equal($("CopyCancel").disabled, true);
  await submit();
  assert.equal(copies.length, 1);
  assert.equal(copies[0][0], "新项目");
  assert.deepEqual(JSON.parse(JSON.stringify(copies[0][1].clips)), [
    {id: "abc", source: "asset", stamp: "a1", start: 48, end: 240, muted: true},
  ]);
  finish();
  await first;
  assert.equal($("Dialog").open, false);
  assert.equal($("CopyDialog").open, false);
  assert.equal(ctx.$("projectDialog").open, true);
});

test("撤销和重做保留所选片段、切点和静音，不回退成片设置，保存的也是当前显示的版本", async () => {
  const {$, ctx, add, change, row, storage} = studio();
  await $("Open").onclick();
  assert.equal($("Undo").disabled, true);
  assert.equal($("Redo").disabled, true);
  await add(asset);
  change("Start", "2");
  await add(job);
  change("Mute", true);
  row(1, "↑").onclick();
  $("Clear").onclick();
  assert.equal($("List").children.length, 0);
  $("Undo").onclick();
  assert.equal($("Video").src, job.url);
  assert.equal($("Mute").checked, true);
  assert.equal($("Track").children[0].className, "current");
  $("Undo").onclick();
  assert.equal($("Track").children[1].className, "current");
  $("Undo").onclick();
  assert.equal($("Mute").checked, false);
  $("Undo").onclick();
  assert.equal($("Start").value, "2");
  $("Undo").onclick();
  assert.equal($("Start").value, "0");
  $("Reset").onclick();  // Already showing the whole clip.
  change("Title", "片尾");
  change("Canvas", "portrait");
  change("Fit", "cover");
  change("Subs", false);
  assert.equal($("Redo").disabled, false);
  for (let i = 0; i < 4; i++) $("Redo").onclick();
  assert.equal($("Track").children[0].className, "current");
  assert.equal($("Video").muted, true);
  await ctx.studioEditDrafts.flush();
  assert.deepEqual(storage.get("disk:p1").draft, {
    title: "片尾", canvas: "portrait", fit: "cover", subtitles: false,
    clips: [
      {source: "job", id: "abc", stamp: "b1", start: 0, end: 144, muted: true},
      {source: "asset", id: "abc", stamp: "a1", start: 48, end: 240, muted: false},
    ],
  });
  $("Redo").onclick();
  assert.equal($("List").children.length, 0);
  assert.equal($("Redo").disabled, true);
  $("Undo").onclick();
  change("Mute", false);
  assert.equal($("Redo").disabled, true);
  $("Redo").onclick();
  assert.equal($("List").children.length, 2);
});

test("片段操作最多回退三十步，重新打开或切换项目后不保留本次撤销和重做记录", async () => {
  const {$, add, ctx, change} = studio();
  await $("Open").onclick();
  await add(asset);
  for (let frame = 1; frame <= 35; frame++) change("Start", String(frame / 24));
  for (let i = 0; i < 35; i++) $("Undo").onclick();
  assert.equal($("Undo").disabled, true);
  assert.equal($("Seek").value, 5);
  for (let i = 0; i < 30; i++) $("Redo").onclick();
  assert.equal($("Redo").disabled, true);
  assert.equal($("Seek").value, 35);
  $("Undo").onclick();
  $("Dialog").close();
  await $("Open").onclick();
  assert.equal($("Seek").value, 34);
  assert.equal($("Undo").disabled, true);
  assert.equal($("Redo").disabled, true);
  change("Mute", true);
  $("Undo").onclick();
  $("Dialog").close();
  ctx.state.projectId = "p2";
  await $("Open").onclick();
  assert.equal($("Redo").disabled, true);
  assert.equal($("List").children.length, 0);
});

test("片段快捷键只在可编辑状态生效，不接管输入、组合键、其他弹窗和浏览器快捷键", async () => {
  const {$, add, replies, change} = studio();
  const target = {closest: selector => selector === "dialog" ? $("Dialog") : null};
  function press(overrides = {}) {
    let prevented = false;
    $("Dialog").onkeydown({target, key: "z", ctrlKey: true, metaKey: false, shiftKey: false,
      preventDefault() { prevented = true; }, ...overrides});
    return prevented;
  }
  await $("Open").onclick();
  assert.equal(press(), false);
  await add(asset);
  change("Start", "1");
  for (const ignored of [
    {defaultPrevented: true}, {isComposing: true}, {ctrlKey: false}, {altKey: true}, {key: "a"},
    {target: {...target, isContentEditable: true}}, {target: {closest: () => $("Start")}},
    {target: {closest: selector => selector === "dialog" ? $("CopyDialog") : null}},
  ]) assert.equal(press(ignored), false);
  assert.equal($("Start").value, "1");
  assert.equal(press(), true);
  assert.equal($("Start").value, "0");
  assert.equal(press({key: "Y", metaKey: true, ctrlKey: false}), false);
  assert.equal(press({key: "y"}), true);
  assert.equal($("Start").value, "1");
  assert.equal(press({ctrlKey: false, metaKey: true}), true);
  assert.equal(press({ctrlKey: false, metaKey: true, shiftKey: true, key: "Z"}), true);
  assert.equal(press(), true);
  assert.equal(press({shiftKey: true, key: "Z"}), true);
  change("Start", "99");
  assert.equal(press(), false);
  $("Revert").onclick();
  let finish;
  replies.prepare = () => new Promise(resolve => { finish = resolve; });
  const loading = add(job);
  assert.equal(press(), false);
  finish({clip: job});
  await loading;
  assert.equal(press(), true);
  assert.equal($("Start").value, "1");
  $("Dialog").close();
  assert.equal(press(), false);
});
