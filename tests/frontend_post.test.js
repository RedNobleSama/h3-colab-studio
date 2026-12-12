// Run with node --test tests/frontend_post.test.js. No browser or remote services.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname, "../h3_studio/static/post.js"), "utf8");
const source = { id: "source", mode: "text", status: "done", local_file: "clip.mp4" };
const srt = "1\n00:00:00,000 --> 00:00:01,000\n你好";
const info = { width: 640, height: 360, duration: 1, has_audio: true, audio: [], srt };

function studio() {
  const calls = [], controls = {}, actions = [];
  let prepare = info;
  const dialog = {
    setAttribute() {}, showModal() { this.open = true; }, close() { this.open = false; this.onclose(); },
    querySelector(selector) {
      const id = selector.slice(6);
      assert.ok(this.innerHTML.includes('id="post-' + id + '"'), id);
      return controls[id] ??= {
        classList: { toggle() {} }, value: "", style: {}, checked: false, currentTime: 0,
        load() {}, pause() {}, removeAttribute() {},
        reset() {
          $("canvas").value = "original";
          $("fit").value = "contain";
          for (const key of ["original", "voice", "music"]) $(key + "-volume").value = key === "music" ? "20" : "100";
        },
      };
    },
  };
  const $ = (id) => dialog.querySelector("#post-" + id);
  const ctx = vm.createContext({
    window: {}, toast() {}, loadJobs() { calls.push("reload"); },
    document: { createElement: (tag) => tag === "dialog" ? dialog : {}, body: { appendChild() {} } },
    async api(url, { body }) {
      calls.push([url, JSON.parse(body)]);
      if (url.endsWith("/prepare")) return prepare;
      return { job: { id: "post" } };
    },
  });
  vm.runInContext(script, ctx);
  const ui = ctx.window.studioPost;
  ui.init();
  const add = (job) => ui.addActions(job, { appendChild: (button) => actions.push(button) });
  return { $, actions, add, calls, dialog, setPrepare: (data) => { prepare = data; } };
}

test("后期只接受本地成片并保留字幕下载入口", () => {
  const { add, actions } = studio();
  for (const changes of [{ mode: "image" }, { status: "running" }, { local_file: null }]) add({ ...source, ...changes });
  assert.equal(actions.length, 0);
  add({ ...source, postprocess: { srt } });
  assert.deepEqual(actions.map((a) => a.textContent), ["后期成片", "下载字幕"]);
});

test("字幕、混音与画幅参数用于另存，不发送本地路径或原任务参数", async () => {
  const { $, actions, add, calls, dialog } = studio();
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
  assert.deepEqual(calls[1], ["/api/jobs/source/post/export", { canvas: "portrait", fit: "cover", burn: true,
    srt: srt.replace("你好", "Hi"), music_id: "song", voice_id: "", original_volume: 100, music_volume: 32,
    voice_volume: 100, sharpen: false, interpolate: false }]);
  assert.equal(calls[2], "reload");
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
