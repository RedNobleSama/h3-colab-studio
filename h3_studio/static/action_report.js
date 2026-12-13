/* Read-only. The report uses stored observations and local video, never an AI request. */
globalThis.studioActionReport = (() => {
  const field = key => $("checkReport" + key);
  const labels = {mismatch:"动作冲突", uncertain:"证据不足", no_conflict:"抽帧未见冲突"};
  function element(tag, text, className) {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function times(container, report, videos, onSeek) {
    if (!report?.times?.length) return;
    const row = element("div", "", "check-times");
    for (const time of report.times) {
      if (!Number.isFinite(time) || time < 0) continue;
      const button = element("button", time.toFixed(2) + " 秒");
      button.title = videos.length > 1 ? "两版一起定位" : "定位到参考画面";
      button.onclick = () => {
        onSeek?.(time);
        for (const video of videos) {
          video.pause();
          // Timestamps in records are rounded to milliseconds. Seek into the frame at 24 fps.
          const target = time + 0.5 / 24;
          video.currentTime = Number.isFinite(video.duration) ? Math.max(0, Math.min(video.duration - .001, target)) : target;
        }
        for (const other of container.closest("dialog").querySelectorAll(".check-times button")) {
          other.setAttribute("aria-pressed", String(other.textContent === button.textContent));
        }
      };
      row.appendChild(button);
    }
    container.appendChild(row);
  }

  function bind(job, card) {
    if (!["done","review","cancelled","error"].includes(job.status) || !job.segments?.length) return;
    const badge = card.querySelector("[data-check-summary]");
    const button = element("button", badge.textContent + " · 查看报告", "badge check-report-link");
    button.onclick = () => studioHistory.open(job, button, open);
    badge.replaceWith(button);
  }

  function title(take) {
    if (take.action_report?.local) return "抽样未变化";
    return labels[take.action_report?.verdict] || (take.file ? "无检查结论" : "尚无画面");
  }
  function open(job) {
    const dialog = field("Dialog");
    if (dialog.open) return;
    const plan = job.action_review, list = field("Shots"), players = field("Players");
    const version = field("Version"), review = field("Review");
    const selected = i => !job.repair_existing || job.repair_existing.includes(i);
    const attempts = i => plan.retakes[i] || 0;
    const parts = job.segments;
    const firstIssue = parts.findIndex((p,i) => selected(i) &&
      (attempts(i) > 0 || ["mismatch","uncertain"].includes(p.action_report?.verdict)));
    let index = job.status === "review" ? job.segment_index :
      firstIssue >= 0 ? firstIssue : job.repair_existing?.[0] ?? 0;
    field("Summary").textContent = studioAutoActions.summary(plan) + (job.reused_output ? " · 沿用原成片" : "");
    field("Focus").textContent = [plan.focus && "核对重点 · " + plan.focus, directorName(plan.target)].filter(Boolean).join("　");
    function clear() {
      for (const video of players.querySelectorAll("video")) {
        video.pause();
        video.removeAttribute("src");
        video.load();
      }
      players.replaceChildren();
    }
    function draw() {
      clear();
      const part = parts[index];
      const current = part.file ? part : null;
      const other = part.versions?.[Number(version.value)];
      const entries = [];
      if (other) entries.push([other, version.selectedOptions[0].textContent]);
      if (current) entries.push([current, job.status === "done" ? "成片采用版" : "当前版本"]);
      players.dataset.compare = String(entries.length === 2);
      const videos = entries.map(() => document.createElement("video"));
      const restores = [];
      function freeze(time) {
        for (const video of videos) {
          video.controls = false;
          video.title = "点击画面恢复播放控件";
        }
        for (const button of restores) {
          button.hidden = false;
          button.textContent = "定格 " + time.toFixed(2) + " 秒 · 返回播放";
        }
      }
      function restore() {
        for (const video of videos) {
          video.controls = true;
          video.removeAttribute("title");
        }
        for (const button of restores) button.hidden = true;
        for (const button of players.querySelectorAll(".check-times button")) button.removeAttribute("aria-pressed");
      }
      const start = job.shot_states?.[index], end = job.shot_states?.[index + 1];
      const cast = job.shot_cast?.[index];
      field("Text").textContent = [cast && studioPerformance.describe(cast), job.action_notes, job.continuity_notes, start && "起点 · " + start, end && "终点 · " + end,
        ...entries.map(([take,label]) => [label, take.action_note, take.prompt, take.action_cue].filter(Boolean).join("\n"))]
        .filter(Boolean).join("\n\n");
      if (!entries.length) {
        players.textContent = "这段仍未生成或下载完成。";
        return;
      }
      entries.forEach(([take,label],i) => {
        const box = document.createElement("section"), video = videos[i], report = take.action_report;
        const heading = element("div", "", "check-heading");
        const link = element("a","下载此版","btn-link");
        const resume = element("button","","btn-link");
        resume.hidden = true;
        resume.onclick = restore;
        restores.push(resume);
        video.onclick = () => { if (!video.controls) restore(); };
        link.href = "/media/outputs/" + encodeURIComponent(take.file);
        link.download = take.file;
        heading.append(element("strong",label),resume,link);
        video.controls = video.playsInline = true;
        video.preload = "metadata";
        video.setAttribute("aria-label",label + "视频");
        video.onerror = () => {
          if (video.isConnected && video.hasAttribute("src")) video.replaceWith(element("p","本版文件缺失或浏览器无法播放。"));
        };
        video.src = link.href;
        const result = element("strong",title(take),"check-result");
        result.dataset.verdict = report?.verdict || "";
        box.append(heading,video,result);
        if (report) {
          box.appendChild(element("div", [studioAutoActions.findings(report),report.evidence,report.caution].filter(Boolean).join(" ")));
          times(box, report, videos, freeze);
        }
        if (take.action_fix) box.appendChild(element("p","已补充 · " + take.action_fix,"check-fix"));
        if (report?.fix && !entries.some(([item]) => item.action_fix === report.fix)) {
          box.appendChild(element("p","建议 · " + report.fix,"check-fix"));
        }
        players.appendChild(box);
      });
    }
    function pick(next) {
      index = next;
      const shot = parts[index], previous = shot.versions || [];
      version.replaceChildren();
      previous.forEach((take,i) => {
        const label = job.original_take_files?.[index] === take.file ? "原成片版本" :
          i === 0 && !take.action_fix ? "初版" : "旧版 " + (i+1);
        const option = element("option", label);
        option.value = String(i);
        if (shot.action_fix && take.action_report?.fix === shot.action_fix) option.selected = true;
        version.appendChild(option);
      });
      field("VersionBox").hidden = previous.length < 2;
      const count = plan.checks[index];
      const scope = !selected(index) ? "本次未选，已有结论来自之前的检查。" :
        count ? "本段检查 " + count + " 次。" : "本次未向模型发送本段画面。";
      field("Note").textContent = scope + "时间从本段开头算。" +
        (previous.length && shot.file ? "点击时间可同时定位两版。" : "点击时间可定位参考画面。");
      for (const [i,child] of [...list.children].entries()) child.setAttribute("aria-pressed", String(i === index));
      review.hidden = !(job.status === "review" && job.segment_index === index);
      field("Plan").open = false;
      draw();
    }
    list.replaceChildren();
    parts.forEach((part,i) => {
      const state = selected(i) ? title(part) : "本次未选";
      const button = element("button", "第 " + (i+1) + " 段 · " + state + (attempts(i) ? " · 重拍 " + attempts(i) + " 次" : ""));
      button.onclick = () => pick(i);
      list.appendChild(button);
    });
    version.onchange = draw;
    review.onclick = () => { dialog.close(); studioReview.open(job); };
    field("Close").onclick = field("Done").onclick = () => dialog.close();
    dialog.onclose = clear;
    pick(index);
    dialog.showModal();
    dialog.querySelector(".modal-body").scrollTop = 0;
  }

  return {bind, times, open};
})();
