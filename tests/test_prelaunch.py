import pytest
from tests.test_project_integration import api
pytestmark=pytest.mark.integration


def test_portfolio_source_recycled_during_save(api, client, monkeypatch):
    from app.services.report_service import ReportService
    from app.services.project_service import ProjectService
    a,b = [api('projects','POST',name=n)['id'] for n in ('Former','Here')]
    original=ReportService._save_report
    def interleave(s,*args,**kwargs):
        ProjectService(s.db,s.settings).soft_delete(a)
        return original(s,*args,**kwargs)
    monkeypatch.setattr(ReportService,'_save_report',interleave)
    response=client.post('/api/v1/reports/portfolio/generate',json=dict(start_date='2026-12-01',end_date='2026-12-31',project_ids=[a,b],template='detail'))
    assert api('reports?type=weekly')['total'] == 0
    assert response.status_code in (409,404),response.status_code


def test_invalid_legacy_deadline(api,client):
    p=api("projects","POST",name="Legacy")["id"]
    key=api("tasks","POST",project_id=p,title="Task")["id"]
    with client.app.state.db.transaction() as conn:
        conn.execute("UPDATE tasks SET due_date='2026-02-31' WHERE id=?",(key,))
    path="projects/"+p
    prog=api(path+"/progress")
    assert any("截止日期无效" in row['reason'] for row in prog['alerts'])
    result=client.post('/api/v1/'+path+'/planning',json=dict(action="baseline",revision=prog["review"]["revision"],confirmation="BASELINE"))
    after=client.get('/api/v1/'+path+'/progress')
    assert result.status_code == 422 and prog["review"]["saved"] is None
    assert after.is_success,(result.status_code,after.status_code,after.json().get('message'))


@pytest.mark.parametrize("marker",["```python","~~~text","````python\n```","~~~\n```"])
def test_unclosed_fence(api,client,marker):
    pid=api('projects','POST',name='Links')['id']
    k=api('knowledge/articles','POST',title='Spectrum',content='Body',project_id=pid)['id']
    rec=api('records','POST',title='Spectrum',content=marker+'\n1+1',project_id=pid)
    path='records/'+rec['id']+'/suggestions'
    suggestion=api(path)
    assert k in str(suggestion['items'])
    response=client.post('/api/v1/'+path,json=dict(kind='knowledge',revision=suggestion['revision'],title='Spectrum',id=k))
    saved=api('records/'+rec['id'])
    assert response.status_code==409 and saved['content']==rec['content'],(response.status_code,len(saved['outgoing_links']),saved['content']!=rec['content'])


def test_two_tabs_report(api,client):
    report=api('reports/daily/generate','POST',date='2026-12-03')
    path='reports/'+report['id']
    a,b=api(path),api(path)
    api(path,'PUT',content='First draft')
    response=client.put('/api/v1/'+path,json={'content':'From stale tab'})
    fresh=api(path)
    history=api(path+'/versions')['items']
    assert response.status_code==409 and fresh['content']=='First draft',(a['version'], b['version'], response.status_code, fresh['version'],fresh['content'],any(r['content']=='First draft' for r in history))


def test_project_filter_move_and_restore(api):
    p=api("projects","POST",name="Restorable")["id"]
    key=api("tasks","POST",project_id=p,title="Task")["id"]
    path="projects/"+p
    api(path,'PUT',expected_plan=api(path)['plan'],plan={'durations':{key:4}})
    api(path+'/planning','POST',revision=api(path+'/progress')['review']['revision'],action='baseline',confirmation='BASELINE')
    api(path,'DELETE')
    api('trash/project/'+p+'/restore','POST')
    check=api(path+'/progress')
    assert check['schedule']['days']==4 and check['review']['total']==1 and not check['review']['stale']
    assert api('system/integrity-check?strict=true')['is_consistent']


def test_valid_closed_fence(api):
    p=api('projects','POST',name='Notes')['id']
    key=api('knowledge/articles','POST',project_id=p,title='Alpine',content='ok')['id']
    r=api('records','POST',title='Alpine',project_id=p,content='```python\n1+2\n```')
    path='records/'+r['id']+'/suggestions'
    api(path,'POST',revision=api(path)['revision'],title='Alpine',id=key,kind='knowledge')
    assert api('records/'+r['id'])['outgoing_links'][0]['target_id']==key


def test_rollback_period(api, client):
    path='reports/weekly/generate'
    first=api(path,'POST',start_date='2026-12-07',end_date='2026-12-10')
    nextver=api(path,'POST',start_date='2026-12-07',end_date='2026-12-13')
    assert first['id']==nextver['id']
    url='reports/'+first['id']
    api(url+'/versions/1/rollback','POST')
    restored=api(url)
    assert restored['content']==first['content']
    assert api("reports?type=weekly&end_date=2026-12-10")["total"] == 1
    assert api("reports?type=weekly&start_date=2026-12-11")["total"] == 0
    exported = client.get("/api/v1/"+url+"/export")
    assert exported.is_success and "2026-12-10" in exported.text and "2026-12-13" not in exported.text
    assert restored['end_date']==first['end_date'] and restored['report_date']==first['report_date'],(restored['report_date'],restored['end_date'])


def test_reindex_legacy_calendar(api,client,isolated_env):
    from app.services.backup_service import BackupService
    pid=api("projects","POST",name="Historical")["id"]
    task=api("tasks","POST",project_id=pid,title="Task",due_date="2026-02-13")
    f=isolated_env["worklog"]/task["file_path"]
    assert "2026-02-13" in f.read_text()
    f.write_text(f.read_text().replace("2026-02-13","2026-02-31"))
    BackupService(client.app.state.db,client.app.state.settings).rebuild_index()
    state=api('projects/'+pid+'/progress')
    assert any("截止日期无效" in row['reason'] for row in state['alerts'])
    save=client.post('/api/v1/projects/'+pid+'/planning', json=dict(action='baseline',revision=state['review']['revision'],confirmation='BASELINE'))
    after=client.get('/api/v1/projects/'+pid+'/progress')
    api("tasks/"+task["id"],"PUT",due_date="2026-02-13")
    corrected=client.get('/api/v1/projects/'+pid+'/progress')
    overview=api('system/governance-preview')
    print('legacy path',save.status_code,after.status_code,'after deadline correction',corrected.status_code,'strict',overview['consistent'],'plan warnings',len(overview['plans']))
    assert save.status_code == 422 and not overview["plans"]
    assert after.is_success and corrected.is_success,(save.status_code,after.status_code,corrected.status_code)


def test_versioned_edits(api, client):
    create = "reports/daily/generate"
    rep = api(create, "POST", date="2026-12-09")
    path = "reports/" + rep["id"]
    url = "/api/v1/" + path
    for version in [1, 2]:
        saved = api(path, "PUT", expected_version=version, content=f"Draft {version}")
        assert saved["version"] == version + 1
    assert client.put(url, json=dict(expected_version=2, content="Outdated")).status_code == 409
    assert client.post(url + "/versions/1/rollback?expected_version=2").status_code == 409
    assert client.post("/api/v1/" + create, json=dict(date="2026-12-09", force_new_version=True,
                                                     expected_version=2)).status_code == 409
    assert api(path)["content"] == "Draft 2"
    assert api(path)["version"] == 3


def test_corrupt_saved_baseline(api, isolated_env):
    project = api("projects", "POST", name="Retain baseline")
    pid = project["id"]
    api("tasks", "POST", title="A", project_id=pid, due_date="2026-02-13")
    path = "projects/" + pid
    def save(review):
        api(path + "/planning", "POST", action="baseline", confirmation="BASELINE",
            revision=review["revision"])
    save(api(path + "/progress")["review"])
    original = isolated_env["worklog"] / project["file_path"]
    broken = original.read_text().replace("2026-02-13", "2026-02-31")
    original.write_text(broken)
    review = api(path + "/progress")["review"]
    assert review["baseline_error"] and not review["saved"]
    assert api("system/governance-preview")["plans"][0]["baseline_error"]
    assert original.read_text() == broken
    save(review)
    assert api(path + "/progress")["review"]["total"] == 1
    assert not api("system/governance-preview")["plans"]
