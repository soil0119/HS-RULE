# 업로드 PDF를 RAG로 (#28)

관리자가 올린 규정집 PDF(웹 보관소 `web_documents`·`web_document_pages`, @neicebee)를 공식 규정과 같은 색인(`hs_reg_*`)에 넣어 질문에 쓰고, 답변 출처는 **실제 페이지**로 인용한다. 공식 규정은 조문으로, PDF는 페이지로 인용하며 URL은 서버가 만든다.

## 흐름

1. **PDF 첨부**: 웹 업로드(`DocumentStore.save`)가 페이지마다 텍스트를 저장한다. 텍스트가 없는 스캔 PDF는 보관소가 거부한다(OCR 필요).
2. **자동 RAG화**: `hsrule.pdf_index`가 페이지 텍스트를 이어 붙여 조문(`제N조`)과 **페이지 경계**에서 나누고, 청크마다 실제 페이지(`page_start`·`page_end`)를 남겨 임베딩한다. 한 조문이 두 쪽에 걸치면 쪽마다 따로 인용된다. 빈 페이지(그림 등)는 번호만 건너뛴다.
3. **컨텍스트 구성**: 검색은 공식 규정과 PDF를 함께 찾고, 근거 블록에 `(업로드 문서 p. 3)`처럼 페이지를 보인다. 공개 질문은 공개 문서만 쓴다. 교직원 문서의 충돌 분석에서는 공식 HTML 조문만 후보로 선별한다.

| 항목 | 값 |
|---|---|
| 색인 ID | `regulation_id = pdf-<문서 ID>`, `revision_id = pdf-<문서 ID>:<내용 해시 앞 12자>`(내용이 같으면 다시 임베딩하지 않음) |
| 청크 열(0008) | `source_kind = 'pdf'`, `page_start`·`page_end`(1~1000, 둘 다 필수. DB CHECK). 공식 규정은 `official_html`이고 페이지가 없다 |
| 어댑터 출처 | `{source_kind: "pdf", document_id, page_start, page_end, chunk_id, score}` + 표시용 `title`·`article_id`. 서버 `SourceReference`(PDF) 계약과 같고, 서버가 문서·페이지를 보관소로 확인해 `url`(`/documents/<id>/file#page=N`)을 만든다 |
| 공개 범위 | 웹 앱은 후보 제한 전에 원천 PDF 행의 공개 범위와 색인 개정을 확인한다. 공개 범위가 축소된 자료는 DB 변경이 커밋되면 공개 검색에서 즉시 빠진다. |
| 삭제 | 삭제가 커밋된 문서는 검색 후보에서 즉시 빠진다. 다음 동기화가 색인 행도 삭제한다. |

## 실행

DB에서 읽은 페이지 텍스트로 색인하므로 작업에는 업로드 볼륨이나 제공자 API 키가 필요하지 않다. `DATABASE_URL`에는 웹 문서 조회와 색인 쓰기 권한을 가진 작업 접속을 넣는다.

```sh
python -m hsrule.pdf_index --sync
python -m hsrule.pdf_index --watch
```

`--sync`는 한 번 실행한다. `--watch`는 첫 실행 뒤 매 회차가 끝날 때 60초를 기다리고 다시 실행한다. DB 연결 또는 개별 문서에서 실패하면 요약을 남기고 다음 회차에 재시도한다. 동일 DB의 PDF 동기화는 세션 잠금으로 한 번에 하나씩 처리하며, 이미 실행 중이면 `busy: true`를 남긴다. 단발 실행은 실패 또는 경합에 종료 코드 1을 반환한다.

Compose에서 쓰는 방법은 [운영 RAG 배포](production-rag.md#보조-pdf-색인)를 참고한다.

## 검증

PDF 회귀 검사는 격리 PostgreSQL과 모의 임베딩으로 업로드, 동기화, 실제 3쪽 인용, 공개 범위·개정 변경의 즉시 차단, 삭제 정리, 동시 동기화 잠금을 확인한다. [테스트](../tests/test_pdf_rag.py)
