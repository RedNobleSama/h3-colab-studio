/* Local text preflight and opt-in writing. Never forward worker settings or assets. */
globalThis.studioActions = (() => {
  const enabled = () => $("actionLogic").checked;
  function fields() {
    if (!enabled()) return {action_logic: false};
    const notes = $("actionNotes").value.trim();
    return notes ? {action_notes: notes} : {};
  }
  function invalid(text) {
    return /[\x00-\x1f\x7f-\x9f\u2028\u2029<>]|@\s*(?:图片|圖片|影片|视频|視頻|音频|音頻|音訊|主体|主體|Picture|Image|Video|Audio|Subject)\s*\d/i.test(text.normalize("NFKC"));
  }
  function error() {
    if (state.mode === "image" || !enabled()) return "";
    const text = $("actionNotes").value;
    if (!invalid(text) && Array.from(text).length <= 300) return "";
    $("actionOptions").open = true;
    $("actionNotes").focus();
    return "动作要求请用 300 字以内的单行文字，素材编号和台词标签写在描述里。";
  }
  function refresh() {
    $("actionSettings").hidden = !enabled();
    $("actionSummary").textContent = !enabled() ? "已关闭" :
      $("actionNotes").value.trim() ? "自动 · 已填全片要求" : "自动 · 本机处理";
    $("storyboard").classList.toggle("actions-off", !enabled());
    $("actionReport").replaceChildren();
    globalThis.studioAutoActions?.refresh();
  }
  function prompts(payload) {
    if (payload.prompts) return payload.prompts;
    const parts = payload.segment_prompts || [payload.final_prompt?.trim() || payload.prompt?.trim() || ""];
    return parts.map((text, i) => {
      const moves = payload.shot_cast?.[i]?.map(p => p.action).filter(Boolean);
      if (!moves?.length || !text.trim()) return text;
      const sound = text.search(/^[ \t]*(?:overall_soundscape|non_diegetic_music)[ \t]*:/im);
      const end = sound < 0 ? text.length : sound;
      return text.slice(0,end) + "\n" + moves.join(" ") + "\n" + text.slice(end);
    });
  }
  function current() {
    const payload = collectRequestPayload();
    if (payload.mode === "image" || payload.action_logic === false) return null;
    if (payload.segmented && state.storyboard) {
      payload.segment_prompts = state.storyboard.segments.map(s => s.prompt);
      payload.shot_actions = state.storyboard.shot_actions;
    } else if (payload.segmented && !payload.final_prompt.trim()) {
      const count = segmentCount(payload.seconds);
      const beats = storyBeats(payload.prompt, count);
      if (beats.length === count) payload.segment_prompts = beats;
    }
    const list = prompts({...payload, ...globalThis.studioPerformance?.fields()});
    if (list.some(p => !p.trim())) throw new Error("请先写下视频内容，补齐每一段的动作。");
    return {prompts: list, action_notes: payload.action_notes, shot_actions: payload.shot_actions};
  }
  async function inspect(payload) {
    if (payload.mode === "image" || payload.action_logic === false) return [];
    const result = await api("/api/action-logic", {method: "POST", body: JSON.stringify({
      prompts: prompts(payload), action_notes: payload.action_notes, shot_actions: payload.shot_actions,
    })});
    return result.shots;
  }
  function display(shot, title = "动作提示") {
    const box = document.createElement("div");
    box.className = "action-card";
    const heading = document.createElement("strong");
    heading.textContent = title;
    box.append(heading);
    for (const hint of shot.hints) {
      const line = document.createElement("div");
      line.textContent = hint;
      box.append(line);
    }
    for (const warning of shot.warnings) {
      const line = document.createElement("div");
      line.className = "action-warning";
      line.textContent = warning;
      box.append(line);
    }
    const detail = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = "查看附加提示词";
    detail.append(summary, document.createTextNode(shot.cue));
    box.append(detail);
    return box;
  }
  async function check() {
    const button = $("checkActions");
    if (button.disabled) return;
    const output = $("actionReport");
    try {
      const payload = current();
      if (!payload) return;
      const id = state.projectId;
      button.disabled = true;
      const shots = await inspect(payload);
      if (id !== state.projectId || JSON.stringify(current()) !== JSON.stringify(payload)) return;
      output.replaceChildren(...shots.map((shot, i) => display(shot, shots.length > 1 ? "第 " + (i+1) + " 段" : "动作提示")));
    } catch (err) {
      output.textContent = err.message;
    } finally {
      button.disabled = false;
    }
  }
  function write() {
    return studioWriter.compose($("writeActions"), () => {
      const data = current();
      if (!data) return null;
      return {kind: "action", prompt: data.prompts.join("\n"), action_notes: data.action_notes};
    }, "全片动作要求，保留描述和分镜", ({prompt}) => {
      $("actionNotes").value = prompt;
      refresh();
      updateStoryboardWarning();
      $("actionNotes").focus();
    });
  }
  function readPlan() {
    const board = state.storyboard;
    if (!state.segmented || !enabled() || !board) return null;
    const error = continuityError();
    if (error) throw new Error(error);
    const payload = collectRequestPayload();
    if (board.source !== rewriteSource(payload)) {
      throw new Error("分镜和当前设置不一致。请先核对并保留分镜，或重新分镜。");
    }
    const segment_prompts = board.segments.map(s => s.prompt);
    if (segment_prompts.some(p => !p.trim())) throw new Error("请先写好每一段的描述。");
    const plan = studioContinuity.fields(board);
    if (plan.shot_actions?.every(Boolean) && plan.shot_states?.every(Boolean)) {
      throw new Error("动作和起止状态已填满。请先清空想重新补充的字段。");
    }
    return {kind:"action", segment_prompts, seconds:payload.seconds, action_notes:payload.action_notes,
      ...continuityFields(), ...plan, ...globalThis.studioPerformance?.fields()};
  }
  function put(input, value) {
    input.value = value;
    input.dispatchEvent(new Event("input", {bubbles:true}));
  }
  function applyPlan(result) {
    const count = state.storyboard.segments.length;
    const changes = [];
    for (const [key, prefix, size] of [["shot_actions", "shotInteraction", count], ["shot_states", "shotState", count + 1]]) {
      const values = result[key];
      const error = "AI 未按分镜数量补齐动作和起止状态。已保留原稿。";
      if (!Array.isArray(values) || values.length !== size) throw new Error(error);
      for (let i = 0; i < size; i++) {
        const input = $(prefix + i), text = values[i];
        if (!input) throw new Error(error);
        if (input.value.trim()) continue;
        if (typeof text !== "string" || !text.trim() || Array.from(text).length > 180 || invalid(text)) throw new Error(error);
        changes.push({input, text});
      }
    }
    // Validate the complete response before modifying even the first blank.
    for (const {input, text} of changes) {
      const previous = input.value;
      put(input, text);
      input.dataset.actionFill = previous;
    }
    $("undoActionPlan").hidden = !changes.length;
    changes[0]?.input.focus();
  }
  function undoPlan() {
    for (const input of $("storyboardList").querySelectorAll("[data-action-fill]")) put(input, input.dataset.actionFill);
  }
  function init() {
    $("guideActions").onclick = () => {
      $("guideDialog").close();
      if (state.mode === "image") setMode(mediaDrafts.get("video")?.mode || "text");
      studioUI.pane("composer");
      $("actionOptions").open = true;
      (enabled() ? $("checkActions") : $("actionLogic")).focus();
      $("actionOptions").scrollIntoView({block:"center"});
    };
    $("checkActions").onclick = check;
    $("writeActions").onclick = write;
    $("fillActionPlan").onclick = () => studioWriter.compose($("fillActionPlan"), readPlan,
      "分镜中空白的本段要求、起点和终点", applyPlan);
    $("undoActionPlan").onclick = undoPlan;
    $("storyboardList").addEventListener("input", event => {
      delete event.target.dataset.actionFill;
      $("undoActionPlan").hidden = !$("storyboardList").querySelector("[data-action-fill]");
    });
    $("actionLogic").onchange = $("actionNotes").oninput = () => {
      refresh();
      updateStoryboardWarning();
    };
    $("editorBody").addEventListener("input", () => $("actionReport").replaceChildren());
    refresh();
  }
  return {init, refresh, fields, enabled, inspect, display, invalid, error};
})();
