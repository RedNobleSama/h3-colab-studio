// Run with node --test tests/frontend_post.test.js. No browser or remote services.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const script = ["post_timing", "post_presets", "post"].map(name =>
  fs.readFileSync(path.join(__dirname, "../h3_studio/static/" + name + ".js"), "utf8")).join("\n");
const source = { id: "source", mode: "text", status: "done", local_file: "clip.mp4" };
const srt = "1\n00:00:00,000 --> 00:00:01,000\n你好";
const info = { width: 640, height: 360, duration: 1, has_audio: true, audio: [], srt };

function studio({drafts = new Map(), storage = new Map()} = {}) {
  const calls = [], controls = {}, actions = [], timers = new Map(), reply = {};
  let timer = 0;
  let prepare = info;
  const dialog = {
    setAttribute() {}, showModal() { this.open = true; }, close() { this.open = false; this.onclose(); },
    querySelector(selector) {
      const id = selector.slice(6);
      assert.ok(this.innerHTML.includes('id="post-' + id + '"'), id);
      return controls[id] ??= {
        classList: { toggle() {} }, value: "", style: {}, checked: false, currentTime: 0,
        load() {}, paused: true, pause() {}, removeAttribute() {}, add() {}, focus() {},
        reset() {
          $("canvas").value = "original";
          $("original-mode").value = "original";
          $("fit").value = "contain";
          for (const key of ["sharpen", "burn", "interpolate"]) $(key).checked = false;
          for (const key of ["original", "voice", "music"]) $(key + "-volume").value = key === "music" ? "20" : "100";
        },
      };
    },
  };
  const $ = (id) => dialog.querySelector("#post-" + id);
  const ctx = vm.createContext({
    window: {}, Blob, toast() {}, loadJobs() { calls.push("reload"); },
    setTimeout(fn) { timers.set(++timer, fn); return timer; }, clearTimeout(key) { timers.delete(key); },
    confirm() { return true; }, Option: class { constructor(label, value) { Object.assign(this, {label, value}); } },
    sessionStorage: {getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value),
      removeItem: key => storage.delete(key)},
    document: { createElement: (tag) => tag === "dialog" ? dialog : {}, body: { appendChild() {} },
      addEventListener(name, fn) { this["on" + name] = fn; } },
    async api(url, { body, keepalive }) {
      const data = JSON.parse(body);
      calls.push([url, data]);
      if (url === "/api/post/audio-check") return reply.check(data);
      const [, , , id, , action] = url.split("/");
      if (reply[action]) return reply[action](data, id, keepalive);
      const last = drafts.get(id) || {revision: 0, draft: null};
      if (action === "prepare") return {...await prepare, draft_revision: last.revision, draft: last.draft};
      if (action === "draft") {
        if (data.revision !== last.revision) return {saved: false, revision: last.revision};
        drafts.set(id, {revision: last.revision + 1, draft: data.draft});
        return {saved: true, revision: last.revision + 1};
      }
      return { job: { id: "post" } };
    },
  });
  vm.runInContext(script, ctx);
  const ui = ctx.window.studioPost;
  ui.init();
  const add = (job) => ui.addActions(job, { appendChild: (button) => actions.push(button) });
  const tick = () => Promise.all([...timers.values()].map(timer => timer()));
  return { $, actions, add, calls, dialog, setPrepare: (data) => { prepare = data; }, tick, reply, ctx, drafts, storage };
}

test("后期只接受本地成片并保留字幕下载入口", () => {
  const { add, actions } = studio();
  for (const changes of [{ mode: "image" }, {mode: "training"}, { status: "running" }, { local_file: null }]) add({ ...source, ...changes });
  assert.equal(actions.length, 0);
  add({ ...source, postprocess: { srt } });
  assert.deepEqual(actions.map((a) => a.textContent), ["后期成片", "下载字幕"]);
});

test("逐句校时只改选中的一个时码，保留编号、换行、空白和其他段落", () => {
  const {parse, mark} = studio().ctx.window.studioTiming;
  const text = "\uFEFF9\n 00:00:00,100  -->  00:00:00,900  \n第一句\n第二行\n \n" +
    "10\n000:00:01.000 --> 000:00:01.900\n第二句\n\n";
  const data = parse(text, 2000);
  assert.equal(data.error, "");
  assert.equal(data.cues.length, 2);
  assert.equal(data.cues[1].start, 1000);
  assert.equal(data.cues[0].text, "第一句\n第二行");
  assert.equal(mark(text, 2000, 1, "start", 900), text.replace("000:00:01.000", "00:00:00,900"));
  assert.equal(mark(text, 2000, 0, "end", 1000), text.replace("00:00:00,900", "00:00:01,000"));
  assert.equal(mark(text, 2000, 1, "end", 2000), text.replace("000:00:01.900", "00:00:02,000"));
  for (const [i, edge, ms] of [[1, "start", 899], [0, "end", 1001], [1, "end", 2001],
                              [0, "start", 900], [0, "end", 100], [0, "start", -1]]) {
    assert.throws(() => mark(text, 2000, i, edge, ms), /重叠/);
  }
});

test("校时拒绝纯台词、非法时码或只写了一半的字幕，不把已有段落重新排序", () => {
  const {parse, mark} = studio().ctx.window.studioTiming;
  for (const raw of ["还没写完", "", srt + "\n\n2", srt + "\n\n" + srt, srt.replace("01,", "61,"),
    srt.replace("00,000", "01,000"), srt.replace("你好", ""), srt.replace("01,000", "01,001")]) {
    assert.ok(parse(raw, 1000).error);
    assert.throws(() => mark(raw, 1000, 0, "end", 500));
  }
});

test("折叠时不请求波形，无音轨按画面校时，切换视频后忽略过期波形", async () => {
  const { $, actions, add, calls, dialog, setPrepare, reply, tick, drafts } = studio();
  setPrepare({...info, source_stamp: "first"});
  add(source);
  add({...source, id: "silent"});
  let finish;
  reply.waveform = () => new Promise(resolve => { finish = resolve; });
  await actions[0].onclick();
  assert.equal(calls.length, 1);
  $("timing").open = true;
  $("timing").ontoggle();
  assert.deepEqual(calls[1], ["/api/jobs/source/post/waveform", {source_stamp: "first", start_ms: 0}]);
  dialog.close();
  setPrepare({...info, source_stamp: "second", has_audio: false});
  await actions[1].onclick();
  $("timing").open = true;
  $("timing").ontoggle();
  finish({start_ms: 0, end_ms: 1000, step_ms: 20, peaks: new Array(50).fill(5)});
  await new Promise(resolve => setImmediate(resolve));
  assert.match($("wave-hint").textContent, /无音轨/);
  assert.equal(calls.length, 3);
  $("seek").value = "350";
  $("seek").oninput();
  $("mark-start").onclick();
  await tick();
  assert.equal(drafts.get("silent").draft.srt, srt.replace("00,000", "00,350"));
  $("srt").value = "写了一半";
  $("srt").oninput();
  assert.equal($("mark-end").disabled, true);
  assert.equal($("undo-time").disabled, true);
});

test("字幕、混音与画幅参数用于另存，不发送本地路径或原任务参数", async () => {
  const { $, actions, add, calls, dialog, setPrepare, drafts } = studio();
  setPrepare({...info, audio: [{id: "song", name: "音乐"}]});
  add(source);
  await actions[0].onclick();
  assert.equal($("srt").value, srt);
  assert.equal($("caption").textContent, "你好");
  assert.equal($("whisper").disabled, true);
  assert.equal($("font").hidden, false);
  $("srt").value = srt.replace("你好", "Hi");
  $("srt").oninput();
  assert.equal($("font").hidden, true);
  $("burn").checked = true;
  $("canvas").value = "portrait";
  $("canvas").onchange();
  assert.equal($("fit").disabled, false);
  $("fit").value = "cover";
  $("music").value = "song";
  $("music").onchange();
  $("music-volume").value = "32";
  await $("render").onclick();
  assert.deepEqual(calls[2], ["/api/jobs/source/post/export", { canvas: "portrait", fit: "cover", burn: true,
    srt: srt.replace("你好", "Hi"), music_id: "song", voice_id: "", original_volume: 100, music_volume: 32,
    voice_volume: 100, sharpen: false, interpolate: false }]);
  assert.deepEqual(calls[1], ["/api/jobs/source/post/draft", {revision: 0, draft: calls[2][1]}]);
  assert.deepEqual(drafts.get(source.id).draft, calls[2][1]);
  assert.equal(calls[3], "reload");
  assert.equal(dialog.open, false);
});

test("关闭后过期返回不覆盖新任务，重新打开保留当前页的手工字幕", async () => {
  const { $, actions, add, dialog, setPrepare } = studio();
  add(source);
  add({ ...source, id: "another" });
  let finish;
  setPrepare(new Promise((resolve) => { finish = resolve; }));
  const first = actions[0].onclick();
  dialog.close();
  setPrepare({ ...info, srt: "" });
  await actions[1].onclick();
  $("srt").value = "保留草稿";
  $("srt").oninput();
  finish(info);
  await first;
  assert.equal($("srt").value, "保留草稿");
  dialog.close();
  await actions[1].onclick();
  assert.equal($("srt").value, "保留草稿");
});

async function edit(options = {}, media = info) {
  const page = studio(options);
  page.setPrepare(media);
  page.add(source);
  await page.actions[0].onclick();
  return page;
}

function replace($, name, value, event = "onchange") {
  $(name)[typeof value === "boolean" ? "checked" : "value"] = value;
  $(name)[event]();
}

test("后期改动合并为一次保存，换页恢复未完成字幕、混音、烧录和输出画幅", async () => {
  const media = {...info, audio: [{name:"配乐",id:"music"}, {name:"配音",id:"voice"}]};
  const {$, drafts, tick, storage, calls} = await edit({}, media);
  const raw = "1\n00:00:00,000 -->\n  尚未完成  \n";
  replace($, "srt", raw, "oninput");
  replace($, "canvas", "landscape_hd");
  replace($, "fit", "cover");
  replace($, "music", "music");
  replace($, "voice", "voice");
  for (const key of ["burn", "sharpen", "interpolate"]) replace($, key, true);
  replace($, "music-volume", "21", "oninput");
  replace($, "voice-volume", "120", "oninput");
  replace($, "original-volume", "0", "oninput");
  assert.equal(calls.length, 1);
  assert.equal(storage.size, 1);
  await tick();
  assert.equal(calls.length, 2);
  assert.equal(storage.size, 0);
  assert.match($("draft").textContent, /已存到本机/);
  const next = await edit({drafts}, media);
  assert.equal(next.$("srt").value, raw);
  assert.equal(next.$("canvas").value, "landscape_hd");
  assert.equal(next.$("fit").value, "cover");
  for (const key of ["burn", "sharpen", "interpolate"]) assert.equal(next.$(key).checked, true);
  for (const key of ["music", "voice"]) assert.equal(next.$(key).value, key);
  assert.equal(next.$("music-value").textContent, "21%");
  assert.equal(next.$("voice-value").textContent, "120%");
  assert.equal(next.$("original-value").textContent, "0%");
  assert.equal(next.$("save").disabled, true);
  next.ctx.confirm = () => false;
  await next.$("discard").onclick();
  assert.equal(next.calls.length, 1);
  next.ctx.confirm = () => true;
  await next.$("discard").onclick();
  assert.equal(next.$("srt").value, srt);
  assert.equal(next.$("canvas").value, "original");
  assert.equal(next.$("music").value, "");
  assert.equal(next.$("sharpen").checked, false);
  assert.deepEqual(drafts.get(source.id), {revision: 2, draft: null});
});

test("标签页隐藏时立即提交最后的编辑，小草稿启用 keepalive", async () => {
  const {$, ctx, reply} = await edit();
  const sent = [];
  reply.draft = ({draft}, id, keepalive) => {
    sent.push([id, draft.srt, keepalive]);
    return {saved: true, revision: 1};
  };
  replace($, "srt", "即将离开", "oninput");
  ctx.document.hidden = true;
  ctx.document.onvisibilitychange();
  assert.deepEqual(sent, [[source.id, "即将离开", true]]);
});

test("刷新发生在自动保存之前时可从本标签页恢复，失败可重试", async () => {
  const first = await edit();
  replace(first.$, "srt", "刷新前", "oninput");
  const {$, storage, reply, tick, drafts} = await edit(first);
  assert.equal($("srt").value, "刷新前");
  reply.draft = () => { throw new Error("磁盘写入失败"); };
  await tick();
  assert.match($("draft").textContent, /磁盘写入失败/);
  assert.equal(storage.size, 1);
  delete reply.draft;
  await $("save").onclick();
  assert.equal(storage.size, 0);
  assert.equal(drafts.get(source.id).draft.srt, "刷新前");
});

test("两个窗口编辑的草稿不会自动互相覆盖，可以选择读取另一版或明确覆盖", async () => {
  const first = await edit();
  const second = await edit({drafts: first.drafts});
  replace(first.$, "srt", "甲", "oninput");
  await first.tick();
  replace(second.$, "srt", "乙", "oninput");
  await second.tick();
  assert.match(second.$("draft").textContent, /另一窗口/);
  assert.equal(second.$("save").textContent, "覆盖保存");
  assert.equal(second.$("discard").textContent, "读取最新");
  second.ctx.confirm = () => false;
  await second.$("save").onclick();
  assert.equal(first.drafts.get(source.id).draft.srt, "甲");
  const reload = await edit(second);
  assert.equal(reload.$("srt").value, "乙");
  assert.match(reload.$("draft").textContent, /另一窗口/);
  await reload.tick();
  assert.equal(first.drafts.get(source.id).draft.srt, "甲");
  await reload.$("save").onclick();
  assert.equal(first.drafts.get(source.id).draft.srt, "乙");
  replace(first.$, "srt", "甲的修改", "oninput");
  await first.tick();
  await first.$("discard").onclick();
  assert.equal(first.$("srt").value, "乙");
  assert.equal(first.storage.size, 0);
});

test("保存尚未回执时的编辑依旧按序保存，关闭后不影响其他视频", async () => {
  const {$, tick, reply, dialog, add, actions, calls, storage, drafts} = await edit();
  let finish;
  reply.draft = ({draft}, id) => new Promise(resolve => {
    finish = () => {
      drafts.set(id, {revision: 1, draft});
      resolve({revision: 1, saved: true});
    };
  });
  replace($, "srt", "第一版", "oninput");
  const pending = tick();
  replace($, "srt", "最新编辑", "oninput");
  dialog.close();
  add({...source, id: "other"});
  await actions[1].onclick();
  assert.equal($("srt").value, srt);
  delete reply.draft;
  finish();
  await pending;
  assert.equal(drafts.get(source.id).draft.srt, "最新编辑");
  assert.equal(calls.at(-1)[1].revision, 1);
  assert.equal(calls.at(-1)[0], "/api/jobs/source/post/draft");
  assert.equal(storage.size, 0);
  assert.equal($("srt").value, srt);
  assert.match($("draft").textContent, /自动保存/);
});

test("草稿选过的音频移除后提示重选，不能静默导出无配乐版本", async () => {
  const first = await edit({}, {...info, audio:[{id:"track", name:"配乐"}]});
  replace(first.$, "music", "track");
  await first.tick();
  const {$, drafts, tick} = await edit(first);
  assert.match($("missing").textContent, /配乐素材已移除/);
  assert.equal($("render").disabled, true);
  replace($, "srt", "保留文字", "oninput");
  await tick();
  assert.equal(drafts.get(source.id).draft.music_id, "track");
  replace($, "music", "");
  assert.equal($("render").disabled, false);
  assert.equal($("missing").textContent, "");
});

test("导出失败仍可从源任务草稿继续，迟到的本地文件读取不覆盖新输入", async () => {
  const {$, reply, dialog, drafts} = await edit();
  let finish;
  const file = {size: 120, text: () => new Promise(resolve => { finish = resolve; })};
  const imported = $("file").onchange({target: {files: [file]}});
  replace($, "srt", "新输入", "oninput");
  finish("旧文件");
  await imported;
  assert.equal($("srt").value, "新输入");
  reply.export = () => { throw new Error("时间码有误"); };
  await $("render").onclick();
  assert.match($("status").textContent, /时间码有误/);
  assert.equal(dialog.open, true);
  assert.equal(drafts.get(source.id).draft.srt, "新输入");
  const restored = await edit({drafts});
  assert.equal(restored.$("srt").value, "新输入");
});

test("混音调整废弃旧试听，关闭释放音频，提交只带当前设置和试听标记", async () => {
  const {$, ctx, dialog, calls} = await edit();
  const revoked = [], submitted = [];
  let release;
  const body = {ok:true, headers:{get:() => "confirmed"}, blob:async () => new Blob(["pcm"], {type:"audio/wav"})};
  ctx.AbortController = AbortController;
  ctx.URL = {createObjectURL:() => "blob:mix", revokeObjectURL:value => revoked.push(value)};
  ctx.studioEditQueue = {submitPost:async (id, data) => submitted.push([id, JSON.parse(JSON.stringify(data))])};
  ctx.fetch = () => new Promise(resolve => release = resolve);
  $("mix").play = async () => {};
  $("span").value = "5";
  $("start").valueAsNumber = 0;
  const stale = $("listen").onclick();
  assert.equal($("render").disabled, true);
  replace($, "original-volume", "25", "oninput");
  release(body);
  await stale;
  assert.equal($("mix").hidden, true);
  assert.equal($("render").disabled, false);
  ctx.fetch = async (path, request) => {
    const preview = JSON.parse(request.body);
    assert.equal(path, "/api/jobs/source/post/preview");
    assert.equal(preview.settings.original_volume, 25);
    assert.equal("srt" in preview.settings, false);
    return body;
  };
  await $("listen").onclick();
  assert.equal($("mix").hidden, false);
  replace($, "start", "0.25", "oninput");
  assert.equal($("mix").hidden, true);
  assert.equal(revoked.length, 1);
  await $("listen").onclick();
  await $("render").onclick();
  assert.equal(dialog.open, false);
  assert.equal(revoked.length, 2);
  assert.equal(submitted.length, 1);
  assert.equal(submitted[0][0], "source");
  assert.equal(submitted[0][1].preview_stamp, "confirmed");
  assert.equal(submitted[0][1].settings.original_volume, 25);
  assert.equal(calls.some(item => item[0].endsWith("/export")), false);
});

const checkReport = {source_stamp:"source-stamp", has_audio:true, recommended:"clean",
  warnings:["低频能量集中"], summary:"建议试听", low_percent:97.8, sub_percent:52.5,
  peak_dbfs:-0.5, loudness_lufs:-16.1};

test("原声检查按需运行，采用建议才改草稿，试听和导出沿用同一处理", async () => {
  const media = {...info, source_stamp:"source-stamp"};
  const {$, ctx, calls, reply, drafts, tick} = await edit({}, media);
  assert.equal(calls.length, 1);
  reply.check = async () => ({report:checkReport});
  await $("audio-check").onclick();
  assert.deepEqual(calls[1], ["/api/post/audio-check", {job_id:"source"}]);
  for (const visible of ["低频能量集中", "97.8%", "52.5%", "-0.5 dBTP", "-16.1 LUFS"]) {
    assert.ok($("audio-report").textContent.includes(visible));
  }
  assert.equal($("audio-apply").hidden, false);
  assert.equal($("original-mode").value, "original");
  assert.equal(drafts.size, 0);
  $("audio-apply").onclick();
  assert.equal($("original-mode").value, "clean");
  assert.equal($("audio-apply").hidden, true);
  await tick();
  assert.equal(drafts.get("source").draft.original_mode, "clean");
  const restored = await edit({drafts}, media);
  assert.equal(restored.$("original-mode").value, "clean");
  assert.equal(restored.$("audio-report").textContent, "");
  ctx.AbortController = AbortController;
  ctx.URL = {createObjectURL:() => "blob:mix", revokeObjectURL() {}};
  ctx.fetch = async (path, {body}) => {
    assert.equal(JSON.parse(body).settings.original_mode, "clean");
    return {ok:true, headers:{get:() => "stamp"}, blob:async () => new Blob(["pcm"], {type:"audio/wav"})};
  };
  $("mix").play = async () => {};
  $("span").value = "5";
  $("start").valueAsNumber = 0;
  await $("listen").onclick();
  assert.equal($("mix").hidden, false);
  replace($, "original-mode", "speech");
  assert.equal($("mix").hidden, true);
  await $("render").onclick();
  assert.equal(calls.find(row => row[0].endsWith("/export"))[1].original_mode, "speech");
});

test("检查不会自行恢复已静音的原声，外加配音可独立试听", async () => {
  const {$, reply, calls, tick, drafts} = await edit({}, {...info, source_stamp:"source-stamp",
    audio:[{id:"voice", name:"旁白"}]});
  reply.check = async () => ({report:checkReport});
  replace($, "original-mode", "mute");
  await $("audio-check").onclick();
  assert.equal($("audio-apply").hidden, true);
  assert.equal($("original-volume").disabled, true);
  assert.equal($("listen").disabled, true);
  assert.equal($("render").disabled, false);
  replace($, "voice", "voice");
  assert.equal($("listen").disabled, false);
  await tick();
  assert.equal(drafts.get("source").draft.original_mode, "mute");
  assert.equal(drafts.get("source").draft.voice_id, "voice");
  replace($, "original-mode", "original");
  assert.equal($("original-volume").disabled, false);
  replace($, "original-volume", "0", "oninput");
  assert.equal($("audio-apply").hidden, true);
  await $("render").onclick();
  assert.equal(calls.find(row => row[0].endsWith("/export"))[1].original_volume, 0);
});

test("不应用过期报告，切换视频忽略延迟结果，无声视频仍可添加音轨", async () => {
  const {$, setPrepare, dialog, actions, add, reply, calls} = await edit({}, {...info, source_stamp:"other"});
  reply.check = async () => ({report:checkReport});
  await $("audio-check").onclick();
  assert.match($("audio-report").textContent, /原片已变化/);
  assert.equal($("audio-apply").hidden, true);
  let finish;
  reply.check = () => new Promise(done => {finish = done;});
  const old = $("audio-check").onclick();
  assert.equal($("audio-check").disabled, true);
  dialog.close();
  setPrepare({...info, has_audio:false, audio:[{id:"music",name:"配乐"}], source_stamp:"source-stamp"});
  add({...source, id:"silent"});
  await actions[1].onclick();
  finish({report:checkReport});
  await old;
  assert.equal($("audio-report").textContent, "");
  assert.equal($("audio-apply").hidden, true);
  assert.equal($("audio-check").disabled, true);
  assert.equal($("original-mode").disabled, true);
  assert.equal($("listen").disabled, true);
  replace($, "music", "music");
  assert.equal($("listen").disabled, false);
  assert.equal(calls.filter(([url]) => url === "/api/post/audio-check").length, 2);
});
