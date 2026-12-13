/* One autosaved timeline per project. Keep unacknowledged edits in this tab. */
globalThis.studioEditDrafts = (() => {
  const unsaved = new Map(), pending = new Map();
  const blank = {title: "", canvas: "original", fit: "contain", subtitles: true, clips: []};
  const field = name => $("editDraft" + name);
  const same = (a, b) => JSON.stringify(a || blank) === JSON.stringify(b || blank);
  const dirty = c => !!c.needsWrite || !same(c.value, c.baseline);
  const storageKey = (id, version = 2) => "h3.edit.v" + version + "." + (id || "local");
  let current, generation = 0;

  // Rebuild only the recipe fields. Never cache source URLs, metadata or media.
  function recipe(data) {
    if (!data) return null;
    const {title, canvas, fit, subtitles, clips} = data;
    if (!Array.isArray(clips) || clips.length > 16) throw new Error("剪辑草稿的片段数量无效。");
    return {title, canvas, fit, subtitles, clips: clips.map(({source, id, stamp, start, end, muted}) =>
      ({source, id, stamp, start, end, muted}))};
  }

  async function request(action, id, data = {}) {
    const body = JSON.stringify({project_id: id, ...data});
    const result = await api("/api/editing/draft/" + action, {method: "POST", body, keepalive: action === "save"});
    if (!Number.isSafeInteger(result.revision) || result.revision < 0 || !("draft" in result)
        || (action === "save" && typeof result.saved !== "boolean")) throw new Error("剪辑草稿响应不完整。");
    return result;
  }

  function cached(id) {
    if (unsaved.has(id)) return unsaved.get(id);
    try {
      const entry = JSON.parse(sessionStorage.getItem(storageKey(id)) || "null");
      if (entry?.draft && Number.isSafeInteger(entry.revision)) return {...entry, draft: recipe(entry.draft)};
      const old = recipe(JSON.parse(sessionStorage.getItem(storageKey(id, 1)) || "null"));
      if (old && !same(old, blank)) return {revision: 0, draft: old};
    } catch { /* No recoverable copy in this tab. */ }
    return null;
  }

  function stash(c, keep) {
    const item = {revision: c.revision, draft: c.value};
    if (keep) unsaved.set(c.id, item);
    else unsaved.delete(c.id);
    try {
      if (keep) sessionStorage.setItem(storageKey(c.id), JSON.stringify(item));
      else sessionStorage.removeItem(storageKey(c.id));
      sessionStorage.removeItem(storageKey(c.id, 1));
    } catch { /* A private browser can still use the server and in-memory copy. */ }
  }

  function show(c) {
    if (current !== c) return;
    const conflict = c?.conflict != null;
    const busy = !c || c.saving || c.reloading;
    field("Reload").hidden = field("Overwrite").hidden = !conflict;
    field("Reload").disabled = field("Overwrite").disabled = !!busy;
    field("Save").hidden = conflict;
    field("Save").disabled = !!busy || !dirty(c);
    field("Save").textContent = c?.error ? "重试保存" : "保存草稿";
    field("Status").classList.toggle("error", conflict || !!c?.error);
    field("Status").textContent = !c ? "正在读取剪辑草稿…" : c.error ||
      (c.reloading ? "正在读取最新草稿…" : conflict ? "本机已有新版本，本页修改仍保留。" :
        c.saving ? "正在保存剪辑…" : dirty(c) ? "即将自动保存…" :
          c.revision ? "剪辑已存到本机 · v" + c.revision : "修改后自动保存到本机。");
  }

  async function drain(c) {
    try {
      // A slow acknowledgement may arrive after the next edit. Send that edit
      // against the acknowledged revision instead of racing two independent POSTs.
      while (dirty(c)) {
        const draft = c.value;
        const result = await request("save", c.id, {revision: c.revision, draft});
        if (!result.saved) {
          c.conflict = result.revision;
          stash(c, true);
          return false;
        }
        c.revision = result.revision;
        c.baseline = draft;
        c.needsWrite = false;
        stash(c, dirty(c));
      }
      return true;
    } catch (e) {
      c.needsWrite = true;
      c.error = "保存失败，本页修改仍保留。" + e.message;
      stash(c, true);
      return false;
    }
  }

  function flush(c = current) {
    if (!c) return Promise.resolve(false);
    clearTimeout(c.timer);
    if (c.saving) return c.saving;
    if (c.conflict != null || c.reloading || !dirty(c)) return Promise.resolve(c.conflict == null && !dirty(c));
    c.error = "";
    c.saving = drain(c).finally(() => {
      pending.delete(c.id);
      c.saving = null;
      show(c);
    });
    pending.set(c.id, c.saving);
    show(c);
    return c.saving;
  }

  function schedule(data) {
    const c = current;
    if (!c || c.applying) return;
    const next = recipe(data);
    if (same(next, c.value)) return;
    c.value = next;
    c.error = "";
    clearTimeout(c.timer);
    stash(c, dirty(c) || !!c.saving || c.conflict != null);
    if (dirty(c) && !c.saving && c.conflict == null) c.timer = setTimeout(() => flush(c), 600);
    show(c);
  }

  async function reload() {
    const c = current;
    if (c?.conflict == null || c.reloading || !confirm("放弃本页剪辑，读取本机最新草稿？")) return false;
    const original = c.value;
    c.reloading = true;
    c.error = "";
    show(c);
    try {
      const latest = await request("read", c.id);
      if (current !== c || original !== c.value) return false;
      c.applying = true;
      const draft = recipe(latest.draft);
      if (await c.onReload(recipe(draft)) === false || current !== c) return false;
      c.revision = latest.revision;
      c.value = c.baseline = draft;
      c.conflict = null;
      c.needsWrite = false;
      stash(c, false);
      return true;
    } catch (e) {
      c.error = "读取失败，本页修改仍保留。" + e.message;
      return false;
    } finally {
      c.applying = c.reloading = false;
      show(c);
    }
  }

  function overwrite() {
    const c = current;
    if (c?.conflict == null || c.reloading || !confirm("用本页剪辑覆盖另一窗口保存的草稿？")) return false;
    c.revision = c.conflict;
    c.conflict = null;
    c.needsWrite = true;
    stash(c, true);
    return flush(c);
  }

  // Scope the dialog to the exact editor session and revision it opened with.
  // A late reply must never be applied to another project or discard new edits.
  async function openHistory() {
    const c = current;
    if (!c || !await flush(c)) throw new Error("请先返回剪辑窗口，完成保存或解决版本冲突。");
    const revision = c.revision;
    function check() {
      if (current !== c || c.revision !== revision || dirty(c) || c.conflict != null || c.saving) {
        throw new Error("本页剪辑已变化，请重新打开版本历史。");
      }
    }
    function conflict(latest) {
      c.conflict = latest;
      show(c);
      throw new Error("另一窗口已更新剪辑。请返回并点「读取最新」，或将本页剪辑另存项目。");
    }
    async function list(action, extra = {}) {
      check();
      const data = await api("/api/editing/draft/" + action, {method: "POST",
        body: JSON.stringify({project_id: c.id, ...extra})});
      check();
      if (!Array.isArray(data.versions) || !Number.isSafeInteger(data.revision)
          || (data.versions[0]?.revision ?? 0) !== data.revision) throw new Error("无法读取版本列表。");
      if (data.revision !== revision) conflict(data.revision);
      return data.versions.map(item => ({...item, draft: recipe(item.draft)}));
    }
    async function restore(target) {
      check();
      if (c.reloading) throw new Error("正在恢复版本，请稍候。");
      c.reloading = true;
      show(c);
      try {
        const data = await request("restore", c.id, {revision, target});
        check();
        if (data.saved === false) conflict(data.revision);
        if (data.saved !== true || !data.draft) throw new Error("无法确认恢复结果，请重新打开剪辑窗口核对。");
        // Keep the original revision until the editor has actually reloaded the sources.
        c.applying = true;
        try {
          const value = recipe(data.draft);
          if (await c.onReload(recipe(value)) === false) throw new Error();
          check();
          c.revision = data.revision;
          c.value = c.baseline = value;
          c.error = "";
          stash(c, false);
        } catch {
          c.conflict = data.revision;
          throw new Error("版本已保存，画面加载失败。请返回剪辑窗口点「读取最新」。");
        }
      } finally {
        c.reloading = c.applying = false;
        show(c);
      }
    }
    return {
      versions: await list("history"), restore,
      label: (target, previous, label) => list("label", {revision, target, previous, label}),
    };
  }

  async function load(projectId, onReload) {
    const id = projectId ?? null, token = ++generation;
    if (current) void flush();
    current = null;
    show(null);
    await pending.get(id);
    const stored = await request("read", id);
    if (generation !== token) throw new Error("已切换剪辑项目。");
    const baseline = recipe(stored.draft);
    const c = current = {id, onReload, revision: stored.revision, value: baseline, baseline};
    field("Save").onclick = () => flush();
    field("Reload").onclick = reload;
    field("Overwrite").onclick = overwrite;
    const tab = cached(id);
    if (tab && !same(tab.draft, baseline)) {
      if (tab.revision !== stored.revision) {
        c.conflict = stored.revision;
        c.revision = tab.revision;
      }
      schedule(tab.draft);
    } else stash(c, false);
    show(c);
    return recipe(c.value);
  }

  document.addEventListener?.("visibilitychange", () => { if (document.hidden) void flush(); });
  globalThis.addEventListener?.("pagehide", () => { void flush(); });
  globalThis.addEventListener?.("online", () => { if (current?.error) void flush(); });
  // A package may target a different project from the most recently opened timeline.
  async function flushFor(projectId) {
    if (projectId == null) return true;
    if (current?.id === projectId) return flush(current);
    await pending.get(projectId);
    return !cached(projectId);
  }

  return {load, schedule, flush: () => flush(), flushFor, openHistory};
})();
