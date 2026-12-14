/* AI enhancement uses its own inputs. Never submit the composer's current tray. */
globalThis.studioEnhance = (() => {
  const models = {latentsync: "LatentSync", seedvr2: "SeedVR2", rife: "RIFE"};
  const effects = Object.keys(models);
  const mediaURL = (folder, filename) => "/media/" + folder + "/" + encodeURIComponent(filename);
  const videoJob = job => job.status === "done" && job.local_file && !["training", "image"].includes(job.mode);
  const worker = () => {
    const url = $("colabUrlInput").value.trim().replace(/\/+$/, "");
    return url && !url.includes("://") ? "https://" + url : url;
  };
  const caps = () => worker() && !$("workerToken").value.trim() &&
    state.colabInfo?.url?.replace(/\/+$/, "") === worker() ? state.colabInfo.capabilities : null;
  let busy = false, catalog;

  function summary(opts = {}) {
    const resLabel = opts.resolution === 2160 ? "4K (2160p)" : opts.resolution === 1440 ? "2K (1440p)" : opts.resolution + "p";
    return [
      opts.latentsync && ("口型同步 · " + (opts.audio_id ? "新配音" : "原声")),
      opts.seedvr2 && ("高清修复 " + resLabel),
      opts.rife && ("补帧 " + (opts.fps ? Number((2 * opts.fps).toFixed(2)) + " fps" : "2×")),
    ].filter(Boolean).join("  /  ");
  }

  function setMedia(element, url) {
    element.pause();
    element.hidden = !url;
    if (url) element.src = url;
    else {
      element.removeAttribute("src");
      element.load();
    }
  }

  function source() {
    const [kind, id] = $("enhanceSource").value.split(":");
    if (kind === "job") return (catalog || state.jobs).find(item => item.id === id && videoJob(item));
    return state.assets.find(item => item.id === id && item.kind === "video");
  }

  function options() {
    const opts = {resolution: Number($("enhanceSize").value)};
    for (const key of effects) opts[key] = $(key).checked;
    if (opts.latentsync && $("enhanceAudio").value) opts.audio_id = $("enhanceAudio").value;
    return opts;
  }

  function dimensions(item) {
    const video = $("enhanceVideo");
    if (video.readyState) return [video.videoWidth, video.videoHeight, video.duration];
    return [item?.width, item?.height, item?.duration || item?.seconds];
  }

  function problem() {
    if (!worker()) return "请先在「连接 Colab」中填写算力地址。";
    if ($("workerToken").value.trim()) return "请先检测算力端，验证新口令。";
    const available = caps();
    if (!available) return "请先检测当前算力端。";
    if (!effects.some(key => key in available)) return "本地服务版本过旧，请重启 ./h3 serve 后刷新页面。";
    if (!effects.some(key => available[key])) return "尚未安装增强模型，请展开安装说明。";
    const item = source(), opts = options();
    if (!item) return "请选择或导入一段原视频。";
    if (!effects.some(key => opts[key])) return "请至少选择一种增强方式。";
    for (const key of effects) {
      if (opts[key] && !available[key]) return models[key] + " 未就绪，请安装或取消勾选。";
    }
    const [w, h, seconds] = dimensions(item);
    if (opts.latentsync) {
      if (seconds > 30) return "口型同步最多支持 30 秒，请先剪短原片。";
      if (Math.max(w, h) > 4096 || Math.min(w, h) > 2160) return "口型同步最多支持 4K，请先调整原片分辨率。";
      const audio = state.assets.find(a => a.kind === "audio" && a.id === opts.audio_id);
      if (opts.audio_id && !audio) return "请重新选择配音。";
      if (!audio && item.has_audio === false) return "原片没有声音，请选择配音。";
    }
    if (opts.seedvr2 && Math.min(w, h) > opts.resolution) {
      const short = Math.min(w, h);
      if (short <= 1080) return "目标短边小于原片，请选择 1080p、2K（1440p）或 4K（2160p）。";
      if (short <= 1440) return "目标短边小于原片，请选择 2K（1440p）或 4K（2160p）。";
      if (short <= 2160) return "目标短边小于原片，请选择 4K（2160p）。";
      return "原片短边超过 4K（2160p），请取消高清修复。";
    }
    if (opts.rife && item.fps > 60) return "原片已超过 60 fps，请取消智能补帧。";
    return "";
  }

  function status(message, error = false) {
    $("enhanceStatus").textContent = message;
    $("enhanceStatus").classList.toggle("enhance-error", error);
  }

  function update() {
    const opts = options(), item = source();
    $("enhanceSizeBox").hidden = !opts.seedvr2;
    $("enhanceAudioBox").hidden = !opts.latentsync;
    if (!opts.latentsync) $("enhanceVoice").pause();
    const [w, h, seconds] = dimensions(item);
    $("enhanceMeta").textContent = !item ? "" : [
      w && h && w + " × " + h,
      Number.isFinite(item.fps) && Number(item.fps.toFixed(2)) + " fps",
      Number.isFinite(seconds) && seconds.toFixed(2) + " 秒",
      item.has_audio === false && "无原声",
      $("enhanceVideo").error && "浏览器无法预览此文件",
    ].filter(Boolean).join(" · ");
    const issue = problem();
    $("enhanceSubmit").disabled = busy || !!issue;
    if (!busy) status(issue || summary({...opts, fps: item?.fps}));
  }

  function updateWorker(error = "") {
    if (!$("enhanceDialog").open) return;
    const available = caps(), missing = [];
    $("enhanceWorker").textContent = [available && state.colabInfo.gpu, worker()].filter(Boolean).join(" · ");
    $("enhanceTunnel").hidden = !/[./]trycloudflare\.com$/i.test(worker());
    $("enhanceCheck").disabled = !worker();
    for (const key of effects) {
      const stateLabel = $(key + "State");
      const ok = available?.[key];
      stateLabel.textContent = !available ? "待检测" : ok ? "可用" : "未就绪";
      stateLabel.className = "badge" + (!available ? "" : ok ? " ok" : " warn");
      $(key).disabled = !!available && !ok && !$(key).checked;
      const list = available?.missing?.[key];
      if (list?.length) missing.push(models[key] + " 缺少 " + list.join("、"));
    }
    $("enhanceMissing").textContent = missing.join("\n");
    update();
    if (error) status(error, true);
  }

  function changeVideo() {
    const item = source();
    setMedia($("enhanceVideo"), item && (item.file ? mediaURL("library", item.file) : mediaURL("outputs", item.local_file)));
    $("enhanceDrop").hidden = !!item;
    update();
  }

  function changeAudio() {
    const audio = state.assets.find(a => a.kind === "audio" && a.id === $("enhanceAudio").value);
    setMedia($("enhanceVoice"), audio && mediaURL("library", audio.file));
    update();
  }

  function fillSources(selection, voice = "") {
    const assets = $("enhanceAssets"), jobs = $("enhanceJobs"), audio = $("enhanceAudio");
    assets.replaceChildren();
    jobs.replaceChildren();
    audio.replaceChildren(new Option("使用视频原声", ""));
    for (const item of state.assets) {
      if (item.kind === "video") assets.appendChild(new Option(item.name, "video:" + item.id));
      if (item.kind === "audio") audio.add(new Option(item.name, item.id));
    }
    for (const job of (catalog || state.jobs).filter(videoJob)) {
      const name = [job.task, job.project_name, job.prompt?.slice(0, 26), job.local_file].filter(Boolean);
      jobs.appendChild(new Option(name.join(" · "), "job:" + job.id));
    }
    $("enhanceSource").value = selection;
    audio.value = voice;
  }

  async function openEditor(selection = "") {
    if (globalThis.studioHistory) {
      try { catalog = await studioHistory.catalog(); }
      catch (e) { return toast(e.message, "err"); }
      if ($("enhanceDialog").open) return;
    }
    for (const video of document.querySelectorAll("video.job-media")) video.pause();
    $("enhanceForm").reset();
    $("enhanceSetup").open = false;
    fillSources(selection);
    $("enhanceDialog").showModal();
    changeVideo();
    changeAudio();
    updateWorker();
  }

  function setBusy(active, message) {
    busy = active;
    $("enhanceControls").disabled = $("enhanceClose").disabled = active;
    $("enhanceSubmit").disabled = active || !!problem();
    if (active) status(message);
  }

  async function upload(file, audio = false) {
    if (!file || busy) return;
    const extensions = $(audio ? "enhanceVoiceFile" : "enhanceFile").accept.split(",");
    if (!extensions.some(ext => file.name.toLowerCase().endsWith(ext))) return status(audio ? "请选择音频文件。" : "请选择视频文件。", true);
    setBusy(true, "正在导入本地素材库…");
    try {
      const item = await importAsset(file);
      await loadAssets();
      fillSources(audio ? $("enhanceSource").value : "video:" + item.id, audio ? item.id : $("enhanceAudio").value);
      setBusy(false);
      if (audio) changeAudio();
      else changeVideo();
    } catch (error) {
      setBusy(false);
      status(error.message, true);
    }
  }

  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    const issue = problem();
    if (issue) return status(issue, true);
    const [kind, id] = $("enhanceSource").value.split(":");
    const body = {colab_url: worker(), ...options(), [kind === "job" ? "source_job_id" : "video_id"]: id};
    if (state.projectId) body.project_id = state.projectId;
    $("enhanceVideo").pause();
    $("enhanceVoice").pause();
    setBusy(true, "正在检查模型并提交到 Colab，请勿重复操作…");
    try {
      await api("/api/enhance", {method: "POST", body: JSON.stringify(body)});
      globalThis.studioHistory?.latest();
      $("enhanceDialog").close();
      toast("已提交视频增强，完成后可在任务卡对比原片。", "ok");
    } catch (error) {
      status(error.message + " 如遇断线，请先核对任务和远端队列。", true);
    } finally {
      setBusy(false);
      await loadJobs();
    }
  }

  function addActions(job, actions) {
    if (!videoJob(job)) return;
    const button = (text, handler) => {
      const control = document.createElement("button");
      control.className = "btn btn-sm btn-secondary";
      control.textContent = text;
      control.onclick = handler;
      actions.appendChild(control);
    };
    if (job.enhancement?.source_file) button("增强前后对比", () => compare(job));
    button("AI 视频增强", () => openEditor("job:" + job.id));
  }

  function assetButton(card, item) {
    const button = document.createElement("button");
    button.className = "asset-character";
    button.textContent = "AI 增强";
    button.onclick = event => {
      event.stopPropagation();
      openEditor("video:" + item.id);
    };
    card.appendChild(button);
  }

  // The enhanced video owns the timeline and audio. Seek the muted original on drift.
  function compare(job) {
    for (const video of document.querySelectorAll("video.job-media")) video.pause();
    const opts = job.enhancement;
    $("enhanceSummary").textContent = summary(opts);
    $("enhanceCompareHint").textContent = "两段视频同步播放，仅播放增强版声音。";
    $("enhancePlay").disabled = $("enhanceSeek").disabled = true;
    $("enhanceWipe").checked = false;
    $("enhanceSplit").value = "50";
    $("enhanceWipe").onchange();
    $("enhanceTime").textContent = "";
    $("enhanceSeek").value = 0;
    $("enhanceCompare").showModal();
    setMedia($("enhanceBefore"), mediaURL(opts.video_id ? "library" : "outputs", opts.source_file));
    setMedia($("enhanceAfter"), mediaURL("outputs", job.local_file));
  }

  function initComparison() {
    const pair = $("enhancePair"), dialog = $("enhanceCompare");
    const before = $("enhanceBefore"), after = $("enhanceAfter");
    const play = $("enhancePlay"), seek = $("enhanceSeek"), split = $("enhanceSplit");
    const stop = () => {
      before.pause();
      after.pause();
      play.textContent = "播放";
    };
    const updateTime = () => {
      if (!dialog.open || !Number.isFinite(after.duration)) return;
      seek.value = after.currentTime;
      $("enhanceTime").textContent = after.currentTime.toFixed(2) + " / " + after.duration.toFixed(2) + " s";
      if (!before.seeking && Math.abs(before.currentTime - after.currentTime) > 0.06) before.currentTime = after.currentTime;
    };
    before.muted = true;
    before.onloadedmetadata = after.onloadedmetadata = () => {
      if (!before.readyState || !after.readyState || !Number.isFinite(after.duration)) return;
      play.disabled = seek.disabled = false;
      seek.max = after.duration;
      updateTime();
    };
    before.onerror = after.onerror = () => {
      stop();
      play.disabled = seek.disabled = true;
      $("enhanceCompareHint").textContent = "无法读取视频，请检查原片和增强版是否仍在本地，或使用支持该视频编码的浏览器。";
    };
    after.ontimeupdate = updateTime;
    after.onended = stop;
    play.onclick = async () => {
      if (!after.paused) return stop();
      if (after.ended) after.currentTime = 0;
      before.currentTime = after.currentTime;
      play.textContent = "暂停";
      try {
        await Promise.all([before.play(), after.play()]);
      } catch (error) {
        if (!dialog.open || error.name === "AbortError") return;
        stop();
        $("enhanceCompareHint").textContent = "播放失败，请检查浏览器是否支持原片和增强版的编码。";
      }
    };
    seek.oninput = () => {
      before.currentTime = after.currentTime = Number(seek.value);
      updateTime();
    };
    split.oninput = () => pair.style.setProperty("--split", split.value + "%");
    $("enhanceWipe").onchange = () => {
      split.hidden = !$("enhanceWipe").checked;
      pair.classList.toggle("wipe", !split.hidden);
      split.oninput();
    };
    $("enhanceCompareClose").onclick = () => dialog.close();
    dialog.onclose = () => {
      stop();
      setMedia(before);
      setMedia(after);
    };
  }

  function init() {
    const dialog = $("enhanceDialog"), video = $("enhanceVideo"), voice = $("enhanceVoice");
    $("openEnhance").onclick = () => openEditor();
    $("enhanceClose").onclick = () => dialog.close();
    dialog.oncancel = event => { if (busy) event.preventDefault(); };
    dialog.onclose = () => {
      setMedia(video);
      setMedia(voice);
    };
    $("enhanceSource").onchange = changeVideo;
    $("enhanceAudio").onchange = changeAudio;
    video.onloadedmetadata = video.onerror = update;
    video.onplay = () => voice.pause();
    voice.onplay = () => video.pause();
    for (const key of [...effects, "enhanceSize"]) $(key).onchange = update;
    $("enhanceUpload").onclick = $("enhanceDrop").onclick = () => $("enhanceFile").click();
    $("enhanceVoiceUpload").onclick = () => $("enhanceVoiceFile").click();
    for (const key of ["enhanceFile", "enhanceVoiceFile"]) {
      $(key).onchange = event => {
        const file = event.target.files[0];
        event.target.value = "";
        return upload(file, key === "enhanceVoiceFile");
      };
    }
    $("enhancePreview").ondragover = event => event.preventDefault();
    $("enhancePreview").ondrop = event => {
      event.preventDefault();
      return upload(event.dataTransfer.files[0]);
    };
    $("enhanceCheck").onclick = async () => {
      if (busy || $("btnCheckColab").disabled) return;
      setBusy(true, "正在检测算力端…");
      await checkColab(true);
      setBusy(false);
      if (caps()) updateWorker();
    };
    $("enhanceForm").onsubmit = submit;
    initComparison();
  }

  return {init, updateWorker, addActions, assetButton, summary};
})();
