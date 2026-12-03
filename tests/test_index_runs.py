"""#56 실행 상태(정상 종료 여부·중단·재시도 대상), #24·#25 임베딩 모델 버전 식별. 임베딩은 대역이다."""
import io
import json
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

from hsrule.official_indexer import (IndexingError, embedding_version, index_regulation, main, run_status,
                                     sync_snapshot, validate_embeddings)
from hsrule.official_repository import IndexConsistencyError, OfficialRepository
from tests.fakes import FakeEmbeddings

URL = os.getenv("HSRULE_TEST_DATABASE_URL")
TEXT = (Path(__file__).with_name("fixtures") / "hansung_rules_excerpt.txt").read_text(encoding="utf-8")


def reg(reg_id="20", rev="20:1", text=TEXT, **extra):
    return {"regulation_id": reg_id, "revision_id": rev, "title": "한성대학교 학칙",
            "official_url": f"https://rule.example/{reg_id}", "text": text, **extra}


class VersionTests(unittest.TestCase):
    def test_version_identifies_tokenizer_and_is_cached(self):
        first, same, other = FakeEmbeddings(TEXT), FakeEmbeddings(TEXT), FakeEmbeddings(TEXT + "새 글자 ㉿")
        version = embedding_version(first)
        self.assertEqual(set(version), {"model", "revision", "tokenizer_sha256", "dim"})
        self.assertEqual((version["model"], version["dim"]), ("fake-char-bigram-384", 384))
        self.assertEqual(version, embedding_version(same))  # 같은 토크나이저면 같은 값
        self.assertNotEqual(version["tokenizer_sha256"], embedding_version(other)["tokenizer_sha256"])
        self.assertIs(embedding_version(first), version)

    def test_preflight_reports_the_version_and_numbers(self):
        result = validate_embeddings(FakeEmbeddings(TEXT + "조기졸업은일곱학기만에가능하다교내주차요금시간당원"))
        for key in ("model", "revision", "tokenizer_sha256", "max_input_tokens", "dim", "unknown_token_ratio",
                    "korean_similar", "korean_unrelated"):
            self.assertIn(key, result)
        self.assertEqual(result["dim"], 384)

    def test_model_revision_is_pinned_from_argument_or_environment(self):
        from hsrule.embeddings import LocalEmbeddings

        calls = []
        fake_module = types.SimpleNamespace(SentenceTransformer=lambda name, revision=None: calls.append((name, revision)))
        with mock.patch.dict(sys.modules, {"sentence_transformers": fake_module}):
            LocalEmbeddings(revision="abc123")._model
            with mock.patch.dict(os.environ, {"EMBEDDING_MODEL_REVISION": "def456"}):
                LocalEmbeddings()._model
            with mock.patch.dict(os.environ, {"EMBEDDING_MODEL_REVISION": ""}):
                LocalEmbeddings()._model
        self.assertEqual([revision for _, revision in calls], ["abc123", "def456", None])


@unittest.skipUnless(URL, "set HSRULE_TEST_DATABASE_URL to a disposable PostgreSQL with pgvector")
class RunStatusTests(unittest.TestCase):
    def setUp(self):
        self.repo = OfficialRepository(URL)
        self.repo.initialize()
        self.repo.rebuild()
        with self.repo.cursor() as cursor:
            cursor.execute("DELETE FROM hs_reg_index_runs")
        self.emb = FakeEmbeddings(TEXT + "개정 규정")

    def test_preflight_failure_is_a_recorded_aborted_run(self):
        sync_snapshot([reg()], self.repo, self.emb)
        with mock.patch("hsrule.official_indexer.validate_embeddings", side_effect=IndexingError("한국어 구분 실패")):
            with self.assertRaises(IndexingError):
                sync_snapshot([reg()], self.repo, self.emb)
        run = self.repo.last_run()  # 수정 전: 사전검증 실패는 기록되지 않아 직전 성공이 마지막 실행으로 보였다
        self.assertEqual((run["status"], run["completed"], run["ok"]), ("aborted", False, False))
        self.assertEqual(run["report"]["aborted"]["stage"], "preflight")
        self.assertEqual(self.repo.last_successful_run()["status"], "succeeded")
        status = run_status(self.repo)
        self.assertTrue(status["retry"])
        self.assertEqual(status["aborted"]["stage"], "preflight")

    def test_success_partial_and_abort_are_distinguished(self):
        sync_snapshot([reg()], self.repo, self.emb)
        self.assertEqual((self.repo.last_run()["status"], self.repo.last_run()["completed"]), ("succeeded", True))
        report = sync_snapshot([reg(), reg("31", "31:1", official_url="")], self.repo, self.emb)
        self.assertEqual(len(report["failed"]), 1)
        run = self.repo.last_run()
        self.assertEqual((run["status"], run["completed"], run["ok"]), ("partial", True, False))
        status = run_status(self.repo)
        self.assertEqual((status["failed"], status["retry"]), (["31"], True))
        self.assertEqual(status["pending_revisions"], ["31:1"])

        class DeleteFails(OfficialRepository):
            def delete_regulation(self, regulation_id):
                raise RuntimeError("삭제 실패")

        sync_snapshot([reg("30", "30:1")], self.repo, self.emb)
        with self.assertRaises(RuntimeError):
            sync_snapshot([reg()], DeleteFails(URL), self.emb, complete=True)
        run = self.repo.last_run()
        self.assertEqual((run["status"], run["report"]["aborted"]["stage"]), ("aborted", "remove_missing"))

    def test_interrupted_run_lists_pending_revisions_and_retry_finishes(self):
        calls = {"n": 0}
        original = index_regulation

        def interrupt_second(regulation, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise KeyboardInterrupt  # 사람이 중간에 멈춘 경우(규정별 오류가 아니라 실행 중단)
            return original(regulation, *args, **kwargs)

        snapshot = [reg(), reg("40", "40:1", TEXT.replace("조기졸업", "조기 졸업")), reg("41", "41:1")]
        with mock.patch("hsrule.official_indexer.index_regulation", interrupt_second):
            with self.assertRaises(KeyboardInterrupt):
                sync_snapshot(snapshot, self.repo, self.emb)
        status = run_status(self.repo)
        self.assertEqual((status["status"], status["pending_revisions"], status["retry"]),
                         ("aborted", ["40:1", "41:1"], True))
        sync_snapshot(snapshot, self.repo, self.emb)  # 같은 스냅샷으로 다시 실행하면 이어서 끝난다
        status = run_status(self.repo)
        self.assertEqual((status["status"], status["pending_revisions"], status["retry"]), ("succeeded", [], False))

    def test_abolished_revisions_are_not_pending(self):
        sync_snapshot([reg(), reg("50", "50:2", abolished=True)], self.repo, self.emb)
        self.assertEqual(run_status(self.repo)["pending_revisions"], [])

    def test_status_column_has_a_default_and_rejects_unknown_values(self):
        run_id = self.repo.start_run("m", [])
        self.assertEqual(self.repo.last_run()["status"], "running")
        import psycopg2

        with self.assertRaises(psycopg2.errors.CheckViolation), self.repo.cursor() as cursor:
            cursor.execute("UPDATE hs_reg_index_runs SET status = 'done' WHERE id = %s", (run_id,))

    def test_status_cli(self):
        sync_snapshot([reg()], self.repo, self.emb)
        with mock.patch.dict(os.environ, {"DATABASE_URL": URL}), mock.patch("sys.stdout", new=io.StringIO()) as out:
            self.assertEqual(main(["indexer", "--status"]), 0)
        printed = json.loads(out.getvalue())
        self.assertEqual((printed["status"], printed["retry"]), ("succeeded", False))
        self.assertEqual(printed["preflight"]["dim"], 384)
        self.assertEqual(printed["embedding_version"]["model"], "fake-char-bigram-384")


@unittest.skipUnless(URL, "set HSRULE_TEST_DATABASE_URL to a disposable PostgreSQL with pgvector")
class ModelVersionIndexTests(unittest.TestCase):
    def setUp(self):
        self.repo = OfficialRepository(URL)
        self.repo.initialize()
        self.repo.rebuild()

    def test_same_model_name_with_a_different_tokenizer_is_not_mixed_in(self):
        first, other = FakeEmbeddings(TEXT), FakeEmbeddings(TEXT + "다른 어휘 ㉿")
        index_regulation(reg(), self.repo, first)
        index_regulation(reg("21", "21:1"), self.repo, first)
        self.assertEqual(self.repo.index_meta()["embedding_version"], embedding_version(first))
        self.assertEqual(self.repo.get_revision("20:1")["embedding_version"], embedding_version(first))
        with self.assertRaises(IndexConsistencyError) as caught:
            index_regulation(reg("22", "22:1"), self.repo, other)
        self.assertIn("모델 버전", str(caught.exception))

    def test_duplicate_detection_uses_the_version(self):
        first = FakeEmbeddings(TEXT)
        self.assertEqual(index_regulation(reg(), self.repo, first)["status"], "indexed")
        self.assertEqual(index_regulation(reg(), self.repo, FakeEmbeddings(TEXT))["status"], "unchanged")
        other = FakeEmbeddings(TEXT + "다른 어휘 ㉿")  # 이 개정만 있는 색인이면 다시 임베딩해 교체한다(재구축과 같다)
        self.assertEqual(index_regulation(reg(), self.repo, other)["status"], "indexed")
        self.assertEqual(self.repo.index_meta()["embedding_version"], embedding_version(other))

    def test_legacy_index_without_a_version_is_filled_in(self):
        first = FakeEmbeddings(TEXT)
        index_regulation(reg(), self.repo, first)
        with self.repo.cursor() as cursor:  # 0006 이전에 만든 색인(버전 없음)을 흉내 낸다
            cursor.execute("UPDATE hs_reg_index_meta SET embedding_version = NULL")
            cursor.execute("UPDATE hs_reg_revisions SET embedding_version = NULL")
        self.assertEqual(index_regulation(reg(), self.repo, first)["status"], "unchanged")
        index_regulation(reg("21", "21:1"), self.repo, first)
        self.assertEqual(self.repo.index_meta()["embedding_version"], embedding_version(first))


if __name__ == "__main__":
    unittest.main()
