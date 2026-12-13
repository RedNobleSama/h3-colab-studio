/* Per-take preview and edits. The server checks the revision shown in this dialog. */
(() => {
  let dialog, busy = false;
  const field = name => dialog.querySelector("[data-review=" + name + "]");

  function init() {
    if (dialog) return;
    dialog = document.createElement("dialog");
    dialog.className = "studio-dialog review-dialog";
    dialog.setAttribute("aria-labelledby", "reviewTitle");
    dialog.innerHTML = `
      <header>
        <h2 id="reviewTitle" data-review="title"></h2>
        <button class="btn btn-sm btn-ghost" data-review="close" aria-label="关闭审核">关闭</button>
      </header>
      <p class="review-warning review-reason" data-review="reason" role="status" hidden></p>
      <div class="review-grid">
        <div>
          <div class="review-pickers">
            <select aria-label="选择分段" data-review="segment"></select>
            <select aria-label="选择版本" data-review="version"></select>
          </div>
          <video data-review="video" preload="metadata" controls playsinline aria-label="原始分段预览"></video>
          <div class="review-cuts" data-review="cuts" role="group" aria-label="剪辑点画面对照" hidden></div>
          <div class="review-meta">
            <span data-review="duration"></span>
            <button class="btn-link" data-review="inspect">复核本段动作</button>
            <a data-review="download">下载原段</a>
          </div>
          <p class="review-raw-note" data-review="rawNote"></p>
        </div>
        <div class="review-fields">
          <fieldset class="review-policy" data-review="scope" aria-describedby="reviewPlan" hidden>
            <legend>重拍范围</legend>
            <label><input type="radio" name="retakeScope" data-review="onward">从这段起重拍</label>
            <label><input type="radio" name="retakeScope" data-review="only">只重拍这一段</label>
          </fieldset>
          <p id="reviewPlan" data-review="note" role="status"></p>
          <p class="review-warning" data-review="warning" role="status" hidden></p>
          <div class="action-card review-observation" data-review="observation" hidden></div>
          <label class="review-match" data-review="matchBox" hidden>
            <input type="checkbox" data-review="match">
            <span>用下一段首帧引导本段结尾<small>会额外上传 1 张图到 Colab，有助于衔接动作。</small></span>
          </label>
          <div class="review-prompt-head">
            <label for="reviewPrompt">本段提示词</label>
            <div class="review-assist">
              <button class="btn btn-sm" data-review="writeRetake">AI 写重拍词</button>
              <button class="btn btn-sm btn-ghost" data-review="undoRetake" hidden>撤销改写</button>
            </div>
          </div>
          <textarea id="reviewPrompt" rows="4" data-review="prompt" aria-describedby="reviewRetakeStatus"></textarea>
          <label data-review="actionBox">本段动作要求（重拍时使用）
            <input type="text" maxlength="180" data-review="interaction" placeholder="例如，先接稳包裹，递出的人再松手">
          </label>
          <p id="reviewRetakeStatus" data-review="retakeStatus" role="status"></p>
          <label data-review="seedBox">重拍种子（-1 随机）
            <input type="number" min="-1" max="9007199254740991" step="1" data-review="seed">
          </label>
          <label data-review="urlBox">生成使用的 Colab 地址
            <input type="text" data-review="url" spellcheck="false" autocomplete="off">
          </label>
          <section class="review-next" data-review="nextBox" hidden>
            <div class="review-meta">
              <label for="reviewNext" data-review="nextLabel"></label>
              <button class="btn btn-sm btn-ghost" data-review="reset">还原原稿</button>
            </div>
            <textarea id="reviewNext" rows="6" data-review="next" aria-describedby="reviewDraft"></textarea>
            <label data-review="nextActionBox">下一段动作要求
              <input type="text" maxlength="180" data-review="nextAction">
            </label>
            <div class="review-assist">
              <button class="btn btn-sm" data-review="suggest">AI 看画面续写</button>
              <button class="btn btn-sm btn-ghost" data-review="undo" hidden>撤销 AI 续写</button>
            </div>
            <p id="reviewDraft" data-review="draft" role="status"></p>
            <div class="review-director" data-review="director" hidden>
              <strong>通过后如何续拍</strong>
              <label><input type="checkbox" data-review="skip">直接使用上方草稿，跳过本次 AI 续写</label>
              <label><input type="checkbox" data-review="disableDirector">从现在起关闭本任务的 AI 导演</label>
              <p data-review="directorNote" role="status"></p>
            </div>
          </section>
          <div class="review-director" data-review="automation" hidden>
            <label><input type="checkbox" data-review="disableChecks">通过后关闭本任务后续的 AI 动作检查和自动重拍</label>
            <p data-review="checkNote"></p>
          </div>
        </div>
      </div>
      <div class="review-error" role="alert" data-review="error"></div>
      <footer>
        <button class="btn btn-secondary" data-review="retake">重拍本段</button>
        <button class="btn btn-primary" data-review="approve"></button>
      </footer>`;
    dialog.onclose = () => {
      const video = field("video");
      video.pause();
      video.removeAttribute("src");
      video.load();
      field("cuts").replaceChildren();
    };
    document.body.appendChild(dialog);
  }

  function showCuts(job, file) {
    const strip = field("cuts"), video = field("video");
    strip.replaceChildren();
    strip.hidden = job.status !== "review";
    video.hidden = false;
    if (strip.hidden) return;
    const path = "/api/jobs/" + encodeURIComponent(job.id) + "/cut-preview" +
      "?index=" + job.segment_index + "&file=" + encodeURIComponent(file) + "&slot=";
    const frames = [["start", "本段开头"], ["end", "本段结尾"]];
    if (job.segment_index || job.extend) {
      frames.unshift(["previous", job.segment_index ? "上段结尾" : "原片结尾"]);
    }
    if ((job.retake_only || job.repair_existing) && job.segment_index + 1 < job.segments.length) {
      frames.push(["next", "下段开头"]);
    }
    let enlarged = null;
    for (const [slot, label] of frames) {
      const button = document.createElement("button"), image = document.createElement("img");
      const caption = document.createElement("span");
      button.type = "button";
      button.disabled = true;
      image.alt = "";
      function size(big) {
        button.setAttribute("aria-pressed", String(big));
        button.title = big ? "返回视频" : "放大" + label;
        caption.textContent = big ? label + " · 点击返回视频" : label;
      }
      size(false);
      image.onload = () => { button.disabled = false; };
      image.onerror = () => {
        image.hidden = true;
        button.disabled = true;
        button.title = "画面读取失败，仍可播放原段";
        caption.textContent = label + "暂不可用";
      };
      button.onclick = () => {
        if (enlarged) enlarged(false);
        enlarged = enlarged === size ? null : size;
        video.hidden = !!enlarged;
        if (enlarged) {
          video.pause();
          enlarged(true);
        }
      };
      button.appendChild(image);
      button.appendChild(caption);
      strip.appendChild(button);
      // Each version gets its own elements so a late load can't replace another take's still.
      image.src = path + slot;
    }
  }

  function choices(select, labels) {
    select.replaceChildren();
    labels.forEach((label, index) => {
      const option = document.createElement("option");
      option.value = String(index);
      option.textContent = label;
      select.appendChild(option);
    });
    select.value = "0";
  }

  // Mirror the saved rewriter configuration. Never infer the destination from
  // unsaved form values or pass credentials to the review API.
  function service() {
    const rw = globalThis.studioWriter?.route?.(true) || (typeof state !== "undefined" && state.config?.rewriter);
    if (rw?.provider === "gemini") {
      if (!rw.gemini?.has_key) throw new Error("请先在设置中保存 Gemini API Key，也可直接手动修改。");
      const model = rw.gemini.model?.trim() || "gemini-2.5-flash";
      return {
        name: `Google Gemini · ${model}`,
        endpoint: `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(model)}:generateContent`,
        params: { provider: "gemini", expected_model: rw.gemini.model },
      };
    }
    if (rw?.provider === "openai" && rw.openai?.base_url?.trim()) {
      const base = rw.openai.base_url.trim().replace(/\/+$/, "");
      const endpoint = base.endsWith("/chat/completions") ? base : base + "/chat/completions";
      const model = rw.openai.model?.trim() || "默认模型";
      return {
        name: `OpenAI 兼容接口 · ${model}`, endpoint,
        params: { provider: "openai", base_url: rw.openai.base_url, expected_model: rw.openai.model },
      };
    }
    throw new Error("请在设置中配置支持图片的改写服务，也可直接手动修改。");
  }

  function openSingle(job, index) {
    if (busy || dialog?.open || !job?.segmented || job.status !== "done" ||
        !Number.isInteger(index) || !job.segments?.[index]?.file) return false;
    open(job, index);
    return true;
  }

  function open(job, fixedIndex, suggestion) {
    init();
    const fork = job.status === "done";
    const fromEditor = fixedIndex !== undefined && suggestion === undefined;
    const singleReview = !fork && job.retake_only === true;
    const scan = !fork && job.repair_existing;
    const remaining = scan ? scan.filter(i => i > job.segment_index) : [];
    const restore = !fork && job.status !== "review";
    const segment = field("segment"), version = field("version"), video = field("video");
    const onward = field("onward"), only = field("only"), match = field("match");
    const approve = field("approve"), retake = field("retake"), error = field("error");
    const prompt = field("prompt"), seed = field("seed"), url = field("url");
    const interaction = field("interaction"), nextAction = field("nextAction");
    field("actionBox").hidden = restore || job.action_logic === false;
    field("nextActionBox").hidden = !job.action_logic;
    const writeRetake = field("writeRetake"), undoRetake = field("undoRetake");
    const next = field("next"), suggest = field("suggest"), reset = field("reset"), undo = field("undo");
    const edits = new Map();
    let takes, take, beforeAI = null, beforeRetake = null;
    field("title").textContent = fromEditor ? `只重拍原片第 ${fixedIndex + 1} 段`
      : job.single_take ? (restore ? "找回旧版" : fork ? "比较版本与重拍" : "审核视频")
      : fork ? "分段重拍" : restore ? "找回旧版" : singleReview ? "审核单段重拍" : "审核分段";
    field("rawNote").textContent = job.single_take ? (job.extend ? "这里仅预览新增画面，保留原片。" : "这里预览当前所选版本。")
      : "这里预览完整原段。拼接时会按计划时长裁切或补帧。";
    const reason = field("reason");
    reason.textContent = job.status === "review" ? job.review_message || ({
      warning: "画面检查发现异常，已暂停。请核对衔接画面，选择通过或重拍。",
      unchecked: "画面检测未完成，已暂停。请手动核对后继续。",
      director_error: "AI 导演未完成续写。可使用原稿或手动修改后继续。",
      action_conflict: "结尾可能与动作要求冲突。请先复核本段动作，再决定重拍或通过。",
      retake: "重拍已完成，请选择要保留的版本。",
    }[job.review_reason] || "") : "";
    reason.hidden = !reason.textContent;
    choices(segment, job.segments.map((s, i) => `第 ${i + 1} / ${job.segments.length} 段`));
    segment.value = String(fork ? fixedIndex ?? 0 : job.segment_index);
    const lockScope = !fork || fromEditor || !!job.single_take;
    segment.disabled = field("scope").hidden = lockScope;
    only.checked = fixedIndex !== undefined || !!job.single_take;
    onward.checked = !only.checked;
    match.checked = false;
    const single = () => fork ? fromEditor || only.checked : singleReview || !!scan;
    const hasNext = () => Number(segment.value) + 1 < job.segments.length;
    const matchNext = () => single() && hasNext() && (fork ? match.checked : !!job.match_next);
    prompt.readOnly = restore;
    writeRetake.hidden = restore;
    field("seedBox").hidden = field("urlBox").hidden = retake.hidden = restore;
    approve.hidden = fork;
    url.value = job.colab_url || (job.repair_existing && $("colabUrlInput").value.trim()) || "";
    const joins = scan ? !remaining.length : singleReview || job.segment_index === job.segments.length - 1;
    const autoContinue = job.review === false;
    approve.textContent = restore ? "恢复此版到待审核" : job.single_take ? "通过并保存此版"
      : scan ? (joins ? "通过并保存成片" : "通过并继续检查")
      : singleReview ? "通过并本地拼接" : joins ? "通过并拼接成片"
      : autoContinue ? "通过并恢复自动生成" : "通过并生成下一段";

    const canEditNext = !restore && !fork && !joins && !scan;
    const continuity = [job.long_take && "连续镜头设置", job.continuity_notes && "连续性要点",
      job.shot_states && "分镜起止状态", job.action_logic !== false && "已填动作要求"].filter(Boolean);
    const extra = continuity.length ? "、" + continuity.join("、") : "";
    const direct = canEditNext && job.auto_direct;
    const automatic = !restore && !fork && !joins && job.action_review && !job.action_review.disabled;
    const disableChecks = field("disableChecks");
    disableChecks.checked = false;
    disableChecks.onchange = () => {
      if (scan) approve.textContent = disableChecks.checked ? "通过并结束检查" : "通过并继续检查";
    };
    field("automation").hidden = !automatic;
    field("checkNote").textContent = automatic ? globalThis.studioAutoActions?.reminder(job) || "" : "";
    const skip = field("skip"), disableDirector = field("disableDirector");
    const directorPaused = ["director_error", "action_conflict"].includes(job.review_reason);
    let preferSkip = directorPaused;
    disableDirector.checked = false;
    field("director").hidden = !direct;
    const target = job.director_target || {};
    const destination = [target.provider === "gemini" ? "Google Gemini" : target.base_url, target.model]
      .filter(Boolean).join(" · ") || "本任务指定的改写服务";
    const original = canEditNext ? job.segments[job.segment_index + 1].prompt : "";
    const originalAction = canEditNext ? job.segments[job.segment_index + 1].action_note || "" : "";
    nextAction.value = originalAction;
    field("nextBox").hidden = !canEditNext;
    next.value = original;
    field("nextLabel").textContent = `下一段提示词 · 第 ${job.segment_index + 2} 段`;
    const changed = () => canEditNext && (next.value.trim() !== original.trim() || nextAction.value.trim() !== originalAction);
    const canClose = () => !busy && (!changed() || confirm("下一段草稿尚未提交。放弃草稿并关闭审核吗？"));
    dialog.oncancel = event => { if (!canClose()) event.preventDefault(); };
    field("close").onclick = () => { if (canClose()) dialog.close(); };

    function directorStatus() {
      if (!direct) return;
      const edited = changed() || beforeAI !== null;
      skip.checked = disableDirector.checked || edited || preferSkip;
      skip.disabled = busy || disableDirector.checked || edited;
      disableDirector.disabled = busy;
      field("directorNote").textContent = disableDirector.checked ? "通过后关闭自动续写，保留各段草稿。"
        : edited ? "将采用已编辑的草稿，AI 不会再改写下一段。"
        : skip.checked ? "下一段沿用原稿。取消跳过可启用本次自动续写。"
        : (directorPaused ? "将重新请求 " : "将请求 ") + destination + " 看画面续写下一段，可能收费。";
    }
    skip.onchange = () => { preferSkip = skip.checked; directorStatus(); };
    disableDirector.onchange = directorStatus;
    function draftStatus(message = "") {
      directorStatus();
      reset.disabled = busy || !changed();
      undo.hidden = beforeAI === null;
      field("draft").textContent = message || (changed()
        ? "草稿已修改。通过本段时才会提交。"
        : "可手动编辑，也可让 AI 参考本段结尾。通过本段时才会提交。");
    }
    function setBusy(value) {
      busy = value;
      for (const input of [field("close"), retake, approve, writeRetake, undoRetake, suggest, undo, next, prompt, seed,
                           url, onward, only, match, interaction, nextAction, disableChecks, field("inspect")]) {
        input.disabled = busy;
      }
      reset.disabled = busy || !changed();
      segment.disabled = busy || lockScope;
      version.disabled = busy || takes.length === 1;
      directorStatus();
    }
    nextAction.oninput = next.oninput = () => {
      error.textContent = "";
      draftStatus();
    };
    reset.onclick = () => {
      next.value = original;
      nextAction.value = originalAction;
      beforeAI = null;
      next.oninput();
    };
    undo.onclick = () => {
      if (beforeAI === null) return;
      next.value = beforeAI;
      beforeAI = null;
      next.oninput();
    };

    function retakeStatus() {
      undoRetake.hidden = beforeRetake === null;
      field("retakeStatus").textContent = beforeRetake === null ? "" : "已填入重拍草稿。可继续编辑，点击重拍时才会使用。";
    }
    prompt.oninput = () => { error.textContent = ""; };
    undoRetake.onclick = () => {
      if (busy || beforeRetake === null) return;
      prompt.value = beforeRetake;
      beforeRetake = null;
      error.textContent = "";
      retakeStatus();
    };
    writeRetake.onclick = () => {
      if (busy || restore) return;
      error.textContent = "";
      if (!globalThis.studioWriter?.request) {
        error.textContent = "AI 改写功能未加载，请刷新页面或手动编辑。";
        return;
      }
      const index = Number(segment.value);
      const neighbors = {};
      if (single()) {
        if (index) neighbors.previous = job.segments[index - 1].prompt;
        if (hasNext()) neighbors.following = job.segments[index + 1].prompt;
      }
      return globalThis.studioWriter.request({
        button: writeRetake,
        read: () => ({
          kind: "retake", original: take.prompt, text: prompt.value,
          ...(job.shot_cast?.[index] != null ? {shot_cast:[job.shot_cast[index]]} : {}),
          seconds: job.segments[Number(segment.value)].seconds, ...neighbors,
          ...(job.sound_mode ? { sound_mode: job.sound_mode } : {}),
          ...(job.long_take ? { long_take: true } : {}),
          ...(job.continuity_notes ? { continuity_notes: job.continuity_notes } : {}),
          ...(job.shot_states ? {shot_states: job.shot_states.slice(index, index + 2)} : {}),
          ...(job.action_logic === false ? {action_logic: false} : {}),
          ...(job.action_notes ? {action_notes: job.action_notes} : {}),
          ...(interaction.value.trim() ? {action_note: interaction.value.trim()} : {}),
        }),
        disclosure: "所选版本的原提示词、本段当前草稿及本段时长" + extra +
          (Object.keys(neighbors).length ? "、相邻已保留分镜的提示词（仅文字）" : ""),
        apply: result => {
          beforeRetake = prompt.value;
          prompt.value = result.prompt;
          retakeStatus();
        },
        error: message => { error.textContent = message; },
        busy: setBusy,
      });
    };

    function preview() {
      if (take) edits.set(take.file, { prompt: prompt.value, seed: seed.value, action: interaction.value, beforeRetake });
      const part = job.segments[Number(segment.value)];
      take = takes[Number(version.value)];
      const source = "/media/outputs/" + encodeURIComponent(take.file);
      video.src = source;
      showCuts(job, take.file);
      field("download").href = source;
      field("download").download = take.file;
      const duration = take.output_frames ? take.output_frames / 24 : part.seconds;
      field("duration").textContent = `成片取 ${duration.toFixed(2)} 秒 · 种子 ${take.seed}`;
      const warning = field("warning");
      const index = Number(segment.value);
      const edges = job.shot_states?.slice(index, index + 2);
      const check = globalThis.studioContinuity?.check(take, index, job, true) ?? take.continuity?.warning;
      warning.textContent = [edges?.some(Boolean) && "起点 · " + (edges[0] || "随画面") +
        " → 终点 · " + (edges[1] || "随画面"), job.action_notes && "全片动作要求 · " + job.action_notes,
        take.action_note && "本段要求 · " + take.action_note,
        job.shot_cast && "出场 · " + studioPerformance.describe(job.shot_cast[index]), check].filter(Boolean).join("　");
      warning.classList?.toggle("muted", !!take.continuity?.available && !take.continuity.warning);
      warning.hidden = !warning.textContent;
      const observation = field("observation");
      observation.textContent = globalThis.studioAutoActions?.details(take, !globalThis.studioActionReport) || "";
      observation.hidden = !observation.textContent;
      if (take.action_report?.times?.length) {
        globalThis.studioActionReport?.times(observation, take.action_report, [video], () => {
          if (video.hidden) showCuts(job,take.file);
        });
      }
      const edit = edits.get(take.file);
      prompt.value = edit?.prompt ?? take.prompt;
      interaction.value = edit?.action ?? take.action_note ?? "";
      seed.value = edit?.seed ?? "-1";
      beforeRetake = edit?.beforeRetake ?? null;
      retakeStatus();
      draftStatus(changed() ? "已保留下一段草稿。请检查与新选版本的衔接。" : "");
      error.textContent = "";
    }

    function retakePlan() {
      if (job.single_take) return job.extend ? "GPU 仅重拍新增画面，原片保留。" : "GPU 将重新生成整个镜头。";
      const index = Number(segment.value);
      const shots = job.segments.slice(index, single() ? index + 1 : undefined);
      const seconds = Number(shots.reduce((sum, shot) => sum + shot.seconds, 0).toFixed(2));
      return single()
        ? `GPU 只重拍第 ${index + 1} 段（${seconds} 秒）。审核后沿用其余原分镜，在本机拼接整条新版。`
        : `从第 ${index + 1} 段起逐段生成、逐段审核。共 ${shots.length} 段（${seconds} 秒），每段都会消耗 GPU 算力。`;
    }

    function updateScope() {
      field("matchBox").hidden = !fork || !single() || !hasNext();
      match.checked = false;
      const note = field("note");
      retake.textContent = "重拍本段";
      if (fork) {
        retake.textContent = job.single_take ? "重拍并创建新版" :
          single() ? `仅重拍第 ${Number(segment.value) + 1} 段` : "重拍并创建新版";
        note.textContent = retakePlan() + (fromEditor
          ? "原片和剪辑草稿保留。审核完成后重新打开本地剪辑，选中该段点「换用新版」。" : "原成片保留。");
      } else if (restore) {
        note.textContent = "恢复后仍需审核，不会自动提交生成任务。";
      } else if (job.single_take) {
        note.textContent = "通过会保留当前预览版本。手动重拍后会再次暂停，等你选择。";
      } else if (scan) {
        note.textContent = "通过会采用当前预览版本。手动重拍只影响本段，完成后再次暂停。" +
          (remaining.length ? "待检查第 " + remaining.map(i => i + 1).join("、") + " 段。" : "其余镜头保持不变。");
      } else if (singleReview) {
        note.textContent = "切换版本核对衔接。通过会采用当前预览版本，其余分镜保留，无需连接 Colab。" +
          (matchNext() ? "再次重拍仍会上传下一段首帧。" : "");
      } else {
        note.textContent = "通过会采用当前预览版本。本段提示词和种子的修改仅用于重拍。各版本均可切换查看。";
      }
    }
    only.onchange = onward.onchange = updateScope;

    function pickSegment() {
      const index = Number(segment.value);
      const part = job.segments[index];
      takes = [...(part.versions || [])].reverse();
      if (part.file) takes.unshift(part);
      choices(version, takes.map((v, i) => (singleReview && v.file === job.original_take_file) ||
          (job.repair_existing && v.file === job.original_take_files?.[index])
        ? "原成片版本" : part.file && i === 0 ? "当前版本" : `旧版 ${takes.length - i}`));
      version.disabled = takes.length === 1;
      updateScope();
      preview();
    }
    segment.onchange = pickSegment;
    version.onchange = preview;
    pickSegment();
    if (suggestion !== undefined) interaction.value = suggestion;
    field("inspect").hidden = restore || !globalThis.studioActionReview;
    field("inspect").onclick = () => {
      if (busy) return;
      video.pause();
      studioActionReview.open(job, {index: Number(segment.value), file: take.file, apply(text) {
        if (interaction.value.trim() && interaction.value.trim() !== text && !confirm("替换当前版本的重拍动作要求吗？")) return false;
        interaction.value = text;
        return true;
      }});
    };

    suggest.onclick = async () => {
      if (busy || !canEditNext) return;
      error.textContent = "";
      if (!next.value.trim()) {
        error.textContent = "请先填写下一段提示词。";
        return;
      }
      try {
        const { name, endpoint, params } = service();
        if (!confirm(`AI 看画面续写 · ${name}\n${endpoint}\n\n` +
            "仅发送所选版本末尾的 3 帧画面、本段原提示词和下一段草稿（含时长与末段标记）" + extra + "。" +
            "不发送完整视频或音频。\n本次调用可能收费，结果仅填入草稿。确认发送吗？")) return;
        const draft = next.value;
        setBusy(true);
        draftStatus("正在根据本段结尾续写…");
        const payload = {
          ...params, consent: true, revision: job.review_revision || 0, segment_index: job.segment_index,
          file: take.file, next_prompt: draft.trim(),
          ...(job.action_logic ? {next_action_note: nextAction.value.trim()} : {}),
        };
        const result = await api("/api/jobs/" + encodeURIComponent(job.id) + "/suggest-next",
          { method: "POST", body: JSON.stringify(payload) });
        if (typeof result?.prompt !== "string" || !result.prompt.trim()) throw new Error("AI 未返回有效的建议。");
        beforeAI = draft;
        next.value = result.prompt;
        draftStatus("AI 建议已填入草稿。请核对动作和台词，通过本段时才会提交。");
      } catch (e) {
        error.textContent = e.message;
        draftStatus("草稿已保留，可以继续手动修改。");
      } finally {
        setBusy(false);
      }
    };

    async function submit(action) {
      if (busy) return;
      error.textContent = "";
      const payload = { action, revision: job.review_revision || 0, segment_index: Number(segment.value) };
      if (action === "retake") {
        if (fork && single()) {
          payload.retake_only = true;
          payload.match_next = matchNext();
        }
        payload.prompt = prompt.value.trim();
        if (interaction.value.trim() || job.segments[payload.segment_index].action_note) {
          payload.action_note = interaction.value.trim();
        }
        payload.seed = Number(seed.value);
        if (!payload.prompt) {
          error.textContent = "请填写重拍提示词。";
          return;
        }
        if (!seed.value || !Number.isSafeInteger(payload.seed) || payload.seed < -1) {
          error.textContent = "请填写 -1 或不超过 9007199254740991 的非负整数种子。";
          return;
        }
      } else {
        payload.file = take.file;
        if (action === "approve" && automatic && disableChecks.checked) payload.disable_action_review = true;
        if (action === "approve" && direct) {
          directorStatus();
          if (skip.checked || directorPaused) payload.keep_next_prompt = skip.checked;
          if (disableDirector.checked) payload.disable_director = true;
        }
        if (action === "approve" && changed()) {
          payload.next_prompt = next.value.trim();
          if (job.action_logic) payload.next_action_note = nextAction.value.trim();
          if (!payload.next_prompt) {
            error.textContent = "请填写下一段提示词，或点击「还原原稿」。";
            return;
          }
        }
        if (!restore && (prompt.value !== take.prompt || seed.value !== "-1" || interaction.value !== (take.action_note || "")) &&
            !confirm("已改动的提示词、动作要求或种子仅用于重拍。放弃编辑并通过当前预览版本吗？")) return;
      }
      if (action === "approve" && scan && automatic && !payload.disable_action_review) {
        let text = "保留所选版本，继续检查第 " + remaining.map(i => i + 1).join("、") + " 段。" +
          studioAutoActions.reminder(job);
        if (job.action_review.limit) {
          payload.colab_url = url.value.trim();
          if (!payload.colab_url) {
            error.textContent = "请填写重拍使用的 Colab 地址，或关闭后续检查。";
            return;
          }
          text += "\n若需重拍，使用以下 Colab 地址\n" + payload.colab_url;
        }
        if (!confirm(text)) return;
      }
      if (action === "retake" || (action === "approve" && canEditNext)) {
        payload.colab_url = url.value.trim();
        if (!payload.colab_url) {
          error.textContent = "请填写生成所用的 Colab 地址。";
          return;
        }
        const number = payload.segment_index + (action === "retake" ? 1 : 2);
        const discard = action === "retake" && changed() ? "重拍会放弃下一段未提交的草稿。\n" : "";
        const resume = action === "approve" && autoContinue;
        const count = resume ? job.segments.length - number + 1 : 1;
        let notice = resume
          ? `将从第 ${number} 段起自动生成剩余 ${count} 段，继续消耗 GPU 算力。`
          : `将使用 GPU ${action === "retake" ? "重拍" : "生成"}第 ${number} 段，完成后暂停等待审核。`;
        if (action === "retake" && (fork || singleReview)) {
          notice = retakePlan() + "原成片保留。";
          if (matchNext()) notice += `\n会向下方 Colab 额外上传第 ${number + 1} 段的首帧（1 张图），用于引导本段结尾。`;
        }
        if (action === "approve" && direct) {
          const calls = count - Number(!!payload.keep_next_prompt);
          if (payload.disable_director) notice += "\n通过后关闭本任务的 AI 导演。";
          else {
            if (payload.keep_next_prompt) notice += "\n下一段将直接使用草稿，跳过本次自动续写。";
            if (calls > 0) notice += `\nAI 导演最多调用 ${calls} 次 ${destination}，可能收费。` +
              "每次发送前一段剪辑点前的 3 帧、该段提示词和下一段草稿（含时长与末段标记）" + extra + "。";
          }
        }
        if (action === "approve" && automatic) {
          notice += payload.disable_action_review ? "\n后续不再自动检查动作或重拍。"
            : globalThis.studioAutoActions?.reminder(job) || "";
        }
        if (!confirm(discard + notice + `\n确认使用以下地址吗？\n${payload.colab_url}`)) return;
      }
      setBusy(true);
      try {
        await api("/api/jobs/" + encodeURIComponent(job.id) + "/review",
          { method: "POST", body: JSON.stringify(payload) });
        if (fork) globalThis.studioHistory?.latest();
        dialog.close();
        toast(restore ? "已恢复，请重新审核。" : fork ? "已创建新版，原成片已保留。" : "已确认，请查看任务进度。", "ok");
      } catch (e) {
        error.textContent = e.message;
      } finally {
        setBusy(false);
        await loadJobs();
      }
    }
    retake.onclick = () => submit("retake");
    approve.onclick = () => submit(restore ? "restore" : "approve");
    dialog.showModal();
  }

  async function showSheet(job) {
    const dialog = $("seamsDialog"), status = $("seamsStatus"), save = $("seamsSave");
    const controller = new AbortController();
    let url;
    status.textContent = "正在本机提取各段剪辑点的画面…";
    if (globalThis.studioContinuity) {
      $("seamsNotes").replaceChildren(...studioContinuity.seams(job).map(text => {
        const note = document.createElement("div");
        note.textContent = text;
        return note;
      }));
    }
    save.classList.add("hidden");
    $("seamsImage").replaceChildren();
    $("seamsRetake").onclick = () => { dialog.close(); open(job); };
    dialog.onclose = () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
      $("seamsImage").replaceChildren();
      save.removeAttribute("href");
    };
    dialog.showModal();
    try {
      const res = await fetch("/api/jobs/" + encodeURIComponent(job.id) + "/seams.jpg", {signal: controller.signal});
      if (!res.ok) throw new Error((await res.json()).error || "无法提取衔接画面。");
      const blob = await res.blob();
      if (controller.signal.aborted || !dialog.open) return;
      const image = document.createElement("img");
      image.alt = "逐行对照前一段最后一帧和下一段第一帧";
      url = URL.createObjectURL(blob);
      image.src = save.href = url;
      save.download = job.id + "-seams.jpg";
      save.classList.remove("hidden");
      $("seamsImage").appendChild(image);
      status.textContent = "左边是上一段结尾，右边是下一段开头。时间按成片计算。" +
        (job.extend ? "已计入延伸原片的时长，仅列出新生成段落之间的衔接。" : "");
    } catch (e) {
      if (!controller.signal.aborted) status.textContent = e.message;
    }
  }

  function addActions(job, actions) {
    if (!job.segmented || !job.segments?.length) return;
    if (job.parent_id) {
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.textContent = job.repair_existing ? (job.reused_output ? "成片检查 · 沿用原片" : "成片检查")
        : job.retake_only ? `仅重拍第 ${job.retake_from + 1} 段` : `重拍版 · 第 ${job.retake_from + 1} 段起`;
      actions.appendChild(badge);
    }
    const part = job.segments[job.segment_index];
    const button = document.createElement("button");
    button.className = "btn btn-sm " + (job.status === "review" ? "btn-primary" : "btn-secondary");
    button.onclick = () => job.summary ? studioHistory.open(job, button, open) : open(job);
    if (job.status === "review") {
      button.textContent = job.single_take ? "审核视频" : `审核第 ${job.segment_index + 1} 段`;
    } else if (job.status === "done") {
      button.textContent = job.single_take ? "比较版本与重拍" : "分段重拍";
    } else if (job.retry_stage === "review") {
      button.textContent = "恢复审核";
      button.onclick = () => changeJob(job, button, "retry");
    } else if (["error", "cancelled"].includes(job.status) && part && !part.file && (part.has_versions || part.versions?.length)) {
      button.textContent = "找回旧版";
    } else {
      return;
    }
    actions.appendChild(button);
    if (job.status === "done" && job.segments.length > 1) {
      const sheet = document.createElement("button");
      sheet.className = "btn btn-sm btn-secondary";
      sheet.textContent = "衔接总览";
      sheet.onclick = () => job.summary ? studioHistory.open(job, sheet, showSheet) : showSheet(job);
      actions.appendChild(sheet);
    }
  }

  window.studioReview = { init, addActions, openSingle, open };
})();
