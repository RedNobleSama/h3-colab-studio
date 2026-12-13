/* Local sampling first. Only a separate click and a matching preview may use a vision service. */
globalThis.studioActionReview = (() => {
  const titles = {
    mismatch: "画面与要求可能不符",
    uncertain: "抽帧不足以判断",
    no_conflict: "所选画面未见明显冲突",
  };
  const field = key => $("interaction" + key);

  function addButton(job, actions) {
    if (job.status !== "done" || !["text", "ref", "frames"].includes(job.mode) || !job.local_file) return;
    const button = document.createElement("button");
    button.className = "btn btn-sm btn-secondary";
    button.textContent = "复核动作";
    button.onclick = () => job.summary ? studioHistory.open(job, button, open) : open(job);
    actions.appendChild(button);
  }

  function open(job, selected) {
    const dialog = field("Dialog");
    if (dialog.open) return;
    const video = field("Video"), frames = field("Frames"), text = field("Text");
    const selector = field("Segment"), result = field("Result"), fix = field("Fix");
    const check = field("Check"), apply = field("Apply"), copy = field("Copy");
    const focus = field("Focus"), reset = field("Reset"), status = field("Status");
    const compare = field("CastCompare"), gallery = field("People");
    compare.checked = false;
    const body = dialog.querySelector(".modal-body");
    const endpoint = "/api/jobs/" + encodeURIComponent(job.id) + "/action-";
    const controller = new AbortController();
    const signal = controller.signal;
    const valid = () => !signal.aborted && dialog.open;
    const drafts = new Map();
    let busy = false, preview = null, request = null, current = null, remote = false, autoFilled = false;
    function clearReport() {
      if (autoFilled) fix.value = "";
      autoFilled = false;
      result.hidden = true;
      result.replaceChildren();
      for (const button of frames.children) button.classList.remove("cited");
    }
    function message(value) {
      status.textContent = value;
      status.scrollIntoView({block:"nearest"});
    }
    const index = () => selected?.index ?? Number(selector.value);
    selector.hidden = !job.segmented || !!selected || !!job.single_take;
    selector.replaceChildren(...(job.segments || []).map((_, i) => new Option("第 " + (i + 1) + " 段", String(i))));
    field("Title").textContent = selected ? "复核第 " + (index() + 1) + " 段动作" : "复核动作";
    field("Plan").open = false;
    apply.textContent = selected ? "填入本段要求" : job.single_take ? "带到重拍" : job.segmented ? "带到分段重拍" : "填入创作台";
    const canApply = () => job.segmented ? job.action_logic !== false :
      state.mode === job.mode && !state.segmented && (job.project_id || null) === state.projectId &&
      studioActions.enabled() && !!job.prompt?.trim() && $("promptInput").value === job.prompt;
    function controls() {
      const blocked = busy || !preview;
      selector.disabled = compare.disabled = busy;
      focus.disabled = reset.disabled = check.disabled = blocked;
      reset.hidden = !request || request.center_frame === undefined;
      fix.disabled = busy;
      copy.disabled = !fix.value.trim();
      apply.hidden = !canApply();
      field("Hint").textContent = !apply.hidden ? "可以手写，应用后不会自动生成" :
        job.segmented ? "此任务已关闭动作逻辑，可复制建议到重拍提示词" : "与当前创作不匹配，可复制建议另用";
      apply.disabled = blocked || !fix.value.trim();
    }
    function showFrames(data) {
      const labels = {prompt:"本段提示词", action_notes:"全片动作要求", action_note:"本段动作要求",
        start_state:"起点", end_state:"终点", on_camera:"出场与台词"};
      text.textContent = Object.entries(data.context).filter(([, value]) => value)
        .map(([key, value]) => labels[key] + "\n" + (key === "on_camera" ? studioPerformance.describe(value) : value)).join("\n\n");
      studioAutoActions.pictures(gallery, data.portraits || []);
      frames.replaceChildren(...data.frames.map((sample, i) => {
        const button = document.createElement("button");
        const image = document.createElement("img");
        image.src = "data:image/jpeg;base64," + sample.jpeg;
        image.alt = "";
        button.append(image, (i + 1) + " · " + sample.seconds.toFixed(2) + " 秒");
        button.onclick = () => { video.pause(); video.currentTime = sample.frame / data.fps; };
        return button;
      }));
      status.textContent = (job.extend && !job.segmented ? "只取新生成的续拍部分。" : "") +
        "本机抽取了 " + data.frames.length + " 帧" +
        (data.portraits?.length ? "，另有 " + data.portraits.length + " 张人物主图缩略图" : "") + "，尚未发送。";
    }
    async function sample(center) {
      if (busy) return;
      clearReport();
      if (current) drafts.set(current, fix.value);
      const file = selected?.file || (job.segmented ? job.segments[index()].file :
        job.extend ? job.clip_file : job.local_file);
      if (current !== file) {
        current = file;
        fix.value = drafts.get(file) || "";
        video.pause();
        video.src = "/media/outputs/" + encodeURIComponent(file);
      }
      const part = job.segments?.[index()];
      field("Source").textContent = (part ? "第 " + (index() + 1) + " 段 · " : "") +
        (part?.versions?.some(v => v.file === file) ? "所选旧版" : "当前版本") +
        (job.extend ? " · 只核对新增片段" : "") + (part ? " · 按成片时长抽帧" : "") + " · 时间从本段开头计算";
      const available = studioAutoActions.people(job, index()).length > 0;
      field("CastBox").hidden = !available;
      if (!available) compare.checked = false;
      gallery.replaceChildren();
      request = {revision: job.review_revision || 0, status: job.status, file,
        ...(compare.checked ? {compare_cast:true} : {}),
        ...(job.segmented ? {segment_index: index()} : {}), ...(center !== undefined ? {center_frame: center} : {})};
      preview = null;
      frames.replaceChildren();
      text.textContent = "";
      status.textContent = "正在本机抽取动作画面…";
      busy = true;
      controls();
      try {
        const data = await api(endpoint + "frames", {method:"POST", body:JSON.stringify(request), signal});
        if (!valid()) return;
        preview = data;
        showFrames(data);
      } catch (err) {
        if (valid()) message(err.message);
      } finally {
        busy = false;
        if (valid()) controls();
      }
    }
    function showReport(report) {
      const heading = document.createElement("strong");
      heading.textContent = titles[report.verdict];
      const line = document.createElement("div");
      line.textContent = [studioAutoActions.findings(report),report.evidence].filter(Boolean).join("　");
      result.replaceChildren(heading, line);
      result.dataset.verdict = report.verdict;
      result.hidden = false;
      const times = [];
      preview.frames.forEach((frame, i) => {
        const cited = report.frames.includes(i + 1);
        frames.children[i].classList.toggle("cited", cited);
        if (cited) times.push(frame.seconds.toFixed(2));
      });
      status.textContent = times.length ? "参考位置 · " + times.join("、") + " 秒" : "";
      if (report.fix) {
        if (!fix.value.trim()) {
          fix.value = report.fix;
          autoFilled = true;
        } else if (fix.value.trim() !== report.fix) {
          const suggestion = document.createElement("p");
          suggestion.textContent = report.fix;
          const use = document.createElement("button");
          use.className = "btn-link";
          use.textContent = "用这条建议替换下方文字";
          use.onclick = () => { fix.value = report.fix; controls(); fix.focus(); };
          result.append(suggestion, use);
        }
      }
      (report.fix ? field("Edit") : result).scrollIntoView({block:"nearest"});
    }
    check.onclick = async () => {
      if (busy || !preview) return;
      try {
        const service = studioWriter.destination({kind:"director"});
        const extras = preview.portraits?.length ? "、人物 " + preview.portraits.map(p => p.subject).join("、") + " 的主图缩略图" : "";
        const notice = "本次将把上方 " + preview.frames.length + " 张抽帧" + extras + "、对应时间和拍摄要求发送给\n" +
          service.title + "\n不发送完整视频、音频或其他镜头。调用一次可能收费，结果仅供核对。确认发送吗？";
        if (!confirm(notice)) return;
        remote = busy = true;
        clearReport();
        controls();
        message("正在复核所选画面…");
        const report = await api(endpoint + "check", {method:"POST", signal,
          body: JSON.stringify({...request, preview_id: preview.preview_id, ...service.params})});
        if (valid()) showReport(report);
      } catch (err) {
        if (valid()) message(err.message);
      } finally {
        remote = busy = false;
        if (valid()) controls();
      }
    };
    focus.onclick = () => {
      if (busy || !preview) return;
      video.pause();
      sample(Math.min(preview.count - 1, Math.max(0, Math.round(video.currentTime * preview.fps))));
    };
    reset.onclick = () => sample();
    selector.onchange = () => { compare.checked = false; sample(); };
    compare.onchange = () => sample(request?.center_frame);
    fix.oninput = () => { autoFilled = false; controls(); };
    copy.onclick = async () => {
      const value = fix.value.trim();
      try {
        await navigator.clipboard.writeText(value);
        if (valid() && value === fix.value.trim()) message("建议已复制。");
      } catch {
        if (!valid()) return;
        fix.select();
        message("请复制已选中的文字。");
      }
    };
    apply.onclick = () => {
      const value = fix.value.trim();
      if (busy || !preview || !value || !canApply()) return;
      if (studioActions.invalid(value) || Array.from(value).length > 180) {
        message("请使用 180 字以内的单行建议，去掉台词标签和素材编号。");
        return;
      }
      if (selected) {
        if (!selected.apply(value)) return;
        dialog.close();
      } else if (job.segmented) {
        if (job.segments[index()].action_note && !confirm("将用这条建议替换重拍草稿中的本段要求。原片保留，继续吗？")) return;
        dialog.close();
        studioReview.open(job, index(), value);
      } else {
        if ($("actionNotes").value.trim() && !confirm("替换创作台现有的全片动作要求吗？其他内容保留。")) return;
        dialog.close();
        studioUI.pane("composer");
        $("actionOptions").open = true;
        $("actionNotes").value = value;
        $("actionNotes").dispatchEvent(new Event("input", {bubbles:true}));
        $("actionNotes").focus();
      }
    };
    function confirmClose() {
      return !remote || confirm("看图请求可能已发出并计费，关闭后将不再显示结果。仍要关闭吗？");
    }
    dialog.oncancel = event => { if (!confirmClose()) event.preventDefault(); };
    field("Close").onclick = () => { if (confirmClose()) dialog.close(); };
    dialog.onclose = () => {
      controller.abort();
      video.pause();
      video.removeAttribute("src");
      video.load();
      frames.replaceChildren();
      result.replaceChildren();
      gallery.replaceChildren();
      compare.checked = false;
      text.textContent = fix.value = status.textContent = "";
      preview = null;
      drafts.clear();
    };
    dialog.showModal();
    body.scrollTop = 0;
    void sample();
  }
  return {open, addButton};
})();
