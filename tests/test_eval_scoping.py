"""평가가 조문 라벨만이 아니라 규정까지 구분해 정답을 센다(전체 스냅샷에는 제5조가 규정마다 있다)."""
import json
import unittest
from pathlib import Path

from scripts import run_rag_eval as ev

CASES = [json.loads(line) for line in
         (Path(__file__).resolve().parents[1] / "eval/regulation_eval.jsonl").read_text(encoding="utf-8").splitlines()
         if line.strip()]


def by_id(case_id):
    return next(case for case in CASES if case["id"] == case_id)


class ScopedTargetsTests(unittest.TestCase):
    def test_same_label_in_another_regulation_is_not_a_hit(self):
        targets = ev.case_targets(by_id("multi-course-max-credit"))  # 수강신청에 관한 세칙(112) 제5조
        right = ev.hit_key(targets, "112", "제5조")
        wrong = ev.hit_key(targets, "20", "제5조")  # 학칙에도 제5조가 있다
        self.assertEqual(ev.case_rank([wrong, right], targets["expected"], targets["required"]), 2)
        self.assertIsNone(ev.case_rank([wrong], targets["expected"], targets["required"]))
        self.assertFalse(ev.citation_matches([wrong], targets["expected"], targets["required"]))
        self.assertTrue(ev.citation_matches([right], targets["expected"], targets["required"]))

    def test_alternative_regulation_is_accepted_only_for_its_own_article(self):
        targets = ev.case_targets(by_id("wrong-name-early-grad"))
        self.assertTrue(ev.citation_matches([ev.hit_key(targets, "20", "제40조")], targets["expected"]))
        self.assertTrue(ev.citation_matches([ev.hit_key(targets, "104", "제30조의2")], targets["expected"]))
        # 학사운영규정 제40조(수업준수 의무)는 조기졸업과 무관하다.
        self.assertFalse(ev.citation_matches([ev.hit_key(targets, "104", "제40조")], targets["expected"]))
        self.assertEqual(targets["regulations"], {"20", "104"})

    def test_case_without_regulation_id_keeps_label_only_matching(self):
        targets = ev.case_targets({"expected_articles": ["제32조"]})
        self.assertFalse(targets["scoped"])
        self.assertEqual(ev.hit_key(targets, "999", "제32조"), "제32조")
        self.assertEqual(targets["regulations"], set())

    def test_required_articles_are_scoped_too(self):
        case = by_id("short-credit")  # 본칙 제34조 + 부칙 경과조치가 모두 필요
        targets = ev.case_targets(case)
        self.assertEqual(targets["required"], ["20:제34조"])
        self.assertIsNone(ev.case_rank(["112:제34조"], targets["expected"], targets["required"]))


if __name__ == "__main__":
    unittest.main()
