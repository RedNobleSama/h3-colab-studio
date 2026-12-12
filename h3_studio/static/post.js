/* Local video finishing. Uses the studio's API, toast and job refresh helpers. */
(() => {
  let dialog, editor;
  const drafts = new Map();
  const rendering = new Set();
  const field = (name) => dialog.querySelector("#post-" + name);
  const url = (job, action) => "/api/jobs/" + encodeURIComponent(job.id) + "/post/" + action;
  const request = (job, action, data) => api(url(job, action), { method: "POST", body: JSON.stringify(data) });

  function saveSrt(text) {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob(["\ufeff", text], { type: "application/x-subrip;charset=utf-8" }));
    link.download = "字幕.srt";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  }

  function addActions(job, actions) {
    if (job.status !== "done" || job.mode === "image" || !job.local_file) return;
    const button = document.createElement("button");
    button.className = "btn btn-sm btn-secondary";
    button.textContent = "后期成片";
    button.onclick = () => openEditor(job);
    actions.appendChild(button);
    if (job.postprocess?.srt) {
      const srt = document.createElement("button");
      srt.className = "btn btn-sm btn-ghost";
      srt.textContent = "下载字幕";
      srt.onclick = () => saveSrt(job.postprocess.srt);
      actions.appendChild(srt);
    }
  }

  function status(text = "", error = false) {
    field("status").textContent = text;
    field("status").classList.toggle("post-error", error);
  }

  function setBusy(active) {
    field("controls").disabled = active;
    field("render").disabled = active;
  }

  function timing(text) {
    const match = text.trim().match(/^(\d+):(\d\d):(\d\d)[,.](\d\d\d)$/);
    return match ? match[1] * 3600 + match[2] * 60 + Number(match[3]) + match[4] / 1000 : NaN;
  }

  function updateCues() {
    editor.cues = [];
    for (const block of field("srt").value.split(/\n[ \t]*\n/)) {
      const lines = block.trim().split("\n");
      if (/^\d+$/.test(lines[0])) lines.shift();
      const [start, end] = (lines.shift() || "").split("-->").map(timing);
      if (start < end) editor.cues.push({ start, end, text: lines.join("\n") });
    }
    field("font").hidden = !!editor.info.font_zh || !/[\u3400-\u9fff\uf900-\ufaff]/.test(field("srt").value);
    showCaption();
  }

  function showCaption() {
    if (!editor) return;
    const now = field("video").currentTime;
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

  async function openEditor(job) {
    if (rendering.has(job.id)) return toast("这个视频正在本机导出，请稍候。");
    const current = editor = { job };
    field("form").reset();
    field("video").src = "/media/outputs/" + encodeURIComponent(job.local_file);
    for (const id of ["hint", "meta", "caption"]) field(id).textContent = "";
    field("font").hidden = field("setup").hidden = true;
    field("original-volume").disabled = false;
    field("fit").disabled = false;
    for (const key of ["music", "voice"]) field(key).length = 1;
    setBusy(true);
    status("正在读取本地视频…");
    dialog.showModal();
    try {
      const info = await request(job, "prepare", {});
      if (editor !== current) return;
      current.info = info;
      field("meta").textContent = info.width + " × " + info.height + " · " + info.duration.toFixed(2) +
        " 秒 · " + (info.has_audio ? "有原声" : "无原声");
      field("original-volume").disabled = !info.has_audio;
      for (const key of ["music", "voice"]) {
        for (const track of info.audio) field(key).add(new Option(track.name, track.id));
      }
      field("whisper").disabled = !info.can_transcribe;
      field("setup").hidden = info.can_transcribe || !info.has_audio;
      field("whisper").title = info.has_audio ? "用本机 whisper.cpp 转写原声" : "原片没有音轨";
      if (drafts.has(job.id)) applyText(drafts.get(job.id), "已恢复本页未导出的字幕草稿。");
      else applyText(info.srt, info.source === "saved" ? "沿用上次导出的字幕。已烧录的文字无法移除。" :
        info.srt ? "根据分镜台词和片段时长估算，未识别语音，请校对。" :
        "未找到分镜台词。可在下方逐行填写台词，点击「逐行估时」。");
      preview();
      updateVolumes();
      status();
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
        drafts.set(current.job.id, result.srt);
        applyText(result.srt, source === "lines" ? "已按整片时长平均分配每行台词，请校对。" : "已识别原声音轨，请校对文字和时码。");
      }
      status();
    } catch (e) {
      if (editor === current) status(e.message, true);
    } finally {
      if (editor === current) setBusy(false);
    }
  }

  function updateVolumes() {
    for (const key of ["original", "music", "voice"]) {
      const range = field(key + "-volume");
      if (key !== "original") range.disabled = !field(key).value;
      field(key + "-value").textContent = range.disabled ? "—" : range.value + "%";
    }
  }

  async function render() {
    const current = editor;
    const { job } = current;
    if (rendering.has(job.id)) return;
    const body = { srt: field("srt").value, canvas: field("canvas").value, fit: field("fit").value,
      music_id: field("music").value, voice_id: field("voice").value };
    for (const key of ["burn", "sharpen", "interpolate"]) body[key] = field(key).checked;
    for (const key of ["original", "music", "voice"]) body[key + "_volume"] = Number(field(key + "-volume").value);
    if (body.burn && !body.srt.trim()) return status("请先填写字幕或取消烧录。", true);
    if (body.burn && job.postprocess?.burn && !confirm("原视频已烧录字幕，继续可能叠字。仍要烧录吗？")) return;
    rendering.add(job.id);
    field("video").pause();
    setBusy(true);
    status("正在本机导出，可关闭窗口。完成后将新增一条成片任务。");
    try {
      await request(job, "export", body);
      drafts.delete(job.id);
      if (editor === current) dialog.close();
      toast("后期成片已保存，原视频已保留。", "ok");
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
          <p class="muted">预览画幅和字幕，播放原声。混音和画质调整在成片中生效。</p>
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
          <div class="post-audio"><strong>混音</strong><span class="muted">从素材库选择音频</span></div>
          ${track("original", "原声", 100)}${track("music", "配乐", 20)}${track("voice", "配音", 100)}
          <p class="muted">原声包含片中人声与音乐。新配乐自动循环，配音从开头播放一次。</p>
        </section>
      </fieldset></form>
      <footer><div><div id="post-status" role="status"></div><span class="muted">本机 FFmpeg 另存 MP4，保留原片。</span></div>
        <button id="post-render" class="btn btn-primary">导出新成片</button></footer>`;
    document.body.appendChild(dialog);
    field("close").onclick = () => dialog.close();
    dialog.onclose = () => {
      editor = null;
      field("video").pause();
      field("video").removeAttribute("src");
      field("video").load();
    };
    field("form").onsubmit = (e) => e.preventDefault();
    field("srt").oninput = () => {
      drafts.set(editor.job.id, field("srt").value);
      field("hint").textContent = "按 SRT 格式编辑，或替换为每行一句的纯台词后逐行估时。";
      updateCues();
    };
    field("video").ontimeupdate = showCaption;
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
      try {
        const text = await file.text();
        if (editor !== current) return;
        drafts.set(current.job.id, text);
        applyText(text, "已导入 SRT，请播放校对。");
      } catch (e) {
        if (editor === current) status(e.message, true);
      }
    };
    for (const key of ["canvas", "fit"]) field(key).onchange = preview;
    for (const key of ["music", "voice"]) field(key).onchange = updateVolumes;
    for (const key of ["original", "music", "voice"]) field(key + "-volume").oninput = updateVolumes;
    field("render").onclick = render;
  }

  window.studioPost = { init, addActions };
})();
