'use strict'
const el = id => document.getElementById(id)
const bytes = n => n < 1024 ? n + ' B' : n < 1048576 ? (n/1024).toFixed(1)+' KiB' :
  n < 1073741824 ? (n/1048576).toFixed(1)+' MiB' : (n/1073741824).toFixed(2)+' GiB'
let groups = [], root = '', page = 0, stopped = false
const canvas = document.createElement('canvas')
canvas.width = canvas.height = 16
const context = canvas.getContext('2d', {willReadFrequently:true})
context.imageSmoothingQuality = 'high'

async function inspect(file, path) {
  if (file.size > 128*1024*1024) throw Error('128 MiB 超')
  const digest = await crypto.subtle.digest('SHA-256', await file.arrayBuffer())
  const sha256 = Array.from(new Uint8Array(digest), n => n.toString(16).padStart(2,'0')).join('')
  const url = URL.createObjectURL(file)
  try {
    const image = new Image()
    image.src = url
    await image.decode()
    context.fillStyle = '#fff'
    context.fillRect(0,0,16,16)
    context.drawImage(image,0,0,16,16)
    return {file,path,sha256,size:file.size,width:image.naturalWidth,height:image.naturalHeight,
      sample:sample(context.getImageData(0,0,16,16).data)}
  } finally { URL.revokeObjectURL(url) }
}

el('choose').onclick = () => {
  if (groups.some(g => g.items.some(p => p.selected)) && !confirm('新しく調べると選択は消えます。続けますか？')) return
  el('input').value = ''
  el('input').click()
}
el('stop').onclick = () => { stopped = true }

el('input').onchange = async event => {
  const files = Array.from(event.target.files).filter(file =>
    !file.webkitRelativePath.split('/').some(part => part.startsWith('.photo-hold-')))
  if (!files.length) {
    clearGallery()
    groups = []
    el('result').hidden = el('warnings').hidden = true
    el('status').textContent = '調べられるファイルがありません。退避フォルダーは対象外です。'
    return
  }
  stopped = false
  groups = []
  clearGallery()
  el('result').hidden = el('warnings').hidden = true
  el('choose').disabled = true
  el('meter').hidden = el('stop').hidden = false
  el('meter').max = files.length
  el('meter').value = 0
  const photos = [], skipped = []
  root = files[0].webkitRelativePath.split('/')[0]
  try {
    if (!root || !window.crypto?.subtle) throw Error('パソコンの Chrome または Edge で開いてください。')
    for (const file of files) {
      if (stopped) break
      const path = file.webkitRelativePath.slice(root.length+1)
      if (!/\.(jpe?g|png|webp|avif|bmp)$/i.test(path)) {
        skipped.push(path + '　対象外の形式')
      } else {
        try { photos.push(await inspect(file,path)) }
        catch (e) { skipped.push(path + '　読み込み不可　' + e.message) }
      }
      el('meter').value++
      el('status').textContent = root+'　確認中 '+el('meter').value+' / '+files.length
      if (el('meter').value % 100 === 0) await new Promise(resolve => setTimeout(resolve,0))
    }
    if (stopped) { el('status').textContent = '中止しました。写真に変更はありません。'; return }
    groups = classify(photos)
    el('status').textContent = root+'　'+photos.length+' 枚を確認。'+(groups.length ? '' : '候補はありません。')
    if (skipped.length) {
      el('warnings').hidden = false
      el('warnings').querySelector('summary').textContent = '対象外・読み込み不可 '+skipped.length+' 件'
      el('warnings').querySelector('pre').textContent = skipped.join('\n')
    }
    if (!groups.length) return
    el('result').hidden = false
    const copies = photos.filter(p => p.copy)
    el('summary').textContent = groups.length+' 組　完全一致の余分な分 '+copies.length+' 枚 ・ '+bytes(copies.reduce((s,p)=>s+p.size,0))
    el('filter').value = 'all'
    page = 0
    render()
  } catch (error) { el('status').textContent = '解析を完了できませんでした。'+error.message }
  finally { el('choose').disabled = false; el('meter').hidden = el('stop').hidden = true }
}

function clearGallery() {
  for (const img of el('gallery').querySelectorAll('img')) URL.revokeObjectURL(img.src)
  el('gallery').replaceChildren()
}

function append(parent, tag, text) {
  const node = document.createElement(tag)
  node.textContent = text || ''
  parent.append(node)
  return node
}

function total() {
  let count = 0, size = 0
  for (const group of groups) for (const p of group.items) {
    if (p.selected) { count++; size += p.size }
  }
  el('total').textContent = '退避予定　'+count+' 枚 ・ '+bytes(size)
  el('save').disabled = !count
}

function card(grid, group, p) {
  const figure = append(grid,'figure')
  const button = append(figure,'button')
  button.className = 'thumb'
  const img = append(button,'img')
  img.alt = p.path+' を拡大'
  img.loading = 'lazy'
  img.src = URL.createObjectURL(p.file)
  button.onclick = () => {
    el('preview').querySelector('img').src = img.src
    el('preview').querySelector('p').textContent = p.path
    el('preview').showModal()
  }
  const badge = (p === group.items[0] ? '残す候補　' : '') + (p.identical ? '完全一致 '+p.sha256.slice(0,8) : '')
  append(figure,'figcaption',badge+'\n'+p.path+'\n'+p.width+' × '+p.height+'　'+bytes(p.size))
  const label = append(figure,'label')
  const box = append(label,'input')
  box.type = 'checkbox'
  box.checked = !!p.selected
  label.append(' 退避する')
  box.onchange = () => {
    if (box.checked && group.items.every(other => other === p || other.selected)) {
      box.checked = false
      alert('各組に1枚は残してください。残す写真のチェックを先に外してください。')
      return
    }
    p.selected = box.checked
    total()
  }
}

function render() {
  clearGallery()
  const filter = el('filter').value
  const visible = groups.filter(g => filter === 'all' || (filter === 'similar' && g.similar) ||
    (filter === 'exact' && !g.similar) || (filter === 'chosen' && g.items.some(p=>p.selected)))
  const pages = Math.max(1,Math.ceil(visible.length/8))
  page = Math.min(page,pages-1)
  el('page').textContent = (page+1)+' / '+pages+'　計 '+visible.length+' 組'
  el('prev').disabled = !page
  el('next').disabled = page+1 >= pages
  for (const group of visible.slice(page*8,page*8+8)) {
    const article = append(el('gallery'),'article')
    append(article,'h2',(group.similar ? '似た写真' : '完全一致')+'　'+group.items.length+' 枚')
    const grid = append(article,'div')
    grid.className = 'grid'
    let shown = 0
    const more = append(article,'button','さらに表示')
    more.onclick = () => {
      for (const p of group.items.slice(shown,shown+24)) card(grid,group,p)
      shown += 24
      more.hidden = shown >= group.items.length
    }
    more.onclick()
  }
  total()
}

el('close').onclick = () => el('preview').close()
el('filter').onchange = () => { page = 0; render() }
el('prev').onclick = () => { page--; render(); el('result').scrollIntoView() }
el('next').onclick = () => { page++; render(); el('result').scrollIntoView() }
function selectCopies(enabled) {
  for (const group of groups) for (const p of group.items) p.selected = enabled && p.copy
  render()
}
el('auto').onclick = () => {
  if (confirm('全ページの選択を置き換えます。完全一致の写真はそれぞれ1枚残します。')) selectCopies(true)
}
el('clear').onclick = () => selectCopies(false)
el('save').onclick = () => {
  const plan = planFor(groups,root)
  if (!plan.groups.length) return
  const link = document.createElement('a')
  link.href = URL.createObjectURL(new Blob([JSON.stringify(plan,null,2)],{type:'application/json'}))
  link.download = 'selection.json'
  link.click()
  setTimeout(()=>URL.revokeObjectURL(link.href),30000)
}
