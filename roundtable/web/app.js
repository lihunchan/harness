/* 圆桌 Roundtable —— 前端主逻辑（无依赖）
 *
 * 页面只做一件事：连上 /api/events，先收到一份完整快照，之后按增量事件更新界面。
 * 所有操作（发消息、停止、切换话题、改席位设置）都通过 POST 接口发给本地服务。
 */
(function () {
  'use strict';

  // ============================================================ 基础工具
  const $ = (sel, root) => (root || document).querySelector(sel);

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach((key) => {
        const value = attrs[key];
        if (value == null || value === false) return;
        if (key === 'class') node.className = value;
        else if (key === 'text') node.textContent = value;
        else if (key === 'html') node.innerHTML = value;
        else if (key.slice(0, 2) === 'on') node.addEventListener(key.slice(2), value);
        else node.setAttribute(key, value === true ? '' : value);
      });
    }
    const list = Array.isArray(children) ? children : children == null ? [] : [children];
    list.forEach((child) => {
      if (child == null || child === false) return;
      node.appendChild(typeof child === 'string' ? document.createTextNode(child) : child);
    });
    return node;
  }

  const store = {
    get(key, fallback) {
      try {
        const value = localStorage.getItem('roundtable.' + key);
        return value == null ? fallback : value;
      } catch (err) { return fallback; }
    },
    set(key, value) {
      try { localStorage.setItem('roundtable.' + key, String(value)); } catch (err) { /* 忽略 */ }
    },
  };

  const pad = (n) => (n < 10 ? '0' + n : '' + n);
  function fmtClock(ts) {
    const d = new Date(ts * 1000);
    return pad(d.getHours()) + ':' + pad(d.getMinutes());
  }
  function fmtDay(ts) {
    const d = new Date(ts * 1000);
    if (d.toDateString() === new Date().toDateString()) return fmtClock(ts);
    return (d.getMonth() + 1) + '月' + d.getDate() + '日';
  }
  function fmtDur(sec) {
    sec = Math.max(0, Math.round(sec));
    return sec < 60 ? sec + ' 秒' : Math.floor(sec / 60) + ' 分 ' + pad(sec % 60) + ' 秒';
  }
  function fmtTimer(sec) {
    sec = Math.max(0, Math.floor(sec));
    return Math.floor(sec / 60) + ':' + pad(sec % 60);
  }
  function fmtSize(n) {
    if (n < 1024) return n + ' B';
    if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1048576).toFixed(1) + ' MB';
  }

  // ============================================================ 常量
  const MONO = { claude: 'Cl', gpt: 'GP', gemini: 'Ge', user: '你' };

  const MODES = {
    discuss: {
      label: '讨论',
      short: '轮流发言、互相回应，直到没人再有补充',
      hint: '讨论：轮流发言、互相回应，没人再有补充就结束。用 @Claude @GPT @Gemini 可以只让某一位回应。',
      placeholder: '向三个模型提出一个问题…',
      example: '为一个 3 人小团队的新项目选后端语言：Go、Rust 还是 TypeScript？',
    },
    review: {
      label: '评审',
      short: '先各自独立出方案，再互评、收敛、定稿',
      hint: '评审：各自独立给方案（互相看不到）→ 交叉评审 → 收敛分歧 → 主笔定稿，结论保存到工作区。',
      placeholder: '描述一个需要拿主意的问题或方案…',
      example: '我想用 3 个月、每天 1 小时系统入门机器学习，请给出学习方案。',
    },
    research: {
      label: '调研',
      short: '分工联网调研、交叉核查，合写一份报告',
      hint: '调研：主笔分工 → 各自联网查资料 → 交叉核查 → 主笔写报告到工作区 → 其他人审稿。耗时较长，随时可以停止。',
      placeholder: '想调研什么主题？',
      example: '调研目前主流 AI 编程助手的定价与能力差异，写一份对比报告。',
    },
  };

  const KIND = { search: '搜索', fetch: '读网页', read: '读取', write: '写入', command: '命令', think: '思考', note: '', tool: '工具' };
  const BUSY = { search: '正在搜索…', fetch: '正在读网页…', read: '正在读文件…', write: '正在写文件…', command: '正在执行命令…', think: '思考中…', tool: '正在使用工具…' };

  const ICONS = {
    search: '<svg viewBox="0 0 16 16"><circle cx="7" cy="7" r="4.3" stroke="currentColor" stroke-width="1.4"/><path d="M10.3 10.3 13.6 13.6" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>',
    fetch: '<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="5.6" stroke="currentColor" stroke-width="1.3"/><path d="M2.4 8h11.2M8 2.4c-2.2 2.3-2.2 8.9 0 11.2M8 2.4c2.2 2.3 2.2 8.9 0 11.2" stroke="currentColor" stroke-width="1.2"/></svg>',
    read: '<svg viewBox="0 0 16 16"><path d="M4 2.2h5.2l3.3 3.3v8.3H4z" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/><path d="M9 2.4v3.3h3.3" stroke="currentColor" stroke-width="1.2"/></svg>',
    write: '<svg viewBox="0 0 16 16"><path d="M3 13l.6-2.8 7-7 2.2 2.2-7 7z" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/><path d="M9.6 4.2l2.2 2.2" stroke="currentColor" stroke-width="1.2"/></svg>',
    command: '<svg viewBox="0 0 16 16"><rect x="1.8" y="2.8" width="12.4" height="10.4" rx="2" stroke="currentColor" stroke-width="1.3"/><path d="M4.6 6.2 6.8 8 4.6 9.8M8.4 10h3" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    think: '<svg viewBox="0 0 16 16"><path d="M8 1.8l1.5 4.7 4.7 1.5-4.7 1.5L8 14.2 6.5 9.5 1.8 8l4.7-1.5z" stroke="currentColor" stroke-width="1.2" stroke-linejoin="round"/></svg>',
    note: '<svg viewBox="0 0 16 16"><path d="M2.5 3.5h11v7.2H7.2L4.4 13v-2.3H2.5z" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/></svg>',
    tool: '<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="2.2" stroke="currentColor" stroke-width="1.3"/><path d="M8 1.8v2M8 12.2v2M1.8 8h2M12.2 8h2M3.6 3.6 5 5M11 11l1.4 1.4M12.4 3.6 11 5M5 11l-1.4 1.4" stroke="currentColor" stroke-width="1.2" stroke-linecap="round"/></svg>',
  };

  const ERRORS = {
    busy: '讨论正在进行，请先停止或等它结束。',
    no_agents: '没有可用的模型，请检查上方的席位。',
    not_found: '没有找到。',
    bad_model: '模型名称里有不支持的字符。',
    bad_effort: '这个模型不支持该推理强度。',
    empty: '先输入内容。',
  };

  // ============================================================ 状态
  let S = null;                       // 服务端状态（快照 + 增量）
  const live = new Map();             // 正在生成的发言：turn id -> 界面条目
  const ui = {
    mode: store.get('mode', 'discuss'),
    rounds: parseInt(store.get('rounds', '0'), 10) || 0,
    lead: store.get('lead', ''),
    filesOpen: store.get('files', '0') === '1',
    hadFiles: null,
  };
  if (!MODES[ui.mode]) ui.mode = 'discuss';
  let endActions = null;
  let runClock = null;
  let sending = false;
  let toastTimer = null;

  // ============================================================ 接口
  async function api(path, body) {
    const resp = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    });
    let data = {};
    try { data = await resp.json(); } catch (err) { /* 忽略 */ }
    if (!resp.ok) {
      const error = new Error(data.error || ('HTTP ' + resp.status));
      error.code = data.error;
      throw error;
    }
    return data;
  }

  function fail(err) {
    toast(ERRORS[err.code] || ('出错了：' + err.message));
  }

  function toast(text) {
    const box = $('#toast');
    box.textContent = text;
    box.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { box.hidden = true; }, 3200);
  }

  // ============================================================ 席位
  const agentOf = (key) => (S.agents || []).find((a) => a.key === key);
  const nameOf = (key) => (key === 'user' ? '你' : (agentOf(key) || {}).name || key);
  const isUsable = (a) => !!(a.enabled && a.status && a.status.found && a.status.logged_in);
  const usableAgents = () => (S.agents || []).filter(isUsable);

  function modelOf(a) {
    return a.model || (a.runtime && a.runtime.model) || a.seen_model ||
      (a.status && a.status.default_model) || '';
  }

  function liveOf(key) {
    let found = null;
    live.forEach((entry) => { if (entry.turn.agent === key) found = entry; });
    return found;
  }

  function busyText(entry) {
    const trail = entry.turn.trail || [];
    for (let i = trail.length - 1; i >= 0; i--) {
      if (trail[i].state === 'active') return BUSY[trail[i].kind] || BUSY.tool;
    }
    return (entry.turn.text || '').trim() ? '发言中…' : '思考中…';
  }

  function renderSeats() {
    const box = $('#seats');
    box.textContent = '';
    (S.agents || []).forEach((a) => {
      const st = a.status || {};
      const working = liveOf(a.key);
      let sub, dot, cls = 'seat a-' + a.key;
      if (st.checking) { sub = '检测中…'; dot = 'wait'; }
      else if (!st.found) { sub = '未安装'; dot = 'bad'; }
      else if (!st.logged_in) { sub = '未登录'; dot = 'bad'; }
      else if (!a.enabled) { sub = '已停用'; dot = 'off'; cls += ' off'; }
      else if (working) { sub = busyText(working); dot = 'busy'; cls += ' busy'; }
      else if (S.run && S.run.participants.indexOf(a.key) >= 0) { sub = '等待发言'; dot = 'ok'; }
      else { sub = modelOf(a) || '就绪'; dot = 'ok'; }
      const seat = el('button', {
        type: 'button', class: cls, title: a.name + ' · ' + a.cli + '（点击设置）',
        onclick: (event) => { event.stopPropagation(); openSeat(a.key, event.currentTarget); },
      }, [
        el('span', { class: 'avatar', text: MONO[a.key] }),
        el('span', { class: 'seat-text' }, [
          el('span', { class: 'seat-name' }, [a.name, el('i', { class: 'dot ' + dot })]),
          el('span', { class: 'seat-sub', text: sub }),
        ]),
      ]);
      box.appendChild(seat);
    });
  }

  // ---- 席位设置浮层
  function closePopover() { $('#popover').hidden = true; }

  function openSeat(key, anchor) {
    const a = agentOf(key);
    if (!a) return;
    const st = a.status || {};
    const pop = $('#popover');
    pop.textContent = '';
    pop.className = 'a-' + key;

    pop.appendChild(el('div', { class: 'pop-head' }, [
      el('span', { class: 'avatar', text: MONO[key] }),
      el('div', null, [
        el('div', { class: 'pop-title', text: a.name }),
        el('div', { class: 'pop-sub', text: a.vendor + ' · 通过 ' + a.cli }),
      ]),
    ]));

    const enabled = el('input', { type: 'checkbox' });
    enabled.checked = !!a.enabled;
    pop.appendChild(el('label', { class: 'switch' }, [enabled, '参加圆桌']));

    let modelInput;
    const known = (st.models && st.models.length) ? st.models : null;
    if (known) {
      modelInput = el('select');
      const options = known.indexOf(a.model) >= 0 || !a.model ? known : [a.model].concat(known);
      options.forEach((m) => modelInput.appendChild(el('option', { value: m, text: m })));
      modelInput.value = a.model || options[0];
    } else {
      const listId = 'models-' + key;
      modelInput = el('input', {
        type: 'text', list: listId, spellcheck: 'false', autocomplete: 'off',
        placeholder: st.default_model ? '默认：' + st.default_model : '跟随命令行默认',
      });
      modelInput.value = a.model || '';
      pop.appendChild(el('datalist', { id: listId }, (a.models || []).map((m) => el('option', { value: m }))));
    }
    pop.appendChild(el('div', { class: 'field' }, [el('span', { text: '模型' }), modelInput]));
    if (!known) {
      pop.appendChild(el('div', { class: 'field' }, [el('span'), el('div', {
        class: 'field-note', text: '留空 = 跟随 ' + a.cli + ' 自己的默认设置',
      })]));
    }

    let effortInput = null;
    if (a.efforts && a.efforts.length) {
      effortInput = el('select');
      effortInput.appendChild(el('option', {
        value: '', text: '默认' + (st.default_effort ? '（' + st.default_effort + '）' : ''),
      }));
      a.efforts.forEach((e) => effortInput.appendChild(el('option', { value: e, text: e })));
      effortInput.value = a.effort || '';
      pop.appendChild(el('div', { class: 'field' }, [el('span', { text: '推理强度' }), effortInput]));
    }

    const info = el('div', { class: 'pop-info' });
    if (st.checking) {
      info.textContent = '正在检测…';
    } else {
      info.appendChild(el('div', { text: (st.found ? a.cli + ' ' + (st.version || '') + ' · ' : '') + (st.detail || '') }));
      if (st.path) info.appendChild(el('div', null, [el('code', { text: st.path })]));
      const rl = a.runtime && a.runtime.rate_limit;
      if (rl) {
        const parts = [];
        if (rl.five_hour != null) parts.push('5 小时窗口 ' + Math.round(rl.five_hour * 100) + '%');
        if (rl.seven_day != null) parts.push('7 天窗口 ' + Math.round(rl.seven_day * 100) + '%');
        if (parts.length) info.appendChild(el('div', { text: '订阅额度已用：' + parts.join(' · ') }));
      }
    }
    pop.appendChild(info);

    pop.appendChild(el('div', { class: 'pop-actions' }, [
      el('button', {
        type: 'button', class: 'btn btn-small', text: '重新检测',
        onclick: () => { api('/api/check').then(() => toast('正在重新检测…')).catch(fail); closePopover(); },
      }),
      el('button', {
        type: 'button', class: 'btn btn-small btn-primary', text: '保存',
        onclick: () => {
          const patch = { key: key, enabled: enabled.checked, model: modelInput.value.trim() };
          if (effortInput) patch.effort = effortInput.value;
          api('/api/agent', patch).then(() => { toast('已保存，下一轮发言生效'); closePopover(); }).catch(fail);
        },
      }),
    ]));

    const rect = anchor.getBoundingClientRect();
    pop.style.left = Math.max(8, Math.min(rect.left, window.innerWidth - 320)) + 'px';
    pop.style.top = (rect.bottom + 8) + 'px';
    pop.hidden = false;
  }

  // ============================================================ 时间线
  // 「贴底」：只要用户没有主动往上翻，新内容出现时就一直跟到最底下。
  // 用一个状态记住是否贴底（只在滚动事件里更新），而不是每次改动前去量距离——
  // 否则内容突然变高（长段落、面板展开导致重排）时会误判成「用户翻上去了」。
  const scroller = () => $('#scroll');
  let pinned = true;
  const nearBottom = () => pinned;
  const toBottom = () => {
    const sc = scroller();
    sc.scrollTop = sc.scrollHeight;
    pinned = true;
  };

  // 把正文里的 @Claude / @GPT / @Gemini 标成对应席位的颜色，一眼看出谁在对谁说话
  const MENTION = /@(Claude|ChatGPT|GPT|Gemini)/gi;

  function decorateMentions(root) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        for (let p = node.parentNode; p && p !== root; p = p.parentNode) {
          if (p.nodeName === 'CODE' || p.nodeName === 'PRE' || p.nodeName === 'A') return NodeFilter.FILTER_REJECT;
        }
        return node.nodeValue.indexOf('@') >= 0 ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
      },
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    nodes.forEach((node) => {
      const text = node.nodeValue;
      MENTION.lastIndex = 0;
      let match = MENTION.exec(text);
      if (!match) return;
      const frag = document.createDocumentFragment();
      let last = 0;
      while (match) {
        if (match.index > last) frag.appendChild(document.createTextNode(text.slice(last, match.index)));
        const word = match[1].toLowerCase();
        const key = word === 'claude' ? 'claude' : word === 'gemini' ? 'gemini' : 'gpt';
        frag.appendChild(el('span', { class: 'at a-' + key, text: match[0] }));
        last = match.index + match[0].length;
        match = MENTION.exec(text);
      }
      if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
      node.parentNode.replaceChild(frag, node);
    });
  }

  function fillMarkdown(node, text) {
    node.innerHTML = window.renderMarkdown(text);
    decorateMentions(node);
    return node;
  }

  function trailSummary(items) {
    const counts = {};
    items.forEach((item) => { if (item.kind !== 'note') counts[item.kind] = (counts[item.kind] || 0) + 1; });
    const parts = Object.keys(counts).map((kind) => counts[kind] + ' 次' + (KIND[kind] || '工具'));
    return parts.length ? '过程：' + parts.join(' · ') : '过程';
  }

  function trailItemNode(item) {
    const kind = ICONS[item.kind] ? item.kind : 'tool';
    const label = el('span', { class: 'ti-label' });
    if (KIND[kind]) label.appendChild(el('span', { class: 'ti-kind', text: KIND[kind] }));
    label.appendChild(document.createTextNode(item.label || ''));
    return el('div', { class: 'ti ' + kind + ' ' + (item.state || 'done') }, [
      el('span', { html: ICONS[kind] }), label,
    ]);
  }

  function chatNode(m) {
    const who = m.sender;
    const meta = m.meta || {};
    const isUser = who === 'user';
    const root = el('div', {
      class: 'msg a-' + who + (isUser ? ' user' : '') + (m.kind === 'error' ? ' err' : ''),
      'data-id': m.id,
    });
    root.appendChild(el('div', { class: 'avatar', text: MONO[who] || '?' }));

    const head = el('div', { class: 'msg-head' }, [el('span', { class: 'who', text: nameOf(who) })]);
    if (meta.model) head.appendChild(el('span', { class: 'model', text: meta.model }));
    if (meta.phase === 'summary') head.appendChild(el('span', { class: 'tag', text: '总结' }));
    else if ((meta.phase === 'discuss' || meta.phase === 'continue') && meta.round > 1) {
      head.appendChild(el('span', { class: 'tag', text: '第 ' + meta.round + ' 轮' }));
    }
    let when = fmtClock(m.ts);
    if (!isUser && meta.duration) when += ' · 用时 ' + fmtDur(meta.duration);
    head.appendChild(el('span', { class: 'time', text: when }));

    const col = el('div', { class: 'col' }, [head]);
    if (meta.trail && meta.trail.length) {
      col.appendChild(el('details', { class: 'trail' }, [
        el('summary', { text: trailSummary(meta.trail) }),
        el('div', { class: 'trail-list' }, meta.trail.map(trailItemNode)),
      ]));
    }
    if (m.kind === 'error') {
      col.appendChild(el('div', { class: 'body', text: '这一轮没有完成：' + m.text }));
    } else {
      col.appendChild(fillMarkdown(el('div', { class: 'body md' }), m.text));
    }
    root.appendChild(col);
    return root;
  }

  function messageNode(m) {
    const meta = m.meta || {};
    if (m.kind === 'phase') {
      const node = el('div', { class: 'phase', 'data-id': m.id }, [
        el('span', { class: 'phase-pill', text: (meta.index != null ? (meta.index + 1) + ' · ' : '') + m.text }),
      ]);
      if (meta.hint) node.appendChild(el('span', { text: meta.hint }));
      return node;
    }
    if (m.kind === 'system') {
      const node = el('div', { class: 'sys', 'data-id': m.id }, [m.text]);
      if (meta.file && m.text.indexOf(meta.file) >= 0) {
        node.appendChild(el('button', {
          type: 'button', class: 'btn btn-small', text: '查看文档', onclick: () => openFile(meta.file),
        }));
      }
      return node;
    }
    if (m.kind === 'pass') {
      return el('div', { class: 'passline a-' + m.sender, 'data-id': m.id }, [
        el('span', { class: 'avatar sm', text: MONO[m.sender] || '?' }),
        nameOf(m.sender) + (meta.skipped ? ' 这一轮被你跳过了' : ' 没有新的补充'),
      ]);
    }
    return chatNode(m);
  }

  function emptyState() {
    const mark = $('.brand-mark').cloneNode(true);
    const cards = el('div', { class: 'mode-cards' }, Object.keys(MODES).map((key) => {
      const mode = MODES[key];
      return el('button', {
        type: 'button', class: 'mode-card',
        onclick: () => {
          setMode(key);
          const input = $('#input');
          input.value = mode.example;
          autosize();
          input.focus();
        },
      }, [el('b', { text: mode.label }), el('span', { text: mode.short }), el('em', { text: '例：' + mode.example })]);
    }));
    return el('div', { class: 'empty' }, [
      mark,
      el('h1', { text: '三个模型，一张圆桌' }),
      el('p', { text: '你提出问题，Claude、GPT、Gemini 在同一个对话里直接交流：互相补充、质疑、核查，最后给你一个经过交叉检验的答案。' }),
      cards,
    ]);
  }

  function appendNode(node) {
    const box = $('#timeline');
    const empty = $('.empty', box);
    if (empty) empty.remove();
    const stick = nearBottom();
    box.insertBefore(node, endActions);
    if (stick) toBottom();
  }

  function renderEndActions() {
    if (!endActions) return;
    endActions.textContent = '';
    const idle = !S.run && live.size === 0;
    const spoke = (S.messages || []).some((m) => m.kind === 'chat' && m.sender !== 'user');
    const agents = usableAgents();
    if (!idle || !spoke || !agents.length) return;
    const act = (body) => api('/api/action', body).catch(fail);
    if (agents.length > 1) {
      endActions.appendChild(el('button', {
        type: 'button', class: 'btn btn-small', text: '继续讨论一轮', onclick: () => act({ action: 'continue' }),
      }));
    }
    endActions.appendChild(el('span', { class: 'lead-in', text: '让' }));
    agents.forEach((a) => {
      endActions.appendChild(el('button', {
        type: 'button', class: 'btn btn-small mention a-' + a.key, text: a.name + ' 总结',
        onclick: () => act({ action: 'summary', agent: a.key }),
      }));
    });
  }

  function renderTimeline() {
    const box = $('#timeline');
    box.textContent = '';
    live.clear();
    endActions = el('div', { class: 'end-actions' });
    box.appendChild(endActions);
    if (!(S.messages || []).length && !(S.live || []).length) {
      box.insertBefore(emptyState(), endActions);
    } else {
      S.messages.forEach((m) => box.insertBefore(messageNode(m), endActions));
      (S.live || []).forEach((turn) => addLive(turn));
    }
    renderEndActions();
    toBottom();
  }

  // ---- 正在生成的发言
  function paintLive(entry) {
    const text = entry.turn.text || '';
    if (text === entry.shown) return;
    entry.shown = text;
    if (text.trim()) {
      entry.body.className = 'body md';
      fillMarkdown(entry.body, text);
    } else {
      entry.body.className = 'body';
      entry.body.innerHTML = '<span class="thinking"><i></i><i></i><i></i></span>';
    }
  }

  function paintStatus(entry) {
    const elapsed = Date.now() / 1000 - entry.turn.started;
    entry.statusEl.textContent = busyText(entry) + ' ' + fmtTimer(elapsed);
  }

  function drawTrailItem(entry, item) {
    const list = $('.trail-list', entry.trailBox);
    const node = trailItemNode(item);
    const old = entry.trailNodes.get(item.id);
    if (old) old.replaceWith(node); else list.appendChild(node);
    entry.trailNodes.set(item.id, node);
    entry.trailBox.hidden = false;
    $('summary', entry.trailBox).textContent = trailSummary(entry.turn.trail);
    list.scrollTop = list.scrollHeight;
  }

  function addLive(turn) {
    const key = turn.agent;
    const statusEl = el('span', { class: 'status' });
    const modelEl = el('span', { class: 'model', text: turn.model || '' });
    const trailBox = el('details', { class: 'trail', open: true, hidden: true }, [
      el('summary', { text: '过程' }), el('div', { class: 'trail-list' }),
    ]);
    const body = el('div', { class: 'body' });
    const skipButton = el('button', {
      type: 'button', class: 'skip', text: '跳过这一位',
      title: '只打断 ' + nameOf(key) + ' 的这一轮，其余照常进行',
      onclick: (event) => {
        event.currentTarget.disabled = true;
        api('/api/skip', { turn: turn.id }).catch(fail);
      },
    });
    const root = el('div', { class: 'msg live a-' + key, 'data-turn': turn.id }, [
      el('div', { class: 'avatar', text: MONO[key] || '?' }),
      el('div', { class: 'col' }, [
        el('div', { class: 'msg-head' }, [
          el('span', { class: 'who', text: nameOf(key) }), modelEl, statusEl, skipButton,
        ]),
        trailBox, body,
      ]),
    ]);
    const entry = {
      turn: Object.assign({}, turn, { trail: (turn.trail || []).slice() }),
      root: root, body: body, trailBox: trailBox, statusEl: statusEl, modelEl: modelEl,
      trailNodes: new Map(), dirty: false, shown: null,
    };
    live.set(turn.id, entry);
    entry.turn.trail.forEach((item) => drawTrailItem(entry, item));
    paintLive(entry);
    paintStatus(entry);
    appendNode(root);
  }

  function finishLive(ev) {
    const entry = live.get(ev.turn);
    S.live = (S.live || []).filter((t) => t.id !== ev.turn);
    if (ev.message) S.messages.push(ev.message);
    if (entry) {
      live.delete(ev.turn);
      const stick = nearBottom();
      if (ev.message) entry.root.replaceWith(messageNode(ev.message));
      else entry.root.remove();
      if (stick) toBottom();
    } else if (ev.message) {
      appendNode(messageNode(ev.message));
    }
    renderSeats();
    renderEndActions();
  }

  // 流式文字：攒一小会儿再重绘，避免每个字都重排一次
  setInterval(() => {
    let painted = false;
    const stick = nearBottom();
    live.forEach((entry) => {
      if (entry.dirty) { entry.dirty = false; paintLive(entry); painted = true; }
    });
    if (painted && stick) toBottom();
  }, 80);

  setInterval(() => {
    live.forEach(paintStatus);
    if (runClock && S && S.run) runClock.textContent = '已用时 ' + fmtTimer(Date.now() / 1000 - S.run.started);
  }, 1000);

  // ============================================================ 运行条
  function renderRun() {
    const bar = $('#runbar');
    const run = S.run;
    bar.hidden = !run;
    bar.textContent = '';
    runClock = null;
    if (run) {
      bar.appendChild(el('span', { class: 'run-label', text: run.label + '中' }));
      if (run.phases.length > 1) {
        const steps = el('span', { class: 'steps' });
        run.phases.forEach((phase, index) => {
          if (index) steps.appendChild(el('span', { class: 'step-sep', text: '›' }));
          let text = phase.title;
          if (index === run.phase && run.max_rounds > 1) text += '（第 ' + Math.max(run.round, 1) + '/' + run.max_rounds + ' 轮）';
          steps.appendChild(el('span', {
            class: 'step' + (index < run.phase ? ' done' : index === run.phase ? ' now' : ''),
            title: phase.hint || '', text: text,
          }));
        });
        bar.appendChild(steps);
      } else if (run.max_rounds > 1) {
        bar.appendChild(el('span', { class: 'run-info', text: '第 ' + Math.max(run.round, 1) + ' / ' + run.max_rounds + ' 轮' }));
      }
      bar.appendChild(el('span', { class: 'grow' }));
      runClock = el('span', { class: 'run-info', text: '已用时 ' + fmtTimer(Date.now() / 1000 - run.started) });
      bar.appendChild(runClock);
      bar.appendChild(el('button', {
        type: 'button', class: 'btn btn-small btn-danger', disabled: run.stopping,
        text: run.stopping ? '正在停止…' : '停止',
        onclick: () => api('/api/stop').catch(fail),
      }));
    }
    renderComposer();
    renderSeats();
    renderEndActions();
  }

  // ============================================================ 输入区
  function autosize() {
    const input = $('#input');
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight, 220) + 'px';
  }

  function setMode(mode) {
    if (!MODES[mode] || (S && S.run)) return;
    ui.mode = mode;
    store.set('mode', mode);
    renderComposer();
  }

  function insertMention(name) {
    const input = $('#input');
    const at = '@' + name + ' ';
    const start = input.selectionStart == null ? input.value.length : input.selectionStart;
    input.value = input.value.slice(0, start) + at + input.value.slice(input.selectionEnd == null ? start : input.selectionEnd);
    input.focus();
    input.selectionStart = input.selectionEnd = start + at.length;
    autosize();
  }

  function renderComposer() {
    const running = !!S.run;
    // 进行中时高亮正在跑的那种模式，而不是上次选的
    const shown = running && MODES[S.run.mode] ? S.run.mode : ui.mode;
    document.querySelectorAll('#modes .seg-btn').forEach((button) => {
      const on = button.dataset.mode === shown;
      button.classList.toggle('on', on);
      button.setAttribute('aria-checked', on ? 'true' : 'false');
    });
    $('#modes').classList.toggle('locked', running);

    if (!ui.rounds) ui.rounds = (S.defaults && S.defaults.max_rounds) || 3;
    $('#opt-rounds').hidden = running || ui.mode !== 'discuss';
    $('#rounds').value = String(Math.max(1, Math.min(6, ui.rounds)));

    const agents = usableAgents();
    const lead = $('#lead');
    lead.textContent = '';
    agents.forEach((a) => lead.appendChild(el('option', { value: a.key, text: a.name })));
    if (!agents.some((a) => a.key === ui.lead)) ui.lead = agents.length ? agents[0].key : '';
    lead.value = ui.lead;
    $('#opt-lead').hidden = running || ui.mode === 'discuss' || agents.length < 2;

    const mentions = $('#mentions');
    mentions.textContent = '';
    mentions.hidden = !running && ui.mode !== 'discuss';
    agents.forEach((a) => mentions.appendChild(el('button', {
      type: 'button', class: 'mention a-' + a.key, text: '@' + a.name,
      title: '点名 ' + a.name, onclick: () => insertMention(a.name),
    })));

    $('#send').textContent = running ? '插话' : '发送';
    $('#input').placeholder = running
      ? '插话：你的话会在下一位发言前送达所有模型…'
      : MODES[ui.mode].placeholder;
    $('#mode-hint').textContent = running ? '' : MODES[ui.mode].hint;
  }

  async function send() {
    const input = $('#input');
    const text = input.value.trim();
    if (!text || sending) return;
    sending = true;
    input.value = '';
    autosize();
    try {
      await api('/api/send', { text: text, mode: ui.mode, rounds: ui.rounds, lead: ui.lead });
    } catch (err) {
      if (err.code !== 'no_agents') { input.value = text; autosize(); }
      fail(err);
    } finally {
      sending = false;
    }
  }

  // ============================================================ 话题列表
  function renderRooms() {
    const box = $('#rooms');
    box.textContent = '';
    (S.rooms || []).forEach((room) => {
      const on = S.room && room.id === S.room.id;
      box.appendChild(el('button', {
        type: 'button', class: 'room' + (on ? ' on' : ''),
        onclick: () => { if (!on) api('/api/room/open', { id: room.id }).catch(fail); },
      }, [
        el('div', { class: 'room-title', text: room.title || '新话题' }),
        el('div', { class: 'room-meta', text: fmtDay(room.updated) + (room.count ? ' · ' + room.count + ' 条' : '') }),
      ]));
    });
    document.title = (S.room && S.room.title ? S.room.title + ' · ' : '') + '圆桌';
    $('#side-foot').textContent = '圆桌 v' + (S.version || '') +
      (S.mock ? ' · 模拟模式（不调用真实模型）' : ' · 本机运行，使用已登录的订阅');
  }

  // ============================================================ 工作区
  function renderFiles() {
    const files = S.files || [];
    const count = $('#files-count');
    count.hidden = !files.length;
    count.textContent = String(files.length);
    if (ui.hadFiles === false && files.length && !ui.filesOpen) setFilesOpen(true);   // 第一次出现文件时自动展开
    ui.hadFiles = files.length > 0;

    const list = $('#file-list');
    list.textContent = '';
    if (!files.length) {
      list.appendChild(el('div', {
        class: 'files-empty',
        text: '还没有文件。评审的定稿、调研的报告会保存在这里；你也可以把资料放进这个文件夹，让模型们去读。',
      }));
      return;
    }
    files.forEach((file) => {
      list.appendChild(el('button', { type: 'button', class: 'file', onclick: () => openFile(file.path) }, [
        el('div', { class: 'file-name', text: file.path }),
        el('div', { class: 'file-meta', text: fmtSize(file.size) + ' · ' + fmtDay(file.mtime) }),
      ]));
    });
  }

  function setFilesOpen(open) {
    ui.filesOpen = open;
    store.set('files', open ? '1' : '0');
    $('#files').hidden = !open;
  }

  function closeModal() { $('#modal').hidden = true; $('#modal').textContent = ''; }

  async function openFile(path) {
    let data;
    try {
      const resp = await fetch('/api/file?path=' + encodeURIComponent(path));
      if (!resp.ok) throw new Error('not_found');
      data = await resp.json();
    } catch (err) {
      toast('打不开这个文件。');
      return;
    }
    const body = el('div', { class: 'sheet-body' });
    if (data.binary) {
      body.appendChild(el('p', { text: '这不是文本文件，无法预览。可以在访达中打开。' }));
    } else if (/\.(md|markdown)$/i.test(path)) {
      body.appendChild(el('div', { class: 'md', html: window.renderMarkdown(data.text) }));
    } else {
      body.appendChild(el('pre', { class: 'plain', text: data.text }));
    }
    if (data.truncated) body.appendChild(el('p', { class: 'files-sub', text: '（文件较大，只显示了开头部分）' }));
    const modal = $('#modal');
    modal.textContent = '';
    modal.appendChild(el('div', { class: 'sheet', onclick: (event) => event.stopPropagation() }, [
      el('div', { class: 'sheet-head' }, [
        el('div', { class: 'sheet-title', text: path }),
        el('button', {
          type: 'button', class: 'btn btn-small', text: '在访达中显示',
          onclick: () => api('/api/reveal', { path: path }).catch(fail),
        }),
        el('button', { type: 'button', class: 'btn btn-small', text: '关闭', onclick: closeModal }),
      ]),
      body,
    ]));
    modal.hidden = false;
  }

  // ============================================================ 事件
  function renderAll() {
    renderRooms();
    renderTimeline();
    renderRun();        // 里面会顺带刷新输入区、席位、结尾操作
    renderFiles();
  }

  function handle(ev) {
    if (ev.type === 'snapshot' || ev.type === 'reset') {
      S = ev.state;
      ui.hadFiles = null;
      renderAll();
      return;
    }
    if (!S) return;
    switch (ev.type) {
      case 'message':
        S.messages.push(ev.message);
        appendNode(messageNode(ev.message));
        if (ev.message.sender === 'user') toBottom();
        renderEndActions();
        break;
      case 'turn.start':
        S.live = (S.live || []).concat([ev.turn]);
        addLive(ev.turn);
        renderSeats();
        renderEndActions();
        break;
      case 'turn.delta': {
        const entry = live.get(ev.turn);
        if (entry) { entry.turn.text += ev.text; entry.dirty = true; }
        break;
      }
      case 'turn.trail': {
        const entry = live.get(ev.turn);
        if (!entry) break;
        if (ev.reset) { entry.turn.text = ''; entry.dirty = true; }
        if (ev.item) {
          const index = entry.turn.trail.findIndex((item) => item.id === ev.item.id);
          if (index >= 0) entry.turn.trail[index] = ev.item; else entry.turn.trail.push(ev.item);
          const stick = nearBottom();
          drawTrailItem(entry, ev.item);
          if (stick) toBottom();
        }
        paintStatus(entry);
        renderSeats();
        break;
      }
      case 'turn.meta': {
        const entry = live.get(ev.turn);
        if (entry && ev.model) { entry.turn.model = ev.model; entry.modelEl.textContent = ev.model; }
        break;
      }
      case 'turn.end':
        finishLive(ev);
        break;
      case 'run':
        S.run = ev.run;
        renderRun();
        break;
      case 'agents':
        S.agents = ev.agents;
        renderSeats();
        renderComposer();
        renderEndActions();
        break;
      case 'files':
        S.files = ev.files;
        renderFiles();
        break;
      case 'rooms':
        S.rooms = ev.rooms;
        if (ev.room) S.room = ev.room;
        renderRooms();
        break;
      default:
        break;
    }
  }

  function connect() {
    const source = new EventSource('/api/events');
    source.onopen = () => { $('#banner').hidden = true; };
    source.onmessage = (event) => {
      let data;
      try { data = JSON.parse(event.data); } catch (err) { return; }
      handle(data);
    };
    source.onerror = () => {
      const banner = $('#banner');
      banner.textContent = '与本地服务的连接断开了，正在重连…（如果服务已经退出，请重新运行 python3 -m roundtable）';
      banner.hidden = false;
    };
  }

  // ============================================================ 绑定
  function bind() {
    const sc = scroller();
    sc.addEventListener('scroll', () => {
      pinned = sc.scrollHeight - sc.scrollTop - sc.clientHeight < 80;
    }, { passive: true });
    if (window.ResizeObserver) {
      const follow = new ResizeObserver(() => { if (pinned) sc.scrollTop = sc.scrollHeight; });
      follow.observe($('#timeline'));
      follow.observe(sc);
    }

    const input = $('#input');
    input.addEventListener('input', autosize);
    input.addEventListener('keydown', (event) => {
      // 输入法组字时的回车是选字，不是发送
      if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        send();
      }
    });
    $('#send').addEventListener('click', send);

    document.querySelectorAll('#modes .seg-btn').forEach((button) => {
      button.addEventListener('click', () => setMode(button.dataset.mode));
    });
    $('#rounds').addEventListener('change', (event) => {
      ui.rounds = parseInt(event.target.value, 10) || 3;
      store.set('rounds', ui.rounds);
    });
    $('#lead').addEventListener('change', (event) => {
      ui.lead = event.target.value;
      store.set('lead', ui.lead);
    });

    $('#new-room').addEventListener('click', () => {
      api('/api/room/new').then(() => $('#input').focus()).catch(fail);
    });
    $('#toggle-side').addEventListener('click', () => {
      const narrow = window.matchMedia('(max-width: 860px)').matches;
      $('#app').classList.toggle(narrow ? 'show-side' : 'no-side');
    });
    $('#toggle-files').addEventListener('click', () => setFilesOpen(!ui.filesOpen));
    $('#reveal').addEventListener('click', () => api('/api/reveal', {}).catch(fail));

    $('#modal').addEventListener('click', closeModal);
    $('#popover').addEventListener('click', (event) => event.stopPropagation());
    document.addEventListener('click', closePopover);
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') { closePopover(); closeModal(); }
    });
    window.addEventListener('resize', closePopover);
  }

  bind();
  setFilesOpen(ui.filesOpen);
  connect();
})();
