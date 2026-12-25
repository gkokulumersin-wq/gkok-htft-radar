import html
import json
import math
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests

# ── AYARLAR ───────────────────────────────────────────────────────────────────
TARIH_FILTRE = os.getenv("TARIH_FILTRE", "BUGUN").strip()
TOLERANS_YUZDE = int(float(os.getenv("TOLERANS_YUZDE", "4")))
MIN_BENZER_MAC = int(os.getenv("MIN_BENZER_MAC", "50"))
MIN_IY05_YUZDE = float(os.getenv("MIN_IY05_YUZDE", "0"))
SIRALA_BY = os.getenv("SIRALA_BY", "SECILI_MARJ_YUZDE").strip().upper()

# Alarm: hem ±%2 hem ±%4 örneklemlerinde İY 0,5 Üst yüzdesi eşikten büyük olmalı.
ALARM_MIN_PCT = float(os.getenv("ALARM_MIN_PCT", "85"))
ALARM_MIN_N = int(os.getenv("ALARM_MIN_N", "1"))
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
FORCE_SEND = os.getenv("FORCE_SEND", "false").lower() == "true"

KULLAN_25_ALT = os.getenv("KULLAN_25_ALT", "true").lower() == "true"
KULLAN_25_UST = os.getenv("KULLAN_25_UST", "true").lower() == "true"
KULLAN_KG = os.getenv("KULLAN_KG", "false").lower() == "true"
KULLAN_IY = os.getenv("KULLAN_IY", "false").lower() == "true"
ALT_UST_TERS = os.getenv("ALT_UST_TERS", "false").lower() == "true"

# Çok az sayıda oranla benzerlik aramak sahte yüksek yüzdeler üretebilir.
# En az 3 piyasa oranı bulunamazsa maç listede kalır, fakat istatistik üretilmez.
MIN_ORAN_KONTROL = int(os.getenv("MIN_ORAN_KONTROL", "3"))

MTID_25 = int(os.getenv("MTID_25", "12"))
MTID_KG = int(os.getenv("MTID_KG", "38"))
MTID_IY = int(os.getenv("MTID_IY", "7"))

GITHUB_REPO = os.getenv("GITHUB_REPO", "strouch/Oran-analiz").strip()
GITHUB_BRANCH = os.getenv("GITHUB_BRANCH", "main").strip()
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_EKSIK_EKLE = os.getenv("GITHUB_EKSIK_EKLE", "true").lower() == "true"
GITHUB_YEDEK = os.getenv("GITHUB_YEDEK", "true").lower() == "true"

GECMIS_GOSTER_DK = int(os.getenv("GECMIS_GOSTER_DK", "150"))
CACHE_SAKLAMA_SAAT = int(os.getenv("CACHE_SAKLAMA_SAAT", "36"))

STATE_FILE = os.getenv("STATE_FILE", "state.json").strip()
README_FILE = os.getenv("README_FILE", "README.md").strip()
PAGES_FILE = os.getenv("PAGES_FILE", "docs/index.html").strip()
SCAN_LOG_FILE = os.getenv("SCAN_LOG_FILE", "data/iy05_tarama_kayit.json").strip()

TR_TZ = timezone(timedelta(hours=3))
MARJLAR = [2, 4, 8, 15]
SECILI_MARJ = TOLERANS_YUZDE if TOLERANS_YUZDE in MARJLAR else 4
_TR_MAP = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Mozilla/5.0"})


# ── GENEL YARDIMCILAR ─────────────────────────────────────────────────────────
def _gh_headers(accept: Optional[str] = None) -> Dict[str, str]:
    headers = {"User-Agent": "Mozilla/5.0", "Cache-Control": "no-cache"}
    if accept:
        headers["Accept"] = accept
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return headers


def tr_f(value: Any, dec: int = 2) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "–"
    if not math.isfinite(number) or number <= 0:
        return "–"
    return f"{number:.{dec}f}".replace(".", ",")


def parse_odd(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        number = float(str(value).strip().replace(",", "."))
        return number if math.isfinite(number) and 1.01 < number < 1000.0 else None
    except (TypeError, ValueError):
        return None


def parse_float_or_none(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        number = float(str(value).strip().replace(",", "."))
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _norm_team(name: Any) -> str:
    text = str(name or "").translate(_TR_MAP).lower()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    text = re.sub(
        r"\b(fc|cf|sc|fk|sk|ac|as|cd|ca|rc|sv|vfl|vfb|tsv|afc|bk|ik|if|ifk|nk|hjk|ks|ss|us|ud|sd|ad|kv)\b",
        " ",
        text,
    )
    return re.sub(r"\s+", " ", text).strip()


def _team_flags(name: Any) -> frozenset:
    text = str(name or "").translate(_TR_MAP).lower()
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


def _pair_sim(match_str: str, home: str, away: str) -> float:
    parts = re.split(r"\s+[-–]\s+", str(match_str or ""), maxsplit=1)
    if len(parts) != 2:
        return 0.0
    home_sim = _name_sim(_norm_team(parts[0]), _norm_team(home))
    away_sim = _name_sim(_norm_team(parts[1]), _norm_team(away))
    return (home_sim + away_sim) / 2.0


def match_nesine_event(
    code: str,
    match_str: str,
    json_date_str: str,
    by_code: Dict[str, dict],
    all_events: List[dict],
) -> Optional[dict]:
    try:
        json_date = datetime.strptime(json_date_str, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        json_date = None

    if code and str(code) in by_code:
        candidate = by_code[str(code)]
        if _pair_sim(match_str, candidate.get("home", ""), candidate.get("away", "")) >= 0.35:
            return candidate

    parts = re.split(r"\s+[-–]\s+", str(match_str or ""), maxsplit=1)
    if len(parts) != 2:
        return None
    home_raw, away_raw = parts[0].strip(), parts[1].strip()
    home_norm, away_norm = _norm_team(home_raw), _norm_team(away_raw)
    home_flags, away_flags = _team_flags(home_raw), _team_flags(away_raw)

    best, best_score = None, 0.0
    for event in all_events:
        if event.get("flags_h", frozenset()) != home_flags:
            continue
        if event.get("flags_a", frozenset()) != away_flags:
            continue
        day_bonus = 0.0
        kickoff = event.get("ko_dt")
        if json_date and kickoff:
            day_gap = abs((kickoff.date() - json_date).days)
            if day_gap > 1:
                continue
            if day_gap == 0:
                day_bonus = 0.04
        home_sim = _name_sim(home_norm, event.get("home_n", ""))
        away_sim = _name_sim(away_norm, event.get("away_n", ""))
        if home_sim < 0.50 or away_sim < 0.50:
            continue
        score = (home_sim + away_sim) / 2.0 + day_bonus
        if score > best_score:
            best, best_score = event, score
    return best if best_score >= 0.62 else None


# ── TARİH VE NESİNE BÜLTENİ ───────────────────────────────────────────────────
def _resolve_target_date(date_filter: str) -> Optional[date]:
    value = str(date_filter or "").strip().upper()
    now_tr = datetime.now(TR_TZ)
    if value in ("TUMU", "ALL", ""):
        return None
    if value == "BUGUN":
        return now_tr.date()
    if value == "YARIN":
        return (now_tr + timedelta(days=1)).date()
    return datetime.strptime(value, "%Y-%m-%d").date()


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def fetch_nesine_bulletin(filter_date: str = "BUGUN") -> Tuple[Dict[str, dict], List[dict]]:
    """Nesine pre-bulletin endpointinden tüm futbol fikstürlerini alır.

    MS oranı henüz oluşmamış maçlar da korunur. Bu maçların analiz hücreleri,
    yeterli piyasa oranı yoksa '–' görünür; maç bültenden kaybolmaz.
    """
    url = "https://cdnbulten.nesine.com/api/bulten/getprebultenfull"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.nesine.com/iddaa/futbol",
        "Cache-Control": "no-cache",
    }
    by_code: Dict[str, dict] = {}
    all_events: List[dict] = []
    target_date = _resolve_target_date(filter_date)

    try:
        response = SESSION.get(url, headers=headers, params={"t": int(time.time())}, timeout=25)
        response.raise_for_status()
        payload = response.json()
        event_array = ((payload.get("sg") or {}).get("EA") or [])
        if not isinstance(event_array, list):
            raise ValueError("Nesine cevabındaki sg.EA bir liste değil.")
    except Exception as exc:
        print(f"⚠️ Nesine API bağlantı/JSON hatası: {exc}")
        return by_code, all_events

    for event in event_array:
        if _safe_int(event.get("TYPE"), -1) != 1:
            continue
        home = str(event.get("HN") or "").strip()
        away = str(event.get("AN") or "").strip()
        if not home or not away:
            continue

        code = str(event.get("C") or "").strip()
        esd = parse_float_or_none(event.get("ESD")) or 0.0
        kickoff = datetime.fromtimestamp(esd / 1000.0, tz=TR_TZ) if esd > 0 else None
        if target_date and (not kickoff or kickoff.date() != target_date):
            continue

        ms1 = msx = ms2 = None
        a25 = u25 = None
        kgv = kgy = None
        iy1 = iyx = iy2 = None

        markets = event.get("MA") or []
        for market in markets:
            if not isinstance(market, dict):
                continue
            mtid = _safe_int(market.get("MTID"), -1)
            mst = _safe_int(market.get("MST"), -1)
            outcomes = market.get("OCA") or []
            if not outcomes or not isinstance(outcomes, list):
                continue

            by_n = {}
            for outcome in outcomes:
                if isinstance(outcome, dict):
                    number = _safe_int(outcome.get("N"), -1)
                    by_n[number] = parse_odd(outcome.get("O"))

            if mtid == 1 and len(outcomes) == 3 and ms1 is None:
                v1, vx, v2 = by_n.get(1), by_n.get(2), by_n.get(3)
                if v1 and vx and v2:
                    ms1, msx, ms2 = v1, vx, v2

            elif (mtid == MTID_25 or (MTID_25 == 12 and mst == 101)) and len(outcomes) == 2 and a25 is None:
                sov_raw = market.get("SOV")
                if sov_raw in (None, "") and outcomes and isinstance(outcomes[0], dict):
                    sov_raw = outcomes[0].get("SOV")
                sov = parse_float_or_none(sov_raw)
                if sov is not None and abs(sov - 2.5) < 1e-6:
                    v1, v2 = by_n.get(1), by_n.get(2)
                    if v1 and v2:
                        a25, u25 = (v2, v1) if ALT_UST_TERS else (v1, v2)

            elif MTID_KG and (mtid == MTID_KG or (MTID_KG == 38 and mst == 89)) and len(outcomes) == 2 and kgv is None:
                v1, v2 = by_n.get(1), by_n.get(2)
                if v1 and v2:
                    kgv, kgy = v1, v2

            elif MTID_IY and (mtid == MTID_IY or (MTID_IY == 7 and mst == 88)) and len(outcomes) == 3 and iy1 is None:
                v1, vx, v2 = by_n.get(1), by_n.get(2), by_n.get(3)
                if v1 and vx and v2:
                    iy1, iyx, iy2 = v1, vx, v2

        record = {
            "code": code,
            "home": home,
            "away": away,
            "title": f"{home} - {away}",
            "home_n": _norm_team(home),
            "away_n": _norm_team(away),
            "flags_h": _team_flags(home),
            "flags_a": _team_flags(away),
            "date": kickoff.strftime("%Y-%m-%d") if kickoff else "",
            "time": kickoff.strftime("%H:%M") if kickoff else "",
            "ko_dt": kickoff,
            "lig": "",
            "odds": {
                "ms1": ms1, "msx": msx, "ms2": ms2,
                "a25": a25, "u25": u25,
                "kgv": kgv, "kgy": kgy,
                "iy1": iy1, "iyx": iyx, "iy2": iy2,
            },
            "ms_ready": bool(ms1 and msx and ms2),
        }
        if code:
            by_code[code] = record
        all_events.append(record)

    ms_ready_count = sum(1 for event in all_events if event.get("ms_ready"))
    print(
        f"📡 Nesine bülten: {len(all_events)} maç | MS oranı tam: {ms_ready_count} | "
        f"MS oranı eksik: {len(all_events) - ms_ready_count}"
    )
    return by_code, all_events


# ── GITHUB OKUMA VE TARİHSEL ARŞİV ────────────────────────────────────────────
def github_get_text(path: str) -> str:
    raw_url = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{GITHUB_BRANCH}/{path}"
    try:
        response = SESSION.get(raw_url, params={"t": int(time.time())}, headers=_gh_headers(), timeout=30)
        if response.ok:
            return response.text
    except requests.RequestException:
        pass

    api_url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{path}?ref={GITHUB_BRANCH}"
    response = SESSION.get(
        api_url,
        headers=_gh_headers("application/vnd.github.raw+json"),
        timeout=30,
    )
    response.raise_for_status()
    return response.text


def github_get_json(path: str) -> Any:
    return json.loads(github_get_text(path))


def list_archive_files() -> List[str]:
    """arsiv/ altında veri_N.js dosyalarını numaraya göre keşfeder.

    Klasörde D.push verisi olmayan A/C/IM/SKR dosyaları da bulunabilir.
    Bunlar load_archive_fast içinde içerik imzasına göre ayıklanır.
    """
    api_url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/arsiv?ref={GITHUB_BRANCH}"
    try:
        response = SESSION.get(api_url, headers=_gh_headers("application/vnd.github+json"), timeout=30)
        response.raise_for_status()
        items = response.json()
        found = []
        for item in items:
            name = str(item.get("name", ""))
            match = re.fullmatch(r"veri_(\d+)\.js", name)
            if match and int(match.group(1)) >= 2:
                found.append((int(match.group(1)), f"arsiv/{name}"))
        if found:
            found.sort(key=lambda pair: pair[0])
            return [path for _, path in found]
    except Exception as exc:
        print(f"⚠️ GitHub arsiv/ listesi alınamadı ({exc}); dosya taraması deneniyor.")

    # API listesi çalışmazsa ardışık raw dosya kontrolü. Üç ardışık 404'ta durur.
    paths: List[str] = []
    consecutive_missing = 0
    for index in range(2, 101):
        path = f"arsiv/veri_{index}.js"
        raw_url = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{GITHUB_BRANCH}/{path}"
        try:
            response = SESSION.get(raw_url, headers=_gh_headers(), timeout=15)
            if response.status_code == 404:
                consecutive_missing += 1
                if consecutive_missing >= 3:
                    break
                continue
            consecutive_missing = 0
            if response.ok:
                paths.append(path)
        except requests.RequestException:
            consecutive_missing += 1
            if consecutive_missing >= 3:
                break
    return paths


def _parse_meta_date(value: Any) -> Optional[Tuple[int, int, int]]:
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
        try:
            parsed = datetime.strptime(text, fmt).date()
            return parsed.year, parsed.month, parsed.day
        except ValueError:
            continue
    return None


def _archive_row_date_key(row: list, reference_ymd: Tuple[int, int, int]) -> Tuple[int, int, int]:
    if not isinstance(row, list) or len(row) <= 9:
        return 0, 0, 0
    raw = str(row[9] or "").split("|", 1)[0].strip()

    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
        try:
            parsed = datetime.strptime(raw, fmt).date()
            return parsed.year, parsed.month, parsed.day
        except ValueError:
            pass

    for fmt in ("%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            parsed = datetime.strptime(raw, fmt).date()
            return parsed.year, parsed.month, parsed.day
        except ValueError:
            pass

    # Arşivde kullanılan mevcut biçim: DD.MM (yıl alanı yok).
    match = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})", raw)
    if match:
        day, month = int(match.group(1)), int(match.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            ref_year, ref_month, ref_day = reference_ymd
            year = ref_year if (month, day) <= (ref_month, ref_day) else ref_year - 1
            return year, month, day
    return 0, 0, 0


def load_archive_fast() -> Tuple[dict, List[list]]:
    print("📚 İY 0,5 Üst arşivi indiriliyor...")
    first_file = github_get_text("arsiv/veri_1.js")
    meta_match = re.search(r"const\s+META\s*=\s*(\{.*?\});", first_file, re.S)
    meta = json.loads(meta_match.group(1)) if meta_match else {}

    archive_paths = list_archive_files()
    if not archive_paths:
        raise RuntimeError("arsiv/ altında veri_N.js dosyaları bulunamadı.")

    rows: List[list] = []
    d_files: List[str] = []
    malformed_files: List[str] = []

    for path in archive_paths:
        try:
            text = github_get_text(path).strip()
        except Exception as exc:
            malformed_files.append(f"{path}: indirilemedi ({exc})")
            continue

        # Sadece ana maç arşivi D.push dosyalarını al. A/C/IM/SKR dosyaları atlanır.
        if not re.search(r"\bD\s*\.push\s*\(", text):
            continue

        match = re.search(r"D\s*\.push\s*\((.*)\);\s*$", text, re.S)
        if not match:
            malformed_files.append(f"{path}: D.push bloğu tamamlanmamış")
            continue
        try:
            chunk = json.loads("[" + match.group(1) + "]")
        except json.JSONDecodeError as exc:
            malformed_files.append(f"{path}: JSON ayrıştırma hatası ({exc})")
            continue

        valid_chunk = [row for row in chunk if isinstance(row, list) and len(row) >= 9]
        if len(valid_chunk) != len(chunk):
            malformed_files.append(f"{path}: {len(chunk) - len(valid_chunk)} geçersiz satır")
        rows.extend(valid_chunk)
        d_files.append(path)

    if malformed_files:
        for warning in malformed_files:
            print(f"⚠️ {warning}")

    if not rows:
        raise RuntimeError("D.push biçimindeki tarihsel maç arşivi boş geldi.")

    expected = _safe_int(meta.get("n"), 0)
    if expected and len(rows) != expected:
        raise RuntimeError(
            f"ARŞİV EKSİK / UYUŞMUYOR: META={expected:,}, yüklenen={len(rows):,}. "
            "Eksik arşivle tarama yapılması engellendi."
        )

    ref_ymd = _parse_meta_date(meta.get("son"))
    if ref_ymd is None:
        now_date = datetime.now(TR_TZ).date()
        ref_ymd = (now_date.year, now_date.month, now_date.day)

    # En yeni maç önce gelsin. Aynı gün içindeki orijinal eklenme sırası da
    # son eklenen kayıt önce olacak şekilde korunur; 0-0 serisi için gereklidir.
    indexed = list(enumerate(rows))
    indexed.sort(
        key=lambda pair: (_archive_row_date_key(pair[1], ref_ymd), pair[0]),
        reverse=True,
    )
    rows = [row for _, row in indexed]

    dated = sum(1 for row in rows if _archive_row_date_key(row, ref_ymd) != (0, 0, 0))
    if dated != len(rows):
        raise RuntimeError(
            f"Arşivde {len(rows) - dated} maçın tarihi çözümlenemedi; 0-0 seri sıralaması güvenli değil."
        )

    print(
        f"✅ Arşiv hazır: {len(rows):,} maç | D dosyası: {len(d_files)} "
        f"({d_files[0]} – {d_files[-1]}) | "
        f"{meta.get('ilk', '?')} – {meta.get('son', '?')}"
    )
    print("ℹ️ Arşiv sıralaması: en yeni benzer maç ilk sırada; 0-0 serisi bu sıradan hesaplanır.")
    return meta, rows


# ── GITHUB GÜNLÜK BÜLTEN YEDEĞİ ───────────────────────────────────────────────
def _github_dates_for_filter(filter_date: str) -> List[str]:
    value = str(filter_date or "").strip().upper()
    today = datetime.now(TR_TZ).date()
    if value in ("TUMU", "ALL", ""):
        try:
            obj = github_get_json("veri/gunler.json")
            days = obj.get("gunler", []) if isinstance(obj, dict) else []
            parsed = []
            for item in days:
                try:
                    d = datetime.strptime(str(item), "%Y-%m-%d").date()
                    if d >= today - timedelta(days=1):
                        parsed.append(d)
                except ValueError:
                    continue
            return [d.strftime("%Y-%m-%d") for d in sorted(set(parsed))]
        except Exception:
            return [today.strftime("%Y-%m-%d")]
    if value == "BUGUN":
        return [today.strftime("%Y-%m-%d")]
    if value == "YARIN":
        return [(today + timedelta(days=1)).strftime("%Y-%m-%d")]
    return [datetime.strptime(str(filter_date).strip(), "%Y-%m-%d").strftime("%Y-%m-%d")]


def _safe_extract_odds_from_gh(match: dict) -> dict:
    odds = {}
    extra = match.get("ek") if isinstance(match.get("ek"), dict) else {}
    markets = extra.get("oranlar") if isinstance(extra.get("oranlar"), list) else []
    for market in markets:
        if not isinstance(market, dict):
            continue
        market_name = str(market.get("pazar") or "").strip()
        line = str(market.get("cizgi") or "").strip()
        for selection in market.get("secenek") or []:
            if not isinstance(selection, dict):
                continue
            price = parse_odd(selection.get("son"))
            if price:
                selection_name = str(selection.get("ad") or "").strip()
                odds[(market_name, line, selection_name)] = price
    return odds


def _make_github_event(match: dict, date_str: str) -> dict:
    odds = _safe_extract_odds_from_gh(match)
    ms1 = odds.get(("MS", "", "1"))
    msx = odds.get(("MS", "", "X"))
    ms2 = odds.get(("MS", "", "2"))
    home = str(match.get("ev") or "").strip()
    away = str(match.get("dep") or "").strip()
    kickoff_time = str(match.get("saat") or "").strip()

    return {
        "code": str(match.get("kod") or "").strip(),
        "home": home,
        "away": away,
        "title": f"{home} - {away}",
        "home_n": _norm_team(home),
        "away_n": _norm_team(away),
        "flags_h": _team_flags(home),
        "flags_a": _team_flags(away),
        "date": date_str,
        "time": kickoff_time,
        "ko_dt": _parse_github_ko_dt(date_str, kickoff_time),
        "lig": str(match.get("lig") or ""),
        "radar": bool((match.get("diger") or {}).get("radar")) if isinstance(match.get("diger"), dict) else False,
        "sonuc_skor": str((match.get("sonuc") or {}).get("skor") or "") if isinstance(match.get("sonuc"), dict) else "",
        "odds": {
            "ms1": ms1, "msx": msx, "ms2": ms2,
            "a25": odds.get(("2,5", "", "Alt")),
            "u25": odds.get(("2,5", "", "Üst")),
            "kgv": odds.get(("KG", "", "Var")),
            "kgy": odds.get(("KG", "", "Yok")),
            "iy1": odds.get(("İY", "", "1")),
            "iyx": odds.get(("İY", "", "X")),
            "iy2": odds.get(("İY", "", "2")),
        },
        "ms_ready": bool(ms1 and msx and ms2),
        "kaynak": "GitHub",
        "son_gorulme": "JSON son",
    }


def _parse_github_ko_dt(date_str: str, time_str: str) -> Optional[datetime]:
    try:
        return datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M").replace(tzinfo=TR_TZ)
    except (TypeError, ValueError):
        return None


def load_github_bulletin_events(filter_date: str = "BUGUN") -> Tuple[str, List[dict]]:
    dates = _github_dates_for_filter(filter_date)
    events: List[dict] = []
    for date_str in dates:
        try:
            data = github_get_json(f"veri/{date_str}.json")
        except Exception as exc:
            print(f"⚠️ GitHub günlük JSON okunamadı ({date_str}): {exc}")
            continue
        matches = data.get("maclar", []) if isinstance(data, dict) else []
        for match in matches:
            if not isinstance(match, dict):
                continue
            home = str(match.get("ev") or "").strip()
            away = str(match.get("dep") or "").strip()
            if not home or not away:
                continue
            events.append(_make_github_event(match, date_str))
    selected = dates[0] if len(dates) == 1 else ("TUMU" if dates else "")
    return selected, events


def _merge_event_missing_data(new_event: dict, previous: dict) -> None:
    old_odds = previous.get("odds") or {}
    new_odds = new_event.setdefault("odds", {})
    for key in (
        "ms1", "msx", "ms2", "a25", "u25", "kgv", "kgy", "iy1", "iyx", "iy2"
    ):
        if new_odds.get(key) is None and old_odds.get(key) is not None:
            new_odds[key] = old_odds[key]
    if not new_event.get("lig") and previous.get("lig"):
        new_event["lig"] = previous["lig"]
    for key in ("radar", "sonuc_skor"):
        if not new_event.get(key) and previous.get(key):
            new_event[key] = previous[key]
    new_event["ms_ready"] = bool(new_odds.get("ms1") and new_odds.get("msx") and new_odds.get("ms2"))


# ── STATE ÖNBELLEĞİ ───────────────────────────────────────────────────────────
def _event_to_dict(event: dict) -> dict:
    data = {
        key: value for key, value in event.items()
        if key not in ("ko_dt", "flags_h", "flags_a", "durum", "started")
    }
    data["ko_iso"] = event["ko_dt"].isoformat() if event.get("ko_dt") else ""
    data["flags_h"] = sorted(event.get("flags_h", ()))
    data["flags_a"] = sorted(event.get("flags_a", ()))
    return data


def _dict_to_event(data: dict) -> dict:
    event = {
        key: value for key, value in data.items()
        if key not in ("ko_iso", "flags_h", "flags_a", "durum", "started")
    }
    ko_iso = data.get("ko_iso", "")
    if ko_iso:
        parsed = datetime.fromisoformat(ko_iso)
        event["ko_dt"] = parsed.astimezone(TR_TZ) if parsed.tzinfo else parsed.replace(tzinfo=TR_TZ)
    else:
        event["ko_dt"] = None
    event["flags_h"] = frozenset(data.get("flags_h", ()))
    event["flags_a"] = frozenset(data.get("flags_a", ()))
    event.setdefault("odds", {})
    event["home_n"] = event.get("home_n") or _norm_team(event.get("home", ""))
    event["away_n"] = event.get("away_n") or _norm_team(event.get("away", ""))
    event["ms_ready"] = bool(
        (event.get("odds") or {}).get("ms1")
        and (event.get("odds") or {}).get("msx")
        and (event.get("odds") or {}).get("ms2")
    )
    return event


def _load_state() -> dict:
    if not os.path.exists(STATE_FILE):
        return {"events": {}, "alerted": {}}
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            raw = json.load(file)
        if not isinstance(raw, dict):
            raise ValueError("state.json kök yapısı nesne değil")
        raw_events = raw.get("events") if isinstance(raw.get("events"), dict) else {}
        events = {}
        for key, value in raw_events.items():
            if isinstance(value, dict):
                try:
                    events[str(key)] = _dict_to_event(value)
                except Exception:
                    continue
        alerted = raw.get("alerted") if isinstance(raw.get("alerted"), dict) else {}
        return {"events": events, "alerted": alerted}
    except Exception as exc:
        print(f"⚠️ {STATE_FILE} okunamadı; boş önbellek kullanılacak: {exc}")
        return {"events": {}, "alerted": {}}


def _save_state(state_obj: dict) -> None:
    parent = os.path.dirname(STATE_FILE)
    if parent:
        os.makedirs(parent, exist_ok=True)
    temp_path = STATE_FILE + ".tmp"
    payload = {
        "events": {key: _event_to_dict(value) for key, value in state_obj["events"].items()},
        "alerted": state_obj["alerted"],
    }
    with open(temp_path, "w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
    os.replace(temp_path, STATE_FILE)


def _load_json_dict(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as file:
            raw = json.load(file)
        return raw if isinstance(raw, dict) else {}
    except Exception as exc:
        print(f"⚠️ {path} okunamadı; boş kayıt kullanılacak: {exc}")
        return {}


def _save_json_atomic(path: str, payload: dict) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    temp_path = path + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
    os.replace(temp_path, path)


def _match_status_label(kickoff: Optional[datetime], now_tr: datetime) -> str:
    if not kickoff:
        return "Bilinmiyor"
    diff_minutes = int((now_tr - kickoff).total_seconds() // 60)
    if diff_minutes < 0:
        remaining = abs(diff_minutes)
        return f"⏳ {remaining // 60}s {remaining % 60}dk sonra" if remaining >= 60 else f"⏳ {remaining} dk sonra"
    if diff_minutes <= 47:
        return f"🔴 1Y (+{diff_minutes} dk)"
    if diff_minutes <= 65:
        return f"⏸️ İY? (+{diff_minutes} dk)"
    if diff_minutes <= 115:
        return f"🔴 2Y (+{diff_minutes} dk)"
    return f"🏁 Bitti? (+{diff_minutes} dk)"


def merge_with_state(nesine_events: List[dict], state_obj: dict, filter_date: str = "BUGUN") -> List[dict]:
    now_tr = datetime.now(TR_TZ)
    now_label = now_tr.strftime("%d.%m %H:%M")
    target_date = _resolve_target_date(filter_date)
    cache = state_obj["events"]

    # 1) Güncel Nesine kayıtlarını cache'e yaz. Yeni oran None ise önceki son oranı koru.
    for event in nesine_events:
        key = str(event.get("code") or f"{event.get('date', '')}_{event.get('title', '')}").strip()
        previous = cache.get(key)

        if previous is None:
            github_items = [(old_key, old_event) for old_key, old_event in cache.items() if old_event.get("kaynak") == "GitHub"]
            if github_items:
                github_by_code = {
                    str(old_event["code"]): old_event
                    for _, old_event in github_items if old_event.get("code")
                }
                github_list = [old_event for _, old_event in github_items]
                duplicate = match_nesine_event(
                    event.get("code", ""), event.get("title", ""), event.get("date", ""),
                    github_by_code, github_list,
                )
                if duplicate is not None:
                    previous = duplicate
                    for old_key, old_event in github_items:
                        if old_event is duplicate:
                            cache.pop(old_key, None)
                            break

        if previous:
            _merge_event_missing_data(event, previous)
        event["kaynak"] = "Nesine"
        event["son_gorulme"] = now_label
        cache[key] = event

    # 2) Günlük GitHub JSON'ları, Nesine'de olmayan maçları tamamlar/yedekler.
    used_github_fallback = False
    if GITHUB_EKSIK_EKLE or (not nesine_events and GITHUB_YEDEK):
        gh_dates = _github_dates_for_filter(filter_date)
        if target_date and target_date == now_tr.date() and now_tr.hour < 4:
            gh_dates.append((now_tr - timedelta(days=1)).strftime("%Y-%m-%d"))
        elif not target_date and now_tr.hour < 4:
            gh_dates.append((now_tr - timedelta(days=1)).strftime("%Y-%m-%d"))

        cache_by_code = {str(item["code"]): item for item in cache.values() if item.get("code")}
        cache_list = list(cache.values())
        added = 0
        for date_str in sorted(set(gh_dates)):
            try:
                _, github_events = load_github_bulletin_events(date_str)
            except Exception as exc:
                print(f"⚠️ GitHub yedek bülten okunamadı ({date_str}): {exc}")
                continue
            if not nesine_events and github_events:
                used_github_fallback = True

            for github_event in github_events:
                github_key = str(
                    github_event.get("code")
                    or f"{github_event.get('date', '')}_{github_event.get('title', '')}"
                ).strip()
                existing = cache.get(github_key)
                if existing is None:
                    existing = match_nesine_event(
                        github_event.get("code", ""), github_event.get("title", ""), date_str,
                        cache_by_code, cache_list,
                    )
                if existing is not None:
                    _merge_event_missing_data(existing, github_event)
                    if not existing.get("lig") and github_event.get("lig"):
                        existing["lig"] = github_event["lig"]
                    continue

                cache[github_key] = github_event
                if github_event.get("code"):
                    cache_by_code[str(github_event["code"])] = github_event
                cache_list.append(github_event)
                added += 1

        if added:
            print(f"GitHub eksik/yedek tamamlama: {added} maç önbelleğe eklendi.")

    max_age = timedelta(hours=CACHE_SAKLAMA_SAAT)
    cache = {
        key: event for key, event in cache.items()
        if event.get("ko_dt") is None or (now_tr - event["ko_dt"]) <= max_age
    }
    state_obj["events"] = cache

    # Alarm deduplikasyon kaydını kısa süreli cache ile gereksiz yere silme;
    # tarih+kod anahtarı aynı maçın yeniden alarm üretmesini engeller.
    merged = []
    for event in cache.values():
        kickoff = event.get("ko_dt")
        diff_minutes = int((now_tr - kickoff).total_seconds() // 60) if kickoff else -1

        if target_date:
            date_matches = bool(kickoff and kickoff.date() == target_date)
            recent_started = bool(
                kickoff and 0 <= diff_minutes <= GECMIS_GOSTER_DK and target_date == now_tr.date()
            )
            if not (date_matches or recent_started):
                continue
        if diff_minutes > GECMIS_GOSTER_DK:
            continue

        copy_event = dict(event)
        copy_event["durum"] = _match_status_label(kickoff, now_tr)
        copy_event["started"] = bool(kickoff and now_tr >= kickoff)
        copy_event.setdefault("kaynak", "Nesine")
        copy_event.setdefault("son_gorulme", "?")
        copy_event.setdefault("odds", {})
        merged.append(copy_event)

    merged.sort(
        key=lambda item: item.get("ko_dt") or datetime.max.replace(tzinfo=TR_TZ)
    )
    print(
        f"Önbellek hazır: Nesine anlık {len(nesine_events)} | "
        f"Toplam gösterilen {len(merged)} (son {GECMIS_GOSTER_DK} dk başlamışlar dahil)"
    )
    return merged


# ── İY 0,5 ÜST BENZER MAÇ MOTORU ──────────────────────────────────────────────
def _empty_margin_stats() -> dict:
    return {
        "n": 0,
        "ust": 0,
        "alt00": 0,
        "pct": 0.0,
        "ser_00": 0,
        "ser_bitti": False,
        "checks": 0,
    }


def scan_all_margins(pool: List[list], odds_dict: dict, secili_marj: int = 4) -> dict:
    checks = []
    for index, key in [
        (0, "ms1"), (1, "msx"), (2, "ms2"),
        (3, "u25"), (4, "a25"),
        (10, "kgv"), (11, "kgy"),
        (12, "iy1"), (13, "iyx"), (14, "iy2"),
    ]:
        value = odds_dict.get(key)
        if value is not None:
            try:
                number = float(value)
                if math.isfinite(number) and 1.0 < number < 100.0:
                    checks.append((index, number))
            except (TypeError, ValueError):
                continue

    stats = {margin: _empty_margin_stats() for margin in MARJLAR}
    for values in stats.values():
        values["checks"] = len(checks)

    if len(checks) < MIN_ORAN_KONTROL:
        return stats

    # pool load_archive_fast() tarafından en yeni maç ilk sırada olacak şekilde sıralanır.
    # Her tolerans için 0-0 serisi, en yeni benzer maçtan geriye doğru hesaplanır.
    for row in pool:
        if not isinstance(row, list) or len(row) < 9:
            continue

        max_relative_gap = 0.0
        matches = True
        for index, current_odd in checks:
            if index >= len(row):
                matches = False
                break
            try:
                archive_odd = float(row[index])
            except (TypeError, ValueError):
                matches = False
                break
            if not math.isfinite(archive_odd) or archive_odd <= 1.0:
                matches = False
                break
            relative_gap = abs(archive_odd - current_odd) / current_odd
            if relative_gap > 0.15:
                matches = False
                break
            if relative_gap > max_relative_gap:
                max_relative_gap = relative_gap

        if not matches:
            continue

        try:
            first_half_home = int(row[5])
            first_half_away = int(row[6])
            if first_half_home < 0 or first_half_away < 0:
                continue
        except (TypeError, ValueError, IndexError):
            continue

        first_half_over = (first_half_home + first_half_away) >= 1

        for margin in MARJLAR:
            if max_relative_gap > margin / 100.0:
                continue
            item = stats[margin]
            item["n"] += 1
            if first_half_over:
                item["ust"] += 1
                item["ser_bitti"] = True
            else:
                item["alt00"] += 1
                if not item["ser_bitti"]:
                    item["ser_00"] += 1

    for item in stats.values():
        item["pct"] = (100.0 * item["ust"] / item["n"]) if item["n"] else 0.0
    return stats


def _fmt_margin_cell(stats: dict) -> str:
    if not stats or stats.get("n", 0) == 0:
        return "–"
    return f"{stats['n']} | %{stats['pct']:.1f} | {stats['ser_00']}".replace(".", ",")


def _min_odd_str(pct: float) -> str:
    if pct <= 0:
        return "–"
    return tr_f(100.0 / pct, 2)


# ── TARAMA LOGU / KAPANIŞ ORANLARI ────────────────────────────────────────────
def update_scan_log(scan_log: dict, item: dict, now_str: str) -> None:
    event_date = str(item.get("Tarih", "")).strip()
    code = str(item.get("Kod", "")).strip()
    identity = code or _norm_team(item.get("Maç", ""))
    log_key = f"{event_date}_{identity}"
    previous = scan_log.get(log_key, {})

    started = bool(item.get("_started"))
    opening_ms = previous.get("Acilis_MS") or item["MS"]

    # Maç başlamadan önce her taramada kapanış alanı güncellenir;
    # ilk başladıktan sonraki taramada bir önceki son pre-match oranı kilitlenir.
    if started and previous.get("Kapanis_MS"):
        closing_ms = previous["Kapanis_MS"]
        closing_au = previous.get("Kapanis_AÜ", item["2,5 A/Ü"])
        closing_time = previous.get("Kapanis_Saat", now_str)
    else:
        closing_ms = item["MS"]
        closing_au = item["2,5 A/Ü"]
        closing_time = now_str

    stats = item["_stats"]
    selected_margin = item["_selected_margin"]
    selected = stats[selected_margin]

    scan_log[log_key] = {
        "Tarih": event_date,
        "Saat": str(item.get("Saat", "")),
        "Kod": code,
        "Maç": item["Maç"],
        "Lig": item.get("Lig", ""),
        "Alarm": 1 if item["_alarm"] else 0,
        "Acilis_MS": opening_ms,
        "Kapanis_MS": closing_ms,
        "Kapanis_AÜ": closing_au,
        "Kapanis_Saat": closing_time,
        "Son_Tarama": now_str,
        "Secili_Marj": selected_margin,
        "M2_n": stats[2]["n"],
        "M2_Pct": round(stats[2]["pct"], 1),
        "M2_S00": stats[2]["ser_00"] if stats[2]["n"] else "",
        "M4_n": stats[4]["n"],
        "M4_Pct": round(stats[4]["pct"], 1),
        "M4_S00": stats[4]["ser_00"] if stats[4]["n"] else "",
        "M8_n": stats[8]["n"],
        "M8_Pct": round(stats[8]["pct"], 1),
        "M8_S00": stats[8]["ser_00"] if stats[8]["n"] else "",
        "M15_n": stats[15]["n"],
        "M15_Pct": round(stats[15]["pct"], 1),
        "M15_S00": stats[15]["ser_00"] if stats[15]["n"] else "",
        "Secili_n": selected["n"],
        "Secili_Pct": round(selected["pct"], 1),
        "Secili_S00": selected["ser_00"] if selected["n"] else "",
    }


# ── TELEGRAM ───────────────────────────────────────────────────────────────────
def send_telegram(message: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("ℹ️ Telegram secret tanımlı değil; mesaj gönderilmedi.")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        response = SESSION.post(
            url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=20,
        )
        if not response.ok:
            print(f"⚠️ Telegram HTTP {response.status_code}: {response.text[:500]}")
            return False
        return True
    except Exception as exc:
        print(f"⚠️ Telegram gönderim hatası: {exc}")
        return False


def build_telegram_message(item: dict, now_str: str) -> str:
    return (
        f"🚨 <b>İY 0,5 ÜST ALARM (±%2 ve ±%4 &gt; %{ALARM_MIN_PCT:.1f})</b>\n\n"
        f"⚽ <b>{html.escape(item['Maç'])}</b>\n"
        f"📅 {html.escape(item['Tarih/Saat'])} · {html.escape(item['Durum'])}\n"
        + (f"🏆 {html.escape(item['Lig'])}\n" if item.get("Lig") else "")
        + f"📊 MS: <code>{html.escape(item['MS'])}</code> | 2,5 A/Ü: <code>{html.escape(item['2,5 A/Ü'])}</code>\n"
        + f"✅ ±%2: <b>{html.escape(item['±%2'])}</b>\n"
        + f"✅ ±%4: <b>{html.escape(item['±%4'])}</b>\n"
        + f"📌 ±%8: {html.escape(item['±%8'])} | ±%15: {html.escape(item['±%15'])}\n"
        + f"0-0 toplamı: {item['0-0 (n)']} | Seçili marj: ±%{item['_selected_margin']}\n"
        + f"💰 Kırılım oranı: <b>{html.escape(item['Kırılım'])}</b>\n"
        + f"🕒 Tarama: {html.escape(now_str)} TR"
    )


# ── HTML RAPORU ───────────────────────────────────────────────────────────────
def build_pages_html(
    now_tr: datetime,
    archive_meta: dict,
    kaynak_adi: str,
    scanned_count: int,
    liste: List[dict],
    alert_count: int,
    sent_count: int,
) -> str:
    def safe_json(obj: Any) -> str:
        return (
            json.dumps(obj, ensure_ascii=False)
            .replace("</", "<\\/")
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
        )

    meta = {
        "updated": now_tr.strftime("%d.%m.%Y %H:%M TR"),
        "source": kaynak_adi,
        "archive": f"{archive_meta.get('ilk', '?')} – {archive_meta.get('son', '?')}",
        "dateFilter": TARIH_FILTRE,
        "tol": SECILI_MARJ,
        "minN": MIN_BENZER_MAC,
        "minPct": MIN_IY05_YUZDE,
        "scanned": scanned_count,
        "shown": len(liste),
        "newTg": sent_count,
        "alarmCnt": alert_count,
    }

    ui_rows = []
    for item in liste:
        stats = item["_stats"]
        selected = stats[item["_selected_margin"]]
        ui_rows.append({
            "dt": item["Tarih/Saat"],
            "durum": item["Durum"],
            "code": str(item["Kod"]),
            "match": item["Maç"],
            "lig": item.get("Lig", ""),
            "ms": item["MS"],
            "au": item["2,5 A/Ü"],
            "kg": item["KG V/Y"],
            "iy": item["İY 1/X/2"],
            "m2": item["±%2"],
            "m4": item["±%4"],
            "m8": item["±%8"],
            "m15": item["±%15"],
            "s2": stats[2]["ser_00"] if stats[2]["n"] else -1,
            "s4": stats[4]["ser_00"] if stats[4]["n"] else -1,
            "s8": stats[8]["ser_00"] if stats[8]["n"] else -1,
            "s15": stats[15]["ser_00"] if stats[15]["n"] else -1,
            "alt00": item["0-0 (n)"],
            "minOdd": item["Kırılım"],
            "alarm": int(item["_alarm"]),
            "started": int(item["_started"]),
            "eligible": int(
                selected["n"] >= MIN_BENZER_MAC and selected["pct"] >= MIN_IY05_YUZDE
            ),
            "nSelected": selected["n"],
            "pctSelected": round(selected["pct"], 1),
        })

    template = r'''<!doctype html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>İY 0,5 Üst — Canlı Oran Analiz</title>
<style>
:root{--bg:#f4f3ef;--card:#fff;--ink:#1d1d1b;--muted:#66645e;--line:#e2dfd7;--acc:#1f6f5c;--accbg:#e4f2ed;--warn:#b45309;--warnbg:#fdf2df}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;font-size:14px;line-height:1.4}
.wrap{max-width:1600px;margin:0 auto;padding:14px}
.hdr{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px;margin-bottom:12px}
.hdr-top{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:8px}
h1{margin:0;font-size:19px}
.nav{font-size:12.5px;color:var(--acc);text-decoration:none;font-weight:600;border:1px solid #bddfd3;background:var(--accbg);padding:5px 10px;border-radius:8px}
.pills{display:flex;flex-wrap:wrap;gap:6px;font-size:12px;color:var(--muted)}
.pill{background:var(--bg);border:1px solid var(--line);border-radius:999px;padding:4px 10px}
.pill b{color:var(--ink)}
.pill.al{background:var(--warnbg);border-color:#f0c987;color:var(--warn);font-weight:700}
.note{font-size:12px;color:var(--muted);margin-top:8px}
.ctrl{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:10px;position:sticky;top:0;z-index:10;background:var(--bg);padding:6px 0}
.ctrl input{flex:1 1 220px;padding:9px 12px;border:1px solid var(--line);border-radius:10px;background:#fff;font-size:14px}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{border:1px solid var(--line);background:#fff;color:var(--ink);padding:7px 11px;border-radius:999px;font-size:12px;font-weight:600;cursor:pointer}
.chip.on{background:var(--acc);border-color:var(--acc);color:#fff}
.count{font-size:12px;color:var(--muted);margin:0 0 8px}
.tbl-box{background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:auto;max-height:78vh}
table{width:100%;border-collapse:collapse;font-size:12.5px;font-variant-numeric:tabular-nums}
th{position:sticky;top:0;background:var(--acc);color:#fff;text-align:left;padding:9px 8px;white-space:nowrap;font-weight:600}
td{padding:8px;border-top:1px solid var(--line);white-space:nowrap;vertical-align:top}
tr.al td{background:#fff8eb}
tr.al td:first-child{border-left:4px solid var(--warn)}
tr:hover td{filter:brightness(.985)}
.badge{display:inline-block;font-size:10px;font-weight:700;padding:2px 6px;border-radius:6px;background:var(--warn);color:#fff;margin-right:5px}
.ser-hi{display:inline-block;padding:1px 5px;border-radius:5px;background:#fee2e2;color:#991b1b;font-weight:700}
.cards{display:none;flex-direction:column;gap:9px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px}
.card.al{background:#fff8eb;border-left:4px solid var(--warn)}
.ct{font-weight:700;font-size:15px}
.cm{font-size:12px;color:var(--muted);margin:3px 0 7px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:6px;font-size:12px;font-variant-numeric:tabular-nums}
.empty{padding:26px;text-align:center;color:var(--muted);background:var(--card);border:1px solid var(--line);border-radius:12px}
@media(max-width:959px){.tbl-box{display:none}.cards{display:flex}.wrap{padding:10px}}
</style>
</head>
<body>
<div class="wrap">
  <div class="hdr">
    <div class="hdr-top">
      <h1>⚽ İY 0,5 Üst — Canlı Oran Analiz</h1>
      <a class="nav" href="./sonuclar.html">📈 Sonuç &amp; Başarı Özeti →</a>
    </div>
    <div class="pills" id="pills"></div>
    <div class="note">S = En yeni benzer maçtan geriye doğru ilk İY 0,5 Üst sonucuna kadar aralıksız 0-0 sayısı (0: en yeni benzer maç Üst bitti · ≥2 vurgulu · –: benzer maç yok). 0-0 sütunu, eşleşen örneklemdeki toplam İY 0-0 sayısını gösterir.</div>
  </div>
  <div class="ctrl">
    <input id="q" type="search" placeholder="Takım, lig veya kod ara...">
    <div class="chips" id="chips">
      <button class="chip on" data-f="all">Tümü</button>
      <button class="chip" data-f="alarm">Alarmlar (%2 &amp; %4 &gt; eşik)</button>
      <button class="chip" data-f="ser2">0-0 Seri ≥ 2 (Seçili)</button>
      <button class="chip" data-f="eligible">Min. örneklem</button>
      <button class="chip" data-f="pre">Başlamamış</button>
    </div>
  </div>
  <div class="count" id="cnt"></div>
  <div class="tbl-box"><table><thead><tr>
    <th>#</th><th>Tarih/Saat</th><th>Durum</th><th>Kod</th><th>Maç</th><th>Lig</th>
    <th>MS</th><th>2,5 A/Ü</th><th>±%2 (n|%|S)</th><th>±%4 (n|%|S)</th>
    <th>±%8 (n|%|S)</th><th>±%15 (n|%|S)</th><th>0-0</th><th>Kırılım</th>
  </tr></thead><tbody id="tb"></tbody></table></div>
  <div class="cards" id="cards"></div>
</div>
<script>
const M = __META__;
const R = __ROWS__;
let mode = "all";
const selectedStreakKey = M.tol === 2 ? "s2" : (M.tol === 8 ? "s8" : (M.tol === 15 ? "s15" : "s4"));
const esc = s => String(s == null ? "" : s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;").replace(/'/g,"&#39;");
const fmtMargin = (value, streak) => {
  const parts = String(value == null ? "–" : value).split(" | ");
  if (streak >= 2 && parts.length === 3) {
    return esc(parts[0] + " | " + parts[1] + " | ") + '<span class="ser-hi">' + esc(parts[2]) + '</span>';
  }
  return esc(value);
};

document.getElementById("pills").innerHTML = [
  ["Güncelleme", M.updated], ["Kaynak", M.source], ["Arşiv", M.archive],
  ["Tarih / Tol", M.dateFilter + " · ±%" + M.tol], ["Min maç", M.minN],
  ["Taranan", M.scanned], ["Gösterilen", M.shown], ["Yeni TG", M.newTg]
].map(p => '<span class="pill">' + esc(p[0]) + ': <b>' + esc(p[1]) + '</b></span>').join("") +
'<span class="pill al">Alarm: <b>' + esc(M.alarmCnt) + '</b></span>';

function render(){
  const query = document.getElementById("q").value.trim().toLowerCase();
  const data = R.filter(r => {
    if (mode === "alarm" && r.alarm !== 1) return false;
    if (mode === "ser2" && r[selectedStreakKey] < 2) return false;
    if (mode === "eligible" && r.eligible !== 1) return false;
    if (mode === "pre" && r.started === 1) return false;
    if (query && (r.match + " " + r.lig + " " + r.code).toLowerCase().indexOf(query) === -1) return false;
    return true;
  });
  document.getElementById("cnt").textContent = data.length + " / " + R.length + " maç gösteriliyor";
  if (!data.length){
    document.getElementById("tb").innerHTML = '<tr><td colspan="14" style="text-align:center;padding:24px;color:#666">Kayıt yok.</td></tr>';
    document.getElementById("cards").innerHTML = '<div class="empty">Kayıt yok.</div>';
    return;
  }
  document.getElementById("tb").innerHTML = data.map((r,i) =>
    '<tr class="' + (r.alarm ? "al" : "") + '"><td>' + (i+1) + '</td><td>' + esc(r.dt) + '</td><td>' + esc(r.durum) + '</td><td>' + esc(r.code) + '</td>' +
    '<td><b>' + (r.alarm ? '<span class="badge">ALARM</span>' : '') + esc(r.match) + '</b></td><td>' + esc(r.lig || "–") + '</td>' +
    '<td>' + esc(r.ms) + '</td><td>' + esc(r.au) + '</td><td><b>' + fmtMargin(r.m2,r.s2) + '</b></td><td><b>' + fmtMargin(r.m4,r.s4) + '</b></td>' +
    '<td>' + fmtMargin(r.m8,r.s8) + '</td><td>' + fmtMargin(r.m15,r.s15) + '</td><td>' + esc(r.alt00) + '</td><td>' + esc(r.minOdd) + '</td></tr>'
  ).join("");
  document.getElementById("cards").innerHTML = data.map(r =>
    '<div class="card ' + (r.alarm ? "al" : "") + '"><div class="ct">' + (r.alarm ? '<span class="badge">ALARM</span>' : '') + esc(r.match) + '</div>' +
    '<div class="cm">' + esc(r.dt) + ' · ' + esc(r.durum) + ' · Kod ' + esc(r.code) + (r.lig ? ' · ' + esc(r.lig) : '') + '</div>' +
    '<div class="grid"><div><b>±%2:</b> ' + fmtMargin(r.m2,r.s2) + '</div><div><b>±%4:</b> ' + fmtMargin(r.m4,r.s4) + '</div>' +
    '<div><b>±%8:</b> ' + fmtMargin(r.m8,r.s8) + '</div><div><b>±%15:</b> ' + fmtMargin(r.m15,r.s15) + '</div>' +
    '<div><b>MS:</b> ' + esc(r.ms) + '</div><div><b>2,5 A/Ü:</b> ' + esc(r.au) + '</div>' +
    '<div><b>İY 0-0 toplam:</b> ' + esc(r.alt00) + '</div><div><b>Kırılım:</b> ' + esc(r.minOdd) + '</div></div></div>'
  ).join("");
}
document.getElementById("q").addEventListener("input", render);
document.querySelectorAll("#chips .chip").forEach(button => button.addEventListener("click", () => {
  document.querySelectorAll("#chips .chip").forEach(other => other.classList.remove("on"));
  button.classList.add("on"); mode = button.dataset.f; render();
}));
render();
</script>
</body>
</html>'''
    return template.replace("__META__", safe_json(meta)).replace("__ROWS__", safe_json(ui_rows))


# ── ANA ÇALIŞMA ───────────────────────────────────────────────────────────────
def main() -> None:
    now_tr = datetime.now(TR_TZ)
    now_str = now_tr.strftime("%Y-%m-%d %H:%M")
    selected_margin = SECILI_MARJ

    if TOLERANS_YUZDE not in MARJLAR:
        print(f"⚠️ TOLERANS_YUZDE={TOLERANS_YUZDE}; desteklenen değerler {MARJLAR}. Seçili marj ±%4 kullanılacak.")
    if MIN_ORAN_KONTROL < 1:
        raise ValueError("MIN_ORAN_KONTROL en az 1 olmalıdır.")

    archive_meta, archive_rows = load_archive_fast()
    state_obj = _load_state()
    scan_log = _load_json_dict(SCAN_LOG_FILE)

    print(f"📡 Nesine bülteni çekiliyor ({TARIH_FILTRE})...")
    by_code, nesine_events = fetch_nesine_bulletin(filter_date=TARIH_FILTRE)
    events = merge_with_state(nesine_events, state_obj, filter_date=TARIH_FILTRE)

    if nesine_events:
        source_name = "Nesine + state önbellek" + (" + GitHub" if GITHUB_EKSIK_EKLE else "")
    elif any(event.get("kaynak") == "GitHub" for event in events):
        source_name = "GitHub yedek + state önbellek"
    elif events:
        source_name = "state önbellek"
    else:
        source_name = "Nesine / GitHub veri yok"

    print(f"Kaynak: {source_name} | Taranan güncel maç: {len(events)}")

    scan_items: List[dict] = []
    for event in events:
        raw_odds = event.get("odds") or {}
        active_odds = {
            "ms1": raw_odds.get("ms1"),
            "msx": raw_odds.get("msx"),
            "ms2": raw_odds.get("ms2"),
        }
        if KULLAN_25_ALT and raw_odds.get("a25"):
            active_odds["a25"] = raw_odds["a25"]
        if KULLAN_25_UST and raw_odds.get("u25"):
            active_odds["u25"] = raw_odds["u25"]
        if KULLAN_KG:
            if raw_odds.get("kgv"):
                active_odds["kgv"] = raw_odds["kgv"]
            if raw_odds.get("kgy"):
                active_odds["kgy"] = raw_odds["kgy"]
        if KULLAN_IY:
            if raw_odds.get("iy1"):
                active_odds["iy1"] = raw_odds["iy1"]
            if raw_odds.get("iyx"):
                active_odds["iyx"] = raw_odds["iyx"]
            if raw_odds.get("iy2"):
                active_odds["iy2"] = raw_odds["iy2"]

        stats = scan_all_margins(archive_rows, active_odds, secili_marj=selected_margin)
        s2, s4, selected_stats = stats[2], stats[4], stats[selected_margin]

        is_alarm = bool(
            s2["n"] >= ALARM_MIN_N
            and s4["n"] >= ALARM_MIN_N
            and s2["pct"] > ALARM_MIN_PCT
            and s4["pct"] > ALARM_MIN_PCT
        )
        is_eligible = bool(
            selected_stats["n"] >= MIN_BENZER_MAC
            and selected_stats["pct"] >= MIN_IY05_YUZDE
        )

        event_date = str(event.get("date") or "")
        event_time = str(event.get("time") or "")
        title = str(event.get("title") or f"{event.get('home', '')} - {event.get('away', '')}").strip(" -")
        ms_display = f"{tr_f(raw_odds.get('ms1'))} / {tr_f(raw_odds.get('msx'))} / {tr_f(raw_odds.get('ms2'))}"
        au_display = f"{tr_f(raw_odds.get('a25'))} / {tr_f(raw_odds.get('u25'))}"
        kg_display = f"{tr_f(raw_odds.get('kgv'))} / {tr_f(raw_odds.get('kgy'))}"
        iy_display = f"{tr_f(raw_odds.get('iy1'))} / {tr_f(raw_odds.get('iyx'))} / {tr_f(raw_odds.get('iy2'))}"

        item = {
            "Tarih": event_date,
            "Saat": event_time,
            "Tarih/Saat": f"{event_date[5:]} {event_time}" if event_date else event_time,
            "Durum": event.get("durum", ""),
            "Kaynak": event.get("kaynak", "Nesine"),
            "Son Oran": event.get("son_gorulme", ""),
            "Kod": str(event.get("code") or ""),
            "Maç": title,
            "Lig": event.get("lig", ""),
            "MS": ms_display,
            "2,5 A/Ü": au_display,
            "KG V/Y": kg_display,
            "İY 1/X/2": iy_display,
            "±%2": _fmt_margin_cell(stats[2]),
            "±%4": _fmt_margin_cell(stats[4]),
            "±%8": _fmt_margin_cell(stats[8]),
            "±%15": _fmt_margin_cell(stats[15]),
            "0-0 (n)": selected_stats["alt00"] if selected_stats["n"] else "–",
            "Kırılım": _min_odd_str(selected_stats["pct"]),
            "_selected_pct": selected_stats["pct"],
            "_m8_pct": stats[8]["pct"],
            "_m15_pct": stats[15]["pct"],
            "_selected_n": selected_stats["n"],
            "_stats": stats,
            "_alarm": is_alarm,
            "_eligible": is_eligible,
            "_started": bool(event.get("started")),
            "_selected_margin": selected_margin,
        }
        scan_items.append(item)
        update_scan_log(scan_log, item, now_str)

    # Hiçbir güncel fikstürü minimum örneklem filtresi nedeniyle kaybetme.
    # İsteyen HTML'deki "Min. örneklem" filtresiyle uygun maçları ayrıca görüntüler.
    listing = list(scan_items)
    if SIRALA_BY == "MARJ_8_YUZDE":
        listing.sort(key=lambda item: (item["_m8_pct"], item["_selected_pct"], item["_selected_n"]), reverse=True)
    elif SIRALA_BY == "MARJ_15_YUZDE":
        listing.sort(key=lambda item: (item["_m15_pct"], item["_selected_pct"], item["_selected_n"]), reverse=True)
    elif SIRALA_BY == "BENZER_SAYISI":
        listing.sort(key=lambda item: (item["_selected_n"], item["_selected_pct"]), reverse=True)
    else:
        listing.sort(
            key=lambda item: (
                item["_alarm"], item["_selected_pct"], item["_m8_pct"], item["_selected_n"]
            ),
            reverse=True,
        )

    alarms = [item for item in listing if item["_alarm"]]
    sent_count = 0
    for item in alarms:
        alert_key = f"{item['Tarih']}|{item['Kod'] or _norm_team(item['Maç'])}"
        if not FORCE_SEND and state_obj["alerted"].get(alert_key):
            continue
        message = build_telegram_message(item, now_str)
        if send_telegram(message):
            state_obj["alerted"][alert_key] = {
                "ts": now_str,
                "title": item["Maç"],
                "pct2": round(item["_stats"][2]["pct"], 1),
                "pct4": round(item["_stats"][4]["pct"], 1),
            }
            sent_count += 1

    _save_state(state_obj)
    _save_json_atomic(SCAN_LOG_FILE, scan_log)

    pages_parent = os.path.dirname(PAGES_FILE)
    if pages_parent:
        os.makedirs(pages_parent, exist_ok=True)
    html_report = build_pages_html(
        now_tr=now_tr,
        archive_meta=archive_meta,
        kaynak_adi=source_name,
        scanned_count=len(events),
        liste=listing,
        alert_count=len(alarms),
        sent_count=sent_count,
    )
    with open(PAGES_FILE, "w", encoding="utf-8") as file:
        file.write(html_report)

    readme_parent = os.path.dirname(README_FILE)
    if readme_parent:
        os.makedirs(readme_parent, exist_ok=True)
    readme_text = (
        "# İY 0,5 Üst — Canlı Oran Analiz\n\n"
        f"Son güncelleme: **{now_tr.strftime('%d.%m.%Y %H:%M TR')}**\n\n"
        f"- Arşiv: **{len(archive_rows):,} maç** ({archive_meta.get('ilk', '?')} – {archive_meta.get('son', '?')})\n"
        f"- Taranan maç: **{len(events)}** | Gösterilen: **{len(listing)}** | "
        f"Alarm: **{len(alarms)}** | Yeni TG: **{sent_count}**\n"
        f"- Tarih filtresi: **{TARIH_FILTRE}** | Seçili marj: **±%{selected_margin}** | "
        f"Minimum benzer maç: **{MIN_BENZER_MAC}**\n"
        "- Canlı Tablo: `docs/index.html` (GitHub Pages)\n"
        "- Sonuç & Başarı Özeti: `docs/sonuclar.html`\n"
        "\n0-0 serisi, en yeni tarihli benzer maçtan geriye doğru hesaplanır.\n"
    )
    with open(README_FILE, "w", encoding="utf-8") as file:
        file.write(readme_text)

    ms_ready_count = sum(1 for event in events if event.get("ms_ready"))
    print(
        f"✅ İY 0,5 Üst tarama tamam: {len(listing)} maç | "
        f"MS oranı tam: {ms_ready_count} | Alarm: {len(alarms)} | Yeni TG: {sent_count}"
    )
    print(f"🌐 {PAGES_FILE} güncellendi | 📦 {SCAN_LOG_FILE} güncellendi")


if __name__ == "__main__":
    main()
