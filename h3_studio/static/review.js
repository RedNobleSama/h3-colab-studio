/* Per-take preview and edits. The server checks the revision shown in this dialog. */
(() => {
  let dialog, busy = false;
  const field = name => dialog.querySelector("[data-review=" + name + "]");

  function init() {
    if (dialog) return;
    dialog = document.createElement("dialog");
    dialog.className = "studio-dialog review-dialog";
    dialog.setAttribute("aria-labelledby", "reviewTitle");
    dialog.innerHTML = `
      <header>
        <h2 id="reviewTitle" data-review="title"></h2>
        <button class="btn btn-sm btn-ghost" data-review="close" aria-label="关闭审核">关闭</button>
      </header>
      <div class="review-grid">
        <div>
          <div class="review-pickers">
            <select aria-label="选择分段" data-review="segment"></select>
            <select aria-label="选择版本" data-review="version"></select>
          </div>
          <video data-review="video" preload="metadata" controls playsinline aria-label="原始分段预览"></video>
          <div class="review-meta">
            <span data-review="duration"></span>
            <a data-review="download">下载原段</a>
          </div>
          <p class="review-raw-note">这里预览完整原段。拼接时会按计划时长裁切或补帧。</p>
        </div>
        <div class="review-fields">
          <p data-review="note"></p>
          <label>本段提示词<textarea rows="6" data-review="prompt"></textarea></label>
          <label data-review="seedBox">重拍种子（-1 随机）
            <input type="number" min="-1" max="9007199254740991" step="1" data-review="seed">
          </label>
          <label data-review="urlBox">生成使用的 Colab 地址
            <input type="text" data-review="url" spellcheck="false" autocomplete="off">
          </label>
        </div>
      </div>
      <div class="review-error" role="alert" data-review="error"></div>
      <footer>
        <button class="btn btn-secondary" data-review="retake">重拍本段</button>
        <button class="btn btn-primary" data-review="approve"></button>
      </footer>`;
    dialog.oncancel = event => { if (busy) event.preventDefault(); };
    dialog.onclose = () => {
      const video = field("video");
      video.pause();
      video.removeAttribute("src");
      video.load();
    };
    document.body.appendChild(dialog);
    field("close").onclick = () => dialog.close();
  }

  function choices(select, labels) {
    select.replaceChildren();
    labels.forEach((label, index) => {
      const option = document.createElement("option");
      option.value = String(index);
      option.textContent = label;
      select.appendChild(option);
    });
    select.value = "0";
  }

  function open(job) {
    init();
    const fork = job.status === "done";
    const restore = !fork && job.status !== "review";
    const segment = field("segment"), version = field("version"), video = field("video");
    const approve = field("approve"), retake = field("retake"), error = field("error");
    const prompt = field("prompt"), seed = field("seed"), url = field("url");
    let takes, take;
    field("title").textContent = fork ? "从指定段重拍" : restore ? "找回旧版" : "审核分段";
    choices(segment, job.segments.map((s, i) => `第 ${i + 1} / ${job.segments.length} 段`));
    segment.value = String(fork ? 0 : job.segment_index);
    segment.disabled = !fork;
    prompt.readOnly = restore;
    field("seedBox").hidden = field("urlBox").hidden = retake.hidden = restore;
    approve.hidden = fork;
    url.value = job.colab_url;
    retake.textContent = fork ? "重拍并创建新版" : "重拍本段";
    const last = job.segment_index === job.segments.length - 1;
    approve.textContent = restore ? "恢复此版到待审核" : last ? "通过并拼接成片" : "通过并生成下一段";

    function preview() {
      const part = job.segments[Number(segment.value)];
      take = takes[Number(version.value)];
      const source = "/media/outputs/" + encodeURIComponent(take.file);
      video.src = source;
      field("download").href = source;
      field("download").download = take.file;
      field("duration").textContent = `成片取 ${part.seconds.toFixed(2)} 秒 · 种子 ${take.seed}`;
      prompt.value = take.prompt;
      seed.value = "-1";
      error.textContent = "";
    }

    function pickSegment() {
      const index = Number(segment.value);
      const part = job.segments[index];
      takes = [...(part.versions || [])].reverse();
      if (part.file) takes.unshift(part);
      choices(version, takes.map((v, i) => part.file && i === 0 ? "当前版本" : `旧版 ${takes.length - i}`));
      version.disabled = takes.length === 1;
      field("note").textContent = fork
        ? `原成片会保留。新版从第 ${index + 1} 段开始，余下 ${job.segments.length - index} 段将逐段生成、逐段审核。`
        : restore
          ? "恢复后仍需审核，不会自动提交生成任务。"
          : "通过会采用当前预览版本。修改提示词或种子后，请点重拍。原版本会保留，可切换查看。";
      preview();
    }
    segment.onchange = pickSegment;
    version.onchange = preview;
    pickSegment();

    async function submit(action) {
      if (busy) return;
      error.textContent = "";
      const payload = { action, revision: job.review_revision || 0, segment_index: Number(segment.value) };
      if (action === "retake") {
        payload.prompt = prompt.value.trim();
        payload.seed = Number(seed.value);
        if (!payload.prompt) {
          error.textContent = "请填写重拍提示词。";
          return;
        }
        if (!seed.value || !Number.isSafeInteger(payload.seed) || payload.seed < -1) {
          error.textContent = "请填写 -1 或不超过 9007199254740991 的非负整数种子。";
          return;
        }
      } else {
        payload.file = take.file;
        if (!restore && (prompt.value !== take.prompt || seed.value !== "-1") &&
            !confirm("已改动的提示词或种子仅用于重拍。放弃编辑并通过当前预览版本吗？")) return;
      }
      if (action === "retake" || (action === "approve" && !last)) {
        payload.colab_url = url.value.trim();
        if (!payload.colab_url) {
          error.textContent = "请填写生成所用的 Colab 地址。";
          return;
        }
        const number = payload.segment_index + (action === "retake" ? 1 : 2);
        if (!confirm(`将使用 GPU 生成第 ${number} 段，完成后暂停等待审核。确认使用以下地址吗？\n${payload.colab_url}`)) return;
      }
      busy = true;
      field("close").disabled = retake.disabled = approve.disabled = true;
      try {
        await api("/api/jobs/" + encodeURIComponent(job.id) + "/review",
          { method: "POST", body: JSON.stringify(payload) });
        dialog.close();
        toast(restore ? "已恢复，请重新审核。" : fork ? "已创建新版，原成片已保留。" : "已确认，请查看任务进度。", "ok");
      } catch (e) {
        error.textContent = e.message;
      } finally {
        busy = false;
        field("close").disabled = retake.disabled = approve.disabled = false;
        await loadJobs();
      }
    }
    retake.onclick = () => submit("retake");
    approve.onclick = () => submit(restore ? "restore" : "approve");
    dialog.showModal();
  }

  function addActions(job, actions) {
    if (!job.segmented || !job.segments?.length) return;
    if (job.parent_id) {
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.textContent = `重拍版 · 第 ${job.retake_from + 1} 段起`;
      actions.appendChild(badge);
    }
    const part = job.segments[job.segment_index];
    const button = document.createElement("button");
    button.className = "btn btn-sm " + (job.status === "review" ? "btn-primary" : "btn-secondary");
    button.onclick = () => open(job);
    if (job.status === "review") {
      button.textContent = `审核第 ${job.segment_index + 1} 段`;
    } else if (job.status === "done") {
      button.textContent = "分段重拍";
    } else if (job.retry_stage === "review") {
      button.textContent = "恢复审核";
      button.onclick = () => changeJob(job, button, "retry");
    } else if (["error", "cancelled"].includes(job.status) && !part.file && part.versions?.length) {
      button.textContent = "找回旧版";
    } else {
      return;
    }
    actions.appendChild(button);
  }

  window.studioReview = { init, addActions };
})();
