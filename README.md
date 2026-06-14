# Jharkhand Electoral Roll Downloader

This script automates the form selections on:
https://ceojh.jharkhand.gov.in/mrollpdf1/aceng.aspx

Configured selections:
- Roll Type: `Electoral Roll 2003`
- District: `14-East Singhbhum`
- AC: `49-Jamshedpur West`
- Parts: `1` to `269` (default)

PDF files are saved in `./pdfs` by default.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
```

## Run

```bash
python crawler.py
```

The script will show the browser window and ask you to type the captcha text for each part.

## Optional Arguments

```bash
python crawler.py --start-part 1 --end-part 269 --output-dir ./pdfs
```

Use `--headless` only if you can still provide captcha text from another source.

## OCR Name Search (Hindi PDFs)

Use this script to search Devanagari transliterations of "Gayatri" in downloaded PDFs.

System packages required:

```bash
# Fedora/RHEL
sudo dnf install -y tesseract tesseract-langpack-hin poppler-utils
```

Run OCR scan:

```bash
python ocr_search.py --pdf-dir ./pdfs --glob "part_*.pdf" --report ./ocr_report.txt
```

Use multiple CPU cores (default is cpu_count - 1):

```bash
python ocr_search.py --jobs 8
```

Best-effort Intel Iris GPU/OpenCL mode (depends on your Tesseract build):

```bash
python ocr_search.py --intel-gpu --jobs 8
```

Add custom variant(s):

```bash
python ocr_search.py --variant "गायत्रि" --variant "गायत्री कुमारी"
```

## OCR Search With Sambandh=पति And Ramkamal Mukhopadhyay

This script is a specialized copy that searches for records where:
- Gayatri transliteration appears
- relation token includes `पति`
- Ramkamal Mukhopadhyay transliteration appears in related context (column-heuristic)

Run:

```bash
python ocr_search_pati.py --pdf-dir ./pdfs --glob "part_*.pdf" --report ./results_pati.txt
```

## OCR Search With Sambandh=पिता And I S Rao

This script is a specialized copy that searches for records where:
- Gayatri transliteration appears
- relation token includes `पिता`
- I S Rao transliterations (with fuzzy matching) appear in related context (column-heuristic)

Run:

```bash
python ocr_search_pita.py --pdf-dir ./pdfs --glob "part_*.pdf" --report ./results_pita.txt
```
