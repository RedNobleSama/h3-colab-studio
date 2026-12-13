// Exercise the history dialog without a browser, local media, or a live server.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const read = name => fs.readFileSync(path.join(__dirname, "../h3_studio/static", name), "utf8");
const script = read("edit_history.js"), html = read("index.html");
const clip = {source: "asset", id: "same", stamp: "a", start: 12, end: 48, muted: false};
const draft = {title: "正片", canvas: "original", fit: "contain", subtitles: true, clips: [clip]};
const version = (revision, changes = {}, label = "") =>
  ({revision, label, draft: {...draft, ...changes}, saved_at: 1700000000 + revision});
const latest = version(5), earlier = version(4, {clips: [{...clip, start: 0}]});

function element() {
  const classes = new Set();
  return {
    value: "", textContent: "", children: [], open: false,
    classList: {toggle: (k, v) => v ? classes.add(k) : classes.delete(k), contains: k => classes.has(k)},
    showModal() { this.open = true; },
    close() { this.open = false; },
    replaceChildren() { this.children = []; },
    append(...items) { this.children.push(...items); },
    appendChild(item) { this.append(item); },
    setAttribute(key, value) { this[key] = value; },
    scrollIntoView() {},
  };
}

function studio(versions = [latest, earlier]) {
  const elements = {}, calls = [], prompts = [], notices = [], replies = {};
  const byId = id => {
    assert.ok(html.includes('id="' + id + '"'), id);
    return elements[id] ??= element();
  };
  const $ = name => byId("editHistory" + name);
  const ctx = vm.createContext({
    $: byId, document: {createElement: element},
    confirm(message) { prompts.push(message); return replies.confirm ?? true; },
    toast(...args) { notices.push(args); },
    async api(url) {
      calls.push([url]);
      return replies.sources ? replies.sources() : {sources: [{...clip, title: "车站"}]};
    },
    studioEditDrafts: {
      async openHistory() {
        calls.push(["open"]);
        if (replies.open) await replies.open();
        return {
          versions,
          async restore(target) {
            calls.push(["restore", target]);
            await replies.restore?.();
          },
          async label(target, previous, label) {
            calls.push(["label", target, previous, label]);
            if (replies.label) return replies.label();
            versions = versions.map(item => item.revision === target ? {...item, label} : item);
            return versions;
          },
        };
      },
    },
  });
  vm.runInContext(script, ctx);
  function submit(name) {
    $("Name").value = name;
    $("Name").oninput();
    let prevented = false;
    const result = $("Form").onsubmit({preventDefault() { prevented = true; }});
    assert.equal(prevented, true);
    return result;
  }
  return {$, calls, prompts, notices, replies, submit, open: ctx.studioEditHistory.open,
    select: index => $("List").children[index].onclick()};
}

test("空历史只提示自动保存，不查询素材，读取失败可返回后重试", async () => {
  const {$, open, calls, replies} = studio([]);
  replies.open = () => { throw new Error("草稿保存冲突"); };
  await open();
  assert.equal($("Dialog").open, true);
  assert.equal($("Panel").hidden, true);
  assert.equal($("Restore").disabled, true);
  assert.match($("Status").textContent, /保存冲突/);
  assert.equal($("Status").classList.contains("refs-warn"), true);
  $("Back").onclick();
  assert.equal($("Dialog").open, false);
  delete replies.open;
  await open();
  assert.deepEqual(calls, [["open"], ["open"]]);
  assert.equal($("List").children.length, 0);
  assert.match($("Status").textContent, /暂无保存记录/);
  assert.equal($("Status").classList.contains("refs-warn"), false);
  assert.equal($("Restore").disabled, true);
  $("Close").onclick();
  assert.equal($("Dialog").open, false);
});

test("按内容比较当前、同内容、同长度和已清空的版本，标记缺失或改变的来源", async () => {
  const prior = version(2, {title: "", canvas: "portrait_hd", fit: "cover", subtitles: false,
    clips: [clip, {...clip, source: "job", muted: true}, {...clip, id: "deleted"}]});
  const {$, open, calls, select, prompts, replies} = studio([
    latest, version(4, {}, "同一剪辑"), version(3, {title: "旧标题"}), prior, version(1, {clips: []}),
  ]);
  replies.sources = () => ({sources: [{...clip, title: "车站"}, {...clip, source: "job", stamp: "new", title: "成片"}]});
  await open();
  assert.deepEqual(calls, [["open"], ["/api/editing/sources"]]);
  assert.equal($("Panel").hidden, false);
  assert.equal($("List").children[0]["aria-pressed"], "true");
  assert.match($("Compare").textContent, /正在使用/);
  assert.equal($("Restore").disabled, true);
  assert.equal($("Warning").textContent, "");
  select(1);
  assert.equal($("Restore").disabled, true);
  assert.match($("Compare").textContent, /内容相同/);
  await $("Restore").onclick();
  assert.equal(prompts.length, 0);
  select(2);
  assert.match($("Compare").textContent, /时长相同.*成片名称不同/);
  assert.equal($("Restore").disabled, false);
  select(3);
  assert.equal($("List").children[0]["aria-pressed"], "false");
  assert.equal($("List").children[3]["aria-pressed"], "true");
  assert.match($("Heading").textContent, /v2.*未命名/);
  assert.match($("Settings").textContent, /3 段.*4\.5 秒.*竖屏 1080p.*居中裁满.*关闭字幕/);
  assert.match($("Compare").textContent, /v5.*多 3 秒/);
  assert.match($("Compare").textContent, /片段数.*画幅.*字幕开关/);
  const rows = $("Clips").children;
  assert.match(rows[0].children[0].textContent, /车站/);
  assert.match(rows[1].children[0].textContent, /成片/);
  assert.match(rows[1].children[1].textContent, /0\.5 – 2 秒.*静音.*来源已变化/);
  assert.match(rows[2].children[1].textContent, /原片缺失/);
  assert.deepEqual(rows.map(row => row.classList.contains("refs-warn")), [false, true, true]);
  assert.match($("Warning").textContent, /2 段.*重新关联/);
  assert.equal($("Restore").disabled, false);
  replies.confirm = false;
  await $("Restore").onclick();
  assert.match(prompts[0], /恢复 v2.*2 段.*重新关联/);
  assert.equal(calls.length, 2);
  assert.equal($("Dialog").open, true);
  select(4);
  assert.match($("Compare").textContent, /少 1\.5 秒/);
  assert.match($("Warning").textContent, /没有片段/);
  assert.equal($("Clips").children.length, 0);
});

test("总长相同时也能辨认切点、静音和换片差异", async () => {
  const {$, open, select} = studio([latest,
    version(4, {clips: [{...clip, start: 0, end: 36, muted: true}]}),
    version(3, {clips: [{...clip, id: "alt", stamp: "b"}]}),
  ]);
  await open();
  select(1);
  assert.match($("Compare").textContent, /时长相同.*切点、静音不同/);
  select(2);
  assert.match($("Compare").textContent, /原片或顺序不同/);
});

test("版本可以命名、改名和取消保留，取消确认不写入，超限移除后回到当前版本", async () => {
  const {$, open, calls, select, submit, replies, prompts} = studio();
  await open();
  select(1);
  assert.equal($("Unpin").hidden, true);
  await submit("   ");
  assert.equal($("Label").disabled, true);
  assert.equal(calls.length, 2);
  await submit("  备选  ");
  assert.deepEqual(calls.at(-1), ["label", 4, "", "备选"]);
  assert.equal($("Name").value, "备选");
  assert.match($("Label").textContent, /修改名称/);
  assert.equal($("Unpin").hidden, false);
  assert.match($("List").children[1].children[0].textContent, /v4.*备选/);
  await submit("备选 ");
  assert.equal(calls.length, 3);
  await submit("剪辑前");
  assert.deepEqual(calls.at(-1), ["label", 4, "备选", "剪辑前"]);
  replies.confirm = false;
  await $("Unpin").onclick();
  assert.match(prompts[0], /取消保留 v4.*立即移除/);
  assert.equal(calls.length, 4);
  replies.confirm = true;
  replies.label = () => [latest];
  await $("Unpin").onclick();
  assert.deepEqual(calls.at(-1), ["label", 4, "剪辑前", ""]);
  assert.match($("Status").textContent, /已取消保留 v4/);
  assert.match($("Heading").textContent, /v5/);
  assert.equal($("Restore").disabled, true);
});

test("读取和命名进行中不重复提交或切换，命名失败后保留输入并可重试", async () => {
  const {$, open, calls, select, submit, replies} = studio();
  let release;
  replies.open = () => new Promise(resolve => { release = resolve; });
  const pending = open();
  await open();
  assert.deepEqual(calls, [["open"]]);
  assert.equal($("Back").disabled, true);
  assert.equal($("Close").disabled, true);
  let blocked = false;
  $("Dialog").oncancel({preventDefault() { blocked = true; }});
  assert.equal(blocked, true);
  release();
  await pending;
  select(1);
  let fail;
  replies.label = () => new Promise((resolve, reject) => { fail = reject; });
  const saving = submit("保留这里");
  select(0);
  assert.match($("Heading").textContent, /v4/);
  assert.equal($("Panel").disabled, true);
  await submit("保留这里");
  await $("Restore").onclick();
  assert.equal(calls.length, 3);
  fail(new Error("名称冲突"));
  await saving;
  assert.match($("Status").textContent, /名称冲突/);
  assert.equal($("Panel").disabled, false);
  assert.equal($("Name").value, "保留这里");
  assert.equal($("Label").disabled, false);
  delete replies.label;
  await submit("保留这里");
  assert.equal(calls.length, 4);
  assert.match($("Status").textContent, /已保留 v4/);
});

test("来源列表不可用时也能恢复，失败留在原版本，确认成功后只关闭一次", async () => {
  const {$, open, select, calls, replies, notices, prompts} = studio();
  replies.sources = () => { throw new Error("离线"); };
  await open();
  select(1);
  assert.match($("Warning").textContent, /无法核对/);
  assert.equal($("Clips").children[0].classList.contains("refs-warn"), false);
  replies.restore = () => { throw new Error("另一窗口已更新剪辑"); };
  await $("Restore").onclick();
  assert.match(prompts[0], /恢复 v4.*无法核对/);
  assert.match($("Status").textContent, /另一窗口/);
  assert.equal($("Dialog").open, true);
  assert.equal($("Restore").disabled, false);
  assert.equal(notices.length, 0);
  let finish;
  replies.restore = () => new Promise(resolve => { finish = resolve; });
  const restoring = $("Restore").onclick();
  $("Close").onclick();
  $("Back").onclick();
  await $("Restore").onclick();
  assert.equal($("Restore").disabled, true);
  assert.equal($("Dialog").open, true);
  assert.deepEqual(calls.slice(2), [["restore", 4], ["restore", 4]]);
  assert.equal(prompts.length, 2);
  finish();
  await restoring;
  assert.equal($("Dialog").open, false);
  assert.equal(notices.length, 1);
  assert.match(notices[0][0], /已恢复 v4/);
  assert.equal(notices[0][1], "ok");
});
