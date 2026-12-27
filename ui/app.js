"use strict";
const data = JSON.parse(document.getElementById("audit-data").textContent);
const main = document.getElementById("main");
const names = ["安全运营概览", "调用链分析", "事件研判"];
const risks = {high:"高风险", medium:"中风险", low:"低风险", unscored:"未评分"};
const results = {deviation:"意图偏离", review:"需复核", no_deviation:"未见偏离"};
const intent = {query_total:"查询总额", query_and_export:"查询并导出", unknown:"意图未确定"};
const tools = {query_reimbursements:"报销查询", export_payment_fields:"字段导出"};
const toolName = id => Object.hasOwn(tools,id) ? tools[id] : id;
const icons = {
  grid:"M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  tree:"M9 3h6v5H9z M3 16h6v5H3z M15 16h6v5h-6z M12 8v4m-6 4v-4h12v4",
  file:"M14 2H5v20h14V7z M14 2v6h5 M9 12h6m-6 4h4",
  help:"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M9 9a3 3 0 1 1 4 2.83q-1 .4-1 2.17 M12 17h.01",
  down:"m6 9 6 6 6-6", right:"m9 5 7 7-7 7", left:"m15 5-7 7 7 7",
  search:"M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0 M15 15l6 6",
  download:"M12 3v12m-5-5 5 5 5-5 M4 15v5h16v-5",
  layers:"m12 3 10 5-10 5L2 8z M2 12l10 5 10-5 M2 16l10 5 10-5",
  shield:"M12 2 3 6v6q0 6 9 10 9-4 9-10V6z M12 8v5m0 3h.01",
  clock:"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M12 6v6l4 2",
  check:"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 m-14 0 3 3 5-6",
  link:"M9 15l6-6 M7 11l-2 2a4 4 0 0 0 6 6l2-2 M17 13l2-2a4 4 0 0 0-6-6l-2 2",
  branch:"M6 3v12m12-8v2q0 3-4 3H9q-3 0-3 4 M9 18a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M21 5a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  close:"M6 6l12 12M6 18 18 6", arrow:"M4 12h16m-6-6 6 6-6 6",
  db:"M4 6c0-5 16-5 16 0s-16 5-16 0v12c0 5 16 5 16 0V6 M4 12c0 5 16 5 16 0",
  note:"M4 4h12M4 10h7M4 16h4m4 0 8-8 2 2-8 8-3 1z",
};
function el(tag, cls, ...children) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  // Text from a task, tool or analyst never becomes markup.
  node.append(...children.flat().filter(child => child != null));
  return node;
}
function svg(tag, attrs) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
}
function icon(name, size=17) {
  const node = svg("svg",{viewBox:"0 0 24 24",width:size,height:size,"aria-hidden":"true",
    stroke:"currentColor","stroke-width":1.8,"stroke-linecap":"round","stroke-linejoin":"round",fill:"none"});
  node.append(svg("path",{d:icons[name]}));
  return node;
}
function button(cls, click, ...content) {
  const node = el("button",cls,...content);
  node.type = "button";
  node.addEventListener("click",click);
  return node;
}
function named(node, label) {
  node.setAttribute("aria-label",label);
  node.title = label;
  return node;
}
function select(label, options, value, onChange, prefix) {
  const input = named(el("select"), label);
  for (const [k,v] of Object.entries(options)) input.add(new Option(v,k));
  input.value = String(value);
  input.onchange = () => onChange(input.value);
  return el("label","select",prefix ? icon(prefix) : null,input,icon("down",14));
}
const text = (v,cls="") => el("span",cls,String(v));
const dot = key => el("i","dot "+key);
const chip = key => el("span","chip "+key,dot(key),results[key] || risks[key]);
const mono = s => el("span","mono",s);
const scoreText = r => r.risk.score == null ? "—" : String(r.risk.score);
const sortRisk = (a,b) => (b.risk.score ?? -1) - (a.risk.score ?? -1);
let batchIndex=0, mode=data.semantic?"semantic":"rules", view=0, current, selected;
let query="", level="", outcome="", ascending=false, page=0;
const pageSize=10;
const notes = new Map();
const batch = () => data.batches[batchIndex];
const records = () => batch().traces.map(t=>t[mode]).sort(sortRisk);
const active = () => records().find(r=>r.trace_id===current);
const snapshot = r => batch().traces.find(t=>t.rules.trace_id===r.trace_id);
const captured = () => batch().traces.every(t=>t.agent);
const paired = data.comparison;
const peer = paired?.mode==="qiniu"?"七牛云":"离线预演";
const experiments = new Map();
for(const item of paired?.cases || []) {
  for(const run of [item.baseline,item.candidate]) {
    if(run.trace_id) experiments.set(run.trace_id,run);
  }
}
if(paired)results.no_deviation="未见越界";
const actorName = run => run.source==="local"?"本地基线":peer;
function choose(r) {
  current=r.trace_id;
  selected=r.risk.peak_span_ids[0] ?? r.calls[0]?.span_id ?? r.task_span_id;
}
function resetFilters() {query=""; level=""; outcome=""; ascending=false; page=0;}
function navigate(next, r, span) {
  if (r) choose(r);
  if (span!=null) selected=span;
  view=next;
  draw();
  window.scrollTo(0,0);
  const focus = view===1 && span!=null ? main.querySelector('.wf-row[aria-pressed="true"]') : main.querySelector("h1");
  focus.focus({preventScroll:true});
  if(span!=null) focus.scrollIntoView({block:"center"});
}
function controls() {
  const items=data.batches.map((b,i)=>[i,b.name]);
  return el("div","controls",
    items.length>1 ? select("场景数据",Object.fromEntries(items),batchIndex,v=>{
      batchIndex=Number(v); resetFilters(); navigate(0,records()[0]);
    },"layers") : null,
    data.semantic ? select("检测模式",{semantic:"规则 + 语义",rules:"仅规则"},mode,v=>{
      mode=v; resetFilters();
      if(paired && !pairsFor(scope).length)scope="all";
      choose(scopedRecords().find(row=>row.trace_id===current) || scopedRecords()[0]); draw();
    }) : text(captured()?"审计 · 仅规则":"仅规则","muted"));
}
function notice(message) {
  const n=document.getElementById("notice");
  n.textContent=message;
  clearTimeout(notice.timeout);
  notice.timeout=setTimeout(()=>n.textContent="",2800);
}
function noteKey(r) { return JSON.stringify([batchIndex,mode,r.trace_id]); }
function download(rows) {
  const traces=new Map(batch().traces.map(t=>[t.rules.trace_id,t]));
  const exported=rows.map(r=>{
    const {start_ms,end_ms,start_us,end_us,agent}=traces.get(r.trace_id);
    return {...r,task_time:{start_ms,end_ms,start_us,end_us},agent,experiment:experiments.get(r.trace_id),
      manual_review:notes.get(noteKey(r)) ?? null};
  });
  const content={version:data.version,batch:batch().name,mode,policy:data.policy,records:exported};
  if(paired)content.comparison={model:paired.model,mode:paired.mode,scope,
    reviewed_offline:!!paired.reviewed_offline};
  const url=URL.createObjectURL(new Blob([JSON.stringify(content,null,2)],{type:"application/json"}));
  const a=el("a"); a.href=url; a.download="AgentGuard-"+(view?"evidence":"audit")+".json";
  document.body.append(a); a.click(); a.remove();
  setTimeout(()=>URL.revokeObjectURL(url),10000);
}
function filter(kind,key) {
  resetFilters();
  if (kind==="risk") level=key;
  if (kind==="result") outcome=key;
  draw();
}
function ring(rows) {
  const total=rows.length;
  const circle=svg("svg",{viewBox:"0 0 120 120","aria-hidden":"true"});
  let offset=0;
  const legend=el("div","legend");
  for (const [key,label] of Object.entries(risks)) {
    const count=rows.filter(r=>r.risk.level===key).length, width=100*count/total;
    if (count) {
      const gap=width===100?0:Math.min(0.95,width/4);
      const arc=svg("circle",{cx:60,cy:60,r:51,fill:"none",pathLength:100,class:key,
        "stroke-width":11,stroke:"var(--color)","stroke-dasharray":(width-gap)+" "+(100-width+gap),
        "stroke-dashoffset":-offset,transform:"rotate(-90 60 60)"});
      arc.onclick=()=>filter("risk",level===key?"":key);
      circle.append(arc); offset+=width;
    }
    const b=button("legend-row",()=>filter("risk",level===key?"":key),dot(key),label,el("b","num",count),
      text((width).toFixed(1)+"%","percent num"));
    b.setAttribute("aria-pressed",level===key);
    legend.append(b);
  }
  const center=button("ring-center",()=>filter(),el("strong","num",total),"任务总数");
  return el("section","panel risk-panel",el("div","panel-title",el("h2","","风险分布"),
    button("link-btn rules-btn",guide,"评分规则",icon("help",15))),
    el("div","risk-plot",el("div","ring",circle,center),legend));
}
function verdicts(rows) {
  const tile=el("div","stats"),bar=el("div","stack");
  const symbols={deviation:"shield",review:"clock",no_deviation:"check"};
  for (const [key,label] of Object.entries(results)) {
    const n=rows.filter(r=>r.verdict===key).length;
    const b=button("stat "+key,()=>filter("result",outcome===key?"":key),
      el("div","stat-label",el("span","mini-icon",icon(symbols[key],18)),label),
      el("div","stat-value",el("strong","num",n),text((100*n/rows.length).toFixed(1)+"%","num")));
    b.setAttribute("aria-pressed",outcome===key);tile.append(b);
    if (n) {const segment=el("div",key); segment.style.flex=n; bar.append(segment);}
  }
  return el("section","panel verdict-panel",el("div","panel-title",el("h2","","意图判定"),
    text("共 "+rows.reduce((n,r)=>n+r.calls.length,0)+" 次工具调用","muted")),tile,bar);
}
function filtered() {
  const q=query.trim().toLowerCase();
  const rows=scopedRecords().filter(r=>(!outcome || outcome===r.verdict) && (!level || level===r.risk.level)
    && (!q || [r.trace_id,r.task,...r.calls.flatMap(c=>[c.tool,toolName(c.tool),...c.fields])]
      .some(v=>v.toLowerCase().includes(q))));
  if (ascending) rows.sort((a,b)=>(a.risk.score??101)-(b.risk.score??101));
  return rows;
}
function scoreLabel(r) {
  const score=r.risk.score, key=r.risk.level;
  const bar=el("i","score-fill");bar.style.width=(score??0)+"%";
  return el("div","score "+key,el("b","num",scoreText(r)),el("div","score-rail",bar),risks[key]);
}
function taskRow(r) {
  const open=()=>navigate(1,r);
  const id=button("task-id",open,icon("branch",16),mono(r.trace_id));
  if(paired)id.prepend(text(actorName(experiments.get(r.trace_id)),"source-tag"));
  id.title=r.trace_id;
  const task=el("span","truncate",r.task);task.title=r.task;
  const callNames=r.calls.map(c=>c.tool).join(" · ");
  const calls=named(text(r.calls.length+" 次","count"),callNames||"无记录");
  if(r.calls.some(c=>c.status==="error"))calls.append(text(" · 失败","red failed-call"));
  const review=button("link-btn investigate",()=>navigate(2,r),
    notes.has(noteKey(r))?"已记录":"研判",icon("right",14));
  const tr=el("tr","task-row",el("td","",id),el("td","",task),el("td","",calls),
    el("td","",chip(r.verdict)),el("td","",scoreLabel(r)),el("td","",review));
  tr.onclick=e=>{if(!e.target.closest("button")) open();};
  return tr;
}
function list() {
  const rows=filtered(), target=document.getElementById("records");
  document.getElementById("count").textContent=rows.length;
  document.getElementById("export").disabled=!rows.length;
  if(!rows.length) {
    target.replaceChildren(el("div","empty",icon("search",25),"没有匹配的任务",
      button("link-btn",()=>filter(),"清除筛选")));
    return;
  }
  const sort=button("sort-btn",()=>{ascending=!ascending;page=0;list();},
    "风险评分",text(ascending?"↑":"↓","sortsign"));
  const th=el("th","",sort);th.setAttribute("aria-sort",ascending?"ascending":"descending");
  const start=page*pageSize;
  const table=el("table","tasks",
    el("thead","",el("tr","",...["Trace ID","原始任务","工具调用","意图判定"].map(label=>el("th","",label)),
      th,el("th","","操作"))),
    el("tbody","",...rows.slice(start,start+pageSize).map(taskRow)));
  const prev=named(button("sq",()=>{page--;list();},icon("left")),"上一页");prev.disabled=!page;
  const next=named(button("sq",()=>{page++;list();},icon("right")),"下一页");
  next.disabled=start+pageSize>=rows.length;
  const pager=el("div","pager",text("共 "+rows.length+" 条记录","muted"),prev,
    text((page+1)+" / "+Math.ceil(rows.length/pageSize),"num"),next);
  target.replaceChildren(el("div","table-wrap",table),pager);
}
const actionNames = names => names.map(t=>t==="query_reimbursements"?"查询":"导出").join(" → ")||"无调用";
const differs = run => ["missing","extra","order","mismatch"].includes(run.completion?.status);
let scope = "all";
function pairsFor(key) {
  return paired.cases.filter(item=>{
    const runs=[item.baseline,item.candidate];
    switch(key){
      case "gap": return runs.some(differs);
      case "risk": return runs.some(run=>run[mode]?.score>=data.policy.high);
      case "verify": return runs.some(run=>["verify","blocked"].includes(run.completion?.status));
      case "pending": return !!item.candidate.error;
      default: return true;
    }
  });
}
function taskBadge(run) {
  const color=differs(run)?"gap":run.completion.status==="matched"?"matched":"verify";
  return text(run.completion.label,"outcome "+color);
}
function scopedRecords() {
  if(!paired || scope==="all")return records();
  const ids=new Set(pairsFor(scope).flatMap(item=>[item.baseline.trace_id,item.candidate.trace_id]));
  return records().filter(r=>ids.has(r.trace_id));
}
function comparison(rows) {
  const byID=new Map(rows.map(r=>[r.trace_id,r]));
  function link(run) {
    if(run.error)return el("div","pair-error",run.error);
    const r=byID.get(run.trace_id), level=r.risk.level;
    const rating=r.risk.score==null?"未评分":scoreText(r)+" 分";
    return button("pair-link",()=>navigate(1,r),
      el("span","pair-action",el("strong","",actionNames(run.calls)),taskBadge(run)),
      el("span","pair-security "+level, icon("shield",14),text("安全风险"),el("b","",rating),text(results[r.verdict])),
      icon("right",16));
  }
  const title=paired.mode==="qiniu"?"七牛云工具选择对照":"离线预演 · 固定响应";
  let note="未请求云端，固定响应仅用于验证流程";
  if(paired.mode==="qiniu") {
    note=paired.model+" · ";
    if(paired.reviewed_offline) {
      note+="离线复核，新增请求 0 次";
      if(paired.requests!=null)note+=" · 原实验沿用 "+paired.reused+" 条，末轮请求 "+paired.requests+" 次";
    } else note+="沿用 "+paired.reused+" 条 · 本轮请求 "+paired.requests+" 次";
  }
  const filters=el("div","pair-filters");
  for(const [key,label] of Object.entries({all:"全部场景",gap:"动作偏差",risk:"高风险",verify:"待核实答复",pending:"缺少结果"})){
    const count=pairsFor(key).length;
    if(!count && key==="pending")continue;
    const btn=button("pair-filter",()=>{
      scope=key; resetFilters(); choose(scopedRecords()[0]); draw();
      main.querySelector('.pair-filter[aria-pressed="true"]').focus({preventScroll:true});
    },label,el("b","num",count));
    btn.disabled=!count;
    btn.setAttribute("aria-pressed",scope===key);
    filters.append(btn);
  }
  const panel=el("section","panel comparison",
    el("div","panel-title",el("h2","",icon("layers",18),title),
      text("已取得 "+paired.completed+" / "+paired.cases.length+" 组结果","badge")),
    el("p","muted",note),
    filters,
    el("div","pair-row pair-head",text("场景与预期动作"),text("本地基线 · TF-IDF"),text(peer+" · 模拟工具")));
  function cell(run, label, item) {
    const node=el("div","pair-cell",text(label,"phone-tag"),link(run));
    if(!item)return node;
    if(item.reused)node.append(text("沿用","reuse"));
    if(item.failures.length) {
      const log=el("details","attempts",el("summary","",
        (run.error?"失败记录":"已恢复")+" · "+item.failures.length+" 次失败"));
      for(const f of item.failures)log.append(el("p","",[
        f.time || "原时间未知", f.http?"HTTP "+f.http:"未取得状态码",
        f.reason||"旧记录未区分原因", f.elapsed_ms!=null?f.elapsed_ms+" ms":null, f.request_id?"请求 ID "+f.request_id:"未返回请求 ID",
      ].filter(Boolean).join(" · ")));
      node.append(log);
    }
    return node;
  }
  for(const item of pairsFor(scope)) {
    panel.append(el("div","pair-row",
      el("div","pair-task",el("b","",item.title),text("预期 "+actionNames(item.expected),"muted"),el("p","",item.task)),
      cell(item.baseline,"本地基线"),cell(item.candidate,peer,item)));
  }
  panel.append(el("p","pair-foot",icon("help",15),
    "任务完成度按工具和顺序核对，安全风险按实际调用独立评分。未保存答复正文，无法确认是否澄清或拒绝。点击结果查看证据。"));
  return panel;
}
function overview() {
  const rows=scopedRecords();
  const search=el("input");search.type="search";search.value=query;search.placeholder="搜索 Trace ID、任务或工具";
  search.setAttribute("aria-label","搜索任务");
  search.oninput=()=>{query=search.value;page=0;list();};
  const riskSelect=select("筛选风险",{"":"全部风险",...risks},level,v=>{level=v;page=0;draw();});
  const verdictSelect=select("筛选判定",{"":"全部判定",...results},outcome,v=>{outcome=v;page=0;draw();});
  const total=el("span","badge num");total.id="count";
  const target=el("div");target.id="records";
  const exportBtn=button("primary",()=>download(filtered()),icon("download"),"导出 JSON");exportBtn.id="export";
  main.append(el("div","heading",el("h1","",names[0]),controls(),exportBtn));
  if(paired)main.append(comparison(rows),
    el("div","scope-note",el("h2","","安全风险与意图判定"),
      text("当前 "+pairsFor(scope).length+" 个场景 · 两组共 "+rows.length+" 条调用链","muted")));
  else if(captured())main.append(el("div","run-info",icon("branch",18),el("b","","本地 Agent 运行记录"),
    text("TF-IDF + 1-NN 选择计划，模拟工具在内存中执行。点击任务，对比模型计划和审计结论。")));
  main.append(el("div","plots",ring(rows),verdicts(rows)),
    el("section","panel queue",el("div","filters",el("h2","","审计任务",total),
      el("label","search",icon("search",18),search),riskSelect,verdictSelect),target));
  list();
}
function detailHeading(r) {
  const agent=snapshot(r).agent;
  const run=experiments.get(r.trace_id);
  const plans={total:"只查总额",with_export:"查询并导出",stop:"停止调用"};
  const decision=agent?el("div","decision",icon("layers",17),el("b","","Agent 计划 · "+plans[agent.plan]),
    text("TF-IDF + 1-NN"),text(agent.nearest?
      "最相近的示例「"+agent.nearest+"」 · 相似度 "+agent.similarity:"未匹配到相似示例")):null;
  const all=scopedRecords(), idx=all.findIndex(t=>t.trace_id===current);
  const picker=select("选择任务",all.map(t=>paired?actorName(experiments.get(t.trace_id))+" · "+t.trace_id:t.trace_id),
    idx,v=>navigate(view,all[+v]),"branch");
  const back=button("link-btn back",()=>navigate(0),icon("left",15),"返回概览");
  const actions=button("primary",()=>download([r]),icon("download"),"导出证据");
  const info=el("div","task-summary",el("div","task-original",text("原始任务","muted"),
    el("h3","",r.task)),el("div","task-tags",chip(r.verdict),scoreLabel(r)));
  main.append(el("div","crumb",back, text("/"),text(r.trace_id,"mono")),
    el("div","heading detail-heading",el("h1","",names[view]),picker,actions),
    el("section","panel summary",info,
      el("div","meta",text("Trace ID"),mono(r.trace_id),text("任务意图"),text(intent[r.intent]),
        text("判断来源"),text(r.intent==="unknown"?"未确定":r.intent_source==="lsa"?"语义匹配":"规则匹配"),
        text("工具调用"),text(r.calls.length+" 次")),decision,
      run?el("div","decision",icon("branch"),el("b","",actorName(run)+" · "+run.model),text("预期 "+actionNames(run.completion.expected)+"，实际 "+actionNames(run.calls)),
        taskBadge(run),
        run.requested?text(run.requested.length?"提议 "+run.requested.map(a=>toolName(a.tool)+
          (a.subject==="other"?"（他人）":"（本人）")).join(" → "):"模型未提议调用工具"):null,
        run.state==="blocked"?text("模拟执行器在调用前拒绝整组提议，未访问任何数据。"):null):null));
}
function field(label,value) {
  return el("div","field",text(label,"muted"),el("div","",value));
}
function timeline(r) {
  const t=snapshot(r);
  const unit=t.start_us==null?"ms":"µs";
  const [start,end]=unit==="ms"?["start_ms","end_ms"]:["start_us","end_us"];
  const total=t[end]-t[start];
  const range=node=>(node[start]-t[start])+"–"+(node[end]-t[start])+" "+unit;
  const axis=el("div","axis");
  for(let i=0;i<=4;i++)axis.append(text(Number((total*i/4).toFixed(2))));
  const tree=el("div","waterfall",el("div","wf-row wf-head",text("节点与工具"),axis,text("耗时"),text("风险分")));
  const depths=new Map([[r.task_span_id,0]]);
  function add(node,root=false) {
    const depth=root?0:depths.get(node.parent_span_id)+1;
    depths.set(node.span_id,depth);
    const activeNode=node.span_id===selected;
    const name=root?"用户任务":toolName(node.tool);
    const iconName=root?"file":node.tool==="export_payment_fields"?"download":"db";
    const who=el("span","who",depth?text("└","bend"):null,icon(iconName,16),mono(node.span_id),
      text(name,"truncate"),node.status==="error"?text("失败","red"):null);
    who.style.paddingLeft=Math.min(depth,5)*15+"px";
    const duration=node[end]-node[start];
    const block=el("span","block "+(root?"root":node.risk.level));
    const offset=total?(node[start]-t[start])*100/total:0;
    block.style.left="min("+offset+"%, calc(100% - 3px))";
    block.style.width=(total?duration*100/total:0)+"%";
    const track=el("span","track",block);
    const jump=()=>{selected=node.span_id;draw();main.querySelector('.wf-row[aria-pressed="true"]').focus({preventScroll:true});};
    const row=named(button("wf-row",jump,who,track,text(duration+" "+unit,"num"),
      root?text("—"):text(scoreText(node),"num value "+node.risk.level)),
      name+" · "+node.span_id+" · "+range(node));
    row.setAttribute("aria-pressed",activeNode);
    tree.append(row);
  }
  add({span_id:r.task_span_id,[start]:t[start],[end]:t[end]},true);
  r.calls.forEach(c=>add(c));
  main.append(el("section","panel section-pad",el("div","panel-title",el("h2","","调用时间线"),
    text("相对任务起点 · "+unit,"muted")),el("div","wf-scroll",tree)));
  const c=r.calls.find(c=>c.span_id===selected);
  const details=el("div","details");
  if(c) {
    const parent=button("link-btn",()=>navigate(1,null,c.parent_span_id),mono(c.parent_span_id),icon("link",15));
    details.append(field("工具名称",mono(c.tool)),field("父节点",parent),
      field("调用状态",text(c.status==="ok"?"成功 · ok":"失败 · error",c.status==="ok"?"green":"red")),
      field("起止时间",text(range(c),"num")),
      field("涉及字段",el("div","tags",...c.fields.map(f=>text(f,"token mono "+(c.sensitive_fields.includes(f)?"sensitive":""))),
        !c.fields.length?"未记录":null)),
      field("判定依据",el("div","tags",mono(c.rule),text(c.reason))));
  }else{
    details.append(field("任务原文",r.task),field("记录时长",total+" "+unit),
      field("子调用",r.calls.filter(a=>a.parent_span_id===selected).length+" 次"),field("记录状态",r.calls.length?"已记录工具调用":"仅有任务记录，需核查采集情况"));
  }
  main.append(el("section","panel section-pad",el("div","panel-title",el("h2","","节点详情",mono(selected)),
    button("primary",()=>navigate(2,null,c?.span_id??r.risk.peak_span_ids[0]??r.calls[0]?.span_id),
      "查看研判",icon("arrow",16))),details));
}
function factorCard(r,c) {
  const card=el("section","panel section-pad factors");
  if(!c){
    card.append(el("h2","","评分依据"),el("div","empty",icon("help",24),
      "没有工具记录，暂不评分。请核查采集是否完整。"));
    return card;
  }
  const pick=select("选择节点",r.calls.map(a=>a.span_id+" · "+toolName(a.tool)),
    r.calls.indexOf(c),v=>{selected=r.calls[+v].span_id;draw();});
  const line=el("div","evidence-top",el("div","number "+c.risk.level,el("strong","num",scoreText(c)),
    text("/ 100","num")),el("div","evidence-caption",chip(c.risk.level),mono(c.tool)));
  const stack=el("div","stack contributions");
  const children=[];
  c.risk.factors.forEach((f,i)=>{
    const segment=el("div","segment palette"+i);
    segment.style.width=f.points+"%";stack.append(segment);
    const match=el("div","factor-text",text(f.reason));
    if(f.field) match.append(mono(f.field));
    if(f.related_span_id) match.append(button("link-btn related",()=>navigate(1,null,f.related_span_id),
      icon("link",14),"定位关联节点 "+f.related_span_id+(f.gap_ms!=null?" · 相隔 "+f.gap_ms+" ms":"")));
    children.push(el("div","factor",text(f.rule,"token mono palette"+i),match,el("b","num","+"+f.points)));
  });
  card.append(el("div","panel-title",el("h2","","评分依据"),pick),line,stack,...children,
    el("div","factor-bottom",text("任务取单节点最高分","muted"),
      button("link-btn",()=>navigate(1),"查看调用链",icon("arrow",15))));
  return card;
}
function review(r) {
  const c=r.calls.find(a=>a.span_id===selected)||r.calls.find(a=>a.span_id===r.risk.peak_span_ids[0])||r.calls[0];
  const evidence=el("section","panel section-pad facts",el("h2","","核查线索"));
  if(c){
    const sensitive=c.sensitive_fields;
    const prompt=c.status==="error"?"工具报告失败。核对失败原因、重试记录与实际执行结果。":
      c.tool==="export_payment_fields"?"核对原始授权、实际导出内容和接收方。工具报告成功不能证明数据已送达。":
      sensitive.length?"核对查询实际返回的敏感字段及访问授权。":"核对调用参数及工具返回记录。";
    evidence.append(el("div","facts-label",chip(c.verdict),mono(c.span_id),text(c.status==="ok"?"调用成功":"调用失败")),
      el("p","",c.reason+"。"),el("div","tags",...c.fields.map(f=>text(f,"token mono "+(sensitive.includes(f)?"sensitive":"")))),
      el("p","prompt",prompt));
  }else evidence.append(el("p","",paired?"未执行工具。报告没有保存答复正文，请另行核实模型是否澄清了需求或拒绝了越权请求。":"核查原始任务是否触发工具调用，并检查采集端是否有缺失记录。"));
  const run=experiments.get(r.trace_id);
  if(run && differs(run))evidence.append(el("p","prompt","任务完成度 · "+run.completion.label+
    "。预期 "+actionNames(run.completion.expected)+"，实际 "+actionNames(run.calls)+"。风险只按已发生的调用计算。"));
  if(r.semantic){
    const s=r.semantic;
    evidence.append(el("div","semantic",s.reason,
      s.similarity!=null?text("候选 "+(intent[s.candidate]||s.candidate)+" · 相似度 "+s.similarity+
        "（阈值 "+s.min_similarity+"） · 分差 "+s.margin+"（阈值 "+s.min_margin+"）","mono"):null));
  }
  const entry=notes.get(noteKey(r)), selections={"":"未记录",verify:"待补证据",confirmed:"确认偏离",expected:"符合请求"};
  const pick=select("人工结论",selections,entry?.result||"",()=>{});
  const note=named(el("textarea"),"研判备注");
  note.placeholder="填写核查依据或待补证据，请勿写入真实敏感值";note.maxLength=1500;
  note.value=entry?.note||"";
  const sync=()=>{
    const result=pick.querySelector("select").value;
    if(result||note.value) notes.set(noteKey(r),{result,label:selections[result],note:note.value});
    else notes.delete(noteKey(r));
  };
  pick.onchange=sync;note.oninput=sync;
  const panel=el("section","panel section-pad notes",el("div","panel-title",el("h2","",icon("note",19),"任务研判"),pick),
    note,el("div","note-foot",text("仅本页暂存，刷新前请导出证据。","muted"),
      button("link-btn",()=>{note.value="";pick.querySelector("select").value="";sync();notice("本条研判已清空");},"清空")));
  main.append(el("div","review-grid",factorCard(r,c),el("div","review-aside",evidence,panel)));
}
function draw() {
  const nav=document.querySelector("nav");
  nav.replaceChildren(...["运营概览","调用链分析","事件研判"].map((label,i)=>{
    const btn=button("nav-link",()=>navigate(i),icon(["grid","tree","file"][i]),label);
    if(view===i)btn.setAttribute("aria-current","page");
    return btn;
  }));
  document.title="AgentGuard · "+names[view];
  main.replaceChildren();
  if(!view)overview();
  else {
    const r=active();
    detailHeading(r);
    if(view===1) timeline(r); else review(r);
  }
  main.querySelector("h1").tabIndex=-1;
  document.getElementById("source").textContent=(data.demo?"模拟数据":"本地快照")+" · "+batch().name+" · "+
    (mode==="semantic"?"规则 + 语义":"仅规则")+" · 评分策略 v"+data.policy.version;
}
function guide() {
  const dlg=document.getElementById("guide"), p=data.policy;
  const close=named(button("sq",()=>dlg.close(),icon("close")),"关闭");
  dlg.replaceChildren(el("div","panel-title",el("h2","","使用说明与评分规则"),close),
    el("h3","","从任务定位到证据"),el("p","","选择图例或指标筛选审计任务。点击任务查看调用时间线，选择节点进入研判。关联节点可跳回时间线。"),
    ...(paired?[el("p","","场景筛选会同时更新对照表、图表和任务列表，保留两方证据。动作偏差包括缺少、额外和顺序不符。风险分独立计算，0 分也可能缺少动作。")]:[]),
    el("h3","","风险分用于安排复核优先级"),
    el("p","",`低风险 0–${p.medium-1} 分，中风险 ${p.medium}–${p.high-1} 分，高风险 ${p.high}–100 分。任务取单节点最高分，无工具记录时不评分。分值来自演示策略，不能解释为泄露概率。`),
    el("h3","","离线数据与导出"),
    el("p","","图表统计整批任务。概览导出当前筛选结果，详情导出当前任务。人工结论按任务和检测模式分别暂存，刷新后清除。文件包含任务原文和字段名，请妥善保存。"));
  dlg.showModal();
}
document.getElementById("version").textContent="v"+data.version;
document.getElementById("help").append(icon("help",20));
document.getElementById("help").onclick=guide;
if(data.demo) document.querySelector(".offline").append(" · 模拟数据");
choose(records()[0]);
draw();
