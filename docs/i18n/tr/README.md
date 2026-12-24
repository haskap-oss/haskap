<p align="center">
  <img src="../../../assets/haskap-oss.png" alt="Haskap logo" width="112">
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
  <a href="../id/README.md">Bahasa Indonesia</a> ·
  <a href="../ru/README.md">Русский</a> ·
  <b>Türkçe</b> ·
  <a href="../vi/README.md">Tiếng Việt</a> ·
  <a href="../pl/README.md">Polski</a>
</p>

<p align="center">
  Bu, <a href="../../../README.md">İngilizce aslının</a> bir çevirisidir; ikisi arasında fark olduğunda İngilizce sürüm geçerlidir.
</p>

<p align="center">
  Açık kaynak bir yazılım fabrikası: en iyi açık kaynak yapay zekâ projeleri, her biri işin en iyi
  yaptığı kısmında kullanılır ve fikrinizden birleştirilmiş bir pull request'e kadar tek bir işlem
  hattında birbirine bağlanır. Kendi bilgisayarınızda değiştirilmeden çalışır; her biri aynı
  denetimler altında: korumalı alan, sizin harcama sınırınız ve siz onaylayana kadar hiçbir şeyin
  saklanmaması.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alfa.** Haskap Linux ve macOS'ta çalışır. Hatalar ve değişiklikler bekleyin.

## Ne yapar

Yazılımı iyi yapmak birçok adım gerektirir: fikri şekillendirmek, planlamak, kodu yazmak, test
etmek, güvenlik sorunları için taramak, gözden geçirmek ve yayımlamak. Hepsi bir arada araçlar bu
adımların bazılarını iyi yapar, gerisini ise üstünkörü. Haskap her adımı tam o adım için yapılmış,
çok sayıda kişinin zaten kullandığı ve sınadığı bir açık kaynak projeye verir ve bunları bir
konuşmadan çalıştırdığınız tek bir işlem hattında birbirine bağlar.

- **Bir şey çalışmadan önce konuşun.** Bir konuşma başlatın ve fikri önce sınamak için ajanları @
  ile anın: Eleştirmen, **Red team**, **Assumption auditor**, **Novelty analyst** ve İnceleyen
  ya da kendi yaptığınız ajanlar. Siz söyleyene kadar hiçbir şey başlamaz
  ([Ajanlar](../../guides/agents.md)).
- **Katalogdan kurulan bir plan.** Ne istediğinizi anlatın. Haskap neye ihtiyacı olduğunu sorar ve
  115 katalog öğesinden bir iş akışı önerir: kodlama ajanları (OpenCode, Codex, OpenHands, Aider
  ve daha fazlası), güvenlik tarayıcıları (Trivy, Gitleaks, OSV-Scanner, Opengrep), araştırma,
  belgeleme ve medya araçları ile beceri paketleri. Her biri bir sürüme sabitlenir ve yazarlarının
  yaptığı haliyle çalıştırılır ([Katalog öğeleri](../../guides/entries.md)).
- **Fikirden birleştirilmiş pull request'e.** Bir çalıştırma değişikliği yapar, testleri çalıştırır,
  kontrol eder ve başka bir aileden bir modele inceletir. Siz onaylarsınız, Haskap pull request'i
  açar ve siz birleştirene kadar kontrollerini ve incelemelerini takip eder. Başarısız bir kontrol
  **Düzelt** seçeneği sunar ([İş akışları](../../guides/workflows.md)).
- **Her araç için aynı denetimler.** Her öğe kendi korumalı alanında, sizin bağlantılarınızla, tek
  bir harcama sınırı içinde çalışır; riskli komutları kontrol edilir ve ürettikleri de kontrol
  edilir. Siz onaylayana kadar hiçbir şey saklanmaz ([Güvenlik](security.md)).
- **Kendi ajanlarınız ve iş akışlarınız.** Sık yaptığınız bir iş için Haskap'tan bir ajan yapmasını
  isteyin ya da beğendiğiniz bir iş akışını kaydedin. Ajanlarınızı herhangi bir konuşmada @ ile
  anın, adım olarak kullanın ve paylaşmak için ajanları ve iş akışlarını dışa ya da içe aktarın.
- **Modelleriniz, makineleriniz.** Bir Claude, ChatGPT, GitHub Copilot, Kimi veya GLM planı, bir API
  anahtarı, OpenRouter ya da yerel bir model kullanın ([Model
  sağlayıcıları](../../models/providers.md)). Bu bilgisayarda, üzerindeki bir VM'de ya da
  eklediğiniz başka bir makinede çalıştırın ([Makineler](../../guides/machines.md)).
- **Herkes bir proje ekleyebilir.** Katalog pull request'lerle büyür: öğe olarak eklenen bir açık
  kaynak proje korumalı alanı, sınırları, model bağlantılarını ve iş akışlarını hemen alır ([Katkıda
  bulunma](CONTRIBUTING.md)).

## Kurulum

Linux'ta çekirdek 6.12 veya üstüyle x86-64 gerekir. ARM64 kaynaktan çalışır ama uçtan uca
doğrulanmamıştır. Mac uygulaması için bkz. [macOS](../../install/macos.md). Yerel Windows
desteği deneyseldir ve Docker, WSL ya da sanal makine gerektirmez; bkz. [Windows](../../install/windows.md).

### Masaüstü uygulaması (.deb)

`.deb` dosyasını [Releases](https://github.com/haskap-oss/haskap/releases) sayfasından indirin, ardından:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Ya da paketi kaynak kodun bir kopyasından `make deb` ile kendiniz derleyin; bkz. [Paketleri derleme](../../install/desktop-app.md#build-the-packages).

Uygulama menünüzden **Haskap OSS**'yi açın. İlk başlatmada bu bilgisayarı kontrol eder ve
hangi boyutun yükleneceğini sorar (**Light**, **Medium** veya **Full**); siz seçene kadar hiçbir şey
yüklenmez. Ardından Haskap'ı açar. Kaldırmak için: `sudo apt remove haskap-desktop`.

[Kurulum boyutları](../../install/sizes.md), her boyuttaki girdileri ve her birinin kapladığı disk alanını listeler.

### Mac uygulaması

Mac uygulaması sanal makine olmadan, yerel olarak çalışır. Onu
[Releases](https://github.com/haskap-oss/haskap/releases) sayfasından indirin, ardından ilk açılış, bir Mac'te neyin
çalıştığı ve çalıştırmaların nasıl kısıtlandığı için [macOS](../../install/macos.md) sayfasını okuyun.

### Kaynaktan

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` eksik olanları yükler, her indirmeyi sabitlenmiş karma değerine göre kontrol eder ve
Haskap'ı tarayıcınızda açar. Bir kurulumu sürdürmek veya onarmak için istediğiniz zaman yeniden
çalıştırın. `./setup.sh --required-only` katalog öğelerini atlar,
`./setup.sh status` neyin yüklü olduğunu gösterir. Ayrıntılar: [Başlarken](../../install/getting-started.md).

## İlk başlatma

1. **Bu bilgisayarda başlat**'a basın: hesap gerekmez. Haskap'ı başka bir cihazdan açmak için daha sonra
   **Ayarlar, Erişim ve cihazlar** bölümünden oturum açma ekleyin ([Erişim](../../install/access.md)).
2. **Ayarlar, Modeller**'den bir model bağlayın.
3. Yeni bir konuşmada ne istediğinizi anlatın.

## Onay modları

Haskap, bir şey saklanmadan önce bir çalıştırmanın ürettiğini kontrol eder. Onay modu, size sormadan ne kadarını yapacağını belirler. Gönder düğmesinin yanındaki çipten seçin; varsayılan **Sor**'dur.

| | **Sor** | **Kontroller geçerse** | **Tam otomatik** |
|---|---|---|---|
| Bir çalıştırmanın ürettiğini saklamak | size sorar | tüm kontroller geçtiyse saklar, yoksa sorar | saklar ve kontrollerin ne bulduğunu söyler |
| Bir çalıştırmanın planını o çalışırken değiştirmek | size sorar | size sorar | değiştirir ve konuşmada söyler |
| Bir çalıştırmanın harcama sınırını ya da planının kaç kez değişebileceğini yükseltmek | size sorar | size sorar | kalanı buna değerse yükseltir ve söyler |
| GitHub'a gönderme | size sorar | size sorar | size sorar |
| **Çok yüksek** riskli bir eylem: bir şey yayımlayan, ödeme yapan veya geri alınamayan eylem | size sorar | size sorar | size sorar |

Her modda hedef ve sondaki kontroller olduğu gibi kalır, API anahtarları için günlük harcama sınırınız da geçerlidir. Yeni bir mod, kontrolleri o andan sonra biten her çalıştırmaya uygulanır ([Haskap bir çalıştırmayı nasıl yönetir](../../guides/workflows.md#haskap-drives-the-run)).

## Belgeler

- [Başlarken](../../install/getting-started.md)
- [Katalog öğeleri](../../guides/entries.md)
- [Model sağlayıcıları](../../models/providers.md) ve [sağlayıcı kuralları](../../models/providers-policy.md)
- [Faturalama ve sınırlar](../../models/billing-and-limits.md)
- [Güvenlik](security.md)
- [macOS](../../install/macos.md)
- [Windows (deneysel)](../../install/windows.md)
- [Sorun giderme](../../install/troubleshooting.md)
- [Tüm belgeler](../../README.md)

## Özgür ve özgür olmayan

Haskap ve bu depodaki `nonfree_upstream/` dışındaki her şey açık kaynaktır.
Lisansı özgür olmayan öğeler (örneğin yalnızca ticari olmayan kullanım için olanlar)
`nonfree_upstream/` içinde kendi lisanslarıyla bulunur ve Haskap bir plan bunlardan birini kullanmadan önce sorar.
Haskap'taki hiçbir şey bunları gerektirmez. Bkz. [Özgür ve özgür olmayan öğeler](../../guides/entries.md#free-and-non-free-entries)
ve [Uyumluluk](../../reference/compliance.md).

Lisans: Apache-2.0 ([LICENSE](../../../LICENSE)). [Üçüncü taraf bildirimleri](../../../THIRD_PARTY_NOTICES.md).

## Katkıda bulunma

Yardım etmek mi istiyorsunuz? Önce [Haskap'a katkıda bulunma](CONTRIBUTING.md) belgesini okuyun: Haskap'ın ne olduğunu ve her değişikliğin uyduğu kuralları anlatır.
