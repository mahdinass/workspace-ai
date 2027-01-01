// Offline browser journey through a discussion, its plan and the goal that follows.
const {chromium}=require(process.cwd()+'/node_modules/playwright');
const assert=require('node:assert/strict'),path=require('node:path'),fs=require('node:fs');
const {key,plugin}=JSON.parse(fs.readFileSync(0,'utf8')),base='http://127.0.0.1:18766',shots=path.join(__dirname,'../artifacts/v0.2/rooms');
fs.mkdirSync(shots,{recursive:true});
(async()=>{
 const browser=await chromium.launch({channel:'msedge',headless:true,args:['--disable-background-networking']});
 const page=await browser.newPage({viewport:{width:1280,height:820},deviceScaleFactor:2}),errors=[];
 page.on('pageerror',error=>errors.push(error.message));page.setDefaultTimeout(20000);
 // Windows alerts are recorded instead of shown.
 await page.addInitScript(()=>{window.alerted=[];window.Notification=class{static permission='granted';constructor(title,more){window.alerted.push({title,...more});window.lastAlert=this}close(){}}});
 await page.route('**/*',route=>route.request().url().startsWith(base+'/')?route.continue():route.abort());
 const shot=async name=>{await page.waitForTimeout(400);
  // Neither the page nor the chat list may slide out of place.
  assert.deepEqual(await page.evaluate(()=>[document.scrollingElement.scrollTop,document.getElementById('app').scrollTop,document.getElementById('history').scrollLeft,document.body.scrollTop]),[0,0,0,0],name);
  await page.screenshot({path:path.join(shots,name+'.png')})};
 const chat=page.locator('#chat-content'),said=chat.locator('.room-message:not(.room-plan)'),dialog=page.locator('#operator-dialog');
 try{
  await page.goto(base);await page.fill('#key',key);await page.click('#login');await page.locator('#app').waitFor();
  await page.getByText('What should we get done?').waitFor();await shot('1-new-chat');
  // The owner connects a plugin and chooses its tools.
  const connect=page.locator('#plugin-dialog');
  await page.click('#more>summary');await page.locator('[data-view="settings"]').click();
  await page.getByRole('button',{name:'Add plugin'}).click();await connect.locator('input').nth(0).fill('Tides');await connect.locator('input').nth(1).fill('no-such-program-here');
  await connect.getByRole('button',{name:'Look at its tools'}).click();await page.getByText('The plugin did not answer').waitFor();
  // A key is typed into a hidden field, and a refused key is explained.
  await connect.getByText('This plugin needs a key',{exact:true}).click();assert.equal(await connect.getByLabel('The key',{exact:true}).getAttribute('type'),'password');
  await connect.getByLabel('Name of the key').fill('not a name');await connect.getByLabel('The key',{exact:true}).fill('fixture');await connect.getByRole('button',{name:'Look at its tools'}).click();
  await page.getByText('Type the name of the key').waitFor();await shot('12a-plugin-key');await connect.getByLabel('Name of the key').fill('');await connect.getByLabel('The key',{exact:true}).fill('');
  await connect.locator('input').nth(1).fill(plugin);await connect.getByRole('button',{name:'Look at its tools'}).click();
  await connect.locator('.plugin-tool').nth(1).waitFor();assert.deepEqual(await connect.locator('.plugin-tool input').evaluateAll(all=>all.map(x=>x.checked)),[true,false]);await shot('12-plugin-tools');
  await connect.getByRole('button',{name:'Add plugin'}).click();await connect.waitFor({state:'hidden'});
  await page.locator('.plugin-list').getByText('1 tool: tides').waitFor();await shot('13-settings');
  // Instructions, skills and connected apps each have a card. Every app starts off.
  const choice=page.locator('#choice-dialog'),picks=choice.locator('.plugin-tool'),states=()=>picks.locator('input').evaluateAll(all=>all.map(x=>x.checked));
  await page.getByRole('button',{name:'Write them'}).click();await page.getByLabel('Your instructions').fill('Answer in simple English.');await shot('13b-instructions');await page.click('#confirm-action');
  await page.locator('.setting').getByText('Answer in simple English.').waitFor();
  await page.getByRole('button',{name:'Choose skills'}).click();await picks.nth(1).waitFor();assert.deepEqual(await states(),[false,true]);await shot('13c-skills');await choice.getByLabel('Close').click();
  await page.getByRole('button',{name:'Choose apps'}).click();await picks.nth(1).waitFor();assert.deepEqual(await states(),[false,false,false]);
  await picks.filter({hasText:'Agents switch on'}).locator('input').check();await page.locator('.setting').getByText('Agents switch on the apps they need.').waitFor({state:'attached'});await picks.filter({hasText:'Agents switch on'}).locator('input').uncheck();
  await picks.filter({hasText:'Gmail'}).locator('input').check();await shot('13d-apps');await choice.getByLabel('Close').click();await page.locator('.setting').getByText('Gmail in ChatGPT').waitFor();
  await page.getByRole('button',{name:'Choose apps'}).click();await picks.nth(1).waitFor();assert.deepEqual(await states(),[false,true,false]);
  await picks.filter({hasText:'Gmail'}).locator('input').uncheck();await choice.getByLabel('Close').click();await page.locator('.setting').getByText('All are off in this project').waitFor();await shot('13e-settings');
  await page.getByRole('button',{name:'Sign in to a site'}).click();await page.getByText('Sign in there yourself').waitFor();await shot('13a-site');
  await page.getByLabel('Address of the sign-in page').fill('http://127.0.0.1/');await page.click('#confirm-action');await page.getByText('Use a full https address').first().waitFor();
  await page.click('#back-chat');
  await page.locator('.mode-card').filter({hasText:'Discussion'}).click();
  await page.getByText('What should we talk about?').waitFor();
  assert.equal(await page.locator('.mode-card[aria-pressed=true]').textContent().then(t=>t.startsWith('Discussion')),true);
  await shot('2-new-discussion');
  // The project brief can stay out of this chat, from the first message on.
  const brief=page.locator('#use-brief');assert.equal(await brief.isChecked(),true);await brief.uncheck();assert.equal(await brief.isChecked(),false);await shot('21-brief-off');
  // A picture from this computer is copied into the project. A wrong kind of file is refused in plain words.
  const files=page.locator('#attachment-files'),picture={name:'sketch.png',mimeType:'image/png',buffer:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+T9ZkAAAAASUVORK5CYII=','base64')};
  const attachCheck=async()=>{
    await page.click('#compose-more>summary');await page.click('#attach-file');await shot('23-attach');
    await files.setInputFiles({name:'old.doc',mimeType:'application/msword',buffer:Buffer.from('x')});await page.locator('#attachment-error').getByText('cannot be read yet').waitFor();
    await files.setInputFiles(picture);await page.locator('#attachment-dialog').waitFor({state:'hidden'});
    const chip=page.locator('#attachments').getByRole('button',{name:'attachments/sketch.png'});await chip.waitFor();await shot('24-attached');await chip.click();
    const drop=await page.evaluateHandle(()=>{const d=new DataTransfer();d.items.add(new File(['Wind ruins the audio.'],'field.md',{type:'text/markdown'}));return d});
    await page.dispatchEvent('#composer','drop',{dataTransfer:drop});const note=page.locator('#attachments').getByRole('button',{name:'attachments/field.md'});await note.waitFor();await note.click();
    assert.equal(await page.locator('#compose-more').getAttribute('open'),null);
  };
  await attachCheck();      // Works before agents are on.
  await page.fill('#message','I want an app for field notes that people really use. Ideas?');await page.press('#message','Enter');
  // One switch lets agents add plugins themselves. The screen says what that exposes.
  const approve=dialog.getByRole('button',{name:'Approve and start'}),full=dialog.getByLabel(/^Full autonomy/);
  await approve.and(page.locator(':enabled')).waitFor({timeout:30000});assert.equal(await full.isChecked(),false);
  assert.equal(await dialog.getByText('Plugins are saved in the project folder').count(),0);
  await full.check();await dialog.getByText('Plugins are saved in the project folder').waitFor();await approve.and(page.locator(':enabled')).waitFor();await shot('19-full-autonomy');
  await approve.click();await dialog.waitFor({state:'hidden'});
  await chat.getByText(/is thinking/).waitFor();await said.nth(1).waitFor();await shot('3-talking');
  assert(await page.locator('#stop-goal').isVisible());assert(!await page.locator('#inspector').isVisible());
  await chat.getByText(/helper is looking this up/).waitFor();await shot('14-helper');
  await chat.getByText('A download was blocked. field-forms 1.0 looks malicious').waitFor();await shot('20-blocked');
  // The owner joins in without waiting for a pause.
  await page.fill('#message','Claude, keep the first version really small please.');await page.press('#message','Enter');
  await chat.locator('.message.operator').nth(1).waitFor();
  await chat.getByRole('button',{name:'Make a plan'}).waitFor({timeout:40000});await shot('4-pause');
  assert.deepEqual((await said.locator('.room-name strong').allTextContents()).slice(0,3),['ChatGPT','Claude','Gemini']);
  assert(!(await chat.textContent()).includes('NEXT:'));
  // The talk ends with a conclusion. The chat keeps the brief out and shows what it used.
  const conclusion=chat.locator('.room-answer');assert.equal(await conclusion.count(),1);await conclusion.getByText('Build the photo-first app').waitFor();
  await chat.locator('.chat-tokens').getByText(/^[\d,]+ tokens used in this chat$/).waitFor();assert.equal(await brief.isChecked(),false);
  await conclusion.scrollIntoViewIfNeeded();await shot('22-conclusion');
  await brief.check();await page.waitForTimeout(1500);assert.equal(await brief.isChecked(),true);await brief.uncheck();
  assert.equal(await page.locator('#history button.selected .chat-kind').count(),1);
  // A helper answered with the plugin. Its line opens.
  const helper=chat.locator('.room-helper').first();await helper.locator('summary').click();
  await helper.getByText('Used: Forms (blocked) and Tides').waitFor();await helper.getByText('Does not open: https://notes.example/gone').waitFor();assert.equal(await helper.getByText('No opened page is on record').count(),0);await shot('15-helper-open');await helper.locator('summary').click();
  // One message: options by click, pin, rate and reply.
  const one=said.nth(1);await one.locator('.prose').click();assert(await one.evaluate(el=>el.classList.contains('picked')));
  await one.getByRole('button',{name:'Good point'}).click();await one.locator('.message-marks').waitFor();
  await one.getByRole('button',{name:'Pin',exact:true}).click();await chat.locator('.pinned').waitFor();
  assert.equal(await one.getByRole('button',{name:'Good point'}).getAttribute('aria-pressed'),'true');
  await one.getByRole('button',{name:'Reply'}).click();await page.locator('#reply-to').getByText('Reply to Claude').waitFor();await shot('16-message-options');
  const spoken=await said.count();await page.fill('#message','What would the smallest version look like?');await page.press('#message','Enter');
  await chat.locator('.message.operator .reply-quote').waitFor();assert(!await page.locator('#reply-to').isVisible());
  await said.nth(spoken).waitFor();assert.equal(await said.nth(spoken).locator('.room-name strong').textContent(),'Claude');
  await chat.getByRole('button',{name:'Make a plan'}).waitFor({timeout:40000});await chat.locator('.pinned summary').click();await shot('17-reply-and-pin');
  const wide=()=>page.locator('#chat-scroll').evaluate(el=>el.scrollWidth>el.clientWidth+1||[...el.querySelectorAll('.message')].some(m=>m.getBoundingClientRect().right>innerWidth+1));assert(!await wide());
  await chat.locator('.pinned>button').click();await page.waitForTimeout(100);assert(await one.evaluate(el=>el.classList.contains('found')));
  const before=await said.count();
  await chat.getByRole('button',{name:'Keep talking'}).click();await said.nth(before).waitFor();
  await page.click('#stop-goal');await chat.getByRole('button',{name:'Make a plan'}).click();
  await chat.locator('.room-plan').waitFor();await chat.getByRole('button',{name:'Start this goal'}).waitFor();await shot('5-plan');
  await page.setViewportSize({width:390,height:740});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));assert(!await wide());await shot('6-small');
  await page.setViewportSize({width:1280,height:820});await page.evaluate(()=>{document.documentElement.dataset.theme='dark'});await shot('7-dark');
  await page.evaluate(()=>{document.documentElement.dataset.theme='light'});
  // Other pages show the participants, not an invented workflow.
  await page.click('#more>summary');await page.locator('[data-view="models"]').click();
  await page.locator('#usage-agents .token-row').first().waitFor();assert(!(await page.textContent('#usage-agents')).includes('Orchestrator'));await shot('8-usage');
  await page.click('#more>summary');await page.locator('[data-view="activity"]').click();await page.locator('#activity-view').waitFor();await page.waitForTimeout(300);await shot('9-activity');
  await page.click('#back-chat');
  await chat.getByRole('button',{name:'Start this goal'}).click();
  await chat.getByText('Start the plan: Photo-first field notes').waitFor();await page.locator('#inspector').waitFor();
  await page.getByRole('button',{name:'Save answer'}).waitFor({timeout:40000});await shot('10-goal');
  assert.equal(await page.locator('#chat-mode [data-mode=goal]').getAttribute('aria-pressed'),'true');
  // A second chat in the same project: a goal that begins with a discussion.
  await page.click('#new-chat');await page.getByText('What should we get done?').waitFor();
  await page.click('#compose-more>summary');await page.selectOption('#goal-mode','discuss');
  await page.evaluate(()=>{document.hasFocus=()=>false});     // The owner looks at something else.
  await page.fill('#message','Build the field notes app');await page.press('#message','Enter');
  await chat.locator('.room-plan').waitFor({timeout:40000});await page.locator('#inspector').waitFor({timeout:20000});
  assert.equal(await page.locator('#compose-more').getAttribute('open'),null);await shot('11-goal-after-talk');
  await page.getByRole('button',{name:'Save answer'}).waitFor({timeout:40000});
  // An alert says that the goal is done, once, and leads to its chat.
  await page.waitForFunction(()=>window.alerted.some(a=>a.title==='Goal finished'&&a.body==='Build the field notes app'),null,{timeout:10000});
  assert.equal(await page.title(),'● Goal finished');assert.equal(await page.evaluate(()=>new Set(window.alerted.map(a=>a.tag)).size===window.alerted.length),true);
  const row=page.locator('#history .chat-row'),name=()=>page.locator('#history .selected .chat-name').textContent();assert.equal(await row.count(),2);
  await row.nth(1).locator('.chat-open').click();await page.evaluate(()=>{window.lastAlert.onclick();document.hasFocus=()=>true;window.dispatchEvent(new Event('focus'))});
  await page.waitForFunction(()=>document.querySelector('#history .selected .chat-name').textContent==='Build the field notes app');assert.equal(await page.title(),'Workspace AI');
  // Search looks inside the messages and goes to the place.
  const search=page.locator('#chat-search');await search.fill('smallest VERSION look');await page.locator('#history .found').waitFor();assert.equal(await page.locator('#history .found').count(),1);
  await shot('25-search');await page.locator('#history .found').click();await chat.locator('.found').getByText('What would the smallest version').waitFor();assert.equal(await search.inputValue(),'');
  await search.fill('zebra');await page.getByText('No chat has these words.').waitFor();await search.press('Escape');await row.nth(1).waitFor();
  // Rename, delete, undo and bring back.
  await row.nth(1).hover();await row.nth(1).locator('.chat-more').click();await page.locator('#confirm-dialog').getByLabel('Name').fill('Field notes app');await shot('26-chat-options');
  await page.click('#confirm-action');await page.waitForFunction(()=>document.querySelector('#history .selected .chat-name').textContent==='Field notes app');
  const drop=async()=>{await row.nth(1).hover();await row.nth(1).locator('.chat-more').click();await page.getByRole('button',{name:'Delete chat'}).click();await page.locator('#notice').getByText('is deleted').waitFor();assert.equal(await row.count(),1)};
  await drop();await shot('27-deleted');await page.locator('#notice').getByRole('button',{name:'Undo'}).click();await row.nth(1).waitFor();assert.equal(await name(),'Field notes app');
  await drop();await page.click('#more>summary');await page.locator('[data-view="settings"]').click();await page.locator('#more-settings>summary').click();await page.click('#deleted-chats');
  await choice.getByRole('button',{name:'Bring back'}).click();await row.nth(1).waitFor({state:'attached'});await choice.getByLabel('Close').click();
  // A schedule from the message box. Settings shows, changes, pauses and removes it.
  await page.click('#back-chat');await page.fill('#message','Look for new papers about field notes');await page.click('#compose-more>summary');await page.click('#plan-ahead');
  const plan=page.locator('#confirm-dialog');assert.equal(await plan.getByLabel('What should happen').inputValue(),'Look for new papers about field notes');await shot('28-schedule');
  await page.click('#confirm-action');await page.locator('#notice').getByText('Every Monday at 08:00').waitFor();assert.equal(await page.inputValue('#message'),'');
  await page.click('#more>summary');await page.locator('[data-view="settings"]').click();const planned=page.locator('.setting').filter({hasText:'Scheduled goals'});
  await planned.getByText(/Every Monday at 08:00\. Next: /).waitFor();await planned.scrollIntoViewIfNeeded();await shot('29-schedules');
  await planned.getByRole('button',{name:'Change'}).click();await plan.getByLabel('How often').selectOption('month');await plan.getByLabel(/^Day/).selectOption('15');await plan.getByLabel('What should happen').fill(' ');
  await page.click('#confirm-action');await page.locator('#notice').getByText('Say what should be done').waitFor();assert.equal(await plan.getByLabel(/^Day/).inputValue(),'15');
  await plan.getByLabel('What should happen').fill('Sum up the week');await page.click('#confirm-action');await planned.getByText(/Day 15 of every month at 08:00/).waitFor();
  await planned.getByRole('button',{name:'Pause'}).click();await planned.getByText('Paused.').waitFor();await planned.getByRole('button',{name:'Remove'}).click();await page.click('#confirm-action');await planned.locator('li').waitFor({state:'detached'});
  const bell=page.locator('.setting').filter({hasText:'Alerts'});await bell.getByRole('button',{name:'Turn off'}).click();await bell.getByText('Off.').waitFor();await bell.getByRole('button',{name:'Turn on'}).click();await bell.getByText('You get a message').waitFor();
  await page.setViewportSize({width:390,height:740});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));await shot('30-settings-small');
  assert.deepEqual(errors,[]);console.log('Plugin, full autonomy, discussion, helper, message options, plan, goal, alerts, chat search, deleting and schedules passed');
 }catch(error){await shot('failed');console.log(errors,await page.textContent('#notice'));throw error}finally{await browser.close()}
})().catch(error=>{console.error(error);process.exit(1)});
