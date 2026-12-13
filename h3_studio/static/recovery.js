/* A separate, revisioned recovery copy for each editor. Named projects remain explicit saves. */
globalThis.studioRecovery = (() => {
  const endpoint = "/api/creative-drafts";
  const key = "h3.recovery.v1";
  let active, openDraft, records = [], listRequest = 0;
  const status = text => { $("creativeStatus").textContent = text; };
  const time = entry => new Date(entry.updated * 1000).toLocaleString("zh-CN", {
    month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
  });
  const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
    n => n.toString(16).padStart(2, "0")).join("");
  function cache() {
    try {
      sessionStorage.setItem(key, JSON.stringify(active ? {id: active.id, revision: active.revision} : null));
    } catch { /* The server copy still works without browser storage. */ }
  }
  function draw() {
    const rows = records.filter(item => item.id !== active?.id);
    const shortcut = $("resumeDraft");
    shortcut.hidden = !rows.length || !!active;
    shortcut.textContent = rows.length ? "继续上次创作 · " + time(rows[0]) : "";
    shortcut.onclick = () => recover(rows[0]);
    $("recoveryList").replaceChildren(...rows.map(entry => {
      const row = document.createElement("div");
      const resume = document.createElement("button");
      resume.className = "btn-link";
      resume.textContent = entry.name + " · " + time(entry);
      resume.onclick = () => recover(entry);
      const remove = document.createElement("button");
      remove.className = "btn-link";
      remove.textContent = "移除";
      remove.onclick = async () => {
        if (!confirm("移除这份创作恢复副本？已保存的项目和素材会保留。")) return;
        try { await discard(entry); }
        catch (e) { toast(e.message, "err"); }
        await refresh();
      };
      row.append(resume, remove);
      return row;
    }));
    $("recoveryGroup").hidden = !rows.length;
    $("recoveryCount").textContent = "可恢复的创作草稿 · " + rows.length;
  }
  async function refresh() {
    const request = ++listRequest;
    try {
      const result = await api(endpoint);
      if (request === listRequest) {
        records = result.drafts;
        draw();
      }
    } catch { status("暂时无法读取恢复列表"); }
  }
  async function recover(entry) {
    if (!entry) return;
    try {
      const {record} = await api(endpoint + "/" + entry.id);
      if (!openDraft(record)) return;
      $("projectDialog").close();
      globalThis.studioUI?.pane("composer");
      toast("已恢复本机副本，未提交任何任务。", "ok");
    } catch (error) { toast(error.message, "err"); }
    await refresh();
  }
  async function discard(entry) {
    if (entry.revision) await api(endpoint + "/" + entry.id + "?revision=" + entry.revision, {method:"DELETE"});
  }
  function reset(record, saved = false) {
    const prior = active;
    if (prior) {
      clearTimeout(prior.timer);
      if (saved) {
        prior.retired = true;
        if (!prior.inFlight) discard(prior).then(refresh).catch(refresh);
      } else if (prior.next) flush(prior);
    }
    active = record ? {id: record.id, revision: record.revision} : null;
    cache();
    draw();
    status(record?.updated ? "已恢复 · " + time(record) : "");
  }
  async function flush(entry, leaving = false) {
    if (!entry?.next || entry.retired) return;
    clearTimeout(entry.timer);
    if (entry.inFlight) {
      if (!leaving) return;
      // pagehide may arrive while the server is still acknowledging an older edit.
      // Fork the newest snapshot so neither response can overwrite the other.
      const next = entry.next;
      entry.next = null;
      active = {id: newId(), revision: 0, next};
      cache();
      return flush(active, true);
    }
    const value = entry.next;
    entry.next = null;
    const {serialized, id, revision} = value;
    const body = JSON.stringify({...JSON.parse(serialized), project_id: id || null, project_revision: revision || null,
      id: entry.id, revision: entry.revision});
    if (entry === active) status("正在保存草稿…");
    entry.inFlight = true;
    let failed = false;
    try {
      const {record} = await api(endpoint, {method: "POST", body,
        keepalive: leaving && new Blob([body]).size < 60000});
      Object.assign(entry, {id: record.id, revision: record.revision});
      if (entry.retired) {
        await discard(record).catch(() => {});
        await refresh();
      } else if (entry === active) {
        cache();
        if (record.forked) toast("另一窗口也已修改，两个草稿均已保留。", "ok");
        if (!entry.next) status("草稿已存到本机 · " + time(record));
      } else await refresh();
    } catch {
      failed = true;
      if (entry === active) {
        entry.next ||= value;
        status("暂未存到本机 · 点此重试");
      }
    } finally {
      entry.inFlight = false;
      if (!failed && entry.next) flush(entry);
    }
  }
  function update(value) {
    if (!value.dirty) {
      if (active) reset(null, true);
      status(value.id ? "项目已保存" : "");
      return;
    }
    if (!active) {
      active = {id: newId(), revision: 0};
      cache();
      draw();
    }
    active.next = value;
    status("草稿待保存");
    clearTimeout(active.timer);
    const entry = active;
    entry.timer = setTimeout(() => flush(entry), 400);
  }
  function init(open, cached) {
    openDraft = open;
    let sameTab;
    try { if (cached?.dirty) sameTab = JSON.parse(sessionStorage.getItem(key)); } catch {}
    if (sameTab?.id && Number.isInteger(sameTab.revision)) reset(sameTab);
    $("creativeStatus").onclick = () => active?.next ? flush(active) : $("projectOpen").click();
    $("projectDialog").addEventListener("beforetoggle", ev => { if (ev.newState === "open") refresh(); });
    refresh();
  }
  return {init, update, reset, leave: () => flush(active, true)};
})();
