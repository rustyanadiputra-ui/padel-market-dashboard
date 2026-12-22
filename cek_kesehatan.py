"""Cek kualitas run terakhir (data/health.json). Keluar dengan kode 1 kalau ada masalah,
supaya GitHub Actions menandai run gagal dan mengirim email ke pemilik repo.
Batas: tiap sumber minimal 90% venue berhasil diambil, dan tidak boleh gagal total."""
import datetime, json, pathlib, sys

BATAS = 90.0
p = pathlib.Path(__file__).parent / "data" / "health.json"
h = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
if not h:
    print("Belum ada catatan kesehatan (run ini mungkin dilewati)."); sys.exit(0)
e = h[-1]
now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7)))
try:
    t = datetime.datetime.strptime(e["tgl"] + " " + e["jam"], "%Y-%m-%d %H.%M").replace(tzinfo=now.tzinfo)
    if (now - t).total_seconds() > 3 * 3600:
        print("Catatan terakhir bukan dari run ini (run ini dilewati) -> tidak dicek."); sys.exit(0)
except (KeyError, ValueError):
    pass
masalah = []
for src in ("ayo", "courtside"):
    s = e.get(src) or {}
    if s.get("status") == "gagal total":
        masalah.append(f"{src}: gagal total")
    elif s.get("persen_berhasil", 100) < BATAS:
        masalah.append(f"{src}: cuma {s['persen_berhasil']}% venue berhasil ({s.get('gagal')} gagal)")
    if s.get("dicoba") and s.get("tanpa_halaman_booking", 0) > s["dicoba"] * 0.1:
        masalah.append(f"{src}: {s['tanpa_halaman_booking']} venue tanpa halaman booking (alamat API mungkin berubah)")
print(f"Run {e.get('tgl')} {e.get('jam')} ({e.get('mode')}):",
      {k: (e.get(k) or {}).get('persen_berhasil', (e.get(k) or {}).get('status')) for k in ('ayo', 'courtside')})
if masalah:
    print("MASALAH DATA:", "; ".join(masalah)); sys.exit(1)
print("Data sehat.")
