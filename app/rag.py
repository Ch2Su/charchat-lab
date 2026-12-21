"""뜻으로 찾기(RAG): 키워드가 없어도 관련 있는 로어와 옛 장면을 찾아 프롬프트에 넣는다.

- 로어: 키워드로 걸리지 않은 항목을 이번 입력과 뜻이 가까운 순으로 더 찾는다(lore, lore_memory).
  selective 항목은 만든 사람이 조건을 좁혀 둔 것이라 뜻으로는 찾지 않는다.
- 옛 장면: 대화 창 밖으로 밀려난(요약됐거나 잘린) 주고받기에서 찾는다(lore_memory).
  지금 경로 위의 메시지만 보므로 다른 가지의 일이 섞이지 않는다.
- 임베딩은 Ollama의 /api/embed로 만든다. /v1/embeddings로는 num_gpu를 보낼 수 없어서 따로 부른다.
  기본은 CPU라 대화 모델이나 다른 작업이 쓰는 GPU 메모리를 건드리지 않는다.
- 벡터는 글 내용의 해시로 DB에 저장한다. 로어나 메시지를 고치면 해시가 달라져 저절로 새로 만든다.
- 임베딩 서버가 꺼져 있어도 대화는 이어진다. 그 턴은 키워드로만 찾고 이유를 경고로 남긴다.
"""
from __future__ import annotations

import hashlib
import math
import time
from array import array
from dataclasses import dataclass, field

import httpx

from . import config
from .db import DB
from .tokens import estimate_tokens

EMBED_MAX_CHARS = 2000   # 임베딩에 넣는 글의 최대 길이
EMBED_BATCH = 16         # 한 번에 보내는 글 수
SCENE_MAX_CHARS = 700    # 프롬프트에 넣는 장면 하나의 최대 길이
CANDIDATES_SHOWN = 5     # 계측 패널에 보여 줄 후보 수


class EmbedError(Exception):
    pass


@dataclass
class Found:
    """찾은 결과. lore는 {로어 id: 점수}, scenes는 프롬프트에 넣을 옛 장면(시간순)."""

    lore: dict[int, float] = field(default_factory=dict)
    scenes: list[dict] = field(default_factory=list)
    info: dict = field(default_factory=dict)


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))


_dot = getattr(math, "sumprod", _dot)  # Python 3.12부터 있는 빠른 내적


def _normalize(vector: list[float]) -> array:
    size = math.sqrt(_dot(vector, vector))
    return array("f", [v / size for v in vector] if size else vector)


async def request_embeddings(texts: list[str]) -> list[list[float]]:
    body = {"model": config.EMBED_MODEL, "input": texts, "truncate": True, "keep_alive": config.EMBED_KEEP_ALIVE}
    if config.EMBED_CPU:
        body["options"] = {"num_gpu": 0}
    try:
        async with httpx.AsyncClient(timeout=config.EMBED_TIMEOUT) as client:
            response = await client.post(f"{config.EMBED_BASE_URL}/api/embed", json=body)
    except httpx.TimeoutException as exc:
        raise EmbedError(f"임베딩이 {config.EMBED_TIMEOUT:g}초 안에 끝나지 않았어요.") from exc
    except httpx.HTTPError as exc:
        raise EmbedError(f"임베딩 서버({config.EMBED_BASE_URL})에 연결하지 못했어요.") from exc
    if response.status_code == 404:
        raise EmbedError(f"임베딩 모델이 없어요. 터미널에서 'ollama pull {config.EMBED_MODEL}'로 받아 주세요.")
    if response.status_code != 200:
        raise EmbedError(f"임베딩 서버 오류({response.status_code}): {response.text[:200]}")
    try:
        vectors = response.json()["embeddings"]
    except (ValueError, KeyError, TypeError) as exc:
        raise EmbedError("임베딩 서버의 답을 읽지 못했어요.") from exc
    if len(vectors) != len(texts) or not all(vectors):
        raise EmbedError("임베딩 서버가 보낸 벡터 수가 맞지 않아요.")
    return vectors


async def embed(db: DB, texts: list[str]) -> list[array]:
    """글마다 길이 1인 벡터를 준다. DB에 있으면 그대로 쓰고, 없는 것만 만들어 저장한다."""
    texts = [t[:EMBED_MAX_CHARS] for t in texts]
    hashes = [text_hash(t) for t in texts]
    known = db.get_embeddings(config.EMBED_MODEL, hashes)
    missing = {h: t for h, t in zip(hashes, texts) if h not in known}
    todo = list(missing.items())
    for start in range(0, len(todo), EMBED_BATCH):
        batch = todo[start:start + EMBED_BATCH]
        vectors = [_normalize(v) for v in await request_embeddings([t for _, t in batch])]
        fresh = {h: v for (h, _), v in zip(batch, vectors)}
        db.add_embeddings(config.EMBED_MODEL, fresh)
        known.update(fresh)
    return [known[h] for h in hashes]


def similarity(a: array, b: array) -> float:
    return _dot(a, b) if len(a) == len(b) else 0.0


def lore_text(entry: dict) -> str:
    """로어의 이름과 키워드도 함께 넣는다. 정규식 키는 뜻이 없으므로 뺀다."""
    keys = ", ".join(k for k in entry.get("keys", []) if k.strip() and not k.startswith("/"))
    return "\n".join(part for part in (entry.get("name", ""), keys, entry.get("content", "")) if part.strip())


def lore_candidates(entries: list[dict], selected: set[int]) -> list[dict]:
    return [e for e in entries
            if e.get("enabled", True) and not e.get("constant") and not e.get("selective")
            and e.get("id") not in selected and (e.get("content") or "").strip()]


def build_scenes(messages: list, char: str, user: str) -> list[dict]:
    """메시지를 '사용자 말 + 이어진 답변' 한 쌍씩 묶는다. said는 그중 사용자 말만 모은 것이다.

    실제 모델의 답변은 길어서, 쌍을 통째로만 재면 사용자가 말한 사실이 답변에 묻혀 점수가 낮아진다.
    그래서 사용자 말과 쌍 전체의 점수를 따로 재서 평균을 쓴다(search).
    """
    scenes: list[dict] = []
    for m in messages:
        line = f"{user if m.role == 'user' else char}: {m.content.strip()}"
        if m.role == "assistant" and scenes and scenes[-1]["open"]:
            scenes[-1]["ids"].append(m.id)
            scenes[-1]["text"] += f"\n{line}"
            scenes[-1]["open"] = False
        else:
            scenes.append({"ids": [m.id], "text": line, "said": line if m.role == "user" else "",
                           "open": m.role == "user"})
    return scenes


def clip(text: str, limit: int = SCENE_MAX_CHARS) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


async def search(db: DB, query: str, lore: list[dict], scenes: list[dict], settings: dict) -> Found:
    """이번 입력과 뜻이 가까운 로어와 장면을 고른다. 실패하면 info.error만 채워 돌려준다."""
    found = Found(info={"mode": settings["rag_mode"], "model": config.EMBED_MODEL,
                        "min_score": settings["rag_min_score"],
                        "scene_min_score": settings["rag_scene_min_score"], "lore": [], "scenes": [], "ms": 0, "error": None})
    if not lore and not scenes:
        return found
    started = time.perf_counter()
    try:
        vectors = await embed(db, [query, *map(lore_text, lore), *(s["text"] for s in scenes),
                                   *(s["said"] or s["text"] for s in scenes)])
    except EmbedError as exc:
        found.info["error"] = str(exc)
        found.info["ms"] = round((time.perf_counter() - started) * 1000)
        return found
    target, rest = vectors[0], vectors[1:]
    scores = [similarity(target, v) for v in rest]
    top_k = settings["rag_top_k"]

    ranked = sorted(zip(lore, scores), key=lambda item: -item[1])
    for rank, (entry, score) in enumerate(ranked):
        used = rank < top_k and score >= settings["rag_min_score"]
        if used:
            found.lore[entry["id"]] = round(score, 3)
        if used or rank < CANDIDATES_SHOWN:
            found.info["lore"].append({"name": entry.get("name", ""), "score": round(score, 3), "used": used})

    budget, taken = settings["rag_token_budget"], []
    whole, said = scores[len(lore):len(lore) + len(scenes)], scores[len(lore) + len(scenes):]
    ranked = sorted(zip(scenes, ((a + b) / 2 for a, b in zip(whole, said))), key=lambda item: -item[1])
    for rank, (scene, score) in enumerate(ranked):
        text = clip(scene["text"])
        tokens = estimate_tokens(text)
        used = len(taken) < top_k and score >= settings["rag_scene_min_score"] and tokens <= budget
        if used:
            budget -= tokens
            taken.append({"ids": scene["ids"], "text": text, "tokens": tokens, "score": round(score, 3)})
        if used or rank < CANDIDATES_SHOWN:
            found.info["scenes"].append({"ids": scene["ids"], "text": clip(scene["text"], 120),
                                         "score": round(score, 3), "tokens": tokens, "used": used})
    found.scenes = sorted(taken, key=lambda s: s["ids"][0])
    found.info["ms"] = round((time.perf_counter() - started) * 1000)
    return found


def run_condition(settings: dict) -> str | None:
    """비교 탭에서 행을 나눌 실행 조건. 꺼져 있으면 None이라 이 기능이 없던 때의 기록과 한 행에 묶인다."""
    if settings["rag_mode"] == "off":
        return None
    return (f"{settings['rag_mode']} · {config.EMBED_MODEL} · 로어 {settings['rag_min_score']:g}, "
            f"장면 {settings['rag_scene_min_score']:g} 이상 · {settings['rag_top_k']}개 · 장면 {settings['rag_token_budget']}토큰")
