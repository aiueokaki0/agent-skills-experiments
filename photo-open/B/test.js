function photo(name, digest, tone, size) {
  var pixels = []
  for (var i = 0; i < 256; i++) {
    var v = tone + (i % 16 < 7 ? 40 : 0)
    pixels.push(v, v, v, 255)
  }
  return {path:name, sha256:digest, size:size, width:size, height:size, sample:sample(pixels)}
}
function check(value, reason) {
  if (!value) throw Error(reason)
}
var photos = [photo('a','a',10,12), photo('b','a',10,12), photo('c','c',16,14),
              photo('d','d',151,10), photo('e','d',151,10), photo('f','f',70,10)]
var groups = classify(photos)
check(groups.length === 2, 'unrelated image grouped')
var near = groups.filter(function(g){return g.similar})[0]
check(near.items.length === 3 && near.items[0].path === 'c', 'quality ordering')
check(near.items[2].copy && !near.items[1].copy, 'duplicate inside visual group')
check(groups.filter(function(g){return !g.similar})[0].items.length === 2, 'exact group')
check(classify([photo('a','a',1,10),photo('b','b',11,10),photo('c','c',21,10)])[0].items.length === 2, 'transitive chain')
check(classify([]).length === 0, 'empty')
near.items[2].selected = true
var plan = planFor(groups,'photos')
check(plan.groups.length === 1 && plan.groups[0].move[0].path === 'b', 'selection')
near.items.forEach(function(p){p.selected=true})
var refused = false
try { planFor(groups, 'photos') } catch(e) { refused=true }
check(refused,'last image')
'OK'
