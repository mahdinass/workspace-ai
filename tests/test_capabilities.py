from types import SimpleNamespace

import pytest

from test_performance import add
from test_reliability import task
from test_workspace import manifest
from workspace_ai import capabilities as cap
from workspace_ai.control import Store


@pytest.mark.parametrize("word,name",[("debug","debugging"),("calculate","data-analysis"),
                                      ("test","test-generation"),("review","code-review")])
def test_selection(word,name):
    item=task().model_copy(update={"objective":word+" secret fixture"})
    req=SimpleNamespace(provider="codex",model="a",effort="high")
    result=cap.select(item,"worker",req,[],{}, {})
    assert result["name"]==name and "secret" not in result["method"]
    assert cap.select(item,"worker",req,["unknown"],{}, {}) is None
    assert cap.select(item,"reviewer",req,[],{}, {})["name"]=="completion-audit"


def test_candidate_lifecycle():
    stats={"base":(3,2,None)}
    assert cap.decide(stats)==("repair","trial")
    stats["repair"]=(3,3,None)
    assert cap.decide(stats)==("repair","proven")
    stats["repair"]=(5,3,None)
    assert cap.decide(stats)==("base","rolled back")
    assert cap.decide({"base":(3,3,None),"compact":(3,3,None)})[0]=="base"
    assert cap.decide({}, "untrusted")==("base","collecting")


def test_shared_recipe_isolation(tmp_path):
    store=Store(tmp_path)
    m=manifest()
    with pytest.raises(PermissionError):
        cap.share(store,m,"debugging","compact")
    for i in range(6):
        run=str(i)
        add(store,run,reported_tokens=dict(input_tokens=90 if i<3 else 40,output_tokens=10))
        store.event(run,"context",dict(task="alpha",iteration=1,attempt=1,skill="debugging",
                                       variant="base" if i<3 else "compact"))
        with store.ledger.transaction() as db:
            cap.record(db,run)
            cap.record(db,run)
    cap.share(store,m,"debugging","compact")
    with store.ledger.transaction() as db:
        report=cap.report(db,manifest("other"))
        assert report["learning"]==[]
        assert report["shared"]=={"debugging":"compact"}
        groups=cap.history(db,m.project.id)
        assert groups["debugging","codex","a","low"]["compact"]==(3,3,50)
    req=SimpleNamespace(provider="agy",model="b",effort=None)
    item=task().model_copy(update={"objective":"debug"})
    assert cap.select(item,"worker",req,[],groups,{})["version"]=="1.base"
    assert cap.select(item,"worker",req,[],{},report["shared"])["version"]=="1.compact"
    cap.share(store,m,"debugging",None)
    with store.ledger.transaction() as db:
        assert cap.shared_rules(db)=={}
