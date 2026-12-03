"""조문 키·개정 간 인용 안정성 (#60·#68). 실제 공식 HTML fixture(학칙 1453·1647·최신)를 수집기 파서로 읽는다.

2026-11-30 원천 DB 문서(#18)는 사이트 조문 ID가 개정마다 새로 매겨진다고 확인했다. 그래서 개정을 넘는 키는
(regulation_id, 조문 라벨)이고, 사이트 ID·청크 ID는 그 개정·그 색인 안에서만 쓴다. 이 파일은 그 정책을
실제 HTML과 색인 DB로 확인한다. 임베딩은 대역이다.
"""
import copy
import os
import re
import unittest
from pathlib import Path

from hsrule.official_chunking import ChunkingError, chunk_regulation, verify_chunks
from hsrule.official_indexer import index_regulation
from hsrule.official_repository import OfficialRepository
from hsrule_crawler.parser import parse_content
from tests.fakes import FakeEmbeddings, local_tokenizer

URL = os.getenv("HSRULE_TEST_DATABASE_URL")
FIXTURES = Path(__file__).with_name("fixtures") / "official"
ADDENDUM_INNER = re.compile(r"^제\d+조(?:의\d+)?$")


def revision(history: int, name: str | None = None) -> dict:
    parsed = parse_content((FIXTURES / (name or f"content_20_{history}.html")).read_text(encoding="utf-8"),
                           "한성대학교 학칙")
    return {"regulation_id": "20", "revision_id": f"20:{history}", "title": "한성대학교 학칙",
            "official_url": f"https://rule.hansung.ac.kr/lmxsrv/law/lawFullContent.do?SEQ=20&SEQ_HISTORY={history}",
            "text": parsed["text"], "articles": parsed["articles"]}


OLD, MIDDLE, LATEST = revision(1453), revision(1647), revision(1717, "content_20.html")


def chunks(item):
    return chunk_regulation(item, local_tokenizer(item["text"]), 128, 16)


def with_history_line(item: dict, line: str) -> dict:
    """규정명 바로 아래에 연혁 줄을 하나 더 넣고 조문 범위를 그만큼 민다(같은 개정을 다시 수집한 경우)."""
    changed = copy.deepcopy(item)
    cut = changed["text"].index("\n") + 1
    changed["text"] = changed["text"][:cut] + line + "\n" + changed["text"][cut:]
    for article in changed["articles"]:
        article["start"] += len(line) + 1
        article["end"] += len(line) + 1
    return changed


class LabelKeyTests(unittest.TestCase):
    def test_site_ids_change_between_revisions_but_labels_stay(self):
        middle = {a["label"]: a["id"] for a in MIDDLE["articles"]}
        latest = {a["label"]: a["id"] for a in LATEST["articles"]}
        shared = set(middle) & set(latest)
        self.assertGreaterEqual(shared, {"제1조", "제3조", "제9조", "부칙#1", "부칙(2026.4.21.공포)"})
        self.assertFalse(set(middle.values()) & set(latest.values()))  # 사이트 ID는 하나도 겹치지 않는다

    def test_chunk_article_ids_are_source_labels_or_addendum_inner_articles(self):
        for item in (OLD, MIDDLE, LATEST):
            with self.subTest(revision=item["revision_id"]):
                labels = {a["label"] for a in item["articles"]}
                addenda = [a["label"] for a in item["articles"] if a["kind"] == "addendum"]
                result = chunks(item)
                self.assertEqual(verify_chunks(item, result, local_tokenizer(item["text"]), 128), [])
                for chunk in result:
                    if chunk["kind"] not in ("article", "addendum"):
                        continue
                    article = chunk["article_id"]
                    inner = [a for a in addenda if article.startswith(a) and ADDENDUM_INNER.match(article[len(a):])]
                    self.assertTrue(article in labels or inner, article)  # 서버(#66)가 원천 라벨로 찾을 수 있다
                    self.assertEqual(chunk["kind"] == "addendum", article.startswith("부칙"))

    def test_same_label_quotes_the_same_article_text_across_revisions(self):
        def article_text(item, label):
            found = [a for a in item["articles"] if a["label"] == label]
            self.assertEqual(len(found), 1)
            return item["text"][found[0]["start"]:found[0]["end"]]

        for label in ("제1조", "제3조", "부칙#1"):
            with self.subTest(label=label):
                self.assertEqual(article_text(MIDDLE, label), article_text(LATEST, label))

    def test_history_line_shifts_offsets_and_ordinals_but_not_the_citation_key(self):
        before = chunks(LATEST)
        shifted = with_history_line(LATEST, "2026. 12. 1. 일부개정")
        after = chunks(shifted)
        self.assertEqual(verify_chunks(shifted, after, local_tokenizer(shifted["text"]), 128), [])
        # 인용 키(개정, 라벨)와 그 범위의 원문은 그대로다. 오프셋·청크 순번은 바뀔 수 있다.
        quote = lambda item, cs: {(c["revision_id"], c["article_id"], item["text"][c["source_start"]:c["source_end"]])
                                  for c in cs if c["article_id"]}
        self.assertEqual(quote(LATEST, before), quote(shifted, after))
        first = next(c for c in before if c["article_id"] == "제1조")
        moved = next(c for c in after if c["article_id"] == "제1조")
        self.assertGreater(moved["source_start"], first["source_start"])

    def test_deleted_article_and_table_stay_inside_their_article(self):
        result = chunks(LATEST)
        deleted = [c for c in result if c["article_id"] == "제17조"]
        self.assertTrue(deleted and all(c["deleted"] for c in deleted))
        self.assertFalse(any(c["deleted"] for c in result if c["article_id"] == "제9조"))
        company = [a for a in LATEST["articles"] if a["label"] == "제5조의4"][0]
        table = [c for c in result if c["article_id"] == "제5조의4"]
        self.assertTrue(table)
        self.assertTrue(all(company["start"] <= c["source_start"] < c["source_end"] <= company["end"]
                            for c in table if c["source_start"] >= company["start"]))
        self.assertIn("학교기업", "".join(c["content"] for c in table))

    def test_empty_site_id_is_accepted_and_label_is_the_key(self):
        item = copy.deepcopy(LATEST)
        for article in item["articles"]:
            if article["kind"] == "addendum":
                article["id"] = ""  # 부칙 본문 블록이 없으면 수집기는 빈 ID를 낸다(parser.py)
        result = chunks(item)
        self.assertEqual(verify_chunks(item, result, local_tokenizer(item["text"]), 128), [])
        addendum = [c for c in result if c["article_id"].startswith("부칙")]
        self.assertTrue(addendum and all(c["source_id"] == "" for c in addendum))

    def test_duplicate_label_is_rejected_like_the_source_db(self):
        item = copy.deepcopy(LATEST)
        item["articles"][1]["label"] = item["articles"][0]["label"]
        with self.assertRaises(ChunkingError):
            chunks(item)

    def test_duplicate_article_number_keeps_the_disambiguated_label(self):
        parsed = parse_content((FIXTURES / "content_85_1584.html").read_text(encoding="utf-8"), "계약직원 평정내규")
        item = {"regulation_id": "85", "revision_id": "85:1584", "title": "계약직원 평정내규",
                "official_url": "https://rule.hansung.ac.kr/x", "text": parsed["text"], "articles": parsed["articles"]}
        ids = {c["article_id"] for c in chunks(item)}
        self.assertTrue({"제9조", "제9조#2", "부칙#1", "부칙#4"} <= ids)


@unittest.skipUnless(URL, "set HSRULE_TEST_DATABASE_URL to a disposable PostgreSQL with pgvector")
class ArticleKeyIndexTests(unittest.TestCase):
    def setUp(self):
        self.repo = OfficialRepository(URL)
        self.repo.initialize()
        self.repo.rebuild()
        self.embeddings = FakeEmbeddings(OLD["text"] + MIDDLE["text"] + LATEST["text"])

    def test_label_finds_the_same_article_in_current_and_previous_revisions(self):
        index_regulation(MIDDLE, self.repo, self.embeddings)
        index_regulation(LATEST, self.repo, self.embeddings)
        current = self.repo.article_chunks("20", "제1조")
        previous = self.repo.article_chunks("20", "제 1 조", revision_id="20:1647")
        self.assertEqual({c["revision_id"] for c in current}, {"20:1717"})
        self.assertEqual({c["revision_id"] for c in previous}, {"20:1647"})
        self.assertEqual("".join(c["content"] for c in current), "".join(c["content"] for c in previous))
        self.assertNotEqual({c["source_article_id"] for c in current}, {c["source_article_id"] for c in previous})
        self.assertEqual(self.repo.article_chunks("20", "제5조의4", revision_id="20:1647"), [])  # 그 개정엔 없다

    def test_article_lookup_respects_visibility(self):
        index_regulation(dict(LATEST, visibility="private"), self.repo, self.embeddings)
        self.assertEqual(self.repo.article_chunks("20", "제1조"), [])
        self.assertTrue(self.repo.article_chunks("20", "제1조", include_private=True))

    def test_migration_adds_the_article_key_index(self):
        with self.repo.cursor() as cursor:
            cursor.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'hs_reg_chunks_article_key'")
            self.assertIn("(regulation_id, article_id, revision_id)", cursor.fetchone()["indexdef"])


if __name__ == "__main__":
    unittest.main()
