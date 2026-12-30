"""Project scope must survive paging, lookup errors and concurrent changes."""
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration


def test_project_choices_independent_and_latest():
    subprocess.run(["node", "--input-type=module", "-e", """
import assert from "node:assert/strict";
import {api} from "./api.js";
import {store, refreshLookups, refreshProjects} from "./state.js";
import {syncProjectOptions, bindProjectFilters, withProjectFilters} from "./project-filters.js";

const a = {id:"a", name:"A"}, b = {id:"b", name:"B"};
api.get = async path => {
  if (path === "/projects") return {items:[a]};
  if (path.includes("/tasks")) throw Error("temporary task error");
  return {items:[b]};
};
await refreshLookups();
assert.deepEqual(store.projects,[a]);
assert.deepEqual(store.tags,[b]);
let finish;
api.get = () => new Promise(resolve => { finish = resolve; });
const delayed = refreshProjects();
api.get = async () => ({items:[b]});
await refreshProjects();
finish({items:[a]});
await delayed;
assert.deepEqual(store.projects,[b]);
api.get = async () => { throw Error("offline"); };
await assert.rejects(refreshProjects());
assert.deepEqual(store.projects,[b]);

globalThis.Option = class {constructor(text,value) {Object.assign(this,{text,value});}};
const select = {value:"a",options:[new Option("全部",""),new Option("未关联","__none__")],
  replaceChildren(...items) {this.options=items; this.value="";}};
syncProjectOptions(select,store.projects);
assert.deepEqual(select.options.map(o=>o.value),["","__none__","b","a"]);
assert.equal(select.value,"a");
syncProjectOptions(select,[{id:"a", name:"renamed"},b]);
assert.equal(select.options[2].text,"renamed");
assert.equal(select.value,"a");
select.value="";
syncProjectOptions(select,[b]);
assert.deepEqual(select.options.map(o=>o.value),["","__none__","b"]);
assert.equal(select.value,"");

const listeners = {};
globalThis.localStorage = {getItem: () => "synthetic"};
globalThis.window = globalThis.document = {
  querySelector: () => select, querySelectorAll: () => [select],
  addEventListener: (key, fn) => { listeners[key] = fn; }
};
bindProjectFilters();
select.value = "b";
api.get = async () => ({items:[a,b]});
await listeners.focus();
assert.deepEqual(select.options.map(o=>o.value),["","__none__","a","b"]);
assert.equal(select.value,"b");
api.get = async () => ({items:[a]});
await listeners.visibilitychange();
assert.equal(select.value,"b");
assert.equal(select.options.at(-1).text,"指定项目（未载入）");
const page = {isConnected:true};
let mounted = 0;
api.get = async () => ({items:[b]});
const render = withProjectFilters(() => { mounted++; assert.deepEqual(store.projects,[b]); });
await render(page,{});
page.isConnected = false;
await render(page,{});
assert.equal(mounted,1);
"""], check=True, cwd=Path(__file__).resolve().parents[1] / "frontend/js", timeout=15)


def test_all_task_views_respect_project(client, auth_headers):
    client.headers.update(auth_headers)
    def post(route, **data):
        response = client.post("/api/v1/" + route, json=data)
        assert response.is_success
        return response.json()["data"]["id"]

    ids = [post("projects", name=name) for name in ("A", "B")]
    for pid in [*ids, None]:
        post("tasks", title="Waiting", project_id=pid, due_date="2001-01-01")
        post("tasks", title="Finished", project_id=pid, status="done")
    for path in ("?scope=active", "/history?", "/today?", "/overdue?"):
        for pid in ids:
            rows = client.get(f"/api/v1/tasks{path}&project_id={pid}").json()["data"]
            assert rows["total"] == (2 if path in ("?scope=active", "/today?") else 1)
            assert {item["project_id"] for item in rows["items"]} == {pid}
        assert client.get(f"/api/v1/tasks{path}&project_id=absent").json()["data"]["total"] == 0
    for page in (1, 2):
        result = client.get(f"/api/v1/tasks?scope=active&project_id={ids[0]}&page_size=1&page={page}").json()["data"]
        assert result["total"] == 2
        assert result["items"][0]["project_id"] == ids[0]
