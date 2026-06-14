#!/usr/bin/env python3
import argparse
import glob
import multiprocessing
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import as_completed
from dataclasses import dataclass
from pathlib import Path


GAYATRI_VARIANTS = [
    "गायत्री",
    "गायत्री देवी",
    "गयात्री",
    "गायात्री",
    "गयत्री",
    "गाइत्री",
    "गाइयत्री",
    "गायतिरी",
    "गायतरी",
    "गायत्राइ",
    "गायत्राए",
    "गायत्राई",
    "गायत्रेई",
]

RAMKAMAL_MUKHOPADHYAY_VARIANTS = [
    "रामकमल मुखोपाध्याय",
    "राम कमल मुखोपाध्याय",
    "रामकमल मुखोपाध्याये",
    "राम कमल मुखोपाध्याये",
    "रामकमल मुखोपाध्याय जी",
    "रामकमल मुखोपाध्यायजी",
    "रामकमल मुखर्जी",
    "राम कमल मुखर्जी",
    "रामकमल मुखोपाधाय",
    "राम कमल मुखोपाधाय",
]

PATI_PATTERN = re.compile(r"\bपति\b")


@dataclass
class ScanConfig:
    dpi: int
    tesseract_lang: str
    tesseract_psm: int


@dataclass
class ContextHit:
    page: int
    gayatri_variant: str
    ramkamal_variant: str
    matched_line: str


@dataclass
class FileMatch:
    pdf_path: Path
    hits: list[ContextHit]


def normalize_spaces(text: str) -> str:
    return re.sub(r"\s+", "", text)


def require_binary(name: str) -> None:
    if shutil.which(name) is None:
        raise RuntimeError(f"Required binary '{name}' not found. Install it and retry.")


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


def render_pdf_pages(pdf_path: Path, tmp_dir: Path, dpi: int) -> None:
    out_prefix = tmp_dir / "page"
    subprocess.run(
        ["pdftoppm", "-r", str(dpi), "-png", str(pdf_path), str(out_prefix)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def ocr_image(img_path: Path, cfg: ScanConfig) -> str:
    proc = subprocess.run(
        [
            "tesseract",
            str(img_path),
            "stdout",
            "-l",
            cfg.tesseract_lang,
            "--psm",
            str(cfg.tesseract_psm),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="ignore",
        check=False,
    )
    return proc.stdout or ""


def representative_line(lines: list[str], gayatri_variant: str, ram_variant: str) -> str:
    for line in lines:
        if gayatri_variant in line and ram_variant in line and "पति" in line:
            return line
    for line in lines:
        if gayatri_variant in line and "पति" in line:
            return line
    for line in lines:
        if ram_variant in line and "पति" in line:
            return line
    for line in lines:
        if gayatri_variant in line:
            return line
    for line in lines:
        if ram_variant in line:
            return line
    return lines[0] if lines else ""


def find_hits_in_text(text: str, page_num: int) -> list[ContextHit]:
    hits: list[ContextHit] = []
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    normalized = normalize_spaces(text)

    if "पति" not in normalized:
        return hits

    gayatri_norm = {v: normalize_spaces(v) for v in GAYATRI_VARIANTS}
    ram_norm = {v: normalize_spaces(v) for v in RAMKAMAL_MUKHOPADHYAY_VARIANTS}

    gayatri_found = [v for v, nv in gayatri_norm.items() if nv in normalized]
    ram_found = [v for v, nv in ram_norm.items() if nv in normalized]

    if not gayatri_found or not ram_found:
        return hits

    # Heuristic for column rule: in OCR text, enforce relation token 'पति' and
    # Ramkamal variant near each Gayatri occurrence.
    for gv in gayatri_found:
        g_idx = normalized.find(gayatri_norm[gv])
        if g_idx < 0:
            continue

        local_window_start = max(0, g_idx - 240)
        local_window_end = min(len(normalized), g_idx + 320)
        local_window = normalized[local_window_start:local_window_end]

        if "पति" not in local_window:
            continue

        for rv in ram_found:
            rnv = ram_norm[rv]
            r_idx = local_window.find(rnv)
            if r_idx < 0:
                continue

            hits.append(
                ContextHit(
                    page=page_num,
                    gayatri_variant=gv,
                    ramkamal_variant=rv,
                    matched_line=representative_line(lines, gv, rv),
                )
            )

    # De-duplicate repeated detections from OCR noise.
    unique = {}
    for h in hits:
        key = (h.page, h.gayatri_variant, h.ramkamal_variant, h.matched_line)
        unique[key] = h
    return list(unique.values())


def scan_pdf(pdf_path: Path, cfg: ScanConfig) -> FileMatch:
    total_pages = get_page_count(pdf_path)
    if total_pages <= 0:
        return FileMatch(pdf_path=pdf_path, hits=[])

    hits: list[ContextHit] = []

    with tempfile.TemporaryDirectory(prefix="ocr_one_pdf_") as tmp:
        tmp_dir = Path(tmp)
        render_pdf_pages(pdf_path, tmp_dir, dpi=cfg.dpi)

        images = sorted(tmp_dir.glob("page-*.png"))
        for img_path in images:
            m = re.search(r"page-(\d+)\.png$", img_path.name)
            page_num = int(m.group(1)) if m else -1

            ocr_text = ocr_image(img_path, cfg)
            if not ocr_text:
                continue

            hits.extend(find_hits_in_text(ocr_text, page_num))

    return FileMatch(pdf_path=pdf_path, hits=hits)


def scan_pdf_worker(args: tuple[str, ScanConfig]) -> FileMatch:
    pdf_path_str, cfg = args
    return scan_pdf(Path(pdf_path_str), cfg)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "OCR scan PDFs for records where Gayatri appears and sambandh is 'पति' "
            "with Ramkamal Mukhopadhyay transliterations in related name column."
        )
    )
    parser.add_argument("--pdf-dir", type=Path, default=Path("pdfs"))
    parser.add_argument("--glob", dest="glob_pattern", default="part_*.pdf")
    parser.add_argument("--dpi", type=int, default=200)
    parser.add_argument(
        "--jobs",
        type=int,
        default=max(1, (multiprocessing.cpu_count() or 2) - 1),
    )
    parser.add_argument("--psm", type=int, default=6)
    parser.add_argument("--report", type=Path, default=Path("results_pati.txt"))
    return parser.parse_args()


def build_report(results: list[FileMatch]) -> str:
    lines: list[str] = []
    lines.append("OCR_PATI_RESULTS_START")

    any_hit = False
    for result in results:
        if not result.hits:
            continue

        any_hit = True
        lines.append(f"{result.pdf_path} => {len(result.hits)} match(es)")
        for idx, hit in enumerate(result.hits, start=1):
            lines.append(
                f"  [{idx}] page={hit.page} | gayatri={hit.gayatri_variant} | "
                f"ramkamal={hit.ramkamal_variant}"
            )
            lines.append(f"      line: {hit.matched_line}")

    if not any_hit:
        lines.append("NONE")

    lines.append("OCR_PATI_RESULTS_END")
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

    cfg = ScanConfig(
        dpi=args.dpi,
        tesseract_lang="hin+eng",
        tesseract_psm=args.psm,
    )

    pattern = str(args.pdf_dir / args.glob_pattern)
    pdf_files = [Path(p) for p in sorted(glob.glob(pattern))]
    if not pdf_files:
        print(f"No PDFs found for pattern: {pattern}")
        return 1

    print(f"Scanning {len(pdf_files)} PDFs with {max(1, args.jobs)} worker(s)...")

    results: list[FileMatch] = []
    with ProcessPoolExecutor(max_workers=max(1, args.jobs)) as ex:
        futures = {
            ex.submit(scan_pdf_worker, (str(pdf_path), cfg)): pdf_path for pdf_path in pdf_files
        }
        for fut in as_completed(futures):
            pdf_path = futures[fut]
            try:
                res = fut.result()
                results.append(res)
                print(f"Completed {pdf_path}")
            except Exception as exc:
                print(f"ERROR scanning {pdf_path}: {exc}", file=sys.stderr)

    results.sort(key=lambda r: str(r.pdf_path))
    report = build_report(results)
    print(report)

    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(report + "\n", encoding="utf-8")
        print(f"Saved report to {args.report}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
