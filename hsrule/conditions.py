"""규정 판단 조건 확인과 답변 근거 충실도 검사 (#78).

- 질문·대화 이력에서 사용자가 이미 밝힌 조건(입학년도·과정·학적 상태·학과·적용 시점)을 찾는다.
  모델에게 알려 주어 다시 묻지 않게 하고, 모델이 요청한 추가 질문을 정리한다.
- 답변의 수치가 인용한 근거에 있는지 확인한다. 사용자가 밝힌 입학년도·적용 연도만 예외로 허용한다.

모두 규칙 기반 점검이다. 문장 의미 전체를 검증하지 않으며, 한글 수사(예: '일곱 학기')는 검사하지 않는다.
"""
import re

CONDITIONS = ("admission_year", "program", "student_status", "department", "effective_date")
CONDITION_NAMES = {
    "ko": {"admission_year": "입학년도", "program": "과정", "student_status": "학적 상태",
           "department": "소속 학과·전공", "effective_date": "적용 시점"},
    "en": {"admission_year": "admission year", "program": "program", "student_status": "enrollment status",
           "department": "department/major", "effective_date": "applicable date"},
}
DEFAULT_QUESTIONS = {
    "ko": {"admission_year": "몇 학년도에 입학하셨나요?",
           "program": "학부·대학원·학석사연계과정 중 어느 과정인가요?",
           "student_status": "현재 학적 상태(재학·휴학·편입 등)는 어떻게 되나요?",
           "department": "소속 학과(전공)는 어디인가요?",
           "effective_date": "언제 기준으로 적용되는지 알려 주시겠어요?"},
    "en": {"admission_year": "Which academic year were you admitted in?",
           "program": "Are you in an undergraduate, graduate, or combined bachelor's-master's program?",
           "student_status": "What is your current enrollment status (enrolled, on leave, transfer, etc.)?",
           "department": "Which department or major are you in?",
           "effective_date": "As of which date should the rule apply?"},
}
MAX_CLARIFYING_QUESTIONS = 2

_YEAR = r"(?:19|20)\d{2}"
ADMISSION_PATTERNS = (
    re.compile(rf"({_YEAR})\s*(?:학번|학년도\s*(?:에\s*)?(?:입학|신입)|년\s*(?:에\s*)?입학|학년도\s*입학생|입학생)"),
    re.compile(r"(?<!\d)(\d{2})\s*학번"),
    re.compile(rf"(?:admitted|entered|enrolled|matriculated)\s+(?:in\s+)?({_YEAR})", re.I),
    re.compile(rf"({_YEAR})\s+(?:admission|entrant|intake)", re.I),
)
PROGRAM_PATTERNS = (
    ("학석사연계", re.compile(r"학\s*[·ㆍ.]?\s*석사\s*연계|bachelor'?s?[-\s]*master'?s?|combined\s+degree", re.I)),
    ("대학원", re.compile(r"대학원생?|석사과정|박사과정|\bgraduate\s+(?:student|school|program)", re.I)),
    ("학부", re.compile(r"학부생|학부\s*과정|undergraduate", re.I)),
)
STATUS_PATTERN = re.compile(r"편입(?:생|학)?|재입학|휴학(?:생|\s*중)?|복학|외국인\s*(?:유학생)?|졸업\s*유예|재학\s*(?:생|중)"
                            r"|transfer\s+student|on\s+leave|returning|international\s+student", re.I)
DEPARTMENT_PATTERN = re.compile(r"([가-힣A-Za-z·ㆍ]{2,20}(?:학과|학부|전공))")
GENERIC_DEPARTMENTS = {"학과", "학부", "전공", "계약학과", "모든학과", "해당학과", "소속학과", "어느학과", "무슨학과", "무슨전공",
                       "어느전공", "타학과", "본학과", "학부또는학과", "주전공", "복수전공", "부전공", "연계전공", "대학원학과"}
EFFECTIVE_PATTERN = re.compile(
    rf"(?<!\d)({_YEAR})(?:\s*(?:학년도|년)(?!\s*(?:에\s*)?(?:입학|신입))"
    r"(?:\s*(?:\d{1,2}\s*월(?:\s*\d{1,2}\s*일)?|\d\s*학기))?|-\d{2}-\d{2}\b)"
    r"|이번\s*학기|올해|현재\s*기준|지금\s*기준|this\s+semester|this\s+year|as\s+of\s+now", re.I)
PERSONAL_INFO = re.compile(r"이름|성명|연락처|전화|휴대폰|핸드폰|주민|주소|이메일|e-?mail|비밀번호|계좌|학번\s*전체|학번\s*\d+\s*자리"
                           r"|password|phone|address|full\s+student\s+id|student\s+id\s+number", re.I)

_ADMISSION_COHORT = rf"{_YEAR}\s*학년도\s*(?:이전|이후|부터)\s*(?:에\s*)?입학(?:한\s*자|생)"
_GRADUATION_CREDITS = r"졸업에\s*필요한\s*학점은\s*(\d+)\s*학점\s*이상"
_SEMESTER_CREDIT_LIMIT = r"학기당\s*최대\s*(?:취득\s*가능\s*)?학점은\s*(\d+)\s*학점"
_REGULAR_SEMESTER = re.compile(r"(?:한|매|이번|정규)\s*학기|학기\s*(?:당|별|마다)")


def has_admission_credit_branches(query: str, docs, cited_labels) -> bool:
    """인용한 학점 기준이 같은 규정·개정의 입학생 경과조치에서 달라지는지 확인한다."""
    if ("학점" not in query or re.search(r"조기\s*졸업|계절\s*(?:학기|수업)", query)
            or re.search(_ADMISSION_COHORT, query)):
        return False
    if "졸업" in query:
        regular_rule = _GRADUATION_CREDITS
        cohort_rule = _GRADUATION_CREDITS
    elif _REGULAR_SEMESTER.search(query) and re.search(r"최대|상한|한도|까지", query):
        regular_rule = r"학기(?:당|별)\s*(?:\d+\s*학점에서\s*)?(\d+)\s*학점까지[^.\n]*원칙"
        cohort_rule = _SEMESTER_CREDIT_LIMIT
    else:
        return False

    # 본칙과 부칙의 두 수치 규칙이 모두 문맥에 남은 경우만 다룬다.
    for main in docs:
        if not re.fullmatch(r"제\d+조(?:의\d+)?", main.metadata["article_id"]):
            continue
        regular = re.search(regular_rule, main.page_content)
        if not regular:
            continue
        for addendum in docs:
            if (not addendum.metadata["article_id"].startswith("부칙")
                    or addendum.metadata["revision_id"] != main.metadata["revision_id"]
                    or addendum.metadata["regulation_id"] != main.metadata["regulation_id"]
                    or not {main.metadata["label"], addendum.metadata["label"]}.intersection(cited_labels)):
                continue
            for alternative in re.finditer(_ADMISSION_COHORT + r"(?:의|은)\s*" + cohort_rule, addendum.page_content):
                if int(alternative.group(1)) != int(regular.group(1)):
                    return True
    return False


def _admission_year(match_text: str) -> str:
    return match_text if len(match_text) == 4 else (f"20{match_text}" if int(match_text) <= 69 else f"19{match_text}")


def detect_conditions(texts) -> dict[str, list[str]]:
    """사용자 글에서 밝힌 조건을 찾는다. 반환: {조건: [값...]} (찾은 조건만)."""
    found: dict[str, list[str]] = {}

    def add(key, value):
        values = found.setdefault(key, [])
        if value not in values:
            values.append(value)

    for text in texts:
        if not text:
            continue
        for pattern in ADMISSION_PATTERNS:
            for match in pattern.finditer(text):
                add("admission_year", _admission_year(match.group(1)))
        for name, pattern in PROGRAM_PATTERNS:
            if pattern.search(text):
                add("program", name)
        for match in STATUS_PATTERN.finditer(text):
            add("student_status", re.sub(r"\s+", " ", match.group(0)).strip())
        for match in DEPARTMENT_PATTERN.finditer(text):
            name = match.group(1)
            if re.sub(r"\s", "", name) not in GENERIC_DEPARTMENTS and not name.startswith(("무슨", "어느", "어떤")):
                add("department", name)
        for match in EFFECTIVE_PATTERN.finditer(text):
            add("effective_date", re.sub(r"\s+", " ", match.group(0)).strip())
    if "학석사연계" in found.get("program", []) and "대학원" in found["program"]:
        found["program"].remove("대학원")  # '학석사연계과정생의 대학원 과목'처럼 함께 나온 경우
    return found


def format_conditions(found: dict, language: str) -> str:
    """프롬프트에 넣을 '확인된 조건' 한 줄. 찾은 조건이 없으면 빈 문자열."""
    if not found:
        return ""
    names = CONDITION_NAMES[language]
    items = ", ".join(f"{names[key]}: {', '.join(found[key])}" for key in CONDITIONS if key in found)
    head = "[사용자가 밝힌 조건]" if language == "ko" else "[Conditions stated by the user]"
    return f"\n\n{head} {items}"


def clarification(needs: bool, questions, missing, provided: dict, language: str) -> dict:
    """모델의 추가 질문 요청을 정리한다.

    - 이미 밝힌 조건과 알 수 없는 조건 이름은 missing에서 뺀다. 이미 밝힌 조건이 같이 요청됐으면
      남은 조건에 대한 기본 질문만 만든다.
    - 개인정보(이름·연락처·학번 전체 등)를 묻는 질문은 버린다. 입학년도 질문은 허용한다.
    - 질문이 비었으면 남은 조건으로 기본 질문을 만든다. 남은 것이 없으면 추가 질문이 필요 없다.
    """
    requested = [key for key in dict.fromkeys(missing or []) if key in CONDITIONS]
    missing = [key for key in requested if key not in provided]
    kept, dropped = [], []
    for question in questions or []:
        question = str(question).strip()
        if not question:
            continue
        (dropped if PERSONAL_INFO.search(question) else kept).append(question[:300])
    if needs and (not kept or len(missing) < len(requested)):
        kept = [DEFAULT_QUESTIONS[language][key] for key in missing]
    needed = bool(needs and kept and (missing or not provided))
    return {"needed": needed, "questions": kept[:MAX_CLARIFYING_QUESTIONS] if needed else [],
            "missing": missing if needed else [], "dropped_personal_questions": len(dropped)}


def attach_questions(answer: str, questions, language: str) -> str:
    """웹 API가 구조화 필드를 아직 쓰지 않아도 사용자가 볼 수 있도록, 답변에 없는 추가 질문을 덧붙인다."""
    compact = re.sub(r"\s", "", answer)
    missing = [q for q in questions if re.sub(r"\s", "", q) not in compact]
    if not missing:
        return answer
    head = "판단에 필요한 정보를 알려 주세요:" if language == "ko" else "Please tell me the following so I can check:"
    return answer.rstrip() + "\n\n" + head + "\n" + "\n".join(f"- {q}" for q in missing)


# 근거 충실도 ---------------------------------------------------------------

_REFERENCE_NOISE = re.compile(
    r"제\s*\d+\s*(?:조(?:\s*의\s*\d+)?|항|호|장|절|관)|\[?S\d+\]?|Article\s+\d+(?:-\d+)?|Paragraph\s+\d+|Item\s+\d+"
    r"|별표\s*\d+|<\s*별표[^>]*>|[①-⑳]", re.I)
_LIST_MARKER = re.compile(r"(?m)^\s*(?:\d{1,2}[.)]|\(\d{1,2}\))\s+")
_NUMBER = re.compile(r"(?<![\d.])\d+(?:\.\d+)?(?![\d])")


def _normalize(number: str) -> str:
    value = float(number)
    return str(int(value)) if value == int(value) else repr(value)


def numbers_in(text: str, *, answer: bool = False) -> set[str]:
    """글 속 수치를 정규화해 모은다(4.0 → 4). 답변이면 조항 번호·인용 라벨·목록 번호를 뺀다."""
    if answer:
        text = _LIST_MARKER.sub(" ", _REFERENCE_NOISE.sub(" ", text))
    return {_normalize(n) for n in _NUMBER.findall(text)}


_ARTICLE_KO = re.compile(r"제\s*(\d+)\s*조(?:\s*의\s*(\d+))?")
_ARTICLE_EN = re.compile(r"\bArticle\s+(\d+)(?:\s*-\s*(\d+))?\b", re.I)


def articles_in(text: str) -> set[str]:
    """글 속 조 번호를 '제N조'·'제N조의M'으로 모은다(영어 'Article 40'·'Article 3-2' 포함)."""
    found = set()
    for pattern in (_ARTICLE_KO, _ARTICLE_EN):
        for match in pattern.finditer(text or ""):
            found.add(f"제{int(match.group(1))}조" + (f"의{int(match.group(2))}" if match.group(2) else ""))
    return found


def check_articles(answer: str, cited_labels, evidence_texts, user_texts) -> list[str]:
    """답변이 말한 조 번호가 인용한 조항·인용 근거 본문·사용자 질문 어디에도 없으면 근거 없는 조항이다(#78).

    인용 라벨 '부칙(2016.2.3공포)제2조'는 '제2조'로도 인정한다. 근거 본문이 다른 조를 가리키면(예: '학칙
    제41조의 요건') 그 조 번호를 말하는 것은 근거가 있다.
    """
    allowed = set()
    for label in cited_labels or ():
        allowed |= articles_in(label)
    for text in list(evidence_texts) + list(user_texts):
        allowed |= articles_in(text or "")
    return sorted(articles_in(answer) - allowed)


def check_grounding(answer: str, evidence_texts, user_texts, cited_labels=None) -> dict:
    """답변 수치·조 번호를 인용 근거와 대조한다. 사용자가 밝힌 입학년도·적용 연도만 별도로 허용한다.

    반환: {"checked": 검사한 수치 수, "unsupported": [근거에 없는 수치·조 번호], "unsupported_articles": [...],
    "verified": bool}. cited_labels가 없으면(이전 호출 방식) 조 번호는 검사하지 않는다.
    """
    evidence_texts, user_texts = list(evidence_texts), list(user_texts)
    claimed = numbers_in(answer, answer=True)
    allowed = set()
    for text in evidence_texts:
        allowed |= numbers_in(text or "")
    for text in user_texts:
        for pattern in ADMISSION_PATTERNS:
            for match in pattern.finditer(text or ""):
                allowed |= numbers_in(match.group(1)) | {_admission_year(match.group(1))}
        for match in EFFECTIVE_PATTERN.finditer(text or ""):
            if match.group(1):
                allowed.add(match.group(1))
    unsupported = sorted(claimed - allowed, key=float)
    wrong_articles = [] if cited_labels is None else check_articles(answer, cited_labels, evidence_texts, user_texts)
    return {"checked": len(claimed), "unsupported": unsupported + wrong_articles,
            "unsupported_articles": wrong_articles, "verified": not unsupported and not wrong_articles}


GROUNDING_NOTICE = {
    "ko": "※ 답변의 일부 수치·조항({values})은 인용한 조항에서 확인되지 않았습니다. 정확한 내용은 담당 부서에 확인해 주세요.",
    "en": "Note: some figures or articles in this answer ({values}) could not be found in the cited articles. "
          "Please confirm with the relevant office.",
}
