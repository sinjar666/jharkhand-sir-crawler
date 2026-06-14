#!/usr/bin/env python3
import argparse
import re
import sys
import time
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


def ensure_part_options_loaded(page, timeout_ms: int = 15000) -> None:
    page.wait_for_selector("#ddlPart")

    def has_part_numbers() -> bool:
        option_count = page.locator("#ddlPart option").count()
        if option_count <= 1:
            return False
        labels = page.locator("#ddlPart option").all_inner_texts()
        numeric = [normalize_space(x) for x in labels if normalize_space(x).isdigit()]
        return len(numeric) > 0

    if has_part_numbers():
        return

    # Re-apply dependent selections in case postback state reset collapsed options.
    select_by_visible_text(page, "#ddlDistrict", "14-East Singhbhum")
    page.wait_for_load_state("networkidle")
    select_by_visible_text(page, "#ddlAC", "49-Jamshedpur West")
    page.wait_for_load_state("networkidle")

    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        if has_part_numbers():
            return
        page.wait_for_timeout(250)

    labels = [normalize_space(x) for x in page.locator("#ddlPart option").all_inner_texts()]
    raise RuntimeError(f"Part options did not load. Current options: {labels}")


def submit_and_capture_pdf(page, output_path: Path, timeout_ms: int = 10000) -> bool:
    captured = {"download": None, "response": None, "popup": None}

    def on_download(download):
        if captured["download"] is None:
            captured["download"] = download

    def on_response(response):
        if captured["response"] is not None:
            return
        content_type = (response.headers.get("content-type", "") or "").lower()
        if "application/pdf" in content_type:
            captured["response"] = response

    def on_popup(popup):
        if captured["popup"] is None:
            captured["popup"] = popup

    page.on("download", on_download)
    page.on("response", on_response)
    page.on("popup", on_popup)

    try:
        page.click("#Button3", timeout=5000)

        deadline = time.monotonic() + (timeout_ms / 1000.0)
        while time.monotonic() < deadline:
            if captured["download"] is not None:
                captured["download"].save_as(str(output_path))
                return True

            if captured["response"] is not None:
                pdf_bytes = captured["response"].body()
                if pdf_bytes:
                    output_path.write_bytes(pdf_bytes)
                    return True

            if captured["popup"] is not None:
                popup = captured["popup"]
                captured["popup"] = None
                try:
                    popup.wait_for_load_state("domcontentloaded", timeout=3000)
                    popup_url = popup.url
                    if popup_url:
                        popup_response = page.context.request.get(popup_url, timeout=7000)
                        content_type = (
                            popup_response.headers.get("content-type", "") or ""
                        ).lower()
                        if popup_response.ok and "application/pdf" in content_type:
                            output_path.write_bytes(popup_response.body())
                            popup.close()
                            return True
                finally:
                    if not popup.is_closed():
                        popup.close()

            page.wait_for_timeout(200)

        return False
    finally:
        page.remove_listener("download", on_download)
        page.remove_listener("response", on_response)
        page.remove_listener("popup", on_popup)


def setup_form(page) -> None:
    page.goto(URL, wait_until="domcontentloaded")

    select_by_visible_text(page, "#ddlRollType", "Electoral Roll 2003")
    page.wait_for_timeout(500)

    select_by_visible_text(page, "#ddlDistrict", "14-East Singhbhum")
    page.wait_for_load_state("networkidle")

    select_by_visible_text(page, "#ddlAC", "49-Jamshedpur West")
    page.wait_for_load_state("networkidle")


def save_pdf_for_part(page, part_number: int, output_dir: Path, max_attempts: int = 10) -> bool:
    for attempt in range(1, max_attempts + 1):
        # Re-select part on every attempt because server postbacks can reset it.
        ensure_part_options_loaded(page)
        select_by_visible_text(page, "#ddlPart", str(part_number))
        page.wait_for_timeout(350)

        # Refresh captcha after part selection, as requested.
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
        output_path = output_dir / f"part_{part_number}.pdf"

        print("Submitting captcha and waiting for PDF...")
        try:
            captured = submit_and_capture_pdf(page, output_path, timeout_ms=10000)
            if not captured:
                print("No PDF captured from submit action, retrying...")
                continue
            print(f"Saved {output_path}")
            return True
        except PlaywrightTimeoutError:
            print("Submit action timed out, retrying...")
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
    parser.add_argument("--start-part", type=int, default=1, help="Starting part number")
    parser.add_argument("--end-part", type=int, default=269, help="Ending part number")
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
