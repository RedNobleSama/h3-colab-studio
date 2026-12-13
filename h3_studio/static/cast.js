/* Additional portraits, voices, wardrobe, scene library and SD settings. */
globalThis.studioCast = (() => {
  const labels = {left: "左侧脸", right: "右侧脸", full: "全身", outfit: "服装", voice: "声音"};
  const find = (id) => state.assets.find(a => a.id === id);
  function choices(select, placeholder, items, selected = "") {
    select.replaceChildren(new Option(placeholder, ""));
    for (const item of items) select.add(new Option(item.label, item.id));
    select.value = selected;
  }
  function modelOption(select, name) {
    if (!name) return;
    if (![...select.options].some(o => o.value === name)) select.add(new Option(name + "（待检测）", name));
    select.value = name;
  }
  function loras(caps) {
    const other = imageEngine() === "sdxl" ? "sd15/" : "sdxl/";
    const items = (caps?.sd_loras || []).filter(n => !n.toLowerCase().startsWith(other));
    for (const id of ["sdLora", "sdStyleLora"]) {
      const input = $(id), prior = input.value;
      const empty = id === "sdLora" ? "不加载" : "不叠加";
      choices(input, items.length ? empty : "未发现可用 LoRA", items.map(id => ({id, label:id})));
      if (input.dataset.engine === imageEngine() && prior) modelOption(input, prior);
      input.dataset.engine = imageEngine();
    }
    syncLoras();
  }
  function syncLoras() {
    const first = $("sdLora").value, second = $("sdStyleLora");
    if (!first) second.value = "";
    const hide = !usingSD() || !first;
    $("sdLoraWeightParam").classList.toggle("hidden", hide);
    $("sdStyleLoraParam").classList.toggle("hidden", hide);
    $("sdStyleLoraWeightParam").classList.toggle("hidden", hide || !second.value);
    for (const opt of second.options) opt.disabled = !!first && opt.value === first;
    updateImageCount();
  }
  function recipe(job) {
    if (!confirm("将这张图的模型、提示词、种子与底图载入生图编辑区？会替换该编辑区当前草稿，不会提交。")) return;
    if (job.tray?.some(t => !find(t.id || t))) return toast("找不到原始底图，请先恢复素材。", "err");
    $("profileDialog").close();
    $("imgEngineInput").value = job.engine;
    setMode("image");
    state.tray = (job.tray || []).map(t => ({id:t.id || t}));
    // A raw SD prompt is also stored as the resolved prompt on the completed job.
    const final = (job.final_prompt || "").trim() === (job.prompt || "").trim() ? "" : job.final_prompt || "";
    for (const [key, value] of Object.entries({
      imgAspectInput:job.aspect, imgSeedInput:job.seed, sdCfgInput:job.cfg, sdStepsInput:job.steps,
      sdNegativeInput:job.negative_prompt || "", promptInput:job.prompt || "", finalPromptInput:final,
      sdCountInput:1, sdDenoiseInput:job.task === "I2I" ? job.denoise : 0.7, sdLoraWeight:job.lora_strength ?? 1,
      sdStyleLoraWeight:job.style_lora_strength ?? 0.5,
    })) $(key).value = value;
    modelOption($("sdCheckpointInput"), job.checkpoint);
    $("sdLora").value = "";
    modelOption($("sdLora"), job.lora_name);
    $("sdStyleLora").value = "";
    modelOption($("sdStyleLora"), job.style_lora_name);
    syncLoras();
    $("finalPromptDetails").open = !!final;
    state.rewriteSource = final ? rewriteSource(collectRequestPayload()) : null;
    updateWordCount();
    updateImageCount();
    renderTray();
  }
  function edit(asset) {
    const profile = asset.character_profile || {};
    const button = $("writeProfile"), description = $("profileDescription"), error = $("profileError");
    const dialog = $("profileDialog");
    // A reopened dialog, even for this same picture, is a different draft.
    const active = () => dialog.open && button.onclick === write && dialog.dataset.assetId === asset.id &&
      !description.disabled && find(asset.id)?.kind === "image";
    function write() {
      if (!active()) return;
      if (!globalThis.studioWriter?.request) {
        error.textContent = "AI 填写功能未加载，请刷新页面或手动编辑。";
        error.classList.remove("hidden");
        return;
      }
      error.classList.add("hidden");
      return globalThis.studioWriter.request({
        button, disclosure: "人物主图和当前外观要点",
        read: () => active() ? {kind: "profile", asset_id: asset.id, text: description.value} : null,
        apply: ({prompt}) => { description.value = prompt; },
        error(message) {
          if (!active()) return;
          error.textContent = message;
          error.classList.remove("hidden");
        },
      });
    }
    button.onclick = write;
    const grid = $("profileRefs");
    grid.replaceChildren();
    for (const [key, label] of Object.entries(labels)) {
      const audio = key === "voice";
      const field = document.createElement("label"), select = document.createElement("select");
      field.textContent = label;
      field.className = "param";
      select.id = "link-" + key;
      const candidates = state.assets.filter(a => a.kind === (audio ? "audio" : "image") && a.id !== asset.id);
      choices(select, "不关联", candidates.map(a => ({id:a.id, label:a.name})),
              (audio ? profile.voice_id : profile.views?.[key]) || "");
      field.append(select);
      grid.append(field);
    }
    const reuse = $("reuseRecipe");
    function bindRecipe(job) {
      reuse.classList.toggle("hidden", !IMAGE_ENGINES[job?.engine]?.checkpoint);
      reuse.onclick = () => recipe(job);
    }
    if (!asset.sd_recipe && asset.source_job_id && globalThis.studioHistory) {
      bindRecipe(null);
      studioHistory.details({ids:[asset.source_job_id]}).then(([job]) => {
        if (active()) bindRecipe(job);
      }).catch(() => { if (active()) toast("暂时无法读取原生图参数。", "err"); });
    } else bindRecipe(asset.sd_recipe || state.jobs.find(j => j.id === asset.source_job_id));
  }
  function links() {
    const views = {};
    for (const key of Object.keys(labels)) {
      const id = $("link-" + key).value;
      if (id && key !== "voice") views[key] = id;
    }
    return {views, voice_id:$("link-voice").value || null};
  }
  function render() {
    $("castPanel").classList.toggle("hidden", !usingCharacter());
    if (!usingCharacter()) return;
    const roles = castIds(), container = $("castExtras");
    container.replaceChildren();
    const available = state.assets.filter(a => a.character_profile && !roles.includes(a.id));
    choices($("costarSelect"), available.length ? "从人物档案添加配角" : "可先保存其他人物档案",
      available.map(a => ({id:a.id, label:a.character_profile.name})));
    $("addCostar").disabled = !$("costarSelect").value || roles.length >= 3;
    $("costarSelect").disabled = roles.length >= 3 || !available.length;
    let images = 0, voices = 0;
    roles.forEach((id, i) => {
      const asset = find(id), profile = asset?.character_profile || {};
      const keys = Object.keys(profile.views || {});
      images += keys.length;
      if (profile.voice_id) { voices++; keys.push("voice"); }
      if (!keys.length && i === 0 && asset) return;
      const row = document.createElement("div");
      row.className = "cast-row";
      if (i === 0) row.append("主角");
      else {
        const tag = document.createElement("button");
        tag.className = "tag-btn";
        tag.textContent = "@图片" + (i + 1);
        tag.onclick = () => insertAtCursor(tag.textContent);
        row.append(tag);
      }
      const text = document.createElement("span");
      text.textContent = !asset ? "图片缺失，请重新选择" : [i ? profile.name : "", ...keys.map(k => labels[k])].filter(Boolean).join(" · ");
      row.append(text);
      for (const key of keys) {
        const linked = find(key === "voice" ? profile.voice_id : profile.views[key]);
        if (!linked) continue;
        if (key === "voice") {
          const voice = document.createElement("a");
          voice.textContent = "试听";
          voice.target = "_blank";
          voice.rel = "noopener";
          voice.href = "/media/library/" + encodeURIComponent(linked.file);
          row.append(voice);
        } else if (linked.thumb) {
          const thumb = document.createElement("img");
          thumb.src = "/media/thumbs/" + encodeURIComponent(linked.thumb);
          thumb.alt = thumb.title = labels[key] + " · " + linked.name;
          row.append(thumb);
        }
      }
      if (i) {
        const remove = document.createElement("button");
        remove.className = "btn-link";
        remove.textContent = "移除配角";
        remove.onclick = () => setMode("ref", state.characterId, state.coStarIds.filter(a => a !== id));
        row.append(remove);
      }
      container.append(row);
    });
    $("castSummary").textContent = images || voices || roles.length > 1
      ? `每段引用 ${roles.length} 位人物、${images} 张附图、${voices} 段声音。附图和绑定声音排在普通引用后。` : "";
  }
  function sceneButton(card, asset) {
    const action = document.createElement("button");
    action.textContent = asset.scene_name ? "编辑场景" : "存为场景";
    action.className = "btn-link";
    action.onclick = async ev => {
      ev.stopPropagation();
      const name = prompt("场景名称（留空取消场景标记，保留图片）", asset.scene_name || "");
      if (name === null) return;
      try {
        const result = await api(`/api/assets/${encodeURIComponent(asset.id)}/scene`, {method:"POST",body:JSON.stringify({name})});
        state.assets = state.assets.map(a => a.id === asset.id ? result.asset : a);
        renderAssets();
        renderTray();
        toast(name.trim() ? "已加入场景库。" : "已取消场景标记。", "ok");
      } catch (e) { toast(e.message, "err"); }
    };
    card.appendChild(action);
  }
  function init() {
    $("addCostar").onclick = () => {
      const id = $("costarSelect").value;
      if (id && state.coStarIds.length < 2 && !castIds().includes(id)) setMode("ref", state.characterId, [...state.coStarIds, id]);
    };
    $("costarSelect").onchange = () => { $("addCostar").disabled = !$("costarSelect").value; };
    $("sdLora").onchange = () => {
      if ($("sdStyleLora").value === $("sdLora").value) $("sdStyleLora").value = "";
      syncLoras();
    };
    $("sdStyleLora").onchange = syncLoras;
  }
  return {init, render, edit, links, sceneButton, loras, syncLoras, modelOption};
})();
