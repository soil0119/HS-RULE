/* Optional Node + Python verification. DOM model and mocked network; does not assert browser pixel layout. */
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const { File } = require('node:buffer');
const project = require('node:path').resolve(__dirname, '..');
const fixture = name => JSON.parse(fs.readFileSync(`${project}/../../tests/fixtures/contracts/${name}.json`, 'utf8'));
const trees = JSON.parse(require('node:child_process').execFileSync('python3', [require('node:path').join(__dirname, 'html-tree.py'), project], { encoding: 'utf8' }));
let checks = 0;
function ok(value, message) { assert.ok(value, message); checks++; }
class Elem {
  get isConnected(){return !!this.closest('html');}
  constructor(tag, attrs = {}, children = []) { this.tagName=tag.toUpperCase(); this.attrs={...attrs}; this.children=[]; this.listeners={}; this.value=this.tagName==='INPUT'?(attrs.value??''):''; this.disabled='disabled' in attrs; this.hidden='hidden' in attrs; this.open=false; this.files=[]; children.forEach(child=>this.append(child)); }
  get className(){ return this.attrs.class || ''; } set className(value){ this.attrs.class=value; }
  get classList(){ const self=this; return { contains(value){ return self.className.split(' ').includes(value); }, add(value){ if(!this.contains(value)) self.className+=' '+value; }, remove(value){self.className=self.className.split(' ').filter(x=>x!==value).join(' ');},toggle(value,force){let on=force??!this.contains(value);on?this.add(value):this.remove(value);return on;} }; }
  get dataset(){ const self=this; return new Proxy({}, {get:(_,key)=>self.attrs['data-'+key.replace(/[A-Z]/g,x=>'-'+x.toLowerCase())],set:(_,key,value)=>{self.attrs['data-'+key.replace(/[A-Z]/g,x=>'-'+x.toLowerCase())]=String(value);return true;}}); }
  setAttribute(key,value){ this.attrs[key]=String(value); } getAttribute(key){ return this.attrs[key]??null; } removeAttribute(key){delete this.attrs[key];}
  get type(){return this.attrs.type||'';} set type(value){this.attrs.type=value;}
  get textContent(){return this.tagName==='#TEXT'?this.value:this.children.map(child=>child.textContent).join('');}
  set textContent(value){if(this.tagName==='#TEXT'){this.value=String(value);return;} this.replaceChildren(new TextNode(String(value)));}
  append(...children){for(let child of children){if(typeof child==='string')child=new TextNode(child);if(child.parentNode)child.remove();child.parentNode=this;this.children.push(child);}}
  prepend(...children){for(let child of children.reverse()){if(typeof child==='string')child=new TextNode(child);if(child.parentNode)child.remove();child.parentNode=this;this.children.unshift(child);}}
  replaceChildren(...children){this.children.forEach(child=>child.parentNode=null);this.children=[];this.append(...children);}
  remove(){if(this.parentNode)this.parentNode.children=this.parentNode.children.filter(child=>child!==this);this.parentNode=null;}
  matchesSimple(selector){if(selector.startsWith('#'))return this.attrs.id===selector.slice(1);if(selector.startsWith('.'))return this.classList.contains(selector.slice(1));let attr=selector.match(/^\[([^=\]]+)(?:="?([^"\]]+)"?)?\]$/);if(attr)return attr[1] in this.attrs&&(attr[2]===undefined||this.attrs[attr[1]]===attr[2]);return this.tagName.toLowerCase()===selector.toLowerCase();}
  matches(selector){let parts=selector.trim().split(/\s+/);if(!this.matchesSimple(parts.pop()))return false;let parent=this.parentNode;while(parts.length){let part=parts.pop();while(parent&&!parent.matchesSimple(part))parent=parent.parentNode;if(!parent)return false;parent=parent.parentNode;}return true;}
  querySelectorAll(selector){let choices=selector.split(',');let result=[];const walk=(parent)=>{for(let child of parent.children){if(child.tagName!=='#TEXT'){if(choices.some(s=>child.matches(s)))result.push(child);walk(child);}}};walk(this);return result;}
  querySelector(selector){return this.querySelectorAll(selector)[0]||null;}
  addEventListener(type,handler){(this.listeners[type]??=[]).push(handler);}
  async emit(type,props={}){const event={target:this,preventDefault(){this.defaultPrevented=true;},...props};for(let handler of this.listeners[type]||[])await handler(event);return event;}
  closest(selector){let e=this;while(e){if(e.matches(selector))return e;e=e.parentNode;}return null;} click(){return this.emit('click');} focus(){this.ownerDocument.activeElement=this;} requestSubmit(){return this.emit('submit');}
  showModal(){this.open=true;} close(){this.open=false;this.emit('close');}
}
class TextNode extends Elem {constructor(value){super('#text');this.value=value;}}
function build(tree){if(typeof tree==='string')return new TextNode(tree);const e=new Elem(tree.tag,tree.attrs,tree.children.map(build));if(tree.tag==='option')e.value=tree.attrs.value??e.textContent;if(tree.tag==='select'){const options=e.querySelectorAll('option');e.value=(options.find(x=>'selected' in x.attrs)||options[0])?.value||'';}return e;}
function assignDocument(element,document){element.ownerDocument=document;element.children.forEach(child=>assignDocument(child,document));}
function environment(filename='index.html',width=1440,entries={},options={}) {
  const document=build(trees[filename]);document.body=document.querySelector('body');document.documentElement=document.querySelector('html');document.getElementById=id=>document.querySelector('#'+id);document.fonts={load:async()=>[{family:'SUIT Variable'}],check:()=>true};document.createElement=tag=>{let e=new Elem(tag);e.ownerDocument=document;return e;};document.createElementNS=(_,tag)=>document.createElement(tag);document.createTextNode=value=>{let e=new TextNode(value);e.ownerDocument=document;return e;};assignDocument(document,document);
  const memory=new Map(Object.entries(entries)), fetchCalls=[],responses=[],xhrCalls=[],xhrResponses=[],opened=[],timers=new Map();let timerId=0;
  class XHR {constructor(){this.upload={};this.headers={};}open(method,path){this.method=method;this.path=path;}setRequestHeader(key,value){this.headers[key]=value;}getResponseHeader(){return this.contentType||'application/json';}send(body){xhrCalls.push({method:this.method,path:this.path,headers:this.headers,body});queueMicrotask(()=>{const response=xhrResponses.shift()||{status:200,data:{success:true,document:{id:'a'.repeat(32),status:'stored'}}};if(response.defer){response.defer(this);return;}this.status=response.status;this.contentType=response.type;this.responseText=JSON.stringify(response.data);this.upload.onprogress?.({lengthComputable:true,loaded:1,total:2});this.upload.onprogress?.({lengthComputable:true,loaded:2,total:2});this.onload();});}}
  const listeners={};const location={pathname:'/'+filename,protocol:'https:',origin:'https://hs-rule.test',href:'https://hs-rule.test/'+filename,hash:'',search:''};
  const context={document,location,navigator:{platform:'MacIntel'},console,URL,URLSearchParams,FormData,File,Blob,Response,AbortController,CustomEvent:class{constructor(type,options){this.type=type;this.detail=options?.detail;}},XMLHttpRequest:XHR,crypto:require('node:crypto').webcrypto,
    localStorage:{getItem:key=>memory.get(key)??null,setItem:(key,value)=>memory.set(key,String(value)),removeItem:key=>memory.delete(key)},
    matchMedia:query=>({matches:query.includes('reduced-motion')?!!options.reducedMotion:query.includes('760px')?width<=760:query.includes('coarse')?width<=760:false,addEventListener(){}}),
    setTimeout:(callback,delay=0)=>{const id=++timerId;timers.set(id,{callback,delay});return id;},clearTimeout:id=>timers.delete(id),addEventListener(type,callback){(listeners[type]??=[]).push(callback);},dispatchEvent(event){for(const handler of listeners[event.type]||[])handler(event);return true;},open(url){const p={location:{href:url},opener:null,closed:false,close(){this.closed=true;}};opened.push(p);return p;},
    scrollTo(options){this.scrollPosition=options;},
    fetch:async(path,options={})=>{fetchCalls.push({path,...options});const response=responses.shift();if(response instanceof Error)throw response;if(typeof response==='function')return response();return response||new Response('Unavailable',{status:503});}
  };
  context.window=context;const scope=vm.createContext(context);vm.runInContext(fs.readFileSync(project+'/i18n.js','utf8'),scope);vm.runInContext(fs.readFileSync(project+'/api.js','utf8'),scope);
  return {context,scope,document,memory,fetchCalls,responses,xhrCalls,xhrResponses,opened,stepTimer(maxDelay=Infinity){const entry=Array.from(timers.entries()).find(([,timer])=>timer.delay<=maxDelay);if(!entry)return false;timers.delete(entry[0]);entry[1].callback();return true;},$:selector=>document.querySelector(selector),all:selector=>document.querySelectorAll(selector),boot(){vm.runInContext(fs.readFileSync(project+'/app.js','utf8'),scope);},async windowEvent(type){for(const callback of listeners[type]||[])await callback();}};
}
const json=(data,status=200)=>new Response(JSON.stringify(data),{status,headers:{'Content-Type':'application/json'}});
const pdf=(name='test.pdf',size=32,type='application/pdf')=>new File([Buffer.concat([Buffer.from('%PDF-1.7\n'),Buffer.alloc(Math.max(0,size-9))])],name,{type});
const pdfResponse=()=>new Response('%PDF-1.7\nverification',{headers:{'Content-Type':'application/pdf'}});
const idA='a'.repeat(32),idB='b'.repeat(32);
const metadata=(id=idA,filename='원본 규정.pdf',visibility='private')=>({id,title:'원본 제목',name:'원본 제목',filename,page_count:9,visibility,status:'stored',index_status:'not_connected',warnings:[],url:'/documents/'+id+'/file'});
const answer=()=>({answer:'실제 응답 검증용 원문\n<img src=x onerror=alert(1)>',sources:[{document_id:idA,page_start:2,page_end:4,title:'원본 제목',url:'/documents/'+idA+'/file',score:0.84}],found:true,followups:['원본 언어의 후속 질문']});
const flush=async()=>{for(let i=0;i<12;i++)await new Promise(resolve=>setImmediate(resolve));};
async function checkOfficialSources() {
  for (const [width, language] of [[1440, 'ko'], [390, 'en']]) {
    const response = fixture('official_query');
    const pdfSource = { kind: 'pdf', ...answer().sources[0], url: `/documents/${idA}/file#page=2` };
    const revision = { ...response.sources[0], article: null, start: 0, end: 9, api_url: response.sources[0].revision_api_url, revision_api_url: null };
    response.sources.push(pdfSource, revision);
    const view = environment('index.html', width, { hsu_language: language, hsu_token: 'test-only-session' });
    const citation = response.sources[0];
    const dialog = view.$('#official-source-dialog'), title = view.$('#official-source-title');
    const body = view.$('#official-source-text'), close = view.$('#close-official-source');
    const university = 'https://rule.hansung.ac.kr/lmxsrv/law/lawFullView.do?SEQ=20&SEQ_HISTORY=1647';
    const article = fixture('official_article');
    Object.assign(article.revision, { revision_id: '20:1647', history: 1647, effective_date: '2026-11-01', official_url: university, api_url: '/official/regulations/20/revisions/1647' });
    Object.assign(article.article, { label: '제1조', heading: '제1조 (목적)', api_url: citation.api_url, start: citation.start - 1 });
    article.text = '<img src=x>조문 원문\n두 번째 줄';
    const addendum = { ...article, article: { ...article.article, start: response.sources[1].start, api_url: response.sources[1].api_url }, text: '부칙 원문' };
    view.boot(); view.$('#question-input').value = '학칙 확인'; view.responses.push(json(response), json(article), json(addendum));
    await view.$('#question-form').emit('submit'); await flush();
    const first = view.$('[data-od-id="reference-1"]');
    ok(view.all('.related-article').length === 2 && !view.$('.related-articles img'), 'only official articles appear in the related section');
    ok(view.$('.related-article-quote').textContent === 'img src=x>조문 원문 두 번째 줄', 'related excerpt uses the cited offset and stays plain text');
    ok(first.textContent.includes('제1조') && first.textContent.includes('20:1647') && !/쪽|Page/.test(first.textContent), 'official citation identifies the article and revision without pages');
    ok(view.$('[data-od-id="reference-3"]').textContent.includes(language === 'ko' ? '2–4쪽' : 'pp. 2–4'), 'PDF and official citations are distinguished');

    const citationControl = view.$('.answer-citations button'), articleControl = first.querySelector('button');
    ok(citationControl?.textContent.includes('제1조'), 'chat article is an in-app reader button');
    ok(first.querySelector('a').href === university && first.querySelector('a').getAttribute('rel') === 'noopener noreferrer', 'university source uses an isolated tab');
    ok(articleControl?.textContent.includes(language === 'ko' ? '조문 원문' : 'Article text'), 'evidence article is a localized reader button');
    let respond;
    view.responses.push(() => new Promise(resolve => { respond = resolve; }));
    citationControl.focus();
    const opening = citationControl.click(); await flush();
    ok(dialog.open && view.document.activeElement === close && body.querySelector('[role="status"]')?.textContent.includes(language === 'ko' ? '불러오는 중' : 'Loading'), 'reader opens with localized loading and keyboard focus');
    ok(dialog.querySelector('a').href === university && view.opened.length === 0, 'loading reader keeps the verified university source without a raw JSON tab');
    respond(json({ code: 'official_article_not_found', request_id: 'test-article' }, 404)); await opening;
    ok(body.querySelector('[role="alert"]')?.textContent.includes('test-article'), 'lookup error is announced with its request ID');
    const retry = body.querySelector('button');
    ok(retry?.textContent === (language === 'ko' ? '다시 시도' : 'Try again'), 'failed lookup offers localized retry');
    view.responses.push(json(article)); await retry.click();
    ok(title.textContent.includes('제1조') && title.textContent.includes('한성대학교 학칙') && body.textContent === article.text && !body.querySelector('img'), 'retry shows exact article title and line breaks as text');
    for (const request of view.fetchCalls.slice(-2)) {
      ok(request.path === citation.api_url && !request.headers.Authorization, 'public reader repeats the same cited article request without a stored administrator token');
    }
    await close.click();
    ok(!dialog.open && view.document.activeElement === citationControl, 'closing the reader restores focus to the citation');

    view.responses.push(json(article)); await articleControl.click();
    ok(dialog.open && body.textContent === article.text, 'evidence article uses the same reader');
    const escape = dialog.emit('cancel');
    ok(!dialog.open && view.document.activeElement === articleControl, 'Escape restores focus before the next keyboard action');
    await escape;

    const historyText = fixture('official_revision');
    historyText.revision = article.revision;
    for (const control of [first.querySelectorAll('button')[1], view.$('[data-od-id="reference-4"]').querySelector('button')]) {
      view.responses.push(json(historyText)); await control.click();
      ok(dialog.open && body.textContent === historyText.text && view.fetchCalls.at(-1).path === '/official/regulations/20/revisions/1647', 'revision controls show the exact revision body');
      await close.click();
    }
    view.responses.push(pdfResponse()); await view.$('[data-od-id="reference-3"]').querySelector('button').click();
    ok(!view.fetchCalls.at(-1).headers.Authorization && view.opened.at(-1).location.href.endsWith('#page=2'), 'public PDF citations open their exact page without the administrator token');
    const restored = environment('index.html', width, Object.fromEntries(view.memory)); restored.boot();
    for (const format of ['pdf', 'docx']) {
      const control = restored.$(`[data-od-id="export-${format}-1"]`);
      ok(!control.disabled, 'verified sources enable export after restoring history');
      restored.responses.push(format === 'pdf' ? pdfResponse() : new Response('PK\x03\x04'));
      await control.click();
      const request = restored.fetchCalls.at(-1);
      assert.deepEqual(JSON.parse(request.body).sources, response.sources); checks++;
      ok(request.path === `/export/${format}` && !request.headers.Authorization, 'export is public and sends the original citation payload');
    }
    const unverified = { ...response, sources: [
      { ...response.sources[0], url: 'https://rule.hansung.ac.kr.attacker.test/' },
      { ...response.sources[0], api_url: '//attacker.test/official/regulations/20' },
      { ...response.sources[0], api_url: response.sources[1].api_url },
      { ...response.sources[0], start: -1 },
      { ...response.sources[0], revision_api_url: '/official/regulations/20/revisions/999' }
    ] };
    view.$('#question-input').value = '근거 다시 확인'; view.responses.push(json(unverified));
    await view.$('#question-form').emit('submit'); await flush();
    ok(view.$('[data-od-id="export-pdf-1"]').disabled && !view.all('#references-content a').length && !view.$('.related-articles'), 'invalid official evidence has no related articles, unsafe links or download');

    const library = fixture('official_rules');
    library.chapters.push({ chapter: '업로드 규정', rules: [metadata(idA, '규정.pdf', 'public')] });
    view.responses.push(json(library)); view.context.location.hash = '#library'; await view.windowEvent('hashchange'); await flush();
    const rows = view.all('#rules-list tbody tr');
    ok(rows.length === 3 && rows[0].textContent.includes('2-1-1') && rows[0].textContent.includes('공통') && rows[0].textContent.includes('2026-11-11'), 'official library uses metadata from /rules and preserves the PDF entry');
    ok(rows[0].querySelector('a').href === 'https://rule.hansung.ac.kr/lmxsrv/law/lawFullView.do?SEQ=20&SEQ_HISTORY=1717', 'library keeps the university link for the listed revision');
    ok(view.$('#rules-list').textContent.includes(language === 'ko' ? '수집이 일부 완료' : 'collection is incomplete'), 'library discloses incomplete snapshot');
    const detailsControl = rows[0].querySelector('button'), current = fixture('official_revision');
    ok(detailsControl?.textContent.includes(language === 'ko' ? '규정 상세' : 'Regulation details'), 'library details opens in the reader');
    view.responses.push(json(current)); await detailsControl.click();
    ok(dialog.open && title.textContent === '한성대학교 학칙' && body.textContent === current.text && dialog.textContent.includes('20:1717'), 'library reader presents the listed revision title, metadata and full text');
    ok(view.fetchCalls.at(-1).path === '/official/regulations/20/revisions/1717' && !view.fetchCalls.at(-1).headers.Authorization, 'library requests the revision displayed by the row without a token');
    await close.click();
    ok(view.document.activeElement === detailsControl, 'closing the reader restores focus to regulation details');
    view.$('#library-search').value = '대학원 교학팀'; await view.$('#library-search').emit('input');
    ok(view.all('#rules-list tbody tr').length === 1 && view.$('#rules-list tbody').textContent.includes('대학원학칙'), 'library search covers the responsible department');
    view.$('#chapter-filter').value = '1'; await view.$('#chapter-filter').emit('change');
    ok(!view.all('#rules-list tbody tr').length, 'library search combines with a chapter filter');
  }
}
async function checkConflictEvidence() {
  for (const [width, language] of [[1440, 'ko'], [390, 'en']]) {
    const korean = language === 'ko';
    const view = environment('upload.html', width, { hsu_language: language, hsu_token: 'test-only-session' });
    view.responses.push(json({ rules: [] })); view.boot(); await flush();
    view.$('#conflict-file').files = [pdf('검토.pdf')]; await view.$('#conflict-file').emit('change');
    const result = fixture('conflict_response');
    result.conflicts[0].evidence.document_excerpt = '<img src=x>원문 기록';
    view.responses.push(json(result)); await view.$('#start-conflict').click();
    const panel = view.$('#conflict-results'), item = view.$('[data-od-id="conflict-result-1"]');
    const scope = view.$('#conflict-scope');
    ok(scope?.querySelector('h3').textContent === (korean ? '문단 1/1 검토' : '1/1 passages reviewed'), 'conflict scope shows passage progress in its heading');
    ok(item.textContent.includes('제1조') && item.textContent.includes('20:1647') && item.textContent.includes('P1') && item.textContent.includes('<img src=x>원문 기록') && !item.querySelector('img'), 'finding preserves original evidence and text-only excerpts');
    ok(panel.textContent.includes('7학기로 고친다') && !panel.textContent.includes(result.recommendations), 'structured recommendation replaces legacy copy containing duplicated evidence');
    const address = result.conflicts[0].evidence.api_url;
    const links = panel.querySelectorAll('a');
    ok(links.filter(link => link.href === address).length === 2 && links.filter(link => link.href === result.conflicts[0].evidence.url).length === 2, 'both findings and recommendations link their exact article and official original');
    const link = links.find(link => link.href === address);
    const original = '원천 DB의 조문 원문';
    view.responses.push(json({ text: original })); await link.click();
    ok(view.$('#conflict-source-dialog').open && view.$('#conflict-source-text').textContent.includes(original), 'protected official source can be read in the administrator screen');
    const request = view.fetchCalls.at(-1);
    ok(request.path === address && request.headers.Authorization === 'Bearer test-only-session', 'administrator source fetch uses only the verified same-origin URL');
    for (const invalid of ['//example.test/official/regulations/20/revisions/1647', `${address}/..`, `${address}?redirect=1`]) {
      await assert.rejects(view.context.HSRuleAPI.conflictSource(invalid), err => err.code === 'invalid_response'); checks++;
    }
    await view.$('#close-conflict-source').click();

    const withExclusion = { ...result, scope: {
      ...result.scope, passages_total: 6, passages_analyzed: 6, dropped_findings: 1, complete: false,
      excluded_findings: [{ document_passage: 'P6', reason: 'procedure_not_excluded', issue: 'unverified model text' }]
    } };
    view.responses.push(json(withExclusion)); await view.$('#start-conflict').click();
    const excludedScope = view.$('#conflict-scope'), exclusion = excludedScope.querySelector('details');
    ok(excludedScope.querySelector('h3').textContent === (korean ? '문단 6/6 검토' : '6/6 passages reviewed') &&
      !excludedScope.textContent.includes(korean ? '부분 검토' : 'Partial review'), 'excluded findings do not change passage progress');
    ok(exclusion?.querySelector('summary')?.textContent.includes(korean ? '지적 1건 제외' : '1 finding excluded') &&
      exclusion.textContent.includes('P6') && exclusion.textContent.includes(korean ? '절차 생략이 명시되지 않았습니다' : 'does not say the procedure can be skipped') &&
      !exclusion.textContent.includes('unverified model text'), 'native disclosure shows the localized exclusion reason and actual paragraph');

    const partial = { ...result, conflicts: [], recommendation_details: [], recommendations: '', scope: {
      ...result.scope, passages_total: 5, passages_analyzed: 2, passages_without_candidates: 1, truncated: true, stopped_for_time: true,
      dropped_findings: 2, dropped_recommendations: 3, complete: false
    } };
    view.responses.push(json(partial)); await view.$('#start-conflict').click();
    const partialScope = view.$('#conflict-scope').textContent;
    const messages = korean ? ['문단 1/5 검토', '부분 검토', '미검토 문단 3개', '시간 한도', '비교 후보가 없는 문단 1개', '지적 2건 제외', '제외된 권고 3건', '상세 사유를 확인할 수 없는 지적 2건'] :
      ['1/5 passages reviewed', 'Partial review', '3 unreviewed passages', 'time limit', '1 passage(s) without candidates', '2 findings excluded', '3 excluded recommendations', 'Exclusion details unavailable (2)'];
    ok(messages.every(message => partialScope.includes(message)), 'partial review shows each relevant boundary and dropped result count');
    ok(panel.textContent.includes(korean ? '보장하는 결과는 아닙니다' : 'does not confirm'), 'partial empty review provides no assurance');
    view.responses.push(json({ ...partial, scope: { ...partial.scope, stopped_for_time: false } })); await view.$('#start-conflict').click();
    ok(view.$('#conflict-scope').textContent.includes(korean ? '분량 한도' : 'size limit'), 'size limit is shown separately from a time limit');

    const limited = { ...result, scope: { ...partial.scope, stopped_for_time: false, stopped_for_rate_limit: true } };
    view.responses.push(json(limited)); await view.$('#start-conflict').click();
    const limitedScope = view.$('#conflict-scope').textContent;
    ok(limitedScope.includes(korean ? '모델 호출 한도' : 'model rate limit') &&
      !limitedScope.includes(korean ? '분량 한도' : 'size limit'), 'model quota is displayed as the reason for a partial review');
    ok(panel.querySelectorAll('a').some(link => link.href === address), 'model quota preserves verified evidence links');

    view.responses.push(json({ code: 'rag_timeout', request_id: 'time-limit-req' }, 504)); await view.$('#start-conflict').click();
    ok(panel.textContent.includes(korean ? '요청 시간이 초과되었습니다' : 'request timed out') && panel.textContent.includes('time-limit-req'), 'server timeout has localized error and request ID');
    view.responses.push(json({ code: 'rag_rate_limited' }, 503)); await panel.querySelector('button').click();
    ok(panel.textContent.includes(korean ? '호출 한도' : 'rate limit'), 'retry uses the same file and rate-limit failures are distinguishable');
    view.responses.push(json(result)); await view.$('#start-conflict').click();
    view.responses.push(json({ code: 'session_expired' }, 401)); await view.$('#refresh-uploaded').click();
    ok(panel.hidden && !panel.textContent && view.$('#conflict-controls').disabled, 'expired session clears protected conflict results');
  }
}
async function checkLanguageSwitch() {
  const view=environment();view.boot();
  const control=view.$('[data-language-toggle]');
  ok(control&&control.getAttribute('role')==='switch','language control is an accessible switch');
  ok(control.getAttribute('aria-checked')==='false','Korean starts with English mode off');
  await control.click();
  ok(view.document.documentElement.lang==='en'&&view.memory.get('hsu_language')==='en','one click changes and persists the interface language');
  ok(view.all('[data-language-toggle]').every(button=>button.getAttribute('aria-checked')==='true'),'header and mobile switches stay synchronized');
  await view.$('[data-od-id="menu-language-switch"]').click();
  ok(view.document.documentElement.lang==='ko'&&control.getAttribute('aria-checked')==='false','mobile switch changes the header state back');
}
async function checkLocalizedNavigation() {
  const english = environment('index.html', 390, { hsu_language: 'en' }); english.boot();
  const footerLinks = english.all('.site-footer a').map(link => link.textContent.trim());
  for (const label of ['University regulation system', 'Hansung University website', 'Student success portal', 'University information system', 'HS-RULE GitHub repository']) {
    ok(footerLinks.includes(label), 'public footer translates ' + label);
  }
  ok(english.$('#question-hint').textContent.includes('Enter for a new line'), 'touch keyboard announcement matches Enter behavior');
  const desktop = environment('index.html', 1280, { hsu_language: 'en' }); desktop.boot();
  ok(desktop.$('#question-hint').textContent.includes('Enter to send'), 'desktop keyboard announcement matches Enter behavior');
  const settings = environment('upload.html'); settings.boot();
  ok(settings.all('.rag-setting-label small').map(label => label.textContent.trim()).join(' ') === '검색 K 최소 코사인 모델 온도', 'Korean configuration labels include localized technical names');
}
async function checkAnimatedExamples() {
  const view=environment();view.boot();const input=view.$('#question-input'),frames=[];
  for(let i=0;i<200;i++){view.stepTimer();frames.push(input.placeholder);}
  ok(frames.some((value,index)=>index&&value.length>frames[index-1].length),'an idle example is typed into the placeholder');
  ok(frames.some((value,index)=>index&&value.length<frames[index-1].length),'the typed example is erased before cycling');
  await input.emit('focus');const focused=input.placeholder;
  for(let i=0;i<20;i++)view.stepTimer();
  ok(input.placeholder===focused,'placeholder animation pauses while the question field is focused');
  input.value='작성 중인 질문';await input.emit('input');await input.emit('blur');
  for(let i=0;i<20;i++)view.stepTimer();
  ok(input.value==='작성 중인 질문','example animation never changes the actual question');
  input.value='';await input.emit('input');await input.emit('blur');const resumed=input.placeholder;view.stepTimer();
  ok(input.placeholder!==resumed,'an empty question resumes its example after losing focus');
  input.value='규정 안내 질문';await input.emit('input');view.responses.push(json(answer()));
  await view.$('#question-form').emit('submit');await flush();const answered=input.placeholder;
  ok(input.value===''&&view.stepTimer()&&input.placeholder!==answered,'an unfocused empty question resumes examples after a successful answer');
  const reduced=environment('index.html',390,{}, {reducedMotion:true});reduced.boot();
  const still=reduced.$('#question-input').placeholder;for(let i=0;i<100;i++)reduced.stepTimer();
  ok(still.length>5&&reduced.$('#question-input').placeholder===still,'reduced motion uses a complete static example');
}
async function checkFooterNavigation() {
  for(const filename of ['index.html','login.html','upload.html']) {
    const view=environment(filename);view.boot();
    const header=view.$('.app-header'),footer=view.$('.site-footer');
    ok(footer,'every screen provides the shared bottom navigation');
    ok(footer.querySelectorAll('.footer-links').length === 4 && footer.querySelector('[aria-labelledby="footer-external-title"] .github-footer-icon use').getAttribute('href') === 'icons.svg#github', 'shared footer places its GitHub mark in the external links section');
    ok(!header.querySelector('[data-nav="library"]')&&!header.querySelector('[data-nav="upload"]'),'public top navigation separates regulation sources and document administration');
    ok(footer.querySelector('[data-route="library"]')?.href==='index.html#library','regulation sources remain reachable from the footer');
    ok(footer.querySelector('[data-admin-entry]')?.href==='login.html?next=upload','signed-out administrator entry returns through sign-in');
    await footer.querySelector('[data-open-help]').click();
    ok(view.$('#help-dialog').open,'footer guidance opens the working help dialog');
  }
  const navigation=environment('index.html');navigation.boot();navigation.context.location.hash='#library';await navigation.windowEvent('hashchange');
  ok(navigation.document.activeElement===navigation.$('#main-content')&&navigation.context.scrollPosition.top===0,'footer navigation reveals the destination and moves keyboard focus to its content');
  const admin=environment('index.html',1440,{hsu_token:'test-only-session'});admin.boot();
  ok(admin.$('[data-admin-entry]').href==='upload.html','signed-in administrator entry leads to the existing protected tools');
  ok(admin.$('[data-admin-entry]').textContent.trim()==='관리자 도구','administrator entry identifies the tools clearly');
}
const ragSettings = (revision = 0, pending = false, temperature = true) => ({
  revision, effective_revision: pending ? 0 : revision,
  effective: { retrieval_k: pending ? 6 : 7, min_cosine: 0.27, temperature: temperature ? 0.35 : null },
  saved: revision ? { retrieval_k: 8, min_cosine: 0.25, temperature: temperature ? 0.4 : null } : null,
  pending, capabilities: { temperature }, updated_at: revision ? '2026-12-04T01:00:00+00:00' : null, updated_by: revision ? 'admin' : null
});
async function checkAdminPanels() {
  const panels = ['admin-overview', 'upload-section', 'stored-documents', 'conflict-section', 'rag-settings'];
  const visitor = environment('upload.html', 390);
  visitor.context.location.hash = '#conflict-section'; visitor.boot();
  ok(panels.every(id => visitor.$('#' + id).hidden) && !visitor.$('#auth-bar').hidden, 'deep links show only the sign-in panel before authentication');

  const view = environment('upload.html', 390, { hsu_token: 'test-only-session' });
  view.context.location.hash = '#conflict-section';
  view.responses.push(json({ rules: [] })); view.boot(); await flush();
  const assertPanel = active => {
    ok(panels.filter(id => !view.$('#' + id).hidden).join(',') === active, 'only the selected work area is visible: ' + active);
    ok(view.all('#admin-nav [aria-current]').length === 1 &&
      view.$('#admin-nav [aria-current]').dataset.adminSection === active, 'active menu tracks the panel');
  };
  assertPanel('conflict-section');
  for (const active of ['upload-section', 'stored-documents', 'admin-overview', 'rag-settings']) {
    if (active === 'admin-overview') view.responses.push(json(fixture('official_rules')), json({ ok: true }), json({ worker_online: true, latest: null }));
    if (active === 'rag-settings') view.responses.push(json(ragSettings()));
    view.context.location.hash = '#' + active; await view.windowEvent('hashchange'); await flush();
    assertPanel(active);
    ok(view.document.activeElement === view.$('#' + active), 'focus moves to the selected work area');
  }
  ok(view.$('.page-heading [data-od-id="admin-back-to-ask"]')?.href === 'index.html' &&
    !view.$('#admin-nav [data-route="chat"]'), 'back to questions is in the heading');
  ok(view.$('#rag-settings .rag-settings-heading #refresh-rag-settings') &&
    !view.$('#rag-settings-status').textContent, 'settings refresh is in the heading and normal status stays quiet');
}
async function checkRagSettings() {
  const locked = environment('upload.html'); locked.context.location.hash = '#rag-settings'; locked.boot();
  ok(locked.$('#rag-settings').hidden && locked.$('#rag-settings-controls').disabled && locked.fetchCalls.length === 0, 'settings and its API remain locked without a verified session');
  const view = environment('upload.html', 390, { hsu_token: 'test-only-session' });
  view.responses.push(json({ rules: [] })); view.boot(); await flush();
  ok(view.$('#admin-nav').hidden === false && view.$('#rag-settings').hidden && view.fetchCalls.length === 1, 'verified document tools do not fetch settings before this section is opened');
  view.context.location.hash = '#rag-settings'; view.responses.push(json(ragSettings()));
  await view.windowEvent('hashchange'); await flush();
  const save = view.$('#save-rag-settings'), status = view.$('#rag-settings-status'), temperature = view.$('#rag-temperature'), k = view.$('#rag-retrieval-k');
  ok(!view.$('#rag-settings').hidden && save.disabled && k.value === '7' && view.$('#rag-min-cosine').value === '0.27', 'server effective settings populate the form without rounding');
  ok(view.fetchCalls.at(-1).path === '/admin/rag-settings' && view.fetchCalls.at(-1).headers.Authorization === 'Bearer test-only-session', 'settings read is protected');
  temperature.value = '1.1'; await temperature.emit('input');
  ok(save.disabled && status.textContent.includes('0과 1 사이'), 'invalid temperatures are flagged and kept in the draft');
  temperature.value = '0.4'; await temperature.emit('input'); k.value = '8'; await k.emit('input');
  ok(!save.disabled && !view.$('#rag-temperature-modified').hidden, 'a valid changed draft may be saved');
  view.responses.push(json({ code: 'rag_settings_conflict' }, 409)); await save.click();
  ok(save.disabled && status.textContent.includes('다른 곳에서 변경') && k.value === '8' && temperature.value === '0.4', 'stale writes preserve the draft and require a new revision');
  view.responses.push(json(ragSettings(2, true))); await view.$('#refresh-rag-settings').click();
  ok(k.value === '8' && temperature.value === '0.4' && !save.disabled, 'reloading a newer version keeps the draft for explicit retry');
  view.responses.push(json(ragSettings(3, true))); await save.click();
  const write = view.fetchCalls.at(-1);
  assert.deepEqual(JSON.parse(write.body), { revision: 2, retrieval_k: 8, min_cosine: 0.27, temperature: 0.4 }); checks++;
  ok(write.method === 'PUT' && write.path === '/admin/rag-settings?apply_now=true' && write.headers.Authorization === 'Bearer test-only-session', 'save submits the current server revision and authenticated draft');
  ok(status.textContent.includes('재시작 후 적용') && view.$('#rag-effective').textContent.includes('6') && view.$('#rag-saved').textContent.includes('8'), 'saved pending values are separate from values currently in effect');
  await view.$('[data-od-id="menu-language-switch"]').click();
  ok(status.textContent.includes('restart') && view.$('#rag-settings-versions').textContent.includes('In effect'), 'server settings statuses translate in mobile settings');
  const old = { revision: 1, retrieval_k: 5, min_cosine: 0.18, temperature: 0.2,
    updated_at: '2026-12-04T03:00:00Z', updated_by: 'admin' };
  view.responses.push(json({ items: [old], next_before: null }));
  await view.$('#refresh-rag-history').click();
  ok(view.fetchCalls.at(-1).path === '/admin/rag-settings/history' &&
    view.fetchCalls.at(-1).headers.Authorization === 'Bearer test-only-session', 'settings history is protected');
  const callsBeforeRestore = view.fetchCalls.length;
  await view.$('#rag-history-items').querySelector('button').click();
  ok(k.value === '5' && temperature.value === '0.2' && !save.disabled &&
    view.fetchCalls.length === callsBeforeRestore, 'a historical version is loaded into the draft before an explicit save');
  view.responses.push(json(ragSettings(4, true))); await save.click();
  assert.deepEqual(JSON.parse(view.fetchCalls.at(-1).body), { revision: 3, retrieval_k: 5, min_cosine: 0.18, temperature: 0.2 }); checks++;
  const providerChanged = ragSettings(3, false, false); providerChanged.saved.temperature = 0.4;
  view.responses.push(json(providerChanged)); await view.$('#refresh-rag-settings').click();
  ok(temperature.disabled && save.disabled && view.$('#rag-effective').textContent.includes('Unavailable for this provider') &&
    view.$('#rag-saved').textContent.includes('0.4'), 'provider capability disables temperature while preserving the recorded saved value');
  view.responses.push(json({ code: 'session_expired' }, 401)); await view.$('#refresh-rag-settings').click();
  ok(!view.memory.has('hsu_token') && view.$('#rag-settings').hidden && view.$('#admin-nav').hidden && save.disabled, 'settings expiry clears protected navigation and editing');
}
async function checkRagPresets() {
  const view = environment('upload.html', 390, { hsu_token: 'test-only-session' });
  const initial = ragSettings();
  initial.effective = { retrieval_k: 6, min_cosine: 0.25, temperature: 0.35 };
  view.context.location.hash = '#rag-settings';
  view.responses.push(json({ rules: [] }), json(initial)); view.boot(); await flush();
  const preview = view.$('#rag-preset-preview'), save = view.$('#save-rag-settings');
  const options = view.all('[name="rag-preset"]');
  ok(options.length === 5 && options[2].checked && save.disabled, 'default settings match the middle preset');
  const calls = view.fetchCalls.length;
  options[3].checked = true; await options[3].emit('change');
  ok(view.fetchCalls.length === calls && !save.disabled && preview.textContent.includes('6 → 8') && preview.textContent.includes('0.25 → 0.2'), 'preset updates the preview without writing immediately');
  const newValues = { retrieval_k: 8, min_cosine: 0.20, temperature: 0.35 };
  view.responses.push(json({ ...ragSettings(1), effective: newValues, saved: newValues }));
  await save.click();
  const write = view.fetchCalls.at(-1);
  ok(write.path === '/admin/rag-settings?apply_now=true' && save.disabled &&
    view.$('#rag-effective').textContent.includes('8'), 'one save applies the draft and shows the effective settings');
  assert.deepEqual(JSON.parse(write.body), { revision: 0, ...newValues }); checks++;
  view.$('#rag-min-cosine').value = '0.22'; await view.$('#rag-min-cosine').emit('input');
  ok(options.every(option => !option.checked) && preview.textContent.includes('수동 설정'), 'adjusting the advanced controls selects a custom draft');
}
async function checkAdminOverview() {
  const view = environment('upload.html', 390, { hsu_token: 'test-only-session', hsu_language: 'en' });
  view.responses.push(json({ rules: [] })); view.boot(); await flush();
  view.context.location.hash = '#admin-overview';
  view.responses.push(json(fixture('official_rules')), json({ code: 'not_ready' }, 503), json({ worker_online: false, latest: null }));
  await view.windowEvent('hashchange'); await flush();
  const panel = view.$('#admin-overview'), control = view.$('#start-collection-job');
  ok(!panel.hidden && panel.textContent.includes('Official collection is incomplete') && panel.textContent.includes('285') && panel.textContent.includes('Not ready'), 'collection and service readiness are shown separately');
  ok(control?.disabled && panel.textContent.includes('Collection worker is offline'), 'an offline worker leaves collection requests disabled');
  ok(view.fetchCalls.slice(-3, -1).every(call => !call.headers.Authorization), 'overview uses public health and rules endpoints without a token');
  ok(view.fetchCalls.at(-1).path === '/admin/collection/jobs' && view.fetchCalls.at(-1).headers.Authorization === 'Bearer test-only-session', 'collection status uses the verified administrator session');
  ok(view.$('[data-admin-section="admin-overview"]').getAttribute('aria-current') === 'location', 'administration navigation identifies the current section');
  const online = { worker_online: true, latest: null };
  view.responses.push(json({ chapters: [], official: { available: false } }), json({ ok: true }), json(online));
  await view.$('#refresh-overview').click();
  ok(panel.textContent.includes('official regulations list is unavailable') && panel.textContent.includes('Ready'), 'refresh distinguishes unavailable official source with ready service');
  ok(!control.disabled, 'connected idle worker accepts a request');
  const queued = { id: 'test-job', status: 'queued', requested_at: '2026-12-04T01:33:00Z' };
  view.responses.push(json({ ...online, latest: queued }, 202));
  await control.click();
  const request = view.fetchCalls.at(-1);
  ok(request.path === '/admin/collection/jobs' && request.method === 'POST' && request.headers.Authorization === 'Bearer test-only-session', 'collection start posts an authenticated fixed request');
  ok(control.disabled && panel.textContent.includes('Queued'), 'queued work never displays as collected or enables a second request');
  view.responses.push(json({ chapters: [], official: { available: false } }), json({ ok: true }),
    json({ ...online, latest: { ...queued, status: 'partial', run_id: 'fixture-stage', succeeded: 9, targets: 11, failed: 2 } }));
  await view.$('#refresh-overview').click();
  ok(!control.disabled && panel.textContent.includes('Partial result staged') && panel.textContent.includes('fixture-stage') && panel.textContent.includes('9 of 11') && panel.textContent.includes('2 failed'), 'partial staging shows actual run and count separately from official source readiness');
  await view.$('[data-od-id="menu-language-switch"]').click();
  ok(panel.textContent.includes('공식 규정 목록을 불러올 수 없습니다') && panel.textContent.includes('준비됨') && panel.textContent.includes('부분 수집 결과 저장'), 'collection statuses translate live');
  view.responses.push(json({ code: 'invalid_token' }, 401));
  await control.click();
  ok(panel.hidden && !view.memory.has('hsu_token') && !panel.textContent.includes('fixture-stage'), 'a collection authentication failure clears protected status and locks the workspace');
}

async function checkRetrievalEvaluation() {
  const view = environment('upload.html', 390, { hsu_token: 'test-only-session', hsu_language: 'en' });
  view.responses.push(json({ rules: [] }));
  view.boot(); await flush();
  view.context.location.hash = '#rag-settings';
  view.responses.push(json(ragSettings()));
  await view.windowEvent('hashchange'); await flush();
  const latest = view.$('#load-rag-evaluation'), run = view.$('#run-rag-evaluation'), panel = view.$('#rag-evaluation-result');
  view.responses.push(json(null));
  await latest.click();
  ok(panel.textContent.includes('No saved check') && view.fetchCalls.at(-1).method === 'GET', 'empty evaluation result state');
  view.responses.push(json({ id: 'b'.repeat(32), profile: 'official-retrieval-smoke-v1', settings_revision: 1,
    snapshot_id: 'batch-a', index_run_id: 2, ran_at: '2026-12-04T02:00:00Z',
    cases: [{ id: 'term-structure', regulation_id: '20', article: '제9조', rank: 1, elapsed_ms: 45 }] }, 201));
  await run.click();
  ok(view.fetchCalls.at(-1).path === '/admin/rag-evaluations' &&
    view.fetchCalls.at(-1).method === 'POST' && view.fetchCalls.at(-1).headers.Authorization === 'Bearer test-only-session', 'evaluation run is authenticated');
  ok(panel.textContent.includes('batch-a') && panel.textContent.includes('version 1') &&
    panel.textContent.includes('Index run 2') &&
    panel.textContent.includes('Rank 1'), 'result shows the tested snapshot, setting version and rank');
}
async function checkRateLimitFeedback() {
  const view = environment();
  view.boot();
  view.$('#question-input').value = '조기졸업 요건 확인';
  view.responses.push(new Response(JSON.stringify({ code: 'rag_rate_limited', request_id: 'quota-test' }), {
    status: 503, headers: { 'Content-Type': 'application/json', 'Retry-After': '405' }
  }));
  await view.$('#question-form').emit('submit'); await flush();
  const answer = view.$('#conversation'), button = answer.querySelector('button');
  ok(answer.textContent.includes('quota-test') && answer.textContent.includes('이후에 다시 시도'), 'rate limit shows the request ID and retry time');
  ok(button.disabled && !view.stepTimer(404000), 'retry stays disabled before the provider window');
  ok(view.stepTimer(406000) && !button.disabled, 'retry becomes available after the provider window');
  view.responses.push(json({ answer: '근거 없음', found: false, sources: [] }));
  await button.click();
  ok(JSON.parse(view.fetchCalls.at(-1).body).question === '조기졸업 요건 확인', 'retry preserves the original question');
}
(async()=>{
  if(process.argv.includes('--localized-navigation-only')){await checkLocalizedNavigation();console.log(`Localized navigation: ${checks} assertions passed.`);return;}
  if(process.argv.includes('--official-only')){await checkOfficialSources();console.log(`Official sources: ${checks} assertions passed.`);return;}
  if(process.argv.includes('--conflict-evidence-only')){await checkConflictEvidence();console.log(`Conflict evidence: ${checks} assertions passed.`);return;}
  if(process.argv.includes('--rag-settings-only')){await checkRagSettings();console.log(`RAG settings: ${checks} assertions passed.`);return;}
  if(process.argv.includes('--navigation-only')){await checkFooterNavigation();console.log('Footer navigation: PASS');return;}
  await checkFooterNavigation();
  await checkRateLimitFeedback();
  if(process.argv.includes('--animation-only')){await checkAnimatedExamples();console.log('Animated examples: PASS');return;}
  await checkLanguageSwitch();await checkLocalizedNavigation();await checkAnimatedExamples();
  if(process.argv.includes('--feedback-only')){console.log('Language switch and animated examples: PASS');return;}
  await checkAdminPanels();
  await checkRagSettings();
  await checkRagPresets();await checkAdminOverview();await checkRetrievalEvaluation();await checkOfficialSources();await checkConflictEvidence();
  const e=environment(),api=e.context.HSRuleAPI;
  let deliverAnswer;
  e.responses.push(()=>new Promise(resolve=>{deliverAnswer=resolve;}));
  const slowAnswer=api.query('Slow question');
  e.stepTimer(105000);
  ok(!e.fetchCalls.at(-1).signal.aborted,'query waits for the API deadline');
  deliverAnswer(json(answer()));
  ok((await slowAnswer).found,'slow server answer reaches the client');
  e.responses.push(json(answer()));const history=Array.from({length:16},(_,i)=>({role:i%2?'assistant':'user',content:'prior '+i}));history.push({role:'system',content:'must be excluded'});await api.query('  질문  ',history,'en');let call=e.fetchCalls.at(-1),body=JSON.parse(call.body);ok(body.question==='질문'&&body.language==='en'&&body.messages.length===12,'query language and max 12 prior messages');ok(body.messages.every(m=>['user','assistant'].includes(m.role))&&!call.headers.Authorization,'history roles and public query');
  await assert.rejects(api.query('a'.repeat(2001)),err=>err.code==='question_too_long');checks++;await assert.rejects(api.query(' '),err=>err.code==='question_required');checks++;
  await assert.rejects(api.uploaded(),err=>err.status===401);checks++;api.saveToken('test-only-session');e.responses.push(json({rules:[]}));await api.uploaded();ok(e.fetchCalls.at(-1).headers.Authorization==='Bearer test-only-session','admin bearer compatibility');
  e.responses.push(json({detail:'external service',code:'rag_not_connected',request_id:'test-request'},503));await assert.rejects(api.query('test',[],'ko'),err=>err.code==='rag_not_connected'&&err.requestId==='test-request'&&err.status===503);checks++;
  await assert.rejects(api.removeUploaded('filename.pdf'),err=>err.code==='invalid_document_id');checks++;e.responses.push(new Response(null,{status:204}));await api.removeUploaded(idA);ok(e.fetchCalls.at(-1).path==='/uploaded-rules/'+idA,'delete by 32-character ID');
  await api.validatePDF(pdf('exact-limit.pdf',20*1024*1024));checks++;await assert.rejects(api.validatePDF(pdf('too-big.pdf',20*1024*1024+1)),err=>err.code==='file_too_large');checks++;await assert.rejects(api.validatePDF(pdf('wrong.docx')),err=>err.code==='invalid_pdf');checks++;await assert.rejects(api.validatePDF(new File(['not PDF'],'fake.pdf',{type:'application/pdf'})),err=>err.code==='invalid_pdf');checks++;
  const progress=[];e.xhrResponses.push({status:200,data:{success:true,document:metadata()}});await api.upload(pdf(),{onProgress:value=>progress.push(value)});assert.deepEqual(progress,[50,100]);checks++;call=e.xhrCalls.at(-1);ok(call.body.get('visibility')==='private'&&call.body.get('file').name==='test.pdf'&&!call.body.has('title'),'private default multipart');
  e.xhrResponses.push({status:200,data:{success:true,document:metadata()}});await api.upload(pdf(),{title:'수정 제목',visibility:'public'});ok(e.xhrCalls.at(-1).body.get('visibility')==='public'&&e.xhrCalls.at(-1).body.get('title')==='수정 제목','explicit title and public visibility');
  e.xhrResponses.push({status:409,data:{code:'duplicate_pdf',request_id:'duplicate-id'}});await assert.rejects(api.upload(pdf()),err=>err.code==='duplicate_pdf'&&err.requestId==='duplicate-id');checks++;
  e.xhrResponses.push({status:200,data:{success:true,document:{id:idA,status:'indexed'}}});await assert.rejects(api.upload(pdf()),err=>err.code==='invalid_response');checks++;
  e.responses.push(pdfResponse());await api.documentFile(idA,true);ok(e.fetchCalls.at(-1).path==='/documents/'+idA+'/file'&&e.fetchCalls.at(-1).headers.Authorization==='Bearer test-only-session','private original authenticated binary fetch');
  e.responses.push(new Response('<html>fallback</html>',{headers:{'Content-Type':'text/html'}}));await assert.rejects(api.rules(),err=>err.code==='invalid_response');checks++;
  e.responses.push(new Response('not a PDF',{headers:{'Content-Type':'application/pdf'}}));await assert.rejects(api.documentFile(idA,true),err=>err.code==='invalid_response');checks++;
  e.responses.push(pdfResponse());await api.exportAnswer('pdf',{title:'test',content:'actual content',question:'question',sources:answer().sources});checks++;
  await assert.rejects(api.exportAnswer('pdf',{content:'',sources:[]}),err=>err.code==='invalid_response');checks++;
  e.responses.push(json({summary:'original analysis',conflicts:[],recommendations:[]}));await api.conflict(pdf(),'en');ok(e.fetchCalls.at(-1).body.get('language')==='en'&&e.fetchCalls.at(-1).path==='/conflict/','analysis language multipart');
  ok(e.fetchCalls.every(call=>call.path.startsWith('/')&&!call.path.startsWith('//')),'all API calls same-origin');
  console.log('API contracts, PDF validation, storage semantics and protected originals: PASS');

  for(const lang of ['ko','en'])for(const width of [360,390,430,600,768,820,1024,1366,1440,1920]){
    const screen=environment('index.html',width,{hsu_language:lang});screen.boot();await flush();ok(screen.document.documentElement.lang===lang&&screen.$('#example-list').children.length===4,'language boot and examples at '+width);ok(screen.fetchCalls.length===0&&screen.$('#references').hidden,'honest default and no invented search');
    if(width<=800){await screen.$('[data-open-settings]').click();ok(screen.$('#settings-dialog').open,'mobile settings opens');ok(screen.$('#menu-audience')&&screen.$('[data-od-id="menu-language-switch"]'),'audience and language reachable on phone');await screen.$('[data-od-id="close-settings"]').click();ok(!screen.$('#settings-dialog').open,'mobile settings closes');}
  }
  const c=environment();c.boot();await c.$('.example-row').click();ok(c.$('#question-input').value.includes('휴학')&&c.fetchCalls.length===0,'question example inserts without sending');c.$('#header-audience').value='staff';await c.$('#header-audience').emit('change');ok(c.$('#example-list').textContent.includes('교직원')&&!c.memory.has('hsu_token'),'header audience personalizes examples only');
  await c.$('[data-od-id="language-switch"]').click();ok(c.$('[data-nav="chat"]').textContent==='Ask'&&c.document.documentElement.lang==='en','top-right language toggle');ok(c.$('#question-input').value.includes('휴학'),'language switch preserves original draft');ok(c.$('#example-list').textContent.includes('staff'),'English staff examples');
  await c.$('#new-question').click();c.$('#question-input').value='원본 언어 질문';let resolve; c.responses.push(()=>new Promise(r=>resolve=r));await c.$('#question-form').emit('submit');await flush();ok(c.$('#conversation').textContent.includes('Looking for supporting regulations'),'English query pending');resolve(json(answer()));await flush();ok(c.$('#conversation').textContent.includes('실제 응답 검증용 원문')&&!c.$('#references').hidden,'actual answer remains original language');ok(c.$('#references-content').textContent.includes('pp. 2–4'),'real PDF page range citations');ok(c.all('#conversation img').length===0&&c.$('#conversation').textContent.includes('<img src=x'),'server HTML safely stays text');ok(!c.$('#conversation').textContent.includes('84%'),'scores never shown');
  call=c.fetchCalls.at(-1);body=JSON.parse(call.body);ok(body.language==='en'&&body.messages.length===0&&body.question==='원본 언어 질문','query payload language and actual question');
  await c.$('[data-od-id="language-switch"]').click();ok(c.$('#references-content').textContent.includes('2–4쪽')&&c.$('#conversation').textContent.includes('실제 응답 검증용 원문'),'citations localize without translating answer');
  c.responses.push(pdfResponse());await c.$('[data-od-id="export-pdf-1"]').click();ok(c.fetchCalls.at(-1).path==='/export/pdf'&&JSON.parse(c.fetchCalls.at(-1).body).content.includes('실제 응답'),'export actual validated content');
  ok(!c.$('.related-articles') && !c.$('#conversation').textContent.includes('원본 언어의 후속 질문'),'generated follow-ups do not appear as official excerpts');
  c.$('#question-input').value='두 번째 질문';c.responses.push(json({answer:'근거 없는 실제 반환문',found:false,sources:[]}));await c.$('#question-form').emit('submit');await flush();
  ok(c.$('#conversation').textContent.includes('확인된 근거 없음') && !c.$('#conversation').textContent.includes('원본 언어 질문') && c.all('.question-turn').length === 1 && c.all('.answer').length === 1,'a new question replaces the visible pair and its evidence');
  ok(JSON.parse(c.fetchCalls.at(-1).body).messages.length===2,'prior turns remain available for follow-up context');
  await c.$('#open-history').click();
  const earlier = c.all('.history-entry').find(entry => entry.textContent.includes('원본 언어 질문'));
  ok(c.all('.history-entry').length === 2 && earlier,'each question is available in recent history');
  await earlier.click();
  ok(c.all('.question-turn').length === 1 && c.$('.question-turn').textContent.includes('원본 언어 질문'),'recent history opens only the selected pair');
  const reopened = environment('index.html',1440,Object.fromEntries(c.memory)); reopened.boot();
  ok(reopened.$('.question-turn').textContent.includes('원본 언어 질문'),'reloading restores the selected earlier question');
  c.$('#question-input').value='작성 중';
  await c.$('.brand').click();
  ok(!c.$('.question-turn') && c.$('#references').hidden && !c.$('#question-input').value && !c.$('#examples').hidden && c.all('.history-entry').length===2,'brand clears the active view and draft while retaining history');
  let delayed;
  c.$('#question-input').value='응답 대기 중인 질문'; c.responses.push(() => new Promise(resolve => { delayed = resolve; }));
  await c.$('#question-form').emit('submit'); await flush(); await c.$('.brand').click(); delayed(json(answer())); await flush();
  ok(!c.$('.answer') && !c.$('#question-submit').disabled && c.all('.history-entry').length === 2,'a late reply cannot restore a question after brand reset');
  await c.$('#new-question').click();c.$('#question-input').value='연결 상태';c.responses.push(json({code:'rag_not_connected',detail:'private implementation detail',request_id:'req-1'},503));await c.$('#question-form').emit('submit');await flush();ok(c.$('#conversation').textContent.includes('아직 연결되지 않았습니다')&&!c.$('#conversation').textContent.includes('private implementation'),'RAG unavailable localized and internal detail hidden');
  await c.$('[data-od-id="language-switch"]').click();ok(c.$('#conversation').textContent.includes('answer service is not connected yet')&&c.$('#conversation').textContent.includes('Request ID: req-1'),'error and request ID translate live');
  c.responses.push(json({chapters:[{chapter:'원문 분류',rules:[metadata(idA,'규정 A.pdf','public'),metadata(idB,'규정 B.pdf','public')]}],total:999}));c.context.location.hash='#library';await c.windowEvent('hashchange');await flush();ok(!c.$('#library-view').hidden&&c.$('#library-count').textContent==='Showing 2 of 2','library usable after answer-service failure and actual counts');ok(c.$('#rules-list').textContent.includes('원본 제목')&&c.$('#rules-list').textContent.includes('Original stored'),'original titles and translated statuses');ok(c.$('#rules-list').textContent.includes('Answer search not connected'),'not_connected status accurate');
  c.$('#library-search').value='B.pdf';await c.$('#library-search').emit('input');ok(c.all('.document-table tbody tr').length===1,'filename search');c.$('#library-search').value='no match';await c.$('#library-search').emit('input');ok(c.$('#rules-list').textContent.includes('No documents match'),'localized compact filtered empty state');
  await c.$('#open-history').click();ok(c.$('#history-list').textContent.includes('원본 언어 질문'),'actual history restored');
  const persisted=Object.fromEntries(c.memory);const across=environment('login.html',390,persisted);across.boot();ok(across.document.documentElement.lang==='en'&&across.$('#menu-audience').value==='staff','language and audience persist across pages');
  for(const key of across.context.HSRuleI18n.keys)for(const language of ['ko','en']){across.context.HSRuleI18n.setLanguage(language);ok(across.context.HSRuleI18n.t(key)!==key,'translation pair exists: '+key);}
  console.log('Bilingual shell, draft preservation, page citations, history and library: PASS');

  const l=environment('login.html',390,{hsu_language:'en'});l.boot();await l.$('#login-form').emit('submit');ok(l.$('#login-error').textContent==='Enter your username.','English required username');l.$('#username').value='test-user';l.$('#password').value='test-only-password';await l.$('#toggle-password').click();ok(l.$('#password').type==='text'&&l.$('#toggle-password').getAttribute('aria-label')==='Hide password','password visibility accessible');
  l.responses.push(json({code:'admin_not_configured',request_id:'admin-req'},503));await l.$('#login-form').emit('submit');ok(l.$('#login-error').textContent.includes('not been configured'),'unconfigured admin distinct');await l.$('[data-od-id="language-switch"]').click();ok(l.$('#login-error').textContent.includes('아직 설정되지 않았습니다'),'login server error translates');
  l.responses.push(json({code:'invalid_credentials'},401));await l.$('#login-form').emit('submit');ok(l.$('#login-error').textContent.includes('아이디 또는 비밀번호'),'credentials rejection');l.context.location.search='?next=https://evil.test';l.responses.push(json({success:true,token:'test-only-session'}));await l.$('#login-form').emit('submit');ok(l.memory.get('hsu_token')==='test-only-session'&&l.$('#password').value===''&&l.context.location.href==='upload.html','token stored, password not stored and redirect allowlist');
  console.log('Focused sign-in, localized validation and session persistence: PASS');

  const locked=environment('upload.html',360,{hsu_language:'en'});locked.boot();ok(locked.fetchCalls.length===0&&locked.$('#upload-controls').disabled&&locked.$('#uploaded-list').textContent.includes('Sign in'),'locked admin state without unauthorized calls');
  const u=environment('upload.html',390,{hsu_token:'test-only-session',hsu_language:'en'});u.responses.push(json({rules:[metadata()]}));u.boot();await flush();ok(u.$('#auth-bar').hidden&&!u.$('#upload-controls').disabled&&u.$('#upload-visibility').value==='private','verified admin and private default');
  u.responses.push(pdfResponse());await u.$('.row-actions .button').click();ok(u.fetchCalls.at(-1).headers.Authorization==='Bearer test-only-session'&&u.opened.at(-1).location.href.startsWith('blob:'),'private original fetched with bearer then blob opened');
  u.$('#upload-files').files=[pdf('wrong.docx'),pdf('large.pdf',20*1024*1024+1),new File(['fake'],'invalid.pdf')];await u.$('#upload-files').emit('change');ok(u.all('.queue-row').length===0&&u.$('#upload-error').textContent.includes('valid PDF'),'invalid and oversized uploads blocked');
  u.$('#upload-files').files=[pdf('first.pdf'),pdf('second.pdf')];await u.$('#upload-files').emit('change');ok(u.all('.queue-row').length===2&&u.$('#upload-title').disabled,'multi-file queue and title omission');
  let finishUpload;u.xhrResponses.push({defer:xhr=>finishUpload=xhr},{status:409,data:{code:'duplicate_pdf',request_id:'dup-req'}});u.responses.push(json({rules:[metadata(),metadata(idB,'first.pdf')]}));const uploading=u.$('#start-upload').click();await flush();finishUpload.upload.onprogress({lengthComputable:true,loaded:10,total:10});ok(u.$('#upload-queue').textContent.includes('confirming storage')&&!u.$('#upload-queue').textContent.includes('Original stored'),'100% transfer does not claim storage');finishUpload.status=200;finishUpload.responseText=JSON.stringify({success:true,document:metadata(idB,'first.pdf')});finishUpload.onload();await uploading;ok(u.$('#upload-queue').textContent.includes('Original stored')&&u.$('#upload-queue').textContent.includes('already stored'),'stored status and duplicate error distinct');ok(u.xhrCalls.every(call=>call.body.get('visibility')==='private'),'batch private default');
  await u.$('[data-od-id="language-switch"]').click();ok(u.$('#upload-queue').textContent.includes('이미 저장된 PDF')&&u.$('#uploaded-list').textContent.includes('답변 검색 연결 전'),'dynamic upload/list statuses translate');
  const indexed=metadata(idA,'원본 규정.pdf'), pending=metadata(idB,'first.pdf');
  indexed.index_status='indexed';pending.index_status='pending';
  u.responses.push(json({rules:[indexed,pending]}));await u.$('#refresh-uploaded').click();
  ok(u.$('#uploaded-list').textContent.includes('답변 검색에 색인됨')&&u.$('#uploaded-list').textContent.includes('답변 검색에 미색인'),'document indexing states render in Korean');
  await u.$('[data-od-id="language-switch"]').click();
  ok(u.$('#uploaded-list').textContent.includes('Indexed for answer search')&&u.$('#uploaded-list').textContent.includes('Not indexed for answer search'),'document indexing states translate to English');
  await u.$('[data-od-id="language-switch"]').click();
  const beforeDelete=u.fetchCalls.length;await u.$('[data-od-id="delete-'+idA+'"]').click();ok(u.$('#delete-dialog').open&&u.$('#delete-filename').textContent==='원본 규정.pdf'&&u.fetchCalls.length===beforeDelete,'human filename confirmation before ID deletion');await u.$('#cancel-delete').click();ok(u.fetchCalls.length===beforeDelete,'cancel does not delete');await u.$('[data-od-id="delete-'+idA+'"]').click();u.responses.push(new Response(null,{status:204}),json({rules:[]}));await u.$('#confirm-delete').click();ok(u.fetchCalls.some(call=>call.method==='DELETE'&&call.path==='/uploaded-rules/'+idA),'confirmed ID-only deletion');
  u.$('#conflict-file').files=[pdf('검토.pdf')];await u.$('#conflict-file').emit('change');let resolveConflict;u.responses.push(()=>new Promise(r=>resolveConflict=r));const reviewing=u.$('#start-conflict').click();await flush();ok(u.$('#conflict-results').textContent.includes('검토하고 있습니다'),'analysis pending localized');resolveConflict(json({code:'rag_not_connected',request_id:'analysis-req'},503));await reviewing;ok(u.$('#conflict-results').textContent.includes('문서 분석 서비스가 아직 연결되지 않았습니다'),'analysis not connected distinct from storage');await u.$('[data-od-id="language-switch"]').click();ok(u.$('#conflict-results').textContent.includes('analysis service is not connected yet'),'analysis failure English');
  u.responses.push(json({summary:'분석 원문',conflicts:[],recommendations:['원문 권고사항']}));await u.$('#start-conflict').click();ok(u.$('#conflict-results').textContent.includes('분석 원문')&&u.$('#conflict-results').textContent.includes('does not confirm'),'actual analysis stays original and no false all-clear');
  u.responses.push(json({code:'session_expired'},401));await u.$('#refresh-uploaded').click();ok(!u.memory.has('hsu_token')&&u.$('#upload-controls').disabled&&u.$('#auth-message').textContent.includes('session has expired'),'expired session locks admin functions');
  const forbidden=environment('upload.html',1440,{hsu_token:'test-only-session',hsu_language:'ko'});forbidden.responses.push(json({code:'forbidden'},403));forbidden.boot();await flush();ok(forbidden.$('#auth-message').textContent.includes('권한이 없습니다')&&forbidden.$('#upload-controls').disabled,'forbidden session explicit');
  const publicRead=environment('upload.html',1440,{hsu_token:'test-only-session'});publicRead.responses.push(json({rules:[metadata(idA,'public.pdf','public')]}));publicRead.boot();await flush();publicRead.responses.push(pdfResponse());await publicRead.$('.row-actions .button').click();ok(!publicRead.fetchCalls.at(-1).headers.Authorization,'known public original never depends on stored token');const privateExpired=environment('upload.html',390,{hsu_token:'test-only-session',hsu_language:'en'});privateExpired.responses.push(json({rules:[metadata()]}));privateExpired.boot();await flush();privateExpired.responses.push(json({code:'session_expired'},401));await privateExpired.$('.row-actions .button').click();ok(!privateExpired.memory.has('hsu_token')&&privateExpired.$('#upload-controls').disabled,'protected-original expiry immediately locks document manager');ok(privateExpired.$('#auth-message').textContent.includes('session has expired'),'protected-original expiry message persists');console.log('PDF-only uploads, progress, visibility, private originals, deletion and conflict review: PASS');
  console.log(`TOTAL: ${checks} assertions passed. DOM model covers both languages at all 10 required viewport widths; browser layout is checked separately.`);
})().catch(error=>{console.error(error);process.exitCode=1;});
