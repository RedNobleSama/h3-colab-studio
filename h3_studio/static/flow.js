/* Guided creation uses the same composer, validation and submission path as expert mode. */
globalThis.studioFlow = (() => {
  let started = false, tracked = null, initialized = false;
  const el = (tag, text) => {
    const item = document.createElement(tag);
    item.textContent = text;
    return item;
  };
  const scroll = target => {
    target?.focus();
    target?.scrollIntoView({block: "center"});
  };
  function step(title, note, label, action) {
    $("flowTitle").textContent = title;
    $("flowTip").textContent = note;
    $("flowNext").textContent = label;
    $("flowNext").onclick = action;
  }
  function locate(job) {
    studioUI.pane("jobs");
    const card = Array.from($("jobList").children).find(item => item.dataset.jobId === job.id);
    card?.scrollIntoView({block:"center"});
  }
  function refresh() {
    if (!initialized) return;
    $("flowChoices").hidden = started;
    $("flowStep").hidden = !started;
    if (!started) {
      $("flowTitle").textContent = "做一条 30 秒短片";
      return;
    }
    const job = state.jobs.find(j => j.id === tracked && (j.project_id || null) === state.projectId);
    const image = state.mode === "image";
    const prompt = $("promptInput");
    if (job && image === (job.mode === "image")) {
      if (job.status === "review") return step("审核镜头", "在任务卡对照画面，决定继续或重拍。", "去审核", () => locate(job));
      if (job.submission_uncertain || job.sync_error || job.status === "unconfirmed") {
        return step("先找回任务", "请核对原队列，避免重复生成。", "查看任务", () => locate(job));
      }
      if (!["done", "cancelled", "error"].includes(job.status)) {
        return step("正在制作", "任务已提交，完成后可以在任务区预览。", "查看进度", () => locate(job));
      }
      if (job.status === "done" && image) return step("选定人物", "挑选一张清晰的人像，点「用作人物参考」。",
        job.batch_id ? "对比候选图" : "查看图片", () => job.batch_id ? showBatch(job) : locate(job));
      if (job.status === "done" && !image) return job.trial_for
        ? step("试拍已完成", "先看小样。满意后点下方生成按钮，正式拍摄将重新生成各段。", "看 4 秒小样", () => locate(job))
        : step("检查成片", "可下载、按分镜剪辑，或到后期成片加字幕配乐。", "查看成片", () => locate(job));
    }
    if (state.mode === "ref" && !usingCharacter() && !state.tray.length) {
      return step("选素材", "从素材库选图，人物图可点「设为人物」。", "选择素材", () => $("chooseMaterial").click());
    }
    if (state.mode === "frames" && !(state.firstId || state.lastId)) {
      return step("选择画面", "至少选一张开场图或结束图。", "选择首帧", () => $("chooseFirst").click());
    }
    if (!prompt.value.trim() && !$("finalPromptInput").value.trim() && !(state.segmented && state.storyboard)) {
      return step(image ? "设计人物" : "写下故事", image ? "描述长相和服装，也可以点「AI 写描述」。" :
        "每行写一个新动作，或让 AI 根据你的想法生成分镜。", "去填写", () => scroll(prompt));
    }
    if (state.segmented && !state.storyboard) {
      return step("拆成分镜", "手动分镜在本机完成，也可点「AI 分镜」让模型规划。", "手动分镜", createManualStoryboard);
    }
    if (state.segmented && state.storyboard) {
      const index = state.storyboard.segments.findIndex(shot => !shot.prompt.trim());
      if (index >= 0) return step("补充第 " + (index + 1) + " 段", "写下与上一段不同的新动作。", "去补充",
        () => scroll($("storyboardList").children[index].querySelector("textarea")));
    }
    if (!$("colabUrlInput").value.trim() || $("workerToken").value) {
      return step("连接算力", "编辑可以离线完成，生成前需连接 Colab。", "连接 Colab", () => studioUI.connect());
    }
    step(image ? "准备生图" : "核对拍摄计划", "检查实际用到的素材、文字和生成次数，确认后才提交。",
      "核对清单", () => $("btnGenerate").click());
  }

  function start(kind) {
    if (kind === "project") return $("projectOpen").click();
    if ($("btnGenerate").disabled || $("btnRewrite").disabled) return toast("请等待当前操作完成。");
    if (!state.storyboard) {
      $("engineInput").value = "enhanced";
      state.segmentPreference = true;
      $("longTakeInput").checked = true;
      setReviewMode("reviewWarningInput");
      syncSecondsUI(30);
      updateEngineUI();
    }
    tracked = null;
    started = true;
    if (kind === "person") $("btnCreateCharacter").click();
    else {
      setMode(kind === "story" ? "text" : "ref");
      if (kind === "assets") $("chooseMaterial").click();
      else $("promptInput").focus();
    }
    refresh();
  }
  function trial(payload) {
    if (!payload.segmented || !["ref", "text"].includes(payload.mode) || payload.tray?.some(t => t.extend)) return null;
    const {segmented, segment_prompts, review, review_on_warning, review_on_unchecked, long_take, continuity_notes,
      shot_states, intentional_repeats, shot_actions, shot_cast, review_first, cloud_autonomous, align_grid, tail_image_ref,
      auto_direct, director_consent, action_review_consent, ...short} = payload;
    return {...short, seconds: 4, trial_for: payload.seconds,
      ...(shot_actions?.[0] ? {shot_actions: [shot_actions[0]]} : {}),
      ...(shot_cast?.[0] != null ? {shot_cast: [shot_cast[0]]} : {}),
      final_prompt: segment_prompts?.[0] || payload.final_prompt || ""};
  }
  function materials(payload, report) {
    const take = report?.takes?.[0];
    if (take) {
      const used = take.shot_references && new Set(take.shot_references.flat());
      const lines = take.references.filter(ref => !used || used.has(ref.label))
        .map(ref => [ref.label, ref.role, ref.name].filter(Boolean).join(" · "));
      if (take.extension) lines.push("接续原片 · " + take.extension);
      if (take.tail_label && !take.shot_usage) lines.push(take.tail_label + " · 自动接入上一段末帧");
      if (take.shot_references) lines.push(payload.segmented
        ? "这里显示全片编号。各段只上传出场者的绑定素材，按段重新编号。上一段的衔接画面仍会保留。"
        : "下方列出本镜实际使用的素材原编号。未出场人物的主图、附图和绑定声音不会上传。");
      return lines;
    }
    const name = id => state.assets.find(a => a.id === id)?.name || "素材已移除";
    if (payload.mode === "frames") return [payload.first_id && "首帧 · " + name(payload.first_id),
      payload.last_id && "尾帧 · " + name(payload.last_id)].filter(Boolean);
    if (payload.mode === "image") return payload.tray.map((t, i) => "图片 " + (i + 1) + " · " + name(t.id));
    return [];
  }
  async function present(payload, report) {
    const dialog = $("planDialog");
    const isImage = payload.mode === "image";
    const preview = trial(payload);
    const count = payload.segmented ? segmentCount(payload.seconds) : payload.count || 1;
    const director = payload.segmented && $("autoDirectInput").checked;
    const retries = globalThis.studioAutoActions?.limit(payload) ?? null;
    const actions = await globalThis.studioActions?.inspect(payload) || [];
    const caps = state.colabInfo?.capabilities;
    const engine = isImage ? IMAGE_ENGINES[payload.engine].label : payload.engine === "enhanced" ? "SelfLift 增强" : "Lite";
    $("planTitle").textContent = isImage ? "核对生图计划" : "核对 " + payload.seconds + " 秒拍摄计划";
    $("planTarget").textContent = [engine, payload.aspect, payload.resolution, payload.colab_url].filter(Boolean).join(" · ");
    $("planBudget").textContent = [
      "GPU 生成 " + count + " 次",
      retries !== null && studioAutoActions.budget(count, retries) + "，另行确认",
      retries !== null && payload.character_id && studioAutoActions.compare() && "另附当段人物主图缩略图",
      director ? "AI 导演最多 " + (count - 1) + " 次，另行确认" : retries === null && "不调用 AI 改写",
      payload.segmented ? "本机拼接" : "下载到本机",
    ].filter(Boolean).join("　·　");
    const warnings = [];
    if (!caps) warnings.push("尚未验证当前算力端，请核对地址。");
    if (payload.segmented && !payload.segment_prompts) warnings.push("各段共用描述，可能重复相同动作。建议先建立分镜。");
    const matches = globalThis.studioContinuity?.risks(payload.segment_prompts || [], payload.intentional_repeats) || [];
    const repeat = matches.find(item => item && !item.intentional);
    if (repeat) warnings.push("第 " + repeat.shot + " 段与第 " + repeat.previous + " 段动作文字相同，可能重复。");
    const concern = actions.findIndex(a => a.warnings.length);
    if (concern >= 0) warnings.push((actions.length > 1 ? "第 " + (concern + 1) + " 段" : "") +
      "有动作细节待核对，可补充接收位置或操作步骤。");
    const fix = $("planFix");
    const fixShots = payload.segmented && (!payload.segment_prompts || repeat);
    fix.hidden = !fixShots && concern < 0;
    fix.textContent = !fixShots ? "补充动作" : state.storyboard ? "查看重复段" : "手动分镜";
    if (!isImage && payload.resolution === "1080p") {
      warnings.push("1080p 原生生成显存消耗较大（已自动开启分块高分采样），推荐 A100；使用 L4 24GB 建议生成 720p 后用「AI 视频增强」超分到 1080p / 2K / 4K。");
    }
    if (payload.segmented && caps?.motion_context === false) warnings.push("缺少 Motion Context，无法分段接续。");
    if (payload.segmented && payload.last_id && caps?.end_guide === false) warnings.push("缺少尾帧引导节点。");
    if (payload.mode === "frames" && payload.aspect && payload.aspect !== "auto") {
      const ratios = { "16:9": 16 / 9, "9:16": 9 / 16, "1:1": 1, "4:3": 4 / 3, "3:4": 3 / 4, "21:9": 21 / 9 };
      const targetRatio = ratios[payload.aspect];
      if (targetRatio) {
        const frames = [payload.first_id, payload.last_id]
          .filter(Boolean)
          .map(id => (state.assets || []).find(a => a.id === id))
          .filter(a => a?.width && a?.height);
        const mismatched = frames.find(a => {
          const r = a.width / a.height;
          return Math.max(r / targetRatio, targetRatio / r) > 1.2;
        });
        if (mismatched) {
          warnings.push(`首/尾帧原图（${mismatched.width}×${mismatched.height}）与所选画幅（${payload.aspect}）比例差异较大，生成时将居中裁切，可能切掉人物头顶或手部。建议改为「跟随参考/首帧」。`);
        }
      }
    }
    const activeSeries = (state.jobs || []).filter(j => j.segmented && ["queued", "running", "preparing", "submitting", "downloading"].includes(j.status)).length;
    if (payload.segmented && activeSeries > 0) {
      warnings.push(`当前已有 ${activeSeries} 条长视频正在排队或执行，建议等其完成或先存节点暂停后再提交，避免断线波及多条任务。`);
    }
    const missing = isImage ? (payload.engine === "h3_image" ? "h3_image" : "sd_image") : payload.engine;
    if (caps?.[missing] === false) warnings.push("算力端未检测到 " + engine + " 所需的模型或节点。" +
      (caps.missing?.[missing] || []).slice(0, 4).join("、"));
    $("planWarning").textContent = warnings.join(" ");
    const refs = materials(payload, report);
    $("planInputs").hidden = !refs.length;
    $("planMaterials").replaceChildren(...refs.map(line => el("div", line)));
    const shared = payload.final_prompt.trim() || payload.prompt.trim();
    const prompts = payload.segment_prompts || Array(payload.segmented ? count : 1).fill(shared);
    $("planSource").textContent = payload.segment_prompts ? "分镜与时长" : payload.final_prompt.trim() ? "最终提示词" : "主描述";
    let frame = 0;
    const total = Math.round((payload.seconds || 0) * 24);
    const rows = prompts.map((prompt, i) => {
      const row = el("div", "");
      if (payload.segmented) {
        const end = frame + Math.floor(total / count) + (i < total % count ? 1 : 0);
        row.append(el("strong", "第 " + (i + 1) + " 段 · " + +(frame / 24).toFixed(2) + "–" + +(end / 24).toFixed(2) + " 秒"));
        frame = end;
      }
      if (payload.shot_states) {
        const edge = el("div", "起点 · " + (payload.shot_states[i] || "随画面") + "　→　终点 · " +
          (payload.shot_states[i + 1] || "随画面"));
        edge.className = "plan-edge";
        row.append(edge);
      }
      if (payload.intentional_repeats?.includes(i + 1)) row.append(el("div", "已标记有意重复，仍检查画面。"));
      if (payload.shot_cast) {
        const shot = payload.shot_cast[i];
        const cast = el("div", shot?.length > 1
          ? "按顺序表演\n" + shot.map((person, j) => (j+1) + ". " + studioPerformance.describe([person])).join("\n")
          : "出场 · " + studioPerformance.describe(shot));
        cast.className = "plan-edge";
        row.append(cast);
        const seconds = (Math.floor(total / count) + (i < total % count ? 1 : 0)) / 24;
        const reading = studioPerformance.timing(payload.shot_cast[i], seconds);
        if (reading) {
          const line = el("small", reading.value + "。原文已有的台词只写入提示词一次。");
          if (reading.long) line.className = "caution";
          row.append(line);
        }
        const take = report?.takes?.[0], labels = take?.shot_references?.[i];
        if (labels) {
          const tail = take.shot_usage?.[i]?.tail_label;
          row.append(el("small", "原素材编号 · " + (labels.join("  ") || "无独立参考") +
            (tail ? "　衔接帧 · 本段 " + tail : "")));
        }
      }
      row.append(document.createTextNode(prompt || "尚未填写"));
      if (payload.shot_actions?.[i]) row.append(el("div", "本段要求 · " + payload.shot_actions[i]));
      const action = actions[i] || actions[0];
      if (action && (payload.segment_prompts || !i)) row.append(studioActions.display(action,
        payload.segmented && !payload.segment_prompts ? "每段共用的动作提示" : "本机动作提示"));
      return row;
    });
    if (payload.sound_mode) rows.unshift(el("div", "声音 · " + SOUND_LABELS[payload.sound_mode] +
      "　" + SOUND_HINTS[payload.sound_mode]));
    if (payload.action_notes) rows.unshift(el("div", "全片动作要求 · " + payload.action_notes));
    if (payload.action_logic === false) rows.unshift(el("div", "动作与物体 · 已关闭"));
    if (payload.continuity_notes) rows.push(el("div", "连续性要求 · " + payload.continuity_notes));
    if (payload.negative_prompt) rows.push(el("div", "负面词 · " + payload.negative_prompt));
    if (payload.checkpoint) rows.push(el("div", "底模 · " + payload.checkpoint));
    if (payload.lora_name) rows.push(el("div", "LoRA · " + payload.lora_name + " × " + payload.lora_strength));
    if (payload.style_lora_name) rows.push(el("div", "风格 LoRA · " + payload.style_lora_name + " × " + payload.style_lora_strength));
    if (payload.compare_loras) rows.push(el("div", payload.style_lora_name
      ? "同种子对照 · 第一张只用第一项，第二张叠加风格。"
      : "同种子对照 · 第一张只用底模，第二张加上 LoRA。"));
    $("planShots").replaceChildren(...rows);
    $("planPreviewHint").textContent = preview
      ? "试拍使用" + (payload.segment_prompts ? "首段描述" : "共用描述") + (payload.shot_cast ? "和首段出场安排" : "") +
        "，单独生成 4 秒，不附带长片起止状态，不调用 AI 导演或自动检查。不会续拍或覆盖分镜。之后正式拍摄需另生成 " + count + " 段。" : "";
    $("planPreview").hidden = !preview;
    $("planSubmit").textContent = isImage ? "生成 " + count + " 张" : "正式拍摄 " + payload.seconds + " 秒";
    return new Promise(resolve => {
      let choice = null;
      function finish(value) { choice = value; dialog.close(); }
      $("planBack").onclick = $("planClose").onclick = () => finish(null);
      fix.onclick = () => {
        finish(null);
        if (!fixShots) {
          const shot = payload.segmented && state.storyboard && $("shotInteraction" + concern);
          if (!shot) $("actionOptions").open = true;
          scroll(shot || $("actionNotes"));
          return;
        }
        if (!state.storyboard) createManualStoryboard();
        const row = $("storyboardList").children[(repeat?.shot ?? 1) - 1];
        if (row) scroll(row.querySelector("textarea"));
      };
      $("planSubmit").onclick = () => finish(payload);
      $("planPreview").onclick = () => finish(preview);
      dialog.onclose = () => resolve(choice);
      dialog.showModal();
      dialog.querySelector(".modal-body").scrollTop = 0;
    });
  }
  async function choose(payload) {
    const stamp = () => JSON.stringify([collectRequestPayload(), state.storyboard, globalThis.studioPerformance?.snapshot(), state.projectId,
      $("colabUrlInput").value.trim(), $("autoDirectInput").checked, globalThis.studioAutoActions?.mode(), globalThis.studioAutoActions?.compare()]);
    const before = stamp();
    let chosen;
    if (globalThis.studioReferences?.needed(payload)) {
      const ok = await studioReferences.allow(payload, async report => {
        chosen = await present(payload, report);
        return !!chosen;
      });
      if (!ok) return null;
    } else chosen = await present(payload);
    if (chosen && (before !== stamp() || $("workerToken").value)) {
      throw new Error("创作内容或算力地址已变化，请重新核对。本次未提交。");
    }
    return chosen;
  }
  function init() {
    initialized = true;
    const visibility = hidden => {
      $("flow").hidden = hidden;
      $("flowOpen").hidden = !hidden;
      try { localStorage.setItem("h3.hideGuide", hidden ? "1" : "0"); } catch {}
      refresh();
    };
    try { visibility(localStorage.getItem("h3.hideGuide") === "1"); } catch { refresh(); }
    $("flowHide").onclick = () => visibility(true);
    $("flowOpen").onclick = () => visibility(false);
    $("flowHome").onclick = () => { started = false; tracked = null; refresh(); };
    document.querySelectorAll("[data-start]").forEach(btn => { btn.onclick = () => start(btn.dataset.start); });
    $("editorBody").addEventListener("input", refresh);
    $("editorBody").addEventListener("change", refresh);
    $("colabUrlInput").addEventListener("input", refresh);
  }
  return {init, refresh, choose, trial,
    submitted(job) { tracked = job.id; refresh(); },
    reset() { tracked = null; started = false; refresh(); }};
})();
