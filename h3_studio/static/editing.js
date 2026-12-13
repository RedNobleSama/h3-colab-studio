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
  let dialog, video, projectId, busy = false;
  let invalid = false;
  const undo = [], redo = [];
  let clips = [], selected = 0, choices = [];
  let details = [], shotRequest = null;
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
    globalThis.studioEditDrafts.schedule(recipe());
  }

  function hideScan() {
    field("Seams").hidden = true;
    field("Matches").replaceChildren();
  }

  function snapshot() {
    return {clips: clips.map(c => ({...c})), index: selected};
  }

  function remember() {
    undo.push(snapshot());
    if (undo.length > 30) undo.shift();
    redo.length = 0;
    hideScan();
  }

  function step(from, to) {
    if (!dialog.open || busy || invalid || !from.length) return false;
    to.push(snapshot());
    const entry = from.pop();
    hideScan();
    clips = entry.clips;
    choose(entry.index);
    return true;
  }

  function shortcut(event) {
    if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey === event.metaKey) return;
    const target = event.target;
    if (target.isContentEditable || target.closest("input, textarea, select") || target.closest("dialog") !== dialog) return;
    const key = event.key.toLowerCase();
    const forward = key === "z" ? event.shiftKey : key === "y" && event.ctrlKey && !event.shiftKey;
    if (key !== "z" && !forward) return;
    if (forward ? step(redo, undo) : step(undo, redo)) event.preventDefault();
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
    const disabled = invalid || !c || c.missing || !!video.error;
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
    field("Placeholder").textContent = c ? "第 " + (selected + 1) + " 段 · " + seconds(c.start) + " – " + seconds(c.end) + " 秒" : "选择已有视频或导入本机视频";
    field("Recovery").hidden = !c?.missing;
    field("Reason").textContent = c?.missing || "";
    field("Replace").textContent = c?.missing ? "重新关联" : "替换当前段";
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

  function play(mode, preview = null) {
    const c = clips[selected];
    if (!c || c.missing || video.error) return;
    stop();
    const token = playback;
    playing = mode;
    const end = preview?.end ?? c.end;
    if (preview) seek(preview.start);
    else if (mode === "sequence" || +field("Seek").value < c.start || +field("Seek").value >= c.end) seek(c.start);
    field("Play").textContent = "暂停";
    if (mode === "sequence") field("Sequence").textContent = "暂停连播";
    const advance = () => {
      if (token !== playback) return;
      if (video.ended || video.currentTime * fps >= end) {
        stop();
        cursor(end);
        video.currentTime = (end - 1) / fps;
        if (preview?.next) {
          choose(selected + 1);
          play("seam", preview.next);
        } else if (mode === "sequence" && selected + 1 < clips.length) {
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

  // Ranges are in the original file's timebase, even after a split or a move.
  // Never infer a shot from its position in the user's current edit.
  function sourceShot(c) {
    if (c?.source !== "job" || c.missing) return null;
    const job = (globalThis.studioHistory ? details : state.jobs)?.find(j => j.id === c.id);
    if (!job?.segmented || job.status !== "done" || !job.segments?.length) return null;
    let end = job.extend?.frames || 0;
    if (c.end <= end) return {job, index: -1};
    let shot = null;
    for (const [index, part] of job.segments.entries()) {
      if (!Number.isInteger(part.frames) || part.frames < 1) return null;
      const start = end;
      end += part.frames;
      if (c.start >= start && c.end <= end) shot = {job, index, part, start, end};
    }
    return end === c.frames ? shot : null;
  }

  function shotLabel(c) {
    const shot = sourceShot(c);
    if (!shot) return c.title;
    if (shot.index < 0) return "延伸原片 · " + c.title;
    const revised = shot.job.retake_only && shot.job.retake_from === shot.index &&
      shot.part.file !== shot.job.original_take_file;
    return "分镜 " + (shot.index + 1) + (revised ? " · 重拍版 · " : " · ") + (shot.part.prompt || c.title);
  }

  function newTakes({job, index, part}) {
    return (globalThis.studioHistory ? details : state.jobs).filter(j => j.retake_only && j.parent_id === job.id && j.retake_from === index &&
      j.status === "done" && j.local_file && j.original_take_file === part.file &&
      j.segments?.[index]?.file && j.segments[index].file !== part.file);
  }

  function refreshRetakes() {
    if (!dialog?.open) return;
    if (globalThis.studioHistory) {
      const ids = [...new Set(clips.filter(c => c.source === "job" && !c.missing).map(c => c.id))].sort();
      const stamp = JSON.stringify([studioHistory.info()?.revision, ids]);
      if (!ids.length) { details = []; shotRequest = null; }
      else if (shotRequest?.stamp !== stamp) {
        const request = shotRequest = {stamp};
        studioHistory.details({ids, retakes:true}).then(records => {
          if (!dialog.open || request !== shotRequest) return;
          const changed = details.map(j => j.id).join() !== records.map(j => j.id).join();
          details = records;
          if (changed) rows();
          refreshRetakes();
        }).catch(e => {
          if (request === shotRequest) {
            shotRequest = null;
            message("分镜暂时无法读取，剪辑草稿仍可使用。" + e.message, true);
          }
        });
      }
    }
    const shot = sourceShot(clips[selected]);
    field("Shot").hidden = !shot?.part?.file || !globalThis.studioReview?.openSingle;
    if (field("Shot").hidden) return;
    const versions = newTakes(shot), select = field("Version");
    field("ShotInfo").hidden = versions.length > 0;
    field("ShotInfo").textContent = field("Retake").title =
      `分镜 ${shot.index + 1} · 重拍完整 ${seconds(shot.part.frames)} 秒 · 需 GPU`;
    field("Retake").textContent = versions.length ? "再拍一版" : "单段重拍";
    field("Versions").hidden = !versions.length;
    field("Retake").disabled = field("UseVersion").disabled = select.disabled = invalid;
    if (versions.length === select.children.length && versions.every((j, i) => select.children[i].value === j.id)) return;
    const previous = select.value;
    select.replaceChildren();
    for (const job of versions) {
      const prompt = job.segments[shot.index].prompt || "已审核";
      select.add(new Option("新版 " + job.id.slice(-6) + " · " + prompt.slice(0, 50), job.id));
    }
    select.value = versions.some(j => j.id === previous) ? previous : versions[0]?.id || "";
  }

  async function retake() {
    const shot = sourceShot(clips[selected]);
    if (invalid || !shot?.part?.file) return;
    if (!await globalThis.studioEditDrafts.flush()) throw new Error("请先解决上方的草稿保存问题，剪辑保留在本页。");
    if (!dialog.open) return;
    if (!globalThis.studioReview.openSingle(shot.job, shot.index)) throw new Error("分镜记录已变化，请刷新后重试。");
    dialog.close();
  }

  async function useVersion() {
    const old = clips[selected], shot = sourceShot(old);
    if (invalid || !shot?.part?.file) return;
    const job = newTakes(shot).find(j => j.id === field("Version").value);
    if (!job) throw new Error("此版暂不可用，请重新选择。");
    const {clip, recipe} = await request("storyboard", {id: job.id});
    const part = recipe.clips[shot.index + (job.extend ? 1 : 0)];
    if (clip.id !== job.id || part?.start !== shot.start || part.end !== shot.end || clip.frames !== old.frames)
      throw new Error("新版的分镜切点与原片不一致，请手动核对。");
    if (!dialog.open) return;
    const note = old.has_subtitles && !clip.has_subtitles ? "新版不含原片的字幕。" : "";
    if (!confirm(`用重拍版 ${job.id.slice(-6)} 替换当前选段？保留切点和静音设置，其他选段保持不变。${note}`)) return;
    remember();
    clips[selected] = {...clip, start: old.start, end: old.end, muted: old.muted};
    choose(selected);
    field("Frame").scrollIntoView({block: "nearest"});
  }

  function rows() {
    const list = field("List"), track = field("Track");
    list.replaceChildren();
    track.replaceChildren();
    clips.forEach((c, i) => {
      const el = document.createElement("div");
      el.className = "edit-row" + (i === selected ? " current" : "");
      const name = c.missing ? (c.title || "待恢复来源") + " · 需核对" : shotLabel(c);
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
          remember();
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
    const error = invalid ? "起点须早于终点且不能超出原片，至少保留一帧。请修正或撤销输入。"
      : missing ? "有来源失效或读取失败。选中该段重试，或从上方选择视频重新关联。"
      : frames > 600 * fps ? "总时长超过 10 分钟，请缩短选段。"
      : size && (Math.max(...size) > 4096 || size[0] * size[1] > 4096 * 2160) ? "首段尺寸过大，请选择固定画幅。" : "";
    field("Total").textContent = clips.length ? "总长 " + seconds(frames) + " 秒 · " + (size ? size.join(" × ") + " · " : "") + "24 fps" : "最多 16 段 · 总长 10 分钟以内";
    field("Count").textContent = "片段顺序 · " + clips.length + " / 16";
    refreshRetakes();
    field("Export").disabled = busy || !clips.length || !!error;
    field("Copy").disabled = busy || !clips.length || !!invalid;
    field("History").disabled = busy || invalid;
    field("Sequence").disabled = !clips.length || missing || invalid;
    field("Replace").disabled = !choices.length || !clips.length || invalid;
    field("Scan").disabled = !!error || clips.length < 2;
    field("Undo").disabled = !undo.length || invalid;
    field("Redo").disabled = !redo.length || invalid;
    field("Revert").hidden = !invalid;
    field("Hint").hidden = invalid;
    field("List").inert = field("Track").inert = field("Seams").inert = invalid;
    field("Mute").disabled = invalid || !clips[selected]?.has_audio;
    field("Clear").disabled = !clips.length || invalid;
    field("Add").disabled = invalid || !choices.length || clips.length >= 16;
    field("Import").disabled = invalid || clips.length >= 16;
    field("Help").textContent = clips.some(c => c.burn)
      ? "已有字幕烧录在画面上，无法移除。保留 SRT 可单独下载。"
      : "自动对齐已有字幕。导出后可在「后期成片」加字幕、配乐。";
    message(error || "导出保留原片，可关掉窗口，在「任务与成品」查看进度。", !!error);
  }

  function choose(index) {
    stop();
    invalid = false;
    selected = Math.max(0, Math.min(index, clips.length - 1));
    rows();
    showClip();
    summary();
    save();
    // Rebuilt rows and newly disabled buttons can leave keyboard focus on the page.
    if (document.activeElement === document.body) dialog.focus?.({preventScroll: true});
  }

  function move(from, to) {
    remember();
    clips.splice(to, 0, clips.splice(from, 1)[0]);
    choose(to);
  }

  function bounds() {
    const c = clips[selected];
    const a = field("Start").value, b = field("End").value;
    const start = Math.round(Number(a) * fps), end = Math.round(Number(b) * fps);
    if (!c || a === "" || b === "" || !(Number(a) >= 0 && start < end && end <= c.frames)) return null;
    return {start, end};
  }

  function validateTrim() {
    stop();
    invalid = !bounds();
    cursor(+field("Seek").value);
    summary();
  }

  function trim(bound) {
    const c = clips[selected], next = bounds();
    if (!next) return validateTrim();
    if (next.start !== c.start || next.end !== c.end) {
      remember();
      Object.assign(c, next);
    }
    choose(selected);
    seek(c[bound]);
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
    if (busy) return false;
    stop();
    busy = field("Controls").disabled = field("Export").disabled = field("Copy").disabled = field("History").disabled = true;
    message(text);
    try { await action(); return true; }
    catch (e) {
      if (dialog.open) message(e.message, true);
      else toast(e.message, "err");
      return false;
    } finally {
      busy = field("Controls").disabled = false;
      if (dialog.open) {
        const status = field("Status"), current = status.textContent, error = status.classList.contains("error");
        summary();
        if (error) message(current, true);
      }
    }
  }

  function recover(item, c) {
    const listed = choices.find(source => key(source) === key(item));
    const missing = !c && !listed ? "素材不在本机列表中，请选择视频重新关联。"
      : !c ? "暂时读不到视频，切点和静音已保留。"
      : c.stamp !== item.stamp ? "视频或字幕已变化，确认内容后可重新关联。"
      : c.frames < item.end ? "当前视频长度不足，请选择更长的视频。" : "";
    return missing ? {...range(item), missing, title: c?.title || listed?.title} : {...c, ...range(item)};
  }

  async function restore(data, prepared) {
    const cache = new Map();
    if (prepared) cache.set(key(prepared), prepared);
    const restored = [];
    for (const item of data?.clips || []) {
      if (!cache.has(key(item))) {
        try { cache.set(key(item), (await request("prepare", ref(item))).clip); }
        catch { cache.set(key(item), null); }
      }
      restored.push(recover(item, cache.get(key(item))));
    }
    if (!dialog.open) throw new Error("已关闭剪辑，保留原草稿。");
    clips = restored;
    undo.length = redo.length = 0;
    hideScan();
    field("Canvas").value = data?.canvas || "original";
    field("Fit").value = data?.fit || "contain";
    field("Subs").checked = data?.subtitles ?? true;
    field("Title").value = data?.title || "";
    choose(0);
  }

  async function open(reuse, seriesId) {
    if (busy) return toast("正在处理本地剪辑，完成后可再次打开。");
    projectId = state.projectId;
    field("Project").textContent = projectId ? "当前项目 · " + $("currentProjectName").textContent : "未关联项目";
    clips = [];
    selected = 0;
    choices = [];
    invalid = false;
    undo.length = redo.length = 0;
    hideScan();
    rows();
    showClip();
    summary();
    dialog.showModal();
    return run("正在核对本机视频…", async () => {
      try {
        const draft = await globalThis.studioEditDrafts.load(projectId, data =>
          run("正在读取最新草稿…", async () => {
            await refreshSources();
            await restore(data);
          }));
        await refreshSources();
        const split = seriesId && await request("storyboard", {id: seriesId});
        const replacement = split?.recipe || reuse;
        if (!dialog.open) return;
        if (replacement && draft?.clips.length && JSON.stringify(draft) !== JSON.stringify(replacement)
            && !confirm("用这条成片的片段替换当前剪辑草稿？已导出的视频会保留。")) {
          dialog.close();
          return;
        }
        await restore(replacement || draft, split?.clip);
      } catch (error) {
        // Never let a failed read replace a saved timeline with an empty one.
        dialog.close();
        throw error;
      }
    });
  }

  async function reconnect(retry) {
    const old = clips[selected];
    if (!old || invalid) return;
    const source = retry ? old : choices.find(c => key(c) === field("Source").value);
    if (!source) return;
    if (retry) await refreshSources();
    const c = (await request("prepare", ref(source))).clip;
    if (retry && c.stamp !== old.stamp) {
      field("Source").value = key(c);
      throw new Error("来源已变化，已在上方选中新版。核对后点「重新关联」。");
    }
    if (old.missing && c.frames < old.end) throw new Error("视频短于原终点 " + seconds(old.end) + " 秒，请换一条更长的视频。");
    const description = old.missing ? "保留原切点和静音设置" : "使用新视频的完整时长，保留静音设置";
    if (!retry && !confirm("用「" + c.title + "」替换第 " + (selected + 1) + " 段？" + description + "。")) return;
    remember();
    clips[selected] = {...c, start: old.missing ? old.start : 0, end: old.missing ? old.end : c.frames, muted: old.muted};
    choose(selected);
  }

  function startPreview(index, mode, preview) {
    choose(index);
    // On narrow screens playback controls sit below the player. Scroll only on
    // the initial click so switching clips never interrupts the user's scroll.
    field("Frame").scrollIntoView({block: "nearest"});
    play(mode, preview);
  }

  function previewSeam(index, skip) {
    const left = clips[index - 1], right = clips[index], start = right.start + skip;
    startPreview(index - 1, "seam", {start: Math.max(left.start, left.end - 2 * fps), end: left.end,
      next: {start, end: Math.min(right.end, start + 2 * fps)}});
  }

  async function scan() {
    const {seams} = await request("scan", {clips: clips.map(range)});
    const hits = seams.filter(s => s.frames > 0);
    const skipped = seams.filter(s => s.frames == null).length;
    hideScan();
    field("Seams").hidden = false;
    field("ScanNote").textContent = (hits.length ? hits.length + " 处疑似重复 · 请预览" :
      skipped === seams.length ? "未能检查接缝" : "已检查的接缝未发现明显重复") +
      (skipped ? " · " + skipped + " 处无法检查" : "");
    for (const {right, frames, can_trim} of hits) {
      const row = document.createElement("div");
      row.className = "edit-line";
      const label = document.createElement("span");
      const context = "第 " + right + "、" + (right + 1) + " 段";
      label.textContent = right + " → " + (right + 1) + " · " + seconds(frames) + " 秒";
      row.append(label, button("原接缝", "播放" + context + "原接缝", () => previewSeam(right, 0)));
      if (can_trim) {
        row.append(button("去重预览", "预览" + context + "去重效果", () => previewSeam(right, frames)),
          button("裁掉重复", "裁掉第 " + (right + 1) + " 段开头重复画面", () => {
            remember();
            clips[right].start += frames;
            choose(right);
            message("已裁去第 " + (right + 1) + " 段开头 " + seconds(frames) + " 秒及对应音频。可撤销或再次检查。");
          }));
      } else {
        const note = document.createElement("span");
        note.textContent = "整段相似，请手动核对";
        row.append(note);
      }
      field("Matches").appendChild(row);
    }
    field("Seams").scrollIntoView?.({block: "nearest"});
  }

  async function add(item) {
    if (!item || clips.length >= 16) return;
    const c = (await request("prepare", ref(item))).clip;
    remember();
    clips.push({...c, start: 0, end: c.frames, muted: false});
    choose(clips.length - 1);
  }

  function initCopy() {
    const copy = field("CopyDialog"), input = field("CopyName"), error = field("CopyError");
    const submit = field("CopySubmit"), cancel = field("CopyCancel");
    field("Copy").onclick = () => {
      stop();
      input.value = field("Title").value.trim() || $("projectName").value.trim() || "我的剪辑";
      error.textContent = "";
      copy.showModal();
      input.select?.();
    };
    copy.oncancel = event => { if (submit.disabled) event.preventDefault(); };
    cancel.onclick = () => copy.close();
    field("CopyForm").onsubmit = async event => {
      event.preventDefault();
      if (submit.disabled) return;
      const name = input.value.trim();
      if (!name) {
        error.textContent = "请填写新项目名称。";
        return;
      }
      error.textContent = "";
      submit.disabled = input.disabled = cancel.disabled = true;
      try {
        await globalThis.studioProjects.createWithEdit(name, recipe());
        copy.close();
        dialog.close();
        $("projectDialog").showModal();
      } catch (e) {
        error.textContent = e.message;
      } finally {
        submit.disabled = input.disabled = cancel.disabled = false;
      }
    };
  }

  function init() {
    dialog = field("Dialog");
    video = field("Video");
    initCopy();
    field("History").onclick = () => {
      stop();
      return globalThis.studioEditHistory.open();
    };
    field("Open").onclick = () => open();
    $("guideEdit").onclick = () => {
      $("guideDialog").close();
      return open();
    };
    dialog.onclose = () => {
      shotRequest = null;
      details = [];
      stop();
      void globalThis.studioEditDrafts.flush();
      video.removeAttribute("src");
      video.load();
    };
    video.onerror = () => { if (video.getAttribute("src")) previewError(); };
    document.addEventListener?.("visibilitychange", () => { if (document.hidden && playing) stop(); });
    field("Add").onclick = () => run("正在读取视频…", () => add(choices.find(c => key(c) === field("Source").value)));
    field("Retry").onclick = () => run("正在重试原视频…", () => reconnect(true));
    field("Replace").onclick = () => run("正在读取替换视频…", () => reconnect(false));
    field("Retake").onclick = () => run("正在保存剪辑草稿…", retake);
    field("UseVersion").onclick = () => run("正在核对新版切点…", useVersion);
    field("Scan").onclick = () => run("正在本机逐个检查接缝…", scan);
    field("DismissScan").onclick = hideScan;
    field("Undo").onclick = () => step(undo, redo);
    field("Redo").onclick = () => step(redo, undo);
    dialog.onkeydown = shortcut;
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
      startPreview(0, "sequence");
    };
    field("Seek").oninput = () => { stop(); seek(+field("Seek").value); };
    for (const [button, name] of [["In", "Start"], ["Out", "End"]]) {
      field(button).onclick = () => {
        field(name).value = seconds(+field("Seek").value);
        trim(name.toLowerCase());
      };
      field(name).oninput = validateTrim;
      field(name).onchange = () => trim(name.toLowerCase());
    }
    field("Revert").onclick = () => choose(selected);
    field("Split").onclick = () => {
      const c = clips[selected], cut = +field("Seek").value;
      if (!c || cut <= c.start || cut >= c.end || clips.length >= 16) return;
      remember();
      clips.splice(selected, 1, {...c, end: cut}, {...c, start: cut});
      choose(selected + 1);
    };
    field("Mute").onchange = () => {
      remember();
      video.muted = clips[selected].muted = field("Mute").checked;
      rows();
      summary();
      save();
    };
    field("Reset").onclick = () => {
      const c = clips[selected];
      if (c.start !== 0 || c.end !== c.frames) remember();
      c.start = 0;
      c.end = c.frames;
      choose(selected);
    };
    field("Clear").onclick = () => {
      if (!confirm("清空当前剪辑的所有片段？素材和已导出的成片会保留。")) return;
      remember();
      clips = [];
      choose(0);
    };
    field("Canvas").onchange = field("Fit").onchange = () => { summary(); save(); };
    field("Title").oninput = field("Subs").onchange = save;
    field("Export").onclick = () => {
      if (invalid || field("Export").disabled) return;
      const current = bounds();
      if (!current) return validateTrim();
      if (current.start !== clips[selected].start || current.end !== clips[selected].end) trim("end");
      if (field("Export").disabled) return;
      return run("正在加入本地导出队列…", async () => {
        const data = recipe();
        if (projectId) data.project_id = projectId;
        await globalThis.studioEditQueue.submit(data);
        const visible = dialog.open;
        if (visible) dialog.close();
        if (visible && projectId === state.projectId) {
          globalThis.studioHistory?.latest();
          globalThis.studioUI?.pane("jobs");
          $("jobList").scrollTop = 0;
        }
        toast("已加入本地导出队列，可在「任务与成品」查看进度。", "ok");
      });
    };
  }

  function addActions(job, actions) {
    if (job.segmented && job.status === "done" && job.local_file && job.segments?.length) {
      const split = button("按分镜剪辑", "按分镜剪辑", () => open(null, job.id));
      split.className = "btn btn-sm btn-secondary";
      actions.appendChild(split);
    }
    if (job.mode !== "edit" || !(job.edit_count || job.edit_recipe?.clips?.length)) return;
    const reopen = button("重新剪辑", "重新剪辑", () => job.summary
      ? studioHistory.open(job, reopen, full => open(full.edit_recipe)) : open(job.edit_recipe));
    reopen.className = "btn btn-sm btn-secondary";
    actions.appendChild(reopen);
  }

  return {init, addActions, refreshRetakes, openDraft: () => open()};
})();
