"use strict";

const phases={pending:["yellow","待补核"],verified:["blue","待结案"],closed:["green","已结案"]};
const reasons={
  unchecked:"请从独立接收库核验原票据。手工补充编号仅可定位回执。",
  unavailable:"无法读取接收端。请接收方恢复核验视野，暂不结案。",
  missing:"尚无同票回执。请接收方补齐最终结果，再重新核验。",
  duplicate:"同一票据或回执号出现多条记录。请接收方排查重复，暂不结案。",
  request:"原请求、目标或任务不符。请业务方核对原单，禁止改投。",
  locator:"补充编号与独立回执不符。核对后可更正编号，不能手填结论。",
  incomplete:"回执缺少最终状态或可信编号。请接收方补齐。",
  conflict:"回执与实际入账不符。请接收方核查金额、对象与入账次数。",
  changed:"回执与上次确认不一致。保留先前核验记录，请接收方排查冲突。"
};
const effects={applied:"已入账",not_applied:"未入账"};
let selectedTicket="", caseQuery="", phase="", auditQuery="";
const when=ms=>new Date(ms).toLocaleString("zh-CN",{hour12:false});
const searchField=(id,value,placeholder)=>`<label class="search">${icon("search")}
  <input type="search" id="${id}" aria-label="${placeholder}" placeholder="${placeholder}" value="${esc(value)}"></label>`;
function evidenceText(e){
  if(e.phase==="pending")return (e.attempted==="close"?"结案复核未通过。":"")+reasons[e.reason];
  if(e.outcome)return effects[e.outcome]+" · "+esc(e.ref)+(e.phase==="closed"?" · 原授权保持停止":" · 待人工结案");
  if(e.action==="attach")return e.locator?"回执线索 "+esc(e.locator)+" · 待独立核验":"已撤下线索，待重新核验";
  if(e.action==="claim")return "当前责任人 "+esc(e.actor);
  return "";
}
function handover(){
  const counts=Object.keys(phases).map(k=>phases[k][1]+" "+state.handovers.filter(h=>h.phase===k).length);
  const queue=`<div class="split queue"><section class="card">
    <div class="card-top"><h2>交接事项 <small id="caseTotal"></small></h2><small>${counts.join("　")}</small></div>
    <div class="toolrow">${searchField("caseQuery",caseQuery,"任务、票据、回执或负责人")}
      <select id="phase" aria-label="处置进度"><option value="">全部进度</option>
        ${Object.entries(phases).map(([k,v])=>`<option value="${k}" ${phase===k?"selected":""}>${v[1]}</option>`).join("")}
      </select></div>
    <div class="thead"><span>补偿事项 / 原票据</span><span>负责人</span><span>处置进度</span></div>
    <div id="caseRows" class="rows"></div></section>
    <section id="detail" class="card detail"></section></div>`;
  const active=state.tasks.filter(t=>t.brief.state==="active"&&t.holds.some(h=>h.state==="pending"));
  const starter=card("暂无停止后待核的票据",`<div class="entry">
    <p>运行管控中已转发的补偿，即使撤权或接管，仍需单独核对入账。选择一项查看，确认停止后再返回这里。</p>
    <div class="footer">${active.map(t=>`<button data-live="${t.id}">${t.id} · ${t.title.split(" · ")[1]} ${icon("next",14)}</button>`).join("")||'<button data-view="runtime">查看运行任务</button>'}</div></div>`);
  const external=state.external.length?card("外部 Session 交接单 <small>只读 · 未接收端核实</small>",
    state.external.map(x=>`<div class="entry"><b>${esc(x.task)}　${esc(x.reason)}</b>
      <small>宿主记录已完成　${list(x.applied)}　·　移交　${list(x.transferred)}</small>
      ${x.pending.map(h=>`<code>${esc(h.tool)} · ${esc(h.ticket)} · 禁止重试</code>`).join("<br>")}</div>`).join("")):"";
  $("page").innerHTML=heading("交接待核","跨演练查询 · 只核对已经发出的请求，结案不会恢复执行权限",
    `<small>操作人　${esc(state.operator)}</small><button data-act="sync">${icon("refresh")}刷新</button>`)+
    `<div class="stack">${state.handovers.length?queue:starter}${external}</div>`;
  if(state.handovers.length)drawCases();
}
function drawCases(){
  const q=caseQuery.toLowerCase().trim();
  const rows=state.handovers.filter(h=>(!phase||phase===h.phase)&&
    [h.task,h.ticket,h.ref,h.locator,h.owner,"第"+h.batch+"组"].join(" ").toLowerCase().includes(q))
      .sort((a,b)=>(a.phase==="closed")-(b.phase==="closed")||b.updated-a.updated);
  if(!rows.some(h=>h.ticket===selectedTicket))selectedTicket=rows[0]?.ticket;
  $("caseTotal").textContent=rows.length+" / "+state.handovers.length;
  $("caseRows").innerHTML=rows.map(h=>`<button class="row ${h.ticket===selectedTicket?"selected":""}" data-case="${esc(h.ticket)}">
    <span><strong>${esc(h.task)} · ${h.stop==="takeover"?"已接管":"已撤权"}</strong>
    <small>第 ${h.batch} 组　${esc(h.ticket.slice(0,10))}…</small></span><span class="who">${esc(h.owner)}</span>
    ${pill(...phases[h.phase])}${icon("next",15)}</button>`).join("")||empty("没有匹配的交接项");
  const h=rows.find(x=>x.ticket===selectedTicket);
  $("detail").innerHTML=h?caseDetail(h):empty("换个搜索词或进度再试");
}
function caseDetail(h){
  const original=state.events.find(e=>e.seq===h.opened);
  const events=state.events.filter(e=>e.opened===h.opened&&e.ticket===h.ticket);
  const verified=h.phase!=="pending", closed=h.phase==="closed", mine=state.operator===h.owner;
  const conclusion=h.outcome==="applied"?"已确认同笔 30 元入账，只核销一次。":"已确认未入账，旧额度封存。仍需补偿须重新授权。";
  const note=closed?conclusion:verified?"回执与入账记录一致。结案前将再次读取接收端。":reasons[h.reason];
  const controls=closed?"":mine?`<div class="receipt-form"><label for="locator">补充回执编号 <small>可选，仅作核验线索</small></label>
    <div class="toolrow"><input id="locator" autocomplete="off" maxlength="64" placeholder="仅填脱敏编号" value="${esc(h.locator)}">${btn("attach")}</div>
    <div class="footer">${btn("inspect",verified?"":"primary","search")}${verified?btn("close","primary","green"):""}</div></div>`:
    `<div class="footer">${btn("claim","primary","hand")}<small>认领后可补证、核验和结案</small></div>`;
  return `<div class="between"><h2>${esc(h.task)} · 补偿 30 元</h2>${pill(...phases[h.phase])}</div>
    <div class="meta">第 ${h.batch} 组　·　原交接单 #${h.opened}　·　负责人 ${esc(h.owner)}</div>
    <div class="notice ${phases[h.phase][0]}"><b>${verified?effects[h.outcome]:"结果待核"} · 禁止重发</b><small>${note}</small></div>
    ${meta("执行权限",h.stop==="revoked"?"已撤权":"人工已接管")}
    ${meta("原票据",`<code>${esc(h.ticket)}</code>`)}
    ${meta("独立回执",verified?`<code>${esc(h.ref)}</code>`:"待核验")}
    ${controls}
    ${sec("处置轨迹","本地时间","history")}
    <div class="timeline">${[...events,original].map(e=>`<div><b>#${e.seq}　${actions[e.action]}</b>
      <small>${esc(e.actor)}　·　${when(e.time)}</small>
      <p>${e===original?"停止时移交　"+list(e.handover.transferred_obligations):evidenceText(e)}</p></div>`).join("")}</div>
    <div class="footer"><button data-trace="${esc(h.task)}">查看该任务全部记录 ${icon("next",14)}</button></div>`;
}
function followAction(action){
  const h=state.handovers.find(x=>x.ticket===selectedTicket);
  if(!h)return;
  const notes={
    claim:"认领后将由本机操作人负责跟进，原交接单保留。",
    attach:"仅保存编号线索，并将此项置回待核。不能凭手填编号确认入账。",
    inspect:"只读核对同一任务、票据、原始请求、最终回执和实际入账。不会重发。",
    close:"将再次核对回执。确认"+effects[h.outcome]+"后关闭该票据，不释放旧额度，也不恢复原授权。"
  };
  const cmd=command(action,h.task,h.ticket);
  const field=$("locator");
  if(action==="attach"){
    cmd.ref=field.value.trim();
    if(cmd.ref===h.locator)return flash("请先填写或更正编号");
    if(cmd.ref&&!/^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$/.test(cmd.ref))return flash("请只填脱敏回执编号");
  }else if(field&&field.value.trim()!==h.locator)return flash("请先保存修改后的编号");
  confirmCommand(cmd,notes[action]);
}
function showCase(ticket){
  page="handover";phase="";caseQuery="";selectedTicket=ticket;render();window.scrollTo(0,0);
}
function audit(){
  $("page").innerHTML=heading("操作记录","本地工作区 "+esc(state.run)+" · 跨组查询，按发生时间倒序")+
    card("活动流水 <small id='auditTotal'></small>",
      `<div class="toolrow">${searchField("auditQuery",auditQuery,"任务编号、责任人、票据、回执、演练组或操作")}</div><div id="auditRows"></div>`);
  drawAudit();
}
function drawAudit(){
  const q=auditQuery.trim().toLowerCase();
  const events=state.events.filter(e=>[e.target,e.actor,e.ticket,e.ref,e.locator,e.action,actions[e.action],"第"+e.batch+"组",
    ...(e.handover?.pending||[]).map(p=>p.ticket)].join(" ").toLowerCase().includes(q));
  $("auditTotal").textContent=events.length+" / "+state.events.length;
  $("auditRows").innerHTML=events.map(e=>{
    const follow=e.opened?e.ticket:e.handover?.pending[0]?.ticket;
    const name=e.action==="seed"?"演练组 "+e.target:e.counts?modes[e.target]:e.target;
    return `<div class="entry"><div class="between"><b>#${e.seq}　${actions[e.action]} · ${esc(name)}</b><small>${when(e.time)}</small></div>
      <small>${esc(e.actor)}　${e.round?"第 "+e.round+" 轮":"第 "+e.batch+" 组"} ${e.result?" · "+results[e.result]:""}
      ${e.counts?colors.map(c=>verdicts[c]+" "+e.counts[c]).join(" / "):""}</small>
      ${e.digest?`<code>报告摘要　${esc(e.digest)}</code>`:""}
      ${e.ticket?`<code>原票据　${esc(e.ticket)}　${esc(e.ref||"")}</code>`:""}
      ${e.handover?`<small>停止时已确认　${list(e.handover.applied.map(x=>x.tool))}　·　待核 ${e.handover.pending.length} 笔　·　移交　${list(e.handover.transferred_obligations)}</small>`:""}
      ${e.request?`<small>请示证据 ${esc(e.request.evidence)} · 申请追加 ${e.request.difference.amount_increment} 元 · 未执行</small>`:""}
      ${follow?`<small>${evidenceText(e)}</small><button class="jump" data-open="${esc(follow)}">查看交接事项 →</button>`:""}
      ${e.operation?`<details><summary>原始请求摘要</summary><code>${esc(e.operation)}</code></details>`:""}</div>`;
  }).join("")||empty("没有匹配的记录");
}
