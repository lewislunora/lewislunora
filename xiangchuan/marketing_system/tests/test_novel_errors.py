"""AI 續寫失敗時，不能把原始錯誤或佔位章節寫進小說。"""
from unittest.mock import MagicMock

from marketing_system.database import execute, fetch_one
from marketing_system.services.serial_novel import SerialNovelEngine


def _engine_with_client(client):
    eng = SerialNovelEngine()
    eng.client = client
    return eng


def _novel():
    execute(
        "INSERT INTO novels (title, summary, genre, status, chapter_count) "
        "VALUES ('測試小說', 'x', '都市', 'serializing', 1)"
    )
    return fetch_one("SELECT * FROM novels WHERE title='測試小說'")


def test_ai_exception_does_not_store_raw_error():
    novel = _novel()
    client = MagicMock()
    client.chat.completions.create.side_effect = RuntimeError(
        "RateLimitError org_01ks0abcdef"
    )
    eng = _engine_with_client(client)

    chap, is_new = eng.ensure_chapter(novel["id"], 2)

    assert chap is None
    assert is_new is False
    row = fetch_one(
        "SELECT * FROM novel_chapters WHERE novel_id=?", (novel["id"],)
    )
    assert row is None, "失敗時不該留下任何章節"
    raw = str(row)
    assert "RateLimitError" not in raw
    assert "org_01ks0" not in raw


def test_ai_empty_response_does_not_create_placeholder_chapter():
    novel = _novel()
    msg = MagicMock()
    msg.content = ""
    msg.reasoning_content = ""
    choice = MagicMock()
    choice.message = msg
    client = MagicMock()
    client.chat.completions.create.return_value = MagicMock(choices=[choice])
    eng = _engine_with_client(client)

    chap, is_new = eng.ensure_chapter(novel["id"], 2)

    assert chap is None
    assert is_new is False
    assert (
        fetch_one("SELECT id FROM novel_chapters WHERE novel_id=?", (novel["id"],))
        is None
    )


def test_failed_chapter_does_not_bump_chapter_count():
    novel = _novel()
    client = MagicMock()
    client.chat.completions.create.side_effect = RuntimeError("boom")
    eng = _engine_with_client(client)

    eng.ensure_chapter(novel["id"], 2)

    row = fetch_one("SELECT chapter_count FROM novels WHERE id=?", (novel["id"],))
    assert row["chapter_count"] == 1


def test_read_empty_chapter_is_not_served(client):
    execute(
        "INSERT INTO novels (id, title, summary, genre, status, chapter_count) "
        "VALUES (4242, '空章小說', 'x', '都市', 'serializing', 2)"
    )
    execute(
        "INSERT INTO novel_chapters (novel_id, chapter_number, title, content) "
        "VALUES (4242, 1, '第一章', '正常內容')"
    )
    execute(
        "INSERT INTO novel_chapters (novel_id, chapter_number, title, content) "
        "VALUES (4242, 2, '（續）', '')"
    )

    r = client.post(
        "/api/novels/read", json={"novel_id": 4242, "chapter_number": 2}
    )
    assert r.status_code == 200
    data = r.json()
    assert data["chapter"] is None
    assert data["error"]
    assert "請稍後再試" in data["error"]
