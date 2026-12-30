"use strict";
const $=id=>document.getElementById(id);
const esc=s=>String(s??"").replace(/[<>"'&]/g,c=>({"<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;","&":"&amp;"}[c]));
const text=(items=[])=>items.map(esc).join("、")||"无";
const words={connected:"框架连接",dispatch:"准备调用",model:"模型推理",tool:"工具结果",handover:"任务交接",end:"循环结束",failed:"运行异常",
  takeover:"人工接管",revoked:"撤权",inspect:"核验回执",close:"确认结案",blocked:"未转发",withheld:"结果待核",
  forwarded:"已转发",pending:"待核",consumed:"已核销",closed_unapplied:"未执行 · 已封存",released:"已释放",
  verified:"已核验",applied:"已生效",not_applied:"未生效",active:"授权有效",task_mismatch:"原始请求不符"};
const word=x=>Object.hasOwn(words,x)?words[x]:esc(x);
const time=t=>new Date(t/1e6).toLocaleTimeString("zh-CN",{hour12:false});
const tag=(s,c)=>`<span class="pill ${c}"><i></i>${word(s)}</span>`;
const btn=(a,t="",cls="",target="")=>`<button data-task="${esc(target)}" class="${cls}" data-act="${a}" data-ticket="${esc(t)}">${word(a)}</button>`;
const card=(id,title,body)=>`<section class="card" id="${id}"><h2>${title}</h2>${body}</section>`;
let state, action, busy=false, loading=false;
function branches(s, events){
  const children=new Map();
  for(const node of s.tree){
    if(!children.has(node.parent))children.set(node.parent,[]);
    children.get(node.parent).push(node);
  }
  function row(n){
    const last=events.find(e=>e.task===n.task), hand=events.find(e=>e.task===n.task&&e.handover)?.handover;
    const controls=n.parent&&n.status==="active"?btn("revoked","","risk",n.task):"";
    return `<li><div class="grant"><div><b>${esc(n.task)}</b> ${tag(n.status,n.status==="active"?"green":"blue")}
      <small>${last?word(last.kind):"尚未运行"} · 待核 ${n.pending} · 已占用 ${text(Object.entries(n.used).map(([k,v])=>k+" × "+v))}</small>
      ${hand?`<small>移交　${text(hand.transferred_obligations)}</small>`:""}</div>${controls}</div>
      ${children.has(n.task)?`<ul>${children.get(n.task).map(row).join("")}</ul>`:""}</li>`;
  }
  return `<ul class="branches">${row(s.tree[0])}</ul>`;
}
function render(s) {
  const events=[...s.events].reverse(), active=s.status==="active";
  const own=events.filter(e=>e.task===s.task), host=own.find(e=>e.brief)||{}, connected=own.find(e=>e.kind==="connected");
  const reqs=s.tree.flatMap(n=>(events.find(e=>e.task===n.task&&e.requests)?.requests||[]).map(r=>({...r,task:n.task})));
  const handover=own.find(e=>e.handover)?.handover;
  const pending=s.holds.filter(h=>h.state==="pending").length;
  const turn=own.find(e=>e.turn!=null)?.turn;
  const stopped=active?"":"<div class='notice blue'>旧授权已停止。核对在途结果，结案后禁止重发。</div>";
  const history=events.map(e=>{
    const label=e.result||e.action||e.kind;
    const tone=["blocked","revoked"].includes(label)?"red":["pending","withheld"].includes(label)?"yellow":
      ["consumed","closed_unapplied","verified"].includes(label)?"green":"blue";
    return `<div class="item"><div class="between"><b>${esc(e.tool||e.framework||word(e.kind))}${e.turn?" · "+esc(e.turn):""}</b>
      ${tag(label,tone)}</div><small><time>${time(e.time)}</time> · ${esc(e.task)} · ${esc(e.actor)} · #${e.seq} ${e.line?" · L"+e.line:""}</small>
      ${e.reasons?.length?`<div class="info">${e.reasons.map(word).join(" · ")}</div>`:""}
      ${e.ticket?`<code>${esc(e.ticket)}</code>`:""}</div>`;
  }).join("");
  const receipts=s.holds.map(h=>{
    const ev=events.find(e=>e.kind==="inspect"&&e.ticket===h.ticket);
    const ready=ev?.result==="verified"&&ev.actor===s.operator;
    return `<div class="item"><div class="between"><b>${esc(h.task)} · ${esc(h.tool)}</b>${tag(h.state,h.state==="pending"?"yellow":"blue")}</div>
      <code>${esc(h.ticket)}</code>${ev?`<small>${word(ev.outcome||"证据不足")}　${esc(ev.ref)}</small>`:""}
      ${h.status!=="active"&&h.state==="pending"?`<div class="footer">${s.verifier?btn("inspect",h.ticket,"",h.task)
        +(ready?btn("close",h.ticket,"primary",h.task):""):"未绑定独立回执库，请先补证。"}</div>`:""}</div>`;
  }).join("");
  const asks=reqs.map(r=>`<div class="item"><b>${esc(r.task)} · ${esc(r.action)} · ${esc(r.rule)}</b>
    <div>${esc(r.reason)}　${esc(r.evidence)}</div><code>${esc(JSON.stringify(r.difference))}</code>
    <small>已保留　${text(r.retained.map(v=>v.tool))}</small></div>`).join("");
  $("task").textContent=s.task;
  $("page").innerHTML=`<div class="heading"><div><h1>${esc(s.task)}</h1>
    <p>${esc(connected?.framework||"实时任务")}　·　操作人 ${esc(s.operator)}　·　每秒同步</p></div>
    <div class="actions">${active?btn("takeover","","primary")+btn("revoked","","risk"):tag(s.status,"blue")}</div></div>
    <div class="stats liveStats">${[["授权状态",word(s.status)],["模型轮次",turn??"—"],["待核票据",pending],["最小请示",reqs.length]]
    .map(([a,b])=>`<div class="card"><small>${a}</small><strong>${b}</strong></div>`).join("")}</div>
    <div id="live-layout"><div class="stack">${card("delegation","委托树 · "+s.tree.length+" 个任务",branches(s,events))}
    ${card("history","操作记录 · 最近 100 步",history)}</div>
    <div class="stack">${card("scope","当前步骤和权限",`<b>${word(own[0]?.kind||"尚未运行")}　${esc(own[0]?.tool)}</b>
    <div class="info">当前开放　${active?text(host.brief?.active):"无"}</div>
    <small>累计占用（含预留）　${text(Object.entries(s.used).map(([k,v])=>k+" × "+v))}</small>
    ${stopped}${handover?`<div class="info">交接时已确认　${text(handover.applied.map(v=>v.tool))}<br>交接时移交　${text(handover.transferred_obligations)}</div>`:""}`)}
    ${card("receipts","交接与回执",receipts||"<p>暂无预留票据。</p>")}
    ${card("approvals","人工请示",asks||"<p>没有未获批的授权差异。</p>")}</div></div>`;
}
async function sync(){
  if(loading||busy||$("confirm").open)return;
  loading=true;
  try{
    const r=await fetch("/api/state",{headers:{"X-Inspector-UI":"local"}});
    if(!r.ok)throw Error();
    const data=await r.json();
    if(JSON.stringify(data)!==JSON.stringify(state))render(data);
    state=data;
    $("status").textContent="已同步 · "+new Date().toLocaleTimeString();
  }catch{state=null;$("page").textContent="连接中断，暂停操作。";$("status").textContent="离线";}
  finally{loading=false}
}
document.addEventListener("click",e=>{
  const b=e.target.closest("[data-act]");
  if(!b||!state||busy)return;
  const a=b.dataset.act;
  action={action:a,target:b.dataset.task||state.task,ticket:b.dataset.ticket,revision:state.revision};
  $("confirm_title").textContent=word(a)+" · "+action.target;
  $("explain").textContent=action.ticket?"复核独立回执。不会恢复旧授权或重发。":"此任务及其全部下级委托将立即停止。已发请求仍可能生效。";
  $("confirm").returnValue="";$("confirm").showModal();
});
$("confirm").onclose=async()=>{
  if($("confirm").returnValue!=="ok"||!state||busy)return;
  busy=true;
  try{
    const r=await fetch("/api/action",{method:"POST",headers:{"Content-Type":"application/json","X-Inspector-UI":state.nonce},body:JSON.stringify(action)});
    const data=await r.json();
    $("toast").textContent=r.ok?word(data.result):data.error;
  }catch{$("toast").textContent="结果不明，请先核对记录。"}
  finally{busy=false;$("toast").hidden=false;setTimeout(()=>{$("toast").hidden=true},3200);await sync();}
};
sync();setInterval(sync,1000);
