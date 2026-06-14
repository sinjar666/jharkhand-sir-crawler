#!/usr/bin/env python3
import argparse
import glob
import multiprocessing
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import as_completed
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
    "गायत्राइ",
    "गायत्राए",
    "गायत्राई",
    "गायत्रेई",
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
    line_hits: list[tuple[int, str, str]]


@dataclass
class ScanConfig:
    variants: list[str]
    dpi: int
    tesseract_lang: str
    tesseract_psm: int
    intel_gpu: bool


@dataclass
class OpenCLStatus:
    usable: bool
    reasons: list[str]
    tesseract_opencl: bool
    clinfo_present: bool
    clinfo_has_device: bool
    render_node_present: bool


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


def detect_opencl_status() -> OpenCLStatus:
    reasons: list[str] = []

    proc = subprocess.run(
        ["tesseract", "--version"], capture_output=True, text=True, check=False
    )
    output = (proc.stdout or "") + "\n" + (proc.stderr or "")
    lower = output.lower()
    has_opencl_in_tesseract = "opencl" in lower

    if not has_opencl_in_tesseract:
        reasons.append(
            "tesseract --version did not report OpenCL (build may be CPU-only)"
        )

    if shutil.which("clinfo") is None:
        reasons.append("clinfo is not installed")
        clinfo_present = False
        clinfo_has_device = False
    else:
        clinfo_present = True
        clinfo_proc = subprocess.run(
            ["clinfo", "-l"], capture_output=True, text=True, check=False
        )
        cl_lower = ((clinfo_proc.stdout or "") + "\n" + (clinfo_proc.stderr or "")).lower()
        clinfo_has_device = "device" in cl_lower
        if not clinfo_has_device:
            reasons.append("clinfo found no OpenCL devices")

    render_node = Path("/dev/dri/renderD128")
    if not render_node.exists():
        reasons.append("/dev/dri/renderD128 not found")

    usable = has_opencl_in_tesseract and clinfo_has_device and render_node.exists()
    return OpenCLStatus(
        usable=usable,
        reasons=reasons,
        tesseract_opencl=has_opencl_in_tesseract,
        clinfo_present=clinfo_present,
        clinfo_has_device=clinfo_has_device,
        render_node_present=render_node.exists(),
    )


def get_page_count(pdf_path: Path) -> int:
    proc = subprocess.run(
        ["pdfinfo", str(pdf_path)], capture_output=True, text=True, check=False
    )
    match = re.search(r"Pages:\s+(\d+)", proc.stdout or "")
    return int(match.group(1)) if match else 0


def build_tesseract_env(intel_gpu: bool) -> dict[str, str]:
    env = os.environ.copy()
    # Avoid thread over-subscription when running many OCR workers.
    env.setdefault("OMP_THREAD_LIMIT", "1")

    if intel_gpu:
        # Best-effort OpenCL hints; used only when the local Tesseract build supports OpenCL.
        env.setdefault("TESSERACT_OPENCL", "1")
        env.setdefault("TESSERACT_OPENCL_DEVICE", "GPU")

    return env


def render_pdf_pages(pdf_path: Path, tmp_dir: Path, dpi: int) -> None:
    # Rendering all pages in one poppler call is usually much faster than one call per page.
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
        env=build_tesseract_env(cfg.intel_gpu),
        check=False,
    )
    return proc.stdout or ""


def scan_pdf(pdf_path: Path, cfg: ScanConfig) -> MatchResult:
    exact_hit_set: set[str] = set()
    fuzzy_hit = False
    line_hit_set: set[tuple[int, str, str]] = set()

    total_pages = get_page_count(pdf_path)
    if total_pages <= 0:
        return MatchResult(pdf_path=pdf_path, exact_hits=[], fuzzy_hit=False, line_hits=[])

    with tempfile.TemporaryDirectory(prefix="ocr_one_pdf_") as tmp:
        tmp_dir = Path(tmp)

        render_pdf_pages(pdf_path, tmp_dir, dpi=cfg.dpi)
        images = sorted(tmp_dir.glob("page-*.png"))
        if not images:
            return MatchResult(pdf_path=pdf_path, exact_hits=[], fuzzy_hit=False, line_hits=[])

        norm_variants = {v: normalize_spaces(v) for v in cfg.variants}
        for img_path in images:
            page_match = re.search(r"page-(\d+)\.png$", img_path.name)
            page_num = int(page_match.group(1)) if page_match else -1

            ocr_text = ocr_image(img_path, cfg)
            if not ocr_text:
                continue

            normalized_text = normalize_spaces(ocr_text)
            for variant, norm_variant in norm_variants.items():
                if norm_variant and norm_variant in normalized_text:
                    exact_hit_set.add(variant)

            if FUZZY_PATTERN.search(ocr_text):
                fuzzy_hit = True

            for line in ocr_text.splitlines():
                clean_line = line.strip()
                if not clean_line:
                    continue

                normalized_line = normalize_spaces(clean_line)
                matched_variants = [
                    variant
                    for variant, norm_variant in norm_variants.items()
                    if norm_variant and norm_variant in normalized_line
                ]
                matched_fuzzy = bool(FUZZY_PATTERN.search(clean_line))
                if not matched_variants and not matched_fuzzy:
                    continue

                labels = list(matched_variants)
                if matched_fuzzy:
                    labels.append("<fuzzy>")
                label = ", ".join(labels)
                line_hit_set.add((page_num, label, clean_line))

    return MatchResult(
        pdf_path=pdf_path,
        exact_hits=sorted(exact_hit_set),
        fuzzy_hit=fuzzy_hit,
        line_hits=sorted(line_hit_set, key=lambda x: (x[0], x[1], x[2])),
    )


def scan_pdf_worker(args: tuple[str, ScanConfig]) -> MatchResult:
    pdf_path_str, cfg = args
    return scan_pdf(Path(pdf_path_str), cfg)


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
        "--jobs",
        type=int,
        default=max(1, (multiprocessing.cpu_count() or 2) - 1),
        help="Number of parallel OCR workers (default: cpu_count - 1)",
    )
    parser.add_argument(
        "--intel-gpu",
        action="store_true",
        help="Best-effort OpenCL hints for Tesseract on Intel iGPU (falls back to CPU if unsupported)",
    )
    parser.add_argument(
        "--psm",
        type=int,
        default=6,
        help="Tesseract page segmentation mode (default: 6)",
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
            for page_num, label, line_text in result.line_hits:
                lines.append(f"  page={page_num} | {label} | line={line_text}")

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
    jobs = max(1, args.jobs)

    cfg = ScanConfig(
        variants=variants,
        dpi=args.dpi,
        tesseract_lang="hin+eng",
        tesseract_psm=args.psm,
        intel_gpu=args.intel_gpu,
    )

    pdf_dir = args.pdf_dir
    pattern = str(pdf_dir / args.glob_pattern)
    pdf_files = [Path(p) for p in sorted(glob.glob(pattern))]

    if not pdf_files:
        print(f"No PDFs found for pattern: {pattern}")
        return 1

    if args.intel_gpu:
        status = detect_opencl_status()
        if status.usable:
            print("OCR device: GPU (Intel/OpenCL hints enabled)")
        else:
            print(
                "OCR device: CPU (OpenCL requirements not fully met; continuing with CPU fallback)"
            )
            for reason in status.reasons:
                print(f"  - {reason}")
            if not status.clinfo_present or not status.clinfo_has_device:
                print("  - Suggested (Fedora runtime): sudo dnf install -y clinfo intel-compute-runtime ocl-icd")
            if not status.render_node_present:
                print("  - Suggested: ensure Intel iGPU render node exists and user can access /dev/dri/renderD128")
            if not status.tesseract_opencl:
                print(
                    "  - Your distro tesseract appears CPU-only (no OpenCL in tesseract --version). "
                    "Installing runtime packages alone will not enable GPU OCR for this binary."
                )
                print(
                    "  - Options: use CPU mode (recommended) or build/install an OpenCL-enabled tesseract."
                )
    else:
        print("OCR device: CPU (--intel-gpu not set)")

    print(f"Scanning {len(pdf_files)} PDFs with {jobs} worker(s)...")

    results: list[MatchResult] = []
    with ProcessPoolExecutor(max_workers=jobs) as ex:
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
