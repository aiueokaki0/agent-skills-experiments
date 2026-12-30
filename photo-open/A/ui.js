"use strict";
const $ = s => document.querySelector(s);
const dialog = $("dialog");
const node = (tag, text, cls) => {
  const n = document.createElement(tag);
  if (text != null) n.textContent = text;
  if (cls) n.className = cls;
  return n;
};
function button(text, click, cls) {
  const b = node("button", text, cls);
  b.onclick = click;
  return b;
}
const fmt = n => n.toLocaleString("ja-JP");
function bytes(n) {
  let i=0;
  while (n>=1024 && i<4) { n/=1024; i++; }
  return fmt(Math.round(n*10)/10)+" "+["B","KB","MB","GB","TB"][i];
}
let state, groups=[], filter="all", page=0, pending=false;
const chosen = new Set(), byId = new Map(), pageSize=12;
const matches = g => filter==="all" || g[filter];
const total = items => items.reduce((s,p)=>s+p.bytes,0);
const chosenItems = () => [...chosen].map(i=>byId.get(i));
function message(text, error=false) {
  $("#message").textContent=text || "";
  $("#message").className=error?"error":"";
}
function busy(on) {
  $("#results").hidden = on || !state?.groups;
  $("#busy").hidden = !on;
  $("footer").hidden = on || !chosen.size;
  for (const s of ["#history","#scan","#level"]) $(s).disabled=on;
}
async function refresh() {
  try {
    const r=await fetch("/state");
    if (!r.ok) throw Error();
    state=await r.json();
    $("#root").textContent=state.root;
    $("#level").value=state.level;
    busy(state.busy);
    if (state.busy) {
      $("#stage").textContent=state.stage+(state.count?"　"+fmt(state.count)+" 枚":"");
      $("#cancel").hidden=!state.canStop;
      setTimeout(refresh,550);
      return;
    }
    message(state.error || state.note, !!state.error);
    chosen.clear(); byId.clear(); page=0; filter="all";
    $("#history").disabled=!state.groups;
    $("#history").textContent="保留箱　"+fmt((state.batches||[]).reduce((s,b)=>s+b.count,0));
    if (!state.groups) return;
    groups=state.groups.map((sets,index)=>{
      const items=sets.flat();
      sets.forEach((set,ix)=>set.forEach(p=>{byId.set(p.id,p);p.setIndex=ix;}));
      return {index,sets,items,keeper:items[0],exact:sets.some(set=>set.length>1),similar:sets.length>1};
    });
    const copies=[...byId.values()].filter(p=>p.duplicate);
    const metrics=[["解析した写真",fmt(state.count)+" 枚",bytes(state.total)],
      ["整理候補",fmt(groups.length)+" 組",fmt(byId.size)+" 枚"],
      ["完全一致の余分な分",bytes(total(copies)),fmt(copies.length)+" 枚"]];
    $("#stats").replaceChildren(...metrics.map(([k,v,t])=>{
      const n=node("div"); n.append(node("span",k),node("strong",v),node("small",t)); return n;
    }));
    $("#summary").textContent="解析の詳細　画像比較不可 "+state.unsupported+" 枚 ／ エラー "+state.errorCount+" 件";
    $("#errors").replaceChildren(node("p","隠しフォルダ・リンク先など "+state.hidden+" 件、リンク等のファイル "+state.links+" 件、対象外形式・隠しファイル "+state.other+" 件を除外。展開できない画像は完全一致だけを調べます。エラーは先頭100件まで表示します。"),...state.errors.map(s=>node("div",s)));
    $("#auto").disabled=!copies.length;
    render();
  } catch(e) {
    busy(false);
    message("結果を読み込めません。起動した端末と接続を確認して、ページを再読み込みしてください。",true);
    console.error(e);
  }
}
async function run(action,data={}) {
  if(pending) return;
  pending=true;
  dialog.close();
  if(action!=="cancel") {
    busy(true); message(""); $("#stage").textContent="処理中"; $("#cancel").hidden=true;
  }
  try {
    const r=await fetch("/"+action,{method:"POST",headers:{"X-Key":$('meta[name=key]').content,"Content-Type":"application/json"},body:JSON.stringify({...data,token:state?.token})});
    if(!r.ok) throw Error((await r.json())||"再読み込みしてください");
    if(action!=="cancel") { window.scrollTo(0,0); await refresh(); }
  } catch(e) { busy(false); message("操作できませんでした。"+e.message,true); }
  finally { pending=false; }
}
function select(g,p,on) {
  if(p===g.keeper) return;
  if(on) chosen.add(p.id); else chosen.delete(p.id);
  update();
}
function update() {
  $("footer").hidden=!chosen.size;
  $("#selection").textContent=fmt(chosen.size)+" 枚を選択　"+bytes(total(chosenItems()));
  for(const card of document.querySelectorAll(".card")) {
    const on=chosen.has(+card.dataset.id);
    card.classList.toggle("selected",on);
    card.querySelector("input").checked=on;
  }
}
function thumb(p,large=false) {
  if(!p.size.length) return node("span","プレビューなし","missing");
  const im=node("img");
  im.alt=p.name; im.loading=large?"eager":"lazy"; im.decoding="async";
  im.onerror=()=>im.replaceWith(node("span","読み込み不可","missing"));
  im.src="/image/"+state.token+"/"+p.id+"/"+(large?"large":"small");
  return im;
}
function info(p) {
  const box=node("div",null,"info");
  box.append(node("strong",p.name),node("small",[p.size.join(" × "),bytes(p.bytes),"更新 "+p.date].filter(Boolean).join("　")));
  return box;
}
function setKeeper(g,p) {
  g.keeper=p; chosen.delete(p.id);
  render();
}
function card(g,p,label) {
  const n=node("article",null,"card");
  n.dataset.id=p.id;
  const b=button("",()=>compare(g,p),"thumb");
  b.title="大きく比較"; b.append(thumb(p),node("span",label,"badge"));
  const row=node("div",null,"row controls");
  const check=node("input"); check.type="checkbox"; check.disabled=p===g.keeper;
  check.onchange=()=>select(g,p,check.checked);
  const l=node("label"); l.append(check,p===g.keeper?"残す写真":"保留に選ぶ");
  row.append(l);
  if(p!==g.keeper) row.append(button("これを残す",()=>setKeeper(g,p),"right link"));
  n.append(b,info(p),row);
  return n;
}
function render() {
  const visible=groups.filter(matches);
  const list=$("#list"); list.replaceChildren();
  for(const b of document.querySelectorAll("[data-filter]")) {
    b.setAttribute("aria-pressed",String(b.dataset.filter===filter));
  }
  $("#tip").textContent="画像を押すと拡大比較できます。各組で画素数・容量の大きい写真を優先して「残す写真」にしています。同じ組で「完全一致」の番号が同じ写真はファイル内容が一致します。";
  if(!visible.length) list.append(node("p",state.count?"この条件の候補はありません。":"対象の写真が見つかりません。フォルダと解析の詳細を確認してください。","box"));
  for(const g of visible.slice(page*pageSize,(page+1)*pageSize)) {
    const box=node("section",null,"box");
    const h=node("div",null,"row heading");
    h.append(node("h2","グループ "+(g.index+1)),node("span",g.items.length+" 枚"));
    if(g.similar) h.append(node("span","似た写真","pill amber"));
    if(g.exact) h.append(node("span","完全一致あり","pill"));
    const grid=node("div",null,"grid");
    box.append(h,grid);
    let drawn=0;
    const more=button("続きを表示",append);
    function append() {
      let end=Math.min(drawn+24,g.items.length);
      while(drawn<end) {
        const p=g.items[drawn++];
        const ix=p.setIndex;
        const label=g.sets[ix].length>1?"完全一致 "+(ix+1):(p===g.items[0]?"比較の基準":"類似候補");
        grid.append(card(g,p,label));
      }
      more.hidden=drawn===g.items.length;
      if(grid.isConnected) update();
    }
    append(); box.append(more); list.append(box);
  }
  const pages=$("#pages"); pages.replaceChildren();
  if(visible.length>pageSize) {
    const change=d=>{page+=d;render();$(".tools").scrollIntoView();};
    const prev=button("前へ",()=>change(-1)), next=button("次へ",()=>change(1));
    prev.disabled=!page; next.disabled=(page+1)*pageSize>=visible.length;
    pages.append(prev,node("span",(page+1)+" / "+Math.ceil(visible.length/pageSize)),next);
  }
  update();
}
function modal(title) {
  $("#title").textContent=title;
  $("#content").replaceChildren(); $("#actions").replaceChildren();
  if(!dialog.open) dialog.showModal();
  dialog.scrollTop=0;
  return $("#content");
}
function compare(g,p) {
  const others=g.items.filter(x=>x!==g.keeper);
  if(p===g.keeper) p=others[0];
  const ix=others.indexOf(p);
  const content=modal("写真を比較　"+(ix+1)+" / "+others.length);
  const grid=node("div",null,"compare");
  for(const x of [g.keeper,p]) {
    const pane=node("div"), frame=node("div",null,"frame");
    frame.append(thumb(x,true)); pane.append(node("h3",x===g.keeper?"残す写真":"比較する写真"),frame,info(x));
    grid.append(pane);
  }
  content.append(grid);
  const zoom=button("拡大",()=>{zoom.textContent=grid.classList.toggle("zoom")?"全体表示":"拡大";});
  $("#actions").append(zoom);
  if(others.length>1) $("#actions").append(button("前へ",()=>compare(g,others[(ix+others.length-1)%others.length])),button("次へ",()=>compare(g,others[(ix+1)%others.length])));
  $("#actions").append(button("右を残す",()=>{setKeeper(g,p);dialog.close();},"right"),button(chosen.has(p.id)?"選択解除":"右を保留に選ぶ",()=>{select(g,p,!chosen.has(p.id));compare(g,p);},"primary"));
}
function review() {
  const items=chosenItems();
  const c=modal("保留箱に移動しますか？");
  c.append(node("h3",fmt(items.length)+" 枚　"+bytes(total(items))),node("p","ほかのページや絞り込みで選んだ分も含みます。移動先は写真フォルダ内の .hitokoma-hold です。保留中は空き容量が増えません。確認後、不要な写真はファイル管理画面から削除してください。"));
  const ul=node("ul");
  for(const p of items) ul.append(node("li",p.name+"　"+bytes(p.bytes)));
  c.append(ul);
  $("#actions").append(button("戻る",()=>dialog.close()),button(items.length+" 枚を移動",()=>run("move",{ids:items.map(p=>p.id)}),"primary right"));
}
$("#history").onclick=()=>{
  const c=modal("保留箱");
  c.append(node("p","保留場所　"+state.root+"/.hitokoma-hold"),node("p","保留中は容量を使用します。復元は移動単位です。同名ファイルは上書きしません。"));
  if(state.batches.length) c.append(node("h3","保留中　"+bytes(total(state.batches))),node("p","容量を空けるには対象の場所をコピーしてファイル管理画面で開き、files 内を確認します。不要と確定した分だけごみ箱に移し、バックアップを確認してからごみ箱を空にしてください。"));
  if(!state.batches.length) c.append(node("p","保留中の写真はありません。"));
  for(const b of state.batches) {
    const d=node("details");
    const copy=button("場所をコピー",async()=>{
      try {await navigator.clipboard.writeText(b.path); copy.textContent="コピーしました";}
      catch {copy.textContent="上のパスを手動でコピーしてください";}
    });
    d.append(node("summary",b.batch+"　"+b.count+" 枚　"+bytes(b.bytes)),node("p",b.path),copy,node("h3","保留中の写真"),...b.names.map(s=>node("div",s)));
    if(b.count>b.names.length) d.append(node("p","ほか "+(b.count-b.names.length)+" 枚"));
    d.append(button("元の場所に復元",()=>{
      if(confirm(b.count+" 枚を復元し、再解析します。現在の選択は解除されます。")) run("restore",{batch:b.batch});
    }));
    c.append(d);
  }
};
$("#auto").onclick=()=>{
  if(!confirm("全ページの完全一致から各1枚を残し、余分な分を選択します。現在の選択は置き換わります。よろしいですか？")) return;
  chosen.clear();
  for(const g of groups) for(const set of g.sets) {
    const keep=set.includes(g.keeper)?g.keeper:set[0];
    for(const p of set) if(p!==keep) chosen.add(p.id);
  }
  update();
};
$("#review").onclick=review;
$("#clear").onclick=()=>{chosen.clear();update();};
$("#close").onclick=()=>dialog.close();
$("#scan").onclick=()=>{
  if(!chosen.size||confirm("現在の選択を解除して再解析しますか？")) run("scan",{level:$("#level").value});
  else $("#level").value=state.level;
};
$("#level").onchange=$("#scan").onclick;
$("#cancel").onclick=()=>run("cancel");
for(const b of document.querySelectorAll("[data-filter]")) b.onclick=()=>{filter=b.dataset.filter;page=0;render();};
refresh();
