/* DOM-based HS-RULE UI. Server text is never interpreted as HTML. */
(() => {
  'use strict';
  const API = window.HSRuleAPI, I = window.HSRuleI18n;
  const $ = (selector, parent = document) => parent.querySelector(selector);
  const $$ = (selector, parent = document) => [...parent.querySelectorAll(selector)];
  const t = (key, values) => I.t(key, values), page = document.body.dataset.page;
  let sequence = 0, toastState = null, toastTimer, refreshPage = () => {};
  const text = value => typeof value === 'string' ? value : typeof value === 'number' ? String(value) : '';
  function node(tag, className = '', content) { const element = document.createElement(tag); if (className) element.className = className; if (content !== undefined) element.textContent = text(content); return element; }
  function icon(name) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg'); svg.setAttribute('class', 'icon'); svg.setAttribute('aria-hidden', 'true');
    const use = document.createElementNS('http://www.w3.org/2000/svg', 'use'); use.setAttribute('href', `icons.svg#${name}`); svg.append(use); return svg;
  }
  function button(label, className, callback, id = '') { const element = node('button', className, label); element.type = 'button'; element.setAttribute('data-od-id', id || `action-${++sequence}`); if (callback) element.addEventListener('click', callback); return element; }
  function safeURL(value) { if (typeof value !== 'string' || !value.trim()) return ''; try { const url = new URL(value, location.href); return ['https:', 'http:'].includes(url.protocol) && !url.username && !url.password ? url.href : ''; } catch { return ''; } }
  const storage = { get(key, fallback) { try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; } }, set(key, value) { try { localStorage.setItem(key, JSON.stringify(value)); return true; } catch { return false; } } };
  const plainClick = event => !event.defaultPrevented && !event.button && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;
  function selectSavedQuestion(id = '', index = null) {
    storage.set('hsu_active_v2', id);
    storage.set('hsu_active_turn_v2', index);
  }
  function route(name) { const files = /\.html$/.test(location.pathname) || location.protocol === 'file:'; return (files ? { chat: 'index.html', library: 'index.html#library', login: 'login.html', upload: 'upload.html' } : { chat: '/', library: '/#library', login: '/login-page', upload: '/upload' })[name] || '/'; }
  function errorKey(error, scope = '') {
    const code = error?.code || '';
    const keys = {
      rag_not_connected: { conflict: 'errorAnalysisNotConnected', 'rag-settings': 'ragUnavailable' }[scope] || 'errorRag', analysis_not_connected: 'errorAnalysisNotConnected', conflict_not_connected: 'errorAnalysisNotConnected',
      admin_not_configured: 'errorAdminUnconfigured', admin_unconfigured: 'errorAdminUnconfigured', admin_auth_not_configured: 'errorAdminUnconfigured',
      invalid_credentials: 'errorCredentials', session_expired: 'errorSession', token_expired: 'errorSession', invalid_token: 'errorSession', unauthorized: 'errorSession', authentication_required: 'errorSession', forbidden: 'errorForbidden',
      duplicate_pdf: 'errorDuplicate', duplicate_document: 'errorDuplicate', document_exists: 'errorDuplicate', file_too_large: 'errorOversize', payload_too_large: 'errorOversize', request_too_large: 'errorOversize', text_too_large: 'errorTextOversize',
      invalid_pdf: 'errorInvalidPdf', invalid_file: 'errorInvalidPdf', unsupported_file_type: 'errorInvalidPdf', invalid_file_type: 'errorInvalidPdf', invalid_document_id: 'errorDocumentId',
      invalid_document: 'errorAnalysisDocument', rag_settings_conflict: 'ragConflict', rag_settings_unavailable: 'ragUnavailable', request_timeout: 'errorTimeout', rag_timeout: 'errorTimeout', rag_rate_limited: 'errorRagRateLimit',
      rag_invalid_response: 'errorResponse', rag_backend_error: 'errorRagBackend', official_not_configured: 'errorOfficialUnavailable', official_unavailable: 'errorOfficialUnavailable',
      connection_error: 'errorConnection', invalid_response: 'errorResponse', question_required: 'queryRequired', question_too_long: 'questionTooLong'
    };
    if (keys[code]) return keys[code];
    if (error?.status === 401) return scope === 'login' ? 'errorCredentials' : 'errorSession';
    if (error?.status === 403) return 'errorForbidden';
    if (error?.status === 409 && scope === 'upload') return 'errorDuplicate';
    if (error?.status === 413) return 'errorOversize';
    if ([415, 422].includes(error?.status) && ['upload', 'conflict'].includes(scope)) return 'errorInvalidPdf';
    if (error?.status === 404 && scope === 'original') return 'errorFileMissing';
    if ([504, 524].includes(error?.status)) return 'errorTimeout';
    return { query: 'errorQueryUnavailable', upload: 'errorUpload', delete: 'errorDelete', conflict: 'errorConflict', export: 'errorExport', login: 'errorLogin', original: 'errorOriginal', official: 'errorOfficialSource', 'rag-settings': 'ragUnavailable' }[scope] || 'errorConnection';
  }
  function errorText(error, scope) { return `${t(errorKey(error, scope))}${error?.requestId ? ` ${t('requestId', { id: error.requestId })}` : ''}`; }
  function showToast(key, values = {}, error = null, scope = '') { toastState = { key, values, error, scope }; const target = $('#toast'); target.textContent = error ? errorText(error, scope) : t(key, values); target.hidden = false; clearTimeout(toastTimer); toastTimer = setTimeout(() => { target.hidden = true; toastState = null; }, 6000); }
  function stateBlock(title, description = '', { pending = false, error = false } = {}) {
    const block = node('div', `inline-state${error ? ' error' : ''}`); if (pending) { const spinner = node('span', 'spinner'); spinner.setAttribute('aria-hidden', 'true'); block.append(spinner); block.setAttribute('role', 'status'); } else block.append(icon(error ? 'alert' : 'file'));
    const copy = node('div'); copy.append(node('strong', '', title)); if (description) copy.append(node('p', '', description)); block.append(copy); return block;
  }
  function errorBlock(error, scope, retry) {
    const key = errorKey(error, scope), block = stateBlock(t(key), key === 'errorRag' ? t('errorRagBody') : '', { error: true });
    const copy = $('div', block);
    if (error?.requestId) copy.append(node('p', '', t('requestId', { id: error.requestId })));
    if (retry) {
      const control = button(t('retry'), 'button', () => { if (!control.disabled) return retry(); });
      const wait = (error?.retryAt ?? 0) - Date.now();
      if (wait > 0) {
        const time = new Date(error.retryAt).toLocaleTimeString(I.language, { hour: 'numeric', minute: '2-digit', second: '2-digit' });
        const hint = node('p', '', t('retryAfterTime', { time }));
        control.disabled = true;
        copy.append(hint);
        setTimeout(() => {
          control.disabled = false;
          hint.textContent = t('retryReady');
        }, wait);
      }
      copy.append(control);
    }
    return block;
  }
  function pageLabel(source) { return source.page_start ? t(source.page_end > source.page_start ? 'pageRange' : 'pageOne', { start: source.page_start, end: source.page_end }) : t('pageMissing'); }
  const regulationPath = id => typeof id === 'string' && /^[1-9][0-9]{0,9}$/.test(id) ? `/official/regulations/${id}` : '';
  function schoolURL(value, id, history) {
    const expected = `https://rule.hansung.ac.kr/lmxsrv/law/lawFullView.do?SEQ=${id}&SEQ_HISTORY=${history}`;
    return value === expected ? expected : '';
  }
  function validOfficialCitation(source) {
    const path = regulationPath(source.regulation_id), { history, article } = source;
    if (!path || !Number.isSafeInteger(history) || history < 1 || source.revision_id !== `${source.regulation_id}:${history}` ||
        typeof source.title !== 'string' || !source.title.trim() || !Number.isSafeInteger(source.start) ||
        source.start < 0 || !Number.isSafeInteger(source.end) || source.end <= source.start ||
        !schoolURL(source.url, source.regulation_id, history)) return false;
    const revision = `${path}/revisions/${history}`;
    if (article != null && (typeof article !== 'string' || !article.trim())) return false;
    let label;
    try { label = article && encodeURIComponent(article).replace(/[!'()*]/g, char => `%${char.charCodeAt(0).toString(16).toUpperCase()}`); }
    catch { return false; }
    return source.api_url === (label ? `${revision}/articles/${label}` : revision) &&
      (source.revision_api_url == null || source.revision_api_url === revision);
  }
  function externalLink(url, label, className = 'text-link') {
    const link = node('a', className, label);
    link.href = url; link.target = '_blank'; link.setAttribute('rel', 'noopener noreferrer');
    link.append(icon('external')); return link;
  }
  const officialPosition = source => source.article || t('revisionText');
  const revisionLabel = source => [t('revisionNumber', { id: source.revision_id }), source.effective_date && t('effectiveDate', { date: source.effective_date })].filter(Boolean).join(' · ');
  function officialLinks(source, sourceControl) {
    const links = node('div', 'source-links');
    links.append(sourceControl(source.api_url, t(source.article ? 'articleText' : 'revisionText')));
    if (source.revision_api_url && source.revision_api_url !== source.api_url) links.append(sourceControl(source.revision_api_url, t('revisionContext')));
    links.append(externalLink(source.url, t('officialOriginal')));
    return links;
  }
  async function officialText(path) {
    const data = await API.officialSource(path);
    const [revision, article] = path.split('/articles/');
    if (typeof data?.title !== 'string' || !data.title.trim() ||
        typeof data.text !== 'string' || !data.text.trim() ||
        data.revision?.api_url !== revision || (article && data.article?.api_url !== path)) {
      throw new API.ServiceError('invalid_response', 502);
    }
    return data;
  }
  function initOfficialReader() {
    const dialog = $('#official-source-dialog'), title = $('#official-source-title'), details = $('#official-source-details');
    const content = $('#official-source-text'), links = $('#official-source-links'), close = $('#close-official-source');
    let opener, activeRequest;

    function closeReader() {
      activeRequest = null;
      dialog.close();
      content.replaceChildren();
      (opener?.isConnected ? opener : $('#main-content')).focus({ preventScroll: true });
      opener = null;
    }
    close.addEventListener('click', closeReader);
    dialog.addEventListener('cancel', event => {
      event.preventDefault();
      closeReader();
    });
    async function load(source, path) {
      const request = {}; activeRequest = request;
      const article = path === source.api_url ? source.article : null;
      const setTitle = name => { title.textContent = article ? `${name} · ${article}` : name; };
      setTitle(source.title);
      details.textContent = source.revision_id ? revisionLabel(source) : '';
      content.replaceChildren(stateBlock(t('loadingSource'), '', { pending: true }));
      content.scrollTop = 0;
      if (!dialog.open) dialog.showModal();
      close.focus();
      try {
        const data = await officialText(path);
        if (activeRequest !== request || !dialog.open) return;
        setTitle(data.title);
        details.textContent = revisionLabel(data.revision);
        content.replaceChildren(node('p', 'official-source-copy', data.text));
      } catch (error) {
        if (activeRequest !== request || !dialog.open) return;
        const message = errorBlock(error, 'official', () => load(source, path));
        message.setAttribute('role', 'alert');
        content.replaceChildren(message);
      }
    }
    return (source, path, label, className = 'text-link') => {
      const control = button(label, className, () => {
        opener = control;
        links.replaceChildren();
        if (source.url) links.append(externalLink(source.url, t('officialOriginal')));
        return load(source, path);
      });
      control.setAttribute('aria-haspopup', 'dialog');
      control.append(icon('book-open'));
      return control;
    };
  }
  function conflictScope(scope) {
    const section = node('section', 'conflict-scope');
    section.setAttribute('id', 'conflict-scope');
    const { passages_analyzed: analyzed, passages_total: total, passages_without_candidates: withoutCandidates,
      dropped_findings: findings, dropped_recommendations: recommendations } = scope ?? {};
    if (![analyzed, total, withoutCandidates, findings, recommendations].every(count => Number.isSafeInteger(count) && count >= 0) || analyzed > total || withoutCandidates > analyzed) {
      section.append(node('p', '', t('conflictScopeUnknown'))); return section;
    }
    const reviewed = analyzed - withoutCandidates;
    const partial = reviewed < total || scope.truncated || scope.stopped_for_time || scope.stopped_for_rate_limit ||
      (scope.complete !== true && findings === 0);
    section.append(node('h3', '', t('conflictPassages', { reviewed: reviewed.toLocaleString(I.language), total: total.toLocaleString(I.language) })));
    if (partial) section.append(node('p', 'reference-note', t('conflictScopePartial')));
    const notes = node('ul');
    if (analyzed < total) notes.append(node('li', '', t('conflictUnreviewed', { count: (total - analyzed).toLocaleString(I.language) })));
    if (scope.stopped_for_time) notes.append(node('li', '', t('conflictStoppedForTime')));
    else if (scope.stopped_for_rate_limit) notes.append(node('li', '', t('conflictStoppedForRateLimit')));
    else if (scope.truncated) notes.append(node('li', '', t('conflictTruncated')));
    for (const [count, key] of [[withoutCandidates, 'conflictWithoutCandidates'], [recommendations, 'conflictDroppedRecommendations']]) {
      if (count) notes.append(node('li', '', t(key, { count: count.toLocaleString(I.language) })));
    }
    if (notes.children.length) section.append(notes);
    if (findings) {
      const details = node('details', 'conflict-exclusions');
      details.append(node('summary', '', t(findings === 1 ? 'conflictDroppedFinding' : 'conflictDroppedFindings', {
        count: findings.toLocaleString(I.language)
      })));
      const labels = { unknown_passage: 'conflictExclusionUnknownPassage', invalid_severity: 'conflictExclusionInvalidSeverity',
        unmatched_regulation: 'conflictExclusionUnmatchedRegulation', procedure_not_excluded: 'conflictExclusionProcedure' };
      const reasons = node('ul');
      const entries = Array.isArray(scope.excluded_findings) ? scope.excluded_findings.slice(0, findings) : [];
      for (const entry of entries) {
        if (typeof entry?.reason !== 'string' || !Object.hasOwn(labels, entry.reason)) continue;
        const passage = text(entry.document_passage);
        const reason = t(labels[entry.reason]);
        reasons.append(node('li', '', /^P[1-9][0-9]{0,5}$/.test(passage) ? t('conflictExclusionPassage', { passage, reason }) : reason));
      }
      const missing = findings - reasons.children.length;
      if (missing) reasons.append(node('li', '', t('conflictExclusionUnavailable', { count: missing.toLocaleString(I.language) })));
      details.append(reasons);
      section.append(details);
    }
    return section;
  }
  function normalizeSource(source) {
    const result = {};
    if (source.kind === 'official_html') {
      if (!validOfficialCitation(source)) return null;
      for (const key of ['kind', 'regulation_id', 'revision_id', 'history', 'title', 'article', 'start', 'end', 'effective_date', 'url', 'api_url', 'revision_api_url']) {
        if (Object.hasOwn(source, key)) result[key] = source[key];
      }
    } else {
      if (source.kind != null && source.kind !== 'pdf') return null;
      const id = /^[0-9a-f]{32}$/.test(source.document_id) ? source.document_id : '';
      const start = source.page_start, end = source.page_end ?? start;
      if (!id || typeof source.title !== 'string' || !source.title.trim() ||
          !Number.isInteger(start) || !Number.isInteger(end) || start < 1 || end < start || end > 1000) return null;
      const file = `/documents/${id}/file`, url = `${file}#page=${start}`;
      // Saved PDF answers from the previous UI used absolute URLs and omitted the page fragment.
      const accepted = source.kind === 'pdf' ? [url] : [url, file, location.origin + url, location.origin + file, ''];
      if (!accepted.includes(source.url)) return null;
      Object.assign(result, { document_id: id, title: source.title, page_start: start, page_end: end, url });
      if (source.kind === 'pdf') result.kind = 'pdf';
    }
    if (Object.hasOwn(source, 'chunk_id') && (source.chunk_id === null || typeof source.chunk_id === 'string')) result.chunk_id = source.chunk_id;
    if (Object.hasOwn(source, 'score') && (source.score === null || Number.isFinite(source.score))) result.score = source.score;
    return result;
  }
  function normalizeAnswer(data) {
    if (!data || typeof data.answer !== 'string' || typeof data.found !== 'boolean' || !Array.isArray(data.sources) || (data.found && !data.answer.trim())) throw new API.ServiceError('invalid_response', 502);
    return { answer: data.answer, found: data.found, sources: data.sources.filter(item => item && typeof item === 'object').map(normalizeSource).filter(Boolean) };
  }
  function normalizeDocument(item, chapter = '') {
    if (item.kind === 'official') {
      const path = regulationPath(item.regulation_id), revision = text(item.revision_id);
      const [revisionRegulation, revisionHistory] = revision.split(':');
      const history = revision ? (revisionRegulation === item.regulation_id ? revisionHistory : '') : /&SEQ_HISTORY=([1-9][0-9]{0,9})$/.exec(item.url)?.[1];
      const revisionPath = path && /^[1-9][0-9]{0,9}$/.test(history) ? `${path}/revisions/${history}` : '';
      return { kind: 'official', title: text(item.title) || text(item.name), chapter, code: text(item.code), dept: text(item.dept),
        status: text(item.status), revision_id: revision, effective_date: text(item.effective_date),
        api_url: path === item.api_url ? revisionPath : '', url: revisionPath ? schoolURL(item.url, item.regulation_id, history) : '' };
    }
    return { id: API.validId(item.id) ? item.id : '', title: text(item.title) || text(item.name), filename: text(item.filename), chapter, page_count: Number.isInteger(item.page_count) && item.page_count > 0 ? item.page_count : null, visibility: ['public', 'private'].includes(item.visibility) ? item.visibility : '', status: text(item.status), index_status: text(item.index_status), warnings: Array.isArray(item.warnings) ? item.warnings.filter(warning => typeof warning === 'string') : typeof item.warnings === 'string' ? [item.warnings] : [], url: safeURL(item.url) };
  }
  function downloadBlob(blob, filename) { const url = URL.createObjectURL(blob), link = node('a'); link.href = url; link.download = filename; document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 60000); }
  async function openOriginal(record, control, startPage = null) {
    let id = record.id || record.document_id;
    if (!id && record.url) { const url = new URL(record.url); const match = url.origin === location.origin && url.pathname.match(/^\/documents\/([a-zA-Z0-9_-]{32})\/file$/); if (match) id = match[1]; }
    if (!API.authenticated() && record.visibility === 'private') { location.href = `${route('login')}?next=library`; return; }
    if (!id) { const url = safeURL(record.url); if (url && record.visibility !== 'private') window.open(startPage ? `${url.split('#')[0]}#page=${startPage}` : url, '_blank', 'noopener,noreferrer'); else showToast('', {}, new API.ServiceError('invalid_document_id'), 'original'); return; }
    const popup = window.open('about:blank', '_blank'); if (popup) popup.opener = null;
    control.disabled = true; const admin = record.visibility === 'public' ? false : API.authenticated();
    try { const blob = await API.documentFile(id, admin); if (popup) { const url = URL.createObjectURL(blob); popup.location.href = `${url}${startPage ? `#page=${startPage}` : ''}`; setTimeout(() => URL.revokeObjectURL(url), 60000); } else { downloadBlob(blob, record.filename || 'HS-RULE.pdf'); showToast('exported'); } }
    catch (error) { if (popup) popup.close(); if (admin && [401, 403].includes(error.status)) { API.clearToken(); updateAccount(); window.dispatchEvent(new CustomEvent('hsrule:auth-failure', { detail: error })); } showToast('', {}, error, 'original'); }
    finally { control.disabled = false; }
  }
  function originalButton(record, className = 'button', label = 'openPdf', pageStart = null) {
    const control = button(t(record.visibility === 'private' && !API.authenticated() ? 'privateLogin' : label), className, () => openOriginal(record, control, pageStart));
    control.append(icon('external')); control.disabled = !record.id && !record.document_id && (!record.url || record.visibility === 'private');
    if (control.disabled) control.title = t('originalUnavailable'); return control;
  }
  function officialRow(item, sourceControl) {
    const name = node('td'), title = node('div', 'document-title');
    title.append(icon('file'), node('span', '', item.title)); name.append(title);
    const details = [item.code, item.dept, item.chapter].filter(Boolean).join(' · ');
    if (details) name.append(node('p', 'document-filename', details));
    const type = node('td', '', t('officialRegulation')); type.setAttribute('data-label', t('materialColumn'));
    const revision = node('td', '', item.revision_id ? revisionLabel(item) : t('unknown')); revision.setAttribute('data-label', t('detailsColumn'));
    const statusKey = { in_force: 'officialInForce', abolition_scheduled: 'officialAbolitionScheduled', abolished: 'officialAbolished' };
    const status = node('td', '', t(statusKey[item.status] || 'unknownStatus'));
    const actions = node('td'), controls = node('div', 'row-actions');
    if (item.api_url) controls.append(sourceControl(item, item.api_url, t('regulationDetails'), 'button'));
    if (item.url) controls.append(externalLink(item.url, t('officialOriginal'), 'button'));
    if (!controls.children.length) controls.append(node('span', '', t('originalUnavailable')));
    actions.append(controls);
    return [name, type, revision, status, actions];
  }
  const documentSearchStatus = new Map([
    ['indexed', 'searchIndexed'], ['pending', 'searchPending'], ['not_connected', 'searchNotConnected']
  ]);

  function documentTable(documents, { admin = false, onDelete, sourceControl } = {}) {
    const table = node('table', `document-table${admin ? ' admin-table' : ''}`); table.append(node('caption', 'sr-only', t(admin ? 'storedDocuments' : 'pdfDocuments')));
    const head = node('thead'), heading = node('tr'); const columns = ['titleColumn', admin ? 'visibility' : 'materialColumn', admin ? 'pagesColumn' : 'detailsColumn', 'statusColumn', admin ? 'manageColumn' : 'actionsColumn'];
    columns.forEach(key => { const th = node('th', '', t(key)); th.scope = 'col'; heading.append(th); }); head.append(heading); table.append(head);
    const body = node('tbody'); documents.forEach((item, index) => {
      const row = node('tr'); row.setAttribute('data-od-id', `${admin ? 'admin' : 'library'}-document-${item.id || index}`);
      if (item.kind === 'official') { row.append(...officialRow(item, sourceControl)); body.append(row); return; }
      const name = node('td'), title = node('div', 'document-title'); title.append(icon('file'), node('span', '', item.title || item.filename || t('documentUntitled'))); name.append(title);
      if (item.filename && item.title && item.filename !== item.title) name.append(node('p', 'document-filename', item.filename));
      if (item.chapter) name.append(node('p', 'document-filename', item.chapter));
      item.warnings.forEach(warning => name.append(node('p', 'document-warnings', ['rag_not_connected', 'index_not_connected', 'not_connected'].includes(warning) ? t('searchNotConnected') : warning)));
      const visibility = node('td', '', admin ? t(item.visibility || 'unknownVisibility') : 'PDF'); visibility.setAttribute('data-label', t(admin ? 'visibility' : 'materialColumn'));
      const pages = node('td', 'page-count', item.page_count ? admin ? item.page_count.toLocaleString(I.language) : t('pageCount', { count: item.page_count.toLocaleString(I.language) }) : t('unknown')); pages.setAttribute('data-label', t(admin ? 'pagesColumn' : 'detailsColumn'));
      const status = node('td'); const statusText = node('div', 'document-status', t(item.status === 'stored' ? 'stored' : 'unknownStatus')); statusText.append(node('span', '', t(documentSearchStatus.get(item.index_status) || 'unknownSearchStatus'))); status.append(statusText);
      const actions = node('td'), controls = node('div', 'row-actions'); controls.append(originalButton(item));
      if (admin) { const remove = button('', 'icon-button', () => onDelete(item), `delete-${item.id || index}`); remove.setAttribute('aria-label', t('deleteNamed', { filename: item.filename || item.title })); remove.append(icon('trash')); remove.disabled = !item.id || !item.filename; if (remove.disabled) remove.title = t('errorDocumentId'); controls.append(remove); }
      actions.append(controls); row.append(name, visibility, pages, status, actions); body.append(row);
    }); table.append(body); return table;
  }
  function renderRichText(target, content) {
    let list = null;
    const inline = (parent, value) => value.split(/(\*\*[^*]+\*\*)/g).forEach(part => parent.append(part.startsWith('**') && part.endsWith('**') ? node('strong', '', part.slice(2, -2)) : document.createTextNode(part)));
    content.split('\n').forEach(line => { const item = line.match(/^\s*(?:[-*]|\d+[.)])\s+(.+)/); if (item) { if (!list) { list = node('ul'); target.append(list); } const li = node('li'); inline(li, item[1]); list.append(li); return; } list = null; if (!line.trim()) return; const heading = line.match(/^#{1,4}\s+(.+)/), part = node(heading ? 'h3' : 'p'); inline(part, heading ? heading[1] : line); target.append(part); });
  }
  function updateAccount() {
    $$('[data-account]').forEach(link => { $('span', link).textContent = t(API.authenticated() ? page === 'upload' ? 'logout' : 'account' : 'login'); link.href = route(API.authenticated() && page !== 'upload' ? 'upload' : 'login'); });
    $$('[data-admin-entry]').forEach(link => { $('span', link).textContent = t(API.authenticated() ? 'account' : 'adminLogin'); link.href = API.authenticated() ? route('upload') : route('login') + '?next=upload'; });
  }
  function setupShell() {
    $$('[data-route]').forEach(link => { link.href = route(link.dataset.route) + (link.dataset.next ? `?next=${encodeURIComponent(link.dataset.next)}` : ''); });
    if (page !== 'workspace') $('.brand').addEventListener('click', event => { if (plainClick(event)) selectSavedQuestion(); });
    $$('[data-close-dialog]').forEach(control => control.addEventListener('click', () => control.closest('dialog').close()));
    const settings = $('#settings-dialog');
    $$('[data-open-settings]').forEach(control => control.addEventListener('click', () => { settings.showModal(); control.setAttribute('aria-expanded', 'true'); }));
    settings.addEventListener('close', () => $$('[data-open-settings]').forEach(control => control.setAttribute('aria-expanded', 'false')));
    $$('[data-open-help]').forEach(control => control.addEventListener('click', () => { if (settings.open) settings.close(); $('#help-dialog').showModal(); }));
    window.addEventListener('hsrule:settings', () => { updateAccount(); refreshPage(); if (toastState) $('#toast').textContent = toastState.error ? errorText(toastState.error, toastState.scope) : t(toastState.key, toastState.values); }); updateAccount();
  }
  function initWorkspace() {
    const form = $('#question-form'), input = $('#question-input'), submit = $('#question-submit');
    const sourceControl = initOfficialReader();
    const coarsePointer = matchMedia('(pointer: coarse)');
    const updateKeyboardHint = () => { $('#question-hint').textContent = t(coarsePointer.matches ? 'touchKeyboardHint' : 'keyboardHint'); };
    coarsePointer.addEventListener?.('change', updateKeyboardHint);
    let history = storage.get('hsu_conversations_v2', []); if (!Array.isArray(history)) history = [];
    history = history.filter(item => item && typeof item.id === 'string' && Array.isArray(item.turns)).slice(0, 20);
    let current = history.find(item => item.id === storage.get('hsu_active_v2', '')) || null;
    const restoredTurns = items => items.filter(item => item && typeof item.question === 'string').slice(-20).flatMap(item => { try { return [{ question: item.question, status: 'answer', response: normalizeAnswer(item.response) }]; } catch { return []; } });
    let turns = current ? restoredTurns(current.turns) : [], busy = false, questionError = '';
    const savedIndex = storage.get('hsu_active_turn_v2', null);
    let activeIndex = Number.isInteger(savedIndex) && turns[savedIndex] ? savedIndex : turns.length - 1;
    const articlePreviews = new Map();
    let libraryState = 'idle', libraryError = null, documents = [], chapters = [], selectedChapter = 'all', officialListing, uploadListing;
    let placeholderTimer, placeholderExamples = [], placeholderIndex = 0, placeholderLength = 0, placeholderDeleting = false, placeholderFocused = false;
    const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
    function stopPlaceholder() { clearTimeout(placeholderTimer); }
    function animatePlaceholder() {
      if (placeholderFocused || input.value || busy || document.hidden || reducedMotion.matches) { stopPlaceholder(); return; }
      const example = placeholderExamples[placeholderIndex];
      placeholderLength += placeholderDeleting ? -1 : 1;
      input.placeholder = example.slice(0, placeholderLength);
      let delay = placeholderDeleting ? 28 : 65;
      if (placeholderLength === example.length) { placeholderDeleting = true; delay = 1400; }
      else if (placeholderLength === 0) { placeholderDeleting = false; placeholderIndex = (placeholderIndex + 1) % placeholderExamples.length; delay = 350; }
      placeholderTimer = setTimeout(animatePlaceholder, delay);
    }
    function restartPlaceholder() {
      stopPlaceholder();
      if (!placeholderExamples.length) return;
      placeholderIndex = 0; placeholderLength = 0; placeholderDeleting = false;
      input.placeholder = placeholderExamples[0];
      if (!placeholderFocused && !input.value && !busy && !document.hidden && !reducedMotion.matches && !$('#chat-view').hidden) animatePlaceholder();
    }
    input.addEventListener('focus', () => { placeholderFocused = true; stopPlaceholder(); input.placeholder = placeholderExamples[0] || ''; });
    input.addEventListener('blur', () => { placeholderFocused = false; restartPlaceholder(); });
    reducedMotion.addEventListener?.('change', restartPlaceholder);
    document.addEventListener('visibilitychange', restartPlaceholder);

    function persist() {
      turns = turns.filter(turn => turn.status === 'answer').slice(-20);
      activeIndex = turns.length - 1;
      const saved = turns.map(turn => ({ question: turn.question, response: turn.response }));
      current = { id: current?.id || crypto.randomUUID(), title: saved[0].question.slice(0, 90), turns: saved, updated: Date.now() };
      history = [current, ...history.filter(item => item.id !== current.id)].slice(0, 20); if (!storage.set('hsu_conversations_v2', history)) showToast('storageUnavailable'); selectSavedQuestion(current.id); renderHistory();
    }
    function renderHistory() {
      const target = $('#history-list'); target.replaceChildren();
      const entries = history.flatMap(item => restoredTurns(item.turns).map((turn, index) => ({ item, turn, index })).reverse()).slice(0, 20);
      if (!entries.length) { target.append(node('p', 'history-empty', t('historyEmpty'))); return; }
      entries.forEach(({ item, turn, index }) => {
        const entry = button(turn.question.slice(0, 90), 'history-entry', () => {
          if (busy) { showToast('historyBusy'); return; }
          current = item; turns = restoredTurns(item.turns); activeIndex = index;
          selectSavedQuestion(item.id, index); input.value = ''; questionError = '';
          location.hash = ''; showView(); updateQuestion(); renderChat(); $('#history-dialog').close();
          $('#main-content').focus({ preventScroll: true }); window.scrollTo({ top: 0 });
        }, `history-${item.id}-${index}`);
        if (Number.isFinite(item.updated)) entry.append(node('time', '', new Date(item.updated).toLocaleDateString(I.language === 'ko' ? 'ko-KR' : 'en-US', { month: 'short', day: 'numeric' })));
        target.append(entry);
      });
    }
    function renderExamples() {
      const student = I.language === 'ko' ? [['학적', '휴학 신청에 관한 규정은 어디에서 확인하나요?'], ['장학', '장학금 관련 규정을 찾고 싶습니다.'], ['졸업', '졸업 요건을 확인할 수 있는 문서를 알려 주세요.'], ['수업', '수강 신청과 관련된 규정을 찾고 싶습니다.']] : [['Enrollment', 'Where can I find the regulations on taking a leave of absence?'], ['Scholarships', 'Help me find the regulations on scholarships.'], ['Graduation', 'Which documents describe the graduation requirements?'], ['Courses', 'Where can I find regulations on course registration?']];
      const staff = I.language === 'ko' ? [['복무', '교직원 복무 관련 규정을 찾고 싶습니다.'], ['문서', '문서 관리 절차가 담긴 규정은 어디에 있나요?'], ['출장', '출장 신청 전에 확인할 규정을 알려 주세요.'], ['위원회', '위원회 운영 관련 규정을 찾고 싶습니다.']] : [['Employment', 'Help me find the regulations on staff duties.'], ['Documents', 'Where can I find the document management procedures?'], ['Travel', 'Which regulations should I review before requesting business travel?'], ['Committees', 'Help me find regulations on committee operations.']];
      const list = $('#example-list'); list.replaceChildren(); (I.audience === 'staff' ? staff : student).forEach(([category, question], index) => { const control = button('', 'example-row', () => fillQuestion(question), `example-question-${index + 1}`); control.append(node('span', 'example-category', category), node('span', 'example-question', question), icon('arrow-up-right')); list.append(control); });
      placeholderExamples = (I.audience === 'staff' ? staff : student).map(([, question]) => question); restartPlaceholder();
    }
    function updateQuestion() { $('#question-counter').textContent = `${input.value.length.toLocaleString(I.language)} / 2,000`; $('#question-error').hidden = !questionError; $('#question-error').textContent = questionError ? t(questionError) : ''; }
    function fillQuestion(value) { if (busy) return; input.value = value.slice(0, 2000); questionError = ''; updateQuestion(); input.focus({ preventScroll: true }); }
    function newQuestion() {
      turns = []; activeIndex = -1; current = null; selectSavedQuestion();
      busy = false; submit.disabled = false; input.disabled = false; form.removeAttribute('aria-busy');
      input.value = ''; questionError = ''; location.hash = ''; showView(); updateQuestion(); renderChat();
      input.focus({ preventScroll: true }); window.scrollTo({ top: 0 });
    }
    function relatedArticles(data) {
      const selected = new Map();
      for (const source of data.sources) {
        if (source.kind === 'official_html' && source.article && !selected.has(source.api_url)) selected.set(source.api_url, source);
        if (selected.size === 3) break;
      }
      if (!data.found || !selected.size) return null;
      const section = node('section', 'related-articles');
      section.append(node('h3', '', t('relatedArticles')));
      for (const [path, source] of selected) {
        const item = node('div', 'related-article');
        item.append(sourceControl(source, path, `${source.title} · ${source.article}`, 'related-article-link'));
        section.append(item);
        if (!articlePreviews.has(path)) {
          articlePreviews.set(path, officialText(path).catch(() => { articlePreviews.delete(path); return null; }));
        }
        articlePreviews.get(path).then(detail => {
          const offset = detail?.article?.start;
          if (!item.isConnected || !Number.isSafeInteger(offset) || offset < 0) return;
          const start = Math.max(0, source.start - offset), end = source.end - offset;
          if (end <= start) return;
          // Source positions count Unicode code points starting at the revision body.
          const excerpt = Array.from(detail.text).slice(start, end).join('').replace(/\s+/g, ' ').trim();
          const chars = Array.from(excerpt);
          if (chars.length) item.append(node('blockquote', 'related-article-quote', chars.length > 160 ? chars.slice(0, 160).join('') + '…' : excerpt));
        });
      }
      return section;
    }
    function renderChat() {
      const target = $('#conversation'), turn = turns[activeIndex], hasAnswer = turn?.status === 'answer';
      target.replaceChildren(); $('#examples').hidden = Boolean(turn);
      $('#references').hidden = !hasAnswer;
      $('#ask-grid').classList.toggle('with-sources', hasAnswer);
      if (hasAnswer) renderReferences(turn.response);
      else $('#references-content').replaceChildren();
      if (!turn) return;
      const question = node('div', 'question-turn'); question.setAttribute('data-od-id', 'question-1'); question.append(node('span', 'turn-label', t('yourQuestion')), node('p', '', turn.question)); target.append(question);
      const answer = node('article', 'answer'); answer.setAttribute('data-od-id', 'answer-1'); const heading = node('div', 'answer-heading'); heading.append(node('h2', '', t('responseTitle'))); answer.append(heading);
      if (turn.status === 'pending') { answer.setAttribute('aria-busy', 'true'); answer.append(stateBlock(t('pendingQuery'), t('pendingDescription'), { pending: true })); }
      else if (turn.status === 'error') answer.append(errorBlock(turn.error, 'query', () => sendQuestion(turn.question, activeIndex)));
      else {
        const data = turn.response, evidence = data.found && data.sources.length > 0; heading.append(node('span', `status-label${evidence ? '' : ' warning'}`, t(evidence ? 'foundReferences' : 'noEvidence', { count: data.sources.length })));
        const body = node('div', 'answer-text'); renderRichText(body, data.answer || t('noEvidenceBody')); answer.append(body); if (!evidence) answer.append(node('p', 'answer-note', t('noEvidenceNote')));
        if (data.sources.length) { const citations = node('div', 'answer-citations'); data.sources.forEach((source, number) => {
          const official = source.kind === 'official_html';
          const label = `[${number + 1}] ${source.title} · ${official ? officialPosition(source) : pageLabel(source)}`;
          if (official) citations.append(sourceControl(source, source.api_url, label, 'citation-button'));
          else { const control = originalButton({ ...source, visibility: 'public' }, 'citation-button', 'openPdf', source.page_start); control.replaceChildren(document.createTextNode(label), icon('external')); citations.append(control); }
        }); answer.append(citations); }
        const actions = node('div', 'answer-actions'); actions.append(node('span', '', t('exportLabel')));
        [['pdf', 'exportPdf'], ['docx', 'exportWord']].forEach(([format, key]) => { const control = button(t(key), 'button button-quiet', () => exportTurn(control, format, turn), `export-${format}-1`); control.prepend(icon('download')); control.disabled = !evidence; if (!evidence) control.title = t('exportDisabled'); actions.append(control); }); answer.append(actions);
        const related = relatedArticles(data); if (related) answer.append(related);
      } target.append(answer);
    }
    function renderReferences(data) {
      const target = $('#references-content'); target.replaceChildren(); $('#references-count').textContent = t('referencesCount', { count: data.sources.length });
      if (!data.sources.length) target.append(node('p', 'reference-note', t('noSourceDetails')));
      data.sources.forEach((source, index) => {
        const reference = node('article', 'reference'); reference.setAttribute('data-od-id', `reference-${index + 1}`);
        reference.append(node('span', 'reference-number', `[${String(index + 1).padStart(2, '0')}]`), node('h3', '', source.title));
        if (source.kind === 'official_html') reference.append(node('p', '', `${officialPosition(source)} · ${revisionLabel(source)}`), officialLinks(source, (path, label) => sourceControl(source, path, label)));
        else reference.append(node('p', '', pageLabel(source)), originalButton({ ...source, visibility: 'public' }, 'button button-quiet', 'openPdf', source.page_start));
        target.append(reference);
      });
      if (data.sources.length) target.append(node('p', 'reference-note', t('evidenceNote')));
    }
    async function sendQuestion(value, retryIndex = -1) {
      if (busy) return; const question = value.trim(); if (!question || question.length > 2000) { questionError = question ? 'questionTooLong' : 'queryRequired'; updateQuestion(); input.focus(); return; }
      if (retryIndex < 0 && activeIndex < turns.length - 1) {
        turns = turns.slice(0, activeIndex + 1);
        current = null;
      }
      const messages = turns.slice(0, retryIndex >= 0 ? retryIndex : turns.length).filter(turn => turn.status === 'answer').slice(-6).flatMap(turn => [{ role: 'user', content: turn.question }, { role: 'assistant', content: turn.response.answer }]);
      const turn = { question, status: 'pending' }, language = I.language; if (retryIndex >= 0) turns.splice(retryIndex, 1, turn); else turns.push(turn);
      activeIndex = retryIndex >= 0 ? retryIndex : turns.length - 1;
      busy = true; submit.disabled = true; input.disabled = true; form.setAttribute('aria-busy', 'true'); questionError = ''; updateQuestion(); renderChat();
      window.scrollTo({ top: 0 });
      try {
        const response = await API.query(question, messages, language);
        if (turns[activeIndex] !== turn) return;
        turn.response = normalizeAnswer(response); turn.status = 'answer'; input.value = ''; persist();
      }
      catch (error) { turn.status = 'error'; turn.error = error; }
      finally {
        if (turns[activeIndex] === turn) {
          busy = false; submit.disabled = false; input.disabled = false; form.removeAttribute('aria-busy'); updateQuestion(); renderChat(); restartPlaceholder();
        }
      }
    }
    async function exportTurn(control, format, turn) {
      control.disabled = true; control.textContent = t('exporting');
      try { const blob = await API.exportAnswer(format, { title: t('exportTitle'), content: turn.response.answer, sources: turn.response.sources, question: turn.question }); downloadBlob(blob, `HS-RULE.${format}`); showToast('exported'); }
      catch (error) { showToast('', {}, error, 'export'); } finally { control.disabled = false; control.replaceChildren(icon('download'), document.createTextNode(t(format === 'pdf' ? 'exportPdf' : 'exportWord'))); }
    }
    function renderLibrary() {
      const target = $('#rules-list'), count = $('#library-count'); target.replaceChildren(); const filter = $('#chapter-filter'); filter.replaceChildren(); const all = node('option', '', t('allChapters')); all.value = 'all'; filter.append(all); chapters.forEach(chapter => { const option = node('option', '', chapter.name || t('unknown')); option.value = chapter.id; filter.append(option); }); filter.value = selectedChapter; filter.hidden = chapters.length < 2;
      if (libraryState === 'pending') { count.textContent = t('loadingList'); const block = node('div', 'table-state'); block.append(stateBlock(t('loadingList'), '', { pending: true })); target.append(block); return; }
      if (libraryState === 'error') { count.textContent = t('notLoaded'); const block = node('div', 'table-state'); block.append(errorBlock(libraryError, 'library', loadLibrary)); target.append(block); return; }
      if (libraryState !== 'loaded') { count.textContent = t('notLoaded'); return; }
      if (officialListing) {
        const snapshot = officialListing.snapshot;
        const status = !officialListing.available ? 'officialListUnavailable' : !snapshot ? 'snapshotUnknown' : snapshot.complete ? 'snapshotComplete' : 'snapshotPartial';
        target.append(node('p', 'library-note', t(status, { date: text(snapshot?.today) })));
      }
      if (uploadListing?.available === false) target.append(node('p', 'library-note', t('uploadsListUnavailable')));
      const term = $('#library-search').value.trim().toLocaleLowerCase(); const filtered = documents.filter(item => (selectedChapter === 'all' || item.chapterId === selectedChapter) && [item.title, item.filename, item.code, item.dept].join(' ').toLocaleLowerCase().includes(term)); count.textContent = t('countShowing', { shown: filtered.length, total: documents.length });
      if (filtered.length) target.append(documentTable(filtered, { sourceControl })); else { const block = node('div', 'table-state'); block.append(stateBlock(t(documents.length ? 'noMatches' : 'libraryEmpty'), t(documents.length ? 'noMatchesBody' : 'libraryEmptyBody'))); target.append(block); }
    }
    async function loadLibrary() {
      if (libraryState === 'pending') return; libraryState = 'pending'; $('#refresh-library').disabled = true; renderLibrary();
      try { const data = await API.rules(); if (!data || !Array.isArray(data.chapters)) throw new API.ServiceError('invalid_response', 502); officialListing = data.official; uploadListing = data.uploads; chapters = []; documents = []; data.chapters.forEach((chapter, index) => { if (!chapter || !Array.isArray(chapter.rules)) return; const id = String(index), name = text(chapter.chapter); chapters.push({ id, name }); chapter.rules.filter(item => item && typeof item === 'object').forEach(item => { const doc = normalizeDocument(item, name); if (doc.title || doc.filename) documents.push({ ...doc, chapterId: id }); }); }); if (!chapters.some(chapter => chapter.id === selectedChapter)) selectedChapter = 'all'; libraryState = 'loaded'; }
      catch (error) { libraryError = error; libraryState = 'error'; }
      finally { $('#refresh-library').disabled = false; renderLibrary(); }
    }
    function showView() { const library = location.hash === '#library'; $('#chat-view').hidden = library; $('#library-view').hidden = !library; $$('[data-nav]').forEach(link => { if (link.dataset.nav === (library ? 'library' : 'chat')) link.setAttribute('aria-current', 'page'); else link.removeAttribute('aria-current'); }); document.title = `${t(library ? 'libraryTitle' : 'askTitle')} · HS-RULE`; if (library) stopPlaceholder(); else restartPlaceholder(); if (library && libraryState === 'idle') loadLibrary(); }
    form.addEventListener('submit', event => { event.preventDefault(); sendQuestion(input.value); }); input.addEventListener('input', () => { questionError = ''; updateQuestion(); restartPlaceholder(); });
    input.addEventListener('keydown', event => { if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229 && (event.ctrlKey || event.metaKey || !coarsePointer.matches)) { event.preventDefault(); if (!busy) form.requestSubmit(); } });
    $('#new-question').addEventListener('click', newQuestion); $('#open-history').addEventListener('click', () => { renderHistory(); $('#history-dialog').showModal(); });
    $('.brand').addEventListener('click', event => { if (plainClick(event)) { event.preventDefault(); newQuestion(); } });
    document.addEventListener('keydown', event => { if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k' && !$$('dialog').some(dialog => dialog.open)) { event.preventDefault(); newQuestion(); } });
    $('#library-search').addEventListener('input', renderLibrary); $('#chapter-filter').addEventListener('change', event => { selectedChapter = event.target.value; renderLibrary(); $('#chapter-filter').focus({ preventScroll: true }); }); $('#refresh-library').addEventListener('click', loadLibrary); window.addEventListener('hashchange', () => { showView(); $('#main-content').focus({ preventScroll: true }); window.scrollTo({ top: 0 }); });
    refreshPage = () => { updateKeyboardHint(); renderExamples(); updateQuestion(); renderHistory(); renderChat(); renderLibrary(); showView(); }; refreshPage();
  }
  function initLogin() {
    const username = $('#username'), password = $('#password'), form = $('#login-form'), submit = $('#login-submit'); let busy = false, validationKey = '', failure = null;
    function render() { document.title = `${t('loginTitle')} · HS-RULE`; $('#toggle-password').setAttribute('aria-label', t(password.type === 'password' ? 'showPassword' : 'hidePassword')); $('span', submit).textContent = t(busy ? 'loggingIn' : 'login'); $('#login-error').hidden = !validationKey && !failure; $('#login-error').textContent = validationKey ? t(validationKey) : failure ? errorText(failure, 'login') : ''; }
    function fail(key, field) { validationKey = key; failure = null; if (field) { field.setAttribute('aria-invalid', 'true'); field.setAttribute('aria-describedby', 'login-error'); field.focus(); } render(); }
    $('#toggle-password').addEventListener('click', () => { const visible = password.type === 'password'; password.type = visible ? 'text' : 'password'; $('#toggle-password').setAttribute('aria-pressed', String(visible)); render(); });
    [username, password].forEach(field => field.addEventListener('input', () => { validationKey = ''; failure = null; field.removeAttribute('aria-invalid'); render(); }));
    form.addEventListener('submit', async event => {
      event.preventDefault(); if (busy) return; if (!username.value.trim()) { fail('usernameRequired', username); return; } if (!password.value) { fail('passwordRequired', password); return; }
      busy = true; validationKey = ''; failure = null; submit.disabled = true; form.setAttribute('aria-busy', 'true'); render();
      try { const response = await API.login(username.value.trim(), password.value); if (response?.success !== true || typeof response.token !== 'string' || !response.token) throw new API.ServiceError('invalid_credentials', 401); if (!API.saveToken(response.token)) { fail('tokenStorageError'); return; } password.value = ''; const next = new URLSearchParams(location.search).get('next'); location.href = route(['chat', 'library', 'upload'].includes(next) ? next : 'upload'); }
      catch (error) { failure = error; } finally { busy = false; submit.disabled = false; form.removeAttribute('aria-busy'); render(); }
    }); refreshPage = render; render();
  }
  function initManagement() {
    const fileInput = $('#upload-files'), startUpload = $('#start-upload'), deleteDialog = $('#delete-dialog'), sourceDialog = $('#conflict-source-dialog');
    let verified = false, documentState = API.authenticated() ? 'idle' : 'locked', documentError = null, documents = [], queue = [], selecting = false, uploading = false, uploadError = null, uploadErrorFilename = '', conflictFile = null, conflictBusy = false, conflictState = 'idle', conflictError = null, conflictData = null, deleting = false, deleteItem = null, deleteError = null;
    const nav = $('#admin-nav'), adminSections = $$('[data-admin-section]', nav), overview = $('#admin-overview');
    const adminPanels = new Map(adminSections.map(link => [link.dataset.adminSection, document.getElementById(link.dataset.adminSection)]));
    const ragControls = $('#rag-settings-controls'), ragSave = $('#save-rag-settings');
    const ragK = $('#rag-retrieval-k'), ragCosine = $('#rag-min-cosine'), ragTemperature = $('#rag-temperature');
    const ragStatus = $('#rag-settings-status'), ragRefresh = $('#refresh-rag-settings');
    const ragHistoryRefresh = $('#refresh-rag-history'), ragHistoryMore = $('#more-rag-history');
    const ragDefaults = { retrieval_k: 6, min_cosine: 0.25, temperature: 0 };
    const presetInputs = $$('[name="rag-preset"]', ragControls);
    const presets = new Map(presetInputs.map(control => [
      control.value, [$('[data-i18n]', control.parentNode).dataset.i18n, Number(control.dataset.k), Number(control.dataset.cosine)],
    ]));
    let ragSettings = null, ragLoading = false, ragSaving = false, ragError = null, ragStale = false;
    let ragHistory = null, ragHistoryLoading = false, ragHistoryError = null, ragHistoryDraft = null;
    let overviewLoading = false, overviewResult = null;
    const collectionStart = $('#start-collection-job'), collectionMessage = $('#collection-job-status');
    let collectionStatus, collectionError, collectionRequest, collectionTimer;
    let evalResult, evalError = null, evalLoading = false;
    const busy = () => uploading || selecting || conflictBusy || deleting || ragSaving;
    const activeAdminSection = () => adminSections.find(link => '#' + link.dataset.adminSection === location.hash)?.dataset.adminSection || 'stored-documents';

    const withinUnitRange = value => Number.isFinite(value) && value >= 0 && value <= 1;
    const readNumber = control => control.value === '' ? null : Number(control.value);
    const supportsTemperature = () => ragSettings?.capabilities.temperature === true;
    const ragDraft = () => ({ retrieval_k: readNumber(ragK), min_cosine: readNumber(ragCosine), temperature: supportsTemperature() ? readNumber(ragTemperature) : null });
    const validRagValues = (values, temperature) => Number.isInteger(values?.retrieval_k) && values.retrieval_k >= 1 && values.retrieval_k <= 12 &&
      withinUnitRange(values.min_cosine) && (temperature ? withinUnitRange(values.temperature) : values.temperature === null);
    function ragBase() {
      if (!ragSettings) return null;
      const values = ragSettings.saved ?? ragSettings.effective;
      return { ...values, temperature: supportsTemperature() ? values.temperature ?? ragSettings.effective.temperature : null };
    }
    function changedRagDraft() {
      const base = ragBase(), draft = ragDraft();
      return base && (draft.retrieval_k !== base.retrieval_k || draft.min_cosine !== base.min_cosine || draft.temperature !== base.temperature);
    }
    function setRagDraft(values) {
      ragK.value = String(values.retrieval_k); ragCosine.value = String(values.min_cosine);
      ragTemperature.value = values.temperature == null ? '' : String(values.temperature);
    }
    function checkedRagSettings(data) {
      const temperature = data?.capabilities?.temperature;
      if (typeof temperature !== 'boolean' || typeof data.pending !== 'boolean' ||
          !Number.isSafeInteger(data.revision) || !Number.isSafeInteger(data.effective_revision) ||
          data.revision < data.effective_revision || data.effective_revision < 0 ||
          !validRagValues(data.effective, temperature) ||
          (data.saved !== null && !validRagValues(data.saved, data.saved?.temperature !== null))) {
        throw new API.ServiceError('invalid_response', 502);
      }
      return data;
    }
    function showRagVersion(values, revision, unavailable = false) {
      return t('ragVersionValues', {
        revision, k: values.retrieval_k, cosine: values.min_cosine,
        temperature: values.temperature ?? t(unavailable ? 'ragTemperatureUnavailable' : 'unknown')
      });
    }
    function renderPresets(draft, valid) {
      const selected = [...presets].find(([, [, k, cosine]]) => k === draft.retrieval_k && cosine === draft.min_cosine);
      for (const control of presetInputs) {
        control.checked = control.value === selected?.[0];
        $('small', control.parentNode).textContent = t('ragPresetValues', control.dataset);
      }
      const effective = ragSettings?.effective;
      const unchanged = effective && draft.retrieval_k === effective.retrieval_k && draft.min_cosine === effective.min_cosine;
      $('#rag-preset-preview').textContent = effective && valid ? t(unchanged ? 'ragPresetCurrent' : 'ragPresetPreview', {
        preset: t(selected?.[1][0] ?? 'ragPresetCustom'),
        oldK: effective.retrieval_k, k: draft.retrieval_k,
        oldCosine: effective.min_cosine, cosine: draft.min_cosine,
      }) : '';
    }
    function renderRagSettings() {
      const draft = ragDraft(), base = ragBase();
      const ready = Boolean(ragSettings && !ragLoading && !ragSaving);
      const valid = validRagValues(draft, supportsTemperature());
      ragControls.disabled = !verified || !ready;
      ragTemperature.disabled = !supportsTemperature();
      renderPresets(draft, valid);
      ragRefresh.disabled = ragLoading || ragSaving || !verified;
      ragSave.disabled = !verified || !ready || ragStale || ragHistoryLoading || !valid || !changedRagDraft();
      ragSave.textContent = t(ragSaving ? 'ragSaving' : 'ragSave');
      for (const [prefix, key] of [['rag-retrieval-k', 'retrieval_k'], ['rag-min-cosine', 'min_cosine'], ['rag-temperature', 'temperature']]) {
        $('#' + prefix + '-value').textContent = draft[key] ?? '';
        $('#' + prefix + '-modified').hidden = !base || draft[key] === base[key];
      }
      $('#rag-settings-versions').hidden = !ragSettings;
      if (ragSettings) {
        $('#rag-effective').textContent = showRagVersion(ragSettings.effective, ragSettings.effective_revision, !supportsTemperature());
        $('#rag-saved').textContent = ragSettings.saved ? showRagVersion(ragSettings.saved, ragSettings.revision) : t('ragNoSaved');
      } else {
        $('#rag-effective').textContent = ''; $('#rag-saved').textContent = '';
      }
      if (ragError) ragStatus.textContent = errorText(ragError, 'rag-settings');
      else if (ragLoading || ragSaving) ragStatus.textContent = t(ragLoading ? 'ragLoading' : 'ragSaving');
      else if (ragSettings && !valid) ragStatus.textContent = t('ragInvalidValue');
      else if (ragSettings?.pending) ragStatus.textContent = t('ragSavedPending');
      else ragStatus.textContent = '';
      renderRagHistory();
    }
    function renderRagHistory() {
      const ready = Boolean(verified && ragSettings && !ragLoading && !ragSaving && !ragStale);
      ragHistoryRefresh.disabled = !ready || ragHistoryLoading;
      ragHistoryMore.hidden = !ragHistory?.next_before;
      ragHistoryMore.disabled = !ready || ragHistoryLoading;
      $('#rag-history-status').textContent = ragHistoryError ? errorText(ragHistoryError, 'rag-settings') :
        ragHistoryLoading ? t('ragLoading') : ragHistoryDraft ? t('ragHistoryDraft', { revision: ragHistoryDraft }) :
          ragHistory && !ragHistory.items.length ? t('ragHistoryEmpty') : '';
      const rows = (ragHistory?.items ?? []).map(item => {
        const row = node('li'), values = node('div');
        const date = node('time', '', new Date(item.updated_at).toLocaleString(I.language));
        date.dateTime = item.updated_at;
        values.append(node('strong', '', showRagVersion(item, item.revision)), date);
        const use = node('button', 'button', t('ragHistoryUse'));
        use.type = 'button';
        use.disabled = !ready || item.revision === ragSettings.revision;
        use.addEventListener('click', () => {
          setRagDraft({ ...item, temperature: supportsTemperature() ? item.temperature ?? ragBase().temperature : null });
          ragHistoryDraft = item.revision;
          renderRagSettings();
          ragK.focus();
        });
        row.append(values, use);
        return row;
      });
      $('#rag-history-items').replaceChildren(...rows);
    }
    async function loadRagHistory(before = null) {
      if (!verified || ragHistoryLoading || ragSaving) return;
      ragHistoryLoading = true; ragHistoryError = null; ragHistoryDraft = null; renderRagSettings();
      try {
        const data = await API.ragSettingsHistory(before);
        if (!verified) return;
        if (!Array.isArray(data?.items) || data.items.length > 10 || data.items.some(item =>
          !Number.isSafeInteger(item?.revision) || item.revision < 1 || typeof item.updated_at !== 'string' ||
          !Number.isFinite(Date.parse(item.updated_at)) || !validRagValues(item, item.temperature !== null)) ||
          (data.next_before !== null && (data.next_before !== data.items.at(-1)?.revision ||
            (before !== null && data.next_before >= before)))) throw new API.ServiceError('invalid_response', 502);
        ragHistory = { ...data, items: before ? [...ragHistory.items, ...data.items] : data.items };
      } catch (error) {
        if (!handleAuthError(error) && verified) ragHistoryError = error;
      } finally { ragHistoryLoading = false; renderRagSettings(); }
    }
    async function loadRagSettings() {
      if (!verified || ragLoading || ragSaving) return;
      const keepDraft = changedRagDraft(); ragLoading = true; ragError = null; renderRagSettings();
      try {
        const data = await API.ragSettings();
        if (!verified) return;
        ragSettings = checkedRagSettings(data); ragStale = false;
        if (!keepDraft) setRagDraft(ragBase());
        else if (supportsTemperature() && !ragTemperature.value) ragTemperature.value = String(ragBase().temperature);
      } catch (error) {
        if (!handleAuthError(error) && verified) { ragError = error; ragStale = true; }
      } finally { ragLoading = false; renderRagSettings(); renderEvaluation(); }
    }
    async function saveRagSettings() {
      if (ragSave.disabled || !verified || ragLoading || ragSaving || ragStale) return;
      const draft = ragDraft();
      if (!validRagValues(draft, supportsTemperature()) || !changedRagDraft()) return;
      ragSaving = true; ragError = null; renderRagSettings();
      try {
        const data = await API.saveRagSettings({ revision: ragSettings.revision, ...draft }, true);
        if (!verified) return;
        ragSettings = checkedRagSettings(data); setRagDraft(ragBase());
        ragHistory = null; ragHistoryDraft = null; ragHistoryError = null;
      } catch (error) {
        if (!handleAuthError(error) && verified) { ragError = error; ragStale = error.code === 'rag_settings_conflict'; }
      } finally { ragSaving = false; renderRagSettings(); }
    }
    for (const control of presetInputs) control.addEventListener('change', () => {
      if (ragControls.disabled || !control.checked) return;
      const [, retrieval_k, min_cosine] = presets.get(control.value);
      setRagDraft({ ...ragDraft(), retrieval_k, min_cosine });
      if (!ragStale) ragError = null;
      ragHistoryDraft = null;
      renderRagSettings();
    });
    for (const control of [ragK, ragCosine, ragTemperature]) control.addEventListener('input', () => {
      if (!ragStale) ragError = null;
      ragHistoryDraft = null;
      renderRagSettings();
    });
    $('#reset-rag-settings').addEventListener('click', () => {
      if (!ragSettings || ragLoading || ragSaving) return;
      ragHistoryDraft = null; setRagDraft(ragDefaults); renderRagSettings();
    });
    ragRefresh.addEventListener('click', loadRagSettings);
    ragSave.addEventListener('click', saveRagSettings);
    ragHistoryRefresh.addEventListener('click', () => loadRagHistory());
    ragHistoryMore.addEventListener('click', () => loadRagHistory(ragHistory?.next_before));

    const collectionActive = job => ['queued', 'running'].includes(job?.status);
    const collectionStates = {
      queued: 'collectionQueued', running: 'collectionRunning', succeeded: 'collectionSucceeded',
      partial: 'collectionPartial', failed: 'collectionFailed',
    };
    function renderCollectionJobs() {
      const job = collectionStatus?.latest;
      const online = collectionStatus?.worker_online === true;
      collectionStart.disabled = !verified || !online || !!collectionError || !!collectionRequest || collectionActive(job);
      const date = new Date(job?.finished_at || job?.started_at || job?.requested_at || '');
      const error = {
        collection_job_in_progress: 'collectionBusy', collection_worker_offline: 'collectionOffline',
      }[collectionError?.code];
      const jobError = { interrupted: 'collectionInterrupted', timeout: 'collectionTimeout' }[job?.error];
      const outcome = job && collectionStates[job.status] ? [
        t(jobError || collectionStates[job.status]),
        job.run_id && t('collectionRun', { id: job.run_id }),
        Number.isFinite(date.valueOf()) && date.toLocaleString(I.language),
        [job.targets, job.succeeded, job.failed].every(Number.isInteger) && t('collectionCounts', job),
      ] : [];
      const conditions = collectionRequest?.start ? t('collectionSending') : collectionError ? t(error || 'collectionUnavailable') :
        !collectionStatus ? t('overviewLoading') : !online ? t('collectionOffline') : !job ? t('collectionIdle') : '';
      const requestId = collectionError?.requestId && t('requestId', { id: collectionError.requestId });
      const copy = verified ? [conditions, ...outcome, requestId].filter(Boolean).join(' · ') : '';
      if (collectionMessage.textContent !== copy) collectionMessage.textContent = copy;
    }
    async function loadCollectionJobs(start = false) {
      if (!verified || collectionRequest || (start && collectionStart.disabled)) return;
      clearTimeout(collectionTimer);
      const request = { start }; collectionRequest = request;
      collectionError = null; renderCollectionJobs();
      try {
        const result = await (start ? API.startCollectionJob() : API.collectionJobs());
        if (collectionRequest === request) collectionStatus = result;
      } catch (error) {
        if (collectionRequest === request && !handleAuthError(error)) collectionError = error;
      } finally {
        if (collectionRequest === request) {
          collectionRequest = null; renderCollectionJobs();
          if (!overview.hidden && (collectionActive(collectionStatus?.latest) || collectionError?.code === 'collection_job_in_progress')) {
            collectionTimer = setTimeout(loadCollectionJobs, 5000);
          }
        }
      }
    }
    collectionStart.addEventListener('click', () => loadCollectionJobs(true));

    function renderAdminOverview() {
      $('#refresh-overview').disabled = !verified || overviewLoading;
      const official = overviewResult?.official, snapshot = official?.snapshot;
      const scopeKey = official?.available === false ? 'officialListUnavailable' : !snapshot ? 'snapshotUnknown' :
        snapshot.complete ? 'snapshotComplete' : 'snapshotPartial';
      const count = official?.available && Number.isSafeInteger(official.total) ? t('countDocuments', { count: official.total.toLocaleString(I.language) }) : '';
      const saved = snapshot?.saved_at ? new Date(snapshot.saved_at) : null;
      const timestamp = saved && Number.isFinite(saved.valueOf()) ? t('snapshotSaved', { date: saved.toLocaleString(I.language) }) : '';
      const ready = t(overviewResult?.readiness ?? 'unknown');
      const loading = overviewLoading ? t('overviewLoading') : '';
      const rows = [
        ['overviewCollection', loading || [t(scopeKey, { date: text(snapshot?.today) }), count, timestamp].filter(Boolean).join(' · ')],
        ['overviewOfficialStore', loading || t(official?.available === true ? 'overviewAvailable' : official?.available === false ? 'overviewUnavailable' : 'unknown')],
        ['overviewSearchReadiness', loading || ready],
        ['overviewDocumentStore', t(documentState === 'loaded' ? 'overviewAvailable' : documentState === 'error' ? 'overviewUnavailable' : 'unknown')],
        ['overviewEvaluation', t('overviewNotConnected')]
      ];
      const status = $('#admin-overview-status'); status.replaceChildren();
      for (const [label, value] of rows) {
        const item = node('div'); item.append(node('dt', '', t(label)), node('dd', '', value)); status.append(item);
      }
      renderCollectionJobs();
    }
    async function loadAdminOverview() {
      if (!verified || overviewLoading) return;
      overviewLoading = true; renderAdminOverview();
      try {
        const [rules, health] = await Promise.allSettled([API.rules(), API.readiness(), loadCollectionJobs()]);
        if (!verified) return;
        overviewResult = {
          official: rules.status === 'fulfilled' ? rules.value?.official : null,
          readiness: health.status === 'fulfilled' && health.value?.ok === true ? 'overviewReady' :
            health.reason?.code === 'not_ready' ? 'overviewNotReady' : 'unknown'
        };
      } finally { overviewLoading = false; renderAdminOverview(); }
    }
    $('#refresh-overview').addEventListener('click', loadAdminOverview);
    const caseLabels = new Map([
      ['term-structure', 'ragEvaluationTerm'], ['grade-table', 'ragEvaluationGrade'], ['course-limit', 'ragEvaluationCourse'],
    ]);
    function renderEvaluation() {
      $('#load-rag-evaluation').disabled = !verified || evalLoading;
      $('#run-rag-evaluation').disabled = !verified || !ragSettings || evalLoading;
      const panel = $('#rag-evaluation-result');
      panel.replaceChildren();
      panel.setAttribute('aria-busy', String(evalLoading));
      if (evalLoading) panel.append(node('p', '', t('ragLoading')));
      if (evalError) panel.append(node('p', '', evalError.code === 'rag_evaluation_snapshot_changed' ?
        t('ragEvaluationSnapshotChanged') : errorText(evalError, 'rag-settings')));
      if (evalResult === null && !evalLoading && !evalError) panel.append(node('p', '', t('ragEvaluationEmpty')));
      if (!evalResult) return;
      panel.append(node('p', '', t('ragEvaluationVersion', {
        revision: evalResult.settings_revision, snapshot: evalResult.snapshot_id, index: evalResult.index_run_id,
      })), node('p', 'form-hint', new Date(evalResult.ran_at).toLocaleString(I.language)));
      const rows = node('ul');
      for (const item of evalResult.cases) {
        rows.append(node('li', '', t(caseLabels.get(item.id)) + ' · ' + t(item.rank === null ? 'ragEvaluationMiss' : 'ragEvaluationRank', {
          article: item.article, rank: item.rank, ms: item.elapsed_ms,
        })));
      }
      panel.append(rows);
    }
    async function loadEvaluation(run) {
      if (!verified || evalLoading) return;
      evalLoading = true; evalError = null; renderEvaluation();
      try {
        const data = await API.ragEvaluation(run);
        if (!verified) return;
        if (data !== null && (data?.profile !== 'official-retrieval-smoke-v1' ||
          !Number.isSafeInteger(data.settings_revision) || data.settings_revision < 0 ||
          typeof data.snapshot_id !== 'string' || !Number.isSafeInteger(data.index_run_id) || data.index_run_id < 1 ||
          !Number.isFinite(Date.parse(data.ran_at)) ||
          !Array.isArray(data.cases) || data.cases.length > caseLabels.size || data.cases.some(item =>
            !caseLabels.has(item?.id) || typeof item.article !== 'string' || !Number.isSafeInteger(item.elapsed_ms) ||
            (item.rank !== null && (!Number.isSafeInteger(item.rank) || item.rank < 1))))) {
          throw new API.ServiceError('invalid_response', 502);
        }
        evalResult = data;
      } catch (error) {
        if (!handleAuthError(error) && verified) evalError = error;
      } finally { evalLoading = false; renderEvaluation(); }
    }
    $('#load-rag-evaluation').addEventListener('click', () => loadEvaluation(false));
    $('#run-rag-evaluation').addEventListener('click', () => loadEvaluation(true));
    function updateAdminNavigation(focus = false) {
      const section = activeAdminSection();
      nav.hidden = !verified;
      for (const [name, panel] of adminPanels) panel.hidden = !verified || name !== section;
      for (const link of adminSections) {
        if (link.dataset.adminSection === section) link.setAttribute('aria-current', 'location');
        else link.removeAttribute('aria-current');
      }
      renderRagSettings(); renderAdminOverview(); renderEvaluation();
      if (section !== 'admin-overview') clearTimeout(collectionTimer);
      if (!verified) return;
      if (focus) {
        adminPanels.get(section).focus({ preventScroll: true });
        window.scrollTo({ top: 0 });
      }
      if (section === 'rag-settings' && !ragSettings && !ragError) return loadRagSettings();
      if (section === 'admin-overview' && !overviewResult) return loadAdminOverview();
      if (section === 'admin-overview' && focus) return loadCollectionJobs();
    }
    window.addEventListener('hashchange', () => updateAdminNavigation(true));

    function renderAuth() {
      const hasToken = API.authenticated(); $('#auth-bar').hidden = verified;
      $('#auth-message').textContent = documentError ? errorText(documentError, 'management') : t(hasToken ? 'managementChecking' : 'adminRequired'); $('a', $('#auth-bar')).hidden = hasToken;
      $('#upload-controls').disabled = !verified || uploading || selecting; $('#conflict-controls').disabled = !verified || conflictBusy;
      $('#refresh-uploaded').disabled = !hasToken || documentState === 'pending'; startUpload.disabled = !verified || uploading || selecting || !queue.some(item => ['queued', 'failed'].includes(item.state)); $('#start-conflict').disabled = !verified || conflictBusy || !conflictFile;
      $('#upload-title').disabled = queue.length > 1 || !verified || uploading || selecting; $('#upload-title-hint').textContent = t(queue.length > 1 ? 'multipleTitleHint' : 'visibilityHint');
      $('span', startUpload).textContent = t(uploading ? 'storing' : 'storePdfs'); $('#conflict-file-name').textContent = conflictFile ? conflictFile.name : t('noFileSelected'); updateAdminNavigation(); updateAccount();
    }
    function clearSession(error = null) {
      API.clearToken(); verified = false; documentError = error; documentState = 'locked'; documents = []; queue = [];
      conflictFile = null; conflictState = 'idle'; conflictData = null; conflictError = null; uploadError = null; deleteItem = null;
      fileInput.value = ''; $('#upload-title').value = ''; $('#upload-visibility').value = 'private'; $('#conflict-file').value = '';
      ragSettings = null; ragError = null; ragStale = false; overviewResult = null; setRagDraft(ragDefaults);
      ragHistory = null; ragHistoryDraft = null; ragHistoryError = null;
      clearTimeout(collectionTimer); collectionStatus = collectionError = collectionRequest = null;
      $('#delete-filename').textContent = ''; deleteError = null;
      evalResult = undefined; evalError = null;
      if (deleteDialog.open) deleteDialog.close();
      if (sourceDialog.open) sourceDialog.close();
      renderAll();
    }
    function handleAuthError(error) {
      if (![401, 403].includes(error?.status)) return false;
      clearSession(error); return true;
    }
    function renderDocuments() {
      const target = $('#uploaded-list'); target.replaceChildren(); const count = $('#uploaded-count');
      if (documentState === 'locked') { count.textContent = '—'; const block = node('div', 'table-state'); block.append(stateBlock(t('documentsLocked'))); target.append(block); return; }
      if (documentState === 'pending' || documentState === 'idle') { count.textContent = '—'; const block = node('div', 'table-state'); block.append(stateBlock(t('loadingList'), '', { pending: true })); target.append(block); return; }
      if (documentState === 'error') { count.textContent = '—'; const block = node('div', 'table-state'); block.append(errorBlock(documentError, 'management')); target.append(block); return; }
      const term = $('#document-search').value.trim().toLocaleLowerCase(), visibility = $('#visibility-filter').value;
      const filtered = documents.filter(item => `${item.title} ${item.filename}`.toLocaleLowerCase().includes(term) && (visibility === 'all' || item.visibility === visibility)); count.textContent = t('countShowing', { shown: filtered.length, total: documents.length });
      if (filtered.length) target.append(documentTable(filtered, { admin: true, onDelete: openDelete })); else { const block = node('div', 'table-state'); block.append(stateBlock(t(documents.length ? 'noMatches' : 'storedEmpty'), t(documents.length ? 'noMatchesBody' : 'storedEmptyBody'))); target.append(block); }
    }
    async function loadDocuments() {
      if (!API.authenticated() || documentState === 'pending') return; documentState = 'pending'; documentError = null; renderAuth(); renderDocuments();
      try { const data = await API.uploaded(); if (!API.authenticated()) return; if (!data || !Array.isArray(data.rules)) throw new API.ServiceError('invalid_response', 502); documents = data.rules.filter(item => item && typeof item === 'object').map(item => normalizeDocument(item)).filter(item => item.title || item.filename); verified = true; documentState = 'loaded'; }
      catch (error) { if (!handleAuthError(error)) { documentError = error; documentState = 'error'; } }
      finally { renderAuth(); renderDocuments(); }
    }
    function renderQueue() {
      const target = $('#upload-queue'); target.replaceChildren(); $('#queue-count').textContent = queue.length ? t('filesSelected', { count: queue.length }) : t('noFilesSelected');
      queue.forEach((item, index) => { const row = node('div', 'queue-row'); row.setAttribute('data-od-id', `upload-file-${index + 1}`); const heading = node('div', 'queue-heading'); heading.append(icon('file'), node('strong', '', item.file.name)); if (!uploading && !selecting) { const remove = button('', 'icon-button', () => { queue.splice(index, 1); renderQueue(); renderAuth(); }); remove.setAttribute('aria-label', t('removeSelection', { filename: item.file.name })); remove.append(icon('x')); heading.append(remove); }
        const meta = node('div', 'queue-meta'); meta.append(node('span', '', `${(item.file.size / 1048576).toLocaleString(I.language, { maximumFractionDigits: 2 })} MiB`));
        const label = item.state === 'uploading' ? item.progress === null ? t('fileTransferring') : item.progress >= 100 ? t('fileProcessing') : t('fileTransfer', { percent: item.progress }) : item.state === 'failed' ? errorText(item.error, 'upload') : t(item.state === 'stored' ? 'fileStored' : 'fileQueued'); meta.append(node('span', item.state === 'failed' ? 'error' : '', label)); row.append(heading, meta);
        if (item.state === 'uploading') { const progress = node('progress', 'queue-progress'); progress.max = 100; if (item.progress !== null) progress.value = item.progress; progress.setAttribute('aria-label', t('fileProgress', { filename: item.file.name })); row.append(progress); } target.append(row);
      }); $('#upload-error').hidden = !uploadError; $('#upload-error').textContent = uploadError ? `${uploadErrorFilename ? `${uploadErrorFilename}: ` : ''}${errorText(uploadError, 'upload')}` : '';
    }
    async function addFiles(files) {
      if (!verified || uploading || selecting) return; selecting = true; uploadError = null; renderAuth();
      for (const file of files) { try { await API.validatePDF(file); if (!verified) break; if (queue.some(item => item.file.name === file.name && item.file.size === file.size && item.file.lastModified === file.lastModified)) { showToast('fileDuplicateSelection'); continue; } queue.push({ file, state: 'queued', progress: null }); } catch (error) { uploadError = error; uploadErrorFilename = file.name; } }
      fileInput.value = ''; selecting = false; renderQueue(); renderAuth();
    }
    $('#choose-upload-files').addEventListener('click', () => fileInput.click()); fileInput.addEventListener('change', () => addFiles([...fileInput.files]));
    const dropzone = $('#dropzone'); ['dragenter', 'dragover'].forEach(name => dropzone.addEventListener(name, event => { event.preventDefault(); if (verified && !uploading && !selecting) dropzone.classList.add('is-dragging'); })); ['dragleave', 'drop'].forEach(name => dropzone.addEventListener(name, event => { event.preventDefault(); dropzone.classList.remove('is-dragging'); if (name === 'drop') addFiles([...event.dataTransfer.files]); }));
    startUpload.addEventListener('click', async () => {
      if (!verified || uploading || selecting) return; const pending = queue.filter(item => ['queued', 'failed'].includes(item.state)); if (!pending.length) return;
      const visibility = $('#upload-visibility').value === 'public' ? 'public' : 'private', title = queue.length === 1 ? $('#upload-title').value.trim() : ''; uploading = true; uploadError = null; renderAuth(); renderQueue(); let stored = 0;
      for (const item of pending) { item.state = 'uploading'; item.progress = null; renderQueue(); try { await API.upload(item.file, { title, visibility, onProgress: percent => { item.progress = percent; renderQueue(); } }); item.state = 'stored'; stored++; } catch (error) { item.state = 'failed'; item.error = error; if (handleAuthError(error)) break; } renderQueue(); }
      uploading = false; renderQueue(); renderAuth(); if (stored) { showToast('storedToast', { count: stored }); await loadDocuments(); }
    });
    function openDelete(item) { if (!verified || busy()) { showToast('finishTask'); return; } if (!item.id || !item.filename) { showToast('', {}, new API.ServiceError('invalid_document_id'), 'delete'); return; } deleteItem = item; deleteError = null; $('#delete-filename').textContent = item.filename; renderDelete(); deleteDialog.showModal(); $('#cancel-delete').focus(); }
    function renderDelete() { $('#delete-error').hidden = !deleteError; $('#delete-error').textContent = deleteError ? errorText(deleteError, 'delete') : ''; $('#confirm-delete').textContent = t(deleting ? 'deleting' : 'deleteDocument'); $('#confirm-delete').disabled = deleting; $('#cancel-delete').disabled = deleting; }
    $('#cancel-delete').addEventListener('click', () => { if (!deleting) deleteDialog.close(); }); deleteDialog.addEventListener('cancel', event => { if (deleting) event.preventDefault(); });
    $('#confirm-delete').addEventListener('click', async () => { if (deleting || !deleteItem) return; deleting = true; deleteError = null; renderDelete(); try { await API.removeUploaded(deleteItem.id); deleteDialog.close(); showToast('deleted'); await loadDocuments(); } catch (error) { if (handleAuthError(error)) deleteDialog.close(); else deleteError = error; } finally { deleting = false; renderDelete(); } });
    $('#choose-conflict-file').addEventListener('click', () => $('#conflict-file').click());
    $('#conflict-file').addEventListener('change', async event => { const file = event.target.files[0]; if (!file || !verified || conflictBusy) return; try { await API.validatePDF(file); if (!verified) return; conflictFile = file; conflictState = 'idle'; conflictData = null; conflictError = null; } catch (error) { showToast('', {}, error, 'conflict'); event.target.value = ''; } renderAuth(); renderConflict(); });
    const sourceText = $('#conflict-source-text'), sourceTitle = $('#conflict-source-title');
    let sourceRequest;
    sourceDialog.addEventListener('close', () => { sourceRequest = null; sourceTitle.textContent = ''; sourceText.replaceChildren(); });
    async function readConflictSource(evidence, path) {
      if (!verified) return;
      const request = {}; sourceRequest = request;
      sourceTitle.textContent = `${evidence.title} · ${officialPosition(evidence)}`;
      sourceText.replaceChildren(stateBlock(t('loadingSource'), '', { pending: true }));
      if (!sourceDialog.open) sourceDialog.showModal();
      try {
        const data = await API.conflictSource(path);
        if (!verified || sourceRequest !== request) return;
        if (typeof data?.text !== 'string' || !data.text.trim()) throw new API.ServiceError('invalid_response', 502);
        const revision = !evidence.article || path === evidence.revision_api_url;
        const excerpt = revision ? Array.from(data.text).slice(evidence.start, evidence.end).join('') : data.text;
        if (!excerpt.trim()) throw new API.ServiceError('invalid_response', 502);
        sourceText.replaceChildren(node('p', 'source-excerpt', excerpt));
      } catch (error) {
        if (handleAuthError(error) || sourceRequest !== request) return;
        sourceText.replaceChildren(errorBlock(error, 'official', () => readConflictSource(evidence, path)));
      }
    }
    function renderConflictEvidence(evidence) {
      const block = node('div', 'conflict-evidence');
      if (!evidence || !validOfficialCitation(evidence)) {
        block.append(node('p', 'reference-note', t('conflictEvidenceUnavailable'))); return block;
      }
      block.append(node('p', '', `${evidence.title} · ${officialPosition(evidence)} · ${revisionLabel(evidence)}`));
      if (evidence.regulation_excerpt) block.append(node('p', 'evidence-label', t('regulationExcerpt')), node('blockquote', 'source-excerpt', evidence.regulation_excerpt));
      if (evidence.document_excerpt) block.append(node('p', 'evidence-label', t('documentExcerpt', { passage: text(evidence.document_passage) })), node('blockquote', 'source-excerpt', evidence.document_excerpt));
      block.append(officialLinks(evidence, (path, label) => {
        const link = externalLink(path, label);
        link.addEventListener('click', event => {
          if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          event.preventDefault(); return readConflictSource(evidence, path);
        });
        return link;
      }));
      return block;
    }
    function renderConflict() {
      const target = $('#conflict-results'); target.replaceChildren(); target.hidden = conflictState === 'idle'; target.setAttribute('aria-busy', String(conflictBusy)); if (conflictState === 'idle') return;
      if (conflictState === 'pending') { target.append(stateBlock(t('conflictPending'), t('conflictPendingBody'), { pending: true })); return; }
      if (conflictState === 'error') { target.append(errorBlock(conflictError, 'conflict', verified ? runConflict : null)); return; }
      target.append(node('h2', '', t('conflictResult')), node('p', 'reference-note', `${conflictFile.name} · ${t('conflictReviewNote')}`),
        conflictScope(conflictData.scope), node('p', 'conflict-summary', conflictData.summary));
      if (!conflictData.conflicts.length) target.append(node('p', 'reference-note', t('noConflicts')));
      conflictData.conflicts.filter(item => item && typeof item === 'object').forEach((item, index) => {
        const block = node('article', 'conflict-item'); block.setAttribute('data-od-id', `conflict-result-${index + 1}`);
        const heading = node('h3', '', [text(item.regulation), text(item.article)].filter(Boolean).join(' · ') || t('reviewItem'));
        const severity = text(item.severity).toLowerCase();
        const level = { high: 'priorityHigh', critical: 'priorityHigh', 높음: 'priorityHigh', medium: 'priorityMedium', 보통: 'priorityMedium', low: 'priorityLow', 낮음: 'priorityLow' };
        const priority = level[severity] || 'priorityUnknown';
        heading.append(node('span', `status-label${priority === 'priorityHigh' ? ' error' : ' warning'}`, t('priority', { level: t(priority) })));
        block.append(heading, node('p', '', text(item.issue)), renderConflictEvidence(item.evidence)); target.append(block);
      });
      const legacy = typeof conflictData.recommendations === 'string' ? conflictData.recommendations.split('\n') : conflictData.recommendations;
      const recommendations = (conflictData.recommendation_details ?? (Array.isArray(legacy) ? legacy.map(value => ({ text: value })) : [])).filter(item => typeof item?.text === 'string' && item.text.trim());
      if (recommendations.length) {
        const list = node('ul', 'conflict-recommendations');
        for (const item of recommendations) {
          const row = node('li', 'conflict-item'); row.append(node('p', '', item.text), renderConflictEvidence(item.evidence)); list.append(row);
        }
        target.append(node('h3', '', t('recommendations')), list);
      }
    }
    async function runConflict() {
      if (!verified || conflictBusy || !conflictFile) return;
      conflictBusy = true; conflictState = 'pending'; conflictError = null; renderAuth(); renderConflict();
      try {
        const data = await API.conflict(conflictFile, I.language);
        if (!verified) return;
        if (!data || typeof data.summary !== 'string' || !Array.isArray(data.conflicts) ||
            (data.recommendation_details != null && !Array.isArray(data.recommendation_details))) throw new API.ServiceError('invalid_response', 502);
        conflictData = data; conflictState = 'loaded';
      } catch (error) {
        if (!handleAuthError(error) && verified) { conflictError = error; conflictState = 'error'; }
      } finally { conflictBusy = false; renderAuth(); renderConflict(); }
    }
    $('#start-conflict').addEventListener('click', runConflict);
    $$('[data-account]').forEach(link => link.addEventListener('click', event => { if (!API.authenticated()) return; event.preventDefault(); if (busy()) { showToast('finishTask'); return; } clearSession(); showToast('loggedOut'); }));
    $('#document-search').addEventListener('input', renderDocuments); $('#visibility-filter').addEventListener('change', renderDocuments); $('#refresh-uploaded').addEventListener('click', loadDocuments); window.addEventListener('hsrule:auth-failure', event => handleAuthError(event.detail));
    function renderAll() { document.title = `${t('documentsTitle')} · HS-RULE`; renderAuth(); renderDocuments(); renderQueue(); renderConflict(); renderDelete(); }
    refreshPage = renderAll; renderAll(); if (API.authenticated()) loadDocuments();
  }
  setupShell(); if (page === 'workspace') initWorkspace(); if (page === 'login') initLogin(); if (page === 'upload') initManagement();
})();
