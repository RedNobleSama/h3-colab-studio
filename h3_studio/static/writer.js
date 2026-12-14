/* All helpers produce editable text only. The browser never forwards API keys. */
globalThis.studioWriter = (() => {
  let composing = false;

  function route(vision) {
    const rw = state.config?.rewriter;
    const provider = rw?.vision_provider;
    if (!vision || !provider || provider === "same") return rw;
    const model = rw.vision_model?.trim() || rw[provider]?.model;
    return {...rw, provider, [provider]: {...rw[provider], model}};
  }
  function needsVision(req) {
    if (["negative", "trigger", "retake", "action", "casting"].includes(req.kind)) return false;
    if (["profile", "appearance", "caption"].includes(req.kind) || req.mode === "frames") return true;
    if (req.mode === "text") return false;
    return !!req.character_id || !!req.tray?.some(t =>
      state.assets?.find(a => a.id === (t.id || t))?.kind !== "audio");
  }
  function destination(req = {}) {
    const rw = route(req.kind === "director" || needsVision(req));
    const provider = rw?.provider;
    if (!["gemini", "openai"].includes(provider)) throw new Error("请先在「设置」中选择 AI 服务。");
    const conf = rw[provider];
    const url = provider === "openai" ? conf?.base_url : undefined;
    if (provider === "openai" && !url) throw new Error("请先在「设置」中填写改写接口地址。");
    if (conf?.has_key === false && (!url || !/^https?:\/\/(?:localhost|127\.0\.0\.1|\[::1\])(?=[:/]|$)/i.test(url))) {
      throw new Error("请在「设置」中选择 AI 服务并填写 API Key。");
    }
    const name = provider === "gemini" ? "Google Gemini" : url;
    return {
      title: [name, conf?.model].filter(Boolean).join(" · "),
      params: {expected_provider: provider, expected_model: conf?.model, ...(url ? {expected_url: url} : {}), consent: true},
    };
  }

  async function request({button, read, apply, disclosure, error, busy, replace = "当前草稿", guard}) {
    if (button.disabled) return;
    let started = false;
    try {
      const initial = read();
      if (!initial) return;
      const recipient = destination(initial);
      const snapshot = JSON.stringify(initial);
      const oldGuard = guard?.();
      const project = state.projectId;
      const label = typeof disclosure === "function" ? disclosure(initial) : disclosure;
      if (!confirm(`将发送${label}到 ${recipient.title}，可能产生费用。\n成功后将更新${replace}，不会自动提交生成。确认发送吗？`)) return;
      started = true;
      button.disabled = true;
      button.setAttribute?.("aria-busy", "true");
      busy?.(true);
      const result = await api("/api/prompt-draft", {
        method: "POST", body: JSON.stringify({...initial, ...recipient.params}),
      });
      if (project !== state.projectId || JSON.stringify(read()) !== snapshot || oldGuard !== guard?.() ||
          destination(initial).title !== recipient.title) {
        throw new Error("内容或服务已变化，已保留你的修改。请重新生成提示词。");
      }
      const plan = initial.kind === "casting" || initial.kind === "action" && initial.segment_prompts;
      if (!plan && (typeof result.prompt !== "string" || !result.prompt.trim())) throw new Error("AI 没有返回可用的提示词，请重试。");
      apply(result);
    } catch (err) {
      error(err.message);
    } finally {
      if (started) {
        button.disabled = false;
        button.removeAttribute?.("aria-busy");
        busy?.(false);
      }
    }
  }

  function context(kind) {
    // Send only creative fields to the local endpoint. No worker, job or project settings.
    if (!syncPromptReferences()) throw new Error("请先核对主描述中的素材编号。");
    const invalidNotes = continuityError();
    if (invalidNotes) throw new Error(invalidNotes);
    const {mode, engine, prompt, seconds, aspect, segmented, long_take, continuity_notes, action_logic, action_notes, sound_mode, story_style, tray, first_id, last_id,
      character_id, co_star_ids, cast_roles, expected_character_description, expected_cast} = collectRequestPayload();
    const base = {kind, mode, engine, prompt, seconds, aspect};
    if (kind === "negative") return {...base, final_prompt: $("finalPromptInput").value, negative_prompt: $("sdNegativeInput").value};
    return {...base, segmented, long_take, continuity_notes, action_logic, action_notes, sound_mode, ...(story_style ? {story_style} : {}), tray, first_id, last_id, character_id, co_star_ids, cast_roles,
      expected_character_description, expected_cast};
  }

  function disclose(req) {
    if (req.kind === "casting") return "故事、分镜、时长、角色设定、外观要点、已有出场与台词及连续性要求（仅文字，不发图片或音频）";
    if (req.kind === "action" && req.segment_prompts) {
      return "全部分镜文字、时长、出场与台词、已有动作要求和起止状态、连续性设置及有意重复的段号（仅文字，不发送素材）";
    }
    if (req.kind === "action") return "当前使用的描述或分镜、个人动作、已有全片动作要求（仅文字）";
    const media = req.tray?.length || req.first_id || req.last_id;
    const extra = {batch: "和当前各行文字", segment: "、本段和相邻分镜、已填起止状态", shared: "和共用提示词",
      pair: req.final_prompt ? "、当前正向和负面词" : "和负面词", negative: "、正向和负面词"}[req.kind] || "";
    const fields = "描述、画幅与创作模式" + (req.seconds ? "、时长" : "") +
      (req.long_take || req.continuity_notes ? "、连续镜头设置与要求" : "") +
      (req.action_notes || req.action_note ? "、动作要求" : "") + extra;
    if (!media) return fields;
    return fields + (req.mode === "ref" ? "以及所选参考图、人物要点与角色设定、视频抽帧和音频编号" : "以及所选图片");
  }

  function compose(button, read, replace, apply) {
    if (composing || $("btnRewrite").disabled) return toast("请等待本次 AI 写作完成。");
    const status = $("rewriteStatus");
    return request({
      button, read, replace, disclosure: disclose,
      guard: () => JSON.stringify([$("finalPromptInput").value, state.storyboard, $("writePair").checked]),
      busy(value) {
        composing = value;
        $("btnRewrite").disabled = value;
        $("btnManualStoryboard").disabled = value;
        if (value) status.textContent = "AI 正在写作，请稍候…";
      },
      apply(result) {
        apply(result);
        status.textContent = "草稿已填入，请核对后再提交。";
        toast("AI 已填写草稿，可继续修改。", "ok");
      },
      error(message) {
        status.textContent = message;
        toast(message, "err");
      },
    });
  }

  function writeDescription() {
    const board = state.segmented && state.storyboard;
    const clearFinal = !!$("finalPromptInput").value.trim() && !board;
    return compose($("writeIdea"), () => context("description"),
      "上方描述" + (clearFinal ? "，并清空旧的最终提示词" : "") + (board ? "，原分镜将保留供核对" : ""),
      ({prompt}) => {
        $("promptInput").value = prompt;
        syncPromptReferences(true);
        if (clearFinal) $("btnClearFinalPrompt").click();
        updateStoryboardWarning();
        $("promptInput").focus();
      });
  }

  function writePair() {
    return compose($("btnRewrite"), () => {
      const data = context("pair");
      if (!data.prompt.trim()) data.final_prompt = $("finalPromptInput").value;
      return {...data, negative_prompt: $("sdNegativeInput").value};
    }, "SD 最终提示词和负面提示词", ({prompt, negative_prompt}) => {
      if (typeof negative_prompt !== "string" || !negative_prompt.trim()) throw new Error("缺少负面词，已保留原提示词。");
      state.rewriteSource = rewriteSource(collectRequestPayload());
      $("finalPromptInput").value = prompt;
      $("sdNegativeInput").value = negative_prompt;
      $("finalPromptDetails").open = $("imageAdvanced").open = true;
      updateWordCount();
      $("finalPromptInput").focus();
    });
  }

  function shotButton(label, input, segment, index) {
    const button = document.createElement("button");
    button.className = "btn-link write-shot";
    button.type = "button";
    button.textContent = "AI 写本段";
    button.setAttribute?.("aria-label", `AI 写第 ${index + 1} 段`);
    button.onclick = () => compose(button, () => {
      const parts = state.storyboard?.segments;
      if (!state.segmented || parts?.[index] !== segment) return null;
      const req = context("segment");
      if (state.storyboard.source !== rewriteSource(req)) throw new Error("请先核对素材和连续镜头设置，或按当前时长重新分镜。");
      const edges = state.storyboard.shot_states?.slice(index, index + 2);
      const action = state.storyboard.shot_actions?.[index];
      const shot = globalThis.studioPerformance?.fields().shot_cast?.[index];
      return {...req, index, text: input.value, previous: parts[index - 1]?.prompt || "", following: parts[index + 1]?.prompt || "",
        ...(shot != null ? {shot_cast:[shot]} : {}),
        ...(action && req.action_logic !== false ? {action_note: action} : {}),
        ...(edges?.some(Boolean) ? {shot_states: edges} : {})};
    }, `第 ${index + 1} 段，保留其他段落`, ({prompt}) => {
      input.value = segment.prompt = prompt;
      updateStoryboardWarning();
      input.focus();
    });
    label.appendChild(button);
  }

  function refresh() {
    $("pairOption").classList.toggle("hidden", !usingSD());
    $("writeShared").classList.toggle("hidden", !state.segmented);
    $("writeIdea").textContent = state.segmented ? "AI 写故事" : "AI 写描述";
    $("writeIdea").title = usingSD() ? "根据关键词或底图写英文正向提示词，也可留空让 AI 构思。"
      : "可留空让 AI 从零构思，或输入简短大纲扩写成包含光影、神态、动作、运镜与音效的细腻描述。";
  }

  function init() {
    $("writeIdea").onclick = writeDescription;
    $("writeNegative").onclick = () => compose($("writeNegative"), () => context("negative"), "SD 负面提示词",
      ({prompt}) => {
        $("sdNegativeInput").value = prompt;
        $("sdNegativeInput").focus();
      });
    $("writeShared").onclick = () => compose($("writeShared"),
      () => ({...context("shared"), text: $("finalPromptInput").value}), "各段共用提示词", ({prompt}) => {
        $("finalPromptInput").value = prompt;
        state.rewriteSource = null;
        updateWordCount();
        updateStoryboardWarning();
        $("finalPromptInput").focus();
      });
    $("writeTakes").onclick = () => compose($("writeTakes"),
      () => {
        if (!syncTakeReferences()) throw new Error("请先核对批量描述中的素材编号。");
        return {...context("batch"), count: Number($("takesCount").value), text: $("videoTakes").value};
      },
      "下方的独立视频描述", ({prompt}) => {
        $("videoTakes").value = prompt;
        syncTakeReferences();
        $("videoTakes").focus();
      });
    $("writePair").onchange = () => {
      $("btnRewrite").textContent = $("writePair").checked ? "AI 写正负词" : "AI 改写为英文";
    };
    refresh();
  }
  return {request, init, refresh, shotButton, writePair, destination, route, compose, composing: () => composing};
})();
