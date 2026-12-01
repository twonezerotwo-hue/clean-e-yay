"""RSS/Atom çekme ve ayrıştırma — eski Codex news/geo provider portu.

Stdlib-only (urllib + ElementTree). Her hata yutulur ve boş liste döner:
network fail asla crash etmez, mock'a asla düşülmez (DATA_POLICY).
"""
from __future__ import annotations

import hashlib
import html
import re
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final

from packages.data.providers import connector
from packages.data.providers.news import classify
from packages.data.types import NewsHeadline

TIMEOUT_SEC = 8.0
MAX_AGE_HOURS: Final[int] = 24      # taze haber kuralı (legacy parity)
MAX_PER_FEED: Final[int] = 6

FetchFn = Callable[[str], str]

# ---------------------------------------------------------------------------
# Feed tanımları — anahtar gerektirmeyen, herkese açık RSS'ler
# ---------------------------------------------------------------------------

MARKET_FEEDS: Final[tuple[dict[str, str], ...]] = (
    {"url": "https://www.cnbc.com/id/100003114/device/rss/rss.html", "source": "CNBC"},
    {"url": "https://www.cnbc.com/id/10000664/device/rss/rss.html", "source": "CNBC Economy"},
    {"url": "https://feeds.content.dowjones.io/public/rss/mw_marketpulse", "source": "MarketWatch"},
    {"url": "https://feeds.content.dowjones.io/public/rss/RSSWSJD", "source": "WSJ Markets"},
    {"url": "https://www.investing.com/rss/news_25.rss", "source": "Investing.com"},
    {"url": "https://www.investing.com/rss/news_301.rss", "source": "Investing FX"},
    {"url": "https://www.investing.com/rss/news_11.rss", "source": "Investing Emtia"},
    {"url": "https://www.coindesk.com/arc/outboundfeeds/rss/", "source": "CoinDesk"},
    {"url": "https://cointelegraph.com/rss", "source": "Cointelegraph"},
    {"url": "https://decrypt.co/feed", "source": "Decrypt"},
    {"url": "https://www.federalreserve.gov/feeds/press_all.xml", "source": "Fed Reserve"},
    {
        "url": (
            "https://news.google.com/rss/search?q=when:1d+site:reuters.com+"
            "(markets+OR+fed+OR+oil+OR+gold+OR+crypto)&hl=en-US&gl=US&ceid=US:en"
        ),
        "source": "Reuters",
    },
    # 2026-11-13 (owner "Evet, ekle ve ölç"): Bloomberg/FT artık Google News
    # sorgusundan değil yayıncının kendi akışından. Ölçüm: GN sorguları ortanca
    # 81 dk, doğrudan akışlar 5 dk gecikiyordu. GN kopyası kaldırıldı ki aynı
    # haber saatler arayla iki "bağımsız" aile gibi sayılmasın. FT World ve
    # Bloomberg Politics jeopolitik grubunda (GEO_FEEDS).
    {"url": "https://feeds.bloomberg.com/markets/news.rss", "source": "Bloomberg Markets"},
    # 2026-07-04 RSS genişletme (owner kararı — N1/kat 4): GDELT hem lokalden
    # hem AWS'ten fiilen erişilemez (429); kaybı ek doğrulanmış RSS kanalları
    # kapatır. Aşağıdakilerin HEPSİ ekleme günü canlı test edildi (repo'nun
    # kendi fetch+parse'ıyla taze başlık döndürdüler). Test edilip ELENENLER
    # (boş/404/reset döndü — DATA_POLICY, çalışmayan kaynak eklenmez):
    # Bitcoin Magazine, ForexLive, FXStreet, Kitco, ECB Press, Investing
    # Kripto (news_285), DW World.
    {"url": "https://www.theblock.co/rss.xml", "source": "The Block"},
    {"url": "https://cryptoslate.com/feed/", "source": "CryptoSlate"},
    {"url": "https://news.bitcoin.com/feed/", "source": "Bitcoin.com"},
    # Yahoo'nun eski /news/rssindex yolu 404 dönüyor. Sembol bazlı resmi RSS
    # uç noktası aynı kaynağı korur ve 404 kaynak hatasını üretmez.
    {
        "url": (
            "https://feeds.finance.yahoo.com/rss/2.0/headline?"
            "s=CL=F,GC=F,SI=F,BTC-USD&region=US&lang=en-US"
        ),
        "source": "Yahoo Finance",
    },
    {
        "url": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
        "source": "MarketWatch Top",
    },
    # XAU/XAG için değerli-metal kanalı — bugüne dek hiç yoktu (Google News
    # proxy deseni Reuters/Bloomberg girdileriyle aynı, kanıtlanmış yol).
    {
        "url": (
            "https://news.google.com/rss/search?q=when:1d+(gold+OR+silver+OR+"
            "%22precious+metals%22)&hl=en-US&gl=US&ceid=US:en"
        ),
        "source": "Gold Wire",
    },
    # 2026-07-07 Faz-A (kat 4 Haberler) — ek doğrulanmış kanallar. HEPSİ ekleme
    # günü repo'nun kendi fetch+parse'ıyla canlı test edildi, taze başlık döndürdü
    # (DATA_POLICY: çalışmayan eklenmez). 3 kripto derinliği + 1 makro/piyasa.
    {"url": "https://thedefiant.io/feed", "source": "The Defiant"},
    {"url": "https://u.today/rss", "source": "U.Today"},
    {"url": "https://cryptopotato.com/feed/", "source": "CryptoPotato"},
    {"url": "https://seekingalpha.com/market_currents.xml", "source": "Seeking Alpha"},
)

GEO_FEEDS: Final[tuple[dict[str, str], ...]] = (
    {"url": "https://feeds.bbci.co.uk/news/world/rss.xml", "source": "BBC World"},
    {"url": "https://www.aljazeera.com/xml/rss/all.xml", "source": "Al Jazeera"},
    {"url": "https://www.jpost.com/Rss/RssFeedsHeadlines.aspx", "source": "Jerusalem Post"},
    {"url": "https://www.aa.com.tr/en/rss/default?cat=world", "source": "Anadolu Agency"},
    {
        "url": (
            "https://news.google.com/rss/search?q=when:1d+(geopolitics+OR+iran+OR+"
            "israel+OR+ukraine+OR+taiwan+OR+opec+OR+election+OR+senate+OR+"
            "congress+OR+war+OR+peace+OR+ceasefire)&hl=en-US&gl=US&ceid=US:en"
        ),
        "source": "World Wire",
    },
    # 2026-07-04 RSS genişletme (owner kararı — N1/kat 4, üstteki not).
    {"url": "https://www.theguardian.com/world/rss", "source": "Guardian World"},
    {"url": "https://www.france24.com/en/rss", "source": "France24"},
    # 2026-11-13 doğrudan yayıncı akışları (owner "Evet, ekle ve ölç"): jeopolitik
    # haber neredeyse yalnız Google News sorgularından geliyordu (ortanca 81 dk).
    # Hepsi ekleme günü repo'nun kendi fetch+parse'ıyla canlı test edildi; 403
    # dönen Times of Israel, Mining.com, War.gov ve tarihsiz başlık veren Sky
    # News, Middle East Eye eklenmedi.
    {"url": "https://feeds.bloomberg.com/politics/news.rss", "source": "Bloomberg Politics"},
    {"url": "https://www.ft.com/world?format=rss", "source": "FT World"},
    {"url": "https://www.cnbc.com/id/100727362/device/rss/rss.html", "source": "CNBC World"},
    {"url": "https://rss.nytimes.com/services/xml/rss/nyt/World.xml", "source": "NYT World"},
    # Foreign-affairs coverage: broad world feeds can miss a same-day official
    # statement when it is syndicated under a market headline.  These are
    # Google News transport buckets, not independent publishers; provenance
    # collapses them into their own query families and the UI labels them by
    # focus country.  They are read-only evidence and never bypass RiskGate.
    {
        "url": (
            "https://news.google.com/rss/search?q=when:1d+(Trump+OR+%22White+House%22+OR+"
            "%22State+Department%22+OR+Pentagon+OR+Congress)+(Iran+OR+China+OR+Russia+"
            "OR+Israel+OR+sanctions+OR+tariffs+OR+military)&hl=en-US&gl=US&ceid=US:en"
        ),
        "source": "US Foreign Affairs",
    },
    {
        "url": (
            "https://news.google.com/rss/search?q=when:1d+(Iran+OR+Tehran+OR+IRGC+OR+"
            "Khamenei+OR+Hormuz)+(US+OR+Israel+OR+sanctions+OR+nuclear+OR+ceasefire+"
            "OR+shipping)&hl=en-US&gl=US&ceid=US:en"
        ),
        "source": "Iran Foreign Affairs",
    },
    {
        "url": (
            "https://news.google.com/rss/search?q=when:1d+(China+OR+Beijing+OR+Xi+OR+"
            "Taiwan+OR+PLA)+(US+OR+trade+OR+sanctions+OR+export+OR+%22South+China+Sea%22+"
            "OR+military)&hl=en-US&gl=US&ceid=US:en"
        ),
        "source": "China Foreign Affairs",
    },
    {
        "url": (
            "https://news.google.com/rss/search?q=when:1d+(Russia+OR+Moscow+OR+Putin+OR+"
            "Kremlin+OR+Ukraine)+(US+OR+NATO+OR+sanctions+OR+energy+OR+peace+OR+military)"
            "&hl=en-US&gl=US&ceid=US:en"
        ),
        "source": "Russia Foreign Affairs",
    },
    {
        "url": (
            "https://news.google.com/rss/search?q=when:1d+(Israel+OR+Netanyahu+OR+IDF+OR+"
            "Gaza+OR+Hezbollah)+(Iran+OR+US+OR+ceasefire+OR+sanctions+OR+military+OR+"
            "Lebanon)&hl=en-US&gl=US&ceid=US:en"
        ),
        "source": "Israel Foreign Affairs",
    },
)

_MARKET_URLS: Final[frozenset[str]] = frozenset(f["url"] for f in MARKET_FEEDS)
_GEO_URLS: Final[frozenset[str]] = frozenset(f["url"] for f in GEO_FEEDS)

FOREIGN_AFFAIRS_FEED_SOURCES: Final[frozenset[str]] = frozenset({
    "US Foreign Affairs",
    "Iran Foreign Affairs",
    "China Foreign Affairs",
    "Russia Foreign Affairs",
    "Israel Foreign Affairs",
})


def default_fetch(url: str) -> str:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "clean-e-yay/2.0 (paper-safe news reader)"},
    )
    with connector.urlopen(req, timeout=TIMEOUT_SEC) as resp:
        return resp.read().decode("utf-8", errors="replace")


# B4 — ham feed GÖVDESİ (URL-bazlı) önbelleği. Tick (news.list_headlines) ve
# haber keşfi (discovery.news_discovery) aynı RSS kaynaklarını ayrı ayrı
# çekiyordu; aynı URL kısa TTL içinde bir kez indirilmişse yeniden indirilmez
# (tick ~120 sn'de bir tazelediği için keşfin 15 dk'lık turu genelde önbellek
# vurur → mükerrer ağ isteği kalkar). Yalnız VARSAYILAN ağ yolu önbelleklenir;
# enjekte edilen `fetch_fn` (testler) etkilenmez.
_FEED_CACHE_TTL_SEC = 120.0
# Google News arama akışları zaten son 1 günü kapsar; 2 dakikada bir sorgulamak
# Google'ın engelleme riskini büyütür, yeni başlık kazandırmaz (2026-10-30).
_GOOGLE_NEWS_TTL_SEC = 600.0
_FEED_CACHE: dict[str, tuple[float, str]] = {}
_FEED_CACHE_LOCK = threading.Lock()


def reset_cache() -> None:
    """Feed önbelleğini boşalt (test izolasyonu / manuel yenileme)."""
    with _FEED_CACHE_LOCK:
        _FEED_CACHE.clear()


def _feed_ttl(url: str) -> float:
    return _GOOGLE_NEWS_TTL_SEC if "news.google.com/" in url else _FEED_CACHE_TTL_SEC


def _cached_fetch(url: str) -> str:
    now = time.monotonic()
    with _FEED_CACHE_LOCK:
        hit = _FEED_CACHE.get(url)
        if hit is not None and (now - hit[0]) < _feed_ttl(url):
            return hit[1]
    text = default_fetch(url)
    with _FEED_CACHE_LOCK:
        _FEED_CACHE[url] = (now, text)
    return text


# ---------------------------------------------------------------------------
# Tarih ayrıştırma — RFC-2822 + ISO-8601 + yaygın varyantlar
# ---------------------------------------------------------------------------

def parse_pub_date(raw: str) -> datetime | None:
    if not raw:
        return None
    raw = raw.strip()

    try:
        from email.utils import parsedate_to_datetime

        dt = parsedate_to_datetime(raw)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.astimezone(UTC)
    except Exception:
        pass

    iso_try = raw.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso_try)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except ValueError:
        pass

    for fmt in (
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%d %H:%M:%S",
        "%a, %d %b %Y %H:%M:%S %Z",
        "%a, %d %b %Y %H:%M:%S",
        "%d %b %Y %H:%M:%S %z",
    ):
        try:
            dt = datetime.strptime(raw, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.astimezone(UTC)
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------------------
# Feed ayrıştırma
# ---------------------------------------------------------------------------

_NS = {"atom": "http://www.w3.org/2005/Atom"}
_DATE_TAGS = (
    "pubDate",
    "atom:published",
    "atom:updated",
    "published",
    "{http://purl.org/dc/elements/1.1/}date",
    "updated",
)


def _summary_text(item: ET.Element) -> str | None:
    """RSS/Atom açıklamasını sınırlı, HTML'siz makale özeti olarak döndür."""
    candidates = [
        item.find("description"),
        item.find("summary"),
        item.find("atom:summary", _NS),
        item.find("{http://purl.org/rss/1.0/modules/content/}encoded"),
    ]
    for element in candidates:
        if element is None:
            continue
        raw = "".join(element.itertext()).strip()
        clean = html.unescape(re.sub(r"<[^>]+>", " ", raw))
        clean = re.sub(r"\s+", " ", clean).strip()
        if len(clean) >= 80:
            return clean[:2_000]
    return None


def _asset_impact(title: str, summary: str | None, sentiment) -> dict[str, float]:
    """Başlıktan varlık etkisi; özet yalnız gümüşün borsa kodu için ek kanıt.

    Akış başlığı çoğu zaman kodu atlar, sınırlı RSS özeti taşır ("SI=F is
    rallying"). Özetin geri kalanı eşlemeye girmez (geçerken anılan varlık
    sahte etki üretmesin).
    """
    impact = classify.classify_asset_impact(title, sentiment)
    if summary and "XAGUSD" not in impact and len(impact) < 4:
        move = classify.silver_ticker_move(summary)
        if move is not None:
            impact = {**impact, "XAGUSD": move}
    return impact


def parse_feed(
    xml_text: str,
    source: str,
    *,
    geo: bool = False,
    now: datetime | None = None,
    max_items: int = MAX_PER_FEED,
) -> list[NewsHeadline]:
    """Tek feed'in XML'ini NewsHeadline listesine çevirir.

    Tarihsiz veya 24 saatten eski item'lar atılır (legacy "şimdiki zaman
    yalanı" bug fix'i korunur). Geo feed'lerde bölge tespit edilemeyen
    item'lar elenir.
    """
    out: list[NewsHeadline] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out

    items = root.findall(".//item") or root.findall(".//atom:entry", _NS)
    now_utc = now or datetime.now(UTC)
    raw_items: list[tuple[datetime, NewsHeadline]] = []

    for item in items[:25]:
        # RSS'te etiketler namespaceless; Atom'da title/link çoğunlukla
        # `atom:` namespace'iyle gelir. Önce RSS biçimini, yoksa Atom'u oku.
        title_el = item.find("title")
        if title_el is None:
            title_el = item.find("atom:title", _NS)
        title = (title_el.text or "").strip() if title_el is not None else ""
        if not title or classify.is_irrelevant(title):
            continue

        link_el = item.find("link")
        if link_el is None:
            # Bir Atom entry'sinde birden fazla link olabilir; haberin asıl
            # sayfasını gösteren alternate linki tercih et.
            atom_links = item.findall("atom:link", _NS)
            link_el = next(
                (candidate for candidate in atom_links
                 if candidate.get("rel", "alternate") == "alternate"),
                atom_links[0] if atom_links else None,
            )
        url = ""
        if link_el is not None:
            url = (link_el.text or link_el.get("href", "") or "").strip()

        pub_el = None
        for tag in _DATE_TAGS:
            candidate = item.find(tag, _NS) if ":" in tag else item.find(tag)
            if candidate is not None:
                pub_el = candidate
                break
        raw_date = (pub_el.text or "").strip() if pub_el is not None else ""
        pub_dt = parse_pub_date(raw_date)
        if pub_dt is None:
            continue
        age_h = (now_utc - pub_dt).total_seconds() / 3600
        if age_h > MAX_AGE_HOURS or age_h < -1:
            continue

        region = classify.detect_region(title)
        if geo and region is None:
            continue
        article_summary = _summary_text(item)
        sentiment = classify.classify_sentiment(title)
        hid = hashlib.sha1(f"{source}|{title}".encode()).hexdigest()[:12]
        raw_items.append(
            (
                pub_dt,
                NewsHeadline(
                    id=hid,
                    source=source,
                    region=region,
                    ts=pub_dt,
                    title=title,
                    article_summary=article_summary,
                    sentiment=sentiment,
                    asset_impact=_asset_impact(title, article_summary, sentiment),
                    url=url or None,
                    verified=True,
                    freshness=classify.freshness_of(pub_dt, now_utc),
                ),
            )
        )

    raw_items.sort(key=lambda x: x[0], reverse=True)
    return [h for _, h in raw_items[:max_items]]


def fetch_feed_group(
    feeds: tuple[dict[str, str], ...],
    *,
    geo: bool = False,
    fetch_fn: FetchFn | None = None,
    max_items: int = MAX_PER_FEED,
) -> tuple[list[NewsHeadline], int, str | None]:
    """Feed grubunu paralel çeker. Döner: (headlines, ok_feed_count, last_error)."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    fetch = fetch_fn if fetch_fn is not None else _cached_fetch
    headlines: list[NewsHeadline] = []
    ok = 0
    last_error: str | None = None

    def _one(feed: dict[str, str]) -> tuple[list[NewsHeadline], str | None]:
        try:
            xml_text = fetch(feed["url"])
            parsed = parse_feed(xml_text, feed["source"], geo=geo, max_items=max_items)
        except Exception as exc:
            return [], f"{feed['source']}: {str(exc)[:120]}"
        if fetch_fn is None:
            # Gecikme ölçümü: başlığın sistemce ilk görüldüğü an (salt gözlem, karara girmez).
            # Açılış anahtarı akış + derinlik + süzgeç: tick en yeni 6'yı, haber keşfi 15'i
            # süzgeçsiz okur; keşfin ilk turu 7–15. sıradaki ESKİ başlıkları "yeni" sanmasın.
            # Grup, çağıran yoldan değil akışın listesinden gelir.
            from packages.data.providers.news import first_seen

            url = feed["url"]
            group = "geo" if url in _GEO_URLS else "market" if url in _MARKET_URLS else "topic"
            first_seen.record(f"{url}|{max_items}|{int(geo)}", parsed, group=group)
        return parsed, None

    # 2026-07-04: 6 → 10 worker. Market grubu 19 feed'e çıktı; 6 worker'la
    # soğuk yenileme 4 tur sürer (yavaş feed başına 8s'e kadar) — 10 worker
    # 2 turda bitirir, S1 hız kazanımı (kat 14) feed genişlemesiyle erimez.
    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = [pool.submit(_one, f) for f in feeds]
        for fut in as_completed(futures):
            parsed, err = fut.result()
            if err is not None:
                last_error = err
            elif parsed:
                ok += 1
            headlines.extend(parsed)

    return headlines, ok, last_error
