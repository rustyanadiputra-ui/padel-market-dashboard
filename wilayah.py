"""Pengelompokan wilayah & kota (AYO + Courtside) untuk filter dashboard.

Tingkat 1 = wilayah (REGIONS), tingkat 2 = kota/kabupaten dengan ejaan AYO ("Kota Surabaya", "Kab Sleman",
"Jakarta Selatan", "Tangsel" = Kota Tangerang Selatan)."""
import re

ANGGOTA = {
    "Jakarta": ["Jakarta Selatan", "Jakarta Barat", "Jakarta Utara", "Jakarta Timur", "Jakarta Pusat"],
    "Tangsel": ["Tangsel", "Kota Tangerang", "Kab Tangerang"],
    "Bandung": ["Kota Bandung", "Kab Bandung", "Kab Bandung Barat", "Kota Cimahi"],
    "Bogor-Depok-Bekasi": ["Kota Bogor", "Kab Bogor", "Kota Depok", "Kota Bekasi", "Kab Bekasi"],
    "Jabar & Banten lain": ["Kab Cianjur", "Kab Cirebon", "Kota Cirebon", "Kab Garut", "Kab Karawang", "Kab Kuningan",
        "Kab Pangandaran", "Kab Purwakarta", "Kab Subang", "Kab Sukabumi", "Kota Sukabumi", "Kab Sumedang",
        "Kab Indramayu", "Kab Majalengka", "Kota Tasikmalaya", "Kab Tasikmalaya", "Kab Ciamis", "Kota Banjar",
        "Kota Cilegon", "Kota Serang", "Kab Serang", "Kab Lebak", "Kab Pandeglang"],
    "Jateng & DIY": ["Kab Banjarnegara", "Kab Bantul", "Kab Banyumas", "Kab Batang", "Kab Blora", "Kab Boyolali",
        "Kab Cilacap", "Kab Gunungkidul", "Kab Jepara", "Kab Karanganyar", "Kab Klaten", "Kab Kudus", "Kab Magelang",
        "Kab Pati", "Kab Purbalingga", "Kab Purworejo", "Kab Sleman", "Kab Sragen", "Kab Sukoharjo", "Kab Tegal",
        "Kota Magelang", "Kota Pekalongan", "Kota Salatiga", "Kota Semarang", "Kab Semarang", "Kota Surakarta",
        "Kota Tegal", "Kota Yogyakarta"],
    "Jawa Timur": ["Kab Banyuwangi", "Kab Blitar", "Kab Gresik", "Kab Jember", "Kab Jombang", "Kab Kediri",
        "Kab Lamongan", "Kab Malang", "Kab Mojokerto", "Kab Nganjuk", "Kab Pasuruan", "Kab Sidoarjo",
        "Kab Tulungagung", "Kota Batu", "Kota Blitar", "Kota Kediri", "Kota Madiun", "Kota Malang", "Kota Mojokerto",
        "Kota Pasuruan", "Kota Probolinggo", "Kota Surabaya"],
    "Bali & Nusa Tenggara": ["Kab Badung", "Kab Gianyar", "Kab Tabanan", "Kab Buleleng", "Kota Denpasar",
        "Kab Lombok Barat", "Kab Lombok Tengah", "Kota Mataram", "Kota Kupang"],
    "Sumatera": ["Kab Aceh Besar", "Kab Bangka Tengah", "Kab Belitung", "Kab Deli Serdang", "Kab Merangin",
        "Kota Banda Aceh", "Kota Bandar Lampung", "Kota Batam", "Kota Bengkulu", "Kota Bukittinggi", "Kota Dumai",
        "Kota Jambi", "Kota Lubuk Linggau", "Kota Medan", "Kota Metro", "Kota Padang", "Kota Palembang",
        "Kota Pangkal Pinang", "Kota Payakumbuh", "Kota Pekanbaru", "Kota Prabumulih", "Kota Sungai Penuh",
        "Kota Tanjung Pinang"],
    "Kalimantan": ["Kab Banjar", "Kab Barito Kuala", "Kab Barito Utara", "Kab Berau", "Kab Ketapang",
        "Kab Kotawaringin Barat", "Kab Kotawaringin Timur", "Kab Kubu Raya", "Kab Kutai Kartanegara",
        "Kab Kutai Timur", "Kab Tanah Bumbu", "Kab Tanah Laut", "Kab Tapin", "Kota Balikpapan", "Kota Banjarbaru",
        "Kota Banjarmasin", "Kota Bontang", "Kota Palangkaraya", "Kota Pontianak", "Kota Samarinda",
        "Kota Singkawang", "Kota Tarakan"],
    "Sulawesi & Timur": ["Kab Bone", "Kab Gowa", "Kab Halmahera Utara", "Kab Kolaka", "Kab Luwu Timur", "Kab Mamuju",
        "Kab Maros", "Kab Merauke", "Kab Mimika", "Kab Minahasa Utara", "Kab Pinrang", "Kab Soppeng",
        "Kab Toli-toli", "Kab Wajo", "Kota Bitung", "Kota Gorontalo", "Kota Jayapura", "Kota Kendari",
        "Kota Kotamobagu", "Kota Makassar", "Kota Manado", "Kota Palopo", "Kota Palu", "Kota Sorong",
        "Kota Ternate", "Kota Tomohon", "Kota Ambon"],
}
UTAMA = ("Jakarta", "Tangsel", "Bandung")          # 3 wilayah riset awal (dipantau sejak Oktober)
REGIONS = list(ANGGOTA) + ["Lainnya"]              # Lainnya = cadangan kalau kotanya belum dikenal
REG_OF = {k: r for r, ks in ANGGOTA.items() for k in ks}


def bucket(kota):
    """Kota/kabupaten -> wilayah. Kosong -> ''."""
    if not kota:
        return ""
    return REG_OF.get(kota, "Lainnya")


# ---- Courtside: kota dibaca dari alamat dulu, kalau nggak ada baru dari kolom city ----
_SING = {"jaksel": "jakarta selatan", "jakbar": "jakarta barat", "jaktim": "jakarta timur", "jakut": "jakarta utara",
         "jakpus": "jakarta pusat", "south jakarta": "jakarta selatan", "west jakarta": "jakarta barat",
         "east jakarta": "jakarta timur", "north jakarta": "jakarta utara", "central jakarta": "jakarta pusat",
         "south tangerang": "tangerang selatan", "tangsel": "tangerang selatan", "kota bks": "kota bekasi",
         "banjar baru": "banjarbaru", "kota ciamis": "kabupaten ciamis", "west bandung regency": "kabupaten bandung barat"}
_CITY = {"bandung": "Kota Bandung", "depok": "Kota Depok", "tangerang": "Kota Tangerang", "bekasi": "Kota Bekasi",
         "bogor": "Kota Bogor", "tasikmalaya": "Kota Tasikmalaya", "garut": "Kab Garut", "batam": "Kota Batam",
         "medan": "Kota Medan", "karawang": "Kab Karawang", "ciamis": "Kab Ciamis", "banjar": "Kota Banjar",
         "pangandaran": "Kab Pangandaran", "cilegon": "Kota Cilegon", "palembang": "Kota Palembang",
         "jambi": "Kota Jambi", "bali": "Kota Denpasar", "bangka": "Kab Bangka Tengah", "cibubur": "Kota Bekasi",
         "central kalimantan": "Kab Kotawaringin Barat", "south kalimantan": "Kota Banjarbaru",
         "nusa tenggara barat": "Kab Lombok Barat"}


def _rapi(t):
    t = re.sub(r"\s+", " ", (t or "").lower().replace("kab.", "kabupaten ").replace("kab ", "kabupaten "))
    t = re.sub(r"\b([a-z]+) regency\b", r"kabupaten \1", t.replace("west bandung regency", "kabupaten bandung barat"))
    t = re.sub(r"\b([a-z]+) city\b", r"kota \1", t)
    for a, b in _SING.items():
        t = re.sub(r"\b%s\b" % a, b, t)
    return re.sub(r"\s+", " ", t)


_POLA = []
for _k in REG_OF:
    if _k == "Tangsel":
        _POLA.append((r"\btangerang selatan\b", _k))
    elif _k.startswith("Jakarta "):
        _POLA.append((r"\b%s\b" % _k.lower(), _k))
    else:
        _j, _n = _k.split(" ", 1)
        _POLA.append((r"\b%s %s\b" % ("kota" if _j == "Kota" else "kabupaten", re.escape(_n.lower())), _k))
_POLA.sort(key=lambda x: -len(x[0]))


def cs_kota(alamat, city):
    t = _rapi(alamat)
    hit = []
    for pola, k in _POLA:
        for m in re.finditer(pola, t):
            if not any(a <= m.start() and m.end() <= b for a, b, _ in hit):   # yang lebih panjang menang
                hit.append((m.start(), m.end(), k))
    if hit:
        return max(hit)[2]                          # kota ditulis paling belakang di alamat
    if "kota wisata" in t:                          # perumahan Kota Wisata Cibubur = Gunung Putri
        return "Kab Bogor"
    if "merangin" in t:
        return "Kab Merangin"
    c = _rapi(city).strip()
    if city in REG_OF:
        return city
    for pola, k in _POLA:
        if re.fullmatch(pola, c):
            return k
    return _CITY.get(c, "")
