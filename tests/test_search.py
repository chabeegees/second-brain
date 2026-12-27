import json
import sqlite3
import sys
from importlib import resources
from pathlib import Path

import pytest

from second_brain import search, terms
from second_brain.models import ME, Denied, Invalid
from second_brain.storage import Store, _statements
from second_brain.text import pieces

KIT = Path(__file__).parent.parent / "search-kit"
sys.path.insert(0, str(KIT))
import bench_app


def add(store, title, **kw):
    return store.create(ME, "page", title, **kw)["item"]["id"]


def titles(store, query):
    return [r["title"] for r in store.search(ME, query)]


@pytest.mark.parametrize(("query", "answer"), [
    ("음악", "음악 앱 정리"), ("약속", "이웃과 약속"), ("네트워크정책", "네트워크 정책"), ("모자 선물", "모자 고르기")])
def test_two_letter_words_and_spacing(store, query, answer):
    for title in ("음악 앱 정리", "이웃과 약속", "네트워크 정책", "모자 고르기", "책상 청소"):
        add(store, title)
    assert titles(store, query)[0] == answer


@pytest.mark.skipif(not bench_app.available(), reason="채점 자료는 로컬에만 있다")
def test_bench_does_not_get_worse():
    result = bench_app.run()
    assert result["한국어"]["hit5"] >= 89
    assert result["섞음, 한국어 질문"]["hit5"] >= 89
    assert result["섞음, 새 질문"]["hit5"] >= 90


def test_word_forms_and_prefixes(store):
    add(store, "Deployment guide")
    add(store, "Running containers")
    for query in ("deploy", "deployments", "deployed"):
        assert titles(store, query) == ["Deployment guide"]
    assert titles(store, "run container") == ["Running containers"]
    assert titles(store, "de") == []  # 두 글자는 앞부분 일치를 하지 않는다


def test_symbol_names_are_kept_apart(store):
    for name in ("C++ 메모", "C# 메모", ".NET 메모", "C 메모"):
        add(store, name)
    for query in ("C++", "c#", ".net", "C"):
        assert titles(store, query)[0].lower().startswith(query.lower())
        assert len(store.search(ME, query)) == 1
    assert pieces("ASP.NET") == ["asp", "dotnet"] and "dotnet" not in pieces("example.net")


def test_original_word_beats_synonym(store):
    add(store, "kubernetes")
    add(store, "쿠버네티스")
    assert titles(store, "쿠버네티스") == ["쿠버네티스", "kubernetes"]
    assert titles(store, "kubernetes") == ["kubernetes", "쿠버네티스"]
    assert set(titles(store, "쿠버에서는")) == {"kubernetes", "쿠버네티스"}


def test_terms_do_not_match_inside_other_words():
    groups = terms.merge(terms.builtin())
    assert "port" not in terms.others("포트폴리오 정리", groups)
    assert "port" in terms.others("포트를 열기", groups)
    assert "javascript" not in terms.others("json", groups)


def test_my_terms_need_my_approval(store, ai):
    add(store, "남쪽 회의실")
    made = store.add_term(ai, ["모임방", "회의실"])
    assert made["status"] == "pending" and titles(store, "모임방") == []
    with pytest.raises(Denied):
        store.decide_term(made["term_id"], True, ai)
    store.decide_term(made["term_id"], True)
    assert titles(store, "모임방") == ["남쪽 회의실"]
    store.decide_term(made["term_id"], False)
    assert titles(store, "모임방") == [] and store.terms() == []
    assert store.add_term(ME, ["모임방", "회의실"])["status"] == "approved"


@pytest.mark.parametrize("words", [["하나"], ["가", "나다"], ["!!", "느낌표"], ["같음", " 같음 "], ["a" * 41, "bb"]])
def test_bad_terms_are_refused(store, ai, words):
    with pytest.raises(Invalid):
        store.add_term(ai, words)


def test_stage_one_database_is_upgraded(settings):
    settings.data_dir.mkdir()
    db = sqlite3.connect(settings.db_path, isolation_level=None)
    script = (resources.files("second_brain") / "migrations" / "0001_init.sql").read_text("utf8")
    for statement in _statements(script):
        db.execute(statement)
    db.execute("INSERT INTO items(n,id,kind,title,origin,version,created_at,updated_at) "
               "VALUES(1,'p_old','page','Old C++ deployments','me',1,'2026-01-01','2026-01-01')")
    db.execute("INSERT INTO pages(item_n) VALUES(1)")
    db.execute("INSERT INTO fts VALUES('old c deployments','','','')")
    db.execute("PRAGMA user_version=1")
    db.close()
    store = Store(settings)
    for query in ("C++", "deploying", "배포"):
        assert [r["id"] for r in store.search(ME, query)] == ["p_old"]
    with store.read() as db:
        assert db.execute("SELECT value FROM meta").fetchone()[0] == str(search.INDEX_VERSION)
        assert json.loads(db.execute("SELECT keywords FROM items").fetchone()[0]) == []
