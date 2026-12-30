(function () {
  'use strict';
  function el(id) { return document.getElementById(id); }
  function node(tag, text, cls) {
    var n = document.createElement(tag);
    if (text !== undefined) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  }
  function pad(n) { return ('0' + n).slice(-2); }
  function time(n) { return pad(Math.floor(n / 60)) + ':' + pad(n % 60); }
  function range(b) { return time(b.start) + '–' + time(b.end); }
  function option(id, text, value) { el(id).add(new Option(text, value)); }
  var suggestion, state, mine = false, selected, sequence = 0, saving = false, device;
  var day = el('day'), modal = el('modal'), content = el('content');
  try {
    device = localStorage.getItem('roomDevice');
    if (!device) {
      var bytes = crypto.getRandomValues(new Uint8Array(32));
      device = Array.prototype.map.call(bytes, function (b) {
        return ('0' + b.toString(16)).slice(-2);
      }).join('');
      localStorage.setItem('roomDevice', device);
    }
  } catch (err) {
    el('notice').textContent = 'このサイトでブラウザの保存機能を有効にしてください。';
    return;
  }
  function api(path, data) {
    var opts = {headers: {'X-Device': device}};
    if (data) {
      opts.method = 'POST';
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(data);
    }
    return fetch(path, opts).then(function (r) {
      return r.json().then(function (result) {
        if (!r.ok) throw new Error(result.error);
        return result;
      });
    });
  }
  function room(id) {
    return state.rooms.filter(function (r) { return r.id === id; })[0] ||
      {name:'登録終了', capacity:0};
  }
  function future(d, t) {
    return d > state.today || (d === state.today && t > state.minute);
  }
  function reset() {
    el('feature').value = el('count').value = el('from').value = '';
    el('duration').value = '60';
    el('duration').disabled = true;
  }
  function load(message) {
    var current = ++sequence;
    el('notice').textContent = message || '';
    el('add').disabled = true;
    content.textContent = '';
    el('summary').textContent = '読み込み中…';
    el('hint').textContent = '';
    el('tools').hidden = mine;
    el('board').setAttribute('aria-pressed', String(!mine));
    el('mine').setAttribute('aria-pressed', String(mine));
    el('heading').textContent = mine ? '自分の予約' : '会議室予約';
    api('/api?day=' + (mine ? 'mine' : day.value)).then(function (s) {
      if (sequence !== current) return;
      state = s;
      if (!day.value) day.value = s.today;
      var feature = el('feature').value, seen = [];
      el('feature').options.length = 1;
      el('room').options.length = 0;
      s.rooms.forEach(function (r) {
        option('room', r.floor + ' ' + r.name + '（' + r.capacity + '名）', r.id);
        r.equipment.forEach(function (e) {
          if (seen.indexOf(e) < 0) { option('feature', e, e); seen.push(e); }
        });
      });
      el('feature').value = feature;
      el('add').disabled = false;
      render();
    }).catch(function () {
      if (sequence !== current) return;
      el('summary').textContent = '読み込めませんでした。更新してください。';
    });
  }
  function render() {
    if (!state || el('add').disabled) return;
    content.textContent = '';
    suggestion = null;
    if (mine) {
      el('summary').textContent = '進行中・今後の予約　' + state.bookings.length + '件';
      state.bookings.forEach(function (b) {
        var button = node('button', b.day + '　' + range(b) + '　' + room(b.room).name, 'booking');
        button.appendChild(node('span', (b.series ? '毎週 ・ ' : '') + b.title + '　' + b.name + ' ・ ' + b.people + '名'));
        button.onclick = function () { openForm(b); };
        content.appendChild(button);
      });
      if (!state.bookings.length) content.appendChild(node('p', '予約はありません。', 'empty'));
      el('hint').textContent = 'このブラウザで予約した分を表示します。開始前の予約を開くと、その回の変更・取消や複数回の一括変更ができます。';
      return;
    }
    el('weekday').textContent = '日月火水木金土'[new Date(day.value).getUTCDay()] + '曜';
    var filter = el('from').value !== '', start = Number(el('from').value);
    var end = start + Number(el('duration').value), feature = el('feature').value;
    var scroll = node('div', undefined, 'scroll'), table = node('table');
    var row = table.createTHead().insertRow();
    row.appendChild(node('th', '会議室 / 定員'));
    for (var h = 8; h < 20; h++) {
      var th = node('th', time(h * 60));
      th.colSpan = 2;
      row.appendChild(th);
    }
    var body = table.createTBody(), count = 0;
    state.rooms.forEach(function (r) {
      if (r.capacity < Number(el('count').value) || (feature && r.equipment.indexOf(feature) < 0)) return;
      var list = state.bookings.filter(function (b) { return b.room === r.id; });
      if (filter && (end > 1200 || !future(day.value, start) ||
          list.some(function (b) { return b.start < end && b.end > start; }))) return;
      count++;
      var tr = body.insertRow(), label = node('th');
      label.appendChild(node('strong', r.name));
      label.appendChild(document.createTextNode(r.floor + ' ・ ' + r.capacity + '名'));
      label.appendChild(node('span', r.equipment.join(' / ')));
      tr.appendChild(label);
      for (var t = 480; t < 1200;) {
        var booking = list.filter(function (b) { return b.start === t; })[0];
        var chosen = filter && t === start;
        var until = booking ? booking.end : chosen ? end : t + 30;
        if (!booking && future(day.value, t) && (!filter || chosen) &&
            (!suggestion || suggestion.start > t)) {
          suggestion = {room:r.id, start:t, end:until};
        }
        var cell = tr.insertCell();
        cell.colSpan = (until - t) / 30;
        if (booking || future(day.value, t)) {
          var btn = node('button', booking ? booking.title : '＋',
            booking ? (booking.mine ? 'own' : 'busy') : (chosen ? 'free chosen' : 'free'));
          btn.title = r.name + ' ' + time(t) + '–' + time(until) +
            (booking ? ' ' + booking.title + ' / ' + booking.name : ' 予約する');
          btn.setAttribute('aria-label', btn.title);
          btn.onclick = openForm.bind(null, booking, r.id, t, until);
          cell.appendChild(btn);
        } else cell.className = 'past';
        t = until;
      }
    });
    el('summary').textContent = '会議室　' + count + ' / ' + state.rooms.length + '室';
    if (!count) {
      content.appendChild(node('p', '条件に合う会議室がありません。日付や時間、人数を変更してください。', 'empty'));
      return;
    }
    scroll.appendChild(table);
    content.appendChild(scroll);
    scroll.scrollLeft = Math.max(0, ((filter ? start : day.value === state.today ? state.minute : 480) - 510)
      / 720 * (table.offsetWidth - labelWidth(table)));
    el('hint').textContent = '空き枠を選んで予約できます。緑は自分の予約、青は他の予約、斜線は受付終了です。横にスクロールして時間を確認できます。';
  }
  function labelWidth(table) { return table.rows[0].cells[0].offsetWidth; }
  function updateEnd() {
    var old = Number(el('end').value), first = Number(el('start').value) + 30;
    el('end').options.length = 0;
    for (var t = first; t <= 1200; t += 30) option('end', time(t), t);
    el('end').value = String(Math.max(first, old));
  }
  function capacity() { el('people').max = room(el('room').value).capacity; }
  var choices = [];
  function checkedDays(checked) {
    return choices.filter(function (box) { return box.checked === checked; })
      .map(function (box) { return box.value; });
  }
  function updateTotal() {
    var days = checkedDays(true);
    el('frequency').textContent = days.length ?
      days[0] + ' 〜 ' + days[days.length - 1] + '（全' + days.length + '回）' :
      '予約日を1日以上選んでください。';
    el('save').textContent = days.length + '件を予約';
    el('save').disabled = saving || !days.length;
  }
  function preview(resetDays) {
    var weeks = Number(el('weeks').value), first = el('date').value;
    var skip = resetDays ? [] : checkedDays(false);
    choices = [];
    el('dates').textContent = '';
    el('preview').hidden = true;
    el('save').disabled = saving;
    el('save').textContent = selected ? '変更を保存' : '予約を確定';
    el('error').textContent = '';
    if (selected || weeks === 1 || !first) return;
    if (first.length !== 10 || shift(first, (weeks - 1) * 7).charAt(0) === '+') {
      el('error').textContent = '最終回が日付の範囲を超えます。';
      el('save').disabled = true;
      return;
    }
    var weekday = '日月火水木金土'[new Date(first).getUTCDay()];
    for (var i = 0; i < weeks; i++) {
      var label = node('label'), box = node('input');
      box.type = 'checkbox';
      box.value = shift(first, i * 7);
      box.checked = skip.indexOf(box.value) < 0;
      box.onchange = updateTotal;
      choices.push(box);
      label.appendChild(box);
      label.appendChild(document.createTextNode(box.value + ' (' + weekday + ')'));
      el('dates').appendChild(label);
    }
    el('preview').hidden = false;
    updateTotal();
  }
  for (var n = 2; n <= 52; n++) option('weeks', '毎週 ・ 初回を含む' + n + '回', n);
  el('weeks').onchange = function () { preview(false); };
  el('date').onchange = function () { preview(true); };
  function openForm(b, id, start, end) {
    selected = b;
    var editable = !b || (b.mine && future(b.day, b.start));
    var d = mine ? state.today : day.value;
    if (!b && !id) {
      if (d < state.today) d = state.today;
      start = !mine && el('from').value ? Number(el('from').value) : 480;
      if (!future(d, start)) start = Math.ceil((state.minute + 1) / 30) * 30;
      if (start >= 1200) { d = shift(d, 1); start = 480; }
      end = Math.min(1200, start + (!mine && el('from').value ? Number(el('duration').value) : 30));
      var candidates = state.rooms.filter(function (r) {
        return mine || (r.capacity >= Number(el('count').value) &&
          (!el('feature').value || r.equipment.indexOf(el('feature').value) >= 0));
      });
      id = (candidates[0] || state.rooms[0]).id;
    }
    el('fields').disabled = !editable;
    el('save').hidden = !editable;
    el('cancel').hidden = !b || !editable;
    el('batchOpen').hidden = !b || !editable || !mine;
    el('caption').textContent = !b ? '新しい予約' : editable ? '予約の変更' : '予約の詳細';
    el('policy').textContent = editable ? '代理予約などで別室を同時に予約できます。同じ部屋の重複はできません。予約内容は全員に表示されます。変更・取消はこのブラウザで開始前まで可能です。' : '予約者が予約したブラウザで開始前まで変更・取消できます。';
    if (editable && b && !mine) el('policy').textContent += ' 一括変更は「自分の予約」から行えます。';
    el('error').textContent = '';
    el('date').min = state.today;
    el('date').value = b ? b.day : d;
    el('repeat').hidden = !!b;
    el('weeks').value = '1';
    preview(true);
    el('room').value = b ? b.room : id;
    el('start').value = String(b ? b.start : start);
    updateEnd();
    el('end').value = String(b ? b.end : end);
    el('name').value = b ? b.name : '';
    el('title').value = b ? b.title : '';
    el('people').value = b ? b.people : (!mine && el('count').value || 1);
    capacity();
    modal.showModal();
  }
  function save(cancel) {
    if (saving || (!cancel && el('save').disabled)) return;
    var data = {action:cancel ? 'cancel' : selected ? 'edit' : 'add', day:el('date').value};
    if (selected) { data.id = selected.id; data.version = selected.version; }
    else if (Number(el('weeks').value) > 1) {
      data.weeks = Number(el('weeks').value);
      data.skip = checkedDays(false);
    }
    ['start','end','people'].forEach(function (k) { data[k] = Number(el(k).value); });
    ['name','title','room'].forEach(function (k) { data[k] = el(k).value; });
    saving = el('save').disabled = el('cancel').disabled = el('close').disabled = true;
    el('fields').disabled = true;
    el('batchOpen').disabled = true;
    api('/api', data).then(function (result) {
      modal.close();
      if (!cancel) day.value = data.weeks ? result.days[0] : data.day;
      reset();
      if (data.weeks) {
        load(result.days.length + '件を予約しました。「自分の予約」で各回を確認できます。');
        return;
      }
      load(cancel ? '予約を取り消しました。' : selected ? '予約を変更しました。' : '予約しました。');
    }).catch(function (e) {
      el('error').textContent = e instanceof TypeError ? '通信に失敗しました。予約表を更新して確認してください。' : e.message;
    }).then(function () {
      el('fields').disabled = false;
      el('batchOpen').disabled = false;
      saving = el('save').disabled = el('cancel').disabled = el('close').disabled = false;
    });
  }
  var targets = [], batchSaving = false;
  function batchData() {
    var mode = el('changeType').value;
    var data = {action:'batch', targets:[]};
    targets.forEach(function (item) {
      if (item.box.checked) data.targets.push({id:item.b.id, version:item.b.version});
    });
    if (mode !== 'time') data.room = el('batchRoom').value;
    if (mode !== 'room') {
      data.start = Number(el('batchStart').value);
      data.end = Number(el('batchEnd').value);
    }
    return data;
  }
  function showBatchSummary() {
    var data = batchData(), count = data.targets.length;
    el('newTime').hidden = !data.start;
    el('newRoom').hidden = el('batchRoom').disabled = el('changeType').value === 'time';
    var when = data.start ? range(data) : '各回の時間を維持';
    var where = data.room ? room(data.room).name : '各回の会議室を維持';
    el('batchSummary').textContent = count + '件 ｜ ' + when + ' ・ ' + where;
    el('batchSave').textContent = count + '件を変更';
    el('batchSave').disabled = count < 1 || count > 52 || batchSaving;
    el('batchError').textContent = count > 52 ? '一度に選べるのは52件までです。' : '';
  }
  function setScope() {
    var scope = el('scope').value;
    targets.forEach(function (item) {
      var b = item.b;
      item.box.checked = scope === 'all' || (scope === 'custom' ? b.id === selected.id :
        b.day > selected.day || (b.day === selected.day && b.start >= selected.start));
    });
    showBatchSummary();
  }
  function batchEndOptions() {
    var first = Number(el('batchStart').value) + 30;
    var last = Number(el('batchEnd').value);
    el('batchEnd').options.length = 0;
    for (var t = first; t <= 1200; t += 30) option('batchEnd', time(t), t);
    el('batchEnd').value = String(Math.max(first, last));
  }
  el('batchOpen').onclick = function () {
    if (el('date').value !== selected.day || el('room').value !== selected.room ||
        Number(el('start').value) !== selected.start || Number(el('end').value) !== selected.end ||
        el('title').value !== selected.title || el('name').value !== selected.name ||
        Number(el('people').value) !== selected.people) {
      if (!confirm('この回の未保存の入力を破棄して、一括変更に進みますか？')) return;
    }
    modal.close();
    targets = [];
    el('targets').textContent = '';
    el('scopeLabel').hidden = !selected.series;
    el('scope').value = selected.series ? 'following' : 'custom';
    el('batchInfo').textContent = selected.series ?
      '同じ定例の開始前の回です。変更しない回はチェックを外してください。' :
      '以前の定例と単発の予約が表示されます。変更する回だけを選んでください。';
    state.bookings.forEach(function (b) {
      if (b.series !== selected.series || !future(b.day, b.start)) return;
      var label = node('label'), box = node('input');
      box.type = 'checkbox';
      box.onchange = function () {
        el('scope').value = 'custom';
        showBatchSummary();
      };
      targets.push({b:b, box:box});
      label.appendChild(box);
      var detail = node('span', b.day + '　' + range(b) + '　' + room(b.room).name);
      detail.appendChild(node('span', b.title + ' ・ ' + b.name + ' ・ ' + b.people + '名'));
      label.appendChild(detail);
      el('targets').appendChild(label);
    });
    el('changeType').value = 'time';
    el('batchRoom').options.length = 0;
    state.rooms.forEach(function (r) {
      option('batchRoom', r.floor + ' ' + r.name + '（' + r.capacity + '名）', r.id);
    });
    el('batchRoom').value = selected.room;
    el('batchStart').value = String(selected.start);
    batchEndOptions();
    el('batchEnd').value = String(selected.end);
    setScope();
    el('batchModal').showModal();
    el('targets').scrollTop = 0;
  };
  el('scope').onchange = setScope;
  el('batchStart').onchange = function () { batchEndOptions(); showBatchSummary(); };
  el('batchEnd').onchange = el('batchRoom').onchange = el('changeType').onchange = showBatchSummary;
  el('batchClose').onclick = function () { el('batchModal').close(); };
  el('batchModal').oncancel = function (e) { if (batchSaving) e.preventDefault(); };
  el('batchForm').onsubmit = function (e) {
    e.preventDefault();
    if (batchSaving || el('batchSave').disabled) return;
    var data = batchData();
    batchSaving = el('batchClose').disabled = el('batchSave').disabled = el('batchFields').disabled = true;
    api('/api', data).then(function () {
      el('batchModal').close();
      load(data.targets.length + '件の予約を変更しました。');
    }).catch(function (err) {
      el('batchError').textContent = err instanceof TypeError ?
        '通信に失敗しました。予約を更新して確認してください。' : err.message;
    }).then(function () {
      batchSaving = el('batchClose').disabled = el('batchSave').disabled = el('batchFields').disabled = false;
    });
  };
  function shift(d, n) {
    var date = new Date(d);
    date.setUTCDate(date.getUTCDate() + n);
    return date.toISOString().slice(0, 10);
  }
  for (var t = 480; t < 1200; t += 30) {
    option('start', time(t), t);
    option('batchStart', time(t), t);
    option('from', time(t), t);
  }
  el('prev').onclick = function () { if (day.value) { day.value = shift(day.value,-1); load(); } };
  el('next').onclick = function () { if (day.value) { day.value = shift(day.value,1); load(); } };
  el('today').onclick = function () { day.value = ''; load(); };
  day.onchange = function () { load(); };
  el('reload').onclick = function () { load(); };
  el('mine').onclick = function () { mine = true; load(); };
  el('board').onclick = function () { mine = false; load(); };
  el('reset').onclick = function () { reset(); render(); };
  el('feature').onchange = el('duration').onchange = el('count').oninput = render;
  el('from').onchange = function () { el('duration').disabled = !this.value; render(); };
  el('add').onclick = function () {
    if (suggestion) openForm(null, suggestion.room, suggestion.start, suggestion.end);
    else openForm();
  };
  el('room').onchange = capacity;
  el('start').onchange = updateEnd;
  el('close').onclick = function () { modal.close(); };
  modal.oncancel = function (e) { if (saving) e.preventDefault(); };
  el('form').onsubmit = function (e) { e.preventDefault(); save(false); };
  el('cancel').onclick = function () { if (confirm('この予約を取り消しますか？')) save(true); };
  load();
}());
