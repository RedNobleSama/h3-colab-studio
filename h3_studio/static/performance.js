/* Stable story numbers. Only the worker copy is compacted when a performer is absent. */
globalThis.studioPerformance = (() => {
  let single = {}, shown = null, stamp = "", fill = null, extracting = false;
  const maxTurns = 12;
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
  function timing(shot, seconds) {
    const lines = shot?.map(p => p.dialogue?.trim()).filter(Boolean);
    if (!lines?.length) return null;
    const text = lines.join(" ");
    // Editing estimate only. Preserve the script and never gate a job on reading speed.
    const alphabet = /[A-Za-zÀ-ÖØ-öø-ÿ]+(?:['’\-][A-Za-zÀ-ÖØ-öø-ÿ]+)*/g;
    const words = text.match(alphabet)?.length || 0;
    const chars = text.replace(alphabet, "").match(/[\p{L}\p{N}]/gu)?.length || 0;
    const length = Math.ceil(10 * (chars / 4 + words / 2.5 + (lines.length - 1) * .3)) / 10;
    const long = Number.isFinite(seconds) && length > seconds;
    return {long, value:lines.length + " 句 · 试读约 " + length + " 秒" +
      (Number.isFinite(seconds) ? " / 本段 " + +seconds.toFixed(2) + " 秒" : "") +
      (long ? "，建议精简对白或拆分分镜" : "")};
  }
  function refreshTimes(board = current()) {
    if (!board || !usingCharacter() || !match(board)) return;
    shots(board).forEach((shot, i) => {
      const node = $(board === single ? "singlePerformance" : "shotPerformance" + i)?.querySelector(".performance-time");
      if (!node) return;
      const info = timing(shot, board.segments?.[i]?.seconds ?? Number($("secondsNumberInput").value));
      node.hidden = !info;
      node.textContent = info?.value || "";
      node.classList.toggle("caution", !!info?.long);
    });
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
    const local = button("本机提取台词", () => extract(board, local));
    local.title = "按顺序提取写明说话人的原话，例如 @图片1 说「早！」，不调用 AI";
    ai.disabled = local.disabled = !pending || extracting;
    if (!pending) ai.title = local.title = "把要重新分配的段落改回跟随分镜";
    const text = [];
    if (pending) text.push("仅补未指定的 " + pending + " 段");
    else text.push("改回跟随分镜可重新分配");
    if (pending !== rows.length) {
      castIds().forEach((_, i) => {
        const appearances = rows.filter(row => row?.some(p => p.subject === i + 1));
        const spoken = appearances.flat().filter(p => p.subject === i + 1 && p.dialogue);
        text.push("人物 " + (i + 1) + " 出场 " + appearances.length + " 段，" + spoken.length + " 句");
      });
    }
    summary.textContent = text.join(" · ");
    host.append(ai, local);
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
      if (value == null && board === single) {
        box.append(node("small", "已有剧本可在主描述写 @图片1 问「去哪儿？」 @图片2 回答「车站。」再点本机提取台词。"));
      }
      return;
    }
    const pick = node("div", "", "performance-pick");
    castIds().forEach((id, n) => {
      const subject = n + 1, members = value.filter(p => p.subject === subject);
      const field = node("label"), check = node("input");
      check.type = "checkbox";
      check.checked = !!members.length;
      check.disabled = !members.length && value.length >= maxTurns;
      check.setAttribute("aria-label", label + "人物 " + subject + " 出场");
      check.onchange = () => {
        if (members.some(p => p.action || p.dialogue) && !confirm("移除本段人物 " + subject + " 的全部动作和台词？")) {
          check.checked = true;
          return;
        }
        update(members.length ? value.filter(p => p.subject !== subject) : [...value, {subject}]);
      };
      field.title = name(id);
      field.append(check, node("span", subject + " · " + name(id)));
      pick.append(field);
    });
    box.append(pick);
    value.forEach((part, position) => {
      const row = node("div", "", "performance-row");
      const who = node("span", (position + 1) + " · 人物 " + part.subject);
      const turn = label + "第 " + (position + 1) + " 轮人物 " + part.subject;
      row.append(who);
      for (const [key, title, hint] of [["action","动作","动作与对象"],["dialogue","台词","台词原话（可选）"]]) {
        const input = node("input");
        input.type = "text";
        input.maxLength = 120;
        input.placeholder = hint;
        input.dataset.part = key;
        input.setAttribute("aria-label", turn + title);
        input.value = part[key] || "";
        input.oninput = () => {
          if (input.value.trim()) part[key] = input.value.trim();
          else delete part[key];
          controls(board);
          refreshTimes(board);
        };
        const field = node("label");
        field.append(node("span", title), input);
        row.append(field);
      }
      const buttons = node("div", "", "turn-controls");
      for (const offset of [-1,1]) {
        const swap = position + offset;
        if (swap < 0 || swap >= value.length) continue;
        const move = button(offset < 0 ? "上移" : "下移", () => {
          const next = [...value];
          [next[position], next[swap]] = [next[swap], next[position]];
          update(next);
        });
        move.setAttribute("aria-label", turn + " " + move.textContent);
        buttons.append(move);
      }
      if (value.some(p => p !== part && p.subject === part.subject)) {
        const remove = button("删除", () => {
          if ((part.action || part.dialogue) && !confirm("只删除第 " + (position + 1) + " 轮动作和台词？")) return;
          update(value.filter(p => p !== part));
        });
        remove.setAttribute("aria-label", turn + " 删除");
        buttons.append(remove);
      }
      row.append(buttons);
      box.append(row);
    });
    const more = node("div", "", "turn-add");
    more.append(node("small", "再加一轮"));
    for (const subject of [...new Set(value.map(p => p.subject))].sort()) {
      const add = button("＋ 人物 " + subject, () => {
        let pos = value.findIndex(p => p.subject === subject && !p.action && !p.dialogue);
        if (pos < 0) {
          pos = value.length;
          update([...value, {subject}]);
        } else toast("这位人物还有一行空白，可直接填写。");
        box.querySelectorAll('[data-part="dialogue"]')[pos].focus();
      });
      add.setAttribute("aria-label", label + "再加一轮人物 " + subject);
      add.disabled = value.length >= maxTurns;
      more.append(add);
    }
    const reading = node("small", "", "performance-time");
    reading.setAttribute("role", "status");
    reading.title = "粗估每秒 4 个汉字或 2.5 个英文词，换句留 0.3 秒。实际语速由模型决定。";
    box.append(more, reading, node("small", "按行表演，每段最多 12 轮。台词不加引号。若原文已写对白，请与原话和顺序保持一致，或只在这里写台词。"));
    refreshTimes(board);
  }
  function refresh(force = false) {
    const board = usingCharacter() && current();
    const next = JSON.stringify([!!board, castIds().map(id => [id,name(id)]), state.segmented]);
    if (!force && board === shown && next === stamp) return refreshTimes(board);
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
  function context(board) {
    if (current() !== board || !usingCharacter()) return null;
    if (!syncPromptReferences()) throw new Error("请先核对主描述中的素材编号。");
    const p = collectRequestPayload();
    if (board.segments && board.source !== rewriteSource(p)) throw new Error("请先核对分镜与当前设置。");
    const segment_prompts = board.segments?.map(s => s.prompt) || [p.final_prompt.trim() || manualPrompt(p.prompt)];
    if (segment_prompts.some(s => !s.trim())) throw new Error("请先写下动作或补齐分镜描述。");
    return {kind:"casting", mode:"ref", seconds:p.seconds, segmented:!!board.segments, prompt:p.prompt,
      ...videoReferences(), ...continuityFields(), ...fields(board), segment_prompts};
  }
  function apply(board, result, partial = false) {
    const fresh = result.shot_cast;
    if (!Array.isArray(fresh) || fresh.length !== count(board) ||
        !fresh.every(s => Array.isArray(s) || (partial && s === null))) {
      throw new Error("未收到完整的戏份安排。");
    }
    fill = {board, before:shots(board), after:fresh.map(s => JSON.stringify(s))};
    assign(board, fresh);
    refresh(true);
  }
  function write(board, ai) {
    return studioWriter.compose(ai, () => context(board), "未指定的出场、动作和台词，保留已指定的段落",
      result => apply(board, result));
  }
  async function extract(board, btn) {
    if (extracting || studioWriter.composing()) return toast("请先等待当前分配完成。");
    try {
      const input = context(board);
      if (!input) return;
      const before = JSON.stringify(input), project = state.projectId;
      extracting = btn.disabled = true;
      const result = await api("/api/dialogue/extract", {method:"POST", body:before});
      if (current() !== board || project !== state.projectId || JSON.stringify(context(board)) !== before) {
        throw new Error("描述或选角已变化，未覆盖当前编辑。");
      }
      extracting = false;
      apply(board, result, true);
      const skipped = result.unclear.length ? "第 " + result.unclear.join("、") + " 段说话人不明，已跳过。" : "";
      toast("已在本机提取 " + result.filled.length + " 段台词，保留未说话的人物。请核对出场。" + skipped, "ok");
    } catch (error) {
      toast(error.message, "err");
    } finally {
      extracting = btn.disabled = false;
      if (current() === board && usingCharacter()) controls(board);
    }
  }
  function example(count, seconds, size) {
    // A self-contained handoff. Only named cast slots enter each shot.
    const short = count === 1 && seconds < 7;
    const duet = short ? [
      {subject:1, action:"双手递出花束，等对方接稳再松手", dialogue:"给你。"},
      {subject:2, action:"双手托住同一束花", dialogue:"谢谢！"},
    ] : [
      {subject:1, action:"双手捧起花束，朝对方递出", dialogue:"喜欢吗？"},
      {subject:2, action:"双手托稳花束，凑近闻花香", dialogue:"好香！"},
      {subject:1, action:"确认对方接稳后松手，微笑", dialogue:"送给你。"},
    ];
    if (size === 3) duet.push({subject:3, action:"站在旁边微笑点头", ...(!short && {dialogue:"生日快乐！"})});
    // Keep dialogue in one editable place. Explicitly quoted source lines are protected on submission.
    const handoff = {
      prompt:"花店门口，@图片1 要把手里唯一的一束花送给 @图片2。" + (size === 3 ? " @图片3 在旁见证。" : "") +
        (count > 1 ? " 镜头慢慢移向捧花的 @图片2，其他人离开画面。" : ""),
      shot:duet,
    };
    if (count === 1) return [handoff];
    const ending = [handoff, {
      prompt:"@图片2 把刚接过的花束放到窗边的桌上。镜头向下靠近花束，双手退出画面。",
      shot:[{subject:2, action:"花束在桌面放稳后再收回双手"}],
    }];
    if (count > 2) ending.push({prompt:"空镜。窗边的桌上只有刚才那束花，花瓣上的水珠在阳光中闪烁。", shot:[]});
    if (count <= 3) return ending;
    const leadIn = [
      "在花店里环顾陈列架", "停在窗边的花架前", "俯身看一束白色鲜花", "拿起这束白花",
      "将花茎上的丝带系紧", "把一张小卡片插入花束", "捧着花转向店门", "带着花束走到门口",
    ].slice(-(count - ending.length));
    return [...leadIn.map(action => ({prompt:"@图片1 " + action + "。", shot:[{subject:1}]})), ...ending];
  }
  function loadExample(rows) {
    const board = current();
    if (!board || rows.length !== count(board)) throw new Error("请核对片长和分镜数量。");
    fill = null;
    assign(board, rows.map(item => item.shot));
    if (board === single) $("singleCasting").open = true;
    refresh(true);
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
  return {refresh, decorate, assign, fields, describe, restore, snapshot, timing, example, loadExample};
})();
