// Exercise the actual enhancement controls without a GPU or a browser runtime.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const read = file => fs.readFileSync(path.join(__dirname, "../h3_studio/static", file), "utf8");
const script = read("enhance.js"), html = read("index.html");
const url = "https://worker.trycloudflare.com";
const video = {id:"v", file:"v test.mp4", name:"test.mp4", kind:"video", width:1280, height:720, duration:5, has_audio:false};
const job = {id:"original", status:"done", local_file:"original 1.mp4", mode:"ref", prompt:"不要发送提示词", seconds:4};

class Element {
  children = [];
  classList = {toggle(key, value) { this[key] = value; }};
  style = {setProperty(key, value) { this[key] = value; }};
  checked = false;
  disabled = false;
  value = "";
  currentTime = 0;
  paused = true;
  replaceChildren(...items) { this.children = items; }
  appendChild(item) { this.children.push(item); }
  add(item) { this.appendChild(item); }
  showModal() { this.open = true; }
  close() { this.open = false; this.onclose(); }
  pause() { this.paused = true; }
  async play() { this.paused = false; }
  removeAttribute(key) { delete this[key]; }
  load() { this.readyState = 0; }
}

function studio() {
  const nodes = {}, calls = [], uploads = [];
  const $ = key => {
    assert.ok(html.includes('id="' + key + '"'), key);
    return nodes[key] ??= new Element();
  };
  const capabilities = {seedvr2:true, latentsync:true, rife:true};
  const state = {
    jobs:[job, {...job, mode:"training"}, {...job, mode:"image"}, {...job, status:"running"}],
    assets:[{...video}, {id:"img",kind:"image"}, {id:"a",name:"a.wav",file:"a.wav",kind:"audio"}],
    projectId:"project", tray:[{id:"img"}], colabInfo:{url, capabilities, gpu:"L4"},
  };
  $("colabUrlInput").value = url + "/";
  $("enhanceForm").reset = () => {
    $("enhanceSize").value = "1080";
    for (const key of ["seedvr2","rife","latentsync"]) $(key).checked = false;
  };
  $("enhanceFile").accept = ".mp4,.mov";
  $("enhanceVoiceFile").accept = ".wav,.mp3";
  const ctx = vm.createContext({
    $, state, document:{createElement: () => new Element(), querySelectorAll: () => []},
    Option:class {constructor(text, value) {this.textContent = text; this.value = value;}},
    async api(path, opts) {
      calls.push({path, method:opts.method, body:JSON.parse(opts.body)});
      return ctx.reply;
    },
    async importAsset(item) { uploads.push(item.id); state.assets.unshift(item); return item; },
    loadAssets() {}, loadJobs() {}, toast() {},
  });
  vm.runInContext(script, ctx);
  const ui = ctx.studioEnhance;
  ui.init();
  const actionButtons = job => {
    const actions = new Element();
    ui.addActions(job, actions);
    return actions.children;
  };
  const select = (key, value) => { $(key).value = value; $(key).onchange(); };
  const check = (key, value = true) => { $(key).checked = value; $(key).onchange(); };
  const submit = () => $("enhanceForm").onsubmit({preventDefault() {}});
  return {ctx, $, ui, state, capabilities, calls, uploads, actionButtons, select, check, submit};
}

test("从已下载任务选择原片并使用原声，保留项目，隔离草稿且不重复提交", async () => {
  const {ctx, $, state, calls, actionButtons, check, submit} = studio();
  for (const item of state.jobs.slice(1)) assert.equal(actionButtons(item).length, 0);
  actionButtons(job)[0].onclick();
  assert.equal($("enhanceJobs").children.length, 1);
  assert.equal($("enhanceAssets").children.length, 1);
  assert.equal($("enhanceVideo").src, "/media/outputs/original%201.mp4");
  assert.equal($("enhanceSubmit").disabled, true);
  check("latentsync");
  check("seedvr2");
  check("rife");
  let finish;
  ctx.reply = new Promise(resolve => { finish = resolve; });
  const request = submit();
  await submit();
  assert.equal($("enhanceClose").disabled, true);
  assert.deepEqual(calls, [{path:"/api/enhance",method:"POST",body:{
    source_job_id:"original", colab_url:url, project_id:"project", seedvr2:true, resolution:1080, latentsync:true, rife:true,
  }}]);
  finish({job:{id:"new"}});
  await request;
  assert.equal($("enhanceDialog").open, false);
  assert.equal($("enhanceVideo").src, undefined);
  assert.deepEqual(state.tray, [{id:"img"}]);
});

test("素材卡打开独立原片，检查短边和配音，未选口型同步时不发送隐藏的音轨", async () => {
  const {ui, $, state, calls, check, select, submit} = studio();
  const card = new Element();
  ui.assetButton(card, video);
  card.children[0].onclick({stopPropagation() {}});
  state.projectId = null;
  assert.equal($("enhanceVideo").src, "/media/library/v%20test.mp4");
  check("latentsync");
  assert.match($("enhanceStatus").textContent, /没有声音/);
  select("enhanceAudio", "a");
  assert.equal($("enhanceVoice").src, "/media/library/a.wav");
  assert.equal($("enhanceSubmit").disabled, false);
  state.assets[0].duration = 45;
  await submit();
  assert.match($("enhanceStatus").textContent, /30 秒/);
  check("latentsync", false);
  check("seedvr2");
  Object.assign($("enhanceVideo"), {readyState:1, videoWidth:1080, videoHeight:1920, duration:45});
  select("enhanceSize", "720");
  assert.match($("enhanceStatus").textContent, /1080p/);
  await submit();
  assert.equal(calls.length, 0);
  select("enhanceSize", "1080");
  await submit();
  assert.deepEqual(calls[0].body, {
    video_id:"v", colab_url:url, seedvr2:true, resolution:1080, latentsync:false, rife:false,
  });
});

test("直接导入视频和配音后仅使用素材 ID，保留服务端失败信息和输入", async () => {
  const {ctx, $, uploads, calls, check, submit} = studio();
  $("openEnhance").onclick();
  const drop = file => $("enhancePreview").ondrop({preventDefault() {}, dataTransfer:{files:[file]}});
  await drop({name:"image.png"});
  assert.equal(uploads.length, 0);
  await drop({...video,id:"new"});
  check("latentsync");
  await $("enhanceVoiceFile").onchange({target:{files:[{id:"voice",kind:"audio",name:"voice.MP3",file:"v.mp3"}]}});
  assert.deepEqual(uploads, ["new","voice"]);
  ctx.reply = Promise.reject(new Error("连接中断"));
  await submit();
  assert.equal(calls[0].body.video_id, "new");
  assert.equal(calls[0].body.audio_id, "voice");
  assert.match($("enhanceStatus").textContent, /连接中断.*队列/);
  assert.equal($("enhanceDialog").open, true);
  assert.equal($("enhanceSubmit").disabled, false);
});

test("缺失依赖、地址变化和未验证的新口令都阻止提交", async () => {
  const {ui, $, capabilities, calls, actionButtons, check, submit} = studio();
  capabilities.rife = false;
  capabilities.missing = {rife:["rife.safetensors"]};
  actionButtons(job)[0].onclick();
  assert.equal($("rife").disabled, true);
  assert.match($("enhanceMissing").textContent, /rife.safetensors/);
  check("rife");
  await submit();
  check("rife", false);
  check("seedvr2");
  assert.equal($("enhanceTunnel").hidden, false);
  $("colabUrlInput").value = "https://different.invalid";
  ui.updateWorker();
  assert.equal($("enhanceTunnel").hidden, true);
  assert.equal($("seedvr2State").textContent, "待检测");
  await submit();
  $("colabUrlInput").value = url;
  $("workerToken").value = "unverified";
  await submit();
  assert.equal(calls.length, 0);
  assert.match($("enhanceStatus").textContent, /口令/);
});

test("仅安装 RIFE 即可单独提交补帧，不会默认开启未安装的模型", async () => {
  const {$, capabilities, calls, actionButtons, check, submit} = studio();
  capabilities.seedvr2 = capabilities.latentsync = false;
  $("colabUrlInput").value = "worker.trycloudflare.com";
  actionButtons(job)[0].onclick();
  assert.ok($("seedvr2").disabled && $("latentsync").disabled);
  check("rife");
  assert.equal($("enhanceSubmit").disabled, false);
  await submit();
  assert.deepEqual(calls[0].body, {project_id:"project", source_job_id:"original",
    colab_url:url, seedvr2:false, resolution:1080, latentsync:false, rife:true});
});

test("已保存的增强任务可离线切换滑动对比、静音原片、同步播放和拖动，关闭释放资源", async () => {
  const {$, actionButtons, check} = studio();
  const result = {...job,mode:"enhance",local_file:"after.mp4",
    enhancement:{video_id:"v",source_file:video.file,rife:true,fps:24}};
  const [compare, again] = actionButtons(result);
  assert.equal(again.textContent, "AI 视频增强");
  compare.onclick();
  const before = $("enhanceBefore"), after = $("enhanceAfter");
  assert.equal(before.src, "/media/library/v%20test.mp4");
  assert.equal(after.src, "/media/outputs/after.mp4");
  assert.match($("enhanceSummary").textContent, /48 fps/);
  assert.equal(before.muted, true);
  assert.equal($("enhancePlay").disabled, true);
  before.readyState = after.readyState = 1;
  after.duration = 4;
  after.onloadedmetadata();
  await $("enhancePlay").onclick();
  assert.equal(before.paused || after.paused, false);
  $("enhanceSeek").value = "1.25";
  $("enhanceSeek").oninput();
  assert.equal(before.currentTime, 1.25);
  assert.equal(after.currentTime, 1.25);
  after.currentTime = 1.6;
  after.ontimeupdate();
  assert.equal(before.currentTime, 1.6);
  check("enhanceWipe");
  $("enhanceSplit").value = "62";
  $("enhanceSplit").oninput();
  assert.equal($("enhancePair").style["--split"], "62%");
  $("enhanceCompareClose").onclick();
  assert.ok(before.paused && after.paused && !after.src && !before.src);
  actionButtons({...result,enhancement:{source_job_id:job.id,source_file:job.local_file}})[0].onclick();
  assert.equal(before.src, "/media/outputs/original%201.mp4");
  before.onerror();
  assert.match($("enhanceCompareHint").textContent, /无法读取/);
});
