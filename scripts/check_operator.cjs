// Offline browser journey. The server supplies a synthetic subscription and transport.
const {chromium}=require(process.cwd()+'/node_modules/playwright');
const assert=require('node:assert/strict');
const key=require('node:fs').readFileSync(0,'utf8');
const base='http://127.0.0.1:18765';
const [provider,planner,mode]=process.argv.slice(2);
const goal=['--goal','--goal-edit','--simple','--auto'].includes(mode);
const staged=['--apply','--reject','--goal-edit'].includes(mode);
const open=async(page,view)=>{await page.click('#more>summary');await page.locator(`[data-view="${view}"]`).click()};
const access=async(page,id)=>{if(!await page.locator('#access').evaluate(el=>el.open))await page.click('#gate');await page.click(id)};
async function automatic(page,dialog,errors){
  // One approval at the start. After that nobody is asked anything.
  const shots=require('node:path').join(__dirname,'../artifacts/v0.2/auto'),chat=page.locator('#chat-content');
  require('node:fs').mkdirSync(shots,{recursive:true});
  await page.press('#message','Enter');
  await dialog.getByText(/^Auto mode: agents test file changes/).waitFor();
  await dialog.screenshot({path:shots+'/approve.png'});
  await dialog.getByRole('button',{name:'Approve and start'}).click();await dialog.waitFor({state:'hidden'});
  await page.locator('#inspector').getByText('Deciding').first().waitFor({timeout:60000});
  await page.screenshot({path:shots+'/deciding.png'});
  let asked=false;const watch=setInterval(()=>page.locator('.card.approval').count().then(n=>{asked=asked||n>0}).catch(()=>{}),200);watch.unref();
  await page.getByRole('button',{name:'Save answer'}).waitFor({timeout:45000});clearInterval(watch);assert(!asked);
  assert.match(await page.locator('#compose-hint').textContent(),/Auto mode is on/);
  await chat.getByText(/decisions made for you/).click();
  const rows=chat.locator('.decision-row');
  await rows.filter({hasText:'The function has no description.'}).waitFor();
  assert(!await page.locator('#inspector .agent-node').filter({hasText:/decision/i}).count());
  await page.screenshot({path:shots+'/decisions.png'});
  await page.setViewportSize({width:390,height:740});
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await rows.last().scrollIntoViewIfNeeded();await page.screenshot({path:shots+'/small.png'});
  await page.setViewportSize({width:1280,height:820});
  await page.emulateMedia({colorScheme:'dark'});await page.screenshot({path:shots+'/dark.png'});
  await rows.last().getByRole('button',{name:'Undo'}).click();
  await page.locator('#confirm-action').click();
  await rows.filter({hasText:'You took this back.'}).waitFor();
  assert.deepEqual(errors,[]);console.log('One approval, orchestrator decisions, no waiting and undo passed');
}
async function simple(page,dialog,errors){
  // Choose a project, type a goal, approve one screen. Everything else is automatic.
  const shots=require('node:path').join(__dirname,'../artifacts/v0.2/start');
  require('node:fs').mkdirSync(shots,{recursive:true});
  const chat=page.locator('#chat-content');
  await page.press('#message','Enter');
  await dialog.getByText(/^Auto mode: agents test file changes/).waitFor();
  await dialog.getByText('Change what agents may do').click();
  await dialog.getByLabel(/^Auto mode/).uncheck();
  await dialog.getByText(/You approve each change before it is saved/).waitFor();
  await dialog.getByText('Change what agents may do').click();
  await dialog.screenshot({path:shots+'/approve.png'});
  await dialog.getByText('Change what agents may do').click();
  assert(await dialog.getByText(/Included allowance only/).isVisible());
  assert(await dialog.getByText(/extra paid usage is turned off/).isVisible());
  // Changing an option withdraws the earlier review.
  const start=dialog.getByRole('button',{name:'Approve and start'});
  await dialog.getByLabel(/Let agents prepare file changes/).uncheck();
  await dialog.getByText(/cannot change files/).waitFor();
  await dialog.getByLabel(/Let agents prepare file changes/).check();
  await dialog.getByText(/You approve each change before it is saved/).waitFor();
  await page.setViewportSize({width:390,height:740});
  assert(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
  await page.setViewportSize({width:1280,height:820});
  await start.click();await dialog.waitFor({state:'hidden'});
  await chat.getByText('Review package downloads').waitFor();
  await chat.getByRole('button',{name:'Approve downloads'}).click();
  await chat.getByText('demo==1.0',{exact:true}).waitFor({state:'attached'});
  await chat.getByRole('button',{name:'Approve downloads'}).click();
  await chat.getByText('Review staged changes').waitFor({timeout:60000});
  await chat.getByText('Waiting for you',{exact:true}).waitFor();
  await page.locator('#inspector .agent-node.phase-held').getByText('Needs your answer').waitFor();
  assert.equal(await page.locator('#map-title').textContent(),'Waiting for you');
  // Text being typed and opened details survive live updates.
  const note=chat.getByLabel('Or tell the agents what to change');
  await chat.getByText('Sandbox output',{exact:true}).click();
  await note.click();await page.keyboard.type('Add a short',{delay:20});
  await page.evaluate(()=>poll(true));
  await page.keyboard.type(' docstring',{delay:20});
  assert.equal(await note.inputValue(),'Add a short docstring');
  assert(await chat.locator('details[open]').filter({hasText:'Sandbox output'}).count());
  await page.screenshot({path:shots+'/changes.png'});
  await chat.getByRole('button',{name:'Ask for changes'}).click();
  await chat.locator('pre.change-diff').filter({hasText:'"""Add two numbers."""'}).first().waitFor({timeout:60000,state:'attached'});
  await chat.getByRole('button',{name:'Approve and apply'}).click();
  await page.getByRole('button',{name:'Save answer'}).waitFor({timeout:45000});
  await chat.getByText('Reviewed answer').waitFor();
  // The living map tells who did what, and a click explains one agent.
  const map=page.locator('#inspector');
  assert.equal(await map.locator('#map-title').textContent(),'Finished');
  const reviewer=map.locator('.agent-node').filter({hasText:'Reviewer'}).last();
  assert.match(await reviewer.getAttribute('class'),/phase-done/);
  await reviewer.click();
  await map.locator('.agent-card header h3').filter({hasText:'Reviewer'}).waitFor();
  assert.match(await map.locator('.agent-card').innerText(),/Gemini, /);
  await page.screenshot({path:shots+'/answer.png'});
  await map.locator('.agent-chip').first().click();
  assert(!/Reviewer/.test(await map.locator('.agent-card header h3').textContent()));
  await page.getByRole('button',{name:'Close agent details'}).click();
  assert.equal(await map.locator('.agent-card').count(),0);
  await page.click('#inspector-toggle');assert(!await map.isVisible());
  await page.click('#inspector-toggle');await map.waitFor();
  // The second goal needs no approval screen.
  await page.click('#new-chat');
  assert.equal(await page.inputValue('#message'),'');
  await page.waitForFunction(()=>document.querySelector('#chat-content .welcome'));
  await page.screenshot({path:shots+'/welcome.png'});
  assert.deepEqual(errors,[]);console.log('Project, prompt, one approval, requested change and reviewed answer passed');
}
(async()=>{
 const browser=await chromium.launch({channel:'msedge',headless:true,args:['--disable-background-networking']});
 try{
  const page=await browser.newPage({viewport:{width:1280,height:820}});
  const errors=[];page.on('pageerror',error=>errors.push(error.message));
  await page.route('**/*',route=>route.request().url().startsWith(base+'/')?route.continue():route.abort());
  await page.goto(base);await page.fill('#key',key);await page.click('#login');
  await page.locator('#operator-button:not([hidden])').waitFor({state:'attached'});
  if(provider==='claude'){
    await open(page,'models');
    await page.locator('#provider-list').getByText('87.5%',{exact:true}).waitFor();
    await page.click('#back-chat');
  }
  if(mode==='--continue-goal'){
    const card=page.locator('.run-card').last();
    await card.getByText('Paused before it was finished').waitFor();
    assert(await card.getByRole('button',{name:'Discard'}).isVisible());
    await card.screenshot({path:require('node:path').join(__dirname,'../artifacts/v0.2/start/continue.png')});
    await card.getByRole('button',{name:'Continue'}).click();
    await page.getByRole('button',{name:'Save answer'}).waitFor();
    assert(!await page.locator('#operator-dialog').isVisible());
    assert.deepEqual(errors,[]);console.log('Interrupted goal continued with remembered access');return;
  }
  if(mode==='--resume-goal'){
    await page.waitForFunction(()=>!document.querySelector('#send').disabled);
    await page.fill('#message','Compare the observations');
    await page.press('#message','Enter');
    await page.getByRole('button',{name:'Save answer'}).last().waitFor();
    await page.getByText('Used project memory',{exact:true}).waitFor();
    assert(!await page.locator('#operator-dialog').isVisible());
    await access(page,'#operator-lock');
    await page.waitForFunction(()=>document.querySelector('#send').disabled);
    assert.deepEqual(errors,[]);console.log('Remembered access, local recall and explicit lock passed');return;
  }
  assert(await page.locator('#send').isDisabled());
  await page.fill('#message',goal?'Compare the observations':'Review these notes');
  const dialog=page.locator('#operator-dialog');
  if(mode==='--simple'){await simple(page,dialog,errors);return}
  if(mode==='--auto'){await automatic(page,dialog,errors);return}
  if(goal){
    await page.press('#message','Enter');
    await dialog.getByText('What you are approving').waitFor();
    await dialog.getByText('Change what agents may do').click();
      await dialog.getByRole('button',{name:'More settings'}).click();
  }else await access(page,'#operator-button');
  const profile=dialog.getByLabel('What agents may do');
  assert.equal(await profile.inputValue(),'research');
  await profile.selectOption('supervised');
  await profile.selectOption('implementation');
  if(staged){
    assert.equal(await dialog.getByLabel('Files agents may change').inputValue(),'.');
  }
  else await profile.selectOption('research');
  await dialog.getByLabel('What this project contains').selectOption('public');
  const count=mode==='--catalog'?5:provider==='claude'?3:4;
  await dialog.getByText(count+' models, 60% left').waitFor();
  await dialog.screenshot({path:require('node:path').join(__dirname,'../artifacts/v0.2/routing/unlock.png')});
  assert(await dialog.getByLabel('Exact model').first().isHidden());
  assert(await dialog.getByLabel(/Most model calls in this project/).isHidden());
  await dialog.getByText('Work until complete').waitFor();
  assert(await dialog.getByLabel(/until I turn agents off/).isChecked());
  if(mode==='--goal'){
    await dialog.getByText('Websites and apps').click();
    assert(!await dialog.getByLabel(/status of desktop control/).isChecked());
    await dialog.getByLabel(/status of desktop control/).check();
    await dialog.getByLabel(/Websites agents may open/).fill('https://docs.example.org/guide');
  }
  await dialog.getByText('Limits and models').click();
  assert(await dialog.getByRole('checkbox',{name:'No limit on the number of model calls'}).isChecked());
  assert(await dialog.getByRole('checkbox',{name:/Pick the best model for each step/}).isChecked());
  assert.equal(await dialog.getByLabel('Exact model').count(),mode==='--catalog'?11:count);
  assert.equal(await dialog.locator('.operator-model input[type=text],.operator-model input:not([type])').count(),0);
  await dialog.getByText('Limits and models').click();
  await page.setViewportSize({width:390,height:740});
  assert(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
  await page.setViewportSize({width:1280,height:820});
  const auto=dialog.getByLabel(/^Auto mode/);if(await auto.isVisible())await auto.uncheck();
  await dialog.getByRole('button',{name:'Continue',exact:true}).click();
  const unlock=dialog.getByRole('button',{name:goal?'Approve and start':'Approve',exact:true});
  await dialog.getByText((mode==='--catalog'?11:count)+' models from').waitFor();
  await dialog.getByText(/remembered until you turn agents off/).waitFor();
  if(mode==='--goal'){
    await dialog.getByText(/may see the status of desktop control/).waitFor();
    await dialog.getByText(/Agents may open https/).waitFor();
  }
  await dialog.getByText('All models and details').click();
  await dialog.getByText(planner+' · Premium · effort high').waitFor();
  if(mode==='--catalog'){
    await dialog.getByText(/added at your request/).waitFor();
    for(const model of ['claude-opus-5-6','claude-sonnet-5-6']){
      await dialog.getByText(new RegExp(model+' · .* · effort low, medium, high, extra')).waitFor();
    }
    for(const model of ['gemini-helium','gemini-4-neon']){
      await dialog.getByText(new RegExp(model+' · .* · effort low, medium, high$')).waitFor();
    }
    assert(await unlock.isDisabled());
    assert.deepEqual(errors,[]);
    console.log('Five Claude models and six Gemini variants verified in review');
    return;
  }
  if(provider==='agy'){
    await dialog.getByText(/gemini-fixture · Standard · effort medium, Extra High/).click();
    await dialog.getByText('gemini-fixture-xhigh',{exact:true}).waitFor();
  }
  assert.equal(await dialog.locator('input[type=number]').count(),0);
  await unlock.waitFor();assert(await unlock.isDisabled());
  await dialog.getByRole('checkbox',{name:/I approve this/}).check();
  await unlock.click();await dialog.waitFor({state:'hidden'});
  await page.waitForFunction(()=>!document.querySelector('#send').disabled);
  if(goal){
    if(staged){
      const chat=page.locator('#chat-content');
      await chat.getByText('Review package downloads').waitFor();
      await chat.getByRole('button',{name:'Approve downloads'}).click();
      await chat.getByText('demo==1.0',{exact:true}).waitFor({state:'attached'});
      await chat.getByRole('button',{name:'Approve downloads'}).click();
      await chat.getByText('Review staged changes').waitFor({timeout:60000});
      await chat.getByText('Automatic repairs · 2').waitFor();
      await chat.getByRole('button',{name:'Approve and apply'}).click();
    }
    await page.getByRole('button',{name:'Save answer'}).waitFor({timeout:45000});
    await page.locator('#chat-content').getByText(/42 units/).waitFor({timeout:45000});
    await page.locator('#chat-content').getByText('Reviewed answer').waitFor();
    if(mode==='--goal'){
      await page.locator('.goal-sources>summary').click();
      await page.getByText('Read the browser',{exact:true}).waitFor();
      await page.getByText('Read the app',{exact:true}).waitFor();
    }
    await open(page,'activity');
    await page.locator('#activity-view .graph-node').filter({hasText:'Collect'}).first().click();
    await page.locator('#event-detail').getByText('Why this model was chosen').click();await page.locator('#event-detail').getByText('Effort',{exact:true}).waitFor();
    assert.deepEqual(errors,[]);console.log('One prompt to reviewed answer and optional interactive activity passed');return;
  }
  assert.equal(await page.inputValue('#message'),'Review these notes');
  await page.click('#compose-more>summary');await page.selectOption('#goal-mode','chat');await page.click('#send');
  await page.locator('#chat-content').getByText(/The fixture observations can be reconciled/).waitFor();
  await open(page,'settings');await page.evaluate(()=>{document.querySelector('#more-settings').open=true});await page.click('#run-project');await page.click('#confirm-action');
  const approval=page.locator('#approval-area');
  await approval.getByText('Waiting for subscription allowance').waitFor();
  assert.equal(await approval.getByText('Update Claude allowance').count(),0);
  await approval.getByText('Is this plan right?').waitFor();
  await access(page,'#operator-lock');
  await page.waitForFunction(()=>document.querySelector('#gate').textContent.includes('Agents off'));
  assert(await approval.getByRole('button',{name:'Approve',exact:true}).isDisabled());
  await access(page,'#operator-button');
  await dialog.getByRole('button',{name:'Continue',exact:true}).click();
  await dialog.getByRole('checkbox',{name:/I approve this/}).check();
  assert(await unlock.isEnabled());await unlock.click();await dialog.waitFor({state:'hidden'});
  for(const stage of ['plan','judgment','accept']){
   if(stage==='judgment'&&staged){
    await approval.getByText('Review package downloads').waitFor();
    await approval.getByText('1 declared package').click();
    await approval.getByText('demo==9.0',{exact:true}).waitFor();
    await approval.getByRole('button',{name:'Approve downloads'}).click();
    await approval.getByText('demo==1.0',{exact:true}).waitFor({state:'attached'});
    await approval.getByText('1 declared package').click();
    await approval.getByText('demo==1.0',{exact:true}).waitFor();
    await approval.getByRole('button',{name:'Approve downloads'}).click();
    await approval.getByText('Review staged changes').waitFor({timeout:45000});
    await approval.getByText('Automatic repairs · 2').waitFor();
    await approval.getByText('Repair escalation · gemini-flash-fixture → '+planner+' · high').waitFor();
    assert.match(await approval.innerText(),/pytest passed · 1 test run/);
    await approval.getByText('Installed packages').click();
    assert((await approval.innerText()).includes('leaf==1.0'));
    await approval.getByText('Sandbox output',{exact:true}).click();
    await approval.getByText(/1 passed in/).first().waitFor();
    assert((await approval.locator('.approval > pre.change-diff').first().innerText()).includes('+def add(a,b): return a+b'));
    await approval.getByRole('button',{name:mode==='--apply'?'Approve and apply':'Reject changes'}).click();
   }
   await approval.getByText({plan:'Is this plan right?',judgment:'Your judgment is needed',accept:'Do you accept the result?'}[stage]).waitFor();
   await approval.getByRole('button',{name:'Approve',exact:true}).click();
  }
  await page.locator('#activity-summary h2').getByText('Finished').waitFor();
  await page.getByText('More numbers').click();
  await page.locator('.mission').getByText('How the work is organised').waitFor();
  await page.locator('#activity-view .graph-node').filter({hasText:'Collect'}).first().click();
  const detail=page.locator('#event-detail');
  await detail.getByText('Why this model was chosen').click();await detail.getByText('Effort',{exact:true}).waitFor();
  assert((await detail.textContent()).includes(staged?'Premium / Premium':'Economy / Economy'));
  assert((await detail.textContent()).includes(staged?'Repair escalation after failed checks':'Focused assignment'));
  await page.getByRole('button',{name:'Close activity details'}).click();
  await open(page,'models');
  await page.click('#model-settings>summary');
  await page.getByText('What this project has learned (4 steps)').click({timeout:12000}).catch(async error=>{
    console.log(await page.locator('#routing-card').innerText(),errors);throw error;
  });
  const highEffort=page.locator('#routing-card').getByText(planner+' · high',{exact:true});
  await highEffort.first().waitFor();
  assert.equal(await highEffort.count(),staged?2:1);
  if(provider==='claude'){
    const card=page.locator('#provider-list .provider').filter({hasText:'Claude Code'});
    await card.getByText('60%',{exact:true}).waitFor();
    await card.getByText('87.5%',{exact:true}).waitFor();
    assert.equal(await page.locator('#model-list .model-group').filter({hasText:'Claude Code'}).locator('.model-row').count(),3);
    assert(!(await card.textContent()).includes('fake@'));
  }
  assert.equal(await page.getByText('166 tokens per accepted step',{exact:true}).count(),4);
  await page.locator('#routing-card details').screenshot({path:require('node:path').join(__dirname,'../artifacts/v0.2/routing/learning.png')});
  const strategy=page.locator('#strategy-card');
  const registry=page.locator('#capability-card');
  await registry.getByText('Skills and tools').waitFor();
  await registry.getByText('playwright: off').waitFor();
  await registry.getByText('12 built-in skills').click();
  await registry.getByText(/Isolate the smallest failing case/).waitFor();
  assert.equal(await strategy.getByLabel('Work style').inputValue(),'balanced');
  assert.equal(await strategy.locator('label').filter({hasText:/^Plan/}).locator('select').inputValue(),'recommended');
  await strategy.getByText(/No proven plan yet/).waitFor();
  await strategy.locator('label').filter({hasText:/^Plan/}).locator('select').selectOption({index:1});
  await strategy.locator('label').filter({hasText:/^Do first/}).locator('select').selectOption('collect');
  await strategy.getByLabel('Work style').selectOption('conserve');
  await strategy.getByText('Save work style').click();
  await page.getByText('Saved for new goals.').waitFor();
  await page.setViewportSize({width:390,height:740});
  assert(await strategy.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
  await page.setViewportSize({width:1280,height:820});
  await strategy.screenshot({path:require('node:path').join(__dirname,'../artifacts/v0.2/routing/workflow.png')});
  await open(page,'settings');await page.evaluate(()=>{document.querySelector('#more-settings').open=true});await page.click('#run-project');await page.click('#confirm-action');
  await approval.getByText('Is this plan right?').waitFor();
  await page.locator('.mission').getByText(/Reused plan/).waitFor({state:'attached'});
  await approval.getByRole('button',{name:'Reject',exact:true}).click();
  await page.locator('#activity-summary h2').getByText('Stopped').waitFor();
  await access(page,'#operator-lock');await page.waitForFunction(()=>document.querySelector('#gate').textContent.includes('Agents off'));
  assert.deepEqual(errors,[]);console.log('Offline tiered routing, effort display, mobile dialog, quota wait, automatic resume, approvals, persistent reopen and lock passed');
 }finally{await browser.close()}
})().catch(error=>{console.error(error);process.exitCode=1});
