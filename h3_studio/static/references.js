/* Inspect exactly the references chosen by the local resolver. No worker or AI calls. */
globalThis.studioReferences = (() => {
  let pending = false;
  const needed = p => p.mode === "ref" && !!(p.character_id || p.tray?.length);
  const lines = () => $("videoTakes").value.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
  const assetById = id => state.assets.find(a => a.id === id);

  function selection(p) {
    const {mode, engine, segmented, tray, character_id, co_star_ids, cast_roles, expected_cast} = p;
    return JSON.stringify({mode, engine, segmented, tray, character_id, co_star_ids, cast_roles, expected_cast,
      ...(p.shot_cast ? {shot_cast:p.shot_cast, seconds:p.seconds, segment_prompts:p.segment_prompts, final_prompt:p.final_prompt} : {}),
      ...(p.prompts ? {prompts: p.prompts} : {prompt: p.prompt})});
  }

  function node(tag, className, text) {
    const el = document.createElement(tag);
    el.className = className;
    el.textContent = text;
    return el;
  }

  function trimButton(parent, asset, before, limit) {
    if (asset.duration && asset.duration < 2) return;
    const button = node("button", "btn-link", before ? "截取" : "截取片段");
    button.title = "从「" + asset.name + "」截取 2–15 秒，保存为新素材";
    button.onclick = ev => {
      ev.stopPropagation();
      before?.();
      openTrim(asset, limit);
    };
    parent.appendChild(button);
  }

  function assetLine(ref, totals, close, limit, actual) {
    const row = node("div", "ref-row", "");
    const info = node("div", "ref-info", "");
    const origin = ref.tag ? ref.tag + " → " : "";
    const title = [ref.role, ref.name, ref.seconds && ref.seconds + " 秒"].filter(Boolean).join(" · ");
    const number = actual && actual !== ref.label ? "全片 " + ref.label + " → 本段 " + actual : ref.label;
    info.append(node("strong", "", actual ? title : origin + number),
      node("span", "muted", actual ? number : title));
    row.appendChild(info);
    const asset = assetById(ref.id);
    if (asset && ref.kind !== "image") {
      const spare = limit - (totals[ref.kind] - ref.seconds);
      trimButton(row, asset, close, spare >= 2 && spare < limit ? spare : limit);
    }
    return row;
  }

  function addShots(box, take, report, close) {
    const byLabel = new Map(take.references.map(ref => [ref.label, ref]));
    const used = new Set();
    take.shot_usage.forEach((shot, i) => {
      const card = node("details", "ref-shot", "");
      const cast = shot.subjects == null ? "跟随分镜" : shot.subjects.length ? "人物 " + shot.subjects.join("、") : "空镜";
      const parts = ["第 " + (i + 1) + " 段", cast, shot.peak_files + " 份"];
      for (const [kind, seconds] of Object.entries(shot.durations)) {
        parts.push((kind === "audio" ? "音频" : "视频") + (seconds == null ? "时长未知" : " " + seconds + " 秒"));
      }
      card.open = !i || !!shot.warnings.length || (take.shot_usage.length <= 3 && take.peak_files <= 4);
      card.append(node("summary", shot.warnings.length ? "refs-warn" : "", parts.join(" · ")));
      take.shot_references[i].forEach((label, n) => {
        used.add(label);
        card.append(assetLine(byLabel.get(label), shot.durations, close, report.max_seconds, shot.render_labels[n]));
      });
      if (shot.tail_label) {
        const from = i ? "上一段末帧" : "延伸原片的末帧";
        card.append(node("div", "ref-tail", from + " → 本段 " + shot.tail_label));
      }
      if (!shot.peak_files) card.append(node("div", "muted", "本段不上传参考素材。"));
      box.append(card);
    });
    const unused = take.references.filter(r => !used.has(r.label));
    if (unused.length) {
      const card = node("details", "ref-shot", "");
      card.append(node("summary", "muted", "不参与本次拍摄 · " + unused.length + " 份"));
      for (const ref of unused) card.append(node("div", "muted", [ref.label, ref.role, ref.name].filter(Boolean).join(" · ")));
      box.append(card);
    }
  }

  function renderTake(take, index, report, close) {
    const multi = report.takes.length > 1;
    const box = document.createElement(multi ? "details" : "section");
    box.className = "ref-take";
    box.open = !multi || !!take.warnings.length;
    const summary = [
      multi ? "第 " + (index + 1) + " 条" : "",
      (take.shot_usage ? "单段最多 " : take.tail_label ? "含接续帧 " : "共 ") + take.peak_files + " / " + report.max_files + " 份",
    ];
    for (const [kind, length] of Object.entries(take.durations)) {
      const name = kind === "video" ? "视频" : "音频";
      summary.push(name + (length == null ? "时长未知" : " " + length + " / " + report.max_seconds + " 秒"));
    }
    box.appendChild(node(multi ? "summary" : "strong", take.warnings.length ? "refs-warn" : "refs-ok",
      summary.filter(Boolean).join(" · ")));
    for (const warning of take.warnings) box.appendChild(node("div", "refs-warn", warning));
    if (take.shot_usage) {
      if (take.extension) box.append(node("div", "ref-tail", "接续原片 · " + take.extension));
      addShots(box, take, report, close);
      return box;
    }
    for (const ref of take.references) box.appendChild(assetLine(ref, take.durations, close, report.max_seconds));
    if (take.tail_label) {
      const note = take.extension ? "延伸「" + take.extension + "」，原片时长不占参考视频额度。" : "从第 2 段起自动接入上一段的末帧。";
      box.appendChild(node("div", "ref-tail", take.tail_label + " · " + note));
    }
    return box;
  }

  function display(report, submitting) {
    const dialog = $("refsDialog");
    $("refsTitle").textContent = submitting ? "部分素材超出建议范围或时长未知" : "核对实际使用的素材";
    $("refsNote").textContent = submitting
      ? "还没上传。可返回调整，或继续提交给当前算力端。点击「截取」会取消本次提交。"
      : report.takes[0].shot_usage
      ? "展开分段查看实际使用的图片、声音与衔接帧。写分镜时请用全片编号，拍摄时自动换成本段编号。"
      : "按主描述或批量各行的 @ 标签选择素材。箭头右侧是分镜编号，人物附图和声音自动加入。";
    $("refsBack").textContent = submitting ? "返回修改" : "关闭";
    $("refsSubmit").classList.toggle("hidden", !submitting);
    const close = () => dialog.close();
    $("refsList").replaceChildren(...report.takes.map((take, i) => renderTake(take, i, report, close)));
    return new Promise(resolve => {
      let accepted = false;
      $("refsSubmit").onclick = () => { accepted = submitting; close(); };
      dialog.onclose = () => resolve(accepted);
      dialog.showModal();
      dialog.scrollTop = 0;
    });
  }

  async function check(payload, submitting, inspect) {
    if (pending || $("trimDialog").open) throw new Error("请先完成当前素材检查或截取。");
    pending = true;
    try {
      const body = selection(payload);
      const current = () => JSON.stringify([collectRequestPayload(), state.storyboard, globalThis.studioPerformance?.snapshot(), state.projectId,
        payload.prompts && lines(), $("colabUrlInput").value.trim(), $("autoDirectInput").checked]);
      const before = current();
      const report = await api("/api/references/check", {method: "POST", body});
      if (!report.takes?.length) throw new Error("没有收到素材清单，请重新核对。");
      function ensureCurrent() {
        if (before !== current() || (submitting && $("workerToken").value)) {
          throw new Error("创作内容或算力设置已改变，请重新核对。本次未提交。");
        }
      }
      ensureCurrent();
      if (inspect && !await inspect(report)) return false;
      ensureCurrent();
      if (!submitting || report.takes.some(take => take.warnings.length)) {
        if (!await display(report, submitting)) return false;
        ensureCurrent();
      }
      return true;
    } finally {
      pending = false;
    }
  }

  async function preview(batch) {
    if (batch && !syncTakeReferences()) return toast("请先核对批量描述中的素材编号。", "err");
    if (!batch && !syncPromptReferences()) return toast("请先核对主描述中的素材编号。", "err");
    const payload = collectRequestPayload();
    if (batch) payload.prompts = lines();
    const button = $(batch ? "checkBatchRefs" : "checkRefs");
    button.disabled = true;
    try {
      if (!batch) {
        Object.assign(payload, globalThis.studioPerformance?.fields());
        if (payload.segmented && payload.shot_cast) {
          if (!state.storyboard || state.storyboard.source !== rewriteSource(payload)) {
            throw new Error("请先核对分镜与当前素材、时长和描述，再查看逐段清单。");
          }
          payload.segment_prompts = state.storyboard.segments.map(s => s.prompt.trim());
        }
      }
      await check(payload, false);
    } catch (error) {
      toast(error.message, "err");
    } finally {
      button.disabled = false;
    }
  }

  function openTrim(asset, limit = 15) {
    const dialog = $("trimDialog");
    const start = $("trimStart"), end = $("trimEnd"), save = $("trimSave");
    const play = $("trimPlay"), replace = $("trimReplace"), error = $("trimError");
    const player = document.createElement(asset.kind);
    const bound = () => usingCharacter() && castIds().some(id => assetById(id)?.character_profile?.voice_id === asset.id);
    const inProfile = bound();
    const slot = state.mode === "ref" && state.tray.find(t => !t.extend && t.id === asset.id);
    const canReplace = !!slot && !inProfile;
    const project = state.projectId;
    const floorMs = n => Math.floor(n * 1000 + 1e-6) / 1000;
    let duration = asset.duration && floorMs(asset.duration);
    let busy = false, previewing = false, touched = false;
    $("trimSource").textContent = asset.name + (duration ? " · " + duration + " 秒" : "");
    $("trimReplaceRow").classList.toggle("hidden", !canReplace);
    replace.checked = false;
    $("trimHint").textContent = "在本机另存 2–15 秒片段，保留原素材。" +
      (inProfile ? "这段声音已绑定人物，保存后可在「编辑档案」中更换。" : "") +
      (inProfile && slot ? "原音频也在已选素材中，请一并移除并核对编号。" : "") +
      (asset.kind === "video" ? "视频按 24 帧/秒向下取整。" : "");
    player.controls = true;
    player.playsInline = true;
    player.preload = "metadata";
    $("trimPlayer").replaceChildren(player);
    start.value = 0;
    end.value = floorMs(Math.min(limit, duration || 15));
    const range = () => ({start: Number(start.value), end: Number(end.value)});
    const fields = [start, end, replace, $("trimSetStart"), $("trimSetEnd"), $("trimCancel"), $("trimClose")];
    function update() {
      const bounds = range();
      const length = Math.round((bounds.end - bounds.start) * 1000) / 1000;
      const invalid = !start.value || !end.value || !Number.isFinite(length) || bounds.start < 0
        || (duration && bounds.end > duration) || length < 2 || length > 15;
      $("trimSpan").textContent = invalid ? "请在原片范围内选 2–15 秒" : "已选 " + length + " 秒";
      $("trimSpan").classList.toggle("refs-warn", !!invalid);
      save.disabled = play.disabled = busy || !!invalid;
      for (const field of fields) field.disabled = busy;
      save.textContent = busy ? "正在截取…" : "保存为新素材";
    }
    start.oninput = end.oninput = () => {
      touched = true;
      error.textContent = "";
      stop();
      update();
    };
    function stop() {
      previewing = false;
      player.pause();
      play.textContent = "预览选段";
    }
    $("trimSetStart").onclick = () => {
      start.value = floorMs(player.currentTime);
      if (Number(end.value) - Number(start.value) < 2) {
        end.value = floorMs(Math.min(duration || Infinity, Number(start.value) + limit));
      }
      start.oninput();
    };
    $("trimSetEnd").onclick = () => {
      end.value = floorMs(Math.min(duration || Infinity, player.currentTime));
      if (Number(end.value) - Number(start.value) > 15) start.value = floorMs(Number(end.value) - limit);
      end.oninput();
    };
    player.onloadedmetadata = () => {
      if (!duration && Number.isFinite(player.duration)) {
        duration = floorMs(player.duration);
        if (!touched) end.value = floorMs(Math.min(duration, limit));
        update();
      }
    };
    player.onerror = () => { error.textContent = "浏览器无法预览该格式，仍可输入秒数后用本机 FFmpeg 截取。"; };
    player.ontimeupdate = () => { if (previewing && player.currentTime >= Number(end.value)) stop(); };
    player.onpause = () => { previewing = false; play.textContent = "预览选段"; };
    play.onclick = async () => {
      if (previewing) return stop();
      try {
        player.currentTime = Number(start.value);
        previewing = true;
        play.textContent = "暂停预览";
        await player.play();
      } catch {
        stop();
        player.onerror?.();
      }
    };
    $("trimClose").onclick = $("trimCancel").onclick = () => { if (!busy) dialog.close(); };
    dialog.oncancel = event => { if (busy) event.preventDefault(); };
    dialog.onclose = () => {
      player.onerror = player.onloadedmetadata = player.onpause = null;
      stop();
      player.removeAttribute("src");
      player.load();
    };
    save.onclick = async () => {
      if (busy || save.disabled) return;
      const change = canReplace && replace.checked;
      busy = true;
      stop();
      update();
      error.textContent = "";
      try {
        const result = await api("/api/assets/" + encodeURIComponent(asset.id) + "/trim",
          {method: "POST", body: JSON.stringify(range())});
        const clip = result.asset;
        state.assets = [clip, ...state.assets.filter(a => a.id !== clip.id)];
        const apply = change && project === state.projectId && state.mode === "ref" &&
          state.tray.includes(slot) && slot.id === asset.id && !slot.extend &&
          !bound();
        if (apply) {
          state.tray = state.tray.map(t => t === slot ? {...t, id: clip.id} : t);
          // Relink only the consciously replaced slot. Other lost mentions stay unresolved.
          for (const links of [state.takeRefs, state.promptRefs]) {
            const refs = links?.[mentionType(asset.kind)];
            if (refs) for (const key of Object.keys(refs)) if (refs[key] === asset.id) refs[key] = clip.id;
          }
        }
        renderAssets();
        renderTray();
        dialog.close();
        toast(apply ? "已另存并替换当前参考，请核对分镜。" :
          "已存入素材库，当前引用未变。" + clip.name, "ok");
      } catch (e) {
        error.textContent = e.message;
      } finally {
        busy = false;
        update();
      }
    };
    play.textContent = "预览选段";
    error.textContent = "";
    update();
    player.src = "/media/library/" + encodeURIComponent(asset.file);
    dialog.showModal();
  }

  function init() {
    $("checkRefs").onclick = () => preview(false);
    $("checkBatchRefs").onclick = () => preview(true);
  }

  return {init, needed, allow: (payload, inspect) => check(payload, true, inspect), trimButton};
})();
