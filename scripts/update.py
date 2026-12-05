import argparse
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://bookwalker.jp"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; PersonalMangaReleaseChecker/1.0)"}
session = requests.Session()
session.headers.update(HEADERS)


def get_html(url):
    response = session.get(url, timeout=30)
    response.raise_for_status()
    return BeautifulSoup(response.content, "html.parser")


def volume_number(title):
    # Normalize full-width numerals and distinguish numbered volumes from extras.
    import unicodedata
    normalized = unicodedata.normalize("NFKC", title)
    patterns = [
        r"\((\d+)\)\s*(?:\[[^\]]*\])?\s*$",
        r"[【\[]\s*(\d+)\s*[】\]]\s*(?:【[^】]*】)?\s*$",
        r"(\d+)\s*[】\]]\s*$",
        r"(?<!\d)(\d+)\s*[」』]\s*(?:【[^】]*】)?\s*$",
        r"(?:第)?(\d+)\s*巻\s*(?:【[^】]*】)?\s*$",
        r"(?:第)?(\d+)\s*話\s*$",
        # Volume appears before a wave-dash subtitle, e.g. "Title 8 ～subtitle～".
        r"(?<!\S)(\d{1,3})\s*[～?~][^～?~]+[～?~]\s*(?:【[^】]*】)?\s*$",
        r"(?<!\d)(\d+)\s*(?:【[^】]*】)?\s*$",
    ]
    for pattern in patterns:
        match = re.search(pattern, normalized)
        if match:
            return int(match.group(1))

    # Some series use Roman numerals for volume numbers (e.g. パラディンXV).
    # Match only at a token boundary and validate canonical numeral spelling so
    # ordinary Latin title words cannot accidentally become volume numbers.
    roman_match = re.search(
        r"(?<![A-Za-z0-9])([IVXLCDM]+)\s*(?:巻)?\s*(?:【[^】]*】)?\s*$",
        normalized,
    )
    if not roman_match:
        return None
    roman = roman_match.group(1)
    if not re.fullmatch(
        r"M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})",
        roman,
    ):
        return None
    values = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
    return sum(
        -values[ch] if i + 1 < len(roman) and values[ch] < values[roman[i + 1]] else values[ch]
        for i, ch in enumerate(roman)
    )


def release_date(soup):
    for label in soup.select("dt"):
        if "配信開始日" in label.get_text(" ", strip=True):
            value = label.find_next_sibling("dd")
            if value:
                match = re.search(r"(20\d{2})\s*[/-]\s*(\d{1,2})\s*[/-]\s*(\d{1,2})", value.get_text(" ", strip=True))
                if match:
                    return f"{int(match.group(1)):04d}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"

    # The new pre-order product panel also carries a machine-readable date.
    scheduled = soup.select_one(".t-c-product-main-action__price-date.--release time[datetime]")
    if scheduled:
        date = scheduled["datetime"].partition(" ")[0]
        if re.fullmatch(r"20\d{2}-\d{2}-\d{2}", date):
            return date

    # Older pre-order pages show "2026/12/10(木) 配信予定" in the product text.
    text = soup.get_text(" ", strip=True)
    match = re.search(
        r"(20\d{2})\s*[/-]\s*(\d{1,2})\s*[/-]\s*(\d{1,2})\s*(?:\([^)]*\))?\s*配信予定",
        text,
    )
    if match:
        return f"{int(match.group(1)):04d}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"
    return None


def cover_image_url(soup):
    """Find the product's cover image URL from its social image metadata."""
    for selector, attribute in (
        ('meta[property="og:image"]', "content"),
        ('meta[name="twitter:image"]', "content"),
        ('link[rel="image_src"]', "href"),
    ):
        element = soup.select_one(selector)
        if not element:
            continue
        raw = (element.get(attribute) or "").strip()
        if not raw:
            continue
        url = urljoin(BASE, raw)
        parsed = urlparse(url)
        if parsed.scheme == "https" and parsed.netloc:
            return url
    return None


def series_products(soup):
    """Read product links from the series results, including the former layout."""
    anchors = soup.select("#js-list-main-content a.t-o-heading-book-title__link")
    if not anchors:
        anchors = soup.select("li.m-tile .m-book-item__title a")
    for anchor in anchors:
        href = anchor.get("href")
        title = anchor.get_text(" ", strip=True)
        if not href or not title:
            continue
        url = urlparse(urljoin(BASE, href))
        if url.scheme == "https" and url.netloc == "bookwalker.jp" and re.fullmatch(
            r"/de[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/?", url.path
        ):
            yield title, f"{BASE}{url.path.rstrip('/')}/"


def fetch(series):
    sid = str(series["id"])
    result = {"id": sid, "name": series["name"], "volume": None,
              "title": None, "release_date": None, "url": None, "cover_url": None, "status": "error"}
    try:
        soup = get_html(f"{BASE}/series/{sid}/list/")
        candidates = []
        products = list(series_products(soup))
        for title, url in products:
            if "無料お試し" in title or "試し読み" in title:
                continue
            number = volume_number(title)
            if number is not None:
                candidates.append((number, title, url))
        if not candidates:
            examples = [title[:160] for title, _ in products[:5]]
            raise ValueError("巻数を判定できる商品がありません。候補例: " + repr(examples))
        number, title, url = max(candidates, key=lambda item: item[0])
        result.update(volume=number, title=title, url=url)
        detail = get_html(url)
        result["cover_url"] = cover_image_url(detail)
        result["release_date"] = release_date(detail)
        if not result["release_date"]:
            result.update(status="date_missing", error="配信開始日を取得できませんでした")
        elif not result["cover_url"]:
            raise ValueError("表紙を取得できませんでした")
        else:
            result["status"] = "ok"
    except Exception as exc:
        result["status"] = "error"
        result["error"] = str(exc)
    return result


def main(new_only=False):
    """Refresh all series on schedule, or fetch just missing IDs after registration."""
    series = json.loads((ROOT / "series.json").read_text(encoding="utf-8"))
    prior_path = ROOT / "data.json"
    prior = json.loads(prior_path.read_text(encoding="utf-8")) if prior_path.exists() else {}
    old = {str(x["id"]): x for x in prior.get("books", [])}

    books = []
    checked = 0
    succeeded = 0
    for item in series:
        sid = str(item["id"])
        if new_only and sid in old:
            # Keep the existing cover, release date and status without a network request.
            books.append(old[sid])
            continue

        if checked:
            time.sleep(1)
        current = fetch(item)
        if current["status"] == "ok":
            succeeded += 1
        elif sid in old:
            previous = old[sid]
            for field in ("volume", "title", "release_date", "url", "cover_url"):
                current[field] = previous.get(field)
            current["status"] = "stale"
        books.append(current)
        checked += 1

    if checked and not succeeded:
        raise SystemExit(f"新刊取得: 対象{checked}作品がすべて失敗（data.json変更なし）")

    # Ownership-only changes do not modify latest-release data or trigger a new
    # data.json commit. Removed IDs are pruned even when no requests are made.
    if new_only and checked == 0 and books == prior.get("books", []):
        print("新規シリーズなし: BOOK☆WALKERへの問い合わせ0件（data.json変更なし）")
        return

    output = {**prior, "updated_at": datetime.now(timezone.utc).isoformat(), "books": books}
    prior_path.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"新刊取得: {succeeded}件成功 / {checked - succeeded}件失敗 / 登録: {len(series)}作品 / モード: {'新規のみ' if new_only else '全件'}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Refresh manga release data.")
    parser.add_argument(
        "--new-only", action="store_true",
        help="Fetch only IDs missing from data.json; preserve existing records.",
    )
    main(new_only=parser.parse_args().new_only)
