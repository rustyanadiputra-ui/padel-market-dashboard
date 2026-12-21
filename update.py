#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Update data dashboard padel gabungan (AYO + Courtside) — Jakarta, Tangsel, Bandung.
Murni Python standar (0 pip, 0 token AI). Jalan di GitHub Actions tiap pagi.

Alur:
  1. Scrape AYO (488 venue) + Courtside (venue Jakarta/Tangsel/Bandung) hari ini.
  2. Gabung jadi satu daftar venue, tandai sumber (ayo / courtside / dua-duanya), dedup.
  3. Hitung okupansi & harga per venue/wilayah/sumber, ranking, kurva jam, posisi GOAT.
  4. Simpan histori harian (data/history.json) -> tren 7 hari & "perubahan terbaru".
  5. Pengaman per sumber: kalau satu sumber gagal, data lama sumber itu dipakai lagi.
  6. Tanam data ke index.html (baris `const D=...`) + stempel waktu WIB.

Pakai:  python update.py            -> hari ini
        python update.py 2026-12-21 -> tanggal tertentu
"""
import concurrent.futures as cf
import datetime
import json
import pathlib
import re
import sys
import time
import urllib.request

BASE = pathlib.Path(__file__).resolve().parent
DATA = BASE / "data"
DATA.mkdir(exist_ok=True)

WORKERS = 6
THROTTLE = 0.12
WIB = datetime.timezone(datetime.timedelta(hours=7))
HARI_ID = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")
H_AYO = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json",
         "User-Agent": UA, "Referer": "https://ayo.co.id/venues"}
H_CS = {"Accept": "application/json", "User-Agent": UA}

# GOAT (hanya ada di AYO)
GOAT_AYO = {859: "Goat Padel Court", 3255: "GOAT Arena Cibis", 2513: "Goat Arena Bandung"}

# ---------- util ----------

def getj(url, headers, timeout=30):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))

def clean(s, n=80):
    s = re.sub(r"[\x00-\x1f]", " ", (s or "").strip())
    return s[:n]

def bucket(region):
    r = (region or "").lower()
    if "bandung" in r or "cimahi" in r:
        return "Bandung"
    if "tangsel" in r or "tangerang" in r:
        return "Tangsel"
    if "jakarta" in r:
        return "Jakarta"
    return ""

STOP = {"padel", "arena", "court", "courts", "sport", "sports", "club", "the", "by",
        "and", "dan", "lapangan", "id", "indonesia", "center", "centre", "gor", "co",
        "pickleball", "tennis", "house", "hall", "garden", "racquet", "raquette"}

def norm(s):
    s = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())
    return [t for t in s.split() if t and t not in STOP]

def avg_k(vals):
    return round(sum(vals) / len(vals) / 1000) if vals else 0

def byhour(slots, hrfn, bookedfn):
    """{jam: [total_slot, terisi]} untuk jam 6..23."""
    d = {}
    for s in slots:
        try:
            h = hrfn(s)
        except Exception:
            continue
        if h < 6 or h > 23:
            continue
        e = d.setdefault(h, [0, 0]); e[0] += 1
        if bookedfn(s):
            e[1] += 1
    return d

# ---------- AYO ----------

def ayo_one(vid, date):
    for k in range(3):
        try:
            time.sleep(THROTTLE)
            j = getj(f"https://ayo.co.id/venues-ajax/op-times-and-fields?venue_id={vid}&date={date}", H_AYO, timeout=12)
            F = [f for f in (j.get("fields") or []) if f.get("sport_id") == 12]
            S = [s for f in F for s in (f.get("slots") or []) if s.get("price", 0) < 3_000_000]
            if not S and k == 0:
                time.sleep(0.8); continue
            hr = lambda s: int(str(s["start_time"])[:2])
            booked = [s for s in S if not s["is_available"]]
            prime = [s for s in S if 17 <= hr(s) <= 21]
            siang = [s for s in S if 6 <= hr(s) <= 16]
            op = j.get("op_time") or {}
            return {
                "courts": len(F), "slots": len(S), "booked": len(booked),
                "prime_slots": len(prime), "prime_booked": sum(1 for s in prime if not s["is_available"]),
                "siang_slots": len(siang), "siang_booked": sum(1 for s in siang if not s["is_available"]),
                "price_prime": avg_k([s["price"] for s in prime]),
                "price_siang": avg_k([s["price"] for s in siang]),
                "price_all": avg_k([s["price"] for s in S]),
                "is_open": 1 if op.get("is_open") else 0,
                "byhour": byhour(S, hr, lambda s: not s["is_available"]),
            }
        except Exception:
            time.sleep(0.6 * (k + 1))
    return None  # gagal

def scrape_ayo(date, master):
    ids = [int(v) for v in master]
    out = {}
    with cf.ThreadPoolExecutor(WORKERS) as ex:
        for vid, res in zip(ids, ex.map(lambda v: ayo_one(v, date), ids)):
            out[vid] = res
    fail = [v for v, r in out.items() if r is None]
    # ulang yang gagal — paralel, sekali saja
    if fail and len(fail) < len(ids) * 0.5:   # kalau >50% gagal, kemungkinan diblok: jangan buang waktu
        with cf.ThreadPoolExecutor(WORKERS) as ex:
            for vid, res in zip(fail, ex.map(lambda v: ayo_one(v, date), fail)):
                out[vid] = res
    rows = []
    for vid, r in out.items():
        if not r:
            continue
        nm, rg = master[str(vid)]
        bk = bucket(rg)
        if not bk or r["slots"] == 0:
            continue
        rows.append({
            "name": nm, "region": bk, "source": "ayo",
            "courts": r["courts"], "slots": r["slots"], "booked": r["booked"],
            "occ": round(r["booked"] / r["slots"] * 100) if r["slots"] else 0,
            "occ_prime": round(r["prime_booked"] / r["prime_slots"] * 100) if r["prime_slots"] else 0,
            "price_prime": r["price_prime"], "price_siang": r["price_siang"],
            "is_goat": 1 if vid in GOAT_AYO else 0, "aid": vid,
        })
    ok = sum(1 for r in out.values() if r is not None)
    return rows, ok, len(ids), out

# ---------- Courtside ----------

def cs_region(city):
    """Courtside kini mencakup seluruh Indonesia; di luar 3 wilayah -> 'Lainnya'."""
    c = (city or "").lower()
    if "bandung" in c or "cimahi" in c:
        return "Bandung"
    if "tangerang" in c:            # South Tangerang / Tangerang -> Tangsel
        return "Tangsel"
    if "jakarta" in c:
        return "Jakarta"
    return "Lainnya"

def cs_list():
    out, page = [], 1
    while True:
        j = getj(f"https://api.courtside.id/api/landing/clubs?per_page=100&page={page}", H_CS)
        for v in j.get("data", []):
            city = (v.get("city") or "").lower()
            bk = cs_region(city)
            m = re.search(r"mitra/([0-9a-f-]{36})", (v.get("thumbnail") or "") + (v.get("icon") or ""))
            if not m:
                continue
            out.append({"name": clean(v.get("name")), "region": bk, "mitra": m.group(1)})
        meta = j.get("meta") or {}
        if page >= meta.get("last_page", page):
            break
        page += 1
        time.sleep(0.15)
    return out

def cs_grid(mitra, date):
    for k in range(3):
        try:
            time.sleep(THROTTLE)
            g = getj(f"https://courtside.id/api/booking/grid?mitra_id={mitra}&date={date}", H_CS, timeout=15)
            courts = g.get("courts") or []
            slots = [s for c in courts for s in (c.get("slots") or []) if not s.get("disabled")]
            if not slots and k == 0:
                time.sleep(0.7); continue
            hr = lambda s: int(str(s["time"]).split(".")[0].split(":")[0])
            booked = [s for s in slots if not s.get("available")]
            prime = [s for s in slots if 17 <= hr(s) <= 21]
            siang = [s for s in slots if 6 <= hr(s) <= 16]
            return {
                "courts": len(courts), "slots": len(slots), "booked": len(booked),
                "prime_slots": len(prime), "prime_booked": sum(1 for s in prime if not s.get("available")),
                "price_prime": avg_k([s["price"] for s in prime]),
                "price_siang": avg_k([s["price"] for s in siang]),
                "closed": 1 if g.get("closed") else 0,
                "byhour": byhour(slots, hr, lambda s: not s.get("available")),
            }
        except Exception:
            time.sleep(0.5 * (k + 1))
    return None

def scrape_cs(date):
    venues = cs_list()
    res = {}
    with cf.ThreadPoolExecutor(WORKERS) as ex:
        for v, r in zip(venues, ex.map(lambda x: cs_grid(x["mitra"], date), venues)):
            res[v["mitra"]] = (v, r)
    rows = []
    ok = 0
    cs_hours = {}
    for mitra, (v, r) in res.items():
        if r is None:
            continue
        ok += 1
        if r["slots"] == 0:
            continue
        for h, (t, b) in (r.get("byhour") or {}).items():
            e = cs_hours.setdefault(h, [0, 0]); e[0] += t; e[1] += b
        rows.append({
            "name": v["name"], "region": v["region"], "source": "courtside",
            "courts": r["courts"], "slots": r["slots"], "booked": r["booked"],
            "occ": round(r["booked"] / r["slots"] * 100) if r["slots"] else 0,
            "occ_prime": round(r["prime_booked"] / r["prime_slots"] * 100) if r["prime_slots"] else 0,
            "price_prime": r["price_prime"], "price_siang": r["price_siang"],
            "is_goat": 0,
        })
    return rows, ok, len(venues), cs_hours

# ---------- gabung + dedup ----------

# kata area/lokasi — bukan identitas brand, jadi tidak boleh jadi penentu kecocokan
AREA = {"bsd", "jaksel", "jakbar", "jaktim", "jakut", "jakpus", "selatan", "barat",
        "utara", "timur", "pusat", "kemang", "bintaro", "pejaten", "kuningan", "simatupang",
        "tb", "gading", "kelapa", "pondok", "pinang", "cibubur", "serpong", "setiabudi",
        "menteng", "melawai", "cibis", "sudirman", "scbd", "alam", "sutera", "ciputat",
        "cilandak", "tebet", "antasari", "fatmawati", "radio", "dalam", "permata", "hijau",
        "senayan", "kebayoran", "cipete", "lebak", "bulus", "jagakarsa", "depok", "margonda",
        "dago", "riau", "buahbatu", "pasteur", "setrasari", "kelapagading", "bsdcity",
        "jakarta", "bandung", "tangsel", "tangerang", "kota", "raya", "city", "town", "mall",
        "kedoya", "slipi", "gandaria", "pik", "cimahi", "arcici", "meridian", "vasaka",
        "solterra", "tebet", "cibubur", "bekasi", "cengkareng", "kalideres"}
# kata generik (bukan identitas brand) — tidak boleh jadi penentu kecocokan
GENERIC = {"social", "signature", "reserve", "lifestyle", "premier", "premiere", "studio",
           "wellness", "hub", "pro", "dome", "prime", "grande", "clubhouse", "simulator",
           "capital", "golf", "resort", "family", "community", "space", "arena", "field"}

def dedup(ayo_rows, cs_rows):
    """Gabung AYO<->Courtside hanya kalau nama lengkapnya (termasuk area, setelah buang
    kata umum seperti 'padel/court/club') SAMA PERSIS. Sangat konservatif: cabang beda
    dari chain yang sama (mis. Homeground Kedoya vs Kemang) sengaja TIDAK digabung."""
    overlap = []
    cs_by_reg = {}
    for c in cs_rows:
        cs_by_reg.setdefault(c["region"], []).append((frozenset(norm(c["name"])), c))
    for a in ayo_rows:
        ka = frozenset(norm(a["name"]))
        if not ka or not any(len(t) >= 4 for t in ka):   # butuh token khas (hindari 'de','ms')
            continue
        for kc, c in cs_by_reg.get(a["region"], []):
            if c["source"] == "both":
                continue
            if ka == kc:
                a["source"] = "both"; c["source"] = "both"
                overlap.append({"ayo": a["name"], "courtside": c["name"], "region": a["region"]})
                break
    return overlap

# ---------- agregasi ----------

def wavg(rows, num, den):
    n = sum(r[num] for r in rows); d = sum(r[den] for r in rows)
    return round(n / d * 100) if d else 0

def med(vals):
    vals = sorted(v for v in vals if v)
    if not vals:
        return 0
    n = len(vals)
    return vals[n // 2] if n % 2 else round((vals[n // 2 - 1] + vals[n // 2]) / 2)

def summarize(rows):
    """KPI untuk sekumpulan baris venue (sudah dedup di level counting)."""
    if not rows:
        return {"venue": 0, "lapangan": 0, "occ": 0, "occ_prime": 0, "harga_prime": 0}
    return {
        "venue": len(rows),
        "lapangan": sum(r["courts"] for r in rows),
        "occ": wavg(rows, "booked", "slots"),
        "occ_prime": wavg([r for r in rows if r.get("occ_prime")], "booked", "slots") if rows else 0,
        "occ_prime": round(sum(r["occ_prime"] for r in rows) / len(rows)),
        "harga_prime": med([r["price_prime"] for r in rows]),
    }

def hourly_curve(all_rows_date):
    # diisi dari agregasi per jam saat scrape — disederhanakan: pakai prime/siang saja.
    pass

# ---------- histori ----------

def load_json(p, default):
    try:
        return json.loads(pathlib.Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default

def load_goat_trend():
    """Ambil goat_trend yang sudah tertanam di index.html supaya histori Okt–Des tidak hilang."""
    try:
        html = (BASE / "index.html").read_text(encoding="utf-8")
        m = re.search(r"const D=(\{.*?\});", html, re.S)
        gt = json.loads(m.group(1)).get("goat_trend")
        if gt and "labels" in gt and "venues" in gt:
            return gt
    except Exception:
        pass
    return {"labels": [], "venues": {}}

def update_venue_hist(ayo_raw, master, date):
    """Simpan kehadiran slot harian per venue AYO (termasuk yang 0 slot)."""
    hist = load_json(DATA / "venue_hist.json", {"dates": [], "venues": {}})
    if ayo_raw is None:            # scrape gagal: pakai histori apa adanya
        return hist
    if date not in hist["dates"]:
        hist["dates"].append(date)
    for vid, r in ayo_raw.items():
        if not r:                 # gagal ambil venue ini
            continue
        key = str(vid)
        if key not in master:
            continue
        nm, rg = master[key]; bk = bucket(rg)
        if not bk:
            continue
        v = hist["venues"].setdefault(key, {"name": nm, "region": bk, "first": date, "last_active": None})
        v["name"] = nm; v["region"] = bk
        if r["slots"] > 0:
            v["last_active"] = date
    hist["dates"] = sorted(set(hist["dates"]))[-400:]
    (DATA / "venue_hist.json").write_text(json.dumps(hist, ensure_ascii=False), encoding="utf-8")
    return hist

def compute_status(hist):
    """belum buka = tak pernah aktif; tutup = 0 slot >=5 hari beruntun; pantau = 1-4 hari."""
    dates = sorted(set(hist["dates"]))
    out = {"belum_buka": [], "tutup": [], "pantau": []}
    for v in hist["venues"].values():
        first = v["first"]; la = v.get("last_active")
        if not la:
            hn = sum(1 for d in dates if d >= first)
            out["belum_buka"].append({"venue": v["name"], "wilayah": v["region"],
                                      "hari_nol": hn, "terakhir": "sebelum " + first})
        else:
            hn = sum(1 for d in dates if d > la)
            if hn == 0:
                continue
            rec = {"venue": v["name"], "wilayah": v["region"], "hari_nol": hn, "terakhir": la}
            (out["tutup"] if hn >= 5 else out["pantau"]).append(rec)
    for k in out:
        out[k].sort(key=lambda r: -r["hari_nol"])
    return out

def build_data(date):
    master = load_json(BASE / "ayo_venues.json", {})
    now = datetime.datetime.now(WIB)

    # --- scrape dua sumber dengan pengaman per-sumber ---
    src_status = {}
    try:
        ayo_rows, ayo_ok, ayo_tot, ayo_raw = scrape_ayo(date, master)
        if len(ayo_rows) < 30:
            raise RuntimeError("AYO rows terlalu sedikit")
        src_status["ayo"] = f"ok ({len(ayo_rows)} venue)"
        (DATA / "last_ayo.json").write_text(json.dumps(ayo_rows, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        ayo_rows = load_json(DATA / "last_ayo.json", [])
        ayo_raw = None
        src_status["ayo"] = f"GAGAL, pakai data lama ({e})"

    try:
        cs_rows, cs_ok, cs_tot, cs_hours = scrape_cs(date)
        if len(cs_rows) < 20:
            raise RuntimeError("Courtside rows terlalu sedikit")
        src_status["courtside"] = f"ok ({len(cs_rows)} venue)"
        (DATA / "last_cs.json").write_text(json.dumps(cs_rows, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        cs_rows = load_json(DATA / "last_cs.json", [])
        cs_hours = {}
        src_status["courtside"] = f"GAGAL, pakai data lama ({e})"

    overlap = dedup(ayo_rows, cs_rows)

    # daftar venue gabungan (both dihitung 1x: buang baris courtside yang 'both')
    all_rows = ayo_rows + [c for c in cs_rows if c["source"] != "both"]
    for r in all_rows:
        r["harga_prime"] = r["price_prime"]

    regions = ["Jakarta", "Tangsel", "Bandung", "Lainnya"]
    sources = {"semua": all_rows,
               "ayo": [r for r in all_rows if r["source"] in ("ayo", "both")],
               "courtside": [r for r in all_rows if r["source"] in ("courtside", "both")]}

    kpi = {k: summarize(v) for k, v in sources.items()}
    per_region = {rg: summarize([r for r in all_rows if r["region"] == rg]) for rg in regions}

    # ranking per wilayah (okupansi, min 2 lapangan)
    rank = {}
    for rg in regions:
        rs = sorted([r for r in all_rows if r["region"] == rg and r["courts"] >= 1],
                    key=lambda r: r["occ"], reverse=True)
        rank[rg] = [{"name": r["name"], "src": r["source"], "occ": r["occ"],
                     "goat": r["is_goat"], "harga": r["price_prime"]} for r in rs[:15]]

    # tier harga prime (ribuan)
    def tier(p):
        if p == 0: return None
        if p < 150: return "<150rb"
        if p < 200: return "150-199rb"
        if p < 250: return "200-249rb"
        if p < 300: return "250-299rb"
        if p < 400: return "300-399rb"
        return "≥400rb"
    tiers = {}
    for r in all_rows:
        t = tier(r["price_prime"])
        if t: tiers[t] = tiers.get(t, 0) + 1
    tier_order = ["<150rb", "150-199rb", "200-249rb", "250-299rb", "300-399rb", "≥400rb"]
    tiers = [{"tier": t, "n": tiers.get(t, 0)} for t in tier_order]

    # GOAT: 3 venue + pembanding pasar di wilayahnya
    goat = []
    for aid, nm in GOAT_AYO.items():
        g = next((r for r in ayo_rows if r.get("aid") == aid), None)
        if not g:
            goat.append({"name": nm, "ada": 0}); continue
        rg = g["region"]
        peers = [r for r in all_rows if r["region"] == rg and not r["is_goat"]]
        pasar_occ = round(sum(p["occ"] for p in peers) / len(peers)) if peers else 0
        pasar_harga = med([p["price_prime"] for p in peers])
        # ranking okupansi di wilayah
        order = sorted([r for r in all_rows if r["region"] == rg], key=lambda r: r["occ"], reverse=True)
        pos = next((i + 1 for i, r in enumerate(order) if r.get("aid") == aid), 0)
        goat.append({"name": nm, "ada": 1, "region": rg, "occ": g["occ"], "occ_prime": g["occ_prime"],
                     "harga": g["price_prime"], "pasar_occ": pasar_occ, "pasar_harga": pasar_harga,
                     "pos": pos, "dari": len(order)})

    # --- histori harian ---
    hist = load_json(DATA / "history.json", [])
    today_rec = {"date": date, "hari": HARI_ID[datetime.date.fromisoformat(date).weekday()],
                 "occ": {"semua": kpi["semua"]["occ"], "ayo": kpi["ayo"]["occ"], "courtside": kpi["courtside"]["occ"]},
                 "occ_region": {rg: per_region[rg]["occ"] for rg in regions},
                 "goat": {str(aid): (next((x["occ"] for x in goat if x["name"] == nm and x.get("ada")), None))
                          for aid, nm in GOAT_AYO.items()},
                 "venue": {"semua": kpi["semua"]["venue"], "ayo": kpi["ayo"]["venue"], "courtside": kpi["courtside"]["venue"]}}
    hist = [h for h in hist if h["date"] != date] + [today_rec]
    hist = sorted(hist, key=lambda h: h["date"])[-120:]
    (DATA / "history.json").write_text(json.dumps(hist, ensure_ascii=False), encoding="utf-8")

    trend = [{"date": h["date"][5:], "occ": h["occ"]["semua"],
              "ayo": h["occ"]["ayo"], "courtside": h["occ"].get("courtside")} for h in hist[-90:]]

    # perubahan terbaru: vs minggu lalu (hari sama, -7)
    prev = next((h for h in hist if h["date"] == (datetime.date.fromisoformat(date) - datetime.timedelta(days=7)).isoformat()), None)
    perubahan = None
    if prev:
        perubahan = {"ada": 1, "tanggal": prev["date"][5:],
                     "occ_now": today_rec["occ"]["semua"], "occ_prev": prev["occ"]["semua"],
                     "ayo_now": today_rec["occ"]["ayo"], "ayo_prev": prev["occ"]["ayo"],
                     "cs_now": today_rec["occ"]["courtside"], "cs_prev": prev["occ"]["courtside"]}

    # tabel semua venue
    venue_table = sorted([{"name": r["name"], "region": r["region"], "src": r["source"],
                           "courts": r["courts"], "occ": r["occ"], "occ_prime": r["occ_prime"],
                           "harga_prime": r["price_prime"], "harga_siang": r["price_siang"],
                           "goat": r["is_goat"]} for r in all_rows],
                         key=lambda r: (r["region"], -r["occ"]))

    # --- goat_trend: histori prime GOAT vs pasar (pertahankan dari index.html + tambah hari ini) ---
    GT_MAP = {3255: ("Cibis", "Jakarta"), 859: ("Bintaro", "Tangsel"), 2513: ("Bandung", "Bandung")}
    goat_trend = load_goat_trend()
    lbl = date[5:]
    if lbl not in goat_trend["labels"]:
        goat_trend["labels"].append(lbl)
        n = len(goat_trend["labels"])
        for aid, (nm, rg) in GT_MAP.items():
            v = goat_trend["venues"].setdefault(nm, {"region": rg, "g": [], "m": []})
            while len(v["g"]) < n - 1: v["g"].append(None)
            while len(v["m"]) < n - 1: v["m"].append(None)
            ge = next((x for x in goat if x.get("ada") and x["name"] == GOAT_AYO[aid]), None)
            v["g"].append(ge["occ_prime"] if ge else None)
            v["m"].append(per_region[rg]["occ_prime"] if per_region.get(rg) else None)
        if n > 120:
            goat_trend["labels"] = goat_trend["labels"][-120:]
            for v in goat_trend["venues"].values():
                v["g"] = v["g"][-120:]; v["m"] = v["m"][-120:]

    # --- okupansi per jam (hari ini, AYO + Courtside) ---
    jam_tot = {}
    if ayo_raw:
        for r in ayo_raw.values():
            if r and r.get("byhour"):
                for h, (t, b) in r["byhour"].items():
                    e = jam_tot.setdefault(int(h), [0, 0]); e[0] += t; e[1] += b
    for h, (t, b) in (cs_hours or {}).items():
        e = jam_tot.setdefault(int(h), [0, 0]); e[0] += t; e[1] += b
    jam = [{"jam": h, "occ": round(jam_tot[h][1] / jam_tot[h][0] * 100) if jam_tot[h][0] else 0,
            "slot": jam_tot[h][0]} for h in sorted(jam_tot)]

    # --- okupansi prime per ukuran venue (jumlah lapangan) ---
    def uk_bucket(c):
        if c <= 1: return ("1", 1)
        if c <= 4: return (str(c), c)
        if c <= 6: return ("5–6", 5)
        return ("7+", 7)
    uk = {}
    for r in all_rows:
        lbl_u, order = uk_bucket(r["courts"])
        e = uk.setdefault(lbl_u, {"urut": order, "n": 0, "sum": 0})
        e["n"] += 1; e["sum"] += r["occ_prime"]
    ukuran = [{"ukuran": k, "venue": v["n"], "occ_prime": round(v["sum"] / v["n"]) if v["n"] else 0}
              for k, v in sorted(uk.items(), key=lambda kv: kv[1]["urut"])]

    # --- okupansi rata-rata per hari (Senin..Minggu), dari histori ---
    wk = {}
    for h in hist:
        d = wk.setdefault(h["hari"], {"occ": 0, "ayo": 0, "cs": 0, "ncs": 0, "n": 0})
        d["occ"] += h["occ"]["semua"]; d["ayo"] += h["occ"]["ayo"]; d["n"] += 1
        c = h["occ"].get("courtside")
        if c is not None:
            d["cs"] += c; d["ncs"] += 1
    weekday = [{"hari": hn, "occ": round(wk[hn]["occ"] / wk[hn]["n"]), "ayo": round(wk[hn]["ayo"] / wk[hn]["n"]),
                "courtside": (round(wk[hn]["cs"] / wk[hn]["ncs"]) if wk[hn]["ncs"] else None), "n": wk[hn]["n"]}
               for hn in HARI_ID if hn in wk]

    # --- GOAT vs pasar: pakai RATA-RATA prime 14 hari (bukan 1 snapshot) biar stabil ---
    GT_BY_REGION = {"Jakarta": "Cibis", "Tangsel": "Bintaro", "Bandung": "Bandung"}
    for gc in goat:
        v = goat_trend["venues"].get(GT_BY_REGION.get(gc["region"], ""))
        if v:
            gv = [x for x in v["g"][-14:] if x is not None]
            mv = [x for x in v["m"][-14:] if x is not None]
            gc["prime_avg"] = round(sum(gv) / len(gv)) if gv else None
            gc["pasar_prime_avg"] = round(sum(mv) / len(mv)) if mv else None
            gc["avg_n"] = len(gv)

    # --- histori ringkas utk filter periode di dashboard ---
    hist_out = [{"date": h["date"], "hari": h["hari"], "occ": h["occ"],
                 "occ_region": h.get("occ_region", {}), "goat": h.get("goat", {})} for h in hist]

    # --- meta: mulai riset + hari yang hilang ---
    dts = sorted(h["date"] for h in hist)
    cs_start = next((h["date"] for h in sorted(hist, key=lambda x: x["date"])
                     if h["occ"].get("courtside") is not None), None)
    d0 = datetime.date.fromisoformat(dts[0]); d1 = datetime.date.fromisoformat(dts[-1])
    have = set(dts); miss = []; cur = d0
    while cur <= d1:
        if cur.isoformat() not in have:
            miss.append(cur.isoformat())
        cur += datetime.timedelta(days=1)
    meta = {"ayo_start": dts[0], "cs_start": cs_start, "hari_data": len(dts),
            "rentang_hari": (d1 - d0).days + 1, "hari_hilang": len(miss), "tgl_hilang": miss}

    # --- status venue AYO: coming soon / indikasi tutup / pantau ---
    vhist = update_venue_hist(ayo_raw, master, date)
    status = compute_status(vhist)

    BULAN = ["", "Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
             "Agustus", "September", "Oktober", "November", "Desember"]
    return {
        "updated": "%d %s %d, %02d.%02d WIB" % (now.day, BULAN[now.month], now.year, now.hour, now.minute),
        "date": date,
        "cron_wib": "06.45",
        "src_status": src_status,
        "kpi": kpi, "per_region": per_region, "rank": rank, "tiers": tiers,
        "goat": goat, "trend": trend, "perubahan": perubahan, "goat_trend": goat_trend,
        "status": status, "jam": jam, "ukuran": ukuran, "weekday": weekday,
        "hist": hist_out, "meta": meta,
        "overlap": overlap, "venues": venue_table,
        "counts": {"ayo": sum(1 for r in all_rows if r["source"] in ("ayo", "both")),
                   "courtside": sum(1 for r in all_rows if r["source"] in ("courtside", "both")),
                   "both": len(overlap), "total": len(all_rows)},
    }

# ---------- tanam ke HTML ----------

def inject(data):
    idx = BASE / "index.html"
    html = idx.read_text(encoding="utf-8")
    payload = "const D=" + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";"
    new = re.sub(r"const D=\{.*?\};", lambda m: payload, html, count=1, flags=re.S)
    if new == html and "const D=" not in html:
        raise RuntimeError("penanda 'const D={...};' tidak ketemu di index.html")
    # safety: jangan timpa kalau data baru jauh lebih kecil
    old = re.search(r"const D=(\{.*?\});", html, re.S)
    if old:
        try:
            od = json.loads(old.group(1))
            if od.get("venues") and len(data["venues"]) < len(od["venues"]) * 0.5:
                print("TOLAK tanam: venue turun >50% (%d -> %d). index.html tidak diubah." %
                      (len(od["venues"]), len(data["venues"])))
                return False
        except Exception:
            pass
    idx.write_text(new, encoding="utf-8")
    return True

def main():
    date = sys.argv[1] if len(sys.argv) > 1 else datetime.datetime.now(WIB).date().isoformat()
    print("Scrape", date, "...")
    data = build_data(date)
    print("Sumber:", data["src_status"])
    print("Venue: AYO=%d, Courtside=%d, dua-duanya=%d, total=%d" %
          (data["counts"]["ayo"], data["counts"]["courtside"], data["counts"]["both"], data["counts"]["total"]))
    if inject(data):
        print("index.html diperbarui:", data["updated"])

if __name__ == "__main__":
    main()
