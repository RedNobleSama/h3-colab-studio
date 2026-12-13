/* Keep typed SRT text intact. Only replace the selected cue's timecode. */
window.studioTiming = (() => {
  const second = ms => (ms / 1000).toFixed(3);
  function stamp(ms) {
    const two = n => String(Math.floor(n)).padStart(2, "0");
    return [two(ms / 3600000), two(ms / 60000 % 60), two(ms / 1000 % 60)].join(":") +
      "," + String(ms % 1000).padStart(3, "0");
  }
  function milliseconds(s) {
    const [h, m, sec, ms] = s.split(/[:,.]/).map(Number);
    return ((h * 60 + m) * 60 + sec) * 1000 + ms;
  }
  const timestamp = /(\d{2,3}:[0-5]\d:[0-5]\d[,.]\d{3})/;
  const timing = new RegExp("^" + timestamp.source + "\\s*-->\\s*" + timestamp.source + "$");

  function parse(text, limit) {
    const cues = [];
    let offset = 0, error = "", previous = 0, index = 0;
    for (const part of text.split(/(\n[ \t]*\n+)/)) {
      const block = part.trim(), first = offset + part.indexOf(block);
      offset += part.length;
      if (!block) continue;
      index++;
      const lines = block.split("\n");
      const number = /^\d+$/.test(lines[0].trim()) ? lines.shift().length + 1 : 0;
      const line = lines.shift() || "";
      const match = timing.exec(line.trim());
      if (!match || !lines.join("").trim()) {
        error ||= "第 " + index + " 条缺少时间码或正文。纯台词请先点「逐行估时」。";
        continue;
      }
      const start = milliseconds(match[1]), end = milliseconds(match[2]);
      if (start < previous || start >= end || end > limit) {
        error ||= "第 " + index + " 条时间重叠、倒置或超出片长，请在字幕框中修正。";
      }
      const from = first + number + line.indexOf(match[1]);
      const to = first + number + line.lastIndexOf(match[2]);
      cues.push({start, end, from, to, startLength: match[1].length, endLength: match[2].length, text: lines.join("\n")});
      previous = end;
    }
    if (!cues.length && !error) error = "先导入 SRT、逐行估时或识别字幕，再选句校时。";
    return {cues, error};
  }

  function mark(text, limit, index, edge, ms) {
    const {cues, error} = parse(text, limit);
    const cue = cues[index];
    if (error || !cue) throw new Error(error || "请先选一句字幕。");
    const start = edge === "start";
    const min = start ? (cues[index - 1]?.end ?? 0) : cue.start + 1;
    const max = start ? cue.end - 1 : (cues[index + 1]?.start ?? limit);
    if (!Number.isInteger(ms) || ms < min || ms > max) {
      throw new Error("不能与相邻字幕重叠或超出片长。请定位到 " + second(min) + "–" + second(max) + " 秒。");
    }
    const at = start ? cue.from : cue.to;
    const size = start ? cue.startLength : cue.endLength;
    return text.slice(0, at) + stamp(ms) + text.slice(at + size);
  }

  function init({field, current, request, onEdit}) {
    const panel = field("timing"), video = field("video"), select = field("cue");
    const seekbar = field("seek"), canvas = field("wave");
    const now = () => Math.round(video.currentTime * 1000) || 0;
    const limit = () => Math.round(current().info.duration * 1000);
    const page = ms => Math.floor(Math.min(limit() - 1, ms) / 30000) * 30000;
    let start = -1, end = 0, loadId = 0, index = 0, data, undo, stopAt, animation;
    const selected = () => current()?.cues?.[index];
    const ready = () => panel.open && !!current()?.info;
    const feedback = (msg, error = false) => {
      field("timing-hint").textContent = msg;
      field("timing-hint").classList.toggle("post-error", error);
    };
    function draw() {
      if (!ready() || start < 0 || !canvas.getContext) return;
      const ratio = Math.min(window.devicePixelRatio || 1, 3);
      const width = canvas.width = Math.max(1, Math.round(canvas.clientWidth * ratio));
      const height = canvas.height = Math.round(76 * ratio);
      const ctx = canvas.getContext("2d"), cue = selected();
      const px = t => (t - start) * width / (end - start);
      if (cue && !current().cueError) {
        ctx.fillStyle = "rgba(164,125,255,.24)";
        ctx.fillRect(px(cue.start), 0, px(cue.end) - px(cue.start), height);
      }
      ctx.fillStyle = "#6d768e";
      ctx.fillRect(0, height / 2, width, 1);
      if (!data) return;
      const peaks = data.peaks;
      const scale = height * .86 / Math.max(24, ...peaks);
      const per = width * data.step_ms / (end - start);
      for (let i = 0; i < peaks.length; i++) {
        const h = Math.round(peaks[i] * scale);
        const time = start + i * data.step_ms;
        ctx.fillStyle = cue && time >= cue.start && time < cue.end ? "#cbb4ff" : "#76cfca";
        ctx.fillRect(i * per, (height - h) / 2, Math.max(1, per * .82), h);
      }
    }

    async function load(at) {
      const id = ++loadId, c = current();
      start = at;
      end = Math.min(limit(), start + 30000);
      data = null;
      seekbar.min = start;
      seekbar.max = end;
      field("prev").disabled = start === 0;
      field("next").disabled = end >= limit();
      field("window").textContent = second(start) + " – " + second(end) + " 秒";
      field("retry-wave").hidden = true;
      draw();
      const hint = field("wave-hint");
      if (!c.info.has_audio) {
        hint.textContent = "原片无音轨，可按画面位置校时。";
        return;
      }
      hint.textContent = "正在读取本机原声…";
      try {
        const result = await request(c.job, "waveform", {source_stamp: c.info.source_stamp, start_ms: start});
        if (id !== loadId || c !== current() || !ready()) return;
        if (result.start_ms !== start || result.end_ms !== end || result.step_ms !== 20 ||
            result.peaks?.length !== Math.ceil((end - start) / 20)) throw new Error("波形数据与当前片段不符。");
        data = result;
        draw();
        hint.textContent = data.peaks.some(v => v > 0) ? "原声波形 · 点按或拖动定位，紫色为选中字幕。" : "这段原声接近静音。";
      } catch (e) {
        if (id !== loadId || c !== current()) return;
        hint.textContent = e.message;
        field("retry-wave").hidden = false;
      }
    }

    function position() {
      if (!ready()) return;
      const ms = Math.min(now(), limit());
      // Do not switch windows under a pointer still dragging at the right edge.
      if (page(ms) !== start && !(ms === end && seekbar.matches?.(":active"))) load(page(ms));
      seekbar.value = ms;
      seekbar.setAttribute?.("aria-valuetext", second(ms) + " 秒");
      field("at").textContent = second(ms) + " 秒";
      if (stopAt != null && ms >= stopAt) {
        const target = stopAt;
        stopAt = null;
        video.pause();
        video.currentTime = target / 1000;
      }
    }

    function follow() {
      if (animation || !ready() || video.paused) return;
      animation = requestAnimationFrame(() => {
        animation = null;
        position();
        follow();
      });
    }
    function seek(ms) {
      stopAt = null;
      video.pause();
      video.currentTime = Math.max(0, Math.min(ms, limit())) / 1000;
      position();
    }

    function refresh() {
      if (!ready()) return;
      const c = current();
      index = Math.min(index, Math.max(c.cues.length - 1, 0));
      const error = c.cueError;
      select.length = 0;
      if (error) select.add(new Option("暂无可调整的字幕", ""));
      else c.cues.forEach((cue, i) => select.add(new Option((i + 1) + ". " + cue.text.slice(0, 80), String(i))));
      select.disabled = !!error;
      select.value = error ? "" : String(index);
      for (const key of ["mark-start", "mark-end", "play-cue"]) field(key).disabled = !!error;
      if (undo?.after !== field("srt").value) undo = null;
      field("undo-time").disabled = !undo;
      const cue = selected();
      feedback(error || second(cue.start) + " → " + second(cue.end) + " 秒");
      position();
      draw();
    }

    function update(edge) {
      const before = field("srt").value;
      try {
        const after = mark(before, limit(), index, edge, now());
        if (before === after) return refresh();
        undo = {before, after, index};
        onEdit(after);
      } catch (e) {
        feedback(e.message, true);
      }
    }
    function reset() {
      loadId++;
      if (stopAt != null) video.pause();
      stopAt = null;
      if (animation) cancelAnimationFrame(animation);
      animation = data = undo = null;
      start = -1;
      index = 0;
    }
    panel.ontoggle = () => {
      if (!panel.open) return reset();
      if (!ready()) return;
      const active = current().cues.findIndex(cue => cue.start <= now() && now() < cue.end);
      index = Math.max(0, active);
      refresh();
      follow();
    };
    select.onchange = () => { index = Number(select.value); seek(selected().start); refresh(); };
    field("mark-start").onclick = () => update("start");
    field("mark-end").onclick = () => update("end");
    field("undo-time").onclick = () => { if (undo) { index = undo.index; onEdit(undo.before); } };
    field("play-cue").onclick = async () => {
      const cue = selected();
      if (!cue) return;
      seek(cue.start);
      stopAt = cue.end;
      const owner = current();
      try { await video.play(); }
      catch (e) { if (current() === owner && stopAt === cue.end) feedback("请点击视频播放原声。", true); }
    };
    field("prev").onclick = () => seek(start - 30000);
    field("next").onclick = () => seek(end);
    field("retry-wave").onclick = () => load(start);
    field("back").onclick = () => seek(now() - 50);
    field("forward").onclick = () => seek(now() + 50);
    seekbar.oninput = () => seek(Number(seekbar.value));
    seekbar.onchange = position;
    video.onpause = () => { if (video.paused) stopAt = null; };
    video.onseeked = position;
    if (window.ResizeObserver) new ResizeObserver(draw).observe(canvas);
    return {position, refresh, follow, reset: () => { panel.open = false; reset(); }};
  }
  return {parse, mark, init};
})();
