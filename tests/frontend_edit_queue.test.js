// VM-only checks of the background export panel and its polling races.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname, "../h3_studio/static/edit_queue.js"), "utf8");
const url = "/api/editing/tasks";
const task = {id: "a", title: "片头", project_id: "p1", status: "queued", percent: 0};
const running = {...task, status: "running", percent: 43};

function setup() {
  const controls = {}, calls = [], replies = [], notices = [];
  function node(tag) {
    return {tag, children: [], append(...args) {this.children.push(...args);}, appendChild(arg) {this.append(arg);},
      replaceChildren() {this.children = [];}, setAttribute(k, v) {this[k] = v;}};
  }
  const $ = id => controls[id] ??= node(id);
  const ctx = vm.createContext({
    $, state: {projectId: "p1"}, confirm: () => true,
    document: {createElement: node, addEventListener(name, fn) {this[name] = fn;}},
    setTimeout(fn, ms) {ctx.timer = {fn, ms}; return ctx.timer;}, clearTimeout() {ctx.timer = null;},
    loadJobs() {notices.push("reload");}, toast(text, kind) {notices.push(kind);},
    async api(path, opts) {
      calls.push([path, opts.method || "GET", opts.body && JSON.parse(opts.body)]);
      return replies.shift()();
    },
  });
  vm.runInContext(script, ctx);
  const poll = async tasks => {
    replies.push(() => ({tasks}));
    await ctx.timer.fn();
  };
  const rows = () => $("editQueueList").children.map(r => r.children);
  return {ctx, $, queue: ctx.studioEditQueue, calls, replies, notices, rows, poll};
}

test("本地导出优先展示进度，按项目过滤，完成后只刷新一次成品", async () => {
  const {ctx, $, queue, replies, notices, rows, poll} = setup();
  const other = {...task, id: "b", project_id: "p2", status: "done"};
  replies.push(() => ({tasks: [other, running]}));
  await queue.init();
  assert.equal(ctx.timer.ms, 1300);
  assert.match($("editQueueLabel").textContent, /43%/);
  assert.equal(rows()[0].find(node => node.tag === "progress").value, 43);
  $("projectOnly").checked = true;
  queue.render();
  assert.equal(rows().length, 1);
  const done = {...task, status: "done", percent: 100};
  await poll([done, other]);
  await poll([done, other]);
  assert.deepEqual(notices, ["ok", "reload"]);
  assert.equal(ctx.timer.ms, 15000);
  assert.equal(rows()[0][1].textContent, "已完成");
  assert.equal(rows()[0].some(node => node.tag === "button"), false);
  await poll([other]);
  assert.equal($("editQueue").hidden, true);
});

test("确认取消、重试及请求中的防重复点击", async () => {
  const {ctx, $, queue, calls, replies, rows, poll} = setup();
  replies.push(() => ({task: running}));
  await queue.submit({title: task.title});
  assert.deepEqual(calls[0], [url, "POST", {title: task.title}]);
  assert.equal($("editQueue").open, true);
  const cancel = rows()[0][2];
  ctx.confirm = () => false;
  await cancel.onclick();
  assert.equal(calls.length, 1);
  ctx.confirm = () => true;
  replies.push(() => ({task: {...running, cancel_requested: true}}));
  await Promise.all([cancel.onclick(), cancel.onclick()]);
  assert.deepEqual(calls.slice(1), [[url + "/a/cancel", "POST", {}]]);
  assert.equal(rows()[0][2].disabled, true);
  await poll([{...running, status: "cancelled"}]);
  assert.equal(rows()[0][2].textContent, "重试导出");
  replies.push(() => ({task}));
  await rows()[0][2].onclick();
  assert.deepEqual(calls.at(-1), [url + "/a/retry", "POST", {}]);
  assert.equal(rows()[0][1].textContent, "排队中");
});

test("轮询断线保留任务，重连后显示失败原因和重试入口", async () => {
  const {ctx, $, queue, replies, notices, rows, poll} = setup();
  replies.push(() => ({tasks: [running]}), () => {throw new Error("offline");});
  await queue.init();
  await ctx.timer.fn();
  assert.equal(ctx.timer.ms, 4500);
  assert.match($("editQueueLabel").textContent, /正在重连/);
  assert.equal(rows()[0][0].textContent, task.title);
  await poll([{...task, status: "error", error: "视频已变化"}]);
  assert.match($("editQueueLabel").textContent, /1 条失败/);
  assert.equal(rows()[0].at(-1).textContent, "视频已变化");
  assert.deepEqual(notices, ["err"]);
  replies.push(() => {throw new Error("retry failed");});
  await rows()[0][2].onclick();
  assert.equal(rows()[0][2].disabled, false);
  assert.equal(ctx.timer.ms, 300);
});

test("提交成功后过期的轮询响应不会清空新任务或改变刷新间隔", async () => {
  const {ctx, queue, replies, rows} = setup();
  let release;
  replies.push(() => new Promise(resolve => {release = resolve;}), () => ({task}));
  const earlier = queue.init();
  await queue.submit({});
  release({tasks: []});
  await earlier;
  assert.equal(ctx.timer.ms, 400);
  assert.equal(rows()[0][0].textContent, task.title);
});
