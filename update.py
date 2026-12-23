#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Update data dashboard padel gabungan (AYO + Courtside) — Jakarta, Tangsel, Bandung.
Murni Python standar (0 pip, 0 token AI). Jalan di GitHub Actions tiap pagi.

Alur:
  1. Scrape AYO (488 venue) + Courtside (venue Jakarta/Tangsel/Bandung) hari ini.
  2. Gabung jadi satu daftar venue, tandai sumber (ayo / courtside / dua-duanya), dedup.
  3. Hitung okupansi & harga per venue/wilayah/sumber, ranking, kurva jam, posisi GOAT.
  4. Simpan data harian PER VENUE (data/venue_days.json). Semua rekap (KPI, rekap kota, GOAT vs
     wilayah, ukuran, kelas harga, per hari) dihitung dari sini dengan cara artifact riset:
     rata-rata hari kerja, ditimbang per slot. Scrape telat (>=10.00 WIB) tidak menimpa data pagi.
  5. Pengaman per sumber: kalau satu sumber gagal, data lama sumber itu dipakai lagi.
  6. Tanam data ke index.html (baris `const D=...`) + stempel waktu WIB.

Pakai:  python update.py            -> hari ini
        python update.py 2026-12-21 -> tanggal tertentu
"""
import concurrent.futures as cf
import datetime
import json
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.request

from wilayah import REG_OF, REGIONS, UTAMA, bucket, cs_kota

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

STOP = {"padel", "arena", "court", "courts", "sport", "sports", "club", "the", "by",
        "and", "dan", "lapangan", "id", "indonesia", "center", "centre", "gor", "co",
        "pickleball", "tennis", "house", "hall", "garden", "racquet", "raquette"}

def norm(s):
    s = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())
    return [t for t in s.split() if t and t not in STOP]

def bulat(x):
    """13.0 -> 13, 13.5 tetap 13.5 (satuan slot = 1 jam, jadi slot 30 menit = 0.5)."""
    x = round(x, 2)
    return int(x) if x == int(x) else x

def harga_jam(xs):
    """Harga rata-rata PER JAM dalam ribuan dari [(harga per jam, lama jam)]."""
    xs = [(p, w) for p, w in xs if p]
    return round(sum(p * w for p, w in xs) / sum(w for _, w in xs) / 1000) if xs else 0

def hitung(S):
    """Ringkas daftar slot [(jam mulai, lama dalam jam, terisi, harga per jam)] jadi angka venue.
    Satuan = jam: slot 60 menit = 1, 30 menit = 0.5, 2 jam = 2, supaya venue dengan panjang slot
    berbeda bobotnya setara. Prime = jam mulai 17-21."""
    j = lambda xs: bulat(sum(w for _, w, _, _ in xs))
    prime = [s for s in S if 17 <= s[0] < 22]
    siang = [s for s in S if 6 <= s[0] < 17]
    bh = {}
    for m, w, t, _ in S:              # slot 2 jam dibagi ke tiap jam yang dipakai
        x = m
        while x < m + w - 1e-9:
            u = min(int(x) + 1, m + w) - x
            if 6 <= int(x) <= 23:
                e = bh.setdefault(int(x), [0, 0]); e[0] += u; e[1] += u if t else 0
            x += u
    return {"slots": j(S), "booked": j([s for s in S if s[2]]),
            "prime_slots": j(prime), "prime_booked": j([s for s in prime if s[2]]),
            "siang_slots": j(siang), "siang_booked": j([s for s in siang if s[2]]),
            "price_prime": harga_jam([(p, w) for _, w, _, p in prime]),
            "price_siang": harga_jam([(p, w) for _, w, _, p in siang]),
            "price_all": harga_jam([(p, w) for _, w, _, p in S]),
            "byhour": {h: [bulat(a), bulat(b)] for h, (a, b) in sorted(bh.items())}}

# ---------- AYO ----------

def ayo_jam(s):
    """(jam mulai, lama dalam jam) satu slot AYO. Slot AYO bisa 30 menit, 1 jam, atau 2 jam."""
    mn = lambda t: int(str(t)[:2]) * 60 + int(str(t)[3:5])
    a = mn(s["start_time"])
    try:
        d = (mn(s["end_time"]) - a) % 1440 or 1440
    except Exception:
        d = 60
    return a / 60, (d if d <= 240 else 60) / 60

def ayo_one(vid, date):
    for k in range(3):
        try:
            time.sleep(THROTTLE)
            j = getj(f"https://ayo.co.id/venues-ajax/op-times-and-fields?venue_id={vid}&date={date}", H_AYO, timeout=12)
            # lapangan yang dihitung cuma yang punya slot (AYO juga mendaftar lapangan nonaktif / nama dobel)
            F = [f for f in (j.get("fields") or []) if f.get("sport_id") == 12]
            F = [[s for s in (f.get("slots") or []) if (s.get("price") or 0) < 3_000_000] for f in F]
            F = [x for x in F if x]
            if not F and k == 0:
                time.sleep(0.8); continue
            S = []
            for s in (s for x in F for s in x):
                m0, w = ayo_jam(s)
                S.append((m0, w, not s["is_available"], (s.get("price") or 0) / w))   # harga AYO = per slot
            return {**hitung(S), "courts": len(F), "is_open": 1 if (j.get("op_time") or {}).get("is_open") else 0}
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
    # ulang yang gagal makin pelan (6 jalur, 2 jalur, lalu 1 jalur) supaya nggak ada venue yang kelewat
    if fail and len(fail) < len(ids) * 0.5:   # kalau >50% gagal, kemungkinan diblok: jangan buang waktu
        def slow(v, pause):
            time.sleep(pause)
            return ayo_one(v, date)
        for workers, pause in ((WORKERS, 0.0), (2, 0.8), (1, 2.0)):
            if not fail:
                break
            print("  AYO: ulang %d venue yang gagal (%d jalur)..." % (len(fail), workers))
            time.sleep(5)
            with cf.ThreadPoolExecutor(workers) as ex:
                for vid, res in zip(fail, ex.map(lambda v: slow(v, pause), fail)):
                    out[vid] = res
            fail = [v for v in fail if out[v] is None]
        if fail:
            print("  AYO: %d venue tetap gagal." % len(fail))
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
            "ps": r["prime_slots"], "pb": r["prime_booked"],
            "occ": round(r["booked"] / r["slots"] * 100) if r["slots"] else 0,
            "occ_prime": round(r["prime_booked"] / r["prime_slots"] * 100) if r["prime_slots"] else 0,
            "price_prime": r["price_prime"], "price_siang": r["price_siang"],
            "is_goat": 1 if vid in GOAT_AYO else 0, "city": rg, "aid": vid, "key": "a%d" % vid,
        })
    ok = sum(1 for r in out.values() if r is not None)
    return rows, ok, len(ids), out

# ---------- Courtside ----------

def cs_padel(nama, olahraga=()):
    """Apakah lapangan Courtside ini lapangan padel? Banyak klub juga menyewakan meja mahjong,
    pickleball, tenis, badminton, atau studio lewat jadwal yang sama; itu tidak boleh ikut dihitung."""
    n = (nama or "").lower()
    if "mahjong" in n or re.search(r"[\u3400-\u9fff]", n):     # meja mahjong kadang cuma ditulis huruf Mandarin
        return False
    if olahraga and "Padel" not in olahraga:                  # klub khusus olahraga lain
        return False
    if "padel" in n:
        return True
    return not re.search(r"pickle|tennis|tenis|badminton|bulu ?tangkis|table|meja|studio|main hall|futsal|basket|squash|recovery area", n)

def cs_list():
    out, page = [], 1
    while True:
        j = getj(f"https://api.courtside.id/api/landing/clubs?per_page=100&page={page}", H_CS)
        for v in j.get("data", []):
            kota = cs_kota(v.get("address"), v.get("city"))
            bk = bucket(kota) or "Lainnya"
            m = re.search(r"mitra/([0-9a-f-]{36})", (v.get("thumbnail") or "") + (v.get("icon") or ""))
            olahraga = [x.get("name") for x in (v.get("sport_types") or []) if x.get("name")]
            if not m or (olahraga and "Padel" not in olahraga):   # mis. klub khusus mahjong
                continue
            out.append({"name": clean(v.get("name")), "region": bk, "mitra": m.group(1),
                        "city": kota or clean(v.get("city")), "soon": 1 if v.get("is_coming_soon") else 0,
                        "sport": olahraga})
        meta = j.get("meta") or {}
        if page >= meta.get("last_page", page):
            break
        page += 1
        time.sleep(0.15)
    return out

def cs_grid(mitra, date, olahraga=()):
    for k in range(3):
        try:
            time.sleep(THROTTLE)
            g = getj(f"https://courtside.id/api/booking/grid?mitra_id={mitra}&date={date}", H_CS, timeout=15)
            semua = [(c, [s for s in (c.get("slots") or []) if not s.get("disabled")]) for c in g.get("courts") or []]
            semua = [(c, x) for c, x in semua if x]
            if not semua and k == 0:
                time.sleep(0.7); continue
            C = [x for c, x in semua if cs_padel(c.get("name"), olahraga)]
            w = (g.get("step") or 60) / 60          # 30 = jadwal per setengah jam; harga Courtside selalu per jam
            S = []
            for s in (s for x in C for s in x):
                t = re.split(r"[.:]", str(s["time"]))
                S.append((int(t[0]) + (int(t[1]) if len(t) > 1 else 0) / 60, w, not s.get("available"), s.get("price") or 0))
            return {**hitung(S), "courts": len(C), "closed": 1 if g.get("closed") else 0,
                    "bukan_padel": len(semua) - len(C)}
        except urllib.error.HTTPError as e:
            if e.code == 404:   # venue terdaftar tapi nggak punya halaman booking: bukan gagal scrape
                return {"courts": 0, "slots": 0, "booked": 0, "prime_slots": 0, "prime_booked": 0,
                        "price_prime": None, "price_siang": None, "closed": 1, "byhour": {}, "no_booking": 1}
            time.sleep(0.5 * (k + 1))
        except Exception:
            time.sleep(0.5 * (k + 1))
    return None

def scrape_cs(date):
    venues = cs_list()
    res = {v["mitra"]: (v, None) for v in venues if v.get("soon")}   # coming soon: nggak punya jadwal
    todo = [v for v in venues if not v.get("soon")]
    with cf.ThreadPoolExecutor(WORKERS) as ex:
        for v, r in zip(todo, ex.map(lambda x: cs_grid(x["mitra"], date, x["sport"]), todo)):
            res[v["mitra"]] = (v, r)
    # Courtside nge-rate-limit: yang gagal diulang lebih pelan (2 jalur, lalu 1 jalur)
    def slow(x, pause):
        time.sleep(pause)
        return cs_grid(x["mitra"], date, x["sport"])
    fail = [v for v in todo if res[v["mitra"]][1] is None]
    for workers, pause in ((2, 0.8), (1, 1.6), (1, 3.0)):
        if not fail:
            break
        print("  Courtside: ulang %d venue yang gagal (%d jalur)..." % (len(fail), workers))
        time.sleep(8)
        with cf.ThreadPoolExecutor(workers) as ex:
            for v, r in zip(fail, ex.map(lambda x: slow(x, pause), fail)):
                res[v["mitra"]] = (v, r)
        fail = [v for v in fail if res[v["mitra"]][1] is None]
    if fail:
        print("  Courtside: %d venue tetap gagal." % len(fail))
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
            "ps": r["prime_slots"], "pb": r["prime_booked"],
            "occ": round(r["booked"] / r["slots"] * 100) if r["slots"] else 0,
            "occ_prime": round(r["prime_booked"] / r["prime_slots"] * 100) if r["prime_slots"] else 0,
            "price_prime": r["price_prime"], "price_siang": r["price_siang"],
            "is_goat": 0, "city": v.get("city", ""), "key": "c" + mitra,
        })
    return rows, ok, len(venues), cs_hours, res

# ---------- gabung + dedup ----------

# kata lokasi: bukan identitas brand. Nama yang isinya cuma lokasi ("Bandung Padel Club" vs
# "Padel Arena Bandung") tidak boleh dianggap venue yang sama.
AREA = {"bsd", "jaksel", "jakbar", "jaktim", "jakut", "jakpus", "selatan", "barat",
        "utara", "timur", "pusat", "kemang", "bintaro", "pejaten", "kuningan", "simatupang",
        "tb", "gading", "kelapa", "pondok", "pinang", "cibubur", "serpong", "setiabudi",
        "menteng", "melawai", "cibis", "sudirman", "scbd", "alam", "sutera", "ciputat",
        "cilandak", "tebet", "antasari", "fatmawati", "radio", "dalam", "permata", "hijau",
        "senayan", "kebayoran", "cipete", "lebak", "bulus", "jagakarsa", "margonda",
        "dago", "riau", "buahbatu", "pasteur", "setrasari", "kelapagading", "bsdcity",
        "tangsel", "kota", "raya", "city", "town", "mall", "kedoya", "slipi", "gandaria", "pik",
        "cengkareng", "kalideres", "social", "indoor", "outdoor", "kab", "kabupaten"}
AREA |= {t for k in REG_OF for t in re.sub(r"[^a-z ]", " ", k.lower()).split()}   # semua nama kota/kabupaten

def kota_inti(c):
    """'Kota Depok' / 'Depok' / 'Kab Bogor' / 'Bogor Regency' -> nama kota saja."""
    return re.sub(r"\b(kota|kabupaten|kab|city|regency)\b|[^a-z ]", " ", (c or "").lower()).split()

def dedup(ayo_rows, cs_rows):
    """Gabung AYO<->Courtside hanya kalau (1) kotanya sama dan (2) nama lengkapnya (termasuk area, setelah
    buang kata umum seperti 'padel/court/club') SAMA PERSIS dan bukan cuma nama tempat. Sengaja konservatif:
    cabang beda dari chain yang sama (Homeground Kedoya vs Kemang) atau nama sama di kota beda
    (Padelin Jakarta Barat vs Padelin' Jakarta Selatan) TIDAK digabung."""
    overlap = []
    cs_by = {}
    for c in cs_rows:
        cs_by.setdefault((c["region"], tuple(kota_inti(c.get("city")))), []).append((frozenset(norm(c["name"])), c))
    for a in ayo_rows:
        ka = frozenset(norm(a["name"])); kt = tuple(kota_inti(a.get("city")))
        if not kt or not any(len(t) >= 4 for t in ka - AREA):   # butuh kata khas (hindari 'de', 'ms', nama kota)
            continue
        for kc, c in cs_by.get((a["region"], kt), []):
            if c["source"] != "both" and ka == kc:
                a["source"] = "both"; c["source"] = "both"
                overlap.append({"ayo": a["name"], "courtside": c["name"], "region": a["region"], "city": a["city"]})
                break
    return overlap

# ---------- agregasi ----------

def wavg(rows, num, den):
    n = sum(r.get(num) or 0 for r in rows); d = sum(r.get(den) or 0 for r in rows)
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
        "occ_prime": wavg(rows, "pb", "ps"),
        "harga_prime": med([r["price_prime"] for r in rows]),
    }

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

HARI_TUTUP = 5

def compute_status(hist):
    """belum buka = tak pernah aktif sejak dipantau >=5 hari; tutup = 0 slot >=5 hari beruntun; pantau = 1-4 hari."""
    dates = sorted(set(hist["dates"]))
    out = {"belum_buka": [], "tutup": [], "pantau": []}
    for v in hist["venues"].values():
        first = v["first"]; la = v.get("last_active")
        if not la:
            hn = sum(1 for d in dates if d >= first)
            # baru dipantau 1-4 hari: belum cukup bukti buat disebut coming soon
            out["belum_buka" if hn >= HARI_TUTUP else "pantau"].append({"venue": v["name"], "wilayah": v["region"],
                                      "hari_nol": hn, "terakhir": None})
        else:
            hn = sum(1 for d in dates if d > la)
            if hn == 0:
                continue
            rec = {"venue": v["name"], "wilayah": v["region"], "hari_nol": hn, "terakhir": la}
            (out["tutup"] if hn >= HARI_TUTUP else out["pantau"]).append(rec)
    for k in out:
        out[k].sort(key=lambda r: -r["hari_nol"])
    return out

# ---------- data harian per venue + rekap (cara hitung = artifact riset) ----------
# Angka utama artifact = rata-rata HARI KERJA (Sen–Jum) selama seluruh periode riset,
# ditimbang per slot (total terisi ÷ total slot), prime = jam mulai 17–21.

VD_PATH = DATA / "venue_days.json"
JD_PATH = DATA / "jam_days.json"   # okupansi PER JAM tiap hari (mulai 23 Des 2026), dipakai grafik jam ramai hari kerja vs akhir pekan
JV_DIR = DATA / "jam_venue"             # okupansi PER JAM PER VENUE, satu file per tanggal (mulai 24 Des 2026)
GOAT_KEYS = ("a3255", "a859", "a2513")
KOTA_MIN = 8                             # data per jam per kota disimpan kalau venuenya minimal segini
FW_PATH = DATA / "forward.json"          # booking ke depan: ringkasan per snapshot (per wilayah + GOAT), mulai 23 Des 2026
FWL_PATH = DATA / "forward_latest.json"  # booking ke depan per venue, snapshot terakhir saja
FW_DAYS = 7

def scrape_forward(date, master):
    """Snapshot pagi: seberapa penuh H+1..H+7 SUDAH terisi saat ini (AYO saja; Courtside nge-rate-limit).
    Hasil: {vid: {offset: [slot, terisi, slot_prime, prime_terisi]}}."""
    base = datetime.date.fromisoformat(date)
    ids = [int(v) for v in master if bucket(master[v][1]) in UTAMA]   # luar 3 wilayah dilewati: kebanyakan panggilan
    jobs = [(vid, d) for d in range(1, FW_DAYS + 1) for vid in ids]
    out, fail = {}, 0
    t0 = time.time()
    with cf.ThreadPoolExecutor(WORKERS) as ex:
        for (vid, d), r in zip(jobs, ex.map(lambda j: ayo_one(j[0], (base + datetime.timedelta(days=j[1])).isoformat()), jobs)):
            if r is None:
                fail += 1; continue
            if r["slots"] > 0:
                out.setdefault(vid, {})[d] = [r["slots"], r["booked"], r["prime_slots"], r["prime_booked"]]
    print("  Booking ke depan: %d venue, %d/%d panggilan gagal, %.0f detik" % (len(out), fail, len(jobs), time.time() - t0))
    if fail > len(jobs) * 0.3:
        raise RuntimeError("terlalu banyak gagal (%d)" % fail)
    return out

def fw_record(date, fwd, master):
    """Simpan ringkasan (riwayat, per wilayah detail + GOAT) dan data per venue (snapshot terakhir)."""
    w, g, lat = {}, {}, {}
    for vid, offs in fwd.items():
        wil = master[str(vid)][1]; key = "a%d" % int(vid)
        lat[key] = [offs.get(o) for o in range(1, FW_DAYS + 1)]
        for o, x in offs.items():
            for dst in ([w.setdefault(wil, {})] + ([g.setdefault(key, {})] if key in GOAT_KEYS else [])):
                e = dst.setdefault(str(o), [0, 0, 0, 0])
                for i in range(4): e[i] += x[i]
    fw = load_json(FW_PATH, {})
    fw[date] = {"w": w, "g": g}
    fw = {d: fw[d] for d in sorted(fw)[-400:]}
    FW_PATH.write_text("{\n" + ",\n".join(json.dumps(d) + ":" + json.dumps(x, ensure_ascii=False, separators=(",", ":"))
                                          for d, x in sorted(fw.items())) + "}\n", encoding="utf-8")
    FWL_PATH.write_text(json.dumps({"date": date, "d": lat}, separators=(",", ":")), encoding="utf-8")

B36 = "0123456789abcdefghijklmnopqrstuvwxyz"

def jv_kode(bh, jam):
    """byhour {jam: [slot, terisi]} -> teks ringkas: 1 huruf per jam, slot dulu lalu terisi, satuan 30 menit (basis 36).
    Contoh jam 17-18: 3 lapangan, terisi 1 lalu 3 = "6626". Kalau nggak muat / bukan kelipatan 30 menit -> daftar angka jam."""
    bh = {int(h): x for h, x in (bh or {}).items()}
    a = [bh.get(h, [0, 0])[i] for i in (0, 1) for h in jam]
    if all(x * 2 == int(x * 2) and x * 2 < 36 for x in a):
        return "".join(B36[int(x * 2)] for x in a)
    return [bulat(x) for x in a]

def jv_record(date, waktu, ayo_raw, master, cs_res, overwrite=True):
    """Simpan slot & terisi per jam tiap venue ke data/jam_venue/<tanggal>.json.
    waktu "pagi" = jam 6-23, "sore" = cek ulang jam 17-21. Sumber yang gagal: data lamanya dibiarkan."""
    p = JV_DIR / (date + ".json")
    f = load_json(p, {})
    if f.get(waktu) and not overwrite:
        return
    jam = range(6, 24) if waktu == "pagi" else range(17, 22)
    d = dict(f.get(waktu, {}))
    for awal, sumber in (("a", {"a%d" % int(k): r for k, r in (ayo_raw or {}).items()
                                if str(k) in master and bucket(master[str(k)][1])}),
                         ("c", {"c" + k: r for k, (_, r) in (cs_res or {}).items()})):
        baru = {k: jv_kode(r.get("byhour"), jam) for k, r in sumber.items() if r and r.get("slots", 0) > 0}
        if baru:
            d = {k: x for k, x in d.items() if not k.startswith(awal)}
            d.update(baru)
    if not d:
        return
    f[waktu] = d
    f["jam_" + waktu] = datetime.datetime.now(WIB).strftime("%H.%M")
    JV_DIR.mkdir(exist_ok=True)
    p.write_text(json.dumps(f, separators=(",", ":"), sort_keys=True) + "\n", encoding="utf-8")

def jd_record(date, ayo_raw, master, cs_res, cs_rows, overwrite):
    """Simpan total slot & terisi per jam (6..23) per sumber x wilayah, plus per venue GOAT.
    Format: {date: {"ayo": {wil: {jam: [slot, terisi]}}, "cs": {...}, "csd": {... venue Courtside yg juga ada di AYO},
    "g": {key_goat: {jam: [slot, terisi]}}}. 'semua' = ayo + cs - csd (venue 2 sumber dihitung sekali)."""
    jd = load_json(JD_PATH, {})
    if date in jd and not overwrite:
        return
    day = dict(jd.get(date, {}))
    def add(dst, bh):
        for h, (t, b) in (bh or {}).items():
            e = dst.setdefault(str(int(h)), [0, 0]); e[0] += t; e[1] += b
    # per kota: cuma kota dengan >= KOTA_MIN venue, biar filenya nggak membengkak
    n = {}
    for vid, r in (ayo_raw or {}).items():
        if r and r.get("slots", 0) > 0 and str(vid) in master:
            n[master[str(vid)][1]] = n.get(master[str(vid)][1], 0) + 1
    for v, r in (cs_res or {}).values():
        if r and r.get("slots", 0) > 0:
            n[v.get("city")] = n.get(v.get("city"), 0) + 1
    besar = {k for k, x in n.items() if x >= KOTA_MIN and k in REG_OF}
    if ayo_raw:
        a, g, ak = {}, {}, {}
        for vid, r in ayo_raw.items():
            if not r or r.get("slots", 0) <= 0 or str(vid) not in master:
                continue
            bk = bucket(master[str(vid)][1])
            if not bk:
                continue
            add(a.setdefault(bk, {}), r.get("byhour"))
            if master[str(vid)][1] in besar:
                add(ak.setdefault(master[str(vid)][1], {}), r.get("byhour"))
            key = "a%d" % int(vid)
            if key in GOAT_KEYS:
                add(g.setdefault(key, {}), r.get("byhour"))
        day["ayo"] = a; day["g"] = g; day["ayo_k"] = ak
    if cs_res:
        dup = {c.get("key") for c in (cs_rows or []) if c.get("source") == "both"}
        c, cd, ck, cdk = {}, {}, {}, {}
        for mitra, (v, r) in cs_res.items():
            if not r or r.get("slots", 0) <= 0:
                continue
            add(c.setdefault(v["region"], {}), r.get("byhour"))
            if v.get("city") in besar:
                add(ck.setdefault(v["city"], {}), r.get("byhour"))
                if "c" + mitra in dup:
                    add(cdk.setdefault(v["city"], {}), r.get("byhour"))
            if "c" + mitra in dup:
                add(cd.setdefault(v["region"], {}), r.get("byhour"))
        day["cs"] = c; day["csd"] = cd; day["cs_k"] = ck; day["csd_k"] = cdk
    if not day:
        return
    jd[date] = day
    jd = {d: jd[d] for d in sorted(jd)[-400:]}
    JD_PATH.write_text("{\n" + ",\n".join(json.dumps(d) + ":" + json.dumps(x, separators=(",", ":")) for d, x in sorted(jd.items())) + "}\n",
                       encoding="utf-8")
GRUP = {"Semua wilayah": tuple(REGIONS), "Jakarta & Tangsel": ("Jakarta", "Tangsel"), "Bandung Raya": ("Bandung",),
        **{rg: (rg,) for rg in REGIONS if rg != "Bandung"}}
UK_ORDER = ["1", "2", "3", "4", "5–6", "7+"]
TIER_ORDER = ["< 150rb", "150–199rb", "200–249rb", "250–299rb", "300–399rb", "≥ 400rb"]
# GOAT: (nama pendek, wilayah pembanding skor, wilayah pasar grafik harian)
GOAT_W = {859: ("Bintaro", "Tangsel", "w:Tangsel"),
          3255: ("Cibis", "Jakarta Selatan", "w:Jakarta Selatan"),
          2513: ("Bandung", "Kota Bandung", "w:Kota Bandung")}
WIL_LABEL = {"Tangsel": "Tangerang Selatan"}

def is_weekday(d):
    return datetime.date.fromisoformat(d).weekday() < 5

def pct1(n, d):
    return round(n / d * 100, 1) if d else None

def quant(vals, p):
    """Kuantil interpolasi linear (sama dengan default pandas)."""
    v = sorted(x for x in vals if x is not None)
    if not v:
        return None
    k = (len(v) - 1) * p; f = int(k); c = min(f + 1, len(v) - 1)
    return v[f] + (v[c] - v[f]) * (k - f)

def uk_label(c):
    return "1" if c <= 1 else (str(c) if c <= 4 else ("5–6" if c <= 6 else "7+"))

def tier_label(hp):
    if hp < 150: return "< 150rb"
    if hp < 200: return "150–199rb"
    if hp < 250: return "200–249rb"
    if hp < 300: return "250–299rb"
    if hp < 400: return "300–399rb"
    return "≥ 400rb"

def vd_record(vd, date, ayo_raw, master, cs_res, overwrite):
    """Tulis data per venue hari ini. Per sumber: kalau sumber itu gagal, data lamanya dibiarkan.
    overwrite=False -> kalau tanggal ini sudah ada (mis. dari scrape pagi), jangan ditimpa."""
    if date in vd["d"] and not overwrite:
        return False
    day = dict(vd["d"].get(date, {}))
    if ayo_raw:
        day = {k: x for k, x in day.items() if not k.startswith("a")}
        for vid, r in ayo_raw.items():
            if not r or r["slots"] <= 0 or str(vid) not in master:
                continue
            nm, wil = master[str(vid)]; bk = bucket(wil)
            if not bk:
                continue
            key = "a%d" % int(vid)
            vd["v"][key] = {**vd["v"].get(key, {}), "n": nm, "s": "ayo", "r": bk, "w": wil}
            day[key] = [r["slots"], r["booked"], r["prime_slots"], r["prime_booked"], r["price_prime"], r["courts"]]
    if cs_res:
        day = {k: x for k, x in day.items() if not k.startswith("c")}
        for mitra, (v, r) in cs_res.items():
            if not r or r["slots"] <= 0:
                continue
            key = "c" + mitra
            vd["v"][key] = {**vd["v"].get(key, {}), "n": v["name"], "s": "cs", "r": v["region"], "w": v.get("city", "")}
            day[key] = [r["slots"], r["booked"], r["prime_slots"], r["prime_booked"], r["price_prime"], r["courts"]]
    vd["d"][date] = day
    keep = sorted(vd["d"])[-400:]
    vd["d"] = {d: vd["d"][d] for d in keep}
    return True

def rapikan_wilayah(vd):
    """Samakan label kota & wilayah di data lama (Courtside dulu pakai 'South Jakarta', wilayah dulu cuma 4)."""
    for m in vd["v"].values():
        if m.get("w") not in REG_OF and m["s"] == "cs":
            m["w"] = cs_kota("", m.get("w")) or m.get("w", "")
        m["r"] = bucket(m.get("w")) or "Lainnya"

def write_vd(vd):
    VD_PATH.write_text("{\"v\":" + json.dumps(vd["v"], ensure_ascii=False, separators=(",", ":")) + ",\n\"d\":{\n" +
                       ",\n".join(json.dumps(d) + ":" + json.dumps(x, separators=(",", ":")) for d, x in sorted(vd["d"].items())) +
                       "}}\n", encoding="utf-8")

def keys_for(V, src):
    if src == "ayo":
        return {k for k, m in V.items() if m["s"] == "ayo"}
    if src == "courtside":
        return {k for k, m in V.items() if m["s"] == "cs"}
    return {k for k, m in V.items() if m["s"] == "ayo" or not m.get("dup")}   # venue 2 sumber dihitung 1x

def per_venue(vd, dates):
    """Total per venue pada tanggal2 tertentu: s,b,ps,pb, harga prime (median harian), lapangan (modus)."""
    pv = {}
    for d in dates:
        for k, x in vd["d"].get(d, {}).items():
            e = pv.setdefault(k, {"s": 0, "b": 0, "ps": 0, "pb": 0, "n": 0, "hp": [], "lap": {}})
            e["s"] += x[0]; e["b"] += x[1]; e["ps"] += x[2]; e["pb"] += x[3]; e["n"] += 1
            if x[4]: e["hp"].append(x[4])
            e["lap"][x[5]] = e["lap"].get(x[5], 0) + 1
    for e in pv.values():
        e["hp_med"] = quant(e["hp"], .5) or 0
        e["lap_m"] = max(e["lap"].items(), key=lambda kv: (kv[1], kv[0]))[0] if e["lap"] else 0
    return pv

AKTIF_HARI = 14     # venue "aktif" = buka slot minimal sekali dalam 14 hari terakhir
MIN_HARI = 3        # minimal hari data supaya sebuah venue dipakai sebagai pembanding / peringkat

def aktif_keys(vd):
    ds = sorted(vd["d"])
    if not ds:
        return set()
    batas = (datetime.date.fromisoformat(ds[-1]) - datetime.timedelta(days=AKTIF_HARI - 1)).isoformat()
    return {k for d in ds if d >= batas for k in vd["d"][d]}

def pembanding(vd, pv, wil):
    """Venue AYO aktif di satu kota dengan minimal 3 hari data (dipakai skor & peringkat GOAT)."""
    A = aktif_keys(vd)
    return [k for k, v in vd["v"].items() if v["s"] == "ayo" and v.get("w") == wil and k in A
            and k in pv and pv[k]["ps"] and pv[k]["n"] >= MIN_HARI]

def pool(es):
    S = sum(e["s"] for e in es); B = sum(e["b"] for e in es)
    PS = sum(e["ps"] for e in es); PB = sum(e["pb"] for e in es)
    return S, B, PS, PB

def rekap(vd):
    V = vd["v"]; dates = sorted(vd["d"]); wd = [d for d in dates if is_weekday(d)]
    pv = per_venue(vd, wd); A = aktif_keys(vd)
    for k, e in pv.items():
        e["on"] = k in A
    on = lambda es: [e for e in es if e["on"]]
    out = {}
    for src in ("semua", "ayo", "courtside"):
        ks = keys_for(V, src); out[src] = {}
        for g, regs in GRUP.items():
            gk = {k for k in ks if V[k].get("r") in regs}
            es = [pv[k] for k in gk if k in pv]
            if not es:
                continue
            S, B, PS, PB = pool(es)
            days = sum(1 for d in wd if any(k in vd["d"][d] for k in gk))
            uk, tr = {}, {}
            for e in es:
                uk.setdefault(uk_label(e["lap_m"]), []).append(e)
                if e["hp_med"]:
                    tr.setdefault(tier_label(e["hp_med"]), []).append(e)
            ukuran = [{"ukuran": u, "venue": len(on(uk[u])), "occ_prime": pct1(pool(uk[u])[3], pool(uk[u])[2])}
                      for u in UK_ORDER if on(uk.get(u, []))]
            tier = []
            for t in TIER_ORDER:
                if on(tr.get(t, [])):
                    s, b, ps, pb = pool(tr[t])
                    tier.append({"tier": t, "venue": len(on(tr[t])), "lapangan": sum(e["lap_m"] for e in on(tr[t])),
                                 "occ": pct1(b, s), "occ_prime": pct1(pb, ps)})
            # per hari (Senin..Minggu) — semua tanggal, termasuk akhir pekan
            hari = []
            for i, hn in enumerate(HARI_ID):
                dd = [d for d in dates if datetime.date.fromisoformat(d).weekday() == i]
                s = b = ps = pb = n = 0
                for d in dd:
                    xs = [x for k, x in vd["d"][d].items() if k in gk]
                    if not xs:
                        continue
                    n += 1
                    s += sum(x[0] for x in xs); b += sum(x[1] for x in xs)
                    ps += sum(x[2] for x in xs); pb += sum(x[3] for x in xs)
                if n:
                    hari.append({"hari": hn, "occ": pct1(b, s), "occ_prime": pct1(pb, ps), "n": n})
            out[src][g] = {"venue": len(on(es)), "lapangan": sum(e["lap_m"] for e in on(es)),
                           "harga_prime": int((quant([e["hp_med"] for e in es if e["hp_med"]], .5) or 0) + .5),  # sama dengan Math.round di halaman
                           "occ": pct1(B, S), "occ_prime": pct1(PB, PS), "occ_nonprime": pct1(B - PB, S - PS),
                           "hari_data": days, "ukuran": ukuran, "tier": tier, "hari": hari}
    return out, pv

def goat_skor(vd, pv, today_rows):
    """GOAT vs venue AYO lain di wilayah administratifnya: median & batas 25% teratas (= artifact goat_skor)."""
    V = vd["v"]; out = []
    def m(e):
        return {"occ": pct1(e["b"], e["s"]), "occ_prime": pct1(e["pb"], e["ps"]),
                "occ_nonprime": pct1(e["b"] - e["pb"], e["s"] - e["ps"]), "harga_prime": e["hp_med"]}
    for vid, (pendek, wil, _) in GOAT_W.items():
        key = "a%d" % vid; g = pv.get(key)
        nm = GOAT_AYO[vid]
        if not g:
            out.append({"name": nm, "pendek": pendek, "ada": 0}); continue
        peers = [m(pv[k]) for k in pembanding(vd, pv, wil) if k != key]
        gm = m(g); rec = {"name": nm, "pendek": pendek, "ada": 1, "region": V[key]["r"],
                          "wilayah": WIL_LABEL.get(wil, wil), "n_peer": len(peers)}
        for f in ("occ", "occ_prime", "occ_nonprime", "harga_prime"):
            vals = [p[f] for p in peers]
            md, t25 = quant(vals, .5), quant(vals, .75)
            rec[f] = gm[f]
            rec[f + "_med"] = round(md, 1) if md is not None else None
            rec[f + "_top25"] = round(t25, 1) if t25 is not None else None
        t = next((r for r in today_rows if r.get("aid") == vid), None)
        rec["prime_hari_ini"] = t["occ_prime"] if t else None
        rec["occ_hari_ini"] = t["occ"] if t else None
        out.append(rec)
    return out

def goat_trend_vd(vd):
    """Okupansi prime harian GOAT vs pasar wilayahnya, hari kerja (= artifact goat_harian)."""
    V = vd["v"]; dates = [d for d in sorted(vd["d"]) if is_weekday(d)]
    gt = {"labels": [d[5:] for d in dates], "venues": {}}
    for vid, (pendek, _, pasar) in GOAT_W.items():
        kind, val = pasar.split(":", 1)
        mk = {k for k, v in V.items() if v["s"] == "ayo" and (v.get("w") == val if kind == "w" else v.get("r") == val)}
        g, mm = [], []
        for d in dates:
            day = vd["d"][d]; x = day.get("a%d" % vid)
            g.append(round(x[3] / x[2] * 100) if x and x[2] else None)
            ps = sum(day[k][2] for k in mk if k in day); pb = sum(day[k][3] for k in mk if k in day)
            mm.append(round(pb / ps * 100) if ps else None)
        reg = {"Bintaro": "Tangerang Selatan", "Cibis": "Jakarta Selatan", "Bandung": "Kota Bandung"}[pendek]
        gt["venues"][pendek] = {"region": reg, "g": g, "m": mm}
    return gt

def daily_vd(vd):
    """Ringkasan per tanggal dari data per venue: okupansi & prime per sumber dan per wilayah."""
    V = vd["v"]; K = {s: keys_for(V, s) for s in ("semua", "ayo", "courtside")}
    out = []
    for d in sorted(vd["d"]):
        day = vd["d"][d]
        def agg(keys):
            xs = [x for k, x in day.items() if k in keys]
            s = sum(x[0] for x in xs); b = sum(x[1] for x in xs)
            ps = sum(x[2] for x in xs); pb = sum(x[3] for x in xs)
            return (round(b / s * 100) if s else None), (round(pb / ps * 100) if ps else None), len(xs)
        rec = {"date": d, "hari": HARI_ID[datetime.date.fromisoformat(d).weekday()],
               "occ": {}, "prime": {}, "venue": {}, "occ_region": {}, "prime_region": {}, "goat": {}}
        for s, ks in K.items():
            o, p, n = agg(ks)
            rec["occ"][s] = o if n else None; rec["prime"][s] = p if n else None; rec["venue"][s] = n
        for rg in REGIONS:
            o, p, n = agg({k for k in K["semua"] if V[k].get("r") == rg})
            if n:
                rec["occ_region"][rg] = o; rec["prime_region"][rg] = p
        for vid in GOAT_AYO:
            x = day.get("a%d" % vid)
            rec["goat"][str(vid)] = round(x[1] / x[0] * 100) if x and x[0] else None
        out.append(rec)
    return out

# ---------- catatan kesehatan scrape (data/health.json) ----------
# Tiap run mencatat: berapa venue dicoba, berhasil diambil, gagal diambil (beda dengan "venue memang
# nggak buka slot"), dan nama venue yang gagal. Dipakai buat ngecek kualitas data, tidak tampil di halaman.
HEALTH_PATH = DATA / "health.json"

def health_src(raw, kind, master=None):
    if raw is None:
        return {"status": "gagal total"}
    if kind == "ayo":
        items = [(str(k), (master or {}).get(str(k), ["?"])[0], r) for k, r in raw.items()]
    else:
        items = [(k, v.get("name"), r) for k, (v, r) in raw.items() if not v.get("soon")]
    fail = [nm for _, nm, r in items if r is None]
    kosong = sum(1 for _, _, r in items if r is not None and r.get("slots", 0) == 0 and not r.get("no_booking"))
    nobook = sum(1 for _, _, r in items if r is not None and r.get("no_booking"))
    isi = sum(1 for _, _, r in items if r is not None and r.get("slots", 0) > 0)
    return {"dicoba": len(items), "berhasil": len(items) - len(fail), "gagal": len(fail),
            "tanpa_slot": kosong, "tanpa_halaman_booking": nobook, "punya_slot": isi,
            "persen_berhasil": round((len(items) - len(fail)) / len(items) * 100, 1) if items else 0,
            "venue_gagal": sorted(nm or "?" for nm in fail)[:50]}

def health_log(date, mode, ayo_raw, cs_res, master, note=None):
    try:
        h = load_json(HEALTH_PATH, [])
        now = datetime.datetime.now(WIB)
        e = {"tgl": date, "jam": now.strftime("%H.%M"), "mode": mode,
             "pemicu": os.environ.get("GITHUB_EVENT_NAME") or "laptop",
             "ayo": health_src(ayo_raw, "ayo", master), "courtside": health_src(cs_res, "cs")}
        if note:
            e["catatan"] = note
        h.append(e)
        HEALTH_PATH.write_text(json.dumps(h[-120:], ensure_ascii=False, indent=1), encoding="utf-8")
        print("Kesehatan: AYO %s, Courtside %s" % (
            e["ayo"].get("persen_berhasil", e["ayo"].get("status")),
            e["courtside"].get("persen_berhasil", e["courtside"].get("status"))))
    except Exception as ex:
        print("health.json gagal ditulis:", ex)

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
        cs_rows, cs_ok, cs_tot, cs_hours, cs_res = scrape_cs(date)
        if len(cs_rows) < 20:
            raise RuntimeError("Courtside rows terlalu sedikit")
        src_status["courtside"] = f"ok ({len(cs_rows)} venue)"
        (DATA / "last_cs.json").write_text(json.dumps(cs_rows, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        cs_rows = load_json(DATA / "last_cs.json", [])
        cs_hours = {}; cs_res = None
        src_status["courtside"] = f"GAGAL, pakai data lama ({e})"

    for r in (ayo_rows if ayo_raw is None else []) + (cs_rows if cs_res is None else []):   # data cadangan lama
        if r["source"] == "both":
            r["source"] = "ayo" if r.get("aid") else "courtside"
        if r.get("city") not in REG_OF:
            r["city"] = (master.get(str(r["aid"])) or ["", ""])[1] if r.get("aid") else cs_kota("", r.get("city")) or r.get("city", "")
        r["region"] = bucket(r["city"]) or "Lainnya"
    overlap = dedup(ayo_rows, cs_rows)

    # --- simpan data per venue hari ini (dipakai semua rekap "cara artifact") ---
    # Pengaman: data pagi itu acuannya. Kalau script jalan telat (>= 10.00 WIB) dan tanggal ini
    # sudah punya data, JANGAN ditimpa — slot yang sudah lewat bikin angkanya ngaco.
    late = now.hour >= 10 and date == now.date().isoformat()
    vd = load_json(VD_PATH, {"v": {}, "d": {}})
    wrote = vd_record(vd, date, ayo_raw, master, cs_res, overwrite=not late)
    if not wrote:
        print("Data %s sudah ada dari scrape pagi -> tidak ditimpa (jalan jam %02d.%02d WIB)." % (date, now.hour, now.minute))
    if cs_res:
        for c in cs_rows:
            m = vd["v"].get(c["key"])
            if m is not None:
                if c["source"] == "both": m["dup"] = 1
                else: m.pop("dup", None)
    rapikan_wilayah(vd)
    write_vd(vd)
    health_log(date, "pagi" if not late else "telat (tidak menimpa)", ayo_raw, cs_res, master)
    try:
        jd_record(date, ayo_raw, master, cs_res, cs_rows, overwrite=not late)
    except Exception as e:
        print("jam_days gagal disimpan:", e)
    try:
        jv_record(date, "pagi", ayo_raw, master, cs_res, overwrite=not late)
    except Exception as e:
        print("jam_venue gagal disimpan:", e)
    # booking 7 hari ke depan: cuma di run pagi yang sah (bukan run telat), dan kalau AYO hari ini berhasil
    if ayo_raw and not late and "--tanpa-depan" not in sys.argv:
        try:
            fw_record(date, scrape_forward(date, master), master)
        except Exception as e:
            print("Booking ke depan gagal:", e)
    rk, pv = rekap(vd)
    daily = daily_vd(vd)

    # daftar venue gabungan (both dihitung 1x: buang baris courtside yang 'both')
    all_rows = ayo_rows + [c for c in cs_rows if c["source"] != "both"]
    for r in all_rows:
        r["harga_prime"] = r["price_prime"]

    regions = REGIONS
    sources = {"semua": all_rows,
               "ayo": [r for r in all_rows if r["source"] in ("ayo", "both")],
               "courtside": [r for r in all_rows if r["source"] in ("courtside", "both")]}

    kpi = {k: summarize(v) for k, v in sources.items()}
    per_region = {rg: summarize([r for r in all_rows if r["region"] == rg]) for rg in regions}

    # ranking per wilayah: okupansi PRIME rata-rata hari kerja (min. 3 hari data)
    V = vd["v"]; ks_all = keys_for(V, "semua")
    src_of = {r.get("key"): r["source"] for r in all_rows if r.get("key")}
    rank = {}
    for rg in regions:
        cand = [(k, pv[k]) for k in ks_all if V[k].get("r") == rg and k in pv and pv[k]["n"] >= 3 and pv[k]["ps"]]
        cand.sort(key=lambda kv: (kv[1]["pb"] / kv[1]["ps"], kv[1]["ps"]), reverse=True)
        rank[rg] = [{"name": V[k]["n"], "src": src_of.get(k, "ayo" if k[0] == "a" else "courtside"),
                     "occ": round(e["pb"] / e["ps"] * 100), "goat": 1 if k in ("a859", "a3255", "a2513") else 0,
                     "harga": int(e["hp_med"] + .5)} for k, e in cand[:15]]

    # GOAT vs wilayahnya (= artifact goat_skor) + peringkat prime di wilayah administratif
    goat = goat_skor(vd, pv, ayo_rows)
    for gc in goat:
        if not gc.get("ada"):
            continue
        wil = GOAT_W[next(v for v, nm in GOAT_AYO.items() if nm == gc["name"])][1]
        grp = [(k, pv[k]) for k in pembanding(vd, pv, wil)]
        grp.sort(key=lambda kv: kv[1]["pb"] / kv[1]["ps"], reverse=True)
        gk = "a%d" % next(v for v, nm in GOAT_AYO.items() if nm == gc["name"])
        gc["pos"] = next((i + 1 for i, (k, _) in enumerate(grp) if k == gk), None); gc["dari"] = len(grp)

    # --- histori harian (diturunkan dari data per venue) ---
    (DATA / "history.json").write_text(json.dumps(daily, ensure_ascii=False), encoding="utf-8")
    trend = [{"date": h["date"][5:], "occ": h["occ"]["semua"], "ayo": h["occ"]["ayo"],
              "courtside": h["occ"].get("courtside"), "prime": h["prime"]["semua"]} for h in daily[-90:]]

    # perubahan terbaru: vs minggu lalu (hari sama, -7)
    cur_rec = next((h for h in daily if h["date"] == date), daily[-1] if daily else None)
    prev = None
    if cur_rec:
        pd = (datetime.date.fromisoformat(cur_rec["date"]) - datetime.timedelta(days=7)).isoformat()
        prev = next((h for h in daily if h["date"] == pd), None)
    perubahan = None
    if prev:
        perubahan = {"ada": 1, "tanggal": prev["date"][5:], "now_tgl": cur_rec["date"][5:],
                     "occ_now": cur_rec["occ"]["semua"], "occ_prev": prev["occ"]["semua"],
                     "prime_now": cur_rec["prime"]["semua"], "prime_prev": prev["prime"]["semua"],
                     "ayo_now": cur_rec["occ"]["ayo"], "ayo_prev": prev["occ"]["ayo"],
                     "cs_now": cur_rec["occ"]["courtside"], "cs_prev": prev["occ"]["courtside"]}

    # tabel semua venue: hari ini + rata-rata hari kerja (seluruh periode)
    def avg_of(k, f):
        e = pv.get(k)
        if not e: return None
        return round(e["b"] / e["s"] * 100) if f == "o" and e["s"] else (round(e["pb"] / e["ps"] * 100) if f == "p" and e["ps"] else None)
    venue_table = sorted([{"name": r["name"], "key": r.get("key"), "region": r["region"], "city": r.get("city", ""), "src": r["source"],
                           "courts": r["courts"], "occ": r["occ"], "occ_prime": r["occ_prime"],
                           "o_avg": avg_of(r.get("key"), "o"), "p_avg": avg_of(r.get("key"), "p"),
                           "hari": pv[r["key"]]["n"] if r.get("key") in pv else 0,
                           "harga_prime": r["price_prime"], "harga_siang": r["price_siang"],
                           "goat": r["is_goat"]} for r in all_rows],
                         key=lambda r: (r["region"], -(r["p_avg"] if r["p_avg"] is not None else -1)))

    # --- grafik GOAT vs pasar harian (= artifact goat_harian, hari kerja) ---
    goat_trend = goat_trend_vd(vd)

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

    # --- histori ringkas utk filter periode di dashboard ---
    hist_out = [{"date": h["date"], "hari": h["hari"], "occ": h["occ"], "prime": h["prime"],
                 "occ_region": h["occ_region"], "prime_region": h["prime_region"], "goat": h["goat"]} for h in daily]

    # --- meta: mulai riset + hari yang hilang ---
    dts = [h["date"] for h in daily]
    cs_start = next((h["date"] for h in daily if h["venue"].get("courtside")), None)
    d0 = datetime.date.fromisoformat(dts[0]); d1 = datetime.date.fromisoformat(dts[-1])
    have = set(dts); miss = []; cur = d0
    while cur <= d1:
        if cur.isoformat() not in have:
            miss.append(cur.isoformat())
        cur += datetime.timedelta(days=1)
    wd_n = sum(1 for d in dts if is_weekday(d))
    meta = {"ayo_start": dts[0], "cs_start": cs_start, "hari_data": len(dts), "hari_kerja": wd_n,
            "rentang_hari": (d1 - d0).days + 1, "hari_hilang": len(miss), "tgl_hilang": miss,
            "data_tgl": dts[-1], "telat": 1 if (late and not wrote) else 0}

    # --- status venue Courtside: coming soon (tanda dari Courtside) & terdaftar tanpa jadwal ---
    cs_status = None
    if cs_res:
        soon = sorted({v["name"] for v, r in cs_res.values() if v.get("soon")})
        kosong = sorted({v["name"] for v, r in cs_res.values() if not v.get("soon") and r is not None and r["slots"] == 0})
        cs_status = {"soon": soon, "kosong": kosong, "terdaftar": len(cs_res)}

    # --- status venue AYO: coming soon / indikasi tutup / pantau ---
    vhist = update_venue_hist(ayo_raw, master, date)
    status = compute_status(vhist)

    BULAN = ["", "Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
             "Agustus", "September", "Oktober", "November", "Desember"]
    return {
        "updated": "%d %s %d, %02d.%02d WIB" % (now.day, BULAN[now.month], now.year, now.hour, now.minute),
        "date": date,
        "cron_wib": "05.10",
        "src_status": src_status,
        "kpi": kpi, "per_region": per_region, "rank": rank, "rekap": rk,
        "goat": goat, "trend": trend, "perubahan": perubahan, "goat_trend": goat_trend,
        "status": status, "cs_status": cs_status, "jam": jam,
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

# ---------- update sore: tambah okupansi PRIME hari-H yang lebih lengkap ----------
# Snapshot pagi belum nangkep booking yang masuk siang/sore. Jam 15.10 WIB slot prime (17-21) belum
# lewat, jadi bisa dicek ulang. Hasilnya disimpan TERPISAH (kolom 7-8 di venue_days); semua rekap
# "cara artifact" tetap pakai data pagi supaya tetap sebanding.

def build_sore(date):
    now = datetime.datetime.now(WIB)
    vd = load_json(VD_PATH, {"v": {}, "d": {}})
    if date not in vd["d"]:
        return None                      # belum ada data pagi -> jalankan update biasa
    if now.hour >= 17 and date == now.date().isoformat():
        print("Jam %02d.%02d WIB: slot prime sudah mulai lewat -> update sore dilewati." % (now.hour, now.minute))
        return False
    master = load_json(BASE / "ayo_venues.json", {})
    try:
        _, _, _, ayo_raw = scrape_ayo(date, master)
    except Exception as e:
        print("AYO gagal:", e); ayo_raw = {}
    try:
        _, _, _, _, cs_res = scrape_cs(date)
    except Exception as e:
        print("Courtside gagal:", e); cs_res = {}
    got = {}
    for vid, r in (ayo_raw or {}).items():
        if r and r.get("prime_slots"):
            got["a%d" % int(vid)] = (r["prime_slots"], r["prime_booked"])
    for mitra, (v, r) in (cs_res or {}).items():
        if r and r.get("prime_slots"):
            got["c" + mitra] = (r["prime_slots"], r["prime_booked"])
    health_log(date, "sore", ayo_raw or None, cs_res or None, master)
    day = vd["d"][date]; n = 0
    for k, x in day.items():
        if k in got:
            day[k] = x[:6] + [got[k][0], got[k][1]]; n += 1
    if n < 100:
        print("Update sore cuma dapat %d venue -> tidak disimpan." % n)
        return False
    write_vd(vd)
    try:
        jv_record(date, "sore", ayo_raw, master, cs_res)
    except Exception as e:
        print("jam_venue sore gagal disimpan:", e)
    # ringkasan sore utk dashboard (venue yang punya data pagi DAN sore)
    V = vd["v"]; out = {"tgl": date, "jam": "%02d.%02d" % (now.hour, now.minute), "venue": n,
                        "prime": {}, "prime_pagi": {}, "region": {}}
    def agg(keys):
        xs = [x for k, x in day.items() if k in keys and len(x) >= 8 and x[6]]
        ps = sum(x[6] for x in xs); pb = sum(x[7] for x in xs)
        qs = sum(x[2] for x in xs); qb = sum(x[3] for x in xs)
        return (round(pb / ps * 100) if ps else None), (round(qb / qs * 100) if qs else None)
    for s_ in ("semua", "ayo", "courtside"):
        out["prime"][s_], out["prime_pagi"][s_] = agg(keys_for(V, s_))
    for rg in REGIONS:
        a, b = agg({k for k in keys_for(V, "semua") if V[k].get("r") == rg})
        if a is not None:
            out["region"][rg] = [a, b]
    idx = BASE / "index.html"; html = idx.read_text(encoding="utf-8")
    D = json.loads(re.search(r"const D=(\{.*?\});", html, re.S).group(1))
    D["sore"] = out
    for r in D.get("venues", []):
        x = day.get(r.get("key") or "")
        r["p_sore"] = round(x[7] / x[6] * 100) if x and len(x) >= 8 and x[6] else None
    inject(D)
    print("Update sore %s: %d venue, prime pagi %s%% -> sore %s%%" % (date, n, out["prime_pagi"]["semua"], out["prime"]["semua"]))
    return True

def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    date = args[0] if args else datetime.datetime.now(WIB).date().isoformat()
    now = datetime.datetime.now(WIB)
    auto = not args and "--paksa" not in sys.argv
    # run cadangan pagi (06.10): kalau data pagi hari ini sudah ada, nggak usah scrape ulang
    if auto and 6 <= now.hour < 12 and date in load_json(VD_PATH, {"d": {}})["d"]:
        print("Data pagi %s sudah ada -> run cadangan dilewati." % date)
        return
    if "--sore" in sys.argv or (auto and now.hour >= 12):
        print("Update sore", date, "...")
        res = build_sore(date)
        if res is not None:
            return
        print("Belum ada data pagi %s -> jalankan update biasa." % date)
    print("Scrape", date, "...")
    data = build_data(date)
    print("Sumber:", data["src_status"])
    print("Venue: AYO=%d, Courtside=%d, dua-duanya=%d, total=%d" %
          (data["counts"]["ayo"], data["counts"]["courtside"], data["counts"]["both"], data["counts"]["total"]))
    if inject(data):
        print("index.html diperbarui:", data["updated"])

if __name__ == "__main__":
    main()
