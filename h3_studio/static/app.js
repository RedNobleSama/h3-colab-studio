/* H3 Colab Studio frontend controller */
const state = {
  config: null,
  assets: [],
  jobs: [],
  assetFilter: "all",
  mode: "ref", // ref | frames | text | image
  tray: [],    // [{id, extend:false, use_audio:true}]
  characterId: null,
  coStarIds: [],
  projectId: null,
  firstId: null,
  lastId: null,
  videoAspectSelected: false,
  clearGeminiKey: false,
  clearOpenaiKey: false,
  colabInfo: null,
  rewriteSource: null,
  segmented: false,
  storyboard: null,
};

const $ = (id) => document.getElementById(id);

const IMAGE_ENGINES = {
  ph3: { label: "P-H3 Image" },
  sdxl: { label: "SDXL 1.0", checkpoint: "sd_xl_base_1.0.safetensors", side: 1024 },
  sd15: { label: "SD 1.5", checkpoint: "v1-5-pruned-emaonly.safetensors", side: 512 },
};

function imageEngine() {
  return $("imgEngineInput").value || "ph3";
}

function usingSD() {
  return state.mode === "image" && imageEngine() !== "ph3";
}

function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $("toasts").appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  const data = await res.json().catch(() => ({ ok: false, error: `HTTP ${res.status}` }));
  if (!res.ok || data.ok === false) {
    throw new Error(data.error || `请求失败 (${res.status})`);
  }
  return data;
}

function fmtTime(sec) {
  if (sec == null || !isFinite(sec)) return "--";
  sec = Math.max(0, Math.round(sec));
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return m > 0 ? `${m}分${String(s).padStart(2, "0")}秒` : `${s}秒`;
}

function escapeHtml(s) {
  return String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// ------------------------------------------------------------------ Colab connection

let colabCheckId = 0;

function onColabUrlChanged() {
  // 检测可能还在等待远端响应，旧地址的结果不能覆盖新地址的状态。
  colabCheckId++;
  $("workerToken").value = "";
  $("workerToken").placeholder = "Colab 口令";
  for (const id of ["sdCheckpointInput", "sdLora"]) {
    $(id).dataset.engine = "";
    $(id).value = "";
  }
  state.colabInfo = null;
  $("btnCheckColab").disabled = false;
  $("btnCheckColab").textContent = "连接检测";
  renderColabStatus(null);
}

function renderColabStatus(info, errMsg = "") {
  updateCheckpoints(info?.capabilities);
  globalThis.studioEnhance?.updateWorker(errMsg);
  $("workerAdvice").classList.toggle("hidden", !info?.advice?.length);
  $("workerAdviceBody").textContent = (info?.advice || []).join(" ");
  if (info?.has_colab_token) $("workerToken").placeholder = "已保存口令";
  const dot = $("connDot");
  const summary = $("gpuSummary");
  const badges = $("capBadges");
  badges.innerHTML = "";

  if (!info) {
    dot.className = errMsg ? "status-dot err" : "status-dot";
    dot.title = errMsg ? "检测失败" : "尚未检测";
    if (errMsg) {
      summary.innerHTML = `<span style="color:#fca5a5">${escapeHtml(errMsg)}</span>`;
    } else if ($("colabUrlInput").value.trim()) {
      summary.textContent = "当前地址尚未检测。提交成功后会自动保存该地址。";
    } else {
      summary.innerHTML = '请运行 <code>colab/H3_Colab_Worker.ipynb</code> 并将链接贴到上方。';
    }
    return;
  }

  dot.className = "status-dot ok";
  dot.title = "已连接";
  summary.textContent = `已连接 Colab GPU：${info.gpu} · ${info.vram_total_gb} GiB VRAM（空闲 ${info.vram_free_gb} GiB）· 延迟 ${info.latency_ms}ms`;

  const caps = info.capabilities || {};
  const list = [
    ["H3 核心模型", "core_h3"],
    ["SelfLift 增强", "enhanced"],
    ["Motion Context 延伸", "motion_context"],
    ["P-H3 生图/修图", "ph3_image"],
    ["Stable Diffusion", "sd_image"],
  ];
  if (caps.seedvr2) list.push(["SeedVR2 修复", "seedvr2"]);
  if (caps.rife) list.push(["RIFE 补帧", "rife"]);
  if (caps.latentsync) list.push(["口型同步", "latentsync"]);
  for (const [label, key] of list) {
    const ok = caps[key];
    const b = document.createElement("span");
    b.className = `badge ${ok ? "ok" : "warn"}`;
    b.textContent = `${ok ? "✓" : "○"} ${label}`;
    const missing = caps.missing?.[key];
    if (!ok && missing?.length) {
      b.title = "未检测到以下依赖\n" + missing.join("\n");
      b.textContent += `（缺 ${missing.length} 项）`;
    }
    badges.appendChild(b);
  }
}

async function checkColab(save = true) {
  const url = $("colabUrlInput").value.trim();
  if (!url) {
    toast("请先粘贴 Colab ③ 输出的 trycloudflare 链接", "err");
    return;
  }
  const btn = $("btnCheckColab");
  if (btn.disabled) return;
  const checkId = ++colabCheckId;
  const token = save ? $("workerToken").value.trim() : "";
  btn.disabled = true;
  btn.textContent = "检测中...";
  try {
    const info = await api("/api/colab/check", {
      method: "POST",
      body: JSON.stringify({ colab_url: url, save, ...(token ? { colab_token: token } : {}) }),
    });
    if (checkId !== colabCheckId) return;
    if (save && state.config) state.config.colab_url = info.url || url;
    if (token && token === $("workerToken").value.trim()) $("workerToken").value = "";
    state.colabInfo = info;
    renderColabStatus(info);
    toast(`已连接 ${info.gpu} (${info.vram_total_gb} GiB)`, "ok");
  } catch (e) {
    if (checkId !== colabCheckId) return;
    state.colabInfo = null;
    renderColabStatus(null, e.message);
    toast(e.message, "err");
  } finally {
    if (checkId === colabCheckId) {
      btn.disabled = false;
      btn.textContent = "连接检测";
    }
  }
}

// ------------------------------------------------------------------ Assets

async function loadAssets() {
  const data = await api("/api/assets");
  state.assets = data.assets || [];
  renderAssets();
  renderTray();
  renderFrames();
}

async function importAsset(file) {
  const res = await fetch("/api/assets/upload", {
    method: "POST",
    headers: { "X-Filename": encodeURIComponent(file.name) },
    body: file,
  });
  const data = await res.json();
  if (!res.ok || !data.ok) throw new Error(data.error || "上传失败");
  return data.asset;
}

async function uploadFiles(files) {
  for (const file of files) {
    try {
      await importAsset(file);
      toast(`已导入本地素材：${file.name}`, "ok");
    } catch (e) {
      toast(`${file.name}: ${e.message}`, "err");
    }
  }
  await loadAssets().catch((e) => toast(e.message, "err"));
}

function renderAssets() {
  const list = $("assetList");
  const characters = state.assetFilter === "character";
  const scenes = state.assetFilter === "scene";
  const filtered = state.assets.filter((a) => characters ? !!a.character_profile : scenes ? !!a.scene_name : state.assetFilter === "all" || a.kind === state.assetFilter);
  if (!filtered.length) {
    const hint = characters ? "还没有人物档案。在参考生视频中选好人物，点击「保存人物档案」即可在这里复用。"
      : scenes ? "在图片卡下点「存为场景」，即可在这里选择场景图。"
      : "暂无素材，点击上方按钮或直接拖拽文件导入。";
    list.innerHTML = `<div class="empty-hint" style="grid-column:1/-1;text-align:center;padding:24px 8px;">${hint}</div>`;
    return;
  }
  list.innerHTML = "";
  for (const a of filtered) {
    const card = document.createElement("div");
    card.className = "asset-card";
    const profile = a.character_profile;
    card.title = characters ? profile.description || "点击用作视频人物参考" : "点击添加到当前创作槽";
    const thumbHtml = a.thumb
      ? `<img class="asset-thumb" src="/media/thumbs/${encodeURIComponent(a.thumb)}" loading="lazy" />`
      : `<div class="asset-audio-thumb">${a.kind === "audio" ? "🎵" : "🎬"}</div>`;
    const subInfo = [
      profile ? "人物" : a.kind === "image" ? "图" : a.kind === "video" ? "视频" : "音频",
      a.width && a.height ? `${a.width}×${a.height}` : "",
      a.duration ? `${Number(a.duration.toFixed(2))}s` : "",
    ].filter(Boolean).join(" · ");

    card.innerHTML = `
      ${thumbHtml}
      <button class="asset-del" title="删除素材">✕</button>
      <div class="asset-meta">
        <div class="asset-name">${escapeHtml((scenes && a.scene_name) || profile?.name || a.scene_name || a.name)}</div>
        <div class="asset-info">${escapeHtml(subInfo)}</div>
      </div>
    `;
    if ((state.mode === "ref" || characters) && a.kind === "image") {
      const role = document.createElement("button");
      role.className = "asset-character";
      role.disabled = usingCharacter() && a.id === state.characterId;
      role.textContent = role.disabled ? "当前人物" : "设为人物";
      role.onclick = (ev) => { ev.stopPropagation(); selectCharacter(a); };
      card.appendChild(role);
    }
    if (a.kind === "image") globalThis.studioCast?.sceneButton(card, a);
    if (a.kind === "video") globalThis.studioEnhance?.assetButton(card, a);
    card.querySelector(".asset-del").addEventListener("click", async (ev) => {
      ev.stopPropagation();
      if (!confirm(`永久删除本地素材库中的「${profile?.name || a.name}」及其${profile ? "人物档案和" : ""}缩略图？此操作无法撤销。`)) return;
      try {
        await api(`/api/assets/${encodeURIComponent(a.id)}`, { method: "DELETE" });
        state.tray = state.tray.filter((t) => t.id !== a.id);
        if (state.coStarIds.includes(a.id)) changeCharacter(state.characterId, state.coStarIds.filter((id) => id !== a.id));
        if (state.characterId === a.id) {
          changeCharacter(null);
          updateImageUI();
        }
        if (state.firstId === a.id) state.firstId = null;
        if (state.lastId === a.id) state.lastId = null;
        await loadAssets();
      } catch (e) {
        toast(e.message, "err");
      }
    });
    card.addEventListener("click", () => characters ? selectCharacter(a) : onAssetClick(a));
    list.appendChild(card);
  }
}

function onAssetClick(asset) {
  if (state.mode === "text") {
    toast("纯文生视频模式不需要素材，可切换到「参考生视频」或「首尾帧」", "");
    return;
  }
  if (state.mode === "frames") {
    if (asset.kind !== "image") {
      toast("首尾帧模式仅支持图片素材", "err");
      return;
    }
    if (!state.firstId) {
      state.firstId = asset.id;
    } else if (!state.lastId && state.firstId !== asset.id) {
      state.lastId = asset.id;
    } else {
      state.firstId = asset.id;
    }
    renderFrames();
    return;
  }
  if (state.mode === "image" && asset.kind !== "image") {
    toast("生图 / 修图模式仅支持图片参考。", "err");
    return;
  }
  if ((usingCharacter() && castIds().includes(asset.id)) || state.tray.some((t) => t.id === asset.id)) {
    toast("该素材已在当前引用槽中", "");
    return;
  }
  if (usingSD() && imageTray().length) {
    toast("SD 图生图仅支持一张底图，请先移除已选图片。", "err");
    return;
  }
  state.tray.push({ id: asset.id, extend: false, use_audio: true });
  renderTray();
}

function insertAtCursor(tag) {
  const ta = $("promptInput");
  const start = ta.selectionStart || 0;
  const end = ta.selectionEnd || 0;
  ta.value = ta.value.slice(0, start) + tag + " " + ta.value.slice(end);
  ta.focus();
  const pos = start + tag.length + 1;
  ta.setSelectionRange(pos, pos);
  updateStoryboardWarning();
}

function imageTray() {
  return state.tray
    .filter((t) => state.assets.some((a) => a.id === t.id && a.kind === "image"))
    .map((t) => ({ id: t.id }));
}

function usingCharacter() {
  return state.mode === "ref" && !!state.characterId;
}

function castIds() {
  return state.characterId ? [state.characterId, ...state.coStarIds] : [];
}

function videoReferences() {
  if (!usingCharacter()) return { tray: state.tray };
  const character = state.assets.find((a) => a.id === state.characterId);
  return {
    character_id: state.characterId,
    expected_character_description: character?.character_profile?.description || "",
    ...(state.coStarIds.length ? { co_star_ids: state.coStarIds } : {}),
    expected_cast: castIds().map((id) => {
      const profile = state.assets.find((a) => a.id === id)?.character_profile;
      return [id, profile?.description || "", profile?.views || {}, profile?.voice_id || null];
    }),
    tray: [...castIds().map((id) => ({ id })), ...state.tray],
  };
}

function selectCharacter(asset, others = null) {
  if (state.characterId && state.characterId !== asset.id &&
      !confirm("要更换人物参考图吗？已有视频描述和其他参考素材会保留，请检查图片编号。")) return;
  if (others?.some((id) => !state.assets.some((a) => a.id === id && a.character_profile))) {
    return toast("配角档案已移除，请重新选择人物。", "err");
  }
  setMode("ref", asset.id, others ?? undefined);
  $("characterReference").scrollIntoView?.({ block: "nearest" });
  $("promptInput").focus();
  toast("已设为人物参考。填写动作、场景和对白即可生成视频。", "ok");
}

function changeCharacter(id, others = id ? state.coStarIds.filter((a) => a !== id) : []) {
  // Main-prompt labels refer to tray positions. Keep each scene linked to its
  // original image when promoting an image or moving the lead out of slot 1.
  const draft = state.mode === "image" ? mediaDrafts.get("video") : null;
  const input = $("promptInput");
  const tray = draft?.tray ?? state.tray;
  const images = tray.filter((t) => state.assets.some((a) => a.id === t.id && a.kind === "image")).map((t) => t.id);
  const before = [...castIds(), ...images];
  const roles = id ? [id, ...others] : [];
  const after = [...roles, ...images.filter((a) => !roles.includes(a))];
  const prompt = (draft?.prompt ?? input.value).replace(/(@(?:图片|圖片|Image)\s?)(\d+)/gi, (tag, prefix, n) => {
    const old = before[Number(n) - 1];
    if (!old) return tag;
    if (old === state.characterId) return id ? tag : /image/i.test(tag) ? "the main character" : "主角";
    const slot = after.indexOf(old);
    return slot < 0 ? (/image/i.test(tag) ? "the other character" : "配角") : prefix + (slot + 1);
  });
  if (draft) draft.prompt = prompt;
  else input.value = prompt;
  state.characterId = id;
  state.coStarIds = others;
  if (state.mode === "ref") state.tray = tray.filter((t) => !roles.includes(t.id));
}

function editProfile() {
  const asset = state.assets.find((a) => a.id === state.characterId);
  if (!asset) return;
  const dialog = $("profileDialog");
  const profile = asset.character_profile;
  dialog.dataset.assetId = asset.id;
  $("profilePhoto").src = $("characterThumb").src;
  $("profileName").value = profile?.name || "";
  $("profileDescription").value = profile?.description || "";
  $("profileError").classList.add("hidden");
  $("btnDeleteProfile").classList.toggle("hidden", !profile);
  globalThis.studioCast?.edit(asset);
  dialog.showModal();
  $("profileName").focus();
}

async function updateProfile(remove = false) {
  const dialog = $("profileDialog");
  const id = dialog.dataset.assetId;
  if ($("btnSaveProfile").disabled || !id) return;
  if (remove && !confirm("移除这份人物档案？原图和当前人物引用会保留，之后生成将不再使用档案里的外观要点。")) return;
  const name = $("profileName").value.trim();
  const description = $("profileDescription").value.trim();
  const fields = ["profileName", "profileDescription", "btnCloseProfile", "btnDeleteProfile", "btnSaveProfile"];
  fields.forEach((field) => { $(field).disabled = true; });
  try {
    if (!remove && !name) throw new Error("请填写人物名称。");
    const opts = remove ? { method: "DELETE" } : { method: "POST", body: JSON.stringify({ name, description, ...globalThis.studioCast?.links() }) };
    const { asset } = await api(`/api/assets/${encodeURIComponent(id)}/character`, opts);
    if (asset?.id !== id) throw new Error("未收到更新后的图片，请刷新素材库。");
    state.assets = state.assets.map((a) => a.id === id ? asset : a);
    renderAssets();
    renderTray();
    dialog.close();
    toast(remove ? "已移除档案，原图已保留。" : "档案已保存，可在素材库「人物」中复用。", "ok");
  } catch (e) {
    $("profileError").textContent = e.message;
    $("profileError").classList.remove("hidden");
  } finally {
    fields.forEach((field) => { $(field).disabled = false; });
  }
}

function renderTray() {
  updateStoryboardWarning();
  $("segmentRefHint").classList.toggle("hidden", state.mode !== "ref");
  $("extendDurationHint").classList.toggle("hidden", state.mode !== "ref" || !state.tray.some((t) => t.extend));
  const box = $("trayItems");
  const map = Object.fromEntries(state.assets.map((a) => [a.id, a]));
  const character = usingCharacter() && map[state.characterId];
  $("characterStart").classList.toggle("hidden", state.mode !== "ref" || usingCharacter() || state.tray.length > 0);
  $("characterReference").classList.toggle("hidden", !character);
  if (character) {
    $("characterThumb").src = character.thumb ? `/media/thumbs/${encodeURIComponent(character.thumb)}`
      : `/media/library/${encodeURIComponent(character.file)}`;
    $("characterThumb").title = character.name;
    const profile = character.character_profile;
    $("characterTitle").textContent = profile?.name || "人物参考";
    $("characterDescription").textContent = profile?.description || "每段都参考人物外貌，构图和背景可变。";
    $("btnEditCharacter").textContent = profile ? "编辑档案" : "保存人物档案";
  }
  globalThis.studioCast?.render();
  const items = state.tray.map((t) => ({ ...t, asset: map[t.id] })).filter((x) => x.asset);
  const visible = state.mode === "image" ? items.filter((x) => x.asset.kind === "image") : items;
  $("sdTrayWarning").classList.toggle("hidden", !usingSD() || visible.length <= 1);
  $("sdDenoiseParam").classList.toggle("hidden", !usingSD() || visible.length !== 1);

  if (!visible.length) {
    box.innerHTML = character
      ? `<div class="empty-hint">可继续添加场景图（@图片${castIds().length + 1}）、动作视频或声音参考。</div>`
      : usingSD()
      ? '<div class="empty-hint">当前为文生图。点击左侧的一张图片可切换为图生图。</div>'
      : state.mode === "image"
        ? '<div class="empty-hint">留空为文生图 (T2I)；从左侧添加图片可修图/融合（第 1 张为待编辑主图，最多 8 张）。</div>'
        : '<div class="empty-hint">暂未选择素材。Ref2VA 支持最多 9 图 / 3 视频 / 3 音频；勾选视频「延伸」可无缝续写原片。</div>';
    return;
  }

  box.innerHTML = "";
  const counters = { image: usingCharacter() ? castIds().length : 0, video: 0, audio: 0 };
  for (const item of visible) {
    const a = item.asset;
    const isExt = state.mode === "ref" && item.extend && a.kind === "video";
    let tagLabel = "";
    if (!isExt) {
      counters[a.kind] += 1;
      const cn = a.kind === "image" ? "图片" : a.kind === "video" ? "视频" : "音频";
      tagLabel = `@${cn}${counters[a.kind]}`;
    }

    const pill = document.createElement("div");
    pill.className = `tray-pill ${isExt ? "extend-on" : ""}`;
    const thumb = a.thumb ? `<img src="/media/thumbs/${encodeURIComponent(a.thumb)}" />` : `<span>${a.kind === "audio" ? "🎵" : "🎬"}</span>`;
    pill.innerHTML = `
      ${thumb}
      ${isExt ? '<span class="badge ok">🧵 延伸原片</span>' : usingSD() ? '<span class="badge">底图</span>' : `<button class="tag-btn" title="插入到提示词">${tagLabel}</button>`}
      <span style="max-width:110px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(a.name)}</span>
      ${
        state.mode === "ref" && a.kind === "video"
          ? `<label class="ext-toggle" title="以该视频结尾 22 帧作为运动上下文续写并自动拼接"><input type="checkbox" ${isExt ? "checked" : ""} />延伸</label>`
          : ""
      }
      <button class="btn-icon" style="font-size:12px" title="移除">✕</button>
    `;
    const tagBtn = pill.querySelector(".tag-btn");
    if (tagBtn) tagBtn.addEventListener("click", () => insertAtCursor(tagLabel));

    const extChk = pill.querySelector('input[type="checkbox"]');
    if (extChk) {
      extChk.addEventListener("change", () => {
        for (const t of state.tray) {
          if (t.id === item.id) t.extend = extChk.checked;
          else if (extChk.checked) t.extend = false;
        }
        renderTray();
      });
    }
    pill.querySelector(".btn-icon").addEventListener("click", () => {
      state.tray = state.tray.filter((t) => t.id !== item.id);
      renderTray();
    });
    box.appendChild(pill);
  }
}

function renderFrames() {
  const map = Object.fromEntries(state.assets.map((a) => [a.id, a]));
  const renderSlot = (elId, aid, clearFn) => {
    const el = $(elId);
    const a = aid ? map[aid] : null;
    if (!a) {
      el.textContent = elId === "firstSlotBody" ? "从左侧点击图片设为首帧" : "从左侧点击图片设为尾帧（可选）";
      return;
    }
    el.innerHTML = `
      <img src="/media/thumbs/${encodeURIComponent(a.thumb || "")}" />
      <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(a.name)}</span>
      <button class="btn-link">清除</button>
    `;
    el.querySelector("button").addEventListener("click", clearFn);
  };
  renderSlot("firstSlotBody", state.firstId, () => { state.firstId = null; renderFrames(); });
  renderSlot("lastSlotBody", state.lastId, () => { state.lastId = null; renderFrames(); });
}

// ------------------------------------------------------------------ Mode switching

function updateCheckpoints(caps) {
  if (!usingSD()) return;
  globalThis.studioCast?.loras(caps);
  const engine = imageEngine();
  const { label, checkpoint, side } = IMAGE_ENGINES[engine];
  const other = IMAGE_ENGINES[engine === "sdxl" ? "sd15" : "sdxl"].checkpoint;
  const select = $("sdCheckpointInput");
  const previous = select.dataset.engine === engine ? select.value : "";
  const choices = new Set([checkpoint, ...(caps?.sd_checkpoints || [])]);
  select.innerHTML = "";
  select.dataset.engine = engine;
  for (const file of choices) {
    if (file.split(/[\\/]/).pop() === other) continue;
    const option = document.createElement("option");
    option.value = file;
    option.textContent = file === checkpoint ? `${file}（${caps?.[engine] === false ? "未检测到" : "默认"}）` : file;
    select.appendChild(option);
  }
  select.value = choices.has(previous) ? previous : checkpoint;
  // A draft can be restored before the worker catalog arrives. Never silently
  // substitute a default checkpoint for a saved model on the same worker.
  if (previous && !choices.has(previous)) globalThis.studioCast?.modelOption(select, previous);
  const hint = $("sdCheckpointHint");
  const missing = caps?.sd_image === false;
  hint.classList.toggle("param-warn", missing);
  hint.textContent = missing
    ? "未检测到可用的 SD 环境。请在 Colab 第 ② 步下载模型，再启动后端并重新检测。"
    : `按画幅自动匹配尺寸，方形为 ${side} × ${side}。` +
      (caps?.sd_checkpoints?.length ? `自定义模型请选择与 ${label} 同系列的文件。` : "连接检测后可选择其他模型文件。");
}

const promptDrafts = new Map();
let promptContext = "video";
const defaultHint = $("promptHint").textContent;
const defaultPlaceholder = $("promptInput").placeholder;

function updateImageCount() {
  const count = Number($("sdCountInput").value || 1);
  const batch = usingSD() && count > 1;
  $("sdCountHint").classList.toggle("hidden", !batch);
  $("sdBatchNotice").classList.toggle("hidden", !usingSD() || !$("sdBatchNotice").textContent);
  if (state.mode === "image" && !$("btnGenerate").disabled) {
    const label = IMAGE_ENGINES[imageEngine()].label;
    $("btnGenerate").textContent = batch ? `提交到 Colab ${label} 生成 ${count} 张候选图` : `🎨 提交到 Colab ${label} 生成图片`;
  }
}

function updateImageUI() {
  const image = state.mode === "image";
  const sd = usingSD();
  const engine = imageEngine();
  const context = image ? engine : "video";
  if (context !== promptContext) {
    // Keep each model's final prompt separate.
    const field = $("finalPromptInput");
    promptDrafts.set(promptContext, { text: field.value, source: state.rewriteSource });
    const draft = promptDrafts.get(context);
    field.value = draft?.text || "";
    state.rewriteSource = draft?.source || null;
    $("finalPromptDetails").open = !!field.value;
    updateWordCount();
    promptContext = context;
    $("rewriteStatus").textContent = "使用设置中的 Gemini / OpenAI 接口，不占用 Colab 显存";
  }
  $("imgEnginePanel").classList.toggle("hidden", !image);
  $("imgSizeParam").classList.toggle("hidden", sd);
  $("sdLoraWeightParam").classList.toggle("hidden", !sd || !$("sdLora").value);
  for (const id of ["sdCheckpointParam", "sdCheckpointHint", "sdLoraParam", "sdStepsParam", "sdCfgParam", "sdCountParam", "sdNegativeField"]) {
    $(id).classList.toggle("hidden", !sd);
  }
  $("promptHint").textContent = usingCharacter() ? "人物已自动引用，直接描述动作、场景、镜头和对白即可。"
    : sd ? "可直接填写英文提示词，或将中文描述改写为英文。" : defaultHint;
  $("promptInput").placeholder = usingCharacter() ? "例如：她推开花店的玻璃门，转身向镜头微笑，用中文说「早上好」。镜头从中景缓缓推近。"
    : sd ? "例如：portrait of an adult florist, short black hair, green apron, plain background, soft daylight" : defaultPlaceholder;
  $("finalPromptInput").placeholder = sd ? "可直接粘贴 SD 英文提示词，留空则使用上方描述" : "点击「AI 改写」或粘贴 H3 规范提示词";
  if (!state.segmented) $("btnRewrite").textContent = sd ? "✨ AI 改写为 SD 英文提示词" : "✨ AI 改写为 H3 规范提示词";
  if (image) {
    $("trayTitle").textContent = sd ? "底图（可选，限 1 张）" : "参考图（留空=文生图，第 1 张为待编辑主图，最多 8 张）";
    updateImageCount();
    updateCheckpoints(state.colabInfo?.capabilities);
  }
  renderTray();
}

// A portrait prompt and its img2img source belong to the image draft only.
const mediaDrafts = new Map();

function setMode(mode, characterId = state.characterId, others) {
  if (mode !== state.mode) $("segmentedInput").checked = false;
  if ((state.mode === "image") !== (mode === "image")) {
    const input = $("promptInput");
    const target = mode === "image" ? "image" : "video";
    mediaDrafts.set(target === "image" ? "video" : "image", {
      prompt: input.value, tray: state.tray, mode: state.mode, segmented: state.segmented,
    });
    const draft = mediaDrafts.get(target);
    // A detour to paint another portrait must not turn a reviewed storyboard into a single long shot.
    if (target === "video" && draft?.mode === mode) $("segmentedInput").checked = !!draft.segmented;
    // The first image edit can start with images already selected in the video editor.
    input.value = draft?.prompt ?? "";
    state.tray = draft ? draft.tray.filter((t) => state.assets.some((a) => a.id === t.id))
      : usingCharacter() ? [] : imageTray();
  }
  state.mode = mode;
  if (mode === "ref" && (state.characterId !== characterId || others)) changeCharacter(characterId, others);
  if (usingCharacter()) state.tray = state.tray.filter((t) => !castIds().includes(t.id));
  document.querySelectorAll("#modeTabs .tab").forEach((t) => t.classList.toggle("active", t.dataset.mode === mode));

  $("trayBox").classList.toggle("hidden", mode === "frames" || mode === "text");
  $("framesBox").classList.toggle("hidden", mode !== "frames");
  $("videoParams").classList.toggle("hidden", mode === "image");
  $("imageParams").classList.toggle("hidden", mode !== "image");

  if (mode !== "image") {
    $("trayTitle").textContent = "当前引用素材（点击左侧素材加入；点击标签插入提示词）";
    $("btnGenerate").textContent = "🚀 提交到 Colab GPU 生成音视频";
  }
  renderAssets();
  renderFrames();
  updateSegmentUI();
  updateImageUI();
}

function updateEngineUI() {
  const isLite = $("engineInput").value === "lite";
  $("speedParam").classList.toggle("hidden", isLite);
  $("intensityParam").classList.toggle("hidden", isLite);
  updateSegmentUI();
}

function updateWordCount() {
  const txt = $("finalPromptInput").value.trim();
  const n = txt ? txt.split(/\s+/).length : 0;
  $("finalWordCount").textContent = `${n} words`;
}

// ------------------------------------------------------------------ Rewrite & Generate

const MIN_SECONDS = 4;
const MAX_SECONDS = 150;
const NATIVE_MAX_SECONDS = 15;

function clampSeconds(raw, fallback = 10) {
  const n = Number(raw);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(MIN_SECONDS, Math.min(MAX_SECONDS, n));
}

function syncSecondsUI(val, { updateNumber = true, updateRange = true } = {}) {
  const clamped = clampSeconds(val);
  if (updateRange) $("secondsInput").value = String(clamped);
  if (updateNumber) $("secondsNumberInput").value = String(clamped);
  $("secVal").textContent = String(clamped);
  updateSegmentUI(clamped);
  return clamped;
}

function segmentCount(seconds) {
  // Match the worker's 24 fps timeline, with up to 336 frames of new footage per segment.
  return Math.ceil(Math.round(seconds * 24) / 336);
}

function updateStoryboardWarning() {
  if (!state.segmented || !state.storyboard) return;
  const source = rewriteSource({
    mode: state.mode, ...videoReferences(), prompt: $("promptInput").value, segmented: true,
    seconds: clampSeconds($("secondsNumberInput").value || $("secondsInput").value),
  });
  $("storyboardWarning").classList.toggle("hidden", state.storyboard.source === source);
}

function updateSegmentUI(seconds = clampSeconds($("secondsNumberInput").value || $("secondsInput").value)) {
  const eligible = seconds > NATIVE_MAX_SECONDS && $("engineInput").value === "enhanced" &&
    ["text", "ref"].includes(state.mode);
  const toggle = $("segmentedInput");
  if (!eligible) toggle.checked = false;
  const enabled = !!toggle.checked;
  const count = segmentCount(seconds);
  $("segmentOption").classList.toggle("hidden", !eligible);
  $("reviewOption").classList.toggle("hidden", !enabled);
  $("videoBatch").classList.toggle("hidden", enabled || state.mode === "image");
  $("btnManualStoryboard").classList.toggle("hidden", !enabled);
  $("segmentCount").textContent = `${count} 段 · 每段约 ${(seconds / count).toFixed(2)} 秒`;
  $("secondsWarn").classList.toggle("hidden", enabled || seconds <= NATIVE_MAX_SECONDS);
  $("storyboard").classList.toggle("hidden", !enabled || !state.storyboard);
  // A previous single-shot AI rewrite must not become the shared long-video description.
  $("finalPromptDetails").classList.toggle("hidden", enabled && !!(state.storyboard || state.rewriteSource));
  $("finalPromptLabel").textContent = enabled
    ? "各段共用提示词（留空则使用上方描述）"
    : "最终送出提示词（可手动微调，留空则使用上方描述）";
  if (state.segmented !== enabled) {
    state.segmented = enabled;
    $("btnRewrite").textContent = enabled ? "✨ AI 分镜" : "✨ AI 改写为 H3 规范提示词";
    $("rewriteStatus").textContent = !enabled ? "使用设置中的 Gemini / OpenAI 接口，不占用 Colab 显存"
      : state.storyboard ? "已恢复分镜草稿，请检查后提交。"
      : "可选。直接提交会让各段共用描述，无需调用外部模型。";
  }
  updateStoryboardWarning();
  if (!$("btnGenerate").disabled && state.mode !== "image") {
    $("btnGenerate").textContent = enabled ? `生成 ${count} 段并自动拼接` : "🚀 提交到 Colab GPU 生成音视频";
  }
}

function setStoryboard(segments, source) {
  state.storyboard = segments ? { segments, source } : null;
  const list = $("storyboardList");
  list.innerHTML = "";
  if (segments) {
    $("storyboardTitle").textContent = `分镜提示词 · ${segments.length} 段（可逐段编辑）`;
    $("storyboardRefs").classList.toggle("hidden", state.mode !== "ref");
    segments.forEach((segment, i) => {
      const label = document.createElement("label");
      label.className = "field-stack";
      label.textContent = `第 ${i + 1} 段 · ${Number(segment.seconds).toFixed(2)} 秒`;
      const input = document.createElement("textarea");
      input.rows = 4;
      input.value = segment.prompt;
      input.placeholder = "填写本段的动作、镜头和对白。各段可独立填写。";
      input.addEventListener("input", () => { segment.prompt = input.value; });
      label.appendChild(input);
      list.appendChild(label);
    });
  }
  updateSegmentUI();
}

const MENTION = /@(圖片|图片|Image|影片|视频|Video|音訊|音频|Audio)\s?(\d+)/gi;

function manualPrompt(description, shared) {
  // Match rewriter.replace_mentions: a reference is numbered when first used, per media type.
  const order = { Picture: usingCharacter() ? castIds().map((_, i) => i + 1) : [], Video: [], Audio: [] };
  let selected = false;
  const convert = (collect) => (tag, kind, index) => {
    const type = /圖片|图片|image/i.test(kind) ? "Picture" : /影片|视频|video/i.test(kind) ? "Video" : "Audio";
    const id = Number(index);
    if (collect) {
      selected = true;
      if (!order[type].includes(id)) order[type].push(id);
    }
    const n = selected ? order[type].indexOf(id) + 1 : id;
    if (!n) throw new Error(`请先在上方描述中引用 ${tag}，再创建分镜。`);
    return `<${type} ${n}>`;
  };
  const tagged = description.replace(MENTION, convert(true));
  return shared ? shared.replace(MENTION, convert(false)) : tagged;
}

function createManualStoryboard() {
  const payload = collectRequestPayload();
  if (!payload.segmented || $("btnRewrite").disabled) return;
  if (state.storyboard && !confirm("手动分镜会按当前时长重新创建所有分段。确定替换现有分镜吗？")) return;
  const shared = state.rewriteSource ? "" : $("finalPromptInput").value.trim();
  let prompt = shared || payload.prompt.trim();
  if (payload.mode === "ref") {
    try {
      prompt = manualPrompt(payload.prompt.trim(), shared);
    } catch (e) {
      toast(e.message, "err");
      return;
    }
  }
  const total = Math.round(payload.seconds * 24);
  const count = segmentCount(payload.seconds);
  const segments = Array.from({ length: count }, (_, i) => ({
    seconds: (Math.floor(total / count) + (i < total % count ? 1 : 0)) / 24,
    prompt,
  }));
  setStoryboard(segments, rewriteSource(payload));
  $("rewriteStatus").textContent = "手动分镜无需调用外部模型，可直接逐段填写。";
  $("storyboardList").children[0].querySelector("textarea").focus();
}

function collectRequestPayload() {
  if (state.mode === "image") {
    const payload = {
      mode: "image",
      engine: imageEngine(),
      prompt: $("promptInput").value,
      final_prompt: $("finalPromptInput").value,
      aspect: $("imgAspectInput").value,
      seed: Number($("imgSeedInput").value || -1),
      tray: imageTray(),
    };
    if (!usingSD()) return { ...payload, image_size: $("imgSizeInput").value };
    payload.checkpoint = $("sdCheckpointInput").value || IMAGE_ENGINES[payload.engine].checkpoint;
    if ($("sdLora").value) {
      payload.lora_name = $("sdLora").value;
      payload.lora_strength = Number($("sdLoraWeight").value || NaN);
    }
    payload.negative_prompt = $("sdNegativeInput").value.trim();
    payload.steps = Number($("sdStepsInput").value || NaN);
    payload.cfg = Number($("sdCfgInput").value || NaN);
    const count = Number($("sdCountInput").value || 1);
    if (count !== 1) payload.count = count;
    if (payload.tray.length === 1) payload.denoise = Number($("sdDenoiseInput").value);
    return payload;
  }
  const seconds = syncSecondsUI($("secondsNumberInput").value || $("secondsInput").value);
  return {
    mode: state.mode,
    prompt: $("promptInput").value,
    final_prompt: state.segmented && (state.storyboard || state.rewriteSource) ? "" : $("finalPromptInput").value,
    ...(state.segmented ? { segmented: true } : {}),
    ...(state.segmented && $("reviewInput").checked ? { review: true } : {}),
    seconds,
    aspect: $("aspectInput").value,
    resolution: $("resInput").value,
    engine: $("engineInput").value,
    fast: $("fastInput").value === "true",
    intensity: $("intensityInput").value,
    seed: Number($("seedInput").value || -1),
    ...videoReferences(),
    first_id: state.mode === "frames" ? state.firstId : null,
    last_id: state.mode === "frames" ? state.lastId : null,
  };
}

function sdInputError(payload, rewriting = false) {
  if (!usingSD()) return "";
  if (payload.tray.length > 1) return "SD 图生图只支持一张底图，请移除多余的参考图。";
  if (rewriting) return "";
  if (payload.lora_name && !(payload.lora_strength >= -2 && payload.lora_strength <= 2)) return "LoRA 强度须在 −2 与 2 之间。";
  if (payload.count !== undefined && ![2, 3, 4].includes(payload.count)) return "候选图片数量须为 1 至 4 张。";
  const caps = state.colabInfo?.capabilities;
  if (caps?.sd_image === false) return "请在 Colab 安装 SD 模型并重新检测连接。";
  if (caps?.[payload.engine] === false && payload.checkpoint === IMAGE_ENGINES[payload.engine].checkpoint) {
    return "未检测到该引擎的默认模型。请选择同系列的其他模型，或在 Colab 安装默认模型后重新检测。";
  }
  if (!Number.isSafeInteger(payload.seed) || payload.seed < -1) return "网页端种子支持 -1 或不超过 9007199254740991 的非负整数。";
  if (!Number.isInteger(payload.steps) || payload.steps < 1 || payload.steps > 100) return "采样步数须为 1 至 100 的整数。";
  if (!(payload.cfg >= 0 && payload.cfg <= 30)) return "CFG 须在 0 到 30 之间。";
  if (payload.tray.length && !(payload.denoise >= 0.01 && payload.denoise <= 1)) return "降噪强度须在 0.01 到 1 之间。";
  return "";
}

// 仅跟踪改写实际用到的输入。种子、分辨率等生成参数变化无需重新改写。
function rewriteSource({ mode, engine, prompt, seconds, tray, character_id, expected_character_description, expected_cast, first_id, last_id, segmented }) {
  const refs = mode === "frames" ? [first_id, last_id] : mode === "text" ? [] : tray;
  return JSON.stringify([mode, mode === "image" ? engine : null, prompt, seconds, refs, character_id, expected_character_description, expected_cast, !!segmented]);
}

async function doRewrite() {
  if (state.segmented && state.storyboard && !confirm("AI 分镜成功后将替换现有分镜，确定继续吗？")) return;
  const btn = $("btnRewrite");
  const status = $("rewriteStatus");
  btn.disabled = true;
  $("btnManualStoryboard").disabled = true;
  status.textContent = state.segmented ? "正在规划分镜..." : "正在调用外部 LLM 改写提示词...";
  try {
    const payload = collectRequestPayload();
    const invalid = sdInputError(payload, true);
    if (invalid) throw new Error(invalid);
    const source = rewriteSource(payload);
    const project = state.projectId;
    const previous = JSON.stringify(state.storyboard);
    const text = $("finalPromptInput").value;
    const res = await api("/api/rewrite", { method: "POST", body: JSON.stringify(payload) });
    if (project !== state.projectId || source !== rewriteSource(collectRequestPayload()) || text !== $("finalPromptInput").value ||
        previous !== JSON.stringify(state.storyboard)) {
      status.textContent = "创作内容已变化，已保留你的修改。请重新请求改写或分镜。";
      return;
    }
    if (payload.segmented) {
      if (!Array.isArray(res.segments) || res.segments.length !== segmentCount(payload.seconds) ||
          res.segments.some((s) => typeof s?.prompt !== "string" || !s.prompt.trim() || !(s.seconds > 0))) {
        throw new Error("分镜数量或内容不完整，请重新分镜。");
      }
      setStoryboard(res.segments, source);
      status.textContent = `分镜完成（${res.provider} · ${res.segments.length} 段 · ${res.seconds_used}s）`;
      return;
    }
    state.rewriteSource = source;
    $("finalPromptInput").value = res.prompt;
    $("finalPromptDetails").open = true;
    updateWordCount();
    status.textContent = `改写完成（${res.provider} · ${res.task} · ${res.seconds_used}s）`;
    toast("提示词改写完成，可直接查看或微调后提交", "ok");
  } catch (e) {
    status.textContent = e.message;
    toast(e.message, "err");
  } finally {
    btn.disabled = false;
    $("btnManualStoryboard").disabled = false;
  }
}

async function doGenerate() {
  const topUrl = $("colabUrlInput").value.trim();
  if (!topUrl) {
    $("colabUrlInput").focus();
    toast("请先在 Google Colab 运行 ①②③，把 ③ 输出的 https://xxxx.trycloudflare.com 链接粘贴到页面最上方输入框！", "err");
    return;
  }
  const payload = collectRequestPayload();
  const invalid = sdInputError(payload);
  if (invalid) {
    toast(invalid, "err");
    return;
  }
  if (payload.segmented && $("btnRewrite").disabled) {
    toast("请等待分镜完成后再提交。", "err");
    return;
  }
  if (payload.segmented && state.colabInfo?.capabilities?.motion_context === false) {
    const missing = state.colabInfo.capabilities.missing?.motion_context || [];
    toast("当前算力端缺少分段生成所需的节点或模型，请安装后重新检测。" + missing.slice(0, 3).join("、"), "err");
    return;
  }
  if (payload.segmented && state.storyboard) {
    if (state.storyboard.source !== rewriteSource(payload)) {
      toast("描述、时长或素材与分镜不一致，请重新分镜或清除分镜后提交。", "err");
      return;
    }
    const prompts = state.storyboard.segments.map((s) => s.prompt.trim());
    const empty = prompts.indexOf("");
    if (empty >= 0) {
      toast(`请补充第 ${empty + 1} 段的提示词。也可以清除分镜后使用共用描述。`, "err");
      return;
    }
    const mention = prompts.findIndex((p) => p.search(MENTION) !== -1);
    if (mention >= 0) {
      toast(`第 ${mention + 1} 段含有 @ 素材标签。请在分镜中改用 <Picture 1>、<Video 1> 或 <Audio 1> 等引用。`, "err");
      return;
    }
    payload.segment_prompts = prompts;
  }
  if (state.rewriteSource && payload.final_prompt.trim() && state.rewriteSource !== rewriteSource(payload)) {
    $("finalPromptDetails").open = true;
    if (!confirm("创作内容已变化，仍要使用上次改写的最终提示词吗？选择取消可重新改写或清空最终提示词。")) return;
  }
  // 每次生成都绑定点击时的地址，避免检测、其他标签页或 CLI 改变上传目标。
  if ($("workerToken").value) return toast("请先点击连接检测，验证并保存刚输入的访问口令。", "err");
  if (state.projectId) payload.project_id = state.projectId;
  payload.colab_url = topUrl;
  const btn = $("btnGenerate");
  btn.disabled = true;
  btn.textContent = payload.count ? `正在提交 ${payload.count} 张候选图...` : "上传素材并提交中...";
  try {
    const endpoint = payload.mode === "image" ? "/api/generate/image" : "/api/generate/video";
    const res = await api(endpoint, { method: "POST", body: JSON.stringify(payload) });
    if (state.config) state.config.colab_url = res.job.colab_url || topUrl;
    if (payload.count) {
      $("sdBatchNotice").textContent = res.batch_error || "";
      if (Number($("sdCountInput").value) === payload.count) $("sdCountInput").value = "1";
      toast(res.batch_error || `已提交 ${res.jobs.length} 张候选图。点击「对比本组」挑选人物。`, res.batch_error ? "err" : "ok");
    } else {
      toast(`任务已提交 Colab GPU（${res.job.task} · ${res.job.width}×${res.job.height}）`, "ok");
    }
    await loadJobs();
  } catch (e) {
    toast(e.message, "err");
    if (payload.count) {
      $("sdBatchNotice").textContent = `未能确认本组提交情况，请先核对任务和远端队列再重试。${e.message}`;
      await loadJobs();
    }
  } finally {
    btn.disabled = false;
    updateImageCount();
    updateSegmentUI();
  }
}

// ------------------------------------------------------------------ Jobs

const pendingJobActions = new Set();

async function changeJob(job, button, action, params = {}) {
  if (pendingJobActions.has(job.id)) return;
  pendingJobActions.add(job.id);
  button.disabled = true;
  const path = `/api/jobs/${encodeURIComponent(job.id)}`;
  try {
    if (action === "cancel" || action === "retry") {
      await api(`${path}/${action}`, { method: "POST", body: JSON.stringify(params) });
      toast(action === "cancel" ? "已发送取消请求" : "已发起重试，请查看任务进度。", "ok");
    } else {
      await api(path + (action === "forget" ? "?forget=1" : ""), { method: "DELETE" });
    }
  } catch (e) {
    toast(e.message, "err");
  } finally {
    pendingJobActions.delete(job.id);
    button.disabled = false;
    await loadJobs();
  }
}

function appendRetry(actions, job, disconnected) {
  const segmented = !!job.segments?.length;
  const failed = ["error", "cancelled"].includes(job.status);
  if (!failed && !(segmented && disconnected)) return;
  const stage = segmented ? (disconnected ? "generate" : job.retry_stage) : (job.remote_output ? "download" : null);
  if (!stage || stage === "review") return;

  if (stage === "download" || stage === "join") {
    const button = document.createElement("button");
    button.className = "btn btn-sm btn-secondary";
    const remaining = segmented && stage === "download" && !job.stop_after_segment && !job.review
      ? job.segments.length - job.segment_index - 1 : 0;
    button.textContent = stage === "join" ? "重试拼接" : (!segmented && job.extend ? "重试下载与拼接" : "重试下载");
    const notice = `下载成功后将自动生成后续 ${remaining} 段，继续消耗 GPU 算力。`;
    button.title = remaining ? notice : "重新处理已有成品，无需重新生成本段";
    button.onclick = () => {
      if (remaining && !confirm(notice + "确定继续吗？")) return;
      return changeJob(job, button, "retry");
    };
    actions.appendChild(button);
  }
  const regenerate = segmented && stage === "download";
  if (stage !== "generate" && !regenerate) return;
  const migrate = disconnected || regenerate;
  const button = document.createElement("button");
  button.className = "btn btn-sm btn-secondary";
  const input = document.createElement("input");
  input.type = "text";
  input.autocomplete = "off";
  input.className = "retry-url";
  input.placeholder = migrate ? "填写新 Colab 地址以继续生成" : "新 Colab 地址（留空沿用原地址）";
  input.ariaLabel = input.placeholder;
  actions.appendChild(input);
  button.textContent = regenerate ? "换地址重新生成本段" : migrate ? "换地址继续生成" : "继续生成";
  button.onclick = () => {
    const url = input.value.trim();
    const normalized = (value) => value.replace(/^https:\/\//i, "").replace(/\/+$/, "");
    if (migrate && (!url || normalized(url) === normalized(job.colab_url || ""))) {
      toast("请填写与原任务不同的新 Colab 地址。", "err");
      input.focus();
      return;
    }
    const warning = regenerate ? "切换地址会重新生成当前段。如果原地址仍可用，可先重试下载。\n"
      : disconnected ? "原任务可能仍在运行。切换地址会重新生成当前段。\n"
      : job.submission_uncertain ? "无法确认上次是否已提交，重试可能导致重复生成。\n" : "";
    if (!confirm(`${warning}从第 ${job.segment_index + 1} 段继续将消耗 GPU 算力。确定使用以下地址吗？\n${url || job.colab_url}`)) return;
    return changeJob(job, button, "retry", url ? { colab_url: url } : {});
  };
  actions.appendChild(button);
}

function segmentDownloads(segments) {
  const links = segments.map((part, i) => part.file
    ? `<a href="/media/outputs/${encodeURIComponent(part.file)}" download aria-label="下载第 ${i + 1} 段">↓ ${i + 1}</a>`
    : "").join("");
  return links ? `<div class="segment-files"><span class="muted">下载分段</span>${links}</div>` : "";
}

async function importOutput(job, character = false) {
  const { asset } = await api(`/api/jobs/${encodeURIComponent(job.id)}/to-library`, {
    method: "POST", body: JSON.stringify(character ? { character: true } : {}),
  });
  if (!asset?.id || (character && asset.kind !== "image")) throw new Error("未收到可用素材，请刷新素材库。");
  state.assets = [asset, ...state.assets.filter((a) => a.id !== asset.id)];
  renderAssets();
  return asset;
}

async function useCharacterOutput(job, button) {
  const mode = state.mode;
  const project = state.projectId;
  const previous = state.characterId;
  const description = $("promptInput").value;
  button.disabled = true;
  try {
    const asset = await importOutput(job, true);
    if (state.projectId !== project || state.mode !== mode || previous !== state.characterId || description !== $("promptInput").value) {
      toast("已加入素材库，当前编辑内容已保留。可在参考生视频中点击「设为人物」。");
      return;
    }
    selectCharacter(asset);
  } catch (e) {
    toast(e.message, "err");
  } finally {
    button.disabled = false;
  }
}

async function addOutput(job, button, useFirstFrame = false) {
  const previous = state.firstId;
  const project = state.projectId;
  if (useFirstFrame && previous && !confirm("已有视频首帧。要替换为这张图片吗？原素材仍保留在素材库中。")) return;
  button.disabled = true;
  try {
    const asset = await importOutput(job);
    if (useFirstFrame && asset.kind === "image") {
      if (state.projectId !== project || state.firstId !== previous) {
        toast("已加入素材库。保留了刚刚选好的首帧。");
        return;
      }
      state.firstId = asset.id;
      // A square or portrait still should not be cropped to the video's initial 16:9 preset.
      if (!state.videoAspectSelected) $("aspectInput").value = "auto";
      setMode("frames");
      $("firstSlot").scrollIntoView?.({ block: "nearest" });
      toast("图片已加入素材库并设为视频首帧。", "ok");
    } else {
      toast("已加入本地素材库，可用于下一步生成。", "ok");
    }
  } catch (e) {
    toast(e.message, "err");
  } finally {
    button.disabled = false;
  }
}

// Refresh individual tiles as results arrive, without resetting the focused button.
let comparison = null;

function showBatch(job) {
  comparison = { id: job.batch_id, count: job.batch_count };
  $("batchCandidates").innerHTML = "";
  renderBatch();
  $("batchDialog").showModal();
}

function renderBatch() {
  if (!comparison) return;
  const jobs = state.jobs.filter((j) => j.batch_id === comparison.id);
  const list = $("batchCandidates");
  const total = comparison.count;
  const finished = jobs.filter((j) => j.status === "done" && j.local_file).length;
  $("batchTitle").textContent = `对比候选图片 · 已完成 ${finished}/${total}`;
  for (let i = 1; i <= total; i++) {
    const job = jobs.find((j) => j.batch_index === i);
    const card = list.children[i - 1] || document.createElement("div");
    const key = JSON.stringify([job?.id, job?.status, job?.local_file, job?.sync_error]);
    if (card.dataset.renderKey === key) continue;
    card.dataset.renderKey = key;
    card.className = "candidate";
    const url = job?.status === "done" && job.local_file ? `/media/outputs/${encodeURIComponent(job.local_file)}` : "";
    const message = !job ? "暂无任务记录" : job.sync_error ? "等待恢复连接"
      : { queued: "排队中", running: "生成中", downloading: "下载中", cancelled: "已取消", error: "生成失败，请查看任务卡" }[job.status] || "准备中";
    card.innerHTML = `
      ${url ? `<a href="${url}" target="_blank" rel="noopener"><img alt="候选图 ${i}，打开原图" src="${url}" /></a>`
        : `<div class="candidate-state">${message}</div>`}
      <div class="candidate-footer">
        <span>${job?.view_label ? escapeHtml(job.view_label) : `第 ${i} 张`}${job ? ` · 种子 ${escapeHtml(String(job.seed))}` : ""}</span>
        ${url ? '<button class="btn btn-sm btn-primary">用作人物参考</button>' : ""}
      </div>`;
    if (url) {
      const button = card.querySelector("button");
      if (job.view_caption) {
        button.textContent = "加入素材库";
        button.onclick = async () => {
          button.disabled = true;
          try {
            await importOutput(job);
            button.textContent = "已入库";
          } catch (e) {
            button.disabled = false;
            toast(e.message, "err");
          }
        };
      } else button.onclick = () => {
        $("batchDialog").close();
        return useCharacterOutput(job, button);
      };
    }
    if (!list.children[i - 1]) list.appendChild(card);
  }
}

function renderJobs() {
  renderBatch();
  const list = $("jobList");
  const visibleJobs = globalThis.studioProjects?.visibleJobs() || state.jobs;
  $("jobsCount").textContent = `${visibleJobs.length} 条记录`;
  if (!visibleJobs.length) {
    list.innerHTML = '<div class="empty-hint" style="text-align:center;padding:30px 10px;">还没有生成任务。连接 Colab 后在中间填写描述即可开始创作。</div>';
    return;
  }

  // 仅重建内容变化的卡片，其他任务更新时保留正在播放的视频节点。
  const cards = new Map(Array.from(list.children, (card) => [card.dataset.jobId, card]));
  const ids = new Set(visibleJobs.map((job) => job.id));
  for (const [id, card] of cards) {
    if (!ids.has(id)) card.remove();
  }
  for (const [index, job] of visibleJobs.entries()) {
    const old = cards.get(job.id);
    const segments = job.segments || [];
    const key = JSON.stringify([
      job.status, job.local_file, job.clip_file, job.error, job.sync_error, job.sync_error ? null : job.progress,
      job.cancel_requested, !!job.remote_output, job.segment_index, segments.map((s) => s.file),
      job.retry_stage, job.submission_uncertain, job.colab_url, job.stop_after_segment, job.review_revision,
    ]);
    if (old?.dataset.renderKey === key) {
      if (old !== list.children[index]) list.insertBefore(old, list.children[index] || null);
      continue;
    }
    old?.remove();
    const card = document.createElement("div");
    card.className = "job-card";
    card.dataset.jobId = job.id;
    card.dataset.renderKey = key;

    const isImg = job.mode === "image";
    const isTraining = job.mode === "training";
    const isEnhance = job.mode === "enhance";
    const description = isEnhance && job.enhancement
      ? [job.enhancement.source_name, job.enhancement.audio_name].filter(Boolean).join(" · ")
      : job.prompt || job.final_prompt || segments[0]?.prompt;
    const imageModel = isImg ? IMAGE_ENGINES[job.engine || "ph3"] : null;
    const sd = !!imageModel?.checkpoint;
    const statusMap = {
      preparing: ["准备下一段", "warn"],
      submitting: ["提交中", "warn"],
      queued: ["排队中", "warn"],
      running: [isTraining ? "训练中" : isEnhance ? "增强中" : "生成中", "warn"],
      downloading: ["下载中", "warn"],
      joining: ["拼接中", "warn"],
      review: ["待审核", "warn"],
      done: ["已完成", "ok"],
      cancelled: ["已取消", ""],
      error: ["失败", ""],
    };
    const [stLabel, stCls] = statusMap[job.status] || [job.status, ""];
    const metaBadges = [
      `<span class="badge ${stCls}">${escapeHtml(stLabel)}</span>`,
      `<span class="badge">${escapeHtml(job.task || job.mode)}</span>`,
      job.character_id ? `<span class="badge ok">${escapeHtml(job.character_name || "人物参考")}</span>` : "",
      job.video_batch_id ? `<span class="badge">视频 ${job.video_index}/${job.video_count}</span>` : "",
      job.project_name ? `<span class="badge">${escapeHtml(job.project_name)}</span>` : "",
      job.worker_seconds != null ? `<span class="badge">执行 ${fmtTime(job.worker_seconds)}</span>` : "",
      job.batch_id ? `<span class="badge">候选 ${job.batch_index}/${job.batch_count}</span>` : "",
      imageModel ? `<span class="badge">${imageModel.label}</span>` : "",
      isTraining ? `<span class="badge">${escapeHtml(IMAGE_ENGINES[job.engine]?.label)}</span>` : `<span class="badge">${job.width}×${job.height}</span>`,
      !isImg && job.seconds ? `<span class="badge">${job.seconds}s</span>` : "",
      segments.length ? `<span class="badge">已保存 ${segments.filter((s) => s.file).length}/${segments.length} 段</span>` : "",
      job.extend ? `<span class="badge ok">🧵 延伸</span>` : "",
    ].filter(Boolean).join("");

    let bodyHtml = "";
    const remoteActive = ["queued", "running"].includes(job.status);
    const localActive = ["preparing", "submitting", "downloading", "joining", "review"].includes(job.status);
    const disconnected = remoteActive && !!job.sync_error;
    if (disconnected) {
      bodyHtml = `<div class="param-warn">暂时无法同步 Colab 任务进度，正在重试。<br>${escapeHtml(job.sync_error)}</div>`;
    } else if (remoteActive || localActive) {
      const prog = job.progress || { label: stLabel, percent: 5, eta: null };
      const percent = Math.max(0, Math.min(100, Number(prog.percent) || 0));
      bodyHtml = `
        <div class="progress-wrap">
          <div class="progress-track"><div class="progress-fill" style="width:${percent}%"></div></div>
          <div class="progress-meta">
            <span>${escapeHtml(prog.label || stLabel)}</span>
            <span>${percent}% · 预计剩余 ${fmtTime(prog.eta)}</span>
          </div>
        </div>
      `;
    } else if (job.status === "error") {
      bodyHtml = `<div class="job-error">${escapeHtml(job.error || "执行失败")}</div>`;
    } else if (!isTraining && job.status === "done" && job.local_file) {
      const url = `/media/outputs/${encodeURIComponent(job.local_file)}`;
      bodyHtml = isImg
        ? `<a href="${url}" target="_blank"><img class="job-media" src="${url}" loading="lazy" /></a>`
        : `<video class="job-media" src="${url}" controls playsinline preload="metadata"></video>`;
    }

    card.innerHTML = `
      <div class="job-top">
        <div class="job-badges">${metaBadges}</div>
        ${isEnhance ? "" : `<span class="muted">seed ${job.seed}</span>`}
      </div>
      ${sd ? `<div class="job-model">${escapeHtml(job.checkpoint || imageModel.checkpoint)}</div>` : ""}
      ${isEnhance ? `<div class="job-model">${escapeHtml(globalThis.studioEnhance?.summary(job.enhancement))}</div>` : ""}
      <div class="job-prompt" title="${escapeHtml(description)}">${escapeHtml(description)}</div>
      ${bodyHtml}
      ${segmentDownloads(segments)}
      <div class="job-actions"></div>
    `;

    const actions = card.querySelector(".job-actions");
    if (remoteActive || job.status === "preparing" || job.status === "review") {
      const btnCancel = document.createElement("button");
      btnCancel.className = "btn btn-sm btn-ghost";
      btnCancel.textContent = job.cancel_requested ? "等待中止确认" : (job.status === "queued" ? "取消排队" : "中止任务");
      btnCancel.disabled = !!job.cancel_requested;
      btnCancel.onclick = () => changeJob(job, btnCancel, "cancel");
      actions.appendChild(btnCancel);
    }

    globalThis.studioReview?.addActions(job, actions);
    globalThis.studioEnhance?.addActions(job, actions);
    if (isTraining) globalThis.studioTraining?.addActions(job, actions);
    else globalThis.studioPost?.addActions(job, actions);
    appendRetry(actions, job, disconnected);

    if (job.batch_id) {
      const compare = document.createElement("button");
      compare.className = "btn btn-sm btn-secondary";
      compare.textContent = "对比本组";
      compare.onclick = () => showBatch(job);
      actions.appendChild(compare);
    }
    if (job.character_id) {
      const reuse = document.createElement("button");
      reuse.className = "btn btn-sm btn-secondary";
      reuse.textContent = "沿用人物";
      reuse.title = "从本地素材库载入这张人物图和最新外观要点";
      reuse.onclick = () => {
        const asset = state.assets.find((a) => a.id === job.character_id);
        if (asset) selectCharacter(asset, job.co_star_ids || []);
        else toast("找不到该人物图。请检查素材库或从原生图任务重新选择。", "err");
      };
      actions.appendChild(reuse);
    }

    if (!isTraining && job.status === "done" && job.local_file) {
      if (isImg) {
        const character = document.createElement("button");
        character.className = "btn btn-sm btn-primary";
        character.textContent = "用作人物参考";
        character.onclick = () => useCharacterOutput(job, character);
        actions.appendChild(character);
        const first = document.createElement("button");
        first.className = "btn btn-sm btn-secondary";
        first.textContent = "用作视频首帧";
        first.onclick = () => addOutput(job, first, true);
        actions.appendChild(first);
      }
      const btnToLib = document.createElement("button");
      btnToLib.className = "btn btn-sm btn-secondary";
      btnToLib.textContent = "+ 加入素材库";
      btnToLib.onclick = () => addOutput(job, btnToLib);
      actions.appendChild(btnToLib);
    }

    const addDownload = (filename, label) => {
      const dl = document.createElement("a");
      dl.className = "btn btn-sm btn-ghost";
      dl.href = `/media/outputs/${encodeURIComponent(filename)}`;
      dl.download = filename;
      dl.textContent = label;
      dl.style.textDecoration = "none";
      actions.appendChild(dl);
    };
    if (!isTraining && job.status === "done" && job.local_file) {
      addDownload(job.local_file, job.clip_file ? "下载完整视频" : "下载");
    }
    if (job.clip_file) {
      addDownload(job.clip_file, "下载续写片段");
    }

    const btnPrompt = document.createElement("button");
    btnPrompt.className = "btn btn-sm btn-ghost";
    btnPrompt.textContent = segments.length ? "查看分镜" : sd ? "提示词与参数" : "提示词";
    btnPrompt.onclick = () => {
      $("promptJobId").textContent = `本地任务 ID · ${job.id}`;
      $("promptJobParams").classList.toggle("hidden", !sd);
      $("promptJobParams").textContent = sd ? [
        `${imageModel.label} · ${job.checkpoint || imageModel.checkpoint}`,
        `${job.width}×${job.height} · ${job.steps} 步 · CFG ${job.cfg} · 种子 ${job.seed}` +
          (job.task === "I2I" ? ` · 降噪 ${job.denoise}` : ""),
        job.sampler && job.scheduler ? `采样器 ${job.sampler} · 调度器 ${job.scheduler}` : "",
        job.lora_name ? `LoRA · ${job.lora_name} × ${job.lora_strength}` : "",
        `负面提示词 · ${job.negative_prompt || "未填写"}`,
      ].filter(Boolean).join("\n") : "";
      $("promptModalBody").textContent = segments.length
        ? segments.map((s, i) => `第 ${i + 1} 段 · ${Number(s.seconds).toFixed(2)} 秒 · seed ${s.seed}\n${s.prompt}`).join("\n\n")
        : job.final_prompt || job.prompt || "";
      $("promptModal").classList.remove("hidden");
    };
    if (!isTraining && !isEnhance) actions.appendChild(btnPrompt);

    if (disconnected || (!remoteActive && !localActive)) {
      const btnDel = document.createElement("button");
      btnDel.className = "btn btn-sm btn-ghost";
      btnDel.textContent = disconnected ? "仅移除本地记录" : "删除";
      btnDel.onclick = () => {
        const files = [job.local_file, job.clip_file].filter(Boolean);
        const message = disconnected
          ? "仅移除此任务的本地记录？远端任务可能仍在运行，移除后将停止跟踪和自动下载。"
          : segments.length
            ? "永久删除任务记录、本地成片和所有已下载的分段？此操作无法撤销。"
          : files.length
            ? `永久删除任务记录及以下本地成品？此操作无法撤销。\n${files.join("\n")}`
            : "删除这条任务记录？此操作无法撤销。";
        if (confirm(message)) return changeJob(job, btnDel, disconnected ? "forget" : "delete");
      };
      actions.appendChild(btnDel);
    }

    list.insertBefore(card, list.children[index] || null);
  }
}

let jobsLoading = false;
let jobsReloadPending = false;

async function loadJobs(poll = false) {
  if (jobsLoading) {
    if (!poll) jobsReloadPending = true;
    return;
  }
  jobsLoading = true;
  try {
    const data = await api("/api/jobs");
    globalThis.studioTraining?.syncCompleted(state.jobs, data.jobs || []);
    state.jobs = data.jobs || [];
    renderJobs();
  } catch (e) {
    $("jobsCount").textContent = "刷新失败，正在重试";
    if (!poll) toast(e.message, "err");
  } finally {
    jobsLoading = false;
    if (jobsReloadPending) {
      jobsReloadPending = false;
      await loadJobs();
    }
  }
}

// ------------------------------------------------------------------ Settings modal

async function loadConfig() {
  const data = await api("/api/config");
  state.config = data.config;
  renderGuidesStatus(data.guides);
  if (colabCheckId || $("colabUrlInput").value.trim()) return;
  $("colabUrlInput").value = state.config.colab_url || "";
  if (state.config.colab_url && !state.colabInfo) {
    checkColab(false);
  }
}

function renderGuidesStatus(g) {
  if (!g) return;
  const ok = g.ref?.cached && g.base?.cached;
  $("guidesStatusText").textContent = ok
    ? `✅ 已缓存官方指南（Ref ${Math.round(g.ref.bytes / 1024)} KB / Base ${Math.round(g.base.bytes / 1024)} KB）`
    : "ℹ️ 尚未下载官方指南（当前使用内置精简版，建议同步官方指南效果更好）";
}

function openSettings() {
  if (!state.config) {
    toast("配置尚未加载，请稍后再试。", "err");
    return;
  }
  const rw = state.config.rewriter;
  state.clearGeminiKey = false;
  state.clearOpenaiKey = false;
  $("autoFree").checked = !!state.config.auto_free_on_switch;
  $("setProvider").value = rw.provider || "gemini";
  $("setGeminiKey").value = "";
  $("setGeminiModel").value = rw.gemini?.model || "gemini-2.5-flash";
  $("geminiKeyPill").textContent = rw.gemini?.has_key ? "✓ 已保存 Key" : "未设置 Key";
  $("geminiKeyPill").className = `key-pill ${rw.gemini?.has_key ? "saved" : ""}`;
  $("geminiTestMsg").textContent = "";

  $("setOpenaiBase").value = rw.openai?.base_url || "https://api.openai.com/v1";
  $("setOpenaiKey").value = "";
  $("setOpenaiModel").value = rw.openai?.model || "gpt-4o-mini";
  $("openaiKeyPill").textContent = rw.openai?.has_key ? "✓ 已保存 Key" : "未设置 Key";
  $("openaiKeyPill").className = `key-pill ${rw.openai?.has_key ? "saved" : ""}`;
  $("openaiTestMsg").textContent = "";

  $("settingsModal").classList.remove("hidden");
}

async function saveSettings() {
  const payload = {
    auto_free_on_switch: !!$("autoFree").checked,
    rewriter: {
      provider: $("setProvider").value,
      gemini: {
        api_key: state.clearGeminiKey ? "__CLEAR__" : $("setGeminiKey").value,
        model: $("setGeminiModel").value.trim(),
      },
      openai: {
        base_url: $("setOpenaiBase").value.trim(),
        api_key: state.clearOpenaiKey ? "__CLEAR__" : $("setOpenaiKey").value,
        model: $("setOpenaiModel").value.trim(),
      },
    },
  };
  const data = await api("/api/config", { method: "POST", body: JSON.stringify(payload) });
  state.config = data.config;
  $("settingsModal").classList.add("hidden");
  toast("设置已保存", "ok");
}

async function testLlm(provider) {
  const msgEl = provider === "gemini" ? $("geminiTestMsg") : $("openaiTestMsg");
  msgEl.className = "test-msg";
  msgEl.textContent = "测试连接中...";
  try {
    const conf =
      provider === "gemini"
        ? { api_key: $("setGeminiKey").value, model: $("setGeminiModel").value.trim() }
        : {
            base_url: $("setOpenaiBase").value.trim(),
            api_key: $("setOpenaiKey").value,
            model: $("setOpenaiModel").value.trim(),
          };
    const res = await api("/api/rewriter/test", { method: "POST", body: JSON.stringify({ provider, conf }) });
    msgEl.className = "test-msg ok";
    msgEl.textContent = `✓ 验证通过 (${res.ms}ms，返回: ${res.reply})，获取到 ${res.models.length} 个模型`;
    const dl = $(provider === "gemini" ? "geminiModelsList" : "openaiModelsList");
    dl.innerHTML = res.models.map((m) => `<option value="${escapeHtml(m)}"></option>`).join("");
  } catch (e) {
    msgEl.className = "test-msg err";
    msgEl.textContent = `✗ ${e.message}`;
  }
}

// ------------------------------------------------------------------ Wiring

function init() {
  globalThis.studioReview?.init();
  globalThis.studioPost?.init();
  globalThis.studioEnhance?.init();
  globalThis.studioCast?.init();
  globalThis.studioTraining?.init();
  globalThis.studioPortraits?.init();
  $("forgetToken").addEventListener("click", async () => {
    const url = $("colabUrlInput").value.trim();
    if (!url || !confirm("清除当前地址已保存的口令？使用它的任务可能暂时无法同步。")) return;
    try {
      const res = await api("/api/config", { method: "POST", body: JSON.stringify({colab_url:url, colab_token:"__CLEAR__"}) });
      state.config = res.config;
      onColabUrlChanged();
      toast("已清除该地址的口令。", "ok");
    } catch (e) { toast(e.message, "err"); }
  });
  $("btnCheckColab").addEventListener("click", () => checkColab(true));
  $("colabUrlInput").addEventListener("input", onColabUrlChanged);
  $("colabUrlInput").addEventListener("keydown", (e) => { if (e.key === "Enter") checkColab(true); });
  $("btnFreeMem").addEventListener("click", async () => {
    const url = $("colabUrlInput").value.trim();
    if (!url) {
      toast("请先填写 Colab 地址。", "err");
      return;
    }
    try {
      await api("/api/colab/free", { method: "POST", body: JSON.stringify({ colab_url: url }) });
      toast("已请求 Colab 卸载显存缓存", "ok");
    } catch (e) {
      toast(e.message, "err");
    }
  });

  $("assetFileInput").addEventListener("change", (e) => {
    if (e.target.files?.length) uploadFiles(e.target.files);
    e.target.value = "";
  });

  const dz = $("dropZone");
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("dragover"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    if (e.dataTransfer?.files?.length) uploadFiles(e.dataTransfer.files);
  });

  document.querySelectorAll("#assetFilters .chip").forEach((c) => {
    c.addEventListener("click", () => {
      document.querySelectorAll("#assetFilters .chip").forEach((x) => x.classList.remove("active"));
      c.classList.add("active");
      state.assetFilter = c.dataset.kind;
      renderAssets();
      if (state.assetFilter === "character") loadAssets().catch((e) => toast(e.message, "err"));
    });
  });

  document.querySelectorAll("#modeTabs .tab").forEach((t) => {
    t.addEventListener("click", () => setMode(t.dataset.mode));
  });

  $("btnCreateCharacter").addEventListener("click", () => {
    if (imageEngine() === "ph3") {
      const caps = state.colabInfo?.capabilities;
      $("imgEngineInput").value = caps?.sdxl === false && caps?.sd15 ? "sd15" : "sdxl";
    }
    setMode("image");
    $("promptInput").focus();
  });
  $("btnCharacterTag").addEventListener("click", () => insertAtCursor("@图片1"));
  $("btnEditCharacter").addEventListener("click", editProfile);
  $("btnCloseProfile").addEventListener("click", () => $("profileDialog").close());
  $("profileDialog").addEventListener("cancel", (ev) => { if ($("btnSaveProfile").disabled) ev.preventDefault(); });
  $("profileForm").addEventListener("submit", (ev) => { ev.preventDefault(); return updateProfile(); });
  $("btnDeleteProfile").addEventListener("click", () => updateProfile(true));
  $("btnCloseBatch").addEventListener("click", () => $("batchDialog").close());
  $("batchDialog").addEventListener("close", () => { comparison = null; $("batchCandidates").innerHTML = ""; });
  function removeCharacter() {
    setMode("ref", null);
  }
  $("btnRemoveCharacter").addEventListener("click", removeCharacter);
  $("btnClearTray").addEventListener("click", () => {
    state.tray = [];
    if (usingCharacter()) removeCharacter();
    else renderTray();
  });
  $("secondsInput").addEventListener("input", () => {
    syncSecondsUI($("secondsInput").value, { updateRange: false, updateNumber: true });
  });
  $("secondsNumberInput").addEventListener("input", () => {
    const raw = $("secondsNumberInput").value.trim();
    if (!raw) return;
    const n = Number(raw);
    if (!Number.isFinite(n)) return;
    syncSecondsUI(n, { updateNumber: false });
  });
  $("secondsNumberInput").addEventListener("change", () => {
    syncSecondsUI($("secondsNumberInput").value);
  });
  $("engineInput").addEventListener("change", updateEngineUI);
  $("aspectInput").addEventListener("change", () => { state.videoAspectSelected = true; });
  $("imgEngineInput").addEventListener("change", updateImageUI);
  $("sdCountInput").addEventListener("change", updateImageCount);
  $("segmentedInput").addEventListener("change", () => updateSegmentUI());
  $("promptInput").addEventListener("input", updateStoryboardWarning);
  $("btnClearStoryboard").addEventListener("click", () => {
    setStoryboard(null);
    $("rewriteStatus").textContent = "已恢复各段共用描述，可直接提交或重新分镜。";
  });
  $("finalPromptInput").addEventListener("input", () => {
    state.rewriteSource = null;
    updateWordCount();
  });
  $("btnClearFinalPrompt").addEventListener("click", () => {
    $("finalPromptInput").value = "";
    state.rewriteSource = null;
    updateWordCount();
  });

  $("btnRewrite").addEventListener("click", doRewrite);
  $("btnManualStoryboard").addEventListener("click", createManualStoryboard);
  $("btnGenerate").addEventListener("click", doGenerate);

  $("btnOpenSettings").addEventListener("click", openSettings);
  $("btnCloseSettings").addEventListener("click", () => $("settingsModal").classList.add("hidden"));
  $("btnCancelSettings").addEventListener("click", () => $("settingsModal").classList.add("hidden"));
  $("btnSaveSettings").addEventListener("click", () => saveSettings().catch((e) => toast(e.message, "err")));
  $("btnClearGeminiKey").addEventListener("click", () => { state.clearGeminiKey = true; $("setGeminiKey").value = ""; $("geminiKeyPill").textContent = "保存后将清除"; });
  $("btnClearOpenaiKey").addEventListener("click", () => { state.clearOpenaiKey = true; $("setOpenaiKey").value = ""; $("openaiKeyPill").textContent = "保存后将清除"; });
  $("btnTestGemini").addEventListener("click", () => testLlm("gemini"));
  $("btnTestOpenai").addEventListener("click", () => testLlm("openai"));
  $("btnSyncGuides").addEventListener("click", async () => {
    const btn = $("btnSyncGuides");
    btn.disabled = true;
    try {
      const res = await api("/api/guides/sync", { method: "POST", body: JSON.stringify({ force: true }) });
      renderGuidesStatus(res.guides);
      toast("官方指南同步完成", "ok");
    } catch (e) {
      toast(e.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  $("btnClosePromptModal").addEventListener("click", () => $("promptModal").classList.add("hidden"));
  $("btnOkPromptModal").addEventListener("click", () => $("promptModal").classList.add("hidden"));
  $("btnCopyPromptModal").addEventListener("click", async () => {
    await navigator.clipboard.writeText($("promptModalBody").textContent);
    toast("已复制到剪贴板", "ok");
  });

  syncSecondsUI($("secondsInput").value);
  updateEngineUI();
  loadConfig().catch((e) => toast(e.message, "err"));
  loadAssets().then(() => globalThis.studioProjects?.init()).catch((e) => toast(e.message, "err"));
  loadJobs();
  setInterval(() => loadJobs(true), 3000);
}

init();
