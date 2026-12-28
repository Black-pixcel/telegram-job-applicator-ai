"use strict";
const $ = id => document.getElementById(id);
const zoom = 100;
const view = $("view"), viewer = $("viewer");
let summary, tab, offset=0, epoch=0, timer, current;
const pages = {
  overview:["Screening overview","From incoming posts to a shortlist of distinct roles."],
  vacancies:["Vacancies","Review the fit, trace the source and prepare application materials."],
  sources:["Source performance","Compare reach and the suitable roles that would disappear without each feed."],
  overlap:["Source overlap","Which feeds cover the same roles? Select a pair to inspect the intersection."],
  processing:["Processing history","Fixed fixture responses pass through the real validation and recovery pipeline."]
};
const decisions={suitable:"Suitable",needs_review:"Needs review",rejected:"Rejected"};
const inputs=["q","decision","mode","status","order"];
function node(tag,text,attrs={}){
  const el=document.createElement(tag);
  if(text!=null)el.textContent=text;
  for(const [k,v] of Object.entries(attrs))el.setAttribute(k,v);
  return el;
}
function box(cls,...kids){const el=node("div",null,{class:cls});el.append(...kids);return el;}
function uiButton(title,fn,cls=""){
  const b=node("button",title,{class:cls}); b.onclick=fn;return b;
}
function message(err){$("error").hidden=false;$("error").textContent=err.message;}
window.addEventListener("unhandledrejection",e=>message(e.reason));
async function api(path,body){
  const res=await fetch("/api/"+path,body?{method:"POST",headers:{"Content-Type":"application/json","X-Demo":"1"},body:JSON.stringify(body)}:{});
  if(!res.ok)throw Error(res.status===409?"This workspace changed. Reload to see the latest version.":"Could not load the demo. Check the local server and retry.");
  return res.json();
}
function stats(entries){
  return box("stats",...entries.map(([label,value,desc])=>box("stat",node("label",label),node("b",value),node("small",desc))));
}
function table(headers,rows){
  const t=node("table"),head=t.createTHead().insertRow(),body=t.createTBody();
  for(const h of headers)head.append(node("th",h));
  for(const values of rows){
    const row=body.insertRow();
    for(const v of values)row.insertCell().append(v??"—");
  }
  return t;
}
const pill=(value,cls=value)=>node("span",value,{class:"pill "+cls});
const score=row=>node("span",row.score==null?"—":row.score+"%",{class:"score "+row.decision});
const role=row=>uiButton(row.title,()=>openCard(row),"flat");
const status=row=>pill(decisions[row.decision],row.decision);
const cap=s=>s.charAt(0).toUpperCase()+s.slice(1);
function bars(rows){
  const bars=box("bars"),max=Math.max(...rows.map(r=>r[1]),1);
  for(const [name,count] of rows){
    const fill=node("i");fill.style.width=(100*count/max)+"%";
    bars.append(node("span",name),box("bar",fill),node("b",count));
  }
  return bars;
}
function overview(items){
  const c=summary.counts,n=c.unique_vacancies,a=c.relevant_vacancies,b=c.manual_review_vacancies;
  const ring=box("ring",box("center",node("b",n),node("small","unique roles")));
  ring.style.background="conic-gradient(var(--green) "+100*a/n+"%, var(--amber) 0 "+100*(a+b)/n+"%, var(--slate) 0)";
  const legend=box("legend");
  for(const [key,value,color] of [["Suitable",a,"green"],["Needs review",b,"amber"],["Rejected",n-a-b,"slate"]]){
    const dot=node("i",null,{class:"dot"});dot.style.background="var(--"+color+")";
    const btn=uiButton(key,()=>{clearFilters();$("decision").value=Object.keys(decisions).find(k=>decisions[k]===key);go("vacancies");},"flat");
    btn.prepend(dot);legend.append(box("key",btn,node("b",value)));
  }
  view.replaceChildren(stats([
    ["Posts ingested",c.total_posts,c.sources+" synthetic sources"],["Unique vacancies",n,c.duplicates+" repeated mentions"],
    ["Suitable",a,Math.round(100*a/n)+"% of distinct roles"],["Needs review",b,"Check evidence and fit"]]),
    box("split",box("panel pad",node("h2","Screening decisions"),node("small","Select a decision to explore roles"),box("chart",ring,legend)),
      box("panel pad wide",box("line",node("h2","Suitable roles by source"),uiButton("All sources →",()=>go("sources"),"flat")),
          node("small","Includes roles published by more than one source"),
          bars(sortedSources().map(s=>[s.source_name,s.relevant_vacancies])))),
    box("panel",box("section-title",node("h2","Highest matches"),uiButton("Browse vacancies →",()=>go("vacancies"),"flat")),
      table(["Role","Company","Location","Work format","Fit","Decision"],items.map(r=>[role(r),r.company,r.location,cap(r.mode),score(r),status(r)]))));
}
const keys=["role","company","location","mode","score","decision","mentions","review","pay","posted"];
const names=["Role","Company","City","Format","Fit","Decision","Posts","Status","Compensation","Last seen"];
let saved={};
try{saved=JSON.parse(localStorage.getItem("showcase-grid"))||{};}catch{}
document.body.classList.toggle("compact",!!saved.compact);
const grid=gridModel(keys,names,[0,1,2,3,4,5,6,7],[230,154,115,105,84,137,84,128,190,130],
  [120,95,82,85,68,127,65,114,120,105],[0,4],saved,()=>{
    preferences();if(current)list(current);
  });
function preferences(){
  localStorage.setItem("showcase-grid",JSON.stringify({grid:grid.snapshot(),compact:document.body.classList.contains("compact")}));
}
$("columns").onclick=grid.menu;
function list(data){
  current=data;
  const t=table(grid.visible.map(i=>names[i]),data.items.map(row=>{
    const cells=[role(row),row.company,row.location,cap(row.mode),score(row),status(row),row.mentions,pill(row.status),row.pay,row.posted.slice(0,10)];
    return grid.visible.map(i=>cells[i]);
  }));
  t.id="listing";
  function resize(){
    t.style.minWidth=grid.visible.reduce((a,i)=>a+grid.widths[i],0)+"px";
    grid.visible.forEach((i,j)=>t.rows[0].cells[j].style.width=grid.widths[i]+"px");
  }
  grid.visible.forEach((i,j)=>grid.bind(t.rows[0].cells[j],i,resize));
  resize();
  const prev=uiButton("Previous",()=>{offset-=12;go(tab);});
  const next=uiButton("Next",()=>{offset+=12;go(tab);});
  prev.disabled=!offset;next.disabled=offset+12>=data.total;
  view.replaceChildren(box("panel",box("tablebox",t),box("pagination",node("span",
    data.total?(offset+1)+"–"+(offset+data.items.length)+" of "+data.total+" vacancies":"No matches. Try clearing the filters."),prev,next)));
}
function clearFilters(){inputs.forEach(id=>$(id).value=id==="order"?"fit":"");offset=0;}
$("clear").onclick=()=>{clearFilters();go("vacancies");};
inputs.forEach(id=>$(id).oninput=()=>{offset=0;clearTimeout(timer);timer=setTimeout(()=>go("vacancies"),120);});
async function openCard(row){
  const detail=await api("vacancies/"+row.id);
  const head=box("line",box("",node("h1",row.title),node("p",row.company+"  /  "+row.location+"  /  "+cap(row.mode))),score(row),
    uiButton("Close",()=>viewer.close()));
  const tabs=box("tabs"),body=box("");
  const note=node("textarea",null,{maxlength:500,placeholder:"Private demo notes","aria-label":"Notes"});
  note.value=detail.notes;
  const select=node("select",null,{"aria-label":"Change status"});
  for(const v of ["New","Shortlisted","Dismissed"])select.add(new Option(v,v));
  select.value=row.status;
  const save=uiButton("Save review",async()=>{
    save.disabled=true;
    try{
      await api("review/"+row.id,{status:select.value,notes:note.value,version:row.version,generation:summary.generation});
      viewer.close();offset=0;go(tab);
    }catch(err){viewer.close();message(err);}
  },"primary");
  function show(name){
    for(const b of tabs.children)b.setAttribute("aria-pressed",b.textContent===name);
    const why=row.score==null?"Requirements are incomplete. Check the source before drafting.":
      row.score<60?"Below the review threshold of 60%.":row.score<70?"Below the suitable threshold of 70%.":"Meets the 70% fit threshold with no blocking conditions.";
    if(name==="Details"){
      body.replaceChildren(box("detail",box("",node("h3","Extracted description"),node("p",detail.description),
        node("h3","Required skills"),...detail.requirements.map(x=>pill(x)),node("h3","Compensation"),node("p",row.pay),
        node("h3","Assessment"),status(row),node("p",why+" The score is a fixture input."),
        node("h3","Source history"),...detail.origins.map(o=>box("key",node("span",o.feed+"  #"+o.number),node("b",o.posted.slice(0,10))))),
        box("aside",node("h3","Review status"),select,note,save,node("small","Saved until reset or server restart."),box("explain","Processing: "+cap(detail.state)+". Delivery is unavailable in this demo."))));
    }else if(name==="Original post"){
      const post=node("p",detail.original);post.style.whiteSpace="pre-wrap";
      body.replaceChildren(box("paper",node("h3",detail.origins[0].feed),post));
    }else if(!detail.documents){
      body.replaceChildren(box("explain","Drafts require a complete assessment and a score of at least 60%."));
    }else{
      const kind=name==="Resume"?"resume":"letter", lines=detail.documents[kind];
      const links=box("links",node("span","Rowan Example is a fictional candidate."),...["pdf","docx","txt"].map(ext=>
        node("a",ext.toUpperCase(),{href:"/api/documents/"+row.id+"/"+kind+"/"+ext,download:"demo-"+kind+"."+ext})));
      body.replaceChildren(links,box("paper",...lines.map((s,i)=>node(!i?"h1":i===1?"h2":
        ["Profile","Selected experience","Core skills","Earlier work","First project"].includes(s)?"h3":"p",s))));
    }
    viewer.scrollTop=0;
  }
  for(const name of ["Details","Original post","Resume","Cover letter"])tabs.append(uiButton(name,()=>show(name)));
  viewer.replaceChildren(head,tabs,body);show("Details");viewer.showModal();
}
function sortedSources(){return [...summary.sources].sort((a,b)=>b.relevant_vacancies-a.relevant_vacancies);}
function sources(){
  const rows=sortedSources(),top=rows[0],c=summary.counts;
  view.replaceChildren(stats([["Sources",rows.length,"All feeds scanned"],["Suitable",c.relevant_vacancies,"Across all sources"],
    ["Exclusive matches",c.exclusive_relevant_vacancies,"Found in a single feed"],["Repeated mentions",c.duplicates,"Within and across feeds"]]),
    box("panel",box("section-title",node("h2","Incremental coverage"),uiButton("Compare overlap →",()=>go("overlap"),"flat")),
      table(["Source","Posts","Distinct roles","Suitable","Exclusive roles","Suitable lost if removed"],rows.map(s=>
        [node("b",s.source_name),s.total_posts,s.unique_vacancies,pill(s.relevant_vacancies,"suitable"),s.exclusive_vacancies,s.lost]))),
    box("explain",top.source_name+" contains "+top.relevant_vacancies+" suitable roles. Removing it alone would lose "+top.lost+
      " of them. These are single-source simulations. Combined losses can be larger."));
}
function overlap(){
  const feeds=sortedSources(),out=box("explain");
  const data=feeds.map((a,i)=>[a.source_name,...feeds.map((b,j)=>{
    if(i===j)return "—";
    const pair=summary.pairs.find(p=>[p.source_a,p.source_b].includes(a.source_id)&&[p.source_a,p.source_b].includes(b.source_id));
    const btn=uiButton(Math.round(pair.jaccard*100)+"%",()=>{out.textContent=a.source_name+" and "+b.source_name+
      " share "+pair.common_vacancies+(pair.common_vacancies===1?" role, including ":" roles, including ")+pair.common_relevant_vacancies+" suitable. The union contains "+
      (a.unique_vacancies+b.unique_vacancies-pair.common_vacancies)+" distinct roles.";});
    btn.style.background="rgba(40,105,211,"+Math.min(.65,.04+pair.jaccard*2.2)+")";
    return btn;
  })]);
  const t=table(["Jaccard",...feeds.map(s=>s.source_name)],data);t.className="matrix";
  view.replaceChildren(box("panel pad",node("h2","Shared vacancies as a share of the union"),
    node("small","Darker cells indicate greater overlap. Percentages are rounded."),t),out,
    box("panel pad",node("h2","Reposts within each feed"),bars(feeds.map(s=>[s.source_name,s.internal_duplicates]))));
  t.querySelector("button").click();
}
function processing(){
  const s=summary;
  view.replaceChildren(stats([["Input posts",s.counts.total_posts,"Stored as revisions"],["Distinct analyses",s.analyses,"Reused across reposts"],
    ["Batches",s.batches.length,"Including recovery"],["Retried items",s.retries,"Deliberately omitted ID"]]),
    box("split",box("panel wide",box("section-title",node("h2","Batch history")),
      table(["Batch","Items","Retries","Result"],s.batches.map((b,i)=>[String(i+1).padStart(2,"0"),b.item_count,b.retry_count,pill(cap(b.state),b.state)]))),
    box("panel pad",node("h2","Processing path"),bars([["Posts",s.counts.total_posts],["Tasks",s.tasks],["Distinct roles",s.counts.unique_vacancies],["Suitable",s.counts.relevant_vacancies]]),
      box("explain","The fixture backend omits one result in the first batch. Validation keeps successful items and schedules only the missing ID again."),
      box("explain","No network model was used. Counts come from SQLite tasks, requests and assessments. Reset to replay this run."))));
}
async function go(target){
  clearTimeout(timer);
  if(target!==tab)offset=0;
  tab=target;const token=++epoch;
  $("heading").textContent=pages[tab][0];$("intro").textContent=pages[tab][1];
  for(const b of document.querySelectorAll("[data-tab]"))b.setAttribute("aria-pressed",b.dataset.tab===tab);
  $("filters").hidden=tab!=="vacancies";
  $("actions").replaceChildren();
  if(tab==="overview"){
    $("actions").append(uiButton("Review vacancies →",()=>{clearFilters();go("vacancies");},"primary"));
    const data=await api("vacancies?limit=4");if(token===epoch)overview(data.items);
  }else if(tab==="vacancies"){
    $("actions").append(uiButton("Row density",()=>{document.body.classList.toggle("compact");preferences();}));
    const params=new URLSearchParams({limit:12,offset});inputs.forEach(id=>params.set(id,$(id).value));
    const data=await api("vacancies?"+params);if(token===epoch)list(data);
  }else ({sources,overlap,processing})[tab]();
}
for(const b of document.querySelectorAll("[data-tab]"))b.onclick=()=>go(b.dataset.tab);
$("reset").onclick=async()=>{
  if(!confirm("Discard demo reviews, notes and table preferences and run screening again?"))return;
  $("reset").disabled=true;
  await api("reset",{});localStorage.removeItem("showcase-grid");location.reload();
};
api("dashboard").then(data=>{summary=data;go("overview");});
