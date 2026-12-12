/* Generate angle candidates without replacing the user's cast or SD editor draft. */
globalThis.studioPortraits = (() => {
  const views = ["left", "right", "three_quarter", "full"];
  let portrait;
  function checkpoints() {
    const engine = $("viewEngine").value;
    const other = IMAGE_ENGINES[engine === "sdxl" ? "sd15" : "sdxl"].checkpoint;
    const recipe = portrait.sd_recipe;
    const preferred = recipe?.engine === engine ? recipe.checkpoint : "";
    const choices = state.colabInfo?.capabilities?.sd_checkpoints || [];
    const select = $("viewCheckpoint");
    select.replaceChildren();
    for (const name of new Set([IMAGE_ENGINES[engine].checkpoint, ...choices])) {
      if (name.split("/").pop() !== other) select.add(new Option(name, name));
    }
    if (preferred) globalThis.studioCast.modelOption(select, preferred);
  }

  function open() {
    portrait = state.assets.find(a => a.id === state.characterId);
    if (!portrait) return toast("请先选择人物主图。", "err");
    $("viewForm").reset();
    $("viewPerson").textContent = portrait.character_profile?.name || portrait.name;
    $("viewPhoto").src = $("characterThumb").src;
    const recipe = portrait.sd_recipe;
    $("viewPrompt").value = (recipe?.final_prompt || portrait.character_profile?.description || "").slice(0, 1000);
    const caps = state.colabInfo?.capabilities;
    $("viewEngine").value = recipe?.engine || (caps?.sdxl === false && caps?.sd15 ? "sd15" : "sdxl");
    const button = $("writeAppearance"), input = $("viewPrompt"), status = $("viewStatus");
    const assetId = portrait.id;
    const active = () => $("viewDialog").open && button.onclick === write && !$("viewSubmit").disabled &&
      state.assets.some(a => a.id === assetId && a.kind === "image");
    function write() {
      if (!active()) return;
      if (!globalThis.studioWriter?.request) {
        status.textContent = "AI 填写功能未加载，请刷新页面或手动编辑。";
        return;
      }
      status.textContent = "";
      return globalThis.studioWriter.request({
        button, disclosure: "人物主图和当前外观提示词",
        read: () => active() ? {kind: "appearance", asset_id: assetId, text: input.value} : null,
        apply: ({prompt}) => { input.value = prompt; },
        error: message => { if (active()) status.textContent = message; },
      });
    }
    button.onclick = write;
    status.textContent = "";
    checkpoints();
    $("viewDialog").showModal();
  }

  async function submit(event) {
    event.preventDefault();
    const btn = $("viewSubmit"), status = $("viewStatus");
    if (btn.disabled) return;
    const selected = views.filter(k => $("view-" + k).checked);
    const url = $("colabUrlInput").value.trim();
    if (!url || $("workerToken").value) {
      status.textContent = "请先填写 Colab 地址并完成连接检测。";
      return;
    }
    if (!selected.length) {
      status.textContent = "请至少选择一个角度。";
      return;
    }
    const payload = {
      character_id: portrait.id, colab_url: url, engine: $("viewEngine").value, views: selected,
      prompt: $("viewPrompt").value.trim(), checkpoint: $("viewCheckpoint").value, denoise: Number($("viewDenoise").value),
      ...(state.projectId ? {project_id: state.projectId} : {}),
    };
    if (!confirm(`将人物主图和提示词发送到 ${url}，分别使用 GPU 生成 ${selected.length} 张角度图。确认提交吗？`)) return;
    btn.disabled = $("viewClose").disabled = true;
    status.textContent = "正在上传并提交…";
    try {
      const data = await api("/api/training/views", {method: "POST", body: JSON.stringify(payload)});
      $("viewDialog").close();
      await loadJobs();
      showBatch(data.job);
      toast(data.batch_error || "挑选符合人物外观的角度图加入素材库，回到人物卡即可训练。", data.batch_error ? "err" : "ok");
    } catch (e) {
      status.textContent = e.message + " 请核对任务后再试。";
      await loadJobs();
    } finally {
      btn.disabled = $("viewClose").disabled = false;
    }
  }

  function init() {
    $("poseVariants").onclick = open;
    $("viewClose").onclick = () => $("viewDialog").close();
    $("viewEngine").onchange = checkpoints;
    $("viewDialog").oncancel = e => { if ($("viewSubmit").disabled) e.preventDefault(); };
    $("viewForm").onsubmit = submit;
  }
  return {init};
})();
