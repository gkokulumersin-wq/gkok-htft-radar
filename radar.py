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

PI_DIGITS_COUNT = 30000
HISTORY_FILE = "gkok_odds_memory_v5.json"
CSV_LOG_FILE = "gkok_performance_log.csv"
README_FILE = "README.md"

TR_TZ = timezone(timedelta(hours=3))

# GKOK 2H-SURGE + π-ASAL KİLİT v2 EŞİKLERİ (625 Maçlık Backtest ile %100 Eşit)
GOLD_SURGE_MIN      = 1.220
SURGE_CORE_MAX      = 1.350
SURGE_WIDE_MAX      = 1.405
MAX_FAV_ODD         = 4.60
MIN_REV_ODD         = 19.00

SNIPER_MAX_UNDERDOG = 6.80
SNIPER_MIN_REV_ODD  = 24.45
PI_EARLY_LIMIT      = 12000

ESPN_LEAGUES = [
    "eng.1", "eng.2", "eng.3", "eng.4",
    "ita.1", "ita.2", "esp.1", "esp.2",
    "ger.1", "ger.2", "ger.3", "fra.1", "fra.2",
    "ned.1", "ned.2", "bel.1", "sco.1", "sui.1",
    "pol.1", "tur.1", "tur.2", "jpn.1", "usa.1", "nir.1"
]

# ==============================================================================
# 2. MATEMATİK ÇEKİRDEĞİ: π-UZAYI VE ASAL ELEK (1-TABANLI İNDEKS)
# ==============================================================================
def build_pi_and_primes(n_digits: int = 30000):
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
# 4. PERFORMANS KARNESİ HESAPLAYICI (MASA 0A, 0B, 1)
# ==============================================================================
def compute_scorecard(memory: dict):
    stats = {
        "MASA0A_SNIPER_ASAL": {"total": 0, "settled": 0, "won": 0, "pnl": 0.0},
        "MASA0B_WIDE_ASAL":   {"total": 0, "settled": 0, "won": 0, "pnl": 0.0},
        "MASA1_SNIPER":       {"total": 0, "settled": 0, "won": 0, "pnl": 0.0},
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
    m0a = sc["MASA0A_SNIPER_ASAL"]
    m0b = sc["MASA0B_WIDE_ASAL"]
    m1  = sc["MASA1_SNIPER"]

    wr0a = (m0a["won"] / m0a["settled"] * 100) if m0a["settled"] > 0 else 0.0
    wr0b = (m0b["won"] / m0b["settled"] * 100) if m0b["settled"] > 0 else 0.0
    wr1  = (m1["won"]  / m1["settled"]  * 100) if m1["settled"]  > 0 else 0.0

    tot_settled = m0a["settled"] + m0b["settled"] + m1["settled"]
    tot_won = m0a["won"] + m0b["won"] + m1["won"]
    tot_pnl = round(m0a["pnl"] + m0b["pnl"] + m1["pnl"], 2)
    tot_wr = (tot_won / tot_settled * 100) if tot_settled > 0 else 0.0

    return (
        f"\n━━━━━━━━━━━━━━━━━━━━\n"
        f"📊 <b>GÜNCEL PERFORMANS KARNESİ</b>\n"
        f"💎 <b>MASA 0A (Sniper+Asal):</b> <code>{m0a['won']}/{m0a['settled']}</code> (%{wr0a:.1f}) | Net: <b>{m0a['pnl']:+.2f} br</b>\n"
        f"🔑 <b>MASA 0B (Geniş+Asal):</b> <code>{m0b['won']}/{m0b['settled']}</code> (%{wr0b:.1f}) | Net: <b>{m0b['pnl']:+.2f} br</b>\n"
        f"🎯 <b>MASA 1 (Sniper Bileşik):</b> <code>{m1['won']}/{m1['settled']}</code> (%{wr1:.1f}) | Net: <b>{m1['pnl']:+.2f} br</b>\n"
        f"💼 <b>TOPLAM:</b> <code>{tot_won}/{tot_settled}</code> (%{tot_wr:.1f}) | Net: <b>{tot_pnl:+.2f} br</b>"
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

            won = (actual_htft == target_dir)
            used_odd = last_12 if target_dir == "1/2" else last_21
            pnl = round(used_odd - 1.0, 2) if won else -1.00

            rec["settled"] = True
            rec["won"] = won
            rec["actual_htft"] = actual_htft
            rec["score_str"] = f"İY {best_match['ht_score']} | MS {best_match['ft_score']}"
            rec["pnl"] = pnl

            scorecard_footer = format_telegram_scorecard(memory)

            if rec["mesa"] in ("MASA0A_SNIPER_ASAL", "MASA0B_WIDE_ASAL", "MASA1_SNIPER"):
                if won:
                    send_telegram(
                        f"🏆 <b>İSABET! [{rec['grade'].strip()}]</b>\n"
                        f"⚽ <b>{rec['title']}</b>\n"
                        f"📊 Skor: <code>{rec['score_str']}</code> (<b>{actual_htft}</b>)\n"
                        f"💰 Tek Yön Net Kâr: <b>+{pnl:.2f} br</b>"
                        f"{scorecard_footer}"
                    )
                else:
                    send_telegram(
                        f"📉 <b>SONUÇ [{rec['grade'].strip()}]</b>\n"
                        f"⚽ <b>{rec['title']}</b>\n"
                        f"📊 Skor: <code>{rec['score_str']}</code> (Gelen: <b>{actual_htft}</b> | Hedef: <b>{target_dir}</b>)\n"
                        f"💸 Tek Yön Net: <b>{pnl:.2f} br</b>"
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

def build_full_board_text(masa0a, masa0b, masa1, sc, now, active_count) -> str:
    out = []
    out.append("=" * 156)
    out.append(f"🛰️  GKOK 2H-SURGE + π-ASAL v2 (CANLI PANO)  |  {now.strftime('%d.%m.%Y %H:%M:%S')}  |  Aktif İY/MS: {active_count} Maç")
    out.append("=" * 156)

    out.append("\n💎 MASA 0A: HİBRİT SNIPER (Surge <= 1.350 + 🔑 π-ASAL | Backtest: 1/10 — Tek Yön ROI %+148.5)")
    out.append("-" * 156)
    for s in sorted(masa0a, key=lambda x: x["mins_left"] if x["mins_left"] > 0 else 99999):
        out.append(f"{s['title']:<28} | {s['time']:<11} | Surge:{s['surge']:.3f} | {s['grade']:<13} | Yön:{s['direction']:<3} | 1/2:{s['o12']:>5.2f} 2/1:{s['o21']:>5.2f} | k_π:{s['k_pi']:<5} | {s['drift']:<28} | {s['status']}")

    out.append("\n🔑 MASA 0B: HİBRİT GENİŞ EK (1.350 < Surge <= 1.405 + 🔑 π-ASAL | 0A+0B: 2/15 — Asim. ROI %+84.0)")
    out.append("-" * 156)
    for s in sorted(masa0b, key=lambda x: x["mins_left"] if x["mins_left"] > 0 else 99999):
        out.append(f"{s['title']:<28} | {s['time']:<11} | Surge:{s['surge']:.3f} | {s['grade']:<13} | Yön:{s['direction']:<3} | 1/2:{s['o12']:>5.2f} 2/1:{s['o21']:>5.2f} | k_π:{s['k_pi']:<5} | {s['drift']:<28} | {s['status']}")

    out.append("\n🎯 MASA 1: SNIPER BİLEŞİK (1.22-1.35 | <=6.80 | Ters>=24.45 | Backtest: 6/66 — +48.00 br / ROI %+72.7)")
    out.append("-" * 156)
    for s in sorted(masa1, key=lambda x: x["mins_left"] if x["mins_left"] > 0 else 99999):
        out.append(f"{s['title']:<28} | {s['time']:<11} | Surge:{s['surge']:.3f} | {s['grade']:<13} | Yön:{s['direction']:<3} | 1/2:{s['o12']:>5.2f} 2/1:{s['o21']:>5.2f} | k_π:{s['k_pi']:<5} | {s['drift']:<28} | {s['status']}")

    out.append("\n📊 CANLI PERFORMANS KARNESİ (OTOMATİK SKOR & ROI TAKİBİ — Kayıt: gkok_performance_log.csv)")
    out.append("-" * 156)
    for label, key in [
        ("MASA 0A (Sniper+Asal)",  "MASA0A_SNIPER_ASAL"),
        ("MASA 0B (Geniş+Asal)",   "MASA0B_WIDE_ASAL"),
        ("MASA 1  (Sniper Bileş)", "MASA1_SNIPER"),
    ]:
        st = sc[key]
        wr = (st["won"] / st["settled"] * 100) if st["settled"] > 0 else 0.0
        roi = (st["pnl"] / st["settled"] * 100) if st["settled"] > 0 else 0.0
        out.append(f"   {label:<24} | Kayıtlı: {st['total']:<3} | Biten: {st['settled']:<3} | İsabet: {st['won']:<3} | Başarı: %{wr:>5.1f} | Net Kâr: {st['pnl']:>+7.2f} br | ROI: %{roi:>+6.1f}")
    out.append("=" * 156)
    return "\n".join(out)

def save_all_outputs(mem: dict, board_text: str):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(mem, f, ensure_ascii=False, indent=2)

    headers = ["Tarih", "Masa", "Derece", "Mac", "Yon", "Surge", "Acilis_1_2", "Son_1_2",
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
                r.get("surge", ""),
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

    md_content = (
        "# 🛰️ GKOK HT/FT Otonom Radar Panosu (2H-Surge + π-Asal v2)\n\n"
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

def _format_tg_section(title: str, items: list) -> list:
    lines = [f"\n{title}"]
    if not items:
        lines.append("• <i>Aktif aday yok</i>")
    else:
        for s in sorted(items, key=lambda x: x["mins_left"] if x["mins_left"] > 0 else 99999):
            st_icon = "✅" if "AKTİF" in s["status"] else "⚠️PAS"
            drift_note = "" if "SABİT" in s["drift"] else f" [{s['drift'].replace('📊 ', '')}]"
            lines.append(
                f"• <b>{s['title']}</b> | <code>{s['time']}</code> | Surge:<code>{s['surge']:.3f}</code>\n"
                f"   Yön: <b>{s['direction']}</b> | 1/2:<code>{s['o12']:.2f}</code> 2/1:<code>{s['o21']:.2f}</code> | k_π:<code>{s['k_pi']}</code> {st_icon}{drift_note}"
            )
    return lines

def build_telegram_digest(masa0a: list, masa0b: list, masa1: list, now: datetime) -> str:
    lines = [f"🛰️ <b>GKOK 2H-SURGE + π-ASAL v2</b> (<code>{now.strftime('%d.%m %H:%M')}</code>)"]
    lines.extend(_format_tg_section("💎 <b>MASA 0A: HİBRİT SNIPER (1/10 — %+148.5)</b>", masa0a))
    lines.extend(_format_tg_section("🔑 <b>MASA 0B: HİBRİT GENİŞ EK (2/15 — %+84.0)</b>", masa0b))
    lines.extend(_format_tg_section("🎯 <b>MASA 1: SNIPER BİLEŞİK (6/66 — +48.00 br)</b>", masa1))
    return "\n".join(lines)

# ==============================================================================
# 7. TEK GEÇİŞLİ SINIFLANDIRMA VE ÇALIŞMA MOTORU
# ==============================================================================
def classify_signal(odd_11, odd_x1, odd_x2, odd_22, odd_12, odd_21, k_pi, is_prime_k):
    r_home = odd_x1 / odd_11
    r_away = odd_x2 / odd_22
    min_surge = min(r_home, r_away)

    if min(odd_11, odd_22) > MAX_FAV_ODD or min(odd_12, odd_21) < MIN_REV_ODD:
        return None, None, None, min_surge

    if min_surge > SURGE_WIDE_MAX:
        return None, None, None, min_surge

    direction = "1/2" if odd_12 <= odd_21 else "2/1"
    is_core = (min_surge <= SURGE_CORE_MAX)
    is_gold = (GOLD_SURGE_MIN <= min_surge <= SURGE_CORE_MAX)
    is_sniper = is_gold and (max(odd_11, odd_22) <= SNIPER_MAX_UNDERDOG) and (min(odd_12, odd_21) >= SNIPER_MIN_REV_ODD)

    if is_prime_k:
        early_tag = "★ ERKEN" if k_pi <= PI_EARLY_LIMIT else "ASAL"
        if is_core:
            return "MASA0A_SNIPER_ASAL", f"0A ({early_tag})", direction, min_surge
        else:
            return "MASA0B_WIDE_ASAL", f"0B ({early_tag})", direction, min_surge

    if is_sniper:
        return "MASA1_SNIPER", "M1 (SNIPER)", direction, min_surge

    return None, None, None, min_surge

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

    masa0a, masa0b, masa1 = [], [], []
    active_count = 0
    should_send_digest = is_brand_new

    for m in matches:
        if m["kickoff"] and m["kickoff"] <= now:
            continue
        active_count += 1

        odds = m["odds"]
        odd_11, odd_12, odd_x1, odd_x2, odd_21, odd_22 = odds[0], odds[2], odds[3], odds[5], odds[6], odds[8]

        sig4 = f"{int(round(odd_12))%100:02d}{int(round(odd_21))%100:02d}"
        idx = pi_str.find(sig4)
        k_pi = (idx + 1) if idx != -1 else -1  # Backtest ile %100 aynı (1-tabanlı)
        is_prime_k = bool(prime_sieve[k_pi]) if 0 < k_pi < len(prime_sieve) else False

        mesa, grade, direction, min_surge = classify_signal(
            odd_11, odd_x1, odd_x2, odd_22, odd_12, odd_21, k_pi, is_prime_k
        )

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
                "surge": round(min_surge, 4),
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
            rec["surge"] = round(min_surge, 4)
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
                "surge": min_surge,
                "grade": rec["grade"],
                "direction": rec["direction"],
                "o12": odd_12,
                "o21": odd_21,
                "k_pi": k_pi,
                "drift": drift_tag,
                "status": status_tag
            }

            if rec["mesa"] == "MASA0A_SNIPER_ASAL":
                masa0a.append(item)
            elif rec["mesa"] == "MASA0B_WIDE_ASAL":
                masa0b.append(item)
            elif rec["mesa"] == "MASA1_SNIPER":
                masa1.append(item)

            if rec["mesa"] in ("MASA0A_SNIPER_ASAL", "MASA0B_WIDE_ASAL", "MASA1_SNIPER"):
                if not rec.get("notified") and is_valid:
                    memory[mid]["notified"] = True
                    should_send_digest = True
                if 0 < mins_left <= 45 and not rec.get("closing_notified"):
                    memory[mid]["closing_notified"] = True
                    should_send_digest = True
                if not is_valid and not rec.get("pas_notified"):
                    memory[mid]["pas_notified"] = True
                    should_send_digest = True

    if should_send_digest and (masa0a or masa0b or masa1):
        send_telegram(build_telegram_digest(masa0a, masa0b, masa1, now))

    sc = compute_scorecard(memory)
    board_text = build_full_board_text(masa0a, masa0b, masa1, sc, now, active_count)
    print(board_text)
    save_all_outputs(memory, board_text)

if __name__ == "__main__":
    run_once()
