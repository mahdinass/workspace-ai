"""Dashboard owner-release journeys using native-status and transport fixtures."""
import time
import json

import pytest
from fastapi.testclient import TestClient

from workspace_ai import console, control, providers
from workspace_ai.approvals import revoke
from workspace_ai.control import Controller, Stop, Store
from test_controller import wait
from test_workspace import FixturePolicy, manifest, prepare
from workspace_ai.config import Manifest


def test_dashboard_owner_release(tmp_path, monkeypatch):
    prepared = prepare(tmp_path, monkeypatch.setattr)
    ctl = Controller(prepared.store)
    account = ['fixture-account']
    quota = [60]
    dispatched = []

    def status(name, *, binding=False):
        assert binding and name == 'agy'
        return dict(account=account[0], version='fixture', signed_in=True,
                    included_usage_only=True, models=['gemini-fixture'], quota=(quota[0],time.time()+3600))

    def transport(self, args, data, event):
        assert self.authorize(self.req, self.session) and not self.cancel.is_set()
        dispatched.append(self.req.task)
        return FixturePolicy(tmp_path).transport(self.req)(args,data,event)

    monkeypatch.setattr(providers, 'inspect_provider', status)
    monkeypatch.setattr(providers.Transport, '__call__', transport)
    monkeypatch.setattr(providers, 'absolute', lambda _: (_ for _ in ()).throw(AssertionError('Native call prohibited')))
    project='fixture-demo'
    payload=dict(project=project,sensitivity='public',budget=8,routes=[dict(provider='agy',model='gemini-fixture')])
    base=f'http://127.0.0.1:{console.PORT}'

    def client(controller):
        return TestClient(console.application('fixture',controller,operator_reader=status),base_url=base,
                          headers={'Authorization':'Bearer fixture'})

    def call(c,op,**kwargs):
        response=c.post('/command',json=dict(op=op,**kwargs))
        assert response.status_code==200,response.text
        return response.json()

    def review(c):
        return call(c,'operator_prepare',**payload)

    def unlock(c,draft,approved=False):
        return call(c,'operator_unlock',project=project,token=draft['token'],approved=approved)

    def accessible(c):
        return c.get('/operations',params={'pid':project}).json()['access']['routes']

    with client(ctl) as c:
        assert not accessible(c)
        assert c.post('/command',json=dict(op='start',project=project)).status_code==403
        assert c.post('/command',headers={'Authorization':'Bearer wrong'},json=dict(op='operator_prepare',**payload)).status_code==401
        assert call(c,'operator_discover',project=project,provider='agy')['models']==['gemini-fixture']
        first=review(c)
        assert set(first['missing'])=={'project/'+project,'model/agy/gemini-fixture','subscription/agy'}
        assert c.post('/command',json=dict(op='operator_unlock',project=project,token=first['token'],approved=False)).status_code==422
        assert not accessible(c) and not dispatched
        assert unlock(c,review(c),True)['unlocked']
        assert accessible(c) and not dispatched
        assert c.get('/status').json()['execution'].startswith('supervised')
        conversation=call(c,'new_conversation',project=project,title='Fixture test')['id']
        result=call(c,'chat',project=project,conversation=conversation,message='Review these notes')
        assert result['answer'] and dispatched==['coordinator']
        run=call(c,'start',project=project,conversation=conversation)['run']
        stage=wait(ctl,run)[2]
        assert stage['stage']=='plan'
        assert c.post('/command',json=dict(op='control',run=run,action='approve',ticket='wrong')).status_code==403
        call(c,'operator_lock')
        assert not accessible(c)
        assert c.get('/status').json()['execution']=='locked'
        assert c.post('/command',json=dict(op='control',run=run,action='approve',ticket=stage['ticket'])).status_code==403
        assert not any(event['event']=='decision' for event in ctl.store.events(run))
        same=review(c)
        assert same['missing']==[]
        unlock(c,same)
        for expected in ('plan','judgment','accept'):
            stage=wait(ctl,run)[2]
            assert stage['stage']==expected,ctl.store.events(run)
            call(c,'control',run=run,action='approve',ticket=stage['ticket'])
        assert wait(ctl,run)[1]=='accepted'
        assert 'collect' in dispatched and 'verification' in dispatched
        call(c,'operator_lock')
        assert not accessible(c)

    restarted=Controller(Store(tmp_path))
    with client(restarted) as c:
        assert not accessible(c)
        assert review(c)['missing']==[]
        unlock(c,review(c))
        assert accessible(c)
        call(c,'operator_lock')
        payload['budget']=7
        changed=review(c)
        assert changed['missing']==['project/'+project]
        account[0]='different-fixture-account'
        assert c.post('/command',json=dict(op='operator_unlock',project=project,token=changed['token'],approved=True)).status_code==422
        account[0]='fixture-account'
        unlock(c,review(c),True)
        revoke(restarted.store.ledger,'subscription/agy')
        assert not accessible(c)
        draft=review(c)
        assert draft['missing']==['subscription/agy']
        unlock(c,draft,True)
        stop=Stop()
        restarted.active['synthetic-active']=stop
        assert call(c,'operator_lock')=={'unlocked':False}
        assert stop.cancel.is_set() and not accessible(c)
        del restarted.active['synthetic-active']

        payload['budget']='unlimited'
        draft=review(c)
        assert draft['unlimited_project'] and draft['limits']['project_runs']==16
        assert draft['missing']==['project/'+project]
        unlock(c,draft,True)
        assert c.get('/operations',params={'pid':project}).json()['operator']['profile']['unlimited_project'] is True
        # Continue using the project beyond its original cumulative cap.
        for i in range(17):
            call(c,'chat',project=project,message=f'Review synthetic observation {i}')
        run=call(c,'start',project=project)['run']
        for expected in ('plan','judgment','accept'):
            stage=wait(restarted,run)[2]
            assert stage['stage']==expected,restarted.store.events(run)
            call(c,'control',run=run,action='approve',ticket=stage['ticket'])
        assert wait(restarted,run)[1]=='accepted'
        transport_events=[event['data'] for event in restarted.store.events(run) if event['event']=='transport']
        assert all(event['remaining_project'] is None and event['remaining_workflow']>=0 for event in transport_events)
        approval=restarted.policy.approval
        limits=restarted.policy.limits
        with restarted.store.ledger.transaction() as db:
            used=db.execute('SELECT count(*) FROM calls WHERE run=?',(run,)).fetchone()[0]
            for i in range(limits.project_runs-used):
                db.execute('INSERT INTO calls(run,task,provider,ts) VALUES(?,?,?,?)',(run,f'fixture-{i}','agy',time.time()))
            with pytest.raises(BlockingIOError):
                restarted.store.capacity(db,run,'extra','agy',limits,approval=approval)
        quota[0]=0
        before=len(dispatched)
        assert c.post('/command',json=dict(op='chat',project=project,message='No remaining allowance')).status_code==403
        assert len(dispatched)==before
        quota[0]=60
        call(c,'operator_lock')

    with client(Controller(Store(tmp_path))) as c:
        draft=review(c)
        assert draft['unlimited_project'] and draft['missing']==[]
        unlock(c,draft)
        assert accessible(c)
        payload['budget']=8
        draft=review(c)
        assert not draft['unlimited_project'] and draft['missing']==['project/'+project]
        unlock(c,draft,True)
        before=len(dispatched)
        assert c.post('/command',json=dict(op='chat',project=project,message='Capped project')).status_code==409
        assert len(dispatched)==before


def test_dashboard_claude_requires_native_allowance_and_catalog(tmp_path, monkeypatch):
    prepared=prepare(tmp_path,monkeypatch.setattr)
    ctl=Controller(prepared.store)
    info=dict(account='fixture',version='fixture',signed_in=True,models=['claude-fixture'],quota=None,
              efforts={'claude-fixture':['low']})
    def status(name,*,binding=False):
        assert name=='claude' and binding
        return info
    monkeypatch.setattr(providers,'inspect_provider',status)
    app=console.application('fixture',ctl,operator_reader=status)
    with TestClient(app,base_url=f'http://127.0.0.1:{console.PORT}',headers={'Authorization':'Bearer fixture'}) as c:
        payload=dict(project='fixture-demo',sensitivity='internal',budget=5,routes=[dict(provider='claude',model='claude-fixture')])
        def prepare_review():
            response=c.post('/command',json=dict(op='operator_prepare',**payload))
            assert response.status_code==200,response.text
            return response.json()['token']
        def unlock(token,**kwargs):
            return c.post('/command',json=dict(op='operator_unlock',project='fixture-demo',token=token,**kwargs))
        assert c.post('/command',json=dict(op='operator_prepare',**payload)).status_code==422
        info['quota']=(65,time.time()+600)
        token=prepare_review()
        info['models']=[]
        assert unlock(token,approved=True).status_code==403
        assert c.post('/command',json=dict(op='operator_prepare',**payload)).status_code==422
        info['models']=['claude-fixture']
        payload['routes'][0]['efforts']=['high']
        assert c.post('/command',json=dict(op='operator_prepare',**payload)).status_code==422
        payload['routes'][0]['efforts']=['low']
        token=prepare_review()
        info['efforts']['claude-fixture']=[]
        assert unlock(token,approved=True).status_code==403
        info['efforts']['claude-fixture']=['low']
        assert unlock(prepare_review(),approved=True,claude_remaining=50,claude_observed=True).status_code==422
        assert unlock(prepare_review(),approved=True).status_code==200
        assert c.post('/command',json=dict(op='operator_lock')).status_code==200
        assert unlock(prepare_review(),approved=False).status_code==200
        assert c.post('/command',json=dict(op='operator_prepare',**dict(payload,budget=17))).status_code==422
        info['quota']=(0,time.time()+600)
        assert c.post('/command',json=dict(op='operator_prepare',**payload)).status_code==422
        payload.update(budget='unlimited',continuous_workflow=True)
        assert unlock(prepare_review(),approved=True).status_code==200
        from workspace_ai.approvals import QuotaUnavailable, observation
        from types import SimpleNamespace
        req=SimpleNamespace(provider='claude',model='claude-fixture',effort='low')
        with ctl.store.ledger.transaction() as db:
            with pytest.raises(QuotaUnavailable):ctl.policy.approval.check(db,'claude')
        reading=dict(op='operator_observe_claude',project='fixture-demo',remaining=45,observed=True)
        assert c.post('/command',json=reading).status_code==422
        observation(ctl.store.ledger,'claude',info,100,time.time()+300,'owner-current-window')
        with ctl.store.ledger.transaction() as db:
            with pytest.raises(QuotaUnavailable):ctl.policy.approval.check(db,'claude')
        m=Manifest.model_validate_json(app.state.operator.path(manifest()).read_bytes())
        info['quota']=None
        with pytest.raises(QuotaUnavailable):ctl.policy.refresh_allowance(req,m)
        info['quota']=(45,time.time()+600)
        ctl.policy.refresh_allowance(req,m)
        with ctl.store.ledger.transaction() as db:
            assert ctl.policy.approval.check(db,'claude')['scope']['remaining']==45
        info['efforts']['claude-fixture']=[]
        with pytest.raises(PermissionError):ctl.policy.refresh_allowance(req,m)
        info['account']='different'
        with pytest.raises(PermissionError,match="Account"):ctl.policy.refresh_allowance(req,m)
        assert c.post('/command',json=dict(op='operator_lock')).status_code==200


def test_continuous_workflow_waits_and_retries_approved_quota_rejection(tmp_path,monkeypatch):
    from workspace_ai.config import Manifest
    from workspace_ai.governance import Governor
    from workspace_ai.control import Runtime
    prepared=prepare(tmp_path,monkeypatch.setattr)
    project='fixture-demo'
    path=tmp_path/'Projects'/project/'PROJECT.yaml'
    manifest=Manifest.model_validate_json(path.read_bytes())
    manifest=manifest.model_copy(update={'execution':manifest.execution.model_copy(update={
        'project_runs':1,'task_runs':1,'iterations':1,'retries':0})})
    path.write_bytes(manifest.model_dump_json().encode())
    ctl=Controller(prepared.store)
    quota=[60]
    calls=[]
    rejected=[False]
    prelaunch_rejected=[False]
    reviews=[0]
    def status(name,*,binding=False):
        assert name=='agy' and binding
        return dict(account='fixture',version='fixture',signed_in=True,included_usage_only=True,
                    models=['gemini-fixture'],quota=(quota[0],time.time()+3600))
    def transport(self,args,data,event):
        if self.req.task=='reconcile' and not prelaunch_rejected[0]:
            from workspace_ai.approvals import observation
            prelaunch_rejected[0]=True;quota[0]=0
            observation(ctl.store.ledger,'agy',status('agy',binding=True),0,time.time()+3600,'native-status')
        assert self.authorize(self.req,self.session) and quota[0]>0
        calls.append(self.req.task)
        if self.req.task=='collect' and not rejected[0]:
            rejected[0]=True;quota[0]=0
            event(json.dumps({'event':'result','result':{'status':'ERROR','error':'rate limit'}}).encode())
            return 1
        def emit(raw):
            if self.req.task=='verification':
                reviews[0]+=1
                if reviews[0]==1:
                    item=json.loads(raw)
                    response=json.loads(item['result']['response'])
                    response['assessments']['First observation is supported']['verdict']='contradicted'
                    item['result']['response']=json.dumps(response)
                    raw=json.dumps(item).encode()
            event(raw)
        return FixturePolicy(tmp_path).transport(self.req)(args,data,emit)
    monkeypatch.setattr(providers,'inspect_provider',status)
    monkeypatch.setattr(providers.Transport,'__call__',transport)
    monkeypatch.setattr(providers,'absolute',lambda _: (_ for _ in ()).throw(AssertionError('Native call prohibited')))
    monkeypatch.setattr(Runtime,'QUOTA_POLL_SECONDS',.02)
    exhausted=Governor.exhausted
    monkeypatch.setattr(Governor,'exhausted',lambda self,p,seconds: exhausted(self,p,.05))
    app=console.application('fixture',ctl,operator_reader=status)
    with TestClient(app,base_url=f'http://127.0.0.1:{console.PORT}',headers={'Authorization':'Bearer fixture'}) as c:
        def call(op,**kwargs):
            response=c.post('/command',json=dict(op=op,**kwargs))
            assert response.status_code==200,response.text
            return response.json()
        def waiting(rid,task):
            for _ in range(300):
                data=c.get('/operations',params={'pid':project,'rid':rid}).json()
                if any(w['task']==task for w in data['quota_waits']):return
                time.sleep(.01)
            pytest.fail(f'No quota wait for {task}: {ctl.store.events(rid)}')
        payload=dict(project=project,sensitivity='public',budget='unlimited',continuous_workflow=True,
                     routes=[dict(provider='agy',model='gemini-fixture')])
        preview=call('operator_prepare',**payload)
        assert preview['continuous_workflow'] and preview['minutes']==10080
        call('operator_unlock',project=project,token=preview['token'],approved=True)
        quota[0]=0
        run=call('start',project=project)['run']
        waiting(run,'planning')
        assert not calls
        quota[0]=60
        stage=wait(ctl,run)[2];assert stage['stage']=='plan'
        call('control',run=run,action='approve',ticket=stage['ticket'])
        waiting(run,'collect')
        assert calls.count('collect')==1
        quota[0]=60
        waiting(run,'reconcile')
        assert 'reconcile' not in calls
        quota[0]=60
        stage=wait(ctl,run)[2];assert stage['stage']=='plan',ctl.store.events(run)
        # A second plan is allowed beyond the original one-call/one-iteration ceilings.
        for expected in ('plan','judgment','accept'):
            stage=wait(ctl,run)[2];assert stage['stage']==expected
            call('control',run=run,action='approve',ticket=stage['ticket'])
        assert wait(ctl,run)[1]=='accepted'
        assert calls.count('collect')==3 and calls.count('verification')==2
        samples=c.get('/workspace',params={'pid':project}).json()['learning']
        # The first review disputed only collect. The quota rejection and the
        # two superseded, undisputed outputs must not be charged as failures.
        assert sum(x['accepted'] for x in samples)==4
        assert sum(x['attempts'] for x in samples)==5
        assert next(x for x in samples if x['role']=='research')['accepted']==1
        assert next(x for x in samples if x['role']=='research')['attempts']==2
        assert len(ctl.store.usage(run))>manifest.execution.project_runs
        assert not ctl.store.ledger.pending()
        events=ctl.store.events(run)
        assert sum(e['event']=='quota_resumed' for e in events)>=2
        quota[0]=0
        run=call('start',project=project)['run']
        waiting(run,'planning');before=len(calls)
        call('operator_lock')
        assert wait(ctl,run)[1]=='cancelled' and len(calls)==before
        preview=call('operator_prepare',**payload)
        assert preview['missing']==[]
        call('operator_unlock',project=project,token=preview['token'],approved=False)
        run=call('start',project=project)['run']
        waiting(run,'planning')
        revoke(ctl.store.ledger,'subscription/agy')
        quota[0]=60
        assert wait(ctl,run)[1]=='cancelled' and len(calls)==before
