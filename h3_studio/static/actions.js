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
  }
  function prompts(payload) {
    if (payload.prompts) return payload.prompts;
    if (payload.segment_prompts) return payload.segment_prompts;
    return [payload.final_prompt?.trim() || payload.prompt?.trim() || ""];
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
    const list = prompts(payload);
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
    $("actionLogic").onchange = $("actionNotes").oninput = () => {
      refresh();
      updateStoryboardWarning();
    };
    $("editorBody").addEventListener("input", () => $("actionReport").replaceChildren());
    refresh();
  }
  return {init, refresh, fields, enabled, inspect, display, invalid, error};
})();
