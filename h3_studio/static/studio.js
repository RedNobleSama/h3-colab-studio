/* View helpers for the same draft on desktop and compact displays. */
globalThis.studioUI = (() => {
  const example = [
    "清晨的咖啡馆，穿绿色围裙的短发店员推开玻璃门，走到吧台，拿起一只白瓷杯。镜头从身后跟随。",
    "店员把白瓷杯放在咖啡机下，按下开关。镜头靠近杯口，浓缩咖啡缓缓流入杯中。",
    "咖啡停止流出，店员拿起白瓷杯，走到窗边，把咖啡放在客人面前，微笑着说「早上好」。镜头停在升起的热气上。",
  ];
  const notes = {
    ref: "点「多人选角」选 1–3 位人物，也可以直接添加场景、动作或声音参考。",
    frames: "选一张开场图或结束图，也可以两张都选。用文字描述中间的变化。",
    text: "只写描述就能生成。点素材会自动切到「参考视频」，保留这段文字。",
    image: "直接描述想画的内容，或先选底图再写修改要求。成品可用作视频人物。",
  };
  function pane(name) {
    $("studioGrid").dataset.pane = name;
    document.querySelectorAll(".compact-nav button").forEach(button => {
      const active = button.dataset.pane === name;
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", active);
    });
  }

  function project() {
    $("currentProjectName").textContent = $("projectName").value.trim() || "我的项目";
  }

  function connect(message) {
    if (!$("workerDialog").open) $("workerDialog").showModal();
    if (message) toast(message, "err");
  }

  let checkError = "", interruptedUrl = "";
  function connection(info, error = checkError) {
    checkError = error;
    const address = $("colabUrlInput").value.trim().replace(/\/+$/, "");
    const url = info?.url || (address.includes("://") ? address : "https://" + address);
    const alerts = globalThis.studioHistory?.info()?.sync_alerts;
    const alert = alerts?.[url];
    if (interruptedUrl !== url) interruptedUrl = "";
    if (alerts && !state.jobsOffline) {
      const recovered = interruptedUrl && !alert;
      interruptedUrl = alert ? url : "";
      // A failed startup check may still be on screen after automatic recovery.
      // Only recheck the saved URL, never an unsaved address or new token.
      if (recovered && (error || info?.queue_error) && url === state.config?.colab_url && !$("workerToken").value) {
        void checkColab(false);
      }
    }
    const delayed = alert === "delayed";
    let label = info ? "Colab 已连接" : error ? "重新连接" : "连接 Colab";
    let note = "";
    if (state.jobsOffline) {
      label = "工作台未响应";
      note = "浏览器无法连接本地工作台，任务列表可能已过期。请检查工作台进程和本地网络。";
    } else if (state.colabProbe) {
      label = state.colabProbe.kind === "diagnose" ? "诊断中" : "检测中";
    } else if (info?.queue_error) {
      label = "队列异常";
      note = "设备和节点可用。" + info.queue_error;
    } else if (alert) {
      label = delayed ? "进度延迟" : "同步中断";
      note = delayed ? "暂时无法更新任务进度，正在自动重试。"
        : "当前地址有任务未能同步。请查看任务卡上的原因，先查找原任务，避免重复生成。";
    }
    const dot = $("connDot");
    dot.className = "status-dot" + (error ? " err" : note ? " warn" : info ? " ok" : "");
    dot.title = label;
    $("workerOpen").classList.toggle("sync-warning", !!note || !!error);
    $("workerOpen").title = note || error || info?.gpu || "设置算力地址和口令";
    $("workerLabel").textContent = label;
    $("workerDone").classList.toggle("hidden", !info || !!state.colabProbe);
    $("workerSync").hidden = !note;
    if ($("workerSync").textContent !== note) $("workerSync").textContent = note;
    $("workerRecovery").hidden = !!state.jobsOffline || !(error || info?.queue_error || alert === "interrupted");
  }

  function promptSource() {
    const source = activePrompt();
    const label = source === "storyboard" ? "分镜" : source === "promptInput" ? "主描述"
      : state.segmented ? "共用提示词" : "最终提示词";
    const button = $("promptSource");
    button.textContent = source === "promptInput" && !$("promptInput").value.trim() ? "填写主描述" : "使用" + label + " · 编辑";
    button.title = source === "finalPromptInput" ? "清空" + label + "后改用主描述" : "前往编辑" + label;
  }

  function storyHint() {
    promptSource();
    const hint = $("beatHint");
    hint.classList.toggle("hidden", !state.segmented);
    if (!state.segmented) return;
    const count = segmentCount(clampSeconds($("secondsNumberInput").value || $("secondsInput").value));
    const segments = state.storyboard?.segments;
    const shared = activePrompt() === "finalPromptInput";
    const beats = segments ? segments.map(s => s.prompt.trim()) : shared ? [] : storyBeats($("promptInput").value, count);
    const duplicate = globalThis.studioContinuity
      ? studioContinuity.risks(beats, state.storyboard?.intentional_repeats).some(item => item && !item.intentional)
      : beats.some((s, i) => s && s === beats[i - 1]);
    const missing = beats.filter(Boolean).length < count;
    hint.classList.toggle("caution", duplicate || (missing && !!segments));
    hint.textContent = duplicate ? "多段动作可能重复。建议接着前一段推进，或在分镜中标记有意重复。"
      : segments ? (missing ? "还有空白分镜，请在下方补充每段动作。" : "将使用下方分镜，可逐段修改。")
      : !missing ? `将按行分成 ${count} 段。点「手动分镜」预览和修改。`
      : `当前各段共用描述，动作可能重复。${shared ? "点「手动分镜」分别写动作。" : `建议分 ${count} 行写清动作进展，或用 AI 分镜。`}`;
  }

  function refresh(seconds = clampSeconds($("secondsNumberInput").value || $("secondsInput").value)) {
    const mode = state.mode;
    const img = mode === "image";
    const unboundMention = !img && (mode === "text" || (!usingCharacter() && !state.tray.length))
      && $("promptInput").value.match(/[@＠](?!\s*(?:图片|圖片|视频|視頻|影片|音频|音頻|音訊|Picture|Image|Video|Audio)\s*\d)([\u4e00-\u9fa5A-Za-z_][\u4e00-\u9fa5A-Za-z0-9_-]{0,15})/);
    const frameCropWarn = (() => {
      if (mode !== "frames") return "";
      const aspectVal = $("aspectInput")?.value || "";
      const ratios = { "16:9": 16 / 9, "9:16": 9 / 16, "1:1": 1, "4:3": 4 / 3, "3:4": 3 / 4, "21:9": 21 / 9 };
      const targetRatio = ratios[aspectVal];
      if (!targetRatio) return "";
      const frames = [state.firstId, state.lastId]
        .filter(Boolean)
        .map(id => (state.assets || []).find(a => a.id === id))
        .filter(a => a?.width && a?.height);
      const bad = frames.find(a => Math.max((a.width / a.height) / targetRatio, targetRatio / (a.width / a.height)) > 1.2);
      return bad ? `首/尾帧原图（${bad.width}×${bad.height}）与当前画幅（${aspectVal}）比例不符，生成时会居中裁切，建议画幅选「跟随参考/首帧」。` : "";
    })();
    $("modeNote").textContent = unboundMention
      ? `检测到 @${unboundMention[1]}，但当前未绑定人物参考图（纯文字模式），长视频可能出现人物漂移。建议先选素材或点「用 SD 生成人物图」。`
      : frameCropWarn || (usingCharacter() ? (castIds().length > 1
        ? "点击各人的 @图片 编号写动作和对白。点「多人选角」可改主次、造型和性格。"
        : "已选主角。点「多人选角」加人，或直接写动作和对白。") : notes[mode]);
    $("useExample").textContent = usingCharacter() && castIds().length > 1
      ? (castIds().length === 2 ? "填入双人示例" : "填入三人示例") : "填入示例";
    $("promptTitle").textContent = img ? "描述图片" : state.segmented ? "写下故事" : "描述画面";
    $("trayTitle").textContent = img ? (usingSD() ? "底图（可选，限 1 张）" : "参考图（可选）") : usingCharacter() || state.tray.length ? "已选素材" : "添加参考素材";
    $("btnClearTray").classList.toggle("hidden", !usingCharacter() && !state.tray.length);
    $("checkRefs").classList.toggle("hidden", mode !== "ref" || (!usingCharacter() && !state.tray.length));
    $("checkBatchRefs").classList.toggle("hidden", mode !== "ref" || (!usingCharacter() && !state.tray.length));
    $("pickHint").classList.toggle("hidden", !state.frameTarget);
    $("pickHint").textContent = state.frameTarget === "lastId" ? "选一张图作为尾帧" : "选一张图作为首帧";
    $("firstSlot").classList.toggle("picking", state.frameTarget === "firstId");
    $("lastSlot").classList.toggle("picking", state.frameTarget === "lastId");
    const aspect = $(img ? "imgAspectInput" : "aspectInput").value;
    const format = aspect === "auto" ? "自动画幅" : aspect;
    const count = segmentCount(seconds);
    const review = $("reviewInput").checked ? "逐段审核" : $("reviewStrictInput").checked ? "异常或检测未完成时暂停" :
      $("reviewWarningInput").checked ? "异常时暂停" : "";
    const shot = $("longTakeInput").checked && "长镜头";
    const director = $("autoDirectInput").checked && "AI 导演";
    const options = state.segmented ? [review, shot, director] : [];
    const retries = globalThis.studioAutoActions?.refresh(seconds) ?? null;
    if (retries !== null) options.push(retries ? "AI 自动重拍" : "AI 检查动作");
    $("submitSummary").textContent = img
      ? [IMAGE_ENGINES[imageEngine()].label, format, usingSD() ?
        ($("sdCountInput").value === "compare" ? "同种子对照 2 张" : `${$("sdCountInput").value || 1} 张`) : $("imgSizeInput").value].join(" · ")
      : [`${seconds} 秒`, format, $("resInput").value, ...options].filter(Boolean).join(" · ");
    if (state.segmented) {
      $("reviewHint").textContent = $("reviewInput").checked ? "每段完成后暂停，可核对画面、重拍或确认继续。"
        : $("reviewStrictInput").checked ? "发现疑似异常或抽样检测未完成时暂停，等你核对后再继续。"
        : $("reviewWarningInput").checked ? "本地检测到疑似卡帧、循环、跨段重复" + (shot ? "或跳切" : "") + "时暂停，等你核对后再继续。"
        : "各段自动接续。本机检测到异常时只提醒，不会自动重拍。";
      if (retries !== null) {
        $("reviewHint").textContent += retries
          ? " AI 动作检查会先尝试修正明确冲突，无法确认时暂停。" : " AI 发现动作冲突或证据不足时暂停。";
      }
      if (director && !$("reviewInput").checked) {
        $("reviewHint").textContent += " AI 导演调用失败" +
          (globalThis.studioActions?.enabled() ? "或发现影响下一段的明显动作冲突" : "") + "时会暂停。";
      }
      $("directorCalls").textContent = `最多额外调用 ${count - 1} 次 AI`;
      $("continuitySummary").textContent = [
        shot, $("continuityNotes").value.trim() && "已填要求", director
      ].filter(Boolean).join(" · ");
    }
    document.querySelectorAll("[data-duration]").forEach(button => {
      const active = +button.dataset.duration === seconds;
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", active);
    });
    document.querySelectorAll("#modeTabs .tab").forEach(tab => tab.setAttribute("aria-pressed", tab.dataset.mode === mode));
    $("segmentExplain").textContent = !state.segmented ? "关闭后将一次生成整段，容易重复。"
      : mode === "frames" && state.lastId ? "每段延续上一段，最后一段向尾帧画面靠近。"
      : "每段延续上一段的结尾，完成后自动拼接。";
    const timeline = $("timeline");
    timeline.classList.toggle("hidden", !state.segmented);
    if (state.segmented && timeline.dataset.seconds !== String(seconds)) {
      timeline.dataset.seconds = String(seconds);
      const frames = Math.round(seconds * 24);
      let start = 0;
      timeline.innerHTML = Array.from({length: count}, (_, i) => {
        const end = start + Math.floor(frames / count) + (i < frames % count ? 1 : 0);
        const range = `${+(start / 24).toFixed(2)}–${+(end / 24).toFixed(2)} 秒`;
        start = end;
        return `<span title="第 ${i+1} 段 · ${range}">${count <= 4 ? range : i + 1}</span>`;
      }).join("");
    }
  }

  function examplePrompt() {
    if (state.mode === "image") return usingSD()
      ? "portrait of an adult barista, short black hair, green apron, soft window light, neutral background"
      : "一位短发咖啡师，穿绿色围裙，面对镜头微笑。简洁背景，柔和的自然光，半身人像。";
    if (!state.segmented) return state.mode === "ref"
      ? "主角走到窗边，拿起白瓷杯，望向街道。镜头缓缓推近，阳光落在侧脸上。" : example[0];
    const count = segmentCount(clampSeconds($("secondsNumberInput").value || $("secondsInput").value));
    if (count === 3) return example.join("\n");
    const actions = [
      "清晨的咖啡馆，穿绿色围裙的短发店员推开玻璃门，风铃轻响。",
      "镜头跟随店员走到吧台，她拉开窗帘，让阳光照进屋里。",
      "店员看向窗边的客人，听到点单后微笑点头。",
      "店员转身取出咖啡豆，倒入磨豆机。",
      "磨好的咖啡粉落进手柄，店员用压粉器轻轻压实。",
      "她把手柄旋入咖啡机，镜头随手腕的转动向上抬。",
      "她拿起白瓷杯，放在咖啡机出液口下方，按下开关。",
      "镜头移近，深褐色的咖啡流入杯中，金色油脂浮上表面。",
      "咖啡停止流出。她把杯子放到托盘上，添上一块饼干。",
      "她端着托盘穿过咖啡馆，镜头退到窗边，客人抬起头。",
      "她把咖啡放在客人面前，微笑着说「早上好」。镜头停在升起的热气上。",
    ];
    return storyBeats(actions.join("\n"), count).map(beat => beat.replaceAll("\n", "")).join("\n");
  }

  function fillExample(long) {
    const img = state.mode === "image";
    const switching = long && img;
    const previous = switching ? mediaDrafts.get("video")?.prompt : $("promptInput").value;
    const final = switching ? promptDrafts.get("video")?.text : $("finalPromptInput").value;
    const board = (long || !img) && state.storyboard;
    const cast = !!globalThis.studioPerformance && usingCharacter() && castIds().length > 1;
    const single = (long || !img) && globalThis.studioPerformance?.snapshot().singleCasting;
    if ($("btnRewrite").disabled) return toast("请等本次 AI 请求结束再试。");
    if ((previous || final || board || single) && !confirm("示例会替换当前描述、最终提示词、相关分镜和对应的出场台词。确定继续吗？")) return;
    if (long) {
      setMode(cast ? "ref" : "text");
      $("engineInput").value = "enhanced";
      state.segmentPreference = true;
      syncSecondsUI(30);
      updateEngineUI();
    }
    if (single) studioPerformance.restore();
    if (board) setStoryboard(null);
    $("btnClearFinalPrompt").click();
    const seconds = clampSeconds($("secondsNumberInput").value || $("secondsInput").value);
    const exampleRows = cast && studioPerformance.example(state.segmented ? segmentCount(seconds) : 1, seconds, castIds().length);
    $("promptInput").value = exampleRows ? exampleRows.map(item => item.prompt).join("\n") : examplePrompt();
    syncPromptReferences(true);
    if (long || (cast && state.segmented)) createManualStoryboard();
    if (cast) {
      studioPerformance.loadExample(exampleRows);
      $("rewriteStatus").textContent = "已在本机填入示例。可在人物行直接调整动作、说话顺序和台词。";
      $(state.segmented ? "shotCastTools" : "singleCasting").scrollIntoView({block:"nearest"});
    } else if (!long) {
      updateStoryboardWarning();
      $("promptInput").focus();
    }
  }

  function pick(target) {
    state.frameTarget = target;
    if (target) {
      document.querySelector('#assetFilters [data-kind="image"]').click();
      renderFrames();
    }
    pane("library");
    $("dropZone").focus();
    if (!state.assets.some(asset => !target || asset.kind === "image")) $("assetFileInput").click();
    else if (!target) {
      document.querySelector('#assetFilters [data-kind="all"]').click();
      toast("在素材库点击图片、视频或音频即可选用。");
    }
  }

  function settings() {
    const compatible = $("setProvider").value === "openai";
    const visual = $("setVisionProvider").value || "same";
    $("geminiOptions").classList.toggle("hidden", compatible && visual !== "gemini");
    $("openaiOptions").classList.toggle("hidden", !compatible && visual !== "openai");
    $("visionModelRow").classList.toggle("hidden", visual === "same");
    const provider = visual === "same" ? $("setProvider").value : visual;
    const model = (visual !== "same" && $("setVisionModel").value.trim()) ||
      $(provider === "gemini" ? "setGeminiModel" : "setOpenaiModel").value.trim();
    $("visionTarget").textContent = "看图将使用 " +
      (provider === "gemini" ? "Google Gemini" : $("setOpenaiBase").value.trim()) + " · " + (model || "未选模型");
    $("visionTestMsg").textContent = "";
  }

  function init() {
    $("promptSource").onclick = () => {
      const source = activePrompt();
      if (source === "finalPromptInput") $("finalPromptDetails").open = true;
      const target = source === "storyboard" ? $("storyboardList").children[0]?.querySelector("textarea") : $(source);
      target?.focus();
      target?.scrollIntoView?.({block: "center"});
    };
    for (const id of ["project", "guide"]) $(id + "Open").onclick = () => $(id + "Dialog").showModal();
    $("projectName").oninput = project;
    $("workerOpen").onclick = () => connect();
    $("dropZone").onclick = () => $("assetFileInput").click();
    $("chooseFirst").onclick = () => pick("firstId");
    $("chooseLast").onclick = () => pick("lastId");
    $("chooseMaterial").onclick = () => pick(null);
    $("exampleStory").onclick = () => fillExample(true);
    $("useExample").onclick = () => fillExample(false);
    document.querySelectorAll("[data-dismiss]").forEach(btn => btn.onclick = () => btn.closest("dialog").close());
    document.querySelectorAll(".compact-nav button").forEach(btn => btn.onclick = () => pane(btn.dataset.pane));
    document.querySelectorAll("[data-duration]").forEach(btn => btn.onclick = () => syncSecondsUI(btn.dataset.duration));
    document.querySelectorAll("[data-route]").forEach(btn => btn.onclick = () => {
      $("guideDialog").close();
      if (btn.dataset.route === "long") return fillExample(true);
      if (btn.dataset.route === "image") $("btnCreateCharacter").click();
      else setMode(btn.dataset.route);
      $("editorBody").scrollTop = 0;
    });
    for (const id of ["aspectInput", "resInput", "imgAspectInput", "imgSizeInput"]) {
      $(id).addEventListener("change", () => refresh());
    }
    $("setProvider").onchange = settings;
    $("setVisionProvider").onchange = () => { $("setVisionModel").value = ""; settings(); };
    for (const id of ["setVisionModel", "setOpenaiModel", "setGeminiModel"]) $(id).oninput = settings;
    for (const key of ["Gemini", "Openai"]) {
      $("set" + key + "Key").oninput = () => {
        if (!$("set" + key + "Key").value) return;
        state["clear" + key + "Key"] = false;
        $(key.toLowerCase() + "KeyPill").textContent = "保存后更新";
      };
    }
    $("setOpenaiBase").oninput = () => {
      settings();
      $("setOpenaiKey").value = "";
      $("openaiKeyPill").textContent = "新地址请重新填写 Key";
      $("openaiTestMsg").textContent = "";
    };
    $("useDeepSeek").onclick = () => {
      $("setProvider").value = "openai";
      settings();
      const base = $("setOpenaiBase");
      if (base.value.trim().replace(/\/+$/, "") !== "https://api.deepseek.com") base.oninput();
      base.value = "https://api.deepseek.com";
      $("setOpenaiModel").value = "deepseek-flash";
      settings();
      $("setOpenaiKey").focus();
    };
    pane("composer");
  }
  return {init, refresh, connection, project, settings, pane, connect, storyHint, promptSource};
})();
