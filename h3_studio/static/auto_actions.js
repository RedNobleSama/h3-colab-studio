/* Automatic vision and extra GPU passes are opt-in per submission, never part of a creative draft. */
globalThis.studioAutoActions = (() => {
  const mode = () => $("autoActionMode").value;
  const compare = () => !!$("autoCastCompare").checked;
  function people(source, index) {
    if (!source?.character_id || source.mode !== "ref") return [];
    const shot = source.shot_cast?.[index];
    return [source.character_id, ...(source.co_star_ids || [])].flatMap((id, i) =>
      shot == null || shot.some(p => p.subject === i + 1) ? [{subject:i + 1, id}] : []);
  }
  function pictures(box, portraits) {
    box.replaceChildren(...portraits.map(p => {
      const card = document.createElement("figure"), caption = document.createElement("figcaption");
      const image = document.createElement("img");
      image.src = "data:image/jpeg;base64," + p.jpeg;
      image.alt = "";
      caption.textContent = "人物 " + p.subject;
      card.append(image, caption);
      return card;
    }));
  }
  function findings(report) {
    const types = {appearance:"外观不一致", role_swap:"角色互换", actor_target:"动作人物或对象有误",
      presence:"出场不符", interaction:"动作冲突"};
    if (!report?.compared?.length) return "";
    const actor = report.subjects?.length ? " · 涉及人物 " + report.subjects.join("、") : "";
    return ["已附人物 " + report.compared.join("、") + " 主图", types[report.issue] && types[report.issue] + actor]
      .filter(Boolean).join("　");
  }
  function confirmPortraits(payload, source, indices, title, notice, consent) {
    const rows = indices.map(i => people(source, i));
    const needed = [...new Map(rows.flat().map(p => [p.subject,p])).values()].sort((a,b) => a.subject - b.subject);
    const dialog = $("castConsentDialog"), box = $("castConsentPeople"), list = $("castConsentShots");
    if (dialog.open) return false;
    const ok = $("castConsentOK"), controller = new AbortController();
    ok.disabled = true;
    box.replaceChildren();
    list.textContent = "正在本机读取缩略图…";
    $("castConsentBudget").textContent = "看图服务 · " + title + "\n" + budget(indices.length,consent.limit) + "，可能计费。";
    $("castConsentNotice").textContent = notice;
    return new Promise((resolve, reject) => {
      let approved = false, failure = null;
      $("castConsentBack").onclick = $("castConsentClose").onclick = () => dialog.close();
      dialog.onclose = () => {
        controller.abort();
        ok.onclick = null;
        box.replaceChildren();
        list.replaceChildren();
        $("castConsentNotice").textContent = $("castConsentBudget").textContent = "";
        if (failure) reject(failure);
        else resolve(approved);
      };
      dialog.showModal();
      dialog.querySelector(".modal-body").scrollTop = 0;
      api("/api/action-portraits", {method:"POST", body:JSON.stringify({people:needed}), signal:controller.signal})
        .then(async ({portraits}) => {
          if (controller.signal.aborted || !dialog.open) return;
          if (portraits.length !== needed.length || portraits.some((p,i) =>
            p.subject !== needed[i].subject || p.id !== needed[i].id || !p.jpeg || !/^[0-9a-f]{64}$/.test(p.digest))) {
            throw new Error("无法核对人物主图，请检查素材库。");
          }
          pictures(box, portraits);
          const bindings = rows.map(row => row.map(({subject,id}) =>
            ({subject,id,digest:portraits.find(p => p.subject === subject).digest})));
          list.replaceChildren(...rows.map((row,i) => {
            const line = document.createElement("span");
            line.textContent = "第 " + (indices[i]+1) + (payload.prompts ? " 条" : " 段") +
              (row.length ? " · 附人物 " + row.map(p => p.subject).join("、") + " 主图" : " · 空镜，不附图");
            return line;
          }));
          await Promise.all(Array.from(box.querySelectorAll("img"), image => image.decode()));
          if (controller.signal.aborted || !dialog.open) return;
          ok.disabled = false;
          ok.onclick = () => {
            payload.action_review_consent = {...consent, portraits:bindings};
            approved = true;
            dialog.close();
          };
        }).catch(error => {
          if (!controller.signal.aborted && dialog.open) {
            failure = error;
            dialog.close();
          }
        });
    });
  }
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
    const key = retries !== null && usingCharacter() ? JSON.stringify(castIds()) : "";
    const option = $("autoCastBox");
    if (option.dataset.ids !== key) $("autoCastCompare").checked = false;
    option.dataset.ids = key;
    option.hidden = !key;
    const duration = seconds ?? clampSeconds($("secondsNumberInput").value || $("secondsInput").value);
    $("autoActionHint").textContent = retries === null
      ? "可让看图模型核对人物分工、接触和落点。提交前会确认用量，可能计费。"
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
    delete payload.action_review_consent;
    const retries = existing ? existing.limit : limit(payload);
    if (retries === null) return true;
    const shots = existing ? payload.selection.length : payload.segmented ? segmentCount(payload.seconds) : payload.prompts?.length || 1;
    const {title, target} = service();
    const explanation = retries
      ? "至少两帧显示明确冲突时，AI 会补充本段画面提示，自动重拍这一段并复查。原版保留。"
      : "发现冲突后暂停，由你选择是否重拍。";
    const range = existing ? existing.range : "确认对这 " + shots + (payload.prompts ? " 条独立视频" : " 段") + "自动检查动作？";
    const details = "每次发送本段最多 10 帧、采样时间、本段提示词、动作、起止状态和连续性要求。" +
      (payload.focus ? "会发送你填写的核对重点。" : "") + "不发送完整视频、延伸原片或音频。\n" + explanation +
      (existing ? existing.disclosure : !payload.segmented && retries ? "每条视频都按一个镜头重拍全部新增画面。" : "") +
      "证据不足或检查失败时暂停。抽帧可能漏判或误判。手动重拍另计。";
    const notice = range + "\n\n看图服务 · " + title + "\n" + details + "\n\n" + budget(shots, retries) + "，可能计费。";
    const consent = {approved:true, target, shots, limit:retries};
    const source = existing ? existing.job : payload;
    if (source?.character_id && (existing ? existing.compare : compare())) {
      const indices = existing ? payload.selection.map(s => s.index) : Array.from({length:shots}, (_,i) => i);
      if (indices.some(i => people(source, i).length)) {
        return confirmPortraits(payload, source, indices, title, details, consent);
      }
    }
    if (!confirm(notice)) return false;
    payload.action_review_consent = consent;
    return true;
  }
  function reminder(job) {
    const plan = job.action_review;
    if (!plan || plan.disabled || job.pause_after_retake || job.stop_after_segment) return "";
    return "\n将继续按原设置向 " + directorName(plan.target) + " 发送抽帧和本段要求，" +
      (plan.compare_cast ? "并按原授权附上对应人物主图缩略图，" : "") +
      (plan.limit ? "每段最多自动重拍 " + plan.limit + " 次" : "仅检查") + "，可能收费。";
  }
  function summary(plan) {
    if (!plan) return "";
    const sum = list => list.reduce((a,b) => a + b, 0);
    const corrections = sum(plan.retakes);
    return "AI 动作检查 " + sum(plan.checks) + " 次" + (corrections ? " · 自动重拍 " + corrections + " 次" : "") +
      (plan.compare_cast ? " · 人物对照" : "") + (plan.disabled ? " · 已停用" : "");
  }
  function details(take, showTimes = true) {
    const report = take.action_report;
    const label = {mismatch:"动作冲突", uncertain:"证据不足", no_conflict:"未见明显冲突"};
    const moments = report?.times?.map(t => t.toFixed(2) + " 秒").join("、");
    return [take.action_fix && "本版自动补充 · " + take.action_fix,
      report && (report.local ? "本机画面对比" : "AI 抽帧检查") + " · " + label[report.verdict] + "　" + report.evidence,
      findings(report), report?.caution,
      showTimes && moments && "参考时间 · " + moments, report?.fix && "建议 · " + report.fix].filter(Boolean).join("\n");
  }
  function init() {
    $("autoCastCompare").checked = false;
    $("autoCastCompare").onchange = () => studioUI.refresh();
    $("autoActionMode").onchange = () => { refresh(); studioUI.refresh(); };
    refresh();
  }
  return {mode, compare, pictures, findings, people, limit, budget, service, approve, refresh, init, reminder, summary, details};
})();
