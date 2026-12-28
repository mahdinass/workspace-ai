'use strict';

// Presentation of the existing journal and scoped recall records. No requests
// are issued by these visualizations, and all graph edges come from those data.
const WorkspaceVisuals = (() => {
  const roleLabels = {
    orchestrator: 'Orchestrator', coordinator: 'Coordinator', planner: 'Planner',
    researcher: 'Researcher', research: 'Researcher', explorer: 'Researcher',
    worker: 'Worker', implementer: 'Implementation agent', synthesis: 'Synthesis agent',
    synthesizer: 'Synthesis agent', merger: 'Synthesis agent', reviewer: 'Reviewer',
    verifier: 'Reviewer', memory: 'Memory', human: 'You', task: 'Agent',
  };
  const providerLabels = {codex:'Codex', agy:'Gemini', claude:'Claude Code'};
  const labels = {
    planned:'Planned', selected:'Ready', assigned:'Assigned', running:'Working',
    validating:'Checking result', completed:'Completed', 'dependency waiting':'Waiting for input',
    waiting:'Awaiting approval', 'quota waiting':'Waiting for allowance', paused:'Paused', blocked:'Blocked', failed:'Failed',
    cancelled:'Cancelled', returned:'Returned', accepted:'Accepted', unverified:'Unverified',
    answered:'Answered', created:'Preparing', rejected:'Rejected',
  };
  const liveStatuses = new Set(['running','validating']);

  function roleName(role) {
    return roleLabels[role] || (role ? human(role) : 'Agent');
  }

  function statusName(status) {
    return labels[status] || human(status);
  }

  function roleTone(role) {
    if (['planner','coordinator','orchestrator'].includes(role)) return 'plan';
    if (['research','researcher','explorer','memory'].includes(role)) return 'research';
    if (['reviewer','verifier','human'].includes(role)) return 'review';
    if (['synthesis','synthesizer','merger'].includes(role)) return 'synthesis';
    return 'worker';
  }

  function avatar(role, size = '') {
    const tone = roleTone(role);
    const symbols = {plan:'✦', research:'⌕', worker:'▧', synthesis:'◈', review:'✓'};
    return node('span',`agent-avatar tone-${tone} ${size}`,symbols[tone]);
  }

  // The model's own symbol when a model did the work, a role mark otherwise.
  const face=(task,role)=>makers[task?.provider]?logo(task.provider):avatar(role||task?.role,'small');

  function statusBadge(status) {
    const named = status || 'unknown';
    return add(node('span',`agent-status state-${named.replace(/[^a-z-]/g,'-')}`),
      node('span','status-beacon'), node('span','',statusName(named)));
  }

  function rawDetails(data, title = 'Technical details') {
    return add(node('details','technical-details'),node('summary','',title),
      node('pre','',JSON.stringify(data,null,2)));
  }

  const array = value => Array.isArray(value) ? value : [];
  const object = value => value && typeof value==='object' && !Array.isArray(value) ? value : {};
  const shorten = (value, maximum=170) => {
    const text=String(value ?? '').trim();
    return text.length>maximum ? text.slice(0,maximum-1).trimEnd()+'…' : text;
  };

  function objective(task) {
    if (task?.id==='planning') return 'Prepare the execution plan.';
    if (task?.id==='verification') return 'Review the collected evidence independently.';
    if (task?.objective) return task.objective;
    if (task?.id==='coordinator') return 'Respond to the coordinator request.';
    return 'The task objective has not been recorded yet.';
  }

  // The map names agents by role. Lists use the same name, so one agent never has two.
  function taskTitle(task) {
    if (!task) return 'Orchestrator';
    return task.name || topic(task);
  }
  function topic(task) {
    if (['planning','verification','coordinator'].includes(task.id)) return roleName(task.role);
    return human(task.id).replace(/^./,letter=>letter.toUpperCase());
  }

  function parseSummary(result) {
    const raw=result?.summary;
    if (typeof raw!=='string' || !raw) return {text:'No result text was recorded.'};
    const task=result.request?.task;
    if (task==='planning' || task==='verification') {
      try {
        const parsed=JSON.parse(raw);
        if (Array.isArray(parsed) && task==='planning') return {plan:parsed};
        if (task==='verification' && parsed?.assessments) return {assessments:parsed.assessments};
      } catch { /* Older records may have textual summaries. */ }
    }
    return {text:raw};
  }

  function resultPreview(result) {
    const summary=parseSummary(result);
    if (summary.plan) return `Prepared a plan with ${summary.plan.length} ${summary.plan.length===1?'step':'steps'}.`;
    if (summary.assessments) {
      const all=Object.values(summary.assessments);
      const supported=all.filter(item=>item.verdict==='supported').length;
      return `Reviewed ${all.length} ${all.length===1?'criterion':'criteria'} · ${supported} supported.`;
    }
    return shorten(summary.text,220);
  }

  function factList(items) {
    const list=node('dl','fact-list');
    for (const [label,value] of items) {
      if (value===undefined || value===null || value==='') continue;
      add(list,node('dt','',label),node('dd','',String(value)));
    }
    return list;
  }

  function actionFacts(data) {
    const fields=[];
    function visit(value,path) {
      if(value&&typeof value==='object'&&!Array.isArray(value)) {
        for(const [key,child] of Object.entries(value))visit(child,[...path,human(key)]);
      } else if(Array.isArray(value)) {
        value.forEach((child,index)=>visit(child,[...path,String(index+1)]));
      } else fields.push([path.join(' / '),value]);
    }
    visit(data,[]);
    return factList(fields);
  }

  function textList(title,items) {
    if (!items.length) return null;
    return add(node('section','detail-section'),node('h3','',title),
      add(node('ul','plain-list'),...items.map(item=>node('li','',String(item)))));
  }

  // Answers are model text, so every element is built by hand. Nothing is parsed as HTML.
  function safeLink(address,label) {
    let url;
    try {url=new URL(address);} catch {return document.createTextNode(label);}
    if (!['http:','https:'].includes(url.protocol)) return document.createTextNode(label);
    const link=node('a','',label);
    link.href=url.href;link.target='_blank';link.rel='noopener noreferrer';link.title=url.href;
    // The dedicated window never loads other sites. It hands a clicked link to the normal browser.
    link.onclick=event=>{if(typeof window.openExternal==='function'){event.preventDefault();window.openExternal(url.href);}};
    return link;
  }

  const inlinePattern=/\\([\\`*_{}\[\]()#+\-.!|~>])|(`+)(.+?)\2(?!`)|!?\[([^\[\]]*(?:\[[^\[\]]*\][^\[\]]*)*)\]\(<?((?:[^\s()<>]|\([^\s()<>]*\))+)>?(?:\s+"[^"]*")?\)|\*\*(?=\S)(.+?)\*\*(?!\*)|~~(?=\S)(.+?)~~|\*(?=[^\s*])(.+?)\*(?!\*)|(?<!\w)__(?=\S)(.+?)__(?!\w)|(?<!\w)_(?=[^\s_])(.+?)_(?!\w)|<?(https?:\/\/[^\s<>]+)>?|<br\s*\/?>/gs;
  function inline(parent,text,depth=0) {
    let last=0;
    for (const match of text.matchAll(inlinePattern)) {
      if (match.index>last) parent.append(text.slice(last,match.index));
      last=match.index+match[0].length;
      const nested=(tag,value)=>{const el=node(tag);if(depth<5)inline(el,value,depth+1);else el.textContent=value;parent.append(el);};
      if (match[1]!==undefined) parent.append(match[1]);
      else if (match[3]!==undefined) parent.append(node('code','',match[3].trim()||match[3]));
      else if (match[5]!==undefined) parent.append(safeLink(match[5],match[4].replace(/[*`]/g,'')||match[5]));
      else if ((match[6]??match[9])!==undefined) nested('strong',match[6]??match[9]);
      else if (match[7]!==undefined) nested('del',match[7]);
      else if ((match[8]??match[10])!==undefined) nested('em',match[8]??match[10]);
      else if (match[11]!==undefined) {
        const address=match[11].replace(/[.,;:!?)\]]+$/,tail=>match[11].includes('(')&&tail.startsWith(')')?')':'');
        parent.append(safeLink(address,address.replace(/^https?:\/\/(www\.)?/,'')),match[11].slice(address.length));
      } else parent.append(node('br'));
    }
    if (last<text.length) parent.append(text.slice(last));
    return parent;
  }

  function tableCells(line) {
    const cells=[''];let code=false;
    const row=line.trim().replace(/^\|/,'').replace(/(?<!\\)\|$/,'');
    for (let i=0;i<row.length;i++) {
      if (row[i]==='\\' && row[i+1]==='|') {cells[cells.length-1]+='|';i++;continue;}
      if (row[i]==='`') code=!code;
      if (row[i]==='|' && !code) cells.push('');else cells[cells.length-1]+=row[i];
    }
    return cells.map(cell=>cell.trim());
  }

  const listItem=/^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/, ruler=/^\s{0,3}([-*_])(\s*\1){2,}\s*$/, fence=/^\s*(```+|~~~+)\s*([\w+#.-]*)/;
  const tableRule=/^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
  function markdown(source,depth=0) {
    const host=node('div','prose'), lines=String(source??'').replace(/\r\n?/g,'\n').replace(/\t/g,'    ').split('\n');
    const isTable=i=>lines[i]?.includes('|') && lines[i+1]?.includes('-') && lines[i+1].includes('|') && tableRule.test(lines[i+1]);
    const breaks=i=>!lines[i].trim() || /^\s{0,3}#{1,6}\s/.test(lines[i]) || fence.test(lines[i]) || ruler.test(lines[i]) ||
      /^\s{0,3}>/.test(lines[i]) || listItem.test(lines[i]) || isTable(i);
    let i=0;
    while (i<lines.length) {
      const line=lines[i];
      if (!line.trim()) {i++;continue;}
      const code=line.match(fence);
      if (code) {
        const body=[];i++;
        while (i<lines.length && !lines[i].trim().startsWith(code[1])) body.push(lines[i++]);
        i++;host.append(add(node('pre'),node('code','',body.join('\n'))));continue;
      }
      const title=line.match(/^\s{0,3}(#{1,6})\s+(.*?)\s*#*$/);
      if (title) {host.append(inline(node('h'+Math.min(6,title[1].length+1)),title[2]));i++;continue;}
      if (ruler.test(line)) {host.append(node('hr'));i++;continue;}
      if (/^\s{0,3}>/.test(line)) {
        const body=[];
        while (i<lines.length && /^\s{0,3}>/.test(lines[i])) body.push(lines[i++].replace(/^\s{0,3}>\s?/,''));
        host.append(add(node('blockquote'),depth<4?markdown(body.join('\n'),depth+1):node('p','',body.join(' '))));continue;
      }
      if (isTable(i)) {
        const columns=tableCells(lines[i]), sides=tableCells(lines[i+1]).map(rule=>/^:.*:$/.test(rule)?'center':/:$/.test(rule)?'right':'');
        const table=node('table'), body=node('tbody');
        const row=(tag,values)=>add(node('tr'),...columns.map((_,at)=>{const cell=inline(node(tag),values[at]??'');if(sides[at])cell.style.textAlign=sides[at];return cell;}));
        table.append(add(node('thead'),row('th',columns)),body);i+=2;
        while (i<lines.length && lines[i].trim() && lines[i].includes('|')) body.append(row('td',tableCells(lines[i++])));
        const frame=add(node('div','table-scroll'),table);frame.tabIndex=0;host.append(frame);continue;
      }
      const item=line.match(listItem);
      if (item) {
        const base=item[1].length, ordered=/\d/.test(item[2]), list=node(ordered?'ol':'ul');
        if (ordered && Number.parseInt(item[2])!==1) list.start=Number.parseInt(item[2]);
        while (i<lines.length) {
          const next=lines[i].match(listItem);
          if (!next || next[1].length>base+1 || next[1].length<base || /\d/.test(next[2])!==ordered) break;
          const body=[next[3]], indent=next[1].length+next[2].length+1;i++;
          while (i<lines.length) {
            const inner=lines[i].match(/^\s*/)[0].length;
            if (!lines[i].trim()) {
              const after=lines[i+1];
              if (after?.trim() && after.match(/^\s*/)[0].length>base+1) {body.push('');i++;continue;}
              break;
            }
            if (inner>base+1) body.push(lines[i++].slice(Math.min(inner,indent)));
            else if (!breaks(i)) body.push(lines[i++].trim());
            else break;
          }
          const entry=node('li'), task=body[0].match(/^\[([ xX])\]\s+(.*)$/);
          if (task) body[0]=(task[1]===' '?'☐ ':'☑ ')+task[2];
          if (body.length===1 || depth>6) inline(entry,body.join(' '));
          else {
            const content=markdown(body.join('\n'),depth+1);
            const first=content.firstElementChild;
            if (first?.tagName==='P') first.replaceWith(...first.childNodes);
            entry.append(...content.childNodes);
          }
          list.append(entry);
          if (!lines[i]?.trim() && lines[i+1]?.match(listItem)?.[1].length===base) i++;
        }
        host.append(list);continue;
      }
      const words=[line.trim()];i++;
      while (i<lines.length && !breaks(i)) words.push(lines[i].endsWith('  ')?lines[i++].trim()+'<br>':lines[i++].trim());
      host.append(inline(node('p'),words.join('\n')));
    }
    return host;
  }

  // The living map. Nodes and connections come only from recorded events.
  const makers={claude:'Claude Code',codex:'Codex',agy:'Gemini'};
  const svgNS='http://www.w3.org/2000/svg';
  function svg(tag,attributes={}) {
    const el=document.createElementNS(svgNS,tag);
    for (const [key,value] of Object.entries(attributes)) el.setAttribute(key,value);
    return el;
  }
  function logo(provider,size='') {
    const known=makers[provider], mark=node('span',`agent-logo logo-${known?provider:'none'} ${size}`), art=svg('svg',{viewBox:'0 0 24 24','aria-hidden':'true'});
    art.append(svg('use',{href:'#logo-'+(known?provider:'none')}));mark.append(art);
    return mark;
  }
  const mapRoles={planner:'Orchestrator',orchestrator:'Orchestrator',researcher:'Researcher',research:'Researcher',explorer:'Researcher',
    synthesizer:'Writer',synthesis:'Writer',merger:'Writer',reviewer:'Reviewer',verifier:'Reviewer',checker:'Fact checker',worker:'Builder',implementer:'Builder',reader:'Reader'};
  const activity={Orchestrator:'Planning',Researcher:'Researching',Writer:'Writing',Reviewer:'Reviewing','Fact checker':'Checking facts',Builder:'Building',Reader:'Reading'};
  const duties={Orchestrator:'Plans the goal, decides who does what and, in auto mode, what is saved.',Researcher:'Finds and reads evidence.',Writer:'Turns the findings into your answer.',
    Reviewer:'Checks the answer independently before you see it.','Fact checker':'Tests the findings before they are used.',Builder:'Prepares and tests file changes.',Reader:'Reads long file changes and reports to the orchestrator.'};
  const phase=status=>liveStatuses.has(status)?'live':status==='completed'||status==='returned'||status==='accepted'?'done':
    ['failed','blocked','cancelled','rejected'].includes(status)?'issue':['paused','waiting','quota waiting'].includes(status)?'held':'idle';
  const clock=seconds=>{const whole=Math.max(0,Math.round(seconds));return Math.floor(whole/60)+':'+String(whole%60).padStart(2,'0');};
  const span=seconds=>seconds<60?Math.max(1,Math.round(seconds))+' s':Math.round(seconds/60)+' min';

  // Tokens as the owner reads them: new text read, text written, and text reused from an earlier turn.
  const compact=value=>value<1000?String(value):value<999500?(value<9950?(value/1000).toFixed(1).replace(/\.0$/,''):Math.round(value/1000))+'k':(value/1e6).toFixed(1).replace(/\.0$/,'')+'M';
  function countTokens(calls) {
    const total={read:0,written:0,reused:0,calls:0,open:0,unknown:0};
    for (const call of calls||[]) {
      if (call.count) {total.calls++;for (const key of ['read','written','reused']) total[key]+=call.count[key];}
      else if (call.status==null) total.open++; else total.unknown++;
    }
    total.fresh=total.read+total.written;
    return total;
  }
  const tokenText=total=>total.calls?compact(total.fresh)+(total.fresh===1?' token':' tokens'):'';
  const tokenParts=total=>'Read '+compact(total.read)+', wrote '+compact(total.written)+(total.reused?', reused '+compact(total.reused):'');
  function tokenNote(member) {
    const total=member.tokens;
    if (!total.calls) return member.phase==='live'?node('p','small muted','Tokens are counted when this step is done.'):total.unknown?node('p','small muted','The model did not report its tokens.'):null;
    return add(node('div','token-note'),node('strong','',tokenText(total)),node('span','small muted',tokenParts(total)),
      member.phase==='live'&&total.open?node('span','small muted','The current step is added when it is done.'):null);
  }
  // One bar per agent. The bar is new tokens only, because reused text would hide the difference.
  function tokenBars(rows) {
    const most=Math.max(1,...rows.map(row=>row.tokens.fresh)), exact=value=>value.toLocaleString();
    const list=node('div','token-bars');
    for (const row of rows) {
      const bar=node('span','token-bar');bar.style.width=Math.max(row.tokens.fresh?1:0,row.tokens.fresh/most*100)+'%';
      const item=add(node('div','token-row'),logo(row.provider),
        add(node('div','token-who'),node('strong','',row.name),node('small','muted',row.detail||'')),
        add(node('div','token-track'),bar),
        add(node('div','token-value'),node('strong','',row.tokens.calls?compact(row.tokens.fresh):row.tokens.open?'Working':'Not reported'),
          row.tokens.calls?node('small','muted',tokenParts(row.tokens)):null));
      if (row.tokens.calls) item.title=`${row.name}: read ${exact(row.tokens.read)}, wrote ${exact(row.tokens.written)}, reused ${exact(row.tokens.reused)}`;
      list.append(item);
    }
    const table=node('table'), cells=(tag,values)=>add(node('tr'),...values.map(value=>node(tag,'',value)));
    add(table,add(node('thead'),cells('th',['Agent','Read','Wrote','Reused','Calls'])),add(node('tbody'),
      ...rows.filter(row=>row.tokens.calls).map(row=>cells('td',[row.name,...[row.tokens.read,row.tokens.written,row.tokens.reused,row.tokens.calls].map(exact)]))));
    return add(node('div'),list,add(node('details','agent-more'),node('summary','','Exact numbers'),add(node('div','prose'),add(node('div','table-scroll'),table))));
  }

  function team(tasks,events=[],run={}) {
    const plans=events.filter(event=>event.event==='plan'&&Array.isArray(event.data));
    const latest=new Set((plans.at(-1)?.data||[]).map(item=>item.id)), earlier=new Set(plans.slice(0,-1).flatMap(event=>event.data.map(item=>item.id)));
    const deciding=tasks.find(task=>task.id==='decision');
    const shown=tasks.filter(task=>task.id!=='coordinator'&&task!==deciding&&(latest.has(task.id)||!earlier.has(task.id)));
    const reviews=shown.filter(task=>mapRoles[task.role]==='Reviewer'&&!latest.has(task.id)), work=shown.filter(task=>task.id!=='planning'&&!reviews.includes(task));
    const ended=['answered','accepted'].includes(run.status);
    const planner=shown.find(task=>task.id==='planning');
    if (planner&&deciding&&liveStatuses.has(deciding.status)) Object.assign(planner,{status:'running',start:deciding.start,deciding:true});
    const lead=planner||{id:'planning',role:'planner',objective:'',needs:[],events:[],
      status:work.length||ended?'completed':run.status==='running'?'selected':'planned'};
    const people=[lead,...work];
    if (work.length) people.push(...(reviews.length?reviews:run.goal&&!ended?[{id:'verification',role:'reviewer',objective:'',needs:[],events:[],status:'dependency waiting'}]:[]));
    const known=new Map(people.map(task=>[task.id,task])), inputs=new Map();
    for (const task of work) {const needs=task.needs.filter(id=>known.has(id)&&id!==task.id);inputs.set(task.id,needs.length?needs:[lead.id]);}
    const used=new Set([...inputs.values()].flat()), last=work.filter(task=>!used.has(task.id)&&task.id!=='change-reader').map(task=>task.id);
    for (const task of people.slice(1+work.length)) inputs.set(task.id,last.length?last:[lead.id]);
    inputs.set(lead.id,[]);
    const reaches=(from,to,seen=new Set())=>(inputs.get(from)||[]).some(id=>id===to||!seen.has(id)&&(seen.add(id),reaches(id,to,seen)));
    const levels=new Map(), level=(id,trail=[])=>{
      if (levels.has(id)) return levels.get(id);
      if (trail.includes(id)) return 0;
      const value=Math.max(-1,...(inputs.get(id)||[]).map(parent=>level(parent,[...trail,id])))+1;
      levels.set(id,value);return value;
    };
    const totals={}, seen={};
    for (const task of people) {const name=mapRoles[task.role]||roleName(task.role);totals[name]=(totals[name]||0)+1;}
    const members=people.map(task=>{
      const role=mapRoles[task.role]||roleName(task.role);seen[role]=(seen[role]||0)+1;
      return {id:task.id,task,role,name:totals[role]>1?role+' '+seen[role]:role,asked:!!run.asked?.includes(task.id),phase:run.asked?.includes(task.id)?'held':phase(task.status),level:level(task.id),inputs:inputs.get(task.id)||[],
        tokens:countTokens((run.usage||[]).filter(call=>call.task===task.id||task.id==='planning'&&call.task==='decision'))};
    });
    // Only the direct handoffs are drawn. The details of an agent list everything it received.
    const links=members.flatMap(member=>member.inputs.filter(id=>!member.inputs.some(other=>other!==id&&reaches(other,id))).map(id=>[id,member.id]));
    const sentBack=plans.length>1&&events.some(event=>event.event==='findings'&&Object.values(object(event.data)).some(value=>value!=='supported'&&value!=='passed'));
    return {members,links,rounds:plans.length,sentBack:sentBack&&reviews.length?[reviews.at(-1).id,lead.id]:null,ended};
  }

  function doing(member) {
    const {task,role}=member;
    if (task.deciding) return 'Deciding';
    if (task.status==='validating') return 'Finishing';
    const recent=task.events.filter(event=>event.event==='progress'&&event.at>=(task.start||0)).slice(-10);
    if (recent.some(event=>event.data.kind==='native_tool_event')) return 'Reading the web';
    return activity[role]||'Working';
  }
  function caption(member) {
    const {task}=member;
    if (member.asked) return 'Needs your answer';
    if (member.phase==='live') return doing(member);
    if (member.phase==='done') return typeof task.seconds==='number'?'Done in '+span(task.seconds):'Done';
    return {selected:'Up next',assigned:'Up next',planned:'Up next','dependency waiting':'Waiting','quota waiting':'Waiting'}[task.status]||statusName(task.status);
  }

  const calm=()=>matchMedia('(prefers-reduced-motion:reduce)').matches;
  function drawMap(host,group,{wide=false,selected='',onSelect=()=>{},onAnswer=null}={}) {
    const members=group.members.slice(), depth=Math.max(...members.map(member=>member.level));
    const rows=[];
    for (let at=0;at<=depth;at++) {
      const line=members.filter(member=>member.level===at), fit=wide?4:3;
      for (let from=0;from<line.length;from+=fit) rows.push(line.slice(from,from+fit));
    }
    const width=Math.max(wide?rows.length*158+96:270,host.clientWidth||360), most=Math.max(...rows.map(row=>row.length));
    const stepY=156, stepX=wide?Math.min(210,(width-96)/rows.length):0, tall=wide?Math.max(270,most*stepY+20):rows.length*stepY+66;
    const shape=JSON.stringify([wide,width,members.map(member=>[member.id,member.name]),group.links,group.sentBack]);
    if (host.dataset.shape!==shape || !host.firstElementChild?.matches('.map-canvas')) {
      host.dataset.shape=shape;
      const canvas=node('div','map-canvas'), art=svg('svg',{width,height:tall,class:'map-links','aria-hidden':'true'}), place=new Map();
      canvas.style.width=width+'px';canvas.style.height=tall+'px';canvas.append(art);
      rows.forEach((row,at)=>row.forEach((member,index)=>place.set(member.id,wide?
        {x:stepX*(at+.5),y:(tall-most*stepY)/2+most*stepY*(index+.5)/row.length-22}:{x:width*(index+.5)/row.length,y:40+at*stepY})));
      place.set('answer',wide?{x:width-46,y:tall/2-22}:{x:width/2,y:rows.length*stepY+34});
      const path=(from,to)=>{
        const a=place.get(from),b=place.get(to),end=to==='answer'?24:38;
        if (wide) {const mid=(b.x-a.x)/2;return `M${a.x+38} ${a.y} C${a.x+38+mid*.7} ${a.y} ${b.x-end-mid*.7} ${b.y} ${b.x-end} ${b.y}`;}
        const top=a.y+94, bottom=b.y-end, bend=Math.max(18,(bottom-top)*.55);
        return `M${a.x} ${top} C${a.x} ${top+bend} ${b.x} ${bottom-bend} ${b.x} ${bottom}`;
      };
      const finals=members.filter(member=>member.id!=='change-reader'&&!group.links.some(([from])=>from===member.id));
      for (const [from,to] of [...group.links,...finals.map(member=>[member.id,'answer'])]) {
        const line=svg('path',{d:path(from,to),class:'map-link'});line.dataset.from=from;line.dataset.to=to;art.append(line);
      }
      if (group.sentBack) {
        const [from,to]=group.sentBack.map(id=>place.get(id));
        art.append(svg('path',{class:'map-link sent-back',d:wide?`M${from.x} ${from.y-38} C${from.x} 4 ${to.x} 4 ${to.x} ${to.y-38}`:
          `M${from.x+38} ${from.y} C${width+8} ${from.y} ${width+8} ${to.y} ${to.x+38} ${to.y}`}));
      }
      for (const member of members) {
        const at=place.get(member.id), el=button('',()=>host.choose(member.id)), ring=svg('svg',{viewBox:'0 0 76 76',class:'agent-ring','aria-hidden':'true'});
        ring.append(svg('circle',{cx:38,cy:38,r:35,class:'ring-track'}),svg('circle',{cx:38,cy:38,r:35,class:'ring-arc',pathLength:100}));
        el.dataset.agent=member.id;el.style.left=at.x+'px';el.style.top=at.y+'px';
        add(el,add(node('span','agent-token'),ring,node('span','agent-face'),node('span','agent-badge')),node('strong','',member.name),
          member.id!=='planning'&&member.id!=='verification'?node('span','sr-only',' '+topic(member.task)+' '):null,add(node('small'),node('span','agent-doing'),node('time')),node('small','agent-count'));
        canvas.append(el);
      }
      const goal=button('',()=>onAnswer?.(),'map-answer');goal.style.left=place.get('answer').x+'px';goal.style.top=place.get('answer').y+'px';
      goal.append(node('span','answer-mark','✓'),node('span','','Your answer'));canvas.append(goal);
      clear(host,canvas);
    }
    host.choose=onSelect;
    const byId=new Map(members.map(member=>[member.id,member])), canvas=host.firstElementChild;
    for (const el of canvas.querySelectorAll('[data-agent]')) {
      const member=byId.get(el.dataset.agent), {task}=member, provider=makers[task.provider]?task.provider:'none';
      el.className=`agent-node graph-node workflow-node state-${task.status.replaceAll(' ','-')} phase-${member.phase} by-${provider}${selected===member.id?' chosen':''}`;
      el.setAttribute('aria-pressed',String(selected===member.id));
      const face=el.querySelector('.agent-face');
      if (face.dataset.provider!==provider) {face.dataset.provider=provider;clear(face,logo(provider));}
      el.querySelector('.agent-badge').textContent={done:'✓',issue:'!',held:'Ⅱ'}[member.phase]||'';
      el.querySelector('.agent-doing').textContent=caption(member);el.querySelector('.agent-count').textContent=tokenText(member.tokens);
      const time=el.querySelector('time');
      if (member.phase==='live'&&task.start) {time.dataset.since=task.start;time.textContent=' '+clock(Date.now()/1000-task.start);}
      else {delete time.dataset.since;time.textContent='';}
      // Each pulse is a real signal from the model, so a silent agent also looks silent.
      const signals=task.events.filter(event=>event.event==='progress').length;
      if (member.phase==='live'&&Number(el.dataset.signals||signals)<signals&&!calm())
        el.querySelector('.agent-token').animate([{boxShadow:'0 0 0 0 var(--agent)'},{boxShadow:'0 0 0 16px transparent'}],{duration:1100,easing:'ease-out'});
      el.dataset.signals=signals;
    }
    for (const line of canvas.querySelectorAll('.map-link[data-from]')) {
      const from=byId.get(line.dataset.from), to=byId.get(line.dataset.to);
      const state=to?(to.phase==='live'?'live':to.phase==='done'||to.phase==='issue'&&from.phase==='done'?'done':'idle'):group.ended?'done':'idle';
      if (line.dataset.state===state) continue;
      line.dataset.state=state;canvas.querySelectorAll('.map-parcel').forEach(dot=>{if(dot.owner===line)dot.remove();});
      if (state==='live'&&!calm()) for (let index=0;index<3;index++) {
        const dot=svg('circle',{r:3.5,class:'map-parcel by-'+(from.task.provider||'none')}), move=svg('animateMotion',{dur:'2.4s',begin:-index*.8+'s',repeatCount:'indefinite',path:line.getAttribute('d')});
        dot.owner=line;dot.append(move);line.parentNode.append(dot);
      }
    }
    const answer=canvas.querySelector('.map-answer');answer.classList.toggle('ready',group.ended);answer.disabled=!group.ended||!onAnswer;
  }
  setInterval(()=>{for(const el of document.querySelectorAll('time[data-since]'))el.textContent=' '+clock(Date.now()/1000-Number(el.dataset.since));},1000);

  function linkList(pages) {
    return add(node('ul','link-list'),...pages.map(page=>add(node('li'),safeLink(page,page.replace(/^https?:\/\/(www\.)?/,'')))));
  }
  function agentCard(id,group,{onSelect,onClose,onMore}) {
    const member=group.members.find(item=>item.id===id);
    if (!member) return null;
    const {task,role}=member, others=ids=>group.members.filter(item=>ids.includes(item.id));
    const passes=group.members.filter(item=>item.inputs.includes(id)), result=task.result;
    const close=button('×',onClose,'quiet card-close');close.setAttribute('aria-label','Close agent details');
    const maker=makers[task.provider], state=member.phase==='live'?add(node('p','agent-now'),node('span','',doing(member)),add(node('time'))):node('p','agent-now',
      task.status==='dependency waiting'?'Waiting for '+(others(member.inputs).filter(item=>item.phase!=='done').map(item=>item.name).join(' and ')||'the others'):caption(member));
    if (member.phase==='live'&&task.start) {const time=state.querySelector('time');time.dataset.since=task.start;time.textContent=' '+clock(Date.now()/1000-task.start);}
    const card=add(node('section','agent-card phase-'+member.phase+' by-'+(maker?task.provider:'none')),
      add(node('header'),logo(task.provider),add(node('div','grow'),node('h3','',member.name),
        node('p','muted small',maker?maker+(task.model?', '+task.model:''):'Model not chosen yet')),close),state);
    card.append(node('p','agent-brief',task.objective?shorten(objective(task),260):duties[role]||objective(task)),tokenNote(member)||'');
    const chips=(label,list)=>list.length?add(node('div','agent-flow'),node('span','muted small',label),...list.map(item=>add(button('',()=>onSelect(item.id),'agent-chip'),logo(item.task.provider,'tiny'),node('span','',item.name)))):null;
    add(card,chips('Gets work from',others(member.inputs)),chips('Hands over to',passes));
    const web=task.events.filter(event=>event.event==='web_research').map(event=>event.data);
    const pages=[...new Set(web.flatMap(item=>array(item.pages)))], searches=[...new Set(web.flatMap(item=>array(item.searches)))];
    if (pages.length||searches.length) card.append(add(node('details','agent-more'),node('summary','',[searches.length?searches.length+(searches.length===1?' search':' searches'):'',pages.length?pages.length+(pages.length===1?' page read':' pages read'):''].filter(Boolean).join(', ')),
      searches.length?add(node('ul','link-list'),...searches.map(text=>node('li','',text))):null,pages.length?linkList(pages):null));
    if (result) card.append(add(node('details','agent-more'),node('summary','',role==='Orchestrator'?'The plan':role==='Reviewer'?'The review':'What it delivered'),resultContent(result)));
    if (task.events.length) card.append(button('Technical details',()=>onMore(task),'quiet card-more'));
    return card;
  }

  function resultContent(result) {
    const summary=parseSummary(result);
    const content=node('div','result-content');
    if (summary.plan) {
      for (const task of summary.plan) {
        content.append(add(node('div','result-item'),avatar(task.role,'small'),
          add(node('div','grow'),node('strong','',taskTitle(task)),node('p','',task.objective||'Objective unavailable'),
            array(task.needs).length?node('small','muted','Uses output from '+task.needs.join(', ')):null)));
      }
    } else if (summary.assessments) {
      for (const [criterion,assessment] of Object.entries(summary.assessments)) {
        const resultBox=add(node('article','result-item assessment'),
          add(node('div','grow'),node('strong','',criterion),node('p','',assessment.reason||'')),
          pill(human(assessment.verdict),assessment.verdict==='supported'?'success':'warning'));
        for (const check of array(assessment.checks)) {
          resultBox.append(add(node('div','quote-detail'),node('q','',check.excerpt||''),
            node('p','small',check.evaluation||''),check.handoff?node('small','muted','Source task: '+check.handoff):null));
        }
        content.append(resultBox);
      }
    } else {
      content.append(markdown(summary.text));
    }
    const links=Object.entries(object(result?.links));
    if (links.length) {
      const handoffs=add(node('section','detail-section'),node('h3','','Used upstream results'));
      for (const [task,excerpt] of links) {
        handoffs.append(add(node('div','quote-detail'),node('small','muted',human(task)),node('q','',String(excerpt))));
      }
      content.append(handoffs);
    }
    add(content,textList('Evidence',array(result?.evidence)),textList('Artifacts',array(result?.artifacts)),
      textList('Memory sources',array(result?.sources)),textList('Next actions',array(result?.next_actions)));
    return content;
  }

  function describeEvent(event,tasks=[]){
    const data=event.data||{}, kind=event.event;
    const id=data.task||data.request?.task;
    const task=tasks.find(item=>item.id===id);
    const from=taskTitle(task|| (id?{id,role:data.role||'task'}:null));
    const role=task?.role||data.role||'orchestrator';
    const provider=providerLabels[data.provider||data.request?.provider]||data.provider||'';
    const descriptions={
      plan:()=>({title:'The plan is ready',body:`${array(data).length} ${array(data).length===1?'step':'steps'}.`,role:'planner',category:'plan'}),
      assignment:()=>({title:`${from} received a task`,body:objective(task),role,category:'plan'}),
      routing:()=>({title:`${from} got a model`,body:provider?`${provider}${data.model?', '+data.model:''}.`:'A model was chosen.',role,category:'work'}),
      route_decision:()=>({title:`Why ${from} uses this model`,body:`${data.reason}. ${data.model}, effort ${data.fixed_effort||data.effort||'provider default'}.`,role,category:'work'}),
      dispatch:()=>({title:`${from} started working`,body:objective(task),role,category:'work'}),
      context:()=>({title:`${from} received its material`,body:`${array(data.sources).length} sources included.`,role,category:'handoff'}),
      retrieval:()=>({title:`${from} looked in memory`,body:`${data.records??'An unknown number of'} matching memories found.`,role:'memory',category:'memory'}),
      retained:()=>({title:`${from} saved a memory`,body:`Kept for this ${human(data.scope)}, ${human(data.status||'recorded')}.`,role:'memory',category:'memory'}),
      transport:()=>({title:`${from} ${data.transport==='returned'?'got a reply':'got no reply: '+human(data.transport)}`,body:typeof data.seconds==='number'?`${provider||'The model'} answered after ${span(data.seconds)}.`:`${provider||'The model'} answered.`,role,category:'work'}),
      result:()=>({title:`${from} ${data.validated?'delivered its result':'returned a draft'}`,body:resultPreview(data),role,category:'result'}),
      validation:()=>({title:data.outcome==='validated'?`The reply from ${from} was accepted`:`The reply from ${from} was ${human(data.outcome)}`,body:data.outcome==='validated'?'It has the expected form.':data.reason||`Attempt ${data.attempt||'unknown'}.`,role:'reviewer',category:'review'}),
      verification:()=>({title:'The result was reviewed',body:data.method?human(data.method)+'.':'The review is available.',role:'reviewer',category:'review'}),
      decision:()=>({title:`You ${data.action==='approve'?'approved':data.action==='reject'?'rejected':human(data.action)} the ${human(data.stage)} step`,body:'Your decision was saved.',role:'human',category:'review'}),
      checkpoint:()=>({title:'Progress saved',body:'Work can continue from here.',role:'orchestrator',category:'review'}),
      approval_wait:()=>({title:'Waited for you',body:typeof data.seconds==='number'?`For ${span(data.seconds)}.`:'Agents waited for your answer.',role:'human',category:'review'}),
      quota_wait:()=>({title:`${from} is waiting for allowance`,body:'Work continues when your subscription has room again.',role,category:'work'}),
      quota_resumed:()=>({title:`${from} can continue`,body:'Your subscription has room again.',role,category:'work'}),
      dependency_block:()=>({title:'Work was blocked',body:'An earlier step it needs is missing.',role:'orchestrator',category:'work'}),
      control_signal:()=>({title:`You chose ${human(data.action)}`,body:'Agents were told.',role:'human',category:'work'}),
      failure:()=>({title:`${from} had a problem`,body:data.symptom||human(data.category||'Failure recorded'),role,category:'work'}),
      tool:()=>({title:`${from} used a tool`,body:human(data.name||data.tool||data.action||'Tool'),role,category:'work'}),
      progress:()=>({title:`${from} reported progress`,body:human(data.kind||'update'),role,category:'work'}),
      operator:()=>({title:'You sent a message',body:typeof data==='string'?shorten(data,220):'Message saved.',role:'human',category:'handoff'}),
    };
    const description=descriptions[kind]?.()||{title:human(kind),body:'Technical event.',role,category:'work'};
    return {...description,id,task,at:event.at,kind,seq:event.seq};
  }

  function eventCard(event,tasks,onOpen,{compact=false}={}) {
    const info=describeEvent(event,tasks);
    const content=add(node('div','feed-body'),add(node('div','feed-top'),
      node('strong','',info.title),node('time','muted',shortTime(info.at))),node('p','',info.body));
    if (!compact && event.event==='result' && event.data?.links) {
      const count=Object.keys(event.data.links).length;
      if (count) content.append(node('small','handoff-tag',`Built on ${count} earlier ${count===1?'result':'results'}`));
    }
    const card=button('',()=>onOpen(info.title,event),'feed-card');
    return add(card,face(info.task,info.role),content);
  }

  function activityFeed(events,tasks,onOpen,{maximum=8,agent='',categories=null,reverse=true,compact=false}={}) {
    const meaningful=new Set(['plan','assignment','dispatch','context','retrieval','retained','result','validation','verification','decision','checkpoint','approval_wait','quota_wait','quota_resumed','dependency_block','control_signal','failure','tool','progress','operator','transport']);
    let selected=events.filter(event=>{
      if (!meaningful.has(event.event)) return false;
      const info=describeEvent(event,tasks);
      return (!agent||info.id===agent)&&(!categories||categories.includes(info.category));
    });
    if (reverse) selected=selected.slice().reverse();
    const count=selected.length;
    selected=selected.slice(0,maximum);
    const host=node('div','activity-feed');
    if (!count) host.append(empty('Nothing to show here yet.'));
    for (const event of selected) host.append(eventCard(event,tasks,onOpen,{compact}));
    if (count>selected.length) host.append(node('p','small muted feed-limit',`Showing ${selected.length} of ${count}.`));
    return host;
  }

  function eventDetail(event,tasks,onOpen) {
    const info=describeEvent(event,tasks),data=event.data||{};
    const host=add(node('div','readable-detail'),add(node('div','detail-lead'),face(info.task,info.role),
      heading(info.title,formatTime(info.at))),node('p','detail-copy',info.body));
    if (event.event==='result') host.append(resultContent(data));
    if (event.event==='plan') host.append(resultContent({request:{task:'planning'},summary:JSON.stringify(data)}));
    if (info.task && event.event!=='result') host.append(add(node('div','detail-section'),node('h3','','Task'),node('p','',objective(info.task))));
    add(host,textList('Sources',array(data.sources)),textList('Blocked steps',Object.keys(object(data.blocked))),
      textList('Problems',array(data.errors)),
      factList([['Model',[providerLabels[data.provider]||data.provider,data.confirmed||data.actual_model||data.requested||data.requested_model||data.model].filter(Boolean).join(', ')],
        ['Attempt',data.attempt],['Time',typeof data.seconds==='number'?span(data.seconds):null],['Outcome',data.outcome?human(data.outcome):null]]),
      rawDetails(event));
    return host;
  }

  function taskDetail(task,tasks,onOpen) {
    const title=taskTitle(task),role=task.name?topic(task):roleName(task.role);
    const host=add(node('div','readable-detail'),add(node('div','detail-lead'),face(task,task.role),
      add(node('div','grow'),node('h2','',title),title!==role?node('p','muted small',role):null),statusBadge(task.status)),
      add(node('section','detail-section'),node('h3','',liveStatuses.has(task.status)?'What this agent is working on':'Its task'),node('p','detail-copy',objective(task))));
    const result=task.events.slice().reverse().find(event=>event.event==='result');
    if (result) host.append(add(node('section','detail-section'),node('h3','','What it delivered'),resultContent(result.data)));
    add(host,factList([['Model',[providerLabels[task.provider]||task.provider,task.model].filter(Boolean).join(', ')],
      ['Tokens',task.tokens?.calls?tokenText(task.tokens)+'. '+tokenParts(task.tokens):null],
      ['Time',typeof task.seconds==='number'?span(task.seconds):null],['Attempts',task.attempts],
      ['Started',task.start?formatTime(task.start):null],['Last reply',task.end?formatTime(task.end):null]]),
      textList('Waited for',array(task.needs).map(id=>taskTitle(tasks.find(item=>item.id===id)||{id}))));
    if (task.route) host.append(add(node('details','agent-more'),node('summary','','Why this model was chosen'),factList([['Reason',task.route.reason],
      ['Model level needed / used',task.route?[task.route.target,task.route.capacity].map(x=>['','Economy','Standard','Premium'][x]||'Custom').join(' / '):null],
      ['Effort',task.route?task.route.fixed_effort||task.route.effort||'Provider default':null],
      ['Allowance left then',task.route?.forecast?task.route.forecast.remaining+'% · '+(task.route.forecast.pressure?'reserve limited':'available'):null],
      ['Project history',task.route?.experience?.comparison?'Comparing eligible choices on ordinary work':task.route?.experience?
        task.route.experience.accepted+' accepted out of '+task.route.experience.attempts+' attempts'+(task.route.experience.tokens_per_success?' · '+task.route.experience.tokens_per_success+' tokens per success':''):null],
      ])));
    const history=add(node('section','detail-section'),node('h3','','What happened'),
      activityFeed(task.events,tasks,onOpen,{maximum:8,compact:true}));
    host.append(history,rawDetails(task));
    return host;
  }

  // Force-directed record/concept explorer. Positions are only a layout aid;
  // edges are exact memberships or evidence references from recall results.
  function memoryExplorer(host,rows) {
    if (!rows.length) {clear(host,empty('Nothing in memory matches that. Try another word.'));return;}
    const limit=45, shown=rows.slice(0,limit), nodes=[], edges=[], lookup=new Map(), recordCards=[];
    let narrow=host.clientWidth<620;
    let W=narrow?440:940,H=narrow?580:620;
    function graphNode(id,type,title,extra={}) {
      if (lookup.has(id)) return lookup.get(id);
      const item={id,type,title,edges:[],...extra};
      nodes.push(item);lookup.set(id,item);return item;
    }
    function connectNodes(a,b) {
      if (a.edges.includes(b.id)) return;
      a.edges.push(b.id);b.edges.push(a.id);edges.push({a,b});
    }
    shown.forEach((row,index)=>{
      const record=graphNode(`record:${index}`,'record',shorten(row.content,42),{row,index,label:shorten(row.content.split(/\s+/).slice(0,4).join(' '),26)});
      for (const entity of array(row.entities)) {
        connectNodes(record,graphNode(`entity:${JSON.stringify([entity.kind,entity.name])}`,'entity',entity.name,{kind:entity.kind}));
      }
      for (const ref of array(row.references)) {
        connectNodes(record,graphNode(`evidence:${JSON.stringify([ref.path,ref.sha256])}`,'evidence',ref.path,{ref}));
      }
    });

    const svgEl=(tag,attributes={})=>{
      const el=document.createElementNS('http://www.w3.org/2000/svg',tag);
      for (const [key,value] of Object.entries(attributes)) el.setAttribute(key,String(value));
      return el;
    };
    const stage=node('div','brain-stage');
    const svg=svgEl('svg',{viewBox:`0 0 ${W} ${H}`,class:'brain-svg',role:'group','aria-label':'Interactive memory connections. Select or drag nodes, pan the background and zoom.'});
    const viewport=svgEl('g'),edgeLayer=svgEl('g',{class:'brain-edges'}),nodeLayer=svgEl('g',{class:'brain-nodes'});
    viewport.append(edgeLayer,nodeLayer);svg.append(viewport);stage.append(svg);
    const zoomLevel=node('span','zoom-level','100%');
    const inspector=add(node('aside','brain-inspector'),avatar('memory'),node('h3','','Click a dot to read it'),
      node('p','muted','Lines show what belongs together.'));
    const localSearch=node('input','brain-search');localSearch.type='search';localSearch.placeholder='Find in map';localSearch.setAttribute('aria-label','Find in map');
    const count=node('div','brain-count',`${shown.length} memories, ${nodes.length-shown.length} linked items`);
    const key=add(node('div','brain-legend'),...[["record","Memory"],["entity","Topic"],["evidence","Source file"]].map(([type,text])=>add(node('span'),node('i','legend-dot '+type),node('span','',text))));
    let zoom=1,panX=0,panY=0,selected=null,drag=null,stopped=false,iterations=0;
    const zoomIn=button('+',()=>setZoom(zoom*1.25,W/2,H/2),'brain-control');zoomIn.setAttribute('aria-label','Zoom in');
    const zoomOut=button('−',()=>setZoom(zoom/1.25,W/2,H/2),'brain-control');zoomOut.setAttribute('aria-label','Zoom out');
    const fit=button('Fit',()=>fitGraph(),'brain-control');fit.setAttribute('aria-label','Fit memory graph');
    const expand=button('Expand',()=>{
      const open=graphBox.classList.toggle('expanded');expand.textContent=open?'Close large map':'Expand';expand.setAttribute('aria-expanded',String(open));
      if(open){graphBox.setAttribute('role','dialog');graphBox.setAttribute('aria-modal','true');graphBox.setAttribute('aria-label','Memory map')}
      else {graphBox.removeAttribute('role');graphBox.removeAttribute('aria-modal');graphBox.removeAttribute('aria-label')}
      expand.focus({preventScroll:true});
    },'quiet');expand.setAttribute('aria-expanded','false');
    stage.append(add(node('div','brain-tools'),localSearch,add(node('div','brain-zoom'),zoomOut,zoomLevel,zoomIn,fit)),key,count);
    const graphBox=add(node('section','brain-card'),
      add(node('div','brain-heading'),heading('Memory map'),expand),
      add(node('div','brain-layout'),stage,inspector));
    graphBox.addEventListener('keydown',event=>{
      if(!graphBox.classList.contains('expanded'))return;
      if(event.key==='Escape'){event.stopPropagation();expand.click()}
      if(event.key==='Tab'){
        const controls=[...graphBox.querySelectorAll('button:not(:disabled),input:not(:disabled),[tabindex="0"]')].filter(element=>element.getClientRects().length);
        const first=controls[0],last=controls.at(-1);
        if(event.shiftKey&&document.activeElement===first){event.preventDefault();last?.focus()}
        else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first?.focus()}
      }
    });
    if (rows.length>shown.length) graphBox.append(node('p','small muted',`The map shows the first ${shown.length}. All ${rows.length} are listed below.`));
    const recordSection=add(node('section','memory-records'),heading(rows.length===1?'1 memory found':`${rows.length} memories found`));
    rows.forEach((row,index)=>{
      const detail=node('details','memory-record card');detail.dataset.index=index;
      add(detail,add(node('summary','memory-record-summary'),avatar('memory','small'),
        add(node('div','grow'),node('strong','',shorten(row.content,85)),node('small','muted',human(row.knowledge_type))),pill(human(row.status),row.status==='verified'?'success':'')),
        node('p','memory-body',row.content),factList([['Source',row.source],['Author',row.author],['Project',row.project],['Domain',row.domain],['Validity',row.validity],['Created',row.created],['Confidence',typeof row.confidence==='number'?`${Math.round(row.confidence*100)}%`:null]]),
        textList('Topics',array(row.entities).map(entity=>entity.name)),textList('Source files',array(row.references).map(ref=>ref.path)),rawDetails(row));
      recordCards.push(detail);recordSection.append(detail);
    });
    clear(host,graphBox,recordSection);

    const points=nodes.length;
    nodes.forEach((item,index)=>{
      const angle=index*2.3999632297;
      const radius=Math.min(narrow?175:300,65+Math.sqrt(index)*47);
      item.x=W/2+Math.cos(angle)*radius;item.y=H/2+Math.sin(angle)*radius*(narrow?1.15:.86);item.vx=0;item.vy=0;
      item.radius=item.type==='record'?Math.min(20,10+item.edges.length*1.5):Math.min(13,6+item.edges.length*1.5);
      const group=svgEl('g',{class:`brain-node ${item.type}`,tabindex:0,role:'button','aria-label':`${item.type}: ${item.title}`});
      const circle=svgEl('circle',{r:item.radius,class:'brain-dot'});
      const ring=svgEl('circle',{r:item.radius+5,class:'brain-ring'});
      const hit=svgEl('circle',{r:Math.max(23,item.radius+7),class:'brain-hit'});
      const label=svgEl('text',{y:item.radius+17,class:'brain-label','text-anchor':'middle'});item.labelElement=label;
      group.append(hit,ring,circle,label);const title=svgEl('title');title.textContent=item.title;group.append(title);
      group.addEventListener('keydown',event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();select(item)}});
      group.addEventListener('pointerdown',event=>startDrag(event,item));
      group.addEventListener('pointerenter',()=>highlight(item));group.addEventListener('pointerleave',()=>highlight(selected));
      item.element=group;nodeLayer.append(group);
    });
    for (const edge of edges) {edge.element=svgEl('line',{class:'brain-edge'});edgeLayer.append(edge.element);}

    function updatePositions(){
      for (const item of nodes) {
        item.element.setAttribute('transform',`translate(${item.x} ${item.y})`);
        item.labelElement.textContent=shorten(item.label||item.title,narrow?18:31);
        item.labelElement.setAttribute('text-anchor',item.x<W*.18?'start':item.x>W*.82?'end':'middle');
      }
      for (const edge of edges) {
        for (const [key,value] of [['x1',edge.a.x],['y1',edge.a.y],['x2',edge.b.x],['y2',edge.b.y]]) edge.element.setAttribute(key,value);
      }
    }
    function tick(){
      for (let i=0;i<points;i++) for(let j=i+1;j<points;j++) {
        const a=nodes[i],b=nodes[j],dx=a.x-b.x,dy=a.y-b.y,d2=Math.max(42,dx*dx+dy*dy),force=(narrow?8500:30000)/d2,dist=Math.sqrt(d2);
        const x=dx/dist*force,y=dy/dist*force;a.vx+=x;a.vy+=y;b.vx-=x;b.vy-=y;
      }
      for (const {a,b} of edges) {
        const dx=b.x-a.x,dy=b.y-a.y,dist=Math.max(1,Math.hypot(dx,dy)),force=(dist-(narrow?135:205))*.027;
        const x=dx/dist*force,y=dy/dist*force;a.vx+=x;a.vy+=y;b.vx-=x;b.vy-=y;
      }
      for (const item of nodes) {
        item.vx=(item.vx+(W/2-item.x)*.0015)*.76;item.vy=(item.vy+(H/2-item.y)*.0015)*.76;
        const margin=narrow?48:86;
        item.x=Math.max(margin,Math.min(W-margin,item.x+item.vx));item.y=Math.max(75,Math.min(H-73,item.y+item.vy));
      }
    }
    const iterationsLimit=Math.max(28,Math.min(140,Math.floor(230000/Math.max(1,points*points))));
    function animate(){
      if (stopped||!svg.isConnected) return;
      for(let i=0;i<4 && iterations<iterationsLimit;i++,iterations++)tick();
      updatePositions();if(iterations<iterationsLimit)requestAnimationFrame(animate);else {fitGraph();svg.dataset.layout='settled';}
    }
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) {while(iterations++<iterationsLimit)tick();updatePositions();fitGraph();svg.dataset.layout='settled';}
    else {updatePositions();requestAnimationFrame(animate);}

    function applyView(){viewport.setAttribute('transform',`translate(${panX} ${panY}) scale(${zoom})`);zoomLevel.textContent=Math.round(zoom*100)+'%';}
    function fitGraph(){
      const xs=nodes.map(n=>n.x),ys=nodes.map(n=>n.y),minX=Math.min(...xs),maxX=Math.max(...xs),minY=Math.min(...ys),maxY=Math.max(...ys);
      if(!nodes.length)return;
      zoom=Math.max(.45,Math.min(1.3,W/(maxX-minX+(narrow?118:190)),H/(maxY-minY+150)));
      panX=W/2-(minX+maxX)/2*zoom;panY=H/2-(minY+maxY)/2*zoom;applyView();
    }
    function setZoom(value,x,y){
      const next=Math.max(.45,Math.min(3.5,value));panX=x-(x-panX)*next/zoom;panY=y-(y-panY)*next/zoom;zoom=next;applyView();
    }
    function point(event){const p=new DOMPoint(event.clientX,event.clientY);return p.matrixTransform(svg.getScreenCTM().inverse());}
    svg.addEventListener('wheel',event=>{event.preventDefault();const p=point(event);setZoom(zoom*Math.exp(-event.deltaY*.0015),p.x,p.y);},{passive:false});
    function startDrag(event,item=null){
      if(event.button!==0&&event.pointerType!=='touch')return;
      event.stopPropagation();svg.setPointerCapture(event.pointerId);stopped=true;svg.dataset.layout='settled';
      const p=point(event);drag={item,id:event.pointerId,x:p.x,y:p.y,ox:item?item.x:panX,oy:item?item.y:panY,moved:false};stage.classList.add('dragging');
    }
    svg.addEventListener('pointerdown',event=>startDrag(event));
    svg.addEventListener('pointermove',event=>{
      if(!drag||drag.id!==event.pointerId)return;const p=point(event),dx=p.x-drag.x,dy=p.y-drag.y;
      drag.moved=drag.moved||Math.hypot(dx,dy)>4;
      if(drag.item){drag.item.x=drag.ox+dx/zoom;drag.item.y=drag.oy+dy/zoom;updatePositions();}
      else{panX=drag.ox+dx;panY=drag.oy+dy;applyView();}
    });
    function finishDrag(event){
      if(!drag||drag.id!==event.pointerId)return;
      if (!drag.moved&&event.type==='pointerup')select(drag.item);
      drag=null;stage.classList.remove('dragging');if(svg.hasPointerCapture(event.pointerId))svg.releasePointerCapture(event.pointerId);
    }
    svg.addEventListener('pointerup',finishDrag);svg.addEventListener('pointercancel',finishDrag);
    function highlight(item){
      const query=localSearch.value.trim().toLocaleLowerCase();const adjacent=new Set(item?[item.id,...item.edges]:[]);
      for(const n of nodes){
        const matches=!query||`${n.title} ${n.row?.content||''}`.toLocaleLowerCase().includes(query);
        n.element.classList.toggle('dim',!matches||(!!item&&!adjacent.has(n.id)));
        n.element.classList.toggle('selected',n===selected);
        n.element.classList.toggle('match',!!query&&matches);
      }
      for(const e of edges)e.element.classList.toggle('dim',!!item&&e.a!==item&&e.b!==item);
    }
    function showRecord(item){
      const row=item.row;clear(inspector,add(node('div','detail-lead'),avatar('memory'),heading('Memory',human(row.knowledge_type))),
        pill(human(row.status),row.status==='verified'?'success':''),node('p','memory-body',row.content),
        factList([['Source',row.source],['Author',row.author],['Validity',row.validity]]),
        textList('Topics',array(row.entities).map(e=>e.name)),textList('Source files',array(row.references).map(ref=>ref.path)),
        button('Read all of it',()=>{const detail=recordCards[item.index];detail.open=true;detail.scrollIntoView({block:'nearest'});},'primary'));
    }
    function select(item){
      selected=item;highlight(selected);
      if(!item){clear(inspector,avatar('memory'),node('h3','','Click a dot to read it'),node('p','muted','Lines show what belongs together.'));return;}
      if(item.row){showRecord(item);return;}
      const neighbors=item.edges.map(id=>lookup.get(id)).filter(n=>n.row);
      clear(inspector,avatar(item.type==='evidence'?'reviewer':'memory'),heading(item.title,item.kind?human(item.kind):'Source file'),
        node('p','muted small',`${neighbors.length} ${neighbors.length===1?'memory mentions':'memories mention'} this.`),
        ...neighbors.map(n=>button(shorten(n.row.content,95),()=>select(n),'related-memory')));
      if(item.ref?.sha256)inspector.append(factList([['Fingerprint',item.ref.sha256]]));
    }
    localSearch.addEventListener('input',()=>highlight(selected));
    localSearch.addEventListener('keydown',event=>{if(event.key==='Enter'){event.preventDefault();const term=localSearch.value.trim().toLocaleLowerCase();const match=nodes.find(n=>n.title.toLocaleLowerCase().includes(term));if(match)select(match);}});
    const resize=new ResizeObserver(()=>{
      if(!stage.isConnected){resize.disconnect();return;}
      if(!host.clientWidth||narrow===(host.clientWidth<620))return;
      const previousW=W,previousH=H;narrow=host.clientWidth<620;W=narrow?440:940;H=narrow?580:620;
      stopped=true;svg.setAttribute('viewBox',`0 0 ${W} ${H}`);
      for(const item of nodes){item.x=item.x*W/previousW;item.y=item.y*H/previousH;}
      updatePositions();fitGraph();svg.dataset.layout='settled';
    });
    resize.observe(stage);
  }

  return {roleName,roleTone,avatar,statusName,statusBadge,objective,taskTitle,rawDetails,
    resultContent,resultPreview,describeEvent,eventDetail,eventCard,activityFeed,taskDetail,
    factList,actionFacts,textList,memoryExplorer,shorten,liveStatuses,
    markdown,safeLink,linkList,logo,makers,team,topic,face,countTokens,tokenText,tokenBars,drawMap,agentCard,doing,clock,span};
})();
