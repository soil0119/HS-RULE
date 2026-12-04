"""공식 규정 본문(lawFullContent) DOM 파서.

조항 경계는 텍스트 정규식이 아니라 DOM(.JO/.article, .addenda+본문 블록)으로 정한다. 본문 줄이
"제123조에 따른 …"처럼 시작해도 새 조항으로 나누지 않는다. 출력 text는 RAG 청커
(hsrule.official_chunking)가 읽는 줄 형식을 따르고, DOM 기준 조항 범위를 articles에 함께 남긴다.
"""
import re

from bs4 import Comment, Declaration, Doctype, NavigableString, ProcessingInstruction, Tag

from .catalog import same_title
from .pages import PageError, normalize_space, service_soup

ATTACHMENT_HEADER = "[별표/서식 파일]"  # 청커의 별표 목록 경계 표기와 같다.
_FILE_DOWN = re.compile(r"fileDown\(\s*'(\d+)'\s*,\s*'attach'\s*\)")
# 삭제 표시. RAG 청커의 STRICT_DELETED(#53, PR #88)와 같은 규칙이다: '삭제' 뒤에는 괄호 안 주석
# (개정 날짜 등)만 올 수 있다. '삭제 절차는 …'처럼 다른 말이 이어지거나 '(기록 삭제)' 같은 조 제목은 삭제가 아니다.
_OPEN, _CLOSE = "(（<〈《\\[", ")）>〉》\\]"
_ANNOTATION = rf"[{_OPEN}][^{_CLOSE}\n]*[{_CLOSE}]"
_STRICT_DELETED = re.compile(
    rf"^[ \t]*(?:[①-⑳][ \t]*)?(?:[{_OPEN}][ \t]*삭제[ \t]*[\d.\s,~\-년월일]*[{_CLOSE}]|삭제)"
    rf"(?:[ \t]*{_ANNOTATION})*[ \t]*$")
_ANNOTATION_ONLY = re.compile(rf"^[ \t]*{_ANNOTATION}(?:[ \t]*{_ANNOTATION})*[ \t]*$")
_TITLE_AND_TAIL = re.compile(r"^[ \t]*[(（]([^)）\n]*)[)）][ \t]*(.*)$")
_ARTICLE_NO = r"제\s*\d+\s*조(?:\s*의\s*\d+)?"
_HEADING_LABEL = re.compile(rf"^\s*{_ARTICLE_NO}(?:\s*(?:~|내지)\s*{_ARTICLE_NO})?")
_ADDENDUM = re.compile(r"^부\s*칙(?:\s*\(([^)]*)\))?$")
HEADING_CLASSES = ("chapter", "section", "subsection")  # 장·절·관
# 본문으로 읽지 않는 노드. 이 밖의 텍스트는 위치를 모르더라도 버리지 않고 경고와 함께 남긴다.
_IGNORED_STRINGS = (Comment, Declaration, Doctype, ProcessingInstruction)
_IGNORED_TAGS = {"script", "style", "noscript", "template"}
# 직접 텍스트와 이어서 한 줄을 이루는 태그
_INLINE_TAGS = {"a", "abbr", "b", "big", "code", "em", "font", "i", "label", "mark", "s", "small", "span",
                "strike", "strong", "sub", "sup", "u"}
_HEADING_SELECTOR = ", ".join(f".{name}" for name in HEADING_CLASSES)


def _classes(tag: Tag) -> list[str]:
    return tag.get("class") or []


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", value)


def article_label(heading: str) -> str:
    """'제 3 조의 2(계약…)' → '제3조의2'. 괄호 제목 앞까지를 공백 없이 쓴다."""
    return _compact(heading.split("(", 1)[0])


def _table_lines(table: Tag) -> list[str]:
    """표는 행마다 한 줄로, 칸은 ' | '로 잇는다. 빈 칸은 순서를 지키려 빈 문자열로 둔다.

    본문 표의 caption은 첫 줄로 남긴다. (조항 제목 표의 '조항'과 첨부 표의 caption은 화면용 이름이며
    이 함수를 거치지 않는다.)
    """
    caption = table.find("caption", recursive=False)
    caption_text = normalize_space(caption.get_text(" ")) if caption is not None else ""
    lines = [caption_text] if caption_text else []
    for row in table.find_all("tr"):
        if row.find_parent("table") is not table:
            continue  # 표 안의 표는 해당 칸의 텍스트로 이미 포함된다.
        cells = [normalize_space(cell.get_text(" ")) for cell in row.find_all(["td", "th"], recursive=False)]
        if any(cells):
            lines.append(" | ".join(cells))
    return lines


def _block_lines(element: Tag) -> list[str]:
    """블록 하나를 줄 목록으로 바꾼다. 표가 섞여 있으면 표 앞뒤 텍스트와 표 행을 순서대로 낸다."""
    if element.name == "table":
        return _table_lines(element)
    if element.find("table") is None:
        text = normalize_space(element.get_text(" "))
        return [text] if text else []
    lines, pending = [], []

    def flush():
        text = normalize_space(" ".join(pending))
        if text:
            lines.append(text)
        pending.clear()

    for child in element.children:
        if isinstance(child, NavigableString):
            pending.append(str(child))
        elif isinstance(child, Tag):
            if child.name == "table" or child.find("table") is not None:
                flush()
                lines.extend(_block_lines(child))
            else:
                pending.append(child.get_text(" "))
    flush()
    return lines


def _content_lines(container: Tag, skip=lambda tag: False) -> list[str]:
    """컨테이너의 자식을 원문 순서대로 줄로 바꾼다.

    태그 없는 직접 텍스트와 인라인 태그는 이어서 한 줄로, 블록 태그는 _block_lines로, <br>은 줄바꿈으로
    다룬다. 주석·선언·script/style과 skip이 참인 자식만 읽지 않는다.
    """
    lines, pending = [], []

    def flush():
        text = normalize_space(" ".join(pending))
        if text:
            lines.append(text)
        pending.clear()

    for child in container.children:
        if isinstance(child, _IGNORED_STRINGS):
            continue
        if isinstance(child, NavigableString):
            pending.append(str(child))
        elif isinstance(child, Tag):
            if child.name in _IGNORED_TAGS or skip(child):
                continue
            if child.name == "br":
                flush()
            elif child.name in _INLINE_TAGS and child.find("table") is None:
                pending.append(child.get_text(" "))
            else:
                flush()
                lines.extend(_block_lines(child))
    flush()
    return lines


def _is_heading_cell(tag: Tag) -> bool:
    return "article" in _classes(tag)


def is_deleted_article(heading: str, body: list[str]) -> bool:
    """조 머리글과 본문 줄로 삭제 조문인지 판정한다.

    머리글 제목이나 꼬리가 삭제 표시('제60조 (삭제)', '제95조의4 ~ 제95조의10 (삭제 2021. 8. 12.)')면
    본문은 없거나 삭제 표시·주석만이어야 한다. 아니면 본문이 있고 모든 줄이 삭제 표시여야 한다('삭제 (2005. 4.12)').
    """
    label = _HEADING_LABEL.match(heading)
    inline = heading[label.end():] if label else heading
    parts = _TITLE_AND_TAIL.match(inline)
    title, tail = (parts.group(1), parts.group(2).strip()) if parts else ("", inline.strip())
    lines = [line for line in body if line.strip()]
    if (title and _STRICT_DELETED.match(f"({title.strip()})")) or (tail and _STRICT_DELETED.match(tail)):
        return all(_STRICT_DELETED.match(line) or _ANNOTATION_ONLY.match(line) for line in lines)
    return bool(lines) and all(_STRICT_DELETED.match(line) for line in lines)


class _Builder:
    """줄을 이어 붙이며 각 조항의 원문 범위(start/end)를 기록한다."""

    def __init__(self):
        self.lines: list[str] = []
        self.length = 0
        self.articles: list[dict] = []

    def add(self, line: str) -> int:
        start = self.length + (1 if self.lines else 0)
        self.lines.append(line)
        self.length = start + len(line)
        return start

    def open_article(self, item: dict, heading: str):
        self.close_article()
        item["start"] = self.add(heading)
        item["end"] = None
        self.articles.append(item)

    def close_article(self):
        if self.articles and self.articles[-1]["end"] is None:
            self.articles[-1]["end"] = self.length

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def _file_ids(node) -> list[str]:
    if not isinstance(node, Tag):
        return []
    links = ([node] if node.name == "a" else []) + node.find_all("a")
    return [match.group(1) for link in links if (match := _FILE_DOWN.search(link.get("href") or ""))]


def _attachments(block: Tag) -> tuple[list[dict], list[str]]:
    """첨부 이름(span.attach_file)마다 그 이름부터 다음 이름 직전까지의 형제 노드에서만 다운로드 링크를 찾는다.

    링크가 없거나 둘 이상이면 다른 파일과 잘못 잇지 않도록 file_id를 비우고 경고한다.
    """
    found, warnings, used = [], [], []
    for span in block.select(".attach_file"):
        name = normalize_space(span.get_text(" "))
        ids = _file_ids(span)
        for sibling in span.next_siblings:
            if isinstance(sibling, Tag) and ("attach_file" in _classes(sibling) or sibling.select_one(".attach_file")):
                break
            ids += _file_ids(sibling)
        ids = list(dict.fromkeys(ids))
        used += ids
        if not name:
            if ids:
                warnings.append(f"이름 없는 첨부 링크: {', '.join(ids)}")
            continue
        if len(ids) != 1:
            problem = "다운로드 링크가 없습니다" if not ids else f"다운로드 링크가 여러 개입니다({', '.join(ids)})"
            warnings.append(f"첨부 {name!r}: {problem}")
        found.append({"name": name, "file_id": ids[0] if len(ids) == 1 else ""})
    stray = [file_id for file_id in dict.fromkeys(_file_ids(block)) if file_id not in used]
    if stray:
        warnings.append(f"첨부 이름과 연결되지 않은 다운로드 링크: {', '.join(stray)}")
    return found, warnings


def parse_content(html: str, expected_title: str, *, alternate_title: str = "") -> dict:
    """본문 HTML을 조항형 자료로 바꾼다. 요청한 규정이 아니거나 본문이 없으면 PageError."""
    soup = service_soup(html)
    root = soup.select_one("#lawcontent")
    if root is None:
        raise PageError("not_content", "#lawcontent가 없습니다(메뉴·목록 화면)")
    name_tag = root.select_one(".lawname")
    title = normalize_space(name_tag.get_text(" ")) if name_tag else ""
    if not title:
        raise PageError("empty_content", "규정명이 없는 빈 본문")
    # 사이트는 SEQ가 틀려도 SEQ_HISTORY만 보고 다른 규정을 200으로 돌려준다. 제목으로 대조한다.
    if not (same_title(title, expected_title) or same_title(title, alternate_title)):
        # SEQ 333처럼 제목의 뒷부분이 바로 다음 빈 조항 틀에 있을 수 있다.
        lead = name_tag.find_next_sibling("div")
        heading = lead.select_one(".article td:nth-of-type(2)") if lead and "JO" in _classes(lead) else None
        subtitle = lead.select_one(":scope > .none.level0") if heading is not None and not heading.get_text(strip=True) else None
        if not subtitle or not same_title(f"{title} {subtitle.get_text(' ')}", expected_title):
            raise PageError("title_mismatch", f"요청 {expected_title!r}, 응답 {title!r}")

    out = _Builder()
    out.add(title)
    chapter, warnings, attachments, history_notes = "", [], [], []
    pending_addendum = None
    addendum_count = 0

    for block in root.children:
        if isinstance(block, _IGNORED_STRINGS):
            continue
        if isinstance(block, NavigableString) or block.name != "div":
            # 최상위에는 div만 온다. 빈 앵커(<a name="…">)는 조용히 넘기고, 텍스트가 있으면 경고와 함께 남긴다.
            if isinstance(block, Tag) and block.name in _IGNORED_TAGS:
                continue
            lines = [normalize_space(str(block))] if isinstance(block, NavigableString) else _block_lines(block)
            lines = [line for line in lines if line]
            if lines:
                warnings.append(f"분류할 수 없는 최상위 내용: {lines[0][:40]!r}")
                for line in lines:
                    out.add(line)
            continue
        classes = _classes(block)
        if "lawname" in classes:
            continue
        if pending_addendum is not None:  # 부칙 제목 다음 블록이 그 부칙의 본문이다.
            item, pending_addendum = pending_addendum, None
            if not classes and block.get("id"):
                item["id"] = block["id"]
                lines = _content_lines(block)
                if not lines:
                    warnings.append(f"부칙 본문이 비어 있습니다: {item['heading']}")
                for line in lines:
                    out.add(line)
                continue
            warnings.append(f"부칙 본문 블록이 없습니다: {item['heading']}")
        if "history" in classes:  # 규정명 아래 제정·개정 연혁 줄('2005. 4.12. 제정')
            note = normalize_space(block.get_text(" "))
            if note:
                out.close_article()
                history_notes.append(note)
                out.add(note)
            continue
        if any(name in classes for name in HEADING_CLASSES):  # JO 밖에 놓인 장·절·관 제목
            out.close_article()
            heading = normalize_space(block.get_text(" "))
            if "chapter" in classes:
                chapter = heading
            if heading:
                out.add(heading)
            continue
        if "JO" in classes:
            chapter_tag = block.select_one(_HEADING_SELECTOR)
            heading_cell = block.select_one(".article td:nth-of-type(2)")
            heading = normalize_space(heading_cell.get_text(" ")) if heading_cell is not None else ""
            if heading_cell is not None and not heading:
                # 제목 없는 조항 틀에 연혁 메모('(2020.4.9. 제정)')만 담긴 경우. 조항이 아니다.
                out.close_article()
                for line in _content_lines(block, skip=_is_heading_cell):
                    history_notes.append(line)
                    out.add(line)
                continue
            if heading:
                out.open_article({"id": block.get("id", ""), "kind": "article", "label": article_label(heading),
                                  "heading": heading, "chapter": chapter}, heading)
                body = _content_lines(block, skip=_is_heading_cell)
                for line in body:
                    out.add(line)
                out.articles[-1]["deleted"] = is_deleted_article(heading, body)
            elif chapter_tag is not None:
                out.close_article()
                heading = normalize_space(chapter_tag.get_text(" "))
                if "chapter" in _classes(chapter_tag):
                    chapter = heading
                out.add(heading)
            elif normalize_space(block.get_text(" ")):
                warnings.append(f"분류할 수 없는 조문 블록: {normalize_space(block.get_text(' '))[:40]!r}")
                out.add(normalize_space(block.get_text(" ")))
            continue
        if "addenda" in classes:
            heading = normalize_space(block.get_text(" "))
            match = _ADDENDUM.match(heading)
            if not match:
                raise PageError("parse_error", f"부칙 제목을 해석할 수 없습니다: {heading!r}")
            addendum_count += 1
            date = _compact(match.group(1) or "")
            label = f"부칙({date})" if date else f"부칙#{addendum_count}"
            pending_addendum = {"id": "", "kind": "addendum", "label": label, "heading": heading,
                                "chapter": "", "deleted": False}
            out.open_article(pending_addendum, heading)
            continue
        if "article" in classes:  # 문서 끝의 별표·서식 첨부 목록
            found, problems = _attachments(block)
            attachments.extend(found)
            warnings.extend(problems)
            continue
        unknown = normalize_space(block.get_text(" "))
        if unknown:  # 모르는 블록도 버리지 않는다. 경고와 함께 본문에 남긴다.
            warnings.append(f"분류할 수 없는 블록: {unknown[:40]!r}")
            out.add(unknown)
    out.close_article()
    if pending_addendum is not None:
        warnings.append(f"부칙 본문 블록이 없습니다: {pending_addendum['heading']}")

    if attachments:
        out.add(ATTACHMENT_HEADER)
        for attachment in attachments:
            out.add(attachment["name"])
    if not out.articles:
        raise PageError("shell", "조문·부칙이 하나도 없는 본문")
    text = out.text
    warnings.extend(_disambiguate_labels(out.articles))
    warnings.extend(boundary_warnings(text, out.articles))
    return {"title": title, "text": text, "articles": out.articles, "attachments": attachments,
            "history_notes": history_notes, "warnings": warnings}


def _disambiguate_labels(articles: list[dict]) -> list[str]:
    """한 개정 안에서 라벨은 유일해야 한다(원천 DB 키 (regulation_id, label), #18).
    사이트 원문에 같은 조 번호가 두 번 나오면(2026-11-30 전체 수집: SEQ 82 '제8조(평가항목)'·'제8조(삭제)',
    85·319의 제9조) 두 번째부터 '#2', '#3'을 붙이고 경고한다. 이미 쓰인 라벨과도 겹치지 않게 한다."""
    warnings, seen, used = [], {}, {article["label"] for article in articles}
    for article in articles:
        label = article["label"]
        seen[label] = seen.get(label, 0) + 1
        if seen[label] == 1:
            continue
        number = seen[label]
        while f"{label}#{number}" in used:
            number += 1
        article["label"] = f"{label}#{number}"
        used.add(article["label"])
        warnings.append(f"같은 조 번호가 다시 나옴: {article['heading']!r} → 라벨 {article['label']}")
    return warnings


def boundary_warnings(text: str, articles: list[dict]) -> list[str]:
    """RAG 청커의 줄 정규식이 DOM 조항 경계와 다르게 나누는 위치를 찾는다.

    청커는 텍스트만 보므로, 본문 줄이 '제5조(…)'처럼 시작하면 새 조항으로 오인한다. 부칙 안의 조는
    청커도 부칙 조로 다루므로 본칙 조항만 비교한다.
    """
    from hsrule.official_chunking import ARTICLE_HEADER

    addenda = [(item["start"], item["end"]) for item in articles if item["kind"] == "addendum"]
    dom_starts = {item["start"] for item in articles if item["kind"] == "article"}
    found = set()
    for match in ARTICLE_HEADER.finditer(text):
        line_start = text.rfind("\n", 0, match.start()) + 1
        if any(start <= line_start < end for start, end in addenda):
            continue
        found.add(line_start)
    warnings = []
    for offset in sorted(found - dom_starts):
        line = text[offset:text.find("\n", offset) if "\n" in text[offset:] else len(text)]
        warnings.append(f"본문 줄이 청커에서 조항 시작으로 인식됩니다(offset {offset}): {line[:40]!r}")
    for offset in sorted(dom_starts - found):
        line = text[offset:text.find("\n", offset) if "\n" in text[offset:] else len(text)]
        warnings.append(f"DOM 조항 제목을 청커가 인식하지 못합니다(offset {offset}): {line[:40]!r}")
    return warnings
