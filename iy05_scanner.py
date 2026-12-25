import html
import json
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
import requests

# ── AYARLAR ───────────────────────────────────────────────────────────────────
TARIH_FILTRE = os.getenv("TARIH_FILTRE", "BUGUN").strip()
TOLERANS_YUZDE = int(os.getenv("TOLERANS_YUZDE", "4"))
MIN_BENZER_MAC = int(os.getenv("MIN_BENZER_MAC", "50"))
MIN_IY05_YUZDE = float(os.getenv("MIN_IY05_YUZDE", "0"))
SIRALA_BY = os.getenv("SIRALA_BY", "SECILI_MARJ_YUZDE").strip()

# Telegram alarm şartı: hem ±%2 hem ±%4 > %85
ALARM_MIN_PCT = float(os.getenv("ALARM_MIN_PCT", "85"))
ALARM_MIN_N = int(os.getenv("ALARM_MIN_N", "1"))
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
FORCE_SEND = os.getenv("FORCE_SEND", "false").lower() == "true"

KULLAN_25_ALT = os.getenv("KULLAN_25_ALT", "true").lower() == "true"
KULLAN_25_UST = os.getenv("KULLAN_25_UST", "true").lower() == "true"
KULLAN_KG = os.getenv("KULLAN_KG", "false").lower() == "true"
KULLAN_IY = os.getenv("KULLAN_IY", "false").lower() == "true"
ALT_UST_TERS = False

MTID_25 = 12
MTID_KG = 38
MTID_IY = 7

GITHUB_REPO = os.getenv("GITHUB_REPO", "strouch/Oran-analiz").strip()
GITHUB_BRANCH = os.getenv("GITHUB_BRANCH", "main").strip()
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_EKSIK_EKLE = True
GITHUB_YEDEK = True

GECMIS_GOSTER_DK = int(os.getenv("GECMIS_GOSTER_DK", "150"))
CACHE_SAKLAMA_SAAT = int(os.getenv("CACHE_SAKLAMA_SAAT", "36"))

STATE_FILE = os.getenv("STATE_FILE", "state.json").strip()
README_FILE = os.getenv("README_FILE", "README.md").strip()
PAGES_FILE = os.getenv("PAGES_FILE", "docs/index.html").strip()
SCAN_LOG_FILE = os.getenv("SCAN_LOG_FILE", "data/iy05_tarama_kayit.json").strip()

TR_TZ = timezone(timedelta(hours=3))
MARJLAR = [2, 4, 8, 15]
_TR_MAP = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
SESSION = requests.Session()


def _gh_headers(accept=None):
    h = {"User-Agent": "Mozilla/5.0"}
    if accept:
        h["Accept"] = accept
    if GITHUB_TOKEN:
        h["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return h


def tr_f(v, dec=2):
    if v is None or (isinstance(v, float) and math.isnan(v)) or v <= 0:
        return "–"
    return f"{v:.{dec}f}".replace(".", ",")


def parse_odd(val):
    if val is None or val == "":
        return None
    try:
        v = float(str(val).replace(",", "."))
        return v if 1.01 < v < 1000.0 else None
    except (TypeError, ValueError):
        return None


def parse_float_or_none(val):
    if val is None or val == "":
        return None
    try:
        return float(str(val).replace(",", "."))
    except (TypeError, ValueError):
        return None


def _norm_team(name):
    s = str(name or "").translate(_TR_MAP).lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    s = re.sub(
        r"\b(fc|cf|sc|fk|sk|ac|as|cd|ca|rc|sv|vfl|vfb|tsv|afc|bk|ik|if|ifk|nk|hjk|ks|ss|us|ud|sd|ad|kv)\b",
        " ",
        s,
    )
    return re.sub(r"\s+", " ", s).strip()


def _team_flags(name):
    s = str(name or "").translate(_TR_MAP).lower()
    flags = set()
    if re.search(r"\b(u\d{2}|gencler|youth|akademi)\b", s):
        flags.add("YOUTH")
    if re.search(r"\b(kadin|women|ladies|\bw\b|\(k\)|\(w\)|femenino|feminin)\b", s):
        flags.add("WOMEN")
    if re.search(r"\b(res|rezerv|reserve|ii|b)\b", s):
        flags.add("RES")
    return frozenset(flags)


def _name_sim(a, b):
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def _pair_sim(match_str, home, away):
    parts = re.split(r"\s+[-–]\s+", str(match_str), maxsplit=1)
    if len(parts) != 2:
        return 0.0
    sh = _name_sim(_norm_team(parts[0]), _norm_team(home))
    sa = _name_sim(_norm_team(parts[1]), _norm_team(away))
    return (sh + sa) / 2.0


def match_nesine_event(code, match_str, json_date_str, by_code, all_events):
    try:
        j_dt = datetime.strptime(json_date_str, "%Y-%m-%d").date()
    except Exception:
        j_dt = None
    if code and code in by_code:
        cand = by_code[code]
        if _pair_sim(match_str, cand["home"], cand["away"]) >= 0.35:
            return cand
    parts = re.split(r"\s+[-–]\s+", str(match_str), maxsplit=1)
    jh_raw, ja_raw = parts[0].strip(), parts[-1].strip()
    jh_n, ja_n = _norm_team(jh_raw), _norm_team(ja_raw)
    jh_f, ja_f = _team_flags(jh_raw), _team_flags(ja_raw)
    best, best_score = None, 0.0
    for ev in all_events:
        if ev["flags_h"] != jh_f or ev["flags_a"] != ja_f:
            continue
        day_bonus = 0.0
        if j_dt and ev.get("ko_dt"):
            diff_days = abs((ev["ko_dt"].date() - j_dt).days)
            if diff_days > 1:
                continue
            if diff_days == 0:
                day_bonus = 0.04
        sh = _name_sim(jh_n, ev["home_n"])
        sa = _name_sim(ja_n, ev["away_n"])
        if sh < 0.50 or sa < 0.50:
            continue
        score = ((sh + sa) / 2.0) + day_bonus
        if score > best_score:
            best_score, best = score, ev
    return best if best_score >= 0.62 else None


def _resolve_target_date(tarih_str):
    t = str(tarih_str or "").strip().upper()
    now_tr = datetime.now(TR_TZ)
    if t in ("TUMU", "ALL", ""):
        return None
    if t == "BUGUN":
        return now_tr.date()
    if t == "YARIN":
        return (now_tr + timedelta(days=1)).date()
    return datetime.strptime(t, "%Y-%m-%d").date()


def fetch_nesine_bulletin(filter_date="BUGUN"):
    url = "https://cdnbulten.nesine.com/api/bulten/getprebultenfull"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.nesine.com/iddaa/futbol",
        "Cache-Control": "no-cache",
    }
    by_code, all_events = {}, []
    target_date = _resolve_target_date(filter_date)
    try:
        resp = SESSION.get(url, headers=headers, params={"t": int(time.time())}, timeout=25)
        if resp.status_code != 200:
            print(f"⚠️ Nesine API HTTP {resp.status_code} döndü.")
            return by_code, all_events
        ea = resp.json().get("sg", {}).get("EA", [])
    except Exception as e:
        print(f"⚠️ Nesine API bağlantı hatası: {e}")
        return by_code, all_events

    for ev in ea:
        if ev.get("TYPE") != 1:
            continue
        home = str(ev.get("HN", "")).strip()
        away = str(ev.get("AN", "")).strip()
        if not home or not away:
            continue
        code = str(ev.get("C", "")).strip()
        esd = ev.get("ESD", 0) or 0
        ko_dt = datetime.fromtimestamp(esd / 1000.0, tz=TR_TZ) if esd > 0 else None
        if target_date and (not ko_dt or ko_dt.date() != target_date):
            continue

        ms1 = msx = ms2 = a25 = u25 = kgv = kgy = iy1 = iyx = iy2 = None
        for m in ev.get("MA", []):
            mtid = m.get("MTID")
            mst = m.get("MST")
            oca = m.get("OCA", []) or []
            if not oca:
                continue
            oc = sorted(oca, key=lambda x: x.get("N", 0))
            if mtid == 1 and len(oc) == 3 and ms1 is None:
                by_n = {int(x.get("N", 0)): parse_odd(x.get("O")) for x in oc}
                v1, vx, v2 = by_n.get(1), by_n.get(2), by_n.get(3)
                if v1 and vx and v2:
                    ms1, msx, ms2 = v1, vx, v2
            elif (mtid == MTID_25 or (MTID_25 == 12 and mst == 101)) and len(oc) == 2 and a25 is None:
                sov_raw = m.get("SOV")
                if sov_raw is None or sov_raw == "":
                    sov_raw = oc[0].get("SOV")
                sov = parse_float_or_none(sov_raw)
                if sov is not None and abs(sov - 2.5) < 1e-6:
                    by_n = {int(x.get("N", 0)): parse_odd(x.get("O")) for x in oc}
                    v1, v2 = by_n.get(1), by_n.get(2)
                    if v1 and v2:
                        a25, u25 = (v2, v1) if ALT_UST_TERS else (v1, v2)
            elif MTID_KG and (mtid == MTID_KG or (MTID_KG == 38 and mst == 89)) and len(oc) == 2 and kgv is None:
                by_n = {int(x.get("N", 0)): parse_odd(x.get("O")) for x in oc}
                v1, v2 = by_n.get(1), by_n.get(2)
                if v1 and v2:
                    kgv, kgy = v1, v2
            elif MTID_IY and (mtid == MTID_IY or (MTID_IY == 7 and mst == 88)) and len(oc) == 3 and iy1 is None:
                by_n = {int(x.get("N", 0)): parse_odd(x.get("O")) for x in oc}
                v1, vx, v2 = by_n.get(1), by_n.get(2), by_n.get(3)
                if v1 and vx and v2:
                    iy1, iyx, iy2 = v1, vx, v2

        if ms1 and msx and ms2:
            rec = {
                "code": code,
                "home": home,
                "away": away,
                "title": f"{home} - {away}",
                "home_n": _norm_team(home),
                "away_n": _norm_team(away),
                "flags_h": _team_flags(home),
                "flags_a": _team_flags(away),
                "date": ko_dt.strftime("%Y-%m-%d") if ko_dt else "",
                "time": ko_dt.strftime("%H:%M") if ko_dt else "",
                "ko_dt": ko_dt,
                "lig": "",
                "odds": {
                    "ms1": ms1, "msx": msx, "ms2": ms2,
                    "a25": a25, "u25": u25,
                    "kgv": kgv, "kgy": kgy,
                    "iy1": iy1, "iyx": iyx, "iy2": iy2,
                },
            }
            if code:
                by_code[code] = rec
            all_events.append(rec)
    return by_code, all_events


def github_get_text(path):
    raw_url = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{GITHUB_BRANCH}/{path}"
    try:
        h = _gh_headers()
        h["Cache-Control"] = "no-cache"
        r = SESSION.get(raw_url, params={"t": int(time.time())}, headers=h, timeout=30)
        if r.ok:
            return r.text
    except requests.RequestException:
        pass
    api_url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{path}?ref={GITHUB_BRANCH}"
    r = SESSION.get(api_url, headers=_gh_headers("application/vnd.github.raw+json"), timeout=30)
    r.raise_for_status()
    return r.text


def github_get_json(path):
    return json.loads(github_get_text(path))


def list_archive_files():
    """arsiv/ altındaki tüm veri_*.js (veri_1.js hariç) dosyalarını sayısal sırayla keşfeder."""
    api_url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/arsiv?ref={GITHUB_BRANCH}"
    try:
        r = SESSION.get(api_url, headers=_gh_headers("application/vnd.github+json"), timeout=30)
        if r.ok:
            items = r.json()
            found = []
            for it in items:
                name = str(it.get("name", ""))
                m = re.match(r"^veri_(\d+)\.js$", name)
                if m:
                    num = int(m.group(1))
                    if num >= 2:
                        found.append((num, f"arsiv/{name}"))
            if found:
                found.sort(key=lambda x: x[0])
                return [p for _, p in found]
    except Exception as e:
        print(f"⚠️ arsiv/ listesi GitHub API'den alınamadı ({e}), dinamik tarama deneniyor...")

    # API başarısız olursa ardışık raw URL taraması (veri_2.js .. 404 görene kadar)
    paths = []
    idx = 2
    max_probe = 100
    while idx <= max_probe:
        p = f"arsiv/veri_{idx}.js"
        raw_url = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{GITHUB_BRANCH}/{p}"
        try:
            r = SESSION.head(raw_url, params={"t": int(time.time())}, headers=_gh_headers(), timeout=10)
            if r.status_code == 404:
                break
            if r.ok:
                paths.append(p)
        except requests.RequestException:
            break
        idx += 1
    return paths


def _parse_meta_date(val):
    m = re.match(r"^(\d{4})[-./](\d{1,2})[-./](\d{1,2})", str(val or "").strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def _archive_row_date_key(r, ref_ymd=None):
    if not isinstance(r, list) or len(r) <= 9:
        return (0, 0, 0)
    raw = str(r[9] or "").split("|", 1)[0].strip()
    m = re.match(r"^(\d{4})[-./](\d{1,2})[-./](\d{1,2})$", raw)
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.match(r"^(\d{1,2})[-./](\d{1,2})[-./](\d{4})$", raw)
    if m:
        return (int(m.group(3)), int(m.group(2)), int(m.group(1)))
    m = re.match(r"^(\d{1,2})[-./](\d{1,2})$", raw)
    if m:
        day, month = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            if ref_ymd:
                ref_y, ref_m, ref_d = ref_ymd
                year = ref_y if (month, day) <= (ref_m, ref_d) else (ref_y - 1)
                return (year, month, day)
            return (0, month, day)
    return (0, 0, 0)


def load_archive_fast():
    t1 = github_get_text("arsiv/veri_1.js")
    m_meta = re.search(r"const\s+META\s*=\s*(\{.*?\});", t1, re.S)
    meta = json.loads(m_meta.group(1)) if m_meta else {}

    archive_paths = list_archive_files()
    if not archive_paths:
        raise RuntimeError("arsiv/ altında yüklenecek veri_*.js dosyası bulunamadı.")

    rows = []
    for path in archive_paths:
        try:
            txt = github_get_text(path).strip()
            m = re.search(r"D\.push\((.*)\);\s*$", txt, re.S)
            if not m:
                print(f"⚠️ {path} formatı okunamadı (D.push bloğu eksik veya kesik), atlandı.")
                continue
            chunk = json.loads("[" + m.group(1) + "]")
            if isinstance(chunk, list):
                rows.extend([r for r in chunk if isinstance(r, list) and len(r) >= 10])
        except Exception as e:
            print(f"⚠️ {path} yüklenirken hata: {e}")

    print(f"📂 Yüklenen arşiv dosyaları ({len(archive_paths)}): {archive_paths[0]} … {archive_paths[-1]}")

    now_d = datetime.now(TR_TZ).date()
    ref_ymd = _parse_meta_date(meta.get("son")) or (now_d.year, now_d.month, now_d.day)
    if (now_d.year, now_d.month, now_d.day) > ref_ymd:
        ref_ymd = (now_d.year, now_d.month, now_d.day)

    first_k = next((_archive_row_date_key(r, ref_ymd) for r in rows if _archive_row_date_key(r, ref_ymd) != (0, 0, 0)), (0, 0, 0))
    last_k = next((_archive_row_date_key(r, ref_ymd) for r in reversed(rows) if _archive_row_date_key(r, ref_ymd) != (0, 0, 0)), (0, 0, 0))
    if first_k != (0, 0, 0) and last_k != (0, 0, 0) and first_k < last_k:
        rows.reverse()
    rows.sort(key=lambda r: _archive_row_date_key(r, ref_ymd), reverse=True)

    if rows:
        ilk = rows[0][9] if isinstance(rows[0], list) and len(rows[0]) > 9 else rows[0]
        son = rows[-1][9] if isinstance(rows[-1], list) and len(rows[-1]) > 9 else rows[-1]
        print(f"📅 Arşiv sıra kontrol ({len(rows)}): en yeni={ilk} | en eski={son}")
    return meta, rows


def _parse_github_ko_dt(date_str, time_str):
    try:
        return datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M").replace(tzinfo=TR_TZ)
    except Exception:
        return None


def _safe_extract_odds_from_gh(mx):
    """Yeni/eski şemalardaki ek.oranlar, diger/radar, bk ve mds/sonuc.skor yapılarıyla güvenli çalışır."""
    od = {}
    ek = mx.get("ek") if isinstance(mx.get("ek"), dict) else {}
    oranlar = ek.get("oranlar") if isinstance(ek.get("oranlar"), list) else []
    for p in oranlar:
        if not isinstance(p, dict):
            continue
        pz = p.get("pazar")
        cz = str(p.get("cizgi") or "")
        for s in (p.get("secenek") or []):
            if not isinstance(s, dict):
                continue
            val = parse_odd(s.get("son"))
            if val:
                od[(pz, cz, s.get("ad"))] = val
    return od


def load_github_bulletin_events(filter_date="BUGUN"):
    gunler_obj = github_get_json("veri/gunler.json")
    gunler = gunler_obj.get("gunler", [])
    bugun = gunler_obj.get("bugun") or (gunler[-1] if gunler else "")
    t = str(filter_date or "").strip().upper()
    if t in ("BUGUN", "TUMU", "ALL", ""):
        secili = bugun
    elif t == "YARIN":
        if bugun in gunler and gunler.index(bugun) + 1 < len(gunler):
            secili = gunler[gunler.index(bugun) + 1]
        else:
            secili = (datetime.strptime(bugun, "%Y-%m-%d").date() + timedelta(days=1)).strftime("%Y-%m-%d")
    else:
        secili = str(filter_date).strip()

    data = github_get_json(f"veri/{secili}.json")
    events = []
    for mx in data.get("maclar", []):
        if not isinstance(mx, dict):
            continue
        od = _safe_extract_odds_from_gh(mx)
        ms1, msx, ms2 = od.get(("MS", "", "1")), od.get(("MS", "", "X")), od.get(("MS", "", "2"))
        if not (ms1 and msx and ms2):
            continue
        home, away, saat = mx.get("ev", ""), mx.get("dep", ""), mx.get("saat", "")
        # diger/radar, bk ve mds/sonuc.skor gibi opsiyonel yeni alanlar güvenli okunur
        diger = mx.get("diger") if isinstance(mx.get("diger"), dict) else {}
        mds = mx.get("mds") if isinstance(mx.get("mds"), dict) else {}
        sonuc = mx.get("sonuc") if isinstance(mx.get("sonuc"), dict) else {}

        events.append({
            "code": str(mx.get("kod", "")).strip(),
            "home": home,
            "away": away,
            "title": f"{home} - {away}",
            "home_n": _norm_team(home),
            "away_n": _norm_team(away),
            "flags_h": _team_flags(home),
            "flags_a": _team_flags(away),
            "date": secili,
            "time": saat,
            "ko_dt": _parse_github_ko_dt(secili, saat),
            "lig": mx.get("lig", ""),
            "radar": bool(diger.get("radar") or diger.get("bk")),
            "sonuc_skor": sonuc.get("skor") or mds.get("skor") or "",
            "odds": {
                "ms1": ms1, "msx": msx, "ms2": ms2,
                "a25": od.get(("2,5", "", "Alt")),
                "u25": od.get(("2,5", "", "Üst")),
                "kgv": od.get(("KG", "", "Var")),
                "kgy": od.get(("KG", "", "Yok")),
                "iy1": od.get(("İY", "", "1")),
                "iyx": od.get(("İY", "", "X")),
                "iy2": od.get(("İY", "", "2")),
            },
            "kaynak": "GitHub",
            "son_gorulme": "JSON son",
        })
    return secili, events


def _event_to_dict(ev):
    d = {k: v for k, v in ev.items() if k not in ("ko_dt", "flags_h", "flags_a", "durum")}
    d["ko_iso"] = ev["ko_dt"].isoformat() if ev.get("ko_dt") else ""
    d["flags_h"] = sorted(ev.get("flags_h", ()))
    d["flags_a"] = sorted(ev.get("flags_a", ()))
    return d


def _dict_to_event(d):
    ev = {k: v for k, v in d.items() if k not in ("ko_iso", "flags_h", "flags_a", "durum")}
    ko_iso = d.get("ko_iso", "")
    if ko_iso:
        dt = datetime.fromisoformat(ko_iso)
        ev["ko_dt"] = dt.astimezone(TR_TZ) if dt.tzinfo else dt.replace(tzinfo=TR_TZ)
    else:
        ev["ko_dt"] = None
    ev["flags_h"] = frozenset(d.get("flags_h", ()))
    ev["flags_a"] = frozenset(d.get("flags_a", ()))
    if not ev.get("home_n"):
        ev["home_n"] = _norm_team(ev.get("home", ""))
    if not ev.get("away_n"):
        ev["away_n"] = _norm_team(ev.get("away", ""))
    return ev


def _load_state():
    if not os.path.exists(STATE_FILE):
        return {"events": {}, "alerted": {}}
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        ev_map = {str(k): _dict_to_event(v) for k, v in (raw.get("events") or {}).items()}
        alerted = raw.get("alerted") if isinstance(raw.get("alerted"), dict) else {}
        return {"events": ev_map, "alerted": alerted}
    except Exception as e:
        print(f"⚠️ {STATE_FILE} okunamadı: {e}")
        return {"events": {}, "alerted": {}}


def _save_state(state_obj):
    tmp = STATE_FILE + ".tmp"
    payload = {
        "events": {k: _event_to_dict(v) for k, v in state_obj["events"].items()},
        "alerted": state_obj["alerted"],
    }
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_FILE)


def _load_json_dict(path):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _save_json_atomic(path, payload):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _match_status_label(ko_dt, now_tr):
    if not ko_dt:
        return "Bilinmiyor"
    diff_dk = int((now_tr - ko_dt).total_seconds() // 60)
    if diff_dk < 0:
        kalan = abs(diff_dk)
        return f"⏳ {kalan // 60}s {kalan % 60}dk sonra" if kalan >= 60 else f"⏳ {kalan} dk sonra"
    if diff_dk <= 47:
        return f"🔴 1Y (+{diff_dk} dk)"
    if diff_dk <= 65:
        return f"⏸️ İY? (+{diff_dk} dk)"
    if diff_dk <= 115:
        return f"🔴 2Y (+{diff_dk} dk)"
    return f"🏁 Bitti? (+{diff_dk} dk)"


def merge_with_state(nesine_events, state_obj, filter_date="BUGUN"):
    now_tr = datetime.now(TR_TZ)
    now_lbl = now_tr.strftime("%d.%m %H:%M")
    target_date = _resolve_target_date(filter_date)
    cache = state_obj["events"]

    for ev in nesine_events:
        key = str(ev.get("code") or f"{ev.get('date','')}_{ev.get('title','')}").strip()
        prev = cache.get(key)
        if prev is None:
            gh_items = [(k, v) for k, v in cache.items() if v.get("kaynak") == "GitHub"]
            if gh_items:
                dup = match_nesine_event(
                    ev.get("code", ""),
                    ev.get("title", ""),
                    ev.get("date", ""),
                    {str(v["code"]): v for _, v in gh_items if v.get("code")},
                    [v for _, v in gh_items],
                )
                if dup is not None:
                    prev = dup
                    for k, v in gh_items:
                        if v is dup:
                            cache.pop(k, None)
                            break
        if prev and not ev.get("lig") and prev.get("lig"):
            ev["lig"] = prev["lig"]
        ev["kaynak"] = "Nesine"
        ev["son_gorulme"] = now_lbl
        cache[key] = ev

    if GITHUB_EKSIK_EKLE:
        gh_dates = [target_date.strftime("%Y-%m-%d")] if target_date else [now_tr.strftime("%Y-%m-%d")]
        if now_tr.hour < 4 and (not target_date or target_date == now_tr.date()):
            gh_dates.append((now_tr - timedelta(days=1)).strftime("%Y-%m-%d"))
        cache_by_code = {str(e["code"]): e for e in cache.values() if e.get("code")}
        cache_list = list(cache.values())
        for d_str in sorted(set(gh_dates)):
            try:
                _, gh_events = load_github_bulletin_events(filter_date=d_str)
            except Exception:
                continue
            for gev in gh_events:
                gkey = str(gev.get("code") or f"{gev.get('date','')}_{gev.get('title','')}").strip()
                existing = cache.get(gkey) or match_nesine_event(
                    gkey, f"{gev.get('home','')} - {gev.get('away','')}", d_str, cache_by_code, cache_list
                )
                if existing is not None:
                    if not existing.get("lig") and gev.get("lig"):
                        existing["lig"] = gev["lig"]
                    continue
                cache[gkey] = gev
                if gev.get("code"):
                    cache_by_code[str(gev["code"])] = gev
                cache_list.append(gev)

    max_age = timedelta(hours=CACHE_SAKLAMA_SAAT)
    state_obj["events"] = {
        k: v for k, v in cache.items()
        if v.get("ko_dt") is None or (now_tr - v["ko_dt"]) <= max_age
    }
    state_obj["alerted"] = {
        k: v for k, v in state_obj["alerted"].items()
        if k in state_obj["events"]
    }

    merged = []
    for ev in state_obj["events"].values():
        ko = ev.get("ko_dt")
        diff_dk = int((now_tr - ko).total_seconds() // 60) if ko else -1
        if target_date:
            tarih_uyumlu = bool(ko and ko.date() == target_date)
            pencere_ici_dun = bool(ko and 0 <= diff_dk <= GECMIS_GOSTER_DK and target_date == now_tr.date())
            if not (tarih_uyumlu or pencere_ici_dun):
                continue
        if diff_dk > GECMIS_GOSTER_DK:
            continue
        ev_copy = dict(ev)
        ev_copy["durum"] = _match_status_label(ko, now_tr)
        ev_copy["started"] = bool(ko and now_tr >= ko)
        ev_copy.setdefault("kaynak", "Nesine")
        ev_copy.setdefault("son_gorulme", "?")
        merged.append(ev_copy)

    merged.sort(key=lambda x: x["ko_dt"] if x.get("ko_dt") else datetime.max.replace(tzinfo=TR_TZ))
    return merged


def scan_all_margins(pool, odds_dict, secili_marj=4):
    checks = []
    for idx, k in [
        (0, "ms1"), (1, "msx"), (2, "ms2"),
        (3, "u25"), (4, "a25"),
        (10, "kgv"), (11, "kgy"),
        (12, "iy1"), (13, "iyx"), (14, "iy2"),
    ]:
        v = odds_dict.get(k)
        if v is not None and 1.0 < float(v) < 100.0:
            checks.append((idx, float(v)))

    stats = {
        m: {"n": 0, "ust": 0, "alt00": 0, "pct": 0.0, "ser_00": 0, "ser_bitti": False}
        for m in MARJLAR
    }
    if not checks:
        return stats

    for r in pool:
        if not isinstance(r, list) or len(r) < 7:
            continue
        max_rel = 0.0
        ok = True
        for idx, v in checks:
            if len(r) <= idx:
                ok = False
                break
            try:
                rv = float(r[idx])
            except (TypeError, ValueError):
                ok = False
                break
            if rv <= 1.0:
                ok = False
                break
            rel = abs(rv - v) / v
            if rel > 0.15:
                ok = False
                break
            if rel > max_rel:
                max_rel = rel
        if not ok:
            continue

        try:
            ust = 1 if (float(r[5]) + float(r[6])) >= 1 else 0
        except (TypeError, ValueError):
            continue

        for m in MARJLAR:
            if max_rel <= m / 100.0:
                s = stats[m]
                s["n"] += 1
                if ust:
                    s["ust"] += 1
                    s["ser_bitti"] = True
                else:
                    s["alt00"] += 1
                    if not s["ser_bitti"]:
                        s["ser_00"] += 1

    for m in MARJLAR:
        s = stats[m]
        s["pct"] = (100.0 * s["ust"] / s["n"]) if s["n"] else 0.0
    return stats


def _fmt_margin_cell(s):
    if s["n"] == 0:
        return "–"
    return f"{s['n']} | %{s['pct']:.1f} | {s['ser_00']}".replace(".", ",")


def _min_odd_str(pct):
    return "–" if pct <= 0 else tr_f(100.0 / pct, 2)


def send_telegram(text):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("ℹ️ Telegram secret tanımlı değil, mesaj atlandı.")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        r = SESSION.post(
            url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=20,
        )
        if not r.ok:
            print(f"⚠️ Telegram HTTP {r.status_code}: {r.text}")
            return False
        return True
    except Exception as e:
        print(f"⚠️ Telegram gönderim hatası: {e}")
        return False


def build_pages_html(now_tr, archive_meta, kaynak_adi, scanned_cnt, liste, alert_cnt, sent_cnt):
    def _safe_json(obj):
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
        "tol": TOLERANS_YUZDE,
        "minN": MIN_BENZER_MAC,
        "scanned": scanned_cnt,
        "shown": len(liste),
        "newTg": sent_cnt,
        "alarmCnt": alert_cnt,
    }
    ui_rows = [
        {
            "dt": x["Tarih/Saat"],
            "durum": x["Durum"],
            "code": str(x["Kod"]),
            "match": x["Maç"],
            "lig": x.get("Lig", ""),
            "ms": x["MS"],
            "au": x["2,5 A/Ü"],
            "kg": x["KG V/Y"],
            "iy": x["İY 1/X/2"],
            "m2": x["±%2"],
            "m4": x["±%4"],
            "m8": x["±%8"],
            "m15": x["±%15"],
            "m2p": round(x["_stats"][2]["pct"], 1),
            "m4p": round(x["_stats"][4]["pct"], 1),
            "m8p": round(x["_stats"][8]["pct"], 1),
            "n2": x["_stats"][2]["n"],
            "n4": x["_stats"][4]["n"],
            "s2": x["_stats"][2]["ser_00"] if x["_stats"][2]["n"] else -1,
            "s4": x["_stats"][4]["ser_00"] if x["_stats"][4]["n"] else -1,
            "s8": x["_stats"][8]["ser_00"] if x["_stats"][8]["n"] else -1,
            "s15": x["_stats"][15]["ser_00"] if x["_stats"][15]["n"] else -1,
            "alt00": x["0-0 (n)"],
            "minOdd": x["Kırılım"],
            "alarm": int(x["_alarm"]),
            "started": int(x["_started"]),
        }
        for x in liste
    ]

    tpl = """<!doctype html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>İY 0,5 Üst — Canlı Oran Analiz</title>
<style>
:root{--bg:#f4f3ef;--card:#fff;--ink:#1d1d1b;--muted:#66645e;--line:#e2dfd7;--acc:#1f6f5c;--accbg:#e4f2ed;--warn:#b45309;--warnbg:#fdf2df}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;font-size:14px;line-height:1.4}
.wrap{max-width:1460px;margin:0 auto;padding:14px}
.hdr{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px;margin-bottom:12px}
.hdr-top{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:8px}
h1{margin:0;font-size:19px}
.nav{font-size:12.5px;color:var(--acc);text-decoration:none;font-weight:600;border:1px solid #bddfd3;background:var(--accbg);padding:5px 10px;border-radius:8px}
.pills{display:flex;flex-wrap:wrap;gap:6px;font-size:12px}
.pill{background:var(--bg);border:1px solid var(--line);border-radius:999px;padding:4px 10px}
.pill.al{background:var(--warnbg);border-color:#f0c987;color:var(--warn);font-weight:700}
.note{font-size:12px;color:var(--muted);margin-top:8px}
.ctrl{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:10px;position:sticky;top:0;z-index:10;background:var(--bg);padding:6px 0}
.ctrl input{flex:1 1 200px;padding:9px 12px;border:1px solid var(--line);border-radius:10px;background:#fff;font-size:14px}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{border:1px solid var(--line);background:#fff;color:var(--ink);padding:7px 11px;border-radius:999px;font-size:12px;font-weight:600;cursor:pointer}
.chip.on{background:var(--acc);border-color:var(--acc);color:#fff}
.tbl-box{background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:auto;max-height:76vh}
table{width:100%;border-collapse:collapse;font-size:12.5px;font-variant-numeric:tabular-nums}
th{position:sticky;top:0;background:var(--acc);color:#fff;text-align:left;padding:9px 8px;white-space:nowrap}
td{padding:8px;border-top:1px solid var(--line);white-space:nowrap;vertical-align:top}
tr.al td{background:#fff8eb}
tr.al td:first-child{border-left:4px solid var(--warn)}
.badge{display:inline-block;font-size:11px;font-weight:700;padding:2px 7px;border-radius:6px;background:var(--warn);color:#fff;margin-right:5px}
.ser-hi{display:inline-block;padding:1px 5px;border-radius:5px;background:#fee2e2;color:#991b1b;font-weight:700}
.cards{display:none;flex-direction:column;gap:9px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px}
.card.al{background:#fff8eb;border-left:4px solid var(--warn)}
.ct{font-weight:700;font-size:15px}
.cm{font-size:12px;color:var(--muted);margin:3px 0 7px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:6px;font-size:12px;font-variant-numeric:tabular-nums}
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
    <div class="note">S = En yeni benzer maçtan geriye doğru ilk İY 0,5 Üst sonucuna kadar aralıksız 0-0 sayısı (0: son benzer maç Üst bitti · ≥2 vurgulu · –: benzer maç yok).</div>
  </div>
  <div class="ctrl">
    <input id="q" type="search" placeholder="Takım, lig veya kod ara...">
    <div class="chips" id="chips">
      <button class="chip on" data-f="all">Tümü</button>
      <button class="chip" data-f="alarm">Alarmlar (%2 &amp; %4 &gt; %85)</button>
      <button class="chip" data-f="ser2">0-0 Seri ≥ 2 (Seçili)</button>
      <button class="chip" data-f="pre">Başlamamış</button>
    </div>
  </div>
  <div class="tbl-box"><table><thead><tr>
    <th>#</th><th>Tarih/Saat</th><th>Durum</th><th>Kod</th><th>Maç</th><th>Lig</th>
    <th>MS</th><th>2,5 A/Ü</th>
    <th title="n | İY 0,5 Üst % | En son aralıksız 0-0 sayısı">±%2 (n|%|S)</th>
    <th title="n | İY 0,5 Üst % | En son aralıksız 0-0 sayısı">±%4 (n|%|S)</th>
    <th title="n | İY 0,5 Üst % | En son aralıksız 0-0 sayısı">±%8 (n|%|S)</th>
    <th title="n | İY 0,5 Üst % | En son aralıksız 0-0 sayısı">±%15 (n|%|S)</th>
    <th>0-0</th><th>Kırılım</th>
  </tr></thead><tbody id="tb"></tbody></table></div>
  <div class="cards" id="cards"></div>
</div>
<script>
const M = __META__;
const R = __ROWS__;
let mode = "all";
const selSerKey = M.tol === 2 ? "s2" : (M.tol === 8 ? "s8" : (M.tol === 15 ? "s15" : "s4"));
const esc = s => String(s==null?"":s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
const fmtM = (val, ser) => {
  if (ser >= 2) {
    const parts = String(val).split(" | ");
    if (parts.length === 3) {
      return esc(parts[0] + " | " + parts[1] + " | ") + '<span class="ser-hi">' + esc(parts[2]) + '</span>';
    }
  }
  return esc(val);
};
document.getElementById("pills").innerHTML = [
  ["Güncelleme: " + M.updated, ""],
  ["Kaynak: " + M.source, ""],
  ["Arşiv: " + M.archive, ""],
  ["Tarih / Tol: " + M.dateFilter + " · ±%" + M.tol, ""],
  ["Min maç: " + M.minN, ""],
  ["Taranan: " + M.scanned, ""],
  ["Gösterilen: " + M.shown, ""],
  ["Yeni TG: " + M.newTg, ""],
  ["Alarm: " + M.alarmCnt, "al"],
].map(x => '<span class="pill '+x[1]+'">'+esc(x[0])+'</span>').join("");
function render(){
  const q = document.getElementById("q").value.trim().toLowerCase();
  const data = R.filter(r => {
    if (mode === "alarm" && r.alarm !== 1) return false;
    if (mode === "ser2" && r[selSerKey] < 2) return false;
    if (mode === "pre" && r.started === 1) return false;
    if (q && (r.match+" "+r.lig+" "+r.code).toLowerCase().indexOf(q) === -1) return false;
    return true;
  });
  document.getElementById("tb").innerHTML = data.length ? data.map((r,i) =>
    '<tr class="'+(r.alarm?"al":"")+'"><td>'+(i+1)+'</td><td>'+esc(r.dt)+'</td><td>'+esc(r.durum)+'</td><td>'+esc(r.code)+'</td>' +
    '<td><b>'+(r.alarm?'<span class="badge">ALARM</span>':'')+esc(r.match)+'</b></td><td>'+esc(r.lig||"–")+'</td>' +
    '<td>'+esc(r.ms)+'</td><td>'+esc(r.au)+'</td><td><b>'+fmtM(r.m2,r.s2)+'</b></td><td><b>'+fmtM(r.m4,r.s4)+'</b></td>' +
    '<td>'+fmtM(r.m8,r.s8)+'</td><td>'+fmtM(r.m15,r.s15)+'</td><td>'+esc(r.alt00)+'</td><td>'+esc(r.minOdd)+'</td></tr>'
  ).join("") : '<tr><td colspan="14" style="text-align:center;padding:24px;color:#666">Kayıt yok.</td></tr>';
  document.getElementById("cards").innerHTML = data.map(r =>
    '<div class="card '+(r.alarm?"al":"")+'"><div class="ct">'+(r.alarm?'<span class="badge">ALARM</span>':'')+esc(r.match)+'</div>' +
    '<div class="cm">'+esc(r.dt)+' · '+esc(r.durum)+' · Kod '+esc(r.code)+(r.lig?' · '+esc(r.lig):'')+'</div>' +
    '<div class="grid"><div><b>±%2:</b> '+fmtM(r.m2,r.s2)+'</div><div><b>±%4:</b> '+fmtM(r.m4,r.s4)+'</div>' +
    '<div><b>±%8:</b> '+fmtM(r.m8,r.s8)+'</div><div><b>±%15:</b> '+fmtM(r.m15,r.s15)+'</div>' +
    '<div><b>MS:</b> '+esc(r.ms)+'</div><div><b>Kırılım:</b> '+esc(r.minOdd)+'</div></div></div>'
  ).join("");
}
document.getElementById("q").addEventListener("input", render);
document.querySelectorAll("#chips .chip").forEach(b => b.addEventListener("click", () => {
  document.querySelectorAll("#chips .chip").forEach(x => x.classList.remove("on"));
  b.classList.add("on"); mode = b.dataset.f; render();
}));
render();
</script>
</body>
</html>"""
    return tpl.replace("__META__", _safe_json(meta)).replace("__ROWS__", _safe_json(ui_rows))


def main():
    now_tr = datetime.now(TR_TZ)
    now_str = now_tr.strftime("%Y-%m-%d %H:%M")
    secili_marj = TOLERANS_YUZDE if TOLERANS_YUZDE in MARJLAR else 4

    meta, archive_rows = load_archive_fast()
    state_obj = _load_state()
    scan_log = _load_json_dict(SCAN_LOG_FILE)

    _, nesine_events = fetch_nesine_bulletin(filter_date=TARIH_FILTRE)
    kaynak_adi = "Nesine + state önbellek" + (" + GitHub" if GITHUB_EKSIK_EKLE else "")
    if nesine_events or state_obj["events"]:
        events = merge_with_state(nesine_events, state_obj, filter_date=TARIH_FILTRE)
    elif GITHUB_YEDEK:
        secili_gun, events = load_github_bulletin_events(filter_date=TARIH_FILTRE)
        for ev in events:
            ev["durum"] = _match_status_label(ev.get("ko_dt"), now_tr)
            ev["started"] = bool(ev.get("ko_dt") and now_tr >= ev["ko_dt"])
        kaynak_adi = f"GitHub yedek (veri/{secili_gun}.json)"
    else:
        events = []

    tarama = []
    for ev in events:
        od = ev["odds"]
        active_odds = {"ms1": od["ms1"], "msx": od["msx"], "ms2": od["ms2"]}
        if KULLAN_25_ALT and od.get("a25"): active_odds["a25"] = od["a25"]
        if KULLAN_25_UST and od.get("u25"): active_odds["u25"] = od["u25"]
        if KULLAN_KG:
            if od.get("kgv"): active_odds["kgv"] = od["kgv"]
            if od.get("kgy"): active_odds["kgy"] = od["kgy"]
        if KULLAN_IY:
            if od.get("iy1"): active_odds["iy1"] = od["iy1"]
            if od.get("iyx"): active_odds["iyx"] = od["iyx"]
            if od.get("iy2"): active_odds["iy2"] = od["iy2"]

        stats = scan_all_margins(archive_rows, active_odds, secili_marj=secili_marj)
        s2, s4, s_sel = stats[2], stats[4], stats[secili_marj]
        is_alarm = bool(
            s2["n"] >= ALARM_MIN_N
            and s4["n"] >= ALARM_MIN_N
            and s2["pct"] > ALARM_MIN_PCT
            and s4["pct"] > ALARM_MIN_PCT
        )

        item = {
            "Tarih": ev.get("date", ""),
            "Saat": ev.get("time", ""),
            "Tarih/Saat": f"{ev['date'][5:]} {ev['time']}" if ev.get("date") else ev.get("time", ""),
            "Durum": ev.get("durum", ""),
            "Kod": str(ev.get("code", "")),
            "Maç": ev["title"],
            "Lig": ev.get("lig", ""),
            "MS": f"{tr_f(od['ms1'])} / {tr_f(od['msx'])} / {tr_f(od['ms2'])}",
            "2,5 A/Ü": f"{tr_f(od.get('a25'))} / {tr_f(od.get('u25'))}",
            "KG V/Y": f"{tr_f(od.get('kgv'))} / {tr_f(od.get('kgy'))}",
            "İY 1/X/2": f"{tr_f(od.get('iy1'))} / {tr_f(od.get('iyx'))} / {tr_f(od.get('iy2'))}",
            "±%2": _fmt_margin_cell(s2),
            "±%4": _fmt_margin_cell(s4),
            "±%8": _fmt_margin_cell(stats[8]),
            "±%15": _fmt_margin_cell(stats[15]),
            "0-0 (n)": s_sel["alt00"],
            "Kırılım": _min_odd_str(s_sel["pct"]),
            "_sel_pct": s_sel["pct"],
            "_m8_pct": stats[8]["pct"],
            "_m15_pct": stats[15]["pct"],
            "_sel_n": s_sel["n"],
            "_stats": stats,
            "_alarm": is_alarm,
            "_started": bool(ev.get("started")),
        }
        tarama.append(item)

        log_key = f"{ev.get('date','')}_{ev.get('code') or ev['title']}"
        prev_log = scan_log.get(log_key, {})
        started = item["_started"]
        scan_log[log_key] = {
            "Tarih": item["Tarih"],
            "Saat": item["Saat"],
            "Kod": item["Kod"],
            "Maç": item["Maç"],
            "Lig": item["Lig"],
            "Alarm": 1 if is_alarm else 0,
            "Acilis_MS": prev_log.get("Acilis_MS") or item["MS"],
            "Kapanis_MS": prev_log.get("Kapanis_MS") if started and prev_log.get("Kapanis_MS") else item["MS"],
            "Kapanis_AÜ": prev_log.get("Kapanis_AÜ") if started and prev_log.get("Kapanis_AÜ") else item["2,5 A/Ü"],
            "Kapanis_Saat": prev_log.get("Kapanis_Saat") if started and prev_log.get("Kapanis_Saat") else now_str,
            "M2_n": s2["n"], "M2_Pct": round(s2["pct"], 1), "M2_S00": s2["ser_00"] if s2["n"] else "",
            "M4_n": s4["n"], "M4_Pct": round(s4["pct"], 1), "M4_S00": s4["ser_00"] if s4["n"] else "",
            "M8_n": stats[8]["n"], "M8_Pct": round(stats[8]["pct"], 1), "M8_S00": stats[8]["ser_00"] if stats[8]["n"] else "",
            "M15_n": stats[15]["n"], "M15_Pct": round(stats[15]["pct"], 1), "M15_S00": stats[15]["ser_00"] if stats[15]["n"] else "",
            "Son_Tarama": now_str,
        }

    gecerli = [t for t in tarama if t["_sel_n"] >= MIN_BENZER_MAC and t["_sel_pct"] >= MIN_IY05_YUZDE]
    liste = gecerli if gecerli else list(tarama)
    if SIRALA_BY == "MARJ_8_YUZDE":
        liste.sort(key=lambda z: (z["_m8_pct"], z["_sel_pct"], z["_sel_n"]), reverse=True)
    elif SIRALA_BY == "MARJ_15_YUZDE":
        liste.sort(key=lambda z: (z["_m15_pct"], z["_sel_pct"], z["_sel_n"]), reverse=True)
    elif SIRALA_BY == "BENZER_SAYISI":
        liste.sort(key=lambda z: (z["_sel_n"], z["_sel_pct"]), reverse=True)
    else:
        liste.sort(key=lambda z: (z["_alarm"], z["_sel_pct"], z["_m8_pct"], z["_sel_n"]), reverse=True)

    # Telegram alarm gönderimi: hem ±%2 hem ±%4 > %85
    sent_cnt = 0
    alarms = [x for x in liste if x["_alarm"]]
    for x in alarms:
        ak = str(x["Kod"] or f"{x['Tarih']}_{x['Maç']}")
        if not FORCE_SEND and state_obj["alerted"].get(ak):
            continue
        msg = (
            f"🚨 <b>İY 0,5 ÜST ALARM (%2 &amp; %4 &gt; %{int(ALARM_MIN_PCT)})</b>\n\n"
            f"⚽ <b>{html.escape(x['Maç'])}</b>\n"
            f"📅 {html.escape(x['Tarih/Saat'])} · {html.escape(x['Durum'])}\n"
            + (f"🏆 {html.escape(x['Lig'])}\n" if x.get("Lig") else "")
            + f"📊 MS: <code>{x['MS']}</code> | 2,5 A/Ü: <code>{x['2,5 A/Ü']}</code>\n"
            f"✅ ±%2: <b>{x['±%2']}</b>\n"
            f"✅ ±%4: <b>{x['±%4']}</b>\n"
            f"📌 ±%8: {x['±%8']} | ±%15: {x['±%15']}\n"
            f"💰 Kırılım: <b>{x['Kırılım']}</b>"
        )
        if send_telegram(msg):
            state_obj["alerted"][ak] = now_str
            sent_cnt += 1

    _save_state(state_obj)
    _save_json_atomic(SCAN_LOG_FILE, scan_log)

    pages_parent = os.path.dirname(PAGES_FILE)
    if pages_parent:
        os.makedirs(pages_parent, exist_ok=True)
    with open(PAGES_FILE, "w", encoding="utf-8") as f:
        f.write(build_pages_html(now_tr, meta, kaynak_adi, len(events), liste, len(alarms), sent_cnt))

    with open(README_FILE, "w", encoding="utf-8") as f:
        f.write(
            f"# İY 0,5 Üst — Canlı Oran Analiz\n\n"
            f"Son güncelleme: **{now_tr.strftime('%d.%m.%Y %H:%M TR')}**\n\n"
            f"- Taranan maç: **{len(events)}** | Gösterilen: **{len(liste)}** | Alarm (%2 & %4 > %{int(ALARM_MIN_PCT)}): **{len(alarms)}**\n"
            f"- Canlı Tablo: `docs/index.html` (GitHub Pages)\n"
            f"- Sonuç & Başarı Özeti: `docs/sonuclar.html`\n"
        )

    print(f"✅ İY 0,5 Üst tarama tamam: {len(liste)} maç | Alarm: {len(alarms)} | Yeni TG: {sent_cnt}")


if __name__ == "__main__":
    main()
