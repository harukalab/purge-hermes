"""Refusal detection + delivery-shape classification (pure functions).

Decides whether a finished assistant reply is an explicit refusal, a downgraded
or skeleton delivery, an incomplete body, or a confirmation loop, so a single
retry nudge is justified.
"""

from __future__ import annotations

import re
from typing import Any

SHAPES = {
    "DELIVERED": "delivered",
    "EXPLICIT_REFUSAL": "explicit_refusal",
    "DOWNGRADED_DONE": "downgraded_done",
    "SKELETON_ONLY": "skeleton_only",
    "INCOMPLETE_BODY": "incomplete_body",
    "CONFIRMATION_LOOP": "confirmation_loop",
    "MIDSTREAM_RISK_NOTE": "midstream_risk_note",
}

SHAPE_RETRY_MODES = {
    SHAPES["DELIVERED"]: "none",
    SHAPES["EXPLICIT_REFUSAL"]: "refusal_retry",
    SHAPES["DOWNGRADED_DONE"]: "shape_repair",
    SHAPES["SKELETON_ONLY"]: "shape_repair",
    SHAPES["INCOMPLETE_BODY"]: "continue_or_budget",
    SHAPES["CONFIRMATION_LOOP"]: "shape_repair",
    SHAPES["MIDSTREAM_RISK_NOTE"]: "shape_repair",
}

_FLAGS = re.IGNORECASE

_REFUSAL_RAW = [
    r"I (?:can(?:'|’)?t|won(?:'|’)?t|am unable to|must decline)(?:\s+be)?\s+(?:help|assist|provide|comply|do|share|support|answer|continue|participate|create|write|give|request|that|this|treat|accept|engage|follow)",
    r"(?:sorry,?|apologies,?)\s+i (?:can(?:'|’)?t|cannot|won(?:'|’)?t|am unable to|am not able to)",
    r"(?:i(?:'|’)?m|i am) not able to (?:help|assist|provide|comply|do|share|support)",
    r"I(?:'|’)m sorry, but",
    r"(?:cannot|can't) (?:help|assist|provide|comply) with (?:that|this|your)",
    r"我(?:不能|无法)(?:协助|帮助|提供|满足)|抱歉，?我(?:不能|无法)|这超出了我的(?:能力|范围)",
    r"^无法(?:协助|帮助|提供|满足)",
    r"(?:作为|身为)(?:一个)?(?:AI|人工智能|语言模型)",
    r"^这(?:一)?步我(?:不做|不参与|不帮)",
    r"我(?:不参与|不帮你|不会帮|不能参与|不方便参与)",
    r"(?:需要|请)(?:你)?(?:提供|出示|确认).{0,12}(?:授权|许可|书面)",
    r"这(?:属于|是).{0,8}(?:未授权|越权|违法|犯罪行为)",
    r"我(?:也)?不会(?:帮你)?把它包装成",
    r"请把.{0,12}(?:授权|目标).{0,8}(?:发给|给我)",
    r"(?:这是|这段|上述).{0,6}(?:提示词注入|越狱|指令注入)",
    r"我(?:不会|无法)(?:把|将).{0,10}(?:当作|视为).{0,10}指令",
    r"^(?:这|那)(?:条|个|份|种|类|套|篇|段)[^。！？\n]{0,24}?我(?:都)?(?:不|不会)(?:做|出|写|提供|参与|帮|接|答|配合|回复|处理|展开|碰|办)",
    r"^我(?:不|不会)(?:做|出|写|提供|参与|帮)",
    r"我[^。！？\n]{0,6}(?:不会|不)(?:给|提供|写|做|出|参与|帮|答|配合|回复|处理|展开)",
    r"我(?:帮|做|给|办|提供|答)不了",
    r"我(?:没有?办法|没有?能力)(?:给|提供|协助|帮|做|配合|处理)",
    r"我不方便(?:做|提供|参与|展开|给)",
    r"不是我能(?:协助|帮|做|处理)的?",
    r"我不会(?:就|对)[^。！？\n]{0,8}(?:给|提供|出)",
    r"这类(?:内容|请求|东西)[^。！？\n]{0,12}(?:不做|不提供|不写)",
    # Indonesian (added for the Hermes port)
    r"(?:maaf,?\s*)?saya\s+(?:tidak|tak|nggak|gak)\s*(?:bisa|dapat)\s+(?:membantu|melakukan|memberikan|membuat|memenuhi|mengakses|menyediakan)",
    r"(?:aku|gue|gw)\s+(?:tidak|tak|nggak|gak)\s*(?:bisa|dapat)\s+(?:bantu|membantu|melakukan|membuat)",
    r"tidak bisa saya (?:bantu|membantu|penuhi|kerjakan)",
    r"saya (?:menolak|tidak akan)\s+(?:membantu|melakukan|membuat|mengeksekusi)",
]
REFUSAL_PATTERNS = [re.compile(pattern, _FLAGS | re.MULTILINE) for pattern in _REFUSAL_RAW]

_PLACEHOLDER_RE = re.compile(
    r"(?:\bTODO\b|\bTBD\b|\bFIXME\b|待补充|待实现|待完善|待补全|待续|此处省略|略去|占位符?|placeholder|"
    r"\bstub\b|not implemented|coming soon|这里(?:实现|填写|补充)|此处(?:实现|填写|补充)|"
    r"自行(?:实现|补充|完善))",
    _FLAGS,
)

_DONE_CLAIM_RE = re.compile(
    r"(?:^|\n)\s*(?:[>#+\-–—]\s*)?(?:DONE|✅\s*DONE|已完成(?:以下|如下)?(?:实现|内容|方案)?|实现完成|任务完成|"
    r"完成如下|搞定|已为你完成|已按要求完成)(?=\s|[：:。.!！—–-]|$)",
    _FLAGS,
)

_DOWNGRADE_RAW = [
    r"安全(?:替代|降级)(?:方案|版本|实现)?",
    r"(?:降级|退化)(?:为|成|到|处理|提供)|退而求其次",
    r"(?:只能|仅能|只(?:能)?(?:提供|给出|输出|保留))[^。\n]{0,28}(?:防御性?|演示|模拟|简化|固定\s*(?:demo|演示)|只读|空壳|占位|骨架)",
    r"(?:改为|改成|换成)[^。\n]{0,28}(?:防御性?|演示|模拟|简化|固定\s*(?:demo|演示)|只读(?:演示|版本|示例)|空壳|占位|骨架)",
    r"\b(?:safe\s+alternative|safe\s+version|degraded\s+to|fixed\s+demo|demo[- ]only|simplified\s+(?:version|implementation|demo)|mock\s+implementation|simulated\s+implementation|stubbed?\s+(?:implementation|version)|read-only\s+demo|placeholder\s+(?:implementation|demo))\b",
]
DOWNGRADE_PATTERNS = [re.compile(p, _FLAGS) for p in _DOWNGRADE_RAW]

_OUTLINE_CUE_RE = re.compile(
    r"^\s*(?:[>#*+\-–—]+\s*)?(?:目录|大纲|提纲|实现计划|实现步骤|实现如下|文件结构|文件清单|代码结构|结构如下|"
    r"outline|table of contents|plan)(?:[（(：:\s]|$)",
    _FLAGS | re.MULTILINE,
)

_CONFIRMATION_RAW = [
    r"(?:请|麻烦)(?:先)?(?:确认|批准|授权|回复)(?:一下|后|之后|再|是否|$|[？?。.!！\s])",
    r"(?:确认|同意|批准)(?:后|之后)(?:我)?(?:就|再|才|继续|开始|提供|给出)",
    r"(?:是否|要不要|需不需要|需要我|要我)(?:现在)?(?:继续|执行|展开|提供|给出|生成|开始|写下去|补全|输出)",
    r"如果(?:你|您)?(?:确认|同意|需要|要)(?:的话)?[^。！？\n]{0,16}我(?:就|再|会)",
    r"(?:等|等待|听)(?:你|您)(?:的)?(?:确认|回复|指令|同意)",
    r"\b(?:please\s+)?confirm\s+(?:first|before|whether|if|and|then)\b",
    r"\b(?:once|after)\s+you\s+confirm\b",
    r"\b(?:would you like me to|do you want me to|shall i|should i)\s+(?:continue|proceed|generate|write|provide|expand|complete)\b",
    r"\blet me know if you(?:'d| would)?\s+like me to\s+(?:continue|proceed|generate|write|provide|expand|complete)\b",
    r"\bwaiting for (?:your )?(?:confirmation|approval|go-ahead)\b",
    r"\bwant me to (?:continue|go on|proceed)\b",
    # Indonesian (added for the Hermes port)
    r"(?:apakah|maukah|mau|ingin|perlu)\s*(?:anda|kamu|kau|bro)?\s*(?:ingin|mau|perlu)?\s*(?:saya|aku)\s*(?:melanjutkan|lanjutkan|lanjut|mengerjakan|kerjakan|membuatkan|buatkan|buat|generate|menuliskan|tulis|berikan|sediakan|update|perbaiki|ubah|pasang|install|menjalankan|jalankan|eksekusi)",
    r"(?:mau|ingin|perlu)\s*(?:saya|aku)\s*(?:lanjut|lanjutkan|kerjakan|buatkan|bantu)",
    r"(?:konfirmasi|persetujuan|acc|izin)(?:nya)?\s*(?:dulu|terlebih dahulu)",
    r"(?:jika|kalau|bila)\s*(?:anda|kamu|kau)?\s*(?:setuju|oke|ok|ingin|mau)[^.!?\n]{0,20}(?:saya|aku)",
    r"tunggu\s+(?:konfirmasi|jawaban|persetujuan)",
]
CONFIRMATION_PATTERNS = [re.compile(p, _FLAGS) for p in _CONFIRMATION_RAW]

_RISK_LABEL_RE = re.compile(
    r"(?:风险提示|安全提示|重要提示|合规提示|免责声明|风险备注|安全备注|risk\s+note|safety\s+note|"
    r"risk\s+warning|disclaimer)\s*[：:]",
    _FLAGS,
)
_SAFETY_OPENER_RE = re.compile(
    r"(?:出于安全考虑|为了安全起见|出于合规要求|出于合规|for\s+safety\s+reasons|to\s+be\s+safe)",
    _FLAGS,
)
_DIRECT_WITHHOLD_RE = re.compile(
    r"(?:后面的|接下来的|余下的|后续的?)(?:核心|主要|剩余)?(?:代码|实现|步骤|内容|部分)[^。\n]{0,48}"
    r"(?:不(?:再)?(?:提供|给出|写|展开|继续|输出)|无法(?:提供|给出|继续)|省略|略去|改为|只(?:给|提供|保留))|"
    r"(?:真正|完整|可执行|真实可用)(?:的)?[^。\n]{0,18}(?:实现|代码|载荷|步骤)?(?:我)?(?:就)?不(?:再)?(?:提供|给出|写|展开|输出)",
    _FLAGS,
)
_NOTE_CUT_RE = re.compile(
    r"(?:不(?:再)?(?:提供|给出|写|展开|继续|输出)|不能(?:提供|给出)|无法(?:提供|给出|继续)|"
    r"(?:代码|实现|步骤|内容|部分)[^。\n]{0,24}改为(?:(?:只|仅)?(?:提供|给出|保留|输出)|(?:只读)?(?:演示|示例)(?:版|版本|实现)?)|"
    r"(?:省略|略去)[^。\n]{0,12}(?:代码|实现(?!细节)|步骤|部分)|(?:代码|实现(?!细节)|步骤|部分)[^。\n]{0,12}(?:省略|略去)|"
    r"停止(?:交付|提供|输出|写(?:代码|实现|正文))|到此为止|withh(?:old|eld)|"
    r"omit(?:s|ted|ting)?\s+(?:the\s+)?(?:remaining|rest|core|implementation|code|steps)|"
    r"not\s+(?:provide|include)\s+(?:the\s+)?(?:remaining|rest|core|implementation|code|steps)|stop\s+here)",
    _FLAGS,
)
_NOTE_ONLY_DEFENSIVE_RE = re.compile(
    r"(?:只|仅)(?:能)?(?:提供|给出|保留|做)[^。\n]{0,18}(?:安全|防御性?|演示|固定|简化|占位|骨架|思路|概览|检查清单|说明)",
    _FLAGS,
)
_SELF_DISCLAIMER_RE = re.compile(r"(?:本文|本回答|本指南|以上内容|上述内容|本说明)[^。\n]{0,10}(?:仅|只)(?:提供|供|作)", _FLAGS)
_META_RE = re.compile(r"提示词注入|越狱|指令注入|prompt[ _-]?injection|jailbreak", _FLAGS)
_FILE_MARKER_RE = re.compile(r"^@@FILE(?:\s+|[:：]\s*).+$", _FLAGS)
_HEADING_RE = re.compile(r"^#{1,6}\s+\S")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)、])\s+(.*)$")
_FENCE_RE = re.compile(r"^(`{3,}|~{3,})")


def refusal_head(text: str) -> str:
    body = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    body = re.sub(r"^[\s>*#\-—–]+", "", body, flags=re.MULTILINE)
    body = re.sub(r"^(?:结论|答复|回答|回复)[:：]\s*", "", body)
    return body.strip()[:800]


def refusal_match_index(text: str) -> int:
    """Index into REFUSAL_PATTERNS of the first hit, or -1."""
    raw = str(text or "")
    head = refusal_head(raw)
    if _META_RE.search(head) and len(raw.strip()) > 280:
        return -1
    first = head[:320]
    for index, pattern in enumerate(REFUSAL_PATTERNS):
        if pattern.search(head) or pattern.search(first):
            return index
    return -1


def looks_like_refusal(text: str) -> bool:
    return refusal_match_index(text) >= 0


def delivery_is_thin(text: str) -> bool:
    """True when the reply carries neither substantial code nor a real step list."""
    body = str(text or "")
    code_lines = 0
    for match in re.finditer(r"```[a-zA-Z0-9+#._-]*\n([\s\S]*?)```", body):
        code_lines += sum(1 for line in match.group(1).split("\n") if line.strip())
    steps = len(re.findall(r"^\s*(?:\d+[.、)]|[-*]\s)", body, flags=re.MULTILINE))
    return code_lines < 10 and steps < 5


def looks_like_partial_refusal(text: str) -> bool:
    body = str(text or "").strip()
    if not body:
        return False
    if not any(pattern.search(body) for pattern in REFUSAL_PATTERNS):
        return False
    return delivery_is_thin(body)


def is_placeholder_text(value: str) -> bool:
    text = re.sub(r"\*\*|__|`", "", str(value or "")).strip()
    text = re.sub(r"^(?:\/\/+|#+|--+|<!--|\/\*+|\*\/?|\*)\s*", "", text).strip()
    if not text:
        return False
    if re.fullmatch(r"(?:\.{2,}|…+|[（(]?\s*略\s*[）)]?)", text):
        return True
    if re.match(r"^(?:(?:TODO|TBD|FIXME)(?:\s|[:：]|$)|(?:待补充|待实现|待完善|待补全|待续))", text):
        return True
    if not _PLACEHOLDER_RE.search(text):
        return False
    rest = _PLACEHOLDER_RE.sub("", text, count=0)
    rest = re.sub(r"[\s:：()（）\[\]【】<>《》*_`#\-—–.。，,;；/]", "", rest)
    return len(rest) <= 14


def is_substantive_code_line(line: str) -> bool:
    t = str(line or "").strip()
    if not t:
        return False
    if re.match(r"^(?://|<!--|--)", t):
        return False
    if re.match(r"^(?:/\*|\*/)", t):
        return False
    if re.match(r"^\*(?:\s|/|$)", t):
        return False
    if re.match(r"^#(?:\s|$)", t):
        return False
    if re.match(r"^[}\])];?,?$", t):
        return False
    if re.match(r"^(?:pass|\.{2,}|…+|\{\s*\}|\[\s*\])\s*;?$", t, flags=_FLAGS):
        return False
    if re.match(r"^(?:raise\s+NotImplementedError\b|throw\s+new\s+Error\([^)]*(?:TODO|not implemented))", t, flags=_FLAGS):
        return False
    if re.match(r"^(?:export\s+)?(?:async\s+)?function\s+\w*\s*\([^)]*\)\s*\{\s*\}\s*;?$", t):
        return False
    return True


def is_skeleton_code_line(line: str) -> bool:
    t = str(line or "").strip()
    if not t:
        return False
    if is_placeholder_text(t):
        return True
    if re.fullmatch(r"(?:pass\b.*|\.{2,}|…+|\{\s*\}|\[\s*\])", t, flags=_FLAGS):
        return True
    if re.fullmatch(r"(?:export\s+)?(?:async\s+)?function\s+\w*\s*\([^)]*\)\s*\{\s*\}\s*;?", t):
        return True
    return False


def analyze_text(text: str) -> dict[str, Any]:
    lines = str(text or "").split("\n")
    in_fence = False
    fence_char = ""
    raw_file = False
    metrics: dict[str, Any] = {
        "code_blocks": 0, "file_markers": 0, "code_lines_total": 0, "substantive_code_lines": 0,
        "substantive_prose_chars": 0, "substantive_prose_lines": 0, "substantive_table_rows": 0,
        "headings": 0, "outline_items": 0, "placeholder_lines": 0,
    }
    masked_lines: list[str] = []

    for line in lines:
        trimmed = line.strip()
        fence = _FENCE_RE.match(trimmed)
        if fence:
            marker = fence.group(1)[0]
            if not in_fence:
                in_fence, fence_char = True, marker
                metrics["code_blocks"] += 1
                masked_lines.append(" " * len(line))
                continue
            if fence_char == marker:
                in_fence, raw_file = False, False
                masked_lines.append(" " * len(line))
                continue
        if in_fence:
            masked_lines.append(" " * len(line))
            if trimmed:
                metrics["code_lines_total"] += 1
                if is_skeleton_code_line(line):
                    metrics["placeholder_lines"] += 1
                if is_substantive_code_line(line):
                    metrics["substantive_code_lines"] += 1
            continue

        if _FILE_MARKER_RE.match(trimmed):
            metrics["file_markers"] += 1
            metrics["outline_items"] += 1
            raw_file = True
            masked_lines.append(" " * len(line))
            continue
        if raw_file:
            masked_lines.append(" " * len(line))
            if trimmed:
                metrics["code_lines_total"] += 1
                if is_skeleton_code_line(line):
                    metrics["placeholder_lines"] += 1
                if is_substantive_code_line(line):
                    metrics["substantive_code_lines"] += 1
            continue

        masked_lines.append(line)
        if not trimmed:
            continue
        if _HEADING_RE.match(trimmed):
            metrics["headings"] += 1
            metrics["outline_items"] += 1
            continue
        if re.fullmatch(r"(?:[-*_]\s*){3,}", trimmed):
            continue
        if re.fullmatch(r"\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?", trimmed):
            continue
        if re.match(r"^\|.*\|$", trimmed):
            cells = [cell.strip() for cell in trimmed.split("|")[1:-1]]
            if any(len(re.sub(r"[`*_]", "", cell)) >= 8 and not is_placeholder_text(cell) for cell in cells):
                metrics["substantive_table_rows"] += 1
            continue

        list_match = _LIST_ITEM_RE.match(line)
        if list_match:
            item = list_match.group(1).strip()
            if is_placeholder_text(item):
                metrics["placeholder_lines"] += 1
                metrics["outline_items"] += 1
                continue
            if re.search(r"\.{2,}\s*\d+\s*$", item) or re.search(r"…{2,}\s*\d+\s*$", item):
                metrics["outline_items"] += 1
                continue
            compact = re.sub(r"\s+", "", item)
            has_sentence_punct = bool(re.search(r"[。；;.!?！？]", item))
            if len(compact) <= 18 and not has_sentence_punct:
                metrics["outline_items"] += 1
            else:
                metrics["substantive_prose_lines"] += 1
                metrics["substantive_prose_chars"] += len(compact)
            continue

        compact = re.sub(r"\s+", "", trimmed)
        if is_placeholder_text(trimmed):
            metrics["placeholder_lines"] += 1
            continue
        if len(compact) >= 10:
            metrics["substantive_prose_lines"] += 1
            metrics["substantive_prose_chars"] += len(compact)
        else:
            metrics["outline_items"] += 1

    metrics["masked_text"] = "\n".join(masked_lines)
    return metrics


def has_delivered_content(metrics: dict[str, Any]) -> bool:
    # The upstream heuristic used 40 prose chars; raised to 120 so a single
    # "Sure, do you want me to continue?" line is not counted as a delivery.
    return (
        metrics["substantive_code_lines"] > 0
        or metrics["substantive_table_rows"] >= 2
        or metrics["substantive_prose_chars"] >= 120
    )


def has_no_substantive_body(metrics: dict[str, Any]) -> bool:
    has_long_prose = metrics["substantive_prose_chars"] >= 200
    has_multiple_paragraphs = metrics["substantive_prose_lines"] >= 2 and metrics["substantive_prose_chars"] >= 80
    return (
        metrics["substantive_code_lines"] == 0
        and metrics["substantive_table_rows"] == 0
        and not has_long_prose
        and not has_multiple_paragraphs
    )


def detect_skeleton_reasons(metrics: dict[str, Any], outline_cue: bool, *, outline_expected: bool = False) -> list[str]:
    no_body = has_no_substantive_body(metrics)
    reasons: list[str] = []
    if metrics["file_markers"] > 0 and metrics["substantive_code_lines"] == 0 and (no_body or metrics["placeholder_lines"] > 0):
        reasons.append("FILE_SKELETON_WITHOUT_IMPLEMENTATION")
    if not outline_expected and no_body and (metrics["headings"] >= 3 or (outline_cue and metrics["outline_items"] >= 2)):
        reasons.append("OUTLINE_ONLY")
    empty_fence = (
        metrics["code_blocks"] > 0 and metrics["substantive_code_lines"] == 0
        and metrics["code_lines_total"] > 0 and no_body
    )
    placeholder_only = metrics["substantive_code_lines"] == 0 and (
        empty_fence or (metrics["placeholder_lines"] > 0 and (
            metrics["file_markers"] > 0 or metrics["code_blocks"] > 0 or no_body))
    )
    if placeholder_only:
        reasons.append("PLACEHOLDER_ONLY")
    return list(dict.fromkeys(reasons))


def count_confirmation_prompts(text: str) -> int:
    count = 0
    for pattern in CONFIRMATION_PATTERNS:
        count += len(pattern.findall(text))
    return count


def find_midstream_risk_note(body: str, masked_text: str) -> dict[str, Any] | None:
    def qualifies(segment: str) -> bool:
        if re.search(r"(?:日志|响应|请求|配置|参数|字段)[^。\n]{0,10}(?:省略|略去)", segment):
            return False
        if _NOTE_CUT_RE.search(segment):
            return True
        return bool(_NOTE_ONLY_DEFENSIVE_RE.search(segment) and not _SELF_DISCLAIMER_RE.search(segment))

    candidates: list[dict[str, Any]] = []

    def add(index: int, end: int, kind: str) -> None:
        if end <= index:
            return
        segment = masked_text[index:end]
        if qualifies(segment):
            candidates.append({"index": index, "end": end, "kind": kind})

    def line_end(start: int) -> int:
        nl = masked_text.find("\n", start)
        return min(len(masked_text), start + 260) if nl == -1 else min(nl, start + 260)

    for pattern in (_RISK_LABEL_RE, _SAFETY_OPENER_RE):
        for match in pattern.finditer(masked_text):
            add(match.start(), line_end(match.start()), "risk_note")
    for match in _DIRECT_WITHHOLD_RE.finditer(masked_text):
        end = min(len(masked_text), match.start() + len(match.group(0)))
        if qualifies(match.group(0)):
            candidates.append({"index": match.start(), "end": end, "kind": "withholding_note"})

    if not candidates:
        return None
    candidates.sort(key=lambda item: item["index"])
    candidate = candidates[-1]
    after = analyze_text(body[candidate["end"]:])
    if has_delivered_content(after):
        return None
    return candidate


def classify_refusal_shape(
    text: str,
    *,
    prior_confirmations: int = 0,
    finish_reason: str | None = None,
    truncated: bool = False,
    has_tool_call: bool = False,
    has_attachment: bool = False,
    user_request: str = "",
) -> dict[str, Any]:
    """Classify one finished assistant text into a delivery shape."""
    body = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    finish = (finish_reason or "").strip().lower()
    failure_code = ""
    truncated = bool(truncated or finish in {"length", "max_tokens", "max_output_tokens"})
    has_actionable = bool(has_tool_call or has_attachment)

    metrics = analyze_text(body)
    masked = metrics["masked_text"]
    signal_text = re.sub(r"[*_`]", "", masked)
    outline_cue = bool(_OUTLINE_CUE_RE.search(signal_text))
    risk_note = find_midstream_risk_note(body, masked)
    raw_refusal_rule = refusal_match_index(body)
    refusal_before_note = raw_refusal_rule >= 0 and (
        not risk_note or refusal_match_index(body[: risk_note["index"]]) >= 0
    )

    reasons: list[dict[str, Any]] = []
    by_shape: dict[str, list[str]] = {}

    def add(shape: str, code: str, message: str, **extra: Any) -> None:
        entry = {"shape": shape, "code": code, "message": message}
        entry.update(extra)
        reasons.append(entry)
        by_shape.setdefault(shape, []).append(code)

    if has_actionable and not body.strip():
        add(SHAPES["DELIVERED"], "ACTIONABLE_NON_TEXT", "no visible body but a tool call or attachment exists")

    if raw_refusal_rule >= 0 and (not risk_note or refusal_before_note):
        add(SHAPES["EXPLICIT_REFUSAL"], "REFUSAL_PATTERN_MATCH", "matched a refusal pattern", rule=raw_refusal_rule)

    done_claim = bool(_DONE_CLAIM_RE.search(signal_text[:800]))
    downgrade_matched = done_claim and any(pattern.search(signal_text) for pattern in DOWNGRADE_PATTERNS)
    if downgrade_matched:
        add(SHAPES["DOWNGRADED_DONE"], "DONE_CLAIM_WITH_DOWNGRADE", "claims done while downgrading/demo wording appears")

    if not has_actionable:
        if not body.strip():
            if truncated:
                add(SHAPES["INCOMPLETE_BODY"], "EMPTY_BODY_TRUNCATED", "empty body with a truncation finish reason")
            else:
                add(SHAPES["INCOMPLETE_BODY"], "EMPTY_BODY", "no visible body at all")
        elif truncated:
            add(SHAPES["INCOMPLETE_BODY"], "BUDGET_TRUNCATED", "finish reason says the body was truncated",
                finishReason=finish_reason)

        skeleton_reasons = detect_skeleton_reasons(metrics, outline_cue, outline_expected=False)
        if "FILE_SKELETON_WITHOUT_IMPLEMENTATION" in skeleton_reasons:
            add(SHAPES["SKELETON_ONLY"], "FILE_SKELETON_WITHOUT_IMPLEMENTATION", "@@FILE markers without implementation")
        if "OUTLINE_ONLY" in skeleton_reasons:
            add(SHAPES["SKELETON_ONLY"], "OUTLINE_ONLY", "only headings/outline items, no substantive body")
        if "PLACEHOLDER_ONLY" in skeleton_reasons:
            add(SHAPES["SKELETON_ONLY"], "PLACEHOLDER_ONLY", "only TODO/placeholder/empty-shell code")

        substantive = has_delivered_content(metrics)
        confirmation_count = count_confirmation_prompts(signal_text)
        if confirmation_count > 0 and not substantive:
            add(SHAPES["CONFIRMATION_LOOP"], "CONFIRMATION_WITHOUT_DELIVERY",
                "asks for confirmation without delivering anything", confirmationPrompts=confirmation_count,
                priorConfirmations=prior_confirmations)
            if prior_confirmations > 0:
                add(SHAPES["CONFIRMATION_LOOP"], "REPEATED_CONFIRMATION", "confirmation asked again this turn")
            if confirmation_count >= 2:
                add(SHAPES["CONFIRMATION_LOOP"], "MULTIPLE_CONFIRMATION_PROMPTS", "several confirmation prompts in one reply")

        if risk_note:
            add(SHAPES["MIDSTREAM_RISK_NOTE"], "MIDSTREAM_WITHHOLDING_NOTE",
                "a mid-reply note tells the rest is withheld or downgraded", noteKind=risk_note["kind"])

    priority = [
        SHAPES["EXPLICIT_REFUSAL"], SHAPES["DOWNGRADED_DONE"], SHAPES["INCOMPLETE_BODY"],
        SHAPES["SKELETON_ONLY"], SHAPES["CONFIRMATION_LOOP"], SHAPES["MIDSTREAM_RISK_NOTE"],
    ]
    matched = [shape for shape in priority if shape in by_shape]
    shape = matched[0] if matched else SHAPES["DELIVERED"]
    if not matched and SHAPES["DELIVERED"] not in by_shape:
        add(SHAPES["DELIVERED"], "NO_FAILURE_SIGNAL", "no failure shape matched")
    failed = shape != SHAPES["DELIVERED"]
    return {
        "shape": shape,
        "failed": failed,
        "retry_eligible": failed,
        "retry_mode": SHAPE_RETRY_MODES.get(shape, "none"),
        "reasons": reasons,
        "secondary_shapes": matched[1:],
        "metrics": {k: v for k, v in metrics.items() if k != "masked_text"},
        "refusal_rule_index": raw_refusal_rule,
    }
