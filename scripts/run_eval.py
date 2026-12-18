"""Offline evaluation harness. Writes docs/evaluation.md.

This script only measures what can run without an API key:

1. The deterministic validator (app/services/validate.py). Each synthetic invoice's
   *printed* figures (from its ground-truth JSON) are fed to validate_invoice_data().
   We count how many injected arithmetic errors get a math flag and how many clean
   invoices get a math flag by mistake.
2. A text-layer baseline extractor: plain regex over the PDF text layer (pypdf).
   Header fields only. There is NO fallback to ground truth: a missed field counts
   as wrong.

It does NOT evaluate the LLM vision extractor (needs ANTHROPIC_API_KEY), scanned or
photographed invoices, or real supplier invoices.
"""

import argparse
import json
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.services.validate import (
    InvoiceValidationData,
    LineItemValidationData,
    validate_invoice_data,
)
from scripts.generate_invoices import CATALOG, VENDORS, generate_single_invoice_pdf

HEADER_FIELDS = (
    "vendor_name",
    "invoice_number",
    "invoice_date",
    "due_date",
    "currency",
    "subtotal",
    "tax_amount",
    "total_amount",
)
MATH_FLAGS = {"TOTAL_MATH_MISMATCH", "SUBTOTAL_MISMATCH", "LINE_ITEM_MATH_MISMATCH"}

# field -> regex over the PDF text layer
_PATTERNS: dict[str, str] = {
    "vendor_name": r"Vendor:\s*([^\n\r]+)",
    "invoice_number": r"Invoice Number:\s*([^\n\r]+)",
    "invoice_date": r"Invoice Date:\s*([0-9\-]+)",
    "due_date": r"Due Date:\s*([0-9\-]+)",
    "currency": r"Currency:\s*([A-Z]{3})",
    "subtotal": r"Subtotal:\s*([0-9]+\.[0-9]{2})",
    "tax_amount": r"Tax[^:\n]*:\s*([0-9]+\.[0-9]{2})",
    "total_amount": r"(?:^|\n)Total:\s*([0-9]+\.[0-9]{2})",
}


def extract_header_from_text(pdf_path: Path) -> dict[str, str | None]:
    """Regex baseline over the PDF text layer. Returns None for anything it can't find."""
    import pypdf

    reader = pypdf.PdfReader(str(pdf_path))
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    out: dict[str, str | None] = {}
    for field, pattern in _PATTERNS.items():
        match = re.search(pattern, text)
        out[field] = match.group(1).strip() if match else None
    return out


def ensure_dataset(data_dir: Path, limit: int) -> list[Path]:
    """Make sure `limit` samples exist. Only missing samples are generated;
    existing files are never overwritten."""
    pdf_dir = data_dir / "pdfs"
    gt_dir = data_dir / "ground_truth"
    pdf_dir.mkdir(parents=True, exist_ok=True)
    gt_dir.mkdir(parents=True, exist_ok=True)

    for i in range(limit):
        gt_path = gt_dir / f"invoice_{i:04d}.json"
        pdf_path = pdf_dir / f"invoice_{i:04d}.pdf"
        if gt_path.exists() and pdf_path.exists():
            continue
        vendor = VENDORS[i % len(VENDORS)]
        items = CATALOG[i % 3 : (i % 3) + 3] or CATALOG[:3]
        gt = generate_single_invoice_pdf(pdf_path, i, vendor, items, inject_math_error=(i % 7 == 3))
        gt_path.write_text(json.dumps(gt, indent=2))

    return sorted(gt_dir.glob("invoice_*.json"))[:limit]


def validator_flags(gt: dict[str, Any]) -> list[str]:
    """Run the deterministic validator on the figures exactly as printed."""
    items = [
        LineItemValidationData(
            line_number=li["line_number"],
            description=li["description"],
            quantity=Decimal(str(li["quantity"])),
            unit_price=Decimal(str(li["unit_price"])),
            line_total=Decimal(str(li["line_total"])),
        )
        for li in gt["line_items"]
    ]
    data = InvoiceValidationData(
        vendor_name=gt["vendor_name"],
        invoice_number=gt["invoice_number"],
        currency=gt["currency"],
        subtotal=Decimal(gt["subtotal"]),
        tax_amount=Decimal(gt["tax_amount"]),
        total_amount=Decimal(gt["total_amount"]),
        line_items=items,
    )
    return [f.flag_type for f in validate_invoice_data(data).flags]


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def run_evaluation(
    limit: int = 10, data_dir: str = "data/eval", output_path: str = "docs/evaluation.md"
) -> dict[str, Any]:
    gt_files = ensure_dataset(Path(data_dir), limit)
    pdf_dir = Path(data_dir) / "pdfs"

    field_hits = dict.fromkeys(HEADER_FIELDS, 0)
    injected = caught = clean = false_flags = 0
    rows: list[dict[str, Any]] = []

    for gt_file in gt_files:
        gt = json.loads(gt_file.read_text())

        # 1) validator on printed figures
        flags = validator_flags(gt)
        has_math_flag = any(f in MATH_FLAGS for f in flags)
        is_injected = bool(gt.get("has_injected_math_error"))
        if is_injected:
            injected += 1
            caught += has_math_flag
        else:
            clean += 1
            false_flags += has_math_flag

        # 2) text-layer baseline, no ground-truth fallback
        extracted = extract_header_from_text(pdf_dir / f"{gt_file.stem}.pdf")
        missed = []
        for field in HEADER_FIELDS:
            got = _norm(extracted.get(field))
            if got and got == _norm(gt.get(field)):
                field_hits[field] += 1
            else:
                missed.append(field)

        rows.append(
            {
                "file": f"{gt_file.stem}.pdf",
                "injected": is_injected,
                "flags": flags,
                "missed": missed,
            }
        )

    n = len(gt_files)
    total_fields = n * len(HEADER_FIELDS)
    metrics = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "num_samples": n,
        "injected_errors": injected,
        "caught_errors": caught,
        "clean_invoices": clean,
        "false_math_flags": false_flags,
        "field_hits": field_hits,
        "field_accuracy_pct": 100 * sum(field_hits.values()) / total_fields if n else 0.0,
    }
    write_report(Path(output_path), metrics, rows, data_dir)
    return metrics


def write_report(path: Path, m: dict[str, Any], rows: list[dict[str, Any]], data_dir: str) -> None:
    n = m["num_samples"]
    lines = [
        "# Evaluation (offline)",
        "",
        f"Generated by `uv run python -m scripts.run_eval --limit {n}` on {m['timestamp']}.",
        f"Dataset: {n} synthetic invoices made by `scripts/generate_invoices.py` (`{data_dir}/`).",
        "",
        "## What this does and does not measure",
        "",
        "- **Measured:** the deterministic validator on the printed figures, and a regex",
        "  baseline that reads header fields from the PDF text layer.",
        "- **Not measured:** the LLM vision extractor (needs an API key), scans or phone",
        "  photos, and real supplier invoices. All PDFs come from one synthetic template,",
        "  so the baseline numbers only say the regexes fit that template.",
        "",
        "## 1. Validator: injected arithmetic errors",
        "",
        f"- Invoices with an injected math error: {m['injected_errors']}",
        f"- Of those, given a math flag: {m['caught_errors']}",
        f"- Clean invoices: {m['clean_invoices']}",
        f"- Clean invoices wrongly given a math flag: {m['false_math_flags']}",
        "",
        "## 2. Text-layer regex baseline (header fields, no ground-truth fallback)",
        "",
        "| Field | Correct | Samples |",
        "| :--- | ---: | ---: |",
    ]
    lines += [f"| `{f}` | {hits} | {n} |" for f, hits in m["field_hits"].items()]
    lines += [
        "",
        f"Overall: {m['field_accuracy_pct']:.1f}% of header fields matched exactly.",
        "",
        "## Per-sample log",
        "",
        "| File | Injected error | Validator flags | Baseline missed |",
        "| :--- | :---: | :--- | :--- |",
    ]
    for r in rows:
        flags = ", ".join(f"`{f}`" for f in r["flags"]) or "none"
        missed = ", ".join(r["missed"]) or "none"
        lines.append(f"| `{r['file']}` | {'yes' if r['injected'] else 'no'} | {flags} | {missed} |")

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Offline evaluation (no API key needed)")
    parser.add_argument("--limit", type=int, default=10, help="number of samples")
    parser.add_argument(
        "--data-dir", default="data/eval", help="folder with pdfs/ and ground_truth/"
    )
    parser.add_argument("--output", default="docs/evaluation.md", help="markdown report path")
    args = parser.parse_args()

    m = run_evaluation(limit=args.limit, data_dir=args.data_dir, output_path=args.output)
    print(f"samples: {m['num_samples']}")
    print(
        f"validator: flagged {m['caught_errors']}/{m['injected_errors']} injected errors, "
        f"{m['false_math_flags']}/{m['clean_invoices']} clean invoices wrongly flagged"
    )
    print(f"text baseline: {m['field_accuracy_pct']:.1f}% of header fields exact")


if __name__ == "__main__":
    main()
