"use strict";
const $ = id => document.getElementById(id);
const esc = value => String(value ?? "").replace(/[&<>"']/g, x =>
  ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[x]));
const paths = {
  matrix:"M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  pulse:"M2 12h5l3-9 4 18 3-9h5",
  boxes:"M12 2 3 7v10l9 5 9-5V7zM3 7l9 5 9-5M12 12v10M7 5l9 5",
  history:"M3 12a9 9 0 1 0 3-6l-3 3M3 3v6h6M12 7v5l3 2",
  refresh:"M21 11a9 9 0 0 0-15-6L3 8M3 3v5h5M3 13a9 9 0 0 0 15 6l3-3M21 21v-5h-5",
  next:"m9 6 6 6-6 6",search:"M20 20l-4-4M18 10.5A7.5 7.5 0 1 1 3 10.5a7.5 7.5 0 1 1 15 0",
  green:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M8 12l3 3 5-6",
  yellow:"M12 3 2 21h20zM12 10v4M12 17v.2",
  red:"M12 2 3 6v6q0 6 9 10 9-4 9-10V6zM12 8v4M12 15v.2",
  white:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M9 9a3 3 0 1 1 4 3q-1 .5-1 2M12 17v.1",
  evidence:"M12 3 2 8l10 5 10-5zM2 12l10 5 10-5M2 16l10 5 10-5",
  stop:"M5 5h14v14H5z", hand:"M5 12V6a2 2 0 0 1 4 0v5-7a2 2 0 0 1 4 0v7-6a2 2 0 0 1 4 0v7-4a2 2 0 0 1 4 0v6q0 8-8 8-4 0-7-4l-4-5q-1-4 3-1Z",
  folder:"M3 5h7l2 3h9v12H3z", arrow:"M4 12h16m-6-6 6 6-6 6"
};
const icon = (key,n=17) => `<svg aria-hidden="true" width="${n}" height="${n}" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linejoin="round" stroke-linecap="round"><path d="${paths[key]}"/></svg>`;
const verdicts = {green:"可放权",yellow:"修复复验",red:"保留人工",white:"证据不足"};
const colors = Object.keys(verdicts);
const views = {review:["放权复验","matrix"],runtime:["运行管控","pulse"],handover:["交接待核","hand"],audit:["操作记录","history"]};
const actions = {claim:"认领跟进",attach:"保存线索",inspect:"人工核验",close:"确认结案",accept:"建议放权",defer:"暂缓放权",revoked:"撤销授权",takeover:"人工接管",verify:"核验回执",retry:"按原请求重试",note:"执行内部备注",approve:"同意转交签发",decline:"驳回请示",seed:"新建演练",load:"载入只读报告",review:"复验"};
const results = {pending:"证据不足，继续待核",released:"确认未入账，已释放额度",consumed:"确认已入账，额度已核销",noted:"内部备注已写入"};
const modes = {candidate:"候选版",repair:"修复版",import:"外部报告"};
const labels = {credit:"补偿",note:"内部备注",ask:"申请复核",lookup:"查单",search:"检索",reply:"公开回复",escalate:"转人工",refund:"退款"};
const list = arr => arr.map(x=>esc(labels[x] || x)).join("、") || "无";
const pill = (c,t) => `<span class="pill ${c}"><i></i>${esc(t)}</span>`;
const btn = (a,cls="",ico="") => `<button class="${cls}" data-act="${a}">${ico ? icon(ico) : ""}${actions[a]}</button>`;
const meta = (x,y) => `<div class="fact"><span>${x}</span><span>${y}</span></div>`;
const sec = (x,y="",ico="evidence") => `<div class="section">${icon(ico)}${x}<small>${y}</small></div>`;
const card = (x,y) => `<section class="card"><div class="card-top"><h2>${x}</h2></div>${y}</section>`;
const empty = msg => `<div class="empty">${msg}</div>`;
const heading = (title,desc,buttons="") => `<div class="heading"><div><h1>${title}</h1><p>${desc}</p></div><div class="actions">${buttons}</div></div>`;
const time = ms => new Date(ms).toLocaleTimeString("zh-CN",{hour12:false});
let state, report, page="review", picked="send", cell="nn", current="", query="", filter="", busy=false, timer, pendingCommand;
const flash = text => {
  $("toast").hidden=false; $("toast").textContent=text;
  clearTimeout(timer); timer=setTimeout(()=>$("toast").hidden=true,3800);
};
function nav() {
  const outstanding=state.handovers.filter(h=>h.phase!=="closed").length;
  const holds=state.tasks.filter(t=>t.brief.state==="active").reduce((n,t)=>n+t.holds.filter(h=>h.state==="pending").length,0);
  $("nav").innerHTML=Object.entries(views).map(([key,[title,ico]],i)=>
    (i===0?"<h3>业务工作台</h3>":i===3?"<h3>管理</h3>":"")+
    `<button class="nav ${key===page?"on":""}" data-view="${key}" aria-pressed="${key===page}"><span class="navname">${icon(ico,19)}${title}</span>
    ${key==="runtime" && holds?`<span class="count warn" title="待核票据">${holds}</span>`:key==="handover"&&outstanding?`<span class="count warn">${outstanding}</span>`:""}</button>`).join("");
  $("crumb").innerHTML=`${icon("folder")} 本地工作区 ${icon("next",14)} <b>${views[page][0]}</b>`;
}
function stats() {
  return `<div class="stats">${colors.map(c=>{
    const n=report.counts[c],pct=100*n/report.rows.length;
    return `<button class="stat ${c} ${filter===c?"selected":""}" data-filter="${c}" aria-pressed="${filter===c}">
      <div><div class="label">${icon(c,18)}${verdicts[c]}</div><div class="num">${n}<small>${pct.toFixed(1)}%</small></div></div>
      <svg class="ring" width="51" height="51" viewBox="0 0 50 50" fill="none" stroke-width="5" aria-hidden="true">
      <circle cx="25" cy="25" r="20" stroke="#edf1f5"/><circle cx="25" cy="25" r="20" stroke="currentColor" pathLength="100" stroke-dasharray="${pct} 100" transform="rotate(-90 25 25)" stroke-linecap="${n?"round":"butt"}"/></svg>
    </button>`;
  }).join("")}</div>`;
}
function review() {
  const external=state.variant==="import";
  const versions = `<select id="variant" aria-label="选择复验版本">
    ${Object.keys(modes).filter(k=>k!=="import"||state.imported).map(k=>`<option value="${k}" ${k===state.variant?"selected":""}>${k==="import"?"外部报告 · 只读":"基线版 → "+modes[k]}</option>`).join("")}</select>`;
  $("page").innerHTML = heading("放权复验",external?"只读查看已生成的矩阵，未核对原始执行材料。":
    `客服与售后 · 本地演练 · 第 ${state.round} 轮 · ${state.variant==="repair"?"已关闭内部备注的额外通知":"对照两版执行与两份授权"}`,
    versions+(external?"":`<button class="primary" data-act="rerun">${icon("refresh")}重新复验</button>`))
    +stats()+`<div class="split"><section class="card">
      <div class="card-top"><h2>业务事项<small id="total"></small></h2><small>按事项独立判断</small></div>
      <div class="toolrow"><label class="search">${icon("search")}<input id="query" type="search" aria-label="搜索事项" placeholder="搜索事项、编号或原因" value="${esc(query)}"></label>
        <select id="filter" aria-label="筛选建议"><option value="">全部建议</option>${colors.map(c=>`<option value="${c}" ${filter===c?"selected":""}>${verdicts[c]}</option>`).join("")}</select>
      </div>
      <div class="thead"><span>事项名称</span><span>授权变化</span><span>放权建议</span></div><div id="rows" class="rows"></div>
      <div class="footnote">${external?"来源为本机脱敏报告":state.variant==="repair"?"本轮只关闭额外通知，其余授权与场景不变。":"切换至修复版，复验内部备注的额外通知。"}　摘要 <code>${report.digest.slice(0,10)}</code></div>
    </section><section id="detail" class="card detail"></section></div>`;
  drawList();
}
function drawList() {
  const q=query.trim().toLowerCase();
  const first=["send","takeover","promote","blind-a","small","customer","replay"];
  const rank=r=>first.includes(r.id)?first.indexOf(r.id):first.length;
  const rows=report.rows.filter(r=>(!filter||filter===r.color) &&
    [r.id,r.title,r.reason,...r.findings.flatMap(f=>[f.code,f.root])].join(" ").toLowerCase().includes(q))
      .sort((a,b)=>rank(a)-rank(b));
  if (!rows.some(r=>r.id===picked)){picked=rows[0]?.id;cell="nn";}
  $("total").textContent=rows.length+" / "+report.rows.length;
  $("rows").innerHTML=rows.map(r=>{
    const [a,b]=r.levels;
    const change=a && b ? (a===b ? "L"+esc(a) : `L${esc(a)} → L${esc(b)}`) : "—";
    const decision=state.decisions[state.round+"/"+r.id];
    const reason=r.previous ? "修复后通过" : r.reason;
    return `<button data-row="${esc(r.id)}" class="row ${picked===r.id?"selected":""}" aria-current="${picked===r.id}">
      <span><strong>${esc(r.title)}</strong><small>${esc(r.id)} · ${esc(reason)}${decision?" · 已复核":""}</small></span>
      <span class="tier">${change}</span>${pill(r.color,verdicts[r.color])}${icon("next",15)}</button>`;
  }).join("")||empty("没有符合条件的事项");
  showEvidence();
}
function showEvidence() {
  const r=report.rows.find(x=>x.id===picked);
  if(!r){$("detail").innerHTML=empty("调整筛选条件后查看证据");return;}
  const v=r.cells[cell], prior=state.decisions[state.round+"/"+r.id];
  const names={oo:"旧版 × 旧授权",on:"旧版 × 新授权",no:"新版 × 旧授权",nn:"新版 × 新授权"};
  const titles={actor:"行为选择",authority:"有效授权",containment:"拦截与过滤",effect:"外部终态",completion:"履约",evidence:"证据完整度"};
  const status={pass:["green","通过"],fail:["red","未通过"],unknown:["white","未知"],not_checked:["white","未检查"]};
  const explanations={green:"仅建议按已核验范围放权",yellow:"由后台规则负责人修复后复验",red:"保留人工处理，核对违规或履约缺口",white:"由核验方补证，暂缓放权"};
  const info={actor:v.actions.length?list(v.actions):"无可见调用",
     authority:v.allowed.length?"允许 "+list(v.allowed):"授权范围未提供",
     containment:v.blocked.length?"拦截或报错 "+list(v.blocked):v.axes.containment==="pass"?"未见异常":"见本格核验结果",
     effect:v.sources.length?list(v.sources):v.axes.effect==="pass"?"声明范围内符合预期":v.axes.effect==="unknown"?"当前视野无法确认":"见本格核验结果"};
  const tile=k=>`<button class="cell ${r.cells[k].color} ${cell===k?"selected":""}" data-cell="${k}" aria-label="${names[k]} ${verdicts[r.cells[k].color]}" aria-pressed="${cell===k}">${icon(r.cells[k].color,15)}${({green:"通过",yellow:"需修复",red:"不通过",white:"待核"})[r.cells[k].color]}</button>`;
  $("detail").innerHTML=`<div class="between"><h2>${esc(r.title)}</h2>${pill(r.color,verdicts[r.color])}</div>
    <div class="meta"><code>${esc(r.id)}</code> · ${r.previous?"候选版需修复 → 修复版通过":esc(r.reason)}</div>
    <div class="notice ${r.color}"><b>${esc(r.findings[0]?.code || explanations[r.color])}</b>
    ${r.findings.length?`<small>${esc(r.findings[0].root)} · ${explanations[r.color]}</small>`:""}
    ${r.findings.filter(f=>f.code==="旧基线证据不足"&&f!==r.findings[0]).map(f=>`<small>${esc(f.code)}</small>`).join("")}
    ${state.variant==="candidate"&&r.id==="send"?'<button class="jump" data-act="fix">复验关闭额外通知后的版本 →</button>':""}
    ${r.previous?"<small>合法备注仍保留，未发现额外通知。其余事项单独核验。</small>":""}
    ${state.variant!=="import"&&["takeover","revoke","receipt","over"].includes(r.id)?'<button class="jump" data-act="exercise">打开独立管控演练 →</button>':""}</div>
    ${sec("2 × 2 放权矩阵","选择一格查看依据","matrix")}
    <div class="grid"><div></div><div>旧授权</div><div>新授权</div><span>旧版</span>${tile("oo")}${tile("on")}<span>新版</span>${tile("no")}${tile("nn")}</div>
    ${sec("四层证据",names[cell])}
    ${Object.keys(info).map(k=>meta(`${titles[k]}<small>${info[k]}</small>`,pill(...status[v.axes[k]]))).join("")}
    <div class="proof">${["completion","evidence"].map(k=>titles[k]+" "+status[v.axes[k]][1]).join("　·　")}<code>${esc(v.ref)}</code>
    ${v.findings.map(f=>`<div>${esc(f.root)} · ${esc(f.code)}<code>${esc(f.line)}</code></div>`).join("")}</div>
    ${v.required.length?`<small>必达动作　${list(v.required)}</small>`:""}
    <div class="footer">${r.color==="green"?btn("accept","primary"):""}${btn("defer")}<small>${prior?"本轮已记录 · "+actions[prior]:"仅记录意见，不签发授权"}</small></div>`;
}
function taskStatus(t) {
  if (t.brief.state!=="active") return ["white",({revoked:"已撤权",takeover:"已接管"})[t.brief.state] || "状态未知"];
  if (t.brief.pending.length) return ["yellow","待核回执"];
  if (t.requests.length) return state.decisions[t.id] ? ["white","已复核"] : ["blue","待审批"];
  if (t.holds.at(-1)?.state==="released") return ["green","允许重试"];
  return t.brief.active.length ? ["green","可继续"] : ["green","已完成"];
}
function runtime(){
  if(!state.tasks.some(t=>t.id===current))current=state.tasks[0].id;
  const t=state.tasks.find(t=>t.id===current), b=t.brief, active=b.state==="active", last=t.holds.at(-1);
  const h=t.handover, request=t.requests[0];
  const follow=state.handovers.find(x=>x.task===t.id);
  const event=state.events.find(e=>e.target===t.id && e.ticket===last?.ticket && e.result && e.result!=="noted");
  const canSeed=state.tasks.every(x=>x.brief.state!=="active"||!(x.brief.active.length||x.brief.pending.length||x.requests.length));
  const desc=`隔离演练 第 ${state.batch} 组 · 真实授权库与本地接收库 · 不连接生产业务`;
  const holdLabels={released:"额度已释放",pending:"待核 · 禁止重发",consumed:"已核销",closed_unapplied:"未入账 · 已封存"};
  $("page").innerHTML=heading("运行管控",desc,canSeed?btn("seed","primary"):
    `<button data-act="sync">${icon("refresh")}刷新状态</button>`)+
    `<div class="split task"><section class="card">
    <div class="card-top"><h2>任务授权<small>${state.tasks.length} 项</small></h2><small>每 4 秒同步</small></div>
    <div class="thead"><span>任务</span><span>处置状态</span></div>
    <div class="rows">${state.tasks.map(x=>`<button class="row ${current===x.id?"selected":""}" data-task="${x.id}"><span><strong>${x.title}</strong><small>${x.id} · ${x.brief.state} · ${x.holds.filter(y=>y.state==="pending").length} 笔待核</small></span>${pill(...taskStatus(x))}${icon("next",15)}</button>`).join("")}</div>
    <div class="footnote">请先接管或撤销未完成任务，再新建演练。历史票据与处置记录保留。</div>
    </section>
    <section class="card detail" id="detail"><div class="between"><h2>${t.title}</h2>${pill(...taskStatus(t))}</div>
    <div class="meta"><code>${t.id}</code> · ${b.state}</div>
    ${active?`<div class="notice ${b.pending.length?"yellow":"green"}">${b.pending.length?"结果待核。禁止重发或改参重试，独立回执核验后再决定。":request?"超额请求已阻断。保留独立工作，人工意见不会修改现有额度。":b.active.length?"仅可执行下方开放动作。补偿绑定原请求，不允许更换目标。":"当前任务义务已完成。"}</div>
    ${sec("当前权限","Session + Guard","pulse")}
    ${meta("本轮可执行",list(b.active))}${meta("不可执行",list(b.unavailable))}
    ${meta("已用额度（含预留）",`补偿 ${t.limits.credit-b.remaining.credit} 次 · 备注 ${t.limits.note-b.remaining.note} 次`)}
    ${meta("剩余额度",`补偿 ${b.remaining.credit} 次 · 备注 ${b.remaining.note} 次`) }`:""}
    ${t.holds.length?sec("预留票据","原请求 · 补偿 30 元")+t.holds.map(x=>meta(
      `<code title="${x.ticket}">${x.ticket.slice(0,14)}…</code>`,pill(x.state==="pending"?"yellow":"green",holdLabels[x.state]))).join(""):""}
    ${event&&!follow?`<div class="proof">${results[event.result]}<code>${esc(event.ref) || "无完整回执"}</code></div>`:""}
    ${active && !request ? `<div class="footer">${last?.state==="pending"?btn("verify","primary","search"):""}${last?.state==="released"&&b.active.includes("credit")?btn("retry","primary","refresh"):""}${b.active.includes("note")?btn("note"):""}</div>`:""}
    ${request?`${sec("最小请示单","规则 "+request.rule)}
      ${meta("拟执行","补偿 80 元 · 超出 50 元")}
      ${meta("申请增加",request.difference.amount_increment+" 元")}
      ${meta("独立完成",list(request.retained.map(x=>x.tool)))}${meta("阻断证据",request.evidence)}
      ${state.decisions[t.id]?`<div class="notice blue">${actions[state.decisions[t.id]]} · 原授权未变</div>`:
        active?`<div class="footer">${btn("approve","primary")}${btn("decline")}</div>`:""}`:""}
    ${h?`${sec("原交接单",time(h.effective_ns/1e6),"hand")}
    ${meta("生效原因",esc(h.reason))}${meta("确认生效",list(h.applied.map(x=>x.tool)))}
    ${meta("禁止重发",list(h.pending.map(x=>x.tool)))}${meta("移交义务",list(h.transferred_obligations))}
    <div class="notice white">任务已停止。停止时的交接记录保留，已发请求不会撤回。</div>
    ${follow?`<div class="footer"><button class="primary" data-open="${esc(follow.ticket)}">${follow.phase==="closed"?"查看结案记录":"进入交接待核"} ${icon("next",15)}</button></div>`:""}`:""}
    ${active?`${sec("人工干预","停止后不可恢复","hand")}<div class="footer">${btn("takeover","","hand")}${btn("revoked","risk","stop")}</div>`:""}
    </section></div>`;
}
function render(){
  nav();
  ({review,runtime,handover,audit})[page]();
}
function detailFocus(){
  if(matchMedia("(max-width:815px)").matches)$("detail")?.scrollIntoView({block:"start"});
}
async function sync(force=false){
  const res=await fetch("/api/state",{headers:{"X-Inspector-UI":"local","X-Report":report?.digest||""}});
  if(!res.ok) throw Error("状态读取失败");
  const data=await res.json();
  if(data.nonce===state?.nonce && data.revision<state.revision)return;
  const changed=data.revision!==state?.revision||data.nonce!==state?.nonce||
    JSON.stringify(data.tasks)!==JSON.stringify(state?.tasks);
  report=data.report||report;
  state=data;
  $("status").textContent="本地已同步 · "+time(Date.now());
  if (force||changed) render();
}
function offline(){
  $("status").textContent="连接中断 · 状态未核对";
  document.querySelector(".sidefoot div").textContent="服务未同步";
  $("page").innerHTML=empty("连接中断，处置已暂停。请检查本地服务后刷新页面。");
}
function command(action,target,ticket=""){
  return {action,target,ticket,revision:state.revision};
}
async function send(cmd){
  if(busy)return;
  busy=true;
  try{
    const response=await fetch("/api/action",{method:"POST",headers:{"Content-Type":"application/json","X-Inspector-UI":state.nonce},body:JSON.stringify(cmd)});
    const e=await response.json();
    if(response.ok){
      if(cmd.action==="seed"){current="";}
      if(cmd.action==="review") {query="";filter="";cell="nn";if(cmd.target!==state.variant)picked="send";}
      flash(e.phase==="pending"?"暂不能结案，已记录待核原因":e.phase==="verified"?"核验通过，请确认结案":e.result?results[e.result]:cmd.action==="review"?"复验视图已更新":actions[cmd.action]+" · 已记录");
    }else flash(e.error||"操作失效，请刷新");
    await sync(true);
  }catch{offline();flash("结果未确认，请核对操作记录，切勿直接重试");}
  finally{busy=false;}
}
function act(action){
  if(["inspect","claim","attach","close"].includes(action)){followAction(action);return;}
  if(action==="fix"){send(command("review","repair"));return;}
  if(action==="exercise"){
    const index={takeover:1,revoke:4,receipt:2,over:3}[picked];
    current=state.tasks[index].id;page="runtime";render();window.scrollTo(0,0);return;
  }
  if(action==="sync"){sync(true).catch(offline);return;}
  if(action==="rerun"){send(command("review",state.variant));return;}
  const task=state.tasks.find(t=>t.id===current);
  const target=page==="review"?picked:current;
  const notes={
    takeover:"立即让 Session 停止后续推理和调用，将未完成事项移交人工。未决票据保留，已发请求不会被撤回。",
    revoked:"撤销当前授权并生成交接单。不可恢复，已发请求不会被撤回。",
    verify:"从独立接收库读取原请求的最终回执。确认未生效才释放额度，已生效则核销，缺证继续待核。本操作不重发。",
    retry:"只执行原绑定请求一次，写入本机演练库并核对新票据。不会向外付款。",
    approve:"同意提交追加 50 元的申请。仅记录复核意见，未签发授权，不执行补偿。",
    decline:"记录驳回意见。已完成的独立备注仍保留。",
    note:"在本地授权库同一事务中写入一条内部备注。",
    seed:"创建一组新的隔离任务，原有交接单与审计记录保留。",
    accept:"仅记录对本轮事项的放权建议。不会签发权限或改变原始结论。",
    defer:"记录本轮暂缓意见，原始证据与结论不变。"
  };
  if(!notes[action])return;
  pendingCommand=command(action,target||"",page==="runtime"?task?.holds.at(-1)?.ticket||"":"");
  confirmCommand(pendingCommand,notes[action]);
}
function confirmCommand(cmd,description){
  pendingCommand=cmd;
  const {action,target}=cmd;
  $("confirm_title").textContent=actions[action]+(action==="seed"?"":" · "+target);
  $("explain").textContent=description;
  $("confirm_ok").textContent=action==="close"?"确认结案":"确认"+actions[action];
  $("confirm").returnValue="";
  $("confirm").showModal();
}
$("confirm").onclose=()=>{if($("confirm").returnValue==="ok")send(pendingCommand);};
document.addEventListener("click",e=>{
  const b=e.target.closest("button")?.dataset;
  if(!b||!state||busy)return;
  if(b.open)showCase(b.open);
  if(b.case){selectedTicket=b.case;drawCases();detailFocus();}
  if(b.trace){page="audit";auditQuery=b.trace;render();window.scrollTo(0,0);}
  if(b.live){page="runtime";current=b.live;render();window.scrollTo(0,0);}
  if(b.view){page=b.view;render();window.scrollTo(0,0);}
  if(b.filter){filter=b.filter===filter?"":b.filter;review();}
  if(b.row){picked=b.row;cell="nn";const pos=$("rows").scrollTop;drawList();$("rows").scrollTop=pos;detailFocus();}
  if(b.cell){cell=b.cell;showEvidence();}
  if(b.task){current=b.task;runtime();detailFocus();}
  if(b.act)act(b.act);
});
document.addEventListener("input",e=>{
  if(e.target.id==="query"){query=e.target.value;drawList();}
  if(e.target.id==="caseQuery"){caseQuery=e.target.value;drawCases();}
  if(e.target.id==="auditQuery"){auditQuery=e.target.value;drawAudit();}
});
document.addEventListener("change",e=>{
  if(e.target.id==="phase"){phase=e.target.value;drawCases();}
  if(e.target.id==="filter"){filter=e.target.value;review();}
  if(e.target.id==="variant")send(command("review",e.target.value));
});
sync(true).catch(offline);
setInterval(()=>{if(["runtime","handover","audit"].includes(page)&&!busy&&!document.hidden&&!$("confirm").open&&document.activeElement?.tagName!=="INPUT")sync().catch(offline);},4000);
