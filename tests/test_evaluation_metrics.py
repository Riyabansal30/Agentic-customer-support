"""Metric helpers stay independent of the database and Gemini."""

from evaluation.metrics import accuracy, class_scores, confusion_matrix, reciprocal_rank


def test_confusion_and_f1():
    pairs = [("payments", "payments"), ("payments", "orders"), ("orders", "orders")]
    matrix = confusion_matrix(pairs, ["payments", "orders"])
    scores = class_scores(matrix, "payments")
    assert matrix["payments"]["orders"] == 1
    assert scores["precision"] == 1.0
    assert scores["recall"] == 0.5
    assert scores["f1"] == 0.6667
    assert accuracy(pairs) == 0.6667


def test_reciprocal_rank_for_a_miss():
    assert reciprocal_rank(None) == 0.0
    assert reciprocal_rank(2) == 0.5
