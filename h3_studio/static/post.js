/* Local video finishing. Uses the studio's API, toast and job refresh helpers. */
(() => {
  let dialog, editor, timing, presets;
  const pending = new Map();
  const unsaved = new Map();
  const rendering = new Set();
  const field = (name) => dialog.querySelector("#post-" + name);
  const url = (job, action) => "/api/jobs/" + encodeURIComponent(job.id) + "/post/" + action;
  function request(job, action, data) {
    const body = JSON.stringify(data);
    const keepalive = action === "draft" && document.hidden && new Blob([body]).size < 60000;
    return api(url(job, action), { method: "POST", body, keepalive });
  }

  function saveSrt(text) {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob(["\ufeff", text], { type: "application/x-subrip;charset=utf-8" }));
    link.download = "字幕.srt";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  }

  function addActions(job, actions) {
    if (job.status !== "done" || ["image", "training"].includes(job.mode) || !job.local_file) return;
    const button = document.createElement("button");
    button.className = "btn btn-sm btn-secondary";
    button.textContent = "后期成片";
    button.onclick = () => openEditor(job);
    actions.appendChild(button);
    if (job.postprocess?.srt) {
      const srt = document.createElement("button");
      srt.className = "btn btn-sm btn-ghost";
      srt.textContent = "下载字幕";
      srt.onclick = () => job.summary ? studioHistory.open(job, srt, full => saveSrt(full.postprocess.srt))
        : saveSrt(job.postprocess.srt);
      actions.appendChild(srt);
    }
  }

  function status(text = "", error = false) {
    field("status").textContent = text;
    field("status").classList.toggle("post-error", error);
  }

  function setBusy(active) {
    editor.busy = active;
    field("controls").disabled = active;
    updateDraftState(editor);
  }

  function values() {
    const body = { srt: field("srt").value, canvas: field("canvas").value, fit: field("fit").value,
      music_id: field("music").value, voice_id: field("voice").value };
    const mode = field("original-mode").value;
    if (mode && mode !== "original") body.original_mode = mode;
    for (const key of ["burn", "sharpen", "interpolate"]) body[key] = field(key).checked;
    for (const key of ["original", "music", "voice"]) body[key + "_volume"] = Number(field(key + "-volume").value);
    return body;
  }

  const same = (a, b) => !!a && !!b && Object.keys(a).length === Object.keys(b).length &&
    Object.keys(a).every(key => a[key] === b[key]);
  const dirty = c => !!c.value && !same(c.value, c.baseline);
  const cacheKey = id => "h3.post.v1." + id;

  // The tab copy covers edits made between the last keystroke and the server acknowledgement.
  function stash(c, keep = dirty(c)) {
    const id = c.job.id;
    const record = {revision: c.revision, draft: c.value};
    if (keep) unsaved.set(id, record);
    else unsaved.delete(id);
    try {
      if (keep) sessionStorage.setItem(cacheKey(id), JSON.stringify(record));
      else sessionStorage.removeItem(cacheKey(id));
    } catch { /* Private browsing or quota exceeded. The server copy still works. */ }
  }

  function cached(id) {
    if (unsaved.has(id)) return unsaved.get(id);
    try {
      const item = JSON.parse(sessionStorage.getItem(cacheKey(id)));
      if (item?.draft && Number.isInteger(item.revision) && typeof item.draft.srt === "string") return item;
    } catch { /* No recoverable tab copy. */ }
    return null;
  }

  function updateDraftState(c) {
    if (editor !== c) return;
    const conflict = c.conflict != null;
    const blocked = c.busy || !!c.saving;
    const missing = c.value && ["music", "voice"].filter(key => {
      const id = c.value[key + "_id"];
      return id && !c.tracks.has(id);
    }).map(key => key === "music" ? "配乐" : "配音");
    field("missing").textContent = missing?.length ? missing.join("、") + "素材已移除，请重新选择或取消添加。" : "";
    field("render").disabled = c.busy || !!missing?.length || !!c.listening;
    const audible = c.value && ((c.info.has_audio && c.value.original_mode !== "mute" && c.value.original_volume) ||
      ["music", "voice"].some(k => c.value[k + "_id"] && c.value[k + "_volume"]));
    field("listen").disabled = field("render").disabled || !audible;
    field("listen").title = audible ? "" : "没有可试听的声音。可导出无声视频或添加配乐、配音。";
    field("save").textContent = conflict ? "覆盖保存" : "保存草稿";
    field("save").disabled = blocked || (!dirty(c) && !conflict);
    field("discard").textContent = conflict ? "读取最新" : "丢弃草稿";
    field("discard").disabled = blocked || (!dirty(c) && !conflict && !c.saved);
    field("draft").classList.toggle("post-error", conflict || !!c.error);
    field("draft").textContent = !c.value ? "" : c.error ||
      (conflict ? "另一窗口已修改草稿，本页编辑仍保留。" : c.saving ? "正在保存后期草稿…" :
        dirty(c) ? "有修改，即将自动保存。" : c.saved ? "草稿已存到本机 · v" + c.revision : "修改后自动保存到本机。");
  }

  async function drain(c) {
    // Only one write per source at a time. Edits during a request are sent against its new revision.
    try {
      while (dirty(c)) {
        const draft = c.value;
        const response = await request(c.job, "draft", {draft, revision: c.revision});
        if (!response.saved) {
          c.conflict = response.revision;
          stash(c, true);
          return;
        }
        c.revision = response.revision;
        c.baseline = draft;
        c.saved = true;
        stash(c);
      }
    } catch (e) {
      c.error = "未能保存草稿。" + e.message;
      stash(c, true);
    }
  }

  function flush(c) {
    clearTimeout(c.timer);
    if (c.saving || !dirty(c) || c.conflict != null) return c.saving;
    c.error = "";
    c.saving = drain(c).finally(() => {
      pending.delete(c.job.id);
      c.saving = null;
      updateDraftState(c);
      if (editor !== c && (c.error || c.conflict != null)) {
        toast("后期草稿未能同步，请在原视频打开后期检查。", "err");
      }
    });
    pending.set(c.job.id, c.saving);
    updateDraftState(c);
    return c.saving;
  }

  function changed() {
    const c = editor;
    if (!c?.value) return;
    c.value = values();
    c.error = "";
    clearTimeout(c.timer);
    stash(c, dirty(c) || !!c.saving || c.conflict != null);
    if (dirty(c) && !c.saving && c.conflict == null) c.timer = setTimeout(() => flush(c), 800);
    updateDraftState(c);
  }

  function saveNow() {
    const c = editor;
    if (!c || field("save").disabled) return;
    if (c.conflict != null) {
      if (!confirm("将用当前编辑覆盖另一窗口保存的后期草稿，确定继续吗？")) return;
      c.revision = c.conflict;
      c.conflict = c.baseline = null;
      stash(c, true);
    }
    return flush(c);
  }

  async function discard() {
    const c = editor;
    if (!c || field("discard").disabled) return;
    const reload = c.conflict != null;
    if (!confirm(reload ? "放弃本页编辑，读取本机最新草稿？" : "清除这条视频的后期草稿并还原默认设置？已导出的成片会保留。")) return;
    clearTimeout(c.timer);
    c.discarding = true;
    setBusy(true);
    field("close").disabled = true;
    try {
      if (reload) {
        const info = await request(c.job, "prepare", {});
        if (editor === c) restore(c, info, false);
      } else {
        const result = await request(c.job, "draft", {draft: null, revision: c.revision});
        if (!result.saved) c.conflict = result.revision;
        else if (editor === c) restore(c, {...c.info, draft: null, draft_revision: result.revision}, false);
      }
    } catch (e) {
      if (editor === c) status(e.message, true);
    } finally {
      c.discarding = false;
      if (editor === c) {
        field("close").disabled = false;
        setBusy(false);
      }
    }
  }

  function updateCues() {
    const {cues, error} = window.studioTiming.parse(field("srt").value, Math.round(editor.info.duration * 1000));
    editor.cues = cues;
    editor.cueError = error;
    timing.refresh();
    field("font").hidden = !!editor.info.font_zh || !/[\u3400-\u9fff\uf900-\ufaff]/.test(field("srt").value);
    showCaption();
  }

  function showCaption() {
    if (!editor) return;
    const now = Math.round(field("video").currentTime * 1000);
    const cue = editor.cues?.find((c) => now >= c.start && now < c.end);
    field("caption").textContent = cue?.text || "";
  }

  function preview() {
    const canvas = field("canvas").value;
    const ratio = canvas.startsWith("portrait") ? 9 / 16 : canvas.startsWith("landscape") ? 16 / 9 :
      canvas === "square" ? 1 : editor.info.width / editor.info.height;
    field("frame").style.aspectRatio = String(ratio);
    field("frame").style.width = "min(100%, " + Math.round(ratio * 300) + "px)";
    field("video").style.objectFit = canvas === "original" ? "contain" : field("fit").value;
    field("fit").disabled = canvas === "original";
  }

  function applyText(text, hint) {
    field("srt").value = text;
    field("hint").textContent = hint;
    updateCues();
  }

  function restore(c, info, recover = true) {
    resetMix(c);
    resetAudioCheck(c);
    timing.reset();
    presets.reset();
    c.info = info;
    c.revision = info.draft_revision;
    c.saved = !!info.draft;
    c.tracks = new Set(info.audio.map(track => track.id));
    c.error = "";
    c.conflict = null;
    field("form").reset();
    const defaults = {...values(), music_id: "", voice_id: "", srt: info.srt};
    c.baseline = info.draft || defaults;
    const local = recover && cached(c.job.id);
    c.value = local?.draft || c.baseline;
    if (local && dirty(c) && local.revision !== c.revision) c.conflict = c.revision;
    for (const key of ["music", "voice"]) {
      const select = field(key), id = c.value[key + "_id"];
      select.length = 1;
      for (const track of info.audio) select.add(new Option(track.name, track.id));
      if (id && !c.tracks.has(id)) select.add(new Option("素材已移除，请重新选择", id));
      select.value = id;
    }
    for (const key of ["canvas", "fit"]) field(key).value = c.value[key];
    field("original-mode").value = c.value.original_mode || "original";
    for (const key of ["burn", "sharpen", "interpolate"]) field(key).checked = c.value[key];
    for (const key of ["original", "music", "voice"]) field(key + "-volume").value = String(c.value[key + "_volume"]);
    field("meta").textContent = info.width + " × " + info.height + " · " + info.duration.toFixed(2) +
      " 秒 · " + (info.has_audio ? "有原声" : "无原声");
    field("audio-check").disabled = field("original-mode").disabled = !info.has_audio;
    field("start").max = Math.max(0, (Math.ceil(info.duration * 1000) - 1) / 1000);
    field("whisper").disabled = !info.can_transcribe;
    field("setup").hidden = info.can_transcribe || !info.has_audio;
    field("whisper").title = info.has_audio ? "用本机 whisper.cpp 转写原声" : "原片没有音轨";
    applyText(c.value.srt, dirty(c) ? "已恢复本页尚未保存的后期编辑。" :
      c.saved ? "已恢复本机草稿，可接着编辑字幕和混音。" :
      info.source === "saved" ? "沿用上次导出的字幕。已烧录的文字无法移除。" :
      info.srt ? "根据分镜台词和片段时长估算，未识别语音，请校对。" :
      "未找到分镜台词。可在下方逐行填写台词，点击「逐行估时」。");
    preview();
    updateVolumes();
    status();
    if (dirty(c)) changed();
    else stash(c, false);
  }

  async function openEditor(job) {
    if (rendering.has(job.id)) return toast("这个视频正在本机导出，请稍候。");
    for (const video of document.querySelectorAll?.("video.job-media") || []) video.pause();
    const current = editor = { job };
    field("form").reset();
    resetAudioCheck(current);
    field("video").src = "/media/outputs/" + encodeURIComponent(job.local_file);
    for (const id of ["hint", "meta", "caption"]) field(id).textContent = "";
    field("font").hidden = field("setup").hidden = true;
    field("close").disabled = false;
    field("original-volume").disabled = false;
    field("fit").disabled = false;
    for (const key of ["music", "voice"]) field(key).length = 1;
    setBusy(true);
    status("正在读取本地视频…");
    dialog.showModal();
    try {
      if (pending.has(job.id)) await pending.get(job.id);
      if (editor !== current) return;
      const info = await request(job, "prepare", {});
      if (editor !== current) return;
      restore(current, info);
      setBusy(false);
    } catch (e) {
      if (editor === current) status(e.message, true);
    }
  }

  async function captions(source, text = field("srt").value) {
    const current = editor;
    if (!current) return;
    if (source === "whisper" && text.trim() && !confirm("用语音识别结果替换当前字幕？")) return;
    setBusy(true);
    status(source === "whisper" ? "正在本机识别原声…" : "正在检查字幕…");
    try {
      const result = await request(current.job, "prepare", { source, text });
      if (editor !== current) return;
      if (source === "srt") saveSrt(result.srt);
      else {
        applyText(result.srt, source === "lines" ? "已按整片时长平均分配每行台词，请校对。" : "已识别原声音轨，请校对文字和时码。");
        changed();
      }
      status();
    } catch (e) {
      if (editor === current) status(e.message, true);
    } finally {
      if (editor === current) setBusy(false);
    }
  }

  function updateVolumes() {
    const hasAudio = editor.info.has_audio;
    const mode = field("original-mode").value;
    const muted = mode === "mute" || Number(field("original-volume").value) === 0;
    field("original-volume").disabled = !hasAudio || mode === "mute";
    field("audio-apply").hidden = !hasAudio || muted || mode === "clean" || editor.report?.recommended !== "clean";
    field("audio-hint").textContent = !hasAudio ? "这条视频没有原声，可另加配乐或配音。" :
      muted ? "原声已静音，片中对白和音乐也会移除。可另加配乐或配音。" :
      mode === "speech" ? "减轻低频并突出语音频段，无法单独分离人声。请试听后导出。" :
      mode === "clean" ? "减轻风声、轰鸣和过强峰值。请试听确认低音与对白。" :
      "原声包含片中人声与音乐。检查只读取本机原片，不会修改视频。";
    for (const key of ["original", "music", "voice"]) {
      const range = field(key + "-volume");
      if (key !== "original") range.disabled = !field(key).value;
      field(key + "-value").textContent = range.disabled ? "—" : range.value + "%";
    }
  }

  function resetAudioCheck(c) {
    c.checking = c.report = null;
    field("audio-report").textContent = field("audio-hint").textContent = "";
    field("audio-report").classList.toggle("post-error", false);
    field("audio-apply").hidden = true;
    field("audio-check").disabled = true;
  }

  async function checkAudio() {
    const c = editor;
    if (!c?.info?.has_audio || c.busy || c.checking) return;
    resetAudioCheck(c);
    updateVolumes();
    const run = c.checking = {};
    const valid = () => editor === c && c.checking === run;
    const result = field("audio-report");
    result.textContent = "正在本机分析原声音轨…";
    try {
      const {report} = await api("/api/post/audio-check", {
        method: "POST", body: JSON.stringify({job_id: c.job.id}),
      });
      if (!valid()) return;
      if (!report?.source_stamp || report.source_stamp !== c.info.source_stamp) {
        throw new Error("原片已变化，请重新打开后期。");
      }
      c.report = report;
      const readings = [
        ["500 Hz 以下能量占比", report.low_percent, "%"],
        ["125 Hz 以下", report.sub_percent, "%"],
        ["真峰值", report.peak_dbfs, " dBTP"],
        ["响度", report.loudness_lufs, " LUFS"],
      ].filter(([, n]) => Number.isFinite(n)).map(([label, n, unit]) => label + " " + n.toFixed(1) + unit);
      result.textContent = [report.summary, ...(report.warnings || []), readings.join(" · ")]
        .filter(Boolean).join("\n");
    } catch (e) {
      if (!valid()) return;
      result.textContent = e.message;
      result.classList.toggle("post-error", true);
    } finally {
      if (valid()) {
        c.checking = null;
        field("audio-check").disabled = false;
        updateVolumes();
      }
    }
  }

  function resetMix(c = editor) {
    if (!c) return;
    c.listening?.abort();
    c.listening = null;
    c.mixStamp = null;
    if (c.mixUrl) {
      const audio = field("mix");
      audio.pause();
      audio.removeAttribute("src");
      audio.load();
      URL.revokeObjectURL(c.mixUrl);
      c.mixUrl = null;
    }
    field("mix").hidden = true;
    field("mix-result").textContent = "";
    field("listen").textContent = "试听混音";
    updateDraftState(c);
  }

  async function listen() {
    const c = editor;
    if (!c || field("listen").disabled) return;
    resetMix(c);
    const start = field("start").valueAsNumber, duration = Number(field("span").value);
    const result = field("mix-result");
    if (!(start >= 0 && start < c.info.duration)) {
      result.textContent = "请填写从 0 秒到视频结束前的试听起点。";
      field("start").focus();
      return;
    }
    field("video").pause();
    const controller = c.listening = new AbortController();
    const valid = () => c === editor && c.listening === controller;
    const settings = Object.fromEntries(Object.entries(values()).filter(([key]) =>
      key === "original_mode" || key.endsWith("_volume") || key.endsWith("_id")));
    field("listen").textContent = "正在混音…";
    updateDraftState(c);
    try {
      const response = await fetch(url(c.job, "preview"), {
        method:"POST", signal:controller.signal, headers:{"Content-Type":"application/json"},
        body:JSON.stringify({start, duration, settings}),
      });
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.error || "未能生成试听，请稍后再试。");
      }
      const stamp = response.headers.get("X-H3-Mix-Stamp");
      const blob = await response.blob();
      if (!valid()) return;
      if (!stamp || blob.type !== "audio/wav" || !blob.size) throw new Error("试听内容无效，请重试。");
      const audio = field("mix");
      c.mixStamp = stamp;
      audio.src = c.mixUrl = URL.createObjectURL(blob);
      audio.hidden = false;
      const end = Number(Math.min(c.info.duration, start + duration).toFixed(3));
      result.textContent = "试听 " + start + " 至 " + end +
        " 秒。导出会使用相同混音处理整片。";
      audio.play().catch(() => {}); // Some mobile browsers require tapping the player directly.
    } catch (e) {
      if (valid()) result.textContent = e.message;
    } finally {
      if (valid()) {
        c.listening = null;
        field("listen").textContent = "试听混音";
        updateDraftState(c);
      }
    }
  }

  async function render() {
    const current = editor;
    const { job } = current;
    if (rendering.has(job.id)) return;
    const body = values();
    if (!same(body, current.value)) changed();
    if (field("render").disabled) return;
    if (body.burn && !body.srt.trim()) return status("请先填写字幕或取消烧录。", true);
    if (body.burn && job.postprocess?.burn && !confirm("原视频已烧录字幕，继续可能叠字。仍要烧录吗？")) return;
    rendering.add(job.id);
    field("video").pause();
    field("mix").pause();
    setBusy(true);
    const queue = globalThis.studioEditQueue;
    status(queue?.submitPost ? "正在加入本地导出队列…" : "正在本机导出，可关闭窗口。完成后将新增一条成片任务。");
    try {
      const saving = flush(current);
      if (queue?.submitPost) {
        const data = {settings:body};
        if (current.mixStamp) data.preview_stamp = current.mixStamp;
        await queue.submitPost(job.id, data);
        globalThis.studioHistory?.latest();
      } else await request(job, "export", body);
      await saving;
      if (editor === current) dialog.close();
      toast(queue?.submitPost ? "已加入本地导出，可在任务区查看进度或取消。" : "后期成片已保存，原视频已保留。", "ok");
      if (current.error || current.conflict != null) toast("后期草稿未能同步，请在原视频打开后期检查。", "err");
      await loadJobs();
    } catch (e) {
      if (editor === current) status(e.message, true);
      else toast(e.message, "err");
    } finally {
      rendering.delete(job.id);
      if (editor === current) setBusy(false);
    }
  }

  function track(key, label, initial) {
    const source = key === "original" ? '<span>原声</span>' :
      '<select aria-label="' + label + '" id="post-' + key + '"><option value="">不添加' + label + '</option></select>';
    return '<div class="post-track">' + source + '<input aria-label="' + label + '音量" id="post-' + key +
      '-volume" type="range" min="0" max="200" step="1" value="' + initial + '">' +
      '<output id="post-' + key + '-value"></output></div>';
  }

  function init() {
    if (dialog) return;
    dialog = document.createElement("dialog");
    dialog.className = "studio-dialog post-dialog";
    dialog.setAttribute("aria-labelledby", "post-title");
    dialog.innerHTML = `
      <header><div><h2 id="post-title">后期成片</h2><div id="post-meta" class="muted"></div></div>
        <button id="post-close" class="btn-icon" aria-label="关闭">✕</button></header>
      <form id="post-form"><fieldset id="post-controls">
        <section>
          <div class="post-preview"><div id="post-frame"><video id="post-video" playsinline controls></video><div id="post-caption"></div></div></div>
          <p class="muted">视频始终播放原声。用「试听混音」核对处理后的声音、配乐和配音。</p>
          <details id="post-timing" class="post-tools">
            <summary>原声波形与字幕校时</summary>
            <div class="post-row post-clock">
              <button type="button" class="btn-link" id="post-prev">上一段</button>
              <span id="post-window"></span>
              <button type="button" class="btn-link" id="post-next">下一段</button>
            </div>
            <div class="post-waveform">
              <canvas id="post-wave" aria-hidden="true"></canvas>
              <input type="range" step="1" id="post-seek" aria-label="定位原片时间" />
            </div>
            <div class="post-row post-clock">
              <button type="button" class="btn-link" id="post-back">−0.05 秒</button>
              <span id="post-at"></span>
              <button type="button" class="btn-link" id="post-forward">+0.05 秒</button>
            </div>
            <p class="muted" id="post-wave-hint" role="status"></p>
            <button type="button" class="btn-link" id="post-retry-wave" hidden>重读波形</button>
            <select id="post-cue" aria-label="选择要调整的字幕"></select>
            <p id="post-timing-hint" role="status"></p>
            <div class="post-row">
              <button type="button" class="btn btn-sm btn-secondary" id="post-play-cue">播放本句</button>
              <button type="button" class="btn btn-sm btn-secondary" id="post-mark-start">设为开始</button>
              <button type="button" class="btn btn-sm btn-secondary" id="post-mark-end">设为结束</button>
              <button type="button" class="btn-link" id="post-undo-time">撤销校时</button>
            </div>
          </details>
          <div class="post-options">
            <label>导出画幅<select id="post-canvas">
              <option value="original">保持原画幅</option>
              <option value="portrait">竖屏 · 720 × 1280</option>
              <option value="portrait_hd">竖屏 · 1080 × 1920</option>
              <option value="landscape">横屏 · 1280 × 720</option>
              <option value="landscape_hd">横屏 · 1920 × 1080</option>
              <option value="square">方形 · 1080 × 1080</option>
            </select></label>
            <label>适配方式<select id="post-fit"><option value="contain">保留全图，补黑边</option><option value="cover">居中裁切，铺满</option></select></label>
          </div>
          <div class="post-row"><label><input id="post-sharpen" type="checkbox">轻度锐化</label>
            <label title="快速运动可能出现重影"><input id="post-interpolate" type="checkbox">混合补帧至 48 fps</label></div>
          <details id="post-presets" class="post-tools">
            <summary>常用成片预设</summary>
            <p class="muted">复用画幅、适配、锐化、补帧、原声处理和音量。保留当前字幕、烧录开关、配音和配乐素材。</p>
            <select id="post-preset" aria-label="选择成片预设"></select>
            <p id="post-preset-preview"></p>
            <div class="post-row">
              <button type="button" class="btn btn-sm btn-secondary" id="post-apply">应用预设</button>
              <button type="button" class="btn-link" id="post-refresh">刷新</button>
              <button type="button" class="btn-link" id="post-delete">删除</button>
            </div>
            <input id="post-preset-name" type="text" maxlength="48" aria-label="成片预设名称" placeholder="例如，竖屏访谈" />
            <div class="post-row">
              <button type="button" class="btn btn-sm btn-secondary" id="post-create">存为新预设</button>
              <button type="button" class="btn-link" id="post-update">更新所选</button>
            </div>
            <p id="post-preset-status" role="status"></p>
          </details>
        </section>
        <section>
          <div class="post-row"><strong>字幕</strong><button class="btn btn-sm btn-secondary" type="button" id="post-whisper">本地识别</button>
            <button class="btn btn-sm btn-secondary" type="button" id="post-lines">逐行估时</button>
            <input type="file" accept=".srt" id="post-file" hidden>
            <button type="button" class="btn btn-sm btn-ghost" id="post-import">导入 SRT</button>
            <button type="button" class="btn btn-sm btn-ghost" id="post-download">下载 SRT</button></div>
          <p id="post-hint" class="muted"></p>
          <textarea id="post-srt" rows="6" maxlength="100000" aria-label="SRT 字幕或台词" spellcheck="false" placeholder="可粘贴完整 SRT，或每行输入一句台词后点击逐行估时"></textarea>
          <label><input id="post-burn" type="checkbox">烧录字幕到画面</label>
          <p class="muted" id="post-setup">本地语音识别需安装 whisper-cli，设置 H3_WHISPER_MODEL 指向本地模型并重启服务。</p>
          <p class="post-error" id="post-font">未检测到中文字体，烧录前请安装 Noto Sans CJK SC，也可单独下载 SRT。</p>
          <div class="post-audio"><strong>混音</strong>
            <button type="button" class="btn btn-sm btn-secondary" id="post-audio-check">检查原声</button>
          </div>
          <div class="post-row">
            <label for="post-original-mode">原声处理</label>
            <select id="post-original-mode" aria-describedby="post-audio-hint">
              <option value="original">保留原声</option>
              <option value="clean">减轻低频噪声</option>
              <option value="speech">突出对白</option>
              <option value="mute">原声静音</option>
            </select>
          </div>
          <p class="muted" id="post-audio-hint"></p>
          <p id="post-audio-report" role="status"></p>
          <button type="button" class="btn-link" id="post-audio-apply" hidden>采用建议 · 减轻低频噪声</button>
          ${track("original", "原声", 100)}${track("music", "配乐", 20)}${track("voice", "配音", 100)}
          <p class="muted">从素材库选择音频。新配乐自动循环，配音从开头播放一次。</p>
          <div class="post-row post-listen">
            <label>从 <input id="post-start" type="number" min="0" step="any" value="0" inputmode="decimal"> 秒</label>
            <button id="post-position" type="button" class="btn-link">用视频位置</button>
            <select id="post-span" aria-label="试听时长"><option value="5">5 秒</option><option value="10">10 秒</option></select>
            <button id="post-listen" type="button" class="btn btn-sm btn-secondary">试听混音</button>
          </div>
          <p id="post-mix-result" class="muted" role="status"></p>
          <audio id="post-mix" controls hidden aria-label="混音试听"></audio>
        </section>
      </fieldset></form>
      <footer><div class="post-footer-info"><div id="post-status" role="status"></div>
        <div id="post-missing" class="post-error" role="alert"></div>
        <div id="post-draft" class="muted" role="status"></div></div>
        <button id="post-discard" class="btn-link">丢弃草稿</button>
        <button id="post-save" class="btn btn-secondary">保存草稿</button>
        <button id="post-render" class="btn btn-primary">导出新成片</button></footer>`;
    document.body.appendChild(dialog);
    const current = () => editor;
    timing = window.studioTiming.init({field, current, request, onEdit(text) {
      applyText(text, "已按播放位置调整字幕，可播放核对。");
      changed();
    }});
    presets = window.studioPostPresets.init({field, current, values, onApply() {
      resetMix();
      preview();
      updateVolumes();
      changed();
    }});
    const flushOnLeave = () => {
      if (editor && !editor.discarding && !editor.error) flush(editor);
    };
    document.addEventListener?.("visibilitychange", () => { if (document.hidden) flushOnLeave(); });
    window.addEventListener?.("pagehide", flushOnLeave);
    field("close").onclick = () => dialog.close();
    field("save").onclick = saveNow;
    field("discard").onclick = discard;
    dialog.oncancel = e => { if (editor?.discarding) e.preventDefault(); };
    dialog.onclose = () => {
      const current = editor;
      timing.reset();
      presets.reset();
      resetMix(current);
      if (current) resetAudioCheck(current);
      editor = null;
      if (current && !current.discarding && !current.error) flush(current);
      field("video").pause();
      field("video").removeAttribute("src");
      field("video").load();
    };
    field("form").onsubmit = (e) => e.preventDefault();
    field("srt").oninput = () => {
      changed();
      field("hint").textContent = "按 SRT 格式编辑，或替换为每行一句的纯台词后逐行估时。";
      updateCues();
    };
    field("video").ontimeupdate = () => { showCaption(); timing.position(); };
    field("video").onplay = () => { field("mix").pause(); timing.follow(); };
    field("mix").onplay = () => field("video").pause();
    field("listen").onclick = listen;
    field("position").onclick = () => {
      resetMix();
      field("start").value = Math.min(Number(field("start").max), Math.floor(field("video").currentTime * 1000) / 1000);
    };
    field("start").oninput = field("span").onchange = () => resetMix();
    field("whisper").onclick = () => captions("whisper");
    field("lines").onclick = () => captions("lines");
    field("download").onclick = () => captions("srt");
    field("import").onclick = () => field("file").click();
    field("file").onchange = async (e) => {
      const file = e.target.files[0], current = editor;
      e.target.value = "";
      if (!file || !current) return;
      if (file.size > 400000) return status("字幕过大，请使用 10 万字符以内的 UTF-8 SRT。", true);
      if (field("srt").value.trim() && !confirm("用导入的 SRT 替换当前字幕？")) return;
      const before = current.value;
      try {
        const text = await file.text();
        if (editor !== current || current.value !== before || current.busy) return;
        if (text.length > 100000 || text.includes("\0")) return status("请使用 10 万字符以内的 UTF-8 SRT。", true);
        applyText(text, "已导入 SRT，请播放校对。");
        changed();
      } catch (e) {
        if (editor === current) status(e.message, true);
      }
    };
    for (const key of ["canvas", "fit"]) field(key).onchange = () => { preview(); changed(); };
    const mixChanged = () => { resetMix(); updateVolumes(); changed(); };
    for (const key of ["music", "voice", "original-mode"]) field(key).onchange = mixChanged;
    field("audio-check").onclick = checkAudio;
    field("audio-apply").onclick = () => {
      if (editor?.busy || field("audio-apply").hidden) return;
      field("original-mode").value = "clean";
      mixChanged();
      field("listen").focus();
    };
    for (const key of ["original", "music", "voice"]) field(key + "-volume").oninput = mixChanged;
    for (const key of ["burn", "sharpen", "interpolate"]) field(key).onchange = changed;
    field("render").onclick = render;
  }

  window.studioPost = { init, addActions };
})();
