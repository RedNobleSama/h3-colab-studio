/* Background exports live separately from Colab jobs. Finished files appear in both lists. */
globalThis.studioEditQueue = (() => {
  const url = "/api/editing/tasks";
  const labels = {queued: "排队中", running: "导出中", done: "已完成", cancelled: "已取消", error: "失败"};
  const active = t => t.status === "running" || t.status === "queued";
  const pending = new Set();
  let tasks = [], timer, version = 0, offline = false, drawn;

  function render() {
    const panel = $("editQueue");
    const rows = tasks.filter(t => !(state.projectId && $("projectOnly").checked) || state.projectId === t.project_id);
    const snapshot = JSON.stringify([rows, offline, [...pending]]);
    if (drawn === snapshot) return;
    drawn = snapshot;
    const list = $("editQueueList");
    list.replaceChildren();
    panel.hidden = !rows.length && !offline;
    if (panel.hidden) return;
    const waiting = rows.filter(active);
    const running = waiting.find(t => t.status === "running");
    const failed = rows.filter(t => t.status === "error").length;
    const hint = offline ? "同步失败，正在重连"
      : running ? (running.cancel_requested ? "正在取消" : "进行中 " + running.percent + "%")
      : waiting.length ? "排队中" : failed ? failed + " 条失败" : "最近记录";
    $("editQueueLabel").textContent = "本地导出 · " + hint +
      (waiting.length > 1 ? " · 共 " + waiting.length + " 条" : "");
    for (const task of [...waiting, ...rows.filter(t => !active(t))]) {
      const el = document.createElement("div");
      el.className = "edit-task";
      const title = document.createElement("span");
      title.textContent = task.title;
      title.title = task.title;
      const status = document.createElement("span");
      const saving = task.status === "running" && task.percent >= 99;
      status.textContent = saving ? "保存中" : task.cancel_requested && active(task) ? "取消中"
        : task.status === "running" ? task.percent + "%" : labels[task.status];
      el.append(title, status);
      if (task.status !== "done") {
        const action = document.createElement("button");
        action.className = "btn-link";
        action.textContent = active(task) ? "取消导出" : "重试导出";
        action.disabled = saving || pending.has(task.id) || (!!task.cancel_requested && active(task));
        action.onclick = () => change(task);
        el.appendChild(action);
      }
      if (task.status === "running") {
        const progress = document.createElement("progress");
        progress.max = 100;
        progress.value = task.percent;
        progress.setAttribute("aria-label", task.title + " 导出进度");
        el.appendChild(progress);
      }
      if (task.error) {
        const error = document.createElement("small");
        error.textContent = task.error;
        el.appendChild(error);
      }
      list.appendChild(el);
    }
  }

  function schedule(ms) {
    clearTimeout(timer);
    timer = setTimeout(refresh, ms);
  }

  async function refresh() {
    const token = ++version;
    try {
      const data = await api(url, {cache: "no-store"});
      if (token !== version) return;
      offline = false;
      const completed = data.tasks.filter(t => tasks.some(old => old.id === t.id && active(old)) && !active(t));
      tasks = data.tasks;
      render();
      for (const t of completed) {
        if (t.status === "done") toast("「" + t.title + "」导出完成，已保存为新视频。", "ok");
        if (t.status === "error") toast("「" + t.title + "」导出失败，请展开本地导出查看。", "err");
      }
      if (completed.some(t => t.status === "done")) await loadJobs();
    } catch {
      if (token === version) { offline = true; render(); }
    } finally {
      if (token === version) schedule(offline ? 4500 : tasks.some(active) ? 1300 : 15000);
    }
  }

  async function post(path, data) {
    const {task} = await api(path, {method: "POST", body: JSON.stringify(data)});
    ++version; // Don't let an older poll replace the accepted action.
    offline = false;
    tasks = [task, ...tasks.filter(t => t.id !== task.id)];
    $("editQueue").open = true;
    render();
    schedule(400);
    return task;
  }

  async function change(task) {
    if (pending.has(task.id)) return;
    const cancel = active(task);
    if (cancel && !confirm("取消「" + task.title + "」的本地导出？原片和草稿会保留。")) return;
    pending.add(task.id);
    render();
    try { await post(url + "/" + encodeURIComponent(task.id) + (cancel ? "/cancel" : "/retry"), {}); }
    catch (e) { toast(e.message, "err"); schedule(300); }
    finally { pending.delete(task.id); render(); }
  }

  function init() {
    document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
    return refresh();
  }

  function submitPost(id, data) {
    return post("/api/jobs/" + encodeURIComponent(id) + "/post/queue", data);
  }

  return {init, render, submit: data => post(url, data), submitPost};
})();
