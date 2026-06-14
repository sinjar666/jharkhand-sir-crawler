# Jharkhand Electoral Roll Downloader

This script automates the form selections on:
https://ceojh.jharkhand.gov.in/mrollpdf1/aceng.aspx

Configured selections:
- Roll Type: `Electoral Roll 2003`
- District: `14-East Singhbhum`
- AC: `49-Jamshedpur West`
- Parts: `43` to `62` (default)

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
python crawler.py --start-part 43 --end-part 62 --output-dir ./pdfs
```

Use `--headless` only if you can still provide captcha text from another source.
