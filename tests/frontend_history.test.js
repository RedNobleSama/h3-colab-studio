// Changes are relative to one specific page. Simulate overlapping navigation and polling.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const script = fs.readFileSync(path.join(__dirname, "../h3_studio/static/history.js"), "utf8");

function setup() {
  const controls = {}, calls = [], replies = [], notices = [], draws = [];
  const $ = id => controls[id] ??= {value:""};
  $("historyKind").value = "all";
  const state = {jobs:[]};
  const ctx = vm.createContext({
    $, state, URLSearchParams, setTimeout, clearTimeout, document:{hidden:false},
    renderJobs() { draws.push(state.jobs.map(j => j.id)); },
    toast(text) { notices.push(text); },
    fetch(url, {headers}) {
      calls.push({params:new URL(url, "http://localhost").searchParams, tag:headers["If-None-Match"]});
      return replies.shift();
    },
  });
  vm.runInContext(script, ctx);
  const history = ctx.studioHistory;
  history.init();
  return {ctx, $, calls, replies, notices, draws, state, history};
}
function result(jobs, tag, extra={}) {
  return {ok:true, status:200, headers:{get:() => tag},
    async json() { return {ok:true, jobs, page:1, pages:2, total:55, revision:tag, ...extra}; }};
}

test("本机无法访问时保留任务，恢复后刷新所有记录并清除提示", async () => {
  const {history, state, calls, replies, $} = setup();
  replies.push(result([{id:"saved"}],"start"));
  await history.load();
  replies.push(Promise.reject(new TypeError("Failed to fetch")));
  await history.load(true);
  assert.equal(state.jobsOffline,true);
  assert.match($("jobsCount").textContent,/工作台未响应/);
  assert.equal(state.jobs[0].id,"saved");
  replies.push(result([{id:"saved"}],"after"));
  await history.load(true);
  assert.equal(calls[2].tag,undefined);
  assert.equal(state.jobsOffline,false);
});

test("单行进度、完成置换、移除和无变化沿用当前页，其余任务不重建", async () => {
  const {history, state, replies, calls, draws} = setup();
  const stable = {id:"b", status:"done"};
  replies.push(result([{id:"a", percent:1}, stable, {id:"old"}], "first"));
  await history.load();
  replies.push(result([{id:"a", percent:15}, {id:"c"}], "second", {delta:true, order:["c","a","b"]}));
  await history.load(true);
  assert.equal(calls[1].tag, "first");
  assert.equal(state.jobs[2], stable);
  assert.equal(state.jobs[1].percent, 15);
  assert.deepEqual(draws[1], ["c","a","b"]);
  replies.push({status:304});
  await history.load(true);
  assert.equal(draws.length, 2);
  assert.equal(calls[2].tag, "second");
});

test("旧轮询返回后只展示最后选择的页面，同一列表重试会丢弃失效缓存", async () => {
  const {history, state, replies, calls, draws, notices, $} = setup();
  let release;
  replies.push(new Promise(resolve => release = resolve), result([{id:"b"}], "two", {page:2}));
  const first = history.load(true);
  const next = history.select(2);
  release(result([{id:"late"}], "one"));
  await Promise.all([first, next]);
  assert.deepEqual(draws, [["b"]]);
  assert.equal(calls[1].params.get("page"), "2");
  assert.equal(calls[1].tag, undefined);
  replies.push(result([], "three", {delta:true, order:["missing"], page:2}));
  await history.load();
  assert.equal(state.jobs[0].id, "b");
  assert.match(notices[0], /重新加载/);
  replies.push(result([{id:"c"}], "four", {page:2}));
  await history.load(true);
  assert.equal(calls[3].tag, undefined);
  $("historyKind").value = "error";
  $("historySearch").value = "测试";
  replies.push(result([], "empty", {pages:1, total:0}));
  await history.select();
  assert.equal(calls[4].tag, undefined);
  assert.equal(calls[4].params.get("q"), "测试");
  assert.equal(calls[4].params.get("kind"), "error");
  assert.equal($("historyPages").hidden, true);
  history.latest();
  assert.equal($("historyKind").value, "all");
  assert.equal($("historySearch").value, "");
});

test("详情只在打开时取，审核版本变化时不打开旧分镜，重复点击合并", async () => {
  const {ctx, history, replies, notices} = setup();
  const item = {id:"abc", status:"review", review_revision:2, summary:true}, button = {};
  const seen = [], calls = [];
  ctx.api = async (url, opts) => {
    calls.push([url, JSON.parse(opts.body)]);
    return {jobs:[{id:"abc", status:"review", review_revision:3, prompt:"next"}]};
  };
  replies.push(result([item], "now"));
  const open = () => history.open(item, button, job => seen.push(job.prompt));
  await Promise.all([open(), open()]);
  assert.equal(button.disabled, false);
  assert.deepEqual(calls, [["/api/jobs/details", {ids:["abc"]}]]);
  assert.deepEqual(seen, []);
  assert.match(notices[0], /已改变/);
  item.review_revision = 3;
  await open();
  assert.deepEqual(seen, ["next"]);
});
