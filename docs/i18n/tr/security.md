# Güvenlik modeli

[English](../../reference/security.md) · [简体中文](../zh-CN/security.md) · [Español](../es/security.md) · [हिन्दी](../hi/security.md) · [Português (Brasil)](../pt-BR/security.md) · [Français](../fr/security.md) · [日本語](../ja/security.md) · [한국어](../ko/security.md) · [Deutsch](../de/security.md) · [עברית](../he/security.md) · [العربية](../ar/security.md) · [Bahasa Indonesia](../id/security.md) · [Русский](../ru/security.md) · **Türkçe** · [Tiếng Việt](../vi/security.md) · [Polski](../pl/security.md)

Bu, [İngilizce aslının](../../reference/security.md) bir çevirisidir; ikisi arasında fark olduğunda İngilizce sürüm geçerlidir.

Bu sayfa Haskap'ın neyi, nasıl uyguladığını ve neye karşı koruma sağlamadığını anlatır. Yetkili olan koddur: bu sayfa ile kod çeliştiğinde kod haklıdır. Neyin, ne ölçüde doğrulandığı [capabilities.md](../../reference/capabilities.md) dosyasındadır.

## Neler uygulanır

**Deponuz yalnızca sizin onayladığınız adımlarla değişir.** Bir çalıştırma, deponuzun çalıştırmanın klasöründe oluşturulan kendi kopyasında çalışır (`harness/host/cli.py`): commit edilmiş durumunun bir klonu ya da Git deposu olmayan bir klasörün kopyası. Çalışma ağacınıza, dizininize ve checkout edilmiş dalınıza asla yazılmaz. Bir kod değişikliği ancak Haskap'ın kontrolleri tam o değişiklik için geçtiyse ve o zamandan beri kopyada hiçbir şey değişmediyse onaylanabilir (`harness/host/apply.py`). Onaylanan bir değişiklik, deponuzda kontrol edilmiş commit'i tutan `haskap/<run>` adlı bir dal olur. GitHub'daki bir proje için **Onayla** ayrıca o dalı gönderir ve bir pull request açar; **Onayladığınızda bir pull request aç** kapalıysa açmaz; **Birleştir** ayrı bir adımdır. Haskap asla zorla gönderim (force-push) yapmaz, varsayılan dalı asla head dalı olarak kullanmaz, mevcut bir dalı yalnızca fast-forward ile günceller (aynı pull request üzerinde bir sonraki tur) ve yalnızca GitHub her birleştirme ön koşulunun karşılandığını bildirdiğinde, yalnızca pull request'in head'i hâlâ onaylanan commit iken ve yönetici atlatması olmadan birleştirir (`harness/host/publish.py`). Adım başına bir tıklama kuralının tek istisnası, konuşmada verdiğiniz kalıcı bir istektir, örneğin “yeşil olunca birleştir”: Haskap o zaman bu ön koşullar sağlanır sağlanmaz birleştirir (`harness/ui/run_finish.py`). Bkz. [Yayımlama](../../guides/workflows.md#publishing).

**Onay modunuz asla her şeyi onaylamaz.** Mod (**Sor**, **Kontroller geçerse** veya **Tam otomatik**), Haskap'ın size ne zaman soracağına karar verir (`harness/runtime/approval_settings.py`). Mod ne olursa olsun Haskap; öğeleri gerçek dünyada eylemde bulunabilen bir çalıştırma (risk katmanı R3), başka bir ailenin modelinin incelemediği bir değişiklik ve GitHub origin'i olan bir projedeki bir değişiklik için size sorar. Onay asla bir kontrolün yerine geçmez: kontrolleri geçmeyen bir değişiklik uygulanamaz.

**Kurulum sabitlenmiştir.** `./setup.sh`, indirdiği uv'yi sabitlenmiş bir sha256'ya göre kontrol eder, Python paketlerini `requirements.lock` dosyasından her paketi karmasına göre kontrol ederek yükler ve her çalışma ortamını (Node, Codex, Kimi Code CLI, Claude Code, GitHub Copilot CLI) ve her katalog öğesini ancak `config/toolchains.yaml` içindeki özetleri kontrol ettikten sonra yükler. Google Chrome, imzalama anahtarı parmak iziyle sabitlenmiş Google apt deposundan gelir. Kurulum sudo'yu yalnızca sistem paketleri ve Incus'un tek seferlik kurulumu için kullanır.

**Neden her program sabitlenir ve asla kendiliğinden güncellenmez.** Her katalog öğesi, üst projesinin tam bir commit'ine (ağaç karmasıyla kontrol edilir), bağımlılıklarının her biri tam bir sürüme ve karmaya (kilit dosyaları) ve her çalışma ortamı özetlerine sabitlenir. Üç neden:

* Çalışan, tam olarak kontrol edilen şeydir. Ele geçirilmiş bir sürüm, kaçırılmış bir paket veya değiştirilmiş bir indirme bir güncelleme yoluyla bilgisayarınıza ulaşamaz, çünkü karması sabitlemeyle eşleşmeyen hiçbir şey yüklenmez.
* Haskap'ın denetimleri tam o sürüm için yazılmıştır. Bir öğenin bağdaştırıcısı onun seçeneklerini, yapılandırmasını, ulaştığı sunucuları, sunduğu araçları ve Haskap'ın komutlarını kontrol ettiği hook'ları bilir. Daha yeni bir sürüm bir seçeneği yeniden adlandırabilir, yeni bir sunucuya ulaşabilir, bir araç ekleyebilir, bir hook'un biçimini değiştirebilir veya kendi kendini güncelleme ya da telemetri ekleyebilir. Hapis ortamı, izin listesi ve kontrolleri o zaman ona uymaz: bazı özellikler çalışmayı bırakır ve yeni bir şey kontrolsüz kalabilir.
* Her yerde aynı çalışır. Aynı öğe her bilgisayara aynı dosyaları yükler; böylece test edilen, sizin çalıştırdığınızdır.

Bu yüzden Haskap her öğenin kendi kendini güncellemesini kapatır (Typst'ün `typst update`'i, Godot AI'nin eklenti güncelleyicisi, bir yükleme betiğinin güncelleme kontrolü) ve daha yeni bir üst sürüm size bir Haskap sürümünde yeni bir sabitleme olarak ulaşır: bağdaştırıcısı ona göre kontrol edilir, özetleri kaydedilir ve testleri yeniden çalıştırılır. Bir sabitlemenin neye karşı koruma sağlamadığı [Diğer sınırlamalar](#diğer-sınırlamalar) altındadır.

**Her ajan ve katalog öğesi bir hapis ortamında çalışır.** Her katalog öğesi, bir barındırıcı ajanın (Claude Code, Codex ve diğerleri) her turu, kaydedilmiş her ajanın turu ve bir öğeden çıkarılan her ajan, çalıştırmanın öğe aracısı tarafından başlatılan kendine ait bir hapis ortamında çalışır (`harness/entries/broker.py`, `harness/runtime/jail.py`). Linux'ta hapis ortamı bubblewrap'tir; macOS'ta varsayılan olarak her şeyi reddeden bir Seatbelt politikası; Windows'ta (deneysel) bir iş nesnesi içindeki bir AppContainer. Haskap'ın kendi ajanları (planlayıcı ve bir konuşmanın misafirleri), planlarının istemcisini yalnızca Haskap'ın araçlarıyla, kendine ait bir bubblewrap korumalı alanında çalıştırır. Hapis ortamı oluşturulamayan yerde hiçbir şey başlamaz. Bkz. [Korumalı alan](#korumalı-alan).

**Katalog öğeleri aynı denetimler altında çalışır.** Her katalog öğesi sabitlenmiş, değiştirilmemiş bir açık kaynak projedir. Hapis ortamının neyi okuyup yazabileceğine çalıştırma değil, aracı karar verir: öğenin kurulumu, bağdaştırıcı klasörü ve çalıştırmanın kendi yazılabilir yerleri. Öğenin model istekleri, canlı tutulmazsa süresi dolan ve öğe bittiğinde iptal edilen bir izinle Haskap'ın model proxy'si üzerinden gider; böylece harcama ve istek sınırları geçerli olur. Komutları, hata durumunda kapalı kalan (fail closed) Haskap'ın riskli komut kontrolünden geçer (`harness/entries/risk_service.py`); bunun için hook'u olmayan bir öğe, başlattığı her programda çekirdekte kontrol edilir (`harness/runtime/execve_guard.py`; Linux'ta bunu küçük bir Rust programı, `harness/platform/linux/command-check`, hapsin üst süreci olarak, araya Python girmeden yapar). Kendi sunucularına ulaşması gereken bir öğe, manifestinin belirttiği sunucuları tam olarak, tek bir izin listeli çıkış yolu üzerinden alır (`harness/entries/way_out.py`); geri kalan her şey reddedilir ve kaydedilir. Bir öğenin tarayıcısının yapmak üzere olduğu bir oturum açma, ödeme veya satın alma, onay modu ne olursa olsun siz yanıt verene kadar öğeyi durdurur (`harness/entries/browser_approval.py`). İsteğin gövdesi Content-Type'ının söylediği gibi okunur ve okunamayan bir gövde oturum açma sayılır. Bir onay, aynı kaynağa aynı tür eylemi 30 saniye boyunca kapsar. Bkz. [Her öğenin aldıkları](../../guides/entries.md#what-every-entry-gets).

**Ağ erişimi adı konmuş bir izindir.** Bir hapis ortamının kendine ait ağı yoktur, yalnızca tek çıkış yolu vardır. Haskap'ın güvenmediği kod üzerinde kendisinin başlattığı her süreç, sürecin ne olduğuna göre belirlenen tek bir ağ izni alır. Bkz. [Ağ izinleri](#ağ-izinleri).

**Sağlayıcı anahtarları ve GitHub token'ı asla bir ajana ulaşmaz.** Sağlayıcı anahtarları, bir öğeye yalnızca bir izin token'ı veren model proxy'sinde kalır; GitHub token'ı yayımlamada kalır. Bir plan oturumu istisnadır: Claude planındaki Claude Code kendi oturumunu hapis ortamında tutar. Bkz. [Kimlik bilgileri](#kimlik-bilgileri).

**Harcama ve istek sınırları proxy'de uygulanır.** Bir API anahtarındaki her istek, isteğin en kötü durumunu göndermeden önce çalıştırmanın harcama sınırına karşı ayıran ve yanıtın bildirdiğini ücretlendiren Haskap'ın model proxy'sinden geçer (`harness/runtime/proxy.py`). API anahtarlarınızda gönderilen her şey için günlük bir üst sınır ayarlanabilir (`harness/runtime/key_spend_cap.py`) ve her öğe çalıştırmasının bir model isteği sınırı vardır (`harness/runtime/request_limit.py`). Bir sınırı aşacak bir istek gönderilmeden reddedilir. Bkz. [billing-and-limits.md](../../models/billing-and-limits.md).

**Bir kod değişikliği onaylanabilmeden önce kontrol edilir.** Bir çalıştırmanın kontrol adımı değişikliği commit eder ve Haskap'a ait bir depoya dondurur, ardından o dondurulmuş commit'i kontrol eder (`harness/host/checks.py`): dosyaları üzerinde test paketi, testlerinin değişiklik olmadan başarısız olduğunu gösteren geri al ve yeniden çalıştır kontrolü, görevin önce başarısız sonra geçen olarak belirttiği testler, bir gizli bilgi taraması, bağımlılık kontrolü, engellenen yollar, korunan yollar, boyut sınırları, inceleyen kapsamı ve uzlaşma. Aşağıdaki incelemeler dışında kontroller hiçbir modele sormaz. Karar veren kapı (`harness/checks/gate.py`), hiçbir model SDK'sını veya HTTP istemcisini içe aktarmayan düz koddur (`tests/review_gate/test_gate_is_deterministic.py`). Her karar yolu hata durumunda kapalı kalır: bir zaman aşımı, bir hata veya ayrıştırılamayan bir çıktı bir rettir.

**İnceleme, değişikliği kimin yaptığı bilinmeden, başka bir model ailesi tarafından yapılır.** En fazla iki inceleyenin her biri değişikliği kendi çalışma kopyasında okur ve tek bir karar yazar. Bir inceleyen asla değişiklik üzerinde çalışmış herhangi bir modelin model ailesinden olmaz (`harness/review/families.py`). Değişiklik ona, onu yapan modellerin ve öğelerin adları çıkarılmış olarak ve engellenen dosyalar olmadan gösterilir; bu dosyalar esirgenmiş olarak belirtilir (`harness/review/blind.py`). Diğer inceleyenin kararını görmez. Başka bir ailenin modeli bağlı olmadığında değişiklik incelenmemiş olarak işaretlenir ve onu yalnızca siz onaylayabilirsiniz. Kod dışındaki sonuçlar (bir belge, bir rapor) da başka bir ailenin modeli tarafından incelenir ve bir raporun alıntıları, kaynak gösterdikleri kaynaklarda aranır (`harness/host/graph.py`).

**Her engelleme sayılır.** Bir inceleyenin engellemesi, kanıtı ne olursa olsun o değişikliğin onaylanmasını önler.

**Bir çalıştırma iş akışını korur.** Bir çalıştırma, çalıştırdığı iş akışını özetiyle, modeli, sınırları ve kontrol ayarlarıyla birlikte kaydeder (`host/run.json`); sürdürme, onun sonraki bir düzenlemesini değil, o kaydedilmiş iş akışını sürdürür. Bir iş akışındaki her döngü sınırlıdır, çalıştırmanın toplam adım sayısı da öyle (`harness/host/workflow.py`).

**Haskap'ın gösterdikleri ve hatırladıkları gizlenerek tutulur.** Haskap'ın kendi araç çağrılarının kaydı her çağrının argümanlarının kısa bir özetini tutar, asla bir dosyanın içeriğini tutmaz ve gizli bilgiye benzeyen dizeler çıkarılır (`harness/haskap_agents/activity.py`). Proje bağlamı, çalıştırma kayıtlarından aynı gizlemeyle oluşturulur; asla istek günlüklerinden, anahtarlardan, izinlerden veya çıktıların içeriğinden oluşturulmaz (`harness/context/project_sources.py`). İkisi de `harness/record/redaction.py` dosyasını kullanır.

**Eklenen belgeler veridir.** Bir konuşmaya eklenen bir PDF, resim veya metin dosyası; Landlock ve seccomp ile kısıtlanmış, ağı olmayan, yalnızca kendi klasörüne yazan, bir süre sınırı ve bir adres alanı sınırı olan bir çalışan tarafından okunur (`harness/documents/attach_worker.py`). Haskap metnini, talimatlarını veya izinlerini değiştiremeyen başvuru malzemesi olarak etiketlenmiş halde alır.

**Haskap'ın kendi dosya araçları okur ve sorgular.** `read_document` veya `query_data` aracının her çağrısı yeni, kısıtlı bir süreçtir: ağ yok, yalnızca konuşmanın eklerini ve çalışma alanını okur, yalnızca kendine ait bir geçici klasöre yazar; CPU süresi, bellek, süre, çıktı ve dosya boyutu sınırlarıyla (`harness/documents/confined.py`). Bir SQLite veritabanı salt okunur açılır ve bir yetkilendirici yazan, bir veritabanı bağlayan veya bir uzantı yükleyen her ifadeyi reddeder. Haskap'ın çalışma alanındaki bir komut önce riskli komut kontrolünden geçer, sonra kısıtlı çalışır: yalnızca çalışma alanına yazar, ağı yoktur ve Haskap'ın verilerini, ayarlarını veya ana klasörünüzü okuyamaz (`harness/haskap_agents/workspace.py`, `harness/runtime/confined_driver.py`).

**Kaydedilmiş ajanlar ve iş akışları yerleşik olanlardan fazlasını almaz.** Kaydedilmiş bir ajanın turu, aynı hapis ortamında, aynı denetimlerle bir barındırıcı ajan turudur. Kapalı bir listeden okunan, asla metinden okunmayan yetenekleri yalnızca barındırıcı ajanın araçlarını daraltır; sınırları bir adımın sınırlarını düşürebilir, asla yükseltemez (`harness/host/saved_agents.py`). **Dosyaları düzenle** olmadan çalıştırmanınkinde değil, kendine ait bir kopyada çalışır. İçe aktarılan bir ajan asla proje bağlamı veya Web erişimi getirmez (`harness/catalog/custom.py`). Kaydedilmiş bir iş akışı bir adımlar listesidir: hiçbir yetkilendirme taşımaz ve ondan gelen bir kod değişikliği deponuza yine yalnızca Haskap'ın kontrolleri ve bir onay yoluyla ulaşır. Bir içe aktarma önce kontrol edilir ve siz **İçe aktar**'ı seçene kadar hiçbir şey yazmaz. Bkz. [Özel ajanlar](../../guides/agents.md#custom-agents) ve [Özel iş akışları](../../guides/workflows.md#custom-workflows).

**Her istek sahibin oturumunu gerektirir.** Oturum açma adımları dışındaki her yol; yürütme bilgisayarında, bir SSH tüneli üzerinden ve HTTPS ağ geçidi üzerinden fark etmeksizin sahibin oturumunu gerektirir. Bir oturum, sahibin parolasını ve sahibin adresine e-postayla gönderilen bir kodu gerektirir. Bkz. [access.md](../../install/access.md#signing-in).

**Ağ geçidi yalnızca sertifikası olan cihazları içeri alır.** HTTPS ağ geçidi, TLS el sıkışması sırasında her tarayıcıdan bir cihaz sertifikası ister ve yalnızca Haskap'ın kendi sertifika yetkilisinin imzaladığı ve hâlâ Haskap'ın listesinde olan bir sertifikayı kabul eder. Sertifika yoksa el sıkışma başarısız olur ve Haskap'tan hiçbir şey, oturum açma sayfası bile yanıt vermez; oturum açma bunun üzerine yine uygulanır. Yetkilinin özel anahtarı, her ajandan gizlenmiş olarak Haskap'ın ayarlar klasöründe (mod 0600) kalır. Bir cihazın anahtarı bir kez parola korumalı bir `.p12` dosyasına girer ve saklanmaz. Bir sertifikayı iptal etmek hemen etkili olur: Haskap onu bir sonraki istekte reddeder ve ağ geçidi yeni listeyle yeniden başlatılır. Bkz. [remote.md](../../install/remote.md#device-certificates).

## Korumalı alan

### Hapis ortamları

Linux'ta bir hapis ortamı, `harness/runtime/jail.py` tarafından oluşturulan ve başlamadan önce `confine_check.jailed` tarafından kontrol edilen bir bubblewrap korumalı alanıdır:

* **Kendi ad alanları.** Ebeveyniyle birlikte ölür ve kendine ait bir oturumu ve PID, IPC ve UTS ad alanları vardır; yeni bir `/proc`, `/dev`, `/tmp` ve `/run` ile; böylece hiçbir ana makine süreci (arayüz sunucusu, çalıştırmanın denetleyicisi) `/proc` içinde görünmez.
* **Yalnızca ihtiyaç duyduğu sistem yerleri, salt okunur** (`harness/runtime/host_view.py`): `/usr` ve yanındaki bağlantılar ve araçlarının okuduğu `/etc` girdileri, her biri nedeniyle listelenmiş. Bir öğenin hapis ortamında `/etc/passwd` ve `/etc/group` yalnızca root'u, sizi ve nobody'yi adlandırır. `/opt`, `/srv`, `/mnt`, `/media`, `/var` altındaki veya başka bir kişinin ana dizinindeki hiçbir şey gösterilmez.
* **Kimlik bilgisi tutan klasörler bütünüyle gizlenir.** Görünüm birini göstereceği her yerde `/root`, `/home`, `/run`, `/etc/ssl/private`, `/etc/pki` altındaki özel anahtar klasörleri, `/etc/ssh` ve `/etc` ile `/var/lib` altındaki kapsayıcı, küme ve kimlik bilgisi klasörleri boş bir klasördür. Bir gizli bilgi, adı listelendiği için değil, bulunduğu klasör yüzünden gizlenir.
* **Ana dizininiz boş bir klasördür.** Haskap'ın veri ve ayar klasörleri gösterilmez; yalnızca aracının belirttiği yollar bağlanır: öğenin kurulumu, sabitlenmiş kaynağı ve bağdaştırıcısı ve çalıştırmanın kendi yerleri.
* **Kendine ait ağ yok.** Tek çıkış yolu bir yönlendiricinin arkasındaki tek bir Unix soketidir (bkz. [Sürece göre ağ](#sürece-göre-ağ)). Ağ olmadığı için ana makinenin çözümleyicisi de gizlenir.
* **Haskap'ın yazdığı bir ortam.** Program ortamını devralınan bir dosya tanımlayıcısı üzerinden alır; böylece bubblewrap ve yönlendirici kendi ortamlarında asla bir token taşımaz. Bağdaştırıcı adlandırmadıkça kabuğunuzun değişkenlerinden hiçbiri ona ulaşmaz.
* **Çekirdek dökümü yok.** Hapis ortamındaki hiçbir süreç ve Haskap'ın onun için başlattığı hiçbir şey, belleğini ve token'larını içerecek bir döküm yazamaz.
* **Manifestinin ihtiyaç duyduğu ya da hiçbir şey.** Kökü olarak bir kapsayıcının sabitlenmiş görüntüsü, bir GPU'nun cihaz düğümleri, kendine ait bir ekran veya bir tarayıcı yalnızca manifestten eklenir (`harness/entries/needs.py`). Bu bilgisayarın sağlayamadığı bir ihtiyaç öğeyi reddeder; asla dışarıda bırakılmaz.

Haskap'ın kendi ajanlarını çalıştıran plan istemcileri (`harness/subscription/claude_code.py`, `codex_runtime.py` ve diğerleri), boş bir ana dizin ve kendi klasörleriyle aynı türden bir bubblewrap korumalı alanı alır. Sağlayıcısını kendisi çağıran bir istemci (Claude planındaki Claude Code) bilgisayarın ağını paylaşır; kendi araçları kapalıdır, bu yüzden modelin orada kabuğu yoktur.

macOS'ta aynı hapis ortamı, `sandbox-exec` ile sizin kullanıcınız olarak başlatılan, varsayılan olarak her şeyi reddeden tek bir Seatbelt politikasıdır (`harness/platform/macos/macos_jail.py`); Windows'ta bir iş nesnesi içinde başlatmaya özgü bir AppContainer'dır (`harness/platform/windows/windows_jail.py`). İkisinde de ad alanları yoktur; bu yüzden bubblewrap'in yerleştirerek yaptığı şey adlandırarak yapılır ve platformun karşılığı olmayan şey, herhangi bir şey başlamadan reddedilir. Bkz. [macos.md](../../install/macos.md) ve [windows.md](../../install/windows.md).

Bir makineye yerleştirilen bir adım, orada kendine ait bir Incus örneğinde, aynı denetimlerle çalışır ([machines.md](../../guides/machines.md)).

**Kontrol etmek.** `make sandbox-check` (`harness sandbox-check`), bir katalog öğesinin hapis ortamıyla aynı şekilde oluşturulan bir hapis ortamında (`harness/runtime/jail.py`) bir yoklama başlatır ve Haskap'ın erişim dışında tuttuğu her kimlik bilgisi yolu (`sandbox.secret_paths`: GitHub token'ı, kaydedilmiş anahtarlar ve oturumlar, SSH, git, gh, netrc, Docker, GnuPG, anahtarlıklar) ve bu bilgisayardaki her arka plan programı soketi için hapis ortamının ona ulaşıp ulaşamadığını yazdırır. Ardından Haskap'ın kendi süreçlerinin her kısıtlaması üzerinden bir yoklama başlatır ve her birinin kendisi hakkında bildirdiğini kontrol eder (`harness/runtime/confine_check.py`). Ulaşılabilen herhangi bir şey veya başarısız bir yoklama, kapsanmamış olarak raporlanır (çıkış durumu 7). Ayrıca bu makinenin platformunu doğrulanmış olanın yanında yazdırır.

### Haskap'ın kendi süreçlerinin kısıtlanması

Haskap, güvenmediği kod üzerinde herhangi bir hapis ortamı dışında kendisinin başlattığı süreçleri Landlock ve bir seccomp filtresiyle kısıtlar (`harness/runtime/confine.py`): bir değişikliğin test paketi ve yeniden çalıştırmaları (`harness/runtime/testing.py`, `harness/checks/efficacy.py`), bir öğe için bir projenin bildirdiği Python paketlerinin yüklenmesi (`adapters/_shared/project_deps.py`), ek okuyucu, belge araçları, arşiv okuyucular, Haskap'ın çalışma alanındaki komutlar, bir çalışma kopyasındaki git ve yerel bir modelin model sunucusu.

* **Landlock ABI 6 veya üstü**, yazmaları sürecin kendi klasörüyle ve bir geçici klasörle sınırlar; sinyalleri ve soyut Unix soketlerini aynı kısıtlamayla kapsar. Bir değişikliğin test paketi, paket yüklemeleri ve ek okuyucu; Haskap'ın verilerini, ayarlarını, durumunu ve önbelleğini kendi klasörleri ve yüklü araç zincirleri dışında ya da `sandbox.secret_paths` kimlik bilgisi dosyalarını (SSH, git, gh, netrc, Docker, GnuPG, anahtarlıklar, kodlama planlarının oturumları) okuyamaz (`harness/runtime/untrusted.py`). Ek okuyucu, belge araçları ve çalışma alanı komutları ayrıca ana klasörünüzü veya `/tmp` dizinini okuyamaz (`harness/runtime/confined_driver.py`).
* **Kullanıcı bildirimli bir seccomp filtresi**, her `connect`, `bind` ve `listen` çağrısını süreç dışındaki bir denetleyiciye gönderir ([Çekirdeğin uyguladıkları](#çekirdeğin-uyguladıkları)).
* **İzin listeli bir ortam.** Süreç; adları bir gizli bilgiyi işaret eden veya ona götüren değişkenleri (`*_TOKEN`, `*_SECRET`, `*_PASSWORD`, `*_API_KEY`, `AWS_*`, `KUBECONFIG`, `DOCKER_*` ve diğerleri), `GITHUB_TOKEN`, `SSH_AUTH_SOCK` veya `DBUS_SESSION_BUS_ADDRESS` değişkenini almaz; yalnızca `PASSED_ENV` içindeki değişkenleri alır (`harness/runtime/confine.py`).
* **Hata durumunda kapalı.** Landlock ABI 6'nın altındaysa, makine için seccomp filtresi yoksa veya seccomp kullanıcı bildirimi yoksa başlatma nedeniyle birlikte reddedilir (`ConfinementRefused`) ve hiçbir şey çalışmaz.
* **Başlatmadan sonra kontrol edilir.** Kısıtlanmış süreç `no_new_privs` ayarlı olduğunu ve Landlock alanının başlatıcısına sinyal göndermesini reddettiğini kontrol eder; aksi halde komutunu çalıştırmayı reddeder.

**Paket dizinleri.** `/etc/pip.conf`, `/etc/uv` ve kendi pip ve uv ayarlarınız bir dizin parolası içerebildiği için bu yüklemeler tarafından okunmaz: uv'yi `--no-config` ile çalıştırırlar (`adapters/_shared/project_deps.py`) ve adresi parola taşıyan bir dizin değişkeni aktarılmaz (`harness/runtime/confine.py`). Bir yansıdan yüklemek için Haskap'ın ortamında `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX` (boşlukla ayrılmış) veya `HASKAP_PYTHON_TRUSTED_HOST` ayarlayın. Kullanıcı adı veya parola taşıyan bir URL kullanılmaz (`harness/runtime/python_index.py`).

### Haskap süreçleri nerede başlatır

“Ajan içeriği”, bir ajanın veya deponun belirlediği her şeydir: dosyaları, git yapılandırması, bir modelin komutları, indirilmiş bir paket.

| Ne başlar | Ajan içeriği | Sınır |
|---|---|---|
| Bir çalıştırma (`harness host run`), denetleyicisi | öğeleri ve ajanları başlatır; çıktılarının hiçbirini çalıştırmaz | hesabınız, herhangi bir korumalı alanın dışında; model proxy'sini, öğe aracısını ve riskli komut kontrolünü tutar |
| Bir katalog öğesi, bir barındırıcı ajan turu, kaydedilmiş bir ajan turu, çıkarılmış bir ajan, bir inceleyen turu | evet | çalıştırmanın öğe aracısının başlattığı kendi hapis ortamı, riskli komut kontrolü ve model proxy'siyle ([Hapis ortamları](#hapis-ortamları)) |
| Program başlatma denetiminin gözetmeni (`haskap-exec-guard`, bir Rust programı; programın derlenmediği yerde Python karşılığı) | hayır; bir girdinin başlattığı her programın yolunu ve argümanlarını okur, hiçbirini çalıştırmaz | hesabınız, hapsin dışında, onun üst süreci olarak; çalıştırmanın riskli komut denetimine sorar ve herhangi bir hatada reddeder |
| Haskap'ın kendi ajanları (planlayıcı, bir konuşmanın misafirleri) | model çıktısı | planın istemcisi kendi bubblewrap korumalı alanında (ana dizin gizli), kendi araçları kapalı, yalnızca Haskap'ın araçları |
| Bir değişikliğin test paketi ve yeniden çalıştırmaları; bir projenin bildirdiği paketlerin yüklenmesi | evet | `harness/runtime/untrusted.py` üzerinden, yalnızca kayıt depolarıyla `confine.py` (Landlock, seccomp) |
| Ek okuyucu, belge araçları, arşiv okuyucular, çalışma alanı komutları | okudukları dosyalar; bir çalışma alanı komutu | ağsız `confine.py` |
| Bir çalışma kopyasındaki git | yapılandırması ve öznitelikleri | `host_git.run_confined` (Landlock, ağ yok). `host_git.run` (komut ayarları kapalı, genel yapılandırma yok) yalnızca Haskap'ın oluşturduğu depolarda kullanılır; örneğin dondurulmuş adaylar ve commit deposu |
| Yerel bir modelin model sunucusu | hayır | yalnızca loopback ile `confine.py`, modelin belleğiyle sınırlı bir systemd kapsamında |
| Bir ekip arkadaşı için bir ekip adımı | evet | onların Haskap'ı, kendi denetimleri altında ([Ekipler](#ekipler)) |
| Bir Git yayımlama adımı (gönderim, pull request, birleştirme) | hayır | hesabınız; GitHub token'ını tutar |
| Kurulum: uv, sabitlenmiş çalışma ortamları, `sudo apt` üzerinden Chrome | hayır (sabitlenmiş özetler) | `./setup.sh` çalıştırdığınızda kabuğunuz |
| Arayüz sunucusu, demo | hayır | hesabınız |

### Korunan yollar ve engelleme listesi

Bir çalıştırmanın korunan yolları (`harness host run --protected` veya bir kontrol adımının kendi yolları) ve kapının engellenen yolları (`config/pipeline.yaml` içindeki `gate.denylist_paths`: CI dosyaları, Dockerfile'lar, dağıtım tanımları, anahtarlar) değişiklik üzerinde kontrol edilir: birine dokunan, onu silen veya taşıyan bir değişiklik `protected_files` veya `denylist_paths` son kontrolü tarafından reddedilir. Yol eşleştirme hata durumunda kapalı kalır: belirsiz bir kalıp eşleşir. Bu yollar iş yapılırken salt okunur değildir: bir öğe onları kendi kopyasında değiştirebilir ve kontrol ardından değişikliği reddeder.

### Süreç ömrü

Bir hapis ortamı onu başlatan süreçle birlikte ölür ve içindeki her şey PID ad alanıyla birlikte ölür. Durdur bütün hapis ortamını sonlandırır. Bir duraklatma önce öğenin çıkış yolunu bekletir (yeni istekler gönderilmeden bekler), sonra hapis ortamının tüm süreç ağacını durdurur; bir duraklatma en fazla bir saat sürer ve sonrasında öğe sonlandırılır. Kısıtlanmış bir süreç ve onun token'ını taşıyan her süreç, komutu bittiğinde veya onu başlatan süreç ortadan kalktığında öldürülür (`confine.py --parent`).

Bir çalıştırma, onu başlatan sayfadan daha uzun yaşar. **Durdur**, çalıştırmanın sürecine SIGTERM gönderir, böylece kaydını yazabilir, ve 10 saniye sonra tüm ağacını öldürür. Haskap bir çalıştırmaya ancak süreci onu çalıştıran süreç olarak tanımladıktan sonra sinyal gönderir: pid'i, çekirdeğin başlangıç zamanı ve önyükleme kimliğiyle birlikte, bir pidfd üzerinden kontrol edilip sinyallenir (`harness/runtime/run_control.py`). Arayüz, başlattığı alt süreçleri çıkar çıkmaz toplar (`harness/runtime/child_reaper.py`).

## Ağ izinleri

### Sürece göre ağ

Bir hapis ortamının kendine ait ağı yoktur. Tek çıkış yolu, çalıştırmanın bir kapısına giden bir Unix soketidir:

* **Model proxy'si.** Her öğenin model istekleri, çalıştırmanın izniyle Haskap'ın proxy'sine gider. Bir sağlayıcının kendisinin çalıştıracağı araçlar (web araması, kod yürütme), öğeye izin verilmedikçe reddedilir.
* **Kendi sunucuları.** Manifesti sunucular belirten bir öğe (bir güvenlik açığı veritabanı, bir paket kayıt deposu), tam olarak onlara, 443 portunda, `harness/entries/way_out.py` üzerinden ulaşır. Model sağlayıcılarının sunucuları asla belirtilemez.
* **Onaylanmış bir hedef.** Bir güvenlik tarayıcısı, onayladığınız uygulamanın tam adresine, herhangi bir portta ulaşır.
* **Herkese açık web.** Rastgele herkese açık sayfaları kendisi okuması gereken bir öğe (manifest `network.web: public`), tek çıkış yolu çalıştırmanın kapısı olan bir ağ ad alanı alır (`harness/platform/linux/netjail.py`): yalnızca herkese açık adresler, 80 ve 443 portları, her bağlantı çalıştırmanın web sınırından düşülür ve kaydedilir.
* **Bir planın kendi oturumundaki kendi istemcisi** (Claude planındaki Claude Code), yalnızca o planın sunucularına, bir izin listesi kapısı üzerinden ulaşır.

Geri kalan her şey reddedilir. Bir öğenin kendi sunucularına ve herkese açık web'e yapılan bağlantılar, izin verilsin veya reddedilsin, çalıştırmanın `hosts.jsonl` dosyasına kaydedilir. Bkz. [Her öğenin aldıkları](../../guides/entries.md#what-every-entry-gets).

Haskap'ın kendisinin kısıtladığı her süreç, sürecin ne olduğuna göre belirlenen sabit bir kümeden tek bir izin alır (`harness/runtime/untrusted.py`, `NETWORK`). Nerede çalıştığı ona daha fazlasını vermez.

* **none**: hiç internet soketi yok (TCP, UDP veya ham soket yok) ve Unix soketleri yalnızca kendi yerlerinde.
* **registries**: paket kayıt depoları, adlarıyla, Haskap'ın izin listesi proxy'si üzerinden (`terminal_net.AllowListProxy`): PyPI ve `files.pythonhosted.org`, npm kayıt deposu ve `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX`, `HASKAP_NPM_UPSTREAM` ve `UV_DEFAULT_INDEX` değişkenlerinin belirttiği dizinler. Loopback üzerinde yapılandırılmış bir dizine doğrudan ulaşılır ve loopback üzerinde süreç kendisinin dinlediğine ulaşır. Kendine ait UDP ve DNS yok: kayıt depolarının adlarını proxy çözümler.
* **loopback**: yalnızca kendi süreç ağacının dinlediği loopback portları; internet adresi yok, yerel ağ adresi yok, bu bilgisayarın başka bir hizmeti yok. Bunu bir değişiklikteki Rust kodunun testleri (`harness/runtime/rust_tests.py`; macOS'ta registries) ve Haskap'ın çalıştırdığı yerel bir modelin model sunucusu alır (`harness/local_llm/server.py`). Bu sunucunun tek istemcisi Haskap'ın model proxy'sidir: her istek yine proxy'nin sınırlarından ve kayıtlarından geçer.

| Ne çalışır | İzin |
|---|---|
| Bir değişikliğin test paketi ve Haskap'ın onu yeniden çalıştırmaları (geri al ve yeniden çalıştır, başarısızdan geçene) | registries |
| Bir değişiklikteki Rust kodunun adını verdiği crate'lerin, hiçbiri çalıştırılmadan indirilmesi | registries (yalnızca crates.io) |
| Bir öğe için bir projenin bildirdiği Python paketlerinin yüklenmesi | registries |
| Bir çalıştırıcının `--version` çıktısı, bir eki okuma, belge araçları, çalışma alanı komutları | none |
| Bir çalışma kopyasındaki git (ve belirttiği her filtre), arşiv okuyucu | none |
| Bir değişiklikteki Rust kodunun testleri | loopback |
| Yerel bir modelin model sunucusu | loopback |

Hiçbir izin listesi bir model sağlayıcısı veya arama sağlayıcısı içermez ve bu süreçlerin hiçbiri bir sağlayıcı anahtarı veya oturum gizli bilgisi almaz. Bir bulut meta veri adresi (`169.254.169.254`, `169.254.170.2`, `fd00:ec2::254`, `100.100.100.200`) her modda reddedilir. Ağ belirtmeyen bir başlatma veya Haskap'ın karşılığı olmayan bir süreç türü, herhangi bir şey çalışmadan reddedilir.

Reddedilen bir bağlantı, sürecin kendi hata çıktısında adres başına bir kez raporlanır, örneğin: `haskap: connection to 10.20.30.40:80 refused (a private or local network address): ...`.

### Çekirdeğin uyguladıkları

`harness/runtime/confine_net.py`, kısıtlanmış süreç ağacına bir seccomp filtresi kurar ve onun dışında bir denetleyici çalıştırır:

* Denetleyici her `connect`, `bind` ve `listen` çağrısına karar verir. Soketi ve adresi kopyalar ve çağrıyı kendi kopyası üzerinde kendisi yapar; böylece kontrolden sonra adresi değiştiren bir iş parçacığı hiçbir şey kazanmaz.
* Yalnızca kayıt depolarına erişen bir süreç için internet bağlantısı yalnızca proxy'nin tam adresine ve portuna ya da onu alabilecek her dinleyen soketin aynı ağaçtaki bir sürece ait olduğu bir loopback adresine yapılır. Başka bir loopback portuna, yerel çözümleyiciye (`127.0.0.53`), Haskap'ın kendi hizmetlerine veya özel, bağlantı yerel, CGNAT ya da herkese açık bir adrese değil. Ağı olmayan bir süreç hiç internet bağlantısı yapmaz.
* `0.0.0.0` veya `::` adresine yapılan bir `bind` bunun yerine loopback'e yapılır; böylece bir uygulama `127.0.0.1` ve `localhost` ile çalışır ve başka hiçbir bilgisayar ona ulaşamaz. Bu bilgisayarın yerel ağ veya herkese açık adresine yapılan bir `bind` reddedilir (EACCES).
* Bir Unix soketine yalnızca dosyası sürecin yazabileceği bir yerin altındaysa bağlanılır. Denetleyici dosyayı açar ve bu açık dosya üzerinden bağlanır; böylece kontrolden sonra değiştirilen bir yol başka bir şeye ulaşmaz.
* Yalnızca kayıt depolarına erişen ve ağı olmayan süreçler: UDP, ham veya diğer soket aileleri yok, Unix datagram soketleri yok, netlink yalnızca yönlendirme bilgisi için. Her modda: io_uring yok ve TCP Fast Open yok.
* Proxy ayarları Haskap tarafından yapılır ve devralınanlar atılır. Onları kaldıran veya başka bir proxy'ye yönlendiren bir süreç daha fazlasına ulaşmaz: sınır ayar değil, filtredir.
* Denetleyici başarısız olursa çağrı reddedilir. Denetleyici öldürülürse süreç ağacı da onunla gider. Seccomp kullanıcı bildirimi olmadan süreç başlamaz; asla açık bir ağa geri düşmez.

### İzin listesi proxy'sinin uyguladıkları

`terminal_net.AllowListProxy`, yalnızca kayıt depolarına erişen süreçlere hizmet eder ve şunları kontrol eder:

* `CONNECT` hedefi veya düz HTTP isteğinin sunucusu, normalleştirmeden (büyük/küçük harf, sondaki tek nokta, IDNA) sonra izin listesine adıyla eşleştirilir. Herhangi bir biçimdeki adres değişmezi, yapılandırılmış bir dizin o değişmezle belirtilmedikçe reddedilir.
* Proxy adı bir kez çözümler ve herhangi bir adres loopback, özel, bağlantı yerel, CGNAT, çok noktaya yayın, ayrılmış veya belirtilmemiş olduğunda reddeder. Kontrol ettiği adrese bağlanır; böylece DNS yeniden bağlama hiçbir şey kazanmaz. Özel bir adresteki bir şirket yansısına yalnızca `HASKAP_PRIVATE_INDEXES` onu belirttiğinde ulaşılır.
* Herkese açık kayıt depoları için 443 portu; yapılandırılmış bir dizin için URL'sinin belirttiği port.
* Bir tünel, ClientHello'su tünelin kendi sunucusunu (SNI) tam olarak bir kez adlandıran ve şifreli bir ClientHello (ECH veya ESNI) istemeyen TLS taşımalıdır. Aksi halde proxy tüneli kapatır ve kayıt deposu hiçbir şey almaz. Bu, SNI ile alan adı önleme (domain fronting) yapılmasını engeller.
* Bir yönlendirme istemciye geri iletilir, asla izlenmez.

### Garanti edilmeyenler

* Bir tünelin içinde yalnızca ilk ClientHello okunur. Haskap TLS'nin şifresini çözmez; bu yüzden şifreli HTTP `Host` başlığına göre yönlendirme yapan bir CDN yine de sitelerinden başka birini sunabilir. Sunucunun sertifikasını proxy değil, istemci kontrol eder.
* İzin verilen bir kayıt deposu barındırdığı herhangi bir paketi sunabilir ve bir yükleme, paketin kendi kodunu kısıtlanmış süreç içinde çalıştırır.
* Kısıtlanmış bir sürecin loopback sunucusu diğer kısıtlanmış süreçlerden korunur, aynı bilgisayarda Haskap'ın kısıtlaması dışındaki programlardan değil.
* Loopback sahipliği `connect` anında kontrol edilir: başka bir sürece devredilen bir soket veya kontrolden sonra `SO_REUSEPORT` ile paylaşılan bir port ayırt edilmez.
* Başka bir şeyin sürecin kendi yerlerinin altında oluşturduğu bir Unix soketine ulaşılabilir.
* Bir arabirimi adıyla aramak (`if_nametoindex`, kapsamlı bir IPv6 değişmezi) bir datagram soketi gerektirir ve yalnızca kayıt depolarına erişen ve ağı olmayan süreçlerde başarısız olur.

### Ekipler

Ekipler ([crews.md](../../guides/crews.md), `harness/crews/`), sahip açmadıkça kapalıdır; açmak için sahibin parolası ve sahibin adresine e-postayla gönderilen bir kod gerekir (parola değişikliğiyle aynı kontrol; biri için başlatılan bir kod diğeri için asla kabul edilmez). Haskap ardından Iroh ile dinler (TLS 1.3 ile QUIC; her Haskap, hiçbir hapis ortamına gösterilmeyen ayarlar klasöründe, mod 600 ile tutulan bir Ed25519 anahtarıyla tanımlanır). Bir çalıştırmanın başlattığı hiçbir şey ona ulaşamaz.

* **Kimler bağlanabilir.** Bir bağlantıdaki her istek, onu yapan anahtara göre kontrol edilir (`node.authorize`): sahibin eklediği bir kişi (“trusted”); bir ekip için, bir üyenin Haskap'ında barındırıcısı ve barındırıcınınkinde üyeleri (“crew”) veya güvenilen bir kişinin bir ekibe tanıttığı biri; ya da yalnızca bir bağlantı açıkken veya bir ekleme sürerken, ekleme mesajları ve başka hiçbir şey. Başka herhangi bir anahtarın bağlantısı bir mesaj okunmadan kapatılır. Bir kişiyi kişilerinizden kaldırmak yalnızca paylaştığınız ekipleri bırakır; bir ekipten çıkarılan, ondan ayrılan veya ekibi sona eren biri artık onun için içeri alınmaz ve ayrılan bir üyenin Haskap'ı, barındırıcısı haber almadan önce bile ekipten başka bir şey almaz.
* **Bir kişi ekleme.** Bir bağlantı tek kullanımlık 128 bitlik bir gizli bilgi taşır ve 10 dakika sonra veya bir kullanımdan sonra geçersiz olur; gizli bilgi sabit zamanda karşılaştırılır ve bir saat içinde beş yanlış gönderen bir anahtar o saatin geri kalanında reddedilir. İki kişi de, her ikisi diğerini eklemeden önce, iki anahtardan, gizli bilgiden ve her Haskap'tan gelen rastgele bir değerden türetilen altı emojiyi (36 bit) karşılaştırır; böylece bağlantıyı yolda değiştiren biri fark edilir. Katılanın Haskap'ı değerinin yalnızca bir karmasını (bir taahhüt) gönderir ve değeri davet edeninkini aldıktan sonra açıklar; bu değer taahhüde göre kontrol edilir (`harness/crews/invite.py`): diğerininki bilindikten sonra hiçbir tarafın değeri seçilemez; bu yüzden aradaki biri iki tarafın emojilerini eşleştiren bir anahtar veya değer arayamaz ve 2^36'da bir tahmin hakkı vardır. İki Haskap da bu sürümü gerektirir (bağlantılar sürüm 2'dir); eskisi, güncellemeyi söyleyen sözlerle reddedilir.
* **Neler geçer.** Mesajlar, alanları kontrol edilen, en fazla 2 MiB'lık uzunluk önekli JSON'dur; birlikte gönderilen bir dosya en fazla 512 MiB'dır ve SHA-256'sına göre kontrol edilir; yalnızca bir adımın kopyası ve sonucu dosya taşıyabilir, bir Haskap'tan aynı anda en fazla iki (toplam sekiz) ve yalnızca diskte 1 GiB boş kaldığında. Bir üyenin Haskap'ı bir ekibin en fazla 20 adımını karar beklerken tutar; biten bir adımın kopyalarını bir saat sonra, kaydını bir hafta sonra kaldırır. Bir ekibin konuşmasını yalnızca barındırıcının Haskap'ı gönderir ve bir üyenin Haskap'ı onu yalnızca o barındırıcıdan alır. Bir üyenin mesajı barındırıcının Haskap'ında onun mesajı olarak söylenir (anahtarı ve adıyla işaretlenir) ve Haskap'a onu kimin söylediği bildirilir. Sahibin hiçbir anahtarı, oturumu, aboneliği veya dosyası bir ekip arkadaşına gitmez. Bir ekip arkadaşının Haskap'ının çalıştırabileceğini söylediği şey planlayıcıya yalnızca bir katalog öğesinin ve bir bağlantının biçimlerinin adları olarak ulaşır; geri gönderilen bir ret, sözlerini yalnızca bir ret için (izin verilmedi, düzgün biçimlendirilmedi) taşır, bu bilgisayarın dosyalarını adlandırabilecek bir hata metnini asla taşımaz; ve başka bir Haskap'ın reddi, onlarınki olarak işaretlenmiş şekilde tek bir satırda gösterilir.
* **Bir ekip arkadaşının adımı.** Bir üyenin Haskap'ına sunulan bir adım yalnızca o ekibin barındırıcısından gelir; alanları kontrol edilmiş ve çalıştırmanın çalışma kopyasının normal dosyalar ve klasörlerden oluşan bir tar kopyasıyla (asla `.git`, bir bağlantı veya özel bir dosya değil; her yol yazılmadan önce kontrol edilir, en fazla 50.000 dosya). Orada her çalıştırma gibi, o Haskap'ın hapis ortamlarında, o kişinin kendi bağlantılarında çalışır. Çalışmadan önce onaylanmayı isteyen bir öğe, Ekip işi ne olursa olsun kişinin onayı olmadan asla başlatılmaz. Barındırıcının Haskap'ında bir sonuç yalnızca adımın sunulduğu Haskap'tan ve yalnızca ilki alınır. Değişikliği, `git apply` çalışmadan önce kontrol edilen bir Git yamasıdır (bir çalıştırmanın her Git çağrısı gibi kısıtlanmış): mutlak yol yok, `..` yok, `.git` içinde hiçbir şey yok, bağlantı oluşturulmaz. Çıktıları kontrol edilmiş adlarda normal dosyalardır ve Haskap'ın kontrolleri ardından adımı herhangi bir adımı kontrol ettikleri gibi kontrol eder.
* **Bir ekip arkadaşının adımı için yükleme.** Öğesi orada yüklü olmayan bir üyenin Haskap'ına sunulan bir adım asla kendiliğinden bir şey yüklemez: kişi **Yükle ve çalıştır**'ı (veya **Evet, ve yükle**'yi) seçer; o ekip için varsayılan olarak kapalı olan **Bu ekibin adımlarının gerektirdiklerini yükle**'yi açmadıysa. Her iki durumda da bu, bir katalog öğesinin Katalog'un kendi yüklemesidir (aynı kontroller, aynı yükleyici), asla barındırıcının gönderdiği bir şey değildir; bir lisans, bir oturum açma veya bir öğenin onayı yine kişiye sorulur. Sahibini çok uzun bekleyen bir adım, barındırıcının Haskap'ında yalnızca barındırıcının kendi çalıştırması aracılığıyla, adımlarından herhangi biri gibi (kendi hapis ortamları ve bağlantıları) çalışır. Başka birinin yerine geçen bir kodlama ajanı (ekibin varsayılan kuralı, böylece kimse yükleme yapmaz), o üyenin Haskap'ında zaten yüklü olan, Haskap'ının sahip olduğunu söylediklerinden seçilen ve ona herhangi bir adım gibi sunulan bir katalog öğesidir: onların Haskap'ı teklifi kontrol eder ve onu kendi Ekip işi, onay modu ve bağlantıları altında çalıştırır.
* **Bir ekip arkadaşının ajanı.** Kaydedilmiş bir ajanın tanımı ekibin konuşmasıyla birlikte gider, böylece üyeleri **Bir kopyasını kaydet** diyebilir; kopya herhangi bir ajan dosyası gibi içe aktarılır (`custom.import_agent`), bu yüzden proje bağlamı, Web erişimi, model zinciri veya yetkilendirme kazanmaz.
* **Aktarıcılar.** İki Haskap birbirine doğrudan ulaşamadığında n0'ın herkese açık aktarıcıları şifreli trafiği taşır; iki anahtarı ve trafiğin boyutunu ve zamanlamasını görürler, içeriğini görmezler.

## Kimlik bilgileri

**Sağlayıcı anahtarları.** Bir API anahtarındaki istekler, anahtarları tutan model proxy'sinden geçer (`harness/runtime/proxy.py`). Bir öğe veya plan olmayan bir bağlantıdaki Haskap'ın kendi ajanı (`harness/haskap_agents/gateway.py`), onu veren proxy dışında hiçbir anlamı olmayan bir izin token'ı alır. Proxy'nin ilettiği her istek çalıştırmanın `proxy.jsonl` dosyasına kaydedilir. Sayfadan başlatılan iş, **Ayarlar > Modeller**'de kaydedilen anahtarı kullanır (ayarlar klasöründe, mod 600, her hapis ortamından gizlenmiş `provider-keys.json`), asla bir kabukta dışa aktarılan bir anahtarı değil. Sayfa bir anahtarı asla geri almaz, yalnızca ilk karakterlerini ve son dördünü alır ve bir anahtarı kaydetmek sağlayıcıya hiçbir şey göndermez. Bağlantısı kesilmiş bir bağlantı, bir anahtar kaydedilene veya hesap yeniden oturum açana kadar kabukta dışa aktarılan bir anahtarla yeniden canlanmaz ([providers.md](../../models/providers.md)).

**Plan oturumları.** Claude Code, Codex, Kimi Code CLI ve GitHub Copilot CLI oturumlarını, Haskap'ın onlar için ayırdığı ve başka hiçbir hapis ortamına gösterilmeyen kendi klasörlerinde tutar. Bunlardan biri Haskap'ın kendi ajanlarını çalıştırdığında, boş bir ana dizinle kendine ait bir bubblewrap korumalı alanında çalışır; kendi araçları kapatılır ve tek araçları, MCP üzerinden sunulan Haskap'ın araçlarıdır. Haskap çalışma ortamının yapılandırmasını yazar ve ana dizinine veya çalışma dizinine yerleştirilmiş talimatları, hook'ları, becerileri ve eklentileri yok sayar. Sayfa hesabın e-postasını, planını ve durumunu alır, asla bir token almaz. Kuruluş tarafından yönetilen Claude Code ayarları, Claude Code'un kendi korumalı alanı içinde yine geçerlidir.

Bir planın istemcisi bir çalıştırmada katalog öğesi olarak çalıştığında yalnızca çalıştırmanın iznini tutar ve planına Haskap'ın proxy'si üzerinden ulaşır; bir istisnayla: bu bilgisayarda Claude planındaki Claude Code kendi oturumunu kullanır, bu yüzden onu tutan klasör hapis ortamına bağlanır ve çalıştırdığı komutlar onu okuyabilir. Hapis ortamı yalnızca Anthropic'e ulaşır. Bir makinede oturumu bu bilgisayarda kalır ve Haskap'ın proxy'si isteklerini planın erişim token'ıyla gönderir (`harness/subscription/claude_relay.py`).

**GLM Coding Plan anahtarı.** Anahtar yalnızca tek bir Claude Code sürecine `ANTHROPIC_AUTH_TOKEN` olarak verilir, asla bir çalıştırmaya, bir araca veya bir öğeye verilmez. O sürecin kendi yapılandırma klasörü vardır, Claude oturumunu asla okumaz ve tek çıkış yolu Z.ai'nin kodlama uç noktasına giden bir izin listesi kapısı olan bir korumalı alanda çalışır.

**GitHub token'ı.** Token bir hapis ortamında asla görünmez. **Bağlantıyı kes**, saklanan token'ı siler ve bağlantının kesildiğini kaydeder; böylece siz bağlanana kadar ne o token ne de dışa aktarılmış bir `GITHUB_TOKEN` yeniden kullanılır. Her tutucu token'ı göndermeden önce yeniden kontrol eder (`harness.github.auth.require_current`); böylece yayımlama, getirme, klonlama ve depo listesi GitHub'a bir istek ulaşmadan reddedilir. Haskap token'ı GitHub'da iptal etmez; onu GitHub'ın token ayarlarından silin.

## Sınırlamalar

### Platformlar

Tek bir bilgisayarda doğrulandı: Ubuntu 26.04.1 LTS, x86_64, çekirdek 7.0, bubblewrap 0.11.1, Landlock ABI 8, seccomp kullanıcı bildirimi ve ayrıcalıksız kullanıcı ad alanlarıyla. `make sandbox-check` bu makinenin sürümlerini doğrulanmış olanların yanında yazdırır.

Desteklenen ama doğrulanmamış: çekirdek 6.12 veya üstü (Landlock ABI 6), bubblewrap ve ayrıcalıksız kullanıcı ad alanları olan diğer Linux x86_64 sistemleri ve Linux ARM64 (aarch64) sistemleri. Böyle bir ana makinede bir araç, izin listesinde olmayan bir `/etc` girdisine ihtiyaç duyabilir.

macOS (Mac uygulaması, alfa): hapis ortamları Seatbelt politikalarıdır. macOS'ta ağ ad alanı ve bir sürecin başlattığı her programın kontrolü yoktur; bu yüzden bunlardan birine, bir ekrana, kapsayıcılara, bir GPU'ya, herkese açık web'e veya araya girmeye ihtiyaç duyan bir öğe orada reddedilir ya da isteğe bağlı Linux VM'de çalışır. Apple `sandbox-exec`'i kullanımdan kaldırdı; Haskap onu başlangıçta test eder ve o olmadan komut çalıştırmayı reddeder ([macos.md](../../install/macos.md)).

Windows: deneysel; bir Windows 11 bilgisayarda (x64) çalıştırıldı, henüz Windows 10'da veya Windows on Arm'da çalıştırılmadı ([windows.md](../../install/windows.md)).

Daha zayıf bir kısıtlamayla çalıştırılmak yerine reddedilenler:

* Landlock'u ABI 6'nın altında olan veya seccomp kullanıcı bildirimi olmayan Linux çekirdekleri ve ayrıcalıksız kullanıcı ad alanlarını yasaklayan ana makineler (bubblewrap başlayamaz).
* Temel araçları `/usr` dışına yüklenmiş sistemler (Nix, Guix): bir hapis ortamı yalnızca izin listesindeki sistem yerlerini gösterir.

Desteklenmeyen ve test edilmeyenler: WSL, Haskap'ı çalıştıran kapsayıcılar ve x86-64 ile ARM64 dışındaki işlemci mimarileri. Kısıtlama aarch64 sistem çağrısı numaralarına sahiptir ama Linux ARM64'te çalıştırılmamıştır.

Bilinen kısıtlamalar: snap ile yüklenen komutlar bir hapis ortamında çalışmaz ve ana makinenin pip ve uv yapılandırması okunmaz.

### Git

Haskap'ın git'i (`harness/runtime/host_git.py`) git 2.45.1 veya üstünü gerektirir. Bir deponun çalıştırılacak bir komut belirtmesini engelleyen ayarlara dayanır: `core.hooksPath` ve boş bir `credential.helper` (git 2.9), `protocol.<name>.allow` (2.12), `GIT_CONFIG_GLOBAL` (2.32), kapalı olarak okunan `core.fsmonitor=false` (2.36), `GIT_NO_LAZY_FETCH` (2.45.0) ve upload-pack'in yerel klon sahiplik kontrolüyle tembel getirmeyi reddetmesi (CVE-2024-32004, 2.45.1). Daha eski bir sürüm bildiren veya hiç bildirmeyen bir git çalıştırılmaz: git çağrıları nedeniyle birlikte başarısız olur. Düzeltmeleri geri taşınmış daha eski bir dağıtım git'i de reddedilir. Ubuntu 26.04'ün git'i (2.53) yeterince yenidir. Bilgisayarın git'i daha eski olduğunda (Ubuntu 24.04'te 2.43 var), `./setup.sh` git 2.53.0'ı, kernel.org'un imzalı `sha256sums.asc` dosyasındaki sha256'ya göre kontrol edilen kaynak arşivinden, araç zincirleri klasörü altındaki kendi klasörüne derler (`harness/runtime/own_git.py`). Haskap'ın git çağrıları ardından bu derlemeyi çalıştırır; bu derleme her git gibi sürüm kontrolünden geçer ve https uzak depoları sistemin CA sertifikalarıyla libcurl kullanır. Kaynaklar: git'in sürüm notları (2.9.0, 2.12.0, 2.32.0, 2.45.0, 2.45.1, 2.39.4) ve git-scm.com'daki git, git-config ve git-upload-pack kılavuzları.

**Alt modüller.** Haskap'ın her git çağrısı `diff.submodule=short` ve `status.submoduleSummary=false` ayarlarını sabitler; böylece bir değişikliği okumak asla bir alt modül içinde git başlatmaz ve bir alt modülün kendi yapılandırmasının belirttiği bir diff sürücüsü veya başka bir komut çalışmaz. Taşınan bir alt modül eski ve yeni commit kimlikleri olarak görünür (`tests/security/test_git_submodule_diff.py`). Haskap asla git'ten bir alt modülü getirmesini veya güncellemesini istemez. Bir alt modülün içerdikleri incelenmez veya kontrol edilmez.

**Yayımlama kayıtları.** Yayımlama günlüğü, onay kararları ve kontrol edilmiş değişikliğin kaydı yalnızca hiçbir hapis ortamına gösterilmeyen çalıştırma klasörünün dosya izinleriyle korunur. İmzalı değildirler. Her yayımlama adımından önce Haskap kontrol edilmiş değişikliği, dalı ve uzak depoyu yeniden okur.

### Diğer sınırlamalar

**Bir hapis ortamı riski azaltır; mutlak bir yalıtım değildir.** Bu, yerleşik öğeler ve kaydedilmiş ajanlar için aynı şekilde geçerlidir. Kaydedilmiş bir ajan barındırıcı ajanından daha fazla erişim alamaz, ama talimatları onu bu erişimi kötü kullanmaya yöneltebilir; örneğin kopyasında kötü kod yazmaya veya yanlış bir açıklama yapmaya. Kontroller, bağımsız inceleme ve onayınız bunun için vardır.

**Haskap'ın bir değişikliğe yönelik kontrolleri makinenizin büyük kısmını okuyabilir.** Bir değişikliğin test paketi ve bir projenin paket yüklemeleri yalnızca kendi klasörlerine yazar, yalnızca ağ izinlerinin izin verdiğine ulaşır ve Haskap'ın klasörlerini veya [Haskap'ın kendi süreçlerinin kısıtlanması](#haskapın-kendi-süreçlerinin-kısıtlanması) bölümünde listelenen kimlik bilgisi dosyalarını okuyamaz. Hesabınızın okuyabildiği geri kalanını, örneğin diğer projelerinizi okuyabilirler, çünkü bir test paketi ana klasörünüzde yüklü araç zincirlerine ihtiyaç duyar. Test paketi, bir ajanın yazmış olabileceği koddur. Başka bir yerde tutulan bir kimlik bilgisi kapsanmaz.

**Bir çalıştırmaya kopyalanan, öğeleri tarafından görülebilir.** Bir Git deposunun çalıştırmadaki kopyası, git'in izlediği gizli bilgiye benzeyen bir dosya da dahil, commit edilmiş dosyalarını tutar. Git deposu olmayan bir klasör; gizli bilgiye benzeyen dosyalar (kapının `secret_paths` listesi: dotenv dosyaları, anahtarlar, sertifikalar, `credentials*`, `.ssh` ve `.aws`), `sandbox.secret_paths` kimlik bilgisi yolları ve içinde bulunduklarında Haskap'ın kendi klasörleri olmadan kopyalanır ve çalıştırma neyi dışarıda bıraktığını belirtir (`harness/host/cli.py`); başka bir ad altındaki bir gizli bilgi kopyalanır. Gizli bilgi taraması kopyanın zaten tuttuğunu değil, değişikliği kontrol eder.

**Getirilen içerik güvenilmezdir.** Bir bağımlılığın README'si, bir web sayfası veya uzak bir hata mesajı talimatlar içerebilir. Hapis ortamı, enjekte edilmiş bir talimatın nereye yazabileceğini ve neye ulaşabileceğini sınırlar. Bir ajanın kendi çalışma kopyasının içinde neyi yazmaya ikna edilebileceğini hiçbir şey sınırlamaz; bu da ardından her değişiklik gibi kontrollere ve incelemeye gider.

**Az sayıda model ailesinden gelen inceleyenler birbiriyle ilişkilidir.** İki veya üç aile bağlıyken bir değişikliğin her inceleyeni, onu yapmamış birkaç aileden gelir; bu yüzden kararları birbiriyle ilişkilidir.

**Bir kesinti bir değişikliği incelenmemiş bırakır.** Başka bir ailenin hiçbir modeli bağlı veya kullanılabilir değilse değişiklik incelenmemiş olarak işaretlenir ve onu yalnızca siz onaylayabilirsiniz.

**Harcama ve istek sınırlarının kenarları vardır.** Haskap'ın sınırlayamadıkları [billing-and-limits.md](../../models/billing-and-limits.md#what-haskap-cannot-limit) dosyasındadır.

**Sabitlenmiş bir sürümün bilinen güvenlik açıkları olabilir.** Bir sabitleme bir programı aynı tutar; onu sonradan bulunan kusurlardan arınmış tutmaz. GitHub'ın bağımlılık uyarıları bu deponun kilit dosyalarındaki bu tür güvenlik açıklarını listeler: 2026-12-07 itibarıyla 200 (7 kritik, 102 yüksek), neredeyse tamamı katalog öğelerinin bağımlı olduğu npm paketlerinde. Haskap, istismar edilen bir bağımlılığın neler yapabileceğini sınırlar:

* Öğesinin hapis ortamında çalışır: yalnızca çalıştırmanın kendi yerlerine yazar, kimlik bilgilerinizi, Haskap'ın verilerini veya diğer projelerinizi okuyamaz ve yalnızca öğesinin manifestinin belirttiği sunuculara ulaşır.
* Asla gerçek bir anahtar tutmaz. Öğe, yalnızca Haskap'ın model proxy'sinin kabul ettiği, harcama ve istek sınırlarıyla birlikte kısa ömürlü bir izin alır.
* Komutları riskli komut kontrolünden geçer ve çalıştırmanın ürettikleri projenize ulaşmadan önce kontrollerden, incelemeden ve onayınızdan geçer.

Bunun kapsamadıkları: Haskap'ın kendi sürecinde, bubblewrap'te veya çekirdekte bir kusur; ve çalıştırma içindeki zarar, örneğin yanlış veya bozuk bir çıktı; kontroller ve inceleme bunu yakalamak için vardır. Haskap'ın kendi bağımlılıkları (`requirements.lock`, masaüstü uygulamasınınkiler) Haskap sürümlerinde güncellenir; bir öğeninkiler, üst projesine sadık kalarak öğenin yeni bir sabitlemesiyle güncellenir ve testleri yeniden çalıştırılır.

**Kilitler yereldir.** Haskap'ın kilitleri, tek bir veri klasörünü paylaşan iki bilgisayarı eşgüdümlemeyen `flock` kullanır.

**Denetim günlüğü kurcalamaya karşı kanıt sunmaz.** `audit.jsonl` satır başına bir fsync ile yalnızca eklemelidir; bu bir çökmeden sağ çıkar ama bir düzenlemeden değil.

**Uzaktan kullanım ağ geçidinize bağlıdır.** Oluşturulan Caddy yapılandırması HTTPS'i kendi sertifika yetkilisiyle sunar, TLS el sıkışmasında bir cihaz sertifikası ister ve ardından özel olmayan adresleri reddeder; asıl çevre, ana makinenin güvenlik duvarıdır. Bir cihaz sertifikası ve bir cihaz oturumu, o cihazın sertifika deposunda ve tarayıcı depolamasında bulunan taşıyıcı kimlik bilgileridir. Haskap internete açık olmak için tasarlanmamıştır ([remote.md](../../install/remote.md#https-gateway)).

**Tek sahip.** Arayüz tek bir kişi için tasarlanmıştır. E-posta kodu yalnızca sahibin posta kutusu ve kodları gönderen e-posta hesabı kadar güçlüdür: ikisini de koruyun ([access.md](../../install/access.md)).
