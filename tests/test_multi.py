"""Multi-select source segments: import, walking, editing, and the web flow."""

import io
import json
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "app"))

import engine  # noqa: E402
import importer  # noqa: E402


def definition():
    """First question multi-select; 自购 Q2..Q4, 租赁 Q5..Q6, shared cost Q7."""
    return [
        {"id": "Q1", "title": "设备来源", "type": "multi",
         "options": ["自购", "租赁"],
         "jumps": {"自购": "Q2", "租赁": "Q5"}},
        {"id": "Q2", "title": "自购设备类型", "type": "single",
         "options": ["喷药机", "采摘平台"], "jumps": {"采摘平台": "Q4"}},
        {"id": "Q3", "title": "自购台数", "type": "number",
         "options": [], "jumps": {}},
        {"id": "Q4", "title": "是否享受补贴", "type": "single",
         "options": ["有", "无"], "jumps": {}},
        {"id": "Q5", "title": "租赁方式", "type": "single",
         "options": ["按年", "按季"], "jumps": {}},
        {"id": "Q6", "title": "租赁台数", "type": "number",
         "options": [], "jumps": {}},
        {"id": "Q7", "title": "年费用", "type": "number",
         "options": [], "jumps": {}},
    ]


SELF = ("Q1", "自购")
RENT = ("Q1", "租赁")
BOTH_COST = ("$combo", "自购|租赁")
SELF_COST = ("$combo", "自购")


# ---------------------------------------------------------------------------
# Definition / validation
# ---------------------------------------------------------------------------

def test_segment_ranges_are_contiguous_and_exclude_the_cost():
    ranges = engine.segment_ranges(definition())
    assert ranges == {"自购": (1, 4), "租赁": (4, 6)}
    # The last question (index 6) is not part of any segment.
    assert all(end <= 6 for _, end in ranges.values())


def test_multi_requires_a_segment_start_per_option():
    defn = definition()
    defn[0]["jumps"] = {"自购": "Q2"}
    with pytest.raises(engine.DefinitionError):
        engine.validate(defn)


def test_multi_rejects_overlapping_segments():
    defn = definition()
    defn[0]["jumps"] = {"自购": "Q2", "租赁": "Q2"}
    with pytest.raises(engine.DefinitionError):
        engine.validate(defn)


def test_multi_rejects_segment_covering_the_shared_cost():
    defn = definition()
    defn[0]["jumps"] = {"自购": "Q2", "租赁": "Q7"}
    with pytest.raises(engine.DefinitionError):
        engine.validate(defn)


def test_multi_rejects_jump_across_segment_boundary():
    defn = definition()
    defn[3]["jumps"] = {"有": "Q5"}  # Q4 (self-buy) cannot jump into rental
    with pytest.raises(engine.DefinitionError):
        engine.validate(defn)


def test_multi_rejects_gap_before_the_first_segment():
    defn = definition()
    defn[0]["jumps"] = {"自购": "Q3", "租赁": "Q5"}  # Q2 belongs to no option
    with pytest.raises(engine.DefinitionError):
        engine.validate(defn)


def test_multi_allows_jump_to_shared_cost():
    defn = definition()
    defn[1]["jumps"] = {"采摘平台": "Q7"}  # leaves the segment for the cost
    engine.validate(defn)


def test_multi_three_options_keep_independent_segments():
    defn = [
        {"id": "Q1", "title": "来源", "type": "multi",
         "options": ["a", "b", "c"],
         "jumps": {"a": "Q2", "b": "Q3", "c": "Q4"}},
        {"id": "Q2", "title": "a", "type": "text", "options": [], "jumps": {}},
        {"id": "Q3", "title": "b", "type": "text", "options": [], "jumps": {}},
        {"id": "Q4", "title": "c", "type": "text", "options": [], "jumps": {}},
        {"id": "Q5", "title": "c2", "type": "text", "options": [], "jumps": {}},
        {"id": "Q6", "title": "年费用", "type": "number",
         "options": [], "jumps": {}},
    ]
    engine.validate(defn)
    assert engine.segment_ranges(defn) == {"a": (1, 2), "b": (2, 3), "c": (3, 5)}
    stored = {
        ((), "Q1"): "c|a|b",
        (("Q1", "a"), "Q2"): "1", (("Q1", "b"), "Q3"): "2",
        (("Q1", "c"), "Q4"): "3", (("Q1", "c", "Q4"), "Q5"): "4",
        (("$combo", "a|b|c"), "Q6"): "99",
    }
    result = engine.multi_walk_stored(defn, stored)
    assert result["complete"] is True
    assert result["cost"]["value"] == "99"
    # Mark the middle segment incomplete: the cost hides again.
    del stored[(("Q1", "b"), "Q3")]
    result = engine.multi_walk_stored(defn, stored)
    assert result["cost_shown"] is False
    assert engine.first_missing(result["steps"])["qid"] == "Q3"


def test_multi_builds_from_full_json_questions():
    data = [{"id": "A1", "title": "来源", "type": "multi",
             "options": ["a", "b"], "jumps": {"a": "A2", "b": "A3"}},
            {"id": "A2", "title": "a 段", "type": "text"},
            {"id": "A3", "title": "b 段", "type": "text"},
            {"id": "A4", "title": "年费用", "type": "number"}]
    defn, _ = engine.build_definition(data, [], {})
    assert defn[0]["type"] == engine.MULTI
    assert engine.segment_ranges(defn) == {"a": (1, 2), "b": (2, 3)}


def test_multi_builds_from_flat_jump_table():
    data = {"order": ["Q1", "Q2", "Q3", "Q4"],
            "types": {"Q1": "multi"},
            "options": {"Q1": ["自购", "租赁"]},
            "jumps": {"Q1": {"自购": "Q2", "租赁": "Q3"}}}
    defn, _ = engine.build_definition(data, [], {})
    assert defn[0]["type"] == engine.MULTI


def test_multi_must_be_the_first_question():
    defn = definition()
    defn[1]["type"] = "multi"
    defn[1]["options"] = ["x"]
    with pytest.raises(engine.DefinitionError):
        engine.validate(defn)


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

def test_import_both_sources_keeps_two_segments_and_combined_cost():
    _, stored = engine.import_row(definition(), {
        "Q1": "自购|租赁", "Q2": "喷药机", "Q3": "2", "Q4": "无",
        "Q5": "按年", "Q6": "3", "Q7": "12000"})
    assert stored[((), "Q1")] == "自购|租赁"
    assert stored[(SELF, "Q2")] == "喷药机"
    assert stored[(("Q1", "自购", "Q2"), "Q3")] == "2"
    assert stored[(RENT, "Q5")] == "按年"
    assert stored[(("Q1", "租赁", "Q5"), "Q6")] == "3"
    assert stored[(BOTH_COST, "Q7")] == "12000"


def test_import_blank_in_one_segment_stops_only_that_segment():
    _, stored = engine.import_row(definition(), {
        "Q1": "自购|租赁", "Q2": "喷药机", "Q3": "", "Q4": "无",
        "Q5": "按年", "Q6": "3", "Q7": "12000"})
    # Self-buy stops at the blank Q3 but rental keeps going.
    assert (("Q1", "自购", "Q2"), "Q3") not in stored
    assert stored[(RENT, "Q5")] == "按年"
    assert stored[(("Q1", "租赁", "Q5"), "Q6")] == "3"
    # The cost is hidden until every selected segment is complete.
    assert BOTH_COST not in stored


def test_import_blank_source_records_missing():
    steps, stored = engine.import_row(definition(), {
        "Q1": "", "Q2": "喷药机", "Q7": "12000"})
    assert stored == {}
    assert steps[0]["answered"] is False
    assert engine.first_missing(steps)["qid"] == "Q1"


def test_import_unselected_segment_values_are_ignored():
    _, stored = engine.import_row(definition(), {
        "Q1": "租赁", "Q2": "喷药机", "Q3": "2", "Q4": "无",
        "Q5": "按年", "Q6": "3", "Q7": "8000"})
    assert (SELF, "Q2") not in stored
    assert stored[(RENT_COST := ("$combo", "租赁"), "Q7")] == "8000"
    assert RENT_COST == ("$combo", "租赁")
    assert SELF_COST not in stored


def test_import_rejects_unknown_source_option_for_whole_batch():
    jumps = {"order": ["Q1", "Q2", "Q3", "Q4"],
             "types": {"Q1": "multi"},
             "options": {"Q1": ["自购", "租赁"]},
             "jumps": {"Q1": {"自购": "Q2", "租赁": "Q3"}}}
    csv_text = "户号,Q1 来源,Q2 自购,Q3 租赁\nH1,自购,喷药机,\nH2,丢弃,,\n"
    with pytest.raises(importer.ImportError_):
        importer.parse(csv_text.encode(), json.dumps(jumps).encode())


def test_import_accepts_pipe_separated_source_in_any_order():
    _, stored = engine.import_row(definition(), {
        "Q1": "租赁|自购", "Q2": "喷药机", "Q3": "2", "Q4": "无",
        "Q5": "按年", "Q6": "3", "Q7": "12000"})
    # Combination is canonicalised, so the stored cost key is order-free.
    assert stored[(BOTH_COST, "Q7")] == "12000"


# ---------------------------------------------------------------------------
# Walking
# ---------------------------------------------------------------------------

def test_cost_hidden_until_all_selected_segments_answered():
    stored = {
        ((), "Q1"): "自购|租赁",
        (SELF, "Q2"): "喷药机",
        (("Q1", "自购", "Q2"), "Q3"): "2",
        # Q4 missing -> self segment incomplete
        (RENT, "Q5"): "按年",
        (("Q1", "租赁", "Q5"), "Q6"): "3",
        (BOTH_COST, "Q7"): "12000",  # stored but must not be shown
    }
    result = engine.multi_walk_stored(definition(), stored)
    assert result["complete"] is False
    assert result["cost_shown"] is False
    assert result["cost"] is None
    assert engine.first_missing(result["steps"])["qid"] == "Q4"


def test_cost_shown_when_all_segments_complete():
    stored = {
        ((), "Q1"): "自购|租赁",
        (SELF, "Q2"): "喷药机",
        (("Q1", "自购", "Q2"), "Q3"): "2",
        (("Q1", "自购", "Q2", "Q3"), "Q4"): "无",
        (RENT, "Q5"): "按年",
        (("Q1", "租赁", "Q5"), "Q6"): "3",
        (BOTH_COST, "Q7"): "12000",
    }
    result = engine.multi_walk_stored(definition(), stored)
    assert result["complete"] is True
    assert result["cost_shown"] is True
    assert result["cost"]["value"] == "12000"


def test_in_segment_jump_is_followed():
    stored = {
        ((), "Q1"): "自购",
        (SELF, "Q2"): "采摘平台",  # jumps to Q4
    }
    result = engine.multi_walk_stored(definition(), stored)
    assert [step["qid"] for step in result["segments"][0][1]] == ["Q2", "Q4"]


def test_first_missing_is_by_question_order_across_segments():
    stored = {
        ((), "Q1"): "租赁|自购",
        (SELF, "Q2"): "喷药机",
        (("Q1", "自购", "Q2"), "Q3"): "",  # missing at Q3
        (RENT, "Q5"): "按年",
        (("Q1", "租赁", "Q5"), "Q6"): "",  # missing at Q6, later
    }
    result = engine.multi_walk_stored(definition(), stored)
    assert engine.first_missing(result["steps"])["qid"] == "Q3"


# ---------------------------------------------------------------------------
# Editing
# ---------------------------------------------------------------------------

def test_plan_changes_saves_checkbox_and_reachable_edits_together():
    stored = {
        ((), "Q1"): "自购",
        (SELF, "Q2"): "喷药机", (("Q1", "自购", "Q2"), "Q3"): "2",
        (("Q1", "自购", "Q2", "Q3"), "Q4"): "无",
        (SELF_COST, "Q7"): "12000",
    }
    changes, ignored = engine.plan_changes(definition(), stored, [
        ("Q1", (), "自购|租赁"),
        ("Q2", SELF, "喷药机"),
        ("Q3", ("Q1", "自购", "Q2"), "5"),          # edited on old segment
        ("Q4", ("Q1", "自购", "Q2", "Q3"), "有"),   # still reachable
        ("Q5", RENT, "按年"),
        ("Q6", ("Q1", "租赁", "Q5"), "3"),
        ("Q7", BOTH_COST, "13000"),
    ])
    assert changes[((), "Q1")] == "自购|租赁"
    assert changes[(("Q1", "自购", "Q2"), "Q3")] == "5"
    assert changes[(("Q1", "自购", "Q2", "Q3"), "Q4")] == "有"
    assert changes[(("Q1", "租赁", "Q5"), "Q6")] == "3"
    assert changes[(BOTH_COST, "Q7")] == "13000"
    assert ignored == []


def test_plan_changes_skips_old_combination_cost():
    stored = {(BOTH_COST, "Q7"): "9000"}
    changes, ignored = engine.plan_changes(definition(), stored, [
        ("Q1", (), "自购"),
        ("Q2", SELF, "喷药机"),
        ("Q3", ("Q1", "自购", "Q2"), "2"),
        ("Q4", ("Q1", "自购", "Q2", "Q3"), "无"),
        ("Q7", BOTH_COST, "12345"),  # submitted for the old combination
    ])
    assert (BOTH_COST, "Q7") not in changes
    assert ignored == ["Q7"]
    assert stored[(BOTH_COST, "Q7")] == "9000"


def test_plan_changes_switching_back_restores_combination_cost():
    stored = {
        ((), "Q1"): "自购", (SELF, "Q2"): "喷药机",
        (("Q1", "自购", "Q2"), "Q3"): "2",
        (("Q1", "自购", "Q2", "Q3"), "Q4"): "无",
        (SELF_COST, "Q7"): "12000",
        (RENT, "Q5"): "按年", (("Q1", "租赁", "Q5"), "Q6"): "3",
        (BOTH_COST, "Q7"): "9000",
    }
    # Move to rental only; the self|rent cost field is stale and ignored.
    changes, ignored = engine.plan_changes(definition(), stored, [
        ("Q1", (), "租赁"), ("Q7", BOTH_COST, "11111")])
    merged = dict(stored)
    merged.update(changes)
    assert (BOTH_COST, "Q7") not in changes
    assert ignored == ["Q7"]
    assert merged[(BOTH_COST, "Q7")] == "9000"
    # Return to both: the combination's cost comes back.
    back = dict(merged)
    back[((), "Q1")] = "自购|租赁"
    result = engine.multi_walk_stored(definition(), back)
    assert result["cost"]["value"] == "9000"


def complete_both():
    return {
        ((), "Q1"): "自购|租赁",
        (SELF, "Q2"): "喷药机", (("Q1", "自购", "Q2"), "Q3"): "2",
        (("Q1", "自购", "Q2", "Q3"), "Q4"): "无",
        (RENT, "Q5"): "按年", (("Q1", "租赁", "Q5"), "Q6"): "3",
        (BOTH_COST, "Q7"): "9000",
    }


def test_plan_changes_option_order_is_the_same_combination():
    stored = complete_both()
    changes, _ = engine.plan_changes(definition(), stored, [
        ("Q1", (), "租赁|自购")])
    assert changes[((), "Q1")] == "租赁|自购"
    merged = dict(stored)
    merged.update(changes)
    result = engine.multi_walk_stored(definition(), merged)
    assert result["canonical"] == ("自购", "租赁")
    assert result["cost"]["value"] == "9000"


def test_plan_changes_clearing_source_hides_cost():
    stored = complete_both()
    changes, ignored = engine.plan_changes(definition(), stored, [
        ("Q1", (), "")])
    assert changes[((), "Q1")] is None
    assert ignored == []
    merged = dict(stored)
    del merged[((), "Q1")]
    result = engine.multi_walk_stored(definition(), merged)
    assert result["cost_shown"] is False


# ---------------------------------------------------------------------------
# Web flow
# ---------------------------------------------------------------------------

CSV = """户号,Q1 设备来源,Q2 自购设备类型,Q3 自购台数,Q4 是否享受购置补贴,Q5 租赁方式,Q6 租赁台数,Q7 年费用合计（元）
H1,自购,喷药机,2,无,,,12000
H2,自购|租赁,喷药机,2,无,按年整租,3,9000
H3,租赁,,,有,按季短租,2,
H4,,,,,,,5000
"""

JUMPS = {
    "order": ["Q1", "Q2", "Q3", "Q4", "Q5", "Q6", "Q7"],
    "titles": {"Q1": "设备来源", "Q2": "自购设备类型", "Q3": "自购台数",
               "Q4": "是否享受购置补贴", "Q5": "租赁方式",
               "Q6": "租赁台数", "Q7": "年费用合计（元）"},
    "types": {"Q1": "multi", "Q2": "single", "Q3": "number",
              "Q4": "single", "Q5": "single", "Q6": "number",
              "Q7": "number"},
    "options": {"Q1": ["自购", "租赁"], "Q2": ["喷药机", "采摘平台"],
                "Q4": ["有", "无"], "Q5": ["按年整租", "按季短租"]},
    "jumps": {"Q1": {"自购": "Q2", "租赁": "Q5"},
              "Q2": {"采摘平台": "Q7"},
              "Q4": {"有": "Q7", "无": "Q7"}},
}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SURVEY_DB", str(tmp_path / "survey.sqlite3"))
    monkeypatch.setenv("SURVEY_SECRET", "test")
    for module in ("storage", "engine", "importer", "main"):
        sys.modules.pop(module, None)
    import main
    main.app.config.update(TESTING=True)
    with main.app.test_client() as test_client:
        test_client.post("/upload", data={
            "csv_file": (io.BytesIO(CSV.encode()), "answers.csv"),
            "json_file": (io.BytesIO(json.dumps(JUMPS).encode()), "jumps.json"),
            "batch_name": "多选批次",
        }, content_type="multipart/form-data")
        yield test_client


def export_rows(client):
    text = client.get("/batch/1/export.csv").data.decode("utf-8-sig")
    rows = [line.split(",") for line in text.strip().splitlines()]
    return rows[0], {row[0]: row for row in rows[1:]}


def test_web_lists_both_segments_for_combined_household(client):
    body = client.get("/batch/1/household/2").get_data(as_text=True)
    assert body.count("checkbox") == 2
    # Both selected segments render their questions.
    assert "自购设备类型" in body and "租赁方式" in body
    assert "组合：自购 + 租赁" in body


def test_web_blank_source_shows_missing_source(client):
    body = client.get("/batch/1/household/4").get_data(as_text=True)
    assert "未选来源" in body
    assert not re.search(r'placeholder="年费用"', body)
    header, rows = export_rows(client)
    assert rows["H4"][header.index("首个漏答题")] == "Q1"


def test_web_save_selection_and_reachable_edits_together(client):
    response = client.post("/batch/1/household/1", data={
        "k_qid_1": "Q1", "k_prefix_1": "[]", "k_multi_1": "1",
        "v_1": ["自购", "租赁"],
        "k_qid_2": "Q2", "k_prefix_2": '["Q1", "自购"]', "v_2": "喷药机",
        "k_qid_3": "Q3", "k_prefix_3": '["Q1", "自购", "Q2"]', "v_3": "5",
        "k_qid_4": "Q4", "k_prefix_4": '["Q1", "自购", "Q2", "Q3"]',
        "v_4": "无",
        "k_qid_5": "Q5", "k_prefix_5": '["Q1", "租赁"]', "v_5": "按年整租",
        "k_qid_6": "Q6", "k_prefix_6": '["Q1", "租赁", "Q5"]', "v_6": "3",
        "k_qid_7": "Q7", "k_prefix_7": '["$combo", "自购|租赁"]',
        "v_7": "7777",
    }, follow_redirects=True).get_data(as_text=True)
    assert "保存失败" not in response
    header, rows = export_rows(client)
    h1 = rows["H1"]
    assert h1[header.index("Q1 设备来源")] == "自购|租赁"
    assert h1[header.index("Q3 自购台数")] == "5"
    assert h1[header.index("Q7 年费用合计（元）")] == "7777"


def test_web_switch_combination_skips_old_cost_and_restores(client):
    # Start from H2 (both, cost 9000) and drop 自购.
    client.post("/batch/1/household/2", data={
        "k_qid_1": "Q1", "k_prefix_1": "[]", "k_multi_1": "1",
        "v_1": ["租赁"],
        "k_qid_2": "Q5", "k_prefix_2": '["Q1", "租赁"]', "v_2": "按年整租",
        "k_qid_3": "Q6", "k_prefix_3": '["Q1", "租赁", "Q5"]', "v_3": "3",
        "k_qid_4": "Q7", "k_prefix_4": '["$combo", "自购|租赁"]',
        "v_4": "12345",
    }, follow_redirects=True)
    header, rows = export_rows(client)
    assert rows["H2"][header.index("Q1 设备来源")] == "租赁"
    assert rows["H2"][header.index("Q7 年费用合计（元）")] == ""

    # Switch back to both: the combination's saved cost returns.
    body = client.post("/batch/1/household/2", data={
        "k_qid_1": "Q1", "k_prefix_1": "[]", "k_multi_1": "1",
        "v_1": ["租赁", "自购"],
        "k_qid_2": "Q7", "k_prefix_2": '["$combo", "租赁"]', "v_2": "111",
    }, follow_redirects=True).get_data(as_text=True)
    assert "组合：自购 + 租赁" in body
    assert re.search(r'placeholder="年费用"', body)
    value = re.search(
        r'name="v_\d+" value="([^"]*)"[^>]*placeholder="年费用"', body)
    assert value.group(1) == "9000"


def test_web_unknown_source_option_rejects_batch(client):
    bad_csv = "户号," + CSV.split("\n")[0].split(",", 1)[1] + "\nH9,丢弃,,,,,,100\n"
    response = client.post("/upload", data={
        "csv_file": (io.BytesIO(bad_csv.encode("utf-8")), "bad.csv"),
        "json_file": (io.BytesIO(json.dumps(JUMPS).encode()), "jumps.json"),
        "batch_name": "坏批次",
    }, content_type="multipart/form-data", follow_redirects=True)
    body = response.get_data(as_text=True)
    assert "导入失败" in body
    assert "丢弃" in body


def test_web_save_failure_keeps_previous_multi_answers(client, monkeypatch):
    import main
    monkeypatch.setattr(main.storage, "save_answers",
                        lambda *a, **k: (_ for _ in ()).throw(
                            RuntimeError("disk full")))
    response = client.post("/batch/1/household/2", data={
        "k_qid_1": "Q1", "k_prefix_1": "[]", "k_multi_1": "1",
        "v_1": ["自购"],
    }, follow_redirects=True)
    assert "保存失败" in response.get_data(as_text=True)
    header, rows = export_rows(client)
    assert rows["H2"][header.index("Q1 设备来源")] == "自购|租赁"
    assert rows["H2"][header.index("Q7 年费用合计（元）")] == "9000"
