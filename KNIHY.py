# -*- coding: utf-8 -*-
"""
KNIHY v3.py - Improved
Rozšířená verze: doplnění autora z DatabazeKnih.cz, robustní DnD check, 12pt výchozí.
"""

import os
import sys
import re
import io
import json
import shutil
import zipfile
import tempfile
import subprocess
import threading
import webbrowser
import ctypes
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Iterator, Optional, Tuple, List, Dict, Set

import customtkinter as ctk
from tkinter import filedialog, messagebox

try:
    from send2trash import send2trash
    SEND2TRASH_AVAILABLE = True
except ImportError:
    send2trash = None
    SEND2TRASH_AVAILABLE = False

try:
    import requests
    from bs4 import BeautifulSoup
    WEBLIBS_AVAILABLE = True
except ImportError:
    requests = None
    BeautifulSoup = None
    WEBLIBS_AVAILABLE = False

try:
    from tkinterdnd2 import TkinterDnD, DND_FILES
    TDNDD_AVAILABLE = True
except ImportError:
    TkinterDnD = None
    DND_FILES = None
    TDNDD_AVAILABLE = False

APP_TITLE = "EPUB Studio – clean build (v3)"
APP_VERSION = "3.0"

SUPPORTED_IN: Set[str] = {".epub", ".mobi", ".azw3", ".pdf", ".doc", ".docx"}
LIGHT_EXT: Set[str] = {".epub", ".mobi", ".azw3"}
HEAVY_EXT: Set[str] = {".pdf", ".doc", ".docx"}

PROFILE_NONE = "Bez čištění (max zachování)"
PROFILE_SAFE = "Bezpečné (doporučeno)"
PROFILE_STRICT = "Důkladné (rozbité zdroje)"
PROFILES = [PROFILE_SAFE, PROFILE_NONE, PROFILE_STRICT]

DEFAULT_LIGHT = 8
DEFAULT_HEAVY = 3
THREAD_RESERVE = 2

COLOR_BG = "#0b0d12"
COLOR_PANEL = "#12141b"
COLOR_BLOCK = "#141720"
COLOR_INPUT = "#0d0f14"
COLOR_ACCENT = "#1f6aa5"
COLOR_TEXT = "#dbe5f5"

CSS_BASE = """
@namespace epub "http://www.idpf.org/2007/ops";
html,body{font-family:Roboto, Arial, Helvetica, sans-serif; font-size:12pt;}
p{margin-bottom:0.85em; line-height:1.3;}
"""

WIN_BAD_CHARS = r'<>:"/\\|?*'
WEB_TIMEOUT = 10

def which(cmd: str) -> bool:
    return shutil.which(cmd) is not None

def run(cmd: List[str], cwd: Optional[str] = None) -> Tuple[bool, str]:
    try:
        process = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=cwd, text=True, encoding="utf-8", errors="replace")
        return (process.returncode == 0, process.stdout)
    except FileNotFoundError:
        return (False, f"[ERROR] Command not found: {cmd[0]}")
    except Exception as e:
        return (False, f"[EXEC ERROR] {e}")

def is_supported(p: Path) -> bool:
    return p.is_file() and p.suffix.lower() in SUPPORTED_IN

def find_books(folder: Path) -> Iterator[Path]:
    for root, _, files in os.walk(folder):
        for f in files:
            p = Path(root) / f
            if is_supported(p):
                yield p

def simple_validity_check(p: Path) -> bool:
    ext = p.suffix.lower()
    try:
        if ext == ".epub":
            with zipfile.ZipFile(p, 'r') as z:
                return "META-INF/container.xml" in z.namelist()
        if ext == ".pdf":
            with open(p, 'rb') as f:
                return f.read(5) == b"%PDF-"
        if ext == ".docx":
            with zipfile.ZipFile(p, 'r') as z:
                return "[Content_Types].xml" in z.namelist()
        if ext == ".mobi":
            with open(p, 'rb') as f:
                return b"BOOKMOBI" in f.read(4096)
        if ext == ".azw3":
            with open(p, 'rb') as f:
                blob = f.read(8192)
                return (b"BKEX" in blob) or (b"EXTH" in blob)
        if ext == ".doc":
            return True
    except (OSError, zipfile.BadZipFile):
        return False
    return False

def _profile_args(profile: str) -> List[str]:
    base = ["--epub-version", "3", "--output-profile", "tablet", "--language", "cs", "--dont-split-on-page-breaks"]
    if profile == PROFILE_NONE:
        return base
    tuned = base + ["--line-height", "130", "--base-font-size", "12", "--margin-left", "18", "--margin-right", "18"]
    if profile == PROFILE_SAFE:
        tuned += ["--filter-css", "font-family,font-size"]
    elif profile == PROFILE_STRICT:
        tuned += ["--filter-css", "all", "--smarten-punctuation", "--remove-paragraph-spacing"]
    return tuned

def _pdf_extra_args() -> List[str]:
    return ["--enable-heuristics", "--pdf-default-font-size", "12"]

def _extra_css_args() -> List[str]:
    return ["--extra-css", CSS_BASE.strip()]

def build_calibre_args(profile_name: str, scene_break: Optional[str]) -> List[str]:
    args = _profile_args(profile_name)
    if profile_name != PROFILE_NONE:
        args += _extra_css_args()
    if scene_break and scene_break.strip():
        args += ["--scene-break", scene_break.strip()]
    return args

def _write_error_file(input_path: Path, text: str) -> None:
    try:
        error_file = input_path.parent / f"{input_path.stem}_error.txt"
        error_file.write_text(text, encoding="utf-8", errors="replace")
    except OSError:
        pass

def _cleanup_page_markers_in_epub(epub_path: Path) -> None:
    try:
        tmpfd, tmpzip = tempfile.mkstemp(suffix=".epub")
        os.close(tmpfd)
        pat = re.compile(r'^\s*(?:[@#$]?\d{1,4})\s*$', re.UNICODE)
        with zipfile.ZipFile(epub_path, 'r') as zin, zipfile.ZipFile(tmpzip, 'w', compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename.lower().endswith((".xhtml", ".html", ".htm")):
                    try:
                        text = data.decode("utf-8", errors="replace")
                        text = re.sub(r'(<p[^>]*>)(.*?)(</p>)', lambda m: "" if pat.match(re.sub(r'<[^>]+>', '', m.group(2))) else m.group(0), text, flags=re.DOTALL)
                        data = text.encode("utf-8")
                    except (UnicodeDecodeError, UnicodeEncodeError):
                        pass
                zout.writestr(item, data)
        shutil.move(tmpzip, epub_path)
    except (OSError, zipfile.BadZipFile):
        pass

def _safe_replace(orig: Path, new_file: Path) -> bool:
    try:
        if orig.exists():
            orig.unlink()
        shutil.move(str(new_file), str(orig))
        return True
    except OSError:
        return False

def _trash(path: Path) -> None:
    if SEND2TRASH_AVAILABLE:
        try:
            send2trash(str(path))
            return
        except Exception:
            pass
    try:
        if path.is_file():
            path.unlink(missing_ok=True)
    except OSError:
        pass

def _finalize_files(input_path: Path, produced_epub: Path, was_epub_input: bool) -> Tuple[bool, str]:
    try:
        target = input_path.with_suffix(".epub")
        if was_epub_input:
            temp_out = input_path.with_name(input_path.stem + "_temp.epub")
            if produced_epub != temp_out and produced_epub.exists():
                if temp_out.exists():
                    temp_out.unlink()
                shutil.move(str(produced_epub), str(temp_out))
            old = input_path.with_name(input_path.stem + "_old" + input_path.suffix)
            if old.exists():
                old.unlink()
            shutil.move(str(input_path), str(old))
            if not _safe_replace(input_path.with_suffix(".epub"), temp_out):
                shutil.move(str(old), str(input_path))
                return (False, "Chyba přepisu výstupu")
            _trash(old)
            return (True, str(target))
        else:
            old = input_path.with_name(input_path.stem + "_old" + input_path.suffix)
            if old.exists():
                old.unlink()
            shutil.move(str(input_path), str(old))
            if target.exists():
                target.unlink()
            shutil.move(str(produced_epub), str(target))
            _trash(old)
            return (True, str(target))
    except OSError as e:
        return (False, f"Chyba finalizace: {e}")

def convert_one(input_path: Path, profile: str, scene_break: Optional[str], remove_page_artifacts: bool) -> Tuple[bool, Optional[Path], str]:
    input_path = input_path.resolve()
    was_epub_input = (input_path.suffix.lower() == ".epub")
    try:
        if not simple_validity_check(input_path):
            msg = "Neprošla rychlá validace."
            _write_error_file(input_path, msg)
            return (False, None, msg)
        if not was_epub_input:
            raw_out = input_path.with_suffix(".epub")
        else:
            raw_out = input_path.with_name(input_path.stem + "_temp.epub")
        if raw_out.exists():
            raw_out.unlink()
        args = ["ebook-convert", str(input_path), str(raw_out)]
        args += build_calibre_args(profile, scene_break)
        if input_path.suffix.lower() == ".pdf":
            args += _pdf_extra_args()
        ok, output = run(args)
        if not ok:
            _write_error_file(input_path, output)
            if raw_out.exists():
                raw_out.unlink(missing_ok=True)
            return (False, None, "Chyba převodu (viz _error.txt)")
        if remove_page_artifacts:
            _cleanup_page_markers_in_epub(raw_out)
        fin_ok, fin_msg = _finalize_files(input_path, raw_out, was_epub_input)
        if not fin_ok:
            _write_error_file(input_path, fin_msg)
            if raw_out.exists():
                raw_out.unlink(missing_ok=True)
            return (False, None, fin_msg)
        return (True, Path(fin_msg), "OK")
    except Exception as e:
        msg = f"Výjimka: {e}"
        _write_error_file(input_path, msg)
        return (False, None, msg)

def _parse_ebook_meta_output(text: str) -> Dict[str, str]:
    md = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        parts = line.split(":", 1)
        if len(parts) != 2:
            continue
        key, val = parts
        key = key.strip().lower()
        val = val.strip()
        if key in ("title", "název", "nazev"):
            md["title"] = val
        elif key in ("author(s)", "authors", "autor", "autoři", "autori"):
            md["authors"] = val
        elif key in ("series", "série", "serie"):
            md["series"] = val
        elif key in ("series index", "series_index", "pořadí v sérii", "poради v serii", "index"):
            md["series index"] = val
        elif key in ("language", "jazyk"):
            md["language"] = val
        elif key in ("tags", "štítky", "stitky"):
            md["tags"] = val
        elif key in ("isbn"):
            md["isbn"] = val
        elif key in ("identifiers"):
            if "isbn:" in val.lower():
                for part in val.split(","):
                    if "isbn:" in part.lower():
                        isbn_val = part.split(":", 1)[1].strip()
                        md["isbn"] = isbn_val
    return md

def read_metadata(path: Path) -> Dict[str, str]:
    ok, output = run(["ebook-meta", str(path)])
    return _parse_ebook_meta_output(output) if ok else {}

def write_metadata(path: Path, md: Dict[str, str]) -> bool:
    if not path.exists():
        return False
    md = _clean_metadata_fields(md)
    if not md.get("language"):
        md["language"] = "cs"
    cmd = ["ebook-meta", str(path)]

    def add_arg(arg: str, key: str, allow_empty: bool = True) -> None:
        val = (md.get(key) or "").strip()
        if not val and not allow_empty:
            return
        cmd.extend([arg, val])

    add_arg("--title", "title")
    add_arg("--authors", "authors")
    add_arg("--series", "series")
    # Calibre neumí přijmout prázdný index – přeskočíme jej, pokud chybí.
    add_arg("--index", "series index", allow_empty=False)
    add_arg("--language", "language")
    add_arg("--tags", "tags")
    add_arg("--isbn", "isbn")
    ok, output = run(cmd)
    if not ok:
        _write_error_file(path, output)
    return ok

def _sanitize_filename(name: str) -> str:
    name = "".join(ch for ch in name if ch not in WIN_BAD_CHARS)
    name = re.sub(r"\s+", " ", name).strip()
    return name

def build_filename_from_md(md: Dict[str, str]) -> Optional[str]:
    title = md.get("title", "").strip()
    series = md.get("series", "").strip()
    sidx = _normalize_series_index(md.get("series index", ""))
    if not title:
        return None
    parts = []
    if series and sidx:
        idx_fmt = f"{int(float(sidx)):02d}" if sidx.replace(".", "", 1).isdigit() else sidx
        parts.append(f"{idx_fmt} {series}")
    parts.append(title)
    return _sanitize_filename(" ".join(parts))


def guess_metadata_from_filename(path: Path) -> Dict[str, str]:
    name = path.stem
    parts = [p.strip() for p in name.split(" - ") if p.strip()]
    result: Dict[str, str] = {}
    if len(parts) >= 2:
        result["authors"] = parts[-1]
        result["title"] = " - ".join(parts[:-1])
    elif len(parts) == 1:
        result["title"] = parts[0]
    series_match = re.search(r"\((\d+(?:\.\d+)?)\)$", result.get("title", ""))
    if series_match:
        result["series index"] = series_match.group(1)
        cleaned = re.sub(r"\s*\(\d+(?:\.\d+)?\)$", "", result["title"])
        result["title"] = cleaned.strip()
    return result


def _dedup_authors(authors: str) -> str:
    """Odstraní duplicitní autory a šumy typu „a kol."."""
    if not authors:
        return ""

    flattened = re.sub(r"\[([^\]]+)\]", r";\1;", authors)
    flattened = re.sub(r"[|/]+", ";", flattened)
    flattened = re.sub(r"\s+(?:&|and|a)\s+", ";", flattened, flags=re.IGNORECASE)
    flattened = re.sub(r"\s*a\s+kol\.?,?", ";", flattened, flags=re.IGNORECASE)
    flattened = re.sub(r";{2,}", ";", flattened)

    parts = [p.strip(" ,;") for p in flattened.split(";") if p.strip(" ,;")]
    if len(parts) == 1 and parts[0].count(",") >= 2:
        candidate = parts[0]
        split_parts = [p.strip(" ,") for p in re.split(r",\s*(?=[A-ZÁČĎÉĚÍĽĹŇÓÔŘŠŤÚŮÝŽ])", candidate) if p.strip(" ,")]
        if len(split_parts) > 1:
            parts = split_parts

    if not parts:
        return authors.strip()

    uniq: List[str] = []
    seen: Set[str] = set()
    filler = {"a", "a kol", "a kol.", "kol", "kol.", "kol a"}
    for part in parts:
        norm = re.sub(r"\s+", " ", part).strip(" ,;")
        norm = re.sub(r"\s*,\s*", ", ", norm)
        lower = norm.lower()
        if re.fullmatch(r"[aA]\b", norm) or lower in filler or re.search(r"\bkol\.?\b", lower):
            continue
        norm = re.sub(r"\s+a\s+kol\.?$", "", norm, flags=re.IGNORECASE).strip(" ,;")
        if not norm:
            continue
        key = norm.lower()
        if key in seen:
            continue
        seen.add(key)
        uniq.append(norm)
    return "; ".join(uniq)


def _normalize_series_index(val: str) -> str:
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
    # Omezíme délku a odstraníme zbytečné nuly.
    text = f"{num:.3f}".rstrip("0").rstrip(".")
    return text


def _clean_metadata_fields(md: Dict[str, str]) -> Dict[str, str]:
    cleaned: Dict[str, str] = {}
    for key, val in md.items():
        if isinstance(val, str):
            cleaned[key] = val.strip()
        else:
            cleaned[key] = val
    if cleaned.get("authors"):
        cleaned["authors"] = _dedup_authors(cleaned["authors"])
    if cleaned.get("isbn"):
        cleaned["isbn"] = cleaned["isbn"].replace(" ", "").replace("-", "")
    if cleaned.get("series"):
        cleaned["series"] = re.sub(r"#\s*\d+", "", cleaned["series"]).strip(" -;")
    if "series index" in cleaned:
        normalized_idx = _normalize_series_index(cleaned.get("series index", ""))
        if normalized_idx:
            cleaned["series index"] = normalized_idx
        else:
            cleaned.pop("series index", None)
    if not cleaned.get("series"):
        cleaned.pop("series index", None)
    return cleaned


def _backfill_series_info(target: Dict[str, str], fallback: Dict[str, str]) -> Dict[str, str]:
    merged = target.copy()
    fb_idx = (fallback.get("series index") or "").strip()
    if fb_idx and not merged.get("series index"):
        merged["series index"] = fb_idx
    fb_series = (fallback.get("series") or "").strip()
    fb_lang = (fallback.get("language") or "").lower()
    if fb_series and not merged.get("series") and fb_lang.startswith("cs"):
        merged["series"] = fb_series
    return merged

def _find_detail_url(node) -> Optional[str]:
    if not node:
        return None
    # Hledejte odkaz přímo na uzlu i vnořeně, aby se zachytily různě strukturované výsledky.
    href = None
    if getattr(node, "name", "") == "a" and node.get("href"):
        href = node.get("href")
    if not href and hasattr(node, "find"):
        link = node.find("a", href=re.compile(r"/(book|kniha|knihy|prehled-knihy)/"))
        if link and link.get("href"):
            href = link.get("href")
    if href:
        return urllib.parse.urljoin("https://www.databazeknih.cz", href)
    return None


def fetch_from_databazeknih_by_isbn(isbn: str) -> Dict[str, str]:
    if not WEBLIBS_AVAILABLE or not isbn:
        return {}
    try:
        q = urllib.parse.quote_plus(isbn)
        url = f"https://www.databazeknih.cz/search?q={q}"
        headers = {"User-Agent": "Mozilla/5.0 (compatible; epub-studio/1.0)"}
        resp = requests.get(url, headers=headers, timeout=WEB_TIMEOUT)
        if resp.status_code != 200:
            return {}
        soup = BeautifulSoup(resp.text, "html.parser")
        candidate = None
        selectors = [".book-list-item", ".bok", ".book-info", ".search-result", ".book"]
        for selector in selectors:
            node = soup.select_one(selector)
            if node:
                candidate = node
                break
        if candidate is None:
            detail_url = _find_detail_url(soup)
            if detail_url:
                return _fetch_databazeknih_detail(detail_url)
        if candidate:
            return _extract_from_candidate(candidate)
        return {}
    except (requests.RequestException, Exception):
        return {}

def fetch_databazeknih_candidates_by_title(title: str, limit: int = 12) -> List[Dict[str, str]]:
    if not WEBLIBS_AVAILABLE or not title:
        return []
    try:
        q = urllib.parse.quote_plus(title)
        url = f"https://www.databazeknih.cz/search?q={q}"
        headers = {"User-Agent": "Mozilla/5.0 (compatible; epub-studio/1.0)"}
        resp = requests.get(url, headers=headers, timeout=WEB_TIMEOUT)
        if resp.status_code != 200:
            return []
        soup = BeautifulSoup(resp.text, "html.parser")
        selectors = ["p.new", ".book-list-item", ".bok", ".search-result", ".book"]
        seen: Set[str] = set()
        results: List[Dict[str, str]] = []
        nodes: List = []
        for selector in selectors:
            nodes.extend(soup.select(selector))
        if not nodes:
            nodes = soup.find_all("a", href=re.compile(r"/(book|kniha|knihy|prehled-knihy)/"))
        for node in nodes:
            meta = _extract_from_candidate(node)
            detail_url = _find_detail_url(node)
            if detail_url:
                meta.setdefault("detail_url", detail_url)
            if not meta.get("title") and detail_url:
                detail_data = _fetch_databazeknih_detail(detail_url)
                for key in ("title", "authors", "series", "series index", "isbn"):
                    if detail_data.get(key) and key not in meta:
                        meta[key] = detail_data[key]
            meta = _clean_metadata_fields(meta)
            if not meta.get("title"):
                continue
            key = f"{meta.get('title','')}|{meta.get('authors','')}|{meta.get('detail_url','')}"
            if key in seen:
                continue
            seen.add(key)
            results.append(meta)
            if len(results) >= limit:
                break
        return results
    except (requests.RequestException, Exception):
        return []

def _fetch_databazeknih_detail(detail_url: str) -> Dict[str, str]:
    if not WEBLIBS_AVAILABLE:
        return {}
    try:
        headers = {"User-Agent": "Mozilla/5.0 (compatible; epub-studio/1.0)"}
        resp = requests.get(detail_url, headers=headers, timeout=WEB_TIMEOUT)
        if resp.status_code != 200:
            return {}
        soup = BeautifulSoup(resp.text, "html.parser")
        def _clean_dbk_title(raw: str) -> str:
            raw = raw or ""
            junk = [
                "Číst",
                "Chci si koupit",
                "Nedočtené",
                "Čtenářská výzva",
                "Vytvořit vlastní seznam",
                "Koupit",
                "Koupit eknihu",
                "Antikvariát",
            ]
            for token in junk:
                raw = re.sub(rf"\b{re.escape(token)}\b", " ", raw, flags=re.IGNORECASE)
            raw = re.sub(r"\s+\|\s*Datab[aá]ze\s*knih.*$", "", raw, flags=re.IGNORECASE)
            raw = re.sub(r"[#]{1,2}\s*\d+", " ", raw)
            raw = re.sub(r"\s+", " ", raw).strip(" -\u2013\u2014")
            if " - " in raw:
                parts = [p.strip(" -") for p in raw.split(" - ") if p.strip(" -")]
                if len(parts) >= 2:
                    preferred = next((p for p in parts if not re.search(r"#\d", p)), parts[0])
                    raw = preferred
            return raw

        title_candidates: List[str] = []
        og_title = soup.find("meta", attrs={"property": "og:title"})
        if og_title and og_title.get("content"):
            title_candidates.append(_clean_dbk_title(og_title["content"]))
        title_node = soup.find("h1")
        if title_node:
            title_candidates.append(_clean_dbk_title(title_node.get_text(" ", strip=True)))
        title = next((t for t in title_candidates if t), "")
        author = ""
        author_links = soup.find_all("a", href=re.compile(r"/(autor|autori)/"))
        if author_links:
            authors = [a.get_text(strip=True) for a in author_links if a.get_text(strip=True)]
            author = "; ".join(authors)
        else:
            match = re.search(r"Autor(?:\:)?\s*([A-ZŽŠČŘÉÚŮÓÁ][^\n\r,]{2,100})", text_full)
            if match:
                author = match.group(1).strip()
        text_full = soup.get_text(" ", strip=True)
        series = ""
        series_index = ""
        series_block = soup.find(class_=re.compile("orangeBoxSmall"))
        if series_block:
            series_link = series_block.find("a", href=re.compile(r"/serie/"))
            if series_link and series_link.get_text(strip=True):
                series = series_link.get_text(strip=True)
            idx_span = series_block.find("span", string=re.compile(r"\d+\.\s*d[ií]l", re.IGNORECASE))
            if idx_span:
                match_idx = re.search(r"(\d+)", idx_span.get_text(strip=True))
                if match_idx:
                    series_index = match_idx.group(1)
        if not series:
            series_patterns = [
                r"(?P<series>[^<>\n]{3,120}?)\s*série\s*<\s*(?P<idx>\d+)\.\s*díl\s*>",
                r"(?P<series>[^<>\n]{3,120}?)\s*ser[ií]e\s*<\s*(?P<idx>\d+)\.\s*d[ií]l\s*>",
                r"(?P<series>.+?)\s*\((?P<idx>\d+)\.\s*d[ií]l\)",
            ]
            for pattern in series_patterns:
                match = re.search(pattern, text_full, flags=re.IGNORECASE)
                if match:
                    series = match.group("series").strip()
                    series_index = match.group("idx").strip()
                    break
        if not series and not series_index:
            series_link = soup.find("a", href=re.compile(r"/serie/"))
            if series_link and series_link.get_text(strip=True):
                series = series_link.get_text(strip=True)
                ctx_nodes = [series_link.parent, series_link.find_next("span", string=re.compile(r"\d+\.\s*d[ií]l", re.IGNORECASE))]
                for ctx in ctx_nodes:
                    text_ctx = ctx.get_text(" ", strip=True) if hasattr(ctx, "get_text") else ""
                    idx_match = re.search(r"(\d+)\.\s*d[ií]l", text_ctx, flags=re.IGNORECASE)
                    if idx_match:
                        series_index = idx_match.group(1).strip()
                        break

        isbn = ""
        isbn_nodes = []
        isbn_nodes.extend(soup.find_all(attrs={"itemprop": re.compile("isbn", re.IGNORECASE)}))
        isbn_nodes.extend(soup.find_all("meta", attrs={"property": re.compile("isbn", re.IGNORECASE)}))
        for label in soup.find_all(["dt", "th"], string=re.compile("ISBN", re.IGNORECASE)):
            sib = label.find_next_sibling(["dd", "td"])
            if sib:
                isbn_nodes.append(sib)
        if not isbn_nodes:
            isbn_match = re.search(r"ISBN(?:\s*13)?[:\s]+([0-9\-\s]{10,17})", text_full, flags=re.IGNORECASE)
            isbn = isbn_match.group(1) if isbn_match else ""
        else:
            for node in isbn_nodes:
                cand = node.get("content", "") if hasattr(node, "get") else ""
                if not cand:
                    cand = node.get_text(" ", strip=True)
                match = re.search(r"([0-9\-\s]{10,17})", cand)
                if match:
                    isbn = match.group(1)
                    break
        result = {}
        if title:
            result["title"] = title
        if author:
            result["authors"] = author
        if series:
            result["series"] = series
        if series_index:
            result["series index"] = series_index
        if isbn:
            result["isbn"] = isbn
        return result
    except (requests.RequestException, Exception):
        return {}

def _extract_from_candidate(candidate) -> Dict[str, str]:
    title = ""
    author = ""
    year = ""
    classes = candidate.get("class", []) if hasattr(candidate, "get") else []
    if isinstance(classes, str):
        classes = [classes]
    if "new" in classes:
        title_link = candidate.find("a", class_=re.compile("new"))
        if title_link:
            title = title_link.get_text(strip=True)
        note = candidate.find(class_=re.compile("pozn"))
        if note:
            text_note = note.get_text(" ", strip=True)
            match = re.search(r"(\d{4}),\s*(.+)", text_note)
            if match:
                year = match.group(1)
                author = match.group(2).strip()
            elif text_note:
                author = text_note
    if not title:
        title_node = candidate.find(["h3", "h2", "h1"])
        if title_node:
            title = title_node.get_text(strip=True)
    if not author:
        author_selectors = [".autor", ".author", ".book-author", ".authors", ".book-info .autor", ".book-info .authors"]
        for selector in author_selectors:
            node = candidate.select_one(selector)
            if node and node.get_text(strip=True):
                author = node.get_text(strip=True)
                break
    if not author:
        author_link = candidate.find("a", href=re.compile(r"/author/"))
        if author_link:
            author = author_link.get_text(strip=True)
    result = {}
    if title:
        result["title"] = title
    if author:
        result["authors"] = author
    if year:
        result["year"] = year
    return result

def open_databazeknih(isbn: str, title: str) -> None:
    query = isbn if isbn.strip() else title
    q = urllib.parse.quote_plus(query)
    webbrowser.open(f"https://www.databazeknih.cz/search?q={q}")

class App(ctk.CTk if not TDNDD_AVAILABLE else TkinterDnD.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_TITLE} v{APP_VERSION}")
        self._set_app_id()
        
        if TDNDD_AVAILABLE:
            self.withdraw()
            self.update_idletasks()
            self.deiconify()
        
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")
        self.geometry("1100x740")
        self._apply_base_theme()

        self.auto_pipeline_var = ctk.BooleanVar(value=True)
        self.profile_var = ctk.StringVar(value=PROFILE_SAFE)
        self.scene_var = ctk.StringVar(value="")
        self.rm_artifacts_var = ctk.BooleanVar(value=True)
        self.light_threads_var = ctk.IntVar(value=DEFAULT_LIGHT)
        self.heavy_threads_var = ctk.IntVar(value=DEFAULT_HEAVY)
        self.single_path_var = ctk.StringVar(value="")
        self.progress_total_var = ctk.IntVar(value=0)
        self.progress_done_var = ctk.IntVar(value=0)
        self.meta_title = ctk.StringVar()
        self.meta_authors = ctk.StringVar()
        self.meta_series = ctk.StringVar()
        self.meta_series_index = ctk.StringVar()
        self.meta_language = ctk.StringVar()
        self.meta_tags = ctk.StringVar()
        self.meta_isbn = ctk.StringVar()
        self._dbk_dialog_open = False
        self._log_lock = threading.Lock()
        self._build_ui()
        self._check_dependencies()
        if TDNDD_AVAILABLE:
            self._setup_drag_drop()
    
    def _set_app_id(self) -> None:
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_TITLE)
        except (AttributeError, OSError):
            pass

    def _apply_base_theme(self) -> None:
        try:
            self.configure(fg_color=COLOR_BG)
        except Exception:
            try:
                self.configure(bg=COLOR_BG)
            except Exception:
                pass
    
    def _build_ui(self) -> None:
        self._build_top_bar()
        self._build_middle_bar()
        self._build_body()
    
    def _build_top_bar(self) -> None:
        top = ctk.CTkFrame(self, fg_color=COLOR_PANEL)
        top.pack(fill="x", padx=10, pady=10)
        ctk.CTkLabel(top, text="Profil čištění:").pack(side="left", padx=(10, 5))
        ctk.CTkOptionMenu(top, values=PROFILES, variable=self.profile_var, width=240).pack(side="left", padx=5)
        ctk.CTkLabel(top, text="Oddělovač scén:").pack(side="left", padx=(20, 5))
        ctk.CTkEntry(top, textvariable=self.scene_var, width=140).pack(side="left", padx=5)
        ctk.CTkCheckBox(top, text="Odstranit číslování stránek (@31, $31…)", variable=self.rm_artifacts_var).pack(side="left", padx=20)
    
    def _build_middle_bar(self) -> None:
        mid = ctk.CTkFrame(self, fg_color=COLOR_PANEL)
        mid.pack(fill="x", padx=10, pady=(0, 10))
        ctk.CTkLabel(mid, text=f"Vstupní složka: {os.getcwd()}").pack(side="left", padx=10)
        ctk.CTkLabel(mid, text="Lehké vlákna:").pack(side="left", padx=(20, 5))
        ctk.CTkEntry(mid, textvariable=self.light_threads_var, width=60).pack(side="left")
        ctk.CTkLabel(mid, text="Těžké vlákna:").pack(side="left", padx=(20, 5))
        ctk.CTkEntry(mid, textvariable=self.heavy_threads_var, width=60).pack(side="left")
        ctk.CTkButton(mid, text="Spustit dávku (tato složka)", command=self.run_batch, fg_color=COLOR_ACCENT).pack(side="right", padx=10, pady=8)
    
    def _build_body(self) -> None:
        body = ctk.CTkFrame(self, fg_color=COLOR_BG)
        body.pack(fill="both", expand=True, padx=10, pady=0)
        left = ctk.CTkFrame(body, fg_color=COLOR_BLOCK)
        left.pack(side="left", fill="both", expand=True, padx=(0, 5), pady=10)
        self.drop_label = ctk.CTkLabel(
            left,
            text="Přesuň sem soubory/složky\n(drag & drop)",
            height=180,
            fg_color=COLOR_INPUT,
            text_color=COLOR_TEXT,
            corner_radius=8,
        )
        self.drop_label.pack(fill="x", padx=10, pady=10)
        btns = ctk.CTkFrame(left, fg_color=COLOR_BLOCK)
        btns.pack(fill="x", padx=10)
        ctk.CTkButton(btns, text="Přidat soubor", command=self.add_file, width=120).pack(side="left", padx=5)
        ctk.CTkButton(btns, text="Přidat složku", command=self.add_folder, width=120).pack(side="left", padx=5)
        self._build_single_file_section(left)
        self._build_log_panel(body)
    
    def _build_single_file_section(self, parent: ctk.CTkFrame) -> None:
        single = ctk.CTkFrame(parent, fg_color=COLOR_BLOCK)
        single.pack(fill="x", padx=10, pady=10)
        ctk.CTkLabel(single, text="Cesta k souboru:").grid(row=0, column=0, sticky="w", padx=5, pady=5)
        ctk.CTkEntry(single, textvariable=self.single_path_var, width=600).grid(row=0, column=1, columnspan=4, sticky="we", padx=5, pady=5)
        ctk.CTkButton(single, text="Načíst ze souboru", command=self.load_metadata_from_file).grid(row=0, column=5, padx=5, pady=5)
        ctk.CTkButton(single, text="PŘEVÉST tento soubor", command=self.convert_single).grid(row=0, column=6, padx=5, pady=5)
        labels = ["Title", "Authors", "Series", "Series Index", "Language", "Tags", "ISBN"]
        vars_list = [self.meta_title, self.meta_authors, self.meta_series, self.meta_series_index, self.meta_language, self.meta_tags, self.meta_isbn]
        for i, (label, var) in enumerate(zip(labels, vars_list), start=1):
            ctk.CTkLabel(single, text=f"{label}:").grid(row=i, column=0, sticky="e", padx=5, pady=3)
            ctk.CTkEntry(single, textvariable=var, width=520).grid(row=i, column=1, columnspan=4, sticky="we", padx=5, pady=3)
        self._build_action_buttons(single)
    
    def _build_action_buttons(self, parent: ctk.CTkFrame) -> None:
        act = ctk.CTkFrame(parent, fg_color=COLOR_BLOCK)
        act.grid(row=8, column=0, columnspan=7, sticky="we", pady=(8, 0))
        buttons = [
            ("Auto doplnit → uložit → přejmenovat", self.smart_metadata_pipeline),
            ("Uložit metadata do souboru", self.save_metadata_to_file),
            ("Přejmenovat podle metadat", self.rename_by_metadata),
            ("DatabazeKnih", self._open_databazeknih),
        ]
        for text, command in buttons:
            ctk.CTkButton(act, text=text, command=command).pack(side="left", padx=5)
        ctk.CTkCheckBox(
            act,
            text="Po přetažení automaticky doplnit",
            variable=self.auto_pipeline_var,
            fg_color=COLOR_ACCENT,
            hover=False,
        ).pack(side="right", padx=6)

    def _build_log_panel(self, parent: ctk.CTkFrame) -> None:
        right = ctk.CTkFrame(parent, fg_color=COLOR_BLOCK, width=420)
        right.pack(side="right", fill="both", padx=(5, 0), pady=10)
        ctk.CTkLabel(right, text="Log").pack(anchor="w", padx=10, pady=(10, 0))
        self.log = ctk.CTkTextbox(right, fg_color=COLOR_INPUT, text_color=COLOR_TEXT, corner_radius=8)
        self.log.pack(fill="both", expand=True, padx=10, pady=(10, 6))
        progress_frame = ctk.CTkFrame(right, fg_color=COLOR_BLOCK)
        progress_frame.pack(fill="x", padx=10, pady=(0, 10))
        self.progress_label = ctk.CTkLabel(progress_frame, text="Průběh: 0/0")
        self.progress_label.pack(side="left")
        self.progress_bar = ctk.CTkProgressBar(progress_frame, width=200)
        self.progress_bar.set(0)
        self.progress_bar.pack(side="right")
    
    def _check_dependencies(self) -> None:
        missing_tools = []
        for cmd in ("ebook-convert", "ebook-meta", "fetch-ebook-metadata"):
            if not which(cmd):
                missing_tools.append(cmd)
        if missing_tools:
            self._log(f"VAROVANI: Chybi nastroje: {', '.join(missing_tools)}")
            self._log("   Nainstaluj Calibre: https://calibre-ebook.com/")
        if not WEBLIBS_AVAILABLE:
            self._log("VAROVANI: requests/beautifulsoup4 nejsou nainstalovany.")
            self._log("   Automaticke doplnovani z DatabazeKnih nebude funkcni.")
            self._log("   Nainstaluj: pip install requests beautifulsoup4")
        if not TDNDD_AVAILABLE:
            self._log("VAROVANI: tkinterdnd2 neni nainstalovany.")
            self._log("   Drag & Drop nebude k dispozici.")
            self._log("   Nainstaluj: pip install tkinterdnd2")
            self.drop_label.configure(text="Drag & Drop nedostupny\n(pouzij tlacitka nize)")
        else:
            self._log("OK: Drag & Drop je dostupny a funkcni")
        if not SEND2TRASH_AVAILABLE:
            self._log("INFO: send2trash neni nainstalovany (soubory budou mazany misto do kose)")
        self._log("Pripraveno.")
    
    def _setup_drag_drop(self) -> None:
        try:
            widgets = [self.drop_label, self]
            for widget in widgets:
                widget.drop_target_register(DND_FILES)
                widget.dnd_bind('<<Drop>>', self._on_drop)
                widget.dnd_bind('<<DropEnter>>', lambda e: self._toggle_drop_highlight(True))
                widget.dnd_bind('<<DropLeave>>', lambda e: self._toggle_drop_highlight(False))
            self._toggle_drop_highlight(False)
            self._log("OK: Drag & Drop zaregistrovan uspesne")
        except Exception as e:
            self._log(f"VAROVANI: Chyba pri registraci Drag & Drop: {e}")

    def _on_drop(self, event) -> str:
        files = self._parse_drop_data(event.data)
        self._handle_dropped_paths(files)
        self._toggle_drop_highlight(False)
        return event.action

    def _toggle_drop_highlight(self, active: bool) -> None:
        color = COLOR_ACCENT if active else COLOR_INPUT
        try:
            self.drop_label.configure(fg_color=color)
        except Exception:
            pass
    
    def _parse_drop_data(self, data: str) -> List[str]:
        if not data:
            return []
        files = []
        tokens = re.findall(r"\{[^}]+\}|[^\s]+", data)
        for token in tokens:
            token = token.strip()
            if token.startswith("{") and token.endswith("}"):
                token = token[1:-1]
            if token:
                files.append(token)
        return files
    
    def _handle_dropped_paths(self, paths: List[str]) -> None:
        if not paths:
            return
        all_files = []
        for item in paths:
            path = Path(item)
            if path.is_dir():
                folder_files = list(find_books(path))
                all_files.extend(folder_files)
                self._log(f"Složka: {path.name} - nalezeno {len(folder_files)} souborů")
            elif is_supported(path):
                all_files.append(path)
        if not all_files:
            self._log("Nenalezeny podporované soubory.")
            return
        if len(all_files) == 1:
            self.single_path_var.set(str(all_files[0]))
            self._autoload_metadata(all_files[0])
            self._log(f"Načten soubor: {all_files[0].name}")
            if self.auto_pipeline_var.get():
                self.smart_metadata_pipeline()
        else:
            self._log(f"Načteno {len(all_files)} souborů.")
            self._log("Pro dávkovou konverzi přesuň složku nebo spusť 'Spustit dávku'.")
    
    def _log(self, msg: str) -> None:
        def do_log():
            try:
                self.log.insert("end", msg + "\n")
                self.log.see("end")
                self.update_idletasks()
            except Exception:
                print(msg, file=sys.stderr)
        if threading.current_thread() is threading.main_thread():
            do_log()
        else:
            self.after(0, do_log)

    def _reset_progress(self) -> None:
        self._set_progress(0, 0)

    def _set_progress(self, done: int, total: int) -> None:
        def do_update():
            self.progress_done_var.set(done)
            self.progress_total_var.set(total)
            total_safe = total or 1
            self.progress_label.configure(text=f"Průběh: {done}/{total}")
            self.progress_bar.set(min(done / total_safe, 1.0))
        if threading.current_thread() is threading.main_thread():
            do_update()
        else:
            self.after(0, do_update)

    def _advance_progress(self) -> None:
        done = self.progress_done_var.get() + 1
        total = self.progress_total_var.get()
        self._set_progress(done, total)
    
    def add_file(self) -> None:
        paths = filedialog.askopenfilenames(title="Vyber soubory", filetypes=[("Knihy", "*.epub *.mobi *.azw3 *.pdf *.doc *.docx")])
        if not paths:
            return
        valid_paths = [Path(p) for p in paths if is_supported(Path(p))]
        if not valid_paths:
            self._log("Nebyly vybrány podporované soubory.")
            return
        if len(valid_paths) == 1:
            self.single_path_var.set(str(valid_paths[0]))
            self._autoload_metadata(valid_paths[0])
            if self.auto_pipeline_var.get():
                self.smart_metadata_pipeline()
        else:
            self._log(f"Vybráno {len(valid_paths)} souborů. Pro dávku spusť z aktuální složky.")
    
    def add_folder(self) -> None:
        folder = filedialog.askdirectory(title="Vyber složku")
        if not folder:
            return
        files = list(find_books(Path(folder)))
        if not files:
            self._log("Ve složce nejsou podporované soubory.")
            return
        self._log(f"Nalezeno {len(files)} knih ve složce. Pro dávku spusť z této složky.")
    
    def _autoload_metadata(self, path: Path) -> None:
        if not which("ebook-meta"):
            self._log("ebook-meta není v PATH.")
            return
        md = read_metadata(path)
        md = self._merge_guess(md, path)
        self._fill_md_fields(md)
        self._log(f"Metadata načtena z: {path.name}")
    
    def _fill_md_fields(self, md: Dict[str, str]) -> None:
        cleaned = _clean_metadata_fields(md)
        self.meta_title.set(cleaned.get("title", ""))
        self.meta_authors.set(cleaned.get("authors", ""))
        self.meta_series.set(cleaned.get("series", ""))
        self.meta_series_index.set(cleaned.get("series index", ""))
        self.meta_language.set(cleaned.get("language", ""))
        self.meta_tags.set(cleaned.get("tags", ""))
        self.meta_isbn.set(cleaned.get("isbn", ""))

    def _merge_guess(self, md: Dict[str, str], path: Path) -> Dict[str, str]:
        guessed = guess_metadata_from_filename(path)
        for key, val in guessed.items():
            if key not in md or not md[key].strip():
                md[key] = val
        if not md.get("language"):
            md["language"] = "cs"
        return md

    def _build_title_candidates(self, path: Path, md: Dict[str, str]) -> List[str]:
        candidates: List[str] = []
        base_title = md.get("title", "").strip() or path.stem
        series = md.get("series", "").strip()
        series_idx = md.get("series index", "").strip()
        if base_title:
            candidates.append(base_title)
        if series:
            if series_idx:
                candidates.append(f"{series_idx}. v sérii {series}")
                candidates.append(f"{series} {series_idx}")
            candidates.append(series)
        seen: Set[str] = set()
        ordered: List[str] = []
        for cand in candidates:
            if cand and cand not in seen:
                ordered.append(cand)
                seen.add(cand)
        return ordered
    
    def load_metadata_from_file(self) -> None:
        path = Path(self.single_path_var.get())
        if not path.exists():
            self._log("Soubor neexistuje.")
            return
        self._autoload_metadata(path)
    
    def save_metadata_to_file(self) -> None:
        path = Path(self.single_path_var.get())
        if not path.exists():
            self._log("Soubor neexistuje.")
            return
        md = _clean_metadata_fields({
            "title": self.meta_title.get(),
            "authors": self.meta_authors.get(),
            "series": self.meta_series.get(),
            "series index": self.meta_series_index.get(),
            "language": self.meta_language.get(),
            "tags": self.meta_tags.get(),
            "isbn": self.meta_isbn.get(),
        })
        ok = write_metadata(path, md)
        self._log("Metadata uložena." if ok else "Chyba při ukládání metadat (viz _error.txt).")

    def fetch_isbn(self) -> None:
        isbn = self.meta_isbn.get().strip()
        if not isbn:
            self._log("Zadej ISBN.")
            return
        self._log(f"Hledam metadata pro ISBN: {isbn} (DatabazeKnih)…")
        md: Dict[str, str] = {}
        if WEBLIBS_AVAILABLE:
            md = fetch_from_databazeknih_by_isbn(isbn)
            if md:
                self._log(f"+ DatabazeKnih nalezl: {list(md.keys())}")
            else:
                self._log("- DatabazeKnih nenasel metadata")
        md_clean = _clean_metadata_fields(md)
        path = Path(self.single_path_var.get()) if self.single_path_var.get() else None
        if path and path.exists():
            md_clean = self._merge_guess(md_clean, path)
        if md_clean:
            md_clean["isbn"] = isbn
            self._fill_md_fields(md_clean)
            if not md_clean.get("authors") or not md_clean.get("authors").strip():
                self._log("VAROVANI: Autor stale nenalezen. Zkus 'DatabazeKnih' tlacitko pro rucni hledani.")
            else:
                self._log(f"OK: Metadata nactena - Autor: {md_clean.get('authors', 'N/A')}")
        else:
            self._log("CHYBA: Nenalezena zadna metadata. Zkus 'DatabazeKnih' tlacitko.")

    def _choose_databazeknih_candidate(self, candidates: List[Dict[str, str]]) -> Optional[Dict[str, str]]:
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]

        if self._dbk_dialog_open:
            return None
        self._dbk_dialog_open = True

        try:
            dialog = ctk.CTkToplevel(self)
            dialog.title("Vyber knihu (DatabazeKnih)")
            dialog.configure(fg_color=COLOR_PANEL)
            dialog.grab_set()
            ctk.CTkLabel(dialog, text="Vyber správný titul a autora:", text_color=COLOR_TEXT).pack(padx=12, pady=(10, 6))
            frame = ctk.CTkScrollableFrame(dialog, fg_color=COLOR_BLOCK, width=520, height=320)
            frame.pack(fill="both", expand=True, padx=12, pady=(0, 10))

            chosen: Dict[str, str] = {}

            def pick(idx: int) -> None:
                chosen.update(candidates[idx])
                dialog.destroy()

            for idx, cand in enumerate(candidates):
                title = cand.get("title", "Bez názvu")
                author = cand.get("authors", "Bez autora")
                year = cand.get("year", "")
                header = f"{title}" + (f" ({year})" if year else "")
                text = f"{header}\n{author}"
                btn = ctk.CTkButton(
                    frame,
                    text=text,
                    anchor="w",
                    fg_color=COLOR_INPUT,
                    hover_color=COLOR_ACCENT,
                    command=lambda i=idx: pick(i),
                )
                btn.pack(fill="x", padx=6, pady=4)

            dialog.wait_window(dialog)
            return chosen if chosen else None
        finally:
            self._dbk_dialog_open = False

    def _choose_databazeknih_candidate_safe(self, candidates: List[Dict[str, str]]) -> Optional[Dict[str, str]]:
        if threading.current_thread() is threading.main_thread():
            return self._choose_databazeknih_candidate(candidates)

        chosen: Dict[str, str] = {}
        done = threading.Event()

        def _show_dialog() -> None:
            try:
                picked = self._choose_databazeknih_candidate(candidates)
                if picked:
                    chosen.update(picked)
            finally:
                done.set()

        self.after(0, _show_dialog)
        done.wait()
        return chosen if chosen else None

    def smart_metadata_pipeline(self) -> None:
        path = Path(self.single_path_var.get())
        if not path.exists():
            self._log("Soubor neexistuje.")
            return

        def job() -> None:
            base_md: Dict[str, str] = read_metadata(path) if which("ebook-meta") else {}
            base_md = self._merge_guess(base_md, path)
            base_md = _clean_metadata_fields(base_md)
            candidates = self._build_title_candidates(path, base_md)
            isbn = (base_md.get("isbn") or "").strip()
            fetched: Dict[str, str] = {}
            if isbn:
                self._log(f"Hledám ISBN {isbn}…")
                primary = fetch_from_databazeknih_by_isbn(isbn) if WEBLIBS_AVAILABLE else {}
                fetched = _clean_metadata_fields(primary or {})
            if not fetched:
                for title_option in candidates:
                    if not title_option:
                        continue
                    self._log(f"Hledám název: {title_option}")
                    if WEBLIBS_AVAILABLE:
                        candidates_md = fetch_databazeknih_candidates_by_title(title_option, limit=5)
                        if candidates_md:
                            choice_md = self._choose_databazeknih_candidate_safe(candidates_md) or candidates_md[0]
                            detail_url = choice_md.get("detail_url")
                            if detail_url:
                                details = _fetch_databazeknih_detail(detail_url)
                                if details:
                                    fetched.update(details)
                            if not fetched:
                                fetched.update({k: v for k, v in choice_md.items() if k != "detail_url"})
                    if fetched:
                        break
            merged = base_md.copy()
            fetched_clean = _clean_metadata_fields(fetched)
            for key, val in fetched_clean.items():
                if val:
                    merged[key] = val
            merged = _backfill_series_info(merged, fetched_clean)
            if not merged.get("language"):
                merged["language"] = "cs"
            if not merged.get("tags"):
                merged["tags"] = self.meta_tags.get()
            if isbn and not merged.get("isbn"):
                merged["isbn"] = isbn
            merged = _clean_metadata_fields(merged)
            saved = write_metadata(path, merged) if merged else False

            def apply_results() -> None:
                if merged:
                    self._fill_md_fields(merged)
                if merged:
                    if saved:
                        self._log("Metadata automaticky doplněna a uložena.")
                    else:
                        self._log("Metadata doplněna, zápis se nezdařil (viz _error.txt).")
                    self.rename_by_metadata(merged)
                else:
                    self._log("Nic k doplnění, zůstal původní obsah.")

            self.after(0, apply_results)

        threading.Thread(target=job, daemon=True).start()
    
    def rename_by_metadata(self, md_override: Optional[Dict[str, str]] = None) -> None:
        def do_rename() -> None:
            path = Path(self.single_path_var.get())
            if not path.exists():
                self._log("Soubor neexistuje.")
                return
            md = md_override or {
                "title": self.meta_title.get(),
                "authors": self.meta_authors.get(),
                "series": self.meta_series.get(),
                "series index": self.meta_series_index.get(),
            }
            name = build_filename_from_md(md)
            if not name:
                self._log("Chybí Title pro přejmenování.")
                return
            target = path.with_name(name + path.suffix)
            if target.exists():
                self._log(f"Soubor již existuje: {target.name} (nepřejmenováno).")
                return
            try:
                path.rename(target)
                if str(path) == self.single_path_var.get():
                    self.single_path_var.set(str(target))
                self._log(f"Přejmenováno: {path.name} → {target.name}")
            except OSError as e:
                self._log(f"Chyba přejmenování: {e}")

        if threading.current_thread() is threading.main_thread():
            do_rename()
        else:
            self.after(0, do_rename)
    
    def _open_databazeknih(self) -> None:
        open_databazeknih(self.meta_isbn.get(), self.meta_title.get())
    
    def convert_single(self) -> None:
        path = Path(self.single_path_var.get())
        if not path.exists() or not is_supported(path):
            self._log("Vyber platný soubor.")
            return
        if not which("ebook-convert"):
            self._log("ebook-convert není v PATH.")
            return
        prof = self.profile_var.get()
        scene = self.scene_var.get().strip()
        rm = self.rm_artifacts_var.get()
        self._set_progress(0, 1)
        def job():
            ok, output, msg = convert_one(path, prof, scene, rm)
            if ok:
                self._log(f"OK: {output}")
            else:
                self._log(f"CHYBA: {path.name} – {msg}")
            self._set_progress(1, 1)
        threading.Thread(target=job, daemon=True).start()
    
    def run_batch(self) -> None:
        root = Path(os.getcwd())
        files = list(find_books(root))
        if not files:
            self._log("Ve složce nejsou podporované soubory.")
            return
        if not which("ebook-convert"):
            self._log("ebook-convert není v PATH.")
            return
        prof = self.profile_var.get()
        scene = self.scene_var.get().strip()
        rm = self.rm_artifacts_var.get()
        try:
            light_raw = max(1, int(self.light_threads_var.get() or DEFAULT_LIGHT))
            heavy_raw = max(1, int(self.heavy_threads_var.get() or DEFAULT_HEAVY))
        except ValueError:
            self._log("Neplatný počet vláken.")
            return
        light_n, heavy_n = self._pick_thread_counts(light_raw, heavy_raw)
        light = [f for f in files if f.suffix.lower() in LIGHT_EXT]
        heavy = [f for f in files if f.suffix.lower() in HEAVY_EXT]
        self._log(f"Dávka: lehké={len(light)} těžké={len(heavy)} (vlákna {light_n}/{heavy_n})")
        self._set_progress(0, len(files))
        def worker(file: Path) -> Tuple[Path, bool, Optional[Path], str]:
            ok, output, msg = convert_one(file, prof, scene, rm)
            return (file, ok, output, msg)
        def run_conversion():
            results = []
            with ThreadPoolExecutor(max_workers=light_n) as ex_light, ThreadPoolExecutor(max_workers=heavy_n) as ex_heavy:
                futures = []
                for f in light:
                    futures.append(ex_light.submit(worker, f))
                for f in heavy:
                    futures.append(ex_heavy.submit(worker, f))
                for future in as_completed(futures):
                    file, ok, output, msg = future.result()
                    if ok:
                        self._log(f"OK: {file.name} → {Path(output).name}")
                    else:
                        self._log(f"CHYBA: {file.name} – {msg}")
                    self._advance_progress()
                    results.append((ok, file, msg))
            ok_count = sum(1 for x in results if x[0])
            err_count = len(results) - ok_count
            self._log(f"Hotovo. Úspěšně: {ok_count}, Chyby: {err_count}.")
            self._set_progress(len(files), len(files))
        threading.Thread(target=run_conversion, daemon=True).start()

    def _pick_thread_counts(self, light_requested: int, heavy_requested: int) -> Tuple[int, int]:
        cores = os.cpu_count() or 12
        reserve = min(max(1, THREAD_RESERVE), max(1, cores // 3))
        budget = max(1, cores - reserve)
        light = min(light_requested, budget)
        heavy_limit = max(1, budget // 2)
        heavy = min(heavy_requested, heavy_limit)
        return max(1, light), max(1, heavy)

def main():
    missing = []
    for cmd in ("ebook-convert", "ebook-meta", "fetch-ebook-metadata"):
        if not which(cmd):
            missing.append(cmd)
    if missing:
        print(f"VAROVANI: Chybi nastroje: {', '.join(missing)}", file=sys.stderr)
        print("Nainstaluj Calibre: https://calibre-ebook.com/", file=sys.stderr)
    if not WEBLIBS_AVAILABLE:
        print("VAROVANI: Doporuceno nainstalovat: pip install requests beautifulsoup4", file=sys.stderr)
    if not TDNDD_AVAILABLE:
        print("VAROVANI: Pro drag & drop nainstaluj: pip install tkinterdnd2", file=sys.stderr)
    app = App()
    app.mainloop()

if __name__ == "__main__":
    main()