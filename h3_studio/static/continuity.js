/* A shared state describes the visible pose at one cut, never two independent copies. */
globalThis.studioContinuity = (() => {
  function fields(plan) {
    const edges = plan?.shot_states, repeats = plan?.intentional_repeats;
    return {
      ...(edges?.some(s => s.trim()) ? {shot_states: edges.map(s => s.trim())} : {}),
      ...(plan?.shot_actions?.some(s => s.trim()) ? {shot_actions: plan.shot_actions.map(s => s.trim())} : {}),
      ...(repeats?.length ? {intentional_repeats: [...repeats]} : {}),
    };
  }

  function action(text) {
    // Compare action sections only. Shared cast, music and camera definitions
    // are expected to recur. Avoid guessing whether synonyms mean the same thing.
    const detail = text.match(/^(?:integrated_multimodal_description|detailed_description):\s*([\s\S]*?)(?=^[a-z_]+:|(?![\s\S]))/im);
    return (detail?.[1] || text).normalize("NFKC").toLowerCase()
      .replace(/^\s*(?:第\s*\d+\s*[段幕]|(?:shot|clip|part)\s*\d+)\s*[.、:：-]?\s*/i, "")
      .replace(/(?:^|\n)\s*\d+(?:\.\d+)?\s*(?:s|秒)?\s*[-–—~至]\s*\d+(?:\.\d+)?\s*(?:s|秒)/gi, "")
      .replace(/[\p{P}\p{Z}\s]+/gu, "");
  }
  function risks(prompts, repeats = []) {
    const seen = new Map();
    return prompts.map((text, i) => {
      const key = action(text);
      const previous = seen.get(key);
      if (key) seen.set(key, i + 1);
      if (!previous) return null;
      return {shot: i + 1, previous, intentional: repeats.includes(i + 1)};
    });
  }
  function valid(board) {
    if (globalThis.studioActions?.enabled()) {
      const bad = (board.shot_actions || []).findIndex(s => s.length > 180 || studioActions.invalid(s));
      if (bad >= 0) {
        $("shotInteraction" + bad)?.focus();
        toast("本段动作要求限 180 字，请把素材编号和台词标签写进动作描述。", "err");
        return false;
      }
    }
    const index = (board.shot_states || []).findIndex(s => s.length > 180 ||
      /[@＠<＜]\s*(?:图片|圖片|影片|视频|視頻|音频|音頻|音訊|主体|主體|Picture|Image|Video|Audio|Subject)\s*\d+|<\s*\/?\s*d\s*>|[\x00-\x1f\x7f-\x9f]/i.test(s));
    if (index < 0) return true;
    $("shotState" + index)?.focus();
    toast("起止状态请用 180 字以内的文字描述，素材编号和台词标签写在动作里。", "err");
    return false;
  }

  function decorate(label, input, board, i) {
    const count = board.segments.length;
    function boundary(n, name, hint) {
      const row = document.createElement("label");
      row.textContent = name;
      row.className = "shot-edge muted";
      const field = document.createElement("input");
      field.id = "shotState" + n;
      field.type = "text";
      field.maxLength = 180;
      field.placeholder = hint;
      field.value = board.shot_states?.[n] || "";
      field.oninput = () => {
        board.shot_states ??= Array(count + 1).fill("");
        board.shot_states[n] = field.value;
        if (!board.shot_states.some(Boolean)) delete board.shot_states;
        update(board);
      };
      row.append(field);
      return row;
    }
    if (!i) {
      label.insertBefore(boundary(0, "起点", "可选，如右手拿信，站在街角"), input);
    } else {
      const start = document.createElement("button");
      start.type = "button";
      start.className = "btn-link shot-start";
      start.onclick = () => $("shotState" + i).focus();
      label.insertBefore(start, input);
    }
    const title = document.createElement("label");
    title.textContent = "本段新动作";
    title.htmlFor = input.id = "shotAction" + i;
    label.insertBefore(title, input);
    const relation = document.createElement("label");
    relation.className = "shot-edge shot-interaction muted";
    relation.textContent = "本段要求";
    const detail = document.createElement("input");
    detail.type = "text";
    detail.id = "shotInteraction" + i;
    detail.maxLength = 180;
    detail.placeholder = "可选，写清操作对象、落点或接触顺序";
    detail.value = board.shot_actions?.[i] || "";
    detail.oninput = () => {
      board.shot_actions ??= Array(count).fill("");
      board.shot_actions[i] = detail.value;
      if (!board.shot_actions.some(Boolean)) delete board.shot_actions;
    };
    relation.append(detail);
    label.append(relation);
    label.append(boundary(i + 1, "终点", i + 1 === count ? "可选，如双手空着，走出画面" : "可选，填好后自动作为下一段起点"));
    if (i) {
      const note = document.createElement("div");
      note.className = "shot-risk";
      const text = document.createElement("span");
      const accept = document.createElement("label");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = board.intentional_repeats?.includes(i + 1) || false;
      checkbox.onchange = () => {
        const set = new Set(board.intentional_repeats);
        if (checkbox.checked) set.add(i + 1);
        else set.delete(i + 1);
        if (set.size) board.intentional_repeats = [...set].sort((a, b) => a - b);
        else delete board.intentional_repeats;
        updateStoryboardWarning();
      };
      accept.append(checkbox, "有意重复");
      note.append(text, accept);
      label.append(note);
    }
  }
  function update(board) {
    const {segments, shot_states: edges = [], intentional_repeats: repeats = []} = board;
    const matches = risks(segments.map(s => s.prompt), repeats);
    const list = $("storyboardList");
    for (let i = 1; i < segments.length; i++) {
      const row = list.children[i];
      if (!row) continue;
      row.querySelector(".shot-start").textContent = "起点 · " + (edges[i]?.trim() || "沿用上一段画面") + "  ↗";
      const note = row.querySelector(".shot-risk");
      const match = matches[i];
      note.hidden = !match && !repeats.includes(i + 1);
      note.querySelector("span").textContent = match && !match.intentional
        ? "与第 " + match.previous + " 段的动作文字相同，可能重复。" : "仍会检查实际画面。";
    }
    const cuts = segments.length - 1;
    const written = edges.slice(1, -1).filter(s => s.trim()).length;
    $("shotSummary").textContent = "已写 " + written + " / " + cuts + " 个接缝。上一段终点会成为下一段起点，点击起点可修改。";
  }

  function check(part, i, job, showClean = false) {
    if (!part?.file) return "";
    const report = part.continuity;
    const message = [];
    if (report?.warning) message.push(report.warning);
    if (!report?.available) {
      message.push(report?.following?.available === false ? "与下一段的检测未完成，请手动核对。" :
        report ? "画面检测未完成，请手动核对。" : "没有有效检测记录，请手动核对。");
    } else if (!report.warning && showClean) message.push("抽样未发现明显异常。");
    if (job.intentional_repeats?.includes(i + 1) && (message.length || showClean)) message.push("分镜已标记有意重复。");
    return message.join(" ");
  }
  function seams(job) {
    return job.segments.slice(1).map((part, i) => {
      const outgoing = job.segments[i].continuity?.following;
      const incoming = part.continuity?.incoming || part.continuity;
      const report = outgoing || incoming;
      const state = job.shot_states?.[i + 1] || "按画面核对";
      return "第 " + (i + 1) + " → " + (i + 2) + " 段 · " + state + " · " +
        check({...part, continuity: report}, i + 1, job, true);
    });
  }
  return {fields, risks, valid, decorate, update, check, seams};
})();
