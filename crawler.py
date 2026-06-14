#!/usr/bin/env python3
import argparse
import re
import sys
from pathlib import Path
from typing import Iterable

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

URL = "https://ceojh.jharkhand.gov.in/mrollpdf1/aceng.aspx"


def normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


def select_by_visible_text(page, selector: str, target_text: str) -> None:
    target = normalize_space(target_text)
    options = page.locator(f"{selector} option")
    count = options.count()
    if count == 0:
        raise RuntimeError(f"No options found for selector: {selector}")

    selected_value = None
    for idx in range(count):
        option = options.nth(idx)
        label = normalize_space(option.inner_text())
        if label == target:
            selected_value = option.get_attribute("value")
            break

    if selected_value is None:
        available = [normalize_space(options.nth(i).inner_text()) for i in range(count)]
        raise RuntimeError(
            f"Could not find option '{target_text}' in {selector}. Available: {available}"
        )

    page.select_option(selector, value=selected_value)


def setup_form(page) -> None:
    page.goto(URL, wait_until="domcontentloaded")

    select_by_visible_text(page, "#ddlRollType", "Electoral Roll 2003")
    page.wait_for_timeout(500)

    select_by_visible_text(page, "#ddlDistrict", "14-East Singhbhum")
    page.wait_for_load_state("networkidle")

    select_by_visible_text(page, "#ddlAC", "49-Jamshedpur West")
    page.wait_for_load_state("networkidle")


def save_pdf_for_part(page, part_number: int, output_dir: Path, max_attempts: int = 10) -> bool:
    select_by_visible_text(page, "#ddlPart", str(part_number))
    page.wait_for_timeout(350)

    for attempt in range(1, max_attempts + 1):
        page.click("#btnRefresh")
        page.wait_for_timeout(400)

        print(f"\nPart {part_number} | attempt {attempt}/{max_attempts}")
        print("Check captcha in browser, then type it here:")
        captcha_text = input("> ").strip()
        if not captcha_text:
            print("Empty captcha input, retrying...")
            continue

        page.fill("#txtCaptcha", captcha_text)
        page.evaluate("document.querySelector('#Button3').removeAttribute('disabled')")

        try:
            with page.expect_response(
                lambda r: "application/pdf" in (r.headers.get("content-type", "").lower()),
                timeout=12000,
            ) as response_info:
                page.click("#Button3")

            response = response_info.value
            pdf_bytes = response.body()
            if not pdf_bytes:
                print("Received empty PDF response, retrying...")
                continue

            output_path = output_dir / f"part_{part_number}.pdf"
            output_path.write_bytes(pdf_bytes)
            print(f"Saved {output_path}")
            return True
        except PlaywrightTimeoutError:
            # Commonly caused by wrong captcha or changed server behavior.
            print("No PDF response captured. Captcha may be incorrect, retrying...")
            continue

    print(f"Failed to download part {part_number} after {max_attempts} attempts.")
    return False


def run(parts: Iterable[int], output_dir: Path, headless: bool) -> int:
    output_dir.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()

        try:
            setup_form(page)

            failed = []
            for part in parts:
                ok = save_pdf_for_part(page, part, output_dir)
                if not ok:
                    failed.append(part)

            if failed:
                print(f"\nCompleted with failures. Missing parts: {failed}")
                return 2

            print("\nAll requested PDFs downloaded successfully.")
            return 0
        finally:
            context.close()
            browser.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download Jharkhand electoral roll PDFs for selected district/AC/parts."
    )
    parser.add_argument("--start-part", type=int, default=43, help="Starting part number")
    parser.add_argument("--end-part", type=int, default=62, help="Ending part number")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("./pdfs"),
        help="Directory where PDFs will be saved",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run browser in headless mode (not recommended for manual captcha input)",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.start_part > args.end_part:
        print("start-part must be less than or equal to end-part", file=sys.stderr)
        return 1

    parts = range(args.start_part, args.end_part + 1)
    return run(parts, args.output_dir, args.headless)


if __name__ == "__main__":
    raise SystemExit(main())
