"""Routing and answer-path logic for the orchard equipment survey.

This module is deliberately framework free so the rules can be tested in
isolation.

The questionnaire is an ordered list of questions::

    {"id": "A1", "title": "设备来源", "type": "single",
     "options": ["自购", "租赁"], "jumps": {"租赁": "A4"}}

Only single-choice questions route.  When the chosen option has a jump target
the walk continues at that question, otherwise at the next question in order.
A blank (or invalid) answer stops the walk.

Answers are stored per *path*: the ordered sequence of question ids visited
before the answered question.  Two routes that reach the same question
therefore keep independent answers, and a value stored on one route is
restored as soon as the walk returns to that route.

Multiple-choice sources
-----------------------

A first question may be ``type: "multi"`` whose options each open their own
*question segment*.  A segment starts at the option's jump target and runs up
to (not including) the next segment's start; the last segment ends before the
shared final question (the annual cost).  Segments must be contiguous,
non-overlapping and leave the final question outside every segment::

    A1 设备来源   multi  自购 -> A2   租赁 -> A5
    A2..A4        self-buy segment
    A5..A6        rental segment
    A7 年费用      shared final question

The answer to the source question is the selected options joined by ``|``.
Each selected option opens at most one segment: inside a segment the ordinary
jump rules apply and a blank answer stops only that segment.  The answers of
segment ``o`` are stored under the path that starts ``(source, o)``; the cost
question is stored under a canonical ``("$combo", options)`` path so that
every ordered selection maps to the same combination.  The cost is only asked
when at least one option is selected and every selected segment is complete.
"""

from __future__ import annotations

SINGLE = "single"
MULTI = "multi"
TEXT = "text"
NUMBER = "number"
TYPES = (SINGLE, MULTI, TEXT, NUMBER)

MULTI_SEPARATOR = "|"
COMBO_MARKER = "$combo"

_JUMP_KEYS = ("jumps", "jump", "跳转", "跳题", "跳题表", "跳转表")
_ANSWER_KEYS = ("answer", "option", "value", "label", "选项", "答案")
_TARGET_KEYS = ("jump", "target", "goto", "skip_to", "跳转", "跳至", "跳到", "next")

META_COLUMNS = {
    "序号", "行号", "提交时间", "填写时间", "开始时间", "结束时间", "用时",
    "用时(秒)", "用时（秒）", "调查员", "审核状态", "备注", "ip", "IP",
    "id", "ID",
}


class DefinitionError(ValueError):
    """The questionnaire definition or the submitted answers are unusable."""


def is_blank(value):
    return value is None or str(value).strip() == ""


def _first(mapping, keys, default=None):
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return default


def _normalize_type(value):
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in ("single", "radio", "select", "单选", "单选题", "单选题目"):
        return SINGLE
    if text in ("multi", "multiple", "checkbox", "multi_select", "multiselect",
                "多选", "多选题", "多项选择", "多选题目"):
        return MULTI
    if text in ("number", "int", "integer", "float", "numeric",
                "数字", "数值", "数值题", "数字题"):
        return NUMBER
    if text in ("text", "string", "input", "fill", "fill_in",
                "文本", "填空", "填空题", "问答", "开放题"):
        return TEXT
    raise DefinitionError("不支持的题型: %s" % value)


def normalize_question(raw, position=0):
    if not isinstance(raw, dict):
        raise DefinitionError("第 %d 个题目格式不正确" % (position + 1))
    qid = _first(raw, ("id", "qid", "question", "code", "题号", "题目编号"))
    if is_blank(qid):
        raise DefinitionError("第 %d 个题目缺少题号" % (position + 1))
    qid = str(qid).strip()
    title = _first(raw, ("title", "label", "name", "题目", "标题", "题干"), qid)
    title = str(title).strip() or qid

    options = []
    jumps = {}
    raw_options = _first(raw, ("options", "choices", "items", "选项"))
    if isinstance(raw_options, dict):
        raw_options = [{"value": key, "jump": target}
                       for key, target in raw_options.items()]
    if raw_options is not None and not isinstance(raw_options, (list, tuple)):
        raise DefinitionError("题目 %s 的选项格式不正确" % qid)
    for item in raw_options or []:
        if isinstance(item, dict):
            value = _first(item, _ANSWER_KEYS)
            target = _first(item, _TARGET_KEYS)
            if is_blank(value):
                raise DefinitionError("题目 %s 有空选项" % qid)
            value = str(value).strip()
            options.append(value)
            if not is_blank(target):
                jumps[value] = str(target).strip()
        elif is_blank(item):
            raise DefinitionError("题目 %s 有空选项" % qid)
        else:
            options.append(str(item).strip())

    raw_jumps = _first(raw, _JUMP_KEYS)
    if raw_jumps is not None and not isinstance(raw_jumps, dict):
        raise DefinitionError("题目 %s 的跳题规则格式不正确" % qid)
    for answer, target in (raw_jumps or {}).items():
        if is_blank(answer) or is_blank(target):
            continue
        answer = str(answer).strip()
        jumps[answer] = str(target).strip()
        if answer not in options:
            options.append(answer)

    declared = _normalize_type(_first(raw, ("type", "kind", "题型", "类型")))
    if declared is None:
        declared = SINGLE if options else TEXT
    if declared in (SINGLE, MULTI) and not options:
        raise DefinitionError("%s %s 缺少选项"
                              % ("多选" if declared == MULTI else "单选", qid))

    return {
        "id": qid,
        "title": title,
        "type": declared,
        "options": list(dict.fromkeys(options)),
        "jumps": jumps,
    }


# ---------------------------------------------------------------------------
# Multi-select source helpers
# ---------------------------------------------------------------------------

def is_multi(question):
    return question.get("type") == MULTI


def is_multi_source(definition):
    """True when the first question is the multi-select source question."""
    return bool(definition) and is_multi(definition[0])


def multi_options(definition):
    if not is_multi_source(definition):
        return []
    return list(definition[0].get("options") or [])


def split_multi(value):
    """Split a source cell on ``|`` into an ordered, de-duplicated list."""
    if is_blank(value):
        return []
    parts = [part.strip() for part in str(value).split(MULTI_SEPARATOR)]
    selected = []
    for part in parts:
        if part and part not in selected:
            selected.append(part)
    return selected


def join_multi(selected):
    return MULTI_SEPARATOR.join(selected)


def canonical_combo(definition, selected):
    """Order options by their position in the definition, ignoring duplicates."""
    if not selected:
        return tuple()
    chosen = set(selected)
    ordered = [option for option in multi_options(definition) if option in chosen]
    # Unknown options (dirty data) keep their given order at the end.
    ordered += [option for option in selected if option not in ordered]
    return tuple(ordered)


def combo_prefix(definition, selected):
    """Canonical storage path of the shared final question."""
    return (COMBO_MARKER, join_multi(canonical_combo(definition, selected)))


def segment_ranges(definition):
    """``{option: (start_pos, end_pos)}`` for a multi-select questionnaire.

    A segment starts at the option's jump target and ends before the next
    option's start; the last segment ends before the shared final question.
    """
    if not is_multi_source(definition):
        return {}
    first = definition[0]
    index = index_of(definition)
    starts = []
    for option in multi_options(definition):
        target = (first.get("jumps") or {}).get(option)
        if not target or target not in index:
            return {}
        starts.append(index[target])
    if not starts:
        return {}
    ordered = sorted(starts)
    if ordered != starts:
        raise DefinitionError("多选题 %s 的选项分段顺序与选项顺序不一致"
                              % first["id"])
    ranges = {}
    for position, option in enumerate(multi_options(definition)):
        start = starts[position]
        end = starts[position + 1] if position + 1 < len(starts) else \
            len(definition) - 1
        ranges[option] = (start, end)
    return ranges


def _segment_walk(definition, start, end, getter, prefix):
    """Walk one segment ``[start, end)`` using the ordinary jump rules.

    Questions reached are returned as steps.  A blank/invalid answer stops
    only this segment; the stopping question is kept with ``answered`` false.
    The final question is never entered here.
    """
    steps = []
    position = start
    visited = set()
    while start <= position < end:
        question = definition[position]
        qid = question["id"]
        if qid in visited:
            break
        visited.add(qid)
        value = getter(qid, tuple(prefix))
        value = "" if is_blank(value) else str(value).strip()
        options = question.get("options") or []
        answered = bool(value)
        step = {
            "qid": qid,
            "pos": position,
            "prefix": tuple(prefix),
            "title": question.get("title", qid),
            "type": question["type"],
            "options": list(options),
            "jumps": dict(question.get("jumps") or {}),
            "value": value,
            "answered": answered,
            "invalid": (answered and question["type"] == SINGLE
                        and value not in options),
            "jump_origin": False,
            "jump_target": None,
            "option": None,
        }
        steps.append(step)
        if not answered:
            break
        target = _jump_target(question, value)
        if target:
            step["jump_origin"] = True
            step["jump_target"] = target
            position = index_of(definition)[target]
        else:
            position += 1
        prefix = list(prefix) + [qid]
    return steps


def multi_walk(definition, getter):
    """Walk a multi-select questionnaire.

    Returns a dict with:

    * ``source``   - the source step (``value``, ``selected``, ``answered``);
    * ``segments`` - ``[(option, steps)]`` in option order for every selected
      option (missing options are reported but never walked);
    * ``cost``     - the final-question step, or ``None`` when it is not shown;
    * ``complete`` - true when every selected segment is fully answered;
    * ``steps``    - the flat step list (source, segments, cost) that the
      editor renders and the exporter reads.
    """
    first = definition[0]
    source_value = getter(first["id"], ())
    source_value = "" if is_blank(source_value) else str(source_value).strip()
    selected = split_multi(source_value)
    known = multi_options(definition)
    ranges = segment_ranges(definition)

    source_step = {
        "qid": first["id"],
        "pos": 0,
        "prefix": (),
        "title": first.get("title", first["id"]),
        "type": MULTI,
        "options": known,
        "jumps": dict(first.get("jumps") or {}),
        "value": source_value,
        "answered": bool(selected),
        "invalid": any(option not in known for option in selected),
        "jump_origin": False,
        "jump_target": None,
        "option": None,
        "selected": selected,
    }

    segments = []
    complete = True
    for option in selected:
        if option not in ranges:
            complete = False
            continue
        start, end = ranges[option]
        segment_prefix = [first["id"], option]
        steps = _segment_walk(definition, start, end, getter, segment_prefix)
        if any(not step["answered"] for step in steps):
            complete = False
        for step in steps:
            step["option"] = option
        segments.append((option, steps))

    # Every option gets a block (selected or not) so the editor can show the
    # whole layout and only activate the checked segments.
    walked = dict(segments)
    blocks = []
    for option in known:
        steps = walked.get(option, [])
        blocks.append({
            "option": option,
            "selected": option in selected,
            "steps": steps,
            "complete": bool(steps) and all(step["answered"] for step in steps),
            "start": (first.get("jumps") or {}).get(option),
        })

    steps = [source_step]
    for _, segment_steps in segments:
        steps.extend(segment_steps)

    cost = None
    if selected and complete and known:
        cost_question = definition[-1]
        prefix = combo_prefix(definition, selected)
        value = getter(cost_question["id"], prefix)
        value = "" if is_blank(value) else str(value).strip()
        cost = {
            "qid": cost_question["id"],
            "pos": len(definition) - 1,
            "prefix": prefix,
            "title": cost_question.get("title", cost_question["id"]),
            "type": cost_question["type"],
            "options": list(cost_question.get("options") or []),
            "jumps": dict(cost_question.get("jumps") or {}),
            "value": value,
            "answered": bool(value),
            "invalid": False,
            "jump_origin": False,
            "jump_target": None,
            "option": None,
        }
        steps.append(cost)

    return {
        "source": source_step,
        "segments": segments,
        "blocks": blocks,
        "complete": complete,
        "cost": cost,
        "cost_shown": cost is not None,
        "steps": steps,
        "selected": selected,
        "canonical": canonical_combo(definition, selected),
    }


# ---------------------------------------------------------------------------
# Definition building
# ---------------------------------------------------------------------------

def validate(definition):
    if not definition:
        raise DefinitionError("题目列表为空")
    index = {}
    for position, question in enumerate(definition):
        qid = question["id"]
        if qid in index:
            raise DefinitionError("题号重复: %s" % qid)
        index[qid] = position
        if question["type"] not in TYPES:
            raise DefinitionError("题 %s 的题型无效" % qid)
        if question["type"] in (SINGLE, MULTI) and not question["options"]:
            raise DefinitionError("%s %s 缺少选项"
                                  % ("多选" if question["type"] == MULTI
                                     else "单选", qid))
        if position > 0 and question["type"] == MULTI:
            raise DefinitionError(
                "多选题 %s 只能作为首题（来源题）" % qid)
    for position, question in enumerate(definition):
        for answer, target in question["jumps"].items():
            if answer not in question["options"]:
                raise DefinitionError(
                    "题 %s 的跳转答案 %s 不在选项中" % (question["id"], answer))
            if target not in index:
                raise DefinitionError(
                    "题 %s 的跳转目标 %s 不存在" % (question["id"], target))
            if index[target] <= position:
                raise DefinitionError(
                    "题 %s 的跳转目标 %s 不是后面的题目"
                    % (question["id"], target))
    validate_multi(definition)
    return definition


def _multi_targets(definition):
    """Segment start positions in option order (validated by caller)."""
    first = definition[0]
    index = index_of(definition)
    targets = []
    for option in multi_options(definition):
        target = (first.get("jumps") or {}).get(option)
        if not target:
            raise DefinitionError(
                "多选题 %s 的选项 %s 需要指定分段起始题号" % (first["id"], option))
        if target not in index:
            raise DefinitionError(
                "多选题 %s 的选项 %s 跳转目标 %s 不存在"
                % (first["id"], option, target))
        if index[target] <= 0:
            raise DefinitionError(
                "多选题 %s 的选项 %s 必须跳到后面的题目" % (first["id"], option))
        targets.append(index[target])
    return targets


def _bounds_for(position, targets, total):
    """``(start, end_exclusive)`` of the segment holding ``position``."""
    start = None
    for boundary in targets:
        if position >= boundary:
            start = boundary
        else:
            return start, boundary
    return start, total - 1


def validate_multi(definition):
    """Check the multi-select source layout when the first question is multi.

    Options must be ordered by their segment start, the segments must be
    contiguous and disjoint, the final shared question must stay outside every
    segment, and no jump may cross a segment boundary.
    """
    if not is_multi_source(definition):
        return
    first = definition[0]
    index = index_of(definition)
    targets = _multi_targets(definition)
    if targets != sorted(targets):
        raise DefinitionError(
            "多选题 %s 的选项分段顺序必须与选项顺序一致" % first["id"])
    if len(set(targets)) != len(targets):
        raise DefinitionError("多选题 %s 的两个选项不能共用同一分段" % first["id"])
    if targets[0] != 1:
        raise DefinitionError(
            "多选题 %s 的第一个分段必须从第 2 题开始，不能跳题（否则第 2 题"
            "不属于任何来源段）" % first["id"])
    if targets[-1] >= len(definition) - 1:
        raise DefinitionError(
            "多选题 %s 的分段不能包含最后的共用题目" % first["id"])
    for position in range(1, len(definition) - 1):
        start, end = _bounds_for(position, targets, len(definition))
        if start is None:
            continue  # before the first segment: not reachable from a source
        question = definition[position]
        for answer, where in (question.get("jumps") or {}).items():
            destination = index.get(str(where).strip())
            if destination is None:
                continue
            # Jumping to the shared final question ends the segment early.
            if destination == len(definition) - 1:
                continue
            if not (position < destination < end):
                raise DefinitionError(
                    "题 %s 的跳转目标 %s 不能跨出本选项分段"
                    % (question["id"], where))


def _extract_full_questions(data):
    if isinstance(data, list):
        if data and all(isinstance(item, dict) and
                        any(key in item for key in
                            ("id", "qid", "question", "题号")) and
                        not any(key in item for key in
                                ("answer", "option", "选项", "答案"))
                        for item in data):
            return data
        return None
    if isinstance(data, dict):
        questions = _first(data, ("questions", "题目", "题"))
        if isinstance(questions, list):
            return questions
        if isinstance(questions, dict):
            return [dict(value, id=key) for key, value in questions.items()]
    return None


def _rule_list(data):
    """``[{"question": "A1", "answer": "租赁", "target": "A4"}, ...]``."""
    if not (isinstance(data, list) and data):
        return None
    table = {}
    order = []
    for item in data:
        if not isinstance(item, dict):
            return None
        qid = _first(item, ("question", "id", "qid", "题号"))
        answer = _first(item, ("answer", "option", "选项", "答案"))
        target = _first(item, _TARGET_KEYS)
        if is_blank(qid) or is_blank(answer) or is_blank(target):
            return None
        qid = str(qid).strip()
        target = str(target).strip()
        table.setdefault(qid, {})[str(answer).strip()] = target
        for q in (qid, target):
            if q not in order:
                order.append(q)
    return {"jumps": table, "order": order}


def _jump_table(data):
    """Extract ``{qid: {answer: target}}`` from any supported JSON shape."""
    if not isinstance(data, dict):
        return None
    jumps = _first(data, _JUMP_KEYS)
    if jumps is not None:
        return jumps
    if data and all(isinstance(value, dict) for value in data.values()):
        return data
    return None


def json_columns(data):
    """Question columns implied by the JSON, or ``None``.

    ``None`` means the JSON only carries jump rules and the CSV columns define
    the question order (a bare jump table).
    """
    full = _extract_full_questions(data)
    if full is not None:
        return [{"id": str(_first(item, ("id", "qid", "question", "题号"),
                                "")).strip(),
                 "title": str(_first(
                     item, ("title", "label", "name", "题目", "标题", "题干"),
                     "")).strip()}
                for item in full]
    if isinstance(data, dict):
        order = _first(data, ("order", "题序", "question_order")) or []
        if order:
            if isinstance(order, (str, int)):
                order = [order]
            titles = _first(data, ("titles", "title_map", "题目名称"), {}) or {}
            return [{"id": str(qid).strip(),
                     "title": str(titles.get(str(qid), "")).strip()}
                    for qid in order if not is_blank(qid)]
    return None


def _unique_ids(order):
    ids = []
    for qid in order:
        qid = str(qid).strip()
        if qid and qid not in ids:
            ids.append(qid)
    return ids


def build_definition(data, columns=None, observed=None):
    """Build a questionnaire from a JSON definition or jump table.

    ``columns`` is the ordered CSV question columns::

        [{"id": "A1", "title": "设备来源"}, ...]

    ``observed`` maps question id to values seen in the CSV; it completes the
    option list of single questions when the JSON only names jumping answers.

    Returns ``(definition, warnings)``.
    """
    columns = columns or []
    observed = observed or {}
    warnings = []

    if data is None:
        raise DefinitionError("缺少 JSON 跳题表")

    if isinstance(data, list) and _extract_full_questions(data) is None:
        rules = _rule_list(data)
        if rules is not None:
            data = rules

    full = _extract_full_questions(data)
    if full is not None:
        definition = [normalize_question(item, pos)
                      for pos, item in enumerate(full)]
        validate(definition)
        known = {question["id"] for question in definition}
        for column in columns:
            if column["id"] not in known:
                warnings.append(
                    "CSV 列「%s」不在题目定义中，已忽略" % column["id"])
        unknown = sorted(known - {column["id"] for column in columns})
        if columns and unknown:
            warnings.append("题目 %s 没有对应的 CSV 列" % "、".join(unknown))
        return definition, warnings

    jump_table = _jump_table(data)
    if jump_table is None:
        raise DefinitionError("JSON 中找不到题目（questions）或跳题表（jumps）")
    if not isinstance(jump_table, dict):
        raise DefinitionError("jumps 必须是 {题号: {答案: 目标题号}} 形式")
    config = data if isinstance(data, dict) else {}

    titles = _first(config, ("titles", "title_map", "题目名称"), {}) or {}
    types = _first(config, ("types", "type_map", "类型"), {}) or {}
    options_map = _first(config, ("options", "选项"), {}) or {}
    singles = _first(config, ("singles", "single", "单选"), []) or []
    if isinstance(singles, (str, int)):
        singles = [singles]
    singles = {str(item).strip() for item in singles}
    order = _first(config, ("order", "题序", "question_order"), []) or []
    if isinstance(order, (str, int)):
        order = [order]
    order = [str(item).strip() for item in order if not is_blank(item)]

    column_ids = [column["id"] for column in columns]
    if order:
        ids = _unique_ids(order)
        ignored = [qid for qid in column_ids if qid not in ids]
        for qid in ignored:
            warnings.append("CSV 列 %s 不在 order 中，已忽略" % qid)
        for qid in ids:
            if qid not in column_ids:
                warnings.append("order 中的题 %s 没有对应的 CSV 列" % qid)
    else:
        ids = list(column_ids)
    for qid in jump_table:
        if str(qid) not in ids and str(qid) in column_ids:
            ids.append(str(qid))
    for source in jump_table:
        targets = jump_table[source]
        if not isinstance(targets, dict):
            raise DefinitionError(
                "题 %s 的跳题规则必须是 {答案: 目标题号}" % source)
        for target in targets.values():
            if is_blank(target):
                continue
            target = str(target).strip()
            if target not in ids:
                raise DefinitionError(
                    "题 %s 的跳转目标 %s 既不在 order 也不在 CSV 列中"
                    % (source, target))

    column_titles = {column["id"]: column.get("title") for column in columns}
    definition = []
    for raw_qid in ids:
        qid = str(raw_qid).strip()
        raw_jumps = jump_table.get(qid) or {}
        if not isinstance(raw_jumps, dict):
            raise DefinitionError(
                "题 %s 的跳题规则必须是 {答案: 目标题号}" % qid)
        jumps = {}
        for answer, target in raw_jumps.items():
            if is_blank(answer) or is_blank(target):
                continue
            jumps[str(answer).strip()] = str(target).strip()

        options = [str(item).strip() for item in (options_map.get(qid) or [])
                   if not is_blank(item)]
        for answer in jumps:
            if answer not in options:
                options.append(answer)
        is_choice = (qid in singles or qid in options_map or
                     bool(jump_table.get(qid)))
        if is_choice and not options:
            # The JSON names no options for this choice question: derive the
            # list from the values actually observed in the CSV.
            for value in observed.get(qid, []):
                value = str(value).strip()
                if value and value not in options:
                    options.append(value)

        declared = _normalize_type(types.get(qid))
        if declared is None:
            declared = SINGLE if is_choice else TEXT
        if declared in (SINGLE, MULTI) and not options:
            raise DefinitionError(
                "%s %s 缺少选项，请在 JSON 的 options 中给出"
                % ("多选" if declared == MULTI else "单选", qid))

        title = titles.get(qid) or column_titles.get(qid) or qid
        definition.append({
            "id": qid,
            "title": str(title).strip() or qid,
            "type": declared,
            "options": list(dict.fromkeys(options)),
            "jumps": jumps,
        })
        if column_titles and qid not in column_titles:
            warnings.append("题目 %s 没有对应的 CSV 列，不会有导入答案" % qid)

    validate(definition)
    return definition, warnings


def build_definition_from_columns(columns):
    """Fallback questionnaire: one text question per CSV column."""
    definition = [normalize_question(
        {"id": column["id"], "title": column.get("title") or column["id"],
         "type": TEXT}, pos) for pos, column in enumerate(columns)]
    validate(definition)
    return definition


# ---------------------------------------------------------------------------
# Walking
# ---------------------------------------------------------------------------

def index_of(definition):
    return {question["id"]: position
            for position, question in enumerate(definition)}


def _jump_target(question, value):
    if question.get("type") not in (SINGLE, MULTI) or is_blank(value):
        return None
    return (question.get("jumps") or {}).get(str(value).strip())


def walk(definition, getter, start=0):
    """Walk a single-route questionnaire using ``getter(question_id, prefix)``.

    A blank/missing answer stops the walk; the stopping question is included
    in the returned steps with ``answered`` false.  Any other single-choice
    value continues the walk: with the option's jump target when the jump
    table specifies one, otherwise with the next question in order.
    ``invalid`` flags single answers outside the option list (dirty data, kept
    for review).

    A multi-select questionnaire is walked through :func:`multi_walk`; its
    flat step list is returned so existing callers keep working.
    """
    if is_multi_source(definition):
        return multi_walk(definition, getter)["steps"]
    index = index_of(definition)
    steps = []
    prefix = []
    position = start
    while 0 <= position < len(definition):
        question = definition[position]
        qid = question["id"]
        if qid in prefix:
            break
        value = getter(qid, tuple(prefix))
        value = "" if is_blank(value) else str(value).strip()
        options = question.get("options") or []
        answered = bool(value)
        step = {
            "qid": qid,
            "pos": position,
            "prefix": tuple(prefix),
            "title": question.get("title", qid),
            "type": question["type"],
            "options": list(options),
            "jumps": dict(question.get("jumps") or {}),
            "value": value,
            "answered": answered,
            "invalid": (answered and question["type"] == SINGLE
                        and value not in options),
            "jump_origin": False,
            "jump_target": None,
            "option": None,
        }
        steps.append(step)
        if not answered:
            break
        target = _jump_target(question, value)
        if target:
            step["jump_origin"] = True
            step["jump_target"] = target
            position = index[target]
        else:
            position += 1
        prefix.append(qid)
    return steps


def walk_plain(definition, answers):
    return walk(definition, lambda qid, prefix: (answers or {}).get(qid))


def walk_stored(definition, stored):
    """Walk using answers keyed by ``(prefix, question_id)``."""
    return walk(definition,
                lambda qid, prefix: (stored or {}).get((prefix, qid)))


def multi_walk_stored(definition, stored):
    return multi_walk(definition,
                      lambda qid, prefix: (stored or {}).get((prefix, qid)))


def route(steps):
    return [step["qid"] for step in steps]


def first_missing(steps):
    """The first unanswered question in question order.

    Multi-select steps report both selected segments and the shared cost in
    ``pos`` order, so ordering by position gives the earliest gap across all
    segments even though the flat list is grouped by segment.
    """
    missing = [step for step in steps if not step["answered"]]
    if not missing:
        return None
    return min(missing, key=lambda step: (step["pos"], step["qid"]))


def import_row(definition, answers):
    """Store answers for one imported CSV row.

    Only questions actually reached by the walk are kept.  The walk ends at
    the first blank answer, so values after it (and on questions skipped by
    a jump) are not imported at all.
    """
    if is_multi_source(definition):
        return _import_multi_row(definition, answers)
    steps = walk_plain(definition, answers)
    stored = {}
    for step in steps:
        if not step["answered"]:
            break
        stored[(step["prefix"], step["qid"])] = step["value"]
    return steps, stored


def _import_multi_row(definition, answers):
    """Import one row of a multi-select questionnaire.

    Unknown source options are rejected for the whole batch by the importer;
    here every known option opens its own segment and values are kept only up
    to the first blank of that segment.  A blank source stays unanswered.
    """
    result = multi_walk(definition, lambda qid, prefix: answers.get(qid))
    stored = {}
    source = result["source"]
    if not source["answered"]:
        return result["steps"], stored
    selected = [option for option in source["selected"]
                if option in multi_options(definition)]
    stored[((), definition[0]["id"])] = join_multi(selected)
    for option, steps in result["segments"]:
        for step in steps:
            if not step["answered"]:
                break
            stored[(step["prefix"], step["qid"])] = step["value"]
    if result["cost"] is not None and result["cost"]["answered"]:
        cost = result["cost"]
        stored[(cost["prefix"], cost["qid"])] = cost["value"]
    return result["steps"], stored


# ---------------------------------------------------------------------------
# Editing
# ---------------------------------------------------------------------------

def plan_changes(definition, stored, submitted):
    """Storage changes for one submitted edit form.

    ``submitted`` is an ordered list of ``(question_id, prefix, value)``
    triples, where ``prefix`` is the question sequence the form was rendered
    with.  A value is accepted only while the re-walk reaches that question
    with exactly that prefix, so:

    * changing an earlier single answer routes the form onto the other
      branch, and fields of the branch just left are ignored (their answers
      stay saved under their own path and return when it is walked again);
    * a question shared by two paths (e.g. the common cost question) keeps
      one answer per path, and submitting the old path's value never
      overwrites the other path's saved value.

    The walk is recomputed after every accepted value, using the edited
    answers.  A blank value deletes the answer for that exact path only.

    Returns ``(changes, ignored)`` where ``changes`` maps
    ``(prefix_tuple, qid)`` to a value, or to ``None`` for a deletion, and
    ``ignored`` lists the question ids submitted but not reached.
    """
    if is_multi_source(definition):
        return _plan_multi_changes(definition, stored, submitted)
    staged = dict(stored)
    pending = {}
    for qid, prefix, value in submitted:
        prefix = tuple(prefix)
        pending[(prefix, str(qid))] = "" if value is None else str(value)
    accepted = set()
    changes = {}

    prefix = []
    position = 0
    visited = set()
    index = index_of(definition)
    while 0 <= position < len(definition):
        question = definition[position]
        qid = question["id"]
        if qid in visited:
            break
        visited.add(qid)
        key = (tuple(prefix), qid)
        if key in pending:
            value = pending[key].strip()
            old = staged.get(key)
            if value == "":
                if old is not None:
                    del staged[key]
                    changes[key] = None
            else:
                if question["type"] == SINGLE and \
                        value not in (question.get("options") or []) and \
                        value != old:
                    raise DefinitionError(
                        "题 %s 的答案「%s」不在选项中" % (qid, value))
                if old != value:
                    staged[key] = value
                    changes[key] = value
            accepted.add(key)
        value = staged.get(key)
        value = "" if is_blank(value) else str(value).strip()
        if not value:
            break
        target = _jump_target(question, value)
        position = index[target] if target else position + 1
        prefix.append(qid)

    ignored = [key[1] for key in pending if key not in accepted]
    return changes, ignored


def _plan_multi_changes(definition, stored, submitted):
    """Apply an edit form for a multi-select questionnaire.

    The source answer is applied first, then every selected segment is walked
    with the ordinary jump rules so edits that stay on a segment's path are
    accepted in the same submission as a source selection change.  The shared
    cost question is accepted only for the canonical path of the *new*
    combination: a cost field submitted for a combination the household just
    left is ignored, and switching back restores the value saved under that
    combination.
    """
    staged = dict(stored)
    pending = {}
    for qid, prefix, value in submitted:
        pending[(tuple(prefix), str(qid))] = \
            "" if value is None else str(value)
    accepted = set()
    changes = {}
    first = definition[0]
    cost_qid = definition[-1]["id"]
    ranges = segment_ranges(definition)

    def apply(key, question):
        if key not in pending:
            return
        value = pending[key].strip()
        old = staged.get(key)
        if value == "":
            if old is not None:
                del staged[key]
                changes[key] = None
        else:
            if question["type"] == SINGLE and \
                    value not in (question.get("options") or []) and \
                    value != old:
                raise DefinitionError(
                    "题 %s 的答案「%s」不在选项中" % (question["id"], value))
            if question["type"] == MULTI:
                for option in split_multi(value):
                    if option not in (question.get("options") or []):
                        raise DefinitionError(
                            "题 %s 的答案「%s」不在选项中"
                            % (question["id"], option))
            if old != value:
                staged[key] = value
                changes[key] = value
        accepted.add(key)

    # 1. Apply the source selection.
    source_key = ((), first["id"])
    apply(source_key, first)
    source_value = staged.get(source_key)
    source_value = "" if is_blank(source_value) else str(source_value).strip()
    selected = [option for option in split_multi(source_value)
                if option in multi_options(definition)]

    # 2. Walk each selected segment, accepting values that stay on its path.
    index = index_of(definition)
    for option in selected:
        if option not in ranges:
            continue
        start, end = ranges[option]
        prefix = [first["id"], option]
        position = start
        visited = set()
        while start <= position < end:
            question = definition[position]
            qid = question["id"]
            if qid in visited:
                break
            visited.add(qid)
            key = (tuple(prefix), qid)
            apply(key, question)
            value = staged.get(key)
            value = "" if is_blank(value) else str(value).strip()
            if not value:
                break
            target = _jump_target(question, value)
            position = index[target] if target else position + 1
            prefix.append(qid)

    # 3. The shared cost question belongs to the new combination only.
    if selected and len(definition) > 1:
        complete = True
        for option in selected:
            start, end = ranges[option]
            cost_prefix = (first["id"], option)
            position = start
            visited = set()
            while start <= position < end:
                question = definition[position]
                qid = question["id"]
                if qid in visited:
                    break
                visited.add(qid)
                value = staged.get((cost_prefix, qid))
                value = "" if is_blank(value) else str(value).strip()
                if not value:
                    complete = False
                    break
                target = _jump_target(question, value)
                position = index[target] if target else position + 1
                cost_prefix = cost_prefix + (qid,)
        if complete:
            cost_prefix = (COMBO_MARKER,
                           join_multi(canonical_combo(definition, selected)))
            apply((cost_prefix, cost_qid), definition[-1])

    ignored = [key[1] for key in pending if key not in accepted]
    return changes, ignored


def other_path_answers(definition, stored, active_steps):
    """Saved answers that are not on the active path (for transparency)."""
    active = {(step["prefix"], step["qid"]) for step in active_steps}
    by_qid = {question["id"]: question for question in definition}
    out = []
    for (prefix, qid), value in stored.items():
        if (prefix, qid) in active or qid not in by_qid:
            continue
        out.append({
            "qid": qid,
            "title": by_qid[qid].get("title", qid),
            "prefix": prefix,
            "value": value,
        })
    out.sort(key=lambda item: (item["qid"], item["prefix"]))
    return out
