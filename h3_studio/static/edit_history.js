/* Browse local cut lists. The editor rechecks every source on restoration. */
globalThis.studioEditHistory = (() => {
  const field = name => $("editHistory" + name);
  const key = clip => clip.source + ":" + clip.id;
  const seconds = frames => Number((frames / 24).toFixed(3));
  const frames = draft => draft.clips.reduce((n, clip) => n + clip.end - clip.start, 0);
  const summary = draft => draft.clips.length + " 段 · " + seconds(frames(draft)) + " 秒";
  const canvas = {original: "跟随第一段", portrait: "竖屏 720p", portrait_hd: "竖屏 1080p",
    landscape: "横屏 720p", landscape_hd: "横屏 1080p", square: "方形"};
  const date = new Intl.DateTimeFormat("zh-CN", {month: "2-digit", day: "2-digit",
    year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false});
  let session, chosen, sources, busy;

  function status(text, error = false) {
    field("Status").textContent = text;
    field("Status").classList.toggle("refs-warn", error);
  }

  function different() {
    return chosen && JSON.stringify(chosen.draft) !== JSON.stringify(session.versions[0].draft);
  }

  function compare(item, current) {
    if (item === current) return "正在使用此版本";
    if (!different()) return "与当前版本内容相同";
    const a = item.draft, b = current.draft;
    const delta = frames(a) - frames(b);
    const time = delta ? (delta > 0 ? "多 " : "少 ") + seconds(Math.abs(delta)) + " 秒" : "时长相同";
    const changes = [];
    if (a.clips.length !== b.clips.length) changes.push("片段数");
    else {
      const differs = field => a.clips.some((clip, i) => clip[field] !== b.clips[i][field]);
      if (differs("stamp")) changes.push("原片或顺序");
      if (differs("start") || differs("end")) changes.push("切点");
      if (differs("muted")) changes.push("静音");
    }
    if (a.title !== b.title) changes.push("成片名称");
    if (a.canvas !== b.canvas || a.fit !== b.fit) changes.push("画幅或适配");
    if (a.subtitles !== b.subtitles) changes.push("字幕开关");
    return "与当前 v" + current.revision + " 相比，" + time +
      (changes.length ? "，" + changes.join("、") + "不同" : "");
  }

  function controls() {
    field("Close").disabled = field("Back").disabled = field("Panel").disabled = busy;
    field("Restore").disabled = busy || !different();
    const label = field("Name").value.trim();
    field("Label").disabled = busy || !label || label === chosen?.label;
  }

  async function run(note, action) {
    if (busy) return;
    busy = true;
    controls();
    status(note);
    try { await action(); }
    catch (error) { status(error.message, true); }
    finally {
      busy = false;
      controls();
    }
  }

  function line(tag, text) {
    const node = document.createElement(tag);
    node.textContent = text;
    return node;
  }

  function showClips(draft) {
    const clips = field("Clips");
    clips.replaceChildren();
    let missing = 0;
    draft.clips.forEach((clip, index) => {
      const source = sources?.get(key(clip));
      const stale = sources && source?.stamp !== clip.stamp;
      const row = document.createElement("div");
      const info = [seconds(clip.start) + " – " + seconds(clip.end) + " 秒"];
      if (clip.muted) info.push("静音");
      if (stale) {
        missing++;
        info.push(source ? "来源已变化" : "原片缺失");
      }
      const name = source?.title || (clip.source === "asset" ? "视频素材" : "本地成片") + " · " + clip.id.slice(-6);
      row.append(line("span", (index + 1) + ". " + name), line("small", info.join(" · ")));
      row.classList.toggle("refs-warn", !!stale);
      clips.appendChild(row);
    });
    field("Warning").textContent = !draft.clips.length ? "这个版本没有片段。"
      : !sources ? "暂时无法核对原视频，恢复后请检查各段。"
      : missing ? missing + " 段的来源需核对。恢复后可在剪辑窗口重新关联。" : "";
  }

  function select(item) {
    chosen = item;
    const current = session.versions[0], draft = item.draft;
    const entries = field("List").children;
    session.versions.forEach((v, index) => entries[index].setAttribute("aria-pressed", String(item === v)));
    field("Heading").textContent = "v" + item.revision + " · " + (draft.title || "未命名剪辑");
    field("Settings").textContent = [summary(draft), canvas[draft.canvas],
      draft.fit === "cover" ? "居中裁满" : "完整显示", draft.subtitles ? "保留字幕" : "关闭字幕"].join(" · ");
    field("Compare").textContent = compare(item, current);
    field("Name").value = item.label;
    field("Label").textContent = item.label ? "修改名称" : "命名保留";
    field("Unpin").hidden = !item.label;
    showClips(draft);
    field("Clips").scrollTop = 0;
    status("");
    controls();
  }

  function render(revision) {
    const {versions} = session, list = field("List");
    list.replaceChildren();
    if (!versions.length) {
      status("暂无保存记录。添加片段后，自动保存的版本会出现在这里。");
      return;
    }
    field("Panel").hidden = false;
    for (const item of versions) {
      const button = document.createElement("button");
      button.type = "button";
      const name = (item === versions[0] ? "当前 · " : "") + "v" + item.revision + (item.label ? " · " + item.label : "");
      button.append(line("strong", name), line("span", summary(item.draft)),
        line("small", date.format(item.saved_at * 1000)));
      button.onclick = () => { if (!busy) select(item); };
      list.appendChild(button);
    }
    select(versions.find(v => v.revision === revision) || versions[0]);
    list.children[versions.indexOf(chosen)].scrollIntoView({block: "nearest", inline: "nearest"});
  }

  function rename(label) {
    if (busy || !chosen || label === chosen.label) return;
    const target = chosen.revision;
    if (!label && !confirm("取消保留 v" + target + "？超出最近 30 个自动旧版的记录会立即移除。")) return;
    return run("正在保存版本名称…", async () => {
      session.versions = await session.label(target, chosen.label, label);
      render(target);
      status(label ? "已保留 v" + target + " · " + label : "已取消保留 v" + target + "。");
    });
  }

  function restore() {
    if (busy || !different()) return;
    const target = chosen.revision;
    const warning = field("Warning").textContent;
    if (!confirm("恢复 v" + target + "（" + summary(chosen.draft) + "）？" +
        warning + "当前剪辑会保留在版本历史中，已导出的成片不变。")) return;
    return run("正在恢复并核对原视频…", async () => {
      await session.restore(target);
      field("Dialog").close();
      toast("已恢复 v" + target + "，保存为新的剪辑版本。", "ok");
    });
  }

  function open() {
    const dialog = field("Dialog");
    if (dialog.open || busy) return;
    session = chosen = sources = null;
    field("Panel").hidden = true;
    field("List").replaceChildren();
    field("Close").onclick = field("Back").onclick = () => { if (!busy) dialog.close(); };
    dialog.oncancel = event => { if (busy) event.preventDefault(); };
    field("Name").oninput = controls;
    field("Form").onsubmit = event => {
      event.preventDefault();
      const name = field("Name").value.trim();
      if (name) return rename(name);
    };
    field("Unpin").onclick = () => rename("");
    field("Restore").onclick = restore;
    dialog.showModal();
    return run("正在保存当前修改并读取版本…", async () => {
      session = await globalThis.studioEditDrafts.openHistory();
      if (session.versions.length) {
        try {
          const data = await api("/api/editing/sources");
          sources = new Map(data.sources.map(item => [key(item), item]));
        } catch { /* Naming and restoring a cut list also work with offline sources. */ }
      }
      render();
    });
  }

  return {open};
})();
