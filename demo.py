"""Inspect document evidence and schedule rows before wiring model and simulator adapters."""
import argparse
import os
from pathlib import Path

from retrieval import KnowledgeBase
from state import State


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kit", type=Path, required=True, help="Folder containing knowledge_base and seed_data")
    parser.add_argument("--pdftotext", default=os.environ.get("PDFTOTEXT", "pdftotext"))
    parser.add_argument("--db", type=Path, default=Path("cadc-demo.sqlite"))
    commands = parser.add_subparsers(dest="command", required=True)
    search = commands.add_parser("search")
    search.add_argument("query")
    schedule = commands.add_parser("schedule")
    schedule.add_argument("course")
    args = parser.parse_args()
    if args.command == "search":
        knowledge = KnowledgeBase(args.kit / "knowledge_base", args.pdftotext)
        for evidence in knowledge.search(args.query):
            print(f"\n{evidence.document}, page {evidence.page}\n")
            print(evidence.text)
    else:
        state = State(args.db)
        state.import_schedule(args.kit / "seed_data" / "class_schedule.csv")
        for row in state.classes(args.course):
            print(f"{row['class_id']} | {row['label']} | {row['seats_left']} seats left")


if __name__ == "__main__":
    main()
