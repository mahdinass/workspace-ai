from fastapi.testclient import TestClient
from workspace_ai.console import application,PORT

def test_console(tmp_path,monkeypatch):
    from workspace_ai import console
    from workspace_ai.control import Controller,Store
    system=tmp_path/"_system"
    system.mkdir()
    (system/"PROJECT_REGISTRY.yaml").write_text('{"projects":{}}')
    (system/"TOOL_REGISTRY.yaml").write_text('{"tools":{}}')
    status=console.status
    monkeypatch.setattr(console,"status",lambda:status(tmp_path,tmp_path))
    session=TestClient(application("fixture",Controller(Store(tmp_path))),base_url=f"http://127.0.0.1:{PORT}")
    assert session.get("/").status_code==200
    assert session.get("/status").status_code==401
    headers={"Authorization":"Bearer fixture"}
    assert session.get("/status",headers=headers).json()["execution"]=="locked"
    assert session.post("/validate",json={},headers=headers).status_code==422
    assert session.get("/status",headers={**headers,"Origin":"https://invalid.test"}).status_code==403
    assert session.post("/start",headers=headers).status_code==404
