import pytest
from tests.test_project_integration import api
pytestmark=pytest.mark.integration

def test_partial_rule_failure(api,client,monkeypatch):
    import sys
    base='plugins/workflow-pipelines/'
    def pipe(name):
        return api(base+'pipelines','POST',name=name,trigger_topic="record.created",keyword_filter="ProbePipeline",action_type="create_task",enabled=True)
    bad=pipe('FailsSecond')
    good=pipe('FirstOK')
    engine=sys.modules["worklog_plugin_workflow_pipelines"]
    actual=engine._dispatch
    def once(ctx,rule,*args):
        if rule['id']==bad['id']:
            raise OSError("Synthetic fixture")
        return actual(ctx,rule,*args)
    monkeypatch.setattr(engine,'_dispatch',once)
    api('records','POST',title='ProbePipeline',content='isolated')
    runs=api(base+'executions')['items']
    history={r['pipeline_id']:r for r in runs}
    assert history[good['id']]['state']=='success'
    assert history[bad['id']]['state']=='unconfirmed'
    assert api('tasks/'+history[good['id']]['target_id'])['title']=='ProbePipeline'
    assert 'workflow-pipelines' in api(base+'events')['items'][0]['failed']
    config=next(p for p in api(base+'pipelines')['items'] if p['id']==good['id'])
    assert config['run_count']==1 and config['last_run_at'],(config['run_count'],config['last_run_at'])


def test_simulation_shift_and_backup(api,client):
    pid=api('projects','POST',name='Plan')["id"]
    tid=api('tasks','POST',title='Example',project_id=pid)['id']
    path='projects/'+pid
    rev=api(path+'/progress')['review']['revision']
    draft=dict(revision=rev,estimates={tid:2})
    forecast=api(path+'/planning','POST',action='simulate',**draft)
    api("tasks/"+tid,"PUT",project_id=None)
    assert client.post('/api/v1/'+path+'/planning',json=dict(**draft,action='apply',confirmation=forecast['confirmation'])).status_code==409
    assert tid not in str(api(path)['plan'])
    api("tasks/"+tid,"PUT",project_id=pid)
    api(path+'/planning','POST',action='baseline',revision=api(path+'/progress')['review']['revision'],confirmation='BASELINE')
    package=api("backup/system-archives","POST")
    assert api("backup/system-archives/"+package["filename"]+"/rehearse","POST")["verified"]
    assert api(path+'/progress')['review']['total']==1


def test_event_absent_repeat_safety(api,client):
    from app.services.sync_service import _IN_PROC_SYNC_LOCK
    base='plugins/workflow-pipelines/'
    api(base+'pipelines','POST',name='Normal',trigger_topic="record.created",keyword_filter="onlyprobe",action_type="create_task",enabled=True)
    row=api('records','POST',title="original",content="body")
    row=api('records/'+row['id'],'PUT',title='onlyprobe')
    with _IN_PROC_SYNC_LOCK:
        client.app.state.plugin_manager.emit_event("record.created",row)
    item=api(base+'executions')['items'][0]
    assert item['state']=='retryable'
    api('records/'+row['id'],'DELETE')
    assert client.post('/api/v1/'+base+'executions/'+item['id']+'/retry').status_code in (409,404)
    assert api("tasks?q=onlyprobe")['total']==0


def test_task_capture_nested_links(api):
    pid=api("projects","POST",name="Binding")["id"]
    target=api("tasks","POST",title="Child",project_id=pid)['id']
    row=api("records","POST",title="Linked",content="Anything",project_id=pid,task_id=target)
    api("tasks/"+target,"DELETE")
    assert not api("projects/"+pid+"/progress")["links"]
    api("trash/task/"+target+"/restore","POST")
    assert len(api("projects/"+pid+"/progress")["links"])==1
