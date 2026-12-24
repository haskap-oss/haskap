<p align="center">
  <img src="../../../assets/haskap-oss.png" alt="Logo Haskap" width="112">
</p>

<h1 align="center">Haskap</h1>

<p align="center">
  <a href="../../../README.md">English</a> ·
  <a href="../zh-CN/README.md">简体中文</a> ·
  <a href="../es/README.md">Español</a> ·
  <a href="../hi/README.md">हिन्दी</a> ·
  <a href="../pt-BR/README.md">Português (Brasil)</a> ·
  <a href="../fr/README.md">Français</a> ·
  <a href="../ja/README.md">日本語</a> ·
  <a href="../ko/README.md">한국어</a> ·
  <a href="../de/README.md">Deutsch</a> ·
  <a href="../he/README.md">עברית</a> ·
  <a href="../ar/README.md">العربية</a> ·
  <b>Bahasa Indonesia</b> ·
  <a href="../ru/README.md">Русский</a> ·
  <a href="../tr/README.md">Türkçe</a> ·
  <a href="../vi/README.md">Tiếng Việt</a> ·
  <a href="../pl/README.md">Polski</a>
</p>

<p align="center">
  Ini adalah terjemahan dari <a href="../../../README.md">versi asli berbahasa Inggris</a>; jika keduanya berbeda, versi bahasa Inggris yang berlaku.
</p>

<p align="center">
  Pabrik perangkat lunak open source: proyek AI open source terbaik, masing-masing dipakai untuk
  bagian pekerjaan yang paling dikuasainya, dirangkai menjadi satu pipeline dari ide Anda hingga
  pull request yang di-merge. Dijalankan tanpa diubah di komputer Anda sendiri, masing-masing dengan
  kontrol yang sama: sandbox, batas pengeluaran Anda, dan tidak ada yang disimpan sampai Anda
  menyetujuinya.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alpha.** Haskap berjalan di Linux dan macOS. Bersiaplah menemui bug dan perubahan.

## Apa yang dilakukannya

Membangun perangkat lunak dengan baik butuh banyak langkah: membentuk ide, merencanakan, menulis
kode, mengujinya, memindainya untuk mencari masalah keamanan, meninjaunya, dan merilisnya. Alat
serba ada mengerjakan sebagian langkah itu dengan baik dan sisanya hanya sekadarnya. Haskap
menyerahkan setiap langkah kepada proyek open source yang dibuat persis untuk langkah itu, yang
sudah dipakai dan diuji banyak orang, lalu merangkainya menjadi satu pipeline yang Anda jalankan
dari sebuah percakapan.

- **Bahas dulu sebelum apa pun berjalan.** Mulai percakapan dan @mention agen untuk menguji ide
  terlebih dahulu: Critic, **Red team**, **Assumption auditor**, **Novelty analyst**, dan
  Reviewer, atau agen yang Anda buat sendiri. Tidak ada yang dimulai sampai Anda memintanya
  ([Agen](../../guides/agents.md)).
- **Rencana yang disusun dari katalog.** Jelaskan apa yang Anda inginkan. Haskap menanyakan apa yang
  dibutuhkannya dan mengajukan alur kerja dari 113 entri katalog: agen coding (OpenCode, Codex,
  OpenHands, Aider, dan lainnya), pemindai keamanan (Trivy, Gitleaks, OSV-Scanner, Opengrep), alat
  riset, dokumentasi, dan media, serta paket skill. Masing-masing ditetapkan ke satu versi dan
  dijalankan persis seperti yang dibuat penulisnya ([Entri katalog](../../guides/entries.md)).
- **Dari ide hingga pull request yang di-merge.** Sebuah eksekusi membangun perubahan, menjalankan
  tes, memeriksanya, dan meminta model dari keluarga lain untuk meninjaunya. Anda menyetujuinya,
  lalu Haskap membuka pull request dan mengikuti pemeriksaan serta tinjauannya sampai Anda melakukan
  merge. Pemeriksaan yang gagal menawarkan **Perbaiki** ([Alur kerja](../../guides/workflows.md)).
- **Kontrol yang sama untuk setiap alat.** Setiap entri berjalan dalam sandbox-nya sendiri, memakai
  koneksi Anda, dalam satu batas pengeluaran, dengan perintah berisiko diperiksa dan apa yang
  dibuatnya juga diperiksa. Tidak ada yang disimpan sampai Anda menyetujuinya
  ([Keamanan](security.md)).
- **Agen dan alur kerja Anda sendiri.** Minta Haskap membuat agen untuk pekerjaan yang sering Anda
  lakukan, atau simpan alur kerja yang Anda sukai. @mention agen Anda di percakapan mana pun,
  gunakan sebagai langkah, serta ekspor atau impor agen dan alur kerja untuk membagikannya.
- **Model Anda, mesin Anda.** Gunakan paket Claude, ChatGPT, GitHub Copilot, Kimi, atau GLM, kunci
  API, OpenRouter, atau model lokal ([Penyedia model](../../models/providers.md)). Jalankan di
  komputer ini, di VM di dalamnya, atau di mesin lain yang Anda tambahkan
  ([Mesin](../../guides/machines.md)).
- **Siapa pun bisa menambahkan proyek.** Katalog bertambah lewat pull request: proyek open source
  yang ditambahkan sebagai entri langsung mendapatkan sandbox, batas, koneksi model, dan alur kerja
  ([Berkontribusi](CONTRIBUTING.md)).

## Instalasi

Di Linux Anda memerlukan x86-64 dengan kernel 6.12 atau yang lebih baru. ARM64 berfungsi dari kode sumber, tetapi belum
diverifikasi secara menyeluruh. Untuk aplikasi Mac, lihat [macOS](../../install/macos.md). Dukungan Windows native
masih eksperimental, tanpa Docker, WSL, maupun mesin virtual; lihat [Windows](../../install/windows.md).

### Aplikasi desktop (.deb)

Unduh `.deb` dari [Releases](https://github.com/haskap-oss/haskap/releases), lalu:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Atau bangun sendiri paketnya dari salinan kode sumber dengan `make deb`; lihat [Membangun paket](../../install/desktop-app.md#build-the-packages).

Buka **Haskap OSS** dari menu aplikasi Anda. Saat pertama kali dimulai, aplikasi ini memeriksa komputer ini dan
menanyakan ukuran yang akan diinstal (**Light**, **Medium**, atau **Full**); tidak ada yang diinstal sampai Anda
memilih. Kemudian aplikasi membuka Haskap. Untuk menghapusnya: `sudo apt remove haskap-desktop`.

[Ukuran instalasi](../../install/sizes.md) mencantumkan entri di setiap ukuran dan ruang disk yang dipakai masing-masing.

### Aplikasi Mac

Aplikasi Mac berjalan secara native, tanpa mesin virtual. Unduh dari
[Releases](https://github.com/haskap-oss/haskap/releases), lalu baca [macOS](../../install/macos.md)
untuk pembukaan pertama, apa yang berjalan di Mac, dan bagaimana eksekusi dikurung.

### Dari kode sumber

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` menginstal apa yang belum ada, memeriksa setiap unduhan terhadap hash yang ditetapkan, dan
membuka Haskap di browser Anda. Jalankan lagi kapan saja untuk melanjutkan atau memperbaiki
instalasi. `./setup.sh --required-only` melewati entri katalog, dan
`./setup.sh status` menampilkan apa yang sudah terinstal. Detail: [Memulai](../../install/getting-started.md).

## Mulai pertama

1. Tekan **Mulai di komputer ini**: tidak perlu akun. Untuk membuka Haskap dari perangkat lain, tambahkan
   proses masuk nanti di **Setelan, Akses & perangkat** ([Akses](../../install/access.md)).
2. Hubungkan model di **Settings, Models** (Setelan, Model).
3. Jelaskan apa yang Anda inginkan di percakapan baru.

## Mode persetujuan

Haskap memeriksa apa yang dibuat sebuah eksekusi sebelum ada yang disimpan. Mode persetujuan menentukan seberapa banyak yang dilakukannya tanpa bertanya kepada Anda. Pilih dari chip di samping tombol kirim; **Tanya** adalah bawaannya.

| | **Tanya** | **Lolos pemeriksaan** | **Otomatis penuh** |
|---|---|---|---|
| Menyimpan apa yang dibuat eksekusi | bertanya kepada Anda | menyimpannya jika semua pemeriksaan lolos, jika tidak bertanya | menyimpannya dan memberi tahu Anda apa yang ditemukan pemeriksaan |
| Mengubah rencana eksekusi saat sedang berjalan | bertanya kepada Anda | bertanya kepada Anda | mengubahnya dan mengatakannya di percakapan |
| Menaikkan batas pengeluaran eksekusi atau berapa kali rencananya boleh berubah | bertanya kepada Anda | bertanya kepada Anda | menaikkannya bila sisanya sepadan, dan mengatakannya |
| Push ke GitHub | bertanya kepada Anda | bertanya kepada Anda | bertanya kepada Anda |
| Tindakan dengan risiko **Sangat tinggi**: tindakan yang memposting, membayar, atau tidak dapat dibatalkan | bertanya kepada Anda | bertanya kepada Anda | bertanya kepada Anda |

Dalam setiap mode, tujuan dan pemeriksaan di akhir tetap seperti semula, dan batas pengeluaran harian Anda untuk kunci API tetap berlaku. Mode baru berlaku untuk setiap eksekusi yang pemeriksaannya selesai sejak saat itu ([Cara Haskap mengarahkan eksekusi](../../guides/workflows.md#haskap-drives-the-run)).

## Dokumentasi

- [Memulai](../../install/getting-started.md)
- [Entri katalog](../../guides/entries.md)
- [Penyedia model](../../models/providers.md) dan [aturan penyedia](../../models/providers-policy.md)
- [Penagihan dan batas](../../models/billing-and-limits.md)
- [Keamanan](security.md)
- [macOS](../../install/macos.md)
- [Windows (eksperimental)](../../install/windows.md)
- [Pemecahan masalah](../../install/troubleshooting.md)
- [Semua dokumentasi](../../README.md)

## Bebas dan tidak bebas

Haskap, dan semua isi repositori ini di luar `nonfree_upstream/`, adalah open source.
Entri yang lisensinya tidak bebas (misalnya hanya untuk penggunaan nonkomersial) berada di
`nonfree_upstream/` dengan lisensinya masing-masing, dan Haskap bertanya sebelum sebuah rencana menggunakannya.
Tidak ada bagian Haskap yang memerlukannya. Lihat [Entri bebas dan tidak bebas](../../guides/entries.md#free-and-non-free-entries)
dan [Kepatuhan](../../reference/compliance.md).

Lisensi: Apache-2.0 ([LICENSE](../../../LICENSE)). [Pemberitahuan pihak ketiga](../../../THIRD_PARTY_NOTICES.md).

## Berkontribusi

Ingin membantu? Baca dulu [Berkontribusi ke Haskap](CONTRIBUTING.md): isinya menjelaskan apa itu Haskap dan aturan yang diikuti setiap perubahan.
