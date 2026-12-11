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
  Popüler açık kaynak yapay zekâ ajanları ve iş akışları, kendi Linux veya Mac bilgisayarınızda değiştirilmeden çalışır;
  her biri aynı denetimler altında: kendi korumalı alanı, sizin harcama sınırınız ve siz onaylayana kadar
  hiçbir şeyin saklanmaması.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alfa.** Haskap Linux ve macOS'ta çalışır. Hatalar ve değişiklikler bekleyin.

## Ne yapar

- **Açık kaynak projelerden oluşan bir katalog.** Kodlama ajanları, araştırma araçları, güvenlik tarayıcıları,
  beceri paketleri ve daha fazlası; her biri bir sürüme sabitlenir ve yazarlarının yaptığı haliyle çalıştırılır
  ([Katalog öğeleri](../../guides/entries.md)).
- **Tek bir konuşma.** Ne istediğinizi anlatın. Haskap neye ihtiyacı olduğunu sorar, yüklü olanları
  kullanarak bir plan önerir ve siz Çalıştırmayı başlat'a bastığınızda onu çalıştırır.
- **Her öğe için aynı denetimler.** Her çalıştırma korumalı alanda yürür, sizin bağlantılarınızı kullanır,
  harcama sınırınızın içinde kalır, riskli komutları kontrol edilir ve ürettikleri kontrol edilir.
  Herhangi bir şey saklanmadan önce sonucu siz onaylarsınız ([Güvenlik](security.md)).
- **Kendi ajanlarınız ve iş akışlarınız.** Sık yaptığınız bir iş için Haskap'tan bir ajan yapmasını isteyin,
  sonra onu herhangi bir konuşmada @ ile anın veya bir iş akışında adım olarak kullanın
  ([Ajanlar](../../guides/agents.md), [İş akışları](../../guides/workflows.md)).
- **Modelleriniz.** Bir Claude, ChatGPT, Kimi veya GLM planını, GitHub Copilot'ı (deneysel), OpenRouter'ı, bir
  API anahtarını ya da Ollama veya llama.cpp gibi yerel bir model sunucusunu Ayarlar, Modeller'den bağlayın
  ([Model sağlayıcıları](../../models/providers.md)).
- **Çalıştırma yerleri.** Bir adımı bu bilgisayarda, üzerindeki bir Linux VM'de ya da Ayarlar, Makineler'den
  eklediğiniz başka bir bilgisayarda veya sunucuda çalıştırın; hepsinde aynı denetimler geçerlidir
  ([Makineler](../../guides/machines.md)).
- **Ekipler.** Bir konuşmayı güvendiğiniz kişilerle paylaşın, herkes kendi Haskap'inde; ev sahibinin Haskap'i
  planı tutar ve çalıştırır ([Ekipler](../../guides/crews.md)).
- **Diğer cihazlarınızdan.** Haskap'i telefonunuzdan veya başka bir bilgisayardan, evde ya da Tailscale gibi
  bir VPN üzerinden açın; iş bu bilgisayarda çalışmaya devam eder ([Uzaktan erişim](../../install/remote.md)).
- **Her sayfada yardım.** **?** düğmesi, Haskap hakkındaki soruları Haskap'in kendi belgelerinden yanıtlar
  ([Yardım asistanı](../../guides/help-assistant.md)). Haskap'in sayfaları 16 dildedir.

## Kurulum

Linux'ta çekirdek 6.12 veya üstüyle x86-64 gerekir. ARM64 kaynaktan çalışır ama uçtan uca
doğrulanmamıştır. Mac uygulaması için bkz. [macOS](../../install/macos.md). Yerel Windows
desteği deneyseldir ve isteğe bağlı olarak açılır; bkz. [Windows](../../install/windows.md).

### Masaüstü uygulaması (.deb)

`.deb` dosyasını [Releases](https://github.com/haskap-oss/haskap/releases) sayfasından indirin, ardından:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Uygulama menünüzden **Haskap OSS**'yi açın. İlk başlatmada bu bilgisayarı kontrol eder ve
hangi boyutun yükleneceğini sorar (**Light**, **Medium** veya **Full**); siz seçene kadar hiçbir şey
yüklenmez. Ardından sahibi kurmanızı ister. Kaldırmak için: `sudo apt remove haskap-desktop`.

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
`./setup.sh check` neyin yüklü olduğunu gösterir. Ayrıntılar: [Başlarken](../../install/getting-started.md).

## İlk başlatma

1. Sahip olun: Gmail adresiniz, bir Haskap parolası, bir Gmail uygulama parolası, ardından
   Haskap'ın size e-postayla gönderdiği kod ([Oturum açma](../../install/access.md)).
2. **Ayarlar, Modeller**'den bir model bağlayın.
3. Yeni bir konuşmada ne istediğinizi anlatın.

## Belgeler

- [Başlarken](../../install/getting-started.md)
- [Katalog öğeleri](../../guides/entries.md)
- [Ajanlar](../../guides/agents.md) ve [iş akışları](../../guides/workflows.md)
- [Makineler](../../guides/machines.md) ve [ekipler](../../guides/crews.md)
- [Uzaktan erişim](../../install/remote.md)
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
ve [Uyumluluk](../../../COMPLIANCE.md).

Lisans: Apache-2.0 ([LICENSE](../../../LICENSE)). [Üçüncü taraf bildirimleri](../../../THIRD_PARTY_NOTICES.md).
