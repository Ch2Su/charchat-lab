"""뜻으로 찾기(app/rag.py). 실제 임베딩 서버 대신 낱말로 만든 가짜 벡터를 쓴다."""
import json

import httpx
import pytest

from app import config, rag
from app.db import DB
from app.lore import select_lore

from conftest import event, post_sse

AXES = (("할머니", "언제 생겼"), ("우산", "젖은"), ("고양이", "먹물"))


def fake_vector(text: str) -> list[float]:
    # 마지막 두 칸: 낱말이 하나도 없는 입력(한 줄)과 로어·장면(여러 줄)이 서로 비슷하다고 나오지 않게 한다
    return [float(any(word in text for word in words)) for words in AXES] + ([0.1, 0.0] if "\n" in text else [0.0, 0.1])


@pytest.fixture
def embeddings(monkeypatch):
    calls = []

    async def request(texts):
        calls.append(list(texts))
        return [fake_vector(t) for t in texts]

    monkeypatch.setattr(rag, "request_embeddings", request)
    return calls


def use(client, **values):
    response = client.put("/api/settings", json=values)
    assert response.status_code == 200, response.text


def new_chat(client, character_id):
    return client.post("/api/chats", json={"character_id": character_id, "persona_name": "민준"}).json()["chat"]["id"]


def send(client, chat_id, text):
    return post_sse(client, f"/api/chats/{chat_id}/messages", {"content": text})


def diagnostics(events):
    return event(events, "meta")[0]["diagnostics"]


def request_text(client, events):
    message = event(events, "done")[0]["message"]
    return json.dumps(client.get(f"/api/messages/{message['id']}/prompt").json(), ensure_ascii=False)


def test_off_does_not_call_the_embedding_server(client, haram_id, embeddings):
    d = diagnostics(send(client, new_chat(client, haram_id), "이 서점은 언제 생겼어요?"))
    assert embeddings == [] and d["rag"] is None


def test_lore_is_found_without_its_keyword(client, haram_id, embeddings):
    chat_id = new_chat(client, haram_id)
    character = client.get(f"/api/characters/{haram_id}").json()
    for entry in character["lore"]:  # 샘플 카드의 할머니 항목이 '항상'이어도 키워드 항목으로 되돌려 확인한다
        if entry["name"] == "하람의 할머니":
            entry["constant"] = False
    assert client.put(f"/api/characters/{haram_id}", json=character).status_code == 200
    use(client, rag_mode="lore")
    events = send(client, chat_id, "이 서점은 언제 생겼어요?")
    d = diagnostics(events)
    hit = next(h for h in d["lore"]["hits"] if h["name"] == "하람의 할머니")
    assert hit["score"] > 0.9 and hit["key"] == ""
    assert "윤서례" in request_text(client, events)
    # 후보에는 조건(보조 키)이 걸린 항목과 항상 들어가는 항목이 없다
    assert {"움직이는 문장", "물푸레 서점"}.isdisjoint(c["name"] for c in d["rag"]["lore"])


def test_vectors_are_reused_until_the_text_changes(client, haram_id, embeddings):
    use(client, rag_mode="lore")
    chat_id = new_chat(client, haram_id)
    send(client, chat_id, "비가 오네요")
    first = sum(map(len, embeddings))
    send(client, chat_id, "비가 오네요")
    assert sum(map(len, embeddings)) == first
    character = client.get(f"/api/characters/{haram_id}").json()
    next(e for e in character["lore"] if e["name"] == "맡아 두는 서가")["content"] += " 열쇠는 하람이 갖고 있다."
    client.put(f"/api/characters/{haram_id}", json=character)
    send(client, chat_id, "비가 오네요")
    assert sum(map(len, embeddings)) == first + 1


def test_old_scene_outside_the_window_comes_back(client, echo_id, embeddings):
    chat_id = new_chat(client, echo_id)
    send(client, chat_id, "제 우산은 빨간색이고 손잡이에 이름이 적혀 있어요.")
    use(client, window_strategy="sliding", input_token_budget=1200)
    for i in range(12):
        send(client, chat_id, f"{i}번째 이야기예요. " + "오늘 있었던 일을 길게 늘어놓아요. " * 4)
    question = "젖은 옷은 어디에 걸까요?"
    plain = send(client, chat_id, question)
    assert diagnostics(plain)["window"]["dropped"] > 0 and "빨간색" not in request_text(client, plain)
    use(client, rag_mode="lore_memory")
    events = send(client, chat_id, question)
    used = [s for s in diagnostics(events)["rag"]["scenes"] if s["used"]]
    sent = request_text(client, events)
    assert "빨간색" in used[0]["text"] and "빨간색" in sent and "[떠오른 옛 장면]" in sent
    # 창 안에 원문이 있는 메시지는 다시 넣지 않는다
    window_start = diagnostics(events)["window"]["first_id"]
    assert all(max(s["ids"]) < window_start for s in used)


def test_messages_are_paired_into_scenes():
    class M:
        def __init__(self, id, role, content):
            self.id, self.role, self.content = id, role, content

    scenes = rag.build_scenes([M(1, "assistant", "어서 오세요"), M(2, "user", "안녕"), M(3, "assistant", "네"),
                               M(6, "user", "하나"), M(7, "user", "둘"), M(8, "assistant", "셋")], "하람", "지우")
    assert [s["ids"] for s in scenes] == [[1], [2, 3], [6], [7, 8]]
    assert scenes[1]["text"] == "지우: 안녕\n하람: 네" and scenes[1]["said"] == "지우: 안녕" and scenes[0]["said"] == ""


def test_fact_is_found_even_when_the_reply_is_about_something_else(monkeypatch, tmp_path):
    """실제 모델의 긴 답변에 사용자가 말한 사실이 묻혀도 찾는다."""
    import asyncio
    vectors = {"질문": [1.0, 0.0], "지우: 동생": [0.8, 0.6], "지우: 동생\n하람: 긴 답변": [0.4, 0.9165]}

    async def request(texts):
        return [vectors[t] for t in texts]

    monkeypatch.setattr(rag, "request_embeddings", request)
    db = DB(tmp_path / "s.sqlite3")
    settings = {**config.build_settings({}), "rag_mode": "lore_memory", "rag_scene_min_score": 0.55}
    scene = {"ids": [2, 3], "text": "지우: 동생\n하람: 긴 답변", "said": "지우: 동생", "open": False}
    found = asyncio.run(rag.search(db, "질문", [], [scene], settings))
    db.close()
    assert found.scenes[0]["score"] == pytest.approx(0.6, abs=0.001)


def test_failure_falls_back_to_keywords(client, haram_id, monkeypatch):
    async def broken(_texts):
        raise rag.EmbedError("임베딩 서버에 연결하지 못했어요.")

    monkeypatch.setattr(rag, "request_embeddings", broken)
    use(client, rag_mode="lore_memory")
    events = send(client, new_chat(client, haram_id), "저 고양이 이름이 뭐예요?")
    d = diagnostics(events)
    assert [h["name"] for h in d["lore"]["hits"]] == ["먹물"]
    assert "연결하지 못했어요" in d["warnings"][-1]
    assert event(events, "done")[0]["message"]["meta"]["status"] == "complete"


def test_keyword_hits_use_the_budget_first():
    def entry(i, key, **extra):
        return {"id": i, "name": key, "keys": [key], "content": "가" * 60, **extra}

    entries = [entry(1, "사과", priority=1), entry(2, "배", priority=99), entry(3, "감", priority=99, selective=True)]
    picked = select_lore(entries, "사과 주세요", 80, {2: 0.9})
    assert [h.entry["id"] for h in picked.hits] == [1] and [h.entry["id"] for h in picked.dropped] == [2]


def test_compare_separates_search_settings(client, haram_id, embeddings):
    chat_id = new_chat(client, haram_id)
    send(client, chat_id, "안녕하세요")
    use(client, rag_mode="lore")
    send(client, chat_id, "안녕하세요")
    data = client.get(f"/api/chats/{chat_id}/stats").json()
    assert data["varying"] == ["rag"] and len(data["groups"]) == 2


def _serve(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(rag.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


def test_request_runs_on_cpu(monkeypatch, tmp_path):
    import asyncio
    seen = []

    def handler(request):
        seen.append((str(request.url), json.loads(request.content)))
        return httpx.Response(200, json={"embeddings": [[3.0, 4.0]]})

    _serve(monkeypatch, handler)
    db = DB(tmp_path / "e.sqlite3")
    vector = asyncio.run(rag.embed(db, ["안녕"]))[0]
    db.close()
    url, body = seen[0]
    assert url.endswith("/api/embed") and "/v1" not in url
    assert body["options"] == {"num_gpu": 0} and body["model"] == config.EMBED_MODEL
    assert list(vector) == pytest.approx([0.6, 0.8])


@pytest.mark.parametrize("status, expected", [(404, "ollama pull"), (500, "오류(500)")])
def test_server_errors_are_explained(monkeypatch, status, expected):
    import asyncio
    _serve(monkeypatch, lambda _request: httpx.Response(status, json={"error": "x"}))
    with pytest.raises(rag.EmbedError) as caught:
        asyncio.run(rag.request_embeddings(["안녕"]))
    assert expected in str(caught.value)
