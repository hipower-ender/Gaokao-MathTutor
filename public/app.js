/* Browser side of the guided tutor. No framework and no build step.
   KaTeX (math) and marked (markdown) are loaded from /vendor. */
(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };

  // ---------------------------------------------------------------- identity
  // A random id kept in this browser stands in for an account until logins exist.
  function loadStudent() {
    var id = null;
    try { id = localStorage.getItem('tutor.student'); } catch (e) { /* storage unavailable */ }
    if (!id || !/^[A-Za-z0-9_-]{6,40}$/.test(id)) {
      var bytes = new Uint8Array(10);
      crypto.getRandomValues(bytes);
      id = 's_' + Array.prototype.map.call(bytes, function (b) { return ('0' + b.toString(16)).slice(-2); }).join('');
      try { localStorage.setItem('tutor.student', id); } catch (e) { /* storage unavailable */ }
    }
    return id;
  }

  var student = loadStudent();
  var sessionId = null;
  var busy = false;
  var state = { hint_level: 0, hints_used: 0, can_reveal: true, solved: false, revealed: false, summarized: false, answer_check: 'none', score: null };
  var sessionMode = 'guide';
  var photoTarget = 'problem';

  // ----------------------------------------------------------------- own key
  // The free version: the server has no key of its own. The student's DeepSeek key
  // is kept in this browser and sent, in a header, with the requests that can reach
  // the model. keyMode is 'user' when the server says it works that way.
  var keyMode = 'server';
  var memoryKey = '';      // stands in for storage when the browser refuses it
  var keyReturn = null;    // the problem to go back to once the key is in order
  var KEY_CODES = { key_required: true, key_invalid: true, balance: true };

  function loadKey() {
    try { return localStorage.getItem('tutor.key') || memoryKey; } catch (e) { return memoryKey; }
  }
  function storeKey(value) {
    memoryKey = value;
    try {
      if (value) { localStorage.setItem('tutor.key', value); } else { localStorage.removeItem('tutor.key'); }
    } catch (e) { /* storage unavailable: the key lasts for this visit only */ }
  }
  // Only requests that can lead to model work carry the key: every POST, and the figure.
  function withKey(headers, path, posting) {
    var key = keyMode === 'user' && (posting || path.indexOf('/api/figure') === 0) ? loadKey() : '';
    if (key) { headers['X-Api-Key'] = key; }
    return headers;
  }

  // --------------------------------------------------------------- rendering
  function escapeHtml(text) {
    return String(text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  // Model output is treated as untrusted: raw HTML is shown as text, images are
  // dropped, and only http(s) links survive.
  marked.use({
    renderer: {
      html: function (token) { return escapeHtml(token.text || token.raw || ''); },
      image: function (token) { return escapeHtml(token.text || ''); },
      link: function (token) {
        var label = this.parser.parseInline(token.tokens);
        if (!/^https?:\/\//i.test(token.href || '')) { return label; }
        return '<a href="' + escapeHtml(token.href) + '" target="_blank" rel="noopener noreferrer">' + label + '</a>';
      }
    }
  });

  var OPEN = '';
  var CLOSE = '';

  // Markdown plus LaTeX. Math is lifted out before markdown runs, so that
  // underscores, asterisks and backslashes inside formulas are left alone.
  function renderRich(source) {
    var math = [];
    function stash(tex, display) {
      math.push({ tex: tex, display: display });
      return OPEN + (math.length - 1) + CLOSE;
    }
    var text = String(source || '');
    text = text.replace(/\$\$([\s\S]+?)\$\$/g, function (_, tex) { return stash(tex, true); });
    text = text.replace(/\\\[([\s\S]+?)\\\]/g, function (_, tex) { return stash(tex, true); });
    text = text.replace(/\\\(([\s\S]+?)\\\)/g, function (_, tex) { return stash(tex, false); });
    text = text.replace(/\$((?:\\.|[^\s$\\])(?:(?:\\.|[^$\\\n])*?(?:\\.|[^\s$\\]))?)\$/g, function (_, tex) { return stash(tex, false); });

    var html = marked.parse(text, { breaks: true, gfm: true });
    return html.replace(/(\d+)/g, function (_, index) {
      var item = math[Number(index)];
      try {
        return katex.renderToString(item.tex, { displayMode: item.display, throwOnError: false, strict: false });
      } catch (e) {
        return escapeHtml(item.tex);
      }
    });
  }

  function nearBottom() {
    return window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 180;
  }
  function toBottom() {
    window.scrollTo(0, document.documentElement.scrollHeight);
  }

  // --------------------------------------------------------------------- api
  function api(path, body) {
    var options = body === undefined ? { headers: withKey({}, path, false) } : {
      method: 'POST',
      headers: withKey({ 'Content-Type': 'application/json' }, path, true),
      body: JSON.stringify(body)
    };
    return fetch(path, options).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        if (!response.ok) {
          var failure = new Error(data.error || '出错了，请重试。');
          failure.code = data.code || '';  // key_required, key_invalid, balance: see showError
          throw failure;
        }
        return data;
      });
    }, function () {
      throw new Error('连不上服务器。请确认 server.py 还在运行。');
    });
  }

  // POST /api/chat answers with server-sent events: state, status, delta, done, error.
  function streamChat(payload, handlers) {
    var finished = false;
    function dispatch(block) {
      var name = 'message';
      var data = '';
      block.split('\n').forEach(function (line) {
        if (line.indexOf('event: ') === 0) { name = line.slice(7); }
        else if (line.indexOf('data: ') === 0) { data += line.slice(6); }
      });
      if (!data) { return; }
      var parsed;
      try { parsed = JSON.parse(data); } catch (e) { return; }
      if (name === 'done' || name === 'error') { finished = true; }
      if (handlers[name]) { handlers[name](parsed); }
    }
    return fetch('/api/chat', {
      method: 'POST',
      headers: withKey({ 'Content-Type': 'application/json' }, '/api/chat', true),
      body: JSON.stringify(payload)
    }).then(function (response) {
      if (!response.ok || !response.body) {
        return response.json().catch(function () { return {}; }).then(function (data) {
          finished = true;
          handlers.error({ message: data.error || '出错了，请重试。', code: data.code || '' });
        });
      }
      var reader = response.body.getReader();
      var decoder = new TextDecoder();
      var buffer = '';
      function pump() {
        return reader.read().then(function (result) {
          if (result.done) { return; }
          buffer += decoder.decode(result.value, { stream: true });
          var cut;
          while ((cut = buffer.indexOf('\n\n')) !== -1) {
            dispatch(buffer.slice(0, cut));
            buffer = buffer.slice(cut + 2);
          }
          return pump();
        });
      }
      return pump();
    }).catch(function () {
      /* handled below */
    }).then(function () {
      if (!finished) { handlers.error({ message: '连接中断了，请再发一次。' }); }
    });
  }

  // ---------------------------------------------------------------- messages
  function bubbles(level) {
    var wrap = document.createElement('span');
    wrap.className = 'bubbles';
    wrap.setAttribute('aria-hidden', 'true');
    for (var i = 1; i <= 3; i++) {
      var cell = document.createElement('i');
      cell.textContent = String(i);
      if (i <= level) { cell.className = 'on'; }
      wrap.appendChild(cell);
    }
    return wrap;
  }

  var HINT_NAMES = { 1: '方向提示', 2: '方法提示', 3: '示范提示' };
  var DOC_LABELS = { reveal: '答案与解答', summary: '方法总结', correct: '核对后更正', grade: '批改' };
  var CHECK_TEXT = {
    pending: '第二位老师正在独立核对答案…',
    passed: '已由第二位老师独立核对，答案一致',
    corrected: '核对发现答案不一致，更正见下方',
    unavailable: '这次没能完成独立核对，建议自己再验算一遍'
  };

  function setHintTag(el, level) {
    var tag = el.querySelector('.tag');
    if (!tag) { return; }
    tag.textContent = '';
    tag.appendChild(bubbles(level));
    tag.appendChild(document.createTextNode(HINT_NAMES[level] || '提示'));
  }

  // Draws one message. The student's button presses (hint, reveal, summary) are
  // not drawn as messages; the tutor's reply carries the label instead.
  function addMessage(message) {
    if (message.role === 'user' && message.kind !== 'say' && message.kind !== 'grade') { return null; }
    var el = document.createElement('div');
    var body = document.createElement('div');
    body.className = 'body';

    if (message.role === 'user') {
      el.className = 'msg student';
      if (message.kind === 'grade') {
        var mine = document.createElement('div');
        mine.className = 'tag';
        mine.textContent = '交上去批改的解答';
        el.appendChild(mine);
      }
    } else if (message.kind === 'hint') {
      el.className = 'msg tutor hint';
      var tag = document.createElement('div');
      tag.className = 'tag';
      el.appendChild(tag);
      setHintTag(el, message.level || 1);
    } else if (DOC_LABELS[message.kind]) {
      el.className = 'msg tutor doc';
      var label = document.createElement('div');
      label.className = 'region-label';
      label.textContent = DOC_LABELS[message.kind];
      el.appendChild(label);
    } else {
      el.className = 'msg tutor';
    }

    el.appendChild(body);
    if (message.content) { body.innerHTML = renderRich(message.content); }
    $('thread').appendChild(el);
    return el;
  }

  function setStatus(el, text) {
    var body = el.querySelector('.body');
    if (body.dataset.started) { return; }
    body.innerHTML = '<span class="status"></span>';
    body.firstChild.textContent = text;
  }

  function setBody(el, text) {
    var body = el.querySelector('.body');
    body.dataset.started = '1';
    body.innerHTML = renderRich(text);
  }

  function addFinishLine(before) {
    var line = document.createElement('div');
    line.className = 'finish';
    line.textContent = state.hints_used > 0
      ? '做出来了，一共用了 ' + state.hints_used + ' 次提示'
      : '做出来了，一次提示都没用';
    $('thread').insertBefore(line, before || null);
  }

  function showError(message, code) {
    var el = document.createElement('div');
    el.className = 'msg error';
    el.setAttribute('role', 'alert');
    el.textContent = message;
    if (keyMode === 'user' && KEY_CODES[code]) {
      // The key is what went wrong, so offer the way to the key screen right here.
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'link';
      button.textContent = '打开“我的 Key”';
      button.addEventListener('click', function () { openKey(''); });
      el.appendChild(button);
    }
    $('thread').appendChild(el);
    toBottom();
  }

  // tone: true or 'bad' for a problem, 'good' for a confirmation, nothing for plain.
  function note(id, text, tone) {
    var el = $(id);
    el.hidden = !text;
    el.textContent = text || '';
    el.className = 'field-note' + (tone === 'good' ? ' good' : tone ? ' bad' : '');
  }

  // ------------------------------------------------------------------ figure
  // The figure is the student's choice: 看图像 turns it on, and the choice is
  // remembered in this browser for later problems. Nothing is prepared until then.
  // The server sends plotting instructions and plot.js computes and draws the curves.
  // While the figure is on, the page keeps asking until the solver's version has
  // arrived ("final"), and asks again when the problem is finished, because only
  // then are the solved items included.
  var figureOn = false;
  var figureAvailable = true;
  var figureTimer = null;
  var figureRequest = 0;
  try { figureOn = localStorage.getItem('tutor.figure') === '1'; } catch (e) { /* storage unavailable */ }

  function showFigureState() {
    $('figure-bar').hidden = !figureAvailable;
    $('figure-toggle').textContent = figureOn ? '收起图像' : '看图像';
    $('figure-toggle').setAttribute('aria-expanded', figureOn ? 'true' : 'false');
    if (!figureOn) {
      $('figure').hidden = true;
      $('figure-note').textContent = '';
    }
  }

  function setFigureOn(value) {
    figureOn = value;
    try { localStorage.setItem('tutor.figure', value ? '1' : '0'); } catch (e) { /* storage unavailable */ }
    clearTimeout(figureTimer);
    figureRequest++;
    showFigureState();
    if (figureOn) { loadFigure(0); }
  }

  function loadFigure(attempt) {
    var forSession = sessionId;
    var request = ++figureRequest;
    clearTimeout(figureTimer);
    if (!forSession || !figureOn || !figureAvailable || !window.TutorPlot) { return; }
    if (attempt === 0 && $('figure').hidden) { $('figure-note').textContent = '正在画图…'; }
    api('/api/figure?id=' + forSession + '&student=' + student + '&want=1').then(function (data) {
      if (sessionId !== forSession || request !== figureRequest || !figureOn) { return; }
      var built = data.lines && data.lines.length ? TutorPlot.build(data.lines) : null;
      if (built) {
        $('figure').innerHTML = built.svg;
        $('figure').hidden = false;
        $('figure-note').textContent = '';
      } else if (data.status === 'none' || data.final) {
        $('figure-note').textContent = '这道题没有可以画的图像。';
      }
      if (!data.final && attempt < 40) {
        figureTimer = setTimeout(function () { loadFigure(attempt + 1); }, 3000);
      }
    }).catch(function (err) {
      if (request !== figureRequest) { return; }
      $('figure-note').textContent = err && KEY_CODES[err.code]
        ? '画图要用到你的 Key，请先在“我的 Key”里填好。'
        : '图像没有画出来，可以再点一次试试。';
    });
  }

  // ------------------------------------------------------------------- state
  function applyState(next) {
    var wasFinished = state.solved || state.revealed;
    ['hint_level', 'hints_used', 'can_reveal', 'solved', 'revealed', 'summarized', 'answer_check', 'score'].forEach(function (key) {
      if (next[key] !== undefined) { state[key] = next[key]; }
    });
    refreshControls();
    if (!wasFinished && (state.solved || state.revealed)) { loadFigure(0); }
  }

  function refreshControls() {
    var finished = state.solved || state.revealed;
    var cells = $('hint-bubbles').children;
    for (var i = 0; i < cells.length; i++) {
      cells[i].className = i < state.hint_level ? 'on' : '';
    }
    $('hint-btn').hidden = finished;
    $('reveal-btn').hidden = finished;
    $('summary-btn').hidden = !finished || state.summarized;
    $('variant-btn').hidden = !finished;

    $('hint-btn').disabled = busy;
    $('reveal-btn').disabled = busy || !state.can_reveal;
    $('summary-btn').disabled = busy;
    $('variant-btn').disabled = busy;
    $('say-btn').disabled = busy;
    $('say-photo').disabled = busy;

    // In a 批改 session the first thing sent is the full solution, so the main
    // button marks it. Everywhere else marking is the extra button.
    var gradeFirst = markingFirst();
    $('say-btn').textContent = gradeFirst ? '提交批改' : '发送';
    $('say-input').placeholder = gradeFirst ? '把完整解答打在这里，或者点“拍照”…' : '写下这一步…';
    $('grade-btn').hidden = gradeFirst;
    $('grade-btn').disabled = busy;
    $('grade-btn').textContent = state.score ? '再批改一次' : '批改整份解答';

    if (!finished && !state.can_reveal) {
      $('actions-note').textContent = '先试一步，或用两次提示，就能看答案';
    } else if (!$('actions-note').dataset.sticky) {
      $('actions-note').textContent = '';
    }
  }

  function markingFirst() {
    return sessionMode === 'grade' && !state.score;
  }

  function setBusy(value) {
    busy = value;
    refreshControls();
  }

  // -------------------------------------------------------------------- turn
  function turn(action, text) {
    if (busy || !sessionId) { return; }
    setBusy(true);
    var wasSolved = state.solved;
    var wrote = action === 'say' || action === 'grade';
    var studentEl = wrote ? addMessage({ role: 'user', kind: action, content: text }) : null;
    var replyEl = addMessage({
      role: 'assistant',
      kind: action,
      level: action === 'hint' ? Math.min(state.hint_level + 1, 3) : 0,
      content: ''
    });
    setStatus(replyEl, '老师在看…');
    // An answer is read from its first line, so bring its top into view and leave
    // the page there. Everything else follows the newest text.
    var follow = action !== 'reveal' && action !== 'grade';
    if (follow) { toBottom(); } else { replyEl.scrollIntoView({ block: 'start' }); }

    var received = '';
    var scheduled = false;
    function draw() {
      scheduled = false;
      var stick = follow && nearBottom();
      setBody(replyEl, received);
      if (stick) { toBottom(); }
    }

    return streamChat({ id: sessionId, student: student, action: action, text: text || '' }, {
      state: function (data) {
        applyState(data);
        if (action === 'hint') { setHintTag(replyEl, data.hint_level); }
      },
      status: function (data) { setStatus(replyEl, data.text); },
      delta: function (data) {
        received += data.text;
        if (!scheduled) { scheduled = true; requestAnimationFrame(draw); }
      },
      done: function (data) {
        received = data.content;
        draw();
        applyState(data);
        if (data.solved && !wasSolved) { addFinishLine(); toBottom(); }
        if (action === 'reveal' && data.answer_check === 'pending') { startVerify(replyEl); }
      },
      error: function (data) {
        replyEl.remove();
        if (studentEl) {
          studentEl.remove();
          $('say-input').value = text;
          resizeSay();
          refreshPreview('say-input', 'say-preview');
        }
        showError(data.message, data.code);
        // The server rolled the turn back; ask it for the true state.
        api('/api/session?id=' + sessionId + '&student=' + student).then(function (data) {
          applyState(data.state);
        }).catch(function () { /* keep what we have */ });
      }
    }).then(function () { setBusy(false); });
  }

  // ------------------------------------------------------------ second opinion
  // An answer given before the solver had finished is checked afterwards. The line
  // under the answer shows the outcome; a disagreement adds a corrected solution.
  function setCheck(afterEl, kind, text) {
    var next = afterEl.nextSibling;
    var line = next && next.classList && next.classList.contains('check') ? next : null;
    if (!kind) {
      if (line) { line.remove(); }
      return;
    }
    if (!line) {
      line = document.createElement('div');
      afterEl.parentNode.insertBefore(line, afterEl.nextSibling);
    }
    line.className = 'check ' + kind;
    line.textContent = text || CHECK_TEXT[kind];
  }

  function startVerify(revealEl) {
    var forSession = sessionId;
    var correction = null;
    var received = '';
    var scheduled = false;
    function alive() { return sessionId === forSession && document.body.contains(revealEl); }
    function draw() {
      scheduled = false;
      if (correction && alive()) { setBody(correction, received); }
    }
    setCheck(revealEl, 'pending');
    streamChat({ id: forSession, student: student, action: 'verify', text: '' }, {
      status: function (data) {
        if (alive() && !correction) { setCheck(revealEl, 'pending', data.text); }
      },
      verdict: function () {
        if (!alive()) { return; }
        setCheck(revealEl, 'corrected');
        correction = addMessage({ role: 'assistant', kind: 'correct', content: '' });
        setStatus(correction, '正在写更正后的解答…');
      },
      state: function (data) { if (alive()) { applyState(data); } },
      delta: function (data) {
        received += data.text;
        if (!scheduled) { scheduled = true; requestAnimationFrame(draw); }
      },
      done: function (data) {
        if (!alive()) { return; }
        applyState(data);
        if (correction) {
          received = data.content || received;
          draw();
        } else {
          setCheck(revealEl, CHECK_TEXT[data.answer_check] ? data.answer_check : '');
        }
      },
      error: function (data) {
        if (!alive()) { return; }
        if (correction) { correction.remove(); }
        setCheck(revealEl, 'unavailable', '核对没有完成：' + data.message);
      }
    });
  }

  // Sends what is in the box: as a step in the conversation, or (asGrade) as a
  // full solution to be marked.
  function sendSay(asGrade) {
    var input = $('say-input');
    var text = input.value.trim();
    var grading = asGrade === true || markingFirst();
    if (busy) { return; }
    if (!text) {
      if (grading) { note('say-note', '先把完整解答写在上面的框里，或者点“拍照”。', true); input.focus(); }
      return;
    }
    input.value = '';
    resizeSay();
    refreshPreview('say-input', 'say-preview');
    note('say-note', '');
    turn(grading ? 'grade' : 'say', text);
  }

  // ------------------------------------------------------------------- views
  function showView(name) {
    ['start', 'chat', 'notebook', 'key'].forEach(function (view) {
      $('view-' + view).hidden = view !== name;
    });
    $('new-problem').hidden = name === 'start';
  }

  function showStart() {
    sessionId = null;
    history.replaceState(null, '', location.pathname);
    showView('start');
    refreshKeyNotice();
    window.scrollTo(0, 0);
  }

  // ----------------------------------------------------------- the key screen
  function refreshKeyNotice() {
    $('open-key').hidden = keyMode !== 'user';
    $('key-notice').hidden = !(keyMode === 'user' && !loadKey());
  }

  function maskKey(key) {
    return key.length > 10 ? key.slice(0, 3) + '…' + key.slice(-4) : '已填写';
  }

  // message: why the student was brought here, if something sent them.
  function openKey(message) {
    keyReturn = sessionId && !$('view-chat').hidden ? sessionId : keyReturn;
    var saved = loadKey();
    showView('key');
    $('key-input').value = '';
    $('key-clear').hidden = !saved;
    $('key-done').hidden = true;
    if (message) {
      note('key-note', message, true);
    } else if (saved) {
      note('key-note', '已保存的 Key：' + maskKey(saved) + '。想换一个，把新的粘贴到上面再保存。');
    } else {
      note('key-note', '');
    }
    window.scrollTo(0, 0);
    $('key-input').focus();
  }

  function saveKey() {
    var previous = loadKey();
    var key = $('key-input').value.trim() || previous;
    if (!key) {
      note('key-note', '先把 Key 粘贴到上面。', true);
      $('key-input').focus();
      return;
    }
    if (!/^[\x21-\x7e]{8,200}$/.test(key)) {
      note('key-note', '这不像一个 API Key：请整段复制，中间和前后都不要有空格。', true);
      return;
    }
    storeKey(key);  // the check below sends it the way every later request will
    $('key-save').disabled = true;
    note('key-note', '正在检查…');
    api('/api/key/check', {}).then(function (data) {
      var text = '可以用了。';
      if (data.balance) { text += '账户余额 ' + data.balance + '。'; }
      else if (data.available === null) { text += '这个服务查不到余额，开始做题时会再验证。'; }
      $('key-input').value = '';
      note('key-note', text, 'good');
      $('key-clear').hidden = false;
      $('key-done').textContent = keyReturn ? '回到刚才的题' : '去做题';
      $('key-done').hidden = false;
    }).catch(function (err) {
      // A key the API refused is not kept; the one that worked before, if any, stays.
      if (err.code === 'key_invalid') { storeKey(previous); }
      $('key-clear').hidden = !loadKey();
      note('key-note', err.message, true);
    }).then(function () {
      $('key-save').disabled = false;
      refreshKeyNotice();
    });
  }

  function clearKey() {
    storeKey('');
    $('key-input').value = '';
    $('key-clear').hidden = true;
    $('key-done').hidden = true;
    note('key-note', '已清除。这台设备上不再保存 Key。');
    refreshKeyNotice();
  }

  function leaveKey() {
    var back = keyReturn;
    keyReturn = null;
    if (back) { openSession(back).catch(showStart); } else { showStart(); }
  }

  function showSession(data) {
    sessionId = data.id;
    sessionMode = data.mode || 'guide';
    history.replaceState(null, '', '#' + data.id);
    showView('chat');
    $('problem-text').innerHTML = renderRich(data.problem);
    $('figure').hidden = true;
    $('figure').textContent = '';
    $('figure-note').textContent = '';
    showFigureState();
    $('thread').textContent = '';
    delete $('actions-note').dataset.sticky;
    $('actions-note').textContent = '';

    var finishBefore = null;
    var lastWorked = null;
    var revealEl = null;
    data.messages.forEach(function (message) {
      var el = addMessage(message);
      if (!el || message.role !== 'assistant') { return; }
      if (message.kind === 'summary' && !finishBefore) { finishBefore = el; }
      if (message.kind === 'say' || message.kind === 'hint') { lastWorked = el; }
      if (message.kind === 'reveal') { revealEl = el; }
    });
    busy = false;
    applyState(data.state);
    loadFigure(0);
    if (data.state.solved) {
      addFinishLine(finishBefore || (lastWorked ? lastWorked.nextSibling : null));
    }
    $('say-input').value = '';
    resizeSay();
    refreshPreview('say-input', 'say-preview');
    window.scrollTo(0, 0);

    if (revealEl && (data.state.answer_check === 'pending' || data.state.answer_check === 'unavailable')) {
      startVerify(revealEl);  // the check never came back, or gave up before the solver finished
    } else if (revealEl && CHECK_TEXT[data.state.answer_check]) {
      setCheck(revealEl, data.state.answer_check);
    }
    // "直接看答案": ask for the answer the moment the session opens.
    if (data.mode === 'answer' && !data.messages.length) { turn('reveal'); }
  }

  // An open tab keeps running the page it loaded. When the page files on the server
  // have changed since then, say so instead of quietly lacking the new controls.
  var pageVersion = null;
  function checkForUpdate() {
    api('/api/config').then(function (config) {
      if (config.version && pageVersion && config.version !== pageVersion) { $('update-notice').hidden = false; }
    }).catch(function () { /* the next check will try again */ });
  }

  // Opens a new session. fields: problem, mode, redo_of, practice_point.
  function createSession(fields) {
    checkForUpdate();
    var body = { student: student, mode: fields.mode || 'guide' };
    ['problem', 'redo_of', 'practice_point'].forEach(function (key) {
      if (fields[key]) { body[key] = fields[key]; }
    });
    return api('/api/session', body).then(showSession);
  }

  function startProblem(text, mode) {
    var problem = (text || '').trim();
    if (!problem) {
      note('problem-note', '先把题目写上来。', true);
      $('problem-input').focus();
      return Promise.resolve();
    }
    if (keyMode === 'user' && !loadKey()) {
      // The problem stays in the box; it is still there when they come back.
      openKey('先填写你自己的 Key，再开始做题。题目我们先帮你留着。');
      return Promise.resolve();
    }
    ['start-answer', 'start-guide', 'start-grade'].forEach(function (id) { $(id).disabled = true; });
    note('problem-note', '');
    return createSession({ problem: problem, mode: mode }).then(function () {
      $('problem-input').value = '';
      refreshPreview('problem-input', 'problem-preview');
    }).catch(function (err) {
      if (keyMode === 'user' && (err.code === 'key_required' || err.code === 'key_invalid')) {
        openKey(err.message);
      } else {
        note('problem-note', err.message, true);
      }
    }).then(function () {
      ['start-answer', 'start-guide', 'start-grade'].forEach(function (id) { $(id).disabled = false; });
    });
  }

  function openSession(id) {
    return api('/api/session?id=' + encodeURIComponent(id) + '&student=' + student).then(showSession);
  }

  function formatWhen(seconds) {
    var d = new Date(seconds * 1000);
    var pad = function (n) { return (n < 10 ? '0' : '') + n; };
    return (d.getMonth() + 1) + '月' + d.getDate() + '日 ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
  }

  // ------------------------------------------------------------------ 错题本
  var OUTCOME_TEXT = { independent: '独立做出', helped: '部分靠帮助', revealed: '没做出来', open: '没做完' };

  function marksOf(list) {
    var wrap = document.createElement('span');
    wrap.className = 'marks';
    wrap.setAttribute('role', 'img');
    wrap.setAttribute('aria-label', list.map(function (kind) { return OUTCOME_TEXT[kind]; }).join('，'));
    list.forEach(function (kind) {
      var cell = document.createElement('i');
      cell.className = kind;
      wrap.appendChild(cell);
    });
    return wrap;
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) { node.className = className; }
    if (text !== undefined) { node.textContent = text; }
    return node;
  }

  function openNotebook() {
    sessionId = null;
    history.replaceState(null, '', '#notebook');
    showView('notebook');
    window.scrollTo(0, 0);
    note('nb-weak-note', '');
    note('nb-due-note', '');
    $('nb-summary').textContent = '正在翻错题本…';
    ['nb-weak-region', 'nb-due-region', 'nb-all-region'].forEach(function (id) { $(id).hidden = true; });
    api('/api/notebook?student=' + student).then(renderNotebook).catch(function (err) {
      $('nb-summary').textContent = err.message;
    });
  }

  function renderNotebook(data) {
    var totals = data.totals;
    if (!data.entries.length) {
      $('nb-summary').textContent = '还没有记录。做几道题，这里会告诉你哪些考点最该练。';
      return;
    }
    var finished = totals.independent + totals.helped + totals.revealed;
    $('nb-summary').textContent = '做完 ' + finished + ' 道：独立做出 ' + totals.independent + ' 道，部分靠帮助 ' +
      totals.helped + ' 道，没做出来 ' + totals.revealed + ' 道。' + (totals.open ? '另有 ' + totals.open + ' 道没做完。' : '');

    // Weak points, each with a button that writes a practice problem for it.
    var weak = $('nb-weak');
    weak.textContent = '';
    $('nb-weak-region').hidden = false;
    if (!data.weak_points.length) {
      weak.appendChild(el('li', 'history-empty', '目前没有薄弱考点。需要提示或看了答案的题，会让对应的考点出现在这里。'));
    }
    data.weak_points.forEach(function (row) {
      var li = el('li');
      var main = el('div', 'weak-main');
      main.appendChild(el('span', 'weak-name', row.point));
      if (row.module) { main.appendChild(el('span', 'weak-module', row.module)); }
      main.appendChild(marksOf(row.marks));
      var button = el('button', 'btn ghost', '练一道');
      button.type = 'button';
      button.addEventListener('click', function () { practise(row.point, button); });
      li.appendChild(main);
      li.appendChild(button);
      weak.appendChild(li);
    });

    // Problems whose re-do date has come.
    var due = $('nb-due');
    due.textContent = '';
    $('nb-due-region').hidden = !data.due.length;
    data.due.forEach(function (item) {
      var li = el('li');
      var main = el('div', 'weak-main');
      var title = el('div', 'history-title');
      title.innerHTML = renderRich(item.title);
      var when = item.days_since > 0 ? item.days_since + ' 天前' : '今天';
      main.appendChild(title);
      main.appendChild(el('div', 'history-meta', when + '，' + OUTCOME_TEXT[item.last_outcome] + (item.attempts > 1 ? '，已做 ' + item.attempts + ' 次' : '')));
      var button = el('button', 'btn ghost', '重做');
      button.type = 'button';
      button.addEventListener('click', function () {
        button.disabled = true;
        createSession({ redo_of: item.id, mode: 'guide' }).catch(function (err) {
          note('nb-due-note', err.message, true);
          button.disabled = false;
        });
      });
      li.appendChild(main);
      li.appendChild(button);
      due.appendChild(li);
    });

    // Everything, newest first, with the teacher's note where there is one.
    var all = $('nb-all');
    all.textContent = '';
    $('nb-all-region').hidden = false;
    data.entries.forEach(function (item) {
      var li = el('li');
      var button = el('button');
      button.type = 'button';
      var title = el('div', 'history-title');
      title.innerHTML = renderRich(item.title);
      var status = OUTCOME_TEXT[item.outcome];
      if (item.score) {
        status = '批改得分 ' + item.score.got + ' / ' + item.score.full;
      } else if (item.outcome === 'helped') {
        status = '靠 ' + item.hints_used + ' 次提示做出';
      } else if (item.outcome === 'revealed') {
        status = '看了答案';
      }
      var parts = [formatWhen(item.created)];
      if (item.module) { parts.push(item.module); }
      parts.push(status);
      if (item.redo_of) { parts.push('重做'); }
      if (item.practice_point) { parts.push('针对练习'); }
      button.appendChild(title);
      button.appendChild(el('div', 'history-meta', parts.join('，')));
      var review = item.review || {};
      if (review['卡点'] && review['卡点'] !== '无') {
        button.appendChild(el('div', 'history-note', '卡点：' + review['卡点']));
      }
      if (review['建议'] && item.outcome !== 'independent') {
        button.appendChild(el('div', 'history-note', '下次：' + review['建议']));
      }
      button.addEventListener('click', function () {
        openSession(item.id).catch(function (err) { $('nb-summary').textContent = err.message; });
      });
      li.appendChild(button);
      all.appendChild(li);
    });
  }

  function practise(point, button) {
    button.disabled = true;
    note('nb-weak-note', '正在针对“' + point + '”出一道题，大约需要半分钟…');
    api('/api/practice', { student: student, point: point }).then(function (data) {
      return createSession({ problem: data.problem, mode: 'guide', practice_point: data.point });
    }).catch(function (err) {
      note('nb-weak-note', err.message, true);
    }).then(function () {
      button.disabled = false;
    });
  }

  // ------------------------------------------------------------------ photos
  // Shrink before upload: a phone photo is several megabytes, and the model
  // resizes images to about 1300 x 1300 pixels anyway.
  function shrinkImage(file) {
    return new Promise(function (resolve, reject) {
      var url = URL.createObjectURL(file);
      var image = new Image();
      image.onload = function () {
        var scale = Math.min(1, 1600 / Math.max(image.naturalWidth, image.naturalHeight));
        var canvas = document.createElement('canvas');
        canvas.width = Math.round(image.naturalWidth * scale);
        canvas.height = Math.round(image.naturalHeight * scale);
        var context = canvas.getContext('2d');
        context.fillStyle = '#fff';
        context.fillRect(0, 0, canvas.width, canvas.height);
        context.drawImage(image, 0, 0, canvas.width, canvas.height);
        URL.revokeObjectURL(url);
        resolve(canvas.toDataURL('image/jpeg', 0.85));
      };
      image.onerror = function () {
        URL.revokeObjectURL(url);
        reject(new Error('这张图片打不开，请换一张。'));
      };
      image.src = url;
    });
  }

  function readPhoto(file, target) {
    var isWork = target === 'work';
    var noteId = isWork ? 'say-note' : 'problem-note';
    var inputId = isWork ? 'say-input' : 'problem-input';
    var previewId = isWork ? 'say-preview' : 'problem-preview';
    note(noteId, '正在识别图片…');
    return shrinkImage(file).then(function (dataUrl) {
      return api('/api/ocr', { image: dataUrl, kind: isWork ? 'work' : 'problem' });
    }).then(function (data) {
      var input = $(inputId);
      input.value = input.value.trim() ? input.value.replace(/\s+$/, '') + '\n' + data.text : data.text;
      if (isWork) { resizeSay(); }
      refreshPreview(inputId, previewId);
      note(noteId, isWork ? '识别好了。对照预览核对一遍，有错就改，然后发送或交去批改。' : '识别好了。对照预览核对一遍，有错就改，再选怎么做。');
      input.focus();
    }).catch(function (err) {
      note(noteId, err.message, true);
    });
  }

  // ---------------------------------------------------------------- composer
  function refreshPreview(inputId, previewId) {
    var value = $(inputId).value;
    var preview = $(previewId);
    if (/[$\\]/.test(value) && value.trim()) {
      preview.hidden = false;
      preview.innerHTML = renderRich(value);
    } else {
      preview.hidden = true;
      preview.textContent = '';
    }
  }

  function resizeSay() {
    var input = $('say-input');
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight + 3, 168) + 'px';
  }

  // Formula keys. `tex` snippets are wrapped in $...$ unless the cursor is
  // already inside a formula; `caret` is where the cursor lands in the snippet.
  var KEYS = [
    { label: '分数', tex: '\\frac{}{}', caret: 6 },
    { label: '根号', tex: '\\sqrt{}', caret: 6 },
    { label: '平方', raw: '^2' },
    { label: '上标', raw: '^{}', caret: 2 },
    { label: '下标', raw: '_{}', caret: 2 },
    { label: '≥', raw: '≥' }, { label: '≤', raw: '≤' }, { label: '≠', raw: '≠' },
    { label: '±', raw: '±' }, { label: 'π', raw: 'π' }, { label: '∈', raw: '∈' },
    { label: '∞', raw: '∞' }, { label: '∪', raw: '∪' }, { label: '∩', raw: '∩' }
  ];

  function insertKey(key) {
    var input = $('say-input');
    var start = input.selectionStart;
    var end = input.selectionEnd;
    var before = input.value.slice(0, start);
    var snippet = key.raw || key.tex;
    var caret = key.caret === undefined ? snippet.length : key.caret;
    var insideMath = (before.match(/\$/g) || []).length % 2 === 1;
    if (key.tex && !insideMath) {
      snippet = '$' + snippet + '$';
      caret += 1;
    }
    input.value = before + snippet + input.value.slice(end);
    input.focus();
    input.setSelectionRange(start + caret, start + caret);
    resizeSay();
    refreshPreview('say-input', 'say-preview');
  }

  // -------------------------------------------------------------------- wire
  function wire() {
    $('brand').addEventListener('click', showStart);
    $('new-problem').addEventListener('click', showStart);
    $('open-notebook').addEventListener('click', openNotebook);
    $('open-key').addEventListener('click', function () { openKey(''); });
    $('key-notice-btn').addEventListener('click', function () { openKey(''); });
    $('key-save').addEventListener('click', saveKey);
    $('key-clear').addEventListener('click', clearKey);
    $('key-done').addEventListener('click', leaveKey);
    $('key-input').addEventListener('keydown', function (event) {
      if (event.key === 'Enter') { event.preventDefault(); saveKey(); }
    });
    $('reload-page').addEventListener('click', function () { location.reload(); });
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden) { checkForUpdate(); }
    });
    $('figure-toggle').addEventListener('click', function () { setFigureOn(!figureOn); });

    $('start-answer').addEventListener('click', function () { startProblem($('problem-input').value, 'answer'); });
    $('start-guide').addEventListener('click', function () { startProblem($('problem-input').value, 'guide'); });
    $('start-grade').addEventListener('click', function () { startProblem($('problem-input').value, 'grade'); });
    $('problem-input').addEventListener('input', function () {
      refreshPreview('problem-input', 'problem-preview');
    });
    $('problem-input').addEventListener('paste', function (event) {
      var items = (event.clipboardData && event.clipboardData.items) || [];
      for (var i = 0; i < items.length; i++) {
        if (items[i].type.indexOf('image/') === 0) {
          event.preventDefault();
          readPhoto(items[i].getAsFile(), 'problem');
          return;
        }
      }
    });

    $('problem-photo').addEventListener('click', function () { photoTarget = 'problem'; $('file-input').click(); });
    $('say-photo').addEventListener('click', function () { photoTarget = 'work'; $('file-input').click(); });
    $('file-input').addEventListener('change', function () {
      var file = this.files && this.files[0];
      this.value = '';
      if (file) { readPhoto(file, photoTarget); }
    });

    $('hint-btn').addEventListener('click', function () { turn('hint'); });
    $('reveal-btn').addEventListener('click', function () { turn('reveal'); });
    $('summary-btn').addEventListener('click', function () { turn('summary'); });
    $('variant-btn').addEventListener('click', function () {
      if (busy) { return; }
      setBusy(true);
      $('actions-note').dataset.sticky = '1';
      $('actions-note').textContent = '正在出变式题，大约需要一分钟…';
      api('/api/variant', { id: sessionId, student: student }).then(function (data) {
        return createSession({ problem: data.problem, mode: 'guide' });
      }).catch(function (err) {
        showError(err.message, err.code);
      }).then(function () {
        delete $('actions-note').dataset.sticky;
        $('actions-note').textContent = '';
        setBusy(false);
      });
    });

    $('say-btn').addEventListener('click', function () { sendSay(false); });
    $('grade-btn').addEventListener('click', function () { sendSay(true); });
    $('say-input').addEventListener('input', function () {
      resizeSay();
      refreshPreview('say-input', 'say-preview');
    });
    var touch = window.matchMedia && window.matchMedia('(pointer: coarse)').matches;
    $('say-input').addEventListener('keydown', function (event) {
      // Enter sends on a keyboard; on a phone it makes a new line. Never send
      // while a Chinese input method is still composing.
      if (event.key === 'Enter' && !event.shiftKey && !touch && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        sendSay(false);
      }
    });

    KEYS.forEach(function (key) {
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'key';
      button.textContent = key.label;
      button.addEventListener('click', function () { insertKey(key); });
      $('keys').appendChild(button);
    });
  }

  function boot() {
    wire();
    api('/api/config').then(function (config) {
      $('brand').textContent = config.app_name;
      document.title = config.app_name;
      $('demo-notice').hidden = !config.demo;
      keyMode = config.key_mode === 'user' ? 'user' : 'server';
      if (config.demo && keyMode === 'user') {
        $('demo-notice').textContent = '演示模式：回复是预先写好的脚本，没有连接模型。想看看免费版的流程，在“我的 Key”里随便填 8 个以上的字母数字就行，不要填真的 Key。';
      }
      refreshKeyNotice();
      pageVersion = config.version || null;
      figureAvailable = config.figure !== false;
      showFigureState();
      config.examples.forEach(function (example) {
        var chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'chip';
        chip.textContent = example.label;
        chip.addEventListener('click', function () {
          $('problem-input').value = example.text;
          refreshPreview('problem-input', 'problem-preview');
          note('problem-note', '');
          $('problem-input').focus();
        });
        $('example-list').appendChild(chip);
      });
    }).catch(function (err) {
      note('problem-note', err.message, true);
    }).then(function () {
      // After the settings are in, so that a reopened problem knows whether to send the key.
      var fromHash = location.hash.slice(1);
      if (fromHash === 'notebook') {
        openNotebook();
      } else if (/^[A-Za-z0-9_-]{6,40}$/.test(fromHash)) {
        openSession(fromHash).catch(showStart);
      }
    });
  }

  boot();
})();
