// Isolated autosave, delayed acknowledgements, recovery and tab conflicts.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname, "../h3_studio/static/edit_drafts.js"), "utf8");
const clip = {source: "job", id: "film", stamp: "a".repeat(64), start: 24, end: 48, muted: true};
const blank = {title: "", canvas: "original", fit: "contain", subtitles: true, clips: []};
const recipe = title => ({...blank, title, clips: [{...clip}]});
const plain = value => JSON.parse(JSON.stringify(value));

function studio({drafts = new Map(), storage = new Map()} = {}) {
  const controls = {}, calls = [], reply = {}, timers = new Map(), events = {};
  let sequence = 0;
  const ctx = vm.createContext({
    confirm: () => true,
    $: name => controls[name] ??= {classList: {toggle() {}}},
    document: {hidden: false, addEventListener(name, cb) { events[name] = cb; }},
    addEventListener(name, cb) { events[name] = cb; },
    setTimeout(cb) { timers.set(++sequence, cb); return sequence; },
    clearTimeout(id) { timers.delete(id); },
    sessionStorage: {getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value),
      removeItem: key => storage.delete(key)},
    async api(path, {method, body, keepalive}) {
      const data = JSON.parse(body), action = path.split("/").pop();
      assert.equal(method, "POST");
      assert.equal(path, "/api/editing/draft/" + action);
      calls.push({action, data, keepalive});
      if (reply[action]) return reply[action](data);
      const record = drafts.get(data.project_id) || {revision: 0, draft: null};
      if (action === "read") return record;
      if (data.revision !== record.revision) return {...record, saved: false};
      const stored = {revision: record.revision + 1, draft: data.draft};
      drafts.set(data.project_id, stored);
      return {...stored, saved: true};
    },
  });
  vm.runInContext(script, ctx);
  const tick = () => Promise.all([...timers.values()].map(timer => timer()));
  return {ctx, draft: ctx.studioEditDrafts, $: name => ctx.$("editDraft" + name), calls, drafts,
    storage, tick, reply, timers, events};
}

test("剪辑草稿只暂存尚未确认的范围，合并连续更改，不保留来源路径", async () => {
  const {draft, calls, storage, drafts, tick, timers, $} = studio();
  assert.equal(await draft.load(null), null);
  draft.schedule(blank);
  assert.equal(timers.size, 0);
  draft.schedule(recipe("草稿"));
  const value = recipe("第二版");
  value.clips[0].url = "/media/library/hidden.mp4";
  draft.schedule(value);
  value.clips[0].start = 3;
  assert.equal(timers.size, 1);
  assert.ok(!storage.get("h3.edit.v2.local").includes("hidden"));
  await tick();
  assert.equal(storage.size, 0);
  assert.equal(calls.length, 2);
  assert.deepEqual(calls[1].data, {project_id: null, revision: 0, draft: recipe("第二版")});
  assert.match($("Status").textContent, /已存到本机/);
  const other = studio({drafts});
  assert.deepEqual(plain(await other.draft.load(null)), recipe("第二版"));
  other.draft.schedule(blank);
  assert.equal(await other.draft.flush(), true);
  assert.deepEqual(drafts.get(null), {revision: 2, draft: blank});
});

test("旧标签页草稿迁移并在页面隐藏时立即保存，新项目不复用其他项目草稿", async () => {
  const {draft, calls, drafts, storage, events} = studio({storage: new Map([
    ["h3.edit.v1.a", JSON.stringify(recipe("旧版"))],
  ])});
  assert.deepEqual(plain(await draft.load("a")), recipe("旧版"));
  events.pagehide();
  assert.equal(await draft.flush(), true);
  assert.equal(calls.at(-1).keepalive, true);
  assert.equal(storage.size, 0);
  assert.equal(await draft.load("b"), null);
  draft.schedule(recipe("新项目"));
  assert.equal(await draft.flush(), true);
  assert.equal(drafts.get("a").draft.title, "旧版");
  assert.equal(drafts.get("b").draft.title, "新项目");
});

test("写入过程中继续编辑，串行提交最新画面并使用新版本号", async () => {
  const {draft, calls, reply, storage, ctx, events} = studio();
  await draft.load("a");
  let finish;
  reply.save = () => new Promise(resolve => { finish = resolve; });
  draft.schedule(recipe("开场"));
  ctx.document.hidden = true;
  events.visibilitychange();
  draft.schedule(recipe("片尾"));
  const saved = draft.flush();
  assert.equal(calls.length, 2);
  assert.equal(calls[1].keepalive, true);
  reply.save = data => ({saved: true, revision: 2, draft: data.draft});
  finish({saved: true, revision: 1, draft: recipe("开场")});
  assert.equal(await saved, true);
  assert.deepEqual(calls[2].data, {project_id: "a", revision: 1, draft: recipe("片尾")});
  assert.equal(storage.size, 0);
});

test("旧项目延迟回执不会覆盖新项目草稿和状态", async () => {
  const {draft, drafts, reply, $, storage} = studio();
  await draft.load("a");
  let finish;
  reply.save = () => new Promise(resolve => { finish = resolve; });
  draft.schedule(recipe("开场"));
  const firstSave = draft.flush();
  assert.equal(await draft.load("b"), null);
  draft.schedule(recipe("旁白"));
  const status = $("Status").textContent;
  delete reply.save;
  drafts.set("a", {revision: 1, draft: recipe("开场")});
  finish({saved: true, ...drafts.get("a")});
  await firstSave;
  assert.equal($("Status").textContent, status);
  assert.ok(storage.has("h3.edit.v2.b"));
  assert.deepEqual(plain(await draft.load("a")), recipe("开场"));
  assert.equal(drafts.get("b").draft.title, "旁白");
});

test("网络恢复后重试，重新打开同一项目时先等待正在写入的草稿", async () => {
  const {draft, reply, calls, drafts, events} = studio();
  await draft.load("p");
  draft.schedule(recipe("开场"));
  reply.save = () => { throw new Error("连接中断"); };
  assert.equal(await draft.flush(), false);
  let finish;
  reply.save = () => new Promise(resolve => { finish = resolve; });
  events.online();
  const opening = draft.load("p");
  await Promise.resolve();
  assert.deepEqual(calls.map(c => c.action), ["read", "save", "save"]);
  drafts.set("p", {revision: 1, draft: recipe("开场")});
  finish({saved: true, ...drafts.get("p")});
  assert.deepEqual(plain(await opening), recipe("开场"));
  assert.equal(calls.at(-1).action, "read");
});

test("两个窗口修改同一项目时，覆盖前再次核对本机版本，包括清空片段", async () => {
  const drafts = new Map([["p", {revision: 1, draft: recipe("开场")}]]);
  const {draft, calls, $, ctx, storage} = studio({drafts});
  await draft.load("p");
  draft.schedule(blank);
  drafts.set("p", {revision: 2, draft: recipe("外部版本")});
  assert.equal(await draft.flush(), false);
  assert.equal($("Overwrite").hidden, false);
  assert.equal(storage.size, 1);
  ctx.confirm = () => false;
  assert.equal(await $("Overwrite").onclick(), false);
  assert.equal(calls.length, 2);
  ctx.confirm = () => true;
  drafts.set("p", {revision: 3, draft: recipe("再次更新")});
  assert.equal(await $("Overwrite").onclick(), false);
  assert.equal(calls.at(-1).data.revision, 2);
  assert.equal(await $("Overwrite").onclick(), true);
  assert.deepEqual(drafts.get("p"), {revision: 4, draft: blank});
  assert.equal(storage.size, 0);
  assert.equal($("Reload").hidden, true);
});

test("读取最新失败或应用失败始终保留本页编辑，成功后丢弃旧版本", async () => {
  const drafts = new Map([["p", {revision: 2, draft: recipe("本机版本")}]]);
  const {draft, $, reply, storage} = studio({drafts,
    storage: new Map([["h3.edit.v1.p", JSON.stringify(recipe("本页编辑"))]])});
  let applied;
  const data = await draft.load("p", async latest => {
    draft.schedule(blank); // Redrawing the UI must not enqueue its transient empty state.
    if (!applied) throw new Error("素材核对失败");
    applied = latest;
  });
  assert.equal(data.title, "本页编辑");
  reply.read = () => { throw new Error("断线"); };
  assert.equal(await $("Reload").onclick(), false);
  assert.match($("Status").textContent, /断线/);
  delete reply.read;
  assert.equal(await $("Reload").onclick(), false);
  assert.match($("Status").textContent, /素材核对失败/);
  assert.equal(JSON.parse(storage.get("h3.edit.v2.p")).draft.title, "本页编辑");
  applied = true;
  assert.equal(await $("Reload").onclick(), true);
  assert.deepEqual(plain(applied), recipe("本机版本"));
  assert.equal(storage.size, 0);
  assert.equal($("Overwrite").hidden, true);
  draft.schedule(recipe("合并后"));
  await draft.flush();
  assert.equal(drafts.get("p").revision, 3);
});

test("读取失败不改缓存，保存失败可重试，浏览器刷新也能取回本页修改", async () => {
  const page = studio();
  await page.draft.load("a");
  page.reply.save = () => { throw new Error("磁盘空间不足"); };
  page.draft.schedule(recipe("未能保存"));
  assert.equal(await page.draft.flush(), false);
  assert.match(page.$("Status").textContent, /磁盘空间不足/);
  assert.equal(page.$("Save").disabled, false);
  const next = studio({storage: page.storage});
  next.reply.read = () => { throw new Error("暂无连接"); };
  await assert.rejects(next.draft.load("a"), /暂无连接/);
  next.draft.schedule(blank);
  assert.equal(next.storage.size, 1);
  delete next.reply.read;
  assert.equal((await next.draft.load("a")).title, "未能保存");
  assert.equal(await next.$("Save").onclick(), true);
  assert.equal(next.storage.size, 0);
  assert.equal(next.drafts.get("a").draft.title, "未能保存");
});

test("备份只等待目标项目保存，跨项目或刷新后也能识别未解决的编辑冲突", async () => {
  const {draft, drafts, calls, storage} = studio();
  await draft.load("a");
  draft.schedule(recipe("初稿"));
  assert.equal(await draft.flushFor("b"), true);
  assert.equal(await draft.flushFor(null), true);
  assert.equal(calls.length, 1);
  assert.equal(await draft.flushFor("a"), true);
  assert.equal(drafts.get("a").draft.title, "初稿");
  drafts.set("a", {revision: 2, draft: recipe("其他窗口")});
  draft.schedule(recipe("本页修改"));
  assert.equal(await draft.flushFor("a"), false);
  await draft.load("b");
  assert.equal(await draft.flushFor("a"), false);
  assert.equal(await draft.flushFor("b"), true);
  assert.equal(await studio({drafts, storage}).draft.flushFor("a"), false);
  assert.equal(drafts.get("a").draft.title, "其他窗口");
});

test("打开历史先保存未提交的剪辑，命名不变更修订号，恢复成功后接续新修订号自动保存", async () => {
  const {draft, calls, reply, storage, drafts} = studio({drafts: new Map([
    ["a", {revision: 1, draft: recipe("原版")}],
  ])});
  const applied = [];
  await draft.load("a", async data => {
    applied.push(plain(data));
    draft.schedule(recipe("加载时不应触发一次额外保存"));
  });
  draft.schedule(recipe("剪短后"));
  const versions = [2, 1].map(n => ({revision: n, saved_at: n, label: "", draft: recipe(n === 1 ? "原版" : "剪短后")}));
  reply.history = () => ({revision: 2, versions});
  const session = await draft.openHistory();
  assert.equal(session.versions.length, 2);
  assert.deepEqual(calls.map(c => c.action), ["read", "save", "history"]);
  assert.deepEqual(calls.at(-1).data, {project_id: "a"});
  reply.label = data => ({revision: 2, versions: [versions[0], {...versions[1], label: data.label}]});
  assert.equal((await session.label(1, "", "初版"))[1].label, "初版");
  assert.deepEqual(calls.at(-1).data, {project_id: "a", revision: 2, target: 1, previous: "", label: "初版"});
  reply.restore = () => {
    drafts.set("a", {revision: 3, draft: recipe("原版")});
    return {saved: true, ...drafts.get("a")};
  };
  await session.restore(1);
  assert.deepEqual(calls.at(-1).data, {project_id: "a", revision: 2, target: 1});
  assert.deepEqual(applied, [recipe("原版")]);
  assert.equal(storage.size, 0);
  await assert.rejects(session.restore(1), /变化/);
  draft.schedule(recipe("新剪辑"));
  await draft.flush();
  assert.equal(calls.at(-1).data.revision, 3);
  assert.equal(drafts.get("a").revision, 4);
});

test("打开历史和恢复均阻止跨窗口覆盖，只能明确选择读取最新或覆盖", async () => {
  const {draft, calls, reply, $, storage} = studio({drafts: new Map([
    ["a", {revision: 1, draft: recipe("本机")}],
  ])});
  let applied = 0;
  await draft.load("a", () => { applied++; });
  reply.history = () => ({revision: 2, versions: [{revision: 2, draft: recipe("其他窗口")}]});
  await assert.rejects(draft.openHistory(), /另一窗口/);
  assert.equal($("Reload").hidden, false);
  assert.equal(storage.size, 0);
  assert.equal(await draft.flushFor("a"), false);
  await draft.load("a", () => { applied++; });
  reply.history = () => ({revision: 1, versions: [{revision: 1, draft: recipe("本机")}]});
  const session = await draft.openHistory();
  reply.restore = () => ({saved: false, revision: 2, draft: recipe("其他窗口")});
  await assert.rejects(session.restore(1), /另一窗口/);
  assert.equal(applied, 0);
  assert.equal($("Reload").hidden, false);
  assert.equal($("Overwrite").disabled, false);
  assert.ok(calls.every(c => c.action !== "save"));
});

test("保存失败不拉取历史，切换项目后旧会话不能命名或恢复", async () => {
  const {draft, reply, calls} = studio();
  await draft.load("a");
  draft.schedule(recipe("未保存"));
  reply.save = () => { throw new Error("磁盘已满"); };
  await assert.rejects(draft.openHistory(), /保存/);
  assert.equal(calls.at(-1).action, "save");
  delete reply.save;
  reply.history = () => ({revision: 1, versions: [{revision: 1, draft: recipe("未保存")}]});
  const session = await draft.openHistory();
  await draft.load("b");
  await assert.rejects(session.label(1, "", "旧版"), /变化/);
  await assert.rejects(session.restore(1), /变化/);
  assert.equal(calls.at(-1).action, "read");
});

test("恢复后加载画面失败时不静默覆盖服务器版本，允许重新读取", async () => {
  const {draft, drafts, reply, $, calls} = studio({drafts: new Map([
    ["a", {revision: 2, draft: recipe("当前")}],
  ])});
  let failed = true;
  await draft.load("a", () => !failed);
  reply.history = () => ({revision: 2, versions: [{revision: 2, draft: recipe("当前")}]});
  const session = await draft.openHistory();
  reply.restore = () => {
    drafts.set("a", {revision: 3, draft: recipe("原版")});
    return {saved: true, ...drafts.get("a")};
  };
  await assert.rejects(session.restore(1), /读取最新/);
  assert.equal($("Reload").hidden, false);
  assert.equal(await draft.flush(), false);
  failed = false;
  assert.equal(await $("Reload").onclick(), true);
  assert.equal($("Reload").hidden, true);
  assert.ok(calls.every(c => c.action !== "save"));
});
