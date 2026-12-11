import argparse
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List
import pandas as pd
from dotenv import load_dotenv
from src.core.llm_client import LocalLLMClient

load_dotenv()

JIRA_TICKET_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {
            "type": "string",
            "description": "Concise, action-oriented Jira ticket heading (max 80 chars).",
        },
        "description": {
            "type": "string",
            "description": "Clear technical description of the task, context, and expected outcome.",
        },
        "acceptance_criteria": {
            "type": "array",
            "items": {"type": "string"},
            "description": "2 to 4 verifiable bullet points defining when the task is done.",
        },
        "priority": {
            "type": "string",
            "enum": ["High", "Medium", "Low"],
        },
    },
    "required": ["summary", "description", "acceptance_criteria", "priority"],
}


def load_table(file_path: Path) -> pd.DataFrame:
    ext = file_path.suffix.lower()
    if ext in [".xlsx", ".xls"]:
        try:
            return pd.read_excel(file_path)
        except ImportError as exc:  # old .xls files need the xlrd package
            raise ValueError(f"Cannot read '{file_path.name}' ({exc}). Save it as .xlsx or .csv and try again.") from exc
    elif ext == ".csv":
        return pd.read_csv(file_path)
    else:
        raise ValueError(f"Unsupported file format '{ext}'. Use .xlsx, .xls, or .csv.")


def generate_jira_ticket(client: LocalLLMClient, row_dict: Dict[str, Any]) -> Dict[str, Any]:
    # Filter out empty/NaN cells so the prompt stays clean
    clean_fields = {
        str(k): str(v).strip()
        for k, v in row_dict.items()
        if pd.notna(v) and str(v).strip() != ""
    }
    row_text = "\n".join(f"- {k}: {v}" for k, v in clean_fields.items())

    system_prompt = (
        "You are an engineering project lead converting raw task rows into well-structured Jira tickets. "
        "Keep summaries crisp and action-oriented. Keep descriptions clear and technical without fluff."
    )
    prompt = f"Convert this task entry into a structured Jira ticket:\n\n{row_text}"

    return client.generate_json(prompt=prompt, schema=JIRA_TICKET_SCHEMA, system_prompt=system_prompt)


def process_sheet(input_path: str, output_dir: str) -> Path:
    src_file = Path(input_path)
    if not src_file.exists():
        raise FileNotFoundError(f"Input file not found: {src_file}")

    client = LocalLLMClient(task="jira")
    if not client.is_alive():
        raise RuntimeError(f"Ollama server is not reachable at {client.base_url}. Run 'make serve' first.")

    df = load_table(src_file)
    if df.empty:
        raise ValueError("The input spreadsheet is empty.")

    print(f"Loaded {len(df)} task(s) from '{src_file.name}'. Generating Jira tickets...\n")

    tickets: List[Dict[str, str]] = []
    failed: List[str] = []
    total = len(df)
    for pos, (_, row) in enumerate(df.iterrows(), start=1):
        row_dict = row.to_dict()
        if not any(pd.notna(v) and str(v).strip() != "" for v in row_dict.values()):
            print(f"  [{pos}/{total}] Row {pos} is empty - skipped.")
            continue
        print(f"  [{pos}/{total}] Processing row {pos}...")
        try:
            ticket = generate_jira_ticket(client, row_dict)
            ac_formatted = "\n".join(f"* {item}" for item in ticket.get("acceptance_criteria", []))
            full_description = f"{ticket['description']}\n\n*Acceptance Criteria:*\n{ac_formatted}"
            tickets.append(
                {
                    "Summary": ticket["summary"],
                    "Description": full_description,
                    "Priority": ticket["priority"],
                }
            )
        except Exception as exc:
            # One bad row must not throw away the tickets already generated.
            failed.append(f"row {pos}")
            print(f"  [WARN] Row {pos} failed: {exc}", file=sys.stderr)

    if not tickets:
        raise RuntimeError("No Jira tickets could be generated" + (f" ({', '.join(failed)} failed)." if failed else " (no non-empty rows)."))
    if failed:
        print(f"\n[WARN] {len(failed)} row(s) were skipped: {', '.join(failed)}.", file=sys.stderr)

    out_folder = Path(output_dir)
    out_folder.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_file = out_folder / f"jira_import_{src_file.stem}_{timestamp}.csv"

    out_df = pd.DataFrame(tickets)
    out_df.to_csv(out_file, index=False, encoding="utf-8-sig")
    return out_file


def main() -> None:
    parser = argparse.ArgumentParser(description="Convert an Excel/CSV task table into Jira ticket CSV.")
    parser.add_argument("file", help="Path to input .xlsx or .csv file")
    parser.add_argument(
        "--out-dir",
        default=os.getenv("JIRA_EXPORT_DIR", "./data/jira_exports"),
        help="Directory for exported Jira CSV",
    )
    args = parser.parse_args()

    try:
        output_path = process_sheet(args.file, args.out_dir)
        print(f"\n[SUCCESS] Jira tickets saved to: {output_path}")
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
