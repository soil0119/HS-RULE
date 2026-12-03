"""업로드 PDF(규정집 등)를 RAG 색인에 넣고 실제 페이지로 인용한다(#28).

웹에 올린 PDF(web_documents·web_document_pages, @neicebee)의 페이지 텍스트를 공식 규정과 같은 색인(hs_reg_*)에
넣는다. 청크마다 원문 범위에 해당하는 실제 페이지(page_start/page_end)를 남기고, 답변 출처는 서버 PDF 계약
({document_id, page_start, page_end, chunk_id, score})으로 낸다. URL은 서버가 만든다(/documents/<id>/file#page=N).

    python -m hsrule.pdf_index --sync     # 보관소의 모든 PDF를 색인하고 지워진 문서를 색인에서 뺀다
"""
import bisect
import hashlib
import json
import os
import sys
import time

PREFIX = "pdf-"
PAGE_SEPARATOR = "\n\n"
WATCH_INTERVAL = 60


def regulation_id(document_id: str) -> str:
    return f"{PREFIX}{document_id}"


def is_pdf_regulation(value: str) -> bool:
    return str(value).startswith(PREFIX)


def document_text(pages) -> tuple[str, list[int], list[int]]:
    """페이지 텍스트를 이어 붙이고 각 페이지의 시작 위치와 페이지 번호를 돌려준다. 빈 페이지는 번호만 건너뛴다."""
    parts, starts, numbers, position = [], [], [], 0
    for page in sorted(pages, key=lambda item: item["page_number"]):
        text = (page.get("text") or "").strip()
        if not text:
            continue
        if parts:
            parts.append(PAGE_SEPARATOR)
            position += len(PAGE_SEPARATOR)
        starts.append(position)
        numbers.append(int(page["page_number"]))
        parts.append(text)
        position += len(text)
    return "".join(parts), starts, numbers


def page_range(starts: list[int], numbers: list[int], start: int, end: int) -> tuple[int, int]:
    """원문 범위 [start, end)가 걸친 첫 페이지와 마지막 페이지."""
    first = numbers[max(0, bisect.bisect_right(starts, start) - 1)]
    last = numbers[max(0, bisect.bisect_right(starts, max(start, end - 1)) - 1)]
    return first, last


def to_regulation(document: dict) -> dict:
    """{document_id, title, visibility, content_hash, pages:[{page_number, text}]} → 색인기 입력."""
    text, starts, numbers = document_text(document["pages"])
    if not text:
        raise ValueError("텍스트가 있는 페이지가 없습니다(스캔 PDF는 OCR이 필요합니다).")
    document_id = document["document_id"]
    return {"regulation_id": regulation_id(document_id),
            "revision_id": f"{regulation_id(document_id)}:{document['content_hash'][:12]}",
            "title": document["title"], "official_url": f"/documents/{document_id}/file",
            "visibility": document.get("visibility", "private"), "text": text,
            "source_kind": "pdf", "page_starts": starts, "page_numbers": numbers}


def index_document(document: dict, repository, embeddings, **options) -> dict:
    """업로드 문서 한 건을 색인한다. 내용이 같으면 다시 임베딩하지 않는다(unchanged)."""
    from hsrule.official_indexer import index_regulation

    return index_regulation(to_regulation(document), repository, embeddings, **options)


def remove_document(repository, document_id: str) -> int:
    """문서를 지우면 색인에서도 뺀다. 지운 개정 수를 돌려준다."""
    return repository.delete_regulation(regulation_id(document_id))


def sync_documents(store, repository, embeddings, *, initialize=False) -> dict:
    """보관 PDF를 색인하고 사라진 문서를 걷어낸다. 다른 동기화가 진행 중이면 건너뛴다."""
    report = {"indexed": [], "unchanged": [], "rescoped": [], "failed": [], "removed": []}
    with repository.pdf_sync_lock() as acquired:
        if not acquired:
            return dict(report, busy=True)
        if initialize:
            repository.initialize()
        for metadata in store.list(include_private=True):
            try:
                source = store.get(metadata.id, include_private=True, include_pages=True)
                if source is None:
                    continue
                current = source.metadata
                document = {"document_id": current.id, "title": current.title, "visibility": current.visibility,
                            "content_hash": current.content_hash, "pages": [page.model_dump() for page in source.pages]}
                result = index_document(document, repository, embeddings)
                report[result["status"]].append(current.id)
            except Exception as error:  # One document's failure is retried separately on the next pass.
                report["failed"].append({"document_id": metadata.id, "error": type(error).__name__})

        # Read the complete catalog again after embedding, which may outlast an upload or deletion.
        present = {metadata.id for metadata in store.list(include_private=True)}
        for indexed in repository.regulation_ids():
            if not is_pdf_regulation(indexed):
                continue
            document_id = indexed[len(PREFIX):]
            if document_id in present:
                continue
            try:
                remove_document(repository, document_id)
                report["removed"].append(document_id)
            except Exception as error:
                report["failed"].append({"document_id": document_id, "error": type(error).__name__})
    return report


def main(argv: list[str]) -> int:
    if argv[1:] not in (["--sync"], ["--watch"]) or not os.environ.get("DATABASE_URL"):
        print("사용법: DATABASE_URL=... UPLOAD_DIR=... python -m hsrule.pdf_index --sync|--watch", file=sys.stderr)
        return 2
    from pathlib import Path

    from psycopg2 import Error
    from psycopg2.extensions import make_dsn

    from hsrule.embeddings import LocalEmbeddings
    from hsrule.official_repository import OfficialRepository
    from hsrule_web.documents import DocumentStore

    try:
        url = make_dsn(os.environ["DATABASE_URL"], connect_timeout=3)
    except Error:
        print("DATABASE_URL 형식을 확인하세요.", file=sys.stderr)
        return 2

    repository = OfficialRepository(url)
    store = DocumentStore(url, Path(os.environ.get("UPLOAD_DIR", "uploads")))
    embeddings = LocalEmbeddings()
    watch = argv[1] == "--watch"
    initialized = False
    try:
        while True:
            try:
                report = sync_documents(store, repository, embeddings, initialize=not initialized)
            except Exception as error:
                print(f"PDF 색인 동기화 실패 ({type(error).__name__})", file=sys.stderr, flush=True)
                initialized = False
                status = 1
            else:
                busy = report.get("busy", False)
                initialized = initialized or not busy
                status = int(busy or bool(report["failed"]))
                print(json.dumps(report, ensure_ascii=False, indent=None if watch else 2), flush=True)
            if not watch:
                return status
            time.sleep(WATCH_INTERVAL)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv))
