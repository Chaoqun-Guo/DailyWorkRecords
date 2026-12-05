from pathlib import Path
from fastapi.testclient import TestClient


def test_universal_trash_restore_and_permanent_delete_all_types(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    proj = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={"name": "TrashProj", "slug": "trash-proj"},
    ).json()["data"]
    task = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "TrashTask"},
    ).json()["data"]
    prob = client.post(
        "/api/v1/problems",
        headers=auth_headers,
        json={"title": "TrashProb"},
    ).json()["data"]
    art = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"type": "article", "title": "TrashArt", "content": "hi"},
    ).json()["data"]

    # Soft delete all 4
    assert client.delete(f"/api/v1/tasks/{task['id']}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/problems/{prob['id']}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/knowledge/articles/{art['id']}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/projects/{proj['id']}", headers=auth_headers).status_code == 200

    trash = client.get("/api/v1/records/trash", headers=auth_headers).json()["data"]
    assert trash["total"] == 4

    # Restore task, problem, knowledge, project
    assert client.post(f"/api/v1/trash/task/{task['id']}/restore", headers=auth_headers).status_code == 200
    assert (isolated_env["worklog"] / f"tasks/{task['id']}.md").is_file()

    assert client.post(f"/api/v1/trash/problem/{prob['id']}/restore", headers=auth_headers).status_code == 200
    assert (isolated_env["worklog"] / f"problems/{prob['id']}.md").is_file()

    assert client.post(f"/api/v1/trash/knowledge/{art['id']}/restore", headers=auth_headers).status_code == 200
    assert (isolated_env["worklog"] / f"knowledge/articles/{art['id']}.md").is_file()

    assert client.post(f"/api/v1/trash/project/{proj['id']}/restore", headers=auth_headers).status_code == 200
    assert (isolated_env["worklog"] / "projects/trash-proj/README.md").is_file()

    # Delete and permanently remove task & project
    client.delete(f"/api/v1/tasks/{task['id']}", headers=auth_headers)
    perm_t = client.delete(f"/api/v1/trash/task/{task['id']}/permanent", headers=auth_headers)
    assert perm_t.status_code == 200
    assert not (isolated_env["worklog"] / f"trash/tasks/{task['id']}.md").exists()

    client.delete(f"/api/v1/projects/{proj['id']}", headers=auth_headers)
    perm_p = client.delete(f"/api/v1/trash/project/{proj['id']}/permanent", headers=auth_headers)
    assert perm_p.status_code == 200
    assert not (isolated_env["worklog"] / "trash/projects/trash-proj").exists()
