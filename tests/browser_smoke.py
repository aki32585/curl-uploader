from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from app.core.config import Config
from tests.live_server import live_server


def run_smoke(browser, base_url):
    page = browser.new_page(viewport={"width": 1280, "height": 840})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base_url)
    expect(
        page.get_by_role("status", name="").filter(
            has_text="共有ファイルはまだありません"
        )
    ).to_be_visible()
    page.locator("#file-picker").set_input_files(
        {"name": "共有.txt", "mimeType": "text/plain", "buffer": b"browser download"}
    )
    expect(page.locator("#upload-summary")).to_have_text("1件をアップロードしました。")
    with page.expect_download() as received:
        page.get_by_role("link", name="共有.txtをダウンロード").click()
    download = received.value
    assert download.suggested_filename == "共有.txt"
    assert download.path().read_bytes() == b"browser download"

    page.get_by_label("ファイル名", exact=True).fill("見つからない")
    page.get_by_role("button", name="検索", exact=True).click()
    expect(page.locator("#file-status")).to_contain_text(
        "検索条件に一致するファイルはありません"
    )
    page.get_by_label("ファイル名", exact=True).fill("")
    page.get_by_role("button", name="検索", exact=True).click()
    drag_data = page.evaluate_handle("""() => {
        const data = new DataTransfer();
        data.items.add(new File(["drop"], "drop-" + "a".repeat(220) + ".txt"));
        return data;
    }""")
    page.locator("#drop-zone").dispatch_event("drop", {"dataTransfer": drag_data})
    expect(page.get_by_role("link", name="ダウンロード")).to_have_count(2)

    page.get_by_role("button", name="管理設定").click()
    expect(page.get_by_label("管理者トークン")).to_be_focused()
    page.get_by_label("管理者トークン").fill("browser-test-token")
    page.get_by_role("button", name="認証する").click()
    expect(page.locator("#admin-status")).to_contain_text("管理者として認証しました")
    page.get_by_label("保存期間（時間）").fill("12")
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="変更を保存").click()
    expect(page.locator("#admin-status")).to_have_text("設定を保存しました。")
    page.get_by_role("button", name="閉じる").click()
    expect(page.get_by_role("button", name="管理設定")).to_be_focused()
    expect(page.locator("#retention")).to_have_text("12時間")

    for width in (1280, 768, 390, 320):
        page.set_viewport_size({"width": width, "height": 840})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
            width
        )
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="共有.txtを削除").click()
    expect(page.locator("#file-status")).to_contain_text("「共有.txt」を削除しました")
    page.reload()
    expect(page.get_by_role("link", name="ダウンロード")).to_have_count(1)
    expect(page.get_by_role("button", name="削除")).to_have_count(0)
    assert not errors, errors


if __name__ == "__main__":
    with (
        TemporaryDirectory(prefix="curl-uploader-browser-") as tmp,
        live_server(Config(Path(tmp), admin_token="browser-test-token")) as base_url,
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch()
        run_smoke(browser, base_url)
        browser.close()
        print("Browser smoke test passed")
