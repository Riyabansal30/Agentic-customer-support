"""Index company policies or retrieve sections for a question.

Examples:
    python -m rag index
    python -m rag query "I was charged twice for the same order"
    python -m rag query "Can I cancel a shipped order?" --top-k 3
"""

import argparse
import sys

from rag.config import DEFAULT_TOP_K, EMBEDDING_MODEL
from rag.index import build_index
from rag.retrieve import retrieve


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m rag")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("index", help="Build or rebuild the local policy index")

    query_command = commands.add_parser("query", help="Retrieve policy sections for a question")
    query_command.add_argument("text", nargs="+", help="Natural-language question")
    query_command.add_argument("--top-k", type=int, default=DEFAULT_TOP_K)

    args = parser.parse_args()
    if args.command == "index":
        print(f"Embedding policy sections with {EMBEDDING_MODEL}.", flush=True)
        count = build_index()
        print(f"Indexed {count} policy chunks.")
        return
    result = retrieve(" ".join(args.text), top_k=args.top_k)
    if result.message and not result.matches:
        print(result.message)
        return
    for number, match in enumerate(result.matches, start=1):
        print(
            f"[{number}] {match.source_document} | {match.section_title} "
            f"| distance={match.distance:.3f} | {match.chunk_id}"
        )
        print(match.text)
        print()


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        sys.exit(0)
