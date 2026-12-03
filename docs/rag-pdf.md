# 업로드 PDF를 RAG로 (#28)

관리자가 올린 규정집 PDF(웹 보관소 `web_documents`·`web_document_pages`, @neicebee)를 공식 규정과 같은 색인(`hs_reg_*`)에 넣어 질문에 쓰고, 답변 출처는 **실제 페이지**로 인용한다. 공식 규정은 조문으로, PDF는 페이지로 인용하며 URL은 서버가 만든다.

## 흐름

1. **PDF 첨부**: 웹 업로드(`DocumentStore.save`)가 페이지마다 텍스트를 저장한다. 텍스트가 없는 스캔 PDF는 보관소가 거부한다(OCR 필요).
2. **자동 RAG화**: `hsrule.pdf_index`가 페이지 텍스트를 이어 붙여 조문(`제N조`)과 **페이지 경계**에서 나누고, 청크마다 실제 페이지(`page_start`·`page_end`)를 남겨 임베딩한다. 한 조문이 두 쪽에 걸치면 쪽마다 따로 인용된다. 빈 페이지(그림 등)는 번호만 건너뛴다.
3. **컨텍스트 구성**: 검색은 공식 규정과 PDF를 함께 찾고, 근거 블록에 `(업로드 문서 p. 3)`처럼 페이지를 보인다. 공개 질문은 공개 문서만 쓴다.

| 항목 | 값 |
|---|---|
| 색인 ID | `regulation_id = pdf-<문서 ID>`, `revision_id = pdf-<문서 ID>:<내용 해시 앞 12자>`(내용이 같으면 다시 임베딩하지 않음) |
| 청크 열(0008) | `source_kind = 'pdf'`, `page_start`·`page_end`(1~1000, 둘 다 필수. DB CHECK). 공식 규정은 `official_html`이고 페이지가 없다 |
| 어댑터 출처 | `{source_kind: "pdf", document_id, page_start, page_end, chunk_id, score}` + 표시용 `title`·`article_id`. 서버 `SourceReference`(PDF) 계약과 같고, 서버가 문서·페이지를 보관소로 확인해 `url`(`/documents/<id>/file#page=N`)을 만든다 |
| 공개 범위 | 문서의 `visibility`를 그대로 쓴다. 비공개 문서는 공개 질문에 쓰이지 않는다 |
| 삭제 | 보관소에서 지운 문서는 다음 동기화 때 색인에서 빠진다 |

## 실행

```sh
DATABASE_URL=… UPLOAD_DIR=… python -m hsrule.pdf_index --sync   # 모든 PDF 색인 + 지워진 문서 정리. 실패가 있으면 종료 코드 1
```

**웹 앱 연결(#20, @neicebee).** 업로드 직후 `hsrule.pdf_index.index_document(...)`, 삭제 직후 `remove_document(repository, document_id)`를 부르거나, 위 동기화 명령을 업로드·삭제 뒤나 주기적으로 실행한다. RAG 백엔드는 기본 실행(`server:app`·`server:create_app --factory`)이 `hsrule.adapter.create_backend_from_env()`로 만들어 주입한다(#20, 설정·패키지가 없으면 앱은 RAG 없이 시작해 `/query`가 503). 업로드·삭제 직후 색인 갱신은 아직 연결하지 않았다.

## 검증

`tests/test_pdf_rag.py`: 페이지 대응(빈 페이지 건너뜀, 경계를 걸친 범위), 청크가 한 쪽 안에 있음, 쪽마다 인용, 스캔 PDF 거부, 출처가 서버 계약을 통과, **실제 업로드(`DocumentStore`) → 동기화 → `/query` 200과 실제 3쪽 인용**(빈 2쪽 뒤), 비공개 문서 제외·삭제 반영, 페이지 없는 PDF 청크를 DB가 거부. 임베딩·모델은 대역이고, 실제 규정집 PDF의 텍스트 추출 품질(표·다단)은 미검증이다.
