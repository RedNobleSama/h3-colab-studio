/* Store creative inputs only. Recovery copies never replace named projects. */
globalThis.studioProjects = (() => {
  const cacheKey = "h3.workspace.v1";
  const fields = [
    "engineInput", "fastInput", "soundMode", "intensityInput", "secondsNumberInput", "aspectInput", "resInput", "seedInput",
    "imgEngineInput", "imgAspectInput", "imgSizeInput", "imgSeedInput", "sdStepsInput", "sdCfgInput",
    "sdDenoiseInput", "sdNegativeInput", "sdCheckpointInput", "sdLora", "sdLoraWeight", "sdStyleLora",
    "sdStyleLoraWeight", "videoTakes", "continuityNotes",
  ];
  let revision, blank, baseline, lastCache, busy = false;
  const note = msg => { $("projectStatus").textContent = msg; };
  const mediaKind = () => state.mode === "image" ? "image" : "video";

  function snapshot() {
    const media = Object.fromEntries(mediaDrafts);
    media[mediaKind()] = {prompt: $("promptInput").value, tray: state.tray};
    const prompts = Object.fromEntries(promptDrafts);
    prompts[promptContext] = {text: $("finalPromptInput").value, source: state.rewriteSource};
    const values = Object.fromEntries(fields.map(key => [key, $(key).value]));
    if ($("actionNotes").value) values.actionNotes = $("actionNotes").value;
    if (values.imgEngineInput === "h3_image" || !values.sdLora) values.sdStyleLora = "";
    return {
      version: 1, mode: state.mode, media, prompts,
      values,
      characterId: state.characterId, coStarIds: state.coStarIds,
      ...(state.castRoles ? {castRoles:state.castRoles} : {}),
      ...globalThis.studioPerformance?.snapshot(),
      takeRefs: state.takeRefs, promptRefs: state.promptRefs,
      firstId: state.firstId, lastId: state.lastId, videoAspectSelected: state.videoAspectSelected,
      segmented: state.segmented, review: $("reviewInput").checked, storyboard: state.storyboard,
      reviewOnWarning: $("reviewWarningInput").checked, longTake: $("longTakeInput").checked,
      reviewUnchecked: $("reviewStrictInput").checked,
      ...(globalThis.studioActions && !studioActions.enabled() ? {actionLogic: false} : {}),
      // Save the preference only. Each render needs its own provider-specific confirmation.
      autoDirect: $("autoDirectInput").checked,
    };
  }

  function current() {
    return JSON.stringify({name: $("projectName").value.trim(), draft: snapshot()});
  }

  function remember() {
    const serialized = current();
    const dirty = serialized !== baseline;
    const data = JSON.stringify({id: state.projectId, revision, dirty, serialized});
    if (data === lastCache) return;
    lastCache = data;
    if (!busy && dirty) note("有未保存的修改");
    else if (!busy) note(state.projectId ? "已保存 · v" + revision : "保存项目后可管理任务和备份");
    try { sessionStorage.setItem(cacheKey, data); }
    catch { note("浏览器无法保留草稿，请保存项目"); }
    globalThis.studioRecovery?.update({id: state.projectId, revision, dirty, serialized});
  }

  function bind(id, rev) {
    state.projectId = id || null;
    revision = rev || null;
    globalThis.studioUI?.project();
    for (const key of ["copyProject", "removeProject", "projectScope"]) $(key).classList.toggle("hidden", !id);
    if (!id) $("projectOnly").checked = false;
    renderJobs();
    if (globalThis.studioHistory && !studioHistory.info()) void studioHistory.select();
  }

  function restore({id, name, revision: rev, draft}, dirty = false, recovery = null) {
    if (draft?.version !== 1 || !["ref", "text", "frames", "image"].includes(draft.mode)) {
      throw new Error("无法识别该草稿版本。");
    }
    const data = JSON.parse(JSON.stringify(draft));
    const values = {...blank.values, ...data.values};
    const media = new Map(Object.entries(data.media || {}));
    const prompts = new Map(Object.entries(data.prompts || {}));
    const exists = id => state.assets.some(a => a.id === id);
    const missing = [data.firstId, data.lastId, data.characterId, ...(data.coStarIds || [])];
    for (const item of media.values()) {
      missing.push(...item.tray.map(t => t.id));
      item.tray = item.tray.filter(t => exists(t.id));
    }
    const lost = new Set(missing.filter(id => id && !exists(id)));
    if (lost.size && !confirm(`有 ${lost.size} 个关联素材已移除。是否忽略它们并继续打开？请核对分镜和素材编号。`)) return false;
    if (recovery !== "tab") globalThis.studioRecovery?.reset(recovery);
    globalThis.studioFlow?.reset();
    for (const key of fields) $(key).value = values[key];
    $("soundMode").value = soundMode();
    updateSoundHint();
    $("actionLogic").checked = data.actionLogic !== false;
    $("actionNotes").value = values.actionNotes || "";
    $("actionOptions").open = data.actionLogic === false || !!values.actionNotes;
    // Clear both menus before applying a saved model, even when the family hasn't changed.
    $("sdCheckpointInput").dataset.engine = "";
    $("sdLora").dataset.engine = "";
    $("sdStyleLora").dataset.engine = "";
    $("sdCountInput").value = "1";
    $("writePair").checked = false;
    $("sdBatchNotice").textContent = "";
    $("videoBatchStatus").textContent = "";
    $("videoBatch").open = !!values.videoTakes;
    // A legacy project with deleted assets no longer has a trustworthy slot order.
    state.takeRefs = data.takeRefs ?? (lost.size && values.videoTakes ? {} : null);
    state.promptRefs = data.promptRefs ?? (lost.size && media.get("video")?.prompt ? {} : null);
    $("projectName").value = name || "";
    state.mode = data.mode;
    state.characterId = exists(data.characterId) ? data.characterId : null;
    state.coStarIds = state.characterId ? (data.coStarIds || []).filter(exists) : [];
    state.castRoles = rolesFor(castIds(), [data.characterId, ...(data.coStarIds || [])], data.castRoles || null);
    globalThis.studioPerformance?.restore(data.singleCasting);
    state.firstId = exists(data.firstId) ? data.firstId : null;
    state.lastId = exists(data.lastId) ? data.lastId : null;
    state.videoAspectSelected = !!data.videoAspectSelected;
    mediaDrafts.clear();
    promptDrafts.clear();
    for (const [key, item] of media) mediaDrafts.set(key, item);
    for (const [key, item] of prompts) promptDrafts.set(key, item);
    const active = media.get(mediaKind());
    promptContext = data.mode === "image" ? imageEngine() : "video";
    const final = prompts.get(promptContext);
    state.tray = active?.tray || [];
    $("promptInput").value = active?.prompt || "";
    $("finalPromptInput").value = final?.text || "";
    $("finalPromptDetails").open = !!final?.text;
    state.rewriteSource = final?.source || null;
    state.storyboard = null;
    setReviewMode(data.review ? "reviewInput" : data.reviewUnchecked ? "reviewStrictInput" :
      data.reviewOnWarning ? "reviewWarningInput" : "autoReviewInput");
    $("longTakeInput").checked = data.longTake === true;
    $("autoDirectInput").checked = data.autoDirect === true;
    if (globalThis.studioAutoActions) {
      $("autoActionMode").value = "off";
      $("autoCastCompare").checked = false;
    }
    $("continuityOptions").open = !!(data.longTake || data.autoDirect || values.continuityNotes);
    const video = media.get("video");
    const enabled = data.mode === "image" ? video?.segmented : data.segmented;
    state.segmentPreference = values.engineInput === "enhanced" && values.secondsNumberInput > 15 ? enabled ?? null : null;
    syncSecondsUI(values.secondsNumberInput);
    updateEngineUI();
    setMode(data.mode);
    for (const key of ["sdCheckpointInput", "sdLora", "sdStyleLora"]) {
      $(key).dataset.engine = imageEngine();
      globalThis.studioCast.modelOption($(key), values[key]);
    }
    globalThis.studioCast.syncLoras();
    setStoryboard(data.storyboard?.segments || null, data.storyboard?.source, data.storyboard);
    updateWordCount();
    bind(id, rev);
    baseline = dirty || lost.size ? null : current();
    lastCache = null;
    remember();
    return true;
  }

  async function refreshList() {
    const data = await api("/api/projects");
    const menu = $("projectSelect");
    menu.replaceChildren(new Option("打开项目…", ""));
    for (const item of data.projects) menu.add(new Option(item.name + " · v" + item.revision, item.id));
  }

  async function operate(action) {
    if (busy) return;
    const buttons = ["saveProject", "copyProject", "newProject", "removeProject", "projectSelect", "packageExport", "packageImport"];
    busy = true;
    buttons.forEach(key => { $(key).disabled = true; });
    try { await action(); }
    catch (e) { note(e.message); toast(e.message, "err"); }
    finally {
      busy = false;
      buttons.forEach(key => { $(key).disabled = false; });
    }
  }

  async function save(copy) {
    const record = JSON.parse(current());
    if (copy) {
      const name = prompt("新项目名称", record.name + " 副本");
      if (name == null) return;
      record.name = name.trim();
    }
    if (!record.name) {
      $("projectName").focus();
      throw new Error("请填写项目名称。");
    }
    const request = copy || !state.projectId ? record : {...record, id: state.projectId, revision};
    const {project} = await api("/api/projects", {method: "POST", body: JSON.stringify(request)});
    if (copy) $("projectName").value = project.name;
    bind(project.id, project.revision);
    baseline = JSON.stringify(record);
    globalThis.studioRecovery?.reset(null, true);
    remember();
    note(current() === baseline ? "已保存 · v" + revision : "有未保存的修改");
    await refreshList();
  }

  async function createWithEdit(name, edit) {
    if (busy) throw new Error("正在处理另一个项目，请稍后再试。");
    busy = true;
    try {
      const record = {name, draft: snapshot()};
      const {project} = await api("/api/projects", {method: "POST", body: JSON.stringify({...record, edit})});
      $("projectName").value = project.name;
      bind(project.id, project.revision);
      baseline = JSON.stringify(record);
      remember();
      note("已另存项目和剪辑。换电脑时点「导出当前项目」，勾选「带上剪辑草稿和原视频」。");
      try { await refreshList(); }
      catch { note("剪辑已另存，项目列表刷新失败。可直接导出当前项目。"); }
    } finally {
      busy = false;
    }
  }

  const allowSwitch = () => current() === baseline || confirm("当前修改还未保存为项目，确定切换创作内容吗？");
  async function open() {
    const id = $("projectSelect").value;
    $("projectSelect").value = "";
    if (!id) return;
    const {project} = await api("/api/projects/" + encodeURIComponent(id));
    if (allowSwitch() && restore(project)) {
      note(current() === baseline ? "已打开 · v" + revision : "有未保存的修改");
    }
  }

  async function remove() {
    if (!state.projectId || !confirm("删除当前项目、本地剪辑草稿及全部历史版本，并清空编辑区？已生成的任务和库中素材会保留。")) return;
    await api("/api/projects/" + encodeURIComponent(state.projectId) + "?revision=" + revision, {method: "DELETE"});
    restore({draft: blank});
    note("已删除项目文件");
    await refreshList();
  }

  function visibleJobs() {
    const rows = state.projectId && $("projectOnly").checked
      ? state.jobs.filter(job => job.project_id === state.projectId) : state.jobs;
    const timed = rows.filter(job => Number.isFinite(job.worker_seconds));
    const history = globalThis.studioHistory?.info();
    const total = history?.worker_seconds ?? timed.reduce((sum, job) => sum + job.worker_seconds, 0);
    const measured = history?.timed ?? timed.length;
    const rate = $("hourRate").value;
    const price = rate && Number.isFinite(Number(rate)) && Number(rate) >= 0
      ? " · 约 ¥" + (total * Number(rate) / 3600).toFixed(2) : "";
    $("usageLabel").textContent = measured ? "执行用时 " + fmtTime(total) + price : "执行用时与费用估算";
    $("usageNotes").textContent = `当前列表 ${measured}/${history?.total ?? rows.length} 个任务有计时。只累计算力端返回的执行时段，不含排队、传输、人工审核和空闲。费用仅供估算。`;
    return rows;
  }

  async function queue() {
    if ($("queueVideos").disabled) return;
    if (globalThis.studioWriter?.composing()) return toast("请等待 AI 写作完成并核对描述。", "err");
    const payload = collectRequestPayload();
    const url = $("colabUrlInput").value.trim();
    if (!url || $("workerToken").value) return toast("请先填写算力地址并完成连接检测。", "err");
    if (payload.segmented || payload.mode === "image") return toast("请先切换到非分段的视频模式。", "err");
    if (!syncTakeReferences()) return toast("请先核对批量描述中的素材编号。", "err");
    const prompts = $("videoTakes").value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
    if (prompts.length < 2 || prompts.length > 8) return toast("每行一条，最多 8 条，至少 2 条。", "err");
    if (state.projectId) payload.project_id = state.projectId;
    const request = {...payload, prompt: "", final_prompt: "", colab_url: url, prompts};
    $("queueVideos").disabled = true;
    const status = msg => { $("videoBatchStatus").textContent = msg; };
    let submitting = false;
    try {
      const stamp = () => JSON.stringify([state.projectId, $("videoTakes").value, collectRequestPayload(),
        $("colabUrlInput").value.trim(), $("workerToken").value, globalThis.studioAutoActions?.mode(), globalThis.studioAutoActions?.compare()]);
      const before = stamp();
      const reports = await globalThis.studioActions?.inspect(request) || [];
      const warnings = reports.flatMap((report, i) => report.warnings.map(w => "第 " + (i + 1) + " 条 · " + w));
      const control = reports.length ? "本机将逐条补充动作提示。" +
        (request.action_notes ? "\n全片要求 · " + request.action_notes : "") : "";
      if (before !== stamp()) return status("内容已变化，请重新核对。");
      if (!confirm([`仅按下方各行描述提交 ${prompts.length} 条独立视频？每条 ${payload.seconds} 秒，将分别占用 Colab GPU。`,
        control, ...warnings].filter(Boolean).join("\n"))) return;
      if (globalThis.studioReferences?.needed(request)) {
        status("在本机逐条核对素材…");
        if (!await studioReferences.allow(request)) return status("已取消，本次未提交。");
      }
      if (before !== stamp()) return status("内容已变化，本次未提交。");
      if (globalThis.studioAutoActions && !await studioAutoActions.approve(request)) return status("已取消，本次未提交。");
      if (before !== stamp()) return status("内容已变化，本次未提交。");
      submitting = true;
      status("正在逐条提交，请勿重复操作…");
      const result = await api("/api/generate/videos", {method: "POST", body: JSON.stringify(request)});
      globalThis.studioHistory?.latest();
      status(result.batch_error || `已提交 ${result.jobs.length} 条独立视频，请在任务区查看。`);
    } catch (e) {
      status(e.message + (submitting ? " 请核对任务和远端队列后再试。" : " 本次未提交。"));
    } finally {
      $("queueVideos").disabled = false;
      if (submitting) await loadJobs();
    }
  }

  async function init() {
    blank = JSON.parse(JSON.stringify(snapshot()));
    baseline = current();
    let cached;
    try { cached = JSON.parse(sessionStorage.getItem(cacheKey)); } catch {}
    globalThis.studioRecovery?.init(record => {
      if (busy || !allowSwitch()) return false;
      const linked = record.project_id && Array.from($("projectSelect").options).some(o => o.value === record.project_id);
      return restore({id: linked ? record.project_id : null, revision: linked ? record.project_revision : null,
        name: record.name, draft: record.draft}, true, record);
    }, cached);
    try {
      if (cached) {
        const opened = restore({...JSON.parse(cached.serialized), id: cached.id, revision: cached.revision}, cached.dirty, "tab");
        if (!opened) globalThis.studioRecovery?.reset(null);
        if (current() !== baseline) note("已恢复本页草稿 · 有未保存的修改");
      }
    } catch {
      globalThis.studioRecovery?.reset(null);
      note("未能恢复上次草稿，请从项目列表打开。");
    }
    $("projectSelect").onchange = () => operate(open);
    $("saveProject").onclick = () => operate(() => save(false));
    $("copyProject").onclick = () => operate(() => save(true));
    $("newProject").onclick = () => { if (allowSwitch()) restore({draft: blank}); };
    $("removeProject").onclick = () => operate(remove);
    $("projectOnly").onchange = () => globalThis.studioHistory ? studioHistory.select() : renderJobs();
    $("hourRate").oninput = visibleJobs;
    $("queueVideos").onclick = queue;
    globalThis.studioPackages?.init({
      snapshot: () => ({...JSON.parse(current()), ...(state.projectId ? {project_id: state.projectId} : {})}),
      refreshList,
      openImported(project) {
        if (!allowSwitch() || !restore(project)) return false;
        note(current() === baseline ? "已打开导入的项目" : "有未保存的修改");
        return true;
      },
    });
    window.addEventListener("pagehide", () => { remember(); globalThis.studioRecovery?.leave(); });
    document.addEventListener?.("visibilitychange", () => {
      if (document.hidden) { remember(); globalThis.studioRecovery?.leave(); }
    });
    document.addEventListener?.("input", event => {
      if (event.target.closest("#editorBody, #projectName")) remember();
    });
    setInterval(remember, 1500);
    remember();
    await refreshList();
  }

  return {init, visibleJobs, createWithEdit};
})();
