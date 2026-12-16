(function () {
  const $ = (s) => container.querySelector(s);
  const type = (window.BookOasisPlugin && window.BookOasisPlugin.getSession && window.BookOasisPlugin.getSession().libraryType) || 'general';
  let report = null;
  let filter = 'all';
  const num = (v) => (v || 0).toLocaleString();
  function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function icon(cls) { const i = el('i', cls); i.setAttribute('aria-hidden', 'true'); return i; }
  // 상세 이동은 코어 openBookDetail을 거친다 (해시 링크 직접 사용 시 뒤로가기가 홈으로 떨어짐).
  function bindDetail(row, s) {
    if (row.tagName === 'A') row.href = '#';
    row.addEventListener('click', (e) => {
      e.preventDefault();
      if (typeof window.openBookDetail === 'function') {
        window.openBookDetail(e, s.series_name || '', s.library_id, s.book_id, s.series_name || '');
      }
    });
  }
  function relTime(iso) {
    if (!iso) return '';
    const t = new Date(String(iso).replace(' ', 'T'));
    if (isNaN(t)) return String(iso).slice(0, 10);
    const mins = Math.max(0, Math.floor((Date.now() - t.getTime()) / 60000));
    if (mins < 60) return mins <= 1 ? '방금' : mins + '분 전';
    if (mins < 1440) return Math.floor(mins / 60) + '시간 전';
    const days = Math.floor(mins / 1440);
    if (days < 30) return days + '일 전';
    if (days < 365) return Math.floor(days / 30) + '개월 전';
    return Math.floor(days / 365) + '년 전';
  }
  function statusPill(s) {
    const map = { '0': ['연재', 'st-pill-ongoing'], '1': ['휴재', 'st-pill-hiatus'], '2': ['완결', 'st-pill-done'] };
    const m = map[s.status_code];
    return m ? el('span', 'st-pill ' + m[1], m[0]) : el('span', 'st-pill st-pill-unknown', '상태 미상');
  }
  function extPill(s) {
    const e = s.ext || {};
    if (e.state === 'verified' && e.ext_status) {
      if (e.agree === false) return el('span', 'st-pill st-pill-mismatch', '⚠ 메타 ' + (s.status || '미상') + ' ≠ ' + e.source + ' ' + e.ext_status);
      return el('span', 'st-pill st-pill-ext', '✓ ' + e.source + ' ' + e.ext_status);
    }
    if (e.state === 'ambiguous') return el('span', 'st-pill st-pill-hiatus', '외부 확인 필요');
    return null;
  }
  function extLine(s) {
    const e = s.ext || {};
    if (!e.state || e.state === 'skipped') return null;
    let text;
    if (e.state === 'verified') {
      text = '외부검증 ' + e.source + ' · ' + (e.method === 'id' ? 'ID 일치'
        : e.method === 'manual' ? '수동 확정 ' + e.confidence + '%'
        : '제목 일치 ' + e.confidence + '%') +
        (e.ext_author ? ' · 외부 작가 ' + e.ext_author : '') +
        (e.manual && e.search_title ? ' · 수동 검색: ' + e.search_title +
          (e.search_author ? ' / ' + e.search_author : '') : '') +
        (e.ext_count ? ' · 외부 ' + num(e.ext_count) + '화/권' : '') +
        (e.ext_updated ? ' · 외부 최신 ' + e.ext_updated : '') +
        (e.note ? ' · ' + e.note : '');
    } else {
      text = '외부검증 ' + (e.note || '미확인') +
        (e.ext_title ? ' · 외부 제목 ' + e.ext_title : '') +
        (e.ext_author ? ' · 외부 작가 ' + e.ext_author : '');
    }
    return el('div', 'st-card-ext' + (e.agree === false ? ' is-mismatch' : ''), text);
  }

  const FIX_MIN = 95;
  function isFixable(s) {
    const e = s.ext || {};
    return e.state === 'verified' && e.agree === false && (e.confidence || 0) >= FIX_MIN && !!e.ext_status_code;
  }
  function callAction(actionId, context) {
    return fetch('/api/media/context-menu/book/plugins/action', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ plugin_id: pluginId, action_id: actionId, type, context: context || {} }),
    }).then((r) => r.json().then((d) => { if (!r.ok || !d.success) throw new Error(d.error || ('HTTP ' + r.status)); return d; }));
  }
  let modalConfirm = null;
  function closeModal() { $('#st-modal').style.display = 'none'; modalConfirm = null; }
  function openModal(title, buildBody, confirmText, onConfirm) {
    $('#st-modal-title').textContent = title;
    const body = $('#st-modal-body'); body.textContent = ''; buildBody(body);
    const btn = $('#st-modal-confirm');
    btn.textContent = confirmText; btn.disabled = false;
    modalConfirm = onConfirm;
    $('#st-modal').style.display = '';
  }
  function previewLine(body, label, value) {
    const row = el('div', 'st-preview-row');
    row.append(el('span', 'st-preview-label', label), el('span', null, value));
    body.appendChild(row);
  }
  function showFixPreview(s) {
    callAction('preview_meta_fix', { series_name: s.series_name, library_id: s.library_id })
      .then((d) => {
        const pv = d.preview;
        openModal('메타 수정 미리보기', (body) => {
          body.appendChild(el('div', 'st-preview-name', pv.series_name));
          previewLine(body, '보관함', pv.lib_name + (pv.author ? ' · ' + pv.author : ''));
          const change = el('div', 'st-preview-change');
          change.append(el('span', 'st-pill st-pill-mismatch', '현재 메타 ' + pv.before),
            el('span', null, '→'),
            el('span', 'st-pill st-pill-ext', pv.source + ' ' + pv.after));
          body.appendChild(change);
          previewLine(body, '근거', pv.source + ' · ' + (pv.method === 'id' ? 'ID 일치'
            : pv.method === 'manual' ? '관리자 수동 확정' : '제목·작가 일치') + ' · 신뢰도 ' + pv.confidence + '%' +
            (pv.manual && pv.search_title ? ' · 수동 검색: ' + pv.search_title +
              (pv.search_author ? ' / ' + pv.search_author : '') : '') +
            (pv.ext_title && pv.ext_title !== pv.series_name ? ' · 외부 제목: ' + pv.ext_title : '') +
            (pv.ext_author ? ' · 외부 작가: ' + pv.ext_author : ''));
          previewLine(body, '적용 범위', '이 시리즈 ' + num(pv.affected_books) + '권 전체의 연재 상태를 ' + pv.after + '(으)로 바꿉니다.');
          body.appendChild(el('p', 'st-note', '수정 후에는 메타가 잠겨(metadata_locked) 다음 스캔이 상태를 덮어쓰지 않습니다.'));
        }, '확인하고 수정', () => {
          const btn = $('#st-modal-confirm'); btn.disabled = true; btn.textContent = '수정 중...';
          callAction('apply_meta_fix', {
            series_name: pv.series_name, library_id: pv.library_id, confirm: true,
            expected_before: pv.before_code, expected_after: pv.after_code,
          }).then((r) => { closeModal(); alert(r.message || '수정했습니다.'); load(true); })
            .catch((e) => { btn.disabled = false; btn.textContent = '확인하고 수정'; alert('수정 실패: ' + e.message); });
        });
      })
      .catch((e) => alert('미리보기 실패: ' + e.message));
  }
  function showBulkFix(rows) {
    const targets = rows.filter(isFixable);
    if (!targets.length) return;
    openModal('고신뢰도 메타 일괄 수정 미리보기', (body) => {
      body.appendChild(el('p', 'st-note', '신뢰도 ' + FIX_MIN + '% 이상 불일치 ' + targets.length + '개만 수정합니다. 각 항목은 서버에서 다시 검증합니다.'));
      const list = el('div', 'st-preview-list');
      targets.forEach((s) => {
        const e = s.ext || {};
        list.appendChild(el('div', 'st-preview-item',
          s.series_name + ' — ' + (s.status || '미상') + ' → ' + e.ext_status +
          ' (' + e.source + ' ' + e.confidence + '%, ' + num(s.book_count) + '권)'));
      });
      body.appendChild(list);
      const status = el('p', 'st-note'); status.id = 'st-bulk-status'; body.appendChild(status);
    }, targets.length + '개 확인하고 수정', async () => {
      const btn = $('#st-modal-confirm'); btn.disabled = true;
      const status = $('#st-bulk-status');
      let ok = 0; const failed = [];
      for (let i = 0; i < targets.length; i++) {
        const s = targets[i];
        if (status) status.textContent = '수정 중 ' + (i + 1) + '/' + targets.length + ': ' + s.series_name;
        try {
          await callAction('apply_meta_fix', {
            series_name: s.series_name, library_id: s.library_id, confirm: true,
            expected_before: s.status_code, expected_after: s.ext.ext_status_code,
          });
          ok++;
        } catch (e) { failed.push(s.series_name + ': ' + e.message); }
      }
      closeModal();
      alert('메타 수정 완료: ' + ok + '개' + (failed.length ? '\n실패 ' + failed.length + '개\n' + failed.join('\n') : ''));
      load(true);
    });
  }
  function cleanSearchTitle(s) {
    const e = s.ext || {};
    const manual = s.manual_search || {};
    return manual.search_title || e.search_title || e.ext_title ||
      String(s.series_name || '').replace(/\s*\(\d{6,}\)\s*$/, '').replace(/_/g, ' ').trim();
  }
  function manualField(body, label, input, hint) {
    const wrap = el('label', 'st-manual-field');
    wrap.append(el('span', 'st-manual-label', label), input);
    if (hint) wrap.appendChild(el('span', 'st-manual-hint', hint));
    body.appendChild(wrap);
    return input;
  }
  function showManualVerify(s) {
    const manual = s.manual_search || {};
    const e = s.ext || {};
    let refs = null;
    let finished = false;
    openModal('제목·작가 수정 검증', (body) => {
      body.appendChild(el('div', 'st-preview-name', s.series_name || '(제목 없음)'));
      previewLine(body, '현재 메타', (s.status || '상태 미상') + ' · ' + (s.author || '작가 없음') + ' · ' + (s.lib_name || ''));
      if (e.state) {
        previewLine(body, '현재 검증', e.state === 'verified'
          ? e.source + ' ' + e.ext_status + ' · 신뢰도 ' + (e.confidence || 0) + '%' +
            (e.ext_author ? ' · 외부 작가 ' + e.ext_author : '')
          : (e.note || e.state) + (e.ext_author ? ' · 외부 작가 ' + e.ext_author : ''));
      }
      body.appendChild(el('p', 'st-note',
        '여기서 고치는 제목·작가는 외부 검색용 별칭입니다. 실제 시리즈명과 작가 메타는 바뀌지 않습니다. 검증에 성공한 경우에만 저장됩니다.'));

      const title = el('input', 'st-manual-input'); title.type = 'text'; title.maxLength = 200;
      title.value = cleanSearchTitle(s); title.placeholder = '외부 사이트의 정확한 제목';
      const author = el('input', 'st-manual-input'); author.type = 'text'; author.maxLength = 200;
      author.value = manual.search_author || e.search_author || s.author || '';
      author.placeholder = '외부 사이트의 작가 (모르면 비워 두기)';
      const platform = el('select', 'st-manual-input');
      [['auto', '자동 (보관함 기준)'], ['kakao', '카카오페이지'], ['ridi', '리디'], ['naver', '네이버웹툰'],
       ['naver_series', '네이버시리즈'], ['onestory', '원스토리'], ['lezhin', '레진코믹스'],
       ['bomtoon', '봄툰'], ['mrblue', '미스터블루'], ['manaboo', '마나부 (전체이용가만)'],
       ['bookcube', '북큐브'], ['toptoon', '탑툰'], ['toomics', '투믹스'],
       ['kyobo', '교보문고 (완결만 확정)']]
        .forEach(([value, label]) => {
          const option = el('option', null, label); option.value = value; platform.appendChild(option);
        });
      platform.value = manual.platform || e.search_platform || 'auto';
      const extId = el('input', 'st-manual-input'); extId.type = 'text';
      extId.maxLength = 300; extId.value = manual.ext_id || e.search_ext_id || '';
      extId.placeholder = '선택 입력 · 작품 URL 붙여넣기 또는 외부 ID';
      manualField(body, '검색 제목', title);
      manualField(body, '검색 작가', author, '제목과 작가가 모두 정확히 일치하면 신뢰도 95%가 됩니다.');
      manualField(body, '플랫폼', platform);
      manualField(body, '외부 ID / 작품 URL', extId,
        '전 플랫폼 지원. 작품 상세 URL을 통째로 붙여넣으면 플랫폼과 ID를 자동으로 뽑습니다. ' +
        '예: page.kakao.com/content/숫자, series.naver.com/...productNo=숫자, ridibooks.com/books/숫자. ' +
        'ID로 조회하면 메타 작가가 틀려 있어도 그 작품으로 확정(신뢰도 100%)됩니다.');

      const confirmWrap = el('label', 'st-manual-check');
      const confirmSame = el('input'); confirmSame.type = 'checkbox';
      confirmSame.checked = !!(manual.confirm_same);
      confirmWrap.append(confirmSame, el('span', null,
        '외부 작품이 이 시리즈와 같은 작품임을 확인했습니다. (작가가 달라도 제목이 정확히 일치하면 수동 확정 95%)'));
      body.appendChild(confirmWrap);

      const result = el('div', 'st-manual-result');
      result.style.display = 'none';
      body.appendChild(result);
      if (s.manual_search) {
        const reset = el('button', 'st-manual-reset', '저장된 수동 검색어 삭제');
        reset.type = 'button';
        reset.addEventListener('click', () => {
          reset.disabled = true; reset.textContent = '삭제 중...';
          callAction('manual_reset', { series_name: s.series_name, library_id: s.library_id })
            .then((r) => { closeModal(); alert(r.message || '삭제했습니다.'); load(true); })
            .catch((err) => { reset.disabled = false; reset.textContent = '저장된 수동 검색어 삭제'; alert('삭제 실패: ' + err.message); });
        });
        body.appendChild(reset);
      }
      refs = { title, author, platform, extId, confirmSame, result };
      setTimeout(() => { title.focus(); title.select(); }, 0);
    }, '다시 검증', () => {
      if (finished) { closeModal(); load(true); return; }
      if (!refs) return;
      const btn = $('#st-modal-confirm');
      btn.disabled = true; btn.textContent = '검증 중...';
      refs.result.style.display = 'none'; refs.result.textContent = '';
      callAction('manual_reverify', {
        series_name: s.series_name,
        library_id: s.library_id,
        search_title: refs.title.value.trim(),
        search_author: refs.author.value.trim(),
        platform: refs.platform.value,
        ext_id: refs.extId.value.trim(),
        confirm_same: refs.confirmSame.checked,
      }).then((r) => {
        const ext = r.ext || {};
        refs.result.className = 'st-manual-result ' + (r.saved ? 'is-ok' : 'is-warn');
        refs.result.style.display = '';
        if (ext.state === 'verified') {
          refs.result.textContent = '검증 결과: ' + ext.source + ' · ' + (ext.ext_title || refs.title.value.trim()) +
            (ext.ext_author ? ' · 외부 작가 ' + ext.ext_author : '') +
            ' · ' + ext.ext_status + ' · 신뢰도 ' + (ext.confidence || 0) + '%' +
            (ext.agree === false ? ' · 현재 메타와 불일치' : ext.agree === true ? ' · 현재 메타와 일치' : '') +
            (r.fixable ? ' · 이제 메타 수정 가능' : '') + '\n' + (r.message || '');
        } else {
          refs.result.textContent = '검증 결과: ' + (ext.note || '외부 상태를 확정하지 못했습니다.') +
            '\n' + (r.message || '');
        }
        if (r.saved) {
          finished = true;
          btn.disabled = false; btn.textContent = '닫고 새로고침';
        } else {
          btn.disabled = false; btn.textContent = '고쳐서 다시 검증';
        }
      }).catch((err) => {
        refs.result.className = 'st-manual-result is-warn';
        refs.result.style.display = '';
        refs.result.textContent = '검증 실패: ' + err.message;
        btn.disabled = false; btn.textContent = '다시 검증';
      });
    });
  }
  function bar(pct, color) {
    const b = el('div', 'st-bar'); const fill = el('i');
    fill.style.width = Math.max(0, Math.min(100, pct || 0)) + '%'; fill.style.background = color;
    b.appendChild(fill); return b;
  }
  function kpi(iconCls, color, title, value, sub, barPct) {
    const c = el('div', 'st-kpi');
    const head = el('div', 'st-kpi-head');
    const ic = el('span', 'st-kpi-icon'); ic.style.background = color; ic.appendChild(icon(iconCls));
    head.append(ic, el('span', null, title));
    const v = el('div', 'st-kpi-value'); v.textContent = value;
    c.append(head, v, el('div', 'st-kpi-sub', sub), bar(barPct, color));
    return c;
  }
  function seriesCard(s) {
    const row = el('div', 'st-card'); row.style.cursor = 'pointer'; bindDetail(row, s);
    const top = el('div', 'st-card-top');
    const ic = el('span', 'st-card-icon'); ic.appendChild(icon('fa-solid fa-book'));
    const pills = el('div', 'st-pills');
    pills.appendChild(statusPill(s));
    const ep = extPill(s); if (ep) pills.appendChild(ep);
    if (s.new7 > 0) pills.appendChild(el('span', 'st-pill st-pill-new', '새 권 +' + s.new7));
    if (s.reading) pills.appendChild(el('span', 'st-pill st-pill-reading', '읽는 중'));
    if (s.favorite) pills.appendChild(el('span', 'st-pill st-pill-fav', '찜'));
    top.append(ic, pills);
    const metaParts = [num(s.book_count) + '권 보유', relTime(s.latest_added) + ' 업데이트'];
    if (s.reading && s.completed != null) {
      const left = Math.max(0, (s.book_count || 0) - (s.completed || 0));
      metaParts.push('완독 ' + num(s.completed) + '/' + num(s.book_count) + '권' + (left > 0 ? ' · ' + left + '권 남음' : ' · 다 읽음'));
      if (s.last_read_at) metaParts.push(relTime(s.last_read_at) + ' 읽음');
    }
    if (s.favorite && s.fav_at) metaParts.push(relTime(s.fav_at) + ' 찜');
    row.append(top,
      el('div', 'st-card-name', s.series_name || '(제목 없음)'),
      el('div', 'st-card-sub', [s.author, s.lib_name].filter(Boolean).join(' · ')),
      el('div', 'st-card-meta', metaParts.filter(Boolean).join(' · ')));
    const line = extLine(s); if (line) row.appendChild(line);
    const e = s.ext || {};
    const needsManual = (e.agree === false && !isFixable(s)) ||
      ['ambiguous', 'not_found', 'error'].includes(e.state);
    if (e.agree === false || needsManual || s.manual_search) {
      const actions = el('div', 'st-card-actions');
      if (e.agree === false) {
        const btn = el('button', 'st-fix-btn' + (isFixable(s) ? '' : ' is-disabled'),
          isFixable(s) ? '메타 수정' : '신뢰도 ' + (e.confidence || 0) + '% · 수정 불가');
        btn.type = 'button';
        btn.title = isFixable(s) ? '미리보기 후 외부 상태로 수정'
          : 'ID 일치 100% 또는 제목·작가 일치 95% 이상만 수정할 수 있어요';
        if (!isFixable(s)) btn.disabled = true;
        btn.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); showFixPreview(s); });
        actions.appendChild(btn);
      }
      if (needsManual || s.manual_search) {
        const manualBtn = el('button', 'st-manual-btn',
          s.manual_search ? '수동 검색어 수정' : '제목·작가 수정 검증');
        manualBtn.type = 'button';
        manualBtn.title = '검색 제목·작가·플랫폼·외부 ID를 고쳐 다시 검증';
        manualBtn.addEventListener('click', (ev) => {
          ev.preventDefault(); ev.stopPropagation(); showManualVerify(s);
        });
        actions.appendChild(manualBtn);
      }
      row.appendChild(actions);
    }
    return row;
  }
  function listItem(s, sub, pillText, pillCls) {
    const row = el('a', 'st-item'); bindDetail(row, s);
    const ic = el('span', 'st-item-icon'); ic.appendChild(icon('fa-solid fa-book-open'));
    const mid = el('div');
    mid.append(el('div', 'st-item-name', s.series_name || '(제목 없음)'), el('div', 'st-item-sub', sub));
    const ep = extPill(s); if (ep) mid.appendChild(ep);
    const line = extLine(s); if (line) mid.appendChild(line);
    row.append(ic, mid, el('span', 'st-pill ' + pillCls, pillText));
    return row;
  }
  function render() {
    if (!report) return;
    const k = report.kpi || {};
    const recent = report.recent || [];
    const ext = report.external || {};
    $('#st-subtitle').textContent = '기준: ' + (report.generated_at || '-') +
      ' · 3권 이상 시리즈 ' + num(k.multi) + '개 · 완결 ' + num(k.completed) + '개' +
      (ext.checked ? ' · 외부검증 ' + num(ext.verified) + '/' + num(ext.checked) +
        '개 확정 · 메타 불일치 ' + num(ext.mismatch) + '개' +
        (ext.pending ? ' · 검증 대기 ' + num(ext.pending) + '개 (새로고침하면 이어서)' : '') : '');
    $('#st-at').textContent = '30분 캐시';
    $('#st-nav-recent').textContent = recent.length;
    $('#st-nav-reading').textContent = k.reading || 0;
    $('#st-nav-fav').textContent = k.favorites || 0;
    $('#st-nav-stalled').textContent = k.stalled || 0;
    $('#st-stalled-count').textContent = (k.stalled || 0) + '개';

    const kpis = $('#st-kpis'); kpis.textContent = '';
    kpis.appendChild(kpi('fa-solid fa-tower-broadcast', 'linear-gradient(145deg,#a78bfa,#7c3aed)',
      '연재 중 시리즈', num(k.ongoing) + '개', '휴재 ' + num(k.hiatus) + '개 · 완결 ' + num(k.completed) + '개',
      k.ongoing + k.completed ? k.ongoing * 100 / (k.ongoing + k.completed) : 0));
    kpis.appendChild(kpi('fa-solid fa-bolt', 'linear-gradient(145deg,#38bdf8,#2563eb)',
      '최근 7일 업데이트', num(k.recent7) + '개', '새 권이 들어온 시리즈', Math.min(100, (k.recent7 || 0) / 12)));
    kpis.appendChild(kpi('fa-solid fa-book-open', 'linear-gradient(145deg,#2dd4bf,#0d9488)',
      '읽는 중', num(k.reading) + '개', '찜한 시리즈 ' + num(k.favorites) + '개', Math.min(100, (k.reading || 0))));
    kpis.appendChild(kpi('fa-solid fa-hourglass-half', 'linear-gradient(145deg,#fbbf24,#f59e0b)',
      '오래 멈춘 연재', num(k.stalled) + '개', '60일 넘게 새 권 없음 (상위 120개 표시)', Math.min(100, (k.stalled || 0) / 20)));

    // 모든 필터는 전용 목록을 쓴다. 전체/연재/완결은 최근 30일 기준,
    // 읽는 중·찜·메타 불일치는 날짜 제한 없음. 휴재는 최근 30일 내
    // 업데이트가 0개라 전체를 표시한다. 표시 상한은 300개.
    const mismatchSeen = new Set();
    const mismatchRows = [];
    [report.hiatus, report.stalled, report.reading, report.favorites, report.recent,
     report.ongoing, report.completed].forEach((arr) => {
      (arr || []).forEach((s) => {
        if (!(s.ext && s.ext.agree === false)) return;
        const key = String(s.library_id) + '|' + (s.series_name || '');
        if (mismatchSeen.has(key)) return;
        mismatchSeen.add(key);
        mismatchRows.push(s);
      });
    });
    const byFilter = {
      '0': report.ongoing || [], '1': report.hiatus || [], '2': report.completed || [],
      reading: report.reading || [], favorite: report.favorites || [], mismatch: mismatchRows,
    };
    const filterTotal = {
      '0': k.ongoing30 != null ? k.ongoing30 : (k.ongoing || 0),
      '1': k.hiatus || 0,
      '2': k.completed30 != null ? k.completed30 : (k.completed || 0),
      reading: k.reading || 0, favorite: k.favorites || 0, mismatch: mismatchRows.length,
    };
    const filterName = {
      '0': '연재', '1': '휴재', '2': '완결',
      reading: '읽는 중', favorite: '찜', mismatch: '⚠ 메타 불일치',
    };
    container.querySelectorAll('#st-filters button[data-f]').forEach((b) => {
      const f = b.dataset.f;
      if (filterName[f]) b.textContent = filterName[f] + ' ' + num(filterTotal[f]);
    });
    const source = byFilter[filter] || recent;
    const mainTitle = $('#st-main-title');
    if (mainTitle) {
      const titles = {
        '0': '연재 중인 시리즈', '1': '휴재 시리즈', '2': '완결 시리즈',
        reading: '읽는 중 시리즈', favorite: '찜한 시리즈', mismatch: '메타 불일치 시리즈',
      };
      mainTitle.textContent = titles[filter] || '최근 업데이트';
      const subText = filter === 'all' ? '최근 30일 · 새 권이 들어온 시리즈'
        : (filter === '0' || filter === '2') ? '최근 30일 기준'
        : filter === '1' ? '최근 30일 내 업데이트가 없어 전체 표시'
        : '날짜 제한 없이 전체에서 표시';
      const sub = el('span', 'st-head-sub', subText);
      mainTitle.appendChild(document.createTextNode(' '));
      mainTitle.appendChild(sub);
    }
    const note = $('#st-filter-note');
    if (note) {
      if (!filterName[filter]) {
        note.textContent = '최근 30일 업데이트된 시리즈 ' + num(recent.length) + '개 표시';
      } else if (filter === '0' || filter === '2') {
        note.textContent = '최근 30일 ' + filterName[filter] + ' ' + num(filterTotal[filter]) +
          '개 중 ' + num(source.length) + '개 표시';
      } else if (filter === '1') {
        note.textContent = '휴재 전체 ' + num(filterTotal[filter]) + '개 중 ' + num(source.length) +
          '개 표시 (최근 30일 내 업데이트 없음)';
      } else {
        note.textContent = filterName[filter].replace('⚠ ', '') + ' 전체 ' + num(filterTotal[filter]) +
          '개 중 ' + num(source.length) + '개 표시';
      }
    }
    const q = ($('#st-q').value || '').trim().toLowerCase();
    let rows = source.filter((s) => {
      if (q && !((s.series_name + ' ' + s.author + ' ' + s.lib_name).toLowerCase().includes(q))) return false;
      return true;
    });
    const sort = $('#st-sort').value;
    const sortDate = (s) => String(
      (filter === 'reading' && s.last_read_at) || (filter === 'favorite' && s.fav_at) || s.latest_added || '');
    rows = rows.slice().sort((a, b) =>
      sort === 'count' ? b.book_count - a.book_count
      : sort === 'new7' ? ((b.new7 || 0) - (a.new7 || 0)) || sortDate(b).localeCompare(sortDate(a))
      : sort === 'name' ? String(a.series_name).localeCompare(String(b.series_name), 'ko')
      : sortDate(b).localeCompare(sortDate(a)));
    const fixbar = $('#st-fixbar');
    if (fixbar) {
      fixbar.textContent = '';
      const fixable = mismatchRows.filter(isFixable);
      if (filter === 'mismatch' && mismatchRows.length) {
        const low = mismatchRows.length - fixable.length;
        if (fixable.length) {
          const b = el('button', 'st-btn st-btn-primary',
            '고신뢰도 ' + fixable.length + '개 일괄 수정 (미리보기)');
          b.type = 'button';
          b.addEventListener('click', () => showBulkFix(mismatchRows));
          fixbar.appendChild(b);
        }
        fixbar.append(el('span', 'st-note',
          '신뢰도 95% 이상만 수정합니다.' + (low
            ? ' 나머지 ' + low + '개는 카드의 [제목·작가 수정 검증]으로 검색어를 고쳐 다시 검증할 수 있습니다.'
            : '')));
        fixbar.style.display = '';
      } else fixbar.style.display = 'none';
    }
    const grid = $('#st-recent'); grid.textContent = '';
    rows.forEach((s) => grid.appendChild(seriesCard(s)));
    if (!grid.children.length) grid.append(el('div', 'st-empty', '조건에 맞는 시리즈가 없어요.'));


    const stalled = $('#st-stalled'); stalled.textContent = '';
    (report.stalled || []).forEach((s) => stalled.appendChild(seriesCard(s)));
    if (!stalled.children.length) stalled.append(el('div', 'st-empty', '오래 멈춘 연재가 없어요 🎉'));
    const hiatus = $('#st-hiatus'); hiatus.textContent = '';
    (report.hiatus || []).forEach((s) => hiatus.appendChild(seriesCard(s)));
    $('#st-hiatus-wrap').style.display = (report.hiatus || []).length ? '' : 'none';
  }
  function load(refresh) {
    const btn = $('#st-refresh'); btn.disabled = true;
    $('#st-subtitle').textContent = refresh ? '다시 집계 중...' : '불러오는 중...';
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 90000);
    fetch('/api/media/dashboard/widgets/' + pluginId + '/data?type=' + type + '&limit=' + (refresh ? 100001 : 100000), { signal: ctrl.signal })
      .then((r) => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then((d) => {
        if (!d || !d.success || !d.report) throw new Error((d && d.error) || 'empty report');
        report = d.report; render();
      })
      .catch(() => { $('#st-subtitle').textContent = '불러오지 못했어요. 위의 새로고침 버튼으로 다시 시도해 주세요.'; })
      .finally(() => clearTimeout(timer))
      .finally(() => { btn.disabled = false; });
  }
  container.querySelectorAll('.st-nav-item').forEach((a) => {
    a.addEventListener('click', (e) => {
      e.preventDefault();
      container.querySelectorAll('.st-nav-item').forEach((x) => x.classList.remove('is-active'));
      a.classList.add('is-active');
      if (a.dataset.filter) {
        filter = a.dataset.filter;
        container.querySelectorAll('#st-filters button').forEach((x) =>
          x.classList.toggle('is-active', x.dataset.f === filter));
        render();
      }
      const target = container.querySelector(a.getAttribute('href'));
      if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
  });
  container.querySelectorAll('#st-filters button').forEach((b) => {
    b.addEventListener('click', () => {
      container.querySelectorAll('#st-filters button').forEach((x) => x.classList.remove('is-active'));
      b.classList.add('is-active');
      filter = b.dataset.f;
      container.querySelectorAll('.st-nav-item').forEach((x) =>
        x.classList.toggle('is-active', x.dataset.filter === filter));
      render();
    });
  });
  $('#st-q').addEventListener('input', render);
  $('#st-sort').addEventListener('change', render);
  $('#st-refresh').addEventListener('click', () => load(true));
  $('#st-csv').addEventListener('click', () => {
    if (!report) return;
    const lines = [['section', 'series', 'author', 'library', 'status', 'book_count', 'latest_added', 'new7',
      'ext_source', 'ext_status', 'ext_agree', 'ext_confidence', 'ext_url',
      'manual_search_title', 'manual_search_author', 'manual_platform', 'manual_ext_id']];
    [['recent', report.recent], ['ongoing', report.ongoing], ['hiatus', report.hiatus], ['completed', report.completed], ['reading', report.reading], ['favorites', report.favorites],
     ['stalled', report.stalled], ['hiatus', report.hiatus]].forEach(([sec, arr]) => {
      (arr || []).forEach((s) => { const e = s.ext || {}; lines.push([sec, s.series_name, s.author, s.lib_name,
        s.status, s.book_count, s.latest_added, s.new7 || 0,
        e.source || '', e.ext_status || '', e.agree == null ? '' : e.agree, e.confidence || '', e.url || '',
        (s.manual_search || {}).search_title || '', (s.manual_search || {}).search_author || '',
        (s.manual_search || {}).platform || '', (s.manual_search || {}).ext_id || '']); });
    });
    const csv = lines.map((r) => r.map((v) => '"' + String(v == null ? '' : v).replace(/"/g, '""') + '"').join(',')).join('\n');
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob(['\ufeff' + csv], { type: 'text/csv' }));
    a.download = 'series-tracker.csv'; a.click(); URL.revokeObjectURL(a.href);
  });
  $('#st-modal-cancel').addEventListener('click', closeModal);
  $('#st-modal').addEventListener('click', (e) => { if (e.target === e.currentTarget) closeModal(); });
  $('#st-modal-confirm').addEventListener('click', () => { if (modalConfirm) modalConfirm(); });
  load(false);
})();
