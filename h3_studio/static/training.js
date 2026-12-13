/* Character LoRA training uses its own selection. It never consumes the video or SD trays. */
globalThis.studioTraining = (() => {
  let dialog, editor;
  const installing = new Set();
  const field = name => dialog.querySelector("#train-" + name);
  const endpoint = () => $("colabUrlInput").value.trim();
  const normalize = url => url?.replace(/^https:\/\//, "").replace(/\/+$/, "");
  const post = (action, data) => api("/api/training/" + action, {method:"POST", body: JSON.stringify(data)});
  const labels = {left: "左侧脸", right: "右侧脸", full: "全身"};
  const selected = () => editor.rows.filter(row => row.box.checked);

  function status(message, error = false) {
    field("status").textContent = message;
    field("status").classList.toggle("train-error", error);
  }

  function updateSelection() {
    const count = selected().length;
    field("count").textContent = "已选 " + count + " / 32";
    field("count").classList.toggle("train-error", count < 2);
    field("submit").disabled = !editor.ready || count < 2 || editor.busy || !field("checkpoint").value;
    const query = field("search").value.trim().toLowerCase();
    let visible = 0;
    for (const {asset, item, box, caption, write} of editor.rows) {
      const names = [asset.name, asset.character_profile?.name, asset.scene_name].join(" ").toLowerCase();
      item.hidden = (field("only").checked && !box.checked) || !names.includes(query);
      if (!item.hidden) visible++;
      item.classList.toggle("selected", box.checked);
      caption.hidden = write.hidden = !box.checked;
      box.disabled = box.value === field("person").value || (count === 32 && !box.checked);
    }
    field("empty").hidden = !!visible;
    field("empty").textContent = editor.rows.length
      ? "没有匹配的图片，可清空搜索或关闭「只看已选」。"
      : "请先将 SD 成品加入素材库，或上传同一人物的图片。";
  }

  function writeField(button, input, image) {
    const current = editor;
    const person = field("person").value;
    const active = () => dialog.open && editor === current && !current.busy &&
      field("person").value === person && (!image || image.box.checked);
    if (!active()) return;
    if (!globalThis.studioWriter?.request) return status("AI 填写功能未加载，请刷新页面或手动编辑。", true);
    return globalThis.studioWriter.request({
      button,
      disclosure: image ? "这张训练图片和它的当前说明" : "LoRA 名称和当前触发词",
      read() {
        if (!active()) return null;
        return image ? {kind: "caption", asset_id: image.id, text: input.value}
          : {kind: "trigger", name: field("name").value, text: input.value};
      },
      apply({prompt}) {
        input.value = prompt;
        status(image ? "图片说明已填写，请核对动作、服装和背景。" : "触发词已填写，可继续编辑。");
      },
      error: message => { if (active()) status(message, true); },
    });
  }

  function row(asset) {
    const item = document.createElement("div");
    item.className = "train-image";
    const box = document.createElement("input");
    box.type = "checkbox";
    box.value = asset.id;
    box.onchange = () => {
      field("consent").checked = false;
      updateSelection();
    };
    const preview = document.createElement("a");
    preview.href = "/media/library/" + encodeURIComponent(asset.file);
    preview.target = "_blank";
    preview.rel = "noopener";
    preview.title = "查看原图";
    const thumb = document.createElement("img");
    thumb.src = asset.thumb ? "/media/thumbs/" + encodeURIComponent(asset.thumb) : preview.href;
    thumb.alt = asset.name;
    thumb.loading = "lazy";
    preview.append(thumb);
    const group = document.createElement("div"), label = document.createElement("label");
    const title = document.createElement("span"), role = document.createElement("small");
    title.textContent = asset.character_profile?.name || asset.name;
    title.title = asset.name;
    label.append(box, title, role);
    const caption = document.createElement("input");
    caption.type = "text";
    caption.maxLength = 300;
    caption.value = asset.sd_recipe?.view_caption || "";
    caption.placeholder = "选填，如 green apron, in a flower shop";
    caption.setAttribute("aria-label", asset.name + " 的图片说明");
    const write = document.createElement("button");
    write.type = "button";
    write.className = "btn-link";
    write.textContent = "AI 写说明";
    write.setAttribute("aria-label", "用 AI 为 " + asset.name + " 写图片说明");
    write.onclick = () => writeField(write, caption, {id: asset.id, box});
    group.append(label, caption, write);
    item.append(preview, group);
    return {asset, item, box, caption, write, role};
  }

  function selectPerson(initial) {
    const id = field("person").value;
    const profile = editor.rows.find(r => r.asset.id === id)?.asset.character_profile;
    const refs = new Map();
    if (id || initial) refs.set(id || initial, "主图");
    for (const [key, label] of Object.entries(labels)) {
      const view = profile?.views?.[key];
      if (view) refs.set(view, label);
    }
    field("only").checked = field("consent").checked = false;
    field("search").value = "";
    const list = field("list");
    list.replaceChildren();
    // Keep the submitted order identical to the displayed order. The server
    // identifies missing or duplicate pictures by their position in this list.
    const order = [...refs.keys()];
    const priority = id => refs.has(id) ? order.indexOf(id) : order.length;
    editor.rows.sort((a, b) => priority(a.asset.id) - priority(b.asset.id));
    for (const entry of editor.rows) {
      const kind = refs.get(entry.asset.id);
      entry.box.checked = !!kind;
      entry.role.textContent = kind || "";
      list.append(entry.item);
    }
    list.scrollTop = 0;
    updateSelection();
  }

  function checkpoints() {
    const engine = field("engine").value;
    const other = IMAGE_ENGINES[engine === "sdxl" ? "sd15" : "sdxl"].checkpoint;
    const files = editor.files.filter(file => file.split("/").pop() !== other);
    const select = field("checkpoint");
    const known = IMAGE_ENGINES[engine].checkpoint;
    const preferred = editor.preferred?.engine === engine && editor.preferred.checkpoint;
    select.replaceChildren(new Option(files.length ? "请选择同系列模型" : "当前算力端没有该系列模型", ""));
    for (const name of files) select.add(new Option(name, name));
    select.value = files.includes(preferred) ? preferred : files.includes(known) ? known : "";
    select.disabled = !files.length;
    updateSelection();
  }

  async function check() {
    const current = editor;
    const url = endpoint();
    current.ready = false;
    current.files = [];
    field("backup").checked = false;
    field("backup").disabled = true;
    field("drive").textContent = "如需备份，请在 Colab ② 勾选 USE_DRIVE_LORAS，再运行 ③。";
    checkpoints();
    if (!url || $("workerToken").value) {
      status("请先运行新版 Colab ③，填写地址和口令并完成连接检测。", true);
      return;
    }
    status("正在检测训练节点、模型和 Google Drive…");
    field("check").disabled = true;
    try {
      const result = await post("check", {colab_url: url});
      if (editor !== current) return;
      if (endpoint() !== url) throw new Error("算力地址已变化，请重新检测。");
      current.files = result.checkpoints;
      current.url = url;
      current.ready = true;
      if (result.drive_available) {
        field("backup").disabled = false;
        field("drive").textContent = "仅备份训练好的模型，下次挂载时可恢复。";
      }
      if (!current.preferred && !current.files.includes(IMAGE_ENGINES.sdxl.checkpoint) &&
          current.files.includes(IMAGE_ENGINES.sd15.checkpoint)) field("engine").value = "sd15";
      checkpoints();
      status(current.files.length ? "训练节点就绪。成品会下载到本机。" : "请在 Colab 第 ② 步安装 SD 模型。", !current.files.length);
    } catch (e) {
      if (editor === current) status(e.message, true);
    } finally {
      if (editor === current) field("check").disabled = false;
    }
  }

  function open(personId) {
    const assets = state.assets.filter(a => a.kind === "image");
    const portrait = assets.find(a => a.id === personId);
    const preferred = portrait?.sd_recipe || (usingSD() && {engine: imageEngine(), checkpoint: $("sdCheckpointInput").value});
    editor = {rows: assets.map(row), preferred, ready: false, busy: false};
    field("form").reset();
    field("check").disabled = false;
    field("engine").value = preferred?.engine === "sd15" ? "sd15" : "sdxl";
    const person = field("person");
    person.replaceChildren(new Option("手动选图", ""));
    for (const a of assets) if (a.character_profile) person.add(new Option(a.character_profile.name, a.id));
    person.value = portrait?.character_profile ? personId : "";
    selectPerson(portrait?.id);
    dialog.showModal();
    return check();
  }

  function payload() {
    if (!editor.ready || endpoint() !== editor.url || $("workerToken").value) throw new Error("连接已变化，请重新检测训练环境。");
    const images = selected().map(r => ({id: r.asset.id, caption: r.caption.value.trim()}));
    if (images.length < 2 || images.length > 32 || new Set(images.map(i => i.id)).size !== images.length)
      throw new Error("请选择 2–32 张不同的图片。");
    if (images.some(i => i.caption.length > 300)) throw new Error("每张图片的说明最多 300 个字符。");
    const name = field("name").value.trim();
    const trigger = field("trigger").value.trim();
    if (!/^[A-Za-z0-9_-]{1,48}$/.test(name)) throw new Error("名称限 1–48 位英文字母、数字、下划线或短横线。");
    if (!/^[A-Za-z][A-Za-z0-9_]{1,31}$/.test(trigger)) throw new Error("触发词限 2–32 位，以英文字母开头，可含数字和下划线。");
    const checkpoint = field("checkpoint").value;
    if (!checkpoint || !editor.files.includes(checkpoint)) throw new Error("请选择基础模型。");
    const steps = Number(field("steps").value);
    const rank = Number(field("rank").value);
    const learning_rate = Number(field("rate").value);
    const seed = Number(field("seed").value);
    if (!Number.isInteger(steps) || steps < 10 || steps > 2000) throw new Error("训练步数须为 10–2000 的整数。");
    if (![4, 8, 16, 32].includes(rank)) throw new Error("请选择有效的 Rank。");
    if (!(learning_rate >= 0.000001 && learning_rate <= 0.001)) throw new Error("学习率须在 0.000001 到 0.001 之间。");
    if (!field("seed").value || !Number.isSafeInteger(seed) || seed < -1) throw new Error("种子须为 -1 或不超过 9007199254740991 的非负整数。");
    if (!field("consent").checked) throw new Error("请确认你有权使用这些图片进行训练。");
    return {
      colab_url: editor.url, engine: field("engine").value, checkpoint, name, trigger,
      steps, rank, learning_rate, seed, images, consent: true,
      backup: !field("backup").disabled && field("backup").checked,
      ...(state.projectId ? {project_id: state.projectId} : {}),
      ...(field("person").value ? {character_id: field("person").value} : {}),
    };
  }

  async function submit() {
    if (!editor || editor.busy) return;
    let request;
    try { request = payload(); }
    catch (e) { status(e.message, true); return; }
    const message = "将 " + request.images.length + " 张图片及说明上传到 " + request.colab_url +
      "，使用 " + request.checkpoint + " 训练 " + request.steps + " 步。\n" +
      (request.backup ? "训练好的模型还会备份到 Google Drive。\n" : "") +
      "训练将占用 Colab GPU 并可能产生费用，确认提交吗？";
    if (!confirm(message)) return;
    const current = editor;
    current.busy = field("controls").disabled = field("submit").disabled = field("close").disabled = true;
    status("正在上传所选图片并提交训练，请勿重复提交…");
    try {
      await post("start", request);
      globalThis.studioHistory?.latest();
      toast("训练已提交，请在任务区查看进度。", "ok");
      dialog.close();
    } catch (e) {
      status(e.message + " 请先核对任务和算力端队列，再决定是否重试。", true);
    } finally {
      current.busy = field("controls").disabled = field("close").disabled = false;
      if (editor === current) updateSelection();
      await loadJobs();
    }
  }

  function apply(job) {
    const caps = state.colabInfo?.capabilities;
    const different = normalize(job.colab_url) !== normalize(endpoint());
    if (different && !caps?.sd_loras?.includes(job.lora_name)) {
      return toast("请先检测已从 Drive 恢复的模型，或点「安装到当前 Colab」上传本机副本。", "err");
    }
    if (!confirm("将 " + job.name + " 载入 SD 生图？会替换生图草稿中的提示词、模型和底图，暂不提交。")) return;
    $("imgEngineInput").value = job.engine;
    setMode("image");
    state.tray = [];
    state.rewriteSource = null;
    $("promptInput").value = "portrait of " + job.trigger + " person, soft daylight";
    $("finalPromptInput").value = $("sdNegativeInput").value = $("sdBatchNotice").textContent = "";
    $("finalPromptDetails").open = false;
    $("sdCountInput").value = "1";
    $("sdLoraWeight").value = "0.7";
    $("sdStyleLora").value = "";
    $("sdStyleLoraWeight").value = "0.5";
    globalThis.studioCast.modelOption($("sdCheckpointInput"), job.checkpoint);
    globalThis.studioCast.modelOption($("sdLora"), job.lora_name);
    $("sdLoraWeightParam").classList.remove("hidden");
    globalThis.studioCast.syncLoras?.();
    updateWordCount();
    updateImageCount();
    renderTray();
    $("promptInput").focus();
    toast("已载入 LoRA。修改场景时请保留触发词 " + job.trigger + "。", "ok");
  }

  function rememberModel(name) {
    const caps = state.colabInfo?.capabilities;
    if (!caps || !name || caps.sd_loras?.includes(name)) return;
    caps.sd_loras = [...(caps.sd_loras || []), name];
    if (usingSD()) globalThis.studioCast.loras(caps);
  }

  function syncCompleted(previous, current) {
    // A newly downloaded result confirms installation. Old task history
    // alone cannot tell us what is present after a runtime restart.
    const pending = new Set(previous.filter(j => j.mode === "training" && j.status !== "done").map(j => j.id));
    if (!pending.size) return;
    for (const job of current) {
      if (pending.has(job.id) && job.mode === "training" && job.status === "done" && job.local_file &&
          normalize(job.colab_url) === normalize(endpoint())) rememberModel(job.lora_name);
    }
  }

  async function install(job, button) {
    const url = endpoint();
    if (installing.has(job.id)) return;
    if (!url || $("workerToken").value) return toast("请先完成连接检测。", "err");
    if (!confirm("将本机保存的 LoRA「" + job.name + "」上传并安装到 " + url + " 吗？")) return;
    installing.add(job.id);
    button.disabled = true;
    try {
      const result = await post("install", {colab_url: url, job_id: job.id});
      if (url !== endpoint()) return toast("已安装到提交时的 Colab。当前地址已变化，请重新检测。");
      rememberModel(result.lora_name);
      toast(state.colabInfo?.capabilities ? "LoRA 已安装，可以载入 SD 生图。" : "LoRA 已安装，请重新检测当前地址。", "ok");
    } catch (e) { toast(e.message, "err"); }
    finally { button.disabled = false; installing.delete(job.id); }
  }

  function addActions(job, actions) {
    if (job.mode !== "training") return;
    const info = document.createElement("div");
    info.className = "train-job";
    const heading = document.createElement("strong");
    heading.textContent = job.name + " · 触发词 " + job.trigger;
    const details = document.createElement("span");
    details.textContent = [job.image_count + " 张", job.steps + " 步", "Rank " + job.rank,
      job.drive_saved ? "已备份到 Drive" : job.backup && job.status === "done" ? "未备份到 Drive" : ""].filter(Boolean).join(" · ");
    info.append(heading, details);
    if (job.warning) {
      const warning = document.createElement("span");
      warning.className = "train-error";
      warning.textContent = job.warning;
      info.append(warning);
    }
    actions.appendChild(info);
    if (job.status !== "done" || !job.local_file) return;
    const use = document.createElement("button");
    use.className = "btn btn-sm btn-primary";
    use.textContent = "用于 SD 生图";
    use.onclick = () => apply(job);
    const upload = document.createElement("button");
    upload.className = "btn btn-sm btn-secondary";
    upload.textContent = "安装到当前 Colab";
    upload.onclick = () => install(job, upload);
    const download = document.createElement("a");
    download.className = "btn btn-sm btn-ghost";
    download.textContent = "下载 LoRA";
    download.href = "/media/outputs/" + encodeURIComponent(job.local_file);
    download.download = job.local_file;
    actions.appendChild(use);
    actions.appendChild(upload);
    actions.appendChild(download);
  }

  function init() {
    dialog = document.createElement("dialog");
    dialog.className = "studio-dialog train-dialog";
    dialog.setAttribute("aria-labelledby", "train-title");
    dialog.innerHTML = `
      <form id="train-form" novalidate>
        <header class="modal-header">
          <h3 id="train-title">训练人物 LoRA</h3>
          <button class="btn-icon" type="button" id="train-close" aria-label="关闭训练窗口">✕</button>
        </header>
        <fieldset id="train-controls">
          <section>
            <div class="train-line"><strong>训练图片</strong><span id="train-count" aria-live="polite"></span></div>
            <p class="muted">选 2–32 张同一人物的清晰单人照，点击缩略图查看原图。缺少侧脸时可先在主角卡点「生成角度图」，挑选候选图入库。</p>
            <select id="train-person" aria-label="从人物档案选图"></select>
            <div class="train-line train-filter">
              <input type="text" id="train-search" placeholder="搜索图片或人物" aria-label="搜索图片或人物">
              <label><input type="checkbox" id="train-only">只看已选</label>
            </div>
            <p class="muted">可用英文简述每张图的动作、服装和背景。系统会为每张图自动添加触发词。</p>
            <div id="train-list"></div>
            <p id="train-empty" class="muted"></p>
          </section>
          <section>
            <div class="train-line">
              <strong>模型与训练参数</strong>
              <button type="button" class="btn-link" id="train-check">重新检测</button>
            </div>
            <div class="train-fields">
              <label>LoRA 名称<input type="text" id="train-name" placeholder="florist_v1" maxlength="48"></label>
              <div class="train-trigger">
                <div><label for="train-trigger">触发词</label>
                  <button type="button" class="btn-link" id="train-write-trigger" aria-label="用 AI 生成 LoRA 触发词">AI 生成</button>
                </div>
                <input type="text" id="train-trigger" placeholder="xlan01" maxlength="32">
              </div>
              <span class="muted train-wide">触发词用于在 SD 提示词中指定人物。建议用独特的英文与数字组合。</span>
              <label class="train-wide">基础模型系列<select id="train-engine">
                <option value="sdxl">SDXL 1.0</option><option value="sd15">SD 1.5</option>
              </select></label>
              <label class="train-wide">Checkpoint<select id="train-checkpoint"></select></label>
              <label>训练步数<input id="train-steps" type="number" min="10" max="2000" value="300"></label>
              <label>Rank<select id="train-rank"><option>4</option><option selected>8</option><option>16</option><option>32</option></select></label>
              <label>学习率<input id="train-rate" type="number" step="any" min="0.000001" max="0.001" value="0.0001"></label>
              <label>种子（-1 随机）<input id="train-seed" type="number" min="-1" max="9007199254740991" value="-1"></label>
            </div>
            <label class="train-option"><input type="checkbox" id="train-backup" disabled>将 LoRA 备份到 Google Drive</label>
            <div class="muted" id="train-drive"></div>
            <label class="train-option"><input type="checkbox" id="train-consent">我有权使用所选图片进行人物训练</label>
          </section>
        </fieldset>
        <footer class="modal-footer">
          <span id="train-status" class="muted" role="status"></span>
          <button id="train-submit" class="btn btn-primary" type="submit">提交训练</button>
        </footer>
      </form>`;
    document.body.appendChild(dialog);
    dialog.onclose = () => { if (!dialog.open) editor = null; };
    dialog.oncancel = event => { if (editor?.busy) event.preventDefault(); };
    field("form").onsubmit = event => { event.preventDefault(); return submit(); };
    field("person").onchange = () => selectPerson();
    field("search").oninput = field("only").onchange = field("checkpoint").onchange = updateSelection;
    field("engine").onchange = checkpoints;
    field("close").onclick = () => dialog.close();
    field("check").onclick = check;
    field("write-trigger").onclick = () => writeField(field("write-trigger"), field("trigger"));
    $("openTraining").onclick = () => open();
    $("trainCharacter").onclick = () => open(state.characterId);
  }

  return {init, addActions, syncCompleted};
})();
