/* A finishing preset deliberately leaves subtitles, burn-in and track IDs on the target. */
window.studioPostPresets = (() => {
  const path = "/api/presets/post";
  const keys = ["canvas", "fit", "sharpen", "interpolate", "original_volume", "music_volume", "voice_volume", "original_mode"];
  const post = (url, body) => api(url, {method: "POST", body: JSON.stringify(body)});
  function init({field, current, values, onApply}) {
    const panel = field("presets"), select = field("preset"), name = field("preset-name");
    let rows = [], loading = false, generation = 0;
    const selected = () => rows.find(r => r.id === select.value);
    const capture = () => {
      const all = values();
      return Object.fromEntries(keys.map(key => [key, all[key]]));
    };
    const report = (message = "", error = false) => {
      field("preset-status").textContent = message;
      field("preset-status").classList.toggle("post-error", error);
    };
    function controls() {
      const row = selected();
      select.disabled = name.disabled = field("refresh").disabled = loading;
      field("apply").disabled = loading || !row?.settings;
      field("delete").disabled = loading || !row;
      field("create").disabled = loading || !name.value.trim();
      field("update").disabled = loading || !row || !name.value.trim();
    }
    function preview() {
      const row = selected(), s = row?.settings;
      name.value = row?.name || "";
      const canvas = s && [...field("canvas").options].find(o => o.value === s.canvas)?.textContent;
      const mode = s && [...field("original-mode").options].find(o => o.value === s.original_mode);
      const list = s && [canvas, s.canvas === "original" ? "" : s.fit === "cover" ? "居中裁切" : "保留全图",
        s.sharpen && "轻度锐化", s.interpolate && "48 fps", mode?.textContent,
        s.original_mode !== "mute" && "原声 " + s.original_volume + "%",
        "配乐 " + s.music_volume + "%", "配音 " + s.voice_volume + "%"];
      field("preset-preview").textContent = row?.error || (s ? list.filter(Boolean).join(" · ") :
        "调整好画面和混音后，填写名称即可保存。");
      report();
      controls();
    }
    function show(items, id) {
      rows = items;
      select.length = 0;
      select.add(new Option(items.length ? "选择预设" : "尚未保存预设", ""));
      for (const row of rows) select.add(new Option(row.name, row.id));
      select.value = id || "";
      preview();
    }
    async function perform(action) {
      const owner = current();
      if (!owner?.info || loading) return;
      const row = selected();
      if (action === "delete" && !confirm("删除「" + row.name + "」？已有后期草稿和成片会保留。")) return;
      if (action === "update" && !confirm("用当前画面和混音设置更新「" + row.name + "」？")) return;
      const id = ++generation;
      const valid = () => owner === current() && id === generation;
      loading = true;
      controls();
      report("正在读取本机预设…");
      try {
        if (action === "refresh") {
          const result = await api(path);
          if (!valid()) return;
          // The details toggle is asynchronous. A name can be typed before the list arrives.
          const typed = name.value;
          show(result.presets, row?.id);
          if (typed !== (row?.name || "")) name.value = typed;
        } else if (action === "apply") {
          const before = JSON.stringify(capture());
          const {selection: s} = await post(path + "/apply", {id: row.id, revision: row.revision, stamp: row.stamp});
          if (!valid()) return;
          if (owner.busy || before !== JSON.stringify(capture())) throw new Error("设置已变化，请重新核对后再应用。");
          for (const key of ["canvas", "fit"]) field(key).value = s[key];
          field("original-mode").value = s.original_mode || "original";
          for (const key of ["sharpen", "interpolate"]) field(key).checked = s[key];
          for (const key of ["original", "music", "voice"]) field(key + "-volume").value = String(s[key + "_volume"]);
          onApply();
          report("已应用「" + row.name + "」，请试听音量。");
        } else if (action === "delete") {
          await api(path + "/" + row.id + "?revision=" + row.revision, {method: "DELETE"});
          if (!valid()) return;
          show(rows.filter(r => r !== row));
          report("已删除预设。");
        } else {
          const body = {name: name.value.trim(), selection: capture()};
          if (action === "update") Object.assign(body, {id: row.id, revision: row.revision});
          const {preset} = await post(path, body);
          if (!valid()) return;
          show([preset, ...rows.filter(r => r.id !== preset.id)], preset.id);
          report("已保存「" + preset.name + "」，其他视频也可使用。");
        }
      } catch (e) {
        if (valid()) report(e.message, true);
      } finally {
        if (valid()) { loading = false; controls(); }
      }
    }
    panel.ontoggle = () => { if (panel.open) return perform("refresh"); };
    select.onchange = preview;
    name.oninput = controls;
    for (const key of ["refresh", "apply", "delete", "create", "update"]) field(key).onclick = () => perform(key);
    return {reset() {
      generation++;
      panel.open = false;
      loading = false;
      rows = [];
      select.length = 0;
      name.value = "";
      field("preset-preview").textContent = "";
      report();
      controls();
    }};
  }
  return {init};
})();
