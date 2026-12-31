<h1 align="center">Berkontribusi ke Haskap</h1>

<p align="center">
  <a href="../../../.github/CONTRIBUTING.md">English</a> ·
  <a href="../zh-CN/CONTRIBUTING.md">简体中文</a> ·
  <a href="../es/CONTRIBUTING.md">Español</a> ·
  <a href="../hi/CONTRIBUTING.md">हिन्दी</a> ·
  <a href="../pt-BR/CONTRIBUTING.md">Português (Brasil)</a> ·
  <a href="../fr/CONTRIBUTING.md">Français</a> ·
  <a href="../ja/CONTRIBUTING.md">日本語</a> ·
  <a href="../ko/CONTRIBUTING.md">한국어</a> ·
  <a href="../de/CONTRIBUTING.md">Deutsch</a> ·
  <a href="../he/CONTRIBUTING.md">עברית</a> ·
  <a href="../ar/CONTRIBUTING.md">العربية</a> ·
  <b>Bahasa Indonesia</b> ·
  <a href="../ru/CONTRIBUTING.md">Русский</a> ·
  <a href="../tr/CONTRIBUTING.md">Türkçe</a> ·
  <a href="../vi/CONTRIBUTING.md">Tiếng Việt</a> ·
  <a href="../pl/CONTRIBUTING.md">Polski</a>
</p>

<p align="center">
  Ini adalah terjemahan dari <a href="../../../.github/CONTRIBUTING.md">versi asli berbahasa Inggris</a>; jika keduanya berbeda, versi bahasa Inggris yang berlaku.
</p>

Terima kasih sudah mampir. Haskap masih di tahap awal, dan bantuan sekecil apa pun benar-benar
berarti: laporan bug, perbaikan, terjemahan, pekerjaan di versi Mac atau Windows, entri katalog
baru, atau fitur yang Anda harapkan ada. Halaman ini menjelaskan Haskap ingin menjadi apa, cara
menjalankannya, dan apa yang kami perhatikan dalam sebuah pull request.

## Apa yang sedang kami bangun

Membangun perangkat lunak butuh banyak langkah: membentuk ide, merencanakan, menulis kode, menguji,
pemeriksaan keamanan, peninjauan, dan merilis. Banyak proyek open source mengerjakan salah satu
langkah itu dengan sangat baik. Haskap menyatukan mereka. Setiap langkah diserahkan ke proyek yang
paling jago mengerjakannya, proyek-proyek itu dirangkai menjadi satu pipeline, dan semuanya
dijalankan dari sebuah percakapan, dengan model Anda sendiri dan di mesin Anda sendiri.

Haskap tidak berusaha menggantikan proyek-proyek itu atau membuat ulang apa yang mereka kerjakan.
Haskap adalah lapisan di sekelilingnya: sandbox, batas pengeluaran, koneksi model, alur kerja, dan
langkah persetujuan di akhir. Saat sebuah pekerjaan butuh jenis alat baru, jawabannya biasanya
entri katalog baru, bukan kode baru di dalam Haskap yang mengerjakan tugas itu sendiri.

## Janji yang menjadi dasar semua hal lain

Setiap proyek di katalog harus bekerja persis seperti tanpa Haskap: setiap fitur, mode, dan agen
yang didukung, di setiap koneksi model dan di setiap tempat ia bisa berjalan. Kalau ada sesuatu
yang bisa dilakukan proyek hulu tetapi tidak berfungsi di Haskap, itu bug di adaptornya. Tolong
perbaiki atau laporkan, jangan dicatat sebagai keterbatasan. Sebelum mengerjakan sebuah entri,
baca proyek hulunya dengan saksama (README, dokumentasi, konfigurasi, dan opsi baris perintahnya),
supaya Anda tahu semua yang seharusnya bisa dilakukannya. Kalau sebuah fitur butuh sesuatu yang
harus disediakan orang itu sendiri, seperti akun miliknya atau persetujuan atas sebuah lisensi,
Haskap akan memintanya. Fitur itu tidak dibuang.

Dari situ muncul beberapa aturan:

- Kode hulu tidak pernah diubah. Setiap entri menjalankan kode sumber hulu pada commit yang
  di-pin, diperiksa lewat hash-nya. Haskap mengubah apa yang ada di sekitar proyek, bukan
  proyeknya.
- Semuanya di-pin dan tidak ada yang memperbarui dirinya sendiri. Rilis hulu yang lebih baru masuk
  sebagai pin baru, dengan adaptornya diperiksa ulang dan tesnya dijalankan lagi.
- Kunci dan akun selalu datang dari orang itu sendiri, melalui sistem akun Haskap. Jangan pernah
  menanamkan kunci uji coba atau kredensial bawaan dari proyek hulu.
- Setiap entri mendapat kontrol yang sama: sandbox, batas pengeluaran dan permintaan, pemeriksaan
  perintah berisiko, pemeriksaan atas apa yang dibuatnya, dan persetujuan. Adaptor hanya berbeda
  dalam cara menerapkannya.
- Keamanan ditegakkan oleh sistem, bukan oleh kepercayaan. Kalau sandbox atau pemeriksaan tidak bisa
  disiapkan, eksekusi tidak dimulai, dan tidak ada yang diam-diam beralih ke sesuatu yang lebih
  lemah. Haskap tidak pernah butuh hak admin untuk keperluannya sendiri.

Kami juga sangat peduli dengan rasanya memakai Haskap. Orang harus bisa mengatakan apa yang mereka
mau, memilih dari pilihan yang sederhana, dan memahami apa yang sedang terjadi, tanpa membaca file
konfigurasi atau membuka terminal.

## Persiapan

Anda memerlukan Linux di x86-64 dengan kernel 6.12 atau yang lebih baru. macOS juga bisa, tetapi
sebagian besar pengembangan dilakukan di sisi Linux.

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` memasang apa yang belum ada dan memeriksa setiap unduhan terhadap hash yang di-pin. Anda
bisa menjalankannya lagi kapan saja untuk melanjutkan atau memperbaiki instalasi. Skrip ini juga
membangun bagian Haskap yang ditulis dalam Rust (`harness/platform/`), dengan Rust Anda sendiri, atau dengan
versi yang di-pin yang diunduhnya kalau Rust belum ada atau terlalu lama. Setelah mengubah kode Rust
itu, jalankan lagi.

Untuk mencoba antarmukanya tanpa kunci apa pun, jalankan `make demo-empty`. Perintah ini menjalankan
aplikasi sungguhan dengan agen berskrip dan pengganti lokal, jadi tidak ada yang memanggil model
atau keluar dari komputer Anda.

Tes dijalankan lewat `scripts/run_tests.py`. Jalankan tes untuk bagian yang Anda ubah, misalnya:

```bash
.venv/bin/python scripts/run_tests.py -n 4 tests/ui/test_projects_ui.py
```

Seluruh rangkaian tes harus lulus sebelum apa pun di-merge. Ukurannya besar, jadi Anda tidak perlu
menjalankan semuanya selama bekerja.

## Cara membantu

**Bug.** Buka issue dengan formulir laporan bug. Ceritakan apa yang Anda lakukan, apa yang Anda
harapkan, dan apa yang terjadi, ditambah OS Anda dan cara Anda memasang Haskap. Perbaikan sangat
disambut, dan perbaikan kecil adalah cara yang bagus untuk mengenal kodenya.

**Mac dan Windows.** Linux didahulukan, lalu macOS, lalu Windows, dan masing-masing harus memenuhi
janji yang sama sebelum kami menyebutnya selesai. Kalau Anda memakai Mac atau PC Windows, menguji
dan memperbaiki hal-hal di sana termasuk pekerjaan paling berguna saat ini.
[TO-DO.md](../../../TO-DO.md) berisi daftar hal yang masih terbuka.

**Terjemahan.** Aplikasi ini tersedia dalam 15 bahasa, dan setiap teks di dalamnya diterjemahkan ke
semua bahasa itu, di `harness/ui/words/<code>.json` (beberapa teks juga punya versi Mac). Kalau Anda
mengubah atau menambah teks di aplikasi, teks itu juga perlu diterjemahkan. Penutur asli yang
memeriksa terjemahan yang sudah ada akan sangat membantu. Dokumentasi tetap berbahasa Inggris,
kecuali README, halaman keamanan, dan panduan ini, yang diterjemahkan di bawah `docs/i18n/`.
Perubahan pada salah satunya perlu dilakukan juga di ke-15 terjemahannya.

**Entri katalog.** Setiap entri adalah proyek hulu yang di-pin di `catalog_upstream/<id>/` ditambah
adaptor di `adapters/<id>_adapter/`.
[Bagaimana sebuah entri dibangun](../../guides/entries.md#how-an-entry-is-built) menjelaskan
bagian-bagiannya satu per satu. Lihat adaptor yang sudah ada untuk jenis proyek yang mirip sebelum
Anda memulai yang baru. Entri baru masuk ke instalasi Full; tim Haskap meninjau entri mana yang layak mendapat tempat di Light atau Medium ([Ukuran instalasi](../../install/sizes.md)).

**Fitur.** Untuk apa pun yang lebih besar dari sebuah perbaikan, tolong buka issue dulu, supaya
kita bisa membahas bagaimana hal itu cocok sebelum Anda menghabiskan waktu untuknya.

Fitur baru Haskap sendiri hadir sebagai salah satu [Eksperimen](../../guides/experiments.md): tersembunyi, rutenya ditolak, sampai orang itu memasang Eksperimen, dan baru keluar dari sana ketika tim Haskap memutuskan fitur itu siap. Entri katalog baru atau yang diperbarui, serta perbaikan, tidak masuk ke sana. [AGENTS.md](../../../AGENTS.md) menjelaskan caranya, untuk Anda dan agen coding Anda.

## Bagaimana sebuah proyek masuk ke katalog

Menambahkan proyek open source, atau memindahkannya ke rilis yang lebih baru, selalu melewati
langkah yang sama:

1. **Baca semuanya.** README, dokumentasi, konfigurasi, opsi baris perintah, plugin, konektor, dan
   tambahan opsionalnya, supaya Anda tahu semua yang bisa dilakukannya.
2. **Periksa lisensinya.** Lisensi bebas masuk ke katalog utama. Lisensi yang tidak bebas, tetapi
   tetap mengizinkan proyek itu disebarkan ulang, masuk ke area non-free, seperti yang dilakukan
   Debian. Ketentuan yang melarang penyebaran ulang, atau pemakaian bersama alat lain, membuatnya
   tidak bisa masuk.
3. **Pin tanpa diubah.** Impor proyek itu pada commit yang di-pin dengan
   `scripts/upstream_import.py` (tag rilis kalau ada). Hanya catatannya, beserta hash pohonnya,
   yang di-commit. Semua yang dipasangnya juga di-pin lewat hash, dengan pembaruan otomatis dan
   telemetri dimatikan.
4. **Buat setiap fitur berfungsi.** Pasang apa yang dibutuhkan setiap fitur. Setiap layanan yang
   bisa dipakainya (login GitHub, Sentry, Notion, penyedia gambar atau suara) mendapat akun di
   `adapters/<id>_adapter/accounts.yaml`, dicantumkan di bawah `accounts:` pada manifes beserta
   kegunaannya. Orang itu menghubungkannya sekali di Penyiapan entri, dan eksekusi memakainya sejak
   itu. Konektor yang di-hosting dideklarasikan di `pack.remote_mcp`, dengan OAuth di browser orang
   itu kalau layanannya memakai OAuth. Hermes Agent dan Knowledge Work Data adalah contoh yang
   bagus. Jangan pernah menandai fitur sebagai tidak tersedia karena butuh akun. Hanya hambatan
   nyata, misalnya ketentuan vendor yang melarangnya, yang menjadi pemberitahuan di katalog, beserta
   alasannya.
5. **Beri kontrol Haskap.** Proyek itu berjalan di sandbox dengan batas, pemeriksaan perintah,
   pemeriksaan hasil, dan persetujuan yang sama seperti entri lain. Di tempat Haskap mengerjakan
   sesuatu sendiri (membuka pull request setelah Anda setujui, rilis yang lebih baru sebagai pin
   baru), itu menggantikan cara entri itu sendiri melakukannya.
6. **Buat mudah ditemukan.** Tambahkan barisnya ke panduan katalog, skill dan baris
   "People ask for this when" (orang memintanya ketika) miliknya ke pencarian alat
   (`scripts/tool_search_skills.py`, `scripts/tool_search_lines.py`), bintang, ukuran, dan
   pemberitahuan pihak ketiganya, serta teks katalognya dalam ke-15 bahasa.
7. **Uji.** Tambahkan tes offline untuknya, dan jalankan secara langsung (`scripts/live_entry.py`)
   kalau proyek itu memakai model, sambil mencatat jumlah permintaan yang dipakainya di manifesnya.

[Fungsi lengkap](../../guides/entries.md#full-functionality)
dan [Bagaimana sebuah entri dibangun](../../guides/entries.md#how-an-entry-is-built)
membahas setiap bagiannya secara rinci.

## Menulis perubahan

- Tambahkan atau perbarui tes untuk apa yang Anda ubah.
- Kalau perubahan Anda menyisakan kode yang tidak lagi dipakai apa pun, hapus saja. "Tidak dipakai"
  berarti tidak ada hal yang bisa dijangkau seseorang saat ini (aplikasi, baris perintah, alur
  kerja bawaan, perintah yang dijalankan agen) yang pada akhirnya memanggilnya.
- Haskap belum punya rilis stabil, jadi tidak ada kode migrasi atau kompatibilitas untuk data yang
  hanya ada selama pengembangan. Ubah formatnya secara langsung.
- Setiap file diawali komentar header singkat (path-nya, untuk apa file itu, dan apa yang
  memakainya), dan setiap fungsi punya komentar di atasnya. Ikuti gaya file-file di sekitarnya.
- Sebagian backend Haskap adalah pustaka Rust, `harness/platform/shared/native/`. Pustaka ini tidak punya salinan
  Python: bagian lain Haskap dan setiap adapter mengimpor modul Python di depannya (misalnya
  `harness/entries/kinds.py`). Adapter ditulis dalam Python.
- Program Rust di `harness/platform/` mencerminkan kode Python yang tetap ada sebagai cadangannya. Kalau Anda
  mengubah salah satunya, ubah juga yang lain. Tes pembanding
  (`tests/entries/test_exec_guard_rust.py` dan `tests/entries/test_native_helpers.py`) memeriksa
  bahwa keduanya masih berperilaku sama.
- Di antarmuka, tulislah untuk orang yang memakainya, dengan kata-kata sederhana. Sidebar bisa
  berada di sisi mana saja, jadi apa pun yang melayang di sudut harus diletakkan di sisi yang
  berlawanan dengannya. Bahasa Arab dan Ibrani membalik tata letak, jadi periksa juga perubahan
  Anda di salah satunya.
- Jangan pernah meng-commit kredensial atau data pribadi.

## Mengirim pull request

Batasi setiap pull request pada satu perubahan. Di deskripsinya, jelaskan apa yang berbeda bagi
orang yang memakai Haskap dan bagaimana Anda mengujinya, termasuk apa yang tidak bisa Anda uji,
seperti OS lain atau akun yang tidak Anda punya. Template pull request berisi daftar periksa
singkat berdasarkan halaman ini.

Pesan commit di repo ini berupa satu kalimat sederhana yang menjelaskan apa yang sekarang dilakukan
Haskap. Lihat `git log` untuk contohnya.

Kalau Anda menemukan masalah keamanan, tolong jangan unggah di issue publik. Laporkan secara
pribadi melalui security advisories GitHub untuk repositori ini.

Dengan berkontribusi, Anda setuju bahwa karya Anda dilisensikan di bawah Apache-2.0, seperti bagian
Haskap lainnya ([LICENSE](../../../LICENSE)).
