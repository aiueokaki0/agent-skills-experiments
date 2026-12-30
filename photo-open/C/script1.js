"use strict";
const data=JSON.parse(document.getElementById("data").textContent);
const $=id=>document.getElementById(id);
const selected=new Set();
const all=data.groups.flat();
const bytes=n=>n<1024?n+" B":n<1048576?(n/1024).toFixed(1)+" KiB":n<1073741824?(n/1048576).toFixed(1)+" MiB":(n/1073741824).toFixed(2)+" GiB";
function node(tag,text){
 const n=document.createElement(tag);
 if(text!==undefined)n.textContent=text;
 return n;
}
function update(){
 let total=0;
 for(const r of all)if(selected.has(r.id))total+=r.size;
 $("sum").textContent="退避の選択　"+selected.size+" 枚　"+bytes(total);
 $("save").disabled=$("clear").disabled=!selected.size;
}
function copies(){
 selected.clear();
 for(const r of all)if(r.copy)selected.add(r.id);
}
function choose(g,r,checked){
 if(checked && g.every(x=>x===r || selected.has(x.id)))return false;
 if(checked)selected.add(r.id);else selected.delete(r.id);
 return true;
}
function card(g,r,j,first){
 const c=node("article"),link=node("a"),img=node("img");
 link.href=r.url;link.target="_blank";link.rel="noopener noreferrer";
 img.loading="lazy";img.src=r.thumb||r.url;img.alt="元画像を開く　"+r.path;
 link.append(img);c.append(link);
 const info=node("div");
 info.append(node("b",j===0?"比較の基準":r.copy?"写真 "+first.get(r.family)+" と完全一致":"基準と類似・要確認"),
 node("br"),node("small",r.w+" × "+r.h+"　"+bytes(r.size)),node("br"),node("bdi",r.path));
 const label=node("label"),box=node("input");
 box.type="checkbox";box.checked=selected.has(r.id);
 c.classList.toggle("picked",box.checked);
 box.onchange=()=>{
  if(!choose(g,r,box.checked)){
   box.checked=false;alert("この組には最低1枚残してください。");return;
  }
  c.classList.toggle("picked",box.checked);update();
 };
 label.append(box," 写真 "+(j+1)+" を退避");c.append(info,label);
 return c;
}
let visible=[],offset=0;
function more(){
 const until=Math.min(visible.length,offset+10);
 for(;offset<until;offset++){
  const g=visible[offset],first=new Map(),grid=node("div");
  grid.className="grid";
  $("groups").append(node("h2","組 "+g[0].id.split("-")[0]+"　·　"+g.length+" 枚"),grid);
  g.forEach((r,j)=>{if(!r.copy)first.set(r.family,j+1);grid.append(card(g,r,j,first));});
 }
 $("next").hidden=offset>=visible.length;
 $("showing").textContent=offset+" / "+visible.length+" 組を表示";
}
function render(){
 const v=$("filter").value;
 visible=data.groups.filter(g=>v==="all" || (v==="near" && g.slice(1).some(x=>!x.copy))
  || (v==="exact" && g.some(x=>x.copy)) || (v==="selected" && g.some(x=>selected.has(x.id))));
 offset=0;$("groups").replaceChildren();
 if(!visible.length)$("groups").append(node("p",data.count?"該当する組はありません。":"読み込める写真がありません。形式とフォルダを確認してください。"));
 more();update();
}
$("stats").textContent="読み込み "+data.count.toLocaleString()+" 枚　／　候補 "+data.groups.length.toLocaleString()+" 組　／　完全一致の余分 "+bytes(all.reduce((n,r)=>n+(r.copy?r.size:0),0))+"　／　"+(data.limit<0?"完全一致のみ":"類似の許容差 "+data.limit);
if(data.errors.length){
 $("warnings").hidden=false;$("warningTitle").textContent="読み込めなかった項目 "+data.errors.length+" 件";
 for(const error of data.errors)$("issues").append(node("li",error));
}
$("exact").disabled=!all.some(r=>r.copy);
$("exact").onclick=()=>{
 if(selected.size&&!confirm("今の選択を全組の完全一致の余分だけに置き換えますか？"))return;
 copies();render();
};
$("clear").onclick=()=>{selected.clear();render();};
$("filter").onchange=render;$("next").onclick=more;
$("save").onclick=()=>{
 const a=node("a");
 a.href=URL.createObjectURL(new Blob([JSON.stringify({run:data.run,ids:[...selected]})],{type:"application/json"}));
 a.download="selection.json";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),10000);
};
render();
