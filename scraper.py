# -*- coding: utf-8 -*-
import re
import urllib.parse
from typing import Optional, List, Dict, Set

try:
    import requests
    from bs4 import BeautifulSoup
    WEBLIBS_AVAILABLE = True
except ImportError:
    requests = None
    BeautifulSoup = None
    WEBLIBS_AVAILABLE = False

# Závislé pomocné funkce přesunuté z KNIHY.py
def dedup_authors(authors: str) -> str:
    """Odstraní duplicitní autory a šumy typu „a kol."."""
    if not authors:
        return ""

    # Rozdělí autory podle běžných oddělovačů a odstraní "a kol."
    separators = r"[,;&/|]|(?:\s+a\s+kol\.?)"
    parts = re.split(separators, authors, flags=re.IGNORECASE)

    # Vyčistí a normalizuje jména autorů
    cleaned_authors = [re.sub(r"\s+", " ", p).strip() for p in parts if p and p.strip()]

    # Odstraní duplicity při zachování pořadí
    unique_authors = list(dict.fromkeys(cleaned_authors))

    return "; ".join(unique_authors)


def normalize_series_index(val: str) -> str:
    raw = (val or "").strip()
    if not raw:
        return ""
    raw = raw.replace(",", ".")
    try:
        num = float(raw)
    except ValueError:
        return ""
    if num.is_integer():
        return str(int(num))
    text = f"{num:.3f}".rstrip("0").rstrip(".")
    return text


def clean_metadata_fields(md: Dict[str, str]) -> Dict[str, str]:
    cleaned: Dict[str, str] = {}
    for key, val in md.items():
        if isinstance(val, str):
            cleaned[key] = val.strip()
        else:
            cleaned[key] = val
    if cleaned.get("authors"):
        cleaned["authors"] = dedup_authors(cleaned["authors"])
    if cleaned.get("isbn"):
        cleaned["isbn"] = cleaned["isbn"].replace(" ", "").replace("-", "")
    if cleaned.get("series"):
        cleaned["series"] = re.sub(r"#\s*\d+", "", cleaned["series"]).strip(" -;")
    if "series index" in cleaned:
        normalized_idx = normalize_series_index(cleaned.get("series index", ""))
        if normalized_idx:
            cleaned["series index"] = normalized_idx
        else:
            cleaned.pop("series index", None)
    if not cleaned.get("series"):
        cleaned.pop("series index", None)
    return cleaned


class DatabazeKnihScraper:
    BASE_URL = "https://www.databazeknih.cz"
    SEARCH_URL = f"{BASE_URL}/search"
    HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; epub-studio/1.0)"}
    WEB_TIMEOUT = 10

    def _find_detail_url(self, node) -> Optional[str]:
        if not node:
            return None
        href = None
        if getattr(node, "name", "") == "a" and node.get("href"):
            href = node.get("href")
        if not href and hasattr(node, "find"):
            link = node.find("a", href=re.compile(r"/(book|kniha|knihy|prehled-knihy)/"))
            if link and link.get("href"):
                href = link.get("href")
        if href:
            return urllib.parse.urljoin(self.BASE_URL, href)
        return None

    def fetch_by_isbn(self, isbn: str) -> Dict[str, str]:
        if not WEBLIBS_AVAILABLE or not isbn:
            return {}
        try:
            params = {"q": isbn}
            resp = requests.get(self.SEARCH_URL, headers=self.HEADERS, params=params, timeout=self.WEB_TIMEOUT)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")

            selectors = [".book-list-item", ".bok", ".book-info", ".search-result", ".book"]
            candidate = next((soup.select_one(s) for s in selectors if soup.select_one(s)), None)

            if candidate:
                return self._extract_from_candidate(candidate)

            detail_url = self._find_detail_url(soup)
            if detail_url:
                return self.fetch_detail(detail_url)

            return {}
        except requests.RequestException:
            return {}

    def fetch_candidates_by_title(self, title: str, limit: int = 12) -> List[Dict[str, str]]:
        if not WEBLIBS_AVAILABLE or not title:
            return []
        try:
            params = {"q": title}
            resp = requests.get(self.SEARCH_URL, headers=self.HEADERS, params=params, timeout=self.WEB_TIMEOUT)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")

            selectors = ["p.new", ".book-list-item", ".bok", ".search-result", ".book"]
            nodes = [node for s in selectors for node in soup.select(s)]
            if not nodes:
                nodes = soup.find_all("a", href=re.compile(r"/(book|kniha|knihy|prehled-knihy)/"))

            seen: Set[str] = set()
            results: List[Dict[str, str]] = []
            for node in nodes:
                meta = self._extract_from_candidate(node)
                detail_url = self._find_detail_url(node)
                if detail_url:
                    meta.setdefault("detail_url", detail_url)

                if not meta.get("title") and detail_url:
                    detail_data = self.fetch_detail(detail_url)
                    meta.update({k: v for k, v in detail_data.items() if k not in meta})

                meta = _clean_metadata_fields(meta)
                if not meta.get("title"):
                    continue

                key = f"{meta.get('title','').lower()}|{meta.get('authors','').lower()}"
                if key in seen:
                    continue
                seen.add(key)
                results.append(meta)
                if len(results) >= limit:
                    break
            return results
        except requests.RequestException:
            return []

    def fetch_detail(self, detail_url: str) -> Dict[str, str]:
        if not WEBLIBS_AVAILABLE:
            return {}
        try:
            resp = requests.get(detail_url, headers=self.HEADERS, timeout=self.WEB_TIMEOUT)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")
            return self._parse_detail_page(soup)
        except requests.RequestException:
            return {}

    def _parse_detail_page(self, soup: "BeautifulSoup") -> Dict[str, str]:
        result = {
            "title": self._parse_title(soup),
            "authors": self._parse_authors(soup),
            **self._parse_series(soup),
            "isbn": self._parse_isbn(soup),
        }
        return {k: v for k, v in result.items() if v}

    def _clean_dbk_title(self, raw: str) -> str:
        raw = raw or ""
        junk = [
            "Číst", "Chci si koupit", "Nedočtené", "Čtenářská výzva",
            "Vytvořit vlastní seznam", "Koupit", "Koupit eknihu", "Antikvariát",
        ]
        for token in junk:
            raw = re.sub(rf"\b{re.escape(token)}\b", " ", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s+\|\s*Datab[aá]ze\s*knih.*$", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"[#]{1,2}\s*\d+", " ", raw)
        raw = re.sub(r"\s+", " ", raw).strip(" -\u2013\u2014")
        if " - " in raw:
            parts = [p.strip(" -") for p in raw.split(" - ") if p.strip(" -")]
            if len(parts) >= 2:
                return next((p for p in parts if not re.search(r"#\d", p)), parts[0])
        return raw

    def _parse_title(self, soup: "BeautifulSoup") -> str:
        title_candidates = [
            self._clean_dbk_title(tag['content']) for tag in soup.select('meta[property="og:title"]') if tag.get('content')
        ]
        h1_title = soup.find("h1")
        if h1_title:
            title_candidates.append(self._clean_dbk_title(h1_title.get_text(" ", strip=True)))
        return next((t for t in title_candidates if t), "")

    def _parse_authors(self, soup: "BeautifulSoup") -> str:
        author_links = soup.select('a[href*="/autor/"], a[href*="/autori/"]')
        authors_list = sorted(list(set(a.get_text(strip=True) for a in author_links if a.get_text(strip=True))))
        return "; ".join(authors_list)

    def _parse_series(self, soup: "BeautifulSoup") -> Dict[str, str]:
        series, series_index = "", ""
        series_block = soup.find(class_=re.compile("orangeBoxSmall|book-serie"))
        if series_block:
            series_link = series_block.find("a", href=re.compile(r"/serie/"))
            if series_link:
                series = series_link.get_text(strip=True)
            idx_match = re.search(r"(\d+)\.\s*d[ií]l", series_block.get_text(), re.IGNORECASE)
            if idx_match:
                series_index = idx_match.group(1)
        return {"series": series, "series index": series_index}

    def _parse_isbn(self, soup: "BeautifulSoup") -> str:
        isbn_nodes = soup.select('[itemprop*="isbn" i], meta[property*="isbn" i]')
        for label in soup.find_all(["dt", "th"], string=re.compile("ISBN", re.IGNORECASE)):
            isbn_nodes.extend(label.find_next_siblings(["dd", "td"]))

        for node in isbn_nodes:
            cand = node.get("content", "") or node.get_text(" ", strip=True)
            match = re.search(r"([0-9Xx\-]{10,17})", cand)
            if match:
                return match.group(1).replace("-", "").strip()
        return ""

    def _extract_from_candidate(self, candidate) -> Dict[str, str]:
        title = ""
        author = ""
        year = ""

        title_node = candidate.find(["h3", "h2", "h1"])
        if title_node:
            title = title_node.get_text(strip=True)
        if not title:
            title_link = candidate.find("a", class_=re.compile("new"))
            if title_link:
                title = title_link.get_text(strip=True)

        author_selectors = [".autor", ".author", ".book-author", ".authors"]
        for selector in author_selectors:
            node = candidate.select_one(selector)
            if node and node.get_text(strip=True):
                author = node.get_text(strip=True)
                break
        if not author:
            note = candidate.find(class_=re.compile("pozn"))
            if note:
                text_note = note.get_text(" ", strip=True)
                match = re.search(r"(\d{4}),\s*(.+)", text_note)
                if match:
                    year = match.group(1)
                    author = match.group(2).strip()
                elif text_note:
                    author = text_note

        result = {}
        if title: result["title"] = title
        if author: result["authors"] = author
        if year: result["year"] = year
        return result
