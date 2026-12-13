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
  const portraitUrl = a => a.thumb ? "/media/thumbs/" + encodeURIComponent(a.thumb)
    : "/media/library/" + encodeURIComponent(a.file);
  const displayName = a => a?.character_profile?.name || a?.name || "未命名图片";
  const traits = [
    ["appearance","外貌","留空沿用档案，如短发、圆框眼镜"],
    ["outfit","服装","深蓝色风衣，浅色围巾"],
    ["voice","声线","轻柔、语速偏慢"],
    ["personality","性格","细心，遇事冷静"],
    ["action","动作与目标","主动递出信件，等对方回应"],
  ];
  const defaults = () => castIds().map((_, i) => ({role:i ? "support" : "lead"}));
  const roleName = item => item.role === "lead" ? "主角" : "配角";
  const element = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  };
  function open(extra = null) {
    const dialog = $("castDialog"), gallery = $("castingGallery"), list = $("castingRoster");
    const source = () => JSON.stringify([state.projectId, state.mode, castIds(), state.castRoles]);
    const before = source(), ids = castIds();
    const parts = new Map((state.castRoles || defaults()).map((item, i) => [ids[i], {...item}]));
    const available = state.assets.filter(a => a.kind === "image");
    const status = $("castingStatus"), search = $("castSearch");
    let expanded = null;
    if (extra && ids.length < 3 && !ids.includes(extra)) {
      ids.push(extra);
      parts.set(extra, {role:"lead"});
    }
    function linkError() {
      const used = new Set(ids);
      for (const id of ids) {
        const profile = find(id)?.character_profile;
        for (const ref of [...Object.values(profile?.views || {}), profile?.voice_id].filter(Boolean)) {
          if (used.has(ref)) return "附图或声音重复，不能同时选作其他人物或共用。";
          used.add(ref);
        }
      }
      return "";
    }
    function check() {
      const leads = ids.filter(id => parts.get(id).role === "lead").length;
      const error = !ids.length ? "选一张或多张单人图。" : !leads ? "请至少保留一位主角。" :
        ids.some(id => find(id)?.kind !== "image") ? "请移除缺失的图片。" :
        ids.some(id => traits.some(([key]) => /[<>\x00-\x1f\x7f-\x9f\u2028\u2029]|@\s*(图片|圖片|影片|视频|視頻|音频|音頻|音訊|主体|主體|Picture|Image|Video|Audio|Subject)\s*\d/i
          .test((parts.get(id)[key] || "").normalize("NFKC")))) ? "设定里请用普通文字，编号和标签请写到故事里。" : linkError();
      $("castingCount").textContent = "已选 " + ids.length + " / 3";
      status.textContent = error || [leads + " 位主角", ids.length > leads ? ids.length - leads + " 位配角" : ""].filter(Boolean).join(" · ");
      status.classList.toggle("post-error", !!error && !!ids.length);
      $("applyCast").disabled = !!error;
      return !error;
    }
    function toggle(id) {
      if (ids.includes(id)) {
        ids.splice(ids.indexOf(id), 1);
        if (expanded === id) expanded = null;
      } else {
        if (ids.length >= 3) return;
        ids.push(id);
        if (!parts.has(id)) parts.set(id, {role:"lead"});
      }
      renderSelection();
    }
    const tiles = new Map();
    search.value = "";
    gallery.replaceChildren();
    for (const asset of available) {
      const tile = element("button", "", "casting-tile");
      const photo = element("img"), marker = element("span");
      photo.loading = "lazy";
      photo.src = portraitUrl(asset);
      photo.alt = "";
      tile.title = displayName(asset);
      tile.dataset.id = asset.id;
      tile.append(photo, marker, element("small", tile.title));
      tile.onclick = () => toggle(asset.id);
      tiles.set(asset.id, {tile, marker, match:[tile.title, asset.name].join(" ").toLowerCase()});
      gallery.append(tile);
    }
    const empty = element("p", "", "muted");
    gallery.append(empty);
    search.oninput = () => {
      let count = 0;
      for (const row of tiles.values()) {
        row.tile.hidden = !row.match.includes(search.value.trim().toLowerCase());
        if (!row.tile.hidden) count++;
      }
      empty.hidden = count > 0;
      empty.textContent = available.length ? "找不到图片，换个关键词试试。" : "还没有图片。请先上传图片，或用 SD 生成人物图并加入素材库。";
    };
    function renderSelection() {
      for (const [id, row] of tiles) {
        const slot = ids.indexOf(id);
        row.tile.setAttribute("aria-pressed", String(slot >= 0));
        row.tile.disabled = slot < 0 && ids.length === 3;
        row.marker.textContent = slot < 0 ? "＋" : String(slot + 1);
      }
      list.replaceChildren();
      if (!ids.length) list.append(element("div", "选择图片后，在这里指定主角、配角和各自的表演。", "casting-empty"));
      ids.forEach((id, i) => {
        const asset = find(id), part = parts.get(id);
        const card = element("div", "", "casting-card"), head = element("div", "", "casting-head");
        const title = displayName(asset), name = element("div"), thumb = element("img");
        if (asset) thumb.src = portraitUrl(asset);
        thumb.alt = "";
        name.append(element("small", "@图片" + (i + 1)), element("strong", title));
        const role = element("select"), remove = element("button", "移除", "btn-link");
        role.setAttribute("aria-label", "人物 " + (i + 1) + " 的角色");
        role.add(new Option("主角", "lead"));
        role.add(new Option("配角", "support"));
        role.value = part.role;
        role.onchange = () => { part.role = role.value; check(); };
        remove.setAttribute("aria-label", "移除人物 " + (i + 1));
        remove.onclick = () => toggle(id);
        head.append(thumb, name, role, remove);
        const detail = element("details"), summary = element("summary"), grid = element("div", "", "trait-fields");
        const caption = () => {
          const count = traits.filter(([key]) => part[key]).length;
          summary.textContent = "外貌、服装、声线、性格和动作" + (count ? " · 已填 " + count : "（选填）");
        };
        caption();
        detail.open = expanded === id;
        detail.ontoggle = () => {
          if (detail.open) expanded = id;
          else if (expanded === id) expanded = null;
        };
        for (const [key, label, hint] of traits) {
          const field = element("label", label), input = element("input");
          input.type = "text";
          input.maxLength = 120;
          input.dataset.trait = key;
          input.placeholder = key === "appearance" && asset?.character_profile?.description ?
            "沿用 · " + asset.character_profile.description : hint;
          input.value = part[key] || "";
          input.oninput = () => {
            if (input.value.trim()) part[key] = input.value.trim();
            else delete part[key];
            caption();
            check();
          };
          field.append(input);
          grid.append(field);
        }
        detail.append(summary, grid);
        card.append(head, detail);
        list.append(card);
      });
      check();
    }
    $("applyCast").onclick = () => {
      if (!check()) return;
      if (source() !== before) {
        status.textContent = "当前创作已切换，请关闭后重新选角。";
        return;
      }
      const assignments = ids.map(id => parts.get(id));
      dialog.close();
      setMode("ref", ids[0], ids.slice(1), assignments);
      $("characterReference").scrollIntoView?.({block:"nearest"});
      globalThis.studioFlow?.refresh();
    };
    search.oninput();
    renderSelection();
    dialog.showModal();
    if (extra && !ids.includes(extra)) status.textContent = "已有三人，请移除一位再加入新图。";
  }
  function render() {
    $("openCast").classList.toggle("hidden", state.mode !== "ref");
    $("castPanel").classList.toggle("hidden", !usingCharacter());
    if (!usingCharacter()) return;
    const roles = castIds(), container = $("castExtras");
    container.replaceChildren();
    const parts = state.castRoles || defaults();
    $("firstCastRole").textContent = roleName(parts[0]);
    const available = state.assets.filter(a => a.kind === "image" && !roles.includes(a.id));
    choices($("costarSelect"), available.length ? "再选一位人物…" : "上传图片后可加人",
      available.map(a => ({id:a.id, label:displayName(a)})));
    $("addLead").disabled = $("addCostar").disabled = !$("costarSelect").value || roles.length >= 3;
    $("castControls").classList.toggle("hidden", roles.length >= 3 || !available.length);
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
      if (i === 0) row.append("关联");
      else if (asset) {
        const photo = element("img");
        photo.src = portraitUrl(asset);
        photo.alt = displayName(asset);
        row.append(photo, element("strong", roleName(parts[i]), "role-label"));
      }
      if (i === 0) row.classList.add("cast-linked");
      else {
        const tag = document.createElement("button");
        tag.className = "tag-btn";
        tag.textContent = "@图片" + (i + 1);
        tag.onclick = () => insertAtCursor(tag.textContent);
        row.append(tag);
      }
      const text = document.createElement("span");
      text.textContent = !asset ? "图片缺失，请重新选择" : [i ? displayName(asset) : "", ...keys.map(k => labels[k])].filter(Boolean).join(" · ");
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
        remove.textContent = "移除" + roleName(parts[i]);
        if (asset) {
          const edit = element("button", asset.character_profile ? "编辑档案" : "保存人物档案", "btn-link");
          edit.onclick = () => editProfile(id);
          row.append(edit);
        }
        remove.onclick = () => setMode("ref", state.characterId, state.coStarIds.filter(a => a !== id));
        row.append(remove);
      }
      container.append(row);
    });
    const leadCount = parts.filter(r => r.role === "lead").length;
    const billing = leadCount > 1 ? leadCount + " 位主角 · " : "";
    $("castSummary").textContent = images || voices || roles.length > 1
      ? `${billing}共选 ${roles.length} 位人物、${images} 张附图、${voices} 段声音。可逐段指定出场，绑定素材跟随人物。` : "";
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
    $("openCast").onclick = () => open();
    $("cancelCast").onclick = $("closeCast").onclick = () => $("castDialog").close();
    function append(role) {
      const id = $("costarSelect").value;
      if (!id || state.coStarIds.length >= 2 || castIds().includes(id)) return;
      const explicit = role === "lead" || state.castRoles || !find(id)?.character_profile;
      const assignments = explicit ? [...(state.castRoles || defaults()), {role}] : null;
      setMode("ref", state.characterId, [...state.coStarIds, id], assignments);
    }
    $("addLead").onclick = () => append("lead");
    $("addCostar").onclick = () => append("support");
    $("costarSelect").onchange = () => {
      $("addLead").disabled = $("addCostar").disabled = !$("costarSelect").value;
    };
    $("sdLora").onchange = () => {
      if ($("sdStyleLora").value === $("sdLora").value) $("sdStyleLora").value = "";
      syncLoras();
    };
    $("sdStyleLora").onchange = syncLoras;
  }
  return {init, render, edit, open, links, sceneButton, loras, syncLoras, modelOption};
})();
