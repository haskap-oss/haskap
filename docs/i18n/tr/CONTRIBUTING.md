<h1 align="center">Haskap'a katkıda bulunma</h1>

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
  <a href="../id/CONTRIBUTING.md">Bahasa Indonesia</a> ·
  <a href="../ru/CONTRIBUTING.md">Русский</a> ·
  <b>Türkçe</b> ·
  <a href="../vi/CONTRIBUTING.md">Tiếng Việt</a> ·
  <a href="../pl/CONTRIBUTING.md">Polski</a>
</p>

<p align="center">
  Bu, <a href="../../../.github/CONTRIBUTING.md">İngilizce aslının</a> bir çevirisidir; ikisi arasında fark olduğunda İngilizce sürüm geçerlidir.
</p>

Göz attığınız için teşekkürler. Haskap henüz yolun başında ve büyük küçük her yardım gerçekten fark
yaratıyor: bir hata bildirimi, bir düzeltme, bir çeviri, Mac ya da Windows sürümleri üzerinde
çalışmak, yeni bir katalog öğesi ya da olmasını istediğiniz bir özellik. Bu sayfa Haskap'ın ne olmaya
çalıştığını, onu nasıl çalıştıracağınızı ve bir pull request'te nelere baktığımızı anlatıyor.

## Ne inşa ediyoruz

Yazılım yapmak birçok adım gerektirir: fikri şekillendirmek, planlamak, kodu yazmak, test etmek,
güvenlik kontrolleri, inceleme ve yayımlama. Pek çok açık kaynak proje bu adımlardan birini
gerçekten iyi yapar. Haskap bunları bir araya getirir. Her adım onu en iyi yapan projeye gider,
projeler tek bir işlem hattında birbirine bağlanır ve her şey bir konuşmadan, kendi modellerinizle
ve kendi makinelerinizde çalışır.

Haskap bu projelerin yerini almaya ya da yaptıklarını yeniden yazmaya çalışmaz. Onların etrafındaki
katmandır: korumalı alan, harcama sınırı, model bağlantıları, iş akışları ve sondaki onay adımı. Bir
iş yeni türde bir araca ihtiyaç duyduğunda, cevap genellikle yeni bir katalog öğesidir; işi kendisi
yapan, Haskap'ın içine yazılmış yeni kod değil.

## Geri kalan her şeyin dayandığı söz

Katalogdaki her proje, Haskap olmadan nasıl çalışıyorsa tam öyle çalışmalıdır: her özelliği, her
modu ve desteklenen her ajanı, her model bağlantısında ve çalışabildiği her yerde. Üst projenin
yapabildiği bir şey Haskap'ta çalışmıyorsa, bu onun bağdaştırıcısındaki bir hatadır. Lütfen bunu bir
sınırlama olarak not etmek yerine düzeltin ya da bildirin. Bir öğe üzerinde çalışmadan önce üst
projeyi gerçekten okuyun (README'sini, belgelerini, yapılandırmasını ve komut satırı seçeneklerini),
böylece yapması gereken her şeyi bilirsiniz. Bir özellik kişinin kendisinin sağlaması gereken bir
şeye ihtiyaç duyuyorsa, örneğin kendi hesabı ya da bir lisansı kabul etmesi gibi, Haskap bunu ister.
Özellik bir kenara atılmaz.

Buradan birkaç kural çıkar:

- Üst projenin kodu asla değiştirilmez. Her öğe, üst projenin kaynak kodunu sabitlenmiş bir
  commit'te, hash'i ile kontrol edilmiş olarak çalıştırır. Haskap bir projenin etrafındakini
  değiştirir, projenin kendisini değil.
- Her şey sabitlenmiştir ve hiçbir şey kendi kendini güncellemez. Daha yeni bir üst sürüm, yeni bir
  sabitleme olarak gelir; bağdaştırıcısı yeniden kontrol edilir ve testleri yeniden çalıştırılır.
- Anahtarlar ve hesaplar her zaman yalnızca kişinin kendisinden, Haskap'ın hesap sistemi üzerinden
  gelir. Bir üst projenin deneme anahtarını ya da varsayılan kimlik bilgisini asla koda gömmeyin.
- Her öğe aynı denetimleri alır: korumalı alan, harcama ve istek sınırları, riskli komut kontrolü,
  ürettiklerinin kontrolleri ve onay. Bağdaştırıcılar yalnızca bunları nasıl sağladıklarında
  farklılaşır.
- Güvenliği güven değil, sistem sağlar. Bir korumalı alan ya da kontrol kurulamıyorsa çalıştırma
  başlamaz ve hiçbir şey sessizce daha zayıf bir şeye geri dönmez. Haskap kendi kullanımı için hiçbir
  zaman yönetici hakları istemez.

Kullanırken nasıl hissettirdiğini de çok önemsiyoruz. Biri ne istediğini söyleyebilmeli, sade
seçenekler arasından seçim yapabilmeli ve neler olduğunu anlayabilmeli; bir yapılandırma dosyası
okumadan ya da bir terminal açmadan.

## Kurulum

Çekirdek 6.12 veya üstüyle x86-64 üzerinde Linux gerekir. macOS da çalışır, ama geliştirmenin çoğu
Linux tarafında yapılıyor.

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` eksik olanları yükler ve her indirmeyi sabitlenmiş hash'ine göre kontrol eder. Bir
kurulumu sürdürmek ya da onarmak için istediğiniz zaman yeniden çalıştırabilirsiniz. Haskap'ın
Rust ile yazılmış bölümlerini de (`harness/platform/`) derler: kendi Rust'ınızla ya da Rust yoksa veya çok
eskiyse indirdiği sabitlenmiş bir sürümle. O Rust kodunu değiştirdikten sonra yeniden çalıştırın.

Arayüzü hiç anahtar olmadan denemek için `make demo-empty` çalıştırın. Bu, gerçek uygulamayı
senaryolu ajanlar ve yerel yedeklerle başlatır; böylece hiçbir şey bir modeli çağırmaz ya da
bilgisayarınızdan dışarı çıkmaz.

Testler `scripts/run_tests.py` ile çalışır. Değiştirdiğiniz kısmın testlerini çalıştırın, örneğin:

```bash
.venv/bin/python scripts/run_tests.py -n 4 tests/ui/test_projects_ui.py
```

Herhangi bir şey birleştirilmeden önce tüm test paketinin geçmesi gerekir. Paket büyük, bu yüzden
çalışırken hepsini çalıştırmanız gerekmez.

## Nasıl yardım edebilirsiniz

**Hatalar.** Hata bildirim formuyla bir issue açın. Ne yaptığınızı, ne beklediğinizi ve ne olduğunu,
ayrıca işletim sisteminizi ve Haskap'ı nasıl kurduğunuzu yazın. Düzeltmeler çok makbule geçer ve
küçük olanlar kodu tanımanın iyi bir yoludur.

**Mac ve Windows.** Önce Linux gelir, sonra macOS, sonra Windows; her biri bitti diyebilmemiz için
aynı sözü yerine getirmelidir. Bir Mac ya da Windows bilgisayar kullanıyorsanız, orada test etmek
ve sorunları düzeltmek şu an en faydalı işlerden biri. Açık maddeler
[TO-DO.md](../../../TO-DO.md) dosyasında.

**Çeviriler.** Uygulama 15 dilde sunuluyor ve içindeki her metin bunların hepsine çevrilmiş durumda,
`harness/ui/words/<code>.json` içinde (bazı metinlerin ayrıca bir Mac sürümü var). Uygulamadaki bir
metni değiştirir ya da yeni metin eklerseniz, onun da çevrilmesi gerekir. Mevcut çevirileri gözden
geçiren anadili konuşurları çok yardımcı olur. Belgeler İngilizce kalır; yalnızca README, güvenlik
sayfası ve bu rehber `docs/i18n/` altında çevrilmiştir. Bunlardan herhangi birinde yapılan bir
değişikliğin 15 çevirinin hepsinde de yapılması gerekir.

**Katalog öğeleri.** Her öğe, `catalog_upstream/<id>/` içinde sabitlenmiş bir üst proje ile
`adapters/<id>_adapter/` içindeki bir bağdaştırıcıdan oluşur.
[Bir öğe nasıl kurulur](../../guides/entries.md#how-an-entry-is-built) parçaları tek tek anlatır.
Yeni bir bağdaştırıcıya başlamadan önce benzer türde bir proje için var olan bir bağdaştırıcıya göz
atın. Yeni bir girdi Full kurulumunda yer alır; hangi girdilerin Light veya Medium'da yer almayı hak ettiğini Haskap ekibi inceler ([Kurulum boyutları](../../install/sizes.md)).

**Özellikler.** Bir düzeltmeden büyük her şey için lütfen önce bir issue açın; böylece siz zaman
harcamadan önce bunun nasıl oturacağını konuşabiliriz.

Haskap'in kendisine ait yeni bir özellik [Deneyler](../../guides/experiments.md) arasında gelir: kişi Deneyler'i kurana kadar gizlidir ve yolları reddedilir; oradan ancak Haskap ekibi hazır olduğuna karar verdiğinde çıkar. Yeni ya da güncellenmiş bir katalog girdisi ve bir düzeltme oraya girmez. Nasıl yapılacağını sizin ve kodlama ajanınız için [AGENTS.md](../../../AGENTS.md) anlatır.

## Bir proje kataloğa nasıl girer

Açık kaynak bir proje eklemek ya da onu daha yeni bir sürüme taşımak her zaman aynı adımlardan
geçer:

1. **Hepsini okuyun.** README'sini, belgelerini, yapılandırmasını, komut satırı seçeneklerini,
   eklentilerini, bağlayıcılarını ve isteğe bağlı eklerini; böylece yapabildiği her şeyi bilirsiniz.
2. **Lisansını kontrol edin.** Özgür bir lisans ana kataloğa girer. Özgür olmayan ama yine de
   yeniden dağıtılmasına izin veren bir lisans, Debian'ın yaptığı gibi non-free bölümüne girer.
   Yeniden dağıtılmasını ya da başka araçlarla birlikte kullanılmasını yasaklayan koşullar onu
   dışarıda bırakır.
3. **Değiştirmeden sabitleyin.** Onu `scripts/upstream_import.py` ile sabitlenmiş bir commit'te
   içe aktarın (varsa bir sürüm etiketinde). Yalnızca ağacın hash'iyle birlikte kaydı commit
   edilir. Kurduğu her şey de hash ile sabitlenir; kendi kendini güncelleme ve telemetri kapatılır.
4. **Her özelliği çalıştırın.** Her özelliğin ihtiyaç duyduğunu kurun. Kullanabildiği her hizmet
   (bir GitHub girişi, Sentry, Notion, bir görüntü ya da ses sağlayıcısı) `adapters/<id>_adapter/accounts.yaml`
   içinde bir hesap alır ve manifestin `accounts:` bölümünde ne için olduğuyla birlikte listelenir.
   Kişi onu öğenin Kurulum'unda bir kez bağlar ve çalıştırmalar o andan itibaren onu kullanır.
   Barındırılan bağlayıcılar `pack.remote_mcp` içinde bildirilir; hizmet OAuth kullanıyorsa OAuth
   kişinin tarayıcısında yapılır. Hermes Agent ve Knowledge Work Data iyi örneklerdir. Bir özelliği
   hesap gerektiriyor diye asla kullanılamaz olarak işaretlemeyin. Yalnızca gerçek bir engel,
   örneğin bunu yasaklayan bir sağlayıcı koşulu, katalogda gerekçesiyle birlikte bir uyarıya
   dönüşür.
5. **Ona Haskap'ın denetimlerini verin.** Diğer her öğeyle aynı sınırlar, komut kontrolleri, sonuç
   kontrolleri ve onayla korumalı alanda çalışır. Haskap'ın bir şeyi kendisinin yaptığı yerlerde
   (onayınızdan sonra bir pull request açmak, daha yeni bir sürümü yeni bir sabitleme olarak almak),
   bu, öğenin kendi yönteminin yerini alır.
6. **Bulunabilir hale getirin.** Katalog rehberine satırını, araç aramasına
   (`scripts/tool_search_skills.py`, `scripts/tool_search_lines.py`) becerilerini ve
   "People ask for this when" (insanlar bunu şu durumda ister) satırlarını, yıldızlarını,
   boyutlarını ve üçüncü taraf bildirimini, ayrıca 15 dilin hepsinde katalog metinlerini ekleyin.
7. **Test edin.** Onun için çevrimdışı testler ekleyin ve bir model kullandığı yerde onu canlı
   çalıştırın (`scripts/live_entry.py`), harcadığı istekleri manifestine kaydederek.

[Tam işlevsellik](../../guides/entries.md#full-functionality)
ve [Bir öğe nasıl kurulur](../../guides/entries.md#how-an-entry-is-built)
her parçayı ayrıntılı olarak anlatır.

## Değişikliği yazmak

- Değiştirdiğiniz şey için test ekleyin ya da testleri güncelleyin.
- Değişikliğiniz artık hiçbir şeyin kullanmadığı bir kod bırakıyorsa onu silin. "Kullanılmayan",
  bugün bir kişinin ulaşabildiği hiçbir şeyin (uygulama, komut satırı, yerleşik bir iş akışı, bir
  ajanın çalıştırdığı bir komut) sonunda onu çağırmaması demektir.
- Haskap'ın henüz kararlı bir sürümü olmadı, bu yüzden yalnızca geliştirme sırasında var olmuş
  veriler için taşıma ya da uyumluluk kodu yok. Biçimleri doğrudan değiştirin.
- Her dosya kısa bir başlık yorumuyla başlar (yolu, ne işe yaradığı ve onu neyin kullandığı) ve her
  fonksiyonun üstünde bir yorum vardır. Çevrenizdeki dosyaların üslubunu izleyin.
- Haskap'ın arka ucunun bir bölümü bir Rust kitaplığıdır: `harness/platform/shared/native/`. Python kopyası yoktur;
  Haskap'ın geri kalanı ve her adaptör, önündeki Python modülünü (örneğin `harness/entries/kinds.py`)
  içe aktarır. Adaptörler Python ile yazılır.
- `harness/platform/` içindeki Rust programları, yedekleri olarak yerinde kalan Python kodunun aynısıdır.
  Birini değiştirirseniz diğerini de değiştirin. Karşılaştırma testleri
  (`tests/entries/test_exec_guard_rust.py` ve `tests/entries/test_native_helpers.py`) hâlâ aynı
  davrandıklarını kontrol eder.
- Arayüzde, onu kullanan kişi için sade bir dille yazın. Kenar çubuğu iki taraftan birinde
  durabilir, bu yüzden bir köşede yüzen her şey onun karşı tarafına gitmelidir. Arapça ve İbranice
  düzeni aynalar, bu yüzden değişikliğinizi bunlardan birinde de kontrol edin.
- Kimlik bilgilerini ya da kişisel verileri asla commit etmeyin.

## Pull request göndermek

Her pull request'i tek bir değişiklikle sınırlı tutun. Açıklamada Haskap'ı kullanan biri için neyin
değiştiğini ve nasıl test ettiğinizi yazın; başka bir işletim sistemi ya da sahip olmadığınız bir
hesap gibi test edemediğiniz şeyler de dahil. Pull request şablonunda bu sayfaya dayanan kısa bir
kontrol listesi var.

Bu depodaki commit mesajları, Haskap'ın artık ne yaptığını anlatan sade tek bir cümledir. Örnekler
için `git log`'a göz atın.

Bir güvenlik sorunu bulursanız lütfen herkese açık bir issue'da paylaşmayın. Bunun yerine bu deponun
GitHub güvenlik bildirimleri (security advisories) üzerinden gizlice bildirin.

Katkıda bulunarak, çalışmanızın Haskap'ın geri kalanı gibi Apache-2.0 ile lisanslanmasını kabul
etmiş olursunuz ([LICENSE](../../../LICENSE)).
