/* Stable story numbers. Only the worker copy is compacted when a performer is absent. */
globalThis.studioPerformance = (() => {
  let single = {}, shown = null, stamp = "", fill = null;
  const current = () => state.segmented ? state.storyboard : single;
  const count = board => board.segments?.length || 1;
  const shots = board => board.shot_cast || Array(count(board)).fill(null);
  const match = board => !board.cast_ids || JSON.stringify(board.cast_ids) === JSON.stringify(castIds());
  const asset = id => state.assets.find(a => a.id === id);
  const name = id => asset(id)?.character_profile?.name || asset(id)?.name || "人物图";
  function node(tag, text, cls) {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  }
  function button(text, handler) {
    const el = node("button", text, "btn-link");
    el.type = "button";
    el.onclick = handler;
    return el;
  }
  function assign(board, rows, ids = castIds()) {
    if (!rows?.some(s => s != null)) {
      delete board.shot_cast;
      delete board.cast_ids;
    } else {
      board.shot_cast = rows;
      board.cast_ids = ids;
    }
  }
  function describe(shot) {
    if (shot == null) return "跟随分镜 · 使用全部人物参考";
    if (!shot.length) return "空镜 · 不传人物图、附图和绑定声音";
    return shot.map(row => ["人物 " + row.subject, row.action, row.dialogue && "「" + row.dialogue + "」"]
      .filter(Boolean).join(" · ")).join("　");
  }
  function controls(board) {
    const host = $(board === single ? "singleCastTools" : "shotCastTools");
    const rows = shots(board);
    const summary = node("span", "", "muted");
    host.replaceChildren();
    if (!match(board)) {
      summary.textContent = "人物已变化。核对后按原图恢复戏份，移除的人物不会自动换成新人。";
      const reconcile = () => {
        const before = board.cast_ids, ids = castIds();
        const lost = before.map((id, i) => ids.includes(id) ? "" : "人物 " + (i + 1)).filter(Boolean);
        if (lost.length && !confirm("将移除" + lost.join("、") + "的出场安排和个人台词。只剩已移除人物的段落改回跟随分镜。继续吗？")) return;
        assign(board, rows.map(shot => {
          if (!shot?.length) return shot;
          const kept = shot.map(p => ({...p, subject:ids.indexOf(before[p.subject - 1]) + 1})).filter(p => p.subject);
          return kept.length ? kept : null;
        }));
        fill = null;
        refresh(true);
      };
      host.append(summary, button("按原图核对", reconcile));
      return;
    }
    const pending = rows.filter(row => row == null).length;
    const ai = button("AI 分配戏份", () => write(board, ai));
    ai.disabled = !pending;
    if (!pending) ai.title = "把想重写的段落改回跟随分镜即可再次分配";
    const text = [];
    if (pending) text.push("仅补未指定的 " + pending + " 段");
    if (pending !== rows.length) {
      castIds().forEach((_, i) => {
        const appearances = rows.filter(row => row?.some(p => p.subject === i + 1));
        const spoken = appearances.filter(row => row.some(p => p.subject === i + 1 && p.dialogue));
        text.push("人物 " + (i + 1) + " 出场 " + appearances.length + " 段，" + spoken.length + " 句");
      });
    }
    summary.textContent = text.join(" · ");
    host.append(ai);
    if (fill?.board === board) host.append(button("撤销未改动的分配", () => {
      assign(board, shots(board).map((shot, i) => JSON.stringify(shot) === fill.after[i] ? fill.before[i] : shot));
      fill = null;
      refresh(true);
    }));
    if (!pending && board.segments) host.append(button("重置戏份", () => {
      if (!confirm("清除所有段落的出场、个人动作和台词？分镜原文会保留。")) return;
      assign(board, null);
      fill = null;
      refresh(true);
    }));
    host.append(summary);
  }
  function paint(box, board, index) {
    const value = shots(board)[index];
    const label = board === single ? "本镜" : "第 " + (index + 1) + " 段";
    box.replaceChildren();
    if (!match(board)) {
      box.textContent = "原安排 · " + describe(value);
      return;
    }
    function update(next) {
      const items = [...shots(board)];
      items[index] = next;
      assign(board, items);
      paint(box, board, index);
      controls(board);
    }
    const mode = node("select");
    mode.setAttribute("aria-label", label + "出场方式");
    for (const [text, key] of [["跟随分镜","auto"],["指定人物","select"],["空镜","empty"]]) mode.add(new Option(text,key));
    mode.value = value == null ? "auto" : value.length ? "select" : "empty";
    mode.onchange = () => {
      const next = mode.value;
      if (value?.some(p => p.action || p.dialogue) && !confirm("切换后会清空本段个人动作和台词，分镜原文仍会保留。继续吗？")) {
        mode.value = "select";
        return;
      }
      update(next === "auto" ? null : next === "empty" ? [] : castIds().map((_, i) => ({subject:i+1})));
    };
    const top = node("div", "", "performance-top");
    top.append(node("strong", "出场"), mode);
    box.append(top);
    if (!value?.length) {
      top.append(node("small", value == null ? "使用全部人物参考" : "仅保留场景等普通参考及衔接画面"));
      return;
    }
    const pick = node("div", "", "performance-pick");
    castIds().forEach((id, n) => {
      const subject = n + 1, member = value.find(p => p.subject === subject);
      const field = node("label"), check = node("input");
      check.type = "checkbox";
      check.checked = !!member;
      check.setAttribute("aria-label", label + "人物 " + subject + " 出场");
      check.onchange = () => {
        if (member && (member.action || member.dialogue) && !confirm("移除本段人物 " + subject + " 的动作和台词？")) {
          check.checked = true;
          return;
        }
        update(member ? value.filter(p => p !== member) : [...value, {subject}]);
      };
      field.title = name(id);
      field.append(check, node("span", subject + " · " + name(id)));
      pick.append(field);
    });
    box.append(pick);
    value.forEach((part, position) => {
      const row = node("div", "", "performance-row");
      const who = node("span", "人物 " + part.subject);
      row.append(who);
      for (const [key, title, hint] of [["action","动作","动作与对象"],["dialogue","台词","台词原话（可选）"]]) {
        const input = node("input");
        input.type = "text";
        input.maxLength = 120;
        input.placeholder = hint;
        input.dataset.part = key;
        input.setAttribute("aria-label", label + "人物 " + part.subject + title);
        input.value = part[key] || "";
        input.oninput = () => {
          if (input.value.trim()) part[key] = input.value.trim();
          else delete part[key];
          controls(board);
        };
        row.append(input);
      }
      if (value.length > 1) {
        const move = button(position ? "上移" : "下移", () => {
          const next = [...value], swap = position ? position - 1 : 1;
          [next[position], next[swap]] = [next[swap], next[position]];
          update(next);
        });
        move.setAttribute("aria-label", label + "人物 " + part.subject + " " + move.textContent);
        row.append(move);
      }
      box.append(row);
    });
    box.append(node("small", "按行顺序表演。已有对白请逐字填写原话，不加引号。留空时沿用分镜。"));
  }
  function refresh(force = false) {
    const board = usingCharacter() && current();
    const next = JSON.stringify([!!board, castIds().map(id => [id,name(id)]), state.segmented]);
    if (!force && board === shown && next === stamp) return;
    stamp = next;
    shown = board;
    if (fill?.board !== board || (board && !match(board))) fill = null;
    $("singleCasting").hidden = !board || board !== single;
    $("shotCastTools").hidden = !board || board === single;
    for (const box of document.querySelectorAll(".performance-box")) box.hidden = true;
    if (!board) return;
    controls(board);
    shots(board).forEach((_, i) => {
      const box = board === single ? $("singlePerformance") : $("shotPerformance" + i);
      if (!box) return;
      box.hidden = false;
      paint(box, board, i);
    });
  }
  function fields(board = current()) {
    if (!usingCharacter() || !board?.shot_cast) return {};
    if (!match(board)) throw new Error("选角已变，请先按原图核对出场安排。");
    for (const [i, shot] of board.shot_cast.entries()) {
      if (shot?.some(row => [row.action,row.dialogue].some(s => s && (s.length > 120 || studioActions.invalid(s))))) {
        throw new Error("第 " + (i + 1) + " 段的个人动作和台词须在 120 字内，请不要插入编号或标签。");
      }
    }
    return {shot_cast:board.shot_cast};
  }
  function write(board, ai) {
    return studioWriter.compose(ai, () => {
      if (current() !== board || !usingCharacter()) return null;
      if (!syncPromptReferences()) throw new Error("请先核对主描述中的素材编号。");
      const p = collectRequestPayload();
      if (board.segments && board.source !== rewriteSource(p)) throw new Error("请先核对分镜与当前设置。");
      const segment_prompts = board.segments?.map(s => s.prompt) || [p.final_prompt.trim() || manualPrompt(p.prompt)];
      if (segment_prompts.some(s => !s.trim())) throw new Error("请先写下动作或补齐分镜描述。");
      return {kind:"casting", mode:"ref", seconds:p.seconds, segmented:!!board.segments, prompt:p.prompt,
        ...videoReferences(), ...continuityFields(), ...fields(board), segment_prompts};
    }, "未指定的出场、动作和台词，保留已指定的段落", result => {
      const fresh = result.shot_cast;
      if (!Array.isArray(fresh) || fresh.length !== count(board) || !fresh.every(Array.isArray)) {
        throw new Error("AI 没有返回完整的戏份安排。");
      }
      fill = {board, before:shots(board), after:fresh.map(s => JSON.stringify(s))};
      assign(board, fresh);
      refresh(true);
    });
  }
  function decorate(label, board, index) {
    const box = node("div", "", "performance-box");
    box.id = "shotPerformance" + index;
    box.hidden = true;
    label.append(box);
  }
  function restore(value) {
    single = value || {};
    $("singleCasting").open = !!value;
    fill = null;
  }
  function snapshot() {
    return single.shot_cast ? {singleCasting:single} : {};
  }
  return {refresh, decorate, assign, fields, describe, restore, snapshot};
})();
