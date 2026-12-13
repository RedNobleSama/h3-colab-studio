const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ctx = vm.createContext({});
vm.runInContext(fs.readFileSync(path.join(__dirname, "../h3_studio/static/continuity.js"), "utf8"), ctx);
const {risks, fields, check, seams} = ctx.studioContinuity;

test("跨段动作归一化，忽略格式和环境描述，保留有意重复", () => {
  const result = risks(["第1段：投信。", "走开", "投信!", "  ", "投信", "转身"], [3]);
  assert.equal(result[2].previous, 1);
  assert.ok(result[2].intentional);
  assert.equal(result[4].previous, 3);
  assert.ok(!result[4].intentional);
  assert.equal(result[3], null);
  const shot = (n, action) => "subject_definitions:\ntraveler " + n + "\n\ndetailed_description:\n" +
    action + "\n\noverall_soundscape:\nwind";
  const comparisons = risks([shot(1, "Turns left"), shot(2, "turns LEFT."), shot(2, "turns right")]);
  assert.equal(comparisons[1].previous, 1);
  assert.equal(comparisons[2], null);
});
test("起止状态白名单和未完成检查的显示", () => {
  const plan = fields({shot_states: [" A", "B ", ""], intentional_repeats:[2], provider: "private"});
  assert.deepEqual(JSON.parse(JSON.stringify(plan)), {shot_states:["A","B",""], intentional_repeats:[2]});
  assert.match(check({file:"x"}, 0, plan), /没有有效检测/);
  assert.match(check({file:"x", continuity:{available:false}}, 1, plan), /未完成.*有意重复/);
  assert.match(check({file:"x", continuity:{available:true}}, 0, plan, true), /抽样未发现/);
  assert.equal(check({file:"x", continuity:{available:true}}, 0, plan), "");
  assert.equal(check({}, 0, plan, true), "");
});
test("单段重拍时按新旧片段实际边界显示四个接缝", () => {
  const segments = Array.from({length:5}, (_, n) => ({file:"f" + n, continuity:{available:true}}));
  segments[1].continuity = {incoming:{warning:"前段重复", available:true}, following:{available:false}};
  const rows = seams({segments, shot_states:["","举手","投信","","",""]});
  assert.equal(rows.length, 4);
  assert.match(rows[0], /举手.*前段重复/);
  assert.match(rows[1], /投信.*未完成/);
  assert.match(rows[2], /未发现/);
});
