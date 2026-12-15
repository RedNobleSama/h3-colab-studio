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
    action_review_consent:{approved:true, shots:3, limit:1},
    review_first:true, cloud_autonomous:true, align_grid:true, tail_image_ref:false,
    segment_prompts:["取杯", "冲泡", "端出"], prompt:"三段", final_prompt:"",
    shot_states:["A","B","C","D"], intentional_repeats:[2], review_on_unchecked:true};
  const short = JSON.parse(JSON.stringify(trial(p)));
  assert.deepEqual(short, {mode:"ref", tray:p.tray, character_id:"person", seconds:4, trial_for:30,
    prompt:"三段", final_prompt:"取杯"});
  assert.equal(p.seconds, 30);
  assert.ok(p.auto_direct);
  assert.equal(p.segment_prompts.length, 3);
});

test("自动检查按新任务确认服务和上限，关闭、试拍、拒绝时不会复用授权", () => {
  const select = {value:"off"};
  let notice, allowed = false;
  const ctx = vm.createContext({
    $: () => select, studioActions:{enabled:()=>true}, segmentCount:()=>3,
    studioWriter:{destination:()=>({title:"视觉 1",params:{
      expected_provider:"openai", expected_model:"look", expected_url:"https://local.invalid/v1", consent:true}})},
    confirm:text=>{notice=text;return allowed;},
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname,"../h3_studio/static/auto_actions.js"),"utf8"),ctx);
  const auto = ctx.studioAutoActions;
  const payload = {mode:"text", segmented:true, seconds:30};
  assert.equal(auto.approve(payload),true);
  select.value = "1";
  assert.equal(auto.approve({...payload,action_logic:false}),true);
  assert.equal(auto.approve(trial(payload)),true);
  assert.equal(notice,undefined);
  assert.equal(auto.approve(payload),false);
  assert.equal(payload.action_review_consent,undefined);
  assert.match(notice,/视觉 1/);
  assert.match(notice,/10 帧/);
  assert.match(notice,/最多 6 次.*最多新增 3 次 GPU/);
  allowed = true;
  select.value = "0";
  assert.equal(auto.approve(payload),true);
  assert.deepEqual(JSON.parse(JSON.stringify(payload.action_review_consent)),{
    approved:true, target:{provider:"openai",model:"look",base_url:"https://local.invalid/v1"}, shots:3, limit:0});
  assert.match(notice,/不自动重拍/);
  const batch = {mode:"text",prompts:["甲","乙","丙","丁"],seconds:4};
  select.value="2";
  assert.equal(auto.approve(batch),true);
  assert.deepEqual([batch.action_review_consent.limit,batch.action_review_consent.shots],[2,4]);
  assert.match(notice,/4 条独立视频/);
  assert.match(notice,/最多 12 次.*最多新增 8 次 GPU/);
  const single = {mode:"frames",seconds:10};
  assert.equal(auto.approve(single),true);
  assert.equal(single.action_review_consent.shots,1);
  assert.match(notice,/全部新增画面/);
  const existing = {revision:1, selection:[{index:0,file:"1.mp4"},{index:2,file:"3.mp4"}], focus:"查看落点"};
  select.value = "off";
  const scope = {limit:1,range:"只检查第一段和第三段",disclosure:"允许使用指定 GPU"};
  assert.equal(auto.approve(existing,scope),true);
  assert.deepEqual([existing.action_review_consent.shots, existing.action_review_consent.limit],[2,1]);
  for (const text of [scope.range,scope.disclosure,"核对重点","最多 4 次","最多新增 2 次 GPU"]) assert.ok(notice.includes(text));
});

test("已有视频延伸、首尾帧和单段视频不提供独立试拍", () => {
  assert.equal(trial({segmented:true, mode:"ref", tray:[{id:"src", extend:true}]}), null);
  assert.equal(trial({segmented:true, mode:"frames"}), null);
  assert.equal(trial({mode:"text"}), null);
  assert.equal(trial({mode:"text", seconds:60, segmented:true, final_prompt:"夜景"}).final_prompt, "夜景");
});

test("试拍只带首镜动作要求，不让后续物体变化抢先发生", () => {
  const p = {mode:"text", segmented:true, seconds:30, action_notes:"纸袋只有一个",
    segment_prompts:["拿稳", "倒粉", "移开"], shot_actions:["捏住袋口", "对准滤杯", "收回空袋"]};
  const short = trial(p);
  assert.equal(short.action_notes, p.action_notes);
  assert.deepEqual([...short.shot_actions], ["捏住袋口"]);
  assert.equal(p.shot_actions.length, 3);
  assert.equal(trial({...p, shot_actions:["","next",""]}).shot_actions, undefined);
});

test("本机动作检查使用实际生效的提示词，不发送密钥、人物、原始描述或媒体信息", async () => {
  const requests = [];
  const app = vm.createContext({api: async (url, {body}) => {
    requests.push([url, JSON.parse(body)]);
    return {shots:[{}]};
  }});
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../h3_studio/static/actions.js"), "utf8"), app);
  const {inspect, invalid} = app.studioActions;
  const data = {mode:"ref", prompt:"原稿", final_prompt:"最终文字", tray:[{id:"人像"}], colab_url:"url",
    action_notes:"红杯", director_consent:{model:"hidden"}, worker_token:"secret"};
  await inspect({...data, mode:"image"});
  await inspect({...data, action_logic:false});
  assert.equal(requests.length, 0);
  await inspect(data);
  assert.deepEqual(requests[0], ["/api/action-logic", {prompts:["最终文字"], action_notes:"红杯"}]);
  await inspect({...data, segment_prompts:["1","2"], shot_actions:["拿稳","放下"]});
  assert.deepEqual(requests[1][1], {prompts:["1","2"], shot_actions:["拿稳","放下"], action_notes:"红杯"});
  await inspect({...data, prompts:["甲","乙"]});
  assert.deepEqual(requests[2][1].prompts, ["甲","乙"]);
  for (const tag of ["＠图片１", "<Video 2>", "<d>台词", "a\nb"]) assert.ok(invalid(tag));
  assert.equal(invalid("对方托稳后再松手"), false);
});

const performanceContext = vm.createContext({});
vm.runInContext(fs.readFileSync(path.join(__dirname, "../h3_studio/static/performance.js"), "utf8"), performanceContext);
const performanceEditor = performanceContext.studioPerformance;

test("双人和三人示例按镜头时长分配动作，人物台词只需在一处编辑", () => {
  for (const size of [2,3]) {
    for (let count = 1; count <= 11; count++) {
      const shots = performanceEditor.example(count, count * 10, size);
      assert.equal(shots.length, count);
      assert.equal(new Set(shots.map(s => s.prompt)).size, count);
      for (const shot of shots) {
        const ids = new Set(shot.shot.map(t => t.subject));
        assert.ok(shot.shot.every(t => t.subject >= 1 && t.subject <= size));
        for (const match of shot.prompt.matchAll(/@图片(\d+)/g)) assert.ok(ids.has(Number(match[1])));
        for (const t of shot.shot.filter(t => t.dialogue)) {
          assert.ok(!shot.prompt.includes(t.dialogue));
          assert.ok(shot.prompt.includes("@图片" + t.subject));
        }
      }
      const handoff = shots.find(s => s.shot.length > 1);
      assert.deepEqual(Array.from(handoff.shot, p => p.subject), size === 3 ? [1,2,1,3] : [1,2,1]);
      if (count >= 3) assert.equal(shots.at(-1).shot.length, 0);
    }
    const short = performanceEditor.example(1,4,size)[0];
    assert.equal(short.shot.filter(row => row.dialogue).length,2);
  }
});

test("试读字数和换句只作提醒，不改动用户剧本", () => {
  for (const shot of [null, [], [{subject:2,action:"看窗外"}]]) {
    assert.equal(performanceEditor.timing(shot,8),null);
  }
  const rows = [{subject:1,dialogue:"有时间吗？"},{subject:2,dialogue:"Yes, of course!"},{subject:1,dialogue:"太好了。"}];
  const before = JSON.stringify(rows);
  assert.equal(performanceEditor.timing(rows,10).long,false);
  const late = performanceEditor.timing([...rows,{subject:2,dialogue:"一句又一句。".repeat(12)}],4);
  assert.equal(late.long,true);
  assert.match(late.value,/4 句.*精简/);
  assert.equal(JSON.stringify(rows),before);
});
