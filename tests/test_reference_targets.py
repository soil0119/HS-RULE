"""#57 조 교차 참조의 대상 구분·대상 ID 보존. 실제 공식 HTML fixture(연계전공 시행세칙·정관)를 포함한다."""
import os
import unittest
from pathlib import Path

from hsrule.official_chunking import chunk_regulation, classify_references, extract_references, title_catalog
from hsrule_crawler.parser import parse_content
from tests.fakes import FakeEmbeddings, local_tokenizer

URL = os.getenv("HSRULE_TEST_DATABASE_URL")
FIXTURES = Path(__file__).with_name("fixtures") / "official"


def targets(content, title, own="", catalog=None):
    return [(item["article"], item["target"], item["name"], item["regulation_id"])
            for item in classify_references(content, own, title, catalog)]


class ClassificationTests(unittest.TestCase):
    def test_each_target_kind(self):
        title = "연계전공 시행세칙"
        self.assertEqual(targets("제5조에 따른다", title), [("제5조", "self", "", None)])
        self.assertEqual(targets("이 세칙 제5조", title), [("제5조", "self", "세칙", None)])
        self.assertEqual(targets("연계전공 시행세칙 제5조", title), [("제5조", "self", "시행세칙", None)])
        self.assertEqual(targets("학칙 제37조", title, catalog={"학칙": "20"}), [("제37조", "internal", "학칙", "20")])
        self.assertEqual(targets("「학사운영규정」 제5조", title, catalog={"학사운영규정": "31"}),
                         [("제5조", "internal", "학사운영규정", "31")])
        self.assertEqual(targets("학사운영규정 제5조", title), [("제5조", "internal", "학사운영규정", None)])  # 목록 없음
        self.assertEqual(targets("「고등교육법 시행령」 제2조", title), [("제2조", "external", "고등교육법 시행령", None)])
        self.assertEqual(targets("부칙 제2조에 따른다", title), [("제2조", "addendum", "부칙", None)])
        self.assertEqual(targets("부칙(2016.2.3공포) 제1조", title), [("제1조", "addendum", "부칙", None)])
        self.assertEqual(targets("규정 제9조", title), [("제9조", "unresolved", "규정", None)])
        self.assertEqual(targets("장학 규정 제4조", title, catalog={"장학규정": "40"}),
                         [("제4조", "internal", "장학규정", "40")])  # 띄어 쓴 다른 규정 이름도 목록으로 찾는다

    def test_same_law_refers_to_the_law_named_before(self):
        content = "「고등교육법」 제8조에 따르고, 같은 법 제11조와 동법 제12조를 준용한다."
        self.assertEqual(targets(content, "한성대학교 학칙"),
                         [("제8조", "external", "고등교육법", None), ("제11조", "external", "고등교육법", None),
                          ("제12조", "external", "고등교육법", None)])
        self.assertEqual(targets("같은 법 제3조", "한성대학교 학칙"), [("제3조", "external", "법", None)])

    def test_chained_references_keep_the_target_and_own_article_is_dropped(self):
        self.assertEqual(targets("학칙 제37조제2항 및 제38조, 이 세칙 제5조", "연계전공 시행세칙", "제5조"),
                         [("제37조", "internal", "학칙", None), ("제38조", "internal", "학칙", None)])
        self.assertEqual(targets("제1조 이 규정은 공포한 날부터 시행한다.", "학사운영규정", "부칙#1제1조"), [])

    def test_only_self_references_are_expanded(self):
        content = "학칙 제37조, 부칙 제2조, 「고등교육법」 제8조, 규정 제9조 및 이 세칙 제5조"
        self.assertEqual(extract_references(content, "제1조", "연계전공 시행세칙"), ["제5조"])

    def test_catalog_uses_titles_former_names_and_short_names(self):
        catalog = title_catalog([
            {"regulation_id": "20", "title": "한성대학교 학칙"},
            {"regulation_id": "31", "title": "학사운영규정", "former_names": ["학사 운영 규정(구)"]},
            {"regulation_id": "40", "title": "장학규정"}, {"regulation_id": "41", "title": "장학 규정"},
            {"regulation_id": "50", "title": "폐지된 규정", "abolished": True},
        ])
        self.assertEqual(catalog["학칙"], "20")
        self.assertEqual(catalog["한성대학교학칙"], "20")
        self.assertEqual(catalog["학사운영규정"], "31")
        self.assertEqual(catalog["학사운영규정(구)"], "31")
        self.assertNotIn("장학규정", catalog)  # 같은 이름이 둘이면 어느 쪽인지 모른다
        self.assertNotIn("폐지된규정", catalog)


class RealFixtureTests(unittest.TestCase):
    def item(self, name, rid, title):
        parsed = parse_content((FIXTURES / name).read_text(encoding="utf-8"), title)
        return {"regulation_id": rid, "revision_id": f"{rid}:1", "title": title,
                "official_url": f"https://rule.hansung.ac.kr/{rid}", "text": parsed["text"], "articles": parsed["articles"]}

    def test_rule_article_37_from_the_minor_rules_points_to_the_university_rules(self):
        item = self.item("content_118_history.html", "118", "연계전공 시행세칙")
        chunks = chunk_regulation(item, local_tokenizer(item["text"]), catalog={"학칙": "20"})
        first = next(c for c in chunks if c["article_id"] == "제1조")
        self.assertNotIn("제37조", first["references"])  # 자기 규정 제37조로 바뀌지 않는다
        self.assertEqual(first["reference_targets"],
                         [{"article": "제37조", "target": "internal", "name": "학칙", "regulation_id": "20"}])

    def test_external_law_articles_in_the_articles_of_association_stay_external(self):
        item = self.item("content_18_reference.html", "18", "학교법인 한성학원 정관")
        chunks = chunk_regulation(item, local_tokenizer(item["text"]))
        article = [c for c in chunks if c["article_id"] == "제124조"]
        refs = [r for c in article for r in c["references"]]
        external = [t for c in article for t in c["reference_targets"]]
        self.assertEqual(refs, ["제123조"])
        self.assertEqual({(t["article"], t["target"]) for t in external}, {("제2조", "external"), ("제8조", "external")})
        self.assertTrue(all("국민권익위원회" in t["name"] for t in external))


@unittest.skipUnless(URL, "set HSRULE_TEST_DATABASE_URL to a disposable PostgreSQL with pgvector")
class StoredTargetTests(unittest.TestCase):
    def test_targets_are_stored_returned_and_never_expanded(self):
        from hsrule.official_indexer import sync_snapshot
        from hsrule.official_repository import OfficialRepository
        from hsrule.official_retrieval import HybridRetriever

        rules = {"regulation_id": "20", "revision_id": "20:1", "title": "한성대학교 학칙",
                 "official_url": "https://rule.example/20",
                 "text": "한성대학교 학칙\n제 37 조 (연계전공)\n연계전공을 둘 수 있다.\n"}
        minor = {"regulation_id": "118", "revision_id": "118:1", "title": "연계전공 시행세칙",
                 "official_url": "https://rule.example/118",
                 "text": "연계전공 시행세칙\n제 1 조 (목적)\n본 시행세칙은 학칙 제37조 제4항에 의하여 연계전공 세부사항을 정한다.\n"
                         "제 37 조 (세칙의 다른 조)\n세칙 고유 내용이다.\n"}
        repo = OfficialRepository(URL)
        repo.initialize()
        repo.rebuild()
        embeddings = FakeEmbeddings(rules["text"] + minor["text"])
        sync_snapshot([rules, minor], repo, embeddings, preflight=False)
        chunk = next(c for c in repo.chunks_of("118:1") if c["article_id"] == "제1조")
        with repo.cursor() as cursor:
            cursor.execute("SELECT refs, ref_targets FROM hs_reg_chunks WHERE id = %s", (chunk["id"],))
            row = cursor.fetchone()
        self.assertEqual(row["refs"], [])
        self.assertEqual(row["ref_targets"],
                         [{"article": "제37조", "target": "internal", "name": "학칙", "regulation_id": "20"}])
        hits = HybridRetriever(repo, embeddings).search("연계전공 시행세칙 목적", regulation_ids=["118"])
        first = next(h for h in hits if h["article_id"] == "제1조")
        self.assertEqual(first["ref_targets"][0]["regulation_id"], "20")
        # 세칙 자신의 제37조가 '학칙 제37조' 참조로 근거에 붙지 않는다.
        self.assertFalse(any(h["found_by"] == ["reference"] and h["article_id"] == "제37조" for h in hits))


if __name__ == "__main__":
    unittest.main()
