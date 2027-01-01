'use strict';
const $=id=>document.getElementById(id);
const node=(tag,cls='',text=null)=>{const el=document.createElement(tag);if(cls)el.className=cls;if(text!==null)el.textContent=text;return el};
const add=(el,...children)=>{for(const child of children)if(child)el.append(child);return el};
const clear=(el,...children)=>{el.replaceChildren(...children.filter(Boolean));return el};
const button=(label,fn,cls='')=>{const el=node('button',cls,label);el.type='button';el.onclick=fn;return el};
const pill=(label,kind='')=>node('span','pill '+kind,label);
const heading=(title,subtitle)=>add(node('div'),node('h2','',title),subtitle?node('p','muted small',subtitle):null);
const empty=text=>node('div','empty',text);
const formatTime=value=>value?new Date(value*1000).toLocaleString([], {dateStyle:'medium',timeStyle:'short'}):'Unknown';
const shortTime=value=>value?new Date(value*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',second:'2-digit'}):'—';
const num=value=>typeof value==='number'?value.toLocaleString():'Unknown';
const human=value=>String(value??'Unknown').replaceAll('_',' ').replaceAll('-',' ');
const names={codex:'Codex',agy:'Gemini',claude:'Claude Code'};
const tierNames=['','Economy','Standard','Premium'];
const profileNames={research:'Research and answer, no file changes',implementation:'Prepare and test file changes',supervised:'Ask me before each file is read'};
const paces={GUIDED:'Ask me about the plan and the result',MANUAL:'Ask me before every step',AUTONOMOUS:'Ask me about the result',HIGH_AUTONOMY:'Ask me about the result, high autonomy'};
const stages={plan:['Is this plan right?','Agents start when you approve it.'],judgment:['Your judgment is needed','Decide whether the work so far is good enough.'],accept:['Do you accept the result?','This finishes the work.'],step:['The next step needs you','']};
const fixedEffort=id=>/^gemini-/.test(id)?id.match(/-(low|medium|high|xhigh|max)$/)?.[1]:null;
const levelName=(id,e)=>e==='low'&&id.startsWith('gpt-')?'light':e==='xhigh'||e==='extra_high'?(id.startsWith('claude-')?'extra':'Extra High'):e;
const effortLabel=(id,levels)=>({xhigh:'Extra High'}[fixedEffort(id)]||fixedEffort(id)||levels?.map(e=>levelName(id,e)).join(', ')||'provider default');
const pages={chat:'Chat',activity:'Agent activity',memory:'Memory',files:'Files',models:'Usage',settings:'Settings'};
const roles={coordinator:'Chat answers',planner:'Orchestrator',research:'Researcher',worker:'Builder',synthesis:'Writer',reviewer:'Reviewer'};
const terminal=new Set(['accepted','unverified','cancelled','blocked','answered','failed','rejected']);
let token='', pid='', cid='', rid='', view='chat', tab='graph', projects=[], projectData=null, operations=null, providers=[], attachments=[];
let busy=false, refreshing=false, polling=false, pollGeneration=0,sending=false, starting=false, timer=null, providerTimer=null, lastPoll='', routingDirty=false, fixture=false;
let activityAgent='', inspectedTask='', memoryGeneration=0,memorySearching=false,detailFingerprint='',mapAgent='',pickedMode='';
const stored=(key,fallback='')=>{try{return sessionStorage.getItem('workspace-v2-'+key)||fallback}catch{return fallback}};
const persist=(key,value)=>{try{sessionStorage.setItem('workspace-v2-'+key,value)}catch{}};
const themePref=()=>{try{return localStorage.getItem('workspace-theme')}catch{return null}};
document.documentElement.dataset.theme=themePref()||'light';

function message(text,error=false,action=null){$('notice').hidden=!text;$('notice').textContent=text;$('notice').classList.toggle('error',error);if(action)$('notice').append(' ',action)}
async function api(path,body){
  const response=await fetch(path,{method:body===undefined?'GET':'POST',headers:{Authorization:'Bearer '+token,...(body===undefined?{}:{'Content-Type':'application/json'})},body:body===undefined?undefined:JSON.stringify(body)});
  if(response.status===401){lock();throw Error('Session locked. Reconnect to continue.')}
  if(!response.ok){let detail;try{detail=(await response.json()).detail}catch{}throw Error(typeof detail==='string'?detail:`Request failed (${response.status})`)}
  return response.json();
}
const command=body=>api('/command',body);
const qs=(path,parameters)=>path+'?'+new URLSearchParams(parameters).toString();
function sameScope(project,conversation){return pid===project&&cid===conversation}
async function safe(action){try{message('');return await action()}catch(error){message(error.message,true);return null}}
function selectOptions(el,options,value){
  const signature=JSON.stringify(options);if(el.dataset.options!==signature){clear(el,...options.map(([id,title])=>{const op=node('option','',title);op.value=id;return op}));el.dataset.options=signature}
  el.value=value;
}
function setTheme(){const next=document.documentElement.dataset.theme==='light'?'dark':'light';document.documentElement.dataset.theme=next;try{localStorage.setItem('workspace-theme',next)}catch{}}
$('theme').onclick=setTheme;
function showBreadcrumb(){$('breadcrumb').textContent=projectData?.manifest.project.name||'Workspace'}

function chooseView(next){
  if(!pages[next])return;
  if(next!==view){closeActivityDetail();if(!$('notice').classList.contains('error'))message('')}
  view=next;persist('view',view);
  document.querySelectorAll('[data-page]').forEach(el=>el.hidden=el.dataset.page!==view);
  document.querySelectorAll('[data-view]').forEach(el=>{el.classList.toggle('selected',el.dataset.view===view);if(el.dataset.view===view)el.setAttribute('aria-current','page');else el.removeAttribute('aria-current')});
  showBreadcrumb();$('back-chat').hidden=view==='chat';$('more').open=false;$('access').open=false;
  $('main-layout').classList.remove('mobile-inspector');layoutMap();setNavigation(false);
  renderView(true);if(view==='models')safe(()=>loadProviders(true));
  if(view!=='chat')$('main').scrollTop=0;
  scheduleProviderRefresh();
}
document.querySelectorAll('[data-view]').forEach(el=>el.onclick=()=>chooseView(el.dataset.view));
function setNavigation(open){$('sidebar').classList.toggle('open',open);$('nav-backdrop').hidden=!open;$('menu').setAttribute('aria-expanded',String(open))}
$('menu').onclick=()=>setNavigation(!$('sidebar').classList.contains('open'));
$('close-nav').onclick=$('nav-backdrop').onclick=()=>setNavigation(false);
// The map sits beside the chat whenever the open conversation has agents to show.
function mapRun(){return projectData?.conversation?.runs?.find(run=>run.id===rid&&!run.room&&!['chat'].includes(run.status)&&(run.goal||taskNodes().some(t=>t.id!=='coordinator')))}
// An agent whose request is on the owner's desk is not working, so the map must not show it as busy.
function currentTeam(run){
  const asked=Object.values(operations?.decisions||{}).filter(d=>run&&d.run===run.id).map(d=>d.task);
  const group=WorkspaceVisuals.team(taskNodes(),operations?.events,{...run,status:operations?.status,asked,usage:operations?.usage});
  if(taskNodes().some(t=>t.id.startsWith('room-'))){
    // Participants of a discussion are equals. Nobody plans or reviews.
    group.members=group.members.filter(m=>m.id.startsWith('room-')).map(m=>({...m,role:'Participant',name:m.id==='room-plan'?'Plan':voices[m.task.provider]+(m.id.startsWith('room-help')?'’s helper':'')||'Model',level:0,inputs:[]}));group.links=[];
  }
  for(const member of group.members){member.task.name=member.name;member.task.tokens=member.tokens}
  return group;
}
// The same agents with the names and tokens the map shows.
function namedTasks(){
  const known=new Map(currentTeam(mapRun()||{id:rid}).members.map(m=>[m.id,m.task]));
  return taskNodes().map(task=>known.get(task.id)||task);
}
const goalTokens=()=>WorkspaceVisuals.tokenText(WorkspaceVisuals.countTokens(operations?.usage));
const runTitle=run=>(run.title||'Saved project plan').replace(/\s+/g,' ').slice(0,70);
function layoutMap(){
  const layout=$('main-layout'),available=view==='chat'&&!!mapRun();
  $('inspector-toggle').hidden=!available;layout.classList.toggle('no-inspector',!available||stored('inspector')==='closed');
  if(!available)layout.classList.remove('mobile-inspector');
  $('inspector-toggle').setAttribute('aria-expanded',String(available&&(innerWidth<=950?layout.classList.contains('mobile-inspector'):!layout.classList.contains('no-inspector'))));
  $('inspector-toggle').textContent=$('inspector-toggle').getAttribute('aria-expanded')==='true'?'Hide map':'Show map';
}
function toggleMap(open){
  const layout=$('main-layout');
  if(innerWidth<=950){layout.classList.toggle('mobile-inspector',open);if(open)persist('inspector','open')}else persist('inspector',open?'open':'closed');
  layoutMap();renderInspector();
}
$('inspector-toggle').onclick=()=>toggleMap($('inspector-toggle').getAttribute('aria-expanded')!=='true');
$('close-map').onclick=()=>toggleMap(false);
new ResizeObserver(()=>{if(operations){layoutMap();renderInspector();if(view==='activity'&&tab==='graph'&&rid)renderGraph($('activity-view'),taskNodes())}}).observe($('main-layout'));
$('expand-activity').onclick=()=>chooseView('activity');
document.addEventListener('click',event=>{for(const id of ['access','compose-more'])if(!$(id).contains(event.target))$(id).open=false});

async function connect(){
  token=$('key').value;try{
    const status=await api('/status');$('key').value='';$('login-error').textContent='';$('signin').hidden=true;$('app').hidden=false;
    fixture=!!status.offline_fixture;projects=status.projects;pid=projects.includes(stored('project'))?stored('project'):projects[0]||'';
    await changeProject(pid,stored('conversation'),stored('run'));
    chooseView(pages[stored('view')]?stored('view'):'chat');
    clearInterval(timer);timer=setInterval(()=>{if(!document.hidden)poll()},2500);
    seenAlerts=null;clearInterval(alertTimer);await checkAlerts();alertTimer=setInterval(checkAlerts,4000);
  }catch(error){$('login-error').textContent=error.message;token=''}
}
$('login-form').onsubmit=e=>{e.preventDefault();connect()};
async function lock(){
  if(token){const old=token;token='';try{await fetch('/command',{method:'POST',headers:{Authorization:'Bearer '+old,'Content-Type':'application/json'},body:JSON.stringify({op:'operator_lock'})})}catch{}}
  if(typeof window.lockLocalSession==='function'){await window.lockLocalSession();location.reload();return}
  token='';clearInterval(timer);clearInterval(alertTimer);clearInterval(providerTimer);setNavigation(false);$('app').hidden=true;$('signin').hidden=false;$('key').value='';$('key').focus();
  clear($('capability-card'));
  projects=[];pid=cid=rid='';projectData=operations=null;attachments=[];providers=[];lastPoll='';memoryGeneration++;memorySearching=false;closeActivityDetail();
  for(const id of ['chat-content','history','inspector-content','activity-view','event-detail','provider-list','model-list','usage-agents','usage-project','remembered','routing-card','strategy-card','memory-results','files-list','file-preview','project-config'])clear($(id));
}
$('lock').onclick=lock;
async function changeProject(project,conversation='',run=''){
  found=null;$('chat-search').value='';pid=project;pickedMode='';cid='';rid='';mapAgent='';projectData=null;operations=null;attachments=[];routingDirty=false;lastPoll='';activityAgent='';memoryGeneration++;memorySearching=false;closeActivityDetail();
  $('send').disabled=true;$('attach-file').disabled=true;$('recall').disabled=true;$('gate').textContent='Checking project access';
  persist('project',pid);persist('conversation','');persist('run','');
  $('memory-query').value='';renderMemoryEmpty();$('file-preview').hidden=true;$('message').value='';clear($('event-detail'));$('event-detail').hidden=true;
  if(pid){
    const result=await api(qs('/workspace',{pid}));if(pid!==project)return;
    projectData=result;cid=result.conversations.some(c=>c.id===conversation)?conversation:conversation==='legacy'?'legacy':result.conversations[0]?.id||(result.legacy.length?'legacy':'');
    rid=result.runs.some(r=>r.id===run)?run:result.runs[0]?.id||'';
    persist('conversation',cid);persist('run',rid);
  }
  renderSidebar();await poll(true);await followConversation();showBreadcrumb();
  if(view==='models')await loadProviders();
}
$('project').onchange=()=>safe(()=>changeProject($('project').value));
// ---- Alerts. Windows shows them while the owner looks at something else.
let seenAlerts=null,alertTimer=null,alertsOn=true;
const canNotify=()=>'Notification' in window&&Notification.permission==='granted';
async function checkAlerts(){
  if(!token)return;
  let data;try{data=await api('/alerts')}catch{return}
  alertsOn=data.on;const fresh=seenAlerts?data.items.filter(a=>!seenAlerts.has(a.id)):[];seenAlerts=new Set(data.items.map(a=>a.id));
  if(!alertsOn)return;
  const away=document.hidden||!document.hasFocus();
  for(const item of fresh.slice(0,3)){
    if(away){document.title='● '+item.title;if(canNotify()){const note=new Notification(item.title,{body:item.text,tag:item.id});note.onclick=()=>{window.focus();note.close();openAlert(item)}}}
    else if(item.project!==pid||item.conversation!==cid)message(item.title+': '+item.text,false,button('Open',()=>openAlert(item),'quiet'));
  }
}
function openAlert(item){message('');safe(async()=>{
  if(!item.conversation){if(item.project&&item.project!==pid)await changeProject(item.project);chooseView(item.run?'activity':'settings');return}
  if(item.project!==pid){await changeProject(item.project,item.conversation,item.run||'');chooseView('chat')}else await selectConversation(item.conversation);
})}
addEventListener('focus',()=>{document.title='Workspace AI'});
function alertCard(){
  const asks='Notification' in window&&Notification.permission==='default',blocked='Notification' in window&&Notification.permission==='denied';
  const note=!alertsOn?'Off.':asks?'This browser has to allow them first.':blocked?'This browser blocks them. Allow notifications for this address in its settings.':'You get a message from Windows when work is done or needs you while you look at something else.';
  return add(node('div','card setting'),add(node('div','grow'),node('h2','','Alerts'),node('p','muted',note)),
    button(!alertsOn?'Turn on':asks?'Allow alerts':'Turn off',()=>safe(async()=>{
      if(alertsOn&&asks){await Notification.requestPermission();renderSettings();return}
      if(!alertsOn&&'Notification' in window&&Notification.permission==='default')await Notification.requestPermission();
      alertsOn=(await command({op:'alerts',project:pid,on:!alertsOn})).on;renderSettings();
    })));
}
// ---- Finding, naming and deleting chats
let found=null,searchTimer=null;
$('chat-search').oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(searchChats,200)};
$('chat-search').onkeydown=event=>{if(event.key==='Escape'&&$('chat-search').value){event.preventDefault();endSearch()}};
function endSearch(){$('chat-search').value='';found=null;renderSidebar()}
const searchChats=()=>safe(async()=>{
  const query=$('chat-search').value.trim(),project=pid;if(!query){found=null;renderSidebar();return}
  const {chats}=await command({op:'chat_search',project,query});if(pid===project&&$('chat-search').value.trim()===query){found=chats;renderSidebar()}
});
function chatOptions(chat){
  const project=pid,name=node('input');name.value=chat.title;name.maxLength=100;
  const remove=button('Delete chat',()=>{$('confirm-dialog').close();safe(async()=>{
    await command({op:'chat_delete',project,conversation:chat.id});if(pid!==project)return;
    if(found)found=found.filter(c=>c.id!==chat.id);
    if(cid===chat.id)await selectConversation('');else await poll(true);
    message('“'+chat.title+'” is deleted.',false,button('Undo',()=>safe(async()=>{await command({op:'chat_restore',project,conversation:chat.id});if(pid===project){await poll(true);await selectConversation(chat.id)}}),'quiet'));
  })},'danger');
  confirmAction('This chat',add(node('div','stack'),add(node('label','','Name'),name),add(node('div','setting'),node('p','small muted','Deleting takes it out of your chats, and agents no longer read it. Files that were made stay. You can bring it back under Settings, Advanced.'),remove)),
    'Save name',async()=>{await command({op:'chat_rename',project,conversation:chat.id,title:name.value});if(found)await searchChats();await poll(true)});
  name.onkeydown=event=>{if(event.key==='Enter'){event.preventDefault();$('confirm-action').click()}};name.select();
}
$('deleted-chats').onclick=()=>{
  const project=pid;$('choice-title').textContent='Deleted chats';$('choice-error').textContent='';clear($('choice-content'),node('p','muted','Loading…'));$('choice-dialog').showModal();
  command({op:'chat_deleted',project}).then(({chats})=>clear($('choice-content'),chats.length?add(node('ul','plugin-list'),...chats.map(c=>{
    const back=button('Bring back',async()=>{back.disabled=true;try{await command({op:'chat_restore',project,conversation:c.id});row.remove();await poll(true)}catch(error){back.disabled=false;$('choice-error').textContent=error.message}},'quiet');
    const row=add(node('li'),add(node('div','grow'),node('strong','',c.title),node('span','muted small','Deleted '+formatTime(c.at))),back);return row})):node('p','muted','None.'))).catch(error=>{clear($('choice-content'));$('choice-error').textContent=error.message});
};
function renderSidebar(){
  selectOptions($('project'),projects.length?projects.map(p=>[p,p]):[['','No projects']],pid);$('project').disabled=!projects.length;
  $('new-chat').disabled=!pid;
  const rows=projectData?.conversations||[];$('chat-search').hidden=rows.length<2&&!found;
  if(found){clear($('history'),...(found.length?found.map(c=>{const el=button('',async()=>{endSearch();await selectConversation(c.id);if(c.message)showMessage(c.message)},c.id===cid?'selected found':'found');return add(el,node('span','chat-name',c.title),c.text?node('span','muted small found-text',c.text):null)}):[node('p','small muted','No chat has these words.')]));return}
  const focused=document.activeElement?.dataset?.chat;
  const choices=rows.map(c=>{const el=button('',()=>selectConversation(c.id),c.id===cid?'selected':''),day=new Date(c.created*1000);
    const more=button('⋯',()=>chatOptions(c),'chat-more');more.dataset.chat=c.id;more.title='Rename or delete';more.setAttribute('aria-label','Rename or delete '+c.title);
    el.classList.add('chat-open');return add(node('div','chat-row'),add(el,c.room?add(node('span','chat-kind'),icon('talk'),node('span','sr-only','Discussion')):null,node('span','chat-name',c.title),c.created>1e6?node('time','',day.toDateString()===new Date().toDateString()?day.toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'}):day.toLocaleDateString([],{day:'numeric',month:'short'})):null),more)});
  if(projectData?.legacy.length)choices.push(button('Earlier messages',()=>selectConversation('legacy'),cid==='legacy'?'selected':''));
  clear($('history'),...(choices.length?choices:[node('p','small muted',pid?'Your chats appear here.':'Create a project to begin.')]));
  if(focused)$('history').querySelector('[data-chat="'+focused+'"]')?.focus();
}
async function selectConversation(id){cid=id;pickedMode='';persist('conversation',cid);attachments=[];lastPoll='';chooseView('chat');await safe(()=>poll(true));await followConversation()}
// Show the newest run of the conversation that is open, not of one opened earlier.
async function followConversation(){
  const runs=projectData?.conversation?.runs||[];
  if(runs.length&&!runs.some(run=>run.id===rid)){const newest=runs.filter(run=>run.goal).at(-1)||runs.at(-1);rid=newest.id;mapAgent='';persist('run',rid);lastPoll='';await safe(()=>poll(true))}
}
$('new-chat').onclick=()=>{if(pid)selectConversation('').then(()=>$('message').focus())};
async function ensureConversation(project=pid,conversation=cid){
  if(conversation&&conversation!=='legacy')return conversation;
  const result=await command({op:'new_conversation',project,title:($('message').value.trim().slice(0,75)||'Project discussion')});
  if(sameScope(project,conversation)){cid=result.id;persist('conversation',cid)}return result.id;
}
function setRun(value){rid=value;mapAgent='';operations=null;persist('run',rid);lastPoll='';activityAgent='';closeActivityDetail();$('file-preview').hidden=true;safe(()=>poll(true))}
for(const id of ['activity-run','file-run','usage-run'])$(id).onchange=()=>setRun($(id).value);
async function poll(force=false){
  if(!token||polling&&!force)return;const project=pid,conversation=cid,run=rid,generation=++pollGeneration;polling=true;
  try{
    const [data,ops]=await Promise.all([project?api(qs('/workspace',{pid:project,cid:conversation==='legacy'?'':conversation,rid:run})):Promise.resolve(null),api(qs('/operations',{pid:project,rid:run,event_limit:5000}))]);
    if(generation!==pollGeneration||!sameScope(project,conversation)||rid!==run||!token)return;
    const learningChanged=JSON.stringify(projectData?.learning)!==JSON.stringify(data?.learning);
    const registryChanged=JSON.stringify(projectData?.registry)!==JSON.stringify(data?.registry);
    operations=ops;projectData=data;
    if(registryChanged&&view==='models')renderCapabilities();
    if(learningChanged&&view==='models'&&!routingDirty&&!force){renderRouting();renderStrategy()}
    const connected=$('connection');connected.textContent='Connected locally';$('connection-dot').classList.remove('off');
    $('gate').textContent=(fixture?'Offline fixture · ':'')+(ops.access.routes?'Agents ready':ops.operator?.remembered?'Ready to start':'Agents off');$('gate').className='pill '+(ops.access.routes?'success':'');
    $('access-note').textContent=accessNote(ops);
    $('database').textContent=ops.access.database||'';
    $('operator-button').hidden=!project||!ops.operator?.enabled;
    $('operator-button').textContent=ops.access.routes?'Change what they may do':'Turn on agents';
    $('operator-lock').hidden=!ops.operator?.can_lock&&!ops.operator?.remembered;
    const stalled=ops.attached&&ops.events?.length&&Date.now()/1000-ops.events.at(-1).at>90;
    const signature=JSON.stringify([data?.conversations,data?.runs,data?.conversation,data?.legacy,data?.routing,data?.schedules,ops.status,ops.stage,ops.attached,ops.events,ops.decisions,ops.access,ops.operator,ops.quota_waits,stalled,ops.forecasts]);
    if(force||lastPoll!==signature){renderSidebar();renderView(force);renderInspector();lastPoll=signature}
    // A discussion that turns into a goal goes on in the same chat, so the view goes along.
    const shown=data?.conversation?.runs.find(r=>r.id===rid),next=data?.conversation?.runs.at(-1);
    if(shown&&next&&next.id!==rid&&!terminal.has(next.status)&&(shown.room||next.room)&&terminal.has(shown.status))setRun(next.id);
  }catch(error){if(generation===pollGeneration){$('connection').textContent='Connection interrupted';$('connection-dot').classList.add('off');message(error.message,true)}}finally{if(generation===pollGeneration)polling=false}
}
function accessNote(ops){
  return ops.access.routes?'Agents may work on this project'+(ops.operator?.expires?' until '+formatTime(ops.operator.expires)+'.':' until you turn them off.'):
    ops.operator?.remembered?'Your approval is remembered. Agents start when you send a goal.':'Agents cannot work yet. Send a goal and approve one screen to start.';
}
function renderView(force){
  if(view==='chat')renderChat();if(view==='activity')renderActivity();if(view==='memory')renderMemory();if(view==='models')renderUsage();
  if(view==='files')renderFiles();if(view==='settings')renderSettings();if(view==='models'&&!routingDirty&&force)renderModels();
}
function runOptions(){return [['',projectData?.runs?.length?'Choose a goal':'No goals yet'],...(projectData?.runs||[]).map(r=>[r.id,runTitle(r)+' ('+formatTime(r.started)+')'])]}
function projectCard(){
  if(!pid)return add(node('div','project-overview'),heading('Create your first project','A project keeps its chats, files and memory together. You only need a name.'),button('Create project',()=>openProject(),'primary'));
  if(!projectData)return empty('Loading project…');const m=projectData.manifest;
  const start=button(starting?'Starting…':operations?.access.routes?'Run this plan':'Turn on agents',operations?.access.routes?startExecution:openOperator);start.id='run-project';start.disabled=starting||(!operations?.access.routes&&!operations?.operator?.enabled);
  const element=add(node('div','card setting'),add(node('div'),node('h2','','Run the project plan step by step'),
    node('p','muted','Agents work from the project description instead of a chat message. '+paces[m.execution.autonomy]+'.')),start);
  if(!operations?.access.routes&&operations?.operator?.reason)element.append(node('p','small muted',operations.operator.reason));
  return element;
}
const progressText={
  milestones:d=>'The goal is split into '+d.items.length+' milestones.',
  milestone_done:d=>'Milestone '+d.number+' of '+d.total+' passed review.',
  reused:d=>'Keeping '+Object.keys(d).length+(Object.keys(d).length===1?' finished step':' finished steps')+' and improving the rest.',
  project_look:()=>'Looking through the project’s files.',
  experiment_started:d=>'Running an experiment: '+d.command,
  experiment:d=>d.own?(d.passed?'Ran: ':'Did not pass yet: ')+d.command.slice(0,160):d.passed?'The experiment finished.':'The experiment failed. Working on it.',
  plan:d=>'Plan ready with '+d.length+(d.length===1?' step.':' steps.'),
  provider_retry:()=>'A model call failed. Trying again.',
  goal_replan:()=>'One step failed, so agents are trying another approach.',
  plan_fallback:()=>'Working on the goal as one assignment.',
  quota_switch:()=>'Allowance ran out for one model. Continuing with another.',
  escalation:()=>'Moved a difficult step to a stronger model.',
  findings:()=>'The reviewer asked for improvements.',
  goal_continued:()=>'Continuing from the last finished step.',
  changes_requested:d=>d.by==='orchestrator'?'The orchestrator asked for a correction.':'Revising the file changes as you asked.',
  changes_applied:d=>d.by==='orchestrator'?'The orchestrator approved the changes. They are saved.':'Your approved changes are saved.',
  changes_declined:()=>'The orchestrator left out a change.',
  download_checked:d=>'Checked '+d.count+(d.count===1?' download':' downloads')+' for malware. Nothing was blocked.',
  scan_note:d=>d.summary,
  plugin_added:d=>'Added the plugin '+d.name+'.',
  packages_approved:d=>['scan','project'].includes(d.by)?'Checking the packages for malware before they are used.':d.by==='orchestrator'?'The orchestrator allowed the packages the project needs.':'The packages are allowed.',
  steer:()=>'Your guidance will be used in the next step.',
  memory_resumed:()=>'Enough memory is free again. Continuing.'
};
function currentGoal(){
  return projectData?.conversation?.runs?.find(r=>r.goal&&!terminal.has(r.status)&&!(r.id===rid&&operations?.continuable));
}
// Discussions. The same three subscriptions, under the names people know from their own apps.
const voices={codex:'ChatGPT',claude:'Claude',agy:'Gemini'};
const icon=name=>{const mark=node('span','icon'),art=document.createElementNS('http://www.w3.org/2000/svg','svg'),use=document.createElementNS('http://www.w3.org/2000/svg','use');
  art.setAttribute('viewBox','0 0 24 24');art.setAttribute('aria-hidden','true');use.setAttribute('href','#icon-'+name);art.append(use);mark.append(art);return mark};
const currentRoom=()=>projectData?.conversation?.runs?.find(r=>r.room&&!terminal.has(r.status));
const roomMode=()=>currentRoom()?true:currentGoal()?false:pickedMode?pickedMode==='room':!!projectData?.conversations?.find(c=>c.id===cid)?.room;
// The saved project brief can stay out of one chat. A new chat remembers the choice until its first message.
let pickedBrief=null;
const briefOn=()=>{const scope=pid+'/'+cid;return pickedBrief?.scope===scope?pickedBrief.use:projectData?.conversation?.brief!==false};
$('use-brief').onchange=()=>safe(async()=>{
  const project=pid,conversation=cid,use=$('use-brief').checked;pickedBrief={scope:project+'/'+conversation,use};
  if(!conversation||conversation==='legacy')return;
  try{await command({op:'chat_brief',project,conversation,use});await poll(true)}finally{if(sameScope(project,conversation)){pickedBrief=null;renderChat()}}
});
function pickMode(mode){pickedMode=mode;renderChat();$('message').focus()}
document.querySelectorAll('#chat-mode [data-mode]').forEach(el=>el.onclick=()=>pickMode(el.dataset.mode));
// True when agents may work now. Otherwise the one approval screen is shown.
async function agentsReady(project=pid,conversation=cid){
  if(operations?.access.routes)return true;
  if(!operations?.operator?.remembered||operations.operator.outdated){if(operations?.operator?.enabled)await openStart();return false}
  try{await command({op:'operator_restore',project})}catch{if(sameScope(project,conversation))await openStart();return false}
  return sameScope(project,conversation);
}
const roomAction=(op,body)=>safe(async()=>{
  const project=pid,conversation=cid;if(sending)return;sending=true;renderChat();
  try{if(!await agentsReady(project,conversation))return;const result=await command({op,project,conversation,...body});if(sameScope(project,conversation)){pickedMode='';setRun(result.run)}}
  finally{sending=false;await poll(true);renderChat()}
});
// What the owner can do with one message. The buttons appear on hover, on a click and with the keyboard.
let replyTo=null,pickedMessage=null;
const nameOf=item=>voices[item.speaker]||'You',plainText=text=>text.replace(/[*_`#>]+/g,'').replace(/\s+/g,' ').trim();
const markMessage=(item,change)=>safe(async()=>{await command({op:'room_mark',project:pid,conversation:cid,message:item.id,...change});await poll(true)});
function setReply(item){replyTo=item?{id:item.id,name:nameOf(item),text:plainText(item.text).slice(0,160),scope:pid+'/'+cid}:null;renderReply();if(item)$('message').focus()}
function renderReply(){
  if(replyTo&&replyTo.scope!==pid+'/'+cid)replyTo=null;
  const host=$('reply-to');host.hidden=!replyTo;if(!replyTo){clear(host);return}
  const close=button('×',()=>setReply(null),'quiet');close.setAttribute('aria-label','Do not reply to this message');
  clear(host,add(node('div','grow'),node('strong','','Reply to '+(replyTo.name==='You'?'your message':replyTo.name)),node('span','muted',replyTo.text)),close);
}
function showMessage(id){const el=$('chat-content').querySelector('[data-message="'+id+'"]');if(!el)return;el.scrollIntoView({block:'center'});el.classList.remove('found');void el.offsetWidth;el.classList.add('found')}
function withActions(el,item){
  const own=!item.speaker,act=(mark,label,fn,on)=>{const b=add(button('',fn,'quiet'),icon(mark));b.title=label;b.setAttribute('aria-label',label);if(on!==undefined)b.setAttribute('aria-pressed',String(on));return b};
  const bar=add(node('div','message-actions'),act('reply','Reply',()=>setReply(item)),
    act('pin',item.pin?'Unpin':'Pin',()=>markMessage(item,{pin:!item.pin}),!!item.pin),
    own?null:act('up','Good point',()=>markMessage(item,{vote:item.vote==='up'?null:'up'}),item.vote==='up'),
    own?null:act('down','Not helpful',()=>markMessage(item,{vote:item.vote==='down'?null:'down'}),item.vote==='down'),
    act('copy','Copy',event=>{const b=event.currentTarget;navigator.clipboard.writeText(item.text).then(()=>{b.classList.add('done');b.title='Copied';setTimeout(()=>{b.classList.remove('done');b.title='Copy'},1500)},()=>message('Copying is not available here.',true))}));
  bar.setAttribute('role','group');bar.setAttribute('aria-label','Message options');
  el.dataset.message=item.id;el.classList.add('has-actions');if(pickedMessage===item.id)el.classList.add('picked');
  if(item.reply_to){const quote=button(voices[item.reply_to.speaker]?voices[item.reply_to.speaker]+': '+plainText(item.reply_to.text):plainText(item.reply_to.text),()=>showMessage(item.reply_to.id),'reply-quote');quote.title='Show this message';(el.querySelector('.grow')||el).prepend(quote)}
  if(item.pin||item.vote){const marks=add(node('div','message-marks'),item.pin?add(node('span'),icon('pin'),node('span','','Pinned')):null,item.vote?add(node('span'),icon(item.vote),node('span','sr-only',item.vote==='up'?'You found this good':'You found this not helpful')):null);(el.querySelector('.grow')||el).append(marks)}
  el.addEventListener('click',event=>{
    if(event.target.closest('a,button,summary,details')||String(getSelection()))return;
    const open=pickedMessage!==item.id;pickedMessage=open?item.id:null;
    for(const other of document.querySelectorAll('.has-actions.picked'))other.classList.remove('picked');el.classList.toggle('picked',open);
  });
  return add(el,bar);
}
const brokenLinks=item=>item.broken?.length?node('p','small muted broken-links','Does not open: '+item.broken.join(', ')):null;
// A helper is one quiet line. Its answer opens on click.
function helperMessage(item,run){
  const who=voices[item.speaker]||'A model',stopped=!item.done&&(!run||terminal.has(run.status));
  const title=item.done?(item.found?who+'’s helper '+(item.kind==='think'?'thought about this':item.kind==='check'?'checked the leading idea':'looked this up'):who+'’s helper found no answer'):stopped?who+'’s helper was stopped':who+'’s helper is '+(item.kind==='think'?'thinking about this':item.kind==='check'?'checking the leading idea':'looking this up');
  const line=add(node('summary'),add(node('span','helper-line'),icon(item.kind==='think'?'think':'search'),node('strong','',title),item.kind==='check'?node('span','grow'):node('span','muted helper-question',plainText(item.text)),item.broken?.length?node('span','muted small',item.broken.length===1?'1 link does not open':item.broken.length+' links do not open'):null,item.done||stopped?null:add(node('span','thinking-indicator'),node('i'),node('i'),node('i'))));
  const used=(item.used||[]).filter(x=>x!=='Nothing');
  const el=add(node('details','room-helper'),line,add(node('div','helper-body'),item.kind==='check'?null:node('p','muted',item.text),item.found?WorkspaceVisuals.markdown(item.found):null,
    item.unread?node('p','small muted','No opened page is on record. Details may come from search previews only.'):null,brokenLinks(item),
    used.length?node('p','small muted','Used: '+listNames(used)):null,item.pages?.length?WorkspaceVisuals.linkList(item.pages):null));
  if(item.model)el.title=item.model;return el;
}
function pinnedMessages(items){
  return add(node('details','pinned'),add(node('summary'),icon('pin'),node('span','',items.length===1?'1 pinned message':items.length+' pinned messages')),
    ...items.map(item=>add(button('',event=>{event.currentTarget.closest('details').open=false;showMessage(item.id)},'quiet'),node('strong','',nameOf(item)),node('span','muted',plainText(item.text).slice(0,160)))));
}
function roomMessage(item){
  if(item.role==='room_note'){const note=node('p','room-note',item.text);return note}
  if(item.role==='room_helper')return helperMessage(item,projectData?.conversation?.runs?.find(r=>r.id===item.run));
  const plan=item.role==='room_plan',answer=item.role==='room_answer',name=voices[item.speaker]||'Model';
  const body=add(node('div','grow'),add(node('div','room-name'),node('strong','',plan?'The plan':answer?'Conclusion':name),plan||answer?node('span','muted small','written by '+name):item.apart?node('span','muted small','first answer, written without seeing the others'):null),WorkspaceVisuals.markdown(item.text),brokenLinks(item));
  if(item.pages?.length)body.append(add(node('details','goal-sources'),node('summary','',item.pages.length+(item.pages.length===1?' page read':' pages read')),WorkspaceVisuals.linkList(item.pages)));
  const el=add(node('article','message room-message'+(plan?' room-plan':answer?' room-plan room-answer':'')),WorkspaceVisuals.logo(item.speaker),body);
  el.title=formatTime(item.at)+(item.model?', '+item.model:'');return withActions(el,item);
}
// Below the last message: who is thinking, or how the owner can go on.
function roomFoot(run){
  const active=run.id===rid&&!!operations,events=active?operations.events||[]:[];
  if(!terminal.has(run.status)){
    if(run.status==='paused')return add(node('div','room-foot'),node('span','muted small','Paused'),button('Go on',()=>safe(async()=>{await command({op:'control',run:run.id,action:'resume'});await poll(true)}),'quiet'));
    const turn=events.findLast(e=>e.event==='room_turn')?.data,name=voices[turn?.speaker];
    const helping=events.filter(e=>['room_turn','room_helper','room_found'].includes(e.event)).at(-1)?.event==='room_helper';
    const foot=add(node('div','room-foot room-thinking'),turn?WorkspaceVisuals.logo(turn.speaker):null,node('span','muted small',operations?.quota_waits?.length&&active?'Waiting for free memory on this computer':name?name+(turn.plan?' is writing the plan':turn.answer&&!helping?' is writing the conclusion':helping?' is waiting for a helper':' is thinking'):'The room is filling up'),
      add(node('div','thinking-indicator'),node('i'),node('i'),node('i')));
    foot.setAttribute('role','status');return foot;
  }
  const plan=projectData.conversation.messages.some(m=>m.run===run.id&&m.role==='room_plan'),options=events.find(e=>e.event==='room')?.data;
  if(plan&&options?.start&&!events.some(e=>e.event==='room_note'&&e.data.summary.startsWith('The goal did not start')))return add(node('div','room-foot'),node('span','muted small','Starting the goal'));
  return add(node('div','room-foot'),
    plan?button('Start this goal',()=>roomAction('goal',{plan:run.id}),'primary'):null,
    button('Keep talking',()=>roomAction('room',{go_on:true})),
    plan?null:button('Make a plan',()=>roomAction('room',{plan:true})));
}
const listNames=items=>items.length<2?items[0]||'':items.slice(0,-1).join(', ')+' and '+items.at(-1);
function viewCapture(id,info){
  return button('View screenshot',()=>safe(async()=>{
    const project=pid;
    const result=await command({op:'mcp_capture',project,run:id,capture:info.capture});
    if(project!==pid||id!==rid)return;
    const dialog=node('dialog'),image=node('img');
    image.alt=info.kind+' preview';image.src='data:image/png;base64,'+result.png;
    image.style.maxWidth='85vw';image.style.maxHeight='75vh';
    dialog.append(image,button('Close',()=>dialog.close()));
    dialog.onclose=()=>dialog.remove();document.body.append(dialog);dialog.showModal();
  }));
}
const fullOn=()=>operations?.operator?.profile?.full===true;
const autoOn=()=>operations?.operator?.profile?.auto===true&&projectData?.manifest?.execution_profile==='implementation';
// What was decided for the owner and why. A saved batch can be taken back once no goal is running.
function goalDecisions(id,events){
  const rows=events.filter(e=>e.event==='decision_made'||e.event==='changes_applied'),undone=new Set(events.filter(e=>e.event==='changes_undone').map(e=>e.data.undo));
  const verbs={approve:'Saved',revise:'Asked for a correction in',decline:'Left out'},items=[];
  for(const {event,data:d} of rows){
    if(event==='changes_applied'){
      if(!d.undo)continue;
      const row=items.findLast(x=>x.files&&x.task===d.task&&!x.undo&&x.decision==='approve');if(row)row.undo=d.undo;continue;
    }
    items.push(d.kind==='apply_changes'?{...d}:{...d,files:null});
  }
  if(!items.length)return null;
  const owner=items.every(d=>d.by==='owner');
  return add(node('details','goal-sources goal-decisions'),node('summary','',owner?'Your decisions':items.length+(items.length===1?' decision':' decisions')+' made for you'),
    ...items.map(d=>{
      const gone=undone.has(d.undo),names=d.files||d.packages||[];
      const row=add(node('div','decision-row'),add(node('div','grow'),
        node('strong','',(d.files?verbs[d.decision]:d.decision==='approve'?'Allowed downloading':'Refused downloading')+' '+(names.length>3?names.length+(d.files?' files':' packages'):listNames(names.map(n=>n.split('/').at(-1))))),
        node('p','small muted',gone?'You took this back.':d.reason||'You approved this.')));
      row.title=names.join('\n');
      if(d.undo&&!gone&&!currentGoal())row.append(button('Undo',()=>confirmAction('Take back these changes?',add(node('div'),node('p','','The files go back to how they were before. This only works while nobody has changed them since.'),
        node('p','small muted',names.join(', '))),'Undo changes',async()=>{await command({op:'undo_changes',project:pid,id:d.undo});await poll(true);message('The changes were taken back.')}),'quiet'));
      return row;
    }));
}
// Everything the agents looked at or operated, folded away until someone wants to check it.
function goalSources(id){
  const events=operations?.events||[],looked=events.filter(e=>e.event==='web_research').map(e=>e.data),rounds=[];
  const pages=[...new Set(looked.flatMap(d=>d.pages))],searches=[...new Set(looked.flatMap(d=>d.searches))];
  for(const {data:info} of events.filter(e=>e.event==='mcp_observation')){
    const place=info.kind==='desktop'?'app':'browser';
    if(info.steps){
      const done=info.steps.filter(s=>s.ok).length;
      rounds.push(add(node('details','interaction-round'),
        node('summary','','Used the '+place+', '+(info.problem?'stopped early':done+' of '+(info.steps.length+(info.not_attempted||0))+' actions confirmed')),
        info.url?node('p','small muted',info.url):null,
        info.problem?node('p','small',info.problem):null,
        ...info.steps.map(s=>node('p','small',(s.ok?'✓ ':'✕ ')+Object.entries(s.action).map(([k,v])=>v===true?k:k+' '+v).join(', ')+': '+s.detail)),
        info.viewed?node('p','small muted','The screenshot was sent to the approved '+info.provider+' model.'):null,
        info.discarded_files?.length?node('p','small muted','Discarded sandbox file changes: '+info.discarded_files.join(', ')):null));
    }else rounds.push(node('p','small',(info.available?'Read the ':'Could not read the ')+place));
    if(info.capture)rounds.push(viewCapture(id,info));
  }
  return add(node('details','goal-sources'),node('summary','',pages.length?pages.length+(pages.length===1?' page read':' pages read'):'Steps and evidence'),
    ...rounds,pages.length?WorkspaceVisuals.linkList(pages):null,
    searches.length?add(node('details'),node('summary','',searches.length+(searches.length===1?' search':' searches')),add(node('ul','link-list'),...searches.map(s=>node('li','',s)))):null,
    button('Full report and evidence',()=>openReport(id),'quiet'));
}
// Where a whole-project goal stands. Finished milestones open to show their reviewed result.
function milestoneList(events,done){
  const items=events.filter(e=>e.event==='milestones').at(-1)?.data.items;if(!items)return null;
  const passed=new Map(events.filter(e=>e.event==='milestone_done').map(e=>[e.data.number,e.data]));
  return add(node('ol','milestones'),...items.map((item,i)=>{
    const result=passed.get(i+1),finished=result||done,now=!finished&&i===passed.size;
    const row=node('li',finished?'done':now?'now':''),mark=node('span','step',finished?'✓':String(i+1));
    if(!result)return add(row,mark,add(node('div'),node('span','',item.title),now?node('p','small muted',item.done_when):null));
    const details=add(node('details'),node('summary','',item.title),WorkspaceVisuals.markdown(result.summary));
    return add(row,mark,details);
  }));
}
function goalCard(run){
  const id=run.id,active=id===rid&&!!operations,done=terminal.has(run.status),events=active?operations.events||[]:[];
  const control=action=>safe(async()=>{await command({op:'control',run:id,action});await poll(true)});
  const showMap=()=>{if(rid!==id)setRun(id);toggleMap(true)};
  if(active&&operations.continuable){
    const cause=events.filter(e=>e.event==='goal_interrupted').at(-1)?.data.reason,retry=events.findLast(e=>['goal_interrupted','goal_retry'].includes(e.event));
    const soon=retry?.event==='goal_retry'&&Date.now()/1000-retry.at<retry.data.seconds+30;
    return add(node('section','goal-line goal-stopped'),node('strong','','Paused before it was finished'),
      node('p','muted',(cause&&/^[A-Z].* /.test(cause)?cause.replace(/\.?$/,'. '):'')+(soon?'It continues on its own in a moment.':'Finished steps are saved.')),
      add(node('div','toolbar'),button('Continue',()=>continueGoal(run),'primary'),button('Discard',()=>control('cancel'),'quiet')));
  }
  const group=active?currentTeam(run):null;
  if(!done){
    const live=group?.members.filter(m=>m.phase==='live')||[],asked=active&&Object.values(operations.decisions||{}).some(d=>d.run===id);
    const waiting=active&&operations.quota_waits?.length,paused=run.status==='paused';
    const title=asked||run.status==='waiting'?'Waiting for you':paused?'Paused':waiting?'Waiting':live.length?listNames(live.map(m=>m.name))+(live.length>1?' are working':' is '+WorkspaceVisuals.doing(live[0]).toLowerCase()):'Getting started';
    const latest=events.filter(e=>progressText[e.event]).at(-1);
    const faces=add(node('button','goal-faces'),...(live.length?live:group?.members.slice(0,1)||[]).map(m=>WorkspaceVisuals.logo(m.task.provider)));
    faces.type='button';faces.onclick=showMap;faces.setAttribute('aria-label','Show the workflow map');faces.classList.toggle('moving',!!live.length&&!paused);
    const box=add(node('section','goal-line goal-live'),faces,add(node('div','grow'),node('strong','',title),
      node('p','muted small',latest?progressText[latest.event](latest.data||{}):'Agents work until the goal is reached.')),
      button(paused?'Resume':'Pause',()=>control(paused?'resume':'pause'),'quiet'));
    if(!active)return box;
    const decisions=node('div','stack'),steps=milestoneList(events),made=goalDecisions(id,events);approvalControls(decisions);
    return decisions.children.length||steps||made?add(node('div','stack'),decisions.children.length?decisions:null,box,steps,made):box;
  }
  const answer=projectData.conversation.messages.find(m=>m.run===id&&m.role==='goal_answer');
  const actions=node('div','goal-actions');
  if(run.status==='answered'){
    const reviewer=group?.members.filter(m=>m.role==='Reviewer'&&m.phase==='done').at(-1),maker=WorkspaceVisuals.makers[reviewer?.task.provider];
    actions.append(add(node('span','goal-checked'),node('span','','✓'),node('span','','Reviewed answer')));
    const facts=[maker&&'checked by '+maker,events.length>1&&'took '+WorkspaceVisuals.span(events.findLast(e=>e.event!=='changes_undone').at-events[0].at)].filter(Boolean);
    if(facts.length)actions.append(node('span','muted small',facts.join(', ')));
    if(active&&goalTokens())actions.append(button(goalTokens(),()=>chooseView('models'),'quiet token-link'));
    if(events.some(e=>e.event==='project_recall'&&e.data.sources.length))actions.append(node('span','muted small','Used project memory'));
    actions.append(node('span','grow'));
    if(answer)actions.append(button('Copy',event=>{const copied=event.currentTarget;navigator.clipboard.writeText(answer.text).then(()=>{copied.textContent='Copied';setTimeout(()=>copied.textContent='Copy',1500)},()=>message('Copying was blocked. Use Save answer instead.',true))},'quiet'),
      button('Save answer',()=>{
        const link=document.createElement('a');
        link.href=URL.createObjectURL(new Blob([answer.text],{type:'text/markdown;charset=utf-8'}));
        link.download=pid+'-'+id.slice(0,8)+'.md';link.click();setTimeout(()=>URL.revokeObjectURL(link.href),1000);
      },'quiet'));
    if(!active)actions.append(button('Show workflow',showMap,'quiet'));
    return add(node('section','goal-done'),actions,active?milestoneList(events,true):null,active?goalDecisions(id,events):null,active?goalSources(id):null);
  }
  const title={unverified:'Finished, but not confirmed',cancelled:'Stopped',blocked:'Could not finish'}[run.status]||human(run.status).replace(/^./,c=>c.toUpperCase());
  const box=add(node('section','goal-line goal-stopped'),node('strong','',title));
  if(active){
    const draft=events.filter(e=>e.event==='goal_draft').at(-1)?.data;
    box.append(node('p','muted',run.status==='cancelled'?(events.some(e=>e.event==='control_signal'&&e.data?.action==='cancel')?'You stopped this goal.':'A permission was rejected, withdrawn or expired.'):run.status==='unverified'?
      'The reviewer could not confirm the result after several attempts. Check it yourself or send a follow-up with more detail.':
      'Agents tried several approaches without success. Send a follow-up with more detail or a smaller goal.'));
    if(draft)box.append(add(node('details','draft'),node('summary','','Unconfirmed draft'),WorkspaceVisuals.markdown(draft.summary),
      ...(draft.concerns||[]).map(text=>node('p','small muted','Reviewer: '+text))));
    const steps=milestoneList(events);if(steps)box.append(steps);
    const made=goalDecisions(id,events);if(made)box.append(made);
    box.append(goalSources(id));
  }
  if(!active)box.append(add(node('div','toolbar'),button('Show workflow',showMap,'quiet')));
  return box;
}
function runCard(run){
  const open=()=>{setRun(run.id);chooseView('activity')};
  return add(node('section','goal-line run-card'),add(node('div','grow'),node('strong','',({accepted:'Accepted',waiting:'Waiting for you',running:'Working'}[run.status]||human(run.status).replace(/^./,c=>c.toUpperCase()))),node('p','muted small',run.status==='waiting'?'It needs your decision.':formatTime(run.started))),
    button(run.status==='waiting'?'Review':'Open',open,run.status==='waiting'?'primary':'quiet'));
}
function chatMessage(item){
  if(item.role.startsWith('room_'))return roomMessage(item);
  if(item.role==='scan_note')return node('p','room-note',item.text);
  const own=item.role==='operator',bubble=node('article','message '+(own?'operator':'coordinator'));
  bubble.title=formatTime(item.at);
  add(bubble,node('span','sr-only',own?'You said':'Answer'),own?node('div','body',item.text):WorkspaceVisuals.markdown(item.text));
  if(item.attachments?.length)bubble.append(node('p','small muted','Attached: '+item.attachments.join(', ')));
  return own&&projectData?.conversation?.runs?.find(r=>r.id===item.run)?.room?withActions(bubble,item):bubble;
}
const examples=[['Research a question','Research this question and write a clear report with sources: …'],['Improve the project','Improve this in the project, test it and show me the changes: …'],['Explain something','Explain this so a beginner understands it: …']];
const talkExamples=[['Find ideas','Let’s find ideas for: …'],['Compare options','Help me choose between: …'],['Challenge my idea','Here is my idea. What is wrong with it, and how could it be better? …']];
function modeCards(room){
  const card=(mode,mark,title,text)=>{const el=add(button('',()=>pickMode(mode),'mode-card'),icon(mark),add(node('span','grow'),node('strong','',title),node('span','muted small',text)));el.setAttribute('aria-pressed',String(room===(mode==='room')));return el};
  return add(node('div','mode-cards'),card('goal','goal','Goal','Agents plan it, do the work and check each other.'),card('room','talk','Discussion','Talk it through with ChatGPT, Claude and Gemini.'));
}
const atWork=()=>!!(currentGoal()||currentRoom());
function renderChat(){
  const host=$('chat-content'),scroll=$('chat-scroll');const bottom=scroll.scrollHeight-scroll.scrollTop-scroll.clientHeight<110;
  const messages=cid==='legacy'?projectData?.legacy||[]:projectData?.conversation?.messages||[],runs=projectData?.conversation?.runs||[];
  const parts=[],part=(key,state,build)=>parts.push({key:String(key),state:JSON.stringify(state),build});
  if(!messages.length&&!runs.length&&!sending){
    const room=roomMode();
    if(pid)part('welcome',[pid,room],()=>add(node('div','welcome'),add(node('div','welcome-team'),...['claude','codex','agy'].map(p=>WorkspaceVisuals.logo(p,'large'))),
      node('h1','',room?'What should we talk about?':'What should we get done?'),modeCards(room),
      add(node('div','examples'),...(room?talkExamples:examples).map(([label,text])=>button(label,()=>{$('message').value=text;$('message').focus();const at=text.indexOf('…');if(at>=0)$('message').setSelectionRange(at,at+1);updateSend()})))));
    else part('welcome','none',projectCard);
  }
  // Progress signals arrive every second. Only the parts that really changed are redrawn, so reading and selecting stay undisturbed.
  const steps=(operations?.events||[]).filter(e=>e.event!=='progress');
  const live=runs.some(run=>run.id===rid&&!terminal.has(run.status))&&taskNodes().map(t=>[t.id,t.status,WorkspaceVisuals.doing({task:t,role:''})]);
  const runPart=run=>{
    if(run.room){if(run===runs.at(-1)&&!sending)part('run-'+run.id,[run,run.id===rid&&[operations?.status,steps.length,steps.at(-1)?.seq,operations?.quota_waits]],()=>{const foot=roomFoot(run);foot.dataset.run=run.id;return foot});return}
    if(run.goal)part('run-'+run.id,[run,run.id===rid&&[operations?.status,operations?.continuable,steps.length,steps.at(-1)?.seq,live,operations?.decisions,operations?.quota_waits,operations?.stage,operations?.access.routes]],()=>{const card=goalCard(run);card.classList.add('run-card');card.dataset.run=run.id;return card});
    else if(!['answered','chat'].includes(run.status))part('run-'+run.id,run,()=>runCard(run));
  };
  const pinned=messages.filter(item=>item.pin);
  if(pinned.length)part('pinned',pinned.map(item=>item.id),()=>pinnedMessages(pinned));
  messages.forEach((item,index)=>{
    const helperRun=item.role==='room_helper'&&runs.find(r=>r.id===item.run)?.status;
    part('message-'+index,[item.run,item.at,item.text.length,item.attachments,item.pin,item.vote,item.reply_to?.id,item.done,helperRun],()=>chatMessage(item));
    if(!messages.slice(index+1).some(later=>later.run===item.run)){const run=runs.find(r=>r.id===item.run);if(run)runPart(run)}
  });
  for(const run of runs)if(!messages.some(item=>item.run===run.id))runPart(run);
  const used=projectData?.conversation?.tokens;
  if(used&&!atWork())part('tokens',used,()=>{const n=x=>x.toLocaleString('en-US');const el=node('p','room-note chat-tokens',n(used.input+used.output)+' tokens used in this chat');
    el.title=n(used.input)+' read, '+n(used.cached)+' of them from the cache at a lower rate. '+n(used.output)+' written.'+(used.unreported.length?' '+listNames(used.unreported.map(p=>voices[p]||p))+' does not report what it reads.':'');return el});
  if(sending)part('sending',1,()=>add(node('div','thinking-indicator'),node('i'),node('i'),node('i'),node('span','sr-only','Sending')));
  // Keep what the owner has opened or is typing while live updates redraw a part.
  const typing=document.activeElement?.dataset?.note,caret=typing&&document.activeElement.selectionStart;
  const label=el=>el.closest('.run-card')?.dataset.run+'/'+el.querySelector('summary')?.textContent;
  const opened=new Set([...host.querySelectorAll('.run-card details[open]')].map(label));
  const present=new Map([...host.children].map(el=>[el.dataset.part,el])),scope=pid+'/'+cid,wanted=parts.map(item=>{
    const key=scope+'/'+item.key,old=present.get(key);if(old?.partState===item.state)return old;
    const el=item.build();el.dataset.part=key;el.partState=item.state;return el;
  });
  for(const el of [...host.children])if(!wanted.includes(el))el.remove();
  wanted.forEach((el,index)=>{if(host.children[index]!==el)host.insertBefore(el,host.children[index]||null)});
  for(const el of host.querySelectorAll('.run-card details'))if(opened.has(label(el)))el.open=true;
  if(typing){const field=[...host.querySelectorAll('textarea[data-note]')].find(el=>el.dataset.note===typing);if(field&&field!==document.activeElement){field.focus();field.setSelectionRange(caret,caret)}}
  const answered=wanted.findLast(el=>el.classList.contains('coordinator'));
  if(sending||bottom){
    // A finished answer is read from its beginning.
    if(answered&&!present.has(answered.dataset.part)&&present.size&&!sending)answered.scrollIntoView({block:'start'});else scroll.scrollTop=scroll.scrollHeight;
  }
  const goal=currentGoal(),talk=currentRoom(),room=roomMode(),running=goal||talk;
  updateSend();$('message').disabled=!pid||sending;$('attach-file').disabled=!pid||sending||!!running;
  $('goal-mode').disabled=!!goal||sending;
  $('goal-mode-label').hidden=room;
  $('chat-mode').hidden=!pid||!(messages.length||runs.length||sending);
  document.querySelectorAll('#chat-mode [data-mode]').forEach(el=>{el.setAttribute('aria-pressed',String((el.dataset.mode==='room')===room));el.disabled=!!running||sending||cid==='legacy'});
  $('brief-switch').hidden=!pid||cid==='legacy';$('use-brief').checked=briefOn();$('use-brief').disabled=!!goal||sending;
  $('stop-goal').hidden=!running;$('stop-goal').onclick=()=>safe(async()=>{await command({op:'control',run:running.id,action:'cancel'});await poll(true)});
  $('message').placeholder=room?(talk?'Join in':messages.length?'Say something to the room':'What is on your mind?'):goal?'Add guidance for the agents':messages.length?'Ask a follow-up or set a new goal':'Describe what you want done';
  $('compose-hint').textContent=!pid?'Create a project to begin.':fullOn()?room?'Full autonomy is on. Helpers can add and use plugins.':'Full autonomy is on. You can undo saved changes.':room?projectData?.plugins?.length?'They talk here. Helpers can use your plugins.':'They only talk here. No files are changed.':autoOn()?'Auto mode is on. You can undo saved changes.':'Your files change only after you approve.';
  renderAttachments();renderReply();
}
function updateSend(){
  const open=operations?.access.routes||operations?.operator?.remembered||operations?.operator?.enabled&&$('message').value.trim();
  $('send').disabled=!pid||sending||!open;
}
function confirmAction(title,content,label,fn){
  $('confirm-title').textContent=title;clear($('confirm-content'),content);$('confirm-action').textContent=label;$('confirm-action').disabled=false;
  $('confirm-action').onclick=()=>{$('confirm-dialog').close();safe(fn)};$('confirm-dialog').showModal();
}
async function startExecution(){
  if(!pid||!operations?.access.routes)return;const m=projectData.manifest,project=pid;
  const details=add(node('div'),node('p','',m.objectives.problem_definition),node('p','muted',paces[m.execution.autonomy]+'.'),$('message').value.trim()?node('p','muted','Your unsent chat message is kept. It is not part of this plan.'):null,add(node('ul'),...m.objectives.acceptance_criteria.map(x=>node('li','',x))));
  const config=projectData.strategy;
  if(config)details.append(node('p','muted',config.template==='recommended'?(projectData.recommended?'Agents reuse the plan that worked best before.':'Agents make a new plan.'):config.template?'Agents reuse the plan you chose.':'Agents make a new plan.'));
  confirmAction('Run the project plan?',details,'Start',async()=>{
    if(pid!==project)return;starting=true;renderChat();try{const conversation=await ensureConversation(project,cid);const response=await command({op:'start',project,conversation});if(sameScope(project,conversation)){setRun(response.run);message('Agents have started. You will be asked here when they need you.');chooseView('activity');await poll(true)}}finally{starting=false;renderChat()}
  });
}

function operatorError(error){$('operator-error').textContent=error.message||String(error)}
function operatorLabel(title,field){return add(node('label'),node('span','',title),field)}
function operatorCheck(title){const input=node('input');input.type='checkbox';return [input,add(node('label','operator-check'),input,node('span','',title))]}
function modelChoices(provider,saved){
  const list=node('div','operator-models'),rows=new Set();
  let catalog=null;
  const more=button('Add model',()=>append());
  more.disabled=true;
  function append(initial){
    const row=node('div','operator-model'),model=node('select'),tier=node('select');
    selectOptions(model,initial?[[initial.model,initial.model]]:[['','Check provider first']],initial?.model||'');
    selectOptions(tier,tierNames.slice(1).map((name,i)=>[String(i+1),name]),String(initial?.capacity||2));
    const levels=node('div','toolbar'),inputs=new Map();
    for(const level of ['light','low','medium','high','extra','xhigh','extra_high']){
      const [input,label]=operatorCheck(levelName(provider==='codex'?'gpt-':provider+'-',level));
      input.checked=!!initial?.efforts?.includes(level);
      inputs.set(level,input);levels.append(label);
    }
    function refresh(changed=false){
      const id=model.value.trim(),supported=catalog?.efforts[id]||[];
      model.disabled=!catalog;
      tier.disabled=!catalog||!id;
      if(changed){
        const suggested=catalog?.capacities[id]??(/\bhaiku\b/i.test(id)?1:/\bopus\b/i.test(id)?3:2);
        tier.value=String(suggested);
      }
      for(const [level,input] of inputs){
        input.parentElement.hidden=provider==='agy'?!['low','medium','high'].includes(level):!supported.includes(level);
        input.disabled=input.parentElement.hidden||!catalog||!id||!!fixedEffort(id)||(provider!=='agy'&&!supported.includes(level));
        if(catalog&&(changed||input.disabled))input.checked=provider!=='agy'&&supported.includes(level);
      }
    }
    function load(){
      if(catalog){
        const prior=model.value;
        selectOptions(model,[['','Choose exact model'],...catalog.models.map(x=>[x,x])],catalog.models.includes(prior)?prior:'');
      }
      refresh();
    }
    const entry={load,read:()=>({provider,model:model.value.trim(),capacity:Number(tier.value),
      efforts:[...inputs].filter(([,input])=>input.checked).map(([level])=>level)})};
    rows.add(entry);
    const remove=button('Remove',()=>{rows.delete(entry);row.remove();if(!rows.size)append()},'quiet');
    model.oninput=()=>refresh(true);
    row.append(add(node('div','operator-model-fields'),operatorLabel('Exact model',model),operatorLabel('Model tier',tier),remove),
      add(node('div','operator-provider-head'),node('span','small muted','Effort'),levels));
    list.append(row);load();
  }
  if(saved.length)saved.forEach(append);else append();
  const note=provider!=='agy'?'The provider lists these levels.':
    'Only choose levels you know this model has.';
  return {host:add(node('div'),list,more,node('p','small muted',note+' Leave all empty for the default.')),
    load(info){catalog=info;more.disabled=false;for(const row of rows)row.load()},
    read:()=>[...rows].map(row=>row.read())};
}
async function openOperator(sendAfter=false){
  if(!pid)return;
  const project=pid, state=operations?.operator, m=projectData?.manifest;
  const pending=sendAfter===true?{cid,text:$('message').value,mode:$('goal-mode').value}:null;
  if(!m)return;
  $('operator-error').textContent='';$('operator-title').textContent='Turn on agents';
  const host=$('operator-content');clear(host);
  if(!$('operator-dialog').open)$('operator-dialog').showModal();
  if(state?.reason){host.append(node('p','muted',state.reason));return}
  const saved=state?.profile, providersPanel=node('div','auto-pool'), editors=node('div','stack');
  const classification=node('select');
  const profile=node('select');
  selectOptions(profile,Object.entries(profileNames),m.execution_profile||'research');
  const files=node('textarea');files.rows=3;files.placeholder='. or project-relative paths';
  files.value=(m.implementation_files||['.']).join('\n');
  const suite=node('input');suite.placeholder='Detect from project';
  suite.value=(m.implementation_command||[]).map(a=>/^[\w./=-]+$/.test(a)?a:JSON.stringify(a)).join(' ');
  const scope=add(node('div','stack'),operatorLabel('Files agents may change',files),
    node('p','small muted','One file or folder per line. A single dot means the whole project. These files can be sent to the models. Hidden files, passwords and installed packages are left out.'),
    node('p','small muted','Agents test changes in an offline copy and repair them until the tests pass. You approve downloads and the final changes.'),
    add(node('details'),node('summary','','Use my own test command'),operatorLabel('Test command',suite),
      node('p','small muted','Start with python, pytest or node. Leave it empty to let agents choose. Limit 120 seconds and 2 GB.')));
  profile.onchange=()=>{scope.hidden=profile.value!=='implementation'};profile.onchange();
  selectOptions(classification,[['','Choose one'],['internal','Normal project, shared only with these subscriptions'],['public','Public material']],['public','internal'].includes(m.classification.sensitivity)?m.classification.sensitivity:'');
  const policy=add(node('div','auto-policy'),node('strong','','Work until complete'),
    node('p','small','Agents use only your included allowance. When it runs out they wait and continue later. Keep this window open.'));
  const [continuous,continuousLabel]=operatorCheck('No limit on the number of model calls');
  continuous.checked=saved?.continuous_workflow??true;
  const [remember,rememberLabel]=operatorCheck('Remember this until I turn agents off');
  const [recall,recallLabel]=operatorCheck('Use what earlier goals in this project found');
  const [openWeb,openWebLabel]=operatorCheck('Let agents search and read the web on their own');
  openWeb.checked=saved?!!saved.open_web:true;
  const [look,lookLabel]=operatorCheck('Let agents look through this project’s files on their own');
  look.checked=saved?saved.project_files!==false:true;
  const [measure,measureLabel]=operatorCheck('Let agents work with their own tools and run programs in a sealed copy');
  measure.checked=saved?saved.experiments!==false:true;measureLabel.hidden=profile.value!=='implementation';
  const [auto,autoLabel]=operatorCheck('Auto mode: the orchestrator decides about file changes and downloads, so nobody waits for you');
  auto.checked=saved?.auto!==false;autoLabel.hidden=measureLabel.hidden;
  profile.addEventListener('change',()=>{measureLabel.hidden=autoLabel.hidden=profile.value!=='implementation'});
  const [full,fullLabel]=operatorCheck('Full autonomy: agents install and use plugins and packages themselves, and save changes without asking');full.checked=!!saved?.full;
  const covered=()=>{openWebLabel.hidden=lookLabel.hidden=recallLabel.hidden=full.checked;measureLabel.hidden=autoLabel.hidden=full.checked||profile.value!=='implementation'};
  full.onchange=covered;profile.addEventListener('change',covered);
  const [desktop,desktopLabel]=operatorCheck('Let agents check the status of desktop control, without clicks or screenshots');
  desktop.checked=!!saved?.desktop_status;
  const pages=node('textarea');pages.value=(saved?.browser_pages||[]).join('\n');
  pages.placeholder='https://docs.example.org/guide';
  const [interactive,interactiveLabel]=operatorCheck('Let agents click, type and take screenshots on these websites');
  interactive.checked=!!saved?.browser_interaction;
  const appPath=node('input');appPath.value=saved?.desktop_app||'';appPath.placeholder='app.py';
  const appLabel=operatorLabel('A Tkinter app in this project that agents may run and test',appPath);
  appLabel.hidden=profile.value!=='implementation';
  profile.addEventListener('change',()=>{appLabel.hidden=profile.value!=='implementation'});
  const observations=add(node('details'),node('summary','','Websites and apps'),
    operatorLabel('Websites agents may open, one address per line (up to 3)',pages),
    node('p','small muted','Text and screenshots from these pages go to your models.'),interactiveLabel,
    node('p','small muted','Covers each address and the pages below it. No sign-in, page scripts or downloads. Sending a form still asks you.'),appLabel,
    node('p','small muted','The app runs in a separate copy that cannot reach your windows, files or network.'),desktopLabel);
  remember.checked=saved?saved.remember_access===true:true;
  recall.checked=saved?saved.recall_answers===true:true;
  const [adaptive,adaptiveLabel]=operatorCheck('Pick the best model for each step');
  adaptive.checked=true;
  const budget=node('input');budget.type='number';budget.min='1';budget.max=m.execution.project_runs;budget.value=saved?.limits.project_runs||m.execution.project_runs;
  const budgetLabel=operatorLabel('Most model calls in this project',budget);
  const [unlimited,unlimitedLabel]=operatorCheck('No project limit, but a limit for each goal');
  unlimited.checked=!!saved?.unlimited_project;
  function updateBudget(){
    unlimitedLabel.hidden=continuous.checked;
    budgetLabel.hidden=continuous.checked||unlimited.checked;
    policy.hidden=!continuous.checked;
  }
  unlimited.onchange=continuous.onchange=updateBudget;updateBudget();
  const advanced=add(node('details','technical-details'),node('summary','','Limits and models'),continuousLabel,unlimitedLabel,budgetLabel,adaptiveLabel);
  const fields=node('div','form-grid'),limitInputs={};
  for(const [key,title] of [['concurrency','Agents working at once'],['task_runs','Attempts per step'],['retries','Retries after a bad reply'],['iterations','Rounds when calls are limited'],['timeout_seconds','Time limit per call (seconds)']]){
    const input=node('input');input.type='number';input.min=key==='retries'?'0':'1';input.max=m.execution[key];input.value=saved?.limits[key]??m.execution[key];limitInputs[key]=input;fields.append(operatorLabel(title,input));
  }
  advanced.append(fields,node('h3','','Models'),editors);
  const summary=node('p','small muted','Checking your subscriptions…');
  const chosen=new Map();
  covered();
  const next=button('Continue',async()=>{
    next.disabled=true;$('operator-error').textContent='';
    try{
      if(pid!==project)throw Error('The project changed. Open this screen again.');
      const routes=[...chosen.values()].filter(v=>v.check.checked).flatMap(v=>v.models.read());
      if(!routes.length)throw Error('No model is available. See Limits and models.');
      const limits=Object.fromEntries(Object.entries(limitInputs).map(([key,input])=>[key,Number(input.value)]));
      const review=await command({op:'operator_prepare',project,sensitivity:classification.value,
        budget:continuous.checked||unlimited.checked?'unlimited':Number(budget.value),continuous_workflow:continuous.checked,
        limits,routes,until_revoked:remember.checked,full:full.checked,open_web:openWeb.checked,project_files:look.checked,experiments:measure.checked,auto:auto.checked,desktop_status:desktop.checked,
        browser_interaction:interactive.checked,desktop_app:profile.value==='implementation'?appPath.value.trim():'',
        browser_pages:pages.value.split('\n').map(x=>x.trim()).filter(Boolean),remember_access:remember.checked,recall_answers:recall.checked,adaptive:adaptive.checked,execution_profile:profile.value,
        implementation_command:suite.value,implementation_files:files.value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean)});
      if(next.isConnected&&$('operator-dialog').open&&pid===project)showOperatorReview(project,review,()=>clear(host,...setup),pending);
    }catch(e){operatorError(e)}finally{next.disabled=false}
  },'primary');
  next.disabled=true;
  const setup=[heading(m.project.name),operatorLabel('What this project contains',classification),
    operatorLabel('What agents may do',profile),scope,
    policy,fullLabel,openWebLabel,lookLabel,measureLabel,autoLabel,rememberLabel,recallLabel,observations,add(node('div','operator-provider-head'),node('h3','','Your subscriptions'),summary),providersPanel,advanced,next];
  clear(host,...setup);
  const panels=Object.keys(names).map(provider=>{
    const row=add(node('div','auto-provider'),node('strong','',names[provider]),node('small','muted','Checking…'));
    providersPanel.append(row);
    const editor=node('div','card operator-provider');editors.append(editor);
    const checkProvider=async()=>{
      clear(editor,node('p','small muted','Checking '+names[provider]+'…'));
      chosen.delete(provider);
      try{
        const info=await command({op:'operator_discover',project,provider});
        const options=info.suggestions||[], count=options.length;
        const [check,label]=operatorCheck(names[provider]);
        check.checked=count>0;
        const models=modelChoices(provider,options);models.load(info);
        const description=count?count+' model'+(count===1?'':'s')+', '+Number(info.quota[0].toFixed(1))+'% left':'No eligible models';
        const detail=node('small','muted');
        const update=()=>{detail.textContent=check.checked?description:count?'Not used, '+description:description};
        check.onchange=update;update();
        clear(row,node('strong','',names[provider]),detail);
        editor.append(label,models.host);
        chosen.set(provider,{check,models});
      }catch(e){
        clear(row,node('strong','',names[provider]),node('small','muted','Unavailable'));
        clear(editor,node('strong','',names[provider]),node('p','small muted',e.message));
      }
      editor.append(button('Refresh '+names[provider],checkProvider,'quiet'));
    };
    return checkProvider();
  });
  await Promise.all(panels);
  if(!next.isConnected)return;
  summary.textContent='';
  next.disabled=false;
  if(![...chosen.values()].some(v=>v.check.checked)){
    advanced.open=true;summary.textContent='None available yet';
  }
}
function verificationPlan(plan){
  const packages=[...plan.python,...plan.npm];
  return add(node('div','stack'),node('strong','','Detected checks'),
    ...plan.commands.map(cmd=>node('code','small',cmd.join(' '))),
    add(node('details'),node('summary','',packages.length+(packages.length===1?' declared package':' declared packages')),
      node('pre','change-diff',packages.join('\n')||'No installation needed')));
}
// What full autonomy means, in the words the owner approves.
const fullTerms=review=>['Full autonomy: agents and helpers find, install and use plugins and packages without asking you.'+(review.execution_profile==='implementation'?' They also save file changes. You can undo those.':''),
  'Every download is checked first against the list of known malware, for suspicious code and with Windows Defender. Only what looks malicious is blocked.',
  'Plugins are saved in the project folder but run with your own Windows rights. They could read, change, delete or send any of your files, and undo does not cover that. The check cannot stop an agent that makes a mistake or is tricked.'];
function showOperatorReview(project,review,back,pending){
  const host=$('operator-content');clear(host);$('operator-title').textContent='Check and approve';
  const missing=review.missing||[],catalog=add(node('details','technical-details'),node('summary','','All models and details'));
  const providers=[...new Set(review.routes.map(r=>names[r.provider]))];
  host.append(heading(review.routes.length+' models from '+listNames(providers),review.adaptive?'The best one is picked for each step.':'Your saved model choice is used.'),
    node('p','',profileNames[review.execution_profile]+'. Included allowance only.'),
    node('p','small muted',review.execution_profile==='implementation'?
      'Agents may prepare changes in '+review.implementation_files.join(', ')+' ('+review.file_count+' files) and test them offline with '+(review.implementation_command.join(' ')||'automatic checks')+'.'+(review.auto?'':' You approve every change.'):'Agents cannot change files or run commands.'),
    node('p','small muted',review.continuous_workflow?'Agents work until the goal is reached. When one subscription runs out they switch or wait. '+(review.until_revoked?'Valid until you turn agents off.':'Valid for up to seven days.')+' Closing the window stops them.':
      'Up to '+review.limits.project_runs+' model calls '+(review.unlimited_project?'for each goal':'in this project')+(review.until_revoked?', until you turn agents off.':', for up to 60 minutes.')),
    node('p','small muted',missing.length?'Some of these models are new here. Look at the list before you approve.':'You approved these models before.'),catalog);
  if(review.verification){
    catalog.before(verificationPlan(review.verification));
    if(review.continuous_workflow)catalog.before(node('p','small muted','Repairing a change may take more attempts than usual.'));
    if(review.adaptive)catalog.before(node('p','small muted','If a repair fails, a stronger model takes over.'));
  }
  if(review.owner_models?.length)catalog.before(node('p','small','Not listed by the provider, added at your request: '+review.owner_models.join(', ')+'. Check that your plan includes them.'));
  const groups=new Map();
  for(const r of review.routes){
    const suffix=fixedEffort(r.model),family=suffix?r.model.slice(0,-suffix.length-1):r.model;
    const key=names[r.provider]+' · '+family+' · '+tierNames[r.capacity];
    if(!groups.has(key))groups.set(key,[]);
    groups.get(key).push(r);
  }
  for(const [key,rows] of groups){
    const label=key+' · effort '+rows.sort((a,b)=>['low','medium','high','xhigh','max'].indexOf(fixedEffort(a.model))-['low','medium','high','xhigh','max'].indexOf(fixedEffort(b.model))).map(r=>effortLabel(r.model,r.efforts)).join(', ');
    catalog.append(rows.some(r=>fixedEffort(r.model))?add(node('details'),node('summary','',label),
      ...rows.map(r=>node('p','small muted',r.model))):node('p','small',label));
  }
  catalog.append(
    node('p','small muted','Files they may read: '+(review.permissions.readable_paths.join(', ')||'None')),
    node('p','small muted','Up to '+review.limits.concurrency+' agents at once, '+review.limits.task_runs+' attempts per step, '+review.limits.timeout_seconds+' seconds per call'),
    node('p','small muted',review.terms));
  const [attested,label]=operatorCheck('I approve this, and extra paid usage is turned off for these models.');
  host.append(node('p','small muted','For a goal in the chat, agents plan and revise without asking you.'+(review.auto?'':' File changes always ask.')));
  if(missing.length)host.append(label);
  if(review.project_files)host.append(node('p','small','Agents may search and open any text file in this project, and send what they read to these models. Hidden files and files that look like they hold a password are left out.'));
  if(review.experiments)host.append(node('p','small','Agents may read, edit and run programs with the tools of their own apps, in a sealed copy of this project. Programs there have no internet and cannot see your other files. What they read and print goes to these models.'+(review.auto?'':' Changes reach the project only when you approve them.')));
  if(review.full)for(const text of fullTerms(review))host.append(node('p','small',text));
  if(review.auto&&!review.full)host.append(node('p','small','Auto mode is on. The orchestrator decides which tested file changes are saved and which public packages may be downloaded for the sandbox. You can undo saved changes. Sending a form still asks you.'));
  if(review.open_web)host.append(node('p','small','Agents may search the web and read any public page. Search words go to the providers and the sites. No sign-in, forms or downloads.'));
  for(const page of review.browser_pages||[])host.append(node('p','small','Agents may open '+page));
  if(review.browser_interaction)host.append(node('p','small','Agents may click, type and take screenshots on these addresses and the pages below them. Screenshots may go to Claude and Codex. No sign-in. Sending a form asks you each time.'));
  if(review.desktop_app)host.append(node('p','small','Agents may run and operate '+review.desktop_app+' in a separate copy and take screenshots of it. Files it changes are thrown away.'));
  if(review.desktop_status)host.append(node('p','small','Agents may see the status of desktop control. No screenshots or clicks.'));
  if(review.remember_access)host.append(node('p','small','This is remembered until you turn agents off.'));
  if(review.recall_answers)host.append(node('p','small','Parts of earlier reviewed answers from this project may be sent to these models.'));
  if(pending)host.append(node('p','small','Your message is sent when you approve: '+pending.text));
  const unlock=button(pending?'Approve and start':'Approve',async()=>{
    unlock.disabled=true;$('operator-error').textContent='';
    try{
      await command({op:'operator_unlock',project,token:review.token,approved:attested.checked});
      $('operator-dialog').close();routingDirty=false;await poll(true);
      if(view==='models')await loadProviders();
      if(pending&&sameScope(project,pending.cid)&&pending.text===$('message').value&&pending.mode===$('goal-mode').value&&!sending&&!currentGoal()){
        $('composer').requestSubmit();
      }else message('Agents are ready. Send a goal.');
    }catch(e){operatorError(e);unlock.disabled=false}
  },'primary');
  unlock.disabled=!!missing.length;attested.onchange=()=>unlock.disabled=!attested.checked;
  host.append(add(node('div','toolbar'),button('Back',()=>{$('operator-title').textContent='Turn on agents';$('operator-error').textContent='';back()}),unlock));
}
// One screen between a prompt and working agents. Everything here is reviewed by the server first.
async function openStart(){
  const m=projectData?.manifest,state=operations?.operator,project=pid;
  if(!m||!state?.enabled||state.reason){openOperator(true);return}
  const pending={cid,text:$('message').value,mode:$('goal-mode').value},saved=state.profile,dialog=$('operator-dialog');
  $('operator-error').textContent='';$('operator-title').textContent='Let agents work on '+m.project.name;
  const host=$('operator-content');clear(host);if(!dialog.open)dialog.showModal();
  const share=node('select');
  selectOptions(share,[['internal','Normal project, shared only with these subscriptions'],['public','Public material']],
    m.classification.sensitivity==='public'?'public':'internal');
  const [write,writeLabel]=operatorCheck('Let agents prepare file changes');
  write.checked=saved?m.execution_profile==='implementation':true;
  const [auto,autoLabel]=operatorCheck('Auto mode: the orchestrator decides about file changes and downloads, so nobody waits for you');auto.checked=saved?.auto!==false;
  const pages=node('textarea');pages.rows=2;pages.value=(saved?.browser_pages||[]).join('\n');pages.placeholder='https://docs.example.org/guide/';
  const [full,fullLabel]=operatorCheck('Full autonomy: agents install and use plugins and packages themselves, and save changes without asking');full.checked=!!saved?.full;
  const [web,webLabel]=operatorCheck('Let agents search and read the web on their own');web.checked=saved?!!saved.open_web||!saved.browser_pages?.length:true;
  const [look,lookLabel]=operatorCheck('Let agents look through this project’s files on their own');look.checked=saved?saved.project_files!==false:true;
  const [measure,measureLabel]=operatorCheck('Let agents work with their own tools and run programs in a sealed copy');measure.checked=saved?saved.experiments!==false:true;
  const app=node('input');app.value=saved?.desktop_app||'';app.placeholder='app.py';
  const appLabel=operatorLabel('A Tkinter app in this project that agents may run and test',app);
  const [remember,rememberLabel]=operatorCheck('Remember this so I only approve once');remember.checked=saved?.remember_access!==false;
  const [recall,recallLabel]=operatorCheck('Use what earlier goals in this project found');recall.checked=saved?.recall_answers!==false;
  const summary=node('div','start-summary'),begin=button('Approve and start',approve,'primary');begin.disabled=true;
  const more=button('More settings',()=>{generation++;openOperator(true)},'quiet');
  clear(host,node('blockquote','start-goal',pending.text.length>400?pending.text.slice(0,400)+'…':pending.text),
    fullLabel,summary,add(node('details','technical-details'),node('summary','','Change what agents may do'),webLabel,lookLabel,writeLabel,autoLabel,measureLabel,
      operatorLabel('What this project contains',share),
      operatorLabel('Websites agents may also click through and take screenshots of (optional, up to 3 addresses)',pages),
      node('p','small muted','Agents can read, click, type and take screenshots on these addresses and the pages below them. Sending a form still asks you.'),
      appLabel,rememberLabel,recallLabel,more),
    add(node('div','toolbar'),node('span','grow'),begin));
  let generation=0,routes=null,review=null;
  const alive=()=>dialog.open&&pid===project&&begin.isConnected;
  async function discover(){
    clear(summary,node('p','small muted','Checking your subscriptions…'));
    const found=await Promise.all(Object.keys(names).map(async provider=>{
      try{return {provider,info:await command({op:'operator_discover',project,provider})}}catch(error){return {provider,error}}
    }));
    routes=found.flatMap(f=>f.info?.suggestions||[]);
    return found;
  }
  let found=[];
  async function prepare(){
    const mine=++generation;begin.disabled=true;review=null;if(full.checked)write.checked=true;webLabel.hidden=lookLabel.hidden=writeLabel.hidden=recallLabel.hidden=full.checked;appLabel.hidden=!write.checked;measureLabel.hidden=autoLabel.hidden=!write.checked||full.checked;$('operator-error').textContent='';
    if(!routes){found=await discover();if(mine!==generation||!alive())return}
    if(!routes.length){
      clear(summary,node('p','','No signed-in subscription is available right now.'),
        ...found.map(f=>node('p','small muted',names[f.provider]+' · '+(f.error?.message||'No eligible models'))),
        button('Check again',()=>{routes=null;prepare()}));return;
    }
    clear(summary,node('p','small muted','Checking the project…'));
    const addresses=pages.value.split('\n').map(x=>x.trim()).filter(Boolean);
    const ask=profile=>command({op:'operator_prepare',project,sensitivity:share.value,budget:'unlimited',continuous_workflow:true,routes,
      until_revoked:remember.checked,remember_access:remember.checked,recall_answers:recall.checked,adaptive:true,
      full:full.checked,open_web:web.checked,project_files:look.checked,experiments:measure.checked,auto:auto.checked,desktop_status:!!saved?.desktop_status,browser_pages:addresses,browser_interaction:addresses.length>0,
      desktop_app:profile==='implementation'?app.value.trim():'',execution_profile:profile,
      implementation_files:profile==='implementation'?(m.implementation_files?.length?m.implementation_files:['.']):[],
      implementation_command:profile==='implementation'?(m.implementation_command||[]).map(a=>/^[\w./=-]+$/.test(a)?a:JSON.stringify(a)).join(' '):''});
    let limitation='';
    try{
      let result;
      try{result=await ask(write.checked?'implementation':'research')}
      catch(error){
        if(!write.checked||app.value.trim())throw error;
        limitation=error.message;result=await ask('research');
      }
      if(mine!==generation||!alive())return;
      review=result;
    }catch(error){if(mine===generation&&alive()){clear(summary);operatorError(error)}return}
    const pool=found.filter(f=>f.info?.suggestions?.length).map(f=>names[f.provider]+' ('+Math.round(f.info.quota[0])+'% left)').join(', ');
    clear(summary,node('strong','','What you are approving'),add(node('ul','info-list'),
      node('li','',share.value==='public'?'This project is public material.':'The project is shared only with these subscriptions.'),
      node('li','','Models: '+pool+'. Included allowance only.'),
      ...(review.full?fullTerms(review).map(text=>node('li','',text)):[]),
      review.full?null:node('li','',review.execution_profile==='implementation'?review.auto?'Auto mode: agents test file changes in a sandbox, and the orchestrator decides what is saved. It also decides which public packages may be downloaded for the sandbox. You can undo saved changes.':'Prepare file changes and test them in a sandbox. You approve each change before it is saved.':review.project_files?'Agents cannot change files.':'Agents may read files you attach. They cannot change files.'),
      review.project_files?node('li','','Search and open any text file in the project. Hidden files and files that look like they hold a password are left out.'):null,
      review.experiments?node('li','','Read, edit and run programs with the tools of their own apps, in a sealed copy of the project. Programs there have no internet and cannot see your other files. What they read and print goes to the models.'+(review.auto?'':' Changes reach the project only when you approve them.')):null,
      review.open_web?node('li','','Search the web and read any public page. Agents choose the sources. They cannot sign in, send forms or download files this way.'):null,
      ...(review.browser_pages||[]).map(page=>node('li','','Browse '+page+' and the pages below it.')),
      review.desktop_app?node('li','','Run '+review.desktop_app+' in a disposable copy, separate from your windows and files.'):null,
      review.recall_answers?node('li','','Reuse reviewed answers and your guidance from this project.'):null,
      node('li','',review.remember_access?'Valid until you turn agents off.':'Valid for up to seven days, or until you close the window or turn agents off.')),
      limitation?node('p','error','Agents cannot prepare file changes yet. '+limitation):null,
      review.owner_models?.length?node('p','small muted','Not listed by the provider, added at your request: '+review.owner_models.join(', ')+'.'):null,
      node('p','small muted','By approving, you confirm that the project may be shared with these subscriptions and that extra paid usage is turned off for them.'));
    begin.disabled=false;
  }
  async function approve(){
    if(!review)return;begin.disabled=true;begin.textContent='Starting…';$('operator-error').textContent='';
    try{
      await command({op:'operator_unlock',project,token:review.token,approved:true});
      dialog.close();routingDirty=false;await poll(true);
      if(!sameScope(project,pending.cid)||sending)return;
      if(interruptedGoal()&&!pending.text.trim()){await continueGoal(interruptedGoal());return}
      if(pending.text.trim()&&pending.text===$('message').value)$('composer').requestSubmit();
    }catch(error){operatorError(error);review=null;begin.textContent='Approve and start';if(alive())begin.disabled=true;await prepare().catch(operatorError)}
  }
  for(const field of [full,share,web,write,auto,pages,app,remember,recall])field.onchange=()=>safe(prepare);
  await prepare();
}
const interruptedGoal=()=>projectData?.conversation?.runs?.find(r=>r.goal&&r.id===rid&&operations?.continuable);
const continueGoal=run=>safe(async()=>{
  const project=pid;
  if(!operations?.access.routes){
    if(!operations?.operator?.remembered){await openStart();return}
    try{await command({op:'operator_restore',project})}catch{if(pid===project)await openStart();return}
  }
  await command({op:'control',run:run.id,action:'continue'});await poll(true);
});
$('operator-button').onclick=openOperator;
$('operator-lock').onclick=()=>safe(async()=>{await command({op:'operator_lock',project:pid});await poll(true);message('Agents are off. Work in progress was told to stop.')});
$('composer').onsubmit=e=>{e.preventDefault();safe(async()=>{
  const text=$('message').value.trim();if(!text||!pid||sending)return;
  sending=true;const project=pid,selected=attachments.slice(),artifactRun=rid,original=cid,brief=original?undefined:briefOn();renderChat();try{
    if(!await agentsReady(project,original))return;
    $('compose-more').open=false;
    const mode=$('goal-mode').value,active=currentGoal(),discuss=!active&&(roomMode()||mode==='discuss');
    const simple=mode==='chat'||(mode==='auto'&&!selected.length&&/^(hi|hello|thanks|what is|what are|who is|how do i|why is)\b/i.test(text)&&text.length<180);
    const op=active?'steer':discuss?'room':simple?'chat':'goal';
    if(active&&selected.length)throw Error('Send text guidance without attachments.');
    if(!['goal','room'].includes(op)&&text.length>2000)throw Error('Keep '+(op==='steer'?'guidance':'questions')+' under 2,000 characters.');
    const reply=replyTo?.scope===project+'/'+original?replyTo.id:null;
    const conversation=await ensureConversation(project,original);
    const result=await command({op,mode,run:active?.id,project,conversation,message:text,reply_to:op==='room'&&reply||undefined,start:op==='room'&&!roomMode()||undefined,brief,attachments:selected,artifact_run:artifactRun||undefined});
    if(sameScope(project,conversation)){$('message').value='';attachments=[];replyTo=null;pickedMessage=null;pickedMode='';pickedBrief=null;if(mode==='discuss')$('goal-mode').value='auto';setRun(result.run)}
  }finally{sending=false;await poll(true);renderChat()}
})};
$('message').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();if(!$('send').disabled)$('composer').requestSubmit();}};
$('message').oninput=updateSend;

const ATTACHED=25*1048576;
let editingProject=null;
function openProject(existing=null){
  editingProject=existing;$('project-form').reset();$('project-id').dataset.manual='';$('project-error').textContent='';
  for(const id of ['project-id','project-name','project-domain'])$(id).readOnly=!!existing;
  $('project-dialog-title').textContent=existing?'Edit project':'New project';
  $('project-dialog-hint').textContent=existing?'Changes apply to new goals. You approve agent access again afterwards. Earlier chats are kept.':'Give it a name. Everything else is optional, and you describe each goal in the chat.';
  $('project-submit').textContent=existing?'Save':'Create project';
  if(existing){$('project-name').value=existing.project.name;$('project-id').value=existing.project.id;$('project-domain').value=existing.project.domain;$('project-objective').value=existing.objectives.problem_definition;$('project-outcome').value=existing.objectives.desired_outcome;$('project-criteria').value=existing.objectives.acceptance_criteria.join('\n');$('project-constraints').value=existing.constraints.join('\n');$('project-autonomy').value=existing.execution.autonomy}
  for(const id of ['project-domain','project-outcome','project-criteria'])$(id).required=!!existing;
  if(!existing)$('project-domain').value='general';
  $('project-more').open=!!existing;
  $('project-dialog').showModal();
}
$('new-project').onclick=()=>openProject();
const draftBrief=button('Fill in the rest from this',()=>{
  const goal=$('project-objective').value.trim();
  if(!goal){$('project-objective').focus();return}
  if(!$('project-name').value&&!editingProject){
    $('project-name').value=goal.split(/\s+/).slice(0,6).join(' ').slice(0,70);
    $('project-name').oninput();
  }
  if(!$('project-domain').value&&!editingProject)$('project-domain').value='general';
  if(!$('project-outcome').value)$('project-outcome').value=goal;
  if(!$('project-criteria').value)$('project-criteria').value=goal.split(/\n+/).filter(Boolean).map(x=>x.trim()).join('\n')+'\nState the evidence, limitations and unresolved questions.';
  $('project-criteria').focus();
},'quiet');
draftBrief.type='button';$('project-objective').parentElement.after(draftBrief);
$('project-name').oninput=()=>{if(!$('project-id').dataset.manual)$('project-id').value=$('project-name').value.toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-+|-+$/g,'').slice(0,80)};
$('project-id').oninput=()=>{$('project-id').dataset.manual='yes'};
$('project-form').onsubmit=async e=>{
  e.preventDefault();if(busy)return;busy=true;const submit=e.target.querySelector('[type=submit]');submit.disabled=true;$('project-error').textContent='';
  try{const lines=id=>$(id).value.split('\n').map(x=>x.trim()).filter(Boolean);
    const objective=$('project-objective').value.trim()||'Help with '+$('project-name').value.trim()+'.';
    const manifest={schema_version:2,project:{id:$('project-id').value||'project-'+Date.now().toString(36),name:$('project-name').value,domain:$('project-domain').value},objectives:{problem_definition:objective,desired_outcome:$('project-outcome').value.trim()||objective,acceptance_criteria:lines('project-criteria').length?lines('project-criteria'):['Address the requested goal and explain evidence and limitations.']},constraints:lines('project-constraints'),execution:{autonomy:$('project-autonomy').value}};
    if(editingProject){const project=editingProject.project.id;await command({op:'revise_project',project,confirm:project,expected:editingProject,objectives:manifest.objectives,constraints:manifest.constraints,autonomy:manifest.execution.autonomy});$('project-dialog').close();await poll(true);message('Project brief saved. Any changed manifest requires a fresh operator release.');return}
    await api('/validate',manifest);const response=await command({op:'create',manifest,confirm:manifest.project.id});$('project-dialog').close();projects=(await api('/status')).projects;await changeProject(response.created);chooseView('chat');message('Project created.');
  }catch(error){$('project-error').textContent=error.message}finally{busy=false;submit.disabled=false}
};
document.querySelectorAll('[data-close]').forEach(el=>el.onclick=()=>$(el.dataset.close).close());

function renderAttachments(){clear($('attachments'),...attachments.map(path=>button(path+' ×',()=>{attachments=attachments.filter(x=>x!==path);renderAttachments()},'quiet')))}
function attachPath(path){if(attachments.includes(path))return;if(attachments.length>=3){message('Attach up to three files at a time.',true);return}attachments.push(path);renderAttachments()}
$('attach-file').onclick=()=>{$('compose-more').open=false;$('attachment-path').value='';$('attachment-error').textContent='';clear($('attachment-choices'),...(projectData?.files||[]).filter(f=>f.attachable!==false&&f.bytes<=ATTACHED).map(f=>button(f.path,()=>{attachPath(f.path);$('attachment-dialog').close()})));if(!$('attachment-choices').children.length)$('attachment-choices').append(empty('No files here yet.'));$('attachment-dialog').showModal()};
$('attachment-open').onsubmit=async e=>{e.preventDefault();const project=pid;try{const file=await command({op:'file_lookup',project,path:$('attachment-path').value.trim()});if(!file.attachable)throw Error('Agents cannot read this kind of file yet.');if(file.bytes>ATTACHED)throw Error('Use files of up to 25 MB.');if(pid===project){attachPath(file.path);$('attachment-dialog').close()}}catch(error){$('attachment-error').textContent=error.message}};

// Files from this computer are copied into the project, so agents and later chats can find them again.
async function addFiles(files){
  const project=pid;if(!project||!files.length)return;
  for(const file of files){
    if(attachments.length>=3)throw Error('Attach up to three files at a time.');
    if(file.size>ATTACHED)throw Error(file.name+' is larger than 25 MB.');
    message('Adding '+file.name+'…');
    const response=await fetch(qs('/attach',{project_id:project,name:file.name}),{method:'POST',headers:{Authorization:'Bearer '+token,'Content-Type':'application/octet-stream'},body:file});
    if(!response.ok){let detail;try{detail=(await response.json()).detail}catch{}throw Error(file.name+': '+(typeof detail==='string'?detail:'this file could not be added.'))}
    const added=await response.json();if(pid!==project)return;attachPath(added.path);
  }
  message('');
}
const canAttach=()=>!$('attach-file').disabled;
$('attachment-computer').onclick=()=>$('attachment-files').click();
$('attachment-files').onchange=async e=>{const files=[...e.target.files];e.target.value='';$('attachment-error').textContent='';try{await addFiles(files);$('attachment-dialog').close()}catch(error){message('');$('attachment-error').textContent=error.message}};
const chatPage=document.querySelector('[data-page="chat"]');
chatPage.ondragover=e=>{if([...e.dataTransfer.types].includes('Files')){e.preventDefault();chatPage.classList.toggle('dropping',canAttach())}};
chatPage.ondragleave=e=>{if(!chatPage.contains(e.relatedTarget))chatPage.classList.remove('dropping')};
chatPage.ondrop=e=>{if(!e.dataTransfer.files.length)return;e.preventDefault();chatPage.classList.remove('dropping');if(canAttach())safe(()=>addFiles([...e.dataTransfer.files]))};
$('message').onpaste=e=>{
  // Text copied from Word also carries a picture of itself. Then the text is what was meant.
  const files=[...e.clipboardData.files];if(!files.length||e.clipboardData.types.includes('text/plain')||!canAttach())return;
  e.preventDefault();const stamp=new Date().toISOString().slice(0,19).replace(/[:T]/g,'-');
  safe(()=>addFiles(files.map(f=>f.type.startsWith('image/')&&/^image\.\w+$/.test(f.name)?new File([f],'pasted '+stamp+f.name.slice(5),{type:f.type}):f)));
};

function taskNodes(){
  const events=operations?.events||[],tasks=new Map();
  const get=(id)=>{if(!tasks.has(id))tasks.set(id,{id,role:'task',objective:'',needs:[],status:'planned',events:[]});return tasks.get(id)};
  for(const event of events){const d=event.data;
    if(event.event==='operator'&&typeof d==='string'){const entry=get('coordinator');entry.role='coordinator';entry.objective=d;entry.events.push(event);continue}
    if(event.event==='plan'&&Array.isArray(d)){for(const item of d){const entry=get(item.id);Object.assign(entry,{role:item.role,objective:item.objective,needs:item.needs||[],status:'planned',provider:null,model:null,plannedBy:tasks.has('planning')?'planning':null});entry.events.push(event)}continue}
    if(event.event==='reused'){for(const [id,kept] of Object.entries(d)){const entry=get(id);Object.assign(entry,{status:'completed',provider:kept.provider,model:kept.model,reused:true});entry.events.push(event)}continue}
    if(event.event==='dependency_block'&&d?.blocked){for(const id of Object.keys(d.blocked)){const entry=get(id);entry.status='blocked';entry.events.push(event)}continue}
    if(!d||typeof d!=='object'||Array.isArray(d))continue;const id=d.task||d.request?.task;if(!id||typeof id!=='string')continue;
    const entry=get(id);entry.events.push(event);
    if(event.event==='context')entry.capabilities=[d.skill&&human(d.skill)+' v1.'+d.variant,...(d.tools||[]).map(human)].filter(Boolean).join(' · ');
    if(event.event==='assignment'){entry.role=d.role;entry.needs=d.needs||entry.needs;entry.status='assigned'}
    if(d.requested_deliverable)entry.objective=d.requested_deliverable;
    if(d.assigned_role)entry.role=d.assigned_role;
    if(event.event==='routing'){entry.provider=d.provider;entry.model=d.model;entry.status='selected'}
    if(event.event==='route_decision'){entry.route=d;entry.provider=d.provider;entry.model=d.model}
    if(event.event==='dispatch'){entry.provider=d.provider;entry.model=d.model;entry.status='running';entry.start=event.at}
    if(event.event==='transport'){entry.provider=d.provider;entry.model=d.confirmed||d.requested;entry.confirmed=!!d.confirmed;entry.status=d.transport==='returned'?'validating':d.transport;entry.seconds=d.seconds;entry.end=event.at}
    if(event.event==='result'){entry.provider=d.request?.provider;entry.model=d.actual_model||d.request?.model;entry.confirmed=!!d.actual_model;entry.role=d.assignment?.role||entry.role;entry.objective=d.assignment?.objective||entry.objective;entry.status=d.validated?'completed':d.status;entry.summary=d.summary;entry.result=d;entry.end=event.at;entry.needs=[...new Set([...entry.needs,...Object.keys(d.links||{})])]}
    if(event.event==='validation'&&d.review_coverage?.linked){entry.needs=[...new Set([...entry.needs,...d.review_coverage.linked])]}
    if(event.event==='validation'&&d.attempt>1)entry.attempts=Math.max(entry.attempts||1,d.attempt);
    if(event.event==='failure'){entry.status='failed';entry.end=event.at}
    if(event.event==='dependency_block'){entry.status='blocked'}
    if(event.event==='quota_wait'){entry.status=d.requires_owner!==undefined?'quota waiting':'blocked'}
    if(event.event==='quota_resumed'){entry.status='selected'}
    // These two judge text beside another step. Their call is all they do.
    if(id==='decision'||id==='change-reader'){entry.role=id==='decision'?'orchestrator':'reader';if(event.event==='transport'&&d.transport==='returned')entry.status='completed'}
    if(id.startsWith('room-')){entry.role='participant';if(event.event==='transport'&&d.transport==='returned')entry.status='completed'}
    if(id==='planning')entry.role='planner';if(id==='verification')entry.role='reviewer';if(id==='coordinator')entry.role='coordinator';
  }
  for(const item of Array.isArray(operations?.stage?.tasks)?operations.stage.tasks:[]){
    if(!tasks.has(item.id)){const entry=get(item.id);Object.assign(entry,{role:item.role,objective:item.objective,needs:item.needs||[],status:'planned'});}
  }
  if(operations?.status==='paused'||operations?.status==='cancelled'||operations?.status==='blocked'){for(const entry of tasks.values())if(['assigned','running','selected','validating','quota waiting'].includes(entry.status))entry.status=operations.status;}
  for(const entry of tasks.values()){if(entry.status==='planned'&&entry.needs.some(id=>tasks.get(id)?.status!=='completed'))entry.status='dependency waiting'}
  return [...tasks.values()];
}
const mapTitles={running:'Working',created:'Starting',paused:'Paused',waiting:'Waiting for you',answered:'Finished',accepted:'Finished',unverified:'Not confirmed',cancelled:'Stopped',blocked:'Could not finish',failed:'Could not finish',rejected:'Rejected'};
function renderInspector(){
  layoutMap();
  const stage=$('inspector-content'),run=mapRun();
  if(!run||!stage.clientWidth)return;
  const group=currentTeam(run);
  const done=group.members.filter(m=>m.phase==='done').length;
  $('map-title').textContent=operations?.continuable?'Paused':group.members.some(m=>m.asked)?'Waiting for you':mapTitles[operations?.status]||'Workflow';
  $('map-note').textContent=[done+' of '+group.members.length+' agents done',goalTokens(),group.rounds>1?'attempt '+group.rounds:''].filter(Boolean).join(', ');
  if(!group.members.some(m=>m.id===mapAgent))mapAgent='';
  WorkspaceVisuals.drawMap(stage,group,{selected:mapAgent,onSelect:chooseAgent,
    onAnswer:()=>{if(innerWidth<=950)toggleMap(false);[...$('chat-content').querySelectorAll('.message.coordinator')].at(-1)?.scrollIntoView({block:'start',behavior:'smooth'})}});
  showAgent(group);
}
function chooseAgent(id){mapAgent=mapAgent===id?'':id;renderInspector();
  // The details dock at the bottom of the panel. Keep the chosen agent visible above them.
  const panel=$('inspector'),el=mapAgent&&panel.querySelector('.chosen');if(!el)return;
  const at=el.getBoundingClientRect(),edge=$('agent-detail').getBoundingClientRect().top,top=panel.getBoundingClientRect().top;
  if(at.bottom>edge-10||at.top<top)panel.scrollBy({top:at.top<top?at.top-top-20:at.bottom-edge+20,behavior:'smooth'});
}
function showAgent(group){
  const host=$('agent-detail'),member=group.members.find(m=>m.id===mapAgent);
  if(!member){clear(host);host.dataset.state='';return}
  const state=JSON.stringify([rid,mapAgent,member.phase,WorkspaceVisuals.doing(member),member.task.events.filter(e=>e.event!=='progress').length,group.members.map(m=>m.phase),member.inputs]);
  if(host.dataset.state===state)return;
  const same=host.dataset.agent===mapAgent,opened=same?[...host.querySelectorAll('details[open]>summary')].map(el=>el.textContent):[];
  clear(host,WorkspaceVisuals.agentCard(mapAgent,group,{onSelect:chooseAgent,onClose:()=>{mapAgent='';renderInspector()},
    onMore:task=>{chooseView('activity');inspect(task.id,task)}}));
  for(const el of host.querySelectorAll('details'))if(opened.includes(el.querySelector('summary').textContent))el.open=true;
  host.dataset.state=state;host.dataset.agent=mapAgent;
}

function closeActivityDetail(){inspectedTask='';detailFingerprint='';$('event-detail').hidden=true;document.querySelectorAll('.map-wide .chosen').forEach(el=>el.classList.remove('chosen'))}
function detailFrame(content,{focus=true}={}){
  const detail=$('event-detail');const priorScroll=detail.scrollTop;
  const close=button('×',closeActivityDetail,'detail-close quiet');close.setAttribute('aria-label','Close activity details');
  clear(detail,add(node('div','detail-toolbar'),node('span','muted small','Details'),close),content);
  detail.hidden=false;detail.scrollTop=focus?0:priorScroll;if(focus)close.focus({preventScroll:true});
}
function inspect(title,data,focus=true){
  const tasks=namedTasks();let content;if(data?.id&&Array.isArray(data.events))data=tasks.find(t=>t.id===data.id)||data;
  if(data?.id && Array.isArray(data.events)){
    inspectedTask=data.id;detailFingerprint=JSON.stringify([data.status,data.events.at(-1)?.seq,data.events.length]);content=WorkspaceVisuals.taskDetail(data,tasks,inspect);
  }else{
    inspectedTask='';
    if(data?.event)content=WorkspaceVisuals.eventDetail(data,tasks,inspect);
    else if(Array.isArray(data))content=add(node('div','readable-detail'),heading(title),WorkspaceVisuals.activityFeed(data,tasks,inspect,{maximum:100}));
    else content=add(node('div','readable-detail'),heading(title),WorkspaceVisuals.rawDetails(data));
  }
  detailFrame(content,{focus});
}
document.addEventListener('keydown',event=>{if(event.key==='Escape'&&!$('event-detail').hidden&&!document.querySelector('dialog[open]'))closeActivityDetail()});
async function openReport(run){
  await safe(async()=>{
    if(run!==rid)setRun(run);chooseView('activity');const report=await command({op:'report',run});if(rid!==run)return;
    const card=add(node('div','readable-detail'),heading('Full report',human(report.status)));
    card.append(node('h3','','What it had to meet'));
    for(const [criterion,status] of Object.entries(report.criteria||{}))card.append(add(node('div','file-row'),node('span','',criterion),pill(human(status),status==='passed'?'success':'warning')));
    if(report.remaining_risks?.length)card.append(node('p','muted','Remaining risks: '+report.remaining_risks.join(' · ')));
    const outputs=(report.history?.result||[]).filter(r=>r.validated&&!['planning','verification','coordinator'].includes(r.request?.task));
    for(const output of outputs){card.append(add(node('article','detail-section'),heading(human(output.request.task),`${names[output.request.provider]||output.request.provider} · ${output.actual_model||output.request.model||'Model unknown'}`),WorkspaceVisuals.resultContent(output)))}
    if(report.artifacts?.length)card.append(button('Open the files',()=>chooseView('files'),'primary'));
    card.append(WorkspaceVisuals.rawDetails(report,'Full structured report'),node('p','small muted',report.limitations));inspectedTask='';detailFrame(card);
  });
}
const changeNotes=new Map();
function approvalControls(holder=$('approval-area')){
  const stage=operations?.stage;clear(holder);
  const quota=operations?.quota_waits||[];
  if(quota.length){
    const local={memory:['Waiting for free memory','This laptop is low on memory. Close other programs and agents continue on their own.'],
      capacity:['Waiting for a free slot','Another agent call is still running. Work continues on its own.'],
      provider:['Waiting to try again','A model did not respond. Agents try again on their own.']};
    const reason=quota.every(item=>local[item.reason])&&quota[0].reason;
    const card=add(node('div','card approval'),heading(...(reason?local[reason]:['Waiting for subscription allowance','Agents will resume when included allowance is verified. No paid fallback is used.'])));
    if(reason==='memory')card.append(node('p','small muted',(quota[0].free_mib/1024).toFixed(1)+' GB free · '+(quota[0].needed_mib/1024).toFixed(1)+' GB needed'));
    if(!reason)for(const item of quota.filter(item=>!local[item.reason]))card.append(add(node('div','file-row'),add(node('div'),node('strong','',human(item.task)),node('p','muted small',`${names[item.provider]||item.provider} · ${item.requires_owner?'Current owner usage reading required':item.retry_at?'Cooldown until '+formatTime(item.retry_at):'Checking native allowance periodically'}`)),pill('Waiting','warning')));
    holder.append(card);
  }
  const action=(a,priority)=>safe(async()=>{await command({op:'control',run:rid,action:a,priority,ticket:stage?.ticket});await poll(true);if(view==='activity')$('main').scrollTop=0});
  if(operations?.status==='waiting'&&stage){
    const card=add(node('div','card approval'),add(node('div','card-head'),heading(...(stages[stage.stage]||[human(stage.stage),''])),pill('Waiting','warning')));
    if(stage.tasks)card.append(...stage.tasks.map(t=>add(node('div','file-row'),add(node('span'),node('strong','',t.id),node('p','muted small',t.objective)),pill(human(t.role)))));
    else {
      add(card,WorkspaceVisuals.textList('Criteria',Array.isArray(stage.criteria)?stage.criteria:[]),WorkspaceVisuals.textList('Finished steps',Array.isArray(stage.completed)?stage.completed:[]),WorkspaceVisuals.textList('Next steps',Array.isArray(stage.ready)?stage.ready:[]));
      if(stage.findings&&typeof stage.findings==='object')for(const [criterion,status] of Object.entries(stage.findings))card.append(add(node('div','approval-finding'),node('span','',criterion),pill(human(status),status==='passed'?'success':'warning')));
      if(stage.reason)card.append(node('p','',stage.reason));
      card.append(WorkspaceVisuals.rawDetails(Object.fromEntries(Object.entries(stage).filter(([key])=>key!=='ticket'))));
    }
    if(stage.stage==='step')card.append(node('p','muted','This step can only be released from the command line. See OPERATIONS.md.'));
    else {const approve=button('Approve',()=>action('approve'),'primary'),reject=button('Reject',()=>action('reject'),'danger');approve.disabled=reject.disabled=!operations.access.routes||!stage.ticket;card.append(add(node('div','toolbar'),approve,reject))}
    if(stage.stage==='accept'&&operations.access.routes&&operations.operator?.profile?.continuous_workflow)
      card.append(button('Question the result and plan again',()=>action('challenge'),'quiet'));
    if(stage.stage==='plan'&&operations.access.routes&&operations.operator?.profile?.continuous_workflow){
      const focus=node('select');
      selectOptions(focus,stage.tasks.map(t=>[t.id,human(t.id)]),stage.tasks[0].id);
      card.append(add(node('details','technical-details'),node('summary','','Adjust this plan'),
        node('p','small muted','Steps it needs come first too. Asking for another plan uses one more model call.'),
        add(node('div','toolbar'),operatorLabel('Do this first',focus),button('Approve in this order',()=>action('prioritize',focus.value)),button('Ask for another plan',()=>action('challenge'),'quiet'))));
    }
    holder.append(card);
  }
  for(const [key,detail] of Object.entries(operations?.decisions||{})){if(detail.project!==pid&&detail.run!==rid)continue;
    const decide=value=>safe(async()=>{await command({op:'decision',token:key,approve:value});await poll(true)});
    const subscription=detail.kind==='subscription_call';
    if(detail.kind==='form_submission'){
      holder.append(add(node('div','card approval'),heading('Review form submission',human(detail.task)),
        node('p','small','Send these values to '+detail.url),
        ...detail.fields.map(([name,value])=>node('p','small',name+' = '+value)),
        node('p','small muted','This sends one public GET request without cookies or sign-in. Rejecting it lets the run continue without the form.'),
        add(node('div','toolbar'),button('Send once',()=>decide(true),'primary'),button('Do not send',()=>decide(false),'danger'))));
      continue;
    }
    if(detail.kind==='package_download'){
      holder.append(add(node('div','card approval'),heading('Review package downloads',human(detail.task)),
        verificationPlan(detail),node('p','small muted','Allow this batch to send package names and versions to PyPI and npm, including required Python dependencies. Only approve public package names. Project code stays offline.'),
        add(node('div','toolbar'),button('Approve downloads',()=>decide(true),'primary'),button('Reject downloads',()=>decide(false),'danger'))));
      continue;
    }
    if(detail.kind==='apply_changes'){
      const card=add(node('div','card approval'),heading('Review staged changes',human(detail.task)),
        node('p','small',detail.command+' passed · '+(detail.checks.tests==null?'exit 0':detail.checks.tests+(detail.checks.tests===1?' test run':' tests run'))+' · '+Object.keys(detail.diffs).length+' files'),
        ...(detail.escalations||[]).map(change=>node('p','small','Repair escalation · '+change)),
        ...(detail.repairs?.length?[add(node('details'),node('summary','','Automatic repairs · '+detail.repairs.length),node('pre','change-diff',detail.repairs.join('\n')))]:[]),
        add(node('details'),node('summary','','Sandbox output'),node('pre','change-diff',detail.checks.output||'No output')),
        add(node('details'),node('summary','','Installed packages'),node('pre','change-diff',detail.checks.dependencies?.join('\n')||'None')),
        node('p','muted small','Approval writes these files immediately. Later workflow rejection will not undo the edits.'));
      for(const [path,diff] of Object.entries(detail.diffs)){
        const removed=detail.deleted?.includes(path);
        card.append(node('strong','',(removed?'Delete ':'')+path),node('pre','change-diff',diff||'New empty file'));
        if(!removed&&path in detail.contents)card.append(add(node('details'),node('summary','','Full replacement · '+path),node('pre','change-diff',detail.contents[path])));
      }
      card.append(add(node('div','toolbar'),button('Approve and apply',()=>decide(true),'primary'),button('Reject changes',()=>decide(false),'danger')));
      if(currentGoal()){
        const kept=changeNotes.get(key)||'',note=node('textarea');note.rows=2;note.maxLength=2000;note.value=kept;note.placeholder='What should be different?';
        note.oninput=()=>changeNotes.set(key,note.value);note.dataset.note=key;
        const ask=button('Ask for changes',()=>{const text=note.value.trim();if(!text){note.focus();return}
          safe(async()=>{await command({op:'decision',token:key,approve:false,note:text});changeNotes.delete(key);await poll(true)})});
        card.append(operatorLabel('Or tell the agents what to change',note),ask,node('p','small muted','Reject changes stops the goal. Ask for changes keeps it going.'));
      }
      holder.append(card);continue;
    }
    holder.append(add(node('div','card approval'),heading(subscription?'Approve this subscription call':'Action requires your approval',human(detail.kind)),WorkspaceVisuals.actionFacts(detail),subscription?node('p','',detail.terms):null,WorkspaceVisuals.rawDetails(detail,'Review full action details'),add(node('div','toolbar'),button(subscription?'Verified · approve once':'Approve',()=>decide(true),'primary'),button('Reject',()=>decide(false),'danger'))));
  }
}
function renderActivity(){
  if(!operations){clear($('activity-view'),empty('Loading activity…'));return}
  selectOptions($('activity-run'),runOptions(),rid);$('activity-run').disabled=!pid;
  const bar=$('execution-controls');clear(bar);if(rid){
    if(operations?.quota_waits?.length)bar.append(pill('Waiting for allowance','warning'));
    for(const [label,action,allowed] of [['Pause','pause',operations?.attached&&operations.status==='running'],['Resume','resume',operations?.attached&&operations.status==='paused'],['Stop','cancel',!terminal.has(operations?.status)&&!!operations?.status]]){const el=button(label,()=>safe(async()=>{await command({op:'control',run:rid,action});await poll(true)}),action==='cancel'?'danger':'');if(allowed)bar.append(el)}
    if(operations?.recoverable&&operations.access.routes)bar.append(button('Continue from the last saved step',()=>safe(async()=>{
      await command({op:'control',action:'recover',run:rid});await poll(true);
    })));
    bar.append(button('Full report',()=>openReport(rid)));}
  approvalControls();const host=$('activity-view'),tasks=namedTasks();
  selectOptions($('activity-agent'),[['','All agents'],...tasks.map(t=>[t.id,WorkspaceVisuals.taskTitle(t)+(t.name&&!['planning','verification'].includes(t.id)?': '+WorkspaceVisuals.topic(t):'')])],activityAgent);
  $('activity-agent').disabled=!tasks.length;$('activity-agent').parentElement.hidden=tab==='graph';
  if(!tasks.some(t=>t.id===activityAgent)){activityAgent='';$('activity-agent').value=''}
  if(!rid){clear($('activity-summary'));clear(host,add(node('div','activity-empty'),node('h2','','Nothing to show yet'),node('p','muted','Send a goal in the chat. Here you can then follow every step the agents take.'),button('Go to the chat',()=>chooseView('chat'),'primary')));return}
  renderRunSummary(tasks);
  if(tab==='graph')renderGraph(host,tasks);if(tab==='handoffs')renderHandoffs(host,tasks);if(tab==='timeline')renderTimeline(host,tasks);
  if(inspectedTask&&!$('event-detail').hidden){
    const task=tasks.find(t=>t.id===inspectedTask),detail=$('event-detail'),closeFocused=document.activeElement?.classList.contains('detail-close');
    if(task&&JSON.stringify([task.status,task.events.at(-1)?.seq,task.events.length])!==detailFingerprint&&!detail.querySelector('details[open]')&&(closeFocused||!detail.contains(document.activeElement))){inspect(task.id,task,false);if(closeFocused)detail.querySelector('.detail-close').focus({preventScroll:true})}
  }
}
function renderRunSummary(tasks){
  // Count the same agents as the map, including a reviewer who has not started.
  const known=new Set(tasks.map(t=>t.id));
  tasks=[...tasks,...currentTeam(mapRun()||{id:rid}).members.filter(m=>!known.has(m.id)).map(m=>({...m.task,status:'waiting'}))].filter(t=>t.id!=='coordinator');
  const completed=tasks.filter(t=>t.status==='completed').length,active=tasks.filter(t=>WorkspaceVisuals.liveStatuses.has(t.status)).length;
  const waiting=tasks.filter(t=>['planned','selected','assigned','dependency waiting','waiting','paused'].includes(t.status)).length;
  const errors=tasks.filter(t=>['failed','blocked','cancelled'].includes(t.status)).length;
  const label=operations?.status==='waiting'?'Waiting for you':operations?.status==='running'?'Agents are working':mapTitles[operations?.status]||WorkspaceVisuals.statusName(operations?.status);
  const segments=node('div','run-segments');
  for(const [value,cls] of [[completed,'done'],[active,'active'],[waiting,'waiting'],[errors,'issue']]){
    if(!value)continue;const segment=node('span',cls);segment.style.flex=String(value);segments.append(segment);
  }
  if(!tasks.length)segments.append(node('span','waiting'));
  const card=add(node('div','run-summary'),add(node('div','run-lead'),
    add(node('div','grow'),node('h2','',label),node('p','muted small',tasks.length?[`${completed} of ${tasks.length} steps done`,goalTokens()].filter(Boolean).join(', '):'Nothing has started yet'))),segments);
  const stats=node('div','run-stats');
  for(const [number,title,caption,cls] of [[active,'Working','','active'],[completed,'Done','','done'],[waiting,'Waiting','For an earlier step','waiting'],[errors,'Problems','Failed or blocked','issue']]){
    stats.append(add(node('div','run-stat '+cls),node('span','stat-value',String(number)),node('strong','',title),node('small','muted',caption)));
  }
  const mission=add(node('div','card mission'),heading('How the work is organised'));
  const events=operations?.events||[],last=events.at(-1),config=operations.run_strategy;
  const activeTime=projectData?.duration,remaining=active+waiting;
  const decisions=events.filter(e=>e.event==='route_decision');
  const pauses=operations.quota_waits?.length||operations.status==='waiting'||operations.status==='paused';
  mission.append(node('p','small muted',[config?human(config.mode):'Standard workflow',config?.template?'Reused plan':'',events.filter(e=>e.event==='plan').length+' plans',operations.usage.length+' calls'].filter(Boolean).join(' · ')));
  if(!operations.attached&&operations.uncertain)mission.append(node('p','','It is unclear whether the last action finished. Open the control room in Settings to check it.'));
  else if(!operations.attached&&['running','paused'].includes(operations.status))mission.append(node('p','','Work was interrupted. It can only continue from a saved step.'));
  else if(operations.status==='waiting')mission.append(node('p','','Agents wait for your answer above.'));
  else if(!pauses&&operations.attached&&last&&Date.now()/1000-last.at>90)mission.append(node('p','','No sign of life for 90 seconds. A model may still be thinking.'));
  if(activeTime&&remaining&&!pauses&&operations.attached)mission.append(node('p','small muted','About '+WorkspaceVisuals.span(activeTime[0]*remaining)+' to '+WorkspaceVisuals.span(activeTime[1]*remaining)+' of work left, judging by earlier goals.'));
  if(decisions.length){
    const d=decisions.at(-1).data;
    mission.append(node('p','small','Latest step: '+human(d.task)+' · '+d.model+' · '+effortLabel(d.model,d.effort?[d.effort]:[])+' · '+d.reason));
  }
  const wave=events.filter(e=>e.event==='concurrency').at(-1)?.data;
  for(const entry of events.filter(e=>['checks_failed','checks_passed','changes_applied','changes_rejected'].includes(e.event)).slice(-6)){
    const d=entry.data;
    mission.append(add(node('details'),node('summary','small',human(entry.event)+' · '+d.command+' · '+(d.checks.error||(d.checks.tests==null?'exit 0':d.checks.tests+' tests'))+' · '+Object.keys(d.hashes).join(', ')),node('pre','change-diff',d.checks.output||'No output')));
  }
  if(wave)mission.append(node('p','small muted',wave.ready+' steps were ready, and up to '+wave.limit+' could run at once.'));
  const risk=events.filter(e=>e.event==='review_risk').at(-1)?.data;
  const reroute=events.filter(e=>['quota_switch','escalation'].includes(e.event)).at(-1);
  if(reroute)mission.append(node('p','small',human(reroute.event)+' · '+human(reroute.data.task)+' → '+reroute.data.model));
  if(risk)mission.append(node('p','small muted','Reviewed with a '+tierNames[risk.depth]+' model. Replies that needed a correction: '+risk.repairs+'.'));
  mission.append(forecastRows());
  const wasOpen=$('activity-summary').querySelector('.run-facts')?.open;
  const facts=add(node('details','run-facts'),node('summary','','More numbers'),stats,mission);facts.open=!!wasOpen;
  clear($('activity-summary'),card,facts);
}
document.querySelectorAll('[data-tab]').forEach(el=>el.onclick=()=>{tab=el.dataset.tab;document.querySelectorAll('[data-tab]').forEach(x=>{x.classList.toggle('selected',x===el);x.setAttribute('aria-selected',String(x===el))});closeActivityDetail();renderActivity()});
$('activity-agent').onchange=()=>{activityAgent=$('activity-agent').value;renderActivity()};
function renderGraph(host,tasks){
  const group=currentTeam(mapRun()||{id:rid});
  let stage=host.querySelector(':scope>.map-wide');
  if(!stage){stage=node('div','map-wide map-stage');clear(host,stage)}
  WorkspaceVisuals.drawMap(stage,group,{wide:innerWidth>950,selected:$('event-detail').hidden?'':inspectedTask,
    onSelect:id=>{const task=taskNodes().find(t=>t.id===id);if(task){inspect(id,task);renderGraph(host,taskNodes())}},onAnswer:()=>chooseView('chat')});
}
function renderHandoffs(host,tasks){
  // Only what was really passed on. Preparation steps stay in the timeline.
  const events=(operations?.events||[]).filter(e=>['retrieval','result','assignment'].includes(e.event)&&!(e.event==='retrieval'&&!e.data?.records));
  const list=node('div','handoff-list'),lead=tasks.find(t=>t.id==='planning');
  for(const e of events){
    const d=e.data||{},id=d.task||d.request?.task,task=tasks.find(t=>t.id===id);
    if(activityAgent&&id!==activityAgent)continue;
    const agent=[WorkspaceVisuals.face(task,task?.role||'task'),WorkspaceVisuals.taskTitle(task||{id:id||'Agent',role:'task'})];
    const other=e.event==='retrieval'?[WorkspaceVisuals.avatar('memory','small'),'Memory']:[WorkspaceVisuals.face(lead,'orchestrator'),'Orchestrator'];
    const [from,to]=e.event==='result'&&id==='planning'?[agent,[node('span'),'the team']]:e.event==='result'?[agent,other]:[other,agent];
    if(e.event==='assignment'&&id==='planning')continue;
    const info=WorkspaceVisuals.describeEvent(e,tasks);
    const card=button('',()=>inspect(info.title,e),'handoff-card');
    add(card,from[0],add(node('div','grow'),add(node('div','handoff-route'),node('strong','',from[1]),node('span','muted','to '+to[1]),node('time','muted small',shortTime(e.at))),
      node('p','handoff-copy',WorkspaceVisuals.shorten(info.body.replace(/[*#`|]+/g,'').replace(/\s+/g,' '),260))));
    list.append(card);
  }
  if(!list.children.length)list.append(empty('Nothing has been passed on yet.'));
  clear(host,list);
}
function renderTimeline(host,tasks){
  const events=operations?.events||[],selected=events.filter(e=>['dispatch','transport','failure','decision','approval_wait','quota_wait','quota_resumed','dependency_block','tool','result','control_signal'].includes(e.event)&&(!activityAgent||(e.data?.task||e.data?.request?.task)===activityAgent));
  if(!selected.length){clear(host,empty('Nothing has happened yet.'));return}
  const min=events[0].at,max=Math.max(min+1,events.at(-1).at);const card=add(node('div','card timeline'),heading('Who worked when'));
  const calls=selected.filter(e=>e.event==='transport'&&typeof e.data.seconds==='number');
  for(const e of calls){const d=e.data,task=tasks.find(t=>t.id===d.task),track=node('div','timeline-track'),bar=node('span','timeline-bar');const left=Math.max(0,(e.at-d.seconds-min)/(max-min))*100;bar.style.left=left+'%';bar.style.width=Math.max(.4,Math.min(100-left,d.seconds/(max-min)*100))+'%';track.append(bar);
    card.append(add(button('',()=>inspect('Reply',e),'timeline-call'),WorkspaceVisuals.face(task||d,task?.role||'task'),add(node('div','timeline-agent'),node('strong','',WorkspaceVisuals.taskTitle(task||{id:d.task,role:'task'})),node('small','muted',names[d.provider]||d.provider)),track,node('span','small',WorkspaceVisuals.span(d.seconds))));}
  if(!calls.length)card.append(empty('No finished work yet.'));
  const history=add(node('section','card'),heading('Everything that happened'),WorkspaceVisuals.activityFeed(selected.filter(e=>e.event!=='transport'),tasks,inspect,{maximum:150,reverse:false}));
  clear(host,card,history);
}

function renderMemoryEmpty(){clear($('memory-results'));$('remembered').dataset.state=''}
// What later goals in this project can build on. The text comes from the owner's own reviewed goals.
function renderMemory(){
  const scopes=!!operations?.access.scopes.length,items=projectData?.remembered||[],off=operations?.operator?.profile&&!operations.operator.profile.recall_answers;
  $('memory-bank').hidden=!scopes;$('recall').disabled=$('memory-explore').disabled=memorySearching||!scopes;
  $('memory-note').textContent=off?'Agents do not use this right now. Turn it on under the label at the top right.':'What agents remember from this project and reuse in new goals.';
  const host=$('remembered'),state=JSON.stringify([pid,items.map(x=>[x.run,x.at]),!!pid]);if(host.dataset.state===state)return;host.dataset.state=state;
  const row=item=>{
    const el=button('',()=>{if(item.conversation)selectConversation(item.conversation).then(()=>{if(rid!==item.run)setRun(item.run)})},'memory-row');el.disabled=!item.conversation;
    return add(el,node('span','memory-mark',item.kind==='steer'?'“':'✓'),add(node('div','grow'),node('strong','',WorkspaceVisuals.shorten(item.text,150)),node('small','muted',formatTime(item.at))));
  };
  const group=(title,kind)=>{const rows=items.filter(x=>x.kind===kind);return rows.length?add(node('section'),node('h2','',title),add(node('div','memory-list'),...rows.map(row))):null};
  clear(host,group('Answers that passed review','goal_answer'),group('Guidance you gave','steer'),
    items.length?null:add(node('div','empty'),node('strong','','Nothing remembered yet'),node('p','muted','When a goal is finished and reviewed, its answer is kept here. Guidance you give agents along the way is kept too.')));
}
async function searchMemory(query){
  if(!pid||!operations?.access.scopes.length||!query.trim()||memorySearching)return;
  const project=pid,generation=++memoryGeneration,host=$('memory-results');
  memorySearching=true;
  $('recall').disabled=true;$('memory-explore').disabled=true;
  clear(host,add(node('div','memory-empty'),node('div','search-spinner'),node('h2','','Searching…')));
  try{const rows=await command({op:'recall',project,query:query.trim()});if(pid===project&&generation===memoryGeneration)WorkspaceVisuals.memoryExplorer(host,rows)}
  catch(error){if(pid===project&&generation===memoryGeneration){clear(host,empty(error.message));message(error.message,true)}}
  finally{if(pid===project&&generation===memoryGeneration){memorySearching=false;$('recall').disabled=!operations?.access.scopes.length;$('memory-explore').disabled=!operations?.access.scopes.length}}
}
$('memory-search').onsubmit=e=>{e.preventDefault();searchMemory($('memory-query').value)};
$('memory-explore').onclick=()=>{const objective=projectData?.manifest.objectives.problem_definition;if(objective){$('memory-query').value=objective.slice(0,2048);searchMemory($('memory-query').value)}};
function renderFiles(){
  selectOptions($('file-run'),runOptions(),rid);const query=$('file-filter').value.toLowerCase();const rows=(projectData?.files||[]).filter(f=>f.path.toLowerCase().includes(query));
  $('file-path').disabled=!pid;$('file-open').querySelector('button').disabled=!pid;
  const size=bytes=>bytes<1024?bytes+' bytes':bytes<1048576?Math.round(bytes/1024)+' KB':(bytes/1048576).toFixed(1)+' MB';
  const cards=rows.map(f=>{const attach=button('Use in chat',()=>{attachPath(f.path);chooseView('chat')},'quiet');attach.disabled=f.attachable===false||f.bytes>ATTACHED;
    return add(node('div','file-row'),add(node('span'),node('strong','',f.path),node('p','small muted',size(f.bytes))),add(node('div','toolbar'),button('Open',()=>previewFile(f.path)),attach))});
  clear($('files-list'),...(cards.length?cards:[empty(!pid?'Create a project first.':query?'No file matches that.':'No files yet. Files that agents make for a goal appear here.')]));
}
$('file-filter').oninput=renderFiles;
function previewFile(path){return safe(async()=>{const project=pid,run=rid;const data=await command({op:'file_preview',project,path,run:run||undefined});if(pid!==project||rid!==run)return;const target=$('file-preview');const card=add(node('div','card'),heading(path,data.limited?'This file is too large or not a type that can be shown here.':''));
  if(data.image){const image=node('img','artifact-image');image.alt=path;image.src=`data:${data.mime};base64,${data.image}`;card.append(image)}else if(data.text!==null&&data.text!==undefined)card.append(node('pre','',data.text));clear(target,card);target.hidden=false;target.scrollIntoView({block:'nearest'})})}
$('file-open').onsubmit=e=>{e.preventDefault();previewFile($('file-path').value.trim())};

async function loadProviders(checkClaude=false){
  const project=pid,session=token;
  const result=await api(qs('/provider-intelligence',{pid:project}));
  if(pid!==project||token!==session)return;
  providers=result;renderModels();
  const claude=result.find(item=>item.provider==='claude');
  if(checkClaude&&view==='models'&&!refreshing&&claude&&
      (claude.freshness!=='fresh'||claude.health==='partial'||claude.windows.some(w=>w.freshness==='stale'))){
    await command({op:'refresh_providers',provider:'claude'});
    if(pid===project&&token===session&&view==='models')await loadProviders();
  }
}
async function refreshProviders(){if(refreshing||!token)return;refreshing=true;$('refresh-providers').disabled=true;$('refresh-providers').textContent='Checking…';try{await command({op:'refresh_providers'});await loadProviders();message('')}finally{refreshing=false;$('refresh-providers').disabled=false;$('refresh-providers').textContent='Check again'}}
$('refresh-providers').onclick=()=>safe(refreshProviders);
$('refresh-interval').value=stored('refresh','0');
function scheduleProviderRefresh(){clearInterval(providerTimer);const seconds=Number($('refresh-interval').value);if(view==='models'&&seconds>=300)providerTimer=setInterval(()=>{if(!document.hidden&&view==='models')safe(refreshProviders)},seconds*1000)}
$('refresh-interval').onchange=()=>{persist('refresh',$('refresh-interval').value);scheduleProviderRefresh()};
$('model-filter').oninput=renderModels;$('authorized-only').onchange=renderModels;
// Who used how much in the chosen goal. The numbers are the ones the models report after each call.
function renderUsage(){
  selectOptions($('usage-run'),runOptions(),rid);$('usage-run').disabled=!projectData?.runs?.length;
  const host=$('usage-agents'),usage=operations?.usage||[];
  const state=JSON.stringify([rid,usage,operations?.status,operations?.events?.filter(e=>e.event!=='progress').length]);if(host.dataset.state===state)return;host.dataset.state=state;
  if(!rid||!operations){clear(host,empty(projectData?.runs?.length?'Choose a goal to see what each agent used.':'Send a goal in the chat. Each agent’s tokens appear here.'));return}
  const count=WorkspaceVisuals.countTokens,members=currentTeam(mapRun()||{id:rid}).members,shown=new Set(members.map(m=>m.id));
  const rows=members.map(m=>({name:m.name,detail:m.task.model||'',provider:m.task.provider,tokens:m.tokens}));
  const earlier=usage.filter(c=>!shown.has(c.task)&&!['coordinator','decision'].includes(c.task)),chat=usage.filter(c=>c.task==='coordinator');
  if(chat.length)rows.push({name:'Chat answer',detail:'',provider:chat.at(-1).provider,tokens:count(chat)});
  if(earlier.length)rows.push({name:'Earlier attempts',detail:'Steps from a plan that was replaced',provider:null,tokens:count(earlier)});
  const used=rows.filter(r=>r.tokens.calls||r.tokens.open||r.tokens.unknown),total=count(usage),open=host.querySelector('details')?.open;
  if(!used.length){clear(host,empty(terminal.has(operations.status)?'No model was used for this.':'Tokens are counted when the first step is done.'));return}
  clear(host,add(node('p','token-total'),node('strong','',WorkspaceVisuals.tokenText(total)||'Counting'),node('span','muted',total.calls?(total.reused?'and '+WorkspaceVisuals.tokenText({calls:1,fresh:total.reused})+' reused, ':'')+'in '+total.calls+(total.calls===1?' model call':' model calls'):'')),
    WorkspaceVisuals.tokenBars(used));
  if(open)host.querySelector('details').open=true;
}
const windowName=w=>w.duration_minutes===300||/^five.hour/i.test(w.name)?'5-hour limit':w.duration_minutes===10080||/^weekly/i.test(w.name)?'Weekly limit':w.duration_minutes?w.duration_minutes+'-minute limit':human(w.name).replace(/^./,c=>c.toUpperCase());
function allowanceCard(item){
  const card=add(node('article','card provider'),add(node('div','provider-heading'),WorkspaceVisuals.logo(item.provider,'large'),
    heading(names[item.provider],item.signed_in===false?'Signed out. Sign in with its own app first.':item.plan?human(item.plan).replace(/^./,c=>c.toUpperCase())+' plan':'')));
  const own=item.windows[0]?.group,other=add(node('details','agent-more'),node('summary','','Other models in this app'));
  if(!item.windows.length)card.append(node('p','muted small','How much is left is not known right now. Press Check again.'));
  for(const w of item.windows){
    const left=w.remaining_percent,low=left!==null&&left<15;
    const line=add(node('div','quota'),add(node('div','quota-line'),add(node('span'),node('span','',windowName(w)),w.group!==own?node('small','muted',w.group):null),
      add(node('span'),node('strong','quota-value',left===null?(w.remaining_count!==undefined?num(w.remaining_count):'Unknown'):Number(left.toFixed(1))+'%'),left===null&&w.remaining_count===undefined?null:node('span','muted small',' left'))));
    if(left!==null){const bar=node('span');bar.style.width=left+'%';line.append(add(node('div','meter '+w.freshness+(low?' low':'')),bar))}
    line.append(node('p','small muted',[w.reset&&left!==100?'Full again '+formatTime(w.reset):'',w.freshness==='fresh'?'':'This number may be old'].filter(Boolean).join('. ')));
    (w.group===own?card:other).append(line);
  }
  if(other.children.length>1)card.append(other);
  return card;
}
function renderModels(){
  clear($('provider-list'),...(providers.length?providers.map(allowanceCard):[empty('Loading your subscriptions…')]));
  const sums=providers.map(item=>({name:names[item.provider],detail:'',provider:item.provider,tokens:{open:0,unknown:0,calls:0,read:0,written:0,reused:0,...item.reported_usage?.count}})).map(row=>{row.tokens.fresh=row.tokens.read+row.tokens.written;return row}).filter(row=>row.tokens.calls);
  clear($('usage-project'),sums.length?WorkspaceVisuals.tokenBars(sums):empty('Nothing used yet.'));
  const term=$('model-filter').value.toLowerCase(),authorizedOnly=$('authorized-only').checked,cards=[];
  for(const item of providers){const authorized=item.authorized||[],modelMap=new Map(item.models.map(m=>[m.id,m]));for(const c of authorized)if(!modelMap.has(c.model))modelMap.set(c.model,{id:c.model,name:c.model,efforts:[]});
    const models=[...modelMap.values()].filter(m=>(!authorizedOnly||authorized.some(c=>c.model===m.id))&&(!term||[names[item.provider],m.id,m.name].some(s=>s.toLowerCase().includes(term))));
    if(!models.length&&(term||authorizedOnly))continue;
    const card=add(node('details','card model-group'),add(node('summary'),WorkspaceVisuals.logo(item.provider),node('strong','',names[item.provider]),node('span','muted small',models.length+(models.length===1?' model':' models'))));
    card.open=!!term||authorizedOnly;
    for(const model of models){const route=authorized.find(c=>c.model===model.id);card.append(add(node('div','model-row'),add(node('div'),node('strong','',model.name||model.id),
      node('p','small muted',[model.name!==model.id?model.id:'','effort '+effortLabel(model.id,model.efforts)].filter(Boolean).join(', '))),route?pill('In use here','success'):null))}
    card.append(add(node('details','agent-more'),node('summary','','Connection details'),WorkspaceVisuals.factList([['State',human(item.health)],['Checked',formatTime(item.retrieved)],['Version',item.version],['Source',item.source],['Problem',item.error],['Spending',item.safeguard||'Not confirmed that only included allowance is used']]),item.note?node('p','small muted',item.note):null));
    cards.push(card);
  }
  clear($('model-list'),...(cards.length?cards:[empty('No model matches that.')]));if(!routingDirty){renderRouting();renderStrategy()}
}
function forecastRows(){
  const host=node('div','toolbar');
  for(const f of operations?.forecasts||[]){
    const rate=f.hourly?', about '+f.hourly+'% per hour':'';
    const end=f.depletion&&f.depletion<f.reset?', may run out '+formatTime(f.depletion):'';
    host.append(pill(names[f.provider]+' '+Number(f.remaining.toFixed(1))+'% left'+rate+end,f.pressure?'warning':''));
  }
  return host;
}
function renderCapabilities(){
  const host=$('capability-card'),registry=projectData?.registry,project=pid;
  clear(host);
  if(!registry)return;
  const {skills,servers,learning,shared}=registry;
  const list=add(node('details'),node('summary','',Object.keys(skills).length+' built-in skills'));
  for(const [name,method] of Object.entries(skills))list.append(node('p','small',human(name)+' · '+method));
  host.append(heading('Skills and tools','Agents pick a fitting skill on their own.'),list,node('h4','','Tools'));
  for(const s of servers)host.append(add(node('details'),node('summary','',s.name+': '+(s.granted?'allowed in this project':s.eligible?'asks you first':'off')),node('p','small muted',s.actions.join(', '))));
  host.append(node('h4','','What works best'));
  if(!learning.length)host.append(node('p','muted','Not enough finished work yet.'));
  function change(skill,variant){
    const label=variant?'Share this skill':'Stop sharing';
    confirmAction(label+'?',node('p','',human(skill)+' · '+(variant||shared[skill])+'. Applies to new goals in all your projects. No project content is shared.'),label,async()=>{
      await command({op:'share_procedure',project,skill,variant});
      await poll(true);renderCapabilities();
    });
  }
  for(const row of learning){
    const item=add(node('details'),node('summary','',human(row.skill)+' · '+row.provider+' / '+row.model+' · '+effortLabel(row.model,row.effort?[row.effort]:[])+' · '+row.state),node('p','small',row.method));
    for(const [variant,[n,w,t]] of Object.entries(row.stats))item.append(node('p','small muted','v1.'+variant+' · '+w+'/'+n+' passed'+(t?' · '+Math.round(t)+' tokens per attempt':'')));
    if(row.state==='proven'&&shared[row.skill]!==row.variant)item.append(button('Use in all my projects',()=>change(row.skill,row.variant),'outline-action'));
    host.append(item);
  }
  host.append(node('h4','','Shared between projects'));
  if(!Object.keys(shared).length)host.append(node('p','muted','None shared. Project history stays private.'));
  for(const [skill,variant] of Object.entries(shared))host.append(button('Stop sharing '+human(skill)+' · '+variant,()=>change(skill,null),'outline-action'));
}
function renderStrategy(){
  renderCapabilities();
  const host=$('strategy-card'),cfg=projectData?.strategy,project=pid;
  clear(host);host.hidden=!cfg;if(!cfg)return;
  const mode=node('select'),workflow=node('select'),priority=node('select'),preview=node('div','small muted');
  const library=projectData.templates||[];
  selectOptions(mode,[['balanced','Balanced'],['conserve','Save allowance'],['thorough','Check more carefully']],cfg.mode);
  const choices=[['','Make a new plan every time'],...library.map(t=>[t.key,'Earlier plan with '+t.tasks.length+' steps, accepted '+t.uses+' of '+t.trials+' times'])];
  if(['GUIDED','MANUAL'].includes(projectData.manifest.execution.autonomy))choices.push(['recommended','Reuse the plan that works best']);
  selectOptions(workflow,choices,choices.some(([key])=>key===cfg.template)?cfg.template:'');
  function update(){
    const automatic=workflow.value==='recommended';
    const chosen=library.find(t=>t.key===(automatic?projectData.recommended:workflow.value));
    const tasks=chosen?.tasks||[];
    selectOptions(priority,[['','Decide for me'],...tasks.map(t=>[t.id,human(t.id)])],tasks.some(t=>t.id===cfg.priority)?cfg.priority:'');
    priority.disabled=!tasks.length||automatic;
    if(priority.disabled)priority.value='';
    clear(preview,...tasks.map(t=>node('p','',human(t.id)+' · '+t.objective+(t.needs.length?' · after '+t.needs.join(', '):''))));
    if(chosen)preview.prepend(node('strong','','About '+chosen.mean_calls+' model calls'));
    if(automatic)preview.prepend(node('p','',projectData.recommended?'A proven plan is ready to be reused.':'No proven plan yet. One is reused after you have accepted it twice.'));
  }
  update();workflow.onchange=update;
  const fields=add(node('div','form-grid'),operatorLabel('Work style',mode),operatorLabel('Plan',workflow),operatorLabel('Do first',priority));
  const save=button('Save work style',()=>safe(async()=>{
    await command({op:'strategy',project,mode:mode.value,template:workflow.value||'fresh',priority:priority.value||null});
    if(project===pid){await poll(true);renderStrategy();message('Saved for new goals.')}
  }),'primary');
  const comparisons=add(node('details','technical-details'),node('summary','','Model comparisons ('+projectData.comparisons.length+')'),
    node('p','small muted','Models are compared after six attempts each. A model that keeps doing better is chosen a little more often.'));
  for(const l of projectData.lessons)comparisons.append(node('p','small','Extra check · '+human(l.role)+' · '+l.occurrences+' previous '+human(l.stage)+' defects'));
  for(const c of projectData.comparisons)comparisons.append(node('p','small',human(c.role)+' · '+c.model+' · '+effortLabel(c.model,c.effort?[c.effort]:[])+' · '+Math.round(c.recent.success*100)+'% vs '+Math.round(c.peers.success*100)+'% accepted · '+(c.confirmed?'supported':'inconclusive')));
  host.append(heading('Work style','For new goals. The plan choices apply to the project plan in Settings.'),
    forecastRows(),fields,preview,save,comparisons);
}
function renderRouting(){
  const expanded=!!$('routing-card').querySelector('details[open]');
  const card=$('routing-card');clear(card,heading('Which model does what','By default, hard steps get a strong model and simple steps a light one.'));
  const history=projectData?.learning||[];
  const learned=add(node('details','technical-details'),node('summary','','What this project has learned ('+history.reduce((n,r)=>n+r.attempts,0)+' steps)'),
    node('p','small muted','How often each model’s work was accepted, from the latest 40 attempts of each kind.'));
  if(!history.length)learned.append(node('p','small muted','Nothing yet. Until then only the difficulty of a step decides.'));
  for(const r of history)learned.append(add(node('div','model-row'),add(node('div'),node('strong','',r.model+' · '+effortLabel(r.model,r.effort?[r.effort]:[])),
    node('p','small muted',human(r.role)+' · '+human(r.capability)+' · complexity '+r.complexity+' · target '+tierNames[r.target]+(r.operating_tier?' · operating tier '+tierNames[r.operating_tier]:'')),
    node('p','small muted',r.tokens_per_success?num(r.tokens_per_success)+' tokens per accepted step':'Tokens not reported')),pill(r.accepted+'/'+r.attempts+' accepted')));
  learned.open=expanded;card.append(learned);
  for(const c of projectData?.candidates||[]){
    card.append(add(node('div','model-row'),add(node('div'),node('strong','',c.model),
      node('p','small muted',names[c.provider]+' · effort '+effortLabel(c.model,c.efforts))),pill(tierNames[c.capacity]||'Custom')));
  }
  if(!projectData){card.append(node('p','muted','Create a project first.'));return}
  const config=projectData.routing,mode=node('select');mode.setAttribute('aria-label','Model choice');selectOptions(mode,[['adaptive','Choose for me'],['preferred','Prefer the models I pick'],['manual','Only use the models I pick']],config.mode);card.append(add(node('label','','Model choice'),mode));
  const grid=node('div','routing-grid'),selections={};for(const [role,title] of Object.entries(roles)){const sel=node('select');sel.setAttribute('aria-label',title+' model');const options=[['','Choose for me'],...(projectData.candidates||[]).filter(c=>c.available).map(c=>[JSON.stringify([c.provider,c.model]),`${names[c.provider]||c.provider} · ${c.model}`])];selectOptions(sel,options,config.roles[role]?JSON.stringify(config.roles[role]):'');sel.onchange=()=>routingDirty=true;selections[role]=sel;grid.append(add(node('label','',title),sel))}card.append(grid);
  const update=()=>{grid.hidden=mode.value==='adaptive';for(const sel of Object.values(selections))sel.disabled=grid.hidden;};mode.onchange=()=>{routingDirty=true;update()};update();
  const save=button('Save model choice',()=>safe(async()=>{const map={};if(mode.value!=='adaptive')for(const [role,sel] of Object.entries(selections))if(sel.value)map[role]=JSON.parse(sel.value);if(mode.value==='manual'&&Object.keys(map).length!==6)throw Error('Pick a model for every role first.');await command({op:'routing',project:pid,routing:{mode:mode.value,roles:map}});routingDirty=false;await poll(true);renderRouting();message('Model choice saved for new goals.')}),'primary');
  card.append(add(node('div','toolbar'),save,button('Discard changes',()=>{routingDirty=false;renderRouting()})));if(!projectData.candidates.length)card.append(node('p','small muted','Turn on agents to choose between their models.'));
}
function renderSettings(){
  clear($('saved-brief'),pid?projectCard():null);
  const m=projectData?.manifest,host=$('project-config'),opened=host.querySelector('details')?.open;
  if(!m){clear(host,projectCard());return}
  const edit=button('Edit',()=>openProject(m));edit.setAttribute('aria-label','Edit project');edit.disabled=(projectData.runs||[]).some(r=>!terminal.has(r.status));if(edit.disabled)edit.title='Finish or stop the current goal first.';
  const about=add(node('details','agent-more'),node('summary','','Full description'),node('h3','','What it should lead to'),node('p','',m.objectives.desired_outcome),
    WorkspaceVisuals.textList('Done when',m.objectives.acceptance_criteria),WorkspaceVisuals.textList('Rules',m.constraints),node('h3','','When running the project plan'),node('p','',paces[m.execution.autonomy]));about.open=!!opened;
  const grant=operations?.operator?.profile,on=operations?.access.routes;
  const change=button(on?'Change':'Turn on agents',openOperator);change.disabled=!operations?.operator?.enabled;
  const off=button('Turn off',()=>$('operator-lock').onclick(),'danger');
  const allowed=grant?[profileNames[m.execution_profile||'research'],grant.open_web?'Search and read the web':null,grant.project_files?'Look through the project’s files':null,grant.experiments&&m.execution_profile==='implementation'?'Work with their own tools in a sealed copy':null,fullOn()?'Full autonomy: agents install and use plugins and packages themselves':null,autoOn()?'Auto mode: the orchestrator decides about file changes'+(fullOn()?'':' and downloads'):null,grant.browser_pages?.length?'Open '+grant.browser_pages.join(', '):null,grant.desktop_app?'Run '+grant.desktop_app+' in a separate copy':null,grant.recall_answers?'Reuse earlier answers from this project':null].filter(Boolean):[];
  clear(host,add(node('div','card setting'),add(node('div'),node('h2','',m.project.name),node('p','',m.objectives.problem_definition),about),edit),
    add(node('div','card setting'),add(node('div'),node('h2','','What agents may do'),node('p','muted',operations?accessNote(operations):''),(on||operations?.operator?.remembered)&&allowed.length?add(node('ul','info-list'),...allowed.map(x=>node('li','',x))):null,
      operations?.operator?.reason?node('p','small muted',operations.operator.reason):null),add(node('div','toolbar'),change,$('operator-lock').hidden?null:off)),scheduleCard(),alertCard(),wishCard(),skillCard(),appCard(),pluginCard(),siteCard());
}
// ---- Goals that start by themselves
const weekdays=['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'];
const rhythm=s=>(s.every==='day'?'Every day':s.every==='weekdays'?'Monday to Friday':s.every==='week'?'Every '+weekdays[s.day]:'Day '+s.day+' of every month')+' at '+s.at;
function scheduleCard(){
  const rows=(projectData.schedules||[]).map(s=>{
    const state=!s.on?'Paused.':s.last?.waits?s.last.problem:'Next: '+formatTime(s.next)+'.'+(s.last?.problem?' Last time: '+s.last.problem:'');
    return add(node('li'),add(node('div','grow'),node('strong','',s.text.slice(0,90)+(s.text.length>90?'…':'')),node('span','muted small',(s.kind==='room'?'Discussion. ':'')+rhythm(s)+'. '+state)),
      s.chat&&projectData.conversations.some(c=>c.id===s.chat)?button('Open chat',()=>selectConversation(s.chat),'quiet'):null,button('Change',()=>openSchedule(s),'quiet'),
      button(s.on?'Pause':'Turn on',()=>safe(async()=>{await command({op:'schedule_switch',project:pid,id:s.id,on:!s.on});await poll(true)}),'quiet'),
      button('Remove',()=>confirmAction('Remove this schedule?',node('p','','It no longer starts. Its chat stays.'),'Remove',async()=>{await command({op:'schedule_remove',project:pid,id:s.id});await poll(true)}),'quiet'))});
  return add(node('div','card setting'),add(node('div','grow'),node('h2','','Scheduled goals'),node('p','muted','Work that starts by itself at a set time.'),rows.length?add(node('ul','plugin-list'),...rows):null),button('Add',()=>openSchedule()));
}
function openSchedule(saved=null,text=''){
  const project=pid,what=node('textarea'),kind=node('select'),every=node('select'),day=node('select'),at=node('input');
  what.rows=4;what.maxLength=8000;what.value=saved?.text||text;what.placeholder='Look for new papers about field notes and sum up the best three.';at.type='time';at.value=saved?.at||'08:00';
  selectOptions(kind,[['goal','A goal'],['room','A discussion']],saved?.kind||(!saved&&text&&roomMode()?'room':'goal'));
  selectOptions(every,[['day','Every day'],['weekdays','Monday to Friday'],['week','Every week'],['month','Every month']],saved?.every||'week');
  const dayLabel=add(node('label','','Day'),day),days=()=>{const week=every.value==='week';dayLabel.hidden=!['week','month'].includes(every.value);
    selectOptions(day,week?weekdays.map((name,i)=>[String(i),name]):Array.from({length:31},(_,i)=>[String(i+1),String(i+1)]),String(saved&&saved.every===every.value&&saved.day!=null?saved.day:week?0:1))};
  every.onchange=days;days();
  confirmAction(saved?'Change the schedule':'Start on a schedule',add(node('div','stack'),add(node('label','','What should happen'),what),
    add(node('div','schedule-when'),add(node('label','','As'),kind),add(node('label','','How often'),every),dayLabel,add(node('label','','Time'),at)),
    node('p','small muted','It starts only while this dashboard is open. If it was closed or the computer slept, it starts once when you are back. It uses your subscriptions, and your saved approval turns on the agents without asking again.')),
    saved?'Save':'Add schedule',async()=>{const body={op:'schedule_save',project,id:saved?.id,message:what.value,kind:kind.value,every:every.value,day:dayLabel.hidden?undefined:Number(day.value),at:at.value,approved:true};
      if(!saved&&kind.value==='goal'&&['fast','thorough'].includes($('goal-mode').value))body.mode=$('goal-mode').value;if(saved)body.mode=saved.mode;
      try{await command(body)}catch(error){openSchedule({...saved,text:body.message,kind:body.kind,every:body.every,day:body.day,at:body.at,id:saved?.id,mode:body.mode});throw error}
      if(pid!==project)return;if(text&&$('message').value.trim()===text)$('message').value='';await poll(true);message(rhythm({every:body.every,day:body.day,at:body.at})+'. You find it under Settings.')});
}
$('plan-ahead').onclick=()=>{$('compose-more').open=false;if(pid)openSchedule(null,$('message').value.trim())};
function wishCard(){
  const text=projectData.instructions||'';
  const edit=button(text?'Change':'Write them',()=>{
    const box=node('textarea');box.value=text;box.maxLength=3000;box.rows=7;box.placeholder='Answer in simple English. Keep it short.';box.setAttribute('aria-label','Your instructions');
    confirmAction('Your instructions',add(node('div','stack'),box,node('p','small muted','ChatGPT, Claude and Gemini follow these in every project.')),'Save',async()=>{await command({op:'instructions',project:pid,text:box.value});await poll(true);message('Saved for all projects.')});
  });
  return add(node('div','card setting'),add(node('div','grow'),node('h2','','Your instructions'),node('p',text?'':'muted',text||'How all agents should work and write, in every project.')),edit);
}
function chooser(title,intro,load){
  // One list with switches. Each switch saves by itself.
  $('choice-title').textContent=title;$('choice-error').textContent='';clear($('choice-content'),node('p','muted',intro),node('p','muted','Loading…'));$('choice-dialog').showModal();
  const flip=(row,save)=>{const box=node('input');box.type='checkbox';box.checked=row.on;
    box.onchange=async()=>{box.disabled=true;$('choice-error').textContent='';try{await save(box.checked)}catch(error){box.checked=!box.checked;$('choice-error').textContent=error.message}finally{box.disabled=false}};
    const label=add(node('label','plugin-tool'),box,add(node('span','grow'),node('strong','',row.title),node('span','muted small',row.note)));label.dataset.words=(row.title+' '+row.note).toLowerCase();return label};
  load(flip).then(({rows,note})=>{
    const search=node('input');search.type='search';search.placeholder='Search';search.setAttribute('aria-label','Search the list');search.oninput=()=>{for(const r of rows)r.hidden=!r.dataset.words.includes(search.value.trim().toLowerCase())};
    clear($('choice-content'),node('p','muted',intro),rows.length>8?search:null,add(node('div','plugin-tools'),...rows),note?node('p','small muted',note):null)
  }).catch(error=>{clear($('choice-content'));$('choice-error').textContent=error.message});
}
function skillCard(){
  return add(node('div','card setting'),add(node('div','grow'),node('h2','','Skills'),node('p','muted','Guides you installed for Claude and ChatGPT. Agents get the few that fit their work.')),button('Choose skills',()=>{const project=pid;
    chooser('Skills','For all projects.',async flip=>{const {skills}=await command({op:'skill_list',project});
      return {rows:skills.map(s=>flip({title:s.name,note:'From '+s.app+(s.only?', only for its own models':'')+'. '+s.does,on:s.on},on=>command({op:'skill_switch',project,name:s.name,on}))),note:'Skills that control another app or stop to ask you first start switched off.'}})}));
}
function appCard(){
  const on=projectData.apps||[],free=projectData.apps_auto,text=on.length?on.join(', '):free?'None used yet.':'Apps from your ChatGPT and Claude accounts, such as Gmail or Notion. All are off in this project.';
  return add(node('div','card setting'),add(node('div','grow'),node('h2','','Connected apps'),node('p',on.length?'':'muted',text),free?node('p','small muted','Agents switch on the apps they need.'):null),button('Choose apps',()=>{const project=pid;
    chooser('Connected apps','For this project. Agents can search and read, but not send, change or delete anything.',async flip=>{const {apps,silent,auto}=await command({op:'app_list',project}),show=async()=>{if(pid===project)await poll(true)};
      const all=flip({title:'Agents switch on what they need',note:'They may then read any app below without asking you, except those you switch off here.',on:auto},async on=>{await command({op:'app_auto',project,on,approved:on});await show()});all.classList.add('plugin-first');
      return {rows:[all,...apps.map(a=>flip({title:a.name,note:'From '+a.via+(a.by==='agents'&&a.on?', switched on by an agent':a.never?', you switched it off':''),on:a.on},async on=>{await command({op:'app_switch',project,key:a.key,on,approved:on});await show()}))],
        note:'What an agent reads there goes to the models that work in this project: ChatGPT, Claude and Gemini.'+(silent.length?' '+silent.join(' and ')+' did not answer. Check that you are signed in, then open this again.':'')}})}));
}
function pluginCard(){
  const rows=(projectData.plugins||[]).map(p=>add(node('li'),add(node('div','grow'),node('strong','',p.name),node('span','muted small',(p.access==='signin'?'You are signed in. ':p.access==='key'?'Uses your key. ':'')+(p.by==='agents'?'Added by agents'+(p.source?' from '+p.source:'')+'. ':'')+p.tools.length+(p.tools.length===1?' tool: ':' tools: ')+p.tools.join(', '))),
    button('Remove',()=>confirmAction('Remove '+p.name+'?',node('p','','Agents can no longer use it. You can connect it again.'),'Remove',async()=>{await command({op:'plugin_remove',project:pid,name:p.name});await poll(true)}),'quiet')));
  return add(node('div','card setting'),add(node('div','grow'),node('h2','','Plugins'),node('p','muted',fullOn()?'Tools that agents may use, connected through MCP. Agents can add more themselves.':'Tools that helpers in discussions may use, connected through MCP.'),rows.length?add(node('ul','plugin-list'),...rows):null),button('Add plugin',openPlugin));
}
function siteCard(){
  const rows=(projectData.sites||[]).map(host=>add(node('li'),add(node('div','grow'),node('strong','',host),node('span','muted small','You are signed in')),
    button('Remove',()=>confirmAction('Remove '+host+'?',node('p','','The saved sign-in is deleted from this computer.'),'Remove',async()=>{await command({op:'site_remove',project:pid,host});await poll(true)}),'quiet')));
  return add(node('div','card setting'),add(node('div','grow'),node('h2','','Websites'),node('p','muted','Sites that need you to sign in. Agents can then read pages there as you.'),rows.length?add(node('ul','plugin-list'),...rows):null),button('Sign in to a site',openSite));
}
function openSite(){
  const project=pid,address=node('input');address.type='url';address.maxLength=600;address.placeholder='https://example.com/login';address.spellcheck=false;address.setAttribute('aria-label','Address of the sign-in page');
  confirmAction('Sign in to a site',add(node('div','stack'),address,
    node('p','','A separate Edge window opens. Sign in there yourself, then close the window.'),
    node('p','small muted','Agents in this project can then open pages of this site and send what they read to the models. They only read, and never see your password. Windows encrypts the sign-in on this computer.')),
    'Open the window',async()=>{message('Sign in in the new window, then close it.');const done=await command({op:'site_add',project,address:address.value,approved:true});if(pid===project)await poll(true);message('Agents can now read '+done.host+'.')});
}
function openPlugin(){
  const project=pid,host=$('plugin-content');$('plugin-error').textContent='';
  const attempt=async(control,label,fn)=>{const text=control.textContent;control.disabled=true;control.textContent=label;$('plugin-error').textContent='';try{await fn()}catch(error){$('plugin-error').textContent=error.message}finally{control.disabled=false;control.textContent=text}};
  const name=node('input'),start=node('input');name.maxLength=40;start.maxLength=600;name.placeholder='Papers';start.placeholder='https://example.com/mcp or npx -y some-plugin';start.spellcheck=false;
  const keys=[],keyRows=node('div','stack'),note=node('p','small');note.hidden=true;
  const addKey=()=>{const label=node('input'),value=node('input');label.maxLength=60;label.placeholder='SERVICE_API_KEY';label.setAttribute('aria-label','Name of the key');value.type='password';value.autocomplete='off';value.maxLength=4000;value.placeholder='The key';value.setAttribute('aria-label','The key');keys.push([label,value]);keyRows.append(add(node('div','toolbar'),label,value))};
  const look=async signin=>{
    const seen=await command({op:'plugin_check',project,name:name.value,start:start.value,signin,keys:signin?[]:keys.map(([n,v])=>({name:n.value,value:v.value})).filter(k=>k.name.trim()||k.value.trim())});
    if(!$('plugin-dialog').open)return;
    if(!seen.needs){for(const [,v] of keys)v.value='';choose(seen);return}
    note.textContent=seen.needs+(seen.signin?' Sign in on the service’s own page, or type a key below.':'');note.hidden=false;enter.hidden=!seen.signin;access.open=true;
  };
  const next=button('Look at its tools',()=>attempt(next,'Starting the plugin…',()=>look(false)),'primary');
  const enter=button('Sign in with my browser',()=>attempt(enter,'Finish signing in in your browser…',()=>look(true)));enter.hidden=true;
  const access=add(node('details'),node('summary','','This plugin needs a key'),keyRows,node('p','small muted','The plugin’s own instructions give the name. For an address the name can stay empty. Windows encrypts the key on this computer. Agents never see it.'),button('Another key',addKey,'quiet'));addKey();
  const choose=seen=>{
    const boxes=seen.tools.map(t=>{const box=node('input');box.type='checkbox';box.checked=t.reads;box.value=t.name;return [box,add(node('label','plugin-tool'),box,add(node('span','grow'),node('strong','',t.name),t.reads?null:node('span','muted small','May change things'),node('span','muted small',t.does.slice(0,220))))]});
    const save=button('Add plugin',()=>attempt(save,'Adding…',async()=>{
      await command({op:'plugin_add',project,token:seen.token,tools:boxes.filter(([b])=>b.checked).map(([b])=>b.value),approved:true});$('plugin-dialog').close();if(pid===project){await poll(true);message(seen.name+' is connected.')}
    }),'primary');
    clear(host,node('p','','Which tools may helpers in this project use without asking you each time?'),add(node('div','plugin-tools'),...boxes.map(([,label])=>label)),
      node('p','small muted','The descriptions come from the plugin. A tool that is not marked as reading only may change or send something.'),add(node('div','toolbar'),save));
  };
  clear(host,add(node('label','','Name'),name),add(node('label','','Address or start command'),start),
    node('p','small muted','npx and uvx plugins are checked for malware and installed in the project folder first, which can take a few minutes. A plugin runs with your own rights, so add only plugins you trust.'),access,note,add(node('div','toolbar'),next,enter));
  start.onkeydown=event=>{if(event.key==='Enter'){event.preventDefault();next.click()}};
  $('plugin-dialog').showModal();name.focus();
}
$('emergency').onclick=()=>confirmAction('Stop all agents?',node('p','','This ends the current goal in every project.'),'Stop all agents',async()=>{await command({op:'emergency'});await poll(true);message('All agents were told to stop.')});
