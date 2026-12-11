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
  Agen dan alur kerja AI open source yang populer, dijalankan tanpa diubah di komputer Linux atau Mac Anda sendiri,
  masing-masing dengan kontrol yang sama: sandbox-nya sendiri, batas pengeluaran Anda, dan tidak ada yang disimpan
  sampai Anda menyetujuinya.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alpha.** Haskap berjalan di Linux dan macOS. Bersiaplah menemui bug dan perubahan.

## Apa yang dilakukannya

- **Katalog proyek open source.** Agen coding, alat riset, pemindai keamanan,
  paket skill, dan lainnya, masing-masing ditetapkan ke satu versi dan dijalankan persis seperti yang dibuat penulisnya
  ([Entri katalog](../../guides/entries.md)).
- **Satu percakapan.** Jelaskan apa yang Anda inginkan. Haskap menanyakan apa yang dibutuhkannya, mengajukan rencana
  menggunakan apa yang sudah terinstal, dan menjalankannya saat Anda menekan Start run (Mulai eksekusi).
- **Kontrol yang sama untuk setiap entri.** Setiap eksekusi berjalan dalam sandbox, menggunakan koneksi Anda,
  tetap dalam batas pengeluaran Anda, perintah berisikonya diperiksa, dan apa yang dibuatnya
  diperiksa. Anda menyetujui hasilnya sebelum apa pun disimpan ([Keamanan](security.md)).
- **Agen dan alur kerja Anda sendiri.** Minta Haskap membuat agen untuk pekerjaan yang sering Anda lakukan,
  lalu @mention agen itu di percakapan mana pun atau gunakan sebagai langkah dalam alur kerja
  ([Agen](../../guides/agents.md), [Alur kerja](../../guides/workflows.md)).
- **Model Anda.** Hubungkan paket Claude, ChatGPT, Kimi, atau GLM, GitHub Copilot (eksperimental), OpenRouter,
  kunci API, atau server model lokal seperti Ollama atau llama.cpp di Settings, Models (Setelan, Model)
  ([Penyedia model](../../models/providers.md)).
- **Tempat menjalankan.** Jalankan satu langkah di komputer ini, di VM Linux di dalamnya, atau di komputer
  atau server lain yang Anda tambahkan di Settings, Machines (Setelan, Mesin), semuanya dengan kontrol yang
  sama ([Mesin](../../guides/machines.md)).
- **Kru.** Bagikan percakapan dengan orang yang Anda percaya, masing-masing di Haskap miliknya; Haskap milik
  tuan rumah menyimpan rencana dan menjalankannya ([Kru](../../guides/crews.md)).
- **Dari perangkat Anda yang lain.** Buka Haskap dari ponsel atau komputer lain, di rumah atau melalui VPN
  seperti Tailscale; pekerjaan tetap berjalan di komputer ini ([Akses jarak jauh](../../install/remote.md)).
- **Bantuan di setiap halaman.** Tombol **?** menjawab pertanyaan tentang Haskap dari dokumentasinya sendiri
  ([Asisten bantuan](../../guides/help-assistant.md)). Halaman Haskap tersedia dalam 16 bahasa.

## Instalasi

Di Linux Anda memerlukan x86-64 dengan kernel 6.12 atau yang lebih baru. ARM64 berfungsi dari kode sumber, tetapi belum
diverifikasi secara menyeluruh. Untuk aplikasi Mac, lihat [macOS](../../install/macos.md). Dukungan Windows native
masih eksperimental dan harus diaktifkan sendiri; lihat [Windows](../../install/windows.md).

### Aplikasi desktop (.deb)

Unduh `.deb` dari [Releases](https://github.com/haskap-oss/haskap/releases), lalu:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Buka **Haskap OSS** dari menu aplikasi Anda. Saat pertama kali dimulai, aplikasi ini memeriksa komputer ini dan
menanyakan ukuran yang akan diinstal (**Light**, **Medium**, atau **Full**); tidak ada yang diinstal sampai Anda
memilih. Kemudian aplikasi meminta Anda menyiapkan pemilik. Untuk menghapusnya: `sudo apt remove haskap-desktop`.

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
`./setup.sh check` menampilkan apa yang sudah terinstal. Detail: [Memulai](../../install/getting-started.md).

## Mulai pertama

1. Jadilah pemilik: alamat Gmail Anda, sandi Haskap, sandi aplikasi Gmail, lalu
   kode yang dikirim Haskap ke email Anda ([Masuk](../../install/access.md)).
2. Hubungkan model di **Settings, Models** (Setelan, Model).
3. Jelaskan apa yang Anda inginkan di percakapan baru.

## Dokumentasi

- [Memulai](../../install/getting-started.md)
- [Entri katalog](../../guides/entries.md)
- [Agen](../../guides/agents.md) dan [alur kerja](../../guides/workflows.md)
- [Mesin](../../guides/machines.md) dan [kru](../../guides/crews.md)
- [Akses jarak jauh](../../install/remote.md)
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
dan [Kepatuhan](../../../COMPLIANCE.md).

Lisensi: Apache-2.0 ([LICENSE](../../../LICENSE)). [Pemberitahuan pihak ketiga](../../../THIRD_PARTY_NOTICES.md).
