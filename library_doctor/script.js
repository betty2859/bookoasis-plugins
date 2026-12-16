(function () {
  const $ = (s) => container.querySelector(s);
  const type = (window.BookOasisPlugin && window.BookOasisPlugin.getSession && window.BookOasisPlugin.getSession().libraryType) || 'general';
  let report = null;
  const esc = (v) => String(v == null ? '' : v);
  const num = (v) => (v || 0).toLocaleString();
  function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function icon(cls) { const i = el('i', cls); i.setAttribute('aria-hidden', 'true'); return i; }
  // 상세 이동은 반드시 코어 openBookDetail을 거친다. 해시 링크를 직접
  // 쓰면 히스토리에 복귀 지점(returnState)이 없어, 상세에서 뒤로가기 시 닥터 화면이
  // 아닌 홈/도서 목록 그리드로 떨어져 '도서 목록을 불러오는 중...'에 걸린다.
  function bindDetail(row, series, lib, book, title) {
    row.href = '#';
    row.addEventListener('click', (e) => {
      e.preventDefault();
      if (typeof window.openBookDetail === 'function') {
        window.openBookDetail(e, series || title || '', lib, book, title || '');
      }
    });
  }
  function bar(pct, color) {
    const b = el('div', 'ld-bar'); const fill = el('i');
    fill.style.width = Math.max(0, Math.min(100, pct || 0)) + '%'; fill.style.background = color;
    b.appendChild(fill); return b;
  }
  function scoreColor(s) { return s >= 90 ? '#14b8a6' : s >= 70 ? '#22c55e' : s >= 50 ? '#f59e0b' : '#f43f5e'; }
  function kpi(iconCls, color, title, valueHtml, sub, barPct) {
    const c = el('div', 'ld-kpi');
    const head = el('div', 'ld-kpi-head');
    const ic = el('span', 'ld-kpi-icon'); ic.style.background = color; ic.appendChild(icon(iconCls));
    head.append(ic, el('span', null, title));
    const v = el('div', 'ld-kpi-value'); v.innerHTML = valueHtml; // 숫자만 들어감
    c.append(head, v, el('div', 'ld-kpi-sub', sub), bar(barPct, color));
    return c;
  }
  function render() {
    if (!report) return;
    const o = report.overall || {};
    const m = o.missing || {};
    const dups = report.duplicates || [];
    const queue = report.enrich_queue || [];
    $('#ld-subtitle').textContent = '최근 검사: ' + (report.generated_at || '-') + ' · 총 ' + num(o.total) + '권 · 라이브러리 ' + (o.libraries || 0) + '개 분석 완료';
    $('#ld-at').textContent = '6시간 캐시';
    $('#ld-nav-dups').textContent = dups.length;
    $('#ld-nav-queue').textContent = queue.length;
    $('#ld-dups-count').textContent = dups.length + '건 감지';
    $('#ld-queue-count').textContent = queue.length + '건 대기';

    const sum = $('#ld-summary'); sum.textContent = '';
    sum.appendChild(kpi('fa-solid fa-stethoscope', 'linear-gradient(145deg,#2dd4bf,#0d9488)', '보관함 품질 점수',
      esc(o.score != null ? o.score : '-') + ' <small>/ 100</small>',
      '라이브러리 ' + (o.libraries || 0) + '개 · 중복 후보 ' + dups.length + '건', o.score));
    const cover = m.cover || { pct: 0, count: 0 };
    sum.appendChild(kpi('fa-solid fa-image', 'linear-gradient(145deg,#fbbf24,#f59e0b)', '표지 누락률',
      esc(cover.pct) + '<small>%</small>', num(cover.count) + '권 누락', cover.pct));
    const author = m.author || { pct: 0, count: 0 };
    const isbn = m.isbn || { pct: 0, count: 0 };
    sum.appendChild(kpi('fa-solid fa-user', 'linear-gradient(145deg,#60a5fa,#3b82f6)', '작가 / ISBN 누락률',
      esc(author.pct) + '<small>%</small>',
      '작가 ' + num(author.count) + '권 · ISBN ' + isbn.pct + '% (' + num(isbn.count) + '권)', author.pct));
    const summary = m.summary || { pct: 0, count: 0 };
    const genre = m.genre || { pct: 0, count: 0 };
    sum.appendChild(kpi('fa-solid fa-layer-group', 'linear-gradient(145deg,#a78bfa,#8b5cf6)', '소개글 / 장르 누락률',
      esc(summary.pct) + '<small>%</small>',
      '소개글 ' + num(summary.count) + '권 · 장르 ' + genre.pct + '% (' + num(genre.count) + '권)', summary.pct));

    const miss = $('#ld-missing'); miss.textContent = '';
    Object.values(m).forEach((x) => {
      const chip = el('span', 'ld-chip');
      chip.append(el('span', null, x.label + ' 누락'), el('b', null, x.pct + '% · ' + num(x.count) + '권'));
      miss.appendChild(chip);
    });

    const dupBox = $('#ld-dups'); dupBox.textContent = '';
    dups.slice(0, 100).forEach((d) => {
      const row = el('a', 'ld-item'); bindDetail(row, d.series_name, d.library_id, d.book_id, d.title);
      const ic = el('span', 'ld-item-icon'); ic.appendChild(icon('fa-solid fa-book'));
      const mid = el('div');
      mid.append(el('div', 'ld-item-name', d.title || '(제목 없음)'),
        el('div', 'ld-item-sub', [d.count + '건 중복', d.author, d.kind, '라이브러리 ' + d.libraries + '곳'].filter(Boolean).join(' · ')));
      const pill = el('span', 'ld-pill ' + (d.confidence === '높음' ? 'ld-pill-high' : 'ld-pill-mid'),
        d.confidence === '높음' ? '정확 일치' : '유사 후보');
      row.append(ic, mid, pill); dupBox.appendChild(row);
    });
    if (!dupBox.children.length) dupBox.append(el('div', 'ld-empty', '중복 후보가 없어요. 깨끗합니다 🎉'));

    const qBox = $('#ld-queue'); qBox.textContent = '';
    queue.slice(0, 100).forEach((b) => {
      const row = el('a', 'ld-item'); bindDetail(row, b.series_name, b.library_id, b.book_id, b.title);
      const ic = el('span', 'ld-item-icon'); ic.appendChild(icon('fa-solid fa-wand-magic-sparkles'));
      const mid = el('div');
      mid.append(el('div', 'ld-item-name', b.title || '(제목 없음)'),
        el('div', 'ld-item-sub', [b.lib_name, b.author, b.series_name].filter(Boolean).join(' · ')));
      row.append(ic, mid, el('span', 'ld-pill ld-pill-lack', (b.lacks || []).join(' · ') + ' 보강'));
      qBox.appendChild(row);
    });
    if (!qBox.children.length) qBox.append(el('div', 'ld-empty', '보강할 최근 항목이 없어요.'));

    const q = ($('#ld-q').value || '').trim().toLowerCase();
    const libs = $('#ld-libs'); libs.textContent = '';
    (report.libraries || []).filter((l) => !q || (l.lib_name || '').toLowerCase().includes(q)).forEach((l) => {
      const card = el('div', 'ld-lib');
      const top = el('div', 'ld-lib-top');
      const left = el('div');
      left.append(el('div', 'ld-lib-name', l.lib_name), el('div', 'ld-lib-total', num(l.total) + '권'));
      const badge = el('span', 'ld-score-badge', l.score + '점'); badge.style.background = scoreColor(l.score);
      top.append(left, badge);
      card.append(top, bar(l.score, scoreColor(l.score)));
      const missRow = el('div', 'ld-lib-miss');
      const worst = Object.values(l.missing || {}).filter((x) => x.pct > 0).sort((a, b) => b.pct - a.pct).slice(0, 4);
      if (!worst.length) missRow.append(el('span', 'ok', '누락 없음'));
      worst.forEach((x) => missRow.append(el('span', null, x.label + ' ' + x.pct + '%')));
      card.appendChild(missRow);
      libs.appendChild(card);
    });
    if (!libs.children.length) libs.append(el('div', 'ld-empty', '표시할 라이브러리가 없어요.'));
  }
  function load(refresh) {
    const btn = $('#ld-refresh'); btn.disabled = true;
    $('#ld-subtitle').textContent = refresh ? '다시 진단 중... (수십 초 걸릴 수 있어요)' : '불러오는 중...';
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 90000);
    fetch('/api/media/dashboard/widgets/' + pluginId + '/data?type=' + type + '&limit=' + (refresh ? 100001 : 100000), { signal: ctrl.signal })
      .then((r) => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then((d) => {
        if (!d || !d.success || !d.report) throw new Error((d && d.error) || 'empty report');
        report = d.report; render();
      })
      .catch(() => { $('#ld-subtitle').textContent = '불러오지 못했어요. 위의 검사 실행 버튼으로 다시 시도해 주세요.'; })
      .finally(() => clearTimeout(timer))
      .finally(() => { btn.disabled = false; });
  }
  // 내부 메뉴 클릭 시 해시 라우팅과 충돌하지 않게 부드럽게 스크롤
  container.querySelectorAll('.ld-nav-item').forEach((a) => {
    a.addEventListener('click', (e) => {
      e.preventDefault();
      container.querySelectorAll('.ld-nav-item').forEach((x) => x.classList.remove('is-active'));
      a.classList.add('is-active');
      const target = container.querySelector(a.getAttribute('href'));
      if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
  });
  $('#ld-q').addEventListener('input', render);
  $('#ld-refresh').addEventListener('click', () => load(true));
  $('#ld-csv').addEventListener('click', () => {
    if (!report) return;
    const lines = [['library', 'total', 'score', 'missing']];
    (report.libraries || []).forEach((l) => lines.push([l.lib_name, l.total, l.score,
      Object.values(l.missing || {}).map((x) => x.label + ':' + x.pct + '%').join(' ')]));
    lines.push([], ['duplicate_title', 'author', 'count', 'libraries', 'kind']);
    (report.duplicates || []).forEach((d) => lines.push([d.title, d.author, d.count, d.libraries, d.kind]));
    const csv = lines.map((r) => r.map((v) => '"' + esc(v).replace(/"/g, '""') + '"').join(',')).join('\n');
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob(['\ufeff' + csv], { type: 'text/csv' }));
    a.download = 'library-doctor.csv'; a.click(); URL.revokeObjectURL(a.href);
  });
  load(false);
})();
