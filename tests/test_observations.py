import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from workspace_ai import observations as obs


@pytest.mark.parametrize("url",["http://example.org/", "https://127.0.0.1/", "https://host.local/",
    "https://a:b@example.org/", "https://example.org/a?key=x", "https://example.org:443/",
    "https://example.org/a#b", "https://example.org/../b", "https://*.example.org/"])
def test_exact_public_urls(url):
    with pytest.raises(ValueError):
        obs.scope([url],False)


def test_private_resolution_denied(monkeypatch):
    monkeypatch.setattr(obs.socket,"getaddrinfo",lambda *args:[(None,None,None,None,("10.0.0.1",443))])
    monkeypatch.setattr(obs.socket,"create_connection",lambda *a,**kw:pytest.fail("network"))
    with pytest.raises(PermissionError):
        obs.fetch("https://docs.example.org/",lambda:None)


@pytest.mark.parametrize("request_ids",['["click"]','["https://other.example.org/"]','[{}]','"page-1"'])
def test_planner_cannot_invent_reads(request_ids):
    from workspace_ai import reliability
    rt=SimpleNamespace(read_options={"page-1":"https://docs.example.org/"})
    raw='{"tasks":[],"reads":'+request_ids+'}'
    with pytest.raises(reliability.Invalid,match="approved read IDs"):
        reliability.validate(rt,SimpleNamespace(id="planning"),{},raw,set())


def test_no_active_markup():
    parser=obs.StaticPage()
    parser.feed('<h1 onclick="click()">Test</h1><script>bad()</script><iframe src="/x"></iframe>'
                '<img src="/y"><p>&lt;svg&gt;</p>')
    assert "".join(parser.parts)=="<h1>Test</h1><p>&lt;svg&gt;</p>"


@pytest.mark.parametrize("status",[200,302])
def test_pinned_document_read(monkeypatch,status):
    from contextlib import nullcontext
    from unittest.mock import Mock
    sock=object()
    connection=Mock()
    response=connection.getresponse.return_value
    response.status=status
    response.headers.get_content_type.return_value="text/html"
    response.read.return_value=b"<p>Fixture</p>"
    monkeypatch.setattr(obs.socket,"getaddrinfo",lambda *args:[(None,None,None,None,("8.8.8.8",443))])
    connect=Mock(return_value=nullcontext(sock))
    monkeypatch.setattr(obs.socket,"create_connection",connect)
    monkeypatch.setattr(obs.http.client,"HTTPSConnection",lambda *a,**kw:connection)
    context=Mock()
    monkeypatch.setattr(obs.ssl,"create_default_context",lambda:context)
    url="https://docs.example.org/guide"
    if status==200:
        assert obs.fetch(url,lambda:None)=="<p>Fixture</p>"
    else:
        with pytest.raises(ValueError):
            obs.fetch(url,lambda:None)
        response.read.assert_not_called()
    connect.assert_called_once_with(("8.8.8.8",443),timeout=10)
    context.wrap_socket.assert_called_once_with(sock,server_hostname="docs.example.org")
    connection.request.assert_called_once_with("GET","/guide",headers={"Accept":"text/html"})
    connection.close.assert_called_once()


def test_control_status_only(tmp_path,monkeypatch):
    monkeypatch.setattr(obs.tools,"HOME",tmp_path)

    async def call_tool(name,arguments):
        assert (name,arguments)==("ControlStatus",{})
        return SimpleNamespace(is_error=False,structured_content={"state":"human","window":"unrelated"})

    @asynccontextmanager
    async def session(kind):
        assert kind=="desktop"
        yield SimpleNamespace(call_tool=call_tool)

    monkeypatch.setattr(obs.tools,"session",session)
    assert asyncio.run(obs.read("desktop",None,lambda:None))=='{"state": "human"}'
