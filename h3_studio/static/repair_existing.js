/* A finished film is a source. No media is sent before selecting takes and confirming this pass. */
globalThis.studioRepairExisting = (() => {
  const field = key => $("repair" + key);

  function addButton(job, actions) {
    if (job.status !== "done" || job.trial_for || !job.local_file || !["text","ref","frames"].includes(job.mode) ||
        !["enhanced","lite"].includes(job.engine) || (!job.segmented && job.extend && !job.clip_file)) return;
    const button = document.createElement("button");
    button.className = "btn btn-sm btn-secondary";
    button.textContent = "AI 检查与修复";
    button.onclick = () => job.summary ? studioHistory.open(job, button, open) : open(job);
    actions.appendChild(button);
  }

  function open(job) {
    const dialog = field("Dialog");
    if (dialog.open) return;
    const parts = job.segmented ? job.segments : [{file:job.extend ? job.clip_file : job.local_file,
      seconds:job.seconds, prompt:job.final_prompt || job.prompt}];
    if (!parts?.length || parts.some(item => !item.file)) throw new Error("原片段缺失，请先恢复原文件。");
    const list = field("List"), toggle = field("Toggle"), focus = field("Focus");
    const start = field("Start"), cancel = field("Back"), close = field("Close");
    const limit = field("Limit"), url = field("Url"), error = field("Error");
    const single = parts.length === 1;
    const scope = single ? (job.extend ? "只检查新增部分，重拍将替换全部新增画面。" : "原片未分段，重拍会重新生成整个镜头。")
      : "只查看勾选的镜头。其余片段保留，按原顺序拼接。";
    field("Scope").textContent = scope + (job.segmented ? "" : "旧任务会沿用原提示词、种子和素材，使用当前生成配置。");
    const compare = field("CastCompare");
    compare.checked = false;
    focus.value = "";
    url.value = $("colabUrlInput").value.trim();
    limit.value = "1";
    toggle.hidden = single;
    error.textContent = "";
    let busy = false;
    list.replaceChildren();
    const controls = parts.map((part, index) => {
      const row = document.createElement("label");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = true;
      box.onchange = refresh;
      box.setAttribute("aria-label", "检查第 " + (index + 1) + " 段");
      const tag = document.createElement("b");
      tag.textContent = (single ? job.extend ? "新增镜头" : "完整镜头" : "第 " + (index + 1) + " 段") +
        (Number.isFinite(part.seconds) ? " · " + Math.round(part.seconds * 100) / 100 + " 秒" : "");
      const description = document.createElement("span");
      description.textContent = part.action_note || part.prompt || "查看原镜头";
      description.title = part.prompt || "";
      row.append(box, tag, description);
      list.appendChild(row);
      return box;
    });
    const selection = () => controls.flatMap((box,index) => box.checked ? [{index, file:parts[index].file}] : []);
    function refresh() {
      const count = selection().length;
      const available = selection().some(s => studioAutoActions.people(job, s.index).length);
      field("CastBox").hidden = !available;
      if (!available) compare.checked = false;
      const retries = Number(limit.value);
      field("Range").textContent = "检查范围 · 已选 " + count + " / " + parts.length + " 段";
      toggle.textContent = count === parts.length ? "取消全选" : "全选";
      field("Worker").hidden = !retries;
      field("Budget").textContent = count ? studioAutoActions.budget(count, retries) : "请至少勾选一个镜头。";
      start.disabled = busy || !count;
      try { field("Service").textContent = "看图服务 · " + studioAutoActions.service().title; }
      catch (e) { field("Service").textContent = e.message; start.disabled = true; }
      error.textContent = "";
    }
    toggle.onclick = () => {
      const value = selection().length !== parts.length;
      controls.forEach(box => box.checked = value);
      refresh();
    };
    limit.onchange = refresh;
    function lock(value) {
      busy = value;
      for (const control of [close,cancel,start,toggle,focus,url,limit,compare,...controls]) control.disabled = busy;
      start.textContent = busy ? "正在创建检查任务…" : "确认用量并开始";
    }
    start.onclick = async () => {
      if (busy) return;
      const selected = selection(), retries = Number(limit.value);
      if (!selected.length || ![0,1,2].includes(retries)) return;
      const payload = {revision:job.review_revision || 0, selection:selected, focus:focus.value.trim()};
      if (retries) {
        payload.colab_url = url.value.trim();
        if (!payload.colab_url) {
          error.textContent = "请填写重拍使用的 Colab 地址，或选择只检查。";
          url.focus();
          return;
        }
      }
      const range = "确认检查" + (single ? (job.extend ? "新增镜头" : "整个镜头") :
        "第 " + selected.map(s => s.index + 1).join("、") + " 段") + "？";
      const disclosure = retries ? "\n" + field("Scope").textContent +
        "\n仅在重拍时，会将修正后的提示词、所需素材及衔接画面发往 Colab\n" + payload.colab_url + "\n" : "";
      try {
        lock(true);
        if (!await studioAutoActions.approve(payload, {range, disclosure, limit:retries, job, compare:compare.checked})) return;
        await api("/api/jobs/" + encodeURIComponent(job.id) + "/action-repair",
          {method:"POST", body:JSON.stringify(payload)});
        studioHistory.latest();
        dialog.close();
        toast("已创建独立的检查任务，原成片保留。", "ok");
      } catch (e) {
        error.textContent = e.message;
      } finally {
        if (busy) {
          lock(false);
          await loadJobs();
        }
      }
    };
    cancel.onclick = close.onclick = () => { if (!busy) dialog.close(); };
    dialog.oncancel = e => { if (busy) e.preventDefault(); };
    refresh();
    dialog.showModal();
    dialog.querySelector(".modal-body").scrollTop = 0;
  }

  return {addButton, open};
})();
