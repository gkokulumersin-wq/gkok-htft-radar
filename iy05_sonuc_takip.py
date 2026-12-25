import csv
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
import requests

# ── AYARLAR ───────────────────────────────────────────────────────────────────
SOURCE_REPO = os.getenv("SOURCE_REPO", "strouch/Oran-analiz").strip()
SOURCE_BRANCH = os.getenv("SOURCE_BRANCH", "main").strip()
SCAN_LOG_FILE = os.getenv("SCAN_LOG_FILE", "data/iy05_tarama_kayit.json").strip()
OUT_JSON_FILE = os.getenv("OUT_JSON_FILE", "data/iy05_sonuc_log.json").strip()
OUT_CSV_FILE = os.getenv("OUT_CSV_FILE", "data/iy05_sonuc_log.csv").strip()
RESULTS_HTML_FILE = os.getenv("RESULTS_HTML_FILE", "docs/sonuclar.html").strip()
USE_ARCHIVE_FALLBACK = os.getenv("USE_ARCHIVE_FALLBACK", "true").lower() == "true"
MAX_LOOKBACK_DAYS = int(os.getenv("MAX_LOOKBACK_DAYS", "14"))

TR_TZ = timezone(timedelta(hours=3))
_TR_MAP = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
SESSION = requests.Session()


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


def _split_title(title):
    parts = re.split(r"\s+[-–]\s+", str(title or "").strip(), maxsplit=1)
    if len(parts) == 2:
        return parts[0].strip(), parts[1].strip()
    return str(title or "").strip(), ""


def _parse_score_pair(val):
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (list, tuple)) and len(val) == 2:
        try:
            return int(val[0]), int(val[1])
        except (TypeError, ValueError):
            return None
    s = str(val).strip()
    if not s or "/" in s:
        return None
    m = re.fullmatch(r"(\d{1,2})\s*[-:]\s*(\d{1,2})", s)
    if m:
        return int(m.group(1)), int(m.group(2))
    return None


def _fmt_score(pair):
    return f"{pair[0]}-{pair[1]}" if pair else ""


def _calc_iy05(iy_str, ms_str):
    iy_p = _parse_score_pair(iy_str)
    ms_p = _parse_score_pair(ms_str)
    if not iy_p:
        return "", ""
    iy_ust = 1 if (iy_p[0] + iy_p[1]) >= 1 else 0
    sonuc = "Üst ✅" if iy_ust else "0-0 ❌"
    return sonuc, iy_ust


def _extract_scores_from_mds(mx):
    if not isinstance(mx, dict):
        return "", ""
    mds = mx.get("mds")
    if not isinstance(mds, dict):
        return "", ""

    durum = str(mds.get("d") or "").strip().lower()
    kutu = str(mds.get("kutu") or "").strip().upper()
    if durum != "post":
        return "", ""
    if kutu and kutu != "MS":
        return "", ""

    iy_p = _parse_score_pair(mds.get("iy"))
    ms_p = _parse_score_pair(mds.get("s"))

    if not (iy_p and ms_p) and isinstance(mx.get("olay"), dict):
        olay = mx["olay"]
        iy_p = iy_p or _parse_score_pair(olay.get("iy"))
        ms_p = ms_p or _parse_score_pair(olay.get("s"))

    return _fmt_score(iy_p), _fmt_score(ms_p)


def _extract_scores_from_dict(mx):
    if not isinstance(mx, dict):
        return "", ""
    pools = [mx]
    for sub_k in ("ek", "sonuc", "result", "skor", "score", "macSonucu"):
        sub = mx.get(sub_k)
        if isinstance(sub, dict):
            pools.append(sub)

    iy_keys = ("iy", "iy_skor", "iySkor", "ht", "ht_score", "htScore", "firstHalf", "ilkYari", "ilkyari")
    ms_keys = ("ms", "ms_skor", "msSkor", "ft", "ft_score", "ftScore", "final", "skor", "score", "macSonucu", "fullTime")

    iy_p = None
    ms_p = None
    for d in pools:
        if iy_p is None:
            for k in iy_keys:
                p = _parse_score_pair(d.get(k))
                if p:
                    iy_p = p
                    break
        if ms_p is None:
            for k in ms_keys:
                p = _parse_score_pair(d.get(k))
                if p:
                    ms_p = p
                    break

    if not (iy_p and ms_p):
        for d in pools:
            for k in ("skor", "score", "sonuc", "result", "ft", "ms"):
                raw = str(d.get(k) or "").strip()
                m = re.search(
                    r"(\d{1,2}\s*[-:]\s*\d{1,2})\s*\(\s*(?:(?:[İIıi][Yy]|HT)\s*)?(\d{1,2}\s*[-:]\s*\d{1,2})\s*\)",
                    raw,
                )
                if m:
                    ms_p = ms_p or _parse_score_pair(m.group(1))
                    iy_p = iy_p or _parse_score_pair(m.group(2))
                    break

    return _fmt_score(iy_p), _fmt_score(ms_p)


def github_get_text(path):
    raw_url = f"https://raw.githubusercontent.com/{SOURCE_REPO}/{SOURCE_BRANCH}/{path}"
    try:
        r = SESSION.get(
            raw_url,
            params={"t": int(time.time())},
            headers={"Cache-Control": "no-cache", "User-Agent": "Mozilla/5.0"},
            timeout=30,
        )
        if r.ok:
            return r.text
    except requests.RequestException:
        pass
    api_url = f"https://api.github.com/repos/{SOURCE_REPO}/contents/{path}?ref={SOURCE_BRANCH}"
    r = SESSION.get(
        api_url,
        headers={"Accept": "application/vnd.github.raw+json", "User-Agent": "Mozilla/5.0"},
        timeout=30,
    )
    r.raise_for_status()
    return r.text

def load_mackolik_results_for_date(date_str):
    import gzip
    import urllib.request

    url = (
        "https://www.mackolik.com/perform/p0/ajax/components/competition/"
        f"livescores/json?sports[]=Soccer&matchDate={date_str}"
    )
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/159.0.0.0 Safari/537.36"
            ),
            "Referer": "https://www.mackolik.com/canli-sonuclar",
            "Accept": "application/json, text/plain, */*",
            "Accept-Encoding": "gzip",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
            enc = str(resp.headers.get("Content-Encoding", "")).lower()
            if "gzip" in enc or raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
        payload = json.loads(raw.decode("utf-8"))
    except Exception as e:
        print(f"⚠️ Maçkolik ({date_str}) okunamadı (veri JSON'a geçilecek): {e}")
        return []

    if not isinstance(payload, dict) or payload.get("status") != "success":
        print(f"⚠️ Maçkolik ({date_str}) beklenmeyen yanıt status={payload.get('status') if isinstance(payload, dict) else type(payload)}")
        return []

    matches = (payload.get("data") or {}).get("matches") or {}
    if not isinstance(matches, dict):
        print(f"⚠️ Maçkolik ({date_str}) matches dict değil: {type(matches)}")
        return []

    items = []
    post_cnt = 0
    ht_null_iddaa = 0
    ert_cnt = 0

    for mx in matches.values():
        if not isinstance(mx, dict):
            continue
        state = str(mx.get("state") or "").strip().lower()
        substate = str(mx.get("substate") or "").strip().lower()
        box = str(mx.get("statusBoxContent") or "").strip().upper()

        if substate == "postponed" or box == "ERT":
            ert_cnt += 1
            continue
        if substate in ("cancelled", "abandoned") or box in ("İPT", "IPT", "YRD"):
            continue
        if state != "post":
            continue

        post_cnt += 1
        raw_code = mx.get("iddaaCode")
        kod = str(raw_code).strip() if raw_code not in (None, "", 0) else ""

        score = mx.get("score") or {}
        ht = score.get("ht") if isinstance(score, dict) else None
        if not isinstance(ht, dict):
            if kod:
                ht_null_iddaa += 1
            continue

        ht_h, ht_a = ht.get("home"), ht.get("away")
        if ht_h is None or ht_a is None or str(ht_h).strip() == "" or str(ht_a).strip() == "":
            if kod:
                ht_null_iddaa += 1
            continue
        try:
            iy_s = f"{int(ht_h)}-{int(ht_a)}"
        except (TypeError, ValueError):
            if kod:
                ht_null_iddaa += 1
            continue

        ms_s = ""
        ms_h, ms_a = score.get("home"), score.get("away")
        if ms_h is not None and ms_a is not None and str(ms_h).strip() != "" and str(ms_a).strip() != "":
            try:
                ms_s = f"{int(ms_h)}-{int(ms_a)}"
            except (TypeError, ValueError):
                ms_s = ""

        home = str((mx.get("homeTeam") or {}).get("name") or "").strip()
        away = str((mx.get("awayTeam") or {}).get("name") or "").strip()
        if not (home and away) and mx.get("matchName"):
            parts = str(mx["matchName"]).split(" vs ", 1)
            if len(parts) == 2:
                home, away = parts[0].strip(), parts[1].strip()

        items.append({
            "date": date_str,
            "code": kod,
            "home": home,
            "away": away,
            "home_n": _norm_team(home),
            "away_n": _norm_team(away),
            "flags_h": _team_flags(home),
            "flags_a": _team_flags(away),
            "iy": iy_s,
            "ms": ms_s,
            "src": f"mackolik/{date_str}",
        })

    iddaa_ok = sum(1 for it in items if it["code"])
    print(
        f"⚽ Maçkolik ({date_str}): toplam={len(matches)} | biten={post_cnt} | "
        f"İY skor={len(items)} (iddaa={iddaa_ok}) | iddaa_ht_yok={ht_null_iddaa} | ERT={ert_cnt}"
    )
    return items


def load_veri_results_for_date(date_str):
    mk_items = load_mackolik_results_for_date(date_str)
    mk_codes = {it["code"] for it in mk_items if it["code"]}
    veri_items = []

    try:
        data = json.loads(github_get_text(f"veri/{date_str}.json"))
        rows = data if isinstance(data, list) else (
            data.get("maclar") or data.get("sonuclar") or data.get("matches") or []
        )
        for mx in rows:
            if not isinstance(mx, dict):
                continue
            mds = mx.get("mds")
            if isinstance(mds, dict) and mds:
                iy_s, ms_s = _extract_scores_from_mds(mx)
            else:
                iy_s, ms_s = _extract_scores_from_dict(mx)
            if not iy_s:
                continue
            kod = str(mx.get("kod") or mx.get("code") or "").strip()
            home = str(mx.get("ev") or mx.get("home") or "").strip()
            away = str(mx.get("dep") or mx.get("away") or "").strip()
            if not (home and away) and (mx.get("mac") or mx.get("title")):
                home, away = _split_title(mx.get("mac") or mx.get("title"))
            veri_items.append({
                "date": date_str,
                "code": kod,
                "home": home,
                "away": away,
                "home_n": _norm_team(home),
                "away_n": _norm_team(away),
                "flags_h": _team_flags(home),
                "flags_a": _team_flags(away),
                "iy": iy_s,
                "ms": ms_s,
                "src": f"veri/{date_str}.json",
            })
    except Exception as e:
        print(f"⚠️ veri/{date_str}.json okunamadı: {e}")

    merged = list(mk_items)
    added_veri = 0
    for it in veri_items:
        if it["code"] and it["code"] in mk_codes:
            continue
        merged.append(it)
        added_veri += 1

    print(
        f"📄 Birleşik ({date_str}): mackolik={len(mk_items)} + veri_ek={added_veri} "
        f"(veri_toplam={len(veri_items)}) → {len(merged)}"
    )
    return merged
    
def _parse_meta_date(val):
    m = re.match(r"^(\d{4})[-./](\d{1,2})[-./](\d{1,2})", str(val or "").strip())
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        datetime(y, mo, d)
        return (y, mo, d)
    except ValueError:
        return None


def _normalize_archive_date(raw_date, ref_ymd):
    raw = str(raw_date or "").strip()
    m = re.match(r"^(\d{4})[-./](\d{1,2})[-./](\d{1,2})$", raw)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        m = re.match(r"^(\d{1,2})[-./](\d{1,2})[-./](\d{4})$", raw)
        if m:
            d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        else:
            m = re.match(r"^(\d{1,2})[-./](\d{1,2})$", raw)
            if not m:
                return ""
            d, mo = int(m.group(1)), int(m.group(2))
            ref_y, ref_m, ref_d = ref_ymd
            y = ref_y if (mo, d) <= (ref_m, ref_d) else (ref_y - 1)
    try:
        datetime(y, mo, d)
    except ValueError:
        return ""
    return f"{y:04d}-{mo:02d}-{d:02d}"


def load_archive_results(target_dates):
    if not target_dates:
        return {}
    now_d = datetime.now(TR_TZ).date()
    ref_ymd = (now_d.year, now_d.month, now_d.day)
    try:
        t1 = github_get_text("arsiv/veri_1.js")
        m_meta = re.search(r"const\s+META\s*=\s*(\{.*?\});", t1, re.S)
        meta = json.loads(m_meta.group(1)) if m_meta else {}
        meta_son = _parse_meta_date(meta.get("son"))
        if meta_son and meta_son > ref_ymd:
            ref_ymd = meta_son
    except Exception as e:
        print(f"⚠️ arsiv/veri_1.js okunamadı (güncel TR tarihi kullanılacak): {e}")

    by_date = {d: [] for d in target_dates}
    skipped_date = 0
    for i in range(2, 9):
        try:
            txt = github_get_text(f"arsiv/veri_{i}.js").strip()
        except Exception as e:
            print(f"⚠️ arsiv/veri_{i}.js okunamadı: {e}")
            continue
        m = re.search(r"D\.push\((.*)\);\s*$", txt, re.S)
        if not m:
            continue
        try:
            rows = json.loads("[" + m.group(1) + "]")
        except Exception:
            continue
        for r in rows:
            if not isinstance(r, list) or len(r) < 10:
                continue
            parts = str(r[9] or "").split("|")
            if len(parts) < 3:
                continue
            d_str = _normalize_archive_date(parts[0], ref_ymd)
            if not d_str:
                skipped_date += 1
                continue
            if d_str not in by_date:
                continue
            try:
                ie, id_, ge, gd = int(r[5]), int(r[6]), int(r[7]), int(r[8])
            except (TypeError, ValueError):
                continue
            home, away = parts[1].strip(), parts[2].strip()
            by_date[d_str].append({
                "date": d_str,
                "code": "",
                "home": home,
                "away": away,
                "home_n": _norm_team(home),
                "away_n": _norm_team(away),
                "flags_h": _team_flags(home),
                "flags_a": _team_flags(away),
                "iy": f"{ie}-{id_}",
                "ms": f"{ge}-{gd}",
                "src": f"arsiv/veri_{i}.js",
            })

    matched_total = sum(len(v) for v in by_date.values())
    print(
        f"📅 Arşiv yedek kontrol: ref={ref_ymd[0]:04d}-{ref_ymd[1]:02d}-{ref_ymd[2]:02d} "
        f"| hedef gün={len(by_date)} | aday maç={matched_total} | atlanan tarih={skipped_date}"
    )
    return by_date


def find_match_result(rec, candidates_by_date):
    d_str = str(rec.get("Tarih", "")).strip()
    if not d_str:
        return None
    try:
        base_dt = datetime.strptime(d_str, "%Y-%m-%d").date()
    except ValueError:
        base_dt = None

    kod = str(rec.get("Kod", "")).strip()
    home, away = _split_title(rec.get("Maç", ""))
    hn, an = _norm_team(home), _norm_team(away)
    fh, fa = _team_flags(home), _team_flags(away)

    date_order = [d_str]
    if base_dt:
        date_order.extend([
            (base_dt + timedelta(days=1)).strftime("%Y-%m-%d"),
            (base_dt - timedelta(days=1)).strftime("%Y-%m-%d"),
        ])

    if kod:
        for c_date in date_order:
            for cand in candidates_by_date.get(c_date, []):
                if cand["code"] and cand["code"] == kod:
                    return cand

    best, best_score = None, 0.0
    for c_date in date_order:
        day_bonus = 0.04 if c_date == d_str else 0.0
        for cand in candidates_by_date.get(c_date, []):
            if cand["flags_h"] != fh or cand["flags_a"] != fa:
                continue
            sh = _name_sim(hn, cand["home_n"])
            sa = _name_sim(an, cand["away_n"])
            if sh < 0.55 or sa < 0.55:
                continue
            score = ((sh + sa) / 2.0) + day_bonus
            if score > best_score:
                best_score = score
                best = cand
        if best and c_date == d_str and best_score >= 0.72:
            return best

    return best if best_score >= 0.68 else None


def load_json_dict(path):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except Exception as e:
        print(f"⚠️ {path} okunamadı: {e}")
        return {}


def save_json_atomic(path, payload):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def save_csv(path, rows):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if not rows:
        return
    base_cols = [
        "Tarih", "Saat", "Kod", "Maç", "Lig", "Alarm",
        "Acilis_MS", "Kapanis_MS", "Kapanis_AÜ", "Kapanis_Saat", "Son_Tarama",
        "M2_n", "M2_Pct", "M2_S00",
        "M4_n", "M4_Pct", "M4_S00",
        "M8_n", "M8_Pct", "M8_S00",
        "M15_n", "M15_Pct", "M15_S00",
        "IY", "MS_Skor", "IY05_Sonuc", "IY05_Geldi", "Sonuc_Kaynak", "Sonuc_Saat",
    ]
    extra = sorted({k for r in rows for k in r.keys() if k not in base_cols})
    cols = base_cols + extra
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def build_results_html(now_tr, rows, source_info):
    def _ser_int(val):
        if val is None or isinstance(val, bool) or val == "":
            return -1
        try:
            return int(val)
        except (TypeError, ValueError):
            return -1

    def _fmt_m_cell(r, n_key, p_key, s_key):
        try:
            n_int = int(r.get(n_key) or 0)
        except (TypeError, ValueError):
            n_int = 0
        if n_int == 0:
            return "–"
        s_val = r.get(s_key)
        s_str = "–" if s_val in (None, "") else str(s_val)
        return f"{n_int} | %{r.get(p_key, 0)} | {s_str}"

    total = len(rows)
    finished = [r for r in rows if r.get("IY05_Geldi") in (0, 1)]
    n_fin = len(finished)
    hits = sum(1 for r in finished if r.get("IY05_Geldi") == 1)

    alerts_fin = [r for r in finished if r.get("Alarm") == 1]
    na_fin = len(alerts_fin)
    ha_hit = sum(1 for r in alerts_fin if r.get("IY05_Geldi") == 1)

    s0_fin = [r for r in finished if _ser_int(r.get("M4_S00")) == 0]
    s1_fin = [r for r in finished if _ser_int(r.get("M4_S00")) == 1]
    s2_fin = [r for r in finished if _ser_int(r.get("M4_S00")) >= 2]
    s0_hit = sum(1 for r in s0_fin if r.get("IY05_Geldi") == 1)
    s1_hit = sum(1 for r in s1_fin if r.get("IY05_Geldi") == 1)
    s2_hit = sum(1 for r in s2_fin if r.get("IY05_Geldi") == 1)

    def _safe_json(obj):
        return (
            json.dumps(obj, ensure_ascii=False)
            .replace("</", "<\\/")
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
        )

    meta = {
        "updated": now_tr.strftime("%d.%m.%Y %H:%M TR"),
        "total": total,
        "finished": n_fin,
        "pending": total - n_fin,
        "hits": hits,
        "miss": n_fin - hits,
        "pct": round(100.0 * hits / n_fin, 1) if n_fin else 0.0,
        "alertFin": na_fin,
        "alertHit": ha_hit,
        "alertPct": round(100.0 * ha_hit / na_fin, 1) if na_fin else 0.0,
        "s0Fin": len(s0_fin), "s0Hit": s0_hit, "s0Pct": round(100.0 * s0_hit / len(s0_fin), 1) if s0_fin else 0.0,
        "s1Fin": len(s1_fin), "s1Hit": s1_hit, "s1Pct": round(100.0 * s1_hit / len(s1_fin), 1) if s1_fin else 0.0,
        "s2Fin": len(s2_fin), "s2Hit": s2_hit, "s2Pct": round(100.0 * s2_hit / len(s2_fin), 1) if s2_fin else 0.0,
        "sourceInfo": source_info,
    }

    ui_rows = [
        {
            "date": r.get("Tarih", ""),
            "time": r.get("Saat", ""),
            "code": str(r.get("Kod", "")),
            "match": r.get("Maç", ""),
            "lig": r.get("Lig", ""),
            "alarm": int(r.get("Alarm") or 0),
            "kMs": r.get("Kapanis_MS", ""),
            "kAu": r.get("Kapanis_AÜ", ""),
            "m2": _fmt_m_cell(r, "M2_n", "M2_Pct", "M2_S00"),
            "m4": _fmt_m_cell(r, "M4_n", "M4_Pct", "M4_S00"),
            "m8": _fmt_m_cell(r, "M8_n", "M8_Pct", "M8_S00"),
            "s2": _ser_int(r.get("M2_S00")),
            "s4": _ser_int(r.get("M4_S00")),
            "s8": _ser_int(r.get("M8_S00")),
            "s15": _ser_int(r.get("M15_S00")),
            "iy": r.get("IY", ""),
            "ms": r.get("MS_Skor", ""),
            "sonuc": r.get("IY05_Sonuc", ""),
            "hit": int(r["IY05_Geldi"]) if r.get("IY05_Geldi") in (0, 1) else -1,
            "src": r.get("Sonuc_Kaynak", ""),
        }
        for r in rows
    ]

    template = """<!doctype html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>İY 0,5 Üst — Sonuç &amp; Başarı Özeti</title>
<style>
:root{--bg:#f4f3ef;--card:#fff;--ink:#1d1d1b;--muted:#66645e;--line:#e2dfd7;--acc:#1f6f5c;--accbg:#e4f2ed;--hit:#15803d;--hitbg:#dcfce7;--miss:#991b1b;--missbg:#fee2e2;--warn:#b45309;--warnbg:#fdf2df}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;font-size:14px;line-height:1.4}
.wrap{max-width:1440px;margin:0 auto;padding:14px}
.hdr{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px;margin-bottom:12px}
.hdr-top{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:8px}
h1{margin:0;font-size:19px}
.back{font-size:12.5px;color:var(--acc);text-decoration:none;font-weight:600;border:1px solid #bddfd3;background:var(--accbg);padding:5px 10px;border-radius:8px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin-top:8px}
.st{background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:8px 10px;font-variant-numeric:tabular-nums}
.st span{display:block;font-size:11px;color:var(--muted)}
.st b{font-size:17px}
.st.hit{background:var(--hitbg);border-color:#86efac;color:var(--hit)}
.st.al{background:var(--warnbg);border-color:#f0c987;color:var(--warn)}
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
tr.hit td{background:var(--hitbg)}
tr.miss td{background:var(--missbg)}
tr.al td:first-child{border-left:4px solid var(--warn)}
.cards{display:none;flex-direction:column;gap:9px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px}
.card.hit{background:var(--hitbg);border-color:#86efac}
.card.miss{background:var(--missbg);border-color:#fca5a5}
.card.al{border-left:4px solid var(--warn)}
.ct{display:flex;justify-content:space-between;gap:8px;font-weight:700;font-size:15px}
.cm{font-size:12px;color:var(--muted);margin:3px 0 7px}
.badge{display:inline-block;font-size:11px;font-weight:700;padding:2px 7px;border-radius:6px;white-space:nowrap}
.b-hit{background:var(--hit);color:#fff}
.b-miss{background:var(--miss);color:#fff}
.b-wait{background:var(--warnbg);color:var(--warn)}
.b-al{background:var(--warn);color:#fff;margin-right:4px}
.ser-hi{display:inline-block;padding:1px 5px;border-radius:5px;background:#fee2e2;color:#991b1b;font-weight:700}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:6px;font-size:12px;font-variant-numeric:tabular-nums}
@media(max-width:959px){.tbl-box{display:none}.cards{display:flex}.wrap{padding:10px}}
</style>
</head>
<body>
<div class="wrap">
  <div class="hdr">
    <div class="hdr-top">
      <h1>📈 İY 0,5 Üst — Sonuç &amp; Başarı Özeti</h1>
      <a class="back" href="./index.html">← Canlı Tarama</a>
    </div>
    <div class="stats" id="stats"></div>
    <div class="note" id="note"></div>
  </div>
  <div class="ctrl">
    <input id="q" type="search" placeholder="Takım, lig, tarih veya kod ara...">
    <div class="chips" id="chips">
      <button class="chip on" data-f="all">Tümü</button>
      <button class="chip" data-f="hit">Üst Gelen</button>
      <button class="chip" data-f="miss">0-0 Biten</button>
      <button class="chip" data-f="alert">Alarm Olan</button>
      <button class="chip" data-f="ser2">±%4 Seri ≥ 2</button>
      <button class="chip" data-f="wait">Bekleyen</button>
    </div>
  </div>
  <div class="tbl-box"><table><thead><tr>
    <th>Tarih</th><th>Saat</th><th>Kod</th><th>Maç</th><th>Kapanış MS</th><th>2,5 A/Ü</th>
    <th title="n | İY 0,5 Üst % | En son aralıksız 0-0 sayısı">±%2 (n|%|S)</th>
    <th title="n | İY 0,5 Üst % | En son aralıksız 0-0 sayısı">±%4 (n|%|S)</th>
    <th title="n | İY 0,5 Üst % | En son aralıksız 0-0 sayısı">±%8 (n|%|S)</th>
    <th>İY</th><th>MS Skor</th><th>İY 0,5</th><th>Kaynak</th>
  </tr></thead><tbody id="tb"></tbody></table></div>
  <div class="cards" id="cards"></div>
</div>
<script>
const M = __META__;
const R = __ROWS__;
let mode = "all";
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
document.getElementById("stats").innerHTML = [
  ["Toplam Kayıt", M.total, ""],
  ["Sonuçlanan", M.finished, ""],
  ["Bekleyen", M.pending, ""],
  ["Üst | 0-0", M.hits + " | " + M.miss, ""],
  ["Genel Başarı", M.hits + "/" + M.finished + " (%" + M.pct + ")", M.hits>0?"hit":""],
  ["Alarm Başarı", M.alertHit + "/" + M.alertFin + " (%" + M.alertPct + ")", M.alertHit>0?"al":""],
].map(x => '<div class="st '+x[2]+'"><span>'+esc(x[0])+'</span><b>'+esc(x[1])+'</b></div>').join("");
const serInfo = "±%4 0-0 Seri (S) — S=0: " + M.s0Hit + "/" + M.s0Fin + " (%" + M.s0Pct + ") · S=1: " + M.s1Hit + "/" + M.s1Fin + " (%" + M.s1Pct + ") · S≥2: " + M.s2Hit + "/" + M.s2Fin + " (%" + M.s2Pct + ")";
document.getElementById("note").textContent = "Son kontrol: " + M.updated + " · " + M.sourceInfo + " · " + serInfo + " · Kapanış oranları maç başlamadan önceki son taramadan kilitlenir.";
function render(){
  const q = document.getElementById("q").value.trim().toLowerCase();
  const data = R.filter(r => {
    if (mode === "hit" && r.hit !== 1) return false;
    if (mode === "miss" && r.hit !== 0) return false;
    if (mode === "alert" && r.alarm !== 1) return false;
    if (mode === "ser2" && r.s4 < 2) return false;
    if (mode === "wait" && r.hit !== -1) return false;
    if (q && (r.match+" "+r.lig+" "+r.code+" "+r.date).toLowerCase().indexOf(q) === -1) return false;
    return true;
  });
  document.getElementById("tb").innerHTML = data.length ? data.map(r => {
    const al = r.alarm ? '<span class="badge b-al">ALARM</span>' : "";
    const cls = (r.hit===1?"hit ":(r.hit===0?"miss ":"")) + (r.alarm?"al":"");
    return '<tr class="'+cls+'">' +
      '<td>'+esc(r.date)+'</td><td>'+esc(r.time)+'</td><td>'+esc(r.code)+'</td>' +
      '<td><b>'+al+esc(r.match)+'</b></td><td>'+esc(r.kMs)+'</td><td>'+esc(r.kAu)+'</td>' +
      '<td>'+fmtM(r.m2,r.s2)+'</td><td>'+fmtM(r.m4,r.s4)+'</td><td>'+fmtM(r.m8,r.s8)+'</td>' +
      '<td>'+esc(r.iy||"–")+'</td><td>'+esc(r.ms||"–")+'</td><td><b>'+esc(r.sonuc||"Bekliyor")+'</b></td>' +
      '<td>'+esc(r.src||"–")+'</td></tr>';
  }).join("") : '<tr><td colspan="13" style="text-align:center;padding:24px;color:#666">Kayıt yok.</td></tr>';
  document.getElementById("cards").innerHTML = data.map(r => {
    const al = r.alarm ? '<span class="badge b-al">ALARM</span>' : "";
    const bd = r.hit===1 ? '<span class="badge b-hit">'+esc(r.sonuc)+'</span>' :
               (r.hit===0 ? '<span class="badge b-miss">'+esc(r.sonuc)+'</span>' : '<span class="badge b-wait">Bekliyor</span>');
    const cls = (r.hit===1?"hit ":(r.hit===0?"miss ":"")) + (r.alarm?"al":"");
    return '<div class="card '+cls+'"><div class="ct"><span>'+al+esc(r.match)+'</span>'+bd+'</div>' +
      '<div class="cm">'+esc(r.date)+' '+esc(r.time)+' · Kod '+esc(r.code)+' · Kapanış: '+esc(r.kMs)+'</div>' +
      '<div class="grid"><div><b>±%2:</b> '+fmtM(r.m2,r.s2)+'</div><div><b>±%4:</b> '+fmtM(r.m4,r.s4)+'</div>' +
      '<div><b>İY/MS:</b> '+esc(r.iy||"–")+' / '+esc(r.ms||"–")+'</div><div><b>Kaynak:</b> '+esc(r.src||"–")+'</div></div></div>';
  }).join("");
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
    return template.replace("__META__", _safe_json(meta)).replace("__ROWS__", _safe_json(ui_rows))


def main():
    now_tr = datetime.now(TR_TZ)
    now_str = now_tr.strftime("%Y-%m-%d %H:%M")

    scan_map = load_json_dict(SCAN_LOG_FILE)
    out_map = load_json_dict(OUT_JSON_FILE)

    for k, rec in scan_map.items():
        prev = out_map.get(k, {})
        merged = {**prev, **rec}
        for keep_k in ("IY", "MS_Skor", "IY05_Sonuc", "IY05_Geldi", "Sonuc_Kaynak", "Sonuc_Saat"):
            if prev.get(keep_k) not in (None, ""):
                merged[keep_k] = prev[keep_k]
        out_map[k] = merged

    cutoff_date = (now_tr.date() - timedelta(days=MAX_LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    pending_dates = sorted({
        str(r.get("Tarih", "")).strip()
        for r in out_map.values()
        if str(r.get("Tarih", "")).strip() >= cutoff_date
        and r.get("IY05_Geldi") not in (0, 1)
    })

    query_dates = set()
    for d_str in pending_dates:
        try:
            dt = datetime.strptime(d_str, "%Y-%m-%d").date()
            query_dates.update({
                d_str,
                (dt + timedelta(days=1)).strftime("%Y-%m-%d"),
                (dt - timedelta(days=1)).strftime("%Y-%m-%d"),
            })
        except ValueError:
            pass
    query_dates = sorted(d for d in query_dates if d <= (now_tr.date() + timedelta(days=1)).strftime("%Y-%m-%d"))

    candidates_by_date = {}
    veri_hits = 0
    for d_str in query_dates:
        found = load_veri_results_for_date(d_str)
        if found:
            candidates_by_date.setdefault(d_str, []).extend(found)
            veri_hits += len(found)

    updated = 0
    for k, rec in out_map.items():
        if rec.get("IY05_Geldi") in (0, 1):
            continue
        if str(rec.get("Tarih", "")).strip() < cutoff_date:
            continue
        match = find_match_result(rec, candidates_by_date)
        if match:
            sonuc, geldi = _calc_iy05(match["iy"], match["ms"])
            if sonuc:
                rec.update({
                    "IY": match["iy"],
                    "MS_Skor": match["ms"],
                    "IY05_Sonuc": sonuc,
                    "IY05_Geldi": geldi,
                    "Sonuc_Kaynak": match["src"],
                    "Sonuc_Saat": now_str,
                })
                updated += 1

    still_pending_dates = set()
    for r in out_map.values():
        d_str = str(r.get("Tarih", "")).strip()
        if d_str >= cutoff_date and r.get("IY05_Geldi") not in (0, 1):
            try:
                dt = datetime.strptime(d_str, "%Y-%m-%d").date()
                still_pending_dates.update({
                    d_str,
                    (dt + timedelta(days=1)).strftime("%Y-%m-%d"),
                    (dt - timedelta(days=1)).strftime("%Y-%m-%d"),
                })
            except ValueError:
                pass

    arsiv_hits = 0
    if USE_ARCHIVE_FALLBACK and still_pending_dates:
        arsiv_by_date = load_archive_results(still_pending_dates)
        arsiv_hits = sum(len(v) for v in arsiv_by_date.values())
        for k, rec in out_map.items():
            if rec.get("IY05_Geldi") in (0, 1):
                continue
            if str(rec.get("Tarih", "")).strip() < cutoff_date:
                continue
            match = find_match_result(rec, arsiv_by_date)
            if match:
                sonuc, geldi = _calc_iy05(match["iy"], match["ms"])
                if sonuc:
                    rec.update({
                        "IY": match["iy"],
                        "MS_Skor": match["ms"],
                        "IY05_Sonuc": sonuc,
                        "IY05_Geldi": geldi,
                        "Sonuc_Kaynak": match["src"],
                        "Sonuc_Saat": now_str,
                    })
                    updated += 1

    rows = sorted(
        out_map.values(),
        key=lambda r: (str(r.get("Tarih", "")), str(r.get("Saat", "")), str(r.get("Maç", ""))),
        reverse=True,
    )
    save_json_atomic(OUT_JSON_FILE, out_map)
    save_csv(OUT_CSV_FILE, rows)

    src_info = f"veri JSON skor: {veri_hits} · arsiv skor: {arsiv_hits} · yeni eşleşen: {updated}"
    html_out = build_results_html(now_tr, rows, src_info)
    parent = os.path.dirname(RESULTS_HTML_FILE)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(RESULTS_HTML_FILE, "w", encoding="utf-8") as f:
        f.write(html_out)

    print(f"✅ İY 0,5 sonuç takip tamam: {len(rows)} kayıt | Yeni eşleşen: {updated} | {src_info}")


if __name__ == "__main__":
    main()
