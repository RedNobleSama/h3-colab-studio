/* Automatic vision and extra GPU passes are opt-in per submission, never part of a creative draft. */
globalThis.studioAutoActions = (() => {
  const mode = () => $("autoActionMode").value;
  function limit(payload) {
    if (payload.trial_for || payload.mode === "image" || payload.action_logic === false ||
        !studioActions.enabled() || mode() === "off") return null;
    if (!["0", "1", "2"].includes(mode())) throw new Error("请重新选择自动检查方式。");
    return Number(mode());
  }
  function budget(shots, retries) {
    return "AI 动作检查最多 " + shots * (1 + retries) + " 次，" + (retries
      ? "每段最多重拍 " + retries + " 次，共最多新增 " + shots * retries + " 次 GPU 生成"
      : "不自动重拍");
  }
  function refresh(seconds) {
    const retries = limit(state);
    const box = $("autoActionBox");
    box.dataset.active = String(retries !== null);
    const duration = seconds ?? clampSeconds($("secondsNumberInput").value || $("secondsInput").value);
    $("autoActionHint").textContent = retries === null
      ? "可让看图模型核对接触和落点。提交前会确认用量，可能计费。"
      : budget(state.segmented ? segmentCount(duration) : 1, retries) +
        "。每次发送本段最多 10 帧和拍摄要求，证据不足时暂停。" +
        (!state.segmented && retries ? "未分段时重拍全部新增画面。" : "");
    if (studioActions.enabled()) {
      $("actionSummary").textContent = retries === null
        ? ($("actionNotes").value.trim() ? "自动 · 已填全片要求" : "自动 · 本机处理") +
          " · 可选 AI 重拍"
        : retries ? "AI 检查 · 每段最多重拍 " + retries + " 次" : "AI 检查 · 有问题暂停";
    }
    return retries;
  }
  function service() {
    const {title, params} = studioWriter.destination({kind:"director"});
    const {expected_provider: provider, expected_model: model, expected_url: url} = params;
    if (!model?.trim()) throw new Error("请在设置里填写看图模型名。");
    const target = {provider, model, ...(provider === "openai" ? {base_url:url} : {})};
    return {title, target};
  }
  function approve(payload, existing) {
    const retries = existing ? existing.limit : limit(payload);
    if (retries === null) return true;
    const shots = existing ? payload.selection.length : payload.segmented ? segmentCount(payload.seconds) : payload.prompts?.length || 1;
    const {title, target} = service();
    const explanation = retries
      ? "至少两帧显示明确冲突时，AI 会补充本段画面提示，自动重拍这一段并复查。原版保留。"
      : "发现冲突后暂停，由你选择是否重拍。";
    const notice = (existing ? existing.range : "确认对这 " + shots + (payload.prompts ? " 条独立视频" : " 段") + "自动检查动作？") + "\n\n" +
      "每次将本段最多 10 帧、采样时间、本段提示词、动作、起止状态和连续性要求发送给\n" + title +
      "\n不向看图服务发送完整视频、延伸原片或音频。" + (payload.focus ? "会发送你填写的核对重点。" : "") +
      "\n\n" + explanation +
      (existing ? existing.disclosure : !payload.segmented && retries ? "每条视频都按一个镜头重拍全部新增画面。" : "") +
      "证据不足或检查失败也会暂停。抽帧可能漏判或误判。\n\n" +
      budget(shots, retries) + "，可能计费。手动重拍另计。";
    if (!confirm(notice)) return false;
    payload.action_review_consent = {approved:true, target, shots, limit:retries};
    return true;
  }
  function reminder(job) {
    const plan = job.action_review;
    if (!plan || plan.disabled || job.pause_after_retake || job.stop_after_segment) return "";
    return "\n将继续按原设置向 " + directorName(plan.target) + " 发送抽帧和本段要求，" +
      (plan.limit ? "每段最多自动重拍 " + plan.limit + " 次" : "仅检查") + "，可能收费。";
  }
  function summary(plan) {
    if (!plan) return "";
    const sum = list => list.reduce((a,b) => a + b, 0);
    const corrections = sum(plan.retakes);
    return "AI 动作检查 " + sum(plan.checks) + " 次" + (corrections ? " · 自动重拍 " + corrections + " 次" : "") +
      (plan.disabled ? " · 已停用" : "");
  }
  function details(take, showTimes = true) {
    const report = take.action_report;
    const label = {mismatch:"动作冲突", uncertain:"证据不足", no_conflict:"未见明显冲突"};
    const moments = report?.times?.map(t => t.toFixed(2) + " 秒").join("、");
    return [take.action_fix && "本版自动补充 · " + take.action_fix,
      report && (report.local ? "本机画面对比" : "AI 抽帧检查") + " · " + label[report.verdict] + "　" + report.evidence,
      report?.caution,
      showTimes && moments && "参考时间 · " + moments, report?.fix && "建议 · " + report.fix].filter(Boolean).join("\n");
  }
  function init() {
    $("autoActionMode").onchange = () => { refresh(); studioUI.refresh(); };
    refresh();
  }
  return {mode, limit, budget, service, approve, refresh, init, reminder, summary, details};
})();
