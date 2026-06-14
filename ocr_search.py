#!/usr/bin/env python3
import argparse
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path


DEFAULT_VARIANTS = [
    "गायत्री",
    "गयात्री",
    "गायात्री",
    "गयत्री",
    "गाइत्री",
    "गाइयत्री",
    "गायतिरी",
    "गायतरी",
    "गायत्री देवी",
    "गयात्री देवी",
]

# Broad fuzzy pattern for OCR noise around Gayatri-like spellings.
FUZZY_PATTERN = re.compile(
    r"ग\s*[ािी]?(?:य|या|य्|ये)?\s*[ािी]?(?:त|त्र|त्य|यत)?\s*[्]?(?:र|री|रि|त्र)\s*[ीि]?"
)


@dataclass
class MatchResult:
    pdf_path: Path
    exact_hits: list[str]
    fuzzy_hit: bool


def normalize_spaces(text: str) -> str:
    return re.sub(r"\s+", "", text)


def require_binary(name: str) -> None:
    if shutil.which(name) is None:
        raise RuntimeError(
            f"Required binary '{name}' not found. Install it and retry."
        )


def check_tesseract_hindi_lang() -> None:
    proc = subprocess.run(
        ["tesseract", "--list-langs"], capture_output=True, text=True, check=False
    )
    langs = proc.stdout or ""
    if "hin" not in langs.split():
        raise RuntimeError(
            "Tesseract Hindi language pack 'hin' is not installed. "
            "Install it (for Fedora: tesseract-langpack-hin)."
        )


def get_page_count(pdf_path: Path) -> int:
    proc = subprocess.run(
        ["pdfinfo", str(pdf_path)], capture_output=True, text=True, check=False
    )
    match = re.search(r"Pages:\s+(\d+)", proc.stdout or "")
    return int(match.group(1)) if match else 0


def ocr_page(pdf_path: Path, page_num: int, tmp_dir: Path, dpi: int) -> str:
    img_base = tmp_dir / f"page_{page_num}"
    img_path = img_base.with_suffix(".png")

    subprocess.run(
        [
            "pdftoppm",
            "-f",
            str(page_num),
            "-l",
            str(page_num),
            "-r",
            str(dpi),
            "-png",
            "-singlefile",
            str(pdf_path),
            str(img_base),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )

    if not img_path.exists():
        return ""

    proc = subprocess.run(
        ["tesseract", str(img_path), "stdout", "-l", "hin+eng", "--psm", "6"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="ignore",
        check=False,
    )
    return proc.stdout or ""


def scan_pdf(pdf_path: Path, variants: list[str], dpi: int) -> MatchResult:
    exact_hit_set: set[str] = set()
    fuzzy_hit = False

    total_pages = get_page_count(pdf_path)
    if total_pages <= 0:
        return MatchResult(pdf_path=pdf_path, exact_hits=[], fuzzy_hit=False)

    with tempfile.TemporaryDirectory(prefix="ocr_one_pdf_") as tmp:
        tmp_dir = Path(tmp)

        norm_variants = {v: normalize_spaces(v) for v in variants}
        for page_num in range(1, total_pages + 1):
            ocr_text = ocr_page(pdf_path, page_num, tmp_dir, dpi=dpi)
            if not ocr_text:
                continue

            normalized_text = normalize_spaces(ocr_text)
            for variant, norm_variant in norm_variants.items():
                if norm_variant and norm_variant in normalized_text:
                    exact_hit_set.add(variant)

            if FUZZY_PATTERN.search(ocr_text):
                fuzzy_hit = True

    return MatchResult(
        pdf_path=pdf_path,
        exact_hits=sorted(exact_hit_set),
        fuzzy_hit=fuzzy_hit,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="OCR scan PDFs for Gayatri transliterations in Devanagari."
    )
    parser.add_argument(
        "--pdf-dir",
        type=Path,
        default=Path("pdfs"),
        help="Directory containing PDF files",
    )
    parser.add_argument(
        "--glob",
        dest="glob_pattern",
        default="part_*.pdf",
        help="Glob pattern inside --pdf-dir (default: part_*.pdf)",
    )
    parser.add_argument(
        "--dpi",
        type=int,
        default=200,
        help="Rasterization DPI for OCR (higher = slower, default: 200)",
    )
    parser.add_argument(
        "--variant",
        action="append",
        default=[],
        help="Add custom search variant (repeatable)",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=None,
        help="Optional path to save report text",
    )
    return parser.parse_args()


def build_report(results: list[MatchResult]) -> str:
    lines: list[str] = []
    lines.append("OCR_RESULTS_START")

    hit_count = 0
    for result in results:
        if result.exact_hits or result.fuzzy_hit:
            hit_count += 1
            parts = []
            if result.exact_hits:
                parts.append("exact=" + ",".join(result.exact_hits))
            if result.fuzzy_hit:
                parts.append("fuzzy=yes")
            lines.append(f"{result.pdf_path}: " + " | ".join(parts))

    if hit_count == 0:
        lines.append("NONE")

    lines.append("OCR_RESULTS_END")
    return "\n".join(lines)


def main() -> int:
    args = parse_args()

    try:
        require_binary("tesseract")
        require_binary("pdftoppm")
        require_binary("pdfinfo")
        check_tesseract_hindi_lang()
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    variants = DEFAULT_VARIANTS + [v for v in args.variant if v]

    pdf_dir = args.pdf_dir
    pattern = str(pdf_dir / args.glob_pattern)
    pdf_files = [Path(p) for p in sorted(glob.glob(pattern))]

    if not pdf_files:
        print(f"No PDFs found for pattern: {pattern}")
        return 1

    results: list[MatchResult] = []
    for pdf_path in pdf_files:
        print(f"Scanning {pdf_path} ...")
        results.append(scan_pdf(pdf_path, variants=variants, dpi=args.dpi))

    report = build_report(results)
    print(report)

    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(report + "\n", encoding="utf-8")
        print(f"Saved report to {args.report}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
