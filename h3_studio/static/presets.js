/* Shortcuts hold local references. Applying one never rewrites or submits a story. */
globalThis.studioPresets = (() => {
  const path = "/api/presets/cast";
  const send = (route, body) => api(route, {method:"POST", body:JSON.stringify(body)});
  let rows = [], active = null;
  const selected = () => rows.find(item => item.id === $("castPresetList").value);
  const selection = () => ({
    character_id:state.characterId || null, co_star_ids:[...state.coStarIds],
    ...(state.castRoles ? {cast_roles:state.castRoles} : {}),
    tray:state.tray.map(slot => ({id:slot.id, extend:!!slot.extend, use_audio:slot.use_audio !== false})),
  });
  const hasCurrent = () => state.mode === "ref" && !!(state.characterId || state.tray.length);
  const key = () => JSON.stringify([state.projectId, state.mode, selection(), state.segmented, $("engineInput").value]);

  function feedback(text = "", error = false) {
    const el = $("castPresetStatus");
    el.textContent = text;
    el.classList.toggle("post-error", error);
  }

  function controls() {
    const row = selected(), busy = !!active?.busy;
    $("castPresetSave").disabled = busy || !hasCurrent() || !$("castPresetName").value.trim();
    $("castPresetName").disabled = busy || !hasCurrent();
    $("castPresetUpdate").disabled = busy || !row || !hasCurrent();
    $("castPresetApply").disabled = busy || !row?.stamp || !!row.error;
    $("castPresetDelete").disabled = $("castPresetList").disabled = busy || !row;
    $("castPresetRefresh").disabled = busy;
  }

  function refresh() {
    $("openCastPresets").classList.toggle("hidden", state.mode !== "ref");
    if (!active) return;
    const index = new Map(state.assets.map(a => [a.id, a]));
    const assets = [...castIds(), ...state.tray.map(s => s.id)].map(id => {
      const a = index.get(id);
      return a?.character_profile?.name || a?.scene_name || a?.name || "素材缺失";
    });
    $("castCurrent").textContent = assets.length ? assets.join(" · ") : "还没选素材。可在下方载入已有组合。";
    controls();
  }

  function preview() {
    const box = $("castPresetPreview"), row = selected();
    box.replaceChildren();
    feedback();
    controls();
    $("castPresetNote").hidden = !row;
    if (!row) return;
    if (row.error) return feedback(row.error, true);
    if (row.changed) feedback("人物档案或素材已变化。下方显示最新内容，请核对后再载入。", true);
    for (const ref of row.references) {
      const item = document.createElement("div");
      item.className = "preset-item";
      const icon = document.createElement(ref.thumb ? "img" : "span");
      if (ref.thumb) {
        icon.alt = "";
        icon.src = "/media/thumbs/" + encodeURIComponent(ref.thumb);
      } else icon.textContent = ({audio:"声音", image:"图片", video:"视频"})[ref.kind];
      const name = document.createElement("div");
      const role = document.createElement("strong");
      role.textContent = [ref.role, ref.tag].filter(Boolean).join("  ") || ref.label;
      const detail = document.createElement("small");
      detail.textContent = [ref.name, ref.description].filter(Boolean).join(" · ");
      name.append(role, detail);
      item.append(icon, name);
      box.appendChild(item);
    }
    for (const note of [row.extension && "延伸原片 · " + row.extension, ...row.warnings].filter(Boolean)) {
      const label = document.createElement("p");
      label.className = "param-warn";
      label.textContent = note;
      box.appendChild(label);
    }
  }

  function list(items, id) {
    rows = items;
    const menu = $("castPresetList");
    menu.replaceChildren();
    if (!items.length) menu.add(new Option("尚未保存组合", ""));
    for (const row of rows) menu.add(new Option(row.name + (row.error ? " · 需修复" : row.changed ? " · 有变化" : ""), row.id));
    if (rows.some(item => item.id === id)) menu.value = id;
    preview();
  }

  async function run(action) {
    const current = active;
    if (!current || current.busy) return;
    current.busy = true;
    controls();
    feedback("正在核对本机组合…");
    try {
      const done = await action();
      if (current === active && $("castPresets").open) done();
    } catch (error) {
      if (current === active) feedback(error.message, true);
    } finally {
      if (current === active) { current.busy = false; controls(); }
    }
  }
  function reload() {
    const id = selected()?.id;
    return run(async () => {
      const result = await api(path, {cache:"no-store"});
      return () => list(result.presets, id);
    });
  }
  function save(replace) {
    if (!hasCurrent()) return;
    const current = selected();
    if (replace && (!current || !confirm("用当前人物和素材替换「" + current.name + "」的内容？"))) return;
    const data = {selection:selection(), name:replace ? current.name : $("castPresetName").value.trim()};
    if (replace) Object.assign(data, {id:current.id, revision:current.revision});
    return run(async () => {
      const {preset} = await send(path, data);
      return () => {
        $("castPresetName").value = "";
        list([preset, ...rows.filter(r => r.id !== preset.id)], preset.id);
        feedback("已保存「" + preset.name + "」，可在其他项目中载入。");
      };
    });
  }
  function remove() {
    const row = selected();
    if (!row || !confirm("删除组合「" + row.name + "」？人物档案、素材和已打开的项目会保留。")) return;
    return run(async () => {
      await api(path + "/" + row.id + "?revision=" + row.revision, {method:"DELETE"});
      return () => { list(rows.filter(r => r.id !== row.id)); feedback("已删除组合，原素材仍在库中。"); };
    });
  }
  function apply() {
    const row = selected(), before = key();
    if (!row?.stamp || state.mode !== "ref") return;
    const notices = [];
    if (hasCurrent()) notices.push("当前已选素材会被替换。");
    if (row.changed) notices.push("档案或素材有变化，将使用上方最新版本。");
    if (row.extension) notices.push("会同时载入「延伸原片」设置。");
    if (state.storyboard || $("finalPromptInput").value.trim()) notices.push("已写好的分镜和最终提示词会保留，请核对引用编号。");
    if (notices.length && !confirm(notices.join("\n") + "\n载入「" + row.name + "」吗？")) return;
    return run(async () => {
      const data = await send(path + "/apply", {id:row.id, revision:row.revision, stamp:row.stamp,
        segmented:!!state.segmented, engine:$("engineInput").value});
      return () => {
        if (before !== key()) throw new Error("当前项目或素材已切换，请重新载入。");
        // Keep the previous slot bindings. The resolver re-numbers matching IDs
        // and blocks generation for any orphaned @ tags instead of silently rebinding them.
        state.assets = data.assets;
        state.characterId = data.selection.character_id;
        state.coStarIds = data.selection.co_star_ids;
        state.castRoles = data.selection.cast_roles || null;
        state.tray = data.selection.tray;
        renderAssets();
        renderTray();
        renderFrames();
        globalThis.studioFlow?.refresh();
        $("castPresets").close();
        toast("已载入「" + row.name + "」。请核对素材，再继续写故事。", "ok");
      };
    });
  }
  function init() {
    $("openCastPresets").onclick = () => {
      if (state.mode !== "ref" || $("castPresets").open) return;
      active = {};
      $("castPresetName").value = "";
      list([]);
      refresh();
      $("castPresets").showModal();
      return reload();
    };
    $("castPresets").onclose = () => { active = null; };
    $("castPresetRefresh").onclick = reload;
    $("castPresetList").onchange = preview;
    $("castPresetName").oninput = controls;
    $("castPresetApply").onclick = apply;
    $("castPresetDelete").onclick = remove;
    $("castPresetUpdate").onclick = () => save(true);
    $("castPresetSave").onclick = () => save(false);
    refresh();
  }
  return {init, refresh};
})();
