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
          <p class="review-warning" data-review="warning" role="status" hidden></p>
          <p class="review-raw-note">这里预览完整原段。拼接时会按计划时长裁切或补帧。</p>
          <label data-review="urlBox">生成使用的 Colab 地址
            <input type="text" data-review="url" spellcheck="false" autocomplete="off">
          </label>
        </div>
        <div class="review-fields">
          <p data-review="note"></p>
          <div class="review-prompt-head">
            <label for="reviewPrompt">本段提示词</label>
            <div class="review-assist">
              <button class="btn btn-sm" data-review="writeRetake">AI 写重拍词</button>
              <button class="btn btn-sm btn-ghost" data-review="undoRetake" hidden>撤销改写</button>
            </div>
          </div>
          <textarea id="reviewPrompt" rows="4" data-review="prompt" aria-describedby="reviewRetakeStatus"></textarea>
          <p id="reviewRetakeStatus" data-review="retakeStatus" role="status"></p>
          <label data-review="seedBox">重拍种子（-1 随机）
            <input type="number" min="-1" max="9007199254740991" step="1" data-review="seed">
          </label>
          <section class="review-next" data-review="nextBox" hidden>
            <div class="review-meta">
              <label for="reviewNext" data-review="nextLabel"></label>
              <button class="btn btn-sm btn-ghost" data-review="reset">还原原稿</button>
            </div>
            <textarea id="reviewNext" rows="6" data-review="next" aria-describedby="reviewDraft"></textarea>
            <div class="review-assist">
              <button class="btn btn-sm" data-review="suggest">AI 看画面续写</button>
              <button class="btn btn-sm btn-ghost" data-review="undo" hidden>撤销 AI 续写</button>
            </div>
            <p id="reviewDraft" data-review="draft" role="status"></p>
          </section>
        </div>
      </div>
      <div class="review-error" role="alert" data-review="error"></div>
      <footer>
        <button class="btn btn-secondary" data-review="retake">重拍本段</button>
        <button class="btn btn-primary" data-review="approve"></button>
      </footer>`;
    dialog.onclose = () => {
      const video = field("video");
      video.pause();
      video.removeAttribute("src");
      video.load();
    };
    document.body.appendChild(dialog);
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

  // Mirror the saved rewriter configuration. Never infer the destination from
  // unsaved form values or pass credentials to the review API.
  function service() {
    const rw = typeof state !== "undefined" && state.config?.rewriter;
    if (rw?.provider === "gemini") {
      if (!rw.gemini?.has_key) throw new Error("请先在设置中保存 Gemini API Key，也可直接手动修改。");
      const model = rw.gemini.model?.trim() || "gemini-2.5-flash";
      return {
        name: `Google Gemini · ${model}`,
        endpoint: `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(model)}:generateContent`,
        params: { provider: "gemini" },
      };
    }
    if (rw?.provider === "openai" && rw.openai?.base_url?.trim()) {
      const base = rw.openai.base_url.trim().replace(/\/+$/, "");
      const endpoint = base.endsWith("/chat/completions") ? base : base + "/chat/completions";
      const model = rw.openai.model?.trim() || "默认模型";
      return {
        name: `OpenAI 兼容接口 · ${model}`, endpoint,
        params: { provider: "openai", base_url: rw.openai.base_url },
      };
    }
    throw new Error("请在设置中配置支持图片的改写服务，也可直接手动修改。");
  }

  function open(job) {
    init();
    const fork = job.status === "done";
    const restore = !fork && job.status !== "review";
    const segment = field("segment"), version = field("version"), video = field("video");
    const approve = field("approve"), retake = field("retake"), error = field("error");
    const prompt = field("prompt"), seed = field("seed"), url = field("url");
    const writeRetake = field("writeRetake"), undoRetake = field("undoRetake");
    const next = field("next"), suggest = field("suggest"), reset = field("reset"), undo = field("undo");
    const edits = new Map();
    let takes, take, beforeAI = null, beforeRetake = null;
    field("title").textContent = fork ? "从指定段重拍" : restore ? "找回旧版" : "审核分段";
    choices(segment, job.segments.map((s, i) => `第 ${i + 1} / ${job.segments.length} 段`));
    segment.value = String(fork ? 0 : job.segment_index);
    segment.disabled = !fork;
    prompt.readOnly = restore;
    writeRetake.hidden = restore;
    field("seedBox").hidden = field("urlBox").hidden = retake.hidden = restore;
    approve.hidden = fork;
    url.value = job.colab_url;
    retake.textContent = fork ? "重拍并创建新版" : "重拍本段";
    const last = job.segment_index === job.segments.length - 1;
    approve.textContent = restore ? "恢复此版到待审核" : last ? "通过并拼接成片" : "通过并生成下一段";

    const canEditNext = !restore && !fork && !last;
    const original = canEditNext ? job.segments[job.segment_index + 1].prompt : "";
    field("nextBox").hidden = !canEditNext;
    next.value = original;
    field("nextLabel").textContent = `下一段提示词 · 第 ${job.segment_index + 2} 段`;
    const changed = () => canEditNext && next.value.trim() !== original.trim();
    const canClose = () => !busy && (!changed() || confirm("下一段草稿尚未提交。放弃草稿并关闭审核吗？"));
    dialog.oncancel = event => { if (!canClose()) event.preventDefault(); };
    field("close").onclick = () => { if (canClose()) dialog.close(); };

    function draftStatus(message = "") {
      reset.disabled = busy || !changed();
      undo.hidden = beforeAI === null;
      field("draft").textContent = message || (changed()
        ? "草稿已修改。通过本段时才会提交。"
        : "可手动编辑，也可让 AI 参考本段结尾。通过本段时才会提交。");
    }
    function setBusy(value) {
      busy = value;
      for (const input of [field("close"), retake, approve, writeRetake, undoRetake, suggest, undo, next, prompt, seed, url]) {
        input.disabled = busy;
      }
      reset.disabled = busy || !changed();
      segment.disabled = busy || !fork;
      version.disabled = busy || takes.length === 1;
    }
    next.oninput = () => {
      error.textContent = "";
      draftStatus();
    };
    reset.onclick = () => {
      next.value = original;
      beforeAI = null;
      next.oninput();
    };
    undo.onclick = () => {
      if (beforeAI === null) return;
      next.value = beforeAI;
      beforeAI = null;
      next.oninput();
    };

    function retakeStatus() {
      undoRetake.hidden = beforeRetake === null;
      field("retakeStatus").textContent = beforeRetake === null ? "" : "已填入重拍草稿。可继续编辑，点击重拍时才会使用。";
    }
    prompt.oninput = () => { error.textContent = ""; };
    undoRetake.onclick = () => {
      if (busy || beforeRetake === null) return;
      prompt.value = beforeRetake;
      beforeRetake = null;
      error.textContent = "";
      retakeStatus();
    };
    writeRetake.onclick = () => {
      if (busy || restore) return;
      error.textContent = "";
      if (!globalThis.studioWriter?.request) {
        error.textContent = "AI 改写功能未加载，请刷新页面或手动编辑。";
        return;
      }
      return globalThis.studioWriter.request({
        button: writeRetake,
        read: () => ({
          kind: "retake", original: take.prompt, text: prompt.value,
          seconds: job.segments[Number(segment.value)].seconds,
        }),
        disclosure: "所选版本的原提示词、本段当前草稿及本段时长",
        apply: result => {
          beforeRetake = prompt.value;
          prompt.value = result.prompt;
          retakeStatus();
        },
        error: message => { error.textContent = message; },
        busy: setBusy,
      });
    };

    function preview() {
      if (take) edits.set(take.file, { prompt: prompt.value, seed: seed.value, beforeRetake });
      const part = job.segments[Number(segment.value)];
      take = takes[Number(version.value)];
      const source = "/media/outputs/" + encodeURIComponent(take.file);
      video.src = source;
      field("download").href = source;
      field("download").download = take.file;
      field("duration").textContent = `成片取 ${part.seconds.toFixed(2)} 秒 · 种子 ${take.seed}`;
      const warning = field("warning");
      warning.textContent = take.continuity?.warning || "";
      warning.hidden = !warning.textContent;
      const edit = edits.get(take.file);
      prompt.value = edit?.prompt ?? take.prompt;
      seed.value = edit?.seed ?? "-1";
      beforeRetake = edit?.beforeRetake ?? null;
      retakeStatus();
      draftStatus(changed() ? "已保留下一段草稿。请检查与新选版本的衔接。" : "");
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
          : "通过会采用当前预览版本。本段提示词和种子的修改仅用于重拍。各版本均可切换查看。";
      preview();
    }
    segment.onchange = pickSegment;
    version.onchange = preview;
    pickSegment();

    suggest.onclick = async () => {
      if (busy || !canEditNext) return;
      error.textContent = "";
      if (!next.value.trim()) {
        error.textContent = "请先填写下一段提示词。";
        return;
      }
      try {
        const { name, endpoint, params } = service();
        if (!confirm(`AI 看画面续写 · ${name}\n${endpoint}\n\n` +
            "仅发送所选版本末尾的 3 帧画面、本段原提示词和下一段草稿（含时长与末段标记）。" +
            "不发送完整视频或音频。\n本次调用可能收费，结果仅填入草稿。确认发送吗？")) return;
        const draft = next.value;
        setBusy(true);
        draftStatus("正在根据本段结尾续写…");
        const payload = {
          ...params, consent: true, revision: job.review_revision || 0, segment_index: job.segment_index,
          file: take.file, next_prompt: draft.trim(),
        };
        const result = await api("/api/jobs/" + encodeURIComponent(job.id) + "/suggest-next",
          { method: "POST", body: JSON.stringify(payload) });
        if (typeof result?.prompt !== "string" || !result.prompt.trim()) throw new Error("AI 未返回有效的建议。");
        beforeAI = draft;
        next.value = result.prompt;
        draftStatus("AI 建议已填入草稿。请核对动作和台词，通过本段时才会提交。");
      } catch (e) {
        error.textContent = e.message;
        draftStatus("草稿已保留，可以继续手动修改。");
      } finally {
        setBusy(false);
      }
    };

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
        if (action === "approve" && changed()) {
          payload.next_prompt = next.value.trim();
          if (!payload.next_prompt) {
            error.textContent = "请填写下一段提示词，或点击「还原原稿」。";
            return;
          }
        }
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
        const discard = action === "retake" && changed() ? "重拍会放弃下一段未提交的草稿。\n" : "";
        if (!confirm(discard + `将使用 GPU 生成第 ${number} 段，完成后暂停等待审核。确认使用以下地址吗？\n${payload.colab_url}`)) return;
      }
      setBusy(true);
      try {
        await api("/api/jobs/" + encodeURIComponent(job.id) + "/review",
          { method: "POST", body: JSON.stringify(payload) });
        dialog.close();
        toast(restore ? "已恢复，请重新审核。" : fork ? "已创建新版，原成片已保留。" : "已确认，请查看任务进度。", "ok");
      } catch (e) {
        error.textContent = e.message;
      } finally {
        setBusy(false);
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
