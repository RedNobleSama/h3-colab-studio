const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const context = vm.createContext({});
vm.runInContext(fs.readFileSync(path.join(__dirname, "../h3_studio/static/flow.js"), "utf8"), context);
const trial = context.studioFlow.trial;

test("试拍只送第一段描述，保留素材和长片计划，移除自动导演授权", () => {
  const p = {mode:"ref", tray:[{id:"person"}], character_id:"person", segmented:true, seconds:30,
    long_take:true, continuity_notes:"背景", review_on_warning:true, auto_direct:true, director_consent:{model:"a"},
    segment_prompts:["取杯", "冲泡", "端出"], prompt:"三段", final_prompt:"",
    shot_states:["A","B","C","D"], intentional_repeats:[2], review_on_unchecked:true};
  const short = JSON.parse(JSON.stringify(trial(p)));
  assert.deepEqual(short, {mode:"ref", tray:p.tray, character_id:"person", seconds:4, trial_for:30,
    prompt:"三段", final_prompt:"取杯"});
  assert.equal(p.seconds, 30);
  assert.ok(p.auto_direct);
  assert.equal(p.segment_prompts.length, 3);
});

test("已有视频延伸、首尾帧和单段视频不提供独立试拍", () => {
  assert.equal(trial({segmented:true, mode:"ref", tray:[{id:"src", extend:true}]}), null);
  assert.equal(trial({segmented:true, mode:"frames"}), null);
  assert.equal(trial({mode:"text"}), null);
  assert.equal(trial({mode:"text", seconds:60, segmented:true, final_prompt:"夜景"}).final_prompt, "夜景");
});
