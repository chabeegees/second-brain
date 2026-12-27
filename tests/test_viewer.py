import pytest
from starlette.testclient import TestClient

from second_brain.importer import import_tsv
from second_brain.models import ME, Invalid
from second_brain.viewer import Gate, build_app

HOST = "127.0.0.1:9999"


@pytest.fixture
def gate():
    return Gate({HOST})


@pytest.fixture
def web(store, gate):
    return TestClient(build_app(store, gate), base_url=f"http://{HOST}")


def test_key_works_once_and_nothing_opens_without_it(store, web, gate):
    item = store.create(ME, "page", "비공개주제", sensitive=True)["item"]
    for path in ("/", f"/item/{item['id']}", "/?q=비공개주제"):
        r = web.get(path)
        assert r.status_code == 403 and "비공개주제" not in r.text
    key = gate.key
    assert web.get("/open?key=wrong").status_code == 403
    assert "비공개주제" in web.get(f"/open?key={key}").text
    other = TestClient(web.app, base_url=f"http://{HOST}")
    assert other.get(f"/open?key={key}").status_code == 403 and other.get("/open?key=").status_code == 403


def test_other_host_names_are_refused(web, gate):
    web.get(f"/open?key={gate.key}")
    assert web.get("/").status_code == 200
    assert web.get("/", headers={"host": "evil.example"}).status_code == 400


def test_stored_html_is_shown_as_text(store, web, gate):
    bad = '<script>alert(1)</script>"><img src=x>'
    item = store.create(ME, "page", bad, body=f"# {bad}\n- {bad}\n{bad}", type=bad[:40], summary=bad,
                        keywords=[bad[:40]], props={"영역": bad, bad[:40]: bad})["item"]
    web.get(f"/open?key={gate.key}")
    for path in ("/", f"/item/{item['id']}", f"/?q={bad}", "/?type=%22%3E%3Cscript%3E"):
        r = web.get(path)
        assert r.status_code == 200 and "<script" not in r.text and "<img" not in r.text
        assert "default-src 'none'" in r.headers["content-security-policy"]


def test_pages_filters_and_links(store, web, gate):
    old = store.create(ME, "page", "옛 글")["item"]
    new = store.create(ME, "page", "새 글", supersedes=old["id"], props={"영역": "공부"})["item"]
    for i in range(25):
        store.create(ME, "task", f"일{i}")
    web.get(f"/open?key={gate.key}")
    assert "모두 27개" in web.get("/").text and "다음 →" in web.get("/").text
    assert "옛 글" in web.get("/?offset=20").text
    assert "모두 1개" in web.get("/?area=공부").text
    assert "새 내용이 있어요: 새 글" in web.get(f"/item/{old['id']}").text
    assert "예전 내용: 옛 글" in web.get(f"/item/{new['id']}").text
    assert web.get("/item/p_none").status_code == 404 and web.get("/?offset=abc").status_code == 200
    assert web.post("/").status_code == 405


def test_import_is_repeatable(store, ai, tmp_path):
    file = tmp_path / "old.tsv"
    file.write_text("id\tdate\ttitle\tbody\tkeywords\tarea\tsensitive\tsupersedes\n"
                    "1\t2026-01-01\t첫 글\t내용\t하나, 둘\t공부\t\t\n2\t2026-01-02\t비공개주제\t내용\t\t\t1\t1\n", "utf8")
    assert import_tsv(store, file) == {"added": 2, "already": 0, "sensitive": 1}
    assert import_tsv(store, file) == {"added": 0, "already": 2, "sensitive": 1}
    seen = store.list(ai)
    assert seen["total"] == 1 and seen["items"][0]["props"] == {"날짜": "2026-01-01", "영역": "공부"}
    assert store.history()[0]["who"] == "가져오기: old.tsv" and seen["items"][0]["origin"] == "ai"
    file.write_text("이상한 파일", "utf8")
    with pytest.raises(Invalid):
        import_tsv(store, file)
