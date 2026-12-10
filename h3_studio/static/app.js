/* H3 Colab Studio frontend controller */
const state = {
  config: null,
  assets: [],
  jobs: [],
  assetFilter: "all",
  mode: "ref", // ref | frames | text | image
  tray: [],    // [{id, extend:false, use_audio:true}]
  firstId: null,
  lastId: null,
  clearGeminiKey: false,
  clearOpenaiKey: false,
  colabInfo: null,
};

const $ = (id) => document.getElementById(id);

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

function renderColabStatus(info, errMsg = "") {
  const dot = $("connDot");
  const summary = $("gpuSummary");
  const badges = $("capBadges");
  badges.innerHTML = "";

  if (!info) {
    dot.className = errMsg ? "status-dot err" : "status-dot";
    summary.innerHTML = errMsg
      ? `<span style="color:#fca5a5">${escapeHtml(errMsg)}</span>`
      : '尚未连接 Colab 算力端 — 请先运行 <code>colab/H3_Colab_Worker.ipynb</code> 并将链接贴到上方。';
    return;
  }

  dot.className = "status-dot ok";
  summary.textContent = `已连接 Colab GPU：${info.gpu} · ${info.vram_total_gb} GiB VRAM（空闲 ${info.vram_free_gb} GiB）· 延迟 ${info.latency_ms}ms`;

  const caps = info.capabilities || {};
  const list = [
    ["H3 核心模型", caps.core_h3],
    ["SelfLift 增强", caps.enhanced],
    ["Motion Context 延伸", caps.motion_context],
    ["P-H3 生图/修图", caps.ph3_image],
  ];
  for (const [label, ok] of list) {
    const b = document.createElement("span");
    b.className = `badge ${ok ? "ok" : "warn"}`;
    b.textContent = `${ok ? "✓" : "○"} ${label}`;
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
  btn.disabled = true;
  btn.textContent = "检测中...";
  try {
    const info = await api("/api/colab/check", {
      method: "POST",
      body: JSON.stringify({ colab_url: url, save }),
    });
    state.colabInfo = info;
    renderColabStatus(info);
    toast(`已连接 ${info.gpu} (${info.vram_total_gb} GiB)`, "ok");
  } catch (e) {
    state.colabInfo = null;
    renderColabStatus(null, e.message);
    toast(e.message, "err");
  } finally {
    btn.disabled = false;
    btn.textContent = "连接检测";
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

async function uploadFiles(files) {
  for (const file of files) {
    try {
      const res = await fetch("/api/assets/upload", {
        method: "POST",
        headers: { "X-Filename": encodeURIComponent(file.name) },
        body: file,
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || "上传失败");
      toast(`已导入本地素材：${file.name}`, "ok");
    } catch (e) {
      toast(`${file.name}: ${e.message}`, "err");
    }
  }
  await loadAssets();
}

function renderAssets() {
  const list = $("assetList");
  const filtered = state.assets.filter((a) => state.assetFilter === "all" || a.kind === state.assetFilter);
  if (!filtered.length) {
    list.innerHTML = `<div class="empty-hint" style="grid-column:1/-1;text-align:center;padding:24px 8px;">暂无素材，点击上方按钮或直接拖拽文件导入。</div>`;
    return;
  }
  list.innerHTML = "";
  for (const a of filtered) {
    const card = document.createElement("div");
    card.className = "asset-card";
    card.title = "点击添加到当前创作槽";
    const thumbHtml = a.thumb
      ? `<img class="asset-thumb" src="/media/thumbs/${encodeURIComponent(a.thumb)}" loading="lazy" />`
      : `<div class="asset-audio-thumb">${a.kind === "audio" ? "🎵" : "🎬"}</div>`;
    const subInfo = [
      a.kind === "image" ? "图" : a.kind === "video" ? "视频" : "音频",
      a.width && a.height ? `${a.width}×${a.height}` : "",
      a.duration ? `${a.duration}s` : "",
    ].filter(Boolean).join(" · ");

    card.innerHTML = `
      ${thumbHtml}
      <button class="asset-del" title="删除素材">✕</button>
      <div class="asset-meta">
        <div class="asset-name">${escapeHtml(a.name)}</div>
        <div class="asset-info">${escapeHtml(subInfo)}</div>
      </div>
    `;
    card.querySelector(".asset-del").addEventListener("click", async (ev) => {
      ev.stopPropagation();
      await api(`/api/assets/${encodeURIComponent(a.id)}`, { method: "DELETE" });
      state.tray = state.tray.filter((t) => t.id !== a.id);
      if (state.firstId === a.id) state.firstId = null;
      if (state.lastId === a.id) state.lastId = null;
      await loadAssets();
    });
    card.addEventListener("click", () => onAssetClick(a));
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
    toast("P-H3 生图/修图模式仅支持图片参考（最多 8 张）", "err");
    return;
  }
  if (state.tray.some((t) => t.id === asset.id)) {
    toast("该素材已在当前引用槽中", "");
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
}

function renderTray() {
  const box = $("trayItems");
  const map = Object.fromEntries(state.assets.map((a) => [a.id, a]));
  const items = state.tray.map((t) => ({ ...t, asset: map[t.id] })).filter((x) => x.asset);
  const visible = state.mode === "image" ? items.filter((x) => x.asset.kind === "image") : items;

  if (!visible.length) {
    box.innerHTML =
      state.mode === "image"
        ? '<div class="empty-hint">留空为文生图 (T2I)；从左侧添加图片可修图/融合（第 1 张为待编辑主图，最多 8 张）。</div>'
        : '<div class="empty-hint">暂未选择素材。Ref2VA 支持最多 9 图 / 3 视频 / 3 音频；勾选视频「延伸」可无缝续写原片。</div>';
    return;
  }

  box.innerHTML = "";
  const counters = { image: 0, video: 0, audio: 0 };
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
      ${isExt ? '<span class="badge ok">🧵 延伸原片</span>' : `<button class="tag-btn" title="插入到提示词">${tagLabel}</button>`}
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

function setMode(mode) {
  state.mode = mode;
  document.querySelectorAll("#modeTabs .tab").forEach((t) => t.classList.toggle("active", t.dataset.mode === mode));

  $("trayBox").classList.toggle("hidden", mode === "frames" || mode === "text");
  $("framesBox").classList.toggle("hidden", mode !== "frames");
  $("videoParams").classList.toggle("hidden", mode === "image");
  $("imageParams").classList.toggle("hidden", mode !== "image");

  if (mode === "image") {
    $("trayTitle").textContent = "参考图（留空=文生图；第 1 张=待编辑主图，最多 8 张）";
    $("btnGenerate").textContent = "🎨 提交到 Colab P-H3-Image 生成图片";
  } else {
    $("trayTitle").textContent = "当前引用素材（点击左侧素材加入；点击标签插入提示词）";
    $("btnGenerate").textContent = "🚀 提交到 Colab GPU 生成音视频";
  }
  renderTray();
  renderFrames();
}

function updateEngineUI() {
  const isLite = $("engineInput").value === "lite";
  $("speedParam").classList.toggle("hidden", isLite);
  $("intensityParam").classList.toggle("hidden", isLite);
}

function updateWordCount() {
  const txt = $("finalPromptInput").value.trim();
  const n = txt ? txt.split(/\s+/).length : 0;
  $("finalWordCount").textContent = `${n} words`;
}

// ------------------------------------------------------------------ Rewrite & Generate

function collectRequestPayload() {
  if (state.mode === "image") {
    return {
      mode: "image",
      prompt: $("promptInput").value,
      final_prompt: $("finalPromptInput").value,
      aspect: $("imgAspectInput").value,
      image_size: $("imgSizeInput").value,
      seed: Number($("imgSeedInput").value || -1),
      tray: state.tray.map((t) => ({ id: t.id })),
    };
  }
  return {
    mode: state.mode,
    prompt: $("promptInput").value,
    final_prompt: $("finalPromptInput").value,
    seconds: Number($("secondsInput").value || 10),
    aspect: $("aspectInput").value,
    resolution: $("resInput").value,
    engine: $("engineInput").value,
    fast: $("fastInput").value === "true",
    intensity: $("intensityInput").value,
    seed: Number($("seedInput").value || -1),
    tray: state.tray,
    first_id: state.firstId,
    last_id: state.lastId,
  };
}

async function doRewrite() {
  const btn = $("btnRewrite");
  const status = $("rewriteStatus");
  btn.disabled = true;
  status.textContent = "正在调用外部 LLM 改写提示词...";
  try {
    const payload = collectRequestPayload();
    const res = await api("/api/rewrite", { method: "POST", body: JSON.stringify(payload) });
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
  }
}

async function doGenerate() {
  const btn = $("btnGenerate");
  btn.disabled = true;
  const orig = btn.textContent;
  btn.textContent = "上传素材并提交中...";
  try {
    const payload = collectRequestPayload();
    const endpoint = state.mode === "image" ? "/api/generate/image" : "/api/generate/video";
    const res = await api(endpoint, { method: "POST", body: JSON.stringify(payload) });
    toast(`任务已提交 Colab GPU（${res.job.task} · ${res.job.width}×${res.job.height}）`, "ok");
    await loadJobs();
  } catch (e) {
    toast(e.message, "err");
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
}

// ------------------------------------------------------------------ Jobs

function renderJobs() {
  const list = $("jobList");
  $("jobsCount").textContent = `${state.jobs.length} 条记录`;
  if (!state.jobs.length) {
    list.innerHTML = '<div class="empty-hint" style="text-align:center;padding:30px 10px;">还没有生成任务。连接 Colab 后在中间填写描述即可开始创作。</div>';
    return;
  }

  // Avoid tearing down currently playing videos if structure unchanged: render cleanly with keyed update
  list.innerHTML = "";
  for (const job of state.jobs) {
    const card = document.createElement("div");
    card.className = "job-card";

    const isImg = job.mode === "image";
    const statusMap = {
      queued: ["排队中", "warn"],
      running: ["生成中", "warn"],
      downloading: ["下载中", "warn"],
      joining: ["拼接中", "warn"],
      done: ["已完成", "ok"],
      error: ["失败", ""],
    };
    const [stLabel, stCls] = statusMap[job.status] || [job.status, ""];
    const metaBadges = [
      `<span class="badge ${stCls}">${stLabel}</span>`,
      `<span class="badge">${escapeHtml(job.task || job.mode)}</span>`,
      `<span class="badge">${job.width}×${job.height}</span>`,
      !isImg && job.seconds ? `<span class="badge">${job.seconds}s</span>` : "",
      job.extend ? `<span class="badge ok">🧵 延伸</span>` : "",
    ].filter(Boolean).join("");

    let bodyHtml = "";
    if (["queued", "running", "downloading", "joining"].includes(job.status)) {
      const prog = job.progress || { label: stLabel, percent: 5, eta: null };
      bodyHtml = `
        <div class="progress-wrap">
          <div class="progress-track"><div class="progress-fill" style="width:${prog.percent || 5}%"></div></div>
          <div class="progress-meta">
            <span>${escapeHtml(prog.label || stLabel)}</span>
            <span>${prog.percent || 0}% · 预计剩余 ${fmtTime(prog.eta)}</span>
          </div>
        </div>
      `;
    } else if (job.status === "error") {
      bodyHtml = `<div class="job-error">${escapeHtml(job.error || "执行失败")}</div>`;
    } else if (job.status === "done" && job.local_file) {
      const url = `/media/outputs/${encodeURIComponent(job.local_file)}`;
      bodyHtml = isImg
        ? `<a href="${url}" target="_blank"><img class="job-media" src="${url}" loading="lazy" /></a>`
        : `<video class="job-media" src="${url}" controls playsinline preload="metadata"></video>`;
    }

    card.innerHTML = `
      <div class="job-top">
        <div class="job-badges">${metaBadges}</div>
        <span class="muted">seed ${job.seed}</span>
      </div>
      <div class="job-prompt" title="${escapeHtml(job.prompt || job.final_prompt)}">${escapeHtml(job.prompt || job.final_prompt)}</div>
      ${bodyHtml}
      <div class="job-actions"></div>
    `;

    const actions = card.querySelector(".job-actions");
    if (["queued", "running"].includes(job.status)) {
      const btnCancel = document.createElement("button");
      btnCancel.className = "btn btn-sm btn-ghost";
      btnCancel.textContent = "中止任务";
      btnCancel.onclick = async () => {
        await api(`/api/jobs/${encodeURIComponent(job.id)}/cancel`, { method: "POST", body: "{}" });
        toast("已发送中止请求", "");
        await loadJobs();
      };
      actions.appendChild(btnCancel);
    }

    if (job.status === "done" && job.local_file) {
      const btnToLib = document.createElement("button");
      btnToLib.className = "btn btn-sm btn-secondary";
      btnToLib.textContent = "+ 加入素材库";
      btnToLib.onclick = async () => {
        try {
          await api(`/api/jobs/${encodeURIComponent(job.id)}/to-library`, { method: "POST", body: "{}" });
          toast("已加入本地素材库，可直接用于下一步生成或视频延伸！", "ok");
          await loadAssets();
        } catch (e) {
          toast(e.message, "err");
        }
      };
      actions.appendChild(btnToLib);

      const dl = document.createElement("a");
      dl.className = "btn btn-sm btn-ghost";
      dl.href = `/media/outputs/${encodeURIComponent(job.local_file)}`;
      dl.download = job.local_file;
      dl.textContent = "下载";
      dl.style.textDecoration = "none";
      actions.appendChild(dl);
    }

    const btnPrompt = document.createElement("button");
    btnPrompt.className = "btn btn-sm btn-ghost";
    btnPrompt.textContent = "提示词";
    btnPrompt.onclick = () => {
      $("promptModalBody").textContent = job.final_prompt || job.prompt || "";
      $("promptModal").classList.remove("hidden");
    };
    actions.appendChild(btnPrompt);

    const btnDel = document.createElement("button");
    btnDel.className = "btn btn-sm btn-ghost";
    btnDel.textContent = "删除";
    btnDel.onclick = async () => {
      await api(`/api/jobs/${encodeURIComponent(job.id)}`, { method: "DELETE" });
      await loadJobs();
    };
    actions.appendChild(btnDel);

    list.appendChild(card);
  }
}

let lastJobsFingerprint = "";
async function loadJobs() {
  try {
    const data = await api("/api/jobs");
    const jobs = data.jobs || [];
    const fp = JSON.stringify(jobs.map((j) => [j.id, j.status, j.local_file, j.error, j.progress?.percent, j.progress?.label]));
    state.jobs = jobs;
    if (fp !== lastJobsFingerprint) {
      lastJobsFingerprint = fp;
      renderJobs();
    }
  } catch (_) {}
}

// ------------------------------------------------------------------ Settings modal

async function loadConfig() {
  const data = await api("/api/config");
  state.config = data.config;
  $("colabUrlInput").value = state.config.colab_url || "";
  renderGuidesStatus(data.guides);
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
  const rw = state.config.rewriter;
  state.clearGeminiKey = false;
  state.clearOpenaiKey = false;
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
  $("btnCheckColab").addEventListener("click", () => checkColab(true));
  $("colabUrlInput").addEventListener("keydown", (e) => { if (e.key === "Enter") checkColab(true); });
  $("btnFreeMem").addEventListener("click", async () => {
    try {
      await api("/api/colab/free", { method: "POST", body: "{}" });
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
    });
  });

  document.querySelectorAll("#modeTabs .tab").forEach((t) => {
    t.addEventListener("click", () => setMode(t.dataset.mode));
  });

  $("btnClearTray").addEventListener("click", () => { state.tray = []; renderTray(); });
  $("secondsInput").addEventListener("input", () => { $("secVal").textContent = $("secondsInput").value; });
  $("engineInput").addEventListener("change", updateEngineUI);
  $("finalPromptInput").addEventListener("input", updateWordCount);
  $("btnClearFinalPrompt").addEventListener("click", () => { $("finalPromptInput").value = ""; updateWordCount(); });

  $("btnRewrite").addEventListener("click", doRewrite);
  $("btnGenerate").addEventListener("click", doGenerate);

  $("btnOpenSettings").addEventListener("click", openSettings);
  $("btnCloseSettings").addEventListener("click", () => $("settingsModal").classList.add("hidden"));
  $("btnCancelSettings").addEventListener("click", () => $("settingsModal").classList.add("hidden"));
  $("btnSaveSettings").addEventListener("click", saveSettings);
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

  updateEngineUI();
  loadConfig();
  loadAssets();
  loadJobs();
  setInterval(loadJobs, 3000);
}

init();
