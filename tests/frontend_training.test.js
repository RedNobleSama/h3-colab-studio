// Offline tests for the training dialog. No Colab connection or GPU.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname, "../h3_studio/static/training.js"), "utf8");
const url = "https://worker.invalid";
const models = {sdxl: {label:"XL", checkpoint:"xl.safetensors"}, sd15: {label:"15", checkpoint:"15.safetensors"}};
const supported = {checkpoints: ["xl.safetensors", "15.safetensors", "art.safetensors"], drive_available:true};
const trained = {id:"run", mode:"training", status:"done", colab_url:url, local_file:"result 1.safetensors",
  engine:"sdxl", checkpoint:"art.safetensors", lora_name:"sdxl/artist.safetensors", trigger:"lanx", name:"florist",
  image_count:3, steps:300, rank:8, backup:true, drive_saved:false, warning:"Drive 写入失败"};

class Element {
  constructor(tag) { this.tag = tag; }
  children = [];
  checked = false;
  disabled = false;
  value = "";
  classList = {toggle() {}, add(name) { this[name] = true; }, remove(name) { this[name] = false; }};
  dataset = {};
  get options() { return this.children; }
  append(...children) { this.children.push(...children); }
  appendChild(child) { this.append(child); }
  replaceChildren(...children) { this.children = children; }
  add(option) { this.children.push(option); }
  setAttribute(name, value) { this[name] = value; }
  showModal() { this.open = true; }
  close() { this.open = false; this.onclose?.(); }
  focus() { this.focused = true; }
}

function studio() {
  const dialog = new Element("dialog");
  const nodes = {}, actions = new Element("div"), calls = [], messages = [], confirms = [];
  const $ = id => nodes[id] ??= new Element("input");
  const f = id => $("train-" + id);
  dialog.querySelector = selector => {
    assert.ok(dialog.innerHTML.includes('id="' + selector.slice(1) + '"'), selector);
    return $(selector.slice(1));
  };
  f("form").reset = () => {
    for (const [name, value] of Object.entries({steps:"300", rank:"8", rate:"0.0001", seed:"-1", name:"", trigger:""})) f(name).value = value;
  };
  $("colabUrlInput").value = url;
  const image = id => ({id, name:id, file:id + ".png", kind:"image", thumb:id + ".jpg"});
  const state = {
    projectId:"flower", characterId:"portrait", mode:"ref", tray:[{id:"left"}], rewriteSource:"stale",
    assets: [image("outfit"), image("left"), image("full"),
      {...image("extra"), sd_recipe: {view_caption:"right profile"}},
      {...image("portrait"), character_profile: {name:"小岚", views:{left:"left", full:"full", outfit:"outfit"}, voice_id:"voice"},
        sd_recipe: {engine:"sdxl", checkpoint:"art.safetensors"}},
      {id:"voice", kind:"audio"}],
    colabInfo: {capabilities: {sd_loras: []}},
  };
  const replies = {check:supported, start:{job:trained}, install:{lora_name:trained.lora_name}};
  const ctx = vm.createContext({
    $, state, IMAGE_ENGINES:models,
    document:{createElement: tag => tag === "dialog" ? dialog : new Element(tag), body:new Element("body")},
    Option:class { constructor(text, value) { this.textContent = text; this.value = value; } },
    async api(path, opts) {
      assert.equal(opts.method, "POST");
      const key = path.split("/").pop();
      calls.push({path, body:JSON.parse(opts.body)});
      const response = replies[key];
      if (response instanceof Error) throw response;
      return response;
    },
    toast(text) { messages.push(text); },
    confirm(text) { confirms.push(text); return true; },
    loadJobs() {}, setMode(mode) { state.mode = mode; }, usingSD() { return state.mode === "image"; },
    imageEngine() { return $("imgEngineInput").value; },
    studioCast:{modelOption(select, name) { select.value = name; }, loras() {}},
    updateWordCount() {}, updateImageCount() {}, renderTray() {},
  });
  vm.runInContext(script, ctx);
  ctx.studioTraining.init();
  const add = job => ctx.studioTraining.addActions(job, actions);
  const rows = () => Object.fromEntries(f("list").children.map(item => {
    const [preview, group] = item.children;
    const [label, caption, write] = group.children;
    const box = label.children[0];
    return [box.value, {item, preview, box, caption, write}];
  }));
  const submit = () => f("form").onsubmit({preventDefault() {}});
  function fill() {
    f("name").value = "florist";
    f("trigger").value = "lanx";
    f("consent").checked = true;
  }
  return {ctx, $, f, dialog, actions:actions.children, add, rows, submit, fill, calls, messages, confirms, replies, state};
}

// Simulate a delayed answer at the shared writer boundary, without a provider or worker.
function captureWriter(ctx) {
  ctx.studioWriter = {request(options) {
    const body = {...options.read()};
    return {
      body, options,
      finish(prompt) {
        if (JSON.stringify(body) === JSON.stringify(options.read())) options.apply({prompt});
      },
    };
  }};
}

test("逐张写训练说明只发送当前选中图，生成触发词不发送图片，结果可继续修改", async () => {
  const {ctx, $, f, rows, calls, submit} = studio();
  captureWriter(ctx);
  await $("trainCharacter").onclick();
  const r = rows();
  assert.equal(r.extra.write.hidden, true);
  assert.equal(r.extra.write.onclick(), undefined);
  assert.equal(r.left.write.type, "button");
  assert.equal(r.left.write.hidden, false);
  r.left.caption.value = "蓝围裙";
  const caption = r.left.write.onclick();
  assert.equal(caption.options.button, r.left.write);
  assert.match(caption.options.disclosure, /图片/);
  assert.deepEqual(caption.body, {kind:"caption", asset_id:"left", text:"蓝围裙"});
  caption.finish("blue apron, left profile");
  assert.equal(r.left.caption.value, "blue apron, left profile");
  assert.equal(r.portrait.caption.value, "");
  f("name").value = "apron";
  f("trigger").value = "old";
  const trigger = f("write-trigger").onclick();
  assert.deepEqual(trigger.body, {kind:"trigger", name:"apron", text:"old"});
  assert.match(trigger.options.disclosure, /名称.*触发词/);
  trigger.finish("apr03");
  assert.equal(f("trigger").value, "apr03");
  assert.equal(calls.length, 1);
  r.left.caption.value += ", outside";
  f("consent").checked = true;
  await submit();
  assert.equal(calls[1].body.trigger, "apr03");
  assert.equal(calls[1].body.images[1].caption, "blue apron, left profile, outside");
});

test("训练说明或名称变更、取消勾选、重开训练窗口后不接受过期 AI 结果", async () => {
  const {ctx, $, f, rows, dialog, calls} = studio();
  captureWriter(ctx);
  await $("trainCharacter").onclick();
  const {left} = rows();
  const pending = left.write.onclick();
  left.caption.value = "user draft";
  pending.finish("stale");
  assert.equal(left.caption.value, "user draft");
  const unchecked = left.write.onclick();
  left.box.checked = false;
  left.box.onchange();
  assert.equal(left.write.hidden, true);
  assert.equal(unchecked.options.read(), null);
  const trigger = f("write-trigger").onclick();
  f("name").value = "edited";
  trigger.finish("stale");
  assert.equal(f("trigger").value, "");
  f("name").value = "";
  const older = f("write-trigger").onclick();
  dialog.close();
  await $("trainCharacter").onclick();
  assert.equal(older.options.read(), null);
  older.options.error("old error");
  assert.notEqual(f("status").textContent, "old error");
  f("write-trigger").onclick().options.error("请配置密钥");
  assert.equal(f("status").textContent, "请配置密钥");
  assert.equal(calls.length, 2);
});

test("人物档案和角度图只发送主图及对应的外观草稿，不提交或替换其他字段", () => {
  const {ctx, $, state, calls} = studio();
  captureWriter(ctx);
  for (const file of ["cast.js", "portraits.js"]) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, "../h3_studio/static", file), "utf8"), ctx);
  }
  const asset = state.assets.find(a => a.id === state.characterId);
  const dialog = $("profileDialog");
  dialog.dataset.assetId = asset.id;
  $("profileName").value = "私人标签";
  $("profileDescription").value = "银色眼镜";
  ctx.studioCast.edit(asset);
  dialog.showModal();
  const profile = $("writeProfile").onclick();
  assert.deepEqual(profile.body, {kind:"profile", asset_id:"portrait", text:"银色眼镜"});
  profile.finish("黑短发，银色圆框眼镜");
  assert.equal($("profileDescription").value, "黑短发，银色圆框眼镜");
  assert.equal($("profileName").value, "私人标签");
  const old = $("writeProfile").onclick();
  dialog.close();
  ctx.studioCast.edit(asset);
  dialog.showModal();
  assert.equal(old.options.read(), null);
  $("writeProfile").onclick().options.error("模型异常");
  assert.equal($("profileError").classList.hidden, false);
  assert.equal($("profileError").textContent, "模型异常");
  dialog.close();
  $("viewForm").reset = () => {};
  ctx.studioPortraits.init();
  $("poseVariants").onclick();
  $("viewPrompt").value = "round glasses";
  const appearance = $("writeAppearance").onclick();
  assert.deepEqual(appearance.body, {kind:"appearance", asset_id:"portrait", text:"round glasses"});
  appearance.finish("short black hair, round glasses");
  assert.equal($("viewPrompt").value, "short black hair, round glasses");
  const stale = $("writeAppearance").onclick();
  $("viewPrompt").value = "custom hair";
  stale.finish("stale");
  assert.equal($("viewPrompt").value, "custom hair");
  $("writeAppearance").onclick().options.error("角度图错误");
  assert.equal($("viewStatus").textContent, "角度图错误");
  $("viewClose").onclick();
  assert.equal(stale.options.read(), null);
  assert.equal(calls.length, 0);
});

test("人物训练只预选主图、侧脸和全身，可用英文补充每张图，并隔离与训练无关的素材", async () => {
  const {$, f, rows, calls, fill, submit, dialog, state, confirms} = studio();
  await $("trainCharacter").onclick();
  assert.equal(dialog.open, true);
  assert.deepEqual(calls, [{path:"/api/training/check", body:{colab_url:url}}]);
  const r = rows();
  assert.equal(r.portrait.box.checked, true);
  assert.equal(r.portrait.box.disabled, true);
  assert.equal(r.left.caption.hidden, false);
  assert.equal(r.full.box.checked, true);
  assert.equal(r.outfit.box.checked, false);
  assert.equal(r.voice, undefined);
  assert.equal(r.extra.caption.value, "right profile");
  assert.equal(r.extra.preview.href, "/media/library/extra.png");
  assert.equal(f("backup").checked, false);
  assert.equal(f("backup").disabled, false);
  assert.equal(f("checkpoint").value, "art.safetensors");
  assert.deepEqual(f("checkpoint").children.map(o => o.value), ["", "xl.safetensors", "art.safetensors"]);
  f("backup").checked = true;
  r.extra.box.checked = true;
  r.extra.box.onchange();
  r.left.caption.value = "  blue apron  ";
  f("only").checked = true;
  f("only").onchange();
  assert.equal(r.outfit.item.hidden, true);
  fill();
  await submit();
  assert.deepEqual(calls[1], {path:"/api/training/start", body:{
    colab_url:url, name:"florist", trigger:"lanx", engine:"sdxl", checkpoint:"art.safetensors", project_id:"flower",
    character_id:"portrait", steps:300, rank:8, learning_rate:0.0001, seed:-1, backup:true, consent:true,
    images:[{id:"portrait",caption:""}, {id:"left",caption:"blue apron"}, {id:"full",caption:""}, {id:"extra",caption:"right profile"}],
  }});
  assert.match(confirms[0], /4 张.+worker.invalid.+300 步/);
  assert.match(confirms[0], /Google Drive/);
  assert.equal(dialog.open, false);
  assert.deepEqual(state.tray, [{id:"left"}]);
});

test("手动选图、无 Drive、切换基础模型和费用确认，避免错发或重复提交", async () => {
  const {ctx, $, f, replies, rows, submit, fill, calls, confirms, dialog} = studio();
  replies.check = {...supported, drive_available:false};
  await $("openTraining").onclick();
  assert.equal(f("backup").disabled, true);
  assert.equal(f("submit").disabled, true);
  f("engine").value = "sd15";
  f("engine").onchange();
  assert.equal(f("checkpoint").value, "15.safetensors");
  const r = rows();
  fill();
  for (const image of [r.full, r.left]) {
    image.box.checked = true;
    image.box.onchange();
  }
  assert.equal(f("consent").checked, false);
  await submit();
  assert.match(f("status").textContent, /有权/);
  fill();
  for (const [key, value] of Object.entries({trigger:"1word", name:"../path", steps:"2001", seed:"-2", rate:"0.1", rank:"-8"})) {
    const before = f(key).value;
    f(key).value = value;
    await submit();
    f(key).value = before;
  }
  assert.equal(confirms.length, 0);
  const confirm = ctx.confirm;
  ctx.confirm = () => false;
  await submit();
  ctx.confirm = confirm;
  $("colabUrlInput").value = "https://new.invalid";
  await submit();
  assert.equal(calls.length, 1);
  $("colabUrlInput").value = url;
  let finish;
  replies.start = new Promise(resolve => { finish = resolve; });
  const pending = submit();
  await submit();
  assert.equal(f("close").disabled, true);
  assert.equal(calls.length, 2);
  assert.equal(calls[1].body.character_id, undefined);
  assert.equal(calls[1].body.engine, "sd15");
  assert.equal(calls[1].body.backup, false);
  finish({job: trained});
  await pending;
  assert.equal(dialog.open, false);
});

test("检测失败不允许提交，旧检测的迟到结果不会覆盖新窗口", async () => {
  const {$, f, replies, calls, dialog, submit, fill} = studio();
  $("workerToken").value = "not-yet-verified";
  await $("openTraining").onclick();
  assert.equal(calls.length, 0);
  dialog.close();
  $("workerToken").value = "";
  let finish;
  replies.check = new Promise(resolve => { finish = resolve; });
  const old = $("trainCharacter").onclick();
  dialog.close();
  replies.check = new Error("训练节点不可用");
  await $("trainCharacter").onclick();
  finish(supported);
  await old;
  assert.match(f("status").textContent, /训练节点不可用/);
  assert.equal(f("submit").disabled, true);
  fill();
  await submit();
  assert.equal(calls.length, 2);
  replies.check = supported;
  await f("check").onclick();
  replies.start = new Error("请求超时");
  await submit();
  assert.match(f("status").textContent, /核对任务/);
  assert.equal(dialog.open, true);
  assert.equal(f("close").disabled, false);
});

test("仅将当前算力端刚完成的训练加入 SD 列表，历史记录不会污染新运行时", () => {
  const {ctx, state, $} = studio();
  const sync = ctx.studioTraining.syncCompleted;
  const prev = [{...trained, status:"downloading", local_file:null}];
  const caps = state.colabInfo.capabilities;
  sync([], [trained]);
  sync([trained], [trained]);
  $("colabUrlInput").value = "https://other.invalid";
  sync(prev, [trained]);
  assert.equal(caps.sd_loras.length, 0);
  $("colabUrlInput").value = url + "/";
  sync(prev, [trained]);
  sync(prev, [trained]);
  assert.deepEqual([...caps.sd_loras], [trained.lora_name]);
});

test("仅训练成品可下载，切换算力端后显式安装，载入 SD 时清除过期的底图、候选数量和提示词", async () => {
  const {add, actions, $, state, calls, messages} = studio();
  add({...trained, mode:"image"});
  add({...trained, status:"queued"});
  assert.equal(actions.length, 1);
  add(trained);
  const [, info, apply, install, download] = actions;
  assert.match(info.children.at(-1).textContent, /Drive 写入失败/);
  assert.equal(download.href, "/media/outputs/result%201.safetensors");
  const next = "https://new.invalid";
  $("colabUrlInput").value = next;
  $("finalPromptInput").value = "wrong";
  $("sdCountInput").value = "4";
  apply.onclick();
  assert.match(messages[0], /Drive/);
  assert.equal(state.mode, "ref");
  await install.onclick();
  assert.deepEqual(calls, [{path:"/api/training/install",body:{job_id:"run",colab_url:next}}]);
  apply.onclick();
  assert.equal(state.mode, "image");
  assert.equal(state.tray.length, 0);
  assert.equal(state.rewriteSource, null);
  assert.equal($("finalPromptInput").value, "");
  assert.equal($("sdCountInput").value, "1");
  assert.equal($("sdCheckpointInput").value, trained.checkpoint);
  assert.equal($("sdLora").value, trained.lora_name);
  assert.equal($("sdLoraWeight").value, "0.7");
  assert.match($("promptInput").value, /lanx/);
  assert.equal(calls.length, 1);
});
