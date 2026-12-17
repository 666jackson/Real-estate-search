'use strict';

// Read complete SSE records even when a UTF-8 character or CRLF straddles reads.
async function readChatStream(body, receive) {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = '', event = '', data = [];
  function flush() {
    if (data.length) receive(event, JSON.parse(data.join('\n')));
    const done = event === 'done' || event === 'error';
    event = '';
    data = [];
    return done;
  }
  try {
    while (true) {
      const {done, value} = await reader.read();
      buffer += decoder.decode(value, {stream: !done});
      // Wait for a possible LF after a trailing CR.
      const tail = !done && buffer.endsWith('\r') ? '\r' : '';
      const lines = buffer.slice(0, buffer.length - tail.length).split(/\r\n|\n|\r/);
      buffer = done ? '' : lines.pop() + tail;
      for (const line of lines) {
        if (!line) {
          if (flush()) return;
        } else if (line.startsWith('event:')) event = line.slice(6).trim();
        else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''));
      }
      if (done) {
        if (flush()) return;
        throw new Error('Incomplete event stream');
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
  }
}

const assistant = (() => {
  let online = false, active = null, history = [], filterKey, statsKey;
  let labels = [], initialQuery = '';
  const groups = {
    price: ['price_min','price_max'], unit: ['unit_min','unit_max'], area: ['area_min','area_max'],
    age: ['age_max'], date: ['date_from','date_to'], layout: ['rooms','halls','baths']
  };
  const keysFor = key => Object.hasOwn(groups,key) ? groups[key] : Object.hasOwn(DEFAULTS,key) ? [key] : [];
  const signature = keys => JSON.stringify(keys.map(key => F[key]));
  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }
  function button(text, action, name) {
    const node = element('button', name, text);
    node.type = 'button';
    node.onclick = action;
    return node;
  }
  function advanced(open) {
    closePop();
    $('conditions').hidden = !open;
    $('assistant-mode').textContent = open ? '進階條件' : 'AI 找房';
    $('advanced-text').textContent = open ? '返回對話' : '進階條件';
    $('conversation').hidden = open;
    $('advanced').setAttribute('aria-expanded', String(open));
    if (compact.matches) setDrawer(true);
    if (open) $('conditions').scrollTop = 0;
    else $('thread').scrollTop = $('thread').scrollHeight;
  }
  function bindDrawer() {
    const handle = $('btn-side');
    let startY, dragged = false;
    handle.onclick = e => {
      if (e.detail && dragged) return;
      setDrawer(!$('side').classList.contains('open'));
    };
    handle.onpointerdown = e => {
      dragged = false;
      startY = e.clientY;
      handle.setPointerCapture(e.pointerId);
    };
    handle.onpointerup = e => {
      if (Math.abs(startY - e.clientY) < 22) return;
      dragged = true;
      setDrawer(e.clientY < startY);
    };
    $('advanced').onclick = () => advanced($('conditions').hidden);
  }
  function controls() {
    const send = $('submit-chat');
    send.disabled = !online || (!active && !$('message').value.trim());
    send.classList.toggle('stop', !!active);
    send.type = active ? 'button' : 'submit';
    send.title = active ? '停止回答' : '送出訊息';
    send.setAttribute('aria-label', send.title);
    $('thread').setAttribute('aria-busy', String(!!active));
    $('starters').querySelectorAll('button').forEach(node => { node.disabled = !online || !!active; });
  }
  function availability(available) {
    online = available;
    $('availability').textContent = online ? '助手已連線' : 'AI 助手離線';
    $('availability').classList.toggle('online', online);
    $('reconnect').hidden = online;
    $('starters').hidden = !online;
    $('welcome').querySelector('h2').textContent = online ? '想在哪裡找家？' : 'AI 助手離線';
    $('welcome').querySelector('p').hidden = !online;
    $('chat-state').textContent = online ? 'AI 回答僅供參考，請核對成交資料。' : '可直接用進階條件篩選。';
    if (!online) advanced(true);
    controls();
  }
  async function checkStatus() {
    try {
      return (await api('/api/chat/status', AbortSignal.timeout(6000))).available === true;
    } catch { return false; }
  }
  function init() {
    bindDrawer();
    setDrawer(false);
    $('advanced').disabled = true;
    initialQuery = (new URLSearchParams(location.search).get('q') || '').trim().slice(0, 500);
    $('message').value = initialQuery;
    $('message').oninput = controls;
    $('message').onfocus = () => { if (compact.matches) setDrawer(true); };
    $('message').onkeydown = e => {
      if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return;
      e.preventDefault();
      if (!active && online) $('compose').requestSubmit();
    };
    $('submit-chat').onclick = e => {
      if (active) {
        e.preventDefault();
        active.controller.abort();
      }
    };
    $('compose').onsubmit = e => {
      e.preventDefault();
      ask($('message').value);
    };
    $('starters').onclick = e => {
      if (e.target.matches('button')) ask(e.target.textContent);
    };
    $('reconnect').onclick = async () => {
      $('reconnect').disabled = true;
      $('availability').textContent = '連線中…';
      availability(await checkStatus());
      $('reconnect').disabled = false;
      if (online) $('message').focus();
    };
    return checkStatus();
  }
  function start(available) {
    $('advanced').disabled = false;
    availability(available);
    if (online && initialQuery) ask(initialQuery);
    else if (!online && location.hash === '#city') setDrawer(false);
  }
  function unavailable() {
    $('availability').textContent = '無法連線';
    $('chat-state').textContent = '無法取得資料，請重新整理。';
    $('starters').hidden = true;
    $('message').disabled = true;
  }

  function remove(label) {
    for (const key of label.keys) {
      F[key] = key === 'price_min' || key === 'price_max' ? null : structuredClone(DEFAULTS[key]);
    }
    labels = labels.filter(item => item !== label);
    syncSide();
    changed();
    if (label.keys.some(key => ['district','zone','city'].includes(key))) zoomToDistricts();
    ($('chips').firstElementChild || $('message')).focus({preventScroll:true});
  }
  function syncFilters(force = false) {
    const next = qs();
    if (!force && next === filterKey) return;
    filterKey = next;
    statsKey = null;
    // Manual edits take precedence over an outstanding interpretation.
    if (active && active.key !== next) active.controller.abort();
    $('stats').replaceChildren(element('span','hint','查詢中…'));
    labels = labels.filter(item => signature(item.watch) === item.value);
    $('chips').replaceChildren(...labels.map(item => {
      const chip = button(item.label, () => remove(item), 'chip');
      chip.setAttribute('aria-label', '移除條件 ' + item.label);
      chip.append(element('span', '', '×'));
      return chip;
    }));
  }
  function applyFilters(data, turn) {
    closePop();
    if (selected != null) closeSheet();
    // Keep the original F reference used by map, histogram, and manual inputs.
    for (const [key, fallback] of Object.entries(DEFAULTS)) {
      if (!Object.hasOwn(data.filters, key)) continue;
      const value = data.filters[key];
      if (Array.isArray(fallback)) {
        if (Array.isArray(value)) F[key] = value.filter(x => typeof x === (['rooms','halls','baths'].includes(key) ? 'number' : 'string'));
      } else if (/_(min|max)$/.test(key)) {
        if (value == null || Number.isFinite(value)) F[key] = value;
      } else if (typeof value === typeof fallback || (fallback === null && typeof value === 'string')) {
        F[key] = value;
      }
    }
    if (!PRIV() || F.photo_filter !== 'has_photo') F.photo_filter = 'all';
    syncSide();
    renderBar();
    // The server already resolved this zone and district together. A valid
    // zone may be absent from /api/zones when the new budget has zero hits.
    if (F.zone.length) checkedDistricts = districtKey();
    turn.key = qs();
    labels = data.chips.flatMap(({key,label}) => {
      const keys = keysFor(key);
      if (!keys.length || (keys.includes('photo_filter') && F.photo_filter === 'all')) return [];
      const watch = key === 'price' ? keys.concat('include_parking') : keys;
      return [{label: String(label).replace('扣車位','扣除車位').replace('萬/坪','萬／坪'), keys, watch, value: signature(watch)}];
    });
    syncFilters(true);
    refresh();
    const box = data.location?.bbox;
    if (Array.isArray(box) && box.length === 4 && box.every(Number.isFinite)) {
      drill.zoneKey = F.zone.length ? JSON.stringify([districtKey(),F.zone]) : '';
      flyBox(box);
    } else if (data.changed?.some(key => key === 'district' || key === 'zone') && !F.zone.length) {
      zoomToDistricts();
    }
  }
  function showCounts(data, chat = false) {
    if (chat) statsKey = qs();
    else if (statsKey === qs()) return;
    const basis = data.basis || (F.include_parking ? '含車位' : '扣除車位');
    const primary = element('div','summary-price',chat ? '總價中位數' : '總價預算');
    const total = chat ? fmt(data.median_wan)+' 萬' : $('price-readout').textContent;
    const amount = element('strong','', total.replace(/\s*萬.*$/,''));
    const unit = total.match(/萬.*$/)?.[0];
    if (unit) amount.append(element('span','',unit));
    primary.append(amount, element('small','',basis));
    const detail = element('div','summary-detail',fmt(data.tx_count)+' 筆 · '+fmt(data.building_count)+' 棟');
    if (chat) detail.append(element('span','','單價中位數 '+fmt(data.median_unit_wan)+' 萬／坪（'+basis+'）'));
    $('stats').replaceChildren(primary,detail);
  }
  function visit(item) {
    if (item.kind === 'building' && item.bid != null) return openSheet(item.bid);
    closePop();
    if (selected != null) closeSheet();
    if (item.district) {
      F.district = [item.district];
      if (!F.city.some(city => META.districts[city]?.includes(item.district))) F.city = [...DEFAULTS.city];
    }
    F.zone = item.kind === 'zone' ? [item.zone] : [];
    if (F.zone.length) checkedDistricts = districtKey();
    drill.zoneKey = '';
    setDrawer(false);
    changed();
    if (!F.zone.length) zoomToDistricts();
  }
  function showSources(turn, items) {
    turn.sources = items;
    const summary = element('summary','', '資料來源 · '+items.length);
    turn.refs.replaceChildren(summary);
    for (const item of items) {
      const linked = item.kind === 'building' && item.bid != null || item.kind === 'district' && item.district || item.kind === 'zone' && item.zone;
      const line = linked ? button('', () => visit(item), 'source') : element('div','source');
      line.append(element('b','', '['+item.n+']'),element('span','', item.title));
      if (item.subtitle) line.append(element('small','',item.subtitle));
      item.line = line;
      turn.refs.append(line);
    }
    turn.refs.hidden = !items.length;
  }

  // Only construct text, list, emphasis and citation nodes. No HTML parser.
  function inline(parent, text, turn, bold = true) {
    const tokens = bold ? /\*\*(.+?)\*\*|\[(\d+)\]/g : /\[(\d+)\]/g;
    let from = 0;
    for (const match of text.matchAll(tokens)) {
      parent.append(text.slice(from,match.index));
      if (bold && match[1]) {
        const strong = element('strong');
        inline(strong, match[1], turn, false);
        parent.append(strong);
      } else {
        const source = turn.sources.find(s => s.n === Number(match[bold ? 2 : 1]));
        if (source) {
          const cite = button(match[0], () => {
            if (source.line.matches('button')) source.line.click();
            else {
              turn.refs.open = true;
              turn.refs.querySelector('summary').focus();
            }
          }, 'cite');
          cite.title = source.title;
          cite.setAttribute('aria-label', '來源 '+source.n+' '+source.title);
          parent.append(cite);
        } else parent.append(match[0]);
      }
      from = match.index + match[0].length;
    }
    parent.append(text.slice(from));
  }
  function render(turn) {
    turn.frame = 0;
    const thread = $('thread');
    const follow = turn.follow ?? (thread.scrollHeight - thread.scrollTop - thread.clientHeight < 60);
    const content = document.createDocumentFragment();
    let list;
    for (const row of turn.text.split(/\r?\n/)) {
      const bullet = row.match(/^\s*(?:[-*•]|\d+[.)、])\s+(.+)/);
      if (!bullet) list = null;
      if (!row.trim()) continue;
      if (bullet && !list) {
        list = element('ul');
        content.append(list);
      }
      const line = element(bullet ? 'li' : 'p');
      inline(line, bullet ? bullet[1] : row, turn);
      (list || content).append(line);
    }
    turn.reply.replaceChildren(content);
    if (follow) thread.scrollTop = thread.scrollHeight;
  }
  function receive(turn, event, data) {
    if (turn.controller.signal.aborted) return;
    switch (event) {
      case 'filters': applyFilters(data,turn); break;
      case 'stats': if (turn.key === qs()) showCounts(data,true); break;
      case 'sources': showSources(turn,data.items); break;
      case 'delta':
        if (!turn.text) $('chat-state').textContent = '正在回答…';
        turn.text += data.text;
        if (!turn.frame) turn.frame = requestAnimationFrame(() => render(turn));
        break;
      case 'suggest': turn.suggestions = data.items; break;
      case 'done': turn.complete = true; break;
      case 'error':
        turn.error = data.message || '無法回答，請稍後再試。';
        if (data.code === 'llm_offline') availability(false);
        break;
    }
  }
  async function ask(input) {
    const message = input.trim().slice(0,500);
    if (!message || active || !online) return;
    advanced(false);
    $('welcome').hidden = true;
    $('message').value = '';
    $('thread').querySelector('.followups')?.remove();
    const turn = active = {
      controller: new AbortController(), key: qs(), text:'', sources:[], suggestions:[],
      reply: element('div','reply','正在整理條件…'), refs: element('details','references')
    };
    turn.refs.hidden = true;
    $('thread').append(element('div','question',message),turn.reply,turn.refs);
    $('thread').scrollTop = $('thread').scrollHeight;
    $('chat-state').textContent = '正在查詢成交資料…';
    controls();
    const signal = turn.controller.signal;
    try {
      const response = await fetch('/api/chat', {
        method: 'POST', headers: {'Content-Type':'application/json', Accept:'text/event-stream'},
        body: JSON.stringify({message, history:history.slice(-8), filters:F}), signal
      });
      if (!response.ok || !response.body) throw new Error('Chat unavailable');
      await readChatStream(response.body,(event,data) => receive(turn,event,data));
    } catch {
      turn.error = '連線中斷，請稍後再試。';
    } finally {
      cancelAnimationFrame(turn.frame);
      const thread = $('thread');
      turn.follow = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 60;
      if (signal.aborted) turn.error = '已停止回答。';
      if (turn.complete && !turn.error) {
        history.push({role:'user',content:message},{role:'assistant',content:turn.text.slice(0,4000)});
        history = history.slice(-8);
        if (turn.suggestions.length) {
          const prompts = element('div','prompts followups');
          prompts.append(...turn.suggestions.map(text => button(text, () => ask(text))));
          $('thread').append(prompts);
        }
      } else {
        turn.refs.after(element('p','turn-error',turn.error));
        if (!$('message').value) $('message').value = message;
      }
      render(turn);
      active = null;
      $('chat-state').textContent = turn.error || '回答完成，請核對成交資料。';
      controls();
    }
  }
  return {init, start, unavailable, showCounts, syncFilters};
})();
