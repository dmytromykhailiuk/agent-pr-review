'use strict';

(() => {
  const LS_VIEW = 'apr:view';
  const HL_LIMIT = 300000;
  const mqMobile = window.matchMedia('(max-width: 768px)');
  const mqWide = window.matchMedia('(min-width: 1024px)');

  const SEVERITY_RANK = { blocker: 0, major: 1, minor: 2 };
  const SEVERITY_TEXT = { blocker: 'Blocker', major: 'Major', minor: 'Minor' };
  const RESULT_TEXT = { PASS: 'Passed', FAIL: 'Failed', INCONCLUSIVE: 'Inconclusive' };
  const VERDICT_CLASS = { PASS: 'pass', FAIL: 'fail', INCONCLUSIVE: 'inconclusive' };
  const REASON_TEXT = {
    no_clone: 'no local clone of the repository',
    no_vault: 'the local clone has no initialized vault',
    vault_cli_missing: 'the vault CLI is not installed',
    multiple_clones: 'several local clones match',
  };
  const STATUS_TEXT = { added: 'Added', deleted: 'Deleted', renamed: 'Renamed', binary: 'Binary' };

  const S = {
    data: null,
    pr: {},
    files: [],
    roles: new Map(),
    prFindings: [],
    suggestions: [],
    viewedKey: null,
    viewed: new Set(),
    collapsed: new Set(),
    treeCollapsed: new Set(),
    shownLarge: new Set(),
    viewPref: readLS(LS_VIEW),
    drawerOpen: false,
    treeHidden: false,
    activeFile: null,
    lastMode: null,
  };
  const el = {};

  const SVG_NS = 'http://www.w3.org/2000/svg';
  const ICONS = {
    chevron: '<path d="M4 6l4 4 4-4"/>',
    file: '<path d="M4 1.5h5l3 3v10H4zM9 1.5v3h3"/>',
    folder: '<path d="M1.5 3h4.5l1.5 1.5h7v8.5h-13z"/>',
    check: '<path d="M3 8.5l3 3 7-7"/>',
    sidebar: '<path d="M2 2.5h12v11H2zM6 2.5v11"/>',
    close: '<path d="M4 4l8 8M12 4l-8 8"/>',
    added: '<path d="M2.5 2.5h11v11h-11zM8 5v6M5 8h6"/>',
    deleted: '<path d="M2.5 2.5h11v11h-11zM5 8h6"/>',
    modified: '<path d="M2.5 2.5h11v11h-11z"/><circle cx="8" cy="8" r="2" fill="currentColor" stroke="none"/>',
    renamed: '<path d="M2.5 2.5h11v11h-11zM4.5 8h6M8.5 5.5 11 8l-2.5 2.5"/>',
    binary: '<path d="M2.5 2.5h11v11h-11zM5.5 5.5v5M8 5.5h2v5H8z"/>',
    flag: '<path d="M3.5 14.5V2M3.5 2.5h8l-2 3 2 3h-8"/>',
    link: '<path d="M6.5 9.5l3-3M7 4.5l1.5-1.5a2.5 2.5 0 0 1 3.5 3.5L10.5 8M9 11.5 7.5 13A2.5 2.5 0 0 1 4 9.5L5.5 8"/>',
  };

  const EXT_LANG = {
    js: 'javascript', mjs: 'javascript', cjs: 'javascript', jsx: 'javascript',
    ts: 'typescript', tsx: 'typescript', mts: 'typescript', cts: 'typescript',
    py: 'python', pyi: 'python', rb: 'ruby', go: 'go', rs: 'rust', java: 'java',
    kt: 'kotlin', kts: 'kotlin', swift: 'swift', c: 'c', h: 'c', cc: 'cpp', cpp: 'cpp',
    cxx: 'cpp', hpp: 'cpp', hh: 'cpp', cs: 'csharp', php: 'php', sh: 'bash', bash: 'bash',
    zsh: 'bash', json: 'json', jsonl: 'json', yml: 'yaml', yaml: 'yaml', toml: 'ini',
    ini: 'ini', cfg: 'ini', md: 'markdown', markdown: 'markdown', html: 'xml', htm: 'xml',
    xml: 'xml', svg: 'xml', vue: 'xml', css: 'css', scss: 'scss', less: 'less', sql: 'sql',
    lua: 'lua', pl: 'perl', pm: 'perl', r: 'r', m: 'objectivec', mm: 'objectivec',
    graphql: 'graphql', gql: 'graphql', mk: 'makefile', diff: 'diff', patch: 'diff',
    vb: 'vbnet', wat: 'wasm',
  };
  const NAME_LANG = { makefile: 'makefile', gnumakefile: 'makefile', dockerfile: 'bash', '.bashrc': 'bash', '.zshrc': 'bash' };

  function readLS(key) {
    try {
      const v = window.localStorage.getItem(key);
      return v == null ? null : JSON.parse(v);
    } catch (e) {
      return null;
    }
  }

  function writeLS(key, value) {
    try {
      if (value == null) window.localStorage.removeItem(key);
      else window.localStorage.setItem(key, JSON.stringify(value));
    } catch (e) {
      return;
    }
  }

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function h(tag, props, ...kids) {
    const n = document.createElement(tag);
    if (props) {
      for (const [k, v] of Object.entries(props)) {
        if (v == null || v === false) continue;
        if (k === 'class') n.className = v;
        else if (k === 'text') n.textContent = v;
        else if (k === 'html') n.innerHTML = v;
        else if (k === 'dataset') {
          for (const [dk, dv] of Object.entries(v)) if (dv != null) n.dataset[dk] = String(dv);
        } else if (k === 'style') Object.assign(n.style, v);
        else if (v === true) n.setAttribute(k, '');
        else n.setAttribute(k, String(v));
      }
    }
    for (const c of kids.flat(Infinity)) {
      if (c == null || c === false) continue;
      n.append(c instanceof Node ? c : String(c));
    }
    return n;
  }

  function icon(name, cls) {
    const s = document.createElementNS(SVG_NS, 'svg');
    s.setAttribute('viewBox', '0 0 16 16');
    s.setAttribute('width', '16');
    s.setAttribute('height', '16');
    s.setAttribute('class', 'octicon' + (cls ? ' ' + cls : ''));
    s.setAttribute('aria-hidden', 'true');
    s.setAttribute('focusable', 'false');
    s.innerHTML = ICONS[name] || '';
    return s;
  }

  function shortSha(s) {
    return typeof s === 'string' ? s.slice(0, 7) : '';
  }

  function plural(n, one, many) {
    return `${n} ${n === 1 ? one : many}`;
  }

  function str(v) {
    return typeof v === 'string' ? v : v == null ? '' : String(v);
  }

  function formatTime(iso) {
    const t = Date.parse(iso);
    return Number.isFinite(t) ? new Date(t).toLocaleString() : '';
  }

  function normPath(p) {
    let s = str(p).trim();
    while (s.startsWith('./')) s = s.slice(2);
    return s;
  }

  function lineNo(v) {
    return Number.isInteger(v) && v > 0 ? v : null;
  }

  function sevKey(fd) {
    if (fd.blocking) return 'blocking';
    return fd.severity === 'blocker' || fd.severity === 'major' ? 'major' : 'minor';
  }

  function sevRank(fd) {
    const r = SEVERITY_RANK[fd.severity];
    return (fd.blocking ? 0 : 10) + (r == null ? 3 : r);
  }

  function sortFindings(list) {
    return list.slice().sort((a, b) => sevRank(a) - sevRank(b) || (lineNo(a.line) || 0) - (lineNo(b.line) || 0));
  }

  function worstKey(list) {
    if (!list.length) return null;
    return sevKey(sortFindings(list)[0]);
  }

  function lineSets(f) {
    const neu = new Set();
    const old = new Set();
    for (const hk of f.hunks) {
      for (const ln of hk.lines || []) {
        if ((ln.type === 'add' || ln.type === 'context') && ln.new != null) neu.add(ln.new);
        if ((ln.type === 'del' || ln.type === 'context') && ln.old != null) old.add(ln.old);
      }
    }
    return { neu, old };
  }

  function placeFindings(findings) {
    const byPath = new Map();
    const byOld = new Map();
    for (const f of S.files) {
      byPath.set(f.path, f);
      if (f.old_path) byOld.set(f.old_path, f);
    }
    for (const fd of findings) {
      const path = normPath(fd.file);
      const f = path ? byPath.get(path) || byOld.get(path) : null;
      if (!f) {
        S.prFindings.push(fd);
        continue;
      }
      f._findings.push(fd);
      const n = lineNo(fd.line);
      if (!f._lines) f._lines = lineSets(f);
      let key = null;
      if (n != null && f.status === 'deleted') key = f._lines.old.has(n) ? 'old:' + n : null;
      else if (n != null) key = f._lines.neu.has(n) ? 'new:' + n : null;
      if (!key) {
        f._fileLevel.push(fd);
        continue;
      }
      if (!f._byLine.has(key)) f._byLine.set(key, []);
      f._byLine.get(key).push(fd);
    }
  }

  function roleOf(fd) {
    return S.roles.get(fd.role) || null;
  }

  function whereText(file, line) {
    const p = normPath(file);
    const n = lineNo(line);
    if (!p) return n ? `line ${n}` : '';
    return n ? `${p}:${n}` : p;
  }

  function findingNode(fd, where) {
    const key = sevKey(fd);
    const role = roleOf(fd);
    const advisory = !!(role && role.advisory);
    const sevText = SEVERITY_TEXT[fd.severity] || 'Minor';
    const problem = str(fd.problem).trim();
    const suggestion = str(fd.suggestion).trim();
    const down = str(fd.downgraded_from).trim();
    return h(
      'details',
      { class: `finding sev-${key}`, open: fd.blocking ? true : null },
      h(
        'summary',
        { class: 'finding-head' },
        h('span', { class: `sev-label sev-${key}`, text: fd.blocking ? `${sevText} · blocking` : sevText }),
        h('span', { class: 'finding-role', text: str(fd.role) }),
        advisory ? h('span', { class: 'Label Label--advisory', text: 'Advisory' }) : null,
        fd.id ? h('span', { class: 'finding-id', text: str(fd.id) }) : null,
        h('span', { class: 'finding-title', text: str(fd.title) || 'Untitled finding' }),
        where ? h('span', { class: 'finding-where', text: where }) : null
      ),
      h(
        'div',
        { class: 'finding-body' },
        down ? h('div', { class: 'finding-note', text: `Downgraded from ${down}` }) : null,
        problem ? h('div', { class: 'finding-section' }, h('div', { class: 'finding-section-title', text: 'Problem' }), h('div', { class: 'finding-text', text: problem })) : null,
        suggestion ? h('div', { class: 'finding-section' }, h('div', { class: 'finding-section-title', text: 'Suggestion' }), h('div', { class: 'finding-text', text: suggestion })) : null,
        !problem && !suggestion && !down ? h('div', { class: 'finding-text muted', text: 'No details.' }) : null
      )
    );
  }

  function hunkHeaderText(hk) {
    const head = typeof hk.header === 'string' ? hk.header : '';
    if (head.startsWith('@@')) return head;
    const base = `@@ -${hk.old_start},${hk.old_lines} +${hk.new_start},${hk.new_lines} @@`;
    return head ? `${base} ${head}` : base;
  }

  function langFor(f) {
    if (!window.hljs) return null;
    if (f._lang !== undefined) return f._lang;
    const cands = [];
    if (f.language) cands.push(String(f.language).toLowerCase());
    const name = String(f.path || '').split('/').pop().toLowerCase();
    if (NAME_LANG[name]) cands.push(NAME_LANG[name]);
    const dot = name.lastIndexOf('.');
    if (dot >= 0) {
      const ext = name.slice(dot + 1);
      if (EXT_LANG[ext]) cands.push(EXT_LANG[ext]);
      cands.push(ext);
    }
    f._lang = cands.find((c) => c && window.hljs.getLanguage(c)) || null;
    return f._lang;
  }

  function splitHtmlLines(html) {
    const out = [];
    const stack = [];
    let cur = '';
    const re = /(<span[^>]*>)|(<\/span>)|(\n)|([^<\n]+)|(<)/g;
    let m;
    while ((m = re.exec(html))) {
      if (m[1]) {
        stack.push(m[1]);
        cur += m[1];
      } else if (m[2]) {
        stack.pop();
        cur += m[2];
      } else if (m[3]) {
        cur += '</span>'.repeat(stack.length);
        out.push(cur);
        cur = stack.join('');
      } else if (m[4]) {
        cur += m[4];
      } else {
        cur += '&lt;';
      }
    }
    cur += '</span>'.repeat(stack.length);
    out.push(cur);
    return out;
  }

  function highlightLines(lines, lang) {
    if (!lines.length) return [];
    const text = lines.join('\n');
    if (lang && window.hljs && text.length <= HL_LIMIT) {
      try {
        const res = window.hljs.highlight(text, { language: lang, ignoreIllegals: true });
        const out = splitHtmlLines(res.value);
        if (out.length === lines.length) return out;
      } catch (e) {
        return lines.map(escapeHtml);
      }
    }
    return lines.map(escapeHtml);
  }

  function ensureHighlight(f) {
    if (f._hl && f._hl.length === f.hunks.length) return;
    const lang = langFor(f);
    f._hl = f.hunks.map((hk) => {
      const lines = hk.lines || [];
      const oldIdx = [];
      const newIdx = [];
      const oldText = [];
      const newText = [];
      lines.forEach((ln, j) => {
        if (ln.type === 'context' || ln.type === 'del') {
          oldIdx.push(j);
          oldText.push(str(ln.text));
        }
        if (ln.type === 'context' || ln.type === 'add') {
          newIdx.push(j);
          newText.push(str(ln.text));
        }
      });
      const o = highlightLines(oldText, lang);
      const n = highlightLines(newText, lang);
      const res = { old: new Array(lines.length), new: new Array(lines.length) };
      oldIdx.forEach((j, k) => {
        res.old[j] = o[k];
      });
      newIdx.forEach((j, k) => {
        res.new[j] = n[k];
      });
      return res;
    });
  }

  function buildItems(f) {
    ensureHighlight(f);
    const items = [];
    f.hunks.forEach((hk, i) => {
      items.push({ kind: 'gap', header: hunkHeaderText(hk) });
      const hl = f._hl[i];
      (hk.lines || []).forEach((ln, j) => {
        items.push({ kind: 'line', type: ln.type, old: ln.old, new: ln.new, text: str(ln.text), oldHtml: hl.old[j], newHtml: hl.new[j] });
      });
    });
    return items;
  }

  function itemFindings(f, item, side) {
    if (side === 'old') return item.type === 'del' && item.old != null ? f._byLine.get('old:' + item.old) || [] : [];
    return item.type !== 'del' && item.new != null ? f._byLine.get('new:' + item.new) || [] : [];
  }

  function viewMode() {
    if (mqMobile.matches) return 'unified';
    if (S.viewPref === 'split' || S.viewPref === 'unified') return S.viewPref;
    return mqWide.matches ? 'split' : 'unified';
  }

  function totals() {
    let add = 0;
    let del = 0;
    for (const f of S.files) {
      add += Number(f.additions) || 0;
      del += Number(f.deletions) || 0;
    }
    return { add, del };
  }

  function resultKey() {
    const r = str(S.data.result).toUpperCase();
    return RESULT_TEXT[r] ? r : 'INCONCLUSIVE';
  }

  function stateBadge() {
    const r = resultKey();
    return h('span', { class: `State State--${VERDICT_CLASS[r]}` }, icon(r === 'PASS' ? 'check' : 'flag'), RESULT_TEXT[r]);
  }

  function safeUrl(u) {
    return /^https?:\/\//i.test(str(u)) ? str(u) : null;
  }

  function renderHeader() {
    const pr = S.pr;
    const url = safeUrl(pr.url);
    const ref = `${str(pr.repo) || 'repository'}${pr.id != null ? ` #${pr.id}` : ''}`;
    const mode = str(pr.mode);
    const reason = REASON_TEXT[str(pr.reason)];
    return h(
      'header',
      { class: 'pr-header container' },
      h('h1', { class: 'pr-title' }, h('span', { class: 'pr-title-text', text: str(pr.title) || 'Pull request' }), ' ', h('span', { class: 'pr-number', text: pr.id != null ? `#${pr.id}` : '' })),
      h(
        'div',
        { class: 'pr-meta' },
        stateBadge(),
        h(
          'div',
          { class: 'pr-branches' },
          h(
            'div',
            { class: 'pr-branch' },
            pr.author ? h('strong', { class: 'pr-author', text: str(pr.author) }) : null,
            h('span', { class: 'branch-name', text: str(pr.base_ref) || 'base' }),
            h('span', { class: 'branch-arrow', text: '←', 'aria-label': 'from' }),
            h('span', { class: 'branch-name', text: str(pr.head_ref) || 'head' }),
            pr.head_sha ? h('span', { class: 'sha', title: str(pr.head_sha), text: shortSha(pr.head_sha) }) : null
          ),
          h(
            'div',
            { class: 'pr-branch pr-source' },
            url
              ? h('a', { class: 'pr-link', href: url, target: '_blank', rel: 'noopener noreferrer' }, icon('link'), ref)
              : h('span', { class: 'pr-link', text: ref }),
            pr.host ? h('span', { class: 'Label', text: str(pr.host) }) : null,
            h('span', { class: 'Label', text: mode === 'local' ? 'Local review' : mode === 'visual' ? 'Visual review' : 'Review' }),
            mode === 'visual' && reason ? h('span', { class: 'muted mode-reason', text: `Diff only: ${reason}.` }) : null
          )
        )
      ),
      h(
        'nav',
        { class: 'tabnav', 'aria-label': 'Review sections' },
        h('span', { class: 'tabnav-tab selected', 'aria-current': 'page' }, icon('file'), 'Files changed', h('span', { class: 'Counter', text: String(S.files.length) }))
      )
    );
  }

  function roleRow(r) {
    const verdict = str(r.verdict).toUpperCase();
    const counts = r.counts && typeof r.counts === 'object' ? r.counts : {};
    const blocking = Number(counts.blocking) || 0;
    const minor = Number(counts.minor) || 0;
    return h(
      'li',
      { class: 'role-row' },
      h(
        'div',
        { class: 'role-head' },
        h('strong', { class: 'role-name', text: str(r.role) }),
        h('span', { class: `Label Label--verdict verdict-${VERDICT_CLASS[verdict] || 'other'}`, text: verdict || 'UNKNOWN' }),
        r.advisory ? h('span', { class: 'Label Label--advisory', text: 'Advisory' }) : null,
        h(
          'span',
          { class: 'role-counts' },
          h('span', { class: blocking ? 'count-blocking' : 'muted', text: `${blocking} blocking` }),
          h('span', { class: 'muted', text: ' · ' }),
          h('span', { class: 'muted', text: `${minor} non-blocking` })
        )
      ),
      r.summary ? h('div', { class: 'role-summary muted', text: str(r.summary) }) : null
    );
  }

  function renderSummary() {
    const roles = Array.isArray(S.data.roles) ? S.data.roles.filter((r) => r && typeof r === 'object') : [];
    const generated = formatTime(S.data.generated_at);
    const parts = [
      h(
        'div',
        { class: 'summary-head' },
        h('h2', { class: 'summary-title', text: 'Review result' }),
        stateBadge(),
        generated ? h('span', { class: 'muted summary-time', text: `Generated ${generated}` }) : null
      ),
      roles.length
        ? h('ul', { class: 'role-list' }, roles.map(roleRow))
        : h('p', { class: 'muted summary-empty', text: 'No reviewer results were recorded.' }),
    ];
    if (S.prFindings.length) {
      parts.push(
        h(
          'div',
          { class: 'summary-block' },
          h('h3', { class: 'summary-subtitle', text: `Findings outside the changed files (${S.prFindings.length})` }),
          h('div', { class: 'finding-list' }, sortFindings(S.prFindings).map((fd) => findingNode(fd, whereText(fd.file, fd.line))))
        )
      );
    }
    if (S.suggestions.length) {
      parts.push(
        h(
          'div',
          { class: 'summary-block' },
          h('h3', { class: 'summary-subtitle', text: `Suggestions (${S.suggestions.length})` }),
          h(
            'ul',
            { class: 'suggestion-list' },
            S.suggestions.map((s) =>
              h(
                'li',
                { class: 'suggestion-item' },
                h('span', { class: 'finding-role', text: str(s.role) }),
                s.id ? h('span', { class: 'finding-id', text: str(s.id) }) : null,
                h('span', { class: 'suggestion-text', text: str(s.text) }),
                whereText(s.file, s.line) ? h('span', { class: 'finding-where', text: whereText(s.file, s.line) }) : null
              )
            )
          )
        )
      );
    }
    return h('section', { class: 'summary container', 'aria-label': 'Review summary' }, h('div', { class: `summary-box result-${VERDICT_CLASS[resultKey()]}` }, parts));
  }

  function renderAll() {
    const app = document.getElementById('app');
    const t = totals();
    S.lastMode = viewMode();
    const mode = S.lastMode;

    el.viewedProgress = h('span', { class: 'viewed-progress' });
    el.viewToggle = h(
      'div',
      { class: 'segmented view-toggle', role: 'group', 'aria-label': 'Diff view' },
      h('button', { type: 'button', class: 'segmented-btn' + (mode === 'split' ? ' selected' : ''), 'aria-pressed': String(mode === 'split'), dataset: { act: 'view', view: 'split' } }, 'Split'),
      h('button', { type: 'button', class: 'segmented-btn' + (mode === 'unified' ? ' selected' : ''), 'aria-pressed': String(mode === 'unified'), dataset: { act: 'view', view: 'unified' } }, 'Unified')
    );

    el.toolbar = h(
      'div',
      { class: 'toolbar' },
      h(
        'div',
        { class: 'toolbar-inner container' },
        h(
          'div',
          { class: 'toolbar-left' },
          h('button', { type: 'button', class: 'btn btn-sm files-btn', title: 'Toggle file tree', 'aria-label': 'Toggle file tree', dataset: { act: 'toggle-tree' } }, icon('sidebar'), h('span', { class: 'files-btn-label', text: 'Files' })),
          h(
            'span',
            { class: 'diff-summary' },
            h('span', { class: 'summary-files', text: plural(S.files.length, 'file', 'files') }),
            h('span', { class: 'text-add', text: `+${t.add}` }),
            h('span', { class: 'text-del', text: `−${t.del}` })
          ),
          el.viewedProgress
        ),
        el.viewToggle
      )
    );

    el.tree = h('nav', { class: 'tree', 'aria-label': 'Changed files' });
    el.sidebar = h(
      'aside',
      { class: 'file-tree', 'aria-label': 'File tree' },
      h('div', { class: 'tree-head' }, h('span', { class: 'tree-title', text: 'Changed files' }), h('button', { type: 'button', class: 'btn-octicon drawer-close', 'aria-label': 'Close file tree', dataset: { act: 'close-drawer' } }, icon('close'))),
      el.tree
    );
    el.backdrop = h('div', { class: 'drawer-backdrop', dataset: { act: 'close-drawer' } });
    el.files = h('main', { class: 'files', 'aria-label': 'Diffs' });
    el.layout = h('div', { class: 'layout container' + (S.treeHidden ? ' tree-hidden' : '') + (S.drawerOpen ? ' drawer-open' : '') }, el.sidebar, el.backdrop, el.files);

    app.replaceChildren(renderHeader(), renderSummary(), el.toolbar, el.layout);

    if (!S.files.length) {
      el.files.append(h('div', { class: 'blankslate' }, h('h2', { text: 'No changes' }), h('p', { text: 'This pull request has no file changes to show.' })));
    }
    for (const f of S.files) {
      f._el = null;
      renderFile(f);
    }
    renderTree();
    renderCounts();
    observeToolbar();
  }

  function renderCounts() {
    if (!el.viewedProgress) return;
    const viewed = S.files.filter((f) => S.viewed.has(f.id)).length;
    el.viewedProgress.replaceChildren(
      h('span', { class: 'progress-ring' + (viewed === S.files.length && viewed ? ' done' : '') }),
      `${viewed} / ${S.files.length} files viewed`
    );
  }

  let toolbarObserver = null;
  function observeToolbar() {
    const apply = () => {
      if (el.toolbar) document.documentElement.style.setProperty('--toolbar-h', `${el.toolbar.offsetHeight}px`);
    };
    apply();
    if (toolbarObserver) toolbarObserver.disconnect();
    if (window.ResizeObserver) {
      toolbarObserver = new ResizeObserver(apply);
      toolbarObserver.observe(el.toolbar);
    }
  }

  function renderTree() {
    if (!el.tree) return;
    const node = { dirs: new Map(), files: [] };
    for (const f of S.files) {
      const parts = String(f.path).split('/');
      let cur = node;
      for (const p of parts.slice(0, -1)) {
        if (!cur.dirs.has(p)) cur.dirs.set(p, { dirs: new Map(), files: [] });
        cur = cur.dirs.get(p);
      }
      cur.files.push(f);
    }
    const root = h('ul', { class: 'tree-list', role: 'tree' });
    if (S.files.length) root.append(...renderTreeNode(node, 'root', 0).childNodes);
    else root.append(h('li', { class: 'tree-empty muted', text: 'No changed files.' }));
    el.tree.replaceChildren(root);
  }

  function renderTreeNode(node, prefix, depth) {
    const ul = h('ul', { class: 'tree-list', role: 'group' });
    const dirs = [...node.dirs.entries()].sort((a, b) => a[0].localeCompare(b[0]));
    for (const [name, child] of dirs) {
      let label = name;
      let cur = child;
      while (cur.files.length === 0 && cur.dirs.size === 1) {
        const [n2, c2] = cur.dirs.entries().next().value;
        label += '/' + n2;
        cur = c2;
      }
      const key = `${prefix}/${label}`;
      const open = !S.treeCollapsed.has(key);
      ul.append(
        h(
          'li',
          { role: 'treeitem', 'aria-expanded': String(open) },
          h('button', { type: 'button', class: 'tree-row', style: { paddingLeft: `${8 + depth * 12}px` }, dataset: { act: 'tree-dir', key } }, icon('chevron', 'tree-chevron'), icon('folder', 'tree-folder'), h('span', { class: 'tree-label', text: label })),
          open ? renderTreeNode(cur, key, depth + 1) : null
        )
      );
    }
    const files = node.files.slice().sort((a, b) => String(a.path).localeCompare(String(b.path)));
    for (const f of files) {
      const name = String(f.path).split('/').pop();
      const viewed = S.viewed.has(f.id);
      const count = f._findings.length;
      const worst = worstKey(f._findings);
      ul.append(
        h(
          'li',
          { role: 'treeitem' },
          h(
            'button',
            {
              type: 'button',
              class: 'tree-row tree-file' + (S.activeFile === f.id ? ' active' : '') + (viewed ? ' viewed' : ''),
              style: { paddingLeft: `${24 + depth * 12}px` },
              title: f.path,
              dataset: { act: 'goto', file: f._idx },
            },
            h('span', { class: 'tree-label', text: name }),
            count ? h('span', { class: `tree-findings sev-${worst}`, title: plural(count, 'finding', 'findings') }, icon('flag'), String(count)) : null,
            viewed ? icon('check', 'tree-viewed') : null,
            icon(ICONS[f.status] ? f.status : 'modified', `tree-status status-${f.status}`)
          )
        )
      );
    }
    return ul;
  }

  function diffstatBlocks(add, del) {
    const total = add + del;
    let g = 0;
    let r = 0;
    if (total > 0) {
      if (total < 5) {
        g = add;
        r = del;
      } else {
        g = Math.round((add / total) * 5);
        r = Math.min(5 - g, Math.round((del / total) * 5));
      }
    }
    const blocks = [];
    for (let i = 0; i < 5; i++) blocks.push(h('span', { class: 'diffstat-block ' + (i < g ? 'added' : i < g + r ? 'deleted' : 'neutral') }));
    return blocks;
  }

  function renderFile(f) {
    const node = buildFile(f);
    if (f._el && f._el.parentNode) f._el.replaceWith(node);
    else el.files.append(node);
    f._el = node;
  }

  function diffShown(f) {
    return f.hunks.length > 0 && !f.omitted && f.status !== 'binary' && (!f.too_large || S.shownLarge.has(f.id));
  }

  function placeholder(text, ...extra) {
    return h('div', { class: 'diff-placeholder' }, h('p', { text }), extra);
  }

  function buildFile(f) {
    const idx = f._idx;
    const viewed = S.viewed.has(f.id);
    const collapsed = S.collapsed.has(f.id);
    const add = Number(f.additions) || 0;
    const del = Number(f.deletions) || 0;
    const pathNode =
      f.status === 'renamed' && f.old_path && f.old_path !== f.path
        ? h('span', { class: 'file-path' }, h('span', { class: 'old-path', text: f.old_path }), h('span', { class: 'rename-arrow', text: ' → ' }), h('span', { text: f.path }))
        : h('span', { class: 'file-path', text: f.path });
    const statusText = STATUS_TEXT[f.status];
    const count = f._findings.length;
    const worst = worstKey(f._findings);

    const header = h(
      'div',
      { class: 'file-header' },
      h('button', { type: 'button', class: 'btn-octicon file-toggle', 'aria-expanded': String(!collapsed), 'aria-label': collapsed ? 'Expand file' : 'Collapse file', title: collapsed ? 'Expand file' : 'Collapse file', dataset: { act: 'toggle-file', file: idx } }, icon('chevron')),
      h(
        'div',
        { class: 'file-info' },
        h('span', { class: 'diffstat', title: `${add} additions & ${del} deletions` }, h('span', { class: 'text-add', text: `+${add}` }), h('span', { class: 'text-del', text: `−${del}` }), h('span', { class: 'diffstat-blocks' }, diffstatBlocks(add, del))),
        pathNode,
        statusText ? h('span', { class: `Label Label--${f.status}`, text: statusText }) : null,
        f.too_large ? h('span', { class: 'Label', text: 'Large' }) : null,
        count ? h('span', { class: `Label Label--findings sev-${worst}`, title: plural(count, 'finding', 'findings') }, icon('flag'), String(count)) : null
      ),
      h(
        'div',
        { class: 'file-actions' },
        h(
          'label',
          { class: 'viewed-toggle' + (viewed ? ' checked' : '') },
          h('input', { type: 'checkbox', checked: viewed, dataset: { bind: 'viewed', file: idx } }),
          h('span', { text: 'Viewed' })
        )
      )
    );

    const root = h('section', { class: 'file' + (collapsed ? ' collapsed' : ''), id: `file-${idx}`, dataset: { fileId: f.id } }, header);
    if (collapsed) return root;

    const body = h('div', { class: 'file-body' });
    const shown = diffShown(f);
    const listed = shown ? f._fileLevel : f._findings;
    if (listed.length) {
      body.append(
        h(
          'div',
          { class: 'file-findings' },
          shown ? h('div', { class: 'file-findings-note muted', text: 'Findings on this file that are not on a changed line' }) : null,
          sortFindings(listed).map((fd) => {
            const n = lineNo(fd.line);
            return findingNode(fd, n ? `Line ${n}` : 'File');
          })
        )
      );
    }

    let content;
    if (f.omitted) {
      content = placeholder('This diff is not included: the page reached its size limit.');
    } else if (f.status === 'binary') {
      content = placeholder('Binary file not shown.');
    } else if (f.too_large && !shown && f.hunks.length) {
      content = placeholder('Large diffs are not rendered by default.', h('button', { type: 'button', class: 'btn btn-sm', dataset: { act: 'toggle-large', file: idx } }, 'Show anyway'));
    } else if (f.too_large && !f.hunks.length) {
      content = placeholder('This diff is too large or could not be fetched, so it is not available here.');
    } else if (!f.hunks.length) {
      const msg =
        f.status === 'renamed'
          ? 'File renamed without changes.'
          : f.status === 'added'
            ? 'Empty file added.'
            : f.status === 'deleted'
              ? 'Empty file deleted.'
              : 'No changes to show.';
      content = placeholder(msg);
    } else {
      const items = buildItems(f);
      const table = viewMode() === 'split' ? buildSplit(f, items) : buildUnified(f, items);
      content = h(
        'div',
        null,
        f.too_large
          ? h('div', { class: 'large-bar' }, h('span', { class: 'muted', text: 'Large diff' }), h('button', { type: 'button', class: 'btn btn-sm', dataset: { act: 'toggle-large', file: idx } }, 'Hide diff'))
          : null,
        h('div', { class: 'diff-scroll' }, table)
      );
    }
    body.append(content);
    root.append(body);
    return root;
  }

  function numWidth(items) {
    let max = 1;
    for (const it of items) {
      if (it.kind !== 'line') continue;
      if (it.old != null && it.old > max) max = it.old;
      if (it.new != null && it.new > max) max = it.new;
    }
    return String(max).length;
  }

  function numCell(n, cls, marks) {
    const mark = marks && marks.length ? ` finding-mark sev-${worstKey(marks)}` : '';
    return h('td', { class: 'blob-num' + (n == null ? ' blob-num-empty' : '') + (cls ? ' ' + cls : '') + mark, dataset: n != null ? { num: n } : null });
  }

  function codeCell(item, html, marker, cls) {
    return h(
      'td',
      { class: 'blob-code ' + cls },
      h('span', { class: 'blob-marker', text: marker }),
      h('span', { class: 'blob-code-inner', html: html != null ? html : escapeHtml(item.text || '') })
    );
  }

  function findingsCell(list, colspan, side) {
    return h(
      'td',
      { class: 'finding-cell' + (list.length ? '' : ' finding-empty'), colspan, dataset: side ? { side } : null },
      list.length ? h('div', { class: 'finding-list' }, sortFindings(list).map((fd) => findingNode(fd, null))) : null
    );
  }

  function colgroup(widths) {
    return h('colgroup', null, widths.map((w) => h('col', w ? { style: { width: w } } : null)));
  }

  function hunkRow(item, numSpan, textSpan) {
    return h('tr', { class: 'hunk-row' }, h('td', { class: 'blob-num blob-num-hunk', colspan: numSpan }), h('td', { class: 'blob-code blob-code-hunk', colspan: textSpan, text: item.header }));
  }

  function buildUnified(f, items) {
    const w = `max(calc(${numWidth(items)}ch + 22px), var(--num-min, 0px))`;
    const tbody = h('tbody');
    for (const it of items) {
      if (it.kind === 'gap') {
        tbody.append(hunkRow(it, 2, 1));
        continue;
      }
      if (it.type === 'meta') {
        tbody.append(h('tr', { class: 'line-row meta' }, h('td', { class: 'blob-num', colspan: 2 }), h('td', { class: 'blob-code blob-code-meta', text: it.text })));
        continue;
      }
      const cls = it.type === 'add' ? 'addition' : it.type === 'del' ? 'deletion' : 'context';
      const marker = it.type === 'add' ? '+' : it.type === 'del' ? '-' : ' ';
      const html = it.type === 'del' ? it.oldHtml : it.newHtml;
      const marks = itemFindings(f, it, 'old').concat(itemFindings(f, it, 'new'));
      tbody.append(
        h(
          'tr',
          { class: `line-row ${cls}${marks.length ? ' has-finding' : ''}` },
          numCell(it.type === 'add' ? null : it.old, null, marks),
          numCell(it.type === 'del' ? null : it.new, null, null),
          codeCell(it, html, marker, cls)
        )
      );
      if (marks.length) tbody.append(h('tr', { class: 'finding-row' }, findingsCell(marks, 3, null)));
    }
    return h('table', { class: 'diff-table diff-unified' }, colgroup([w, w, null]), tbody);
  }

  function splitRows(items) {
    const rows = [];
    let k = 0;
    while (k < items.length) {
      const it = items[k];
      if (it.kind === 'gap') {
        rows.push({ kind: 'gap', it });
        k++;
      } else if (it.type === 'meta') {
        rows.push({ kind: 'meta', it });
        k++;
      } else if (it.type === 'context') {
        rows.push({ kind: 'pair', left: it, right: it });
        k++;
      } else {
        const dels = [];
        const adds = [];
        while (k < items.length && items[k].kind === 'line' && items[k].type === 'del') dels.push(items[k++]);
        while (k < items.length && items[k].kind === 'line' && items[k].type === 'add') adds.push(items[k++]);
        const n = Math.max(dels.length, adds.length);
        for (let j = 0; j < n; j++) rows.push({ kind: 'pair', left: dels[j] || null, right: adds[j] || null });
      }
    }
    return rows;
  }

  function buildSplit(f, items) {
    const w = `max(calc(${numWidth(items)}ch + 22px), var(--num-min, 0px))`;
    const tbody = h('tbody');
    for (const row of splitRows(items)) {
      if (row.kind === 'gap') {
        tbody.append(hunkRow(row.it, 1, 3));
        continue;
      }
      if (row.kind === 'meta') {
        tbody.append(h('tr', { class: 'line-row meta' }, h('td', { class: 'blob-num' }), h('td', { class: 'blob-code blob-code-meta', colspan: 3, text: row.it.text })));
        continue;
      }
      const L = row.left;
      const R = row.right;
      const left = L ? itemFindings(f, L, 'old') : [];
      const right = R ? itemFindings(f, R, 'new') : [];
      const cells = [];
      if (L) {
        const cls = L.type === 'del' ? 'deletion' : 'context';
        cells.push(numCell(L.old, cls, left), codeCell(L, L.oldHtml, L.type === 'del' ? '-' : ' ', cls));
      } else {
        cells.push(h('td', { class: 'blob-num empty-cell' }), h('td', { class: 'blob-code empty-cell' }));
      }
      if (R) {
        const cls = R.type === 'add' ? 'addition' : 'context';
        cells.push(numCell(R.new, cls, right), codeCell(R, R.newHtml, R.type === 'add' ? '+' : ' ', cls));
      } else {
        cells.push(h('td', { class: 'blob-num empty-cell' }), h('td', { class: 'blob-code empty-cell' }));
      }
      tbody.append(h('tr', { class: 'line-row split' + (left.length || right.length ? ' has-finding' : '') }, cells));
      if (left.length || right.length) tbody.append(h('tr', { class: 'finding-row' }, findingsCell(left, 2, 'old'), findingsCell(right, 2, 'new')));
    }
    return h('table', { class: 'diff-table diff-split' }, colgroup([w, null, w, null]), tbody);
  }

  function fileFrom(t) {
    const i = t.dataset.file;
    return i != null ? S.files[Number(i)] : null;
  }

  function toggleViewed(f, on) {
    if (on) {
      S.viewed.add(f.id);
      S.collapsed.add(f.id);
    } else {
      S.viewed.delete(f.id);
      S.collapsed.delete(f.id);
    }
    writeLS(S.viewedKey, S.files.map((x) => x.id).filter((id) => S.viewed.has(id)));
    renderFile(f);
    renderTree();
    renderCounts();
  }

  function setDrawer(open, moveFocus) {
    S.drawerOpen = open;
    el.layout.classList.toggle('drawer-open', open);
    if (!moveFocus) return;
    const target = open ? el.sidebar.querySelector('.drawer-close') : document.querySelector('.files-btn');
    if (target) target.focus();
  }

  function onClick(e) {
    const t = e.target.closest('[data-act]');
    if (!t || t.disabled) return;
    const f = fileFrom(t);
    switch (t.dataset.act) {
      case 'toggle-file':
        if (!f) return;
        if (S.collapsed.has(f.id)) S.collapsed.delete(f.id);
        else S.collapsed.add(f.id);
        renderFile(f);
        break;
      case 'toggle-large':
        if (!f) return;
        if (S.shownLarge.has(f.id)) S.shownLarge.delete(f.id);
        else S.shownLarge.add(f.id);
        renderFile(f);
        break;
      case 'view':
        S.viewPref = t.dataset.view;
        writeLS(LS_VIEW, S.viewPref);
        renderAll();
        break;
      case 'toggle-tree':
        if (mqMobile.matches) {
          setDrawer(!S.drawerOpen, true);
          break;
        }
        S.treeHidden = !S.treeHidden;
        el.layout.classList.toggle('tree-hidden', S.treeHidden);
        break;
      case 'close-drawer':
        setDrawer(false, true);
        break;
      case 'tree-dir': {
        const key = t.dataset.key;
        if (S.treeCollapsed.has(key)) S.treeCollapsed.delete(key);
        else S.treeCollapsed.add(key);
        renderTree();
        break;
      }
      case 'goto':
        if (!f) return;
        S.activeFile = f.id;
        if (S.collapsed.has(f.id) && !S.viewed.has(f.id)) {
          S.collapsed.delete(f.id);
          renderFile(f);
        }
        setDrawer(false, false);
        renderTree();
        f._el.scrollIntoView({ block: 'start' });
        break;
      default:
        break;
    }
  }

  function onChange(e) {
    const t = e.target;
    if (t.dataset && t.dataset.bind === 'viewed') {
      const f = fileFrom(t);
      if (f) toggleViewed(f, t.checked);
    }
  }

  function onKeyDown(e) {
    if (e.key === 'Escape' && S.drawerOpen) setDrawer(false, true);
  }

  function onModeChange() {
    if (!S.data) return;
    if (!mqMobile.matches && S.drawerOpen) {
      S.drawerOpen = false;
      el.layout.classList.remove('drawer-open');
    }
    if (viewMode() !== S.lastMode) renderAll();
    else observeToolbar();
  }

  function init(data) {
    const app = document.getElementById('app');
    if (!data || typeof data !== 'object') {
      app.replaceChildren(h('div', { class: 'container' }, h('div', { class: 'blankslate' }, h('h2', { text: 'No review data' }), h('p', { text: 'This page was not generated by agent-pr-review render.' }))));
      return;
    }
    S.data = data;
    S.pr = data.pr && typeof data.pr === 'object' ? data.pr : {};
    S.files = Array.isArray(data.files) ? data.files.filter((f) => f && typeof f === 'object') : [];
    S.files.forEach((f, i) => {
      f._idx = i;
      f.hunks = Array.isArray(f.hunks) ? f.hunks : [];
      f._hl = null;
      f._lines = null;
      f._findings = [];
      f._fileLevel = [];
      f._byLine = new Map();
    });
    for (const r of Array.isArray(data.roles) ? data.roles : []) if (r && typeof r === 'object') S.roles.set(r.role, r);
    placeFindings(Array.isArray(data.findings) ? data.findings.filter((x) => x && typeof x === 'object') : []);
    S.suggestions = Array.isArray(data.suggestions) ? data.suggestions.filter((x) => x && typeof x === 'object') : [];
    S.viewedKey = `apr:${str(S.pr.host)}:${str(S.pr.repo)}:${str(S.pr.id)}:${str(S.pr.head_sha)}`;
    const saved = readLS(S.viewedKey);
    const ids = new Set(S.files.map((f) => f.id));
    S.viewed = new Set(Array.isArray(saved) ? saved.filter((x) => typeof x === 'string' && ids.has(x)) : []);
    S.collapsed = new Set(S.viewed);
    document.title = `${str(S.pr.title) || 'Pull request'} · ${str(S.pr.repo)}${S.pr.id != null ? ' #' + S.pr.id : ''} · Review`;
    renderAll();
  }

  document.addEventListener('click', onClick);
  document.addEventListener('change', onChange);
  document.addEventListener('keydown', onKeyDown);
  const listen = (mq) => (mq.addEventListener ? mq.addEventListener('change', onModeChange) : mq.addListener(onModeChange));
  listen(mqMobile);
  listen(mqWide);

  init(typeof DATA === 'undefined' ? null : DATA);
})();
