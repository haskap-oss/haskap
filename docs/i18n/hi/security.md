# सुरक्षा मॉडल

[English](../../reference/security.md) · [简体中文](../zh-CN/security.md) · [Español](../es/security.md) · **हिन्दी** · [Português (Brasil)](../pt-BR/security.md) · [Français](../fr/security.md) · [日本語](../ja/security.md) · [한국어](../ko/security.md) · [Deutsch](../de/security.md) · [עברית](../he/security.md) · [العربية](../ar/security.md) · [Bahasa Indonesia](../id/security.md) · [Русский](../ru/security.md) · [Türkçe](../tr/security.md) · [Tiếng Việt](../vi/security.md) · [Polski](../pl/security.md)

यह अंग्रेज़ी दस्तावेज़ [security.md](../../reference/security.md) का अनुवाद है; जहाँ दोनों में अंतर हो, वहाँ अंग्रेज़ी संस्करण सही माना जाए।

यह पेज बताता है कि Haskap क्या लागू करता है, कैसे करता है, और किन चीज़ों से
सुरक्षा नहीं देता। अंतिम प्रमाण code है: जहाँ यह पेज और code अलग बात कहें, वहाँ
code सही है। क्या verify किया गया, और किस हद तक, यह
[capabilities.md](../../reference/capabilities.md) में है।

## क्या लागू किया जाता है

**आपकी repository सिर्फ़ उन्हीं steps से बदलती है जिन्हें आप मंज़ूरी देते हैं।** रन आपकी
repository की अपनी copy में काम करता है, जो रन के फ़ोल्डर में बनती है (`harness/host/cli.py`):
उसकी committed स्थिति का clone, या ऐसे फ़ोल्डर की copy जो Git repository नहीं है। आपके
working tree, index और checked-out branch में कभी कुछ नहीं लिखा जाता। किसी code बदलाव को
मंज़ूरी तभी दी जा सकती है जब ठीक उसी बदलाव पर Haskap की जाँचें pass हुई हों और उसके बाद copy
में कुछ न बदला हो (`harness/host/apply.py`)। मंज़ूर किया गया बदलाव आपकी repository में
`haskap/<run>` branch बन जाता है, जिसमें जाँचा गया commit होता है। GitHub पर मौजूद project के
लिए **Approve** (मंज़ूरी दें) उस branch को push भी करता है और pull request खोलता है, जब तक
**When you approve, open a pull request** बंद न हो; **Merge** एक अलग step है। Haskap कभी
force-push नहीं करता, कभी default branch को head branch के रूप में इस्तेमाल नहीं करता, किसी
मौजूदा branch को सिर्फ़ fast-forward से update करता है (उसी pull request पर अगला round), और
merge सिर्फ़ तब करता है जब GitHub बताए कि merge की हर पूर्व-शर्त पूरी है, सिर्फ़ तब तक जब तक
pull request का head अब भी मंज़ूर किया गया commit हो, और बिना किसी administrator bypass के
(`harness/host/publish.py`)। हर step पर
आपके एक बार दबाने के नियम का एक ही अपवाद है: बातचीत में आपकी की हुई कोई स्थायी request, जैसे
"green होते ही merge कर देना": तब Haskap उन पूर्व-शर्तों के पूरी होते ही merge कर देता है
(`harness/ui/run_finish.py`)। देखें
[Publishing](../../guides/workflows.md#publishing)।

**आपका approval mode कभी सब कुछ मंज़ूर नहीं करता।** Mode (**Ask**, **Checks
pass** या **Full auto**) तय करता है कि Haskap आपसे कब पूछे
(`harness/runtime/approval_settings.py`)। Mode चाहे जो हो, Haskap आपसे पूछता है: ऐसे रन के
लिए जिसकी entries असली दुनिया में कुछ कर सकती हैं (risk tier R3), ऐसे बदलाव के लिए जिसका
review दूसरी family के किसी model ने नहीं किया, और GitHub origin वाले project में बदलाव के
लिए। मंज़ूरी कभी किसी जाँच की जगह नहीं लेती: जिस बदलाव की जाँचें pass नहीं हुईं, वह लागू
नहीं किया जा सकता।

**Installation pinned है।** `./setup.sh` जिस uv को download करता है उसे एक
pinned sha256 से जाँचता है, Python packages को `requirements.lock` से install करता है और हर
package को उसके hash से जाँचता है, और हर runtime (Node, Codex,
Kimi Code CLI, Claude Code, GitHub Copilot CLI) और हर catalog entry को
तभी install करता है जब वह `config/toolchains.yaml` में दिए digests जाँच लेता है। Google Chrome
Google की apt repository से आता है, जिसकी signing key fingerprint से pinned है। Setup sudo का
इस्तेमाल सिर्फ़ system packages के लिए और Incus के एक बार के setup के लिए करता है।

**हर प्रोग्राम पिन क्यों है और कभी अपने आप अपडेट क्यों नहीं होता।** हर कैटलॉग एंट्री अपने मूल प्रोजेक्ट के एक तय commit पर पिन है (उसके tree hash से जाँची हुई), उसकी हर निर्भरता एक तय संस्करण और hash पर (उसकी lockfiles), और हर रनटाइम अपने digests पर। तीन कारण:

* जो चलता है, वह ठीक वही है जो जाँचा गया था। कोई छेड़छाड़ वाला रिलीज़, हाईजैक किया गया पैकेज या बदला हुआ डाउनलोड किसी अपडेट के ज़रिए आपके कंप्यूटर तक नहीं पहुँच सकता, क्योंकि जिसका hash पिन से मेल नहीं खाता, वह इंस्टॉल ही नहीं होता।
* Haskap के नियंत्रण ठीक उसी संस्करण के लिए लिखे गए हैं। किसी एंट्री का adapter उसके विकल्प, उसका कॉन्फ़िगरेशन, वे hosts जिन तक वह पहुँचती है, उसके दिए टूल और वे hooks जानता है जिनसे Haskap उसके कमांड जाँचता है। नया रिलीज़ कोई विकल्प का नाम बदल सकता है, नए host तक पहुँच सकता है, टूल जोड़ सकता है, किसी hook का फ़ॉर्मेट बदल सकता है या खुद-अपडेट या telemetry ला सकता है। तब उसका jail, उसकी allow-list और उसकी जाँचें उसके लिए गलत होंगी: कुछ सुविधाएँ काम करना बंद कर देंगी, और कुछ नया बिना जाँचे रह सकता है।
* यह हर जगह एक जैसा चलता है। एक ही एंट्री हर कंप्यूटर पर वही फ़ाइलें इंस्टॉल करती है, इसलिए जो जाँचा गया, वही आप चलाते हैं।

इसलिए Haskap हर एंट्री का अपना खुद-अपडेट बंद कर देता है (Typst का `typst update`, Godot AI का प्लगइन अपडेटर, किसी इंस्टॉल स्क्रिप्ट की अपडेट जाँच), और मूल प्रोजेक्ट का नया रिलीज़ आप तक Haskap के किसी रिलीज़ में नए पिन के रूप में पहुँचता है: उसका adapter उसके साथ जाँचा जाता है, उसके digests दर्ज होते हैं और उसके टेस्ट फिर से चलते हैं। पिन किससे नहीं बचाता, यह [अन्य सीमाएँ](#अन्य-सीमाएँ) में है।

**हर एजेंट और catalog entry एक jail में चलती है।** हर catalog entry, host एजेंट (Claude
Code, Codex और बाक़ी) का हर turn, हर saved एजेंट का turn और किसी entry से निकाला गया हर एजेंट
अपनी अलग jail में चलता है, जिसे रन का entry broker शुरू करता है
(`harness/entries/broker.py`, `harness/runtime/jail.py`)। Linux पर jail bubblewrap है; macOS
पर एक deny-by-default Seatbelt policy; Windows पर (experimental) एक job
object के अंदर एक AppContainer। Haskap के अपने एजेंट (planner और बातचीत के guests) अपने plan
का client उसके अपने bubblewrap sandbox में चलाते हैं, सिर्फ़ Haskap के tools के साथ। जहाँ jail
नहीं बन पाती, वहाँ कुछ भी शुरू नहीं होता। देखें [Sandbox](#sandbox)।

**Catalog entries भी उन्हीं नियंत्रणों में चलती हैं।** हर catalog entry एक
pinned, बिना बदलाव वाला open-source project है। उसकी jail क्या पढ़ और लिख सकती है, यह broker
तय करता है, रन नहीं: entry का installation, उसका adapter फ़ोल्डर और रन की अपनी writable
जगहें। Entry की model requests Haskap के model proxy से होकर एक ऐसे grant पर जाती हैं जो
keep-alive न मिलने पर expire हो जाता है और entry ख़त्म होने पर revoke हो जाता है, इसलिए ख़र्च
और request की सीमाएँ लागू होती हैं। उसके commands Haskap के जोखिम भरे command की जाँच
(`harness/entries/risk_service.py`) से गुज़रते हैं, जो fail closed होती है; जिस entry में इसके
लिए कोई hook नहीं है, उसे kernel पर जाँचा जाता है, हर उस program पर जो वह शुरू करती है
(`harness/runtime/execve_guard.py`; Linux पर यह काम एक छोटा Rust प्रोग्राम, `harness/platform/linux/command-check`, जेल की पैरेंट प्रोसेस के रूप में करता है, बीच में Python के बिना)। जिस entry को अपने hosts तक पहुँचना हो, उसे ठीक वही hosts
मिलते हैं जो उसका manifest बताता है, एक allow-list वाले रास्ते से
(`harness/entries/way_out.py`); बाक़ी सब अस्वीकार होता है और रिकॉर्ड किया जाता है। Entry का
browser कोई login, payment या purchase करने वाला हो, तो entry तब तक रुकी रहती है जब तक आप जवाब
न दें, approval mode चाहे जो हो (`harness/entries/browser_approval.py`)। Request का body उसके
Content-Type के अनुसार पढ़ा जाता है, और जो body पढ़ा न जा सके उसे login माना जाता है। एक
मंज़ूरी उसी origin पर उसी तरह की action को 30 सेकंड तक cover करती है। देखें
[What every entry gets](../../guides/entries.md#what-every-entry-gets)।

**Network access एक नामित अनुमति है।** Jail का अपना कोई नेटवर्क नहीं होता, सिर्फ़ बाहर
जाने का उसका एक रास्ता। Haskap जिस code पर भरोसा नहीं करता, उस पर ख़ुद शुरू की गई हर process
को एक नेटवर्क अनुमति मिलती है, जो इस बात से तय होती है कि process क्या है। देखें
[नेटवर्क अनुमतियाँ](#नेटवर्क-अनुमतियाँ)।

**Provider keys और GitHub token कभी एजेंट तक नहीं पहुँचते।** Provider keys model proxy में
रहती हैं, जो entry को सिर्फ़ एक grant token देता है; GitHub token publishing के पास रहता है।
एक plan sign-in अपवाद है: Claude plan पर Claude Code अपना sign-in अपनी jail में रखता है। देखें
[Credentials](#credentials)।

**ख़र्च और request की सीमाएँ proxy पर लागू होती हैं।** API key पर हर request Haskap के model
proxy (`harness/runtime/proxy.py`) से होकर जाती है, जो request भेजने से पहले उसके सबसे ज़्यादा
संभावित ख़र्च को रन की spending limit में से रोक (hold) लेता है और जवाब जितना बताता है उतना
charge करता है। आपकी API keys पर भेजी गई हर चीज़ पर एक daily cap set की जा सकती है
(`harness/runtime/key_spend_cap.py`), और हर entry run की model requests की एक सीमा होती है
(`harness/runtime/request_limit.py`)। जो request किसी सीमा को पार करती, वह बिना भेजे अस्वीकार
कर दी जाती है। देखें
[billing-and-limits.md](../../models/billing-and-limits.md)।

**Code बदलाव को मंज़ूरी से पहले जाँचा जाता है।** रन का check step बदलाव को commit करता है और
उसे Haskap की अपनी एक repository में freeze करता है, फिर उस frozen commit को जाँचता है
(`harness/host/checks.py`): उसकी फ़ाइलों पर test suite, revert-and-rerun जाँच कि बदलाव के बिना
उसके tests fail होते हैं, वे tests जिन्हें task पहले fail और बाद में pass होने वाला बताता है,
secret scan, dependency जाँच, denylisted paths, संरक्षित paths, size limits, reviewer coverage
और consensus। नीचे दिए reviews के अलावा, जाँचें किसी model से नहीं पूछतीं। फ़ैसला करने वाला
gate (`harness/checks/gate.py`) सादा code है जो कोई model SDK या HTTP client import नहीं करता
(`tests/review_gate/test_gate_is_deterministic.py`)। हर decision path fail closed है: timeout,
error या ऐसा output जिसे parse न किया जा सके, अस्वीकृति है।

**Review दूसरी model family करती है, बिना यह जाने कि बदलाव किसने किया।** ज़्यादा से ज़्यादा दो
reviewers में से हर एक बदलाव को अपनी working copy में पढ़ता है और एक verdict लिखता है।
Reviewer कभी उस model family का नहीं होता जिसके किसी model ने बदलाव पर काम किया
(`harness/review/families.py`)। उसे बदलाव इस तरह दिखाया जाता है कि उसे बनाने वाले models और
entries के नाम हटा दिए गए हों, और denylisted फ़ाइलों के बिना, जिनके बारे में नाम से बताया जाता
है कि उन्हें रोका गया है (`harness/review/blind.py`)। वह दूसरे reviewer का verdict नहीं देखता।
जब दूसरी family का कोई model connected नहीं होता, तो बदलाव को not reviewed (review नहीं हुआ)
चिह्नित किया जाता है, और सिर्फ़ आप उसे मंज़ूरी दे सकते हैं। Code के अलावा दूसरे नतीजों (कोई
document, कोई report) का review भी दूसरी family का कोई model करता है, और report के quotations
उन sources में खोजे जाते हैं जिनका वे हवाला देते हैं (`harness/host/graph.py`)।

**हर block मायने रखता है।** Reviewer का block उस बदलाव की मंज़ूरी रोक देता है, उसका सबूत
चाहे जो हो।

**रन अपना workflow बनाए रखता है।** रन जिस workflow को चलाता है उसे उसके digest के साथ save
करता है, और अपने model, limits और check settings भी (`host/run.json`); resume उसी saved
workflow को आगे बढ़ाता है, उसके किसी बाद के edit को नहीं। Workflow का हर loop सीमित है, और रन
के steps की कुल संख्या भी (`harness/host/workflow.py`)।

**Haskap जो दिखाता और याद रखता है, वह redact किया जाता है।** Haskap के अपने tool calls का
रिकॉर्ड हर call के arguments का एक छोटा सारांश रखता है, कभी किसी फ़ाइल का content नहीं, और
secret जैसे दिखने वाले strings हटा दिए जाते हैं (`harness/haskap_agents/activity.py`)। Project
context उसी redaction के साथ run records से बनता है, और कभी request logs, keys, grants या
outputs के content से नहीं (`harness/context/project_sources.py`)। दोनों
`harness/record/redaction.py` इस्तेमाल करते हैं।

**Attach किए गए documents data हैं।** बातचीत में attach की गई PDF, तस्वीर या text फ़ाइल को एक
worker पढ़ता है जो Landlock और seccomp से confined होता है, बिना नेटवर्क के, सिर्फ़ अपने
फ़ोल्डर में लिखता है, और उस पर एक समय सीमा और एक address-space सीमा होती है
(`harness/documents/attach_worker.py`)। Haskap को उसका text इस label के साथ मिलता है कि यह
reference material है, जो उसके instructions या permissions नहीं बदल सकता।

**Haskap के अपने file tools पढ़ते हैं और query करते हैं।** `read_document` या `query_data` की
हर call एक नई confined process है: कोई नेटवर्क नहीं, सिर्फ़ बातचीत के attachments और उसका
workspace पढ़ना, सिर्फ़ अपने एक scratch फ़ोल्डर में लिखना, और CPU time, memory, समय, output और
file size पर सीमाएँ (`harness/documents/confined.py`)। SQLite database read-only खोला जाता है,
और एक authorizer हर उस statement को अस्वीकार करता है जो लिखता है, कोई database attach करता है
या कोई extension load करता है। Haskap के workspace में कोई command पहले जोखिम भरे command की
जाँच से गुज़रता है, फिर confined चलता है: वह सिर्फ़ workspace में लिखता है, उसके पास नेटवर्क
नहीं होता और वह Haskap का data, settings या आपका home फ़ोल्डर नहीं पढ़ सकता
(`harness/haskap_agents/workspace.py`, `harness/runtime/confined_driver.py`)।

**Saved एजेंटों और workflows को built-in वालों से ज़्यादा कुछ नहीं मिलता।** Saved एजेंट का turn
उसी jail में, उन्हीं नियंत्रणों के साथ, host एजेंट का turn है। उसकी capabilities, जो एक बंद
सूची से पढ़ी जाती हैं और कभी text से नहीं, host एजेंट के tools को सिर्फ़ घटाती हैं, और उसकी
limits किसी step की limits को कम कर सकती हैं, कभी बढ़ा नहीं सकतीं
(`harness/host/saved_agents.py`)। **Edit files** के बिना वह अपनी अलग copy में काम करता है, रन
की copy में नहीं। Import किया गया एजेंट कभी project context या Web access साथ नहीं लाता
(`harness/catalog/custom.py`)। Saved workflow steps की एक सूची है: उसके साथ कोई authorization
नहीं आता, और उससे आया code बदलाव भी आपकी repository तक सिर्फ़ Haskap की जाँचों और एक मंज़ूरी
के ज़रिए पहुँचता है। Import पहले जाँचा जाता है और जब तक आप **Import** नहीं चुनते, कुछ नहीं
लिखता। देखें [Custom agents](../../guides/agents.md#custom-agents) और
[Custom workflows](../../guides/workflows.md#custom-workflows)।

**हर request के लिए owner का session चाहिए।** Sign-in के steps को छोड़कर हर route
के लिए owner का session चाहिए, चाहे request execution कंप्यूटर पर हो, SSH
tunnel से आए या HTTPS gateway से। Session के लिए owner का
password और owner के पते पर email किया गया code चाहिए। देखें
[access.md](../../install/access.md#signing-in)।

**Gateway सिर्फ़ certificate वाले devices को अंदर आने देता है।** HTTPS gateway TLS handshake
के दौरान हर browser से एक device certificate माँगता है और सिर्फ़ वही स्वीकार करता है जिसे
Haskap की अपनी certificate authority ने sign किया हो और जो अब भी Haskap की सूची में हो। उसके
बिना handshake विफल हो जाता है और Haskap का कुछ भी जवाब नहीं देता, sign-in page भी नहीं;
sign-in उसके ऊपर भी लागू रहता है। Authority की private key Haskap के settings फ़ोल्डर में रहती
है (mode 0600), हर एजेंट से छिपी हुई। किसी device की key एक बार password से सुरक्षित `.p12`
फ़ाइल में जाती है और रखी नहीं जाती। Certificate revoke करना तुरंत लागू होता है: Haskap अगली
request पर उसे अस्वीकार करता है, और gateway नई सूची के साथ restart होता है। देखें
[remote.md](../../install/remote.md#device-certificates)।

## Sandbox

### Jails

Linux पर jail एक bubblewrap sandbox है, जिसे `harness/runtime/jail.py` बनाता है और शुरू होने
से पहले `confine_check.jailed` जाँचता है:

* **उसके अपने namespaces।** वह अपने parent के साथ ख़त्म हो जाती है और उसका अपना session और
  अपने PID, IPC और UTS namespaces होते हैं, नए `/proc`, `/dev`, `/tmp` और `/run` के साथ, ताकि
  कोई host process (UI server, रन का supervisor) `/proc` में न दिखे।
* **सिर्फ़ वे system जगहें जिनकी उसे ज़रूरत है, read-only**
  (`harness/runtime/host_view.py`): `/usr` और उसके बगल के links, और `/etc` की वे entries जिन्हें
  इसके tools पढ़ते हैं, हर एक अपने कारण के साथ सूचीबद्ध। Entry की jail में `/etc/passwd` और
  `/etc/group` में सिर्फ़ root, आपका और nobody का नाम है। `/opt`, `/srv`, `/mnt`, `/media`,
  `/var` या किसी दूसरे व्यक्ति की home directory के नीचे का कुछ भी नहीं दिखाया जाता।
* **Credentials रखने वाले फ़ोल्डर पूरे के पूरे छिपाए जाते हैं।** जहाँ भी view उनमें से किसी
  को दिखाता, वहाँ `/root`, `/home`, `/run`, `/etc/ssl/private`, `/etc/pki` के नीचे के
  private-key फ़ोल्डर, `/etc/ssh`, और `/etc` तथा `/var/lib` के नीचे के container, cluster और
  credential फ़ोल्डर एक खाली फ़ोल्डर होते हैं। कोई secret इसलिए छिपता है कि वह किस फ़ोल्डर में
  है, इसलिए नहीं कि उसका नाम सूची में है।
* **आपकी home directory एक खाली फ़ोल्डर है।** Haskap के data और settings फ़ोल्डर नहीं
  दिखाए जाते; सिर्फ़ वे paths bind किए जाते हैं जिनके नाम broker देता है: entry का
  installation, उसका pinned source और adapter, और रन की अपनी जगहें।
* **अपना कोई नेटवर्क नहीं।** बाहर जाने का उसका एकमात्र रास्ता एक forwarder के पीछे एक Unix
  socket है (देखें [Process के हिसाब से नेटवर्क](#process-के-हिसाब-से-नेटवर्क))। नेटवर्क न होने
  पर host का resolver भी छिपा रहता है।
* **Haskap का लिखा environment।** Program को उसका environment एक inherited file descriptor के
  ज़रिए मिलता है, ताकि bubblewrap और forwarder अपने environment में कभी कोई token न रखें। आपके
  shell का कोई variable उस तक नहीं पहुँचता, जब तक adapter उसका नाम न ले।
* **कोई core dump नहीं।** Jail की कोई process, और Haskap उसके लिए जो कुछ भी शुरू करता है,
  core dump नहीं लिख सकती, जिसमें उसकी memory और tokens होते।
* **जो उसके manifest को चाहिए, वरना कुछ नहीं।** Root के रूप में किसी container की pinned
  image, GPU के device nodes, उसका अपना display या browser सिर्फ़ manifest के आधार पर जोड़े जाते
  हैं (`harness/entries/needs.py`)। जो ज़रूरत यह कंप्यूटर पूरी नहीं कर सकता, उसके कारण entry
  अस्वीकार होती है; उसे कभी छोड़ा नहीं जाता।

Haskap के अपने एजेंट चलाने वाले plan clients (`harness/subscription/claude_code.py`,
`codex_runtime.py` और बाक़ी) को उसी तरह का bubblewrap sandbox मिलता है, खाली home और उनके अपने
फ़ोल्डर के साथ। जो client अपने provider को ख़ुद call करता है (Claude plan पर Claude Code), वह
कंप्यूटर का नेटवर्क साझा करता है; उसके अपने tools बंद रहते हैं, इसलिए वहाँ model के पास कोई
shell नहीं होता।

macOS पर वही jail एक deny-by-default Seatbelt policy है, जिसे `sandbox-exec` आपके रूप में शुरू
करता है (`harness/platform/macos/macos_jail.py`); Windows पर यह launch का अपना AppContainer है, एक job
object के अंदर (`harness/platform/windows/windows_jail.py`)। दोनों में namespaces नहीं हैं, इसलिए
bubblewrap जो चीज़ों को जगह पर रखकर करता है, वह यहाँ उनके नाम लेकर किया जाता है, और जिसके लिए
platform में कोई रूप नहीं है, वह कुछ भी शुरू होने से पहले अस्वीकार कर दिया जाता है। देखें
[macos.md](../../install/macos.md) और [windows.md](../../install/windows.md)।

किसी machine पर रखा गया step वहाँ अपने अलग Incus instance में चलता है, उन्हीं नियंत्रणों के
साथ ([machines.md](../../guides/machines.md))।

**इसकी जाँच।** `make sandbox-check` (`harness sandbox-check`) एक ऐसी jail में probe शुरू करता है
जो उसी तरह बनी है जैसे किसी catalog entry की jail बनती है (`harness/runtime/jail.py`), और Haskap
जिन credential paths को पहुँच से बाहर रखता है (`sandbox.secret_paths`: GitHub token, save की गई keys
और sign-ins, SSH, git, gh, netrc, Docker, GnuPG, keyrings) उनमें से हर एक के लिए और इस कंप्यूटर
के हर daemon socket के लिए दिखाता है कि jail उस तक पहुँच सकती है या नहीं। फिर यह Haskap की अपनी
processes के हर confinement के ज़रिए एक probe शुरू करता है और जाँचता है कि हर एक अपने बारे में
क्या बताता है (`harness/runtime/confine_check.py`)। कुछ भी पहुँच में हो, या कोई probe fail हो, तो
उसे "contained नहीं" के रूप में बताया जाता है (exit status 7)।
यह verified platform के बगल में इस मशीन का platform भी दिखाता है।

### Haskap की अपनी processes का confinement

Haskap जिस code पर भरोसा नहीं करता, उस पर ख़ुद शुरू की गई processes को वह, किसी भी jail के
बाहर, Landlock और एक seccomp filter से confine करता है (`harness/runtime/confine.py`): किसी
बदलाव का test suite और उसके re-runs (`harness/runtime/testing.py`,
`harness/checks/efficacy.py`), किसी entry के लिए project के घोषित Python packages के installs
(`adapters/_shared/project_deps.py`), attachment reader, document tools, archive readers,
Haskap के workspace में commands, working copy में git और local model का model server।

* **Landlock ABI 6 या उससे नया** writes को process के अपने फ़ोल्डर और एक scratch फ़ोल्डर तक
  सीमित करता है, और signals तथा abstract Unix sockets का दायरा उसी confinement तक रखता है।
  किसी बदलाव का test suite, package installs और attachment reader अपने फ़ोल्डर और installed
  toolchains से आगे Haskap का data, settings, state और cache नहीं पढ़ सकते, और न ही
  `sandbox.secret_paths` की credential फ़ाइलें (SSH, git, gh, netrc, Docker, GnuPG, keyrings,
  plans के sign-ins) (`harness/runtime/untrusted.py`)। Attachment reader, document tools और
  workspace commands आपका home फ़ोल्डर या `/tmp` भी नहीं पढ़ सकते
  (`harness/runtime/confined_driver.py`)।
* **User notification वाला seccomp filter** हर `connect`, `bind`
  और `listen` को process के बाहर के एक supervisor के पास भेजता है
  ([Kernel क्या लागू करता है](#kernel-क्या-लागू-करता-है))।
* **एक allow-listed environment।** Process को ऐसे variables नहीं मिलते जिनके नाम किसी secret
  की ओर इशारा करते हैं या उस तक ले जाते हैं (`*_TOKEN`, `*_SECRET`, `*_PASSWORD`,
  `*_API_KEY`, `AWS_*`, `KUBECONFIG`, `DOCKER_*` और अन्य), न ही `GITHUB_TOKEN`,
  `SSH_AUTH_SOCK` या `DBUS_SESSION_BUS_ADDRESS`; उसे सिर्फ़ `PASSED_ENV` के variables मिलते हैं
  (`harness/runtime/confine.py`)।
* **Fail closed।** जहाँ Landlock ABI 6 से नीचे है, मशीन के लिए कोई seccomp filter नहीं है या
  seccomp user notification नहीं है, वहाँ शुरुआत कारण के साथ अस्वीकार कर दी जाती है
  (`ConfinementRefused`) और कुछ नहीं चलता।
* **शुरुआत के बाद जाँच।** Confined process जाँचती है कि `no_new_privs`
  set है और उसका Landlock domain उसे अपने starter को signal भेजने से रोकता है, और
  ऐसा न होने पर अपना command चलाने से मना कर देती है।

**Package indexes।** `/etc/pip.conf`, `/etc/uv` और आपकी अपनी pip और uv settings ये installs
नहीं पढ़ते, क्योंकि उनमें index का password हो सकता है: ये uv को `--no-config` के साथ चलाते हैं
(`adapters/_shared/project_deps.py`), और जिस index variable के address में password हो, वह
आगे नहीं दिया जाता (`harness/runtime/confine.py`)। किसी mirror से install करने के लिए
Haskap के environment में `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX` (space से अलग किए
हुए) या `HASKAP_PYTHON_TRUSTED_HOST` set करें। जिस URL में user name या password हो, वह
इस्तेमाल नहीं होता (`harness/runtime/python_index.py`)।

### Haskap processes कहाँ शुरू करता है

"एजेंट content" वह सब है जो कोई एजेंट या repository तय करती है: उसकी फ़ाइलें, उसकी
git configuration, model के commands, download किया गया package।

| क्या शुरू होता है | एजेंट content | सीमा |
|---|---|---|
| रन (`harness host run`), उसका supervisor | entries और एजेंट शुरू करता है; उनका कोई output नहीं चलाता | आपका account, किसी भी sandbox के बाहर; model proxy, entry broker और जोखिम भरे command की जाँच इसी के पास हैं |
| Catalog entry, host एजेंट का turn, saved एजेंट का turn, निकाला गया एजेंट, reviewer का turn | हाँ | उसकी अपनी jail, जिसे रन का entry broker शुरू करता है, जोखिम भरे command की जाँच और model proxy के साथ ([Jails](#jails)) |
| प्रोग्राम-जाँच का सुपरवाइज़र (`haskap-exec-guard`, एक Rust प्रोग्राम; जहाँ यह प्रोग्राम बना नहीं है वहाँ इसका Python समकक्ष) | नहीं; यह किसी एंट्री द्वारा शुरू किए गए हर प्रोग्राम का पाथ और आर्ग्युमेंट पढ़ता है, और उनमें से कोई नहीं चलाता | आपका अकाउंट, जेल के बाहर, उसकी पैरेंट प्रोसेस के रूप में; यह रन की जोखिम-भरे कमांड की जाँच से पूछता है और किसी भी विफलता पर मना कर देता है |
| Haskap के अपने एजेंट (planner, बातचीत के guests) | model का output | plan का client उसके अपने bubblewrap sandbox में (home छिपा हुआ), उसके अपने tools बंद, सिर्फ़ Haskap के tools |
| बदलाव का test suite और उसके re-runs; project के घोषित packages के installs | हाँ | सिर्फ़ registries के साथ `confine.py` (Landlock, seccomp), `harness/runtime/untrusted.py` से |
| Attachment reader, document tools, archive readers, workspace commands | जो फ़ाइलें वे पढ़ते हैं; workspace command | बिना नेटवर्क के `confine.py` |
| Working copy में git | उसकी config और attributes | `host_git.run_confined` (Landlock, कोई नेटवर्क नहीं)। `host_git.run` (command settings बंद, कोई global configuration नहीं) सिर्फ़ उन repositories में इस्तेमाल होता है जो Haskap ने बनाईं, जैसे frozen candidates और commit store |
| Local model का model server | नहीं | सिर्फ़ loopback के साथ `confine.py`, model की memory तक सीमित एक systemd scope में |
| किसी teammate के लिए crew का step | हाँ | उनका Haskap, उनके अपने नियंत्रणों के तहत ([Crews](#crews)) |
| Git publishing step (push, pull request, merge) | नहीं | आपका account; GitHub token इसी के पास है |
| Setup: uv, pinned runtimes, `sudo apt` से Chrome | नहीं (pinned digests) | आपका shell, जब आप `./setup.sh` चलाते हैं |
| UI server, demo | नहीं | आपका account |

### संरक्षित paths और denylist

रन के संरक्षित paths (`harness host run --protected`, या किसी check step के अपने) और gate के
denylisted paths (`config/pipeline.yaml` में `gate.denylist_paths`: CI फ़ाइलें, Dockerfiles,
deployment definitions, keys) बदलाव पर जाँचे जाते हैं: जो बदलाव इनमें से किसी को छूता, delete
करता या move करता है, उसे अंतिम जाँच `protected_files` या `denylist_paths` अस्वीकार कर देती
है। Path matching fail closed होती है: अस्पष्ट pattern match माना जाता है। काम के दौरान ये
paths read-only नहीं होते: entry अपनी copy में इन्हें बदल सकती है, और तब जाँच उस बदलाव को
अस्वीकार कर देती है।

### Process का जीवनकाल

Jail उसे शुरू करने वाली process के साथ ख़त्म होती है, और उसके अंदर की हर चीज़ उसके PID
namespace के साथ। Stop पूरी jail को ख़त्म कर देता है। Pause पहले entry का बाहर जाने का रास्ता
रोकता है (नई requests बिना भेजे इंतज़ार करती हैं), फिर jail के पूरे process tree को रोक देता
है; pause की सीमा एक घंटा है, और उसके बाद entry ख़त्म कर दी जाती है। Confined process, और उसका
token रखने वाली हर process, तब kill की जाती है जब उसका command ख़त्म हो या जब उसे शुरू करने वाली
process न रहे (`confine.py --parent`)।

रन उसे शुरू करने वाले पेज के बाद भी चलता रहता है। **Stop** (रोकें) रन की process को SIGTERM
भेजता है, ताकि वह अपना रिकॉर्ड लिख सके, और 10 सेकंड बाद उसका पूरा tree kill कर देता है। Haskap
किसी रन को signal तभी भेजता है जब वह पहचान ले कि process वही है जो उस रन को चलाती है: उसका
pid, साथ में kernel का start time और boot id, जिन्हें pidfd के ज़रिए जाँचा और signal किया जाता
है (`harness/runtime/run_control.py`)। UI अपने शुरू किए children को उनके exit होते ही reap कर
लेता है (`harness/runtime/child_reaper.py`)।

## नेटवर्क अनुमतियाँ

### Process के हिसाब से नेटवर्क

Jail का अपना कोई नेटवर्क नहीं होता। बाहर जाने का उसका एकमात्र रास्ता रन के एक gate तक जाने वाला
Unix socket है:

* **Model proxy।** हर entry की model requests रन के grant पर Haskap के proxy तक जाती हैं। जो
  tools provider ख़ुद चलाता (उसका web search, code execution), वे अस्वीकार होते हैं, जब तक
  entry को उनकी अनुमति न हो।
* **उसके अपने hosts।** जिस entry का manifest hosts के नाम देता है (कोई vulnerability database,
  कोई package registry), वह ठीक उन्हीं तक, port 443 पर, `harness/entries/way_out.py` के ज़रिए
  पहुँचती है। Model providers के hosts के नाम कभी नहीं दिए जा सकते।
* **पुष्टि किया गया target।** Security scanner उस app के ठीक उसी address तक पहुँचता है जिसकी
  आपने पुष्टि की, किसी भी port पर।
* **Public web।** जिस entry को ख़ुद मनचाहे public pages पढ़ने हों (manifest
  `network.web: public`), उसे एक network namespace मिलता है जिसका बाहर जाने का एकमात्र रास्ता
  रन का gate है (`harness/platform/linux/netjail.py`): सिर्फ़ public addresses, ports 80 और 443, हर
  connection रन की web सीमा में गिना जाता है और रिकॉर्ड होता है।
* **अपने sign-in पर plan का अपना client** (Claude plan पर Claude Code) सिर्फ़ उस plan के hosts
  तक पहुँचता है, एक allow-list gate के ज़रिए।

बाक़ी सब अस्वीकार होता है। Entry के अपने hosts और public web से connections, अनुमत हों या
अस्वीकृत, रन की `hosts.jsonl` में रिकॉर्ड होते हैं। देखें
[What every entry gets](../../guides/entries.md#what-every-entry-gets)।

Haskap जिस भी process को ख़ुद confine करता है, उसे एक तय set में से एक अनुमति मिलती है, जो इस
बात से तय होती है कि process क्या है (`harness/runtime/untrusted.py`, `NETWORK`)। वह कहाँ चलती
है, इससे उसे कुछ ज़्यादा नहीं मिलता।

* **none**: कोई internet socket बिल्कुल नहीं (न TCP, न UDP, न raw), और Unix sockets
  सिर्फ़ अपनी जगहों में।
* **registries**: package registries, नाम से, Haskap के
  allow-listing proxy के ज़रिए (`terminal_net.AllowListProxy`): PyPI और
  `files.pythonhosted.org`, npm registry, और वे indexes जिनके नाम
  `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX`, `HASKAP_NPM_UPSTREAM` और
  `UV_DEFAULT_INDEX` देते हैं। Loopback पर configured index तक सीधे पहुँचा जाता है,
  और loopback पर process उस तक पहुँचती है जिस पर वह ख़ुद listen करती है। अपना कोई UDP और कोई
  DNS नहीं: registries के नाम proxy resolve करता है।
* **loopback**: सिर्फ़ वे loopback ports जिन पर उसका अपना process tree listen करता है; कोई
  internet address नहीं, कोई LAN address नहीं, इस कंप्यूटर की कोई दूसरी service नहीं। यह बदलाव के
  Rust code के tests को (`harness/runtime/rust_tests.py`; macOS पर registries) और Haskap के चलाए
  local model के model server को मिलता है (`harness/local_llm/server.py`)। Haskap
  का model proxy उस server का अकेला client है: हर request फिर भी proxy की सीमाओं और रिकॉर्ड से होकर
  जाती है।

| क्या चलता है | अनुमति |
|---|---|
| बदलाव का test suite, और उसके Haskap re-runs (revert-and-rerun, fail-to-pass) | registries |
| बदलाव के Rust code के बताए crates लाना, उनमें से कुछ भी चलाए बिना | registries (सिर्फ़ crates.io) |
| किसी entry के लिए project के घोषित Python packages के installs | registries |
| Runner का `--version`, attachment पढ़ना, document tools, workspace commands | none |
| Working copy में git (और जिस भी filter का वह नाम ले), archive reader | none |
| बदलाव के Rust code के tests | loopback |
| Local model का model server | loopback |

किसी allow-list में कोई model provider या search provider नहीं है, और इनमें से किसी process को
provider key या session secret नहीं मिलता। Cloud metadata address (`169.254.169.254`,
`169.254.170.2`, `fd00:ec2::254`, `100.100.100.200`) हर mode में अस्वीकार होता है। जो शुरुआत
कोई नेटवर्क नहीं बताती, या ऐसी तरह की process जिसके लिए Haskap के पास कोई entry नहीं है, कुछ भी
चलने से पहले अस्वीकार कर दी जाती है।

अस्वीकृत connection की सूचना process के अपने error output पर दी जाती है, हर address के लिए एक
बार, उदाहरण के लिए: `haskap: connection to 10.20.30.40:80 refused (a private
or local network address): ...`।

### Kernel क्या लागू करता है

`harness/runtime/confine_net.py` confined process tree पर एक seccomp filter install करता है और
उसके बाहर एक supervisor चलाता है:

* Supervisor हर `connect`, `bind` और `listen` पर फ़ैसला करता है। वह
  socket और address की copy बनाता है और call ख़ुद अपनी copy पर करता है, इसलिए जो thread
  जाँच के बाद address बदल दे, उसे कुछ हासिल नहीं होता।
* Registry-only process के लिए internet connection सिर्फ़ proxy के ठीक उसी address और port पर
  बनता है, या ऐसे loopback address पर जहाँ उसे ले सकने वाला हर listening socket उसी tree की किसी
  process का हो। कोई दूसरा loopback port, local resolver (`127.0.0.53`), Haskap की अपनी
  services, या कोई private, link-local, CGNAT या public address नहीं। बिना नेटवर्क वाली process
  कोई internet connection बिल्कुल नहीं बनाती।
* `0.0.0.0` या `::` पर `bind` की जगह loopback पर bind किया जाता है, ताकि application
  `127.0.0.1` और `localhost` से काम करे और कोई दूसरा कंप्यूटर उस तक न पहुँचे। इस कंप्यूटर के
  किसी LAN या public address पर `bind` अस्वीकार होता है (EACCES)।
* Unix socket से connect सिर्फ़ तब किया जाता है जब उसकी फ़ाइल ऐसी जगह के नीचे हो जहाँ
  process लिख सकती है। Supervisor फ़ाइल खोलता है और उसी खुली फ़ाइल के ज़रिए connect करता है,
  इसलिए जाँच के बाद बदला गया path किसी और चीज़ तक नहीं पहुँचता।
* Registry-only और बिना नेटवर्क वाली processes: कोई UDP, raw या दूसरी socket families नहीं,
  कोई Unix datagram sockets नहीं, netlink सिर्फ़ routing की जानकारी के लिए। हर mode में:
  कोई io_uring नहीं और कोई TCP Fast Open नहीं।
* Proxy settings Haskap set करता है और विरासत में मिली settings हटा दी जाती हैं। जो process
  उन्हें हटा दे, या किसी दूसरे proxy की ओर point कर दे, वह इससे ज़्यादा किसी तक नहीं पहुँचती:
  boundary filter है, setting नहीं।
* अगर supervisor fail हो जाए, तो call अस्वीकार हो जाती है। अगर supervisor kill हो जाए, तो
  process tree भी उसके साथ ख़त्म हो जाता है। Seccomp user notification के बिना process शुरू नहीं
  होती; यह कभी खुले नेटवर्क पर fall back नहीं करती।

### Allow-list proxy क्या लागू करता है

`terminal_net.AllowListProxy` registry-only processes को serve करता है और जाँचता है:

* `CONNECT` target, या plain-HTTP request का host, normalization (case, एक trailing dot, IDNA)
  के बाद नाम से allow-list से match किया जाता है। किसी भी रूप में address literal अस्वीकार होता
  है, जब तक कोई configured index उसी literal से नामित न हो।
* Proxy नाम को एक बार resolve करता है और उसे अस्वीकार करता है जब कोई भी address loopback,
  private, link-local, CGNAT, multicast, reserved या unspecified हो। यह उसी address से connect
  करता है जिसे उसने जाँचा, इसलिए DNS rebinding से कुछ हासिल नहीं होता। Private address पर किसी
  कंपनी का mirror तभी पहुँच में आता है जब `HASKAP_PRIVATE_INDEXES` में उसका नाम हो।
* Public registries के लिए port 443; configured index के लिए वह port जो उसका URL
  बताता है।
* Tunnel में ऐसा TLS होना चाहिए जिसका ClientHello tunnel के अपने host (SNI) का नाम ठीक एक बार
  ले और encrypted ClientHello (ECH या ESNI) न माँगे। वरना proxy tunnel बंद कर देता है और
  registry को कुछ नहीं मिलता। इससे SNI के ज़रिए domain fronting रुकती है।
* Redirect client को वापस भेज दिया जाता है, कभी follow नहीं किया जाता।

### किस बात की गारंटी नहीं है

* Tunnel के अंदर सिर्फ़ पहला ClientHello पढ़ा जाता है। Haskap TLS decrypt नहीं करता, इसलिए जो
  CDN encrypted HTTP `Host` के आधार पर route करता है, वह फिर भी अपनी कोई दूसरी site serve कर
  सकता है। Server का certificate client जाँचता है, proxy नहीं।
* अनुमत registry अपने यहाँ host किया हुआ कोई भी package serve कर सकती है, और install
  confined process के अंदर package का अपना code चलाता है।
* Confined process का loopback server दूसरी confined processes से बचा रहता है, उसी कंप्यूटर पर
  Haskap के confinement के बाहर चल रहे programs से नहीं।
* Loopback ownership `connect` के समय जाँची जाती है: किसी दूसरी process को सौंपा गया socket,
  या जाँच के बाद `SO_REUSEPORT` से साझा किया गया port, अलग से पहचाना नहीं जाता।
* जो Unix socket कोई और चीज़ process की अपनी जगहों के नीचे बना दे, वह पहुँच में होता है।
* नाम से interface ढूँढने (`if_nametoindex`, scoped IPv6 literal) के लिए datagram socket चाहिए,
  और यह registry-only और बिना नेटवर्क वाली processes में fail होता है।

### Crews

Crews ([crews.md](../../guides/crews.md), `harness/crews/`) तब तक बंद रहता है जब तक owner उसे
चालू न करे, और इसके लिए owner का password और owner के पते पर email किया गया code चाहिए (वही
जाँच जो password बदलने में होती है; एक के लिए शुरू किया गया code दूसरे के लिए कभी स्वीकार नहीं
होता)। तब Haskap Iroh के साथ listen करता है (TLS 1.3 के साथ QUIC, हर Haskap की पहचान settings
फ़ोल्डर में रखी एक Ed25519 key से होती है, mode 600, जो किसी jail को नहीं दिखाई जाती)। रन जो भी
शुरू करता है, वह इस तक नहीं पहुँच सकता।

* **कौन connect कर सकता है।** किसी connection की हर request उस key से जाँची जाती है जिसने उसे
  भेजा (`node.authorize`): ऐसा व्यक्ति जिसे owner ने जोड़ा ("trusted"); किसी crew के लिए, किसी
  member के Haskap पर उसका host और host के Haskap पर उसके members ("crew"), या कोई ऐसा व्यक्ति
  जिसे किसी trusted व्यक्ति ने crew से मिलवाया; या, सिर्फ़ तब जब कोई link खुला हो या जोड़ने की
  प्रक्रिया चल रही हो, जोड़ने वाले messages और कुछ नहीं। किसी भी दूसरी key का connection कोई
  message पढ़े जाने से पहले बंद कर दिया जाता है। किसी व्यक्ति को अपने लोगों में से हटाने पर
  सिर्फ़ वे crews बचती हैं जो आप दोनों साझा करते हैं; जिसे crew से निकाला गया, या जिसने उसे
  छोड़ दिया, या जिसकी crew ख़त्म हो गई, उसे उस crew के लिए अब अंदर नहीं आने दिया जाता, और जिस
  member के Haskap ने crew छोड़ी, वह crew से कुछ और नहीं लेता, उसके host को यह पता चलने से
  पहले भी।
* **किसी व्यक्ति को जोड़ना।** Link में एक बार इस्तेमाल होने वाला 128-bit secret होता है और यह
  10 मिनट बाद या एक बार इस्तेमाल होने पर काम करना बंद कर देता है; secret की तुलना constant
  time में होती है, और जो key एक घंटे के भीतर पाँच ग़लत secrets भेजती है, उसे उस घंटे के बाक़ी
  समय के लिए अस्वीकार कर दिया जाता है। दोनों में से कोई भी दूसरे को जोड़े, उससे पहले दोनों लोग
  छह emoji (36 bits) की तुलना करते हैं, जो दोनों keys, secret और हर Haskap की एक random value से
  निकाले जाते हैं, ताकि जिसने रास्ते में link बदला हो, वह पकड़ में आ जाए। जुड़ने वाला Haskap
  अपनी value का सिर्फ़ hash (commitment) भेजता है और inviter की value मिलने के बाद अपनी value
  बताता है, जिसे commitment से मिलाकर जाँचा जाता है (`harness/crews/invite.py`): किसी भी तरफ़
  की value दूसरी तरफ़ की value पता चलने के बाद चुनी नहीं जा सकती, इसलिए बीच में बैठा कोई
  व्यक्ति ऐसी key या value नहीं खोज सकता जिससे दोनों तरफ़ के emoji मिल जाएँ, और उसके पास 2^36 में
  एक ही मौक़ा होता है। दोनों Haskap को यह version चाहिए (links version 2 हैं); पुराना Haskap ऐसे
  शब्दों के साथ अस्वीकार किया जाता है जो update करने को कहते हैं।
* **क्या पार जाता है।** Messages length-prefixed JSON होते हैं, ज़्यादा से ज़्यादा 2 MiB के,
  जाँचे गए fields के साथ; साथ भेजी गई फ़ाइल ज़्यादा से ज़्यादा 512 MiB की होती है और उसके
  SHA-256 से जाँची जाती है; सिर्फ़ step की copy और उसका नतीजा ही फ़ाइल ले जा सकते हैं, एक Haskap
  से एक समय में ज़्यादा से ज़्यादा दो (कुल आठ), और सिर्फ़ तब जब disk पर 1 GiB ख़ाली बचा रहे।
  Member का Haskap किसी crew के ज़्यादा से ज़्यादा 20 steps फ़ैसले के इंतज़ार में रखता है, और
  पूरे हो चुके step की copies एक घंटे बाद और उसका रिकॉर्ड एक हफ़्ते बाद हटा देता है। सिर्फ़
  host का Haskap crew की बातचीत भेजता है, और member का Haskap उसे सिर्फ़ उसी host से लेता है।
  Member का message host के Haskap पर उसी member के message के रूप में दिखता है (उसकी key और
  नाम से चिह्नित), और Haskap को बताया जाता है कि यह किसने कहा। Owner की कोई key, sign-in,
  subscription या फ़ाइल किसी teammate के पास नहीं जाती। Teammate का Haskap जो कहता है कि वह
  चला सकता है, वह planner तक सिर्फ़ उन shapes के नामों के रूप में पहुँचता है जो किसी catalog
  entry और किसी connection के होते हैं; वापस भेजी गई अस्वीकृति अपने शब्द सिर्फ़ अस्वीकृति के
  लिए ले जाती है (अनुमति नहीं, ठीक से बना हुआ नहीं), कभी किसी error का text नहीं, जो इस
  कंप्यूटर की फ़ाइलों के नाम बता सकता है; और दूसरे Haskap की अस्वीकृति उसी की होने के निशान के
  साथ, एक पंक्ति में दिखाई जाती है।
* **Teammate का step।** Member के Haskap को पेश किया गया step सिर्फ़ उस crew के host से आता है,
  जाँचे गए fields और रन की working copy की एक copy के साथ, जो regular फ़ाइलों और फ़ोल्डरों का tar
  होता है (कभी `.git`, link या special फ़ाइल नहीं; हर path लिखे जाने से पहले जाँचा जाता है,
  ज़्यादा से ज़्यादा 50,000 फ़ाइलें)। यह वहाँ किसी भी रन की तरह चलता है, उस Haskap की jails में,
  उस व्यक्ति के अपने connections पर। जो entry चलने से पहले पुष्टि माँगती है, वह उस व्यक्ति की
  पुष्टि के बिना कभी शुरू नहीं होती, उसका Crew work चाहे जो हो। Host के Haskap पर नतीजा सिर्फ़
  उसी Haskap से लिया जाता है जिसे step पेश किया गया था, और सिर्फ़ पहला नतीजा। उसका बदलाव एक
  Git patch होता है जो `git apply` चलने से पहले जाँचा जाता है (confined, रन की हर Git call की
  तरह): कोई absolute path नहीं, कोई `..` नहीं, `.git` में कुछ नहीं, कोई link नहीं बनता। उसके
  outputs जाँचे गए नामों पर regular फ़ाइलें होते हैं, और फिर Haskap की जाँचें उस step को वैसे ही
  जाँचती हैं जैसे किसी भी step को।
* **Teammate के step के लिए install करना।** Member के Haskap को पेश किया गया ऐसा step, जिसकी
  entry वहाँ installed नहीं है, अपने आप कभी कुछ install नहीं करता: व्यक्ति **Install and run**
  (install करें और चलाएँ) (या **Yes, and install**) चुनता है, जब तक उसने उस crew के लिए
  **Install what this crew's steps need** चालू न किया हो, जो default रूप से बंद है। दोनों ही
  तरह यह किसी catalog entry का Catalog का अपना install होता है (वही जाँचें, वही installer), host
  की भेजी कोई चीज़ कभी नहीं; licence, sign-in या entry की पुष्टि फिर भी उस व्यक्ति से पूछी जाती
  है। जो step अपने owner का बहुत देर तक इंतज़ार करता है, वह host के Haskap पर सिर्फ़ host के
  अपने रन के ज़रिए चलता है, उसके किसी भी step की तरह (उसकी अपनी jails और connections)। किसी
  दूसरे की जगह लेने वाला coding एजेंट (crew का default नियम, ताकि किसी को install न करना पड़े)
  एक catalog entry है जो उस member के Haskap पर पहले से installed है, उन्हीं में से चुनी गई जो
  उनके Haskap ने बताया कि उसके पास हैं, और उसे किसी भी step की तरह पेश किया जाता है: उनका
  Haskap offer जाँचता है और उसे उनके अपने Crew work, approval mode और connections के तहत चलाता
  है।
* **Teammate का एजेंट।** Saved एजेंट की definition crew की बातचीत के साथ जाती है ताकि उसके
  members **Save a copy** (एक copy save करें) कर सकें; copy वैसे ही import होती है जैसे कोई भी
  agent फ़ाइल (`custom.import_agent`), इसलिए उसे कोई project context, Web access, model chain
  या authorization नहीं मिलता।
* **Relays।** जब दो Haskap सीधे एक-दूसरे तक नहीं पहुँच पाते, तो n0 के public relays encrypted
  traffic ले जाते हैं; वे दोनों keys और traffic का size और timing देखते हैं, उसका content नहीं।

## Credentials

**Provider keys।** API key पर requests model proxy (`harness/runtime/proxy.py`) से होकर जाती
हैं, जिसके पास keys होती हैं। कोई entry, या ऐसे connection पर Haskap का अपना एजेंट जो plan नहीं
है (`harness/haskap_agents/gateway.py`), एक grant token पाता है जिसका, उसे जारी करने वाले proxy
के बाहर, कोई मतलब नहीं। Proxy जो भी request आगे भेजता है, वह रन की `proxy.jsonl` में log होती
है। पेज से शुरू किया गया काम **Settings > Models** में save की गई key इस्तेमाल करता है
(settings फ़ोल्डर में `provider-keys.json`, mode 600, हर jail से छिपी हुई), कभी shell में export
की गई key नहीं। पेज को कभी key वापस नहीं मिलती, सिर्फ़ उसके पहले कुछ characters और आख़िरी चार,
और key save करने पर provider को कुछ नहीं भेजा जाता। Disconnect किया गया connection shell में
export की गई key से तब तक फिर से चालू नहीं होता जब तक कोई key save न की जाए या account फिर से
sign in न करे ([providers.md](../../models/providers.md))।

**Plan sign-ins।** Claude Code, Codex, Kimi Code CLI और GitHub Copilot CLI अपने sign-ins
Haskap में उनके लिए रखे अपने फ़ोल्डरों में रखते हैं, जो किसी दूसरी jail को नहीं दिखाए जाते। जब
इनमें से कोई Haskap के अपने एजेंट चलाता है, तो वह खाली home वाले अपने bubblewrap sandbox में
चलता है; उसके अपने tools बंद रहते हैं और उसके एकमात्र tools Haskap के होते हैं, जो MCP पर serve
होते हैं। Haskap runtime की configuration लिखता है और उसकी home या working directory में रखे गए
instructions, hooks, skills और plugins को नज़रअंदाज़ करता है। पेज को account का email, plan और
status मिलता है, कभी token नहीं। Organization-managed Claude Code settings फिर भी Claude Code के
अपने sandbox के अंदर लागू होती हैं।

जब plan का client किसी रन में catalog entry के रूप में चलता है, तो उसके पास सिर्फ़ रन का grant
होता है और वह अपने plan तक Haskap के proxy से पहुँचता है, एक अपवाद के साथ: इस कंप्यूटर पर
Claude plan पर Claude Code अपना sign-in इस्तेमाल करता है, इसलिए उसे रखने वाला फ़ोल्डर उसकी jail
में bind किया जाता है, जहाँ उसके चलाए commands उसे पढ़ सकते हैं। उसकी jail सिर्फ़ Anthropic तक
पहुँचती है। किसी machine पर उसका sign-in इसी कंप्यूटर पर रहता है, और Haskap का proxy उसकी
requests plan के access token के साथ भेजता है (`harness/subscription/claude_relay.py`)।

**GLM Coding Plan key।** Key सिर्फ़ एक Claude Code process को `ANTHROPIC_AUTH_TOKEN` के रूप में
दी जाती है, कभी रन, tool या entry को नहीं। उस process का अपना configuration फ़ोल्डर होता है,
वह कभी Claude sign-in नहीं पढ़ती, और ऐसे sandbox में चलती है जिसका बाहर जाने का एकमात्र रास्ता
Z.ai के coding endpoint तक जाने वाला एक allow-list gate है।

**GitHub token।** Token किसी jail में कभी नहीं दिखता। **Disconnect** (disconnect करें) store
किए गए token को delete करता है और disconnection रिकॉर्ड करता है, इसलिए जब तक आप फिर से connect
न करें, न वह token और न export किया गया `GITHUB_TOKEN` दोबारा इस्तेमाल होता है। हर holder token
भेजने से पहले फिर से जाँच करता है (`harness.github.auth.require_current`), इसलिए publishing,
fetching, cloning और repository list, GitHub तक कोई request पहुँचे बिना अस्वीकार हो जाते हैं।
Haskap GitHub पर token revoke नहीं करता; उसे GitHub की token settings में delete करें।

## सीमाएँ

### प्लेटफ़ॉर्म

एक कंप्यूटर पर verify किया गया: Ubuntu 26.04.1 LTS, x86_64, kernel 7.0, bubblewrap
0.11.1, Landlock ABI 8, seccomp user notification और unprivileged user
namespaces के साथ। `make sandbox-check` इस मशीन के versions verified versions के
बगल में दिखाता है।

Supported, लेकिन verify नहीं किए गए: दूसरे Linux x86_64 systems, और Linux ARM64 (aarch64)
systems, kernel 6.12 या उससे नए (Landlock ABI 6), bubblewrap और unprivileged user namespaces के
साथ। ऐसे host पर किसी tool को `/etc` की ऐसी entry चाहिए हो सकती है जो allow-list में नहीं है।

macOS (Mac app, alpha): jails Seatbelt policies हैं। macOS में न network namespace है और न किसी
process के शुरू किए हर program की जाँच, इसलिए जिस entry को इनमें से किसी की, या display,
containers, GPU, public web या interception की ज़रूरत है, वह वहाँ अस्वीकार होती है, या वैकल्पिक
Linux VM में चलती है। Apple ने `sandbox-exec` को deprecate कर दिया है; Haskap startup पर इसे test
करता है और इसके बिना commands चलाने से मना कर देता है ([macos.md](../../install/macos.md))।

Windows: experimental; एक Windows 11 PC (x64) पर चलाया गया है, Windows 10 या Windows on Arm पर अभी नहीं
([windows.md](../../install/windows.md))।

कमज़ोर confinement के साथ चलाने के बजाय अस्वीकार किए जाते हैं:

* Landlock ABI 6 से नीचे वाले या seccomp user notification के बिना Linux kernels, और ऐसे hosts
  जो unprivileged user namespaces की अनुमति नहीं देते (bubblewrap शुरू नहीं हो सकता)।
* ऐसे systems जिनके बुनियादी tools `/usr` के बाहर install हैं (Nix, Guix): jail सिर्फ़ अपनी
  allow-list की system जगहें दिखाती है।

Unsupported और test नहीं किए गए: WSL, Haskap चलाने वाले containers, और x86-64 और ARM64 के अलावा
दूसरे processor architectures। Confinement में aarch64 syscall numbers हैं, लेकिन इसे Linux
ARM64 पर चलाया नहीं गया है।

ज्ञात प्रतिबंध: snap से install किए गए commands jail में नहीं चलते, और host की pip और uv
configuration नहीं पढ़ी जाती।

### Git

Haskap का git (`harness/runtime/host_git.py`) git 2.45.1 या उससे नया माँगता है। यह
ऐसी settings पर निर्भर है जो repository को चलाने के लिए कोई command बताने से रोकती हैं:
`core.hooksPath` और खाली `credential.helper` (git 2.9),
`protocol.<name>.allow` (2.12), `GIT_CONFIG_GLOBAL` (2.32), `core.fsmonitor=false`
को off के रूप में पढ़ा जाना (2.36), `GIT_NO_LAZY_FETCH` (2.45.0), और local-clone ownership check
के साथ upload-pack का lazily fetch करने से इनकार (CVE-2024-32004, 2.45.1)। जो git पुराना version
बताता है, या कोई version नहीं बताता, उसे नहीं चलाया जाता: git calls कारण के साथ fail होती हैं।
किसी distribution का पुराना git, जिसमें fixes backport किए गए हों, वह भी अस्वीकार होता है।
Ubuntu 26.04 का git (2.53) काफ़ी नया है। जहाँ कंप्यूटर का git पुराना है (Ubuntu 24.04 में 2.43
है), वहाँ `./setup.sh` git 2.53.0 को उसके source tarball से build करता है, kernel.org की signed
`sha256sums.asc` में दिए sha256 से जाँचकर, toolchains फ़ोल्डर के नीचे उसके अपने फ़ोल्डर में
(`harness/runtime/own_git.py`)। इसके बाद Haskap की git calls वही build चलाती हैं, जिसका version
किसी भी git की तरह जाँचा जाता है, और https remotes system के CA certificates के साथ libcurl
इस्तेमाल करते हैं। स्रोत: git के release notes (2.9.0, 2.12.0, 2.32.0, 2.45.0, 2.45.1, 2.39.4)
और git-scm.com पर git, git-config और git-upload-pack के manuals।

**Submodules।** Haskap की हर git call `diff.submodule=short` और
`status.submoduleSummary=false` pin करती है, इसलिए किसी बदलाव को पढ़ने से कभी किसी submodule के
अंदर git शुरू नहीं होता, और submodule की अपनी configuration जिस diff driver या दूसरे command का
नाम ले, वह नहीं चलता। जो submodule दूसरे commit पर चला गया हो, वह अपने पुराने और नए commit ids
के रूप में दिखता है (`tests/security/test_git_submodule_diff.py`)। Haskap कभी git से किसी
submodule को fetch या update करने को नहीं कहता। Submodule में क्या है, उसका review या जाँच नहीं
होती।

**Publishing records।** Publishing journal, मंज़ूरी के फ़ैसले और जाँचे गए बदलाव का रिकॉर्ड सिर्फ़
रन के फ़ोल्डर की file permissions से सुरक्षित हैं, जो फ़ोल्डर किसी jail को नहीं दिखाया जाता। ये
signed नहीं हैं। हर publishing step से पहले Haskap जाँचे गए बदलाव, branch और remote को फिर से
पढ़ता है।

### अन्य सीमाएँ

**Jail जोखिम घटाती है; यह पूर्ण isolation नहीं है।** यह built-in entries और saved एजेंटों पर
समान रूप से लागू होता है। Saved एजेंट अपने host एजेंट से ज़्यादा access नहीं पा सकता, लेकिन
उसके instructions उससे उस access का बुरा इस्तेमाल करवा सकते हैं, उदाहरण के लिए अपनी copy में
ख़राब code लिखना या ग़लत ब्योरा देना। इसी के लिए जाँचें, स्वतंत्र review और आपकी मंज़ूरी मौजूद
हैं।

**किसी बदलाव की Haskap की जाँचें आपकी मशीन का बहुत कुछ पढ़ सकती हैं।** किसी बदलाव का test
suite और project के package installs सिर्फ़ अपने फ़ोल्डरों में लिखते हैं, सिर्फ़ उसी तक पहुँचते हैं
जिसकी उनकी नेटवर्क अनुमति इजाज़त देती है, और Haskap के फ़ोल्डर या
[Haskap की अपनी processes का confinement](#haskap-की-अपनी-processes-का-confinement) में दी गई
credential फ़ाइलें नहीं पढ़ सकते। आपका account बाक़ी जो कुछ पढ़ सकता है, जैसे आपके दूसरे
projects, वह सब वे पढ़ सकते हैं, क्योंकि test suite को आपके home फ़ोल्डर में installed toolchains
चाहिए। Test suite ऐसा code है जिसे किसी एजेंट ने लिखा हो सकता है। कहीं और रखा गया credential
इसके दायरे में नहीं आता।

**रन में जो copy होता है, वह उसकी entries को दिखता है।** Git repository की रन वाली copy में
उसकी committed फ़ाइलें होती हैं, जिनमें ऐसी secret जैसी फ़ाइल भी शामिल है जिसे git track करता
है। जो फ़ोल्डर Git repository नहीं है, वह secret जैसी दिखने वाली फ़ाइलों (gate के `secret_paths`:
dotenv फ़ाइलें, keys, certificates, `credentials*`, `.ssh` और `.aws`), `sandbox.secret_paths` के
credential paths और, अगर वे उसके अंदर हों, Haskap के अपने फ़ोल्डरों के बिना copy होता है, और रन
बताता है कि उसने क्या छोड़ा (`harness/host/cli.py`); किसी दूसरे नाम वाला secret copy हो जाता है।
Secret scan बदलाव को जाँचता है, उसे नहीं जो copy में पहले से था।

**बाहर से लाया गया content भरोसेमंद नहीं है।** किसी dependency की README, किसी web page या
remote error message में instructions हो सकते हैं। Jail यह सीमित करती है कि injected
instruction कहाँ लिख सकता है और किस तक पहुँच सकता है। एजेंट को उसकी अपनी working copy के अंदर
क्या लिखने के लिए मनाया जा सकता है, इसकी कोई सीमा नहीं है; वह फिर किसी भी दूसरे बदलाव की तरह
जाँचों और review में जाता है।

**कम model families के reviewers के फ़ैसले आपस में correlated होते हैं।** जब दो या तीन
families connected हों, तो किसी बदलाव का हर reviewer उन्हीं कुछ families से आता है जिन्होंने उसे
नहीं बनाया, इसलिए उनके verdicts correlated होते हैं।

**Outage से बदलाव बिना review के रह जाता है।** अगर दूसरी family का कोई model connected या
इस्तेमाल लायक नहीं है, तो बदलाव को not reviewed चिह्नित किया जाता है, और सिर्फ़ आप उसे मंज़ूरी
दे सकते हैं।

**ख़र्च और request सीमाओं की अपनी हदें हैं।** Haskap क्या सीमित नहीं कर सकता, यह
[billing-and-limits.md](../../models/billing-and-limits.md#what-haskap-cannot-limit) में है।

**पिन किए गए संस्करण में ज्ञात कमज़ोरियाँ हो सकती हैं।** पिन किसी प्रोग्राम को जस का तस रखता है; बाद में मिली खामियों से मुक्त नहीं रखता। GitHub की निर्भरता चेतावनियाँ इस repository की lockfiles में ऐसी कमज़ोरियाँ दिखाती हैं: 2026-12-07 को 200 (7 गंभीर, 102 उच्च), लगभग सभी उन npm पैकेजों में जिन पर कैटलॉग एंट्रियाँ निर्भर हैं। Haskap सीमित करता है कि कोई exploit की गई निर्भरता क्या कर सकती है:

* वह अपनी एंट्री के jail के अंदर चलती है: वह सिर्फ़ रन की अपनी जगहों में लिखती है, आपके क्रेडेंशियल, Haskap का डेटा या आपके दूसरे प्रोजेक्ट नहीं पढ़ सकती, और सिर्फ़ उन्हीं hosts तक पहुँचती है जिनके नाम उसकी एंट्री के manifest में हैं।
* उसके पास कभी असली key नहीं होती। एंट्री को कम समय की अनुमति मिलती है जिसे सिर्फ़ Haskap का मॉडल proxy मानता है, अपनी खर्च और अनुरोध सीमाओं के साथ।
* उसके कमांड जोखिम भरे कमांड की जाँच से गुज़रते हैं, और रन जो बनाता है वह आपके प्रोजेक्ट तक पहुँचने से पहले जाँचों, समीक्षा और आपकी मंज़ूरी से गुज़रता है।

यह किसे कवर नहीं करता: Haskap की अपनी प्रोसेस, bubblewrap या kernel में कोई खामी; और रन के अंदर का नुकसान, जैसे गलत या खराब आउटपुट, जिसे पकड़ने के लिए जाँचें और समीक्षा हैं। Haskap की अपनी निर्भरताएँ (`requirements.lock`, डेस्कटॉप ऐप की) Haskap के रिलीज़ में अपडेट होती हैं; किसी एंट्री की, उस एंट्री के नए पिन के साथ, उसके मूल प्रोजेक्ट के अनुसार, और उसके टेस्ट फिर से चलते हैं।

**Locks local हैं।** Haskap के locks `flock` इस्तेमाल करते हैं, जो एक data फ़ोल्डर साझा करने
वाले दो कंप्यूटरों के बीच तालमेल नहीं बिठाता।

**Audit log tamper-evident नहीं है।** `audit.jsonl` append-only है और हर पंक्ति पर fsync होता
है, जो crash झेल लेता है, पर edit नहीं।

**Remote इस्तेमाल आपके gateway पर निर्भर है।** Generated Caddy configuration अपनी certificate
authority के साथ HTTPS serve करती है, TLS handshake में device certificate माँगती है और उसके बाद
non-private addresses को अस्वीकार करती है; असली perimeter host firewall है। Device certificate
और device session उस device के certificate store और browser storage में रखे bearer credentials
हैं। Haskap internet के सामने रखने के लिए नहीं बना है
([remote.md](../../install/remote.md#https-gateway))।

**एक owner।** UI एक व्यक्ति के लिए बनाया गया है। Email code उतना ही
मज़बूत है जितना owner का mailbox और codes भेजने वाला mail account: दोनों को
सुरक्षित रखें ([access.md](../../install/access.md))।
