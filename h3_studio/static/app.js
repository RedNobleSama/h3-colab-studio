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
  castRoles: null,
  projectId: null,
  firstId: null,
  lastId: null,
  videoAspectSelected: false,
  clearGeminiKey: false,
  clearOpenaiKey: false,
  colabInfo: null,
  colabProbe: null,
  rewriteSource: null,
  segmented: false,
  segmentPreference: null,
  frameTarget: null,
  storyboard: null,
  takeRefs: null,
  promptRefs: null,
};

const $ = (id) => document.getElementById(id);

const IMAGE_ENGINES = {
  h3_image: { label: "MiniMax H3 Image" },
  sdxl: { label: "SDXL 1.0", checkpoint: "sd_xl_base_1.0.safetensors", side: 1024 },
  sd15: { label: "SD 1.5", checkpoint: "v1-5-pruned-emaonly.safetensors", side: 512 },
};

const SOUND_LABELS = {clean: "轻环境声", speech: "对白优先", mute: "完全静音", original: "保留原声"};
const SOUND_HINTS = {
  clean: "淡化环境声，不加配乐。下载后自动减轻低频轰鸣并检查音量。",
  speech: "只提示模型说出指定台词，压低环境声并突出人声。无法完全分离对白。",
  mute: "本机移除音轨，包含对白和延伸原片的声音。可在后期另配声音。",
  original: "保留提示词和模型生成的音效、配乐。下载后不滤波，适合需要现场声的镜头。",
};
function soundMode() {
  return Object.hasOwn(SOUND_LABELS, $("soundMode").value) ? $("soundMode").value : "clean";
}
function updateSoundHint() {
  $("soundHint").textContent = SOUND_HINTS[soundMode()];
}

const STORY_STYLE_LABELS = {
  cinematic: "电影写实细腻",
  action: "强动作与运镜调度",
  atmosphere: "情绪氛围慢镜",
  suspense: "悬疑戏剧张力",
  anime: "精致动画演出",
};
const STORY_STYLE_HINTS = {
  cinematic: "AI 写故事和分镜时细化景别、方向光影、微表情、道具动作因果与拟音。",
  action: "突出动作节拍、重心与受力反馈、低机位跟拍/快摇镜头与干脆音效。",
  atmosphere: "侧重情绪留白、天气光影质感、慢推与焦点切换、细腻呼吸与环境底噪。",
  suspense: "强化明暗对比、前景遮挡与紧逼特写、停顿眼神、细微声响与紧张递进。",
  anime: "强调剪影构图、光晕逆光、发丝衣摆动态、夸张透视与鲜明演出节拍。",
};
function storyStyle() {
  const el = $("storyStyle");
  return el && Object.hasOwn(STORY_STYLE_LABELS, el.value) ? el.value : "cinematic";
}
function updateStoryStyleHint() {
  const el = $("storyStyleHint");
  if (el) el.textContent = STORY_STYLE_HINTS[storyStyle()];
}

function soundCheck(job) {
  const parts = (job.segments || []).map((s, i) => [`第 ${i + 1} 段`, s.audio_report]);
  const checks = [["成片", job.audio_report], ...(job.single_take && job.audio_report && !job.extend ? [] : parts)]
    .filter(([, report]) => report);
  if (!checks.length) return "";
  const list = checks.map(([label, r]) => {
    const values = [
      Number.isFinite(r.loudness_lufs) && `${r.loudness_lufs} LUFS`,
      Number.isFinite(r.peak_dbfs) && `真峰值 ${r.peak_dbfs} dBTP`,
      Number.isFinite(r.low_percent) && `低于 500 Hz 占 ${r.low_percent}%`,
      r.warnings?.length ? r.warnings.join(" ") : r.summary,
    ].filter(Boolean);
    return `<div>${label} · ${escapeHtml(values.join(" · "))}</div>`;
  });
  const caution = checks.some(([, r]) => r.warnings?.length);
  return `<details class="sound-check"><summary${caution ? ' class="param-warn"' : ""}>原声检查 · ${caution ? "建议试听" : "查看检测结果"}</summary>${list.join("")}</details>`;
}

function imageEngine() {
  return $("imgEngineInput").value || "h3_image";
}

function usingSD() {
  return state.mode === "image" && imageEngine() !== "h3_image";
}

function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  (document.querySelector?.("dialog[open] .dialog-toasts") || $("toasts")).appendChild(el);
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
let syncCheckId = 0;
const COLAB_PROBE_SECONDS = 28;

async function refreshTunnelSync() {
  const toggle = $("autoTunnelSync");
  if (!state.config || toggle.disabled) return;
  const id = ++syncCheckId;
  const data = await api("/api/colab/sync");
  if (id !== syncCheckId || toggle.disabled || !data.state) return;
  toggle.checked = data.enabled;
  state.config.auto_tunnel_sync = data.enabled;
  const labels = {
    waiting:"等待配对", fixed:"固定域名 · 地址不会变化，无需自动切换。",
    manual:"需使用临时 HTTPS 地址和已保存的访问口令。固定地址无需切换。",
    unsupported:"尚未配对。请检查口令和笔记本版本。", off:"已关闭自动切换",
    paired:"已配对 · 备用通道尚未就绪", ready:"已配对 · 备用通道就绪",
    retrying:"正在尝试重连原实例。请先保留 Colab 运行时。",
    unpaired:"尚未配对，无法自动获取新地址。请核对 Colab 当前地址和口令，重新检测连接。",
    different:"检测到不同的 Colab 实例。请手动检测连接，原任务未迁移。",
  };
  const status = $("tunnelStatus");
  const updated = data.changed_at ? " · " + new Date(data.changed_at * 1000).toLocaleTimeString("zh-CN") + " 已切换" : "";
  status.textContent = data.url ? (labels[data.state] || "等待配对") + updated : "首次连接后，工作台会与原 Colab 实例配对。";
  const input = $("colabUrlInput");
  const current = input.value.trim().replace(/\/+$/, "");
  if (!data.enabled || !data.url || !data.previous?.includes(current) || current === data.url) return;
  if ($("workerToken").value || current !== state.config.colab_url || (state.colabProbe && state.colabProbe.kind !== "auto")) {
    status.textContent += " · 正在编辑或检测地址，已保留当前输入。";
    return;
  }
  stopColabProbe(true);
  input.value = state.config.colab_url = data.url;
  $("networkReport").hidden = true;
  state.colabInfo = null;
  renderColabStatus(null);
  toast("已自动切换到原 Colab 实例的新地址，正在核对队列。", "ok");
  await checkColab(false);
}

function onColabUrlChanged() {
  $("workerToken").value = "";
  $("workerToken").placeholder = "Colab 口令";
  for (const id of ["sdCheckpointInput", "sdLora", "sdStyleLora"]) {
    $(id).dataset.engine = "";
    $(id).value = "";
  }
  onColabCredentialsChanged();
}

function onColabCredentialsChanged() {
  colabCheckId++;
  syncCheckId++;
  stopColabProbe(true);
  $("networkReport").hidden = true;
  state.colabInfo = null;
  renderColabStatus(null);
}

function renderColabStatus(info, errMsg = "") {
  globalThis.studioUI?.connection(info, errMsg);
  globalThis.studioFlow?.refresh();
  updateCheckpoints(info?.capabilities);
  globalThis.studioEnhance?.updateWorker(errMsg);
  $("workerAdvice").classList.toggle("hidden", !info?.advice?.length);
  $("workerAdviceBody").textContent = (info?.advice || []).join(" ");
  if (info?.has_colab_token) $("workerToken").placeholder = "已保存口令";
  const summary = $("gpuSummary");
  const badges = $("capBadges");
  badges.innerHTML = "";

  if (!info) {
    if (errMsg) {
      summary.innerHTML = `<span style="color:#fca5a5">${escapeHtml(errMsg)}</span>`;
    } else if ($("colabUrlInput").value.trim()) {
      summary.textContent = "当前地址尚未检测。提交成功后会自动保存该地址。";
    } else {
      summary.textContent = "尚未连接。连接前可以先准备素材和分镜。";
    }
    return;
  }

  const queue = Number.isInteger(info.queue?.running)
    ? ` · 执行 ${info.queue.running} 项，排队 ${info.queue.pending} 项` : "";
  summary.textContent = `上次检测 · ${info.gpu} · ${info.vram_total_gb} GiB VRAM（空闲 ${info.vram_free_gb} GiB）· 延迟 ${info.latency_ms}ms${queue}`;

  const caps = info.capabilities || {};
  const list = [
    ["H3 核心模型", "core_h3"],
    ["SelfLift 增强", "enhanced"],
    ["Motion Context 延伸", "motion_context"],
    ["H3-Image 生图/修图", "h3_image"],
    ["Stable Diffusion", "sd_image"],
  ];
  if ("end_guide" in caps) list.push(["分段尾帧引导", "end_guide"]);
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

async function updateColabProgress(probe) {
  if (state.colabProbe !== probe) return;
  const elapsed = Math.floor((Date.now() - probe.started) / 1000);
  $("colabCheckClock").textContent = `${elapsed} / ${COLAB_PROBE_SECONDS} 秒`;
  if (!elapsed || probe.polling) return;
  probe.polling = true;
  try {
    const {stage} = await api("/api/colab/check/status?check_id=" + probe.id, {
      cache: "no-store", signal: probe.controller.signal,
    });
    if (state.colabProbe === probe && stage) $("colabCheckProgress").textContent = stage;
  } catch {
    // The status endpoint is optional. The main request owns the result and deadline.
  } finally {
    probe.polling = false;
  }
}

function stopColabProbe(cancel = false) {
  const probe = state.colabProbe;
  if (!probe) return;
  state.colabProbe = null;
  clearTimeout(probe.deadline);
  clearInterval(probe.clock);
  probe.controller.abort();
  $("colabCheckRow").hidden = true;
  $("btnCheckColab").disabled = false;
  $("btnCheckColab").textContent = "连接检测";
  $("btnDiagnoseNet").disabled = false;
  if (cancel) {
    // Aborting fetch alone cannot prevent a slow server from saving the old address.
    api("/api/colab/check/cancel", {
      method:"POST", body:JSON.stringify({check_id:probe.id}), signal:globalThis.AbortSignal?.timeout?.(3000),
    }).catch(() => {});
  }
}

function showNetworkReport(text) {
  const box = $("networkReport");
  box.textContent = text;
  box.hidden = false;
  box.scrollIntoView?.({block:"nearest"});
}

function checkColab(save = true) {
  return runColabProbe(save ? "manual" : "auto");
}

async function runColabProbe(kind) {
  const save = kind === "manual";
  const diagnose = kind === "diagnose";
  const url = $("colabUrlInput").value.trim();
  if (!url) {
    toast("请先填写 Colab 算力地址。", "err");
    return;
  }
  const token = $("workerToken").value.trim();
  if (kind === "auto" && (state.colabProbe || token)) return;
  if (state.colabProbe?.kind === "manual" || (diagnose && state.colabProbe?.kind === "diagnose")) return;
  stopColabProbe(true);
  colabCheckId++;
  if (save) syncCheckId++;
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)),
    n => n.toString(16).padStart(2, "0")).join("");
  const probe = state.colabProbe = {kind, id, started:Date.now(), controller:new AbortController()};
  const signal = probe.controller.signal;
  const label = diagnose ? "网络诊断" : "连接检测";
  $("btnCheckColab").disabled = save;
  $("btnCheckColab").textContent = save ? "检测中…" : "连接检测";
  $("btnDiagnoseNet").disabled = kind !== "auto";
  $("networkReport").hidden = true;
  $("colabCheckRow").hidden = false;
  $("colabCheckProgress").textContent = diagnose ? label : save ? "正在连接" : "自动检测";
  $("btnCancelColab").textContent = diagnose ? "取消诊断" : "取消检测";
  globalThis.studioUI?.connection(state.colabInfo);
  updateColabProgress(probe);
  probe.clock = setInterval(() => updateColabProgress(probe), 1000);
  probe.deadline = setTimeout(() => probe.controller.abort(), COLAB_PROBE_SECONDS * 1000);
  let info;
  try {
    const request = api(diagnose ? "/api/colab/diagnose" : "/api/colab/check", {
      method: "POST", signal,
      body: JSON.stringify({ colab_url:url, check_id:id, ...(diagnose ? {} : {save}), ...(token ? {colab_token:token} : {}) }),
    });
    const aborted = new Promise(resolve => signal.addEventListener("abort", resolve, {once:true}));
    info = await Promise.race([request, aborted]);
    if (state.colabProbe !== probe) return;
    if (signal.aborted) throw new Error("timeout");
  } catch (e) {
    if (state.colabProbe !== probe) return;
    const message = signal.aborted
      ? `${label}已超过 ${COLAB_PROBE_SECONDS} 秒，工作台未及时响应。请检查本机服务和网络后重试。`
      : e instanceof TypeError ? "浏览器无法连接工作台，请检查本机服务和网络后重试。" : e.message;
    stopColabProbe(signal.aborted);
    if (diagnose) {
      showNetworkReport(message);
      globalThis.studioUI?.connection(state.colabInfo);
    } else {
      state.colabInfo = null;
      renderColabStatus(null, message);
    }
    toast(message, "err");
    return;
  }
  stopColabProbe();
  if (diagnose) {
    globalThis.studioUI?.connection(state.colabInfo);
    const r = info.report || {};
    showNetworkReport([
      `DNS · ${r.dns_ok ? `正常 (${r.dns_ms ?? 0} ms)` : `失败 ${r.dns_error || ""}`}`,
      `HTTPS/TLS · ${r.tls_ok ? `正常 (${r.tls_ms ?? 0} ms)` : `失败 ${r.tls_error || ""}`}`,
      `ComfyUI · ${r.api_ok ? "正常" : `异常 ${r.api_error || ""}`}`,
      r.proxy_env?.length ? `代理环境 · ${r.proxy_env.join(", ")}` : "",
      ...(r.advice || []),
    ].filter(Boolean).join("\n"));
    return;
  }
  if (save && state.config) {
    state.config.colab_url = info.url || url;
    $("colabUrlInput").value = state.config.colab_url;
  }
  if (token && token === $("workerToken").value.trim()) $("workerToken").value = "";
  state.colabInfo = info;
  renderColabStatus(info);
  if (info.queue_error) toast("设备可用，任务队列暂时无法读取。", "err");
  else toast(`已连接 ${info.gpu} (${info.vram_total_gb} GiB)`, "ok");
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
  const chosen = state.frameTarget && state.mode === "frames" && files.length === 1
    ? {project: state.projectId, slot: state.frameTarget, before: state[state.frameTarget]} : null;
  let imported;
  for (const file of files) {
    try {
      imported = await importAsset(file);
      toast(`已导入本地素材：${file.name}`, "ok");
    } catch (e) {
      toast(`${file.name}: ${e.message}`, "err");
    }
  }
  await loadAssets().catch((e) => toast(e.message, "err"));
  if (chosen && state.mode === "frames" && chosen.project === state.projectId &&
      chosen.slot === state.frameTarget && chosen.before === state[chosen.slot] &&
      imported?.kind === "image" && state.assets.some(a => a.id === imported.id)) {
    onAssetClick(imported);
  }
}

async function confirmVideoRemoval(button, source, id, message) {
  if (button.disabled) return false;
  button.disabled = true;
  const lines = [message];
  try {
    const usage = await api("/api/editing/usage", {method: "POST", body: JSON.stringify({source, id})});
    if (usage.active_exports) lines.push(`有 ${usage.active_exports} 个本地导出任务正在使用此视频，建议等导出完成。`);
    if (usage.total) {
      lines.push(`有 ${usage.total} 份剪辑草稿引用此视频（含历史版本）`);
      for (const row of usage.drafts) {
        const name = row.name.length > 28 ? row.name.slice(0, 27) + "…" : row.name;
        const details = [row.current && `当前 ${row.current} 段`, row.history && `历史 ${row.history} 版`,
          row.named && `已命名 ${row.named} 版`].filter(Boolean);
        lines.push(`「${name}」${details.join(" · ")}`);
      }
      if (usage.total > usage.drafts.length) lines.push(`还有 ${usage.total - usage.drafts.length} 份草稿。`);
    }
    if (usage.incomplete !== false) lines.push("部分本机剪辑或导出任务未能核对。");
  } catch {
    lines.push("无法核对本机剪辑和导出任务，请确认原视频已备份。");
  } finally {
    button.disabled = false;
  }
  if (button.isConnected === false) return false;
  lines.push("删除后，引用它的剪辑需重新关联，正在导出的剪辑可能失败。");
  return confirm(lines.join("\n"));
}

function renderAssets() {
  const list = $("assetList");
  const characters = state.assetFilter === "character";
  const scenes = state.assetFilter === "scene";
  const filtered = state.assets.filter((a) => characters ? !!a.character_profile : scenes ? !!a.scene_name : state.assetFilter === "all" || a.kind === state.assetFilter);
  if (!filtered.length) {
    const hint = characters ? "还没有人物档案。在参考视频中选好人物，点击「保存人物档案」即可在这里复用。"
      : scenes ? "在图片卡下点「存为场景」，即可在这里选择场景图。"
      : state.assets.length ? "当前分类暂无素材，试试切回「全部」。" : "素材库还是空的。暂时没有素材？试试「文字视频」。";
    list.innerHTML = `<div class="empty-hint" style="grid-column:1/-1;text-align:center;padding:24px 8px;">${hint}</div>`;
    return;
  }
  list.innerHTML = "";
  for (const a of filtered) {
    const card = document.createElement("div");
    card.className = "asset-card";
    const profile = a.character_profile;
    card.tabIndex = 0;
    card.title = characters ? profile.description || "点击用作视频人物参考" : "点击添加到当前创作";
    card.addEventListener("keydown", ev => {
      if (ev.target === card && (ev.key === "Enter" || ev.key === " ")) {
        ev.preventDefault();
        card.click();
      }
    });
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
    if ((state.mode === "ref" || state.mode === "text") && a.kind === "image") {
      const role = document.createElement("button");
      role.className = "asset-character";
      role.disabled = usingCharacter() && castIds().includes(a.id);
      role.textContent = role.disabled ? "当前人物" : "设为人物";
      role.onclick = (ev) => { ev.stopPropagation(); selectCharacter(a); };
      card.appendChild(role);
    }
    if (a.kind === "image") globalThis.studioCast?.sceneButton(card, a);
    if (a.kind === "audio" || a.kind === "video") globalThis.studioReferences?.trimButton(card, a);
    if (a.kind === "video") globalThis.studioEnhance?.assetButton(card, a);
    const remove = card.querySelector(".asset-del");
    remove.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      const message = `永久删除本地素材库中的「${profile?.name || a.name}」及其${profile ? "人物档案和" : ""}缩略图？此操作无法撤销。`;
      const confirmed = a.kind === "video" ? await confirmVideoRemoval(remove, "asset", a.id, message) : confirm(message);
      if (!confirmed) return;
      try {
        await api(`/api/assets/${encodeURIComponent(a.id)}`, { method: "DELETE" });
        state.tray = state.tray.filter((t) => t.id !== a.id);
        if (state.coStarIds.includes(a.id)) changeCharacter(state.characterId, state.coStarIds.filter((id) => id !== a.id));
        if (state.characterId === a.id) {
          changeCharacter(state.coStarIds[0] || null, state.coStarIds.slice(1));
          updateImageUI();
        }
        if (state.firstId === a.id) state.firstId = null;
        if (state.lastId === a.id) state.lastId = null;
        await loadAssets();
      } catch (e) {
        toast(e.message, "err");
      }
    });
    card.addEventListener("click", () => characters && state.mode !== "frames" && state.mode !== "image" ? selectCharacter(a) : onAssetClick(a));
    list.appendChild(card);
  }
}

function onAssetClick(asset) {
  if (state.mode === "text") {
    const restore = state.tray.length || state.characterId;
    setMode("ref");
    toast(restore ? "已恢复之前选好的参考素材，请核对后生成。" : "已切换到参考视频，原描述已保留。", "ok");
  }
  if (state.mode === "frames") {
    if (asset.kind !== "image") {
      toast("首尾帧模式仅支持图片素材", "err");
      return;
    }
    if (state.frameTarget) {
      state[state.frameTarget] = asset.id;
      state.frameTarget = null;
    } else if (!state.firstId) {
      state.firstId = asset.id;
    } else if (!state.lastId && state.firstId !== asset.id) {
      state.lastId = asset.id;
    } else {
      state.firstId = asset.id;
    }
    renderFrames();
    globalThis.studioUI?.pane("composer");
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
  globalThis.studioUI?.pane("composer");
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
  syncPromptReferences();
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

function rolesFor(ids, previous = castIds(), assignments = state.castRoles) {
  if (!ids.length || !assignments) return null;
  const roles = ids.map((id, i) => assignments[previous.indexOf(id)] || {role: i ? "support" : "lead"});
  if (!roles.some(item => item.role === "lead")) roles[0] = {...roles[0], role:"lead"};
  return roles;
}

function videoReferences() {
  if (state.mode !== "ref") return { tray: [] };
  if (!usingCharacter()) return { tray: state.tray };
  const character = state.assets.find((a) => a.id === state.characterId);
  return {
    character_id: state.characterId,
    expected_character_description: character?.character_profile?.description || "",
    ...(state.coStarIds.length ? { co_star_ids: state.coStarIds } : {}),
    ...(state.castRoles ? {cast_roles: state.castRoles} : {}),
    expected_cast: castIds().map((id) => {
      const profile = state.assets.find((a) => a.id === id)?.character_profile;
      return [id, profile?.description || "", profile?.views || {}, profile?.voice_id || null];
    }),
    tray: [...castIds().map((id) => ({ id })), ...state.tray],
  };
}

function selectCharacter(asset, others = null, assignments) {
  if (state.characterId && state.characterId !== asset.id &&
      !confirm("要更换人物参考图吗？已有视频描述和其他参考素材会保留，请检查图片编号。")) return;
  if (others?.some((id) => !state.assets.some((a) => a.id === id && a.kind === "image" && (assignments || a.character_profile)))) {
    return toast("人物图片或档案已移除，请重新选择人物。", "err");
  }
  setMode("ref", asset.id, others ?? undefined, assignments);
  globalThis.studioFlow?.refresh();
  $("characterReference").scrollIntoView?.({ block: "nearest" });
  $("promptInput").focus();
  toast("已设为人物参考。填写动作、场景和对白即可生成视频。", "ok");
}

function changeCharacter(id, others = id ? state.coStarIds.filter((a) => a !== id) : [], assignments) {
  // Main-prompt labels refer to tray positions. Keep each scene linked to its
  // original image when promoting an image or moving the lead out of slot 1.
  const draft = state.mode === "image" ? mediaDrafts.get("video") : null;
  const input = $("promptInput");
  const tray = draft?.tray ?? state.tray;
  const images = tray.filter((t) => state.assets.some((a) => a.id === t.id && a.kind === "image")).map((t) => t.id);
  const before = [...castIds(), ...images];
  const roles = id ? [id, ...others] : [];
  const after = [...roles, ...images.filter((a) => !roles.includes(a))];
  // When an earlier removal left a tag unresolved, don't reinterpret it
  // during a cast change. The regular slot resolver will check the saved IDs.
  const saved = state.promptRefs?.Picture;
  const unresolved = state.promptRefs && (!saved || Object.entries(saved).some(([n, aid]) => before[n] !== aid) ||
    ((state.castRoles || assignments) && before.some(a => !after.includes(a))));
  const text = draft?.prompt ?? input.value;
  const prompt = unresolved ? text : text.replace(/(@(?:图片|圖片|Image)\s?)(\d+)/gi, (tag, prefix, n) => {
    const old = before[Number(n) - 1];
    if (!old) return tag;
    if (old === state.characterId && !after.includes(old)) return id ? tag : /image/i.test(tag) ? "the main character" : "主角";
    const slot = after.indexOf(old);
    return slot < 0 ? (/image/i.test(tag) ? "the other character" : "配角") : prefix + (slot + 1);
  });
  if (draft) draft.prompt = prompt;
  else input.value = prompt;
  if (state.promptRefs && !unresolved) state.promptRefs.Picture = after;
  state.castRoles = assignments === undefined ? rolesFor(roles) : assignments;
  state.characterId = id;
  state.coStarIds = others;
  if (state.mode === "ref") state.tray = tray.filter((t) => !roles.includes(t.id));
}

function editProfile(id = state.characterId) {
  const asset = state.assets.find((a) => a.id === id);
  if (!asset) return;
  const dialog = $("profileDialog");
  const profile = asset.character_profile;
  dialog.dataset.assetId = asset.id;
  $("profilePhoto").src = asset.thumb ? "/media/thumbs/" + encodeURIComponent(asset.thumb)
    : "/media/library/" + encodeURIComponent(asset.file);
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
    if (remove && state.coStarIds.includes(id) && !state.castRoles) {
      state.castRoles = castIds().map((_, i) => ({role:i ? "support" : "lead"}));
    }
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
  globalThis.studioPresets?.refresh();
  syncTakeReferences();
  syncPromptReferences();
  globalThis.studioUI?.refresh();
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
    $("characterDescription").textContent = state.castRoles?.[0]?.appearance || profile?.description ||
      "每段都参考人物外貌，构图和背景可变。";
    $("btnEditCharacter").textContent = profile ? "编辑档案" : "保存人物档案";
  }
  globalThis.studioCast?.render();
  const visible = state.tray.filter(({id}) => map[id] && (state.mode !== "image" || map[id].kind === "image"));
  $("sdTrayWarning").classList.toggle("hidden", !usingSD() || visible.length <= 1);
  $("sdDenoiseParam").classList.toggle("hidden", !usingSD() || visible.length !== 1);

  if (!visible.length) {
    box.innerHTML = character
      ? `<div class="empty-hint">可继续添加场景图（@图片${castIds().length + 1}）、动作视频或声音参考。</div>`
      : usingSD()
      ? '<div class="empty-hint">留空可直接生图。选择一张底图可修改现有画面。</div>'
      : state.mode === "image"
        ? '<div class="empty-hint">添加图片可修图或融合。第一张为主图，最多 16 张。</div>'
        : '<div class="empty-hint">点图片上的「设为人物」固定主角。选视频后勾选「延伸」可续拍。</div>';
    return;
  }

  box.innerHTML = "";
  const counters = { image: usingCharacter() ? castIds().length : 0, video: 0, audio: 0 };
  for (const item of visible) {
    const a = map[item.id];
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
          ? `<label class="ext-toggle" title="以该视频结尾 22 帧作为运动上下文续写并自动拼接"><input class="ref-extend" type="checkbox" ${isExt ? "checked" : ""} />延伸</label>`
          : ""
      }
      ${state.mode === "ref" && a.kind === "video" && a.has_audio && !isExt
        ? `<label class="ext-toggle" title="让 H3 参考这段视频的声音。取消勾选仍会上传原视频文件。"><input class="ref-audio" type="checkbox" ${item.use_audio !== false ? "checked" : ""} />参考原声</label>` : ""}
      <button class="btn-icon" style="font-size:12px" title="移除">✕</button>
    `;
    const tagBtn = pill.querySelector(".tag-btn");
    if (tagBtn) tagBtn.addEventListener("click", () => insertAtCursor(tagLabel));

    const refAudio = pill.querySelector(".ref-audio");
    refAudio?.addEventListener("change", () => {
      item.use_audio = refAudio.checked;
      updateStoryboardWarning();
    });
    const extChk = pill.querySelector(".ref-extend");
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
  updateStoryboardWarning();
  globalThis.studioUI?.refresh();
  const map = Object.fromEntries(state.assets.map((a) => [a.id, a]));
  const renderSlot = (elId, aid, clearFn) => {
    const el = $(elId);
    const a = aid ? map[aid] : null;
    if (!a) {
      el.textContent = state.frameTarget === (elId === "firstSlotBody" ? "firstId" : "lastId") ? "请在素材库中点击图片" : "未选图片";
      return;
    }
    el.innerHTML = `
      <img alt="" src="${a.thumb ? "/media/thumbs/" + encodeURIComponent(a.thumb) : "/media/library/" + encodeURIComponent(a.file)}" />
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
  $("imageEngineNote").textContent = missing ? "算力端缺少 SD 模型，请检查连接和模型配置。" : "画人物可先用默认参数。自定义模型和 LoRA 在图片高级设置中。";
  $("imageEngineNote").classList.toggle("caution", missing);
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
  globalThis.studioUI?.refresh();
  const compare = $("sdCountInput").value === "compare";
  const count = compare ? 2 : Number($("sdCountInput").value || 1);
  const batch = usingSD() && count > 1;
  $("sdCountHint").classList.toggle("hidden", !batch);
  if (batch) {
    const hint = !$("sdLora").value ? "请先在下方高级设置选一项 LoRA。"
      : $("sdStyleLora").value ? "第一张只用第一项，第二张叠加风格。" : "第一张只用底模，第二张加上 LoRA。";
    $("sdCountHint").textContent = compare
      ? hint + "两张使用相同种子和提示词，分别排队使用 GPU。"
      : "每张图单独排队并使用 GPU。固定种子会逐张加 1，随机种子每张不同。可在任务卡点击「对比本组」选人。";
  }
  $("sdBatchNotice").classList.toggle("hidden", !usingSD() || !$("sdBatchNotice").textContent);
  if (state.mode === "image" && !$("btnGenerate").disabled) {
    $("btnGenerate").textContent = batch ? (compare ? "生成 2 张对照图" : `生成 ${count} 张候选图`) : "生成图片";
  }
}

function updateImageUI() {
  globalThis.studioWriter?.refresh();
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
    $("rewriteStatus").textContent = "可选，使用设置中的外部 AI 服务。";
  }
  $("imgEnginePanel").classList.toggle("hidden", !image);
  $("imageAdvanced").classList.toggle("hidden", !image);
  $("imageAdvancedInfo").textContent = sd ? "模型、LoRA、负面提示词、种子" : "随机种子";
  $("imgSizeParam").classList.toggle("hidden", sd);
  $("sdLoraWeightParam").classList.toggle("hidden", !sd || !$("sdLora").value);
  globalThis.studioCast?.syncLoras?.();
  for (const id of ["sdCheckpointParam", "sdCheckpointHint", "sdLoraParam", "sdStepsParam", "sdCfgParam", "sdCountParam", "sdNegativeField"]) {
    $(id).classList.toggle("hidden", !sd);
  }
  $("promptHint").textContent = usingCharacter() ? "人物已自动引用，直接描述动作、场景、镜头和对白即可。"
    : sd ? "可直接填写英文提示词，或将中文描述改写为英文。" : defaultHint;
  $("promptInput").placeholder = usingCharacter() ? "例如：她推开花店的玻璃门，转身向镜头微笑，用中文说「早上好」。镜头从中景缓缓推近。"
    : sd ? "可留空点「AI 写描述」生成英文提示词，也可输入关键词，例如短发花艺师、绿色围裙、柔和日光。"
    : image ? "描述你想画的内容或修改要求，也可以留空点「AI 写描述」。" : defaultPlaceholder;
  $("finalPromptInput").placeholder = sd ? "可直接粘贴 SD 英文提示词，留空则使用上方描述" : "点击「AI 改写」或粘贴 H3 规范提示词";
  if (!state.segmented) $("btnRewrite").textContent = sd ? ($("writePair").checked ? "AI 写正负词" : "AI 改写为英文") : "AI 改写";
  if (image) {
    $("trayTitle").textContent = sd ? "底图（可选，限 1 张）" : "参考图（可选）";
    if (!sd) {
      $("imageEngineNote").textContent = "MiniMax 官方开源生图模型（6 步出图、支持最高 4K 与 16 张参考图）。要用 SD 画人物，请选 SDXL 或 SD 1.5。";
      $("imageEngineNote").classList.remove("caution");
    }
    updateImageCount();
    updateCheckpoints(state.colabInfo?.capabilities);
  }
  renderTray();
}

// A portrait prompt and its img2img source belong to the image draft only.
const mediaDrafts = new Map();

function setMode(mode, characterId = state.characterId, others, assignments) {
  globalThis.studioUI?.pane("composer");
  state.frameTarget = null;
  if ((state.mode === "image") !== (mode === "image")) {
    const input = $("promptInput");
    const target = mode === "image" ? "image" : "video";
    mediaDrafts.set(target === "image" ? "video" : "image", {
      prompt: input.value, tray: state.tray, mode: state.mode, segmented: state.segmented,
    });
    const draft = mediaDrafts.get(target);
    // Only carry images that were actually visible when the user switched editors.
    input.value = draft?.prompt ?? "";
    state.tray = draft ? draft.tray.filter((t) => state.assets.some((a) => a.id === t.id))
      : state.mode === "ref" && !usingCharacter() ? imageTray() : [];
  }
  state.mode = mode;
  if (mode === "ref" && (state.characterId !== characterId || others)) changeCharacter(characterId, others, assignments);
  if (usingCharacter()) state.tray = state.tray.filter((t) => !castIds().includes(t.id));
  document.querySelectorAll("#modeTabs .tab").forEach((t) => t.classList.toggle("active", t.dataset.mode === mode));

  $("trayBox").classList.toggle("hidden", mode === "frames" || mode === "text");
  $("framesBox").classList.toggle("hidden", mode !== "frames");
  $("videoParams").classList.toggle("hidden", mode === "image");
  $("videoAdvanced").classList.toggle("hidden", mode === "image");
  $("imageParams").classList.toggle("hidden", mode !== "image");

  if (mode !== "image") {
    $("trayTitle").textContent = "已选素材";
    if (!$("btnGenerate").disabled) $("btnGenerate").textContent = "生成视频";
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
  $("finalWordCount").textContent = txt ? `${Array.from(txt).length} 字` : "";
  globalThis.studioUI?.promptSource();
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

const reviewModes = ["autoReviewInput", "reviewWarningInput", "reviewStrictInput", "reviewInput"];

function setReviewMode(id) {
  for (const mode of reviewModes) $(mode).checked = mode === id;
}

function continuityFields() {
  if (!state.segmented) return {};
  const notes = $("continuityNotes").value.trim();
  return {
    ...($("longTakeInput").checked ? {long_take: true} : {}),
    ...(notes ? {continuity_notes: notes} : {}),
  };
}

function continuityError() {
  const actionError = globalThis.studioActions?.error();
  if (actionError) return actionError;
  if (!state.segmented) return "";
  const notes = $("continuityNotes").value.trim();
  let message = "";
  if (Array.from(notes).length > 500 || /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]/.test(notes)) {
    message = "连续性要求须为 500 字以内的文本。";
  } else if (/[@＠<＜]\s*(图片|圖片|影片|视频|視頻|音频|音頻|音訊|主体|主體|Picture|Image|Video|Audio|Subject)\s*\d+|<\s*\/?\s*d\s*>/i.test(notes)) {
    message = "请用文字描述连续性要求，素材编号和台词标签请写在对应分镜中。";
  }
  if (message) {
    $("continuityOptions").open = true;
    $("continuityNotes").focus();
  }
  return message;
}

function updateStoryboardWarning() {
  globalThis.studioUI?.storyHint();
  globalThis.studioPerformance?.refresh();
  if (!state.segmented || !state.storyboard) return;
  globalThis.studioContinuity?.update(state.storyboard);
  const source = rewriteSource({
    mode: state.mode, ...videoReferences(), prompt: $("promptInput").value, segmented: true, ...continuityFields(),
    ...globalThis.studioActions?.fields(), sound_mode: soundMode(),
    ...(storyStyle() !== "cinematic" ? { story_style: storyStyle() } : {}),
    first_id: state.firstId, last_id: state.lastId,
    seconds: clampSeconds($("secondsNumberInput").value || $("secondsInput").value),
  });
  $("storyboardWarning").classList.toggle("hidden", state.storyboard.source === source);
  $("storyboardRefs").classList.toggle("hidden", state.mode !== "ref");
  const frames = state.storyboard.segments.reduce((n, segment) => n + Math.round(segment.seconds * 24), 0);
  const seconds = clampSeconds($("secondsNumberInput").value || $("secondsInput").value);
  $("keepStoryboard").classList.toggle("hidden", frames !== Math.round(seconds * 24) ||
    state.storyboard.segments.length !== segmentCount(seconds));
  if (state.storyboard.source !== source) {
    $("beatHint").textContent = "分镜与当前设置不一致，请在下方核对或重新分镜。";
    $("beatHint").classList.add("caution");
  }
}

function updateSegmentUI(seconds = clampSeconds($("secondsNumberInput").value || $("secondsInput").value)) {
  const eligible = seconds > NATIVE_MAX_SECONDS && $("engineInput").value === "enhanced" &&
    ["text", "ref", "frames"].includes(state.mode);
  const toggle = $("segmentedInput");
  if (seconds <= NATIVE_MAX_SECONDS) state.segmentPreference = null;
  toggle.checked = eligible && (state.segmentPreference ?? true);
  const enabled = !!toggle.checked;
  const count = segmentCount(seconds);
  $("segmentOption").classList.toggle("hidden", !eligible);
  $("reviewOption").classList.toggle("hidden", !enabled);
  $("videoBatch").classList.toggle("hidden", enabled || state.mode === "image");
  $("btnManualStoryboard").classList.toggle("hidden", !enabled);
  $("segmentCount").textContent = `${count} 段 · 每段约 ${Number((seconds / count).toFixed(2))} 秒`;
  $("secondsWarn").classList.toggle("hidden", enabled || seconds <= NATIVE_MAX_SECONDS);
  $("storyboard").classList.toggle("hidden", !enabled || !state.storyboard);
  // A previous single-shot AI rewrite must not become the shared long-video description.
  $("finalPromptDetails").classList.toggle("hidden", enabled && !!(state.storyboard || state.rewriteSource));
  $("finalPromptLabel").textContent = enabled
    ? "各段共用提示词（留空则使用主描述）"
    : "最终提示词（优先使用，留空则使用主描述）";
  if (state.segmented !== enabled) {
    state.segmented = enabled;
    $("btnRewrite").textContent = enabled ? "AI 分镜" : "AI 改写";
    $("rewriteStatus").textContent = !enabled ? "可选，使用设置中的外部 AI 服务。"
      : state.storyboard ? "已恢复分镜草稿，请检查后提交。"
      : "手动分镜免费，AI 分镜会调用外部服务。";
  }
  globalThis.studioUI?.refresh(seconds);
  globalThis.studioWriter?.refresh();
  updateStoryboardWarning();
  globalThis.studioFlow?.refresh();
  if (!$("btnGenerate").disabled && state.mode !== "image") {
    $("btnGenerate").textContent = !enabled ? "生成视频" : $("reviewInput").checked
      ? `生成第 1 段，共 ${count} 段` : `生成 ${count} 段并自动拼接`;
  }
}

function setStoryboard(segments, source, plan) {
  globalThis.studioActions?.refresh();
  state.storyboard = segments ? { segments, source } : null;
  if (segments) Object.assign(state.storyboard, globalThis.studioContinuity?.fields(plan));
  if (segments && plan?.shot_cast) globalThis.studioPerformance?.assign(state.storyboard, plan.shot_cast, plan.cast_ids);
  const list = $("storyboardList");
  list.innerHTML = "";
  $("undoActionPlan").hidden = true;
  if (segments) {
    $("storyboardTitle").textContent = `分镜 · ${segments.length} 段（可编辑）`;
    $("storyboardRefs").classList.toggle("hidden", state.mode !== "ref");
    let start = 0;
    segments.forEach((segment, i) => {
      const label = document.createElement("div");
      label.className = "field-stack shot-draft";
      const end = start + Number(segment.seconds);
      label.textContent = `第 ${i + 1} 段 · ${+start.toFixed(2)}–${+end.toFixed(2)} 秒`;
      start = end;
      const input = document.createElement("textarea");
      input.rows = 7;
      input.setAttribute?.("aria-label", label.textContent);
      input.value = segment.prompt;
      input.placeholder = !i ? "开场在哪里？人物正在做什么？" : i === segments.length - 1 ?
        "接着上一个动作，写出故事如何收尾。" : "接着上一段，镜头跟随人物发生什么新变化？";
      input.addEventListener("input", () => { segment.prompt = input.value; updateStoryboardWarning(); });
      label.appendChild(input);
      globalThis.studioPerformance?.decorate(label, state.storyboard, i);
      globalThis.studioContinuity?.decorate(label, input, state.storyboard, i);
      globalThis.studioWriter?.shotButton(label, input, segment, i);
      list.appendChild(label);
    });
  }
  updateSegmentUI();
}

const MENTION = /@(圖片|图片|Image|影片|视频|Video|音訊|音频|Audio)\s?(\d+)/gi;

function mentionType(kind) {
  return /圖片|图片|image/i.test(kind) ? "Picture" : /影片|视频|video/i.test(kind) ? "Video" : "Audio";
}

function syncTakeReferences(relink = false) {
  // Each batch line is resolved against the visible tray, independently of the main description.
  if (state.mode === "image") return false;
  return syncReferences("takeRefs", $("videoTakes"), "takesWarning", "takesIssue", "relinkTakes", relink);
}

function syncPromptReferences(relink = false) {
  if (state.mode !== "ref") {
    $("promptRefsWarning").classList.add("hidden");
    return true;
  }
  return syncReferences("promptRefs", $("promptInput"), "promptRefsWarning", "promptRefsIssue", "relinkPrompt", relink);
}

function syncReferences(key, field, warning, issue, relinkButton, relink) {
  const current = {Picture: [], Video: [], Audio: []};
  if (state.mode === "ref") {
    const assets = new Map(state.assets.map(asset => [asset.id, asset.kind]));
    for (const {id, extend} of videoReferences().tray) {
      const kind = assets.get(id);
      if (kind && !extend) current[mentionType(kind)].push(id);
    }
  }
  const previous = relink ? current : state[key] ?? current;
  const mentioned = {Picture: {}, Video: {}, Audio: {}};
  let lost = "", invalid = false;
  const renumber = line => line.replace(MENTION, (tag, kind, number) => {
    const type = mentionType(kind);
    const index = Number(number) - 1;
    const id = previous[type]?.[index] ?? (previous[type] ? current[type][index] : "");
    mentioned[type][index] = id || "";
    const next = current[type].indexOf(id);
    if (!current[type][index]) invalid = true;
    if (next < 0) lost ||= tag;
    return next < 0 || next === index ? tag : tag.slice(0, -number.length) + (next + 1);
  });
  const updated = key === "takeRefs" ? field.value.split("\n").map(renumber).join("\n") : renumber(field.value);
  // Don't partially renumber a draft. Re-adding the original asset can then repair it safely.
  $(warning).classList.toggle("hidden", !lost);
  $(relinkButton).classList.toggle("hidden", invalid);
  if (lost) {
    // Keep only existing mentions so newly typed numbers use the current tray.
    state[key] = mentioned;
    $(issue).textContent = state.mode !== "ref" ? "请切回参考视频模式，或删除各行中的 @ 素材编号。"
      : invalid ? `${lost} 无法匹配原素材，请重新选入素材或修改编号。`
      : `${lost} 对应的原素材已移除，已保留原文。请重新选入素材或核对所有编号。`;
    return false;
  }
  if (updated !== field.value) field.value = updated;
  state[key] = state.mode === "ref" ? current : null;
  return true;
}

function manualPrompt(description, shared) {
  // Match rewriter.replace_mentions: a reference is numbered when first used, per media type.
  const order = { Picture: usingCharacter() ? castIds().map((_, i) => i + 1) : [], Video: [], Audio: [] };
  let selected = false;
  const convert = (collect) => (tag, kind, index) => {
    const type = mentionType(kind);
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

// Preserve dialogue inside a sentence. Only explicit line breaks are used for auto-submission.
function storyBeats(text, count, sentences = false) {
  let parts = text.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
  if (sentences && parts.length === 1) {
    parts = parts[0].split(/(?<=[。！？；])(?=[^」』”’])|(?<=[.!?;])\s+/u).map(s => s.trim()).filter(Boolean);
  }
  if (parts.length <= count) return parts;
  return Array.from({length: count}, (_, i) => parts.slice(
    Math.floor(i * parts.length / count), Math.floor((i + 1) * parts.length / count)
  ).join("\n"));
}

function createManualStoryboard() {
  if (!syncPromptReferences()) return toast("请先核对主描述中的素材编号。", "err");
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
  const beats = storyBeats(prompt, count, !shared);
  const segments = Array.from({ length: count }, (_, i) => ({
    seconds: (Math.floor(total / count) + (i < total % count ? 1 : 0)) / 24,
    prompt: beats[i] || "",
  }));
  setStoryboard(segments, rewriteSource(payload));
  $("rewriteStatus").textContent = "已在本地分镜，请检查每段动作是否连贯。";
  $("storyboardList").children[0].querySelector("textarea").focus();
}

function activePrompt() {
  if (state.segmented && state.storyboard) return "storyboard";
  if (!(state.segmented && state.rewriteSource) && $("finalPromptInput").value.trim()) return "finalPromptInput";
  return "promptInput";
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
      if ($("sdStyleLora").value) {
        payload.style_lora_name = $("sdStyleLora").value;
        payload.style_lora_strength = Number($("sdStyleLoraWeight").value || NaN);
      }
    }
    payload.negative_prompt = $("sdNegativeInput").value.trim();
    payload.steps = Number($("sdStepsInput").value || NaN);
    payload.cfg = Number($("sdCfgInput").value || NaN);
    if ($("sdCountInput").value === "compare") payload.compare_loras = true;
    const count = payload.compare_loras ? 2 : Number($("sdCountInput").value || 1);
    if (count !== 1) payload.count = count;
    if (payload.tray.length === 1) payload.denoise = Number($("sdDenoiseInput").value);
    return payload;
  }
  const seconds = syncSecondsUI($("secondsNumberInput").value || $("secondsInput").value);
  return {
    mode: state.mode,
    prompt: $("promptInput").value,
    final_prompt: activePrompt() === "finalPromptInput" ? $("finalPromptInput").value : "",
    ...globalThis.studioActions?.fields(), sound_mode: soundMode(),
    ...(storyStyle() !== "cinematic" ? { story_style: storyStyle() } : {}),
    ...(state.segmented ? { segmented: true, ...continuityFields() } : {}),
    ...(state.segmented && $("reviewInput").checked ? { review: true } : {}),
    ...(state.segmented && !$("reviewInput").checked && $("reviewFirstInput")?.checked ? { review_first: true } : {}),
    ...(state.segmented && $("cloudAutonomousInput")?.checked ? { cloud_autonomous: true } : {}),
    ...(state.segmented && $("alignGridInput")?.checked ? { align_grid: true } : {}),
    ...(state.segmented && $("tailImageRefInput") && !$("tailImageRefInput").checked ? { tail_image_ref: false } : {}),
    ...(state.segmented && !$("reviewInput").checked && $("reviewWarningInput").checked ? { review_on_warning: true } : {}),
    ...(state.segmented && $("reviewStrictInput").checked ? {review_on_warning: true, review_on_unchecked: true} : {}),
    seconds,
    aspect: $("aspectInput").value,
    resolution: $("resInput").value,
    engine: $("engineInput").value,
    fast: $("fastInput").value === "true",
    intensity: $("intensityInput").value,
    ...($("stylizedLoraInput")?.checked ? { stylized_lora: true } : {}),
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
  if (payload.style_lora_name) {
    if (payload.lora_name === payload.style_lora_name) return "两项 LoRA 请使用不同的文件。";
    if (!(payload.style_lora_strength >= -2 && payload.style_lora_strength <= 2)) return "风格强度须在 −2 与 2 之间。";
  }
  if (payload.compare_loras && !(payload.style_lora_strength ?? payload.lora_strength)) {
    return "同种子对照需要在高级设置选择 LoRA，最后一项强度不能为 0。";
  }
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
function rewriteSource({ mode, engine, prompt, seconds, tray, character_id, expected_character_description, cast_roles,
                         expected_cast, first_id, last_id, segmented, long_take, continuity_notes, action_logic, action_notes, sound_mode, story_style }) {
  const refs = mode === "frames" ? [first_id, last_id] : mode === "text" ? [] : tray;
  const inputs = [mode, mode === "image" ? engine : null, prompt, seconds, refs, character_id,
    expected_character_description, cast_roles ? expected_cast.map((person, i) => [...person, cast_roles[i]]) : expected_cast,
    !!segmented];
  // Existing projects have no continuity fields in the saved storyboard fingerprint.
  if (segmented && (long_take || continuity_notes)) inputs.push(!!long_take, continuity_notes || "");
  if (mode !== "image" && (action_logic === false || action_notes)) {
    inputs.push(["actions", action_logic !== false, action_notes || ""]);
  }
  if (mode !== "image" && sound_mode && sound_mode !== "clean") inputs.push(["sound", sound_mode]);
  if (mode !== "image" && story_style && story_style !== "cinematic") inputs.push(["style", story_style]);
  return JSON.stringify(inputs);
}

async function doRewrite() {
  if ($("btnRewrite").disabled) return;
  if (!syncPromptReferences()) return toast("请先核对主描述中的素材编号。", "err");
  if (usingSD() && $("writePair").checked) return globalThis.studioWriter?.writePair();
  const invalidNotes = continuityError();
  if (invalidNotes) return toast(invalidNotes, "err");
  const replace = state.segmented && state.storyboard;
  let recipient;
  try {
    recipient = globalThis.studioWriter.destination(collectRequestPayload());
  } catch (error) {
    return toast(error.message, "err");
  }
  const blank = !$("promptInput").value.trim();
  const rules = (Object.keys(continuityFields()).length ? "、连续镜头设置与要求" : "") +
    (state.mode !== "image" ? "、声音设置" : "") +
    (state.mode !== "image" && globalThis.studioActions?.fields().action_notes ? "、全片动作要求" : "");
  const disclosure = `${blank ? "由 AI 从零构思。" : ""}将把描述${rules}和相关参考图、人物设定、出场与台词、视频抽帧及音频编号发送给 ${recipient.title}，可能产生费用。`;
  const overwrite = replace ? "成功后将替换现有分镜。" :
    !state.segmented && $("finalPromptInput").value.trim() ? "成功后将替换已有最终提示词。" : "";
  if (!confirm(disclosure + overwrite + "确定继续吗？")) return;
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
    if (!payload.segmented) Object.assign(payload, globalThis.studioPerformance?.fields());
    const casting = () => JSON.stringify([state.storyboard, globalThis.studioPerformance?.snapshot()]);
    const previous = casting();
    const text = $("finalPromptInput").value;
    const res = await api("/api/rewrite", { method: "POST", body: JSON.stringify({
      ...payload, ...recipient.params, ...(blank ? {from_scratch:true} : {}),
    }) });
    if (project !== state.projectId || recipient.title !== globalThis.studioWriter.destination(payload).title ||
        source !== rewriteSource(collectRequestPayload()) || text !== $("finalPromptInput").value ||
        previous !== casting()) {
      status.textContent = "创作内容已变化，已保留你的修改。请重新请求改写或分镜。";
      return;
    }
    if (payload.segmented) {
      if (!Array.isArray(res.segments) || res.segments.length !== segmentCount(payload.seconds) ||
          res.segments.some((s) => typeof s?.prompt !== "string" || !s.prompt.trim() || !(s.seconds > 0))) {
        throw new Error("分镜数量或内容不完整，请重新分镜。");
      }
      setStoryboard(res.segments, source, res);
      $("storyboard").scrollIntoView?.({block:"nearest"});
      status.textContent = `分镜完成（${res.provider} · ${res.segments.length} 段 · ${res.seconds_used}s）`;
      if (res.state_warning) status.textContent += " " + res.state_warning;
      if (res.action_warning) status.textContent += " " + res.action_warning;
      if (res.cast_warning) status.textContent += " " + res.cast_warning;
      if (res.shot_cast) status.textContent += " 已按段分配戏份，请核对出场和台词。";
      return;
    }
    if (typeof res.prompt !== "string" || !res.prompt.trim()) throw new Error("AI 未返回提示词，已保留原稿。");
    state.rewriteSource = source;
    $("finalPromptInput").value = res.prompt;
    $("finalPromptDetails").open = true;
    $("finalPromptInput").focus();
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

function confirmDirector(payload) {
  if (!payload.segmented || !$("autoDirectInput").checked) return true;
  const {title, params} = globalThis.studioWriter.destination({kind: "director"});
  const {expected_provider: provider, expected_model: model, expected_url: url} = params;
  if (!model?.trim()) throw new Error("请先在「设置」中填写支持看图的模型名称。");
  const count = segmentCount(payload.seconds) - 1;
  const notice = `启用 AI 导演并提交这次生成？\n\n将把上一段剪辑点前的 3 帧画面、相邻两段分镜、动作要求、起止状态和连续性要求发送给\n${title}\n\n` +
    `AI 会自动调整下一段。最多额外调用 ${count} 次，可能产生费用，重拍另计。调用失败时会暂停，等你审核。` +
    (payload.action_logic === false ? "" : "\n如 AI 看到会影响下一段的明显动作冲突，也会暂停审核。这项检查共用同一次请求。");
  if (!confirm(notice)) return false;
  payload.auto_direct = true;
  payload.director_consent = {provider, model, ...(provider === "openai" ? {base_url: url} : {})};
  return true;
}

async function doGenerate() {
  if ($("btnGenerate").disabled) return;
  if (!syncPromptReferences()) return toast("请先核对主描述中的素材编号。", "err");
  if ($("btnRewrite").disabled) return toast("请等待 AI 写作完成，再确认提示词并提交。", "err");
  const topUrl = $("colabUrlInput").value.trim();
  if (!topUrl) {
    globalThis.studioUI?.connect();
    $("colabUrlInput").focus();
    return;
  }
  let payload = collectRequestPayload();
  const invalid = continuityError() || sdInputError(payload);
  if (invalid) {
    toast(invalid, "err");
    return;
  }
  if (payload.segmented && state.storyboard) {
    if (state.storyboard.source !== rewriteSource(payload)) {
      $("storyboardWarning").scrollIntoView?.({block:"center"});
      toast("描述、时长、素材、动作或连续镜头设置与分镜不一致，请核对后重新分镜或应用当前设置。", "err");
      return;
    }
    const prompts = state.storyboard.segments.map((s) => s.prompt.trim());
    const empty = prompts.indexOf("");
    if (empty >= 0) {
      $("storyboardList").children[empty].querySelector("textarea").focus();
      toast(`请补充第 ${empty + 1} 段的动作，或清除分镜后使用上方描述。`, "err");
      return;
    }
    const mention = prompts.findIndex((p) => p.search(MENTION) !== -1);
    if (mention >= 0) {
      toast(`第 ${mention + 1} 段含有 @ 素材标签。请在分镜中改用 <Picture 1>、<Video 1> 或 <Audio 1> 等引用。`, "err");
      return;
    }
    if (globalThis.studioContinuity && !studioContinuity.valid(state.storyboard)) return;
    Object.assign(payload, globalThis.studioContinuity?.fields(state.storyboard));
    if (payload.action_logic === false) delete payload.shot_actions;
    payload.segment_prompts = prompts;
  } else if (payload.segmented && !payload.final_prompt.trim()) {
    const count = segmentCount(payload.seconds);
    const prompt = payload.mode === "ref" ? manualPrompt(payload.prompt) : payload.prompt;
    const beats = storyBeats(prompt, count);
    if (beats.length === count) payload.segment_prompts = beats;
  }
  if (payload.mode === "ref" && !payload.segment_prompts && payload.final_prompt.search(MENTION) !== -1) {
    $("finalPromptDetails").open = true;
    $("finalPromptInput").focus();
    return toast("请在主描述中用 @ 选择素材，最终提示词请使用「核对素材」中的 <Picture 1> 等模型编号。", "err");
  }
  try {
    Object.assign(payload, globalThis.studioPerformance?.fields());
  } catch (error) {
    if (!state.segmented) $("singleCasting").open = true;
    $(state.segmented ? "shotCastTools" : "singleCasting").scrollIntoView?.({block:"nearest"});
    return toast(error.message, "err");
  }
  if (state.rewriteSource && payload.final_prompt.trim() && state.rewriteSource !== rewriteSource(payload)) {
    $("finalPromptDetails").open = true;
    if (!confirm("创作内容已变化，仍要使用上次改写的最终提示词吗？选择取消可重新改写或清空最终提示词。")) return;
  }
  // 每次生成都绑定点击时的地址，避免检测、其他标签页或 CLI 改变上传目标。
  if ($("workerToken").value) return globalThis.studioUI?.connect("请先点击连接检测，验证刚输入的口令。");
  if (state.projectId) payload.project_id = state.projectId;
  payload.colab_url = topUrl;
  const btn = $("btnGenerate");
  btn.disabled = true;
  btn.textContent = payload.count ? `正在提交 ${payload.count} 张候选图...` : "上传素材并提交中...";
  try {
    if (globalThis.studioFlow) {
      btn.textContent = "核对拍摄计划中…";
      payload = await studioFlow.choose(payload);
      if (!payload) return;
    }
    if (payload.segmented && state.colabInfo?.capabilities?.motion_context === false) {
      const missing = state.colabInfo.capabilities.missing?.motion_context || [];
      toast("当前算力端缺少分段生成所需的节点或模型，请安装后重新检测。" + missing.slice(0, 3).join("、"), "err");
      return;
    }
    if (payload.segmented && payload.last_id && state.colabInfo?.capabilities?.end_guide === false) {
      return toast("当前算力端缺少尾帧引导节点 MiniMaxH3AddGuide，请更新 ComfyUI 或移除尾帧。", "err");
    }
    if (!globalThis.studioFlow && globalThis.studioReferences?.needed(payload)) {
      btn.textContent = "在本机核对素材…";
      if (!await studioReferences.allow(payload)) return;
    }
    if (!confirmDirector(payload)) return;
    if (globalThis.studioAutoActions && !await studioAutoActions.approve(payload)) return;
    btn.textContent = "上传素材并提交中...";
    const endpoint = payload.mode === "image" ? "/api/generate/image" : "/api/generate/video";
    const res = await api(endpoint, { method: "POST", body: JSON.stringify(payload) });
    globalThis.studioHistory?.latest();
    globalThis.studioFlow?.submitted(res.job);
    if (state.config) state.config.colab_url = res.job.colab_url || topUrl;
    if (payload.count) {
      $("sdBatchNotice").textContent = res.batch_error || "";
      if ($("sdCountInput").value === (payload.compare_loras ? "compare" : String(payload.count))) $("sdCountInput").value = "1";
      toast(res.batch_error || `已提交 ${res.jobs.length} 张候选图。点击「对比本组」挑选人物。`, res.batch_error ? "err" : "ok");
    } else {
      toast(`任务已提交 Colab GPU（${res.job.task} · ${res.job.width}×${res.job.height}）`, "ok");
    }
    globalThis.studioUI?.pane("jobs");
    await loadJobs();
  } catch (e) {
    toast(e.message, "err");
    if (payload?.count) {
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
    if (["cancel", "retry", "locate", "pause", "checkpoint"].includes(action)) {
      await api(`${path}/${action}`, { method: "POST", body: JSON.stringify(params) });
      toast({
        cancel: "已发送取消请求",
        retry: "已发起续跑/重试，请查看任务进度。",
        locate: "已找到原任务或 Drive 备份，继续跟踪进度。",
        pause: "已保存任务节点并暂停，随时可换算力端续跑。",
        checkpoint: "已保存任务节点快照到本地。",
      }[action], "ok");
    } else if (action === "forget" || action === "delete") {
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

function directorName(target) {
  if (!target) return "";
  return [target.provider === "gemini" ? "Google Gemini" : target.base_url, target.model].filter(Boolean).join(" · ");
}

function automaticRemaining(job) {
  if (!job.segments?.length || job.review || job.retake_only || job.repair_existing ||
      job.stop_after_segment || job.pause_after_retake) return 0;
  return job.segments.length - job.segment_index - 1;
}

function directorReminder(job) {
  if (!job.auto_direct || !automaticRemaining(job)) return "";
  const target = directorName(job.director_target) || "原模型";
  return `\nAI 导演会按原设置向 ${target} 发送结尾画面和分镜，可能额外计费。`;
}

function appendLocate(actions, job, disconnected) {
  const uncertain = job.status === "error" && job.submission_uncertain && job.submission_id;
  const download = job.status === "error" && job.remote_output && (!job.segments?.length || job.retry_stage === "download");
  const pausedLookup = job.status === "paused" && (job.remote_output || job.segments?.some((s) => s.prompt_id) || job.mode);
  if (job.cancel_requested || !(disconnected || uncertain || download || pausedLookup)) return;
  const button = document.createElement("button");
  button.className = "btn btn-sm btn-secondary";
  button.textContent = "查找原任务";
  button.title = "换隧道或换新实例后先在顶部连接新地址。会依次查找远端队列、历史和 MyDrive/h3-colab/outputs 成品备份，不重复消耗 GPU。";
  button.onclick = () => {
    if ($("workerToken").value) {
      toast("请先点击连接检测，验证新地址的口令。", "err");
      return;
    }
    const url = $("colabUrlInput").value.trim() || job.colab_url;
    const remaining = automaticRemaining(job);
    const notice = (remaining ? `\n本段下载成功后将自动生成剩余 ${remaining} 段，继续消耗 GPU 算力。` + directorReminder(job) : "") +
      (globalThis.studioAutoActions?.reminder(job) || "");
    if (confirm(`在以下地址按编号查找原任务或 Drive 备份？不会重复提交当前任务。\n${url}${notice}`)) {
      return changeJob(job, button, "locate", { colab_url: url });
    }
  };
  actions.appendChild(button);
}

function appendCheckpoint(actions, job, disconnected) {
  if (job.status === "done" || job.cancel_requested) return;
  const segmented = !!job.segments?.length;
  const activeSegmented = segmented && ["queued", "running", "downloading", "checking_actions", "directing"].includes(job.status) && !disconnected;
  const canPauseNow = ["error", "cancelled", "review", "preparing"].includes(job.status) || disconnected;
  if (activeSegmented) {
    const btn = document.createElement("button");
    btn.className = "btn btn-sm btn-ghost";
    btn.textContent = job.pause_after_segment ? "已安排本段后暂停" : "存节点 · 本段后暂停";
    btn.disabled = !!job.pause_after_segment;
    btn.title = "保存当前任务节点，本段完成后自动暂停，方便换算力端继续";
    btn.onclick = () => changeJob(job, btn, "pause");
    actions.appendChild(btn);
  } else if (canPauseNow && job.status !== "paused") {
    const btn = document.createElement("button");
    btn.className = "btn btn-sm btn-secondary";
    btn.textContent = "保存节点并暂停";
    btn.title = "保存任务检查点到本地并暂停同步，避免断开后从头开始";
    btn.onclick = () => changeJob(job, btn, "pause");
    actions.appendChild(btn);
  }
}

function appendRetry(actions, job, disconnected) {
  const segmented = !!job.segments?.length;
  const paused = job.status === "paused";
  const failed = ["error", "cancelled", "paused"].includes(job.status);
  const singleMigratable = !segmented && ["text", "ref", "frames", "image"].includes(job.mode) && (failed || disconnected);
  if (!failed && !(segmented && disconnected) && !singleMigratable) return;
  const stage = segmented
    ? (disconnected ? "generate" : (job.retry_stage || (paused ? "generate" : null)))
    : (job.remote_output ? "download" : (singleMigratable ? "generate" : null));
  if (!stage || stage === "review") return;

  if (stage === "download" || stage === "join") {
    const button = document.createElement("button");
    button.className = "btn btn-sm btn-secondary";
    const remaining = stage === "download" ? automaticRemaining(job) : 0;
    button.textContent = stage === "join" ? "重试拼接" : (!segmented && job.extend ? "重试下载与拼接" : "重试下载");
    const notice = (remaining ? `下载成功后将自动生成后续 ${remaining} 段，继续消耗 GPU 算力。` + directorReminder(job) : "") +
      (stage === "download" && globalThis.studioAutoActions?.reminder(job) || "");
    button.title = notice || "重新处理已有成品，无需重新生成本段";
    button.onclick = () => {
      if (notice && !confirm(notice + "确定继续吗？")) return;
      return changeJob(job, button, "retry");
    };
    actions.appendChild(button);
  }
  const regenerate = (segmented && stage === "download") || (!segmented && stage === "download" && singleMigratable);
  if (stage !== "generate" && !regenerate) return;
  const sameWorker = segmented && regenerate && job.invalid_video;
  const migrate = disconnected || (regenerate && !sameWorker);
  const button = document.createElement("button");
  button.className = "btn btn-sm btn-secondary";
  const input = document.createElement("input");
  input.type = "text";
  input.autocomplete = "off";
  input.className = "retry-url";
  const currentUrl = $("colabUrlInput")?.value.trim() || "";
  if (currentUrl && currentUrl.replace(/\/+$/, "") !== (job.colab_url || "").replace(/\/+$/, "")) {
    input.value = currentUrl;
  }
  input.placeholder = migrate ? "填写新 Colab 地址以继续生成" : "新 Colab 地址（留空沿用原地址）";
  input.ariaLabel = input.placeholder;
  actions.appendChild(input);
  button.textContent = !segmented
    ? (paused ? "换地址续跑" : "换地址重新生成")
    : sameWorker ? "重新生成本段" : regenerate ? "换地址重新生成本段" : migrate ? "换地址继续生成" : paused ? "从节点继续生成" : "继续生成";
  button.onclick = () => {
    const url = input.value.trim();
    const normalized = (value) => value.replace(/^https:\/\//i, "").replace(/\/+$/, "");
    if (migrate && (!url || normalized(url) === normalized(job.colab_url || ""))) {
      toast("请填写与原任务不同的新 Colab 地址。", "err");
      input.focus();
      return;
    }
    const warning = sameWorker ? "当前段成品未通过检查。建议先重试下载，确认仍不完整再重新生成。\n"
      : regenerate ? (segmented ? "切换地址会重新生成当前段。如果原地址或 Drive 备份仍可用，可先重试下载或查找原任务。\n"
        : "切换地址会重新生成该任务。如果原地址或 Drive 备份仍可用，可先重试下载或查找原任务。\n")
      : disconnected ? "原任务可能仍在运行。切换地址会重新生成当前段。\n"
      : job.submission_uncertain ? "无法确认上次是否已提交，重试可能导致重复生成。\n" : "";
    const operation = !segmented ? "在新算力端重新生成该任务"
      : job.retake_only || job.repair_existing ? `只重拍第 ${job.segment_index + 1} 段`
      : `从第 ${job.segment_index + 1} 段继续`;
    const guide = job.match_next ? "将上传下一段的首帧作为结尾参考。" : "";
    const checks = globalThis.studioAutoActions?.reminder(job) || "";
    const targetUrl = url || job.colab_url;
    if (!confirm(`${warning}${operation}将消耗 GPU 算力。${guide}${directorReminder(job)}${checks}\n确定使用以下地址吗？\n${targetUrl}`)) return;
    return changeJob(job, button, "retry", url || sameWorker || !segmented ? { colab_url: targetUrl } : {});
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
  const previous = JSON.stringify([castIds(), state.castRoles]);
  const description = $("promptInput").value;
  button.disabled = true;
  try {
    const asset = await importOutput(job, true);
    if (state.projectId !== project || state.mode !== mode || previous !== JSON.stringify([castIds(), state.castRoles]) || description !== $("promptInput").value) {
      toast("已加入素材库，当前编辑内容已保留。可在参考视频中点击「设为人物」。");
      return;
    }
    if (state.characterId && !castIds().includes(asset.id) && globalThis.studioCast) studioCast.open(asset.id);
    else selectCharacter(asset);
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

function loraVariant(job) {
  return ({base: "仅底模", primary: "仅第一项 LoRA", stack: "两项叠加"})[job?.lora_variant] || "";
}

function renderBatch() {
  if (!comparison) return;
  let jobs = state.jobs.filter((j) => j.batch_id === comparison.id);
  if (globalThis.studioHistory && jobs.length < comparison.count) {
    const owner = comparison, rev = studioHistory.info()?.revision;
    if (!owner.loading && (!owner.members || owner.revision !== rev)) {
      owner.loading = true;
      studioHistory.details({batch: owner.id}).then(items => {
        if (owner !== comparison) return;
        owner.members = items;
        owner.revision = rev;
        owner.loading = false;
        renderBatch();
      }).catch(e => { owner.loading = false; toast(e.message, "err"); });
    }
    if (owner.members) jobs = [...owner.members.filter(i => !jobs.some(j => j.id === i.id)), ...jobs];
  }
  const list = $("batchCandidates");
  const total = comparison.count;
  const finished = jobs.filter((j) => j.status === "done" && j.local_file).length;
  const label = jobs.some(loraVariant) ? "同种子对照 LoRA" : "对比候选图片";
  $("batchTitle").textContent = `${label} · 已完成 ${finished}/${total}`;
  for (let i = 1; i <= total; i++) {
    const job = jobs.find((j) => j.batch_index === i);
    const card = list.children[i - 1] || document.createElement("div");
    const key = JSON.stringify([job?.id, job?.status, job?.local_file, job?.sync_error, job?.sync_notice]);
    if (card.dataset.renderKey === key) continue;
    card.dataset.renderKey = key;
    card.className = "candidate";
    const url = job?.status === "done" && job.local_file ? `/media/outputs/${encodeURIComponent(job.local_file)}` : "";
    const message = !job ? "暂无任务记录" : job.sync_error ? "等待恢复连接" : job.sync_notice ? "进度延迟"
      : { unconfirmed: "待确认，请查找原任务", queued: "排队中", running: "生成中", downloading: "下载中", cancelled: "已取消", error: "生成失败，请查看任务卡" }[job.status] || "准备中";
    const variant = loraVariant(job);
    const settings = variant ? [job.checkpoint, job.lora_name && `${job.lora_name} × ${job.lora_strength}`,
      job.style_lora_name && `${job.style_lora_name} × ${job.style_lora_strength}`].filter(Boolean) : [];
    card.innerHTML = `
      ${url ? `<a href="${url}" target="_blank" rel="noopener"><img alt="候选图 ${i}，打开原图" src="${url}" /></a>`
        : `<div class="candidate-state">${message}</div>`}
      ${variant ? `<div class="candidate-settings"><strong>${escapeHtml(variant)}</strong><br>${settings.map(escapeHtml).join("<br>")}</div>` : ""}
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

function showJobPrompts(job, sd, imageModel) {
  const segments = job.segments || [];
  $("promptJobId").textContent = `本地任务 ID · ${job.id}`;
  const params = sd ? [
    `${imageModel.label} · ${job.checkpoint || imageModel.checkpoint}`,
    `${job.width}×${job.height} · ${job.steps} 步 · CFG ${job.cfg} · 种子 ${job.seed}` +
      (job.task === "I2I" ? ` · 降噪 ${job.denoise}` : ""),
    job.sampler && job.scheduler ? `采样器 ${job.sampler} · 调度器 ${job.scheduler}` : "",
    job.lora_name ? `LoRA · ${job.lora_name} × ${job.lora_strength}` : "",
    job.style_lora_name ? `风格 LoRA · ${job.style_lora_name} × ${job.style_lora_strength}` : "",
    `负面提示词 · ${job.negative_prompt || "未填写"}`,
  ] : [
    job.sound_mode && `声音 · ${SOUND_LABELS[job.sound_mode]}`,
    job.action_logic === true && "动作与物体 · 自动",
    job.action_logic === false && "动作与物体 · 已关闭",
    job.action_notes && `全片动作要求 · ${job.action_notes}`,
    job.long_take && "连续长镜头",
    job.continuity_notes && `连续性要求 · ${job.continuity_notes}`,
    job.auto_direct && `AI 导演 · ${directorName(job.director_target) || "自动衔接"}`,
    globalThis.studioAutoActions?.summary(job.action_review),
  ];
  $("promptJobParams").textContent = params.filter(Boolean).join("\n");
  $("promptJobParams").classList.toggle("hidden", !$("promptJobParams").textContent);
  const compare = $("comparePrompts");
  const changed = s => (s.action_base || s.original_prompt) && (s.action_base || s.original_prompt) !== s.prompt;
  compare.classList.toggle("hidden", !segments.some(changed));
  function render(both) {
    compare.textContent = both ? "只看当前分镜" : "对照调整前后";
    compare.onclick = () => render(!both);
    $("promptModalBody").textContent = segments.length ? segments.map((s, i) => {
      const text = both && changed(s) ? `原稿\n${s.original_prompt || s.action_base}\n\n当前分镜\n${s.prompt}` : s.prompt;
      const notes = globalThis.studioAutoActions?.details(s);
      return `第 ${i + 1} 段 · ${Number(s.seconds).toFixed(2)} 秒 · seed ${s.seed}\n${text}` +
        (notes ? "\n\n" + notes : "") +
        (s.action_cue ? "\n\n拍摄时附加的动作提示\n" + s.action_cue : "");
    }).join("\n\n") : job.final_prompt || job.prompt || "";
  }
  render(false);
  $("promptModal").classList.remove("hidden");
}

function syncTiming(job) {
  const time = stamp => new Date(stamp * 1000).toLocaleTimeString("zh-CN", {hour12:false});
  const retry = job.retry_after ? `预计 ${time(job.retry_after)} 再试` : "等待下次同步";
  return job.sync_since ? `从 ${time(job.sync_since)} 起连续 ${job.sync_failures} 次未同步 · ${retry}` : "";
}

function renderJobs() {
  globalThis.studioUI?.connection(state.colabInfo);
  globalThis.studioFlow?.refresh();
  globalThis.studioEditQueue?.render();
  renderBatch();
  const list = $("jobList");
  const visibleJobs = globalThis.studioProjects?.visibleJobs() || state.jobs;
  const history = globalThis.studioHistory?.info();
  $("jobsCount").textContent = `${history?.total ?? visibleJobs.length} 条记录`;
  if (!visibleJobs.length) {
    if (history && ($("historyKind").value !== "all" || $("historySearch").value.trim())) {
      list.innerHTML = '<div class="jobs-empty">没有符合条件的任务。可重置筛选或切换项目。</div>';
      return;
    }
    list.innerHTML = `<div class="jobs-empty">
      <div class="film-art" aria-hidden="true"><i></i><b></b></div>
      <strong>还没有生成任务</strong>
      <span>提交后，在这里查看进度、<br>预览和下载成品。</span></div>`;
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
      job.status, job.local_file, job.clip_file, job.error, job.sync_error, job.sync_notice, !!job.sync_since,
      job.sync_error || job.sync_notice ? null : job.progress,
      job.summary && job.prompt, job.project_name, job.worker_seconds, job.sound_mode, job.audio_report,
      job.cancel_requested, !!job.remote_output, job.segment_index, segments.map((s) => [s.file, s.continuity?.warning, s.continuity?.available]),
      job.retry_stage, job.submission_uncertain, job.invalid_video, job.colab_url, job.stop_after_segment, job.pause_after_segment, job.checkpoint_saved_at, job.review_revision,
      job.review_reason, job.review_message, job.auto_direct, job.action_review, job.long_take, job.pause_after_retake,
    ]);
    if (old?.dataset.renderKey === key) {
      // Preserve the recovery address and focus when only the retry time changes.
      if (job.sync_since) old.querySelector(".sync-timing").textContent = syncTiming(job);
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
    const isRestored = job.mode === "restored" || !!job.restored_title || !!job.edit_title;
    const description = isEnhance && job.enhancement
      ? [job.enhancement.source_name, job.enhancement.audio_name].filter(Boolean).join(" · ")
      : job.edit_title || job.restored_title || job.prompt || job.final_prompt || segments[0]?.prompt;
    const imageModel = isImg ? IMAGE_ENGINES[job.engine || "h3_image"] : null;
    const sd = !!imageModel?.checkpoint;
    const statusMap = {
      preparing: [job.retake_only ? "准备重拍" : "准备下一段", "warn"],
      directing: ["AI 导演衔接中", "warn"],
      checking_actions: ["AI 检查动作中", "warn"],
      submitting: ["提交中", "warn"],
      unconfirmed: ["待确认", "warn"],
      queued: ["排队中", "warn"],
      running: [isTraining ? "训练中" : isEnhance ? "增强中" : "生成中", "warn"],
      downloading: ["下载中", "warn"],
      joining: ["拼接中", "warn"],
      review: [{warning: "异常待审核", unchecked: "检测未完成", retake: "重拍待审核", first_segment: "首段待确认",
        director_error: "AI 导演已暂停", action_conflict: "动作待核对", action_review:"动作待核对"}[job.review_reason] || "待审核", "warn"],
      done: ["已完成", "ok"],
      paused: ["已存节点", "warn"],
      cancelled: ["已取消", ""],
      error: ["失败", ""],
    };
    const [stLabel, stCls] = statusMap[job.submission_uncertain ? "unconfirmed" : job.status] || [job.status, ""];
    const taskLabel = ({text: "文字视频", frames: "首尾帧", ref: "参考视频", image: "图片", training: "训练", enhance: "视频增强"})[job.mode];
    const warnings = segments.map((s, i) => {
      const message = globalThis.studioContinuity?.check(s, i, job) ?? s.continuity?.warning;
      return message ? `<div class="param-warn">第 ${i + 1} 段 · ${escapeHtml(message)}</div>` : "";
    }).join("");
    const metaBadges = [
      job.trial_for ? '<span class="badge ok">4 秒试拍</span>' : "",
      `<span class="badge ${stCls}">${escapeHtml(job.sync_notice ? "进度延迟" : job.sync_error && job.status !== "unconfirmed" ? "同步中断" : stLabel)}</span>`,
      `<span class="badge">${escapeHtml(taskLabel || job.task || job.mode)}</span>`,
      job.character_id ? `<span class="badge ok">${escapeHtml(job.character_name || "人物参考")}${job.lead_count > 1 ? " · " + Number(job.lead_count) + " 位主角" : ""}</span>` : "",
      job.video_batch_id ? `<span class="badge">视频 ${job.video_index}/${job.video_count}</span>` : "",
      job.project_name ? `<span class="badge">${escapeHtml(job.project_name)}</span>` : "",
      job.worker_seconds != null ? `<span class="badge">执行 ${fmtTime(job.worker_seconds)}</span>` : "",
      job.batch_id ? `<span class="badge">候选 ${job.batch_index}/${job.batch_count}</span>` : "",
      loraVariant(job) ? `<span class="badge">${escapeHtml(loraVariant(job))}</span>` : "",
      imageModel ? `<span class="badge">${imageModel.label}</span>` : "",
      isTraining ? `<span class="badge">${escapeHtml(IMAGE_ENGINES[job.engine]?.label)}</span>` : `<span class="badge">${job.width}×${job.height}</span>`,
      !isImg && job.seconds ? `<span class="badge">${job.seconds}s</span>` : "",
      job.edit_count || job.edit_recipe?.clips?.length ? `<span class="badge">${job.edit_count || job.edit_recipe.clips.length} 段</span>` : "",
      segments.length && !job.single_take ? `<span class="badge">已保存 ${segments.filter((s) => s.file).length}/${segments.length} 段</span>` : "",
      job.sound_mode && SOUND_LABELS[job.sound_mode] ? `<span class="badge">${escapeHtml(SOUND_LABELS[job.sound_mode])}</span>` : "",
      job.long_take ? '<span class="badge">连续长镜头</span>' : "",
      job.cloud_autonomous ? '<span class="badge">云端独立续跑</span>' : "",
      job.review_first ? '<span class="badge">首段确认</span>' : "",
      job.review_on_unchecked ? '<span class="badge">异常或检测未完成时暂停</span>' : job.review_on_warning ? '<span class="badge">异常时暂停</span>' : "",
      job.auto_direct && job.status !== "directing" && job.review_reason !== "director_error" ? '<span class="badge">AI 导演</span>' : "",
      job.action_review ? `<span class="badge" data-check-summary>${escapeHtml(globalThis.studioAutoActions?.summary(job.action_review) || "")}</span>` : "",
      job.extend ? `<span class="badge ok">🧵 延伸</span>` : "",
    ].filter(Boolean).join("");

    let bodyHtml = "";
    const remoteActive = ["queued", "running"].includes(job.status);
    const localActive = ["preparing", "submitting", "downloading", "joining", "review", "directing", "checking_actions"].includes(job.status);
    const disconnected = (remoteActive && !!job.sync_error) || job.status === "unconfirmed";
    if (job.status === "unconfirmed") {
      bodyHtml = '<div class="param-warn">提交回执丢失，正在核对原队列和历史。请勿重复提交。更换隧道后请先在顶部连接，再点「查找原任务」。</div>';
    } else if (job.sync_notice) {
      bodyHtml = `<div class="sync-delay">上次状态 · ${escapeHtml(stLabel)}。正在重试，暂时无需操作。<br>${escapeHtml(job.sync_notice)}</div>`;
    } else if (disconnected) {
      bodyHtml = `<div class="param-warn">上次状态 · ${escapeHtml(stLabel)}。仍在重试，请勿重复提交。<br>${escapeHtml(job.sync_error)}</div>`;
    } else if (remoteActive || localActive) {
      const prog = job.progress || { label: stLabel, percent: 5, eta: null };
      const percent = Math.max(0, Math.min(100, Number(prog.percent) || 0));
      bodyHtml = `
        <div class="progress-wrap">
          <div class="progress-track"><div class="progress-fill" style="width:${percent}%"></div></div>
          <div class="progress-meta">
            <span>${escapeHtml(prog.label || stLabel)}</span>
            <span>${percent}%${prog.eta == null ? "" : " · 预计剩余 " + fmtTime(prog.eta)}</span>
          </div>
        </div>
      `;
    } else if (job.status === "paused") {
      const doneSegs = segments.filter((s) => s.file).length;
      const detail = segments.length
        ? `已保存检查点（本地已保留 ${doneSegs}/${segments.length} 段）。连接任意新 Colab 后点「从节点继续生成」或「查找原任务 / Drive备份」。`
        : "已保存任务节点。连接任意新 Colab 后可先查找 Drive 备份，或点击「换地址续跑」。";
      bodyHtml = `<div class="sync-delay">${detail}</div>`;
    } else if (job.status === "error") {
      bodyHtml = `<div class="job-error">${escapeHtml(job.error || "执行失败")}</div>`;
    } else if (!isTraining && job.status === "done" && job.local_file) {
      const url = `/media/outputs/${encodeURIComponent(job.local_file)}`;
      bodyHtml = isImg
        ? `<a href="${url}" target="_blank"><img class="job-media" src="${url}" loading="lazy" /></a>`
        : `<video class="job-media" src="${url}" controls playsinline preload="none"></video>`;
    }

    card.innerHTML = `
      <div class="job-top">
        <div class="job-badges">${metaBadges}</div>
        ${isEnhance || isRestored || job.seed == null ? "" : `<span class="muted">seed ${job.seed}</span>`}
      </div>
      ${sd ? `<div class="job-model">${escapeHtml(job.checkpoint || imageModel.checkpoint)}</div>` : ""}
      ${isEnhance ? `<div class="job-model">${escapeHtml(globalThis.studioEnhance?.summary(job.enhancement))}</div>` : ""}
      <div class="job-prompt" title="${escapeHtml(description)}">${escapeHtml(description)}</div>
      ${bodyHtml}
      ${job.status === "unconfirmed" && job.sync_since ? `<div class="param-warn">${escapeHtml(job.sync_error)}</div>` : ""}
      ${job.sync_since ? `<div class="sync-timing muted">${escapeHtml(syncTiming(job))}</div>` : ""}
      ${job.status === "review" && job.review_message ? `<div class="param-warn">${escapeHtml(job.review_message)}</div>` : ""}
      ${warnings}
      ${soundCheck(job)}
      ${job.single_take && job.status === "done" ? "" : segmentDownloads(segments)}
      <div class="job-actions"></div>
    `;

    const actions = card.querySelector(".job-actions");
    if (job.action_review) globalThis.studioActionReport?.bind(job, card);
    if (job.trial_for && job.status === "done") {
      const back = document.createElement("button");
      back.className = "btn btn-sm btn-secondary";
      back.textContent = "返回创作台";
      back.onclick = () => {
        studioUI.pane("composer");
        $("btnGenerate").focus();
        toast("试拍已结束。请核对当前分镜，正式拍摄需要单独提交。");
      };
      actions.appendChild(back);
    }
    if (remoteActive || ["preparing", "review", "directing", "checking_actions"].includes(job.status)) {
      const aiBusy = ["directing", "checking_actions"].includes(job.status);
      const btnCancel = document.createElement("button");
      btnCancel.className = "btn btn-sm btn-ghost";
      btnCancel.textContent = job.cancel_requested ? "等待中止确认" : aiBusy
        ? "停止后续" : job.status === "queued" ? "取消排队" : "中止任务";
      btnCancel.disabled = !!job.cancel_requested;
      btnCancel.onclick = () => {
        if (aiBusy && !confirm("停止后续生成？已下载的片段会保留，正在进行的 AI 调用可能已经计费。")) return;
        return changeJob(job, btnCancel, "cancel");
      };
      actions.appendChild(btnCancel);
    }

    globalThis.studioReview?.addActions(job, actions);
    globalThis.studioRepairExisting?.addButton(job, actions);
    globalThis.studioActionReview?.addButton(job, actions);
    globalThis.studioEnhance?.addActions(job, actions);
    if (isTraining) globalThis.studioTraining?.addActions(job, actions);
    else globalThis.studioPost?.addActions(job, actions);
    globalThis.studioEditing?.addActions(job, actions);
    appendCheckpoint(actions, job, disconnected);
    appendLocate(actions, job, disconnected);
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
      reuse.title = "载入原人物组、项目角色设定和最新档案";
      reuse.onclick = async () => {
        const key = () => JSON.stringify([state.projectId, state.mode, castIds(), state.castRoles]);
        const before = key();
        try {
          const [full] = job.summary && job.lead_count ? await studioHistory.details({ids:[job.id]}) : [job];
          if (!full || before !== key()) return toast("当前选角有变化，请重新载入。", "err");
          const asset = state.assets.find((a) => a.id === full.character_id);
          if (asset) selectCharacter(asset, full.co_star_ids || [], full.cast_roles || null);
          else toast("找不到该人物图。请检查素材库或从原生图任务重新选择。", "err");
        } catch (e) { toast(e.message, "err"); }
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
    btnPrompt.onclick = () => job.summary ? studioHistory.open(job, btnPrompt, full => showJobPrompts(full, sd, imageModel))
      : showJobPrompts(job, sd, imageModel);
    if (!isTraining && !isEnhance && !isRestored) actions.appendChild(btnPrompt);

    if (disconnected || (!remoteActive && !localActive)) {
      const btnDel = document.createElement("button");
      btnDel.className = "btn btn-sm btn-ghost";
      btnDel.textContent = disconnected ? "仅移除本地记录" : "删除";
      btnDel.onclick = async () => {
        const files = [job.local_file, job.clip_file].filter(Boolean);
        const message = disconnected
          ? "仅移除此任务的本地记录？远端任务可能仍在运行，移除后将停止跟踪和自动下载。"
          : segments.length
            ? "永久删除任务记录、本地成片和未被其他版本使用的分段？其他版本仍使用的分段会保留。此操作无法撤销。"
          : files.length
            ? `永久删除任务记录及以下本地成品？此操作无法撤销。\n${files.join("\n")}`
            : "删除这条任务记录？此操作无法撤销。";
        const confirmed = !disconnected && job.local_file && !["image", "training"].includes(job.mode)
          ? await confirmVideoRemoval(btnDel, "job", job.id, message + "\n这条任务的后期草稿也会被删除。")
          : confirm(message);
        if (confirmed) return changeJob(job, btnDel, disconnected ? "forget" : "delete");
      };
      actions.appendChild(btnDel);
    }

    list.insertBefore(card, list.children[index] || null);
  }
}

let jobsLoading = false;
let jobsReloadPending = false;
let jobsEtag = null;

async function loadJobs(poll = false) {
  if (globalThis.studioHistory) return studioHistory.load(poll);
  if (poll && document.hidden) return;
  if (jobsLoading) {
    if (!poll) jobsReloadPending = true;
    return;
  }
  jobsLoading = true;
  try {
    const tag = poll && jobsEtag;
    const response = await fetch("/api/jobs", {
      cache: "no-store", headers: tag ? { "If-None-Match": tag } : {},
    });
    if (tag && response.status === 304) return;
    const data = await response.json().catch(() => null);
    if (!response.ok || !data || data.ok === false) throw new Error(data?.error || `HTTP ${response.status}`);
    globalThis.studioTraining?.syncCompleted(state.jobs, data.jobs || []);
    state.jobs = data.jobs || [];
    renderJobs();
    globalThis.studioEditing?.refreshRetakes?.();
    jobsEtag = response.headers?.get("ETag") || null;
  } catch (e) {
    jobsEtag = null; // Force a full response to clear the error state on the next successful poll.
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
  $("autoTunnelSync").checked = state.config.auto_tunnel_sync !== false;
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
  $("setVisionProvider").value = rw.vision_provider || "same";
  $("setVisionModel").value = rw.vision_model || "";
  $("visionTestMsg").textContent = "";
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

  globalThis.studioUI?.settings();
  $("settingsModal").classList.remove("hidden");
}

async function saveSettings() {
  const payload = {
    auto_free_on_switch: !!$("autoFree").checked,
    rewriter: {
      provider: $("setProvider").value,
      vision_provider: $("setVisionProvider").value || "same",
      vision_model: $("setVisionModel").value.trim(),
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

function testConfig(provider, vision) {
  if (vision) provider = $("setVisionProvider").value === "same" ? $("setProvider").value : $("setVisionProvider").value;
  const conf = provider === "gemini"
    ? {api_key: state.clearGeminiKey ? "__CLEAR__" : $("setGeminiKey").value, model: $("setGeminiModel").value.trim()}
    : {base_url: $("setOpenaiBase").value.trim(),
      api_key: state.clearOpenaiKey ? "__CLEAR__" : $("setOpenaiKey").value, model: $("setOpenaiModel").value.trim()};
  if (vision && $("setVisionProvider").value !== "same") conf.model = $("setVisionModel").value.trim() || conf.model;
  return {provider, conf};
}

async function testLlm(provider, vision = false) {
  const msgEl = vision ? $("visionTestMsg") : provider === "gemini" ? $("geminiTestMsg") : $("openaiTestMsg");
  const button = vision ? $("btnTestVision") : provider === "gemini" ? $("btnTestGemini") : $("btnTestOpenai");
  if (button.disabled) return;
  const request = testConfig(provider, vision);
  const {conf} = request;
  if (!conf.model) return toast("请先填写需要测试的模型名称。", "err");
  const to = [request.provider === "gemini" ? "Google Gemini" : conf.base_url, conf.model].join(" · ");
  if (!confirm("将向 " + to + (vision ? " 发送本机生成的测试色条" : " 发送一条短消息并获取模型列表") +
      "，可能产生费用。确认测试吗？")) return;
  button.disabled = true;
  msgEl.className = "test-msg";
  msgEl.textContent = "测试连接中...";
  try {
    const res = await api("/api/rewriter/test", {method:"POST", body:JSON.stringify({...request, vision, consent:true})});
    if (JSON.stringify(request) !== JSON.stringify(testConfig(provider, vision))) {
      msgEl.textContent = "设置已变化，请重新测试。";
      return;
    }
    msgEl.className = "test-msg ok";
    if (vision) {
      msgEl.textContent = `✓ ${conf.model} 识别了测试色条（${res.ms} ms）。实际分镜仍需核对。`;
      return;
    }
    msgEl.textContent = `✓ 文字请求通过（${res.ms} ms），获取到 ${res.models.length} 个模型。看图能力请单独测试。`;
    const dl = $(provider === "gemini" ? "geminiModelsList" : "openaiModelsList");
    dl.innerHTML = res.models.map((m) => `<option value="${escapeHtml(m)}"></option>`).join("");
  } catch (e) {
    msgEl.className = "test-msg err";
    msgEl.textContent = `✗ ${e.message}`;
  } finally {
    button.disabled = false;
  }
}

// ------------------------------------------------------------------ Wiring

function init() {
  globalThis.studioHistory?.init();
  globalThis.studioUI?.init();
  globalThis.studioFlow?.init();
  globalThis.studioWriter?.init();
  globalThis.studioActions?.init();
  globalThis.studioAutoActions?.init();
  globalThis.studioReview?.init();
  globalThis.studioPost?.init();
  globalThis.studioEditing?.init();
  globalThis.studioEditQueue?.init();
  globalThis.studioEnhance?.init();
  globalThis.studioReferences?.init();
  globalThis.studioCast?.init();
  globalThis.studioPresets?.init();
  globalThis.studioTraining?.init();
  globalThis.studioPortraits?.init();
  $("forgetToken").addEventListener("click", async () => {
    const url = $("colabUrlInput").value.trim();
    if (!url || !confirm("清除当前地址已保存的口令？使用它的任务可能暂时无法同步。")) return;
    stopColabProbe(true);
    globalThis.studioUI?.connection(state.colabInfo);
    try {
      const res = await api("/api/config", { method: "POST", body: JSON.stringify({colab_url:url, colab_token:"__CLEAR__"}) });
      state.config = res.config;
      onColabUrlChanged();
      toast("已清除该地址的口令。", "ok");
    } catch (e) { toast(e.message, "err"); }
  });
  $("btnCheckColab").addEventListener("click", () => checkColab(true));
  $("autoTunnelSync").addEventListener("change", async () => {
    const toggle = $("autoTunnelSync");
    toggle.disabled = true;
    try {
      const {config} = await api("/api/config", {
        method: "POST", body: JSON.stringify({auto_tunnel_sync:toggle.checked}),
      });
      state.config.auto_tunnel_sync = config.auto_tunnel_sync;
    } catch (e) {
      toggle.checked = !toggle.checked;
      toast(e.message, "err");
    } finally {
      toggle.disabled = false;
      refreshTunnelSync().catch(() => {});
    }
  });
  $("btnDiagnoseNet").addEventListener("click", () => runColabProbe("diagnose"));
  $("btnCancelColab").addEventListener("click", () => {
    const label = state.colabProbe?.kind === "diagnose" ? "网络诊断" : "连接检测";
    stopColabProbe(true);
    globalThis.studioUI?.connection(state.colabInfo);
    toast("已取消" + label + "，可以立即重试。");
  });
  $("workerToken").addEventListener("input", onColabCredentialsChanged);
  $("workerToken").addEventListener("keydown", e => { if (e.key === "Enter") checkColab(true); });
  $("colabUrlInput").addEventListener("input", onColabUrlChanged);
  $("colabUrlInput").addEventListener("keydown", (e) => { if (e.key === "Enter") checkColab(true); });
  $("btnRecoverAll")?.addEventListener("click", async () => {
    if ($("workerToken").value) {
      toast("请先点击「连接检测」保存并验证新地址的口令。", "err");
      return;
    }
    const url = $("colabUrlInput").value.trim();
    if (!url) {
      toast("请先填写已连接的 Colab 地址。", "err");
      return;
    }
    const btn = $("btnRecoverAll");
    btn.disabled = true;
    try {
      const scan = await api("/api/jobs/recover-all", {
        method: "POST",
        body: JSON.stringify({ colab_url: url, mode: "locate" }),
      });
      const rec = scan.recovered || [];
      const driveCount = rec.filter((r) => r.source === "drive").length;
      const pending = scan.needs_migrate || [];
      if (rec.length) {
        toast(`已无损找回 ${rec.length} 个任务（其中 ${driveCount} 个来自 Drive 成品备份）。`, "ok");
      }
      if (!pending.length) {
        if (!rec.length) toast("当前没有需要恢复的断线或暂停任务。");
        await loadJobs();
        return;
      }
      const lines = pending.slice(0, 6).map((item) => item.segmented
        ? `• ${item.id}（已保留 ${item.done_segments}/${item.total_segments} 段，将从第 ${item.next_segment} 段续跑）`
        : `• ${item.id}（单次任务，将在新地址重跑）`);
      if (pending.length > 6) lines.push(`… 共 ${pending.length} 个任务`);
      const prefix = rec.length ? `已先无损找回 ${rec.length} 个任务（含 ${driveCount} 个 Drive 备份）。\n\n` : "";
      if (confirm(`${prefix}其余 ${pending.length} 个任务未在队列或 Drive 中找到成品，是否按已保存节点批量迁移到当前算力端继续生成？\n\n${lines.join("\n")}\n\n目标地址：${url}`)) {
        const res = await api("/api/jobs/recover-all", {
          method: "POST",
          body: JSON.stringify({ colab_url: url, mode: "migrate" }),
        });
        toast(`已批量迁移续跑 ${(res.migrated || []).length} 个任务。`, "ok");
      }
      await loadJobs();
    } catch (e) {
      toast(e.message, "err");
    } finally {
      btn.disabled = false;
    }
  });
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
    if (imageEngine() === "h3_image") {
      const caps = state.colabInfo?.capabilities;
      $("imgEngineInput").value = caps?.sdxl === false && caps?.sd15 ? "sd15" : "sdxl";
    }
    setMode("image");
    $("promptInput").focus();
  });
  $("btnCharacterTag").addEventListener("click", () => insertAtCursor("@图片1"));
  $("btnEditCharacter").addEventListener("click", () => editProfile());
  $("btnCloseProfile").addEventListener("click", () => $("profileDialog").close());
  $("profileDialog").addEventListener("cancel", (ev) => { if ($("btnSaveProfile").disabled) ev.preventDefault(); });
  $("profileForm").addEventListener("submit", (ev) => { ev.preventDefault(); return updateProfile(); });
  $("btnDeleteProfile").addEventListener("click", () => updateProfile(true));
  $("btnCloseBatch").addEventListener("click", () => $("batchDialog").close());
  $("batchDialog").addEventListener("close", () => { comparison = null; $("batchCandidates").innerHTML = ""; });
  function removeCharacter() {
    setMode("ref", null);
  }
  $("btnRemoveCharacter").addEventListener("click", () => {
    if (state.coStarIds.length) setMode("ref", state.coStarIds[0], state.coStarIds.slice(1));
    else removeCharacter();
  });
  $("btnClearTray").addEventListener("click", () => {
    if (usingCharacter()) globalThis.studioPerformance?.restore();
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
  updateSoundHint();
  $("soundMode").addEventListener("change", () => {
    updateSoundHint();
    updateStoryboardWarning();
  });
  updateStoryStyleHint();
  $("storyStyle")?.addEventListener("change", () => {
    updateStoryStyleHint();
    updateStoryboardWarning();
  });
  for (const id of reviewModes) $(id).addEventListener("change", () => {
    setReviewMode($(id).checked ? id : "autoReviewInput");
    updateSegmentUI();
  });
  for (const id of ["autoDirectInput", "longTakeInput"]) $(id).addEventListener("change", () => updateSegmentUI());
  $("actionLogic").addEventListener("change", () => globalThis.studioUI?.refresh());
  $("continuityNotes").addEventListener("input", () => {
    globalThis.studioUI?.refresh();
    updateStoryboardWarning();
  });
  $("aspectInput").addEventListener("change", () => { state.videoAspectSelected = true; });
  $("imgEngineInput").addEventListener("change", updateImageUI);
  $("sdCountInput").addEventListener("change", updateImageCount);
  $("segmentedInput").addEventListener("change", () => {
    state.segmentPreference = $("segmentedInput").checked;
    updateSegmentUI();
  });
  $("promptInput").addEventListener("input", () => { syncPromptReferences(); updateStoryboardWarning(); });
  $("relinkPrompt").addEventListener("click", () => {
    if (confirm("将按当前素材顺序重新关联主描述。已核对其中的 @ 编号吗？")) {
      syncPromptReferences(true);
      updateStoryboardWarning();
    }
  });
  $("videoTakes").addEventListener("input", () => syncTakeReferences());
  $("relinkTakes").addEventListener("click", () => {
    if (confirm("将按当前素材顺序重新关联所有批量描述。已核对每行的 @ 编号吗？")) syncTakeReferences(true);
  });
  $("keepStoryboard").addEventListener("click", () => {
    const payload = collectRequestPayload();
    if (!payload.segmented || !state.storyboard || $("keepStoryboard").classList.contains("hidden")) return;
    if (!confirm("将保留每段文字，并应用当前描述、素材和连续镜头设置。请确认人物、图片和声音编号仍然正确。")) return;
    state.storyboard.source = rewriteSource(payload);
    updateStoryboardWarning();
    $("rewriteStatus").textContent = "已保留原分镜并应用当前设置，请检查每段内容。";
  });
  $("btnClearStoryboard").addEventListener("click", () => {
    setStoryboard(null);
    $("rewriteStatus").textContent = "已清除分镜，将根据上方描述生成。";
  });
  $("finalPromptInput").addEventListener("input", () => {
    state.rewriteSource = null;
    updateStoryboardWarning();
    updateWordCount();
  });
  $("btnClearFinalPrompt").addEventListener("click", () => {
    $("finalPromptInput").value = "";
    state.rewriteSource = null;
    updateStoryboardWarning();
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
  $("btnTestVision").addEventListener("click", () => testLlm(null, true));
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
    const body = $("promptModalBody");
    const text = body.textContent;
    try {
      await navigator.clipboard.writeText(text);
      toast("已复制到剪贴板", "ok");
    } catch {
      // Clipboard access may be absent on an HTTP LAN origin or declined by the user.
      if ($("promptModal").classList.contains("hidden") || body.textContent !== text) return;
      document.getSelection()?.selectAllChildren(body);
      toast("已选中全文，请手动复制。");
    }
  });

  syncSecondsUI($("secondsInput").value);
  updateEngineUI();
  updateWordCount();
  loadConfig().then(refreshTunnelSync).catch((e) => toast(e.message, "err"));
  setInterval(() => refreshTunnelSync().catch(() => {}), 5000);
  loadAssets().then(() => globalThis.studioProjects?.init()).catch((e) => toast(e.message, "err"));
  loadJobs();
  setInterval(() => loadJobs(true), 3000);
  document.addEventListener?.("visibilitychange", () => loadJobs(true));
}

init();
