"""Loopback-only Playwright acceptance scenario. Start the demo first."""
import argparse
from pathlib import Path
from playwright.sync_api import sync_playwright, expect


def run(port, output, recording, width):
    url = f"http://127.0.0.1:{port}"
    unexpected, errors = [], []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        size = {"width": width, "height": 900 if width > 1300 else 768}
        options = dict(record_video_dir=recording, record_video_size=size) if recording else {}
        context = browser.new_context(viewport=size, **options)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("dialog", lambda d: d.accept())

        def route(request):
            if request.request.url.startswith(url+"/"):
                request.continue_()
            else:
                unexpected.append(request.request.resource_type)
                request.abort()

        context.route("**/*", route)

        def button(name):
            return page.get_by_role("button", name=name, exact=True).first

        def shot(name):
            assert not errors, errors
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if output:
                page.screenshot(path=output / (name+".png"), animations="disabled")
            if recording:
                page.wait_for_timeout(3100)

        page.goto(url)
        expect(button("Senior Data Engineer")).to_be_visible()
        shot("overview")
        button("Vacancies").click()
        page.locator("#decision").select_option("suitable")
        expect(page.locator(".pagination")).to_contain_text("of 33")
        shot("vacancies")
        button("Senior Data Engineer").click()
        expect(page.locator("#viewer")).to_contain_text("Aster Quarry")
        shot("details")
        button("Original post").click()
        expect(page.locator("#viewer")).to_contain_text("What you bring")
        button("Resume").click()
        expect(page.locator(".paper")).to_contain_text("Lakeglass Studio")
        shot("resume")
        button("Cover letter").click()
        expect(page.locator(".paper")).to_contain_text("Dear Aster Quarry")
        shot("letter")
        button("Close").click()
        button("Sources").click()
        expect(page.locator("tbody tr")).to_have_count(6)
        shot("sources")
        button("Overlap").click()
        expect(page.locator(".matrix button")).to_have_count(30)
        shot("overlap")
        button("Processing").click()
        expect(page.locator("tbody tr")).to_have_count(8)
        if recording:
            page.wait_for_timeout(1800)
            video = page.video
        if output:
            page.screenshot(path=output / "processing.png")
        if not recording:
            button("Vacancies").click()
            button("Senior Data Engineer").click()
            page.get_by_label("Notes").fill("<b>plain text</b>")
            page.get_by_label("Change status").select_option("Shortlisted")
            button("Save review").click()
            expect(page.locator("tbody")).to_contain_text("Shortlisted")
            button("Columns").click()
            page.get_by_label("Compensation",exact=True).check()
            button("Done").click()
            expect(page.locator("thead")).to_contain_text("Compensation")
            with page.expect_navigation():
                page.locator("#reset").click()
            expect(button("Senior Data Engineer")).to_be_visible()
            button("Senior Data Engineer").click()
            expect(page.get_by_label("Notes")).to_have_value("")
            expect(page.get_by_label("Change status")).to_have_value("New")
        assert not errors and not unexpected, (errors, unexpected)
        context.close()
        if recording:
            print(video.path().name)
        browser.close()
    print("PASS", width, "no external browser requests or page exceptions")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--recording", type=Path)
    args = parser.parse_args()
    run(args.port, args.output, args.recording, args.width)
