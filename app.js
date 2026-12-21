'use strict';
const el = id => document.getElementById(id);
const modal = el('modal');
let launchCode = location.hash.slice(1);
history.replaceState(null, '', '/');
let token = '';
let documentId=null, activation=null;
const expired = 'This tab has no active session. Open Project Monitor from its shortcut and use the Chrome window it opens. A copied address cannot open local controls.';
async function activate() {
  if (launchCode) {
    const code=launchCode;
    launchCode='';
    const response=await fetch('/activate',{method:'POST',mode:'same-origin',credentials:'omit',redirect:'error',
      headers:{'Content-Type':'application/json','X-Project-Monitor':code}});
    if (!response.ok) throw Error(expired);
    token=(await response.json()).access;
    try { sessionStorage.setItem('launch', token); } catch { /* Keep access in this tab only. */ }
  } else {
    try { token=sessionStorage.getItem('launch'); } catch { /* A new launch is needed. */ }
  }
  if(!token)throw Error(expired);
}
let disconnected=false;
function lostSession() {
  disconnected=true;
  token='';
  try { sessionStorage.removeItem('launch'); } catch {}
  if (modal.open) modal.close();
  el('inputs').replaceChildren();
  el('folders').replaceChildren();
  for (const id of ['working','settings','exit']) el(id).hidden=true;
  el('recovery').hidden=false;
  return new Error(expired);
}
let busy = false;
let reviewToken, currentRows=[];
let expanded = '';
function node(tag, text='', style='') {
  const n = document.createElement(tag);
  n.textContent = text;
  n.className = style;
  return n;
}
function button(text, handle, style) {
  const b = node('button', text, style);
  b.onclick = handle;
  return b;
}
function banner(text='', error=false) {
  el('banner').textContent=text;
  el('banner').hidden=!text;
  el('banner').className=error?'error':'';
}
function lock(value) {
  busy=value;
  for (const id of ['refresh','add','exit','settings']) el(id).disabled=value;
  el('folders').inert=value;
}
modal.oncancel = ev => { if (busy) ev.preventDefault(); };
modal.onclose = () => {
  if (!modal.open) {
    el('inputs').replaceChildren();
    el('buttons').replaceChildren();
  }
};
function dialog(title,path,body) {
  el('title').textContent=title;
  el('path').textContent=path||'';
  el('description').textContent=body;
  modal.scrollTop=0;
  el('dialogStatus').textContent='';
  el('buttons').replaceChildren();
  el('inputs').replaceChildren();
  if (!modal.open) modal.showModal();
}
async function api(payload) {
  const id=documentId;
  const failure=()=>documentId===id && id?lostSession():new Error(expired);
  if (!id || !token || disconnected) throw failure();
  let r;
  try {
    r=await control(payload);
  } catch { throw failure(); }
  if(documentId!==id)throw Error(expired);
  if (r.status===403 || r.status===410) throw failure();
  const data=await r.json();
  if(documentId!==id)throw Error(expired);
  if (r.status===409 && data.error==='The installation changed. Reopen Project Monitor.') throw failure();
  if (data.error && !(payload.action==='status' && data.state==='done')) throw Error(data.error);
  if (!r.ok) throw Error(expired);
  return data;
}
function control(payload,keepalive=false) {
  return fetch('/control',{method:'POST',mode:'same-origin',credentials:'omit',redirect:'error',keepalive,
    headers:{'Content-Type':'application/json','X-Project-Monitor':token},body:JSON.stringify(payload)});
}
function detachDocument(id) {
  if(id && token)control({action:'detach_document',document:id},true).catch(()=>{});
}
async function enterDocument() {
  // A duplicate tab or a reload has a fresh document ID, even when Chrome
  // restores the same authenticated session from sessionStorage.
  const id=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');
  documentId=id;
  lock(true);
  try {
    if(!activation)activation=activate();
    await activation;
    if(documentId!==id){detachDocument(id);return;}
    const response=await control({action:'attach_document',document:id});
    const data=await response.json();
    if(documentId!==id)return;
    if(!response.ok || data.attached!==true)throw Error(expired);
    await refresh();
  } catch {
    // A delayed response for a page that was already hidden must not erase
    // the refreshed document's sessionStorage token.
    if(documentId===id)lostSession();
  }
}
window.addEventListener('pagehide',()=>{
  const id=documentId;
  documentId=null;
  detachDocument(id);
});
window.addEventListener('pageshow',event=>{
  if(event.persisted){
    if(modal.open)modal.close();
    enterDocument();
  }
});
const clientNames={codex:'Codex',claude:'Claude Code','claude,codex':'Claude Code + Codex'};
const actions={
  setup:['Connect & Start'],
  remove:["Remove project"],
  uninstall:["Uninstall Project Monitor"],
  status:['Checking current operation'],
  add:['Keep local'],
  start:['Enable recording','Install local hooks for future prompts and final replies. Records are stored in plain text. Existing sharing settings still apply.'],
  pause:['Pause recording','Pause new recording and invalidate automatic chat permission in this folder. Existing local records are retained. Use Stop sharing to block future sends.'],
  resume:['Resume recording','Resume local recording. Summary sharing is unchanged. To share future chats, choose Share chats again.'],
  stop:['Disable hooks','Disable local conversation hooks and revoke future chat sharing. Existing records remain. Summary sharing is managed separately.'],
  connect:['Connect','Register this project ID with the website. Start or reuse the background sender for this login. Future milestone summaries can be sent automatically. An administrator can choose detailed summaries. Sharing chat text requires a separate choice.'],
  share:['Share chats','Allow automatic sharing of eligible future prompts and final replies from this exact folder. Select Chats + summaries on the website too. Wait for synchronization before starting a new chat. Your lab members can read shared chats through ChatGPT.'],
  unshare:['Revoke chat access','Block future chat uploads. Previously uploaded chats remain on the website. Summary sharing is managed separately.'],
  stop_sharing:['Stop sharing','Block future sends for this folder. An upload already in progress may finish. Saved data remains. Local recording is managed separately.'],
  resume_sharing:['Resume sharing','Allow the background sender to check this folder again. Pending summaries may require separate review.'],
  retry_chat:['Retry'],
  keep_chat:['Keep local','Keep this chat on this computer for good. It is never sent. The recording stays in the local history of this folder.'],
  update:['Update helper','Check and update project helpers and managed instructions in this folder. Reload your project in the AI client afterwards.'],
  forget:['Remove from list','Remove this local selection from the dashboard. Local files and records will remain on disk.']
};
function field(labelText, control) {
  const label=node('label', labelText);
  label.append(control);
  el('inputs').append(label);
  return control;
}
function addProject(row) {
  dialog('Add project', row.path, 'Only this Git folder. Install project instructions and recording hooks. New questions and final replies are stored here in plain text. Cloud storage may sync them.');
  const alias=field('Project ID',node('input'));
  alias.value=row.alias;
  alias.maxLength=40;
  alias.autocomplete='off';
  const clients=field('Record new conversations from',node('select'));
  if(!row.detected) clients.add(new Option('Choose Codex, Claude Code or both',''));
  for (const id of ['claude,codex','codex','claude']) clients.add(new Option(clientNames[id],id));
  clients.value=row.detected||'';
  function choice(title,checked=false) {
    const input=node('input');
    input.type='checkbox';
    input.checked=checked;
    const label=node('label',title);
    label.prepend(input);
    el('inputs').append(label);
    return input;
  }
  const modes=node('fieldset','','modes');
  modes.append(node('legend','Share with Connect & Start'));
  function mode(labelText, selected) {
    const label=node('label',labelText);
    const radio=node('input');
    radio.type='radio'; radio.name='shareMode'; radio.checked=selected;
    label.prepend(radio); modes.append(label);
    return radio;
  }
  mode('Summaries only',true);
  const share=mode('Chats + summaries',false);
  el('inputs').append(modes);
  const match=row.github && choice('Group matching GitHub copies on the website using a repository hash');
  el('inputs').append(node('p','Keep local records here without pairing or uploading. Connect & Start sends updates in the background. Detailed summaries can include questions and ideas. Chat sharing includes new prompts and final replies after website approval. Lab members can read shared content in ChatGPT. No old chats or source files are imported.','sub'));
  const local=button('Keep local',()=>start(false));
  function start(connect) {
    if(!/^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$/.test(alias.value)) {
      el('dialogStatus').textContent='Enter a short project ID using letters, numbers, underscores or dashes.';
      alias.focus(); return;
    }
    if(!clients.value){el('dialogStatus').textContent='Choose which app to record.';clients.focus();return;}
    const data={action:connect?'setup':'add',confirmed:true,key:row.key,clients:clients.value,alias:alias.value};
    if(connect)Object.assign(data,{share:share.checked,match:!!match?.checked});
    execute(data,row.path);
  }
  el('buttons').append(button('Change folder',()=>execute({action:'pick'})),button('Cancel',()=>modal.close()),local,
    button('Connect & Start',()=>start(true),'primary'));
}
// Why a chat could not be sent. The other chats of the folder go on.
const asideReasons={
  invalid_upload:'The website refused its format.',
  relay_limit:'It is too long for the website.',
  markdown_limit:'It is too long for the website.',
  payload_limit:'It is too long for the website.',
  upload_conflict:'The website reported a conflict three times.',
  content_filter:'It holds a private mark, or something that looks like a password or a key.',
  seal_changed:'Its local record changed after the chat ended.',
  receipt_conflict:'Its local receipt does not match the record.'
};
function setAside(row) {
  const box=node('div','','asideList');
  const n=row.aside.length;
  box.append(node('h4',n===1?'One chat was not sent':n+' chats were not sent'),
    node('p','The other chats of this folder are sent as usual. Retry a chat, or keep it on this computer.','sub'));
  for(const chat of row.aside.slice(0,20)) {
    const line=node('div','','asideChat');
    const text=node('div','','folder');
    text.append(node('p',chat.asked?new Date(chat.asked).toLocaleString()+' · '+clientNames[chat.client]:'Its local record is gone.','path'),node('p',chat.text||'Its text is not shown here.'),
      node('p',asideReasons[chat.reason]||'It could not be sent.','sub'));
    line.append(text,button('Retry',()=>execute({action:'retry_chat',key:row.key,chat:chat.chat,confirmed:true},row.path)),
      button('Keep local',()=>review('keep_chat',row,{chat:chat.chat})));
    box.append(line);
  }
  if(n>20)box.append(node('p',(n-20)+' more. They appear here as you decide about these.','sub'));
  return box;
}
function review(action, row, extra) {
  const [title, body]=actions[action];
  dialog(title,row.path,action==='share'?'Recording clients · '+clientNames[row.clients]+'\n\n'+body:body);
  const data={action,key:row.key,confirmed:true,...extra};
  if(action==='share') data.clients=row.clients;
  let clients, match;
  if (action==='start') {
    clients=field('Record conversations with',node('select'));
    for (const [value,name] of Object.entries(clientNames)) clients.add(new Option(name,value));
  }
  if (action==='connect') {
    match=node('input');
    match.type='checkbox';
    const label=node('label','Group copies of this GitHub repository');
    label.prepend(match);
    el('inputs').append(label,node('p','Send a hash of the GitHub origin to match other opted-in copies. Use this only for a repository you trust.','sub'));
  }

  el('buttons').append(button('Cancel',()=>modal.close()),button(title,()=>{
    if (clients) data.clients=clients.value;
    if (match) data.match=match.checked;
    execute(data,row.path);
  },'primary'));

  modal.scrollTop=0;
}
function removal(row=null) {
  const whole=!row;
  const phrase=whole?'UNINSTALL':'REMOVE';
  const action=whole?'uninstall':'remove';
  const review=reviewToken;
  dialog(actions[action][0],whole?'This computer · Current login':row.path,
    whole?'Uninstall removes the local app, launcher, background sender, pairing and Project Monitor records for this login. Your research, original AI logs and website history are preserved.':
      'Stop recording and sharing for this folder and remove its hooks and registration. You can keep its local Project Monitor records or permanently delete them.');
  const inputs=el('inputs');
  function checkbox(parent,text) {
    const control=node('input');
    control.type='checkbox';
    const label=node('label',text);
    label.prepend(control); parent.append(label);
    return control;
  }
  const purge=!whole && checkbox(inputs,'Permanently delete this folder’s local Project Monitor history');
  const summary=node('section');
  inputs.append(summary);
  const warning=checkbox(inputs,'I understand that these local records will be permanently deleted and may have no other copy.');
  const confirm=field('Type '+phrase+' to confirm',node('input'));
  confirm.autocomplete='off'; confirm.spellcheck=false;
  let approval='', generation=0;
  const destructive=()=>whole || Boolean(purge.checked);
  function ready() {
    return review===reviewToken && confirm.value===phrase && (!destructive() || (approval && warning.checked));
  }
  const submit=button(whole?'Uninstall':'Remove project',()=>{
    if (!modal.open || !submit.isConnected || !ready()) return;
    const data={action,confirmed:true,review,purge:destructive(),phrase};
    if (destructive()) data.approval=approval;
    if (whole) data.clear=true;
    else data.key=row.key;
    approval='';
    execute(data,row?.path);
  },'destructive');
  function update() {
    submit.disabled=!ready();
  }
  async function loadPreview() {
    const version=++generation;
    approval=''; warning.checked=false; confirm.value='';
    const deleting=destructive();
    warning.parentElement.hidden=!deleting;
    warning.disabled=true; confirm.disabled=deleting;
    summary.replaceChildren();
    update();
    if (!deleting) return;
    summary.append(node('p','Checking local records and files…'));
    const current=()=>version===generation && modal.open && summary.isConnected && review===reviewToken;
    try {
      const data=await api({action:'preview_removal',key:row?row.key:'',review,whole});
      if (!current()) return;
      const {history:h,assets,paths}=data;
      const count=v=>Number.isSafeInteger(v) && v>=0;
      if (typeof data.approval!=='string' || !data.approval ||
          !['folders','turns','summaries','versions','drafts','pending','unverified'].every(k=>count(h?.[k])) ||
          !Array.isArray(paths) || !paths.every(p=>typeof p==='string') ||
          (whole && (!count(assets?.backups) || !count(assets?.checkouts) || typeof assets.environment!=='boolean' ||
          !Array.isArray(assets.retained) || !assets.retained.every(p=>typeof p==='string')))) {
        throw Error('The deletion preview is incomplete. Cancel and refresh the dashboard.');
      }
      summary.replaceChildren(node('h3','Local records to delete'));
      const counts=node('ul');
      for (const [key,label] of [['folders','Project folders'],['turns','Conversation rows, including masked entries'],
          ['summaries','Distinct summaries'],['versions','Stored summary versions'],['drafts','Draft files'],['pending','Queued attachments to cancel']]) {
        counts.append(node('li',label+' · '+h[key]));
      }
      summary.append(counts,node('p','Records without a verified full backup · '+h.unverified,'info warning'));
      summary.append(node('p','No automatic upload. Website copies are not checked. Drafts matching stored versions count once toward the unverified total.'));
      if (paths.length) {
        const list=node('div','','removalList');
        for (const path of paths) list.append(node('p',path));
        summary.append(list);
      }
      if (whole) {
        summary.append(node('h3','Additional app files to delete'),
          node('p','App-owned source checkouts · '+assets.checkouts+'   |   Rollback copies · '+assets.backups),
          node('p','Dedicated app environment · '+(assets.environment?'Delete':'None verified for deletion')));
        if (assets.retained.length) {
          summary.append(node('h3','Files kept on this computer'));
          const list=node('ul');
          for (const name of assets.retained) list.append(node('li',name));
          summary.append(list);
        }
      }
      approval=data.approval;
      warning.disabled=false; confirm.disabled=false;
    } catch (error) {
      if (current()) summary.replaceChildren(node('p',error.message,'info warning'),
        button('Retry preview',loadPreview));
    }
    update();
  }
  confirm.oninput=warning.onchange=update;
  if (purge) purge.onchange=loadPreview;
  el('buttons').append(button('Cancel',()=>{++generation; approval=''; modal.close();}),submit);
  loadPreview();
  if (!whole) confirm.focus();
}
el('settings').onclick=()=>{
  dialog('Settings','This computer · Current login','Manage one folder from its project card. To stop monitoring all listed folders and remove the app from this login, review which local records and files will be deleted.');
  el('buttons').append(button('Close',()=>modal.close()),button('Uninstall Project Monitor',()=>removal(),'danger'));
};
function pairing(code) {
  dialog('Pair this computer','','First time on this computer. Copy this code, open Setup and paste it into Pair computer. Ask an administrator to approve within 15 minutes. Keep this tab open.');
  const input=field('Private pairing code',node('input'));
  input.readOnly=true;
  input.id='pair';
  input.value=code;
  const site=node('a','Open Setup ↗','button primary');
  site.href='https://project-monitor-inbox.xrhek.workers.dev/settings#pair';
  site.target='_blank';
  site.rel='noopener noreferrer';
  el('buttons').append(button('Cancel pairing',async()=>{
    try {await api({action:'cancel'}); dialog('Cancelling','','Waiting for the sender to stop pairing…');}
    catch (e) {el('dialogStatus').textContent=e.message;}
  }),button('Copy code',async()=>{
    input.select();
    try {await navigator.clipboard.writeText(input.value); el('dialogStatus').textContent='Copied. Keep this code private.';}
    catch {el('dialogStatus').textContent='Select and copy the code manually.';}
  }),site);
}
async function execute(data,path,current) {
  if (busy) return;
  const id=documentId;
  lock(true);
  banner();
  dialog(data.action==='pick'?'Choose a folder':actions[data.action][0],path,
    data.action==='pick'?'Select a Git project in the file picker. You can review it before enabling recording.':'Working on this folder…');
  let result, pickRequest, cancelling=false;
  try {
    result=current || await api(data);
    if(documentId!==id)return;
    if (result.state==='busy' && result.action==='pick' && result.request) {
      const request=pickRequest=result.request;
      const cancel=button('Cancel',async()=>{
        cancelling=true;
        cancel.disabled=true;
        try { await api({action:'cancel_pick',request}); }
        catch(e) { if (cancel.isConnected) {cancel.disabled=false;el('dialogStatus').textContent=e.message;} }
      });
      el('buttons').append(cancel);
      el('dialogStatus').textContent='If the file picker is behind Chrome, switch windows or cancel and try again.';
    }
    while(result.state==='busy') {
      if (result.enrolling && el('pair')) dialog('Pairing approved',path,'Completing enrollment…');
      if (result.pair && !el('pair')) pairing(result.pair);
      await new Promise(resolve=>setTimeout(resolve,result.pair?1200:350));
      if(documentId!==id)return;
      result=await api({action:'status'});
      if(documentId!==id)return;
      if (pickRequest && result.request!==pickRequest) {
        result=undefined;
        throw Error('Folder selection changed in another tab. Refresh to continue.');
      }
    }
    if (result.error) throw Error(result.error);
    banner(result.message);
  } catch (e) { if(documentId===id)banner(e.message,true); }
  finally { if(documentId===id){el('inputs').replaceChildren(); modal.close(); lock(false);} }
  if(documentId!==id)return;
  if(result?.uninstalled) {
    token='';
    try { sessionStorage.removeItem('launch'); } catch {}
    document.body.replaceChildren(node('main',result.message+' You can close this tab.','container'));
    return;
  }
  if (result?.picked && !cancelling) {
    // Reloaded tabs need the list behind the picker review, even if dismissed.
    if (data.action==='status') await refresh(false);
    addProject(result.picked);
  }
  else if (data.action!=='pick') await refresh(false);
}
function card(row) {
  const card=node('article','','card');
  const heading=node('div','','row');
  const folder=node('div','','folder');
  const pills=node('div','','pills');
  const active=!!row.clients&&!row.paused;
  if(!row.protected) pills.append(
    node('span',row.paused?'Paused':active?clientNames[row.clients]+' configured':'Hooks off',active?'pill on':'pill'),
    node('span',row.stopped?'Sharing stopped':row.connected?'Connected':row.registered?'Registered':'Local only',row.connected&&!row.stopped?'pill on':'pill'),
    node('span',row.chats?(row.synced?'Chat sharing on':'Awaiting website approval or sync'):'Chat sharing off',row.synced?'pill on':'pill'));
  folder.append(node('h3',row.alias),node('p',row.path,'path'),pills);
  heading.append(folder);
  card.append(heading);
  if(row.issue) card.append(node('p',row.issue,'info warning'));
  if(row.protected) return card;
  if(active&&!row.issue) {
    const steps=node('div','','checklist');
    if(row.reviewFolder) {
      const link=node('a','Review chat sharing ↗','button primary');
      link.href='https://project-monitor-inbox.xrhek.workers.dev/settings#folder-'+row.reviewFolder;
      link.target='_blank'; link.rel='noopener noreferrer';
      steps.append(link,node('p','An administrator must allow chats for this folder. After approval, wait up to five minutes and click Refresh before starting a new chat.'));
    }
    for(const c of row.clients.split(',')) {
      const seen=row.observed?.includes(c);
      const advice=c==='codex'?'Review hooks in Codex (Settings → Hooks or /hooks). Check UserPromptSubmit and Stop for this project.':
        'Open this folder in Claude Code. Review the project hooks with /hooks and approve them if prompted.';
      steps.append(node('p',clientNames[c]+' · '+(seen?'A new question and reply were recorded locally.':'No new reply recorded yet. '+advice)));
    }
    if(row.synced) steps.append(node('p','Sharing is synchronized. Start a fresh chat in this folder. Only eligible new exchanges can be sent.'));
    card.append(steps);
  }
  if(row.aside?.length) card.append(setAside(row));
  const controls=node('div','','actions');
  function option(action,style='') {controls.append(button(actions[action][0],()=>review(action,row),style));}
  if(row.registered&&(!row.stopped||!row.issue)) option(row.stopped?'resume_sharing':'stop_sharing','danger');
  if(row.registered) option('unshare','danger');
  if(row.issue) {
    option('pause');
    option('stop');
  }
  if(!row.issue) {
    if(!row.connected&&!row.stopped&&!row.paused&&!row.exclusive) option('connect','primary');
    if(row.connected&&!row.stopped&&!row.paused&&!row.chats&&row.clients) option('share','primary');
    if(row.paused||row.clients) option(row.paused?'resume':'pause');
    option(row.clients?'stop':'start');
    if(!row.clients&&!row.registered) option('forget','danger');
  }
  option('update');
  controls.append(button('Remove project',()=>removal(row),'danger'));
  const toggle=button('Manage',()=>{
    controls.hidden=!controls.hidden;
    expanded=controls.hidden?'':row.key;
    toggle.setAttribute('aria-expanded',String(!controls.hidden));
  });
  controls.hidden=expanded!==row.key;
  toggle.setAttribute('aria-expanded',String(!controls.hidden));
  heading.append(toggle);
  card.append(controls);
  return card;
}
async function refresh(recover=true) {
  const id=documentId;
  lock(true);
  try {
    if (recover) {
      const current=await api({action:'status'});
      if(documentId!==id)return;
      if (current.state==='busy') {
        lock(false);
        return execute({action:'status'},'',current);
      }
      if (current.error) banner(current.error,true);
    }
    const {rows,platform,review,setupProbe}=await api({action:'list'});
    if(documentId!==id)return;
    currentRows=rows;reviewToken=review;
    el('platform').textContent=({darwin:'THIS MAC',linux:'THIS LINUX COMPUTER',win32:'THIS WINDOWS PC'})[platform]||'THIS COMPUTER';
    el('count').textContent=rows.length;
    el('recording').textContent=rows.filter(r=>r.clients&&!r.paused).length;
    el('connected').textContent=rows.filter(r=>r.connected&&!r.stopped).length;
    el('chatCount').textContent=rows.filter(r=>r.chats).length;
    const exclusive=rows.some(r=>r.protected);
    el('folders').replaceChildren(...rows.map(row=>card({...row,exclusive})));
    if (exclusive) el('folders').prepend(node('p','An exclusive basic sender is assigned to this login. Other folders can record locally, but cannot connect here.','info warning'));
    if(!rows.length) {
      const empty=node('div','','empty');
      empty.append(node('h3','No folders selected'),node('p','Click Add Project to choose a Git folder.','sub'));
      el('folders').append(empty);
    }
    lock(false);
    // Setup's one-time readiness proof is optional. Failure to confirm it
    // must not disconnect an otherwise usable dashboard.
    if(setupProbe===true)control({action:'ready'}).catch(()=>{});
  } catch(e) {
    if(documentId!==id)return;
    el('folders').replaceChildren();
    banner(e.message,true);
    el('refresh').disabled=false;
    el('exit').disabled=false;
    busy=false;
  }
}
el('refresh').onclick=()=>{banner();refresh();};
el('add').onclick=()=>execute({action:'pick'});
el('exit').onclick=async()=>{
  try {
    await api({action:'close'});
    token='';
    try { sessionStorage.removeItem('launch'); } catch { /* Storage disabled. */ }
    document.body.replaceChildren(node('main','Dashboard closed. Your recording and sharing choices remain in effect. You can close this tab.','container'));
  } catch(e) {banner(e.message,true);}
};
enterDocument();
