'use strict'

function sample(rgba) {
  var rgb = new Uint8Array(768)
  var sum = [0, 0, 0], low = 255, high = 0
  for (var i = 0; i < 256; i++) {
    for (var c = 0; c < 3; c++) {
      var v = rgba[i * 4 + c]
      rgb[i * 3 + c] = v
      sum[c] += v
    }
    var light = (rgba[i*4] + 2*rgba[i*4+1] + rgba[i*4+2]) / 4
    low = Math.min(low, light)
    high = Math.max(high, light)
  }
  return {rgb:rgb, mean:sum.map(function(x){return Math.floor(x / 256)}), range:high-low}
}

function distance(a, b) {
  if (Math.abs(Math.log(a.width * b.height / (a.height * b.width))) > 0.055) return Infinity
  var total = 0, peak = 0
  for (var i = 0; i < 768; i++) {
    var diff = Math.abs(a.sample.rgb[i] - b.sample.rgb[i])
    total += diff
    peak = Math.max(peak, diff)
    if (total > 768 * 12 || peak > 85) return Infinity
  }
  return total / 768
}

function classify(photos) {
  var byHash = Object.create(null), buckets = Object.create(null), groups = []
  photos.slice().sort(function(a,b){
    return b.width*b.height - a.width*a.height || b.size-a.size || a.path.localeCompare(b.path)
  }).forEach(function(p){
    if (!byHash[p.sha256]) byHash[p.sha256] = []
    var family = byHash[p.sha256]
    p.copy = family.length > 0
    family.push(p)
  })
  Object.keys(byHash).forEach(function(hash){
    var family = byHash[hash], p = family[0]
    var bins = p.sample.mean.map(function(v){return Math.floor(v / 24)})
    var best = null, score = Infinity
    if (p.sample.range >= 20) {
      for (var r = bins[0]-1; r <= bins[0]+1; r++)
        for (var g = bins[1]-1; g <= bins[1]+1; g++)
          for (var b = bins[2]-1; b <= bins[2]+1; b++) {
            var candidates = buckets[[r,g,b]]
            if (!candidates) continue
            for (var i = 0; i < candidates.length; i++) {
              var d = distance(p, candidates[i].items[0])
              if (d < score) {
                best = candidates[i]
                score = d
              }
            }
          }
    }
    if (!best) {
      best = {items:[], similar:false, bytes:0}
      groups.push(best)
      if (p.sample.range >= 20) {
        if (!buckets[bins]) buckets[bins] = []
        buckets[bins].push(best)
      }
    } else best.similar = true
    family.forEach(function(item){
      if (best.items.length) best.bytes += item.size
      item.identical = family.length > 1
      best.items.push(item)
    })
  })
  return groups.filter(function(g){return g.items.length > 1}).sort(function(a,b){return b.bytes-a.bytes})
}

function planFor(groups, root) {
  function record(p) { return {path:p.path, size:p.size, sha256:p.sha256} }
  var plan = {version:1, root:root, groups:[]}
  groups.forEach(function(group){
    var move = group.items.filter(function(p){return p.selected})
    if (!move.length) return
    var kept = group.items.filter(function(p){return !p.selected})
    if (!kept.length) throw Error('各組に少なくとも1枚残してください。')
    plan.groups.push({keep:kept.map(record), move:move.map(record)})
  })
  return plan
}
