import csv
import json
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests

# ── AYARLAR ───────────────────────────────────────────────────────────────────
SOURCE_REPO = os.getenv("SOURCE_REPO", "strouch/Oran-analiz").strip()
SOURCE_BRANCH = os.getenv("SOURCE_BRANCH", "main").strip()
SCAN_LOG_FILE = os.getenv("SCAN_LOG_FILE", "data/iy05_tarama_kayit.json").strip()
OUT_JSON_FILE = os.getenv("OUT_JSON_FILE", "data/iy05_sonuc_log.json").strip()
OUT_CSV_FILE = os.getenv("OUT_CSV_FILE", "data/iy05_sonuc_log.csv").strip()
RESULTS_HTML_FILE = os.getenv("RESULTS_HTML_FILE", "docs/sonuclar.html").strip()
USE_ARCHIVE_FALLBACK = os.getenv("USE_ARCHIVE_FALLBACK", "true").lower() == "true"
USE_MACKOLIK = os.getenv("USE_MACKOLIK", "true").lower() == "true"
MAX_LOOKBACK_DAYS = int(os.getenv("MAX_LOOKBACK_DAYS", "14"))
# Varsayılan olarak kesinleşmiş sonuçlar kilitlidir. Gerekirse true ile yeniden eşleştirilebilir.
RECHECK_COMPLETED = os.getenv("RECHECK_COMPLETED", "false").lower() == "true"
MACKOLIK_TIMEOUT = int(os.getenv("MACKOLIK_TIMEOUT", "20"))

TR_TZ = timezone(timedelta(hours=3))
TR_MAP = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"})

RESULT_FIELDS = (
    "IY", "MS_Skor", "IY05_Sonuc", "IY05_Geldi",
    "Sonuc_Kaynak", "Sonuc_Saat",
)


def _norm_team(name: Any) -> str:
    text = str(name or "").translate(TR_MAP).lower()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    text = re.sub(
        r"\b(fc|cf|sc|fk|sk|ac|as|cd|ca|rc|sv|vfl|vfb|tsv|afc|bk|ik|if|ifk|nk|hjk|ks|ss|us|ud|sd|ad|kv)\b",
        " ", text,
    )
    return re.sub(r"\s+", " ", text).strip()


def _team_flags(name: Any) -> frozenset:
    text = str(name or "").translate(TR_MAP).lower()
    flags = set()
    if re.search(r"\b(u\d{2}|gencler|youth|akademi)\b", text):
        flags.add("YOUTH")
    if re.search(r"\b(kadin|women|ladies|w|\(k\)|\(w\)|femenino|feminin)\b", text):
        flags.add("WOMEN")
    if re.search(r"\b(res|rezerv|reserve|ii|b)\b", text):
        flags.add("RES")
    return frozenset(flags)


def _name_sim(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def _split_title(title: Any) -> Tuple[str, str]:
    parts = re.split(r"\s+[-–—]\s+", str(title or "").strip(), maxsplit=1)
    return (parts[0].strip(), parts[1].strip()) if len(parts) == 2 else (str(title or "").strip(), "")


def _score_pair(value: Any) -> Optional[Tuple[int, int]]:
    """0-0 dahil olmak üzere skorları güvenli biçimde ayrıştırır."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, dict):
        home = value.get("home", value.get("ev", value.get("h")))
        away = value.get("away", value.get("dep", value.get("a")))
        if home is not None and away is not None:
            try:
                h, a = int(home), int(away)
                return (h, a) if h >= 0 and a >= 0 else None
            except (TypeError, ValueError):
                return None
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            h, a = int(value[0]), int(value[1])
            return (h, a) if h >= 0 and a >= 0 else None
        except (TypeError, ValueError):
            return None
    text = str(value).strip()
    if not text or "/" in text:
        return None
    match = re.fullmatch(r"(\d{1,2})\s*[-:]\s*(\d{1,2})", text)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def _fmt_score(pair: Optional[Tuple[int, int]]) -> str:
    return f"{pair[0]}-{pair[1]}" if pair is not None else ""


def _calc_iy05(iy_score: Any, ms_score: Any = "") -> Tuple[str, Optional[int]]:
    """İY 0,5 Üst yalnızca ilk yarı skorundan hesaplanır; 0-0 geçerli sonuçtur."""
    half = _score_pair(iy_score)
    if half is None:
        return "", None
    is_over = int((half[0] + half[1]) >= 1)
    return ("Üst ✅" if is_over else "0-0 ❌"), is_over


def _outcome_value(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return int(value) if isinstance(value, bool) else None
    if str(value).strip() in ("0", "1"):
        return int(str(value).strip())
    return None


def _make_result(date_str: str, code: Any, home: Any, away: Any,
                 iy: Any, ms: Any, source: str) -> Optional[dict]:
    iy_pair = _score_pair(iy)
    ms_pair = _score_pair(ms)
    if iy_pair is None or ms_pair is None:
        return None
    home_s, away_s = str(home or "").strip(), str(away or "").strip()
    if not home_s or not away_s:
        return None
    return {
        "date": date_str,
        "code": str(code or "").strip(),
        "home": home_s,
        "away": away_s,
        "home_n": _norm_team(home_s),
        "away_n": _norm_team(away_s),
        "flags_h": _team_flags(home_s),
        "flags_a": _team_flags(away_s),
        "iy": _fmt_score(iy_pair),
        "ms": _fmt_score(ms_pair),
        "src": source,
    }


def _date_parse(value: Any) -> Optional[date]:
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def _fmt_mackolik_date(day: str) -> str:
    parsed = _date_parse(day)
    return parsed.strftime("%d/%m/%Y") if parsed else day


def _extract_scores_from_mds(match: dict) -> Tuple[str, str]:
    mds = match.get("mds")
    if not isinstance(mds, dict) or not mds:
        return "", ""
    status = str(mds.get("d") or "").strip().lower()
    box = str(mds.get("kutu") or "").strip().upper()
    # mds mevcutsa sadece tamamlanmış maç kutusu kabul edilir.
    if status != "post" or (box and box != "MS"):
        return "", ""
    iy = _score_pair(mds.get("iy"))
    ms = _score_pair(mds.get("s"))
    if isinstance(match.get("olay"), dict):
        olay = match["olay"]
        iy = iy or _score_pair(olay.get("iy"))
        ms = ms or _score_pair(olay.get("s"))
    return _fmt_score(iy), _fmt_score(ms)


def _extract_scores_from_dict(match: dict) -> Tuple[str, str]:
    """Eski/yeni JSON şemaları için kontrollü skor alanı taraması."""
    if not isinstance(match, dict):
        return "", ""
    status_values = []
    for key in ("durum", "status", "state", "d"):
        if match.get(key) is not None:
            status_values.append(str(match.get(key)).strip().lower())
    if status_values and not any(v in {"post", "finished", "ft", "final", "ms", "completed", "bitti"} for v in status_values):
        return "", ""

    pools = [match]
    for key in ("ek", "sonuc", "result", "skor", "score", "macSonucu", "olay", "mds"):
        sub = match.get(key)
        if isinstance(sub, dict):
            pools.append(sub)

    iy_keys = ("iy", "iy_skor", "iySkor", "ht", "ht_score", "htScore", "firstHalf", "ilkYari", "ilkyari")
    ms_keys = ("ms", "ms_skor", "msSkor", "ft", "ft_score", "ftScore", "final", "skor", "score", "macSonucu", "fullTime")
    iy_pair, ms_pair = None, None
    for pool in pools:
        if iy_pair is None:
            for key in iy_keys:
                iy_pair = _score_pair(pool.get(key))
                if iy_pair is not None:
                    break
        if ms_pair is None:
            for key in ms_keys:
                ms_pair = _score_pair(pool.get(key))
                if ms_pair is not None:
                    break

    if iy_pair is None or ms_pair is None:
        for pool in pools:
            for key in ("skor", "score", "sonuc", "result", "ft", "ms"):
                raw = str(pool.get(key) or "").strip()
                match_score = re.search(
                    r"(\d{1,2}\s*[-:]\s*\d{1,2})\s*\(\s*(?:(?:[İIıi][Yy]|HT)\s*)?(\d{1,2}\s*[-:]\s*\d{1,2})\s*\)",
                    raw,
                )
                if match_score:
                    ms_pair = ms_pair or _score_pair(match_score.group(1))
                    iy_pair = iy_pair or _score_pair(match_score.group(2))
                    break

    return _fmt_score(iy_pair), _fmt_score(ms_pair)


# ── GITHUB ───────────────────────────────────────────────────────────────────
def github_get_text(path: str) -> str:
    raw_url = f"https://raw.githubusercontent.com/{SOURCE_REPO}/{SOURCE_BRANCH}/{path}"
    headers = {"Cache-Control": "no-cache", "User-Agent": "Mozilla/5.0"}
    try:
        response = SESSION.get(raw_url, params={"t": int(time.time())}, headers=headers, timeout=30)
        if response.ok:
            return response.text
    except requests.RequestException:
        pass
    api_url = f"https://api.github.com/repos/{SOURCE_REPO}/contents/{path}?ref={SOURCE_BRANCH}"
    response = SESSION.get(
        api_url,
        headers={"Accept": "application/vnd.github.raw+json", "User-Agent": "Mozilla/5.0"},
        timeout=30,
    )
    response.raise_for_status()
    return response.text


def load_json_dict(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except Exception as exc:
        print(f"⚠️ {path} okunamadı; boş kayıtla devam ediliyor: {exc}")
        return {}


def save_json_atomic(path: str, payload: Any) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    temp_path = path + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    os.replace(temp_path, path)


def _date_neighbours(date_str: str) -> List[str]:
    parsed = _date_parse(date_str)
    if parsed is None:
        return [date_str] if date_str else []
    return [
        parsed.strftime("%Y-%m-%d"),
        (parsed + timedelta(days=1)).strftime("%Y-%m-%d"),
        (parsed - timedelta(days=1)).strftime("%Y-%m-%d"),
    ]


# ── MAÇKOLİK SONUÇ KAYNAĞI ────────────────────────────────────────────────────
def _parse_mackolik_array_row(row: list, date_str: str) -> Optional[dict]:
    # Maçkolik'in günlük livedata array şeması: futbol=23, takım=2/4,
    # durum metni=6, devre skoru=7, iddaa kodu=14, saat=16, FT gol=29/30.
    if len(row) < 31:
        return None
    try:
        if int(row[23]) != 1:
            return None
    except (TypeError, ValueError):
        return None

    # Güncel veri şemasında 4/13 durum kodları ve "MS" durumu bitmiş maçı belirtir.
    status_tokens = {str(value).strip().upper() for value in row[:10] if value is not None}
    if "MS" not in status_tokens:
        return None

    home, away = str(row[2] or "").strip(), str(row[4] or "").strip()
    if not home or not away:
        return None
    # Bitmiş maçta Maçkolik boş skor hücresini 0-0 olarak kullanabiliyor.
    iy_raw = row[7] if len(row) > 7 else None
    iy_pair = _score_pair(iy_raw)
    if iy_pair is None and iy_raw in (None, ""):
        iy_pair = (0, 0)
    if iy_pair is None:
        return None

    ft_home, ft_away = row[29], row[30]
    ms_pair = None
    try:
        if ft_home in (None, "") and ft_away in (None, ""):
            ms_pair = (0, 0)
        elif ft_home not in (None, "") and ft_away not in (None, ""):
            ms_pair = (int(ft_home), int(ft_away))
    except (TypeError, ValueError):
        ms_pair = None
    if ms_pair is None:
        return None

    code_value = row[14] if len(row) > 14 else ""
    code = "" if code_value in (None, "", 0, "0") else str(code_value).strip()
    return _make_result(date_str, code, home, away, iy_pair, ms_pair, f"mackolik/{date_str}")


def _parse_mackolik_dict_row(row: dict, date_str: str) -> Optional[dict]:
    if not isinstance(row, dict):
        return None
    state = str(row.get("state") or row.get("status") or "").strip().lower()
    substate = str(row.get("substate") or "").strip().lower()
    status_box = str(row.get("statusBoxContent") or "").strip().upper()
    if substate in {"postponed", "cancelled", "abandoned"} or status_box in {"ERT", "İPT", "IPT", "YRD"}:
        return None
    if state not in {"post", "finished", "ft", "final", "completed", "ms"} and status_box != "MS":
        return None

    score = row.get("score") if isinstance(row.get("score"), dict) else {}
    ht = score.get("ht") if isinstance(score.get("ht"), dict) else row.get("ht")
    iy_pair = _score_pair(ht)
    if iy_pair is None and isinstance(ht, dict):
        iy_pair = _score_pair(ht)
    ms_pair = _score_pair({"home": score.get("home"), "away": score.get("away")})
    if ms_pair is None:
        ms_pair = _score_pair(row.get("fullTime") or row.get("ft") or row.get("scoreText"))
    home_obj = row.get("homeTeam") if isinstance(row.get("homeTeam"), dict) else {}
    away_obj = row.get("awayTeam") if isinstance(row.get("awayTeam"), dict) else {}
    home = row.get("home_team") or home_obj.get("name") or row.get("home") or ""
    away = row.get("away_team") or away_obj.get("name") or row.get("away") or ""
    return _make_result(
        date_str, row.get("iddaaCode") or row.get("code") or row.get("match_code"),
        home, away, iy_pair, ms_pair, f"mackolik/{date_str}",
    )


def _decode_mackolik_payload(payload: Any, date_str: str) -> List[dict]:
    if isinstance(payload, dict):
        rows = payload.get("m")
        if rows is None:
            data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            rows = data.get("matches") or payload.get("matches") or []
            if isinstance(rows, dict):
                rows = list(rows.values())
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = []
    results = []
    for row in rows or []:
        item = _parse_mackolik_array_row(row, date_str) if isinstance(row, list) else _parse_mackolik_dict_row(row, date_str)
        if item:
            results.append(item)
    return results


def load_mackolik_results_for_date(date_str: str) -> List[dict]:
    """Önce yeni vd livedata, sonra eski Mackolik feed uç noktalarını dener."""
    if not USE_MACKOLIK:
        return []
    date_param = _fmt_mackolik_date(date_str)
    urls = [
        ("https://vd.mackolik.com/livedata", {"date": date_param}),
        ("https://goapi.mackolik.com/livedata", {"date": date_param}),
        (
            "https://www.mackolik.com/perform/p0/ajax/components/competition/livescores/json",
            {"sports[]": "Soccer", "matchDate": date_str},
        ),
    ]
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://arsiv.mackolik.com/",
        "Cache-Control": "no-cache",
    }
    errors = []
    for url, params in urls:
        try:
            response = SESSION.get(url, params=params, headers=headers, timeout=MACKOLIK_TIMEOUT)
            if not response.ok:
                errors.append(f"HTTP {response.status_code} ({url.split('/')[2]})")
                continue
            payload = response.json()
            # Eski perform endpoint'i status/success sarmalayıcısı kullanabilir.
            if isinstance(payload, dict) and payload.get("status") not in (None, "success", True, 1):
                errors.append(f"beklenmeyen status={payload.get('status')}")
                continue
            matches = _decode_mackolik_payload(payload, date_str)
            if matches:
                print(f"⚽ Maçkolik {date_str}: {len(matches)} tamamlanmış maç ({url.split('/')[2]})")
                return matches
            # Başarılı boş yanıt, sonraki endpoint'i denemek için hata sayılmaz ama devam eder.
            errors.append(f"{url.split('/')[2]}: tamamlanmış skor bulunamadı")
        except (requests.RequestException, ValueError, json.JSONDecodeError) as exc:
            errors.append(f"{url.split('/')[2]}: {exc}")
        except Exception as exc:
            errors.append(f"{url.split('/')[2]}: {exc}")
    print(f"⚠️ Maçkolik {date_str}: sonuç alınamadı; yedek kaynaklara geçiliyor ({'; '.join(errors[-3:])})")
    return []


# ── GÜNLÜK GITHUB JSON ────────────────────────────────────────────────────────
def load_veri_results_for_date(date_str: str) -> List[dict]:
    try:
        raw = json.loads(github_get_text(f"veri/{date_str}.json"))
    except Exception as exc:
        print(f"ℹ️ veri/{date_str}.json alınamadı: {exc}")
        return []

    if isinstance(raw, list):
        matches = raw
    elif isinstance(raw, dict):
        matches = raw.get("maclar") or raw.get("sonuclar") or raw.get("matches") or []
    else:
        matches = []

    results = []
    for match in matches:
        if not isinstance(match, dict):
            continue
        mds = match.get("mds")
        if isinstance(mds, dict) and mds:
            iy_score, ms_score = _extract_scores_from_mds(match)
            # mds varsa ama henüz post değilse diğer tahmin/olay alanlarından sonuç üretme.
            if str(mds.get("d") or "").strip().lower() != "post":
                continue
            if not (iy_score and ms_score):
                # Post durumundaki mds eksik alanı, aynı maçın diğer kesin sonuç alanlarından tamamlanabilir.
                iy_score, ms_score = _extract_scores_from_dict({**match, "state": "post"})
        else:
            iy_score, ms_score = _extract_scores_from_dict(match)
        if not (iy_score and ms_score):
            continue

        code = str(match.get("kod") or match.get("code") or "").strip()
        home = str(match.get("ev") or match.get("home") or "").strip()
        away = str(match.get("dep") or match.get("away") or "").strip()
        if not (home and away):
            home, away = _split_title(match.get("mac") or match.get("title") or match.get("matchName"))
        item = _make_result(date_str, code, home, away, iy_score, ms_score, f"veri/{date_str}.json")
        if item:
            results.append(item)
    if results:
        print(f"📄 GitHub JSON {date_str}: {len(results)} tamamlanmış maç")
    return results


def _merge_result_sources(primary: List[dict], secondary: List[dict]) -> List[dict]:
    """Aynı maçı kodla, kod yoksa takım adlarıyla tekilleştirir; primary önceliklidir."""
    merged = list(primary)
    for candidate in secondary:
        duplicate = False
        for existing in merged:
            if candidate.get("code") and existing.get("code") == candidate.get("code"):
                duplicate = True
                break
            if candidate["date"] == existing["date"] and candidate["flags_h"] == existing["flags_h"] and candidate["flags_a"] == existing["flags_a"]:
                home_sim = _name_sim(candidate["home_n"], existing["home_n"])
                away_sim = _name_sim(candidate["away_n"], existing["away_n"])
                if home_sim >= 0.86 and away_sim >= 0.86:
                    duplicate = True
                    break
        if not duplicate:
            merged.append(candidate)
    return merged


# ── ARŞİV FALLBACK ────────────────────────────────────────────────────────────
def _parse_meta_date(value: Any) -> Optional[date]:
    return _date_parse(value)


def _normalize_archive_day(raw: Any, target_dates: set, reference_date: date) -> str:
    text = str(raw or "").strip()
    full = _date_parse(text)
    if full:
        out = full.strftime("%Y-%m-%d")
        return out if out in target_dates else ""
    match = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})", text)
    if not match:
        return ""
    day, month = int(match.group(1)), int(match.group(2))
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return ""
    # Hedef günlerin yılını esas al. Aralık/Ocak geçişleri de bu sayede doğru eşleşir.
    candidate_years = {reference_date.year - 1, reference_date.year, reference_date.year + 1}
    for target in target_dates:
        parsed = _date_parse(target)
        if parsed:
            candidate_years.add(parsed.year)
    for year in sorted(candidate_years):
        try:
            candidate = date(year, month, day).strftime("%Y-%m-%d")
        except ValueError:
            continue
        if candidate in target_dates:
            return candidate
    return ""


def list_archive_files() -> List[str]:
    api_url = f"https://api.github.com/repos/{SOURCE_REPO}/contents/arsiv?ref={SOURCE_BRANCH}"
    try:
        response = SESSION.get(api_url, headers={"Accept": "application/vnd.github+json", "User-Agent": "Mozilla/5.0"}, timeout=30)
        response.raise_for_status()
        files = []
        for entry in response.json():
            name = str(entry.get("name", ""))
            match = re.fullmatch(r"veri_(\d+)\.js", name)
            if match and int(match.group(1)) >= 2:
                files.append((int(match.group(1)), f"arsiv/{name}"))
        if files:
            return [path for _, path in sorted(files)]
    except Exception as exc:
        print(f"⚠️ GitHub arşiv dosya listesi alınamadı; sıralı dosya taraması deneniyor: {exc}")

    paths, missing = [], 0
    for index in range(2, 101):
        path = f"arsiv/veri_{index}.js"
        try:
            url = f"https://raw.githubusercontent.com/{SOURCE_REPO}/{SOURCE_BRANCH}/{path}"
            response = SESSION.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
            if response.status_code == 404:
                missing += 1
                if missing >= 3:
                    break
            elif response.ok:
                missing = 0
                paths.append(path)
        except requests.RequestException:
            missing += 1
            if missing >= 3:
                break
    return paths


def load_archive_results(target_dates: Iterable[str]) -> Dict[str, List[dict]]:
    targets = set(target_dates)
    by_date = {day: [] for day in targets}
    if not targets:
        return by_date

    reference_date = max((_date_parse(day) for day in targets if _date_parse(day)), default=datetime.now(TR_TZ).date())
    meta = {}
    try:
        first = github_get_text("arsiv/veri_1.js")
        meta_match = re.search(r"const\s+META\s*=\s*(\{.*?\});", first, re.S)
        if meta_match:
            meta = json.loads(meta_match.group(1))
        meta_last = _parse_meta_date(meta.get("son"))
        if meta_last and meta_last > reference_date:
            reference_date = meta_last
    except Exception as exc:
        print(f"⚠️ Arşiv META okunamadı: {exc}")

    paths = list_archive_files()
    if not paths:
        print("⚠️ Arşiv fallback: arsiv/veri_N.js dosyası bulunamadı.")
        return by_date

    d_file_count, invalid_rows, total_target_rows = 0, 0, 0
    for path in paths:
        try:
            text = github_get_text(path).strip()
        except Exception as exc:
            print(f"⚠️ {path} indirilemedi: {exc}")
            continue
        # Yardımcı A/C/IM/SKR dosyalarını dışarıda bırak; yalnızca ana maç D.push verisi.
        if not re.search(r"\bD\s*\.push\s*\(", text):
            continue
        match = re.search(r"D\s*\.push\s*\((.*)\);\s*$", text, re.S)
        if not match:
            print(f"⚠️ {path}: D.push bloğu çözümlenemedi.")
            continue
        try:
            chunk = json.loads("[" + match.group(1) + "]")
        except json.JSONDecodeError as exc:
            print(f"⚠️ {path}: JSON ayrıştırma hatası: {exc}")
            continue
        d_file_count += 1
        for row in chunk:
            if not isinstance(row, list) or len(row) < 10:
                invalid_rows += 1
                continue
            parts = str(row[9] or "").split("|")
            if len(parts) < 3:
                invalid_rows += 1
                continue
            match_date = _normalize_archive_day(parts[0], targets, reference_date)
            if not match_date:
                continue
            try:
                ht_home, ht_away, ft_home, ft_away = (int(row[5]), int(row[6]), int(row[7]), int(row[8]))
                if min(ht_home, ht_away, ft_home, ft_away) < 0:
                    continue
            except (TypeError, ValueError):
                continue
            home, away = parts[1].strip(), parts[2].strip()
            item = _make_result(
                match_date, "", home, away,
                f"{ht_home}-{ht_away}", f"{ft_home}-{ft_away}", path,
            )
            if item:
                by_date.setdefault(match_date, []).append(item)
                total_target_rows += 1

    print(
        f"🗃️ Arşiv fallback: {d_file_count} D.push dosyası | hedef tarih adayı={total_target_rows} | "
        f"geçersiz satır={invalid_rows} | hedef gün={len(targets)}"
    )
    return by_date


# ── MAÇ EŞLEŞTİRME ────────────────────────────────────────────────────────────
def find_match_result(record: dict, candidates_by_date: Dict[str, List[dict]]) -> Optional[dict]:
    match_date = str(record.get("Tarih", "")).strip()
    base_date = _date_parse(match_date)
    if base_date is None:
        return None
    code = str(record.get("Kod", "")).strip()
    home, away = _split_title(record.get("Maç", ""))
    home_n, away_n = _norm_team(home), _norm_team(away)
    flags_home, flags_away = _team_flags(home), _team_flags(away)

    dates = [base_date.strftime("%Y-%m-%d")]
    dates.extend([
        (base_date + timedelta(days=1)).strftime("%Y-%m-%d"),
        (base_date - timedelta(days=1)).strftime("%Y-%m-%d"),
    ])

    if code:
        for candidate_date in dates:
            for candidate in candidates_by_date.get(candidate_date, []):
                if candidate.get("code") and str(candidate["code"]) == code:
                    # Kod çakışmasına karşı takım adları da kontrol edilir.
                    sh = _name_sim(home_n, candidate.get("home_n", ""))
                    sa = _name_sim(away_n, candidate.get("away_n", ""))
                    if sh >= 0.45 and sa >= 0.45:
                        return candidate

    best, best_score = None, 0.0
    for candidate_date in dates:
        day_bonus = 0.05 if candidate_date == match_date else 0.0
        for candidate in candidates_by_date.get(candidate_date, []):
            if candidate.get("flags_h", frozenset()) != flags_home or candidate.get("flags_a", frozenset()) != flags_away:
                continue
            sh = _name_sim(home_n, candidate.get("home_n", ""))
            sa = _name_sim(away_n, candidate.get("away_n", ""))
            if sh < 0.60 or sa < 0.60:
                continue
            score = (sh + sa) / 2.0 + day_bonus
            if score > best_score:
                best, best_score = candidate, score
        if best and candidate_date == match_date and best_score >= 0.90:
            return best
    return best if best_score >= 0.72 else None


# ── DOSYA ÇIKTILARI ───────────────────────────────────────────────────────────
def save_csv(path: str, rows: List[dict]) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    columns = [
        "Tarih", "Saat", "Kod", "Maç", "Lig", "Alarm",
        "Acilis_MS", "Kapanis_MS", "Kapanis_AÜ", "Kapanis_Saat", "Son_Tarama",
        "Secili_Marj", "M2_n", "M2_Pct", "M2_S00", "M4_n", "M4_Pct", "M4_S00",
        "M8_n", "M8_Pct", "M8_S00", "M15_n", "M15_Pct", "M15_S00",
        "Secili_n", "Secili_Pct", "Secili_S00", "IY", "MS_Skor", "IY05_Sonuc",
        "IY05_Geldi", "Sonuc_Kaynak", "Sonuc_Saat",
    ]
    extra = sorted({key for row in rows for key in row if key not in columns})
    with open(path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns + extra, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _safe_json(value: Any) -> str:
    return (
        json.dumps(value, ensure_ascii=False)
        .replace("</", "<\\/")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _series_number(value: Any) -> int:
    if value is None or value == "" or isinstance(value, bool):
        return -1
    try:
        number = int(value)
        return number if number >= 0 else -1
    except (TypeError, ValueError):
        return -1


def _fmt_margin(record: dict, margin: int) -> str:
    count = record.get(f"M{margin}_n", 0)
    pct = record.get(f"M{margin}_Pct", 0)
    streak = record.get(f"M{margin}_S00", "")
    try:
        count = int(count or 0)
    except (TypeError, ValueError):
        count = 0
    if count <= 0:
        return "–"
    try:
        pct_text = f"%{float(pct or 0):.1f}".replace(".", ",")
    except (TypeError, ValueError):
        pct_text = "%0,0"
    streak_text = "–" if streak in (None, "") else str(streak)
    return f"{count} | {pct_text} | {streak_text}"


def build_results_html(now_tr: datetime, rows: List[dict], source_info: str) -> str:
    finished = [row for row in rows if _outcome_value(row.get("IY05_Geldi")) in (0, 1)]
    pending = [row for row in rows if _outcome_value(row.get("IY05_Geldi")) not in (0, 1)]
    hits = sum(1 for row in finished if _outcome_value(row.get("IY05_Geldi")) == 1)
    misses = len(finished) - hits
    alarm_finished = [row for row in finished if int(row.get("Alarm") or 0) == 1]
    alarm_hits = sum(1 for row in alarm_finished if _outcome_value(row.get("IY05_Geldi")) == 1)

    streak_groups = {"s0": [], "s1": [], "s2": []}
    for row in finished:
        streak = _series_number(row.get("M4_S00"))
        if streak == 0:
            streak_groups["s0"].append(row)
        elif streak == 1:
            streak_groups["s1"].append(row)
        elif streak >= 2:
            streak_groups["s2"].append(row)

    def rate(group: List[dict]) -> float:
        return round(100.0 * sum(1 for row in group if _outcome_value(row.get("IY05_Geldi")) == 1) / len(group), 1) if group else 0.0

    meta = {
        "updated": now_tr.strftime("%d.%m.%Y %H:%M TR"),
        "total": len(rows), "finished": len(finished), "pending": len(pending),
        "hits": hits, "miss": misses,
        "pct": round(100.0 * hits / len(finished), 1) if finished else 0.0,
        "alertFin": len(alarm_finished), "alertHit": alarm_hits,
        "alertPct": round(100.0 * alarm_hits / len(alarm_finished), 1) if alarm_finished else 0.0,
        "s0Fin": len(streak_groups["s0"]), "s0Hit": sum(1 for row in streak_groups["s0"] if _outcome_value(row.get("IY05_Geldi")) == 1), "s0Pct": rate(streak_groups["s0"]),
        "s1Fin": len(streak_groups["s1"]), "s1Hit": sum(1 for row in streak_groups["s1"] if _outcome_value(row.get("IY05_Geldi")) == 1), "s1Pct": rate(streak_groups["s1"]),
        "s2Fin": len(streak_groups["s2"]), "s2Hit": sum(1 for row in streak_groups["s2"] if _outcome_value(row.get("IY05_Geldi")) == 1), "s2Pct": rate(streak_groups["s2"]),
        "sourceInfo": source_info,
    }

    ui_rows = []
    for row in rows:
        outcome = _outcome_value(row.get("IY05_Geldi"))
        ui_rows.append({
            "date": row.get("Tarih", ""), "time": row.get("Saat", ""),
            "code": str(row.get("Kod", "")), "match": row.get("Maç", ""),
            "lig": row.get("Lig", ""), "alarm": int(row.get("Alarm") or 0),
            "kMs": row.get("Kapanis_MS", ""), "kAu": row.get("Kapanis_AÜ", ""),
            "m2": _fmt_margin(row, 2), "m4": _fmt_margin(row, 4), "m8": _fmt_margin(row, 8), "m15": _fmt_margin(row, 15),
            "s2": _series_number(row.get("M2_S00")), "s4": _series_number(row.get("M4_S00")),
            "s8": _series_number(row.get("M8_S00")), "s15": _series_number(row.get("M15_S00")),
            "iy": row.get("IY", ""), "ms": row.get("MS_Skor", ""),
            "sonuc": row.get("IY05_Sonuc", ""), "hit": outcome if outcome is not None else -1,
            "src": row.get("Sonuc_Kaynak", ""),
        })

    template = r'''<!doctype html>
<html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>İY 0,5 Üst — Sonuç &amp; Başarı Özeti</title>
<style>
:root{--bg:#f4f3ef;--card:#fff;--ink:#1d1d1b;--muted:#66645e;--line:#e2dfd7;--acc:#1f6f5c;--accbg:#e4f2ed;--hit:#15803d;--hitbg:#dcfce7;--miss:#991b1b;--missbg:#fee2e2;--warn:#b45309;--warnbg:#fdf2df}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;font-size:14px;line-height:1.4}
.wrap{max-width:1500px;margin:0 auto;padding:14px}.hdr{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px;margin-bottom:12px}
.hdrtop{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}h1{margin:0;font-size:19px}.back{font-size:12.5px;color:var(--acc);text-decoration:none;font-weight:600;border:1px solid #bddfd3;background:var(--accbg);padding:5px 10px;border-radius:8px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin-top:10px}.st{background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:8px 10px;font-variant-numeric:tabular-nums}.st span{display:block;font-size:11px;color:var(--muted)}.st b{font-size:17px}.st.hit{background:var(--hitbg);border-color:#86efac;color:var(--hit)}.st.al{background:var(--warnbg);border-color:#f0c987;color:var(--warn)}
.note{font-size:12px;color:var(--muted);margin-top:8px}.ctrl{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:10px;position:sticky;top:0;z-index:10;background:var(--bg);padding:6px 0}.ctrl input{flex:1 1 220px;padding:9px 12px;border:1px solid var(--line);border-radius:10px;background:#fff;font-size:14px}.chips{display:flex;flex-wrap:wrap;gap:6px}.chip{border:1px solid var(--line);background:#fff;color:var(--ink);padding:7px 11px;border-radius:999px;font-size:12px;font-weight:600;cursor:pointer}.chip.on{background:var(--acc);border-color:var(--acc);color:#fff}
.tbl{background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:auto;max-height:76vh}table{width:100%;border-collapse:collapse;font-size:12.5px;font-variant-numeric:tabular-nums}th{position:sticky;top:0;background:var(--acc);color:#fff;text-align:left;padding:9px 8px;white-space:nowrap}td{padding:8px;border-top:1px solid var(--line);white-space:nowrap;vertical-align:top}tr.hit td{background:var(--hitbg)}tr.miss td{background:var(--missbg)}tr.al td:first-child{border-left:4px solid var(--warn)}
.cards{display:none;flex-direction:column;gap:9px}.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px}.card.hit{background:var(--hitbg);border-color:#86efac}.card.miss{background:var(--missbg);border-color:#fca5a5}.card.al{border-left:4px solid var(--warn)}.ct{display:flex;justify-content:space-between;gap:8px;font-weight:700;font-size:15px}.cm{font-size:12px;color:var(--muted);margin:3px 0 7px}.badge{display:inline-block;font-size:11px;font-weight:700;padding:2px 7px;border-radius:6px;white-space:nowrap}.b-hit{background:var(--hit);color:#fff}.b-miss{background:var(--miss);color:#fff}.b-wait{background:var(--warnbg);color:var(--warn)}.b-al{background:var(--warn);color:#fff;margin-right:4px}.ser-hi{display:inline-block;padding:1px 5px;border-radius:5px;background:#fee2e2;color:#991b1b;font-weight:700}.grid{display:grid;grid-template-columns:1fr 1fr;gap:6px;font-size:12px;font-variant-numeric:tabular-nums}
@media(max-width:959px){.tbl{display:none}.cards{display:flex}.wrap{padding:10px}}
</style></head><body><div class="wrap">
<div class="hdr"><div class="hdrtop"><h1>📈 İY 0,5 Üst — Sonuç &amp; Başarı Özeti</h1><a class="back" href="./index.html">← Canlı Tarama</a></div><div class="stats" id="stats"></div><div class="note" id="note"></div></div>
<div class="ctrl"><input id="q" type="search" placeholder="Takım, lig, tarih veya kod ara..."><div class="chips" id="chips">
<button class="chip on" data-f="all">Tümü</button><button class="chip" data-f="hit">Üst Gelen</button><button class="chip" data-f="miss">0-0 Biten</button><button class="chip" data-f="alert">Alarm Olan</button><button class="chip" data-f="ser2">±%4 Seri ≥ 2</button><button class="chip" data-f="wait">Bekleyen</button></div></div>
<div class="tbl"><table><thead><tr><th>Tarih</th><th>Saat</th><th>Kod</th><th>Maç</th><th>Kapanış MS</th><th>2,5 A/Ü</th><th>±%2 (n|%|S)</th><th>±%4 (n|%|S)</th><th>±%8 (n|%|S)</th><th>İY</th><th>MS Skor</th><th>İY 0,5</th><th>Kaynak</th></tr></thead><tbody id="tb"></tbody></table></div>
<div class="cards" id="cards"></div></div>
<script>
const M=__META__;const R=__ROWS__;let mode="all";
const esc=s=>String(s==null?"":s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;").replace(/'/g,"&#39;");
const fmtM=(value,streak)=>{const parts=String(value).split(" | ");if(streak>=2&&parts.length===3)return esc(parts[0]+" | "+parts[1]+" | ")+'<span class="ser-hi">'+esc(parts[2])+'</span>';return esc(value)};
const stats=[ ["Toplam Kayıt",M.total,""],["Sonuçlanan",M.finished,""],["Bekleyen",M.pending,""],["Üst | 0-0",M.hits+" | "+M.miss,""],["Genel Başarı",M.hits+"/"+M.finished+" (%"+M.pct+")",M.hits>0?"hit":""],["Alarm Başarı",M.alertHit+"/"+M.alertFin+" (%"+M.alertPct+")",M.alertHit>0?"al":""]];
document.getElementById("stats").innerHTML=stats.map(x=>'<div class="st '+x[2]+'"><span>'+esc(x[0])+'</span><b>'+esc(x[1])+'</b></div>').join("");
const serInfo="±%4 0-0 Serisi — S=0: "+M.s0Hit+"/"+M.s0Fin+" (%"+M.s0Pct+") · S=1: "+M.s1Hit+"/"+M.s1Fin+" (%"+M.s1Pct+") · S≥2: "+M.s2Hit+"/"+M.s2Fin+" (%"+M.s2Pct+")";
document.getElementById("note").textContent="Son kontrol: "+M.updated+" · "+M.sourceInfo+" · "+serInfo+" · Sonuçlarda 0-0 tamamlanmış ve başarısız sonuç olarak sayılır.";
function render(){const q=document.getElementById("q").value.trim().toLowerCase();const data=R.filter(r=>{if(mode==="hit"&&r.hit!==1)return false;if(mode==="miss"&&r.hit!==0)return false;if(mode==="alert"&&r.alarm!==1)return false;if(mode==="ser2"&&r.s4<2)return false;if(mode==="wait"&&r.hit!==-1)return false;if(q&&(r.match+" "+r.lig+" "+r.code+" "+r.date).toLowerCase().indexOf(q)===-1)return false;return true});
 document.getElementById("tb").innerHTML=data.length?data.map(r=>{const al=r.alarm?'<span class="badge b-al">ALARM</span>':"";const cls=(r.hit===1?"hit ":r.hit===0?"miss ":"")+(r.alarm?"al":"");return '<tr class="'+cls+'"><td>'+esc(r.date)+'</td><td>'+esc(r.time)+'</td><td>'+esc(r.code)+'</td><td><b>'+al+esc(r.match)+'</b></td><td>'+esc(r.kMs)+'</td><td>'+esc(r.kAu)+'</td><td>'+fmtM(r.m2,r.s2)+'</td><td>'+fmtM(r.m4,r.s4)+'</td><td>'+fmtM(r.m8,r.s8)+'</td><td>'+esc(r.iy||"–")+'</td><td>'+esc(r.ms||"–")+'</td><td><b>'+esc(r.sonuc||"Bekliyor")+'</b></td><td>'+esc(r.src||"–")+'</td></tr>'}).join(""):'<tr><td colspan="13" style="text-align:center;padding:24px;color:#666">Kayıt yok.</td></tr>';
 document.getElementById("cards").innerHTML=data.map(r=>{const al=r.alarm?'<span class="badge b-al">ALARM</span>':"";const bd=r.hit===1?'<span class="badge b-hit">'+esc(r.sonuc)+'</span>':r.hit===0?'<span class="badge b-miss">'+esc(r.sonuc)+'</span>':'<span class="badge b-wait">Bekliyor</span>';const cls=(r.hit===1?"hit ":r.hit===0?"miss ":"")+(r.alarm?"al":"");return '<div class="card '+cls+'"><div class="ct"><span>'+al+esc(r.match)+'</span>'+bd+'</div><div class="cm">'+esc(r.date)+' '+esc(r.time)+' · Kod '+esc(r.code)+' · Kapanış: '+esc(r.kMs)+'</div><div class="grid"><div><b>±%2:</b> '+fmtM(r.m2,r.s2)+'</div><div><b>±%4:</b> '+fmtM(r.m4,r.s4)+'</div><div><b>±%8:</b> '+fmtM(r.m8,r.s8)+'</div><div><b>İY/MS:</b> '+esc(r.iy||"–")+' / '+esc(r.ms||"–")+'</div><div><b>Kaynak:</b> '+esc(r.src||"–")+'</div></div></div>'}).join("")}
document.getElementById("q").addEventListener("input",render);document.querySelectorAll("#chips .chip").forEach(b=>b.addEventListener("click",()=>{document.querySelectorAll("#chips .chip").forEach(x=>x.classList.remove("on"));b.classList.add("on");mode=b.dataset.f;render()}));render();
</script></body></html>'''
    return template.replace("__META__", _safe_json(meta)).replace("__ROWS__", _safe_json(ui_rows))


# ── ANA AKIŞ ─────────────────────────────────────────────────────────────────
def _canonical_key(record: dict) -> str:
    event_date = str(record.get("Tarih", "")).strip()
    code = str(record.get("Kod", "")).strip()
    identity = code or _norm_team(record.get("Maç", ""))
    return f"{event_date}_{identity}"


def _merge_scan_log(scan_map: dict, out_map: dict) -> dict:
    for old_key, scan_record in scan_map.items():
        if not isinstance(scan_record, dict):
            continue
        key = _canonical_key(scan_record) or str(old_key)
        if not key.strip("_"):
            key = str(old_key)
        previous = out_map.get(key)
        if previous is None:
            previous = out_map.get(old_key, {})
        merged = {**(previous if isinstance(previous, dict) else {}), **scan_record}
        # Önceden kesinleşmiş sonuçları yeni tarama kayıtları ezemez. 0 da geçerli sonuçtur.
        for field in RESULT_FIELDS:
            if isinstance(previous, dict) and previous.get(field) not in (None, ""):
                merged[field] = previous[field]
        out_map[key] = merged
    return out_map


def main() -> None:
    now_tr = datetime.now(TR_TZ)
    now_str = now_tr.strftime("%Y-%m-%d %H:%M")
    scan_map = load_json_dict(SCAN_LOG_FILE)
    out_map = load_json_dict(OUT_JSON_FILE)
    _merge_scan_log(scan_map, out_map)

    cutoff = now_tr.date() - timedelta(days=MAX_LOOKBACK_DAYS)
    pending_records = []
    for key, record in out_map.items():
        if not isinstance(record, dict):
            continue
        record_date = _date_parse(record.get("Tarih"))
        if record_date is None or record_date < cutoff:
            continue
        if not RECHECK_COMPLETED and _outcome_value(record.get("IY05_Geldi")) in (0, 1):
            continue
        pending_records.append((key, record))

    query_dates = set()
    for _, record in pending_records:
        query_dates.update(_date_neighbours(str(record.get("Tarih", ""))))
    max_query_date = (now_tr.date() + timedelta(days=1)).strftime("%Y-%m-%d")
    query_dates = sorted(day for day in query_dates if day <= max_query_date)

    mackolik_by_date: Dict[str, List[dict]] = {}
    veri_by_date: Dict[str, List[dict]] = {}
    mackolik_count = 0
    veri_count = 0

    if query_dates:
        print(f"🔎 Sonuç kaynakları taranıyor: {len(query_dates)} tarih | bekleyen maç: {len(pending_records)}")
    for day in query_dates:
        mackolik_items = load_mackolik_results_for_date(day)
        if mackolik_items:
            mackolik_by_date[day] = mackolik_items
            mackolik_count += len(mackolik_items)
        veri_items = load_veri_results_for_date(day)
        if veri_items:
            veri_by_date[day] = veri_items
            veri_count += len(veri_items)

    # Öncelik: Maçkolik → günlük GitHub JSON → tarihsel arşiv.
    matched_keys = set()
    matched_mackolik = matched_veri = matched_archive = 0
    for key, record in pending_records:
        match = find_match_result(record, mackolik_by_date)
        source_counter = "mackolik"
        if match is None:
            match = find_match_result(record, veri_by_date)
            source_counter = "veri"
        if match is not None:
            outcome, hit = _calc_iy05(match["iy"], match.get("ms", ""))
            if hit in (0, 1):
                record.update({
                    "IY": match["iy"], "MS_Skor": match.get("ms", ""),
                    "IY05_Sonuc": outcome, "IY05_Geldi": hit,
                    "Sonuc_Kaynak": match["src"], "Sonuc_Saat": now_str,
                })
                matched_keys.add(key)
                if source_counter == "mackolik":
                    matched_mackolik += 1
                else:
                    matched_veri += 1

    archive_candidates = 0
    still_pending = [
        (key, record) for key, record in pending_records
        if key not in matched_keys and _outcome_value(record.get("IY05_Geldi")) not in (0, 1)
    ]
    archive_dates = set()
    for _, record in still_pending:
        archive_dates.update(_date_neighbours(str(record.get("Tarih", ""))))
    archive_by_date: Dict[str, List[dict]] = {}
    if USE_ARCHIVE_FALLBACK and archive_dates:
        archive_by_date = load_archive_results(archive_dates)
        archive_candidates = sum(len(items) for items in archive_by_date.values())
        for key, record in still_pending:
            match = find_match_result(record, archive_by_date)
            if match is None:
                continue
            outcome, hit = _calc_iy05(match["iy"], match.get("ms", ""))
            if hit in (0, 1):
                record.update({
                    "IY": match["iy"], "MS_Skor": match.get("ms", ""),
                    "IY05_Sonuc": outcome, "IY05_Geldi": hit,
                    "Sonuc_Kaynak": match["src"], "Sonuc_Saat": now_str,
                })
                matched_keys.add(key)
                matched_archive += 1

    rows = sorted(
        [record for record in out_map.values() if isinstance(record, dict)],
        key=lambda record: (
            str(record.get("Tarih", "")),
            str(record.get("Saat", "")),
            str(record.get("Maç", "")),
        ),
        reverse=True,
    )
    save_json_atomic(OUT_JSON_FILE, out_map)
    save_csv(OUT_CSV_FILE, rows)

    finished_count = sum(1 for row in rows if _outcome_value(row.get("IY05_Geldi")) in (0, 1))
    source_info = (
        f"Maçkolik aday: {mackolik_count} / eşleşen: {matched_mackolik} · "
        f"veri JSON aday: {veri_count} / eşleşen: {matched_veri} · "
        f"arşiv aday: {archive_candidates} / eşleşen: {matched_archive} · "
        f"toplam yeni sonuç: {matched_mackolik + matched_veri + matched_archive}"
    )

    html_output = build_results_html(now_tr, rows, source_info)
    parent = os.path.dirname(RESULTS_HTML_FILE)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(RESULTS_HTML_FILE, "w", encoding="utf-8") as handle:
        handle.write(html_output)

    print(
        f"✅ İY 0,5 sonuç takip tamam: kayıt={len(rows)} | sonuçlanan={finished_count} | "
        f"bekleyen={len(rows) - finished_count} | Maçkolik={matched_mackolik} | "
        f"JSON={matched_veri} | Arşiv={matched_archive}"
    )
    print(f"📄 Çıktılar: {OUT_JSON_FILE} | {OUT_CSV_FILE} | {RESULTS_HTML_FILE}")


if __name__ == "__main__":
    main()
