/* Only one page of summaries lives in the card list. Fetch full text for an opened editor. */
globalThis.studioHistory = (() => {
  let page = 1, tag, last, meta, inflight, pending = false, timer, videos, proximity;
  const project = () => state.projectId && $("projectOnly").checked ? state.projectId : "";
  const key = () => new URLSearchParams({page, limit:50, project:project(),
    kind:$("historyKind").value, q:$("historySearch").value.trim()}).toString();
  const info = () => last === key() ? meta : null;

  function merge(previous, response) {
    if (!response.delta) return response.jobs;
    const index = new Map(previous.map(j => [j.id, j]));
    for (const job of response.jobs) index.set(job.id, job);
    const result = response.order.map(id => index.get(id));
    if (result.some(item => !item)) throw new Error("任务列表已变化，正在重新加载。");
    return result;
  }
  function controls() {
    const pages = meta?.pages || 1;
    $("historyPage").textContent = page + " / " + pages;
    $("historyPrev").disabled = page <= 1;
    $("historyNext").disabled = page >= pages;
    $("historyPages").hidden = pages <= 1;
    $("historyReset").hidden = $("historyKind").value === "all" && !$("historySearch").value && page === 1;
  }
  function observeMedia() {
    // Keep off-screen MP4s from opening dozens of simultaneous range requests.
    if (!globalThis.IntersectionObserver) return;
    proximity ??= new IntersectionObserver(entries => {
      for (const {target, isIntersecting} of entries) {
        if (!isIntersecting || !target.isConnected) continue;
        proximity.unobserve(target);
        target.preload = "metadata";
      }
    }, {rootMargin:"240px 0px"});
    proximity.disconnect();
    for (const video of $("jobList").querySelectorAll('video[preload="none"]')) proximity.observe(video);
  }
  async function refresh(poll) {
    const query = key();
    const validator = tag && last === query ? tag : "";
    let reachedStudio = false;
    try {
      const response = await fetch("/api/jobs/page?" + query, {
        cache: "no-store", headers: validator ? {"If-None-Match":validator} : {},
      });
      reachedStudio = true;
      if (query !== key() || (validator && response.status === 304)) return;
      const data = await response.json().catch(() => null);
      if (!response.ok || !data?.ok) throw new Error(data?.error || "任务列表暂时不可用。");
      if (query !== key()) return;
      const rows = merge(state.jobs, data);
      globalThis.studioTraining?.syncCompleted(state.jobs, rows);
      const moved = !meta || query !== last || page !== data.page;
      page = data.page;
      state.jobsOffline = false;
      state.jobs = rows;
      const {jobs, order, ...details} = data;
      meta = details;
      last = key();
      tag = response.headers.get("ETag");
      controls();
      renderJobs();
      if (moved) $("jobList").scrollTop = 0;
      observeMedia();
      globalThis.studioEditing?.refreshRetakes?.();
    } catch (error) {
      if (query !== key()) return;
      tag = null;
      state.jobsOffline = !reachedStudio;
      globalThis.studioUI?.connection(state.colabInfo);
      $("jobsCount").textContent = reachedStudio ? "刷新失败，正在重试" : "工作台未响应，正在重试";
      if (!poll) toast(error.message, "err");
    }
  }
  async function drain(poll) {
    try {
      await refresh(poll);
      while (pending) {
        pending = false;
        await refresh(false);
      }
    } finally { inflight = null; }
  }
  function load(poll = false) {
    if (poll && document.hidden) return;
    if (inflight) {
      if (!poll) pending = true;
      return inflight;
    }
    return inflight = drain(poll);
  }
  function select(n = 1) {
    clearTimeout(timer);
    page = n;
    controls();
    return load();
  }
  function latest() {
    clearTimeout(timer);
    $("historyKind").value = "all";
    $("historySearch").value = "";
    page = 1;
    controls();
  }
  function init() {
    $("historyPrev").onclick = () => select(Math.max(1, page - 1));
    $("historyNext").onclick = () => select(Math.min(meta.pages, page + 1));
    $("historyKind").onchange = () => select();
    $("historyReset").onclick = () => { latest(); select(); };
    $("historySearch").oninput = () => {
      clearTimeout(timer);
      page = 1;
      controls();
      timer = setTimeout(() => select(), 250);
    };
    controls();
  }
  async function details(request) {
    return (await api("/api/jobs/details", {method:"POST", body:JSON.stringify(request)})).jobs;
  }
  async function open(job, button, use) {
    if (!job.summary) return use(job);
    if (button.disabled) return;
    button.disabled = true;
    try {
      const [record] = await details({ids:[job.id]});
      if (!record || record.status !== job.status || record.review_revision !== job.review_revision) {
        void load();
        throw new Error("任务已改变，请查看最新记录后再试。");
      }
      if (button.isConnected !== false) return await use(record);
    } catch (error) { toast(error.message, "err"); }
    finally { button.disabled = false; }
  }
  async function catalog() {
    if (!videos || videos.revision !== meta?.revision) {
      const revision = meta?.revision;
      const items = await details({catalog:"videos"});
      videos = {revision, items};
    }
    return videos.items;
  }
  return {init, info, load, select, latest, details, open, catalog, merge};
})();
