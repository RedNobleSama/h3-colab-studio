/* Project packages only touch the local Studio. Opening a restored project is a separate action. */
globalThis.studioPackages = (() => {
  const base = "/api/project-packages/";
  const post = (route, body) => api(base + route, {method: "POST", body: JSON.stringify(body)});
  const kinds = {image: "图片", video: "视频", audio: "声音"};
  const labels = {new: "新增", reuse: "复用本机", copy: "另建副本", missing: "缺原文件"};
  let current, projects;

  function format(size) {
    if (size < 1024) return size + " B";
    const power = Math.min(3, Math.floor(Math.log(size) / Math.log(1024)));
    return (size / 1024 ** power).toFixed(1) + " " + ["B", "KiB", "MiB", "GiB"][power];
  }

  function status(text, error = false) {
    $("packageStatus").textContent = text;
    $("packageStatus").classList.toggle("refs-warn", error);
  }

  function lock(busy) {
    current.busy = busy;
    for (const key of ["packageName", "packageAction", "packageClose", "packageCancel", "packageAll",
                       "packageOmitRecipes", "packageIncludeDrafts", "packageIncludeEdit", "packageOpenEdit", "packageVersionAll"]) {
      $(key).disabled = busy;
    }
    for (const option of current.options) option.input.disabled = busy;
    for (const option of current.videoOptions) option.input.disabled = busy;
    for (const option of current.versionOptions) option.input.disabled = busy;
  }

  function discard(ticket) {
    if (ticket) api(base + ticket, {method: "DELETE"}).catch(() => {});
  }

  function offerEditing(enabled) {
    $("packageOpenEdit").classList.toggle("hidden", !enabled);
    $("packageAction").classList.toggle("btn-secondary", enabled);
    $("packageAction").classList.toggle("btn-primary", !enabled);
  }

  function show(importing) {
    current = {importing, options: [], videoOptions: [], versionOptions: [], videos: [], excluded: new Set(), busy: true};
    $("packageTitle").textContent = importing ? "核对项目包" : "导出当前项目";
    offerEditing(false);
    $("packageInfo").textContent = $("packageNote").textContent = $("packageTotal").textContent = "";
    $("packageItems").replaceChildren();
    $("packageVideoItems").replaceChildren();
    $("packageEditVideos").replaceChildren();
    $("packageVersions").classList.add("hidden");
    $("packageVersionItems").replaceChildren();
    $("packageIncludeEdit").checked = false;
    $("packageOmitRecipes").checked = false;
    $("packageIncludeDrafts").checked = true;
    for (const key of ["packageDetails", "packageNameRow", "packageAction", "packageRecipeRow",
                       "packageVideos", "packageDraftsRow", "packageEdit"]) $(key).classList.add("hidden");
    $("packageCancel").textContent = "返回";
    status(importing ? "正在本机校验文件并匹配素材…" : "");
    lock(true);
    $("packageDialog").showModal();
  }

  const bytes = rows => rows.reduce((n, item) => n + item.size, 0);

  function description(title, details) {
    const text = document.createElement("span");
    const name = document.createElement("strong");
    name.textContent = title;
    const info = document.createElement("span");
    info.className = "muted";
    info.textContent = details.filter(Boolean).join(" · ");
    text.append(name, info);
    return text;
  }

  function describeSelection() {
    const chosen = current.videoOptions.filter(o => o.input.checked).map(o => o.video);
    const count = current.videoOptions.length;
    const label = current.draft.include_edit ? "另选本项目成片" : "本项目成片";
    $("packageVideoCount").textContent = count ? label + " " + chosen.length + " / " + count +
      (chosen.length ? " · " + format(bytes(chosen)) : "") : "本项目成片";
    $("packageDraftsRow").classList.toggle("hidden", !chosen.some(video => video.has_draft));
    $("packageVideoHint").textContent = !current.draft.project_id
      ? "保存项目后，新生成的成片可在这里勾选。要备份未关联的剪辑，请先在「本地剪辑」点「另存项目」。"
      : count && current.draft.include_edit ? "剪辑用到的成片会自动加入。也可勾选它们带上后期草稿，同一条成片只打包一次。"
      : count ? "成片字幕随视频保留。要继续混音，请勾选带后期草稿的原视频。"
        : "本项目暂无已完成并下载到本机的视频。";
    return chosen.map(video => video.id);
  }

  function versionCount(count, total) {
    $("packageVersionTitle").textContent = current.importing ? "含 " + count + " 个命名版本" : "命名版本 · 已选 " + count + " / " + total;
    $("packageVersionAll").checked = count === total;
    $("packageVersionAll").indeterminate = count > 0 && count < total;
  }

  function renderVersions(report, edit) {
    const {importing, draft} = current;
    const items = (importing ? report.edit_versions : report.available_edit_versions) || [];
    const selected = importing ? [] : draft.edit_versions || [];
    const count = (report.edit_versions || []).length;
    if (!importing && selected.length !== count) throw new Error("命名版本清单已变化，请重新选择。");
    current.emptyEdit = !edit?.error && edit?.clips === 0;
    const visible = items.length && !edit?.error && (importing || draft.include_edit || current.emptyEdit);
    $("packageVersions").classList.toggle("hidden", !visible);
    if (!visible) {
      current.versionOptions = [];
      current.versions = null;
      $("packageVersionItems").replaceChildren();
      return;
    }
    versionCount(count, items.length);
    $("packageVersionAllRow").classList.toggle("hidden", importing);
    $("packageVersionNote").textContent = importing ? "从本地剪辑的「版本历史」恢复任一版本。"
      : "选中后会加入名称、保存时间和该版完整原片。跳过未命名的旧记录。导入需要 v0.19.0 或更新版本。";
    if (JSON.stringify(current.versions) === JSON.stringify(items)) return;
    current.versions = items;
    current.versionOptions = [];
    const list = $("packageVersionItems");
    list.replaceChildren();
    for (const item of items) {
      const row = document.createElement(importing ? "div" : "label");
      row.className = "package-item";
      if (!importing) {
        const input = document.createElement("input");
        input.type = "checkbox";
        input.checked = selected.includes(item.revision);
        input.onchange = replan;
        current.versionOptions.push({input, revision: item.revision});
        row.appendChild(input);
      }
      row.appendChild(description(item.label, [item.current && "当前", !importing && "v" + item.revision,
        item.clips + " 段", Number((item.frames / 24).toFixed(3)) + " 秒", item.sources + " 份原视频",
        new Date(item.saved_at * 1000).toLocaleString("zh-CN", {hour12: false})]));
      list.appendChild(row);
    }
  }

  function renderEdit(report, problem) {
    const {importing, draft} = current;
    current.edit = report.edit;
    const edit = report.edit || (!importing && draft.project_id && (problem ? {error: problem} : report.available_edit));
    const checked = !importing && draft.include_edit;
    const list = $("packageEditVideos");
    list.replaceChildren();
    if (checked && !report.edit) throw new Error("剪辑草稿已变化，请取消勾选后重新核对。");
    $("packageEdit").classList.toggle("hidden", !edit);
    renderVersions(report, edit);
    if (!edit) return;
    $("packageEditRow").classList.toggle("hidden", importing || !!edit.error || current.emptyEdit);
    $("packageEditHeading").classList.toggle("hidden", !importing && !edit.error && !current.emptyEdit);
    $("packageEditHeading").textContent = importing ? "项目含剪辑草稿" : current.emptyEdit ? "当前时间轴为空，仍可带上命名版本" : "剪辑草稿暂不可用";
    const summary = $("packageEditSummary");
    summary.classList.toggle("refs-warn", !!edit.error);
    summary.textContent = edit.error || [edit.title || "未命名剪辑", edit.clips + " 段",
      Number((edit.frames / 24).toFixed(3)) + " 秒", edit.sources + " 份原视频"].join(" · ");
    $("packageEditNote").textContent = edit.error ? "仍可导出其他内容。请先在「本地剪辑」核对并保存草稿。"
      : importing ? "打开导入的项目后，可在「本地剪辑」继续调整原有的片段顺序、切点、静音和输出设置。"
      : "会加入完整原视频和已有成片字幕，包括剪掉的画面和静音前的声音。素材库原文件可在下方单独取消。";
    if (!checked && !importing && !current.emptyEdit && !edit.error && report.available_edit_versions?.length) {
      $("packageEditNote").textContent += " 勾选后可再选择 " + report.available_edit_versions.length + " 个命名版本。";
    }
    const external = !importing && !edit.error && (edit.external ?? report.available_edit?.external);
    $("packageEditExternal").textContent = external ? "其中 " + external + " 条成片来自其他项目或未关联项目，分享前请核对。" : "";
    if (!checked) return;
    for (const video of current.videos.slice(draft.video_ids.length)) {
      const row = document.createElement("div");
      row.className = "package-item";
      row.appendChild(description(video.title, ["自动加入", video.version_source && "历史版本原片", format(video.size),
        video.has_subtitles && "成片字幕", video.external && "非本项目"]));
      list.appendChild(row);
    }
  }

  function stopPreview() {
    if (!current?.preview) return;
    current.preview.textContent = "预览";
    current.preview = null;
    const player = $("packagePlayer");
    player.onerror = null;
    player.pause();
    player.removeAttribute("src");
    player.load();
    player.classList.add("hidden");
    $("packagePlayerError").textContent = "";
  }

  function withPreview(label, video) {
    const job = (current.catalog || state.jobs).find(j => j.id === video.id && j.project_id === current.draft.project_id);
    const file = job?.local_file;
    if (job?.status !== "done" || typeof file !== "string" || !/^[^/\\]+\.(mp4|mov|webm|avi|mkv)$/i.test(file)) return label;
    // The button must sit outside the checkbox label. Previewing never selects a video.
    const row = document.createElement("div");
    row.className = "package-video-row";
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = "预览";
    button.title = "预览 " + video.title;
    button.className = "btn-link";
    button.onclick = () => {
      if (current.preview === button) return stopPreview();
      stopPreview();
      current.preview = button;
      button.textContent = "收起";
      const player = $("packagePlayer");
      player.onerror = () => { $("packagePlayerError").textContent = "无法预览，请检查本机成片或浏览器格式支持。"; };
      player.src = "/media/outputs/" + encodeURIComponent(file);
      player.classList.remove("hidden");
    };
    row.append(label, button);
    return row;
  }

  function renderVideos(report) {
    current.videos = report.videos || [];
    const {importing, videos} = current;
    const list = $("packageVideoItems");
    const available = importing ? videos : current.draft.project_id ? report.available_videos || current.available || [] : [];
    $("packageVideos").classList.toggle("hidden", importing && !videos.length);
    // Keep focus and scroll position when the user changes a selection in a long list.
    if (JSON.stringify(available) !== JSON.stringify(current.available)) {
      stopPreview();
      current.available = available;
      list.replaceChildren();
      current.videoOptions = [];
      for (const video of available) {
        const row = document.createElement(importing ? "div" : "label");
        row.className = "package-item";
        const info = description(video.title, [format(video.size), video.version_source ? "历史版本原片" : video.edit_source && "剪辑原视频",
          video.has_subtitles && "成片字幕", video.has_draft && (importing ? "后期草稿" : "有后期草稿")]);
        if (!importing) {
          const input = document.createElement("input");
          input.type = "checkbox";
          input.checked = current.draft.video_ids.includes(video.id);
          input.onchange = replan;
          const source = document.createElement("span");
          source.className = "refs-ok";
          current.videoOptions.push({video, input, source});
          row.appendChild(input);
          info.appendChild(source);
        }
        row.appendChild(info);
        list.appendChild(importing ? row : withPreview(row, video));
      }
    }
    if (importing) {
      $("packageVideoCount").textContent = "导入成片 " + videos.length + " 条 · " + format(bytes(videos));
      $("packageVideoHint").textContent = "成片将加入「任务与成品」，可打开「后期成片」继续编辑。";
    } else {
      const checked = describeSelection();
      const extra = videos.slice(checked.length);
      if (checked.length !== current.draft.video_ids.length || videos.length < checked.length ||
          extra.some(v => !current.draft.include_edit || !v.edit_source)) {
        throw new Error("成片清单已变化，请返回后重新选择成片。");
      }
      for (const {input, video, source} of current.videoOptions) {
        const number = current.draft.video_ids.indexOf(video.id);
        source.textContent = !input.checked || !videos[number]?.edit_source ? "" :
          videos[number].version_source ? "历史版本原片" : "剪辑原视频";
        source.classList.toggle("hidden", !source.textContent);
      }
    }
  }

  function selected() {
    const chosen = current.options.filter(o => o.input.checked).map(o => o.asset);
    const count = current.options.length;
    $("packageAll").checked = chosen.length === count;
    $("packageAll").indeterminate = chosen.length > 0 && chosen.length < count;
    $("packageCount").textContent = count ? "素材原文件 " + chosen.length + " / " + count +
      " · " + format(bytes(chosen)) : current.videos.length ? "无关联素材" : "纯文字草稿";
    $("packageTotal").textContent = current.videos.length || current.edit ? "文件合计 " + format(bytes(current.videos) + bytes(chosen)) : "";
    $("packageNote").textContent = chosen.length === count
      ? "分享前请检查图片、声音、字幕及提示词。原文件可能包含拍摄位置或生成参数。"
      : "未勾选的素材仍保留文件名、档案和校验信息。导入前，目标素材库中须有内容相同的原文件。";
  }

  function render(report, editProblem) {
    const {importing} = current;
    const assets = report.assets;
    renderVideos(report);
    renderEdit(report, editProblem);
    $("packageDetails").classList.remove("hidden");
    $("packageSelectRow").classList.toggle("hidden", importing || !assets.length);
    $("packageNameRow").classList.toggle("hidden", !importing);
    $("packageName").value = report.name;
    for (const asset of assets) {
      const row = document.createElement(importing ? "div" : "label");
      row.className = "package-item";
      if (!importing) {
        const input = document.createElement("input");
        input.type = "checkbox";
        input.checked = !current.excluded.has(asset.id);
        input.onchange = selected;
        current.options.push({asset, input});
        row.appendChild(input);
      }
      row.appendChild(description(asset.name, [kinds[asset.kind], format(asset.size),
        asset.version_source ? "历史版本原片" : asset.edit_source && "剪辑原视频", asset.character && "人物 " + asset.character,
        asset.scene && "场景 " + asset.scene, asset.recipe && "SD 配方"]));
      if (importing) {
        const tag = document.createElement("span");
        tag.textContent = labels[asset.status];
        tag.className = asset.status === "missing" ? "refs-warn" : "refs-ok";
        row.appendChild(tag);
      }
      $("packageItems").appendChild(row);
    }
    if (importing) {
      current.ticket = report.ticket;
      $("packageCount").textContent = assets.length ? "关联素材 " + assets.length + " 份" :
        current.videos.length ? "无关联素材" : "纯文字草稿";
      $("packageInfo").textContent = "导入时新建项目，保留当前草稿和本机档案。复用项与已有项目共用素材。";
      $("packageNote").textContent = "不会自动连接算力、提交任务或启用 AI 导演。";
      if (!report.ready) {
        status("请先把缺失的原文件导入素材库，再重新选择这个项目包。也可在原设备导出含全部原文件的版本。", true);
        return;
      }
      $("packageAction").textContent = "导入为新项目";
    } else {
      current.stamp = report.stamp;
      const omit = current.draft.omit_sd_recipes;
      $("packageRecipeRow").classList.toggle("hidden", !omit && !assets.some(asset => asset.recipe));
      $("packageInfo").textContent = "「" + report.name + "」包含当前未保存的编辑。任务历史、模型权重和连接设置不随包导出。" +
        (omit ? "已省略素材配方。生图编辑区的提示词及所选底图仍会保留。" : "");
      selected();
      $("packageAction").textContent = "下载 ZIP";
    }
    status("");
    $("packageAction").classList.remove("hidden");
  }

  function replan() {
    if (current && !current.busy && !current.importing) return planExport();
  }

  async function editSaveProblem() {
    const id = current.draft.project_id;
    if (!id || !globalThis.studioEditDrafts?.flushFor) return "";
    try {
      if (await globalThis.studioEditDrafts.flushFor(id)) return "";
    } catch { /* An unconfirmed draft must not prevent a backup of other work. */ }
    return "本页剪辑修改尚未保存。";
  }

  async function planExport() {
    const focused = document.activeElement?.type === "checkbox" ? document.activeElement : null;
    const omit = $("packageOmitRecipes").checked;
    for (const {input, asset} of current.options) {
      if (input.checked) current.excluded.delete(asset.id);
      else current.excluded.add(asset.id);
    }
    current.options = [];
    $("packageItems").replaceChildren();
    $("packageInfo").textContent = $("packageNote").textContent = $("packageTotal").textContent = "";
    for (const key of ["packageDetails", "packageAction"]) $(key).classList.add("hidden");
    status("正在核对草稿、成片和关联素材…");
    lock(true);
    try {
      if (!current.draft) {
        current.draft = projects.snapshot();
        if (!current.draft.name) current.draft.name = "未命名项目";
      }
      // Leave these controls live even when a selected draft references missing audio.
      current.draft.video_ids = describeSelection();
      const versions = current.versionOptions.filter(o => o.input.checked).map(o => o.revision);
      if (current.versionOptions.length) versionCount(versions.length, current.versionOptions.length);
      const include = current.emptyEdit ? versions.length > 0 : $("packageIncludeEdit").checked;
      if (include && current.draft.project_id) current.draft.include_edit = true;
      else delete current.draft.include_edit;
      if (current.draft.include_edit && versions.length) current.draft.edit_versions = versions;
      else delete current.draft.edit_versions;
      current.draft.include_drafts = $("packageIncludeDrafts").checked;
      current.draft.omit_sd_recipes = omit;
      const problem = await editSaveProblem();
      if (current.draft.include_edit && problem) throw new Error(problem + "请先取消勾选，或返回「本地剪辑」保存草稿。");
      if (current.draft.project_id && globalThis.studioHistory) current.catalog = await studioHistory.catalog();
      render(await post("plan", current.draft), problem);
    } catch (error) {
      $("packageRecipeRow").classList.toggle("hidden", !omit && !state.assets.some(asset => asset.sd_recipe));
      if (current.draft?.video_ids?.length) $("packageDraftsRow").classList.remove("hidden");
      status(error.message, true);
    } finally {
      lock(false);
      focused?.focus({preventScroll: true});
    }
  }

  function releaseClosed() {
    // Native dialogs dispatch close on a later task. A new file may already have been chosen.
    if (!current || $("packageDialog").open) return;
    discard(current.ticket);
    stopPreview();
    current = null;
    $("packageItems").replaceChildren();
    $("packageVideoItems").replaceChildren();
    $("packageVersionItems").replaceChildren();
  }

  async function preview(file) {
    releaseClosed();
    if (current) return;
    show(!!file);
    if (!file) return planExport();
    try {
      const response = await fetch(base + "inspect", {method: "POST", headers: {"Content-Type": "application/zip"}, body: file});
      const report = await response.json().catch(() => null);
      if (!response.ok || !report?.ok) throw new Error(report?.error || "无法读取项目包，请确认文件完整。");
      render(report);
    } catch (error) {
      status(error.message, true);
    } finally {
      lock(false);
    }
  }

  function openImported(edit) {
    if (!current?.project || current.busy || !projects.openImported(current.project)) return;
    $("packageDialog").close();
    $("projectDialog").close();
    globalThis.studioUI?.pane(edit ? "jobs" : "composer");
    if (edit) return globalThis.studioEditing.openDraft();
  }

  async function submit() {
    if (!current || current.busy || $("packageAction").classList.contains("hidden")) return;
    if (current.project) return openImported(false);
    if (current.importing && !$("packageName").value.trim()) {
      $("packageName").focus();
      return status("请填写新项目名称。", true);
    }
    lock(true);
    try {
      if (!current.importing) {
        if (current.draft.include_edit && await editSaveProblem()) {
          $("packageAction").classList.add("hidden");
          return status("剪辑有未保存的修改，请先在「本地剪辑」保存草稿，或取消勾选剪辑后继续导出。", true);
        }
        status(current.videos.length ? "正在本机逐条解码检查成片并打包，大文件可能需要几分钟…" : "正在本机计算校验信息并打包…");
        const include = current.options.filter(o => o.input.checked).map(o => o.asset.id);
        const result = await post("export", {...current.draft, stamp: current.stamp, include});
        const link = document.createElement("a");
        link.href = base + "download/" + result.ticket;
        link.download = current.draft.name.replace(/[\\/:*?"<>|]/g, "_") + ".zip";
        document.body.appendChild(link);
        link.click();
        link.remove();
        status("已请求浏览器下载项目包 · " + format(result.size) + "。请在下载列表确认。");
        $("packageAction").textContent = "重新打包下载";
        return;
      }
      status("正在校验并导入项目…");
      const ticket = current.ticket;
      current.ticket = null;
      $("packageAction").classList.add("hidden");
      const {project} = await post("import", {ticket, name: $("packageName").value.trim()});
      current.project = project;
      $("packageTitle").textContent = "项目已导入";
      $("packageNameRow").classList.add("hidden");
      $("packageDetails").classList.add("hidden");
      $("packageVideos").classList.add("hidden");
      $("packageEdit").classList.add("hidden");
      $("packageInfo").textContent = "已导入「" + project.name + "」。当前编辑仍保留，可稍后从「我的项目」打开。" +
        (current.videos.length ? current.videos.length + " 条成片已加入「任务与成品」。" : "");
      if (current.videos.length) void loadJobs();
      $("packageNote").textContent = current.edit ? "剪辑草稿已保存到新项目。可点「打开并继续剪辑」，也可稍后从「任务与成品 → 本地剪辑」打开。" : "";
      $("packageCancel").textContent = "留在当前项目";
      try {
        await Promise.all([loadAssets(), projects.refreshList()]);
        status("");
        $("packageAction").textContent = "打开导入的项目";
        $("packageAction").classList.remove("hidden");
        offerEditing(!!current.edit && !!globalThis.studioEditing?.openDraft);
      } catch {
        status("项目已保存，刷新素材库失败。请刷新页面后从「我的项目」打开，无需重新导入。", true);
      }
    } catch (error) {
      status(error.message + (current.importing ? " 请核对项目列表后再试。" : ""), true);
    } finally {
      lock(false);
    }
  }

  function init(actions) {
    projects = actions;
    const dialog = $("packageDialog");
    $("packageExport").onclick = () => preview(null);
    $("packageOmitRecipes").onchange = $("packageIncludeDrafts").onchange = replan;
    $("packageIncludeEdit").onchange = () => {
      if (!$("packageIncludeEdit").checked) {
        for (const {input} of current.versionOptions) input.checked = false;
      }
      return replan();
    };
    $("packageVersionAll").onchange = () => {
      for (const {input} of current.versionOptions) input.checked = $("packageVersionAll").checked;
      return replan();
    };
    $("packageOpenEdit").onclick = () => openImported(true);
    $("packageImport").onclick = () => $("packageFile").click();
    $("packageFile").onchange = ev => {
      const file = ev.target.files?.[0];
      ev.target.value = "";
      if (file) return preview(file);
    };
    $("packageClose").onclick = $("packageCancel").onclick = () => { if (!current.busy) dialog.close(); };
    dialog.oncancel = ev => { if (current?.busy) ev.preventDefault(); };
    dialog.onclose = releaseClosed;
    $("packageAll").onchange = () => {
      for (const {input} of current.options) input.checked = $("packageAll").checked;
      selected();
    };
    $("packageAction").onclick = submit;
  }

  return {init};
})();
