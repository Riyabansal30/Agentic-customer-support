"""Precision, recall, F1, confusion counts, and retrieval rank. No model calls."""


def labels_in_order(pairs: list[tuple[str, str]]) -> list[str]:
    seen: list[str] = []
    for expected, predicted in pairs:
        for label in (expected, predicted):
            if label not in seen:
                seen.append(label)
    return seen


def confusion_matrix(pairs: list[tuple[str, str]], labels: list[str]) -> dict[str, dict[str, int]]:
    matrix = {actual: {predicted: 0 for predicted in labels} for actual in labels}
    for actual, predicted in pairs:
        matrix[actual][predicted] += 1
    return matrix


def class_scores(matrix: dict[str, dict[str, int]], label: str) -> dict[str, float | None]:
    true_positive = matrix[label][label]
    false_positive = sum(row[label] for actual, row in matrix.items() if actual != label)
    false_negative = sum(count for predicted, count in matrix[label].items() if predicted != label)
    precision = _rate(true_positive, true_positive + false_positive)
    recall = _rate(true_positive, true_positive + false_negative)
    f1 = None
    if precision is not None and recall is not None and precision + recall:
        f1 = round(2 * precision * recall / (precision + recall), 4)
    return {
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "support": true_positive + false_negative,
    }


def accuracy(pairs: list[tuple[str, str]]) -> float | None:
    if not pairs:
        return None
    correct = sum(1 for actual, predicted in pairs if actual == predicted)
    return round(correct / len(pairs), 4)


def precision_at_k(hits: int, k: int) -> float | None:
    return _rate(hits, k)


def recall_at_k(hits: int, relevant: int) -> float | None:
    return _rate(hits, relevant)


def reciprocal_rank(rank: int | None) -> float:
    if rank is None:
        return 0.0
    return round(1 / rank, 4)


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 4)
