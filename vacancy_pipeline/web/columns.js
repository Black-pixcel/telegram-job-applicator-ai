// Stable names are stored on disk. Numeric positions only address the original cell arrays.
function gridModel(keys,names,defaults,initial,minimum,required,prefs,changed) {
  const layout=prefs.grid||{}, ids=keys.map((_,i)=>i);
  const valid=list=>Array.isArray(list)?[...new Set(list.map(k=>keys.indexOf(k)).filter(i=>i>=0))]:[];
  const order=valid(layout.order), hidden=new Set(valid(layout.hidden));
  const visible=order.filter(i=>!hidden.has(i));
  for(const i of defaults)if(!order.includes(i))visible.push(i);
  for(const i of required)if(!visible.includes(i))visible.push(i);
  const widths=keys.map((k,i)=>{
    const w=layout.widths?.[k];
    return Number.isInteger(w)&&w>=minimum[i]&&w<=1200?w:initial[i];
  });
  const clamp=(i,w)=>Math.max(minimum[i],Math.min(1200,Math.round(w)||initial[i]));
  function snapshot(){
    const rest=ids.filter(i=>!visible.includes(i));
    return {order:[...visible,...rest].map(i=>keys[i]),hidden:rest.map(i=>keys[i]),
            widths:Object.fromEntries(keys.map((k,i)=>[k,widths[i]]))};
  }
  function move(i,index){
    visible.splice(visible.indexOf(i),1);
    visible.splice(index,0,i);
    changed();
  }
  function menu(){
    const dialog=$("operation-dialog"), list=node("div",null,{id:"collection"});
    function fill(){
      list.replaceChildren();
      for(const i of [...visible,...ids.filter(i=>!visible.includes(i))]){
        const row=node("div",null,{class:"column-setting"});
        const label=node("label",names[i]),box=node("input",null,{type:"checkbox"});
        box.checked=visible.includes(i);
        box.disabled=required.includes(i)||box.checked&&visible.length===1;
        box.onchange=()=>{
          if(box.checked)visible.push(i);else visible.splice(visible.indexOf(i),1);
          changed();fill();
        };
        label.prepend(box);row.append(label);
        const pos=visible.indexOf(i);
        for(const dir of [-1,1]){
          const b=uiButton(dir<0?"←":"→",()=>{move(i,pos+dir);fill();});
          b.setAttribute("aria-label","Move "+names[i]+(dir<0?" left":" right"));
          b.disabled=pos<0||pos+dir<0||pos+dir>=visible.length;
          row.append(b);
        }
        const width=node("input",null,{type:"number",min:minimum[i],max:1200,"aria-label":"Width · "+names[i]});
        width.value=widths[i];
        width.onchange=()=>{width.value=widths[i]=clamp(i,+width.value);changed(true);};
        row.append(width);list.append(row);
      }
    }
    function reset(all){
      if(all)visible.splice(0,visible.length,...defaults);
      widths.splice(0,widths.length,...initial);changed();fill();
    }
    dialog.replaceChildren(node("h1","Columns"),list,uiButton("Restore defaults",()=>reset(true)),
      uiButton("Reset widths",()=>reset(false)),uiButton("Done",()=>dialog.close(),"primary"));
    fill();dialog.showModal();
  }
  function bind(th,i,resize){
    if(th.dataset.gridKey)return;
    th.dataset.gridKey=keys[i];
    const grip=node("span",null,{class:"resize-grip",title:"Drag to resize or double click to fit"});
    th.append(grip);
    let suppress=false;
    th.addEventListener("click",e=>{
      if(suppress||e.target===grip){e.stopImmediatePropagation();e.preventDefault();}
    },true);
    grip.ondblclick=e=>{
      e.preventDefault();
      const ctx=document.createElement("canvas").getContext("2d");
      ctx.font="14px system-ui";
      const cells=[...th.closest("table").rows].map(tr=>tr.cells[th.cellIndex]).filter(Boolean);
      widths[i]=clamp(i,Math.min(620,Math.max(...cells.map(c=>ctx.measureText(c.innerText.split("\n")
        .sort((a,b)=>b.length-a.length)[0]).width))+32));
      changed(true);
    };
    th.onpointerdown=e=>{
      if(e.button!==0||e.target.closest("input,select,a")||e.pointerType==="touch"&&e.target!==grip)return;
      const resizing=e.target===grip, start=e.clientX, original=widths[i],displayed=th.offsetWidth, table=th.closest("table");
      let drag=false, target=null, after=false, raf=0;
      const abort=new AbortController(), opts={signal:abort.signal};
      function clear(){target?.classList.remove("insert-before","insert-after");}
      function finish(ev){
        abort.abort();cancelAnimationFrame(raf);
        document.body.classList.remove("moving-grid","sizing-grid");th.classList.remove("moving-column");clear();
        if(!drag)return;
        suppress=true;
        setTimeout(()=>suppress=false,0);
        if(ev.type==="pointercancel"){widths[i]=original;resize();return;}
        if(resizing){changed(true);return;}
        if(!target||target===th)return;
        const dest=visible.indexOf(keys.indexOf(target.dataset.gridKey));
        if(dest>=0)move(i,dest+Number(after)-Number(visible.indexOf(i)<dest));
      }
      document.addEventListener("pointermove",ev=>{
        if(!drag&&Math.abs(ev.clientX-start)<(resizing?1:5))return;
        if(!drag){
          drag=true;th.setPointerCapture(e.pointerId);
          document.body.classList.add(resizing?"sizing-grid":"moving-grid");
          if(!resizing)th.classList.add("moving-column");
        }
        if(resizing){
          widths[i]=clamp(i,displayed+(ev.clientX-start)*100/zoom);
          if(!raf)raf=requestAnimationFrame(()=>{raf=0;resize();});
        }else{
          clear();
          const hit=document.elementFromPoint(ev.clientX,ev.clientY)?.closest("th[data-grid-key]");
          target=hit?.closest("table")===table?hit:null;
          if(target&&target!==th){
            const rect=target.getBoundingClientRect();
            after=ev.clientX>rect.left+rect.width/2;
            target.classList.add(after?"insert-after":"insert-before");
          }
        }
      },opts);
      for(const event of ["pointerup","pointercancel"])document.addEventListener(event,finish,opts);
    };
  }
  return {visible,widths,bind,menu,snapshot};
}
