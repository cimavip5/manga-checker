import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import register
import update


SERIES = {"id": "123", "name": "サンプル漫画"}
PRODUCT_PATH = "/de00000000-0000-0000-0000-000000000001/"
PRODUCT_URL = update.BASE + PRODUCT_PATH
COVER_URL = "https://example.com/cover.jpg"


def response(html):
    return Mock(content=('<meta charset="UTF-8">' + html).encode("utf-8"))


class BookWalkerTests(unittest.TestCase):
    def test_registration_and_preorder_use_current_product_links(self):
        listing = response(f"""
            <title>サンプル漫画 (マンガ（漫画）)</title>
            <div id="js-list-main-content">
                <a class="t-o-heading-book-title__link" href="{PRODUCT_PATH}?ref=list">サンプル漫画 XV</a>
                <a class="t-o-heading-book-title__link" href="{PRODUCT_PATH}">無料お試し サンプル漫画 99</a>
                <a class="t-o-heading-book-title__link" href="https://example.com{PRODUCT_PATH}">サンプル漫画 100</a>
            </div>
        """)
        detail = response(f"""
            <meta property="og:image" content="{COVER_URL}">
            <p class="t-c-product-main-action__price-date --release">
                <time datetime="2026-12-11 00:00">2026/12/11(金)</time> 配信予定
            </p>
        """)
        with patch.object(update.session, "get", side_effect=[listing, listing, detail]) as get:
            self.assertEqual(register.fetch_series_name(SERIES["id"]), SERIES["name"])
            result = update.fetch(SERIES)
        get.assert_called_with(PRODUCT_URL, timeout=30)
        self.assertEqual(result, {
            **SERIES, "volume": 15, "title": "サンプル漫画 XV",
            "release_date": "2026-12-11", "url": PRODUCT_URL,
            "cover_url": COVER_URL, "status": "ok",
        })

    def test_legacy_list_and_released_product(self):
        listing = response(f"""
            <ul><li class="m-tile"><p class="m-book-item__title">
                <a href="{PRODUCT_PATH}">サンプル漫画（２）</a>
            </p></li></ul>
        """)
        detail = response(f"""
            <meta property="og:image" content="{COVER_URL}">
            <dl><dt>配信開始日</dt><dd>2026/10/6</dd></dl>
        """)
        with patch.object(update.session, "get", side_effect=[listing, detail]):
            result = update.fetch(SERIES)
        self.assertEqual((result["status"], result["volume"], result["release_date"]),
                         ("ok", 2, "2026-10-06"))

    def test_all_failed_refresh_leaves_saved_data_intact(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "series.json").write_text(json.dumps([SERIES]), encoding="utf-8")
            data = root / "data.json"
            saved = json.dumps({"updated_at": "previous", "books": [{**SERIES, "volume": 2}]}).encode()
            data.write_bytes(saved)
            with patch.object(update, "ROOT", root), patch.object(
                update.session, "get", return_value=response("<p>商品を取得できません</p>")
            ):
                with self.assertRaisesRegex(SystemExit, "すべて失敗"):
                    update.main()
            self.assertEqual(data.read_bytes(), saved)
