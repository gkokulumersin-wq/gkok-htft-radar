import sys
sys.set_int_max_str_digits(0)

import os
import csv
import json
import time
import difflib
import requests
import numpy as np
from datetime import datetime, timezone, timedelta

# ==============================================================================
# 1. TELEGRAM & ORTAM DEĞİŞKENLERİ (GITHUB SECRETS)
# ==============================================================================
TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHATS_RAW = os.environ.get("TELEGRAM_CHATS", "").strip()
HEDEFLER = [c.strip() for c in CHATS_RAW.split(",") if c.strip()]
TELEGRAM_ACTIVE = bool(TOKEN and HEDEFLER)

PI_DIGITS_COUNT = 50000
HISTORY_FILE = "gkok_odds_memory_v5.json"
CSV_LOG_FILE = "gkok_performance_log.csv"
README_FILE = "README.md"

TR_TZ = timezone(timedelta(hours=3))

PROVEN_PI_PRIMES = {5209, 14033, 7523}
PROVEN_ASYM_A = {5307}
PROVEN_ASYM_BPLUS = {2369}

ESPN_LEAGUES = [
    "eng.1", "eng.2", "eng.3", "eng.4",
    "ita.1", "ita.2", "esp.1", "esp.2",
    "ger.1", "ger.2", "ger.3", "fra.1", "fra.2",
    "ned.1", "ned.2", "bel.1", "sco.1", "sui.1",
    "pol.1", "tur.1", "tur.2", "jpn.1", "usa.1", "nir.1"
]

# ==============================================================================
# 2. MATEMATİK ÇEKİRDEĞİ: π-UZAYI VE ASAL ELEK
# ==============================================================================
def build_pi_and_primes(n_digits: int = 50000):
    scale = 10 ** (n_digits + 20)
    def arccot(x: int) -> int:
        x2 = x * x
        total = scale // x
        term = total
        k = 1
        while term > 0:
            term //= x2
            d = 2 * k + 1
            total += (-term // d) if (k & 1) else (term // d)
            k += 1
        return total
    pi_int = 4 * (12 * arccot(18) + 8 * arccot(57) - 5 * arccot(239))
    pi_str = str(pi_int)[1 : n_digits + 1]

    sieve = np.ones(n_digits + 1, dtype=bool)
    sieve[:2] = False
    for i in range(2, int(n_digits ** 0.5) + 1):
        if sieve[i]:
            sieve[i * i :: i] = False
    return pi_str, sieve

# ==============================================================================
# 3. NESİNE CANLI BÜLTEN ÇEKİCİ
# ==============================================================================
def fetch_nesine_htft_bulletin():
    url = "https://cdnbulten.nesine.com/api/bulten/getprebultenfull"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.nesine.com/iddaa/futbol"
    }
    try:
        resp = requests.get(url, headers=headers, timeout=20)
        if resp.status_code != 200:
            return None
        raw_data = resp.json()
    except Exception as e:
        print(f"Nesine baglanti hatasi: {e}")
        return None

    events = raw_data.get("sg", {}).get("EA", [])
    parsed_matches = []

    for ev in events:
        if ev.get("TYPE") != 1:
            continue
        home = str(ev.get("HN", "")).strip()
        away = str(ev.get("AN", "")).strip()
        if not home or not away:
            continue

        esd = ev.get("ESD", 0)
        kickoff_dt = datetime.fromtimestamp(esd / 1000.0, tz=TR_TZ) if esd > 0 else None

        htft_odds = None
        for m in ev.get("MA", []):
            if m.get("MTID") == 5 or (m.get("MST") == 90 and len(m.get("OCA", [])) == 9):
                outcomes = sorted(m.get("OCA", []), key=lambda x: x.get("N", 0))
                if len(outcomes) == 9:
                    vals = [float(oc.get("O", 0)) for oc in outcomes]
                    if all(v > 1.0 for v in vals):
                        htft_odds = vals
                        break

        if htft_odds:
            parsed_matches.append({
                "id": str(ev.get("C", "")),
                "home": home,
                "away": away,
                "title": f"{home} - {away}",
                "kickoff": kickoff_dt,
                "odds": htft_odds
            })

    return parsed_matches

# ==============================================================================
# 4. PERFORMANS KARNESİ HESAPLAYICI
# ==============================================================================
def compute_scorecard(memory: dict):
    stats = {
        "MASA1_PI": {"total": 0, "settled": 0, "won": 0, "pnl": 0.0},
        "MASA2_CORE": {"total": 0, "settled": 0, "won": 0, "pnl": 0.0},
        "MASA3_POOL": {"total": 0, "settled": 0, "won": 0, "pnl": 0.0},
    }
    for r in memory.values():
        m_key = r.get("mesa")
        if m_key not in stats:
            continue
        stats[m_key]["total"] += 1
        if r.get("settled"):
            stats[m_key]["settled"] += 1
            if r.get("won"):
                stats[m_key]["won"] += 1
            stats[m_key]["pnl"] = round(stats[m_key]["pnl"] + float(r.get("pnl", 0.0)), 2)
    return stats

def format_telegram_scorecard(memory: dict) -> str:
    sc = compute_scorecard(memory)
    m1 = sc["MASA1_PI"]
    m2 = sc["MASA2_CORE"]

    wr1 = (m1["won"] / m1["settled"] * 100) if m1["settled"] > 0 else 0.0
    wr2 = (m2["won"] / m2["settled"] * 100) if m2["settled"] > 0 else 0.0

    tot_settled = m1["settled"] + m2["settled"]
    tot_won = m1["won"] + m2["won"]
    tot_pnl = round(m1["pnl"] + m2["pnl"], 2)
    tot_wr = (tot_won / tot_settled * 100) if tot_settled > 0 else 0.0

    return (
        f"\n━━━━━━━━━━━━━━━━━━━━\n"
        f"📊 <b>GÜNCEL PERFORMANS KARNESİ</b>\n"
        f"🔑 <b>MASA 1 (A+):</b> <code>{m1['won']}/{m1['settled']}</code> (%{wr1:.1f}) | Net: <b>{m1['pnl']:+.2f} br</b>\n"
        f"⚡ <b>MASA 2 (A/B+):</b> <code>{m2['won']}/{m2['settled']}</code> (%{wr2:.1f}) | Net: <b>{m2['pnl']:+.2f} br</b>\n"
        f"💼 <b>TOPLAM ÇEKİRDEK:</b> <code>{tot_won}/{tot_settled}</code> (%{tot_wr:.1f}) | Net: <b>{tot_pnl:+.2f} br</b>"
    )

# ==============================================================================
# 5. OTOMATİK İY/MS SONUÇ ÇÖZÜMLEYİCİ (ESPN MULTI-LEAGUE)
# ==============================================================================
def normalize_name(name: str) -> str:
    rep = {"fc": "", "cf": "", "sc": "", "ac": "", "us": "", "as": "", "utd": "united",
           "man.": "manchester", "f.": "fortuna", "w.": "wehen", "a.": "ankara"}
    s = name.lower().replace("-", " ").replace(".", " ")
    tokens = [rep.get(t, t) for t in s.split()]
    return " ".join(t for t in tokens if t).strip()

def fetch_finished_htft_results(dates_str: str):
    finished = []
    for lg in ESPN_LEAGUES:
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{lg}/scoreboard?dates={dates_str}"
        try:
            r = requests.get(url, timeout=8)
            if r.status_code != 200:
                continue
            for ev in r.json().get("events", []):
                state = ev.get("status", {}).get("type", {}).get("state", "")
                if state != "post":
                    continue
                comp = ev["competitions"][0]
                comps = comp.get("competitors", [])
                if len(comps) < 2:
                    continue

                home_c = next((c for c in comps if c.get("homeAway") == "home"), comps[0])
                away_c = next((c for c in comps if c.get("homeAway") == "away"), comps[1])

                ft_h = int(float(home_c.get("score", 0)))
                ft_a = int(float(away_c.get("score", 0)))

                ls_h = home_c.get("linescores", [])
                ls_a = away_c.get("linescores", [])
                if not ls_h or not ls_a:
                    continue

                ht_h = int(float(ls_h[0].get("value", 0)))
                ht_a = int(float(ls_a[0].get("value", 0)))

                ht_res = "1" if ht_h > ht_a else ("2" if ht_a > ht_h else "X")
                ft_res = "1" if ft_h > ft_a else ("2" if ft_a > ft_h else "X")

                finished.append({
                    "home": normalize_name(home_c["team"]["displayName"]),
                    "away": normalize_name(away_c["team"]["displayName"]),
                    "ht_score": f"{ht_h}-{ht_a}",
                    "ft_score": f"{ft_h}-{ft_a}",
                    "htft": f"{ht_res}/{ft_res}"
                })
        except Exception:
            continue
    return finished

def settle_pending_matches(memory: dict, now: datetime):
    pending_dates = set()
    has_pending = False

    for mid, rec in memory.items():
        if rec.get("settled"):
            continue
        ko_ts = rec.get("kickoff_ts", 0)
        if ko_ts > 0 and (now.timestamp() - ko_ts) >= 115 * 60:
            has_pending = True
            ko_dt = datetime.fromtimestamp(ko_ts, tz=TR_TZ)
            pending_dates.add(ko_dt.strftime("%Y%m%d"))
            pending_dates.add((ko_dt - timedelta(days=1)).strftime("%Y%m%d"))

    if not has_pending:
        return

    all_finished = []
    for d_str in pending_dates:
        all_finished.extend(fetch_finished_htft_results(d_str))

    if not all_finished:
        return

    for mid, rec in memory.items():
        if rec.get("settled"):
            continue
        ko_ts = rec.get("kickoff_ts", 0)
        if ko_ts <= 0 or (now.timestamp() - ko_ts) < 115 * 60:
            continue

        h_norm = normalize_name(rec.get("home", rec["title"].split(" - ")[0]))
        a_norm = normalize_name(rec.get("away", rec["title"].split(" - ")[-1]))

        best_match = None
        best_score = 0.0
        for fin in all_finished:
            s_h = difflib.SequenceMatcher(None, h_norm, fin["home"]).ratio()
            s_a = difflib.SequenceMatcher(None, a_norm, fin["away"]).ratio()
            avg_s = (s_h + s_a) / 2.0
            if avg_s > best_score and s_h >= 0.55 and s_a >= 0.55:
                best_score = avg_s
                best_match = fin

        if best_match and best_score >= 0.65:
            actual_htft = best_match["htft"]
            target_dir = rec["direction"]
            last_12 = rec.get("last_12", rec["init_12"])
            last_21 = rec.get("last_21", rec["init_21"])

            if target_dir == "1/2 & 2/1":
                if actual_htft == "1/2":
                    won = True
                    pnl = round((last_12 * 0.5) - 1.0, 2)
                elif actual_htft == "2/1":
                    won = True
                    pnl = round((last_21 * 0.5) - 1.0, 2)
                else:
                    won = False
                    pnl = -1.00
            else:
                won = (actual_htft == target_dir)
                used_odd = last_12 if target_dir == "1/2" else last_21
                pnl = round(used_odd - 1.0, 2) if won else -1.00

            rec["settled"] = True
            rec["won"] = won
            rec["actual_htft"] = actual_htft
            rec["score_str"] = f"İY {best_match['ht_score']} | MS {best_match['ft_score']}"
            rec["pnl"] = pnl

            scorecard_footer = format_telegram_scorecard(memory)

            if rec["mesa"] in ("MASA1_PI", "MASA2_CORE"):
                if won:
                    send_telegram(
                        f"🏆 <b>İSABET! [{rec['grade'].strip()}]</b>\n"
                        f"⚽ <b>{rec['title']}</b>\n"
                        f"📊 Skor: <code>{rec['score_str']}</code> (<b>{actual_htft}</b>)\n"
                        f"💰 Maç Net Kâr: <b>+{pnl:.2f} br</b>"
                        f"{scorecard_footer}"
                    )
                else:
                    send_telegram(
                        f"📉 <b>SONUÇ [{rec['grade'].strip()}]</b>\n"
                        f"⚽ <b>{rec['title']}</b>\n"
                        f"📊 Skor: <code>{rec['score_str']}</code> (Gelen: <b>{actual_htft}</b> | Hedef: <b>{target_dir}</b>)\n"
                        f"💸 Maç Net: <b>{pnl:.2f} br</b>"
                        f"{scorecard_footer}"
                    )

# ==============================================================================
# 6. KALICI HAFIZA, CSV EXPORT & TAM TABLO PANO OLUŞTURUCU
# ==============================================================================
def load_memory():
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}

def build_full_board_text(masa1_pi, masa2_core, masa3_pool, sc, now, active_count) -> str:
    out = []
    out.append("=" * 144)
    out.append(f"🛰️  GKOK OTONOM İDDAA HT/FT RADARI (CANLI PANO)  |  {now.strftime('%d.%m.%Y %H:%M:%S')}  |  Aktif İY/MS: {active_count} Maç")
    out.append("=" * 144)

    out.append("\n🔑 MASADA 1: π-ASAL KİLİT (A+ ÖNCELİK — ANA YÖN: 1/2)")
    out.append("-" * 144)
    for s in sorted(masa1_pi, key=lambda x: x["mins_left"] if x["mins_left"] > 0 else 99999):
        out.append(f"{s['title']:<28} | {s['time']:<11} | {s['grade']:<13} | Yön:{s['direction']:<9} | 1/2:{s['o12']:>5.2f} 2/1:{s['o21']:>5.2f} | k_π:{s['k_pi']:<5} | {s['drift']:<32} | {s['status']}")

    out.append("\n⚡ MASADA 2: ASİMETRİK TAVAN ÇEKİRDEĞİ (A & B+ ÖNCELİK — ANA YÖN: 2/1)")
    out.append("-" * 144)
    for s in sorted(masa2_core, key=lambda x: x["mins_left"] if x["mins_left"] > 0 else 99999):
        out.append(f"{s['title']:<28} | {s['time']:<11} | {s['grade']:<13} | Yön:{s['direction']:<9} | 1/2:{s['o12']:>5.2f} 2/1:{s['o21']:>5.2f} | k_π:{s['k_pi']:<5} | {s['drift']:<32} | {s['status']}")

    out.append("\n📋 MASADA 3: İKİNCİL HAVUZ (B ÖNCELİK — ANA YÖN: 2/1)")
    out.append("-" * 144)
    for s in sorted(masa3_pool, key=lambda x: x["mins_left"] if x["mins_left"] > 0 else 99999):
        out.append(f"{s['title']:<28} | {s['time']:<11} | {s['grade']:<13} | Yön:{s['direction']:<9} | 1/2:{s['o12']:>5.2f} 2/1:{s['o21']:>5.2f} | k_π:{s['k_pi']:<5} | {s['drift']:<32} | {s['status']}")

    out.append("\n📊 CANLI PERFORMANS KARNESİ (OTOMATİK SKOR & ROI TAKİBİ — Kayıt: gkok_performance_log.csv)")
    out.append("-" * 144)
    for label, key in [("MASADA 1 (A+ π-Asal)", "MASA1_PI"), ("MASADA 2 (A/B+ Tavan)", "MASA2_CORE"), ("MASADA 3 (B Havuz)", "MASA3_POOL")]:
        st = sc[key]
        wr = (st["won"] / st["settled"] * 100) if st["settled"] > 0 else 0.0
        roi = (st["pnl"] / st["settled"] * 100) if st["settled"] > 0 else 0.0
        out.append(f"   {label:<24} | Kayıtlı: {st['total']:<3} | Biten: {st['settled']:<3} | İsabet: {st['won']:<3} | Başarı: %{wr:>5.1f} | Net Kâr: {st['pnl']:>+7.2f} br | ROI: %{roi:>+6.1f}")
    out.append("=" * 144)
    return "\n".join(out)

def save_all_outputs(mem: dict, board_text: str):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(mem, f, ensure_ascii=False, indent=2)

    headers = ["Tarih", "Masa", "Derece", "Mac", "Yon", "Acilis_1_2", "Son_1_2",
               "Acilis_2_1", "Son_2_1", "k_pi", "Durum", "Gerceklesen_IYMS", "Skor", "Net_Kar_Br"]
    with open(CSV_LOG_FILE, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(headers)
        for mid, r in mem.items():
            durum = "KAZANDI" if r.get("won") else ("KAYBETTI" if r.get("settled") else "BEKLIYOR")
            writer.writerow([
                r.get("kickoff_str", r.get("first_seen", "")),
                r.get("mesa", ""),
                r.get("grade", "").strip(),
                r.get("title", ""),
                r.get("direction", ""),
                r.get("init_12", ""),
                r.get("last_12", r.get("init_12", "")),
                r.get("init_21", ""),
                r.get("last_21", r.get("init_21", "")),
                r.get("k_pi", ""),
                durum,
                r.get("actual_htft", "-"),
                r.get("score_str", "-"),
                r.get("pnl", 0.0)
            ])

    # GitHub Repo Ana Sayfası Canlı Panosu (README.md)
    md_content = (
        "# 🛰️ GKOK HT/FT Otonom Radar Panosu\n\n"
        "Aşağıdaki tablo her taramada otomatik güncellenir. Anlık yenilemek için **Actions → GKOK HT/FT Autonomous Radar → Run workflow** butonunu kullanabilirsiniz.\n\n"
        "```text\n"
        f"{board_text}\n"
        "```\n"
    )
    with open(README_FILE, "w", encoding="utf-8") as f:
        f.write(md_content)

def send_telegram(msg: str):
    if not TELEGRAM_ACTIVE:
        return
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    for chat_id in HEDEFLER:
        try:
            r = requests.post(
                url,
                json={"chat_id": chat_id, "text": msg, "parse_mode": "HTML"},
                timeout=12
            )
            if r.status_code != 200:
                print(f"Telegram Hata ({chat_id}): {r.status_code} -> {r.text}")
            time.sleep(0.15)
        except Exception as e:
            print(f"Telegram Baglanti Hatasi ({chat_id}): {e}")

def build_telegram_digest(masa1_list: list, masa2_list: list, now: datetime) -> str:
    lines = [f"🛰️ <b>GKOK HT/FT RADAR ÖZETİ</b> (<code>{now.strftime('%d.%m %H:%M')}</code>)"]

    lines.append("\n🔑 <b>MASADA 1: π-ASAL KİLİT (A+ | Yön: 1/2)</b>")
    if not masa1_list:
        lines.append("• <i>Aktif aday yok</i>")
    else:
        for s in sorted(masa1_list, key=lambda x: x["mins_left"] if x["mins_left"] > 0 else 99999):
            g_short = "ÇEKİRDEK" if "ÇEKİRDEK" in s["grade"] else "ASAL"
            st_icon = "✅" if "AKTİF" in s["status"] else "⚠️PAS"
            drift_note = "" if "SABİT" in s["drift"] else f" [{s['drift'].replace('📊 ', '')}]"
            lines.append(
                f"• <b>{s['title']}</b> | <code>{s['time']}</code> | {g_short}\n"
                f"   Yön: <b>{s['direction']}</b> | 1/2:<code>{s['o12']:.2f}</code> 2/1:<code>{s['o21']:.2f}</code> | k_π:<code>{s['k_pi']}</code> {st_icon}{drift_note}"
            )

    lines.append("\n⚡ <b>MASADA 2: ASİMETRİK TAVAN (A/B+ | Yön: 2/1)</b>")
    if not masa2_list:
        lines.append("• <i>Aktif aday yok</i>")
    else:
        for s in sorted(masa2_list, key=lambda x: x["mins_left"] if x["mins_left"] > 0 else 99999):
            g_short = s["grade"].split()[0]
            st_icon = "✅" if "AKTİF" in s["status"] else "⚠️PAS"
            drift_note = "" if "SABİT" in s["drift"] else f" [{s['drift'].replace('📊 ', '')}]"
            lines.append(
                f"• <b>{s['title']}</b> | <code>{s['time']}</code> | <b>{g_short}</b>\n"
                f"   Yön: <b>{s['direction']}</b> | 1/2:<code>{s['o12']:.2f}</code> 2/1:<code>{s['o21']:.2f}</code> | k_π:<code>{s['k_pi']}</code> {st_icon}{drift_note}"
            )

    return "\n".join(lines)

# ==============================================================================
# 7. TEK GEÇİŞLİ ÇALIŞMA MOTORU
# ==============================================================================
def classify_signal(odd_11, odd_22, odd_12, odd_21, k_pi, is_prime_k):
    cond_pi = (min(odd_11, odd_22) >= 2.00) and (21.0 <= odd_12 <= 30.5) and (21.0 <= odd_21 <= 34.5) and is_prime_k
    cond_asym = (min(odd_11, odd_22) >= 1.95) and (odd_12 >= 34.0) and (18.3 <= odd_21 <= 21.9)

    if cond_pi:
        direction = "1/2 & 2/1" if k_pi == 14033 else "1/2"
        grade = "A+ (ÇEKİRDEK)" if k_pi in PROVEN_PI_PRIMES else "A+ (ASAL)"
        return "MASA1_PI", grade, direction

    if cond_asym:
        if k_pi in PROVEN_ASYM_A:
            return "MASA2_CORE", "A  (ÇEKİRDEK)", "2/1"
        elif k_pi in PROVEN_ASYM_BPLUS:
            return "MASA2_CORE", "B+ (ÇEKİRDEK)", "2/1"
        else:
            return "MASA3_POOL", "B  (HAVUZ)", "2/1"

    return None, None, None

def run_once():
    now = datetime.now(TR_TZ)
    pi_str, prime_sieve = build_pi_and_primes(PI_DIGITS_COUNT)
    memory = load_memory()
    is_brand_new = (len(memory) == 0)

    settle_pending_matches(memory, now)

    matches = fetch_nesine_htft_bulletin()
    if matches is None:
        print("Nesine bulteni alinamadi, mevcut hafiza korundu.")
        return

    masa1_pi, masa2_core, masa3_pool = [], [], []
    active_count = 0
    should_send_digest = is_brand_new

    for m in matches:
        if m["kickoff"] and m["kickoff"] <= now:
            continue
        active_count += 1

        odds = m["odds"]
        odd_11, odd_12, odd_21, odd_22 = odds[0], odds[2], odds[6], odds[8]

        sig4 = f"{int(round(odd_12))%100:02d}{int(round(odd_21))%100:02d}"
        k_pi = pi_str.find(sig4)
        is_prime_k = bool(prime_sieve[k_pi]) if 0 < k_pi < len(prime_sieve) else False

        mesa, grade, direction = classify_signal(odd_11, odd_22, odd_12, odd_21, k_pi, is_prime_k)

        mid = m["id"] or m["title"]
        time_str = m["kickoff"].strftime("%d.%m %H:%M") if m["kickoff"] else "Belirsiz"
        ko_ts = m["kickoff"].timestamp() if m["kickoff"] else 0

        if mesa and mid not in memory:
            memory[mid] = {
                "title": m["title"],
                "home": m["home"],
                "away": m["away"],
                "mesa": mesa,
                "grade": grade,
                "direction": direction,
                "first_seen": now.strftime("%d.%m %H:%M"),
                "kickoff_str": time_str,
                "kickoff_ts": ko_ts,
                "init_12": odd_12,
                "init_21": odd_21,
                "last_12": odd_12,
                "last_21": odd_21,
                "k_pi": k_pi,
                "notified": False,
                "closing_notified": False,
                "pas_notified": False,
                "settled": False
            }

        if mid in memory and not memory[mid].get("settled"):
            rec = memory[mid]
            rec["last_12"] = odd_12
            rec["last_21"] = odd_21
            if ko_ts > 0:
                rec["kickoff_ts"] = ko_ts
                rec["kickoff_str"] = time_str

            mins_left = int((m["kickoff"] - now).total_seconds() // 60) if m["kickoff"] else -1
            window_tag = f"⏰ {mins_left} dk!" if 0 < mins_left <= 45 else time_str

            d12 = odd_12 - rec["init_12"]
            d21 = odd_21 - rec["init_21"]
            drift_tag = "🔒 SABİT" if (abs(d12) < 0.05 and abs(d21) < 0.05) else f"📊 1/2:{rec['init_12']}->{odd_12} | 2/1:{rec['init_21']}->{odd_21}"

            is_valid = mesa is not None
            status_tag = "✅ AKTİF" if is_valid else "⚠️ İMZA BOZULDU (PAS)"

            item = {
                "title": m["title"],
                "time": window_tag,
                "mins_left": mins_left,
                "grade": rec["grade"],
                "direction": rec["direction"],
                "o12": odd_12,
                "o21": odd_21,
                "k_pi": k_pi,
                "drift": drift_tag,
                "status": status_tag
            }

            if rec["mesa"] == "MASA1_PI":
                masa1_pi.append(item)
            elif rec["mesa"] == "MASA2_CORE":
                masa2_core.append(item)
            else:
                masa3_pool.append(item)

            if rec["mesa"] in ("MASA1_PI", "MASA2_CORE"):
                if not rec.get("notified") and is_valid:
                    memory[mid]["notified"] = True
                    should_send_digest = True
                if 0 < mins_left <= 45 and not rec.get("closing_notified"):
                    memory[mid]["closing_notified"] = True
                    should_send_digest = True
                if not is_valid and not rec.get("pas_notified"):
                    memory[mid]["pas_notified"] = True
                    should_send_digest = True

    if should_send_digest and (masa1_pi or masa2_core):
        send_telegram(build_telegram_digest(masa1_pi, masa2_core, now))

    sc = compute_scorecard(memory)
    board_text = build_full_board_text(masa1_pi, masa2_core, masa3_pool, sc, now, active_count)
    print(board_text)
    save_all_outputs(memory, board_text)

if __name__ == "__main__":
    run_once()
