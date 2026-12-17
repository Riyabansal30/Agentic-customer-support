"""Run the evaluation from the project root: python -m evaluation."""

from evaluation.runner import run


if __name__ == "__main__":
    result = run()
    summary = result["summary"]
    print("Evaluation written to evaluation/results")
    for key, value in summary.items():
        print(f"{key}: {value}")
