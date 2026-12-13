/* A timeline of immutable local sources. Ranges are always [start, end) at 24 fps. */
globalThis.studioEditing = (() => {
  const fps = 24;
  const sizes = {portrait: [720, 1280], landscape: [1280, 720], portrait_hd: [1080, 1920],
    landscape_hd: [1920, 1080], square: [1080, 1080]};
  const field = name => $("edit" + name);
  const seconds = frames => String(Number((frames / fps).toFixed(3)));
  const key = source => source.source + ":" + source.id;
  const request = (path, data) => api("/api/editing/" + path, {method: "POST", body: JSON.stringify(data)});
  const ref = ({source, id}) => ({source, id});
  const range = ({source, id, stamp, start, end, muted}) => ({source, id, stamp, start, end, muted});
  const drafts = new Map();
  let dialog, video, projectId, storageKey, busy = false;
  let clips = [], selected = 0, choices = [];
  let playing = "", tick, playback = 0;

  function message(text, error = false) {
    field("Status").textContent = text;
    field("Status").classList.toggle("error", error);
  }

  function recipe() {
    return {title: field("Title").value, canvas: field("Canvas").value, fit: field("Fit").value,
      subtitles: field("Subs").checked, clips: clips.map(range)};
  }

  function save() {
    const data = recipe();
    drafts.set(storageKey, data);
    try { sessionStorage.setItem(storageKey, JSON.stringify(data)); }
    catch { message("浏览器无法暂存剪辑，刷新前请先导出。", true); }
  }

  function saved() {
    if (drafts.has(storageKey)) return drafts.get(storageKey);
    try {
      const data = JSON.parse(sessionStorage.getItem(storageKey));
      if (Array.isArray(data?.clips) && data.clips.length <= 16) return data;
    } catch { /* A restricted browser can still use the in-memory editor. */ }
  }

  function dimensions() {
    const first = clips[0];
    return sizes[field("Canvas").value] || (first && !first.missing
      ? [first.width + first.width % 2, first.height + first.height % 2] : null);
  }

  function layout() {
    const [w, h] = dimensions() || [16, 9];
    field("Frame").style.aspectRatio = w + "/" + h;
    field("Frame").style.width = "min(100%, " + (100 * w / h) + "cqh)";
    video.style.objectFit = field("Fit").value;
  }

  function cursor(frame) {
    const c = clips[selected];
    field("Seek").value = frame;
    field("Time").textContent = seconds(frame) + " / " + seconds(c?.frames || 0) + " 秒";
    const disabled = !c || c.missing || !!video.error;
    field("In").disabled = field("Out").disabled = field("Play").disabled = field("Seek").disabled = disabled;
    field("Split").disabled = disabled || clips.length >= 16 || frame <= c.start || frame >= c.end;
  }

  function stop() {
    ++playback;
    playing = "";
    cancelAnimationFrame(tick);
    video.pause();
    field("Play").textContent = "播放选段";
    field("Sequence").textContent = "从头连播";
  }

  function seek(frame) {
    cursor(frame);
    if (video.src && !video.error) video.currentTime = frame / fps;
  }

  function previewError() {
    stop();
    field("Frame").hidden = true;
    field("Placeholder").hidden = false;
    field("Placeholder").textContent = "浏览器无法预览此视频，仍可输入起止秒数后导出。";
    cursor(clips[selected]?.start || 0);
  }

  function showClip() {
    const c = clips[selected];
    const valid = c && !c.missing;
    field("Trim").disabled = !valid;
    field("Frame").hidden = !valid;
    field("Placeholder").hidden = !!valid;
    field("Placeholder").textContent = c ? "来源丢失或已变化，请移除此段并重新添加。" : "选择已有视频或导入本机视频";
    field("Start").value = valid ? seconds(c.start) : "";
    field("End").value = valid ? seconds(c.end) : "";
    field("Seek").max = valid ? c.frames : 0;
    field("Mute").disabled = !c?.has_audio;
    field("Mute").checked = !!c?.muted;
    if (!valid) {
      video.removeAttribute("src");
      video.load();
      cursor(0);
      return;
    }
    if (video.getAttribute("src") !== c.url) video.src = c.url;
    video.muted = c.muted;
    if (video.error) return previewError();
    seek(c.start);
  }

  function play(mode) {
    const c = clips[selected];
    if (!c || c.missing || video.error) return;
    stop();
    const token = playback;
    playing = mode;
    if (mode === "sequence" || +field("Seek").value < c.start || +field("Seek").value >= c.end) seek(c.start);
    field("Play").textContent = "暂停";
    if (mode === "sequence") field("Sequence").textContent = "暂停连播";
    const advance = () => {
      if (token !== playback) return;
      if (video.ended || video.currentTime * fps >= c.end) {
        stop();
        cursor(c.end);
        video.currentTime = (c.end - 1) / fps;
        if (mode === "sequence" && selected + 1 < clips.length) {
          choose(selected + 1);
          play("sequence");
        }
      } else {
        cursor(Math.floor(video.currentTime * fps));
        tick = requestAnimationFrame(advance);
      }
    };
    video.play().then(advance).catch(() => {
      if (token === playback) {
        stop();
        message("播放失败，请单独播放该段或输入秒数后导出。", true);
      }
    });
  }

  function button(label, title, action, disabled = false) {
    const node = document.createElement("button");
    node.textContent = label;
    node.title = title;
    node.setAttribute("aria-label", title);
    node.onclick = action;
    node.disabled = disabled;
    return node;
  }

  function rows() {
    const list = field("List"), track = field("Track");
    list.replaceChildren();
    track.replaceChildren();
    clips.forEach((c, i) => {
      const el = document.createElement("div");
      el.className = "edit-row" + (i === selected ? " current" : "");
      const name = c.missing ? "来源失效 · 请重新添加" : c.title;
      const title = "第 " + (i + 1) + " 段 · " + name;
      const select = button("", title, () => choose(i));
      const number = document.createElement("b"), text = document.createElement("span"), meta = document.createElement("small");
      number.textContent = String(i + 1).padStart(2, "0");
      text.textContent = name;
      meta.textContent = seconds(c.start) + " – " + seconds(c.end) + " 秒 · " + seconds(c.end - c.start) + " 秒"
        + (c.missing ? "" : !c.has_audio ? " · 无声" : c.muted ? " · 静音" : "") + (c.has_subtitles ? " · SRT" : "");
      select.append(number, text, meta);
      select.setAttribute("aria-pressed", String(i === selected));
      el.append(select, button("↑", "上移第 " + (i + 1) + " 段", () => move(i, i - 1), i === 0),
        button("↓", "下移第 " + (i + 1) + " 段", () => move(i, i + 1), i === clips.length - 1),
        button("移除", "移除第 " + (i + 1) + " 段", () => {
          clips.splice(i, 1);
          choose(selected - (i < selected ? 1 : 0));
        }));
      list.appendChild(el);
      const segment = button(String(i + 1), "定位" + title, () => choose(i));
      segment.style.flex = (c.end - c.start) + " 1 0%";
      segment.className = i === selected ? "current" : "";
      track.appendChild(segment);
    });
    const row = list.children[selected];
    if (row && row.offsetTop < list.scrollTop) list.scrollTop = row.offsetTop;
    if (row && row.offsetTop + row.offsetHeight > list.scrollTop + list.clientHeight)
      list.scrollTop = row.offsetTop + row.offsetHeight - list.clientHeight;
  }

  function summary() {
    layout();
    const frames = clips.reduce((sum, c) => sum + c.end - c.start, 0);
    const size = dimensions();
    const missing = clips.some(c => c.missing);
    const error = missing ? "有来源失效，请移除后重新添加。"
      : frames > 600 * fps ? "总时长超过 10 分钟，请缩短选段。"
      : size && (Math.max(...size) > 4096 || size[0] * size[1] > 4096 * 2160) ? "首段尺寸过大，请选择固定画幅。" : "";
    field("Total").textContent = clips.length ? "总长 " + seconds(frames) + " 秒 · " + (size ? size.join(" × ") + " · " : "") + "24 fps" : "最多 16 段 · 总长 10 分钟以内";
    field("Count").textContent = "片段顺序 · " + clips.length + " / 16";
    field("Export").disabled = busy || !clips.length || !!error;
    field("Sequence").disabled = !clips.length || missing;
    field("Clear").disabled = !clips.length;
    field("Add").disabled = !choices.length || clips.length >= 16;
    field("Import").disabled = clips.length >= 16;
    field("Help").textContent = clips.some(c => c.burn)
      ? "已有字幕烧录在画面上，无法移除。保留 SRT 可单独下载。"
      : "自动对齐已有字幕。导出后可在「后期成片」加字幕、配乐。";
    message(error || "在当前标签页暂存。导出保留原片，可从成片卡重新剪辑。", !!error);
  }

  function choose(index) {
    stop();
    selected = Math.max(0, Math.min(index, clips.length - 1));
    rows();
    showClip();
    summary();
    save();
  }

  function move(from, to) {
    clips.splice(to, 0, clips.splice(from, 1)[0]);
    choose(to);
  }

  function trim(bound, value) {
    const c = clips[selected];
    const frame = Math.round(Number(value) * fps);
    if (value === "" || Number(value) < 0 || !Number.isFinite(frame) || frame > c.frames ||
        (bound === "start" ? frame >= c.end : frame <= c.start)) {
      choose(selected);
      return message("起点须早于终点，范围为 0 到 " + seconds(c.frames) + " 秒，至少保留一帧。", true);
    }
    c[bound] = frame;
    choose(selected);
    seek(frame);
  }

  async function refreshSources() {
    choices = (await api("/api/editing/sources")).sources;
    const select = field("Source");
    select.replaceChildren();
    const groups = new Map();
    for (const item of choices) {
      const label = item.source === "asset" ? "素材库" : projectId && item.project_id === projectId ? "当前项目" : "本机成片";
      if (!groups.has(label)) {
        const group = document.createElement("optgroup");
        group.label = label;
        groups.set(label, group);
      }
      const name = (item.project_name ? item.project_name + " · " : "") + item.title;
      groups.get(label).appendChild(new Option(name + " · " + item.id.slice(-6), key(item)));
    }
    for (const name of ["当前项目", "本机成片", "素材库"]) if (groups.has(name)) select.appendChild(groups.get(name));
    if (!choices.length) select.add(new Option("暂时没有视频，请先导入", ""));
    select.disabled = !choices.length;
  }

  async function run(text, action) {
    if (busy) return;
    stop();
    busy = field("Controls").disabled = field("Export").disabled = true;
    message(text);
    try { await action(); }
    catch (e) {
      if (dialog.open) message(e.message, true);
      else toast(e.message, "err");
    } finally {
      busy = field("Controls").disabled = false;
      if (dialog.open) {
        const status = field("Status"), current = status.textContent, error = status.classList.contains("error");
        summary();
        if (error) message(current, true);
      }
    }
  }

  async function open(reuse) {
    if (busy) return toast("正在处理本地剪辑，完成后可再次打开。");
    projectId = state.projectId;
    storageKey = "h3.edit.v1." + (projectId || "local");
    const draft = saved();
    if (reuse && draft?.clips.length && JSON.stringify(draft) !== JSON.stringify(reuse)
        && !confirm("用这条成片的剪辑设置替换当前标签页的剪辑草稿？已导出的视频会保留。")) return;
    const data = reuse || draft;
    field("Project").textContent = projectId ? "导出到当前项目 · " + $("currentProjectName").textContent : "仅在本机处理 · 未关联项目";
    field("Canvas").value = data?.canvas || "original";
    field("Fit").value = data?.fit || "contain";
    field("Subs").checked = data?.subtitles ?? true;
    field("Title").value = data?.title || "";
    clips = [];
    selected = 0;
    choices = [];
    rows();
    showClip();
    summary();
    dialog.showModal();
    return run("正在核对本机视频…", async () => {
      try { await refreshSources(); }
      catch (error) {
        // Never let a failed read replace a saved timeline with an empty one.
        dialog.close();
        throw error;
      }
      const cache = new Map();
      for (const item of data?.clips || []) {
        if (!cache.has(key(item))) {
          try { cache.set(key(item), (await request("prepare", ref(item))).clip); }
          catch { cache.set(key(item), null); }
        }
        const c = cache.get(key(item));
        clips.push(c && c.stamp === item.stamp ? {...c, ...range(item)} : {...range(item), missing: true});
      }
      choose(0);
    });
  }

  async function add(item) {
    if (!item || clips.length >= 16) return;
    const c = (await request("prepare", ref(item))).clip;
    clips.push({...c, start: 0, end: c.frames, muted: false});
    choose(clips.length - 1);
  }

  function init() {
    dialog = field("Dialog");
    video = field("Video");
    field("Open").onclick = () => open();
    $("guideEdit").onclick = () => {
      $("guideDialog").close();
      return open();
    };
    dialog.onclose = () => {
      stop();
      video.removeAttribute("src");
      video.load();
    };
    video.onerror = () => { if (video.getAttribute("src")) previewError(); };
    document.addEventListener?.("visibilitychange", () => { if (document.hidden && playing) stop(); });
    field("Add").onclick = () => run("正在读取视频…", () => add(choices.find(c => key(c) === field("Source").value)));
    field("Import").onclick = () => field("File").click();
    field("File").onchange = () => {
      const file = field("File").files[0];
      field("File").value = "";
      if (!file) return;
      if (!/\.(mp4|mov|webm|mkv|avi)$/i.test(file.name)) return message("请选择 MP4、MOV、WebM、MKV 或 AVI 视频。", true);
      return run("正在导入视频到素材库…", async () => {
        const asset = await importAsset(file);
        await Promise.all([loadAssets(), refreshSources()]);
        field("Source").value = "asset:" + asset.id;
        await add({source: "asset", id: asset.id});
      });
    };
    field("Play").onclick = () => playing ? stop() : play("clip");
    field("Sequence").onclick = () => {
      if (playing === "sequence") return stop();
      choose(0);
      play("sequence");
    };
    field("Seek").oninput = () => { stop(); seek(+field("Seek").value); };
    field("In").onclick = () => trim("start", seconds(+field("Seek").value));
    field("Out").onclick = () => trim("end", seconds(+field("Seek").value));
    field("Start").onchange = () => trim("start", field("Start").value);
    field("End").onchange = () => trim("end", field("End").value);
    field("Split").onclick = () => {
      const c = clips[selected], cut = +field("Seek").value;
      if (!c || cut <= c.start || cut >= c.end || clips.length >= 16) return;
      clips.splice(selected, 1, {...c, end: cut}, {...c, start: cut});
      choose(selected + 1);
    };
    field("Mute").onchange = () => {
      video.muted = clips[selected].muted = field("Mute").checked;
      rows();
      save();
    };
    field("Reset").onclick = () => {
      const c = clips[selected];
      c.start = 0;
      c.end = c.frames;
      choose(selected);
    };
    field("Clear").onclick = () => {
      if (!confirm("清空当前剪辑的所有片段？素材和已导出的成片会保留。")) return;
      clips = [];
      choose(0);
    };
    field("Canvas").onchange = field("Fit").onchange = () => { summary(); save(); };
    field("Title").oninput = field("Subs").onchange = save;
    field("Export").onclick = () => run("正在用本机 FFmpeg 导出，完成后会出现在「任务与成品」。", async () => {
      const data = recipe();
      if (projectId) data.project_id = projectId;
      await request("export", data);
      if (dialog.open) dialog.close();
      await loadJobs();
      if (projectId === state.projectId) {
        globalThis.studioUI?.pane("jobs");
        $("jobList").scrollTop = 0;
      }
      toast("剪辑已导出。点「后期成片」可继续加字幕或音乐。", "ok");
    });
  }

  function addActions(job, actions) {
    if (job.mode !== "edit" || !job.edit_recipe?.clips?.length) return;
    const reopen = button("重新剪辑", "重新剪辑", () => open(job.edit_recipe));
    reopen.className = "btn btn-sm btn-secondary";
    actions.appendChild(reopen);
  }

  return {init, addActions};
})();
