from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from eval.compare_cpu import compare, differences, read_run
from eval.compare_notebooks import Result, batch_probe


@pytest.fixture
def direct() -> Result:
    return Result(
        "paraphrase", ["train"], ["train"], ["bus"], ["train", "bus"], 0.9, [0.9, 0.8], False
    )


def test_score_noise_is_not_a_change_to_the_reply(direct):
    other = replace(direct, best_cosine=0.91, neighbors=[0.91, 0.8])
    delta = differences([direct], [other])
    assert delta["neighbor_scores"] == 1
    assert delta["any_visible"] == delta["answer_decision"] == 0


def test_equal_hit_counts_can_hide_an_order_change(direct):
    other = replace(direct, hybrid=["bus", "train"])
    delta = differences([direct], [other])
    assert delta["first_reply"] == delta["top_one"] == delta["any_visible"] == 1
    assert delta["lost_targets"] == delta["gained_targets"] == 0


def test_reordering_suggestions_is_not_a_change_in_whether_to_answer(direct):
    hidden = replace(direct, deferred=True)
    delta = differences([hidden], [replace(hidden, hybrid=["bus", "train"])])
    assert delta["expanded"] == delta["any_visible"] == 1
    assert delta["first_reply"] == delta["answer_decision"] == 0
    warning = replace(hidden, topic_supported=False)
    assert differences([hidden], [warning])["any_visible"] == 1


def test_changes_to_the_underlying_list_can_be_overridden_by_wording(direct):
    original = replace(direct, wording=["train"])
    changed = replace(original, hybrid=["bus"], deferred=True)
    delta = differences([original], [changed])
    assert delta["before_wording"] == 1
    assert delta["any_visible"] == 0


def test_report_both_directions_instead_of_a_net_score(direct):
    hidden = replace(direct, deferred=True)
    absent = replace(direct, expected=[], variant="absent")
    empty = replace(absent, deferred=True)
    delta = differences([direct, hidden, absent, empty], [hidden, direct, empty, absent])
    assert delta["answer_decision"] == 4
    assert delta["gained_targets"] == delta["lost_targets"] == 1
    assert delta["new_false"] == delta["avoided_false"] == 1
    with pytest.raises(ValueError, match="different queries"):
        differences([absent], [direct])
    with pytest.raises(ValueError, match="shorter"):
        differences([direct], [])


def test_do_not_compare_a_modified_recording_or_a_run_with_itself(tmp_path):
    folder = Path(__file__).parents[2] / "eval" / "results" / "notebooks"
    original = folder / "pilot-wording.json"
    with pytest.raises(ValueError, match="independent runs"):
        compare(original, original)
    report = tmp_path / "report.json"
    report.write_bytes(original.read_bytes())
    report.with_suffix(".rankings.json").write_text(json.dumps({}))
    with pytest.raises(ValueError, match="Rankings do not match"):
        read_run(report)


def test_batch_probe_compares_the_same_passage_after_rotation():
    from unittest.mock import Mock

    encoder = Mock()
    encoder.embed_documents.side_effect = [
        [[1.0], [2.0], [3.0]],
        [[2.0], [3.5], [1.0]],
    ]
    assert batch_probe(encoder, ["a", "b", "c"]) == {"changed": 1, "passages": 3}
    assert encoder.embed_documents.call_args.args == (["b", "c", "a"],)
