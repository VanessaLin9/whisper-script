'use strict';
const $ = id => document.getElementById(id);
const params = new URLSearchParams(location.search);
const token = params.get('token') || sessionStorage.getItem('meetingDeskToken') || '';
if (params.has('token')) { sessionStorage.setItem('meetingDeskToken', token); history.replaceState(null, '', '/'); }
let meetings = [], selected = null, draft = null, preview = null, previewKind = null;
let handoffJobId = '';
let promptPreview = null, exportPreview = null;
let processId = null, busy = false, environment = null, editDirty = false;
let meetingsLoading = 0;
let setup = null, wizardPage = 0, wizardMode = 'first', wizardModel = 'medium', wizardModelChosen = false, downloadTimer = null, wizardVerifyFailed = false, gpuPollTimer = null, wizardReturnModel = null, downloadCancelling = false;
let agentConnection = null;
function formatLastSeen(value){
  const date=new Date(value);
  if(Number.isNaN(date.getTime()))return value;
  const zone=Intl.DateTimeFormat().resolvedOptions().timeZone||'';
  const text=new Intl.DateTimeFormat('zh-TW',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}).format(date);
  return zone?text+'（'+zone+'）':text;
}
function agentPanel(data) {
  const box=el('div');
  box.append(el('p',data.status+'。'+data.hint));
  if(data.last_seen)box.append(el('p','上次連線：'+formatLastSeen(data.last_seen),'muted'));
  const addCopy=(title,value)=>{
    if(!value)return;
    const row=el('div',null,'agent-copy-row');
    row.append(el('strong',title));
    const button=el('button',null,'handoff-copy-button');button.type='button';button.title='複製'+title;button.setAttribute('aria-label','複製'+title);
    for(const icon of $('handoffCopy').querySelectorAll('svg'))button.append(icon.cloneNode(true));
    button.addEventListener('click',async()=>{try{await navigator.clipboard.writeText(value);button.classList.add('copied');setTimeout(()=>button.classList.remove('copied'),1800);}catch(e){notify('複製失敗，請手動選取文字。','error');}});
    row.append(button);const code=el('pre',value,'agent-code');row.append(code);box.append(row);
  };
  addCopy('MCP 設定',data.config_json);
  addCopy('給 AI 助理的一句話指令',data.instruction);
  if(data.install_command)addCopy('安裝指令',data.install_command);
  const details=el('details');details.append(el('summary','貼到哪裡？'));
  details.append(el('p','Cursor：MCP 設定中的 mcp.json。Codex：請助理加入 config.toml。Claude Desktop：設定中的 claude_desktop_config.json。'));
  box.append(details);
  const test=el('button','測試連線','button secondary agent-test-button');test.type='button';test.addEventListener('click',testAgentConnection);box.append(test);
  const result=el('p',null,'muted');result.setAttribute('role','status');box.append(result);
  return box;
}
async function loadAgentConnection(){agentConnection=await api('/api/agent-connection');for(const id of ['wizardAgentContent','settingsAgentContent'])$(id).replaceChildren(agentPanel(agentConnection));updateActions();}
async function testAgentConnection(){
  if(busy||processId)return;
  const panels=[$('wizardAgentContent'),$('settingsAgentContent')];
  for(const panel of panels){panel.querySelector('.agent-test-button').disabled=true;panel.querySelector('[role="status"]').textContent='檢查中…';}
  try {
    await loadAgentConnection();
    const checked=new Date().toLocaleTimeString('zh-TW');
    const message=(agentConnection.server_ok?'檢查通過':'檢查未通過')+'（'+checked+'）：'+agentConnection.hint;
    for(const panel of panels)panel.querySelector('[role="status"]').textContent=message;
  } catch(e) {
    const message='檢查失敗（'+new Date().toLocaleTimeString('zh-TW')+'）：'+e.message;
    for(const panel of panels)panel.querySelector('[role="status"]').textContent=message;
  } finally {
    for(const panel of panels)panel.querySelector('.agent-test-button').disabled=false;
  }
}
const progressLabels = {validate_input:'檢查音訊',check_outputs:'檢查輸出',normalize:'準備音訊',transcribe:'Whisper 正在轉錄',validate_artifacts:'檢查逐字稿',cleanup:'整理產物',preclean:'整理逐字稿段落'};
const kindLabels = {raw:'原始稿',prepared:'預清洗稿',corrected:'人工訂正',cleaned:'清洗稿',notes:'會議記錄',srt:'時間軸'};
const actionButtons = ['promptsButton','guideTemplate','guideImport','guideFolder','guideDismiss','openPromptsDir','createTemplate','refreshPrompts','exportPrompts','applyExportPrompts','previewPrompts','applyPrompts','refresh','openImport','welcomeImport','rename','showFolder','deleteMeeting','process','retranscribe','handoffClean','importJob','importCleaned','review','handoffNotes','importNotes','saveNotesFormat','submitNotesFormat','deleteNotesFormat','edit','jobsToggle','refreshJobs','settingsButton','browseAudio','startAudio','revealAudio','openAdvanced','saveRename','saveSettings','downloadGpu','cancelGpu','removeGpu','saveEdit','submitCleaned','copyFolder'];
let promptGuideDismissed = sessionStorage.getItem('meetingDeskPromptGuide')==='dismissed';
let customPromptCount = 0;
let notesFormats=[];
let notesFormatMode='create', notesFormatOriginal='', notesKeyEdited=false, notesKeyRequest=0, notesKeySynced=true;
async function loadNotesFormats(preferred) {
  const current=preferred||$('notesFormat').value||'auto';
  notesFormats=(await action('list_notes_formats')).formats||[];
  $('notesFormat').replaceChildren();
  for(const item of notesFormats) { const option=el('option',item.label); option.value=item.key; $('notesFormat').append(option); }
  $('notesFormat').value=notesFormats.some(item=>item.key===current)?current:'auto';
}
let revealTimer = null;
window.meetingDeskRevealSettings = async function(section='gpu') {
  try {
    const pending = await api('/api/ui/reveal');
    const request = pending.request;
    if (!request) return;
    await refreshSetup();
    await loadEnvironment();
    if (!$('settingsDialog').open) openDialog('settingsDialog');
    const target = $(request.highlight);
    if (!target) return;
    if (request.highlight === 'gpuProgress') {
      const state = await api('/api/gpu/status');
      $('gpuProgress').hidden = false;
      $('gpuProgress').value = Math.round(100 * (state.downloaded || 0) / (state.total || 1));
    }
    document.querySelectorAll('.reveal-highlight').forEach(node=>node.classList.remove('reveal-highlight'));
    target.scrollIntoView({behavior:'smooth',block:'center'});
    target.classList.add('reveal-highlight');
    target.insertAdjacentElement('afterend',$('settingsRevealHint'));
    $('settingsRevealHint').textContent = request.message;
    $('settingsRevealHint').hidden = false;
    clearTimeout(revealTimer);
    revealTimer = setTimeout(()=>{target.classList.remove('reveal-highlight');$('settingsRevealHint').hidden=true;},5000);
    if (request.section === 'gpu') pollGpu().catch(()=>{});
  } catch(e) { notify(e.message,'error'); }
};
if (token) setInterval(()=>window.meetingDeskRevealSettings('gpu'),1200);
window.meetingDeskConfirmClose = async () => {
  try {
    if(processId && !await ask('關閉 Meeting Desk','轉錄仍在進行。要取消轉錄並關閉視窗嗎？',{danger:true,yes:'取消並關閉'})) {
      await api('/api/window/cancel-close',{});
      return;
    }
    if(processId) {
      await api('/api/process/'+processId+'/cancel',{});
      $('progress').textContent='正在取消轉錄…';
      while(processId) await new Promise(resolve=>setTimeout(resolve,200));
    }
    await api('/api/window/close',{});
  } catch(e) {
    notify(e.message,'error');
    try { await api('/api/window/cancel-close',{}); }
    catch(cancelError) { notify(cancelError.message,'error'); }
  }
};
function el(tag, value, className) { const node=document.createElement(tag); node.textContent=value == null ? '' : String(value); if(className) node.className=className; return node; }
function notify(message, type='info', detail='') { $('noticeText').textContent=message; $('notice').dataset.type=type; $('notice').hidden=!message; $('noticeDetails').hidden=!detail; $('noticeDetails').open=false; $('noticeDetailText').textContent=detail; if($('promptsDialog').open) { $('promptsMessage').textContent=message; $('promptsMessage').hidden=!message; } }
function readableError(error) {
  const message=error.message||'操作失敗。';
  if(/\/Users\/|[A-Z]:\\|Workspace outputs|\[check_conflicts\]/.test(message)||(/[A-Za-z]{4,} /.test(message)&&!/[\u3400-\u9fff]/.test(message)))
    return {message:'音檔匯入或轉錄未完成。請檢查音檔、模型及可用空間。',detail:message};
  return {message,detail:''};
}
async function api(path, body) {
  const response=await fetch(path,{method:body===undefined?'GET':'POST',headers:{'X-Meeting-Desk-Token':token,...(body===undefined?{}:{'Content-Type':'application/json'})},body:body===undefined?undefined:JSON.stringify(body),cache:'no-store'});
  const data=await response.json();
  if(!response.ok||!data.ok) { const error=new Error(data.error||'操作失敗。'); error.existingMeeting=data.existing_meeting; throw error; }
  return data;
}
const action=(name,fields={})=>api('/api/action',{action:name,...fields});
function syncBusy() {
  document.body.classList.toggle('is-busy',busy||!!processId);
  for(const id of actionButtons) $(id).disabled=busy||!!processId;
  for(const button of document.querySelectorAll('#meetings button,#kinds button')) button.disabled=busy||!!processId;
  for(const input of document.querySelectorAll('input,select,textarea')) input.disabled=busy||!!processId;
  $('cancelProcess').disabled=busy||!processId;
  if(!busy&&!processId) { updateActions(); $('applyPrompts').disabled=!promptPreview||!promptPreview.planned_count; }
}
async function run(fn) { if(busy||processId) return; busy=true; syncBusy(); try { await fn(); } catch(e) { if(e.existingMeeting?.id){if($('importDialog').open)closeDialog('importDialog');$('meetingSearch').value='';await loadMeetings(e.existingMeeting.id).catch(()=>{});} const shown=readableError(e);notify(shown.message,e.existingMeeting?.id?'info':'error',shown.detail); } finally { busy=false; syncBusy(); } }
function openDialog(id) { $(id).showModal(); const first=$(id).querySelector('input:not([disabled]),button:not(.dialog-close)'); first?.focus(); }
function closeDialog(id) { if ($(id).open) $(id).close(); }
function ask(title,message,{danger=false,yes='確認'}={}) {
  return new Promise(resolve=>{
    const dialog=$('confirmDialog'); $('confirmTitle').textContent=title; $('confirmMessage').textContent=message;
    $('confirmYes').textContent=yes; $('confirmYes').className='button '+(danger?'danger':'primary');
    const finish=value=>{ dialog.close(); resolve(value); };
    $('confirmYes').onclick=()=>finish(true); $('confirmCancel').onclick=()=>finish(false); $('confirmClose').onclick=()=>finish(false);
    dialog.oncancel=event=>{event.preventDefault();finish(false);}; openDialog('confirmDialog');
  });
}
function renderMeetings() {
  const query=$('meetingSearch').value.trim().toLocaleLowerCase();
  $('meetingCount').textContent=String(meetings.length);
  const list=$('meetings'); list.replaceChildren();
  const shown=meetings.filter(m=>(m.title+' '+m.date).toLocaleLowerCase().includes(query));
  if(!shown.length) { list.append(el('p',meetings.length?'沒有符合搜尋的會議。':'還沒有會議。從右上角匯入第一段錄音。','empty-list')); return; }
  for(const meeting of shown) {
    const button=document.createElement('button'); button.type='button'; button.className='meeting-item'; button.dataset.meetingId=meeting.id;
    if(selected?.id===meeting.id) { button.classList.add('selected'); button.setAttribute('aria-current','true'); }
    const top=el('span',null,'meeting-item-top'); top.append(el('strong',meeting.title)); top.append(el('span',meeting.reviewed?'✓':meeting.cleaned?'●':meeting.prepared?'◐':'○','status-dot'));
    button.append(top,el('span',meeting.date+' · '+meeting.status,'meeting-meta'));
    button.addEventListener('click',()=>run(()=>choose(meeting.id)));
    list.append(button);
  }
}
function updateActions() {
  if(!selected) return;
  const m=selected, ready=!!$('profile').value, notesReady=!!$('notesFormat').value;
  if(m.needs_organization){$('retranscribe').hidden=true;return;}
  $('process').hidden=!!m.prepared;
  $('retranscribe').hidden=!m.raw;
  $('process').textContent=m.raw?'整理逐字稿':'轉錄並整理';
  $('cleanActions').hidden=!m.prepared;
  $('handoffClean').hidden=!m.prepared;
  $('handoffClean').disabled=!ready;
  $('importJob').hidden=!m.prepared;
  $('importCleaned').hidden=!m.prepared;
  $('review').hidden=!m.cleaned||!!m.reviewed;
  $('reviewedBadge').hidden=!m.reviewed;
  $('notesOptions').hidden=!m.reviewed;
  $('handoffNotes').hidden=!m.reviewed;
  $('handoffNotes').disabled=!notesReady;
  $('handoffNotes').title='';
  $('importNotes').hidden=!m.reviewed;
  $('actionHint').textContent=!m.prepared?'下一步：按「轉錄並整理」，產生 TXT／SRT。':m.cleaned&&!m.reviewed?'下一步：對照原始稿與清洗稿，按「已檢查，確認清洗稿」。':m.notes?'會議記錄已匯入，可在下方預覽；需要新版時可重新準備交接。':m.reviewed?m.next_step:m.clean_handoff?'下一步：把剪貼簿裡的指令貼給你的 AI 助理，完成後按「匯入清洗工作結果」。':!ready?'下一步：先選清洗選項，再按「清洗」交給 AI 助理。不清洗、直接使用 TXT／SRT 也可以。':'下一步：按「清洗」交給 AI 助理；完成後按「匯入清洗工作結果」。不清洗、直接使用 TXT／SRT 也可以。';
  document.querySelectorAll('.next-highlight').forEach(node=>node.classList.remove('next-highlight'));
  const nextId=!m.prepared?'process':m.cleaned&&!m.reviewed?'review':m.reviewed&&!m.notes?'handoffNotes':m.reviewed?null:m.clean_handoff?'importJob':'handoffClean';
  if(nextId&&!$(nextId).disabled) $(nextId).classList.add('next-highlight');
  if(m.prepared&&!m.cleaned&&agentConnection?.status!=='已接上') $('actionHint').textContent='先到「接上 AI 助理」設定，才能請助理清洗。也可直接使用 TXT／SRT。';
  for(const [id,done] of [['step1',true],['step2',m.prepared],['step3',m.cleaned],['step4',m.reviewed]]) $(id).classList.toggle('done',!!done);
  for(const button of $('kinds').querySelectorAll('button')) {
    const kind=button.dataset.kind; const available=kind==='srt'?m.raw:!!m[kind];
    button.hidden=kind==='corrected'&&!m.corrected;
    button.disabled=!available;
    button.classList.toggle('active',kind===previewKind);
    button.setAttribute('aria-selected',String(kind===previewKind));
    if(!available) button.title='尚未產生'+kindLabels[kind]; else button.removeAttribute('title');
  }
  $('edit').disabled=!preview?.editable;
  if(busy||processId) {
    for(const id of actionButtons) $(id).disabled=true;
    for(const button of $('kinds').querySelectorAll('button')) button.disabled=true;
  }
}
function previewAvailable(meeting, kind) {
  if(!meeting||!kind) return false;
  if(kind==='srt') return !!meeting.raw;
  if(kind==='corrected') return !!meeting.corrected;
  return !!meeting[kind];
}
function updatePromptGuide() {
  $('promptGuide').hidden=customPromptCount>0||promptGuideDismissed||!!selected;
}
async function choose(id) {
  const previousId=selected?.id;
  const keepKind=selected&&selected.id===id?previewKind:null;
  selected=meetings.find(m=>m.id===id)||null;
  if(!keepKind) { preview=null; previewKind=null; }
  if(selected&&selected.id!==previousId) $('profile').value=cleanProfileKey(environment?.profiles||[], '', selected.profile);
  $('welcome').hidden=!!selected; $('detail').hidden=!selected;
  $('welcomeImport').classList.toggle('next-highlight',!selected);
  updatePromptGuide();
  renderMeetings();
  if(!selected) return;
  renderSelectedMeeting();
  if(selected.needs_organization) return;
  if(keepKind&&previewAvailable(selected, keepKind)) { await loadPreview(keepKind); return; }
  preview=null; previewKind=null;
  const first=selected.notes?'notes':selected.corrected?'corrected':selected.prepared?'prepared':selected.raw?'raw':null;
  if(first) await loadPreview(first); else { $('preview').textContent='尚未產生稿件。請先轉錄並整理音檔。'; $('previewPath').textContent=''; }
}
function renderSelectedMeeting() {
  $('notesFormat').value=notesFormats.some(item=>item.key===selected.notes_format)?selected.notes_format:'auto';
  $('notesProfile').value=[...$('notesProfile').options].some(item=>item.value===selected.notes_profile)?selected.notes_profile:'';
  $('meetingTitle').textContent=selected.title;
  $('meetingStatus').textContent=selected.date+' · '+selected.status;
  $('meetingError').textContent=selected.error||''; $('meetingError').hidden=!selected.error;
  const files=selected.files||{};
  $('txtPath').textContent=files.raw?'TXT：'+files.raw:'';
  $('srtPath').textContent=files.srt?'SRT：'+files.srt:'';
  $('outputFiles').hidden=!files.raw&&!files.srt;
  $('meetingWarnings').textContent=(selected.warnings||[]).map(w=>w.message).join(' '); $('meetingWarnings').hidden=!selected.warnings?.length;
  const organize=!!selected.needs_organization;
  $('organizeMeeting').hidden=!organize;
  $('detail').querySelector('.steps').hidden=organize;
  $('detail').querySelector('.action-card').hidden=organize;
  $('detail').querySelector('.transcript-card').hidden=organize;
  $('organizeMessage').textContent=selected.organization_message||'';
  $('splitGuidance').hidden=(selected.raw_candidates||[]).length<=1;
  $('missingGuidance').hidden=(selected.raw_candidates||[]).length>0;
  $('rawChoices').replaceChildren();
  for(const filename of selected.raw_candidates||[]) {
    const button=el('button','處理「'+filename+'」','button primary'); button.type='button';
    button.addEventListener('click',()=>run(async()=>{
      await action('select_raw',{folder:selected.id,filename});
      notify('已選擇逐字稿。現在可以整理這場會議；其他檔案仍留在原資料夾。','success');
      await loadMeetings(selected.id);
    }));
    $('rawChoices').append(button);
  }
  if(organize) { $('preview').textContent=''; $('previewPath').textContent=''; return; }
  updateActions();
}
async function loadMeetings(preferredId=selected?.id) {
  meetingsLoading++;
  try {
    const data=await action('list'); meetings=data.meetings||[];
    if(data.warnings?.length) notify(data.warnings.join('；'),'info');
    await choose(preferredId);
  } finally { meetingsLoading--; }
}
async function pollMeetings() {
  if(document.hidden||busy||processId||meetingsLoading||!$('wizard').hidden||document.querySelector('dialog[open]')) return;
  meetingsLoading++;
  try {
    const data=await action('list');
    if(document.hidden||busy||processId||!$('wizard').hidden||document.querySelector('dialog[open]')) return;
    const current=data.meetings||[];
    if(JSON.stringify(current)===JSON.stringify(meetings)) return;
    meetings=current;
    const previousId=selected?.id;
    selected=meetings.find(meeting=>meeting.id===previousId)||null;
    if(previousId&&!selected) {
      await choose(null);
    } else {
      renderMeetings();
      if(selected) renderSelectedMeeting();
    }
  } catch(e) { /* Keep the current list until the next poll. */ }
  finally { meetingsLoading--; }
}
if(token) setInterval(pollMeetings,5000);
async function loadPreview(kind) {
  if(!selected) return;
  previewKind=kind; preview=null; $('preview').textContent='正在載入稿件…'; $('previewPath').textContent=''; updateActions();
  try { preview=await action('preview',{folder:selected.id,kind}); $('preview').textContent=preview.text||'這份稿件目前沒有文字。'; $('previewPath').textContent=preview.path||''; }
  catch(e) { $('preview').textContent='無法載入'+kindLabels[kind]+'。'; throw e; }
  finally { updateActions(); }
}
function cleanProfileKey(profiles, previous='', remembered='') {
  const available=profiles.filter(profile=>profile.available);
  return [previous, remembered, 'builtin-proofread', available[0]?.key].find(key=>available.some(profile=>profile.key===key))||'';
}
async function loadEnvironment() {
  environment=await action('environment'); const s=environment.settings;
  await loadAgentConnection();
  $('outputRoot').value=s.output_root||''; $('whisperRoot').value=s.whisper_root||''; $('model').value=s.model||'base'; $('threads').value=s.threads||''; $('autoThreads').textContent='自動使用 '+environment.auto_threads+' 個執行緒'; $('accelerator').value=s.accelerator||'auto'; $('language').value=s.language||'auto';
  if(setup?.frozen) {
    $('model').replaceChildren();
    for(const name of ['small','medium']) { const spec=setup.models[name]; const preferred=setup.recommended_model||'medium'; const option=el('option',name+(name===preferred?'（建議）':'')+'：'+(spec.downloaded?'已下載':'需要下載（約 '+Math.round(spec.size/1000000)+' MB）')+(name==='medium'&&setup.windows&&!environment.gpu?.detected?'；沒有顯卡加速，轉錄會明顯變慢':'')); option.value=name; $('model').append(option); }
    $('model').value=s.model;
    $('deleteModel').hidden=false;
  }
  renderGpu();
  $('checks').replaceChildren(...(environment.checks||[]).map(c=>el('p',(c.ok?'✓ ':'✕ ')+c.name,c.ok?'check-ok':'check-error')));
  const previous=$('profile').value; $('profile').replaceChildren(); const empty=el('option',(environment.profiles||[]).some(profile=>profile.available)?'選擇提示詞':'尚未設定提示詞'); empty.value=''; $('profile').append(empty);
  for(const profile of environment.profiles||[]) { const option=el('option',profile.label); option.value=profile.key; option.disabled=!profile.available; $('profile').append(option); }
  const own=(environment.profiles||[]).filter(p=>p.available&&p.key!=='builtin-proofread');
  customPromptCount=own.length;
  $('profile').value=cleanProfileKey(environment.profiles||[],previous,selected?.profile);
  $('notesProfile').replaceChildren(el('option','不使用'));
  $('notesProfile').firstChild.value='';
  for(const profile of own) { const option=el('option',profile.label); option.value=profile.key; $('notesProfile').append(option); }
  await loadNotesFormats();
  updatePromptGuide();
  updateActions();
}
async function refreshPrompts() {
  const info=await action('prompts_info');
  $('promptsCount').textContent='目前有 '+info.count+' 份提示詞';
  $('promptsPath').textContent=info.path;
  await loadEnvironment();
}
async function managePrompts({focusImport=false}={}) {
  await refreshPrompts(); openDialog('promptsDialog');
  if(focusImport) $('promptsSource').focus();
}
function clearPromptPreview() {
  promptPreview=null; $('promptsPreview').hidden=true; $('applyPrompts').disabled=true;
}
async function createTemplate() {
  const data=await action('create_prompt_template');
  clearPromptPreview(); await refreshPrompts();
  if(!$('promptsDialog').open) openDialog('promptsDialog');
  notify('已建立「'+data.title+'」：'+data.path+'。請開啟提示詞資料夾，編輯內容後重新整理提示詞。','success');
}
async function previewPrompts() {
  const fields={source:$('promptsSource').value.trim(),on_conflict:$('renamePromptConflicts').checked?'rename':'skip'};
  clearPromptPreview();
  const data=await action('import_prompts',{...fields,dry_run:true});
  promptPreview={...data,fields};
  const wrap=$('promptsPreview'); wrap.replaceChildren(); wrap.hidden=false;
  wrap.append(el('p','新增 '+data.counts.new+' 份、衝突 '+data.counts.conflict+' 份、無效 '+data.counts.invalid+' 份；將匯入 '+data.planned_count+' 份。'));
  const labels={new:'新增',conflict:'衝突',invalid:'無效'};
  for(const item of data.items) wrap.append(el('p',item.file+' · '+(item.title||item.key||'無法讀取提示詞')+' · '+labels[item.status]+(item.target_key&&item.target_key!==item.key?' → '+item.target_key:'')+(item.reason?'：'+item.reason:'')));
  if(!data.items.length) wrap.append(el('p','來源沒有提示詞 Markdown 檔。'));
}
async function applyPrompts() {
  if(!promptPreview) throw new Error('請先預覽匯入。');
  const pending=promptPreview;
  if(!await ask('匯入提示詞','確認匯入 '+pending.planned_count+' 份提示詞？既有檔案不會被覆蓋。')) return;
  const data=await action('import_prompts',{...pending.fields,dry_run:false,preview_token:pending.preview_token});
  clearPromptPreview(); await refreshPrompts();
  notify('已匯入 '+data.imported.length+' 份提示詞。接著可選擇提示詞建立清洗工作。','success');
}
async function exportPrompts() {
  const destination=$('promptsDestination').value.trim();
  clearExportPreview();
  const data=await action('export_prompts',{destination,dry_run:true});
  exportPreview={destination,preview_token:data.preview_token};
  const wrap=$('exportPreview'); wrap.replaceChildren(); wrap.hidden=false;
  wrap.append(el('p','可匯出 '+data.count+' 份，略過 '+data.skipped.length+' 份。檔案只會存在你的電腦；分享前請自行檢查內容。'));
  for(const item of data.skipped) wrap.append(el('p',item.file+'：'+item.reason));
  for(const item of data.warnings) for(const finding of item.categories)
    wrap.append(el('p',item.key+' · '+item.title+'：'+finding.category+'，'+finding.count+' 次。'));
  if(data.warnings.length) wrap.prepend(el('p','以下提示詞含可能敏感的內容，請選擇匯出方式。'));
  $('exportWarningChoice').hidden=!data.warnings.length;
  $('applyExportPrompts').hidden=false; $('applyExportPrompts').disabled=false;
}
function clearExportPreview() {
  exportPreview=null; $('exportPreview').hidden=true; $('exportWarningChoice').hidden=true;
  $('applyExportPrompts').hidden=true; $('applyExportPrompts').disabled=true;
}
async function applyExportPrompts() {
  if(!exportPreview) throw new Error('請先預覽匯出。');
  const pending=exportPreview;
  const on_warning=$('exportWarningChoice').hidden?'all':document.querySelector('input[name="exportWarning"]:checked').value;
  const preview=on_warning==='all'?pending:await action('export_prompts',{destination:pending.destination,on_warning,dry_run:true});
  if(!await ask('匯出提示詞','確認匯出 '+preview.count+' 份提示詞至：'+pending.destination+'？')) return;
  const data=await action('export_prompts',{destination:pending.destination,on_warning,dry_run:false,preview_token:preview.preview_token});
  clearExportPreview();
  await refreshPrompts();
  notify('已匯出 '+data.count+' 份提示詞至 '+data.destination+(data.skipped.length?'；略過 '+data.skipped.length+' 份無法安全處理的提示詞。':'。'),'success');
}
const jobStage={clean:'清洗',notes:'會議記錄'};
const jobStatus={queued:'等待處理',running:'處理中',done:'已完成',imported:'已匯入',stale:'內容已變更',failed:'失敗'};
const jobLocation={inbox:'交接匣',archive:'封存'};
async function loadJobs() {
  const data=await action('list_jobs',{include_archive:$('archive').checked});
  $('jobCount').textContent=String((data.jobs||[]).length);
  if($('jobsPanel').hidden) return;
  $('jobs').replaceChildren();
  if(!data.jobs?.length&&!data.invalid?.length) { $('jobs').append(el('p','目前沒有 LLM 工作。完成預清洗後，可在會議詳情選內建校字或自訂提示詞建立清洗工作。','empty-list')); return; }
  for(const job of data.jobs||[]) {
    const card=el('article',null,'job'); card.append(el('strong',(jobStage[job.stage]||job.stage||'工作')+' · '+(jobStatus[job.status]||job.status||'待處理')));
    for(const [key,label] of [['job_id','工作 ID'],['location','位置'],['meeting_title','會議'],['job_path','工作檔']]) if(job[key]) card.append(el('p',label+'：'+(key==='location'?(jobLocation[job[key]]||job[key]):job[key])));
    $('jobs').append(card);
  }
  for(const job of data.invalid||[]) $('jobs').append(el('p','無效工作：'+job.job_path+' · '+job.error,'inline-error'));
}
async function mutate(name,fields,success,{title='確認操作',message='確定要繼續嗎？',danger=false,refresh=true,confirm=true}={}) {
  if(confirm&&!await ask(title,message,{danger})) return null;
  const data=await action(name,fields);
  if(refresh) await loadMeetings(data.meeting?.id||selected?.id);
  if(['import_job','import_cleaned'].includes(name)&&data.meeting?.cleaned) await loadPreview('cleaned');
  if(name==='import_notes'&&data.meeting?.notes) await loadPreview('notes');
  if(['handoff','import_job','import_cleaned','import_notes','review'].includes(name)) await loadJobs().catch(()=>{});
  notify(data.notes_job_error?data.notes_job_error:(name==='review'?data.next_step:success),data.notes_job_error?'info':'success');
  return data;
}
let handoffCopyTimer;
async function copyHandoffInstruction() {
  clearTimeout(handoffCopyTimer);
  $('handoffCopy').classList.remove('copied');
  try {
    await navigator.clipboard.writeText($('handoffInstruction').value);
    $('handoffMessage').textContent='已複製，貼給你的 AI 助理就會開始處理。';
    $('handoffCopyStatus').textContent='指令已複製';
    $('handoffCopy').classList.add('copied');
    handoffCopyTimer=setTimeout(()=>{$('handoffCopy').classList.remove('copied');$('handoffCopyStatus').textContent='';},1800);
    return true;
  } catch (_) {
    $('handoffMessage').textContent='請手動複製這段指令，貼給你的 AI 助理就會開始處理。';
    $('handoffCopyStatus').textContent='請手動複製';
    $('handoffInstruction').select();
    return false;
  }
}
async function createHandoff(summary) {
  if(!selected||!await ask(summary?'準備會議記錄交接':'建立清洗工作',summary?'確認建立會議記錄工作？':'確認建立 LLM 清洗工作？')) return;
  const data=await action('handoff',{folder:selected.id,profile:summary?$('notesProfile').value:$('profile').value,summary,notes_format:summary?$('notesFormat').value:'auto'});
  await presentHandoff(data,summary);
}
async function presentHandoff(data,summary) {
  if(!data.agent_instruction) return;
  handoffJobId=data.job_id;
  $('handoffTitle').textContent=summary?'會議記錄工作準備好了':'清洗工作準備好了';
  $('handoffInstruction').value=data.agent_instruction;
  $('handoffMessage').textContent='已複製，貼給你的 AI 助理就會開始處理。';
  $('handoffCopyStatus').textContent='';
  $('handoffCopy').classList.remove('copied');
  openDialog('handoffDialog');
  $('handoffDone').focus();
  const copied=await copyHandoffInstruction();
  if(data.meeting?.id) await loadMeetings(data.meeting.id).catch(()=>{});
  await loadJobs().catch(()=>{});
  $('actionHint').textContent=copied?'下一步：把剪貼簿裡的指令貼給你的 AI 助理。處理完回到這裡匯入結果。':'下一步：複製說明框中的指令，貼給你的 AI 助理。處理完回到這裡匯入結果。';
}
function updateWordCount() { const value=[...$('editFields').querySelectorAll('textarea')].map(e=>e.value).join(''); $('wordCount').textContent=value.replace(/\s/g,'').length+' 字'; }
function editPreview() {
  if(!preview?.editable) return;
  const wrap=$('editFields'); wrap.replaceChildren();
  const srt=previewKind==='srt'; $('editHelp').textContent=srt?'只能修改逐段字幕文字；序號、時間碼與順序固定。':previewKind==='cleaned'?'儲存後會更新目前的清洗稿，舊版保留；請重新檢查並確認清洗稿。':'儲存後會建立人工訂正版本，原始稿與預清洗稿仍可對照。';
  if(srt) for(const cue of preview.cues||[]) { const row=el('div',null,'cue'); row.append(el('p','#'+cue.number+' · '+cue.time)); const field=document.createElement('textarea'); field.value=cue.text; field.dataset.id=cue.id; row.append(field); wrap.append(row); }
  else { const field=document.createElement('textarea'); field.value=preview.text||''; wrap.append(field); }
  editDirty=false; updateWordCount(); openDialog('editDialog');
}
async function saveEdit() {
  if(!selected||!preview) return;
  const fields={folder:selected.id,kind:previewKind,token:preview.token};
  if(previewKind==='srt') fields.cues=[...$('editFields').querySelectorAll('textarea')].map(e=>({id:Number(e.dataset.id),text:e.value}));
  else fields.text=$('editFields').querySelector('textarea').value;
  const cleaned=previewKind==='cleaned';
  const editedKind=previewKind;
  const data=await mutate('save_edit',fields,cleaned?'清洗稿已更新，請重新檢查並確認。':'人工訂正已儲存。',{title:cleaned?'儲存清洗稿':'儲存人工訂正',message:cleaned?'將更新目前的清洗稿並保留舊版；儲存後需重新確認。確定儲存嗎？':'儲存後會保留舊版稿件。確認儲存嗎？'});
  if(data) { editDirty=false; closeDialog('editDialog'); await loadPreview(data.kind==='corrected'?'corrected':editedKind); }
}
async function startProcess(retranscribe=false) {
  if(!selected)return;
  const warning=retranscribe?await action('retranscribe_warning',{folder:selected.id}):null;
  if(!await ask(retranscribe?'重新轉錄':'開始轉錄',warning?.message||'確認開始轉錄與預清洗？',{yes:retranscribe?'備份並重新轉錄':'開始轉錄',danger:retranscribe}))return;
  notify('');
  const data=await api('/api/process',{action:retranscribe?'retranscribe':'process',folder:selected.id}); processId=data.id;
  $('progressBar').hidden=false; $('progress').textContent='準備轉錄…'; syncBusy(); pollProcess();
}
async function pollProcess() {
  if(!processId) return;
  try {
    const data=await api('/api/process/'+processId);
    const latest=data.events?.at(-1), backend=[...(data.events||[])].reverse().find(event=>event.status==='backend')?.message;
    $('progress').textContent=(latest?(latest.message||progressLabels[latest.stage]||'處理中…'):'處理中…')+(backend?' · '+backend:'');
    if(!data.done) { setTimeout(pollProcess,800); return; }
    processId=null; $('progressBar').hidden=true; syncBusy();
    if(!data.result.ok) throw new Error(data.result.error||'處理未完成。請檢查音檔、模型與磁碟空間後重試。');
    await loadMeetings(); if(selected?.prepared) await loadPreview('prepared');
    const done='轉錄與預清洗完成（'+(data.result.backend||'CPU')+'）。下一步：按「清洗」交給 AI 助理；不清洗、直接使用 TXT／SRT 也可以。';
    notify(selected?.warnings?.length?selected.warnings.map(w=>w.message).join(' ')+' '+done:done,selected?.warnings?.length?'info':'success');
    if(selected?.prepared&&await ask('轉錄完成','要接著清洗嗎？可用內建校字或自訂提示詞交給 AI 助理；不清洗、直接使用 TXT／SRT 也可以。',{yes:'接著清洗'})) {
      ($('profile').value?$('handoffClean'):$('profile')).focus();
      $('handoffClean').scrollIntoView({behavior:'smooth',block:'center'});
    }
  } catch(e) { processId=null; $('progressBar').hidden=true; syncBusy(); const shown=readableError(e);notify(shown.message,'error',shown.detail); await loadMeetings().catch(()=>{}); }
}
function bind(id,fn) { $(id).addEventListener('click',()=>run(fn)); }
$('closeNotice').addEventListener('click',()=>$('notice').hidden=true);
$('meetingSearch').addEventListener('input',renderMeetings);
$('profile').addEventListener('change',updateActions);
async function rememberNotesOptions(){
  if(!selected)return;
  const data=await action('select_notes_options',{folder:selected.id,notes_format:$('notesFormat').value,profile:$('notesProfile').value});
  selected=data.meeting; meetings=meetings.map(item=>item.id===selected.id?selected:item); updateActions();
}
$('notesFormat').addEventListener('change',()=>run(rememberNotesOptions));
$('notesProfile').addEventListener('change',()=>run(rememberNotesOptions));
bind('saveNotesFormat',async()=>{
  const current=notesFormats.find(item=>item.key===$('notesFormat').value);
  const editable=current&&!current.built_in;
  notesFormatMode=editable?'update':'create'; notesFormatOriginal=editable?current.key:''; notesKeyEdited=false; notesKeySynced=true; notesKeyRequest++;
  const draft=await action('suggest_notes_format',{selected:$('notesFormat').value,mode:notesFormatMode,edit_key:notesFormatOriginal});
  $('notesFormatTitle').textContent=editable?'編輯會議記錄格式':'新增會議記錄格式';
  $('notesFormatKey').value=draft.key; $('notesFormatLabel').value=draft.name;
  $('notesFormatDescription').value=draft.description; $('notesFormatAdvanced').open=false;
  openDialog('notesFormatDialog');
});
$('notesFormatLabel').addEventListener('input',async()=>{
  if(notesFormatMode==='update'||notesKeyEdited)return;
  notesKeySynced=false;
  const request=++notesKeyRequest, name=$('notesFormatLabel').value;
  try { const value=await action('normalize_notes_format_key',{value:name,original_key:notesFormatOriginal});
    if(request===notesKeyRequest&&!notesKeyEdited) { $('notesFormatKey').value=value.key; notesKeySynced=true; }
  } catch(e) { if(request===notesKeyRequest) $('notesFormatKey').value=''; }
});
$('notesFormatKey').addEventListener('input',()=>{notesKeyEdited=true;notesKeySynced=true;notesKeyRequest++;});
bind('submitNotesFormat',async()=>{
  const label=$('notesFormatLabel').value.trim();
  const key=notesFormatMode==='update'||notesKeyEdited||notesKeySynced?$('notesFormatKey').value.trim():'';
  const result=await action('save_notes_format',{key,label,description:$('notesFormatDescription').value.trim(),mode:notesFormatMode,original_key:notesFormatOriginal||undefined});
  closeDialog('notesFormatDialog'); await loadNotesFormats(result.format.key); await rememberNotesOptions(); notify('會議記錄格式已儲存。','success');
});
bind('deleteNotesFormat',async()=>{
  const current=notesFormats.find(item=>item.key===$('notesFormat').value);
  if(!current||current.built_in)throw new Error('請先選一份自訂格式。');
  if(!await ask('刪除自訂格式','確認刪除「'+current.label+'」？',{danger:true,yes:'刪除'}))return;
  await action('delete_notes_format',{key:current.key}); await loadNotesFormats('auto'); await rememberNotesOptions(); notify('自訂格式已刪除。','success');
});
$('archive').addEventListener('change',()=>run(loadJobs));
$('editFields').addEventListener('input',()=>{editDirty=true;updateWordCount();});
for(const button of document.querySelectorAll('#kinds button')) button.addEventListener('click',()=>run(()=>loadPreview(button.dataset.kind)));
for(const button of document.querySelectorAll('[data-close]')) button.addEventListener('click',()=>closeDialog(button.dataset.close));
for(const button of document.querySelectorAll('.dialog-close[value="cancel"]')) button.addEventListener('click',()=>{if(button.closest('dialog').id!=='editDialog')button.closest('dialog').close();});
for(const id of ['openImport','welcomeImport']) bind(id,()=>{openDialog('importDialog');});
bind('refresh',async()=>{await loadMeetings();await loadJobs().catch(()=>{});});
bind('jobsToggle',async()=>{const open=$('jobsPanel').hidden; $('jobsPanel').hidden=!open; $('jobsToggle').setAttribute('aria-expanded',String(open)); if(open) await loadJobs();});
bind('refreshJobs',loadJobs);
bind('promptsButton',()=>managePrompts());
bind('guideImport',()=>managePrompts({focusImport:true}));
for(const id of ['guideTemplate','createTemplate']) bind(id,createTemplate);
for(const id of ['guideFolder','openPromptsDir']) bind(id,async()=>{await action('open_prompts_dir');await managePrompts();notify('提示詞資料夾已開啟。請新增含 key、title 的 Markdown 檔，再重新整理提示詞。');});
bind('refreshPrompts',async()=>{clearPromptPreview();await refreshPrompts();});
bind('previewPrompts',previewPrompts);
bind('applyPrompts',applyPrompts);
bind('exportPrompts',exportPrompts);
bind('applyExportPrompts',applyExportPrompts);
$('promptsDestination').addEventListener('input',clearExportPreview);
$('promptsSource').addEventListener('input',clearPromptPreview);
$('renamePromptConflicts').addEventListener('change',clearPromptPreview);
bind('settingsButton',async()=>{await refreshSetup();await loadEnvironment();openDialog('settingsDialog');pollGpu();});
bind('rename',()=>{if(!selected)return;$('renameTitle').value=selected.title;openDialog('renameDialog');});
bind('saveRename',async()=>{if(!selected)return; const title=$('renameTitle').value.trim(); if(title===selected.title){closeDialog('renameDialog');return;} const data=await mutate('rename',{folder:selected.id,title,expected_title:selected.title},'會議名稱已更新。',{title:'修改會議名稱',message:'確認儲存新的會議名稱？'});if(data)closeDialog('renameDialog');});
bind('showFolder',()=>{if(!selected)return;$('folderPath').textContent=selected.id;openDialog('pathDialog');});
bind('copyFolder',async()=>{await navigator.clipboard.writeText(selected.id);closeDialog('pathDialog');notify('會議資料夾路徑已複製。','success');});
const audioExt=/\.(m4a|mp3|wav|aac|flac|aiff|aif|mp4|caf|ogg)$/i;
let chosenFile=null, chosenPath='';
async function uploadAudio(file){
  if(!audioExt.test(file.name)) throw new Error('請選擇支援的音訊或影片檔。');
  const response=await fetch('/api/audio/upload',{method:'POST',headers:{'X-Meeting-Desk-Token':token,'X-Meeting-Desk-Filename':encodeURIComponent(file.name),'X-Meeting-Desk-Modified':String(file.lastModified||0)},body:file,cache:'no-store'});
  const data=await response.json();
  if(!response.ok||!data.ok) throw new Error(data.error||'音檔匯入失敗。');
  return data.path;
}
async function chooseAudioFile(){
  const previous=$('chosenAudio').textContent;
  $('chosenAudio').textContent='載入中…';
  try { const data=await api('/api/audio/select',{}); if(data.path){chosenFile=null;chosenPath=data.path;$('audioPath').value='';$('chosenAudio').textContent=data.path;}else $('chosenAudio').textContent=previous; return; }
  catch(e) { if(!e.message.includes('瀏覽器的檔案選擇器')){$('chosenAudio').textContent=previous;throw e;} }
  $('audioFile').click();
}
bind('browseAudio',chooseAudioFile);
bind('openAdvanced',async()=>{await refreshSetup();await loadEnvironment();openDialog('settingsDialog');});
$('audioFile').addEventListener('change',()=>{chosenFile=$('audioFile').files[0]||null;chosenPath='';$('audioPath').value='';$('chosenAudio').textContent=chosenFile?.name||'尚未選擇檔案';});
$('audioFile').addEventListener('cancel',()=>{$('chosenAudio').textContent=chosenFile?.name||chosenPath||'尚未選擇檔案';});
$('audioDrop').addEventListener('dragover',event=>{event.preventDefault();$('audioDrop').classList.add('dragging');});
$('audioDrop').addEventListener('dragleave',()=>$('audioDrop').classList.remove('dragging'));
function receiveAudioDrop(event){event.preventDefault();event.stopPropagation();$('audioDrop').classList.remove('dragging');if(busy||processId){notify('請等目前的轉錄完成，再拖入下一個檔案。');return;}const file=event.dataTransfer.files[0];if(!file)return;if(!audioExt.test(file.name)){notify('請選擇支援的音訊或影片檔。','error');return;}chosenFile=file;chosenPath='';$('audioPath').value='';$('chosenAudio').textContent=file.name;if(!$('importDialog').open)openDialog('importDialog');}
$('audioDrop').addEventListener('drop',receiveAudioDrop);
document.addEventListener('dragover',event=>{if(event.dataTransfer?.types.includes('Files'))event.preventDefault();});
document.addEventListener('drop',event=>{if(event.dataTransfer?.files.length)receiveAudioDrop(event);});
bind('startAudio',async()=>{
  let path=$('audioPath').value.trim()||chosenPath;
  if(!path&&chosenFile){notify('正在把音檔匯入這台電腦，請稍候…');path=await uploadAudio(chosenFile);}
  if(!path) throw new Error('請先瀏覽或拖入音檔。');
  const title=$('audioTitle').value.trim()||(chosenFile?chosenFile.name.replace(audioExt,''):undefined);
  const meeting_time=$('audioTime').value.trim()||undefined;
  const data=await api('/api/audio/start',{path,title,meeting_time});
  chosenFile=null;chosenPath='';$('audioFile').value='';$('audioPath').value='';$('audioTitle').value='';$('audioTime').value='';$('chosenAudio').textContent='尚未選擇檔案';
  closeDialog('importDialog');
  processId=data.id;$('progressBar').hidden=false;$('progress').textContent='準備轉錄…';syncBusy();pollProcess();
  await loadMeetings(data.meeting.id);
});
bind('revealAudio',()=>selected&&api('/api/audio/reveal',{folder:selected.id}));
bind('process',()=>startProcess());
bind('retranscribe',()=>startProcess(true));
bind('deleteMeeting',async()=>{if(!selected)return;const name=selected.title,id=selected.id;if(!await ask('刪除會議','確定刪除「'+name+'」？會刪除這場會議資料夾內的音檔副本、逐字稿、訂正稿、清洗稿、備份和筆記。無法復原。',{danger:true,yes:'刪除會議'}))return;await action('delete_meeting',{folder:id});selected=null;await loadMeetings();notify('已刪除「'+name+'」。','success');});
$('cancelProcess').addEventListener('click',async()=>{if(!processId)return;if(await ask('取消轉錄','目前的轉錄會停止。確認取消？',{danger:true,yes:'取消轉錄'})) { await api('/api/process/'+processId+'/cancel',{});$('progress').textContent='正在取消轉錄…'; }});
bind('handoffClean',()=>createHandoff(false));
bind('guideDismiss',()=>{promptGuideDismissed=true;sessionStorage.setItem('meetingDeskPromptGuide','dismissed');updatePromptGuide();});
bind('importJob',()=>selected&&mutate('import_job',{folder:selected.id},'清洗稿已匯入。下一步：對照預清洗稿，再按「已檢查，確認清洗稿」。',{title:'匯入清洗工作結果',message:'確認匯入 outbox 清洗工作結果？'}));
bind('importCleaned',async()=>{if(!selected)return;let path='';if(selected.cleaned){try{path=(await action('preview',{folder:selected.id,kind:'cleaned'})).path||'';}catch(_){path='';}}$('cleanedPath').value=path;openDialog('cleanedDialog');});
bind('submitCleaned',async()=>{if(!selected)return;const data=await mutate('import_cleaned',{folder:selected.id,path:$('cleanedPath').value.trim()},'清洗稿已匯入。下一步：對照預清洗稿，再按「已檢查，確認清洗稿」。',{title:'從本機 TXT 匯入',message:'匯入後需要重新確認內容。確定繼續嗎？'});if(data)closeDialog('cleanedDialog');});
bind('review',async()=>{if(!selected)return;const data=await mutate('review',{folder:selected.id},'清洗稿已確認，會議記錄工作已自動建立。',{title:'確認清洗稿內容',message:'請先對照原始／預清洗稿：開頭與結尾、議題、實質問答、數字和技術細節仍完整，未新增摘要或捏造內容，不確定的詞彙有標示。長度檢查本身不能代替內容檢查。'});if(data?.notes_job?.agent_instruction)await presentHandoff(data.notes_job,true);});
bind('handoffNotes',()=>createHandoff(true));
bind('handoffCopy',copyHandoffInstruction);
bind('handoffOpenFolder',()=>api('/api/job/reveal',{job_id:handoffJobId}));
bind('handoffDone',()=>closeDialog('handoffDialog'));
bind('importNotes',()=>selected&&mutate('import_notes',{folder:selected.id},'會議記錄草稿已匯入，尚未發布到 Notion。',{title:'匯入會議記錄',message:'確認匯入會議記錄草稿？此操作不會發布到 Notion。'}));
bind('edit',editPreview);bind('saveEdit',saveEdit);
bind('saveSettings',async()=>{const name=$('model').value;if(setup?.frozen&&!setup.models[name]?.downloaded){if(!await ask('下載模型','這個模型尚未下載。要先下載並驗證，再切換設定嗎？',{yes:'下載'}))return;wizardReturnModel=environment?.settings?.model||null;closeDialog('settingsDialog');wizardMode='settings';wizardModel=name;showWizard(3);if(setup.models[name]?.present){$('wizardDownloadText').textContent='正在驗證模型，請稍候…';renderDownloadControls('verifying');await api('/api/model/verify',{model:name});pollModelDownload();}else await startModelDownload();return;}await saveCurrentSettings();});
async function saveCurrentSettings(){const changed=(await action('settings_root_changed',{output_root:$('outputRoot').value})).changed;const data=await mutate('settings',{settings:{output_root:$('outputRoot').value,whisper_root:$('whisperRoot').value,model:$('model').value,language:$('language').value,threads:Number($('threads').value),accelerator:$('accelerator').value}},'設定已儲存，會議清單已更新。',changed?{title:'切換會議資料夾',message:'要切換會議資料夾嗎？清單會顯示新位置的會議，原本的檔案不會搬動。'}:{confirm:false});if(data){closeDialog('settingsDialog');await loadEnvironment();}}
bind('deleteModel',async()=>{const name=$('model').value;if(name===environment.settings.model)throw new Error('目前使用中的模型不能刪除。');if(!setup.models[name]?.downloaded)return;if(!await ask('刪除模型','要刪除已下載的 '+name+' 模型嗎？',{danger:true,yes:'刪除'}))return;await api('/api/model/delete',{model:name});setup=await api('/api/setup');await loadEnvironment();notify('模型已刪除。','success');});
$('openLogs').addEventListener('click',async()=>{try{await api('/api/open-logs',{});}catch(e){notify(e.message,'error');}});
$('editDialog').addEventListener('cancel',event=>{if(editDirty){event.preventDefault();ask('放棄修改','尚未儲存的訂正會遺失。確認放棄？',{danger:true,yes:'放棄修改'}).then(ok=>{if(ok){editDirty=false;closeDialog('editDialog');}});}});
$('editDialog').querySelectorAll('button[value="cancel"]').forEach(button=>button.addEventListener('click',event=>{if(!editDirty)return;event.preventDefault();ask('放棄修改','尚未儲存的訂正會遺失。確認放棄？',{danger:true,yes:'放棄修改'}).then(ok=>{if(ok){editDirty=false;closeDialog('editDialog');}});}));
$('editDialog').addEventListener('close',()=>{editDirty=false;});
document.addEventListener('keydown',event=>{const mod=event.metaKey||event.ctrlKey;if(mod&&event.key.toLowerCase()==='o'){event.preventDefault();if(!busy&&!processId)openDialog('importDialog');}else if(mod&&event.key===','){event.preventDefault();if(!busy&&!processId)run(async()=>{await refreshSetup();await loadEnvironment();openDialog('settingsDialog');pollGpu();});}else if(mod&&event.key.toLowerCase()==='s'&&$('editDialog').open){event.preventDefault();run(saveEdit);}});
function showWizard(page){wizardPage=page;$('wizard').hidden=false;for(const [i,id] of ['wizardWelcome','wizardModels','wizardFolder','wizardDownload','wizardDone','wizardAgent'].entries())$(id).hidden=i!==page;$('wizardStep').textContent=wizardMode==='first'?(page===1?'進階模型':'第 '+({0:1,2:2,3:3,4:4,5:5}[page])+' 步，共 5 步'):'下載模型';$('wizardTitle').textContent=['歡迎使用 Meeting Desk','選擇辨識模型','選擇會議資料夾','下載辨識模型','轉錄準備完成','接上 AI 助理'][page];$('wizardBack').hidden=page===0||page>=3;$('wizardSkipAgent').hidden=page!==5;$('wizardNext').hidden=page===3;$('wizardNext').textContent=page===5?'完成，開始使用':page===2?'開始下載':'下一步';if(page===3)renderDownloadControls('idle');if(page===5)loadAgentConnection().catch(e=>notify(e.message,'error'));}
function formatSize(bytes){return bytes>=1000000000?(bytes/1000000000).toFixed(2)+' GB':(bytes/1000000).toFixed(0)+' MB';}
function cancelledDownloadMessage(downloaded){return downloaded?'已取消下載。已下載 '+formatSize(downloaded)+'，可以稍後續傳。':'已取消下載。可以稍後續傳。';}
function usableWorkbenchModelFrom(models, previous){if(previous&&models?.[previous]?.downloaded)return previous;for(const name of ['medium','small'])if(models?.[name]?.downloaded)return name;return null;}
function canReturnToWorkbenchFrom(mode, wizardNeeded, models, previous){return !!usableWorkbenchModelFrom(models, previous)&&(mode==='settings'||!wizardNeeded);}
function downloadCancelActive(status){return status==='downloading'||status==='verifying'||status==='cancelling';}
function stopDownloadPoll(){if(downloadTimer){clearTimeout(downloadTimer);downloadTimer=null;}}
function usableWorkbenchModel(){return usableWorkbenchModelFrom(setup?.models, wizardReturnModel||environment?.settings?.model);}
function canReturnToWorkbench(){return canReturnToWorkbenchFrom(wizardMode, !!setup?.wizard, setup?.models, wizardReturnModel||environment?.settings?.model);}
function renderDownloadControls(status, downloaded=0){const cancelling=downloadCancelling||status==='cancelling';const active=downloadCancelActive(status)||cancelling;const cancelled=!cancelling&&(status==='cancelled'||(status==='idle'&&downloaded>0));$('wizardCancel').hidden=!active;$('wizardCancel').disabled=!active||cancelling;if($('wizardResume'))$('wizardResume').hidden=!cancelled;if(cancelled)$('wizardRetry').hidden=true;if($('wizardReturn'))$('wizardReturn').hidden=!(canReturnToWorkbench()&&!active);}
async function returnToWorkbench(){const name=usableWorkbenchModel();if(!name||!canReturnToWorkbench())return;stopDownloadPoll();$('wizard').hidden=true;if($('settingsDialog').open)closeDialog('settingsDialog');wizardMode='first';try{await refreshSetup();if(!environment)await loadEnvironment();const current=environment?.settings?.model;if(current!==name){const s=environment.settings;await action('settings',{settings:{output_root:s.output_root,whisper_root:s.whisper_root,model:name,language:s.language,threads:s.threads||0,accelerator:s.accelerator||'auto'}});}await loadEnvironment();if($('model'))$('model').value=name;await loadMeetings().catch(()=>{});notify('已回到工作台，目前使用 '+name+' 模型。','success');}catch(e){notify(e.message,'error');}}
async function cancelModelDownload(){if(downloadCancelling)return;if($('wizardCancel').disabled||$('wizardCancel').hidden){stopDownloadPoll();await pollModelDownload();return;}downloadCancelling=true;$('wizardCancel').disabled=true;$('wizardDownloadText').textContent='正在取消下載…';try{await api('/api/model/cancel',{});stopDownloadPoll();await pollModelDownload();}catch(e){downloadCancelling=false;$('wizardDownloadText').textContent=e.message;$('wizardCancel').disabled=false;$('wizardCancel').hidden=false;}}
$('wizardGpuYes').addEventListener('change',()=>{$('wizardGpuChoiceText').textContent=$('wizardGpuYes').checked?'✓ 已選擇下載 GPU 加速套件':'下載 GPU 加速套件（尚未勾選）';});
function selectedWizardModel(){return document.querySelector('input[name="wizardModel"]:checked')?.value||'medium';}
document.querySelectorAll('input[name="wizardModel"]').forEach(radio=>radio.addEventListener('change',()=>{wizardModelChosen=true;wizardModel=selectedWizardModel();}));
async function refreshSetup(){setup=await api('/api/setup');$('wizardGpuOffer').hidden=!setup.gpu?.offer; const preferred=setup.recommended_model||'medium'; if(!wizardModelChosen){document.querySelector('input[name="wizardModel"][value="'+preferred+'"]').checked=true;wizardModel=preferred;} $('wizardFree').textContent=formatSize(setup.free);for(const name of ['small','medium']){const spec=setup.models[name];const radio=document.querySelector('input[name="wizardModel"][value="'+name+'"]');radio.disabled=!spec.downloaded&&!spec.enough_space;$(name+'Space').textContent=spec.downloaded?'已下載':spec.enough_space?'需要約 '+formatSize(spec.size*1.1)+' 可用空間':'空間不足，請先清出約 '+formatSize(spec.size*1.1-setup.free); if(name==='medium'&&setup.windows&&!setup.gpu?.detected)$(name+'Space').textContent+='。沒有顯卡加速，轉錄會明顯變慢'; const label=radio.closest('label').querySelector('strong'); label.textContent=name+(name===preferred?'：建議':'');}}
async function startModelDownload(){downloadCancelling=false;wizardVerifyFailed=false;showWizard(3);$('wizardManual').hidden=true;$('wizardRetry').hidden=true;if($('wizardResume'))$('wizardResume').hidden=true;$('wizardDownloadText').textContent='正在準備下載…';renderDownloadControls('downloading');try{await api('/api/model/start',{model:wizardModel});pollModelDownload();}catch(e){$('wizardDownloadText').textContent=e.message;$('wizardRetry').hidden=false;renderDownloadControls('failed');}}
async function pollModelDownload(){try{const state=await api('/api/model/status');const downloaded=state.downloaded||state.partial_bytes||0;const total=state.total||1;$('wizardProgress').value=Math.round(downloaded/total*100);if(state.status==='downloading'||state.status==='verifying'){if(downloadCancelling){$('wizardDownloadText').textContent='正在取消下載…';renderDownloadControls('cancelling', downloaded);downloadTimer=setTimeout(pollModelDownload,500);return;}$('wizardDownloadText').textContent=state.status==='verifying'?'正在驗證模型，請稍候…':'已下載 '+formatSize(downloaded)+'／'+formatSize(total)+'，速度 '+formatSize(state.speed||0)+'/秒'+(state.remaining_seconds==null?'':'，估計還要 '+Math.ceil(state.remaining_seconds/60)+' 分鐘');renderDownloadControls(state.status, downloaded);downloadTimer=setTimeout(pollModelDownload,500);return;}downloadCancelling=false;if(state.status==='completed'){setup=await api('/api/setup');if(wizardMode==='settings'){$('wizard').hidden=true;await saveCurrentSettings();}else showWizard(4);return;}if(state.status==='cancelled'||(state.status==='idle'&&downloaded>0)){$('wizardDownloadText').textContent=cancelledDownloadMessage(downloaded);if(state.manual){$('wizardManual').textContent='也可以手動下載：'+state.manual.url+'，存到 '+state.manual.folder+'，檔名 '+state.manual.filename+'。下載後按「繼續下載」。';$('wizardManual').hidden=false;}renderDownloadControls('cancelled', downloaded);return;}wizardVerifyFailed=state.status==='failed'&&state.error?.includes('驗證失敗');$('wizardDownloadText').textContent=state.error||'下載中斷，請重試。';if(state.manual){$('wizardManual').textContent='也可以手動下載：'+state.manual.url+'，存到 '+state.manual.folder+'，檔名 '+state.manual.filename+'。下載後按「重新檢查或重試」。';$('wizardManual').hidden=false;}$('wizardRetry').hidden=false;renderDownloadControls(state.status||'failed', downloaded);}catch(e){downloadCancelling=false;$('wizardDownloadText').textContent=e.message;$('wizardRetry').hidden=false;renderDownloadControls('failed');}}
$('wizardNext').addEventListener('click',async()=>{try{if(wizardPage===1){wizardModel=selectedWizardModel();if(document.querySelector('input[name="wizardModel"][value="'+wizardModel+'"]')?.disabled)throw new Error('這個模型需要更多磁碟空間。');}if(wizardPage===2){if(!$('wizardOutputRoot').value.trim())throw new Error('請選擇會議資料夾。');if(setup.models[wizardModel].downloaded){showWizard(4);return;}if(setup.models[wizardModel].present){showWizard(3);$('wizardDownloadText').textContent='正在驗證模型，請稍候…';await api('/api/model/verify',{model:wizardModel});pollModelDownload();}else await startModelDownload();return;}if(wizardPage===5){await api('/api/setup/complete',{model:wizardModel,output_root:$('wizardOutputRoot').value,threads:0,gpu_offer_answered:!!setup.gpu?.offer});$('wizard').hidden=true; if(setup.gpu?.offer&&$('wizardGpuYes').checked) { await api('/api/gpu/start',{}); notify('GPU 加速套件正在背景下載，可到「環境與設定」查看進度。'); pollGpu(); }await loadEnvironment();await loadMeetings();await loadJobs().catch(()=>{});openDialog('importDialog');return;}showWizard(wizardPage===4?5:wizardPage===0?2:wizardPage+1);}catch(e){notify(e.message,'error');}});
$('wizardBack').addEventListener('click',()=>showWizard(wizardPage===2?0:wizardPage-1));
$('wizardSkipAgent').addEventListener('click',()=>$('wizardNext').click());
$('wizardAdvancedModel').addEventListener('click',()=>showWizard(1));
$('wizardCancel').addEventListener('click',()=>cancelModelDownload());
$('wizardResume').addEventListener('click',async()=>{try{$('wizardResume').hidden=true;await startModelDownload();}catch(e){$('wizardDownloadText').textContent=e.message;$('wizardResume').hidden=false;}});
$('wizardReturn').addEventListener('click',()=>returnToWorkbench());
$('wizardRetry').addEventListener('click',async()=>{setup=await api('/api/setup');if(setup.models[wizardModel].downloaded){if(wizardMode==='settings'){$('wizard').hidden=true;await saveCurrentSettings();}else showWizard(4);}else{try{$('wizardRetry').hidden=true;if(setup.models[wizardModel]?.present&&!wizardVerifyFailed){$('wizardDownloadText').textContent='正在驗證模型，請稍候…';renderDownloadControls('verifying');await api('/api/model/verify',{model:wizardModel});pollModelDownload();}else await startModelDownload();}catch(e){$('wizardDownloadText').textContent=e.message;$('wizardRetry').hidden=false;renderDownloadControls('failed');}}});
if(!token)notify('缺少連線驗證資訊。請使用終端機顯示的完整網址。','error');
else run(async()=>{await refreshSetup();if(setup.wizard){wizardMode='first';$('wizardOutputRoot').value=setup.documents;showWizard(0);}else{await loadEnvironment();await maybeOfferGpu();await loadMeetings();await loadJobs().catch(()=>{});}});
async function maybeOfferGpu(){
  if(!environment?.gpu?.offer)return;
  const yes=await ask('GPU 加速套件','偵測到 NVIDIA 顯卡。要下載 GPU 加速套件嗎？約 736 MB，解壓後約 1.3 GB，可以之後再下載。',{yes:'下載'});
  const settings={...environment.settings,gpu_offer_answered:true};
  await action('settings',{settings});
  environment=await action('environment'); renderGpu();
  if(yes){await api('/api/gpu/start',{});notify('GPU 加速套件正在背景下載，可到「環境與設定」查看進度。');pollGpu();}
}

function renderGpu(){
  $('gpuSection').hidden=!setup?.windows;
  const gpu=environment?.gpu||{};
  $('gpuDetection').textContent=gpu.detected?'已偵測到 NVIDIA 顯卡':'未偵測到 NVIDIA 顯卡';
  $('gpuPackageStatus').textContent='套件狀態：'+(gpu.package_status||'未下載');
  $('downloadGpu').disabled=!gpu.detected||gpu.package_status==='已安裝';
  $('removeGpu').disabled=gpu.package_status!=='已安裝'&&gpu.package_status!=='損毀';
  $('modelAdvice').textContent=setup?.windows&&!gpu.detected&&$('model').value==='medium'?'沒有顯卡加速，轉錄會明顯變慢':'';
}
const gpuDownloadNotice='GPU 加速套件正在背景下載，可到「環境與設定」查看進度。';
async function pollGpu(){
  if(gpuPollTimer){clearTimeout(gpuPollTimer);gpuPollTimer=null;}
  const state=await api('/api/gpu/status');
  $('gpuPackageStatus').textContent='套件狀態：'+(['downloading','extracting'].includes(state.status)?state.status==='extracting'?'正在解壓':'下載中 '+Math.round(100*(state.downloaded||0)/(state.total||1))+'%':state.partial_bytes?'已下載一部分（'+formatSize(state.partial_bytes)+'），可按「下載套件」續傳':state.package_status);
  $('gpuProgress').hidden=!['downloading','extracting'].includes(state.status); $('gpuProgress').value=Math.round(100*(state.downloaded||0)/(state.total||1));
  $('downloadGpu').disabled=['downloading','extracting'].includes(state.status)||!environment?.gpu?.detected||state.package_status==='已安裝';
  $('cancelGpu').hidden=!['downloading','extracting'].includes(state.status);
  if(['downloading','extracting'].includes(state.status))gpuPollTimer=setTimeout(()=>pollGpu().catch(e=>notify(e.message,'error')),700);
  else if(state.status==='failed')notify('GPU 加速套件下載失敗，可以稍後在「環境與設定」重試；這次會先用 CPU 轉錄。'+(state.error||''),'error');
  else if(state.status==='completed'){environment=await action('environment');renderGpu();if($('noticeText').textContent===gpuDownloadNotice)notify('');}
}
bind('downloadGpu',async()=>{if(!await ask('下載 GPU 加速套件','約 736 MB，解壓後約 1.3 GB。要開始下載嗎？',{yes:'下載'}))return;await api('/api/gpu/start',{});pollGpu();});
bind('cancelGpu',async()=>{await api('/api/gpu/cancel',{});pollGpu();});
bind('removeGpu',async()=>{if(!await ask('移除 GPU 加速套件','要移除已下載的套件嗎？',{danger:true,yes:'移除'}))return;await api('/api/gpu/remove',{});environment=await action('environment');renderGpu();});
$('model').addEventListener('change',renderGpu);
