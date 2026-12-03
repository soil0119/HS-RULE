"""공식 규정 본문의 조항·표·부칙 전처리와 토큰 청킹 (#23).

입력은 크롤러(#16/#17)가 검증해 발행한 공식 규정 본문이다. 페이지 번호는 만들지 않고,
규정/개정 ID·공식 URL·조항 ID·원문 범위(source_start/source_end)만 유지한다.
"""
import hashlib
import json
import re

ARTICLE_HEADER = re.compile(
    r"^[ \t]*제[ \t]*\d+[ \t]*조(?:[ \t]*의[ \t]*\d+)?(?:[ \t]+\d+)?(?=[ \t]*(?:\(|$))", re.MULTILINE
)
CHAPTER_HEADER = re.compile(r"^[ \t]*제[ \t]*\d+[ \t]*[장절](?=[ \t]|$)[^\n]*", re.MULTILINE)
# DOM 범위를 쓸 때는 관(款) 제목도 장·절처럼 다음 조항의 소속 표시로 쓴다(#60, SEQ 18 정관 '제 1 관 임 용').
DOM_SECTION_HEADER = re.compile(r"^[ \t]*제[ \t]*\d+[ \t]*[장절관](?=[ \t]|$)[^\n]*", re.MULTILINE)
DOM_KINDS = ("article", "addendum")
ADDENDUM_HEADER = re.compile(r"^[ \t]*부[ \t]*칙(?:[ \t]*\(([^)\n]*)\))?[ \t]*$", re.MULTILINE)
ATTACHMENT_HEADER = re.compile(r"^[ \t]*\[별표/서식 파일\][ \t]*$", re.MULTILINE)
REFERENCE = re.compile(r"제[ \t]*(\d+)[ \t]*조(?:[ \t]*의[ \t]*(\d+))?")
APPENDIX_REFERENCE = re.compile(r"<?[ \t]*(별표)[ \t]*([0-9]+|[ⅠⅡⅢⅣⅤ])[ \t]*>?")
DELETED = re.compile(r"^[ \t]*[(（]?삭제")
# 삭제 표시(#53). '삭제' 뒤에는 괄호 안 주석(개정 날짜 등)만 허용한다. '삭제 절차'처럼 다른 말이 이어지면 삭제로 보지 않는다.
_OPEN, _CLOSE = "(（<〈《\\[", ")）>〉》\\]"
_ANNOTATION = rf"[{_OPEN}][^{_CLOSE}\n]*[{_CLOSE}]"
STRICT_DELETED = re.compile(
    rf"^[ \t]*(?:[①-⑳][ \t]*)?(?:[{_OPEN}][ \t]*삭제[ \t]*[\d.\s,~\-년월일]*[{_CLOSE}]|삭제)"
    rf"(?:[ \t]*{_ANNOTATION})*[ \t]*$")
ANNOTATION_ONLY = re.compile(rf"^[ \t]*{_ANNOTATION}(?:[ \t]*{_ANNOTATION})*[ \t]*$")
TITLE_AND_TAIL = re.compile(r"^[ \t]*[(（]([^)）\n]*)[)）][ \t]*(.*)$")
# 참조 앞에 붙은 대상 이름(#57). 이름은 참조 바로 앞 한 낱말이다(띄어쓰기로 구분).
_LAW = r"(?:법률|법령|시행령|시행규칙|(?<![방문기수요어편용화해])법)"
_REGULATION = r"(?:학칙|정관|시행세칙|세칙|규정|규칙|지침|내규|요령)"
TARGET_NAME = re.compile(
    rf"(?:^|(?<=[\s(（「『]))(?P<demo>(?:이|본|당|동|같은|위)[ \t]+)?"
    rf"(?P<name>[가-힣A-Za-z0-9·]*?(?P<suffix>{_LAW}|{_REGULATION}))[ \t]*[」』]?[ \t]*(?:의[ \t]*)?$")
ATTACHED_DEMO = re.compile(rf"^(?:이|본|당|동)(?:{_LAW}|{_REGULATION})$")
BARE_UNIQUE = ("학칙", "정관")  # 대학에 하나뿐이라 이름만으로 대상이 정해진다
# 연속 참조('학칙 제37조제2항 및 제38조')의 이음말
CHAIN_JOINERS = re.compile(r"^(?:[\s,·ㆍ~\-]|제[ \t]*\d+[ \t]*[항호]|및|와|과|또는|부터|내지)*$")
OWN_ARTICLE = re.compile(r"제\d+조(?:의\d+)?$")

class ChunkingError(ValueError):
    """공식 규정 본문을 청킹할 수 없다."""


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", value)


def _article_id(header: str) -> str:
    return _compact(header)


def _boundaries(text: str) -> list[tuple[int, str, re.Match]]:
    found = []
    for kind, pattern in (("article", ARTICLE_HEADER), ("chapter", CHAPTER_HEADER),
                          ("addendum", ADDENDUM_HEADER), ("attachments", ATTACHMENT_HEADER)):
        found.extend((match.start(), kind, match) for match in pattern.finditer(text))
    found.sort(key=lambda item: item[0])
    unique = []
    for item in found:  # 같은 줄에서 겹치는 패턴은 먼저 잡힌 것만 사용한다.
        if unique and item[0] == unique[-1][0]:
            continue
        unique.append(item)
    return unique


def split_units(text: str) -> list[dict]:
    """본문을 조항/부칙/별표 목록 단위로 나눈다. 모든 문자가 정확히 한 단위에 속한다."""
    units, pending_start, chapter = [], None, ""
    addendum_label, addendum_count = "", 0

    def close(end):
        if units and units[-1]["end"] is None:
            units[-1]["end"] = end

    for start, kind, match in _boundaries(text):
        if kind == "chapter":
            close(start)
            if pending_start is None:
                pending_start = start
            chapter = re.sub(r"\s+", " ", match.group(0)).strip()
            continue
        unit_start = start if pending_start is None else pending_start
        close(unit_start)
        pending_start = None
        if kind == "addendum":
            addendum_count += 1
            date = _compact(match.group(1) or "")
            addendum_label = f"부칙({date})" if date else f"부칙#{addendum_count}"
            units.append({"start": unit_start, "end": None, "kind": "addendum", "article_id": addendum_label,
                          "header": match.group(0).strip(), "chapter": chapter})
        elif kind == "attachments":
            addendum_label = ""
            units.append({"start": unit_start, "end": None, "kind": "attachments", "article_id": "별표/서식",
                          "header": "[별표/서식 파일]", "chapter": chapter})
        else:
            article = _article_id(match.group(0))
            if addendum_label:  # 부칙 안의 조는 본칙 조와 구분한다.
                article = f"{addendum_label}{article}"
            units.append({"start": unit_start, "end": None, "kind": "addendum" if addendum_label else "article",
                          "article_id": article, "header": re.sub(r"\s+", " ", match.group(0)).strip(),
                          "chapter": chapter})
    close(len(text))
    if pending_start is not None:  # 조항 없이 끝나는 장/절 제목도 버리지 않는다.
        units.append({"start": pending_start, "end": len(text), "kind": "heading", "article_id": chapter,
                      "header": chapter, "chapter": chapter})
    first = units[0]["start"] if units else len(text)
    if text[:first].strip():
        units.insert(0, {"start": 0, "end": first, "kind": "preamble", "article_id": "", "header": "", "chapter": ""})
    elif units:
        units[0]["start"] = 0  # 앞쪽 공백도 첫 단위에 포함해 범위를 끊김 없이 유지한다.
    return units


def validate_dom_articles(text: str, articles) -> list[dict]:
    """수집기 스냅샷의 DOM 조항 범위(#60)를 검사한다. 잘못되면 ChunkingError로 그 규정만 색인을 거부한다.

    각 항목: id(사이트 조문 ID), kind(article|addendum), label(제3조의2·부칙(2016.2.3.공포) 등), heading,
    start·end(text[start:end]가 그 조문), deleted. 범위는 겹치지 않고 순서대로이며, 범위는 heading으로 시작해야 한다.

    한 개정 안의 조문 키는 라벨이다(원천 DB `UNIQUE (revision_id, label)`, `duplicate_label`과 같은 규칙).
    사이트 조문 ID는 개정마다 새로 매겨지고 수집기가 찾지 못하면 빈 문자열이므로 키로 쓰지 않는다.
    값이 있으면 그 개정 안에서 중복되지 않아야 한다.
    """
    if not isinstance(articles, list) or not articles:
        raise ChunkingError("스냅샷 articles가 비어 있습니다.")
    checked, ids, labels, previous_end = [], set(), set(), 0
    for index, item in enumerate(articles):
        if not isinstance(item, dict):
            raise ChunkingError(f"articles[{index}]가 객체가 아닙니다.")
        raw_id, kind = item.get("id"), item.get("kind")
        label = _compact(str(item.get("label") or ""))
        start, end, deleted = item.get("start"), item.get("end"), item.get("deleted", False)
        where = f"articles[{index}]({raw_id or label or '?'})"
        if raw_id is None or isinstance(raw_id, bool) or not isinstance(raw_id, (str, int)):
            raise ChunkingError(f"{where}: 조문 ID는 문자열이어야 합니다(없으면 빈 문자열).")
        source_id = str(raw_id).strip()
        if source_id and source_id in ids:
            raise ChunkingError(f"{where}: 조문 ID가 중복입니다.")
        if kind not in DOM_KINDS or not label:
            raise ChunkingError(f"{where}: kind 또는 label이 올바르지 않습니다.")
        if label in labels:
            raise ChunkingError(f"{where}: 한 개정 안에 같은 라벨이 둘 있습니다(duplicate_label).")
        if (kind == "addendum") != label.startswith("부칙"):  # 본칙 조와 부칙을 라벨로 구분한다
            raise ChunkingError(f"{where}: kind({kind})와 라벨이 맞지 않습니다.")
        if not isinstance(deleted, bool):  # 'false' 같은 문자열을 참으로 읽지 않는다
            raise ChunkingError(f"{where}: deleted는 true/false여야 합니다.")
        if not (type(start) is int and type(end) is int and previous_end <= start < end <= len(text)):
            raise ChunkingError(f"{where}: 범위가 본문 밖이거나 앞 조문과 겹칩니다.")
        heading = _compact(str(item.get("heading") or ""))
        if heading and not _compact(text[start:end]).startswith(heading):
            raise ChunkingError(f"{where}: 범위가 조문 제목({item.get('heading')})으로 시작하지 않습니다.")
        if source_id:
            ids.add(source_id)
        labels.add(label)
        previous_end = end
        checked.append({"id": source_id, "kind": kind, "label": label, "start": start, "end": end,
                        "heading": str(item.get("heading") or "").strip(), "deleted": deleted})
    return checked


def dom_units(text: str, articles) -> list[dict]:
    """DOM 조항 범위로 단위를 만든다(#60). 정규식으로 조항 경계를 다시 찾지 않는다.

    - 첫 조문 앞의 규정명·연혁은 preamble, 장·절·관 제목은 바로 다음 조문 단위의 앞부분에 둔다.
    - 조문 사이에 남은 글(장·관 제목 등)도 다음 조문 단위에 붙여 원문을 빠짐없이 덮는다.
    - 부칙 범위 안의 '제N조'는 부칙 라벨을 붙여 따로 나눈다(부칙(…)제2조). 본칙 조와 섞이지 않는다.
    - 마지막 조문 뒤의 [별표/서식 파일]은 attachments 단위다.
    - 단위마다 사이트 조문 ID(source_id, 그 개정 안에서만 유효), 소속 DOM 조문 라벨(dom_label)과
      DOM 삭제 표시(dom_deleted)를 남긴다.
    """
    items = validate_dom_articles(text, articles)
    units, cursor, chapter = [], 0, ""
    for index, item in enumerate(items):
        gap = text[cursor:item["start"]]
        sections = list(DOM_SECTION_HEADER.finditer(gap))
        if sections:
            chapter = re.sub(r"\s+", " ", sections[-1].group(0)).strip()
        unit_start = cursor
        if index == 0:
            lead = sections[0].start() if sections else len(gap)
            if gap[:lead].strip():
                units.append({"start": 0, "end": lead, "kind": "preamble", "article_id": "", "header": "",
                              "chapter": "", "source_id": "", "dom_label": "", "dom_deleted": False})
                unit_start = lead
        if item["kind"] == "article":
            units.append({"start": unit_start, "end": item["end"], "kind": "article", "article_id": item["label"],
                          "header": _compact(item["heading"]) or item["label"], "chapter": chapter,
                          "source_id": item["id"], "dom_label": item["label"], "dom_deleted": item["deleted"]})
        else:
            body = text[item["start"]:item["end"]]
            inner = [m for m in ARTICLE_HEADER.finditer(body) if m.start() > 0]
            edges = [unit_start] + [item["start"] + m.start() for m in inner] + [item["end"]]
            labels = [item["label"]] + [f"{item['label']}{_article_id(m.group(0))}" for m in inner]
            for number, (start, end) in enumerate(zip(edges, edges[1:])):
                inner_id = f"{item['id']}#{labels[number]}" if item["id"] else ""
                units.append({"start": start, "end": end, "kind": "addendum", "article_id": labels[number],
                              "header": labels[number], "chapter": chapter,
                              "source_id": item["id"] if number == 0 else inner_id,
                              "dom_label": item["label"], "dom_deleted": item["deleted"]})
        cursor = item["end"]
    tail = text[cursor:]
    attachment = ATTACHMENT_HEADER.search(tail)
    attach_start = cursor + attachment.start() if attachment else len(text)
    units[-1]["end"] = attach_start  # 마지막 조문 뒤 남은 글은 마지막 단위에 붙인다.
    if attachment:
        units.append({"start": attach_start, "end": len(text), "kind": "attachments", "article_id": "별표/서식",
                      "header": "[별표/서식 파일]", "chapter": chapter, "source_id": "", "dom_label": "",
                      "dom_deleted": False})
    return [unit for unit in units if unit["end"] > unit["start"]]


def dom_fingerprint(text: str, articles) -> str:
    """본문과 DOM 조문 범위·ID·삭제 표시를 함께 담은 해시. 본문이 같아도 조문 구성이 바뀌면 다시 색인한다."""
    items = validate_dom_articles(text, articles)
    canonical = json.dumps([[i["id"], i["kind"], i["label"], i["start"], i["end"], i["deleted"]] for i in items],
                           ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256((text + "\0" + canonical).encode("utf-8")).hexdigest()


BRACKETED_NAME = re.compile(r"[「『]([^」』\n]{1,60})[」』][ \t]*(?:의[ \t]*)?$")
ADDENDUM_NAME = re.compile(r"부[ \t]*칙(?:[ \t]*[(（][^)）\n]*[)）])?[ \t]*(?:의[ \t]*)?$")
TARGETS = ("self", "internal", "external", "addendum", "unresolved")
SAME_LAW = "<앞의 법률>"


def _compact_title(value: str) -> str:
    return re.sub(r"[\s「」『』]", "", value or "")


def _reference_target(window: str, own_title: str, catalog=None) -> tuple[str, str]:
    """참조 바로 앞 낱말로 대상을 정한다(#57). 반환: (대상 종류, 이름).

    - self: 이름 없음, '이 규정'·'본 학칙'처럼 지시어, 현재 규정 제목과 같은 이름
    - internal: 학교의 다른 규정(학칙·정관·○○규정·세칙). 이름으로 대상 규정을 찾는다
    - external: 법률·시행령·시행규칙(「고등교육법」, 같은 법, 동법)
    - addendum: '부칙 제2조'처럼 부칙 안의 조. 어느 부칙인지 본문만으로 정해지지 않는다
    - unresolved: '규정 제5조'처럼 어느 규정인지 확정할 수 없음
    self만 현재 개정의 조문으로 확장한다. 나머지는 대상 이름(과 찾은 규정 ID)만 남기고 확장하지 않는다.
    """
    if ADDENDUM_NAME.search(window):
        return "addendum", "부칙"
    bracketed = BRACKETED_NAME.search(window)  # 「고등교육법 시행령」처럼 낫표 안의 전체 이름을 우선한다
    if bracketed:
        name = re.sub(r"\s+", " ", bracketed.group(1)).strip()
        if re.search(rf"{_LAW}$", name):
            return "external", name
        title = _compact_title(own_title)
        compact = _compact_title(name)
        return ("self", name) if title and (title == compact or title.endswith(compact)) else ("internal", name)
    match = TARGET_NAME.search(window)
    if not match:
        return "self", ""
    name, is_law = match.group("name"), bool(re.fullmatch(_LAW, match.group("suffix")))
    if match.group("demo") or ATTACHED_DEMO.match(name):
        # '같은 법'·'동법'은 앞에서 말한 법률이다. 이름은 classify_references가 앞 참조에서 채운다.
        return ("external", SAME_LAW) if is_law else ("self", name)
    if is_law:
        return "external", name
    title = _compact_title(own_title)
    tail = re.sub(r"의$", "", _compact_title(window))
    if title and tail.endswith(title):  # '연계전공 시행세칙 제5조'처럼 띄어 쓴 현재 규정 이름
        return "self", name
    for key in sorted(catalog or (), key=len, reverse=True):  # '장학 규정 제5조'처럼 띄어 쓴 다른 규정 이름
        if len(key) >= 2 and key != name and tail.endswith(key) and len(key) > len(name):
            return "internal", key
    if name in BARE_UNIQUE:
        return ("self", name) if title.endswith(name) else ("internal", name)
    if name == match.group("suffix"):  # '규정'·'세칙'만 보이면 어느 규정인지 모른다
        return "unresolved", name
    return ("self", name) if title and (title == name or title.endswith(name)) else ("internal", name)


def classify_references(content: str, own_article: str = "", own_title: str = "", catalog=None) -> list[dict]:
    """조 교차 참조를 대상과 함께 등장 순서대로 돌려준다(#57).

    항목: {"article": "제37조", "target": self|internal|external|addendum|unresolved, "name": 대상 이름,
    "regulation_id": 찾은 내부 규정 ID 또는 None}. catalog({정규화한 규정명: regulation_id})가 있으면 internal의
    대상 규정 ID를 찾는다(못 찾으면 None으로 두고 확장하지 않는다). 자기 조항(부칙 자기 헤더 포함)은 뺀다.
    '학칙 제37조제2항 및 제38조'처럼 이어지는 참조는 앞 대상을 따른다.
    """
    found, previous, last_law = [], None, None  # previous: (끝 위치, 대상, 이름)
    own_match = OWN_ARTICLE.search(own_article.split(")")[-1])
    own = own_match.group(0) if own_match else own_article.split(")")[-1]
    for match in REFERENCE.finditer(content):
        line_start = content.rfind("\n", 0, match.start()) + 1
        target, name = _reference_target(content[max(line_start, match.start() - 60):match.start()], own_title,
                                         catalog)
        if previous and CHAIN_JOINERS.match(content[previous[0]:match.start()]):
            target, name = previous[1], previous[2]
        if name == SAME_LAW:
            name = last_law or "법"  # 앞에 법률 이름이 없으면 일반 표기로 남긴다
        if target == "external":
            last_law = name
        previous = (match.end(), target, name)
        article = f"제{match.group(1)}조" + (f"의{match.group(2)}" if match.group(2) else "")
        if target == "self" and article == own:
            continue
        regulation_id = None
        if target == "internal" and catalog:
            regulation_id = catalog.get(_compact_title(name))
        found.append({"article": article, "target": target, "name": name, "regulation_id": regulation_id})
    unique = {}
    for item in found:
        unique.setdefault((item["article"], item["target"], item["name"]), item)
    return list(unique.values())


def extract_references(content: str, own_article: str = "", own_title: str = "") -> list[str]:
    """현재 규정 안에서 확장할 조 참조(제N조, 제N조의M)와 별표 참조를 정규화해 등장 순서대로 반환한다.

    다른 규정·외부 법률·부칙·대상 미확정 참조(「고등교육법」 제8조, 학칙 제37조, 부칙 제2조 등)는 현재 규정의 같은
    번호 조항과 다를 수 있으므로 제외한다(#57). 대상 정보는 classify_references로 따로 보존한다.
    자기 조항(부칙 자기 헤더 포함)은 제외한다.
    """
    refs = [item["article"] for item in classify_references(content, own_article, own_title) if item["target"] == "self"]
    for match in APPENDIX_REFERENCE.finditer(content):
        refs.append(f"별표{match.group(2)}")
    own_match = OWN_ARTICLE.search(own_article.split(")")[-1])
    own = own_match.group(0) if own_match else own_article.split(")")[-1]
    return [ref for ref in dict.fromkeys(refs) if ref != own]


def title_catalog(regulations) -> dict:
    """스냅샷 규정 목록에서 {정규화한 제목·옛 이름: regulation_id}를 만든다(#57 내부 참조 대상 찾기).

    같은 이름이 둘 이상의 규정에 있으면 어느 쪽인지 모르므로 넣지 않는다.
    """
    names = {}
    for regulation in regulations or []:
        if regulation.get("abolished"):
            continue
        for name in [regulation.get("title", "")] + list(regulation.get("former_names") or []):
            key = _compact_title(name)
            if key:
                names.setdefault(key, set()).add(str(regulation.get("regulation_id")))
    catalog = {key: next(iter(ids)) for key, ids in names.items() if len(ids) == 1}
    # '한성대학교 학칙'은 본문에서 '학칙'으로 부른다. 대학 이름을 뺀 이름도 유일하면 넣는다.
    for key, ids in list(names.items()):
        short = key.removeprefix("한성대학교").removeprefix("학교법인한성학원")
        if short != key and short and short not in names and len(ids) == 1:
            catalog.setdefault(short, next(iter(ids)))
    return catalog


def _prefix(title: str, unit: dict, tokenizer, max_tokens: int) -> str:
    labels = []
    if unit["kind"] in ("article", "addendum"):
        labels.append(f"[{title}] {unit['article_id']} {unit['header']}".strip())
        labels.append(f"[{title}] {unit['article_id']}")
    else:
        labels.append(f"[{title}] {unit['article_id']}".strip())
    labels.append(f"[{title}]")
    for label in labels:
        if len(tokenizer.encode(label + "\n")) <= max_tokens // 2:
            return label + "\n"
    return ""


def _tight(text: str, left: int, right: int) -> tuple[int, int]:
    while left < right and text[left].isspace():
        left += 1
    while right > left and text[right - 1].isspace():
        right -= 1
    return left, right


def _windows(text, unit, prefix, tokenizer, max_tokens, overlap_tokens):
    section_left, section_right = _tight(text, unit["start"], unit["end"])
    if section_left == section_right:
        return
    section = text[section_left:section_right]
    offsets = tokenizer(section, add_special_tokens=False, return_offsets_mapping=True)["offset_mapping"]
    if not offsets:
        return
    budget = max_tokens - len(tokenizer.encode(prefix))
    if budget < 1:
        raise ChunkingError("max_tokens가 본문 한 토큰을 담기에 부족합니다.")
    start = 0
    while start < len(offsets):
        end = min(start + budget, len(offsets))
        while end > start:
            left = offsets[start][0] if start else 0
            right = offsets[end][0] if end < len(offsets) else len(section)
            if end < len(offsets):  # 줄/항 경계가 있으면 창의 뒤쪽 절반에서 그 경계로 맞춘다.
                for candidate in range(end, start + max(1, (end - start) // 2), -1):
                    cut = offsets[candidate][0]
                    if section[cut - 1:cut] == "\n":
                        right, end = cut, candidate
                        break
            tight_left, tight_right = _tight(section, left, right)
            if len(tokenizer.encode(prefix + section[tight_left:tight_right])) <= max_tokens:
                break
            end -= 1
        else:
            raise ChunkingError("본문을 지정한 토큰 한도 안에서 나눌 수 없습니다.")
        if tight_left < tight_right:
            yield section_left + tight_left, section_left + tight_right
        if end == len(offsets):
            break
        start = max(start + 1, end - overlap_tokens)


def _is_deleted(unit: dict, body: str) -> bool:
    """조 머리글 줄 안의 삭제 표시와 다음 줄들의 삭제 표시를 함께 본다(#53).

    '제17조(삭제)', '제17조(입학생 등록) 삭제', 머리글 다음 줄의 '삭제 (2005. 4.12)'를 삭제로 판정한다.
    삭제 표시 뒤에 본문이 이어지면 삭제로 보지 않는다.
    """
    if unit["kind"] != "article":
        return False
    lines = body.splitlines()
    for index, line in enumerate(lines):
        header = ARTICLE_HEADER.match(line)
        if not header:
            continue
        rest = [item for item in lines[index + 1:] if item.strip()]
        inline = line[header.end():]
        parts = TITLE_AND_TAIL.match(inline)
        title, tail = (parts.group(1), parts.group(2).strip()) if parts else ("", inline.strip())
        inline_deleted = bool((title and STRICT_DELETED.match(f"({title.strip()})")) or (tail and STRICT_DELETED.match(tail)))
        if inline_deleted:  # 머리글에서 삭제됐으면 뒤 줄은 삭제 표시나 개정 주석만 허용한다.
            return all(STRICT_DELETED.match(item) or ANNOTATION_ONLY.match(item) for item in rest)
        return bool(rest) and all(STRICT_DELETED.match(item) for item in rest)
    return False


def chunk_regulation(regulation: dict, tokenizer, max_tokens: int = 128, overlap_tokens: int = 16,
                     catalog=None) -> list[dict]:
    """검증된 공식 규정 본문 하나를 청크 목록으로 만든다.

    regulation: regulation_id, revision_id, title, official_url, text
    catalog: 내부 참조의 대상 규정 ID를 찾을 제목 목록(title_catalog). 없으면 대상 ID는 None이다.
    """
    if not 0 <= overlap_tokens < max_tokens:
        raise ChunkingError("overlap_tokens는 0 이상이고 max_tokens보다 작아야 합니다.")
    for key in ("regulation_id", "revision_id", "title", "official_url", "text"):
        if not regulation.get(key):
            raise ChunkingError(f"공식 규정 입력에 {key}가 없습니다.")
    text = regulation["text"]
    articles = regulation.get("articles")
    if articles:  # 수집기 스냅샷: DOM 조항 범위를 그대로 쓴다(#60).
        units, text_hash = dom_units(text, articles), dom_fingerprint(text, articles)
    else:  # 조항 범위가 없는 입력(발췌본·이전 스냅샷·업로드 PDF): 줄 정규식으로 나눈다.
        units, text_hash = split_units(text), hashlib.sha256(text.encode("utf-8")).hexdigest()
    if regulation.get("source_kind") == "pdf":  # 업로드 PDF(#28): 청크가 페이지를 넘지 않게 페이지 경계에서도 나눈다
        units = _split_at_pages(units, regulation["page_starts"])
    chunks = []
    for unit in units:
        prefix = _prefix(regulation["title"], unit, tokenizer, max_tokens)
        for source_start, source_end in _windows(text, unit, prefix, tokenizer, max_tokens, overlap_tokens):
            content = text[source_start:source_end]
            ordinal = len(chunks)
            body = text[unit["start"]:unit["end"]]
            chunks.append({
                "id": f"{regulation['revision_id']}:{ordinal}", "ordinal": ordinal,
                "regulation_id": regulation["regulation_id"], "revision_id": regulation["revision_id"],
                "official_url": regulation["official_url"], "text_hash": text_hash,
                "kind": unit["kind"], "article_id": unit["article_id"], "chapter": unit["chapter"],
                "unit_start": unit["start"], "unit_end": unit["end"],
                "source_start": source_start, "source_end": source_end,
                "content": content, "embedding_text": prefix + content,
                "references": extract_references(content, unit["article_id"], regulation["title"]),
                "reference_targets": [item for item in classify_references(
                    content, unit["article_id"], regulation["title"], catalog) if item["target"] != "self"],
                "deleted": bool(unit.get("dom_deleted")) or _is_deleted(unit, text[unit["start"]:unit["end"]]),
                "source_id": unit.get("source_id", ""),
                "source_kind": regulation.get("source_kind", "official_html"),
                **_pages(regulation, source_start, source_end),
            })
            chunks[-1]["dom_label"] = unit.get("dom_label", "")  # 소속 DOM 조문 라벨(verify_chunks가 조문별로 묶는다)
    return chunks


def _split_at_pages(units: list[dict], page_starts: list[int]) -> list[dict]:
    """단위를 페이지 시작 위치에서 나눈다. 조문 ID는 두 조각 모두 유지해 '제12조(3~4쪽)'가 각 쪽으로 인용된다."""
    pieces = []
    for unit in units:
        cuts = [start for start in page_starts if unit["start"] < start < unit["end"]]
        edges = [unit["start"]] + cuts + [unit["end"]]
        for left, right in zip(edges, edges[1:]):
            pieces.append(dict(unit, start=left, end=right))
    return pieces


def _pages(regulation: dict, start: int, end: int) -> dict:
    """업로드 PDF(#28)면 원문 범위가 걸친 실제 페이지를 돌려준다. 공식 규정은 페이지가 없다."""
    if regulation.get("source_kind") != "pdf":
        return {}  # 공식 규정 청크에는 페이지 키 자체를 두지 않는다
    from hsrule.pdf_index import page_range

    first, last = page_range(regulation["page_starts"], regulation["page_numbers"], start, end)
    return {"page_start": first, "page_end": last}


def verify_chunks(regulation: dict, chunks: list[dict], tokenizer, max_tokens: int = 128) -> list[str]:
    """누락·중복·잘림·한도 초과를 찾는다. 문제가 없으면 빈 목록을 반환한다."""
    text, problems = regulation["text"], []
    covered = [False] * len(text)
    ids = set()
    for chunk in chunks:
        if chunk["id"] in ids:
            problems.append(f"중복 청크 ID: {chunk['id']}")
        ids.add(chunk["id"])
        start, end = chunk["source_start"], chunk["source_end"]
        if text[start:end] != chunk["content"]:
            problems.append(f"원문 범위와 내용이 다릅니다: {chunk['id']}")
        if not chunk["unit_start"] <= start < end <= chunk["unit_end"]:
            problems.append(f"청크가 조항 경계를 넘었습니다: {chunk['id']}")
        if len(tokenizer.encode(chunk["embedding_text"])) > max_tokens:
            problems.append(f"토큰 한도 초과: {chunk['id']}")
        for index in range(start, end):
            covered[index] = True
    missing = [i for i, char in enumerate(text) if not char.isspace() and not covered[i]]
    if missing:
        problems.append(f"원문 {len(missing)}자가 어떤 청크에도 포함되지 않았습니다 (첫 위치 {missing[0]}).")
    if regulation.get("articles"):  # DOM 범위를 썼다면 모든 조문이 청크로 남고 범위를 넘지 않아야 한다.
        items = validate_dom_articles(text, regulation["articles"])
        by_label = {}  # 사이트 조문 ID는 빈 값일 수 있으므로 개정 안에서 유일한 라벨로 묶는다
        for chunk in chunks:
            if chunk.get("dom_label"):
                by_label.setdefault(chunk["dom_label"], []).append(chunk)
        for item in items:
            own = by_label.get(item["label"], [])
            if not own:
                problems.append(f"DOM 조문 {item['id']}({item['label']})의 청크가 없습니다.")
            elif any(c["source_end"] > item["end"] for c in own):
                problems.append(f"DOM 조문 {item['id']}({item['label']})의 청크가 범위를 넘었습니다.")
            elif item["deleted"] and not all(c["deleted"] for c in own):
                problems.append(f"DOM에서 삭제된 조문 {item['id']}({item['label']})이 검색 대상으로 남았습니다.")
    return problems
