# सुरक्षा मॉडल

[English](../../reference/security.md) · [简体中文](../zh-CN/security.md) · [Español](../es/security.md) · **हिन्दी** · [Português (Brasil)](../pt-BR/security.md) · [Français](../fr/security.md) · [日本語](../ja/security.md) · [한국어](../ko/security.md) · [Deutsch](../de/security.md)

यह अंग्रेज़ी दस्तावेज़ [security.md](../../reference/security.md) का अनुवाद है; जहाँ दोनों में अंतर हो, वहाँ अंग्रेज़ी संस्करण सही माना जाए।

यह पेज बताता है कि Haskap क्या लागू करता है, कैसे करता है, और किन चीज़ों से
सुरक्षा नहीं देता। अंतिम प्रमाण code है: जहाँ यह पेज और code अलग बात कहें, वहाँ
code सही है। क्या verify किया गया, और किस हद तक, यह
[capabilities.md](../../reference/capabilities.md) में है।

## क्या लागू किया जाता है

**आपकी repository सिर्फ़ उन्हीं steps से बदलती है जिन्हें आप मंज़ूरी देते हैं।** एक रन
repository (आपकी GitHub repository का clone, या कोई local checkout) को एक
working copy में copy करता है और वहीं काम करता है। आपकी local branches, remotes और फ़ाइलें
नहीं बदलतीं। Review के बाद, GitHub पर हर Git step की अलग मंज़ूरी होती है: final commit
को किसी branch पर push करना, pull request खोलना (draft या ready), उसे ready mark
करना, उसे merge करना, या सीधे default branch पर commit करना (advanced)। Haskap
हर step मंज़ूरी के अनुसार करता है, या उसे करने से मना कर देता है। यह कभी force-push नहीं करता,
किसी मौजूदा branch को सिर्फ़ fast-forward से update करता है, और merge तभी करता है जब आप
merge को मंज़ूरी दें। खाली repository में पहला push एक खाली base commit पर
default branch भी बनाता है। देखें
[Publishing](../../guides/workflows.md#publishing)।

जब data फ़ोल्डर Haskap checkout के अंदर होता है (`<checkout>/haskap-data`),
तो Haskap वहाँ working copies, worktrees, snapshots और projects के फ़ोल्डरों के
सबसे ऊपर एक `pytest.ini` लिखता है, और उसे sandbox के अंदर भी दिखाता है।
pytest settings खोजते हुए उसी फ़ाइल पर रुक जाता है, इसलिए आपके project के tests
कभी Haskap का अपना `conftest.py` या उसकी pytest settings load नहीं करते।

**Installation pinned है।** `./setup.sh` जिस uv को download करता है उसे एक
pinned sha256 से जाँचता है, Python packages को `requirements.lock` से install करता है और हर
package को उसके hash से जाँचता है, और हर runtime (Node, Codex,
Kimi Code CLI, Claude Code, GitHub Copilot CLI, pnpm) और हर catalog entry को
तभी install करता है जब वह
`config/toolchains.yaml` में दिए digests जाँच लेता है। Google Chrome Google की apt repository से आता है,
जिसकी signing key fingerprint से pinned है। Setup sudo का इस्तेमाल सिर्फ़ apt के लिए करता है।

**एजेंट sandbox में काम करते हैं।** एजेंट चलाने वाला हर command
bubblewrap के अंदर चलता है। एजेंट का terminal, उसका file editor और archive reader,
target के tests, Haskap की जाँचें, documentation के examples और working
copy में git, ये सब Landlock और एक seccomp filter के तहत भी चलते हैं। Browser जाँचें और
provider runtimes (Claude Code, Codex, Kimi Code CLI, GitHub Copilot CLI) हर एक अपने अलग bubblewrap
sandbox में चलते हैं, बिना Landlock या seccomp के। Web tools
(`web_search`, `fetch_url`), records reader, `delegate`, `think`, `finish`
और task list Haskap की अपनी process में चलते हैं। जहाँ confinement नहीं
बन पाता, वहाँ कुछ भी शुरू नहीं होता। देखें [Sandbox](#sandbox)।

**Catalog entries भी उन्हीं नियंत्रणों में चलती हैं।** हर catalog entry एक
pinned, बिना बदलाव वाला open-source project है, जिसे रन का supervisor उसकी
अपनी jail में शुरू करता है (`harness/entries/broker.py`)। Jail क्या पढ़ और लिख सकती है,
यह broker तय करता है, रन नहीं: entry का installation, उसका adapter फ़ोल्डर
और रन की अपनी writable जगहें। Entry की model requests Haskap के
model proxy से होकर एक ऐसे grant पर जाती हैं जो keep-alive न मिलने पर expire हो जाता है और
entry ख़त्म होने पर revoke हो जाता है, इसलिए ख़र्च और request की सीमाएँ लागू होती हैं। उसके commands
उसी जोखिम भरे command की जाँच से गुज़रते हैं जिससे हर एजेंट के commands
(`harness/entries/risk_service.py`), और यह जाँच fail closed होती है। जिस entry को
अपने hosts तक पहुँचना हो, उसे ठीक वही hosts मिलते हैं जो उसका manifest बताता है, एक
allow-list वाले रास्ते से (`harness/entries/way_out.py`); बाक़ी सब अस्वीकार होता है
और रिकॉर्ड किया जाता है। Entry का browser कोई login, payment या purchase करने वाला हो,
तो entry तब तक रुकी रहती है जब तक आप जवाब न दें, approval mode चाहे जो हो
(`harness/entries/browser_approval.py`)। Request का body उसके
Content-Type के अनुसार पढ़ा जाता है, और जो body पढ़ा न जा सके उसे login माना जाता है। एक मंज़ूरी
उसी origin पर उसी तरह की action को 30 सेकंड तक cover करती है। देखें
[entries.md](../../guides/entries.md)।

**Network access एक नामित अनुमति है।** Haskap जिस code पर भरोसा नहीं करता,
उस पर शुरू की गई हर process को एक नेटवर्क अनुमति मिलती है, जो इस बात से तय होती है कि process क्या है।
देखें [नेटवर्क अनुमतियाँ](#नेटवर्क-अनुमतियाँ)।

**Credentials कभी एजेंट तक नहीं पहुँचते।** Provider keys egress proxy में रहती हैं,
subscription credentials sandbox के बाहर अपने runtime के पास रहते हैं, और
GitHub token publisher के पास रहता है। देखें [Credentials](#credentials)।

**Build review default रूप से blind और स्वतंत्र है।** हर reviewer एक ऐसे
snapshot में काम करता है जिसमें git history, branch names या author नहीं होते, एक opaque candidate
id के तहत, और वह दूसरे reviewer का verdict नहीं देखता। उसका terminal और file editor
किसी दूसरे reviewer का snapshot, किसी builder की working copy, किसी दूसरी
call का scratch फ़ोल्डर या रन के रिकॉर्ड नहीं पढ़ सकते: रन के sandbox के अंदर Landlock
एजेंट के tools को सिर्फ़ उनकी अपनी जगह, Haskap की program files और
system की फ़ाइलें पढ़ने देता है ([Kernel क्या लागू करता है](#kernel-क्या-लागू-करता-है))। फिर भी
एक builder working copy की साझा git history के ज़रिए वह पढ़ सकता है जो रन के
दूसरे candidates ने commit किया है। कोई workflow किसी review या judging step को ऐसी
Communication value पर set कर सकता है जो Blind नहीं है, लेकिन तब Haskap चेतावनी देता है कि review अब
स्वतंत्र नहीं है और उस चेतावनी को रिकॉर्ड करता है। Model-family का अलगाव फिर भी लागू रहता है: किसी
candidate का review कभी उसके builder की family से नहीं होता, न ही किसी भी depth पर ऐसे
helper की family से जिसका काम builder ने लिया। Revision candidate के लिए, जिसमें
पहले के builders का लिखा code होता है, ऐसी family को प्राथमिकता दी जाती है जिसने उसका कोई हिस्सा नहीं लिखा;
ऐसी family उपलब्ध न हो, तब भी reviewer कभी मौजूदा builder की
family से नहीं होता। Reviewer के अपने helpers उसके एक verdict के सबूत हैं
और कभी अतिरिक्त स्वतंत्र reviews नहीं गिने जाते।

**हर block मायने रखता है।** Reviewer का block उस round में उस candidate की मंज़ूरी
रोक देता है, उसका सबूत चाहे जो हो। Haskap block के सबूत को एक साफ़ snapshot में
फिर से चलाता है और नतीजा रिकॉर्ड करता है (`reproduced`, `witness_passed` या
`inconclusive`), लेकिन नतीजे से फ़ैसला नहीं बदलता।

**अंतिम जाँचें कोई model call नहीं करतीं।** `harness/decide/` के अंदर सब कुछ
सादा code है जो कोई model SDK या HTTP client import नहीं करता। इन जाँचों में शामिल हैं:
frozen candidate पर test suite, यह जाँच कि fix को revert करने पर candidate का नया test
fail होता है, secret scan, denylisted paths, size limits,
reviewer coverage और consensus। हर decision path fail closed है: timeout,
error या ऐसा output जिसे parse न किया जा सके, अस्वीकृति माना जाता है।

**Settings और models रन से बँधे होते हैं।** हर रन जिस workflow
definition को execute करता है उसे save करता है, साथ में हर उस setting का digest जिसके साथ वह चलता है। अगर
definition resolve होने के बाद कोई setting बदली हो, तो रन, या उसका resume, शुरू होने से
मना कर देता है। Start पर रन हर एजेंट का model और connection उसके backups के साथ
freeze कर देता है। कोई call सिर्फ़ उसी सूची के क्रम में model बदलती है, और तभी जब उसका model
उपलब्ध न हो या किसी limit पर पहुँच गया हो ([agents.md](../../guides/agents.md#backups))।

**रन सिर्फ़ अपने रिकॉर्ड तक पहुँचता है, और किसी चीज़ तक नहीं।** देखें
[रिकॉर्ड का दायरा](#रिकॉर्ड-का-दायरा)।

**मंज़ूरी से पहले रन के रिकॉर्ड जाँचे जाते हैं।** Post-run validation रन के
अपने रिकॉर्ड से साबित करता है कि वह configuration के अनुसार चला। देखें
[Integrity जाँचें](#integrity-जाँचें)।

**Tool output माँगने पर दिखाया जाता है, redact करके।** रन पेज का live view हर tool call का
एक पंक्ति का सारांश दिखाता है, कभी उसका output नहीं। जो व्यक्ति **Activity** (गतिविधि) में
कोई call खोलता है, वह उसका output fetch करता है (`/api/run/<id>/tool-output`), जिसे
`harness/record/redaction.py` redact करता है और 12,000 characters पर काट देता है, और काटे जाने की
बात साफ़ लिखी होती है। Troubleshooting report भी यही redaction इस्तेमाल करती है
([troubleshooting.md](../../install/troubleshooting.md))।

**Attach किए गए documents data हैं।** बातचीत में attach की गई PDF या text फ़ाइल
को एक worker पढ़ता है, उसी Landlock confinement के तहत जिसमें एजेंट का shell होता है,
बिना नेटवर्क के, एक समय सीमा और एक address-space सीमा के साथ। Haskap
को उसका text इस label के साथ मिलता है कि यह reference material है, जो उसके
instructions या permissions नहीं बदल सकता।

**Documents tools पढ़ते हैं और query करते हैं; वे फ़ाइलें नहीं बदलते।** Read documents,
Query data या Make charts की हर call एक नई process है, CAD tools वाले
confinement के साथ: कोई नेटवर्क नहीं, एजेंट का read scope, लिखना सिर्फ़ उसके अपने scratch
फ़ोल्डर में, और CPU time, memory, समय, output और file size पर सीमाएँ। फ़ाइल
एजेंट की अपनी copy में होनी चाहिए। SQLite database read-only खोला जाता है, और एक
authorizer हर उस statement को अस्वीकार करता है जो लिखता है, कोई database attach करता है या कोई
extension load करता है। Haskap working copy में chart सिर्फ़ उस एजेंट के लिए लिखता है जिसे
वहाँ फ़ाइलें बदलने की अनुमति है, और path guard उस path को write मानकर परखता है।

**Custom एजेंटों और workflows को built-in वालों से ज़्यादा कुछ नहीं मिलता।** Custom एजेंट
उसी sandbox में चलता है जिसमें हर एजेंट, उसी path guard, संरक्षित
फ़ाइलों, नेटवर्क अनुमति, credentials handling और request accounting के साथ। उसे
सिर्फ़ वही tools मिलते हैं जो उसके पास हैं, और किसी step में सिर्फ़ वे जिनकी उस step का role
अनुमति देता है; उसकी **Downloads** setting उसके commands को Offline, सिर्फ़
package registries तक सीमित, या Open बनाती है, **Web access** के साथ या उसके बिना। उसके instructions Haskap के अपने instructions के बाद आने वाला text हैं: कोई भी
text कोई tool, path, नेटवर्क अनुमति या spending authorization set नहीं करता। Custom
workflow steps की एक सूची है: वह स्वतंत्र review, अंतिम जाँचें या आपकी मंज़ूरी
हटा नहीं सकता, और उसके साथ कोई authorization नहीं आता। Import की गई
फ़ाइल या draft किया गया workflow उसी validator से जाँचा जाता है और कभी कोई
model chain, Web search, project context, paid API use या Git authorization साथ नहीं लाता।
देखें [Custom agents](../../guides/agents.md#custom-agents) और
[Custom workflows](../../guides/workflows.md#custom-workflows)।

**हर request के लिए owner का session चाहिए।** Sign-in के steps को छोड़कर हर route
के लिए owner का session चाहिए, चाहे request execution कंप्यूटर पर हो, SSH
tunnel से आए या HTTPS gateway से। Session के लिए owner का
password और owner के पते पर email किया गया code चाहिए। देखें
[access.md](../../install/access.md#signing-in)।

## Sandbox

### रन का sandbox

एजेंट या repository code चलाने वाला हर internal command (एक रन, बातचीत का एक
turn, `sandbox-check` और target checks; `harness/cli.py` में `SANDBOXED_COMMANDS`)
कुछ भी करने से पहले ख़ुद को bubblewrap के अंदर फिर से execute करता है
(`harness/runtime/sandbox.py`):

* **एक खाली, read-only root** जो सिर्फ़ वे system जगहें दिखाता है जिनकी रन को ज़रूरत है
  (`harness/runtime/host_view.py`): `/usr` और उसके बगल के links, `/etc` की वे
  entries जिन्हें इसके tools पढ़ते हैं (हर एक अपने कारण के साथ सूचीबद्ध), जहाँ नेटवर्क है वहाँ DNS resolver,
  और browser जाँचों के लिए Google Chrome का फ़ोल्डर।
  `/etc/passwd` और `/etc/group` में सिर्फ़ root, आपका और nobody का नाम है। `/opt`, `/srv`,
  `/mnt`, `/media`, `/var` या किसी दूसरे व्यक्ति की home directory के नीचे का कुछ भी
  नहीं दिखाया जाता।
* **Credentials रखने वाले फ़ोल्डर पूरे के पूरे ब्लॉक किए जाते हैं।** जहाँ भी view
  उनमें से किसी को दिखाता, वहाँ `/root`, `/home`, `/run` (daemon sockets, D-Bus के साथ `/run/user/<uid>`,
  keyrings और SSH agent, mounted secrets), `/etc/ssl/private`,
  `/etc/pki` के नीचे के private-key फ़ोल्डर, `/etc/ssh`, और `/etc` तथा `/var/lib` के नीचे के container, cluster
  और credential फ़ोल्डर एक खाली read-only
  फ़ोल्डर होते हैं। इनमें से किसी के नीचे जो रन को चाहिए, उसे वापस उसके ऊपर bind किया जाता है। कोई secret
  इसलिए छिपता है कि वह किस फ़ोल्डर में है, इसलिए नहीं कि उसका नाम सूची में है।
* **आपकी home directory एक खाली tmpfs है**, `$HOME` चाहे कहीं भी point करे:
  `$HOME` और user database में दर्ज home directory, दोनों छिपी रहती हैं।
* **Haskap का data फ़ोल्डर एक खाली फ़ोल्डर से बदल दिया जाता है**, वह चाहे कहीं भी हो, और सिर्फ़
  वही वापस रखा जाता है जो रन को चाहिए: उसके अपने run records, उसकी working copy और
  worktrees, उसके अपने saved records ([रिकॉर्ड का दायरा](#रिकॉर्ड-का-दायरा)), उसका Python
  environment और pinned toolchains। दूसरे रनों के रिकॉर्ड, settings,
  provider keys और sign-ins नहीं दिखते। जो credential फ़ाइल फिर भी
  दिख जाती, उसे एक खाली फ़ाइल से बदल दिया जाता है, और अगर ऐसी कोई फ़ाइल पढ़ी जा सके तो sandbox शुरू होने से
  मना कर देता है।
* **Target repository read-only दिखाई जाती है**, और उसकी top-level dotenv
  फ़ाइलें और वे secret जैसी फ़ाइलें जिन्हें git track नहीं करता (ऐसे नाम जो
  `gate.secret_paths` से match करते हैं, जैसे `certs/dev.key` या `config/.env.local`) खाली
  फ़ाइलों के रूप में दिखती हैं। Working copy सिर्फ़ tracked फ़ाइलों से बनती है, इसलिए किसी जाँच को
  इनकी ज़रूरत नहीं पड़ती। Tracked secret जैसी फ़ाइल working copy में होती है, जहाँ सिर्फ़
  path guard उसे पढ़ने से मना करता है।
* **एक private `/tmp` और एक नया PID namespace**, ताकि कोई host process (UI
  server, publisher) `/proc` में न दिखे।
* **एक allow-listed environment।** रन की process को ऐसे
  variables नहीं मिलते जिनके नाम किसी secret की ओर इशारा करते हैं या उस तक ले जाते हैं (`*_TOKEN`, `*_SECRET`,
  `*_PASSWORD`, `*_API_KEY`, `AWS_*`, `KUBECONFIG`, `DOCKER_*` और अन्य),
  न ही `GITHUB_TOKEN`, `SSH_AUTH_SOCK` या `DBUS_SESSION_BUS_ADDRESS`। एजेंट tools
  और जाँचों को सिर्फ़ `PASSED_ENV` के variables मिलते हैं
  (`harness/runtime/confine.py`)। एजेंट `/proc` के ज़रिए किसी दूसरी process का
  environment नहीं पढ़ सकता।

अंदर, `sandbox.verify` यह सब sandboxed process की अपनी
तरफ़ से जाँचता है, और अगर कुछ भी अब भी पहुँच में हो तो command शुरू होने से मना कर देता है।
`make sandbox-check` दिखाता है कि क्या पहुँच में है और क्या नहीं, और verified platform के बगल में इस मशीन का
platform भी।

**PATH।** Sandbox सिर्फ़ वही PATH entries रखता है जो वह दिखाता है। Relative entry,
छिपा हुआ फ़ोल्डर या किसी snap का फ़ोल्डर हटा दिया जाता है, और रन का पहला रिकॉर्ड
हर एक को कारण के साथ सूचीबद्ध करता है (`run_start.path_dropped`)। Snaps sandbox में नहीं चल सकते:
कोई बुनियादी tool (`sh`, `bash`, `git`, `env`) जो snap हो, अस्वीकार कर दिया जाता है,
और किसी भी दूसरे snap का command रन के अंदर नहीं मिलता।

**ऐसे hosts जिन्हें allow-list नहीं संभाल सकती।** जिस कंप्यूटर के बुनियादी tools
`/usr` के बाहर install हैं (Nix, Guix), वहाँ रन तब तक अस्वीकार किए जाते हैं जब तक
`HASKAP_SANDBOX_WHOLE_ROOT` में कोई कारण set न किया जाए। तब sandbox पूरा
root read-only दिखाता है, credential फ़ोल्डर फिर भी छिपे रहते हैं, और रन का पहला
रिकॉर्ड यह बात दर्ज करता है (`run_start.host_view`)। Haskap यह विकल्प कभी अपने आप नहीं चुनता।

**Package indexes।** `/etc/pip.conf`, `/etc/uv` और आपकी अपनी pip और uv
settings रन में नहीं दिखाई जातीं, क्योंकि उनमें index का password हो सकता है। किसी
mirror से install करने के लिए Haskap के environment में `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX`
(space से अलग किए हुए) या `HASKAP_PYTHON_TRUSTED_HOST` set करें।
Haskap हर रन में इन्हें uv और pip को देता है। जिस URL में user name या
password हो, वह इस्तेमाल नहीं होता (`harness/runtime/python_index.py`)।

### एजेंट tools का confinement

एजेंट जो कुछ भी नियंत्रित करता है, वह सबसे पहले `harness/runtime/confine_check.py`
से होकर शुरू होता है: एजेंट का terminal, उसका file editor और archive reader, target के
tests और Haskap की जाँचें, documentation के examples, working copy में git,
browser जाँचों का sandbox और provider runtimes के sandboxes। Delegate किए गए helpers
और helper searches भी यही रास्ते इस्तेमाल करते हैं। नीचे दिए Landlock और seccomp filter
terminal, file editor, archive reader, tests और जाँचों,
documentation examples और git पर लागू होते हैं। Browser और runtime sandboxes
सिर्फ़ bubblewrap हैं।

* **Landlock ABI 6 या उससे नया** writes को process की अपनी working copy
  या review snapshot और एक scratch directory तक सीमित करता है, और signals तथा abstract
  Unix sockets का दायरा उसी confinement तक रखता है। रन के sandbox में यह यह भी सीमित करता है कि
  एजेंट का terminal, file editor और documentation examples क्या पढ़ते हैं: रन की
  दूसरी working copies, snapshots और scratch फ़ोल्डर, उसके रिकॉर्ड,
  उसका tasks फ़ोल्डर या रन का private `/tmp` नहीं; सिर्फ़ उनकी अपनी जगह, उनके अपने worktree का git
  फ़ोल्डर, checkout, interpreter, toolchains
  और system की फ़ाइलें। जो role सिर्फ़ repository पढ़ता है
  (research, planner, बिना candidate वाला Evaluator), उसकी जगह रन की working
  copy है। वह उसके अंदर builders के worktrees नहीं पढ़ सकता (हर candidate का
  working फ़ोल्डर, uncommitted फ़ाइलों समेत, इस रन के भी और paused रनों के भी)।
  वह उनके अंदर के नाम list कर सकता है, क्योंकि Landlock किसी फ़ोल्डर को list करने का अधिकार
  उसके नीचे की हर चीज़ को देता है। वह copy की git
  history के commits पढ़ सकता है। Reviewer सिर्फ़ उस candidate का snapshot पढ़ता है जो उसे दिया गया।
* **User notification वाला seccomp filter** हर `connect`, `bind`
  और `listen` को process के बाहर के एक supervisor के पास भेजता है
  ([Kernel क्या लागू करता है](#kernel-क्या-लागू-करता-है))।
* **Fail closed।** जहाँ bubblewrap नहीं है या fail हो जाता है, Landlock ABI 6 से नीचे है,
  मशीन के लिए कोई seccomp filter नहीं है या seccomp user notification नहीं है,
  या host view को छोटा नहीं किया जा सकता और कोई fallback घोषित नहीं है, वहाँ शुरुआत
  कारण के साथ अस्वीकार कर दी जाती है (`ConfinementRefused`) और कुछ नहीं चलता।
* **शुरुआत के बाद जाँच।** Confined process जाँचती है कि `no_new_privs`
  set है और उसका Landlock domain उसे अपने starter को signal भेजने से रोकता है, और
  ऐसा न होने पर अपना command चलाने से मना कर देती है। एजेंट के terminal का shell चालू होते ही
  उसे बाहर से जाँचा जाता है। SDK का tmux terminal (जिसका pane एक
  unconfined `/bin/bash` है) Haskap के confined terminal से बदल दिया जाता है
  (`harness/agents/confined_terminal.py`), जो हर session को
  confined shell के रूप में फिर से बनाता है।
* **हर रन की शुरुआत में एक probe।** हर रन हर
  confinement के ज़रिए एक probe शुरू करता है (एक जाँच, और एक terminal: बिना नेटवर्क, सिर्फ़ registry और
  open) और नतीजे को `run_start.confinement` के रूप में रिकॉर्ड करता है। जिस रन का probe
  fail होता है, वह अस्वीकार किया जाता है, और अस्वीकृति रिकॉर्ड होती है।

जिस रन के रिकॉर्ड में Landlock ABI 6 से नीचे दिखे (`run_start.tool_confinement`),
उसे मंज़ूरी के लिए पेश नहीं किया जाता: उसके एजेंट उसका log लिख सकते थे।

### Haskap processes कहाँ शुरू करता है

"एजेंट content" वह सब है जो कोई एजेंट या repository तय करती है: उसकी फ़ाइलें, उसकी
git configuration, model के commands, download किया गया package।

| क्या शुरू होता है | एजेंट content | सीमा |
|---|---|---|
| रन, resume, बातचीत का turn, commit message का draft | एजेंट शुरू करता है | bubblewrap run sandbox (`--unshare-pid --unshare-ipc --die-with-parent --new-session`), फिर रन का probe |
| `sandbox-check` और target checks | target का code | वही run sandbox; ये कोई model call नहीं करते और इन्हें कोई provider key नहीं मिलती |
| एजेंट का terminal, शुरुआत में और हर reset के बाद | हाँ | अपने connection supervisor के तहत `confine.py` (Landlock, seccomp); शुरुआत के बाद जाँचा जाता है |
| File editor और archive reader | जो फ़ाइलें वे पढ़ते हैं | बिना नेटवर्क के `confine.py` |
| Target के tests, Haskap की जाँचें और re-runs, रन के Python installs, attachment readers (`harness/runtime/untrusted.py`) | हाँ | अपनी तरह के नेटवर्क के साथ `confine.py` |
| Documentation examples और documented `--help` | हाँ | बिना नेटवर्क के `confine.py` |
| Working copy या worktree में git | उसकी config और attributes | `host_git.run_confined` (Landlock, कोई नेटवर्क नहीं), reads समेत। `host_git.run` (command settings बंद, कोई global configuration नहीं) सिर्फ़ उन repositories में इस्तेमाल होता है जो Haskap ने बनाईं: managed clones, clean copies और commit store |
| Browser जाँचें: application, उसकी तैयारी, Chrome | हाँ | अपने loopback के अलावा बिना नेटवर्क के bubblewrap (`--unshare-net`) |
| Claude Code, Codex, Kimi Code CLI, GitHub Copilot CLI | model का output | हर एक अपने bubblewrap sandbox में (`--unshare-pid --unshare-ipc --die-with-parent --new-session`, home छिपा हुआ), बिना Landlock या seccomp के, कंप्यूटर के नेटवर्क पर (GLM: सिर्फ़ `api.z.ai`) |
| एक catalog entry | हाँ | उसकी अपनी jail, जिसे रन का entry broker रन के sandbox के बाहर शुरू करता है, जोखिम भरे command की जाँच और model proxy के साथ ([Catalog entries भी उन्हीं नियंत्रणों में चलती हैं](#क्या-लागू-किया-जाता-है)) |
| Git step (push, pull request, merge) | नहीं | आपका account; GitHub token इसी के पास है |
| रन के अंदर OpenHands SDK | workspace | इसके plugin और discovery mechanisms बंद हैं; इसका tmux terminal confined terminal से बदल दिया जाता है |
| Setup: uv, pinned runtimes, `sudo apt-get` से Chrome | नहीं (pinned digests) | आपका shell, जब आप `./setup.sh` चलाते हैं |
| UI server, demo | नहीं | आपका account |

### रिकॉर्ड का दायरा

Sandbox शुरू होने से पहले उसका supervisor तय करता है कि command किन saved records
के लिए है (`harness/runtime/record_scope.py`)। Sandbox tickets फ़ोल्डर का एक ऐसा view
दिखाता है जिसमें सिर्फ़ वही होते हैं:

| Command | अंदर tickets फ़ोल्डर | अंदर runs फ़ोल्डर | अंदर साझा काम की जगहें |
|---|---|---|---|
| बातचीत का turn | उसका अपना transcript, streamed जवाब और attachments; उसका task, अगर हो | उसका अपना spec run | उसकी target repository (या नया project), read-only |
| रन | वह task जिससे वह शुरू हुआ, वह बातचीत जिसने उसे लिखा और उसके attachments, read-only | उसका अपना रन | उसकी target repository, read-only; उसकी working copy, worktrees और snapshot फ़ोल्डर, writable |
| resume | वह task जो उसके origin ने रिकॉर्ड किया, उस बातचीत और उसके attachments के साथ, read-only | उसका अपना रन; वे रन जिन्हें वह आगे बढ़ाता है, read-only | रन की तरह, उसी working copy में जो उसके origin ने इस्तेमाल की |
| `sandbox-check` और target checks | कुछ नहीं | कुछ नहीं | target repository, read-only |

हर दूसरे रन की working copies, worktrees, review snapshots, नए projects और
managed clones छिपे रहते हैं।

**Records reader हर एजेंट को क्या दिखाता है।** अपने रन के अंदर एजेंट
रिकॉर्ड सिर्फ़ read-only `run_records` tool से पढ़ता है
(`harness/context/records_tool.py`), एक allow-list में से। हर दायरा
caller के role के हिसाब से है:

* जो एजेंट बदलाव लिखता है (reviewer, Evaluator और
  उनके helpers के अलावा कोई भी), वह कभी reviewers या Evaluator के अपने रिकॉर्ड नहीं पढ़ता:
  उनकी searches, जवाब, review verdicts और helpers के रिकॉर्ड एक छिपी हुई
  पंक्ति के रूप में दिखते हैं। Loop का producer फिर भी loop की state में Evaluator के scores और
  सबूत पढ़ता है, जो loop का feedback हैं।
* Security या architecture reviewer अपने और अपने helpers के रिकॉर्ड पढ़ता है, कभी
  दूसरे review के या Evaluator के नहीं।
* Evaluator इन सबको पढ़ता है, सिवाय confirming evaluation (किसी rubric के
  confirmation के विरुद्ध Refine) के, जिसे कोई `run_records` नहीं मिलता और पहले के scores के बिना
  एक brief मिलता है।

ये नियम तय करते हैं कि tool क्या लौटाता है। Review blinding की तरह, ये
read boundary नहीं हैं (Landlock writes को सीमित करता है, reads को नहीं)। अंदर, id से lookup (बातचीत,
attachment) भी command की सूची से जाँचा जाता है: कोई जानी हुई या अनुमान से लगाई गई id
अस्वीकार की जाती है और रन की `record_refusals.jsonl` में रिकॉर्ड होती है। Turn जो कुछ लिखता है
और जिसके लिए पूरे फ़ोल्डर की ज़रूरत होती है (नए task का serial number, जाँचा गया transcript),
वह supervisor sandbox के बाहर करता है। UI की history, जो हर
sandbox के बाहर और owner के session के पीछे है, फिर भी हर बातचीत को list करती है।

**Project context।** बातचीत का turn project index या
कोई दूसरी बातचीत नहीं खोल सकता। उसका supervisor turn की
[project context](../../guides/workflows.md#project-context) की requests का जवाब sandbox के बाहर देता है, सिर्फ़
turn की अपनी बातचीत के लिए, और उसी समय जाँचता है कि बातचीत
और हर source एक ही project में हैं, Trash में नहीं हैं, deleted नहीं हैं और अब भी
shared हैं। Turn किसी दूसरी बातचीत या project का नाम नहीं दे सकता। Items
quoted text होते हैं जिनसे secrets हटा दिए गए हैं। वे कोई अनुमति नहीं देते: tools, providers,
ख़र्च, web search, approvals और Git authorization ऐसे code से तय होते हैं जो
उन्हें पढ़ता ही नहीं।

### संरक्षित फ़ाइलें

Task जिन फ़ाइलों और फ़ोल्डरों को *Protected files* (संरक्षित फ़ाइलें) के तहत सूचीबद्ध करता है, वे
हर उस workspace में read-only mount की जाती हैं जहाँ वे दिखती हैं (builders और helpers के worktrees,
test engineer का workspace, reviewers के snapshots, वे trees जिनमें candidate की जाँचें चलती हैं),
इससे पहले कि वहाँ एजेंट का shell, उसका file editor या कोई जाँच शुरू हो। किसी protected path के
ऊपर के फ़ोल्डरों को mount points बना दिया जाता है, ताकि उनका नाम न बदला जा सके। कोई भी
process किसी संरक्षित फ़ाइल को बदल, truncate, replace, rename या delete नहीं कर सकती:
write "Read-only file system" या "Device or resource busy" के साथ fail होता है। ये
mounts sandbox का supervisor बाहर से बनाता है; अंदर की किसी process के पास
उन्हें बनाने या हटाने के अधिकार नहीं हैं (`harness/runtime/protected_fs.py`,
`protect_mounts.py`)। जहाँ वे नहीं बन पाते, वहाँ एजेंट शुरू नहीं होता।
Sandbox एक host फ़ोल्डर को दो paths पर दिखा सकता है (ऐसे symbolic link से पहुँचा गया data फ़ोल्डर
जिसे sandbox नहीं दिखाता, लिखे हुए रूप में भी और
resolved रूप में भी bind होता है)। तब supervisor फ़ाइल को हर path पर read-only mount करता है: वह
उन्हें नाम से नहीं, device और inode number से ढूँढता है। Loop workflow में
evaluator की फ़ाइलें और tests और rubric भी संरक्षित inputs हैं।

Path guard की अस्वीकृतियाँ और अंतिम जाँच `protected_files` (जो उस
candidate को अस्वीकार करती है जिसका diff किसी protected path को छूता है) backstop के रूप में बनी रहती हैं। रन की
**Activity** हर कोशिश को सीधे शब्दों में दिखाती है।

सीमाएँ: supervisor को sandbox के namespaces में join करने की अनुमति होनी चाहिए (अगर host की
policy इसे मना करती है, तो protected files वाले task के एजेंट रुक जाते हैं);
इनमें से किसी mount point के पार rename EXDEV के साथ fail होता है, इसलिए
किसी संरक्षित फ़ाइल के फ़ोल्डर में `mv` और `git mv` copy करते हैं या fail होते हैं; जो protected path
symbolic link है वह अपने target को संरक्षित करता है, लेकिन link को बदला जा सकता है (अंतिम
जाँच इसे पकड़ लेती है); और browser जाँचों के लिए application की throwaway copy
इसके दायरे में नहीं आती। Lockfiles, CI फ़ाइलें और बाक़ी denylisted paths
workspace में read-only नहीं होते: path guard उस tool call को अस्वीकार करता है जो इनमें से किसी का नाम लेती है,
और अंतिम जाँच `denylist_paths` उस candidate को अस्वीकार करती है जो इनमें से किसी को बदलता है। ऐसा
बदलाव जिसे git disk पर बदलाव के बिना रिकॉर्ड करता है (उदाहरण के लिए
`--skip-worktree` के साथ `git update-index`), अंतिम जाँच
`protected_files` से अस्वीकार होता है। Target
repository में untracked secret जैसी फ़ाइलों के masks सिर्फ़ `gate.secret_paths` के नामों को cover करते हैं; वे
symbolic link, किसी nested git repository की ऐसी फ़ाइल जो tracked नहीं है, या
target होने पर Haskap के अपने checkout को cover नहीं करते।

### Path guard

Path guard (`harness/runtime/pathguard.py`) हर tool call पर एक hook है।
Reviewer, read-only role और reader या reviewer
permissions वाले helper के लिए यह उन calls को अस्वीकार करता है जो एजेंट के अपने
workspace के बाहर का path बताती हैं। यह builder या builder के helper को उसके worktree तक नहीं बाँधता:
Landlock यह सीमित करता है कि वे कहाँ लिख सकते हैं, यह नहीं कि वे किसका नाम ले सकते हैं या क्या पढ़ सकते हैं। हर
एजेंट के लिए यह उन calls को अस्वीकार करता है जो denylist का कोई path बताती हैं (CI
configuration, deployment manifests, secrets, lockfiles, Haskap का अपना decision
code), और उन calls को जो credentials वाली फ़ाइल पढ़ती हैं
(`config/pipeline.yaml` में `gate.secret_paths`: `.env*`, keys, certificates,
`*.tfvars`, `secrets/` फ़ोल्डर और इसी तरह की चीज़ें)। एजेंट CI workflows,
Dockerfiles और deployment definitions पढ़ सकता है। हर फ़ैसला रन की
`hooks.jsonl` में एक row है। SDK का hook executor fail open होता है, इसलिए gate
अंतिम diff के विरुद्ध denylist को फिर से जाँचता है।

### रन का Python environment

हर रन का अपना Python environment होता है, जो pinned uv से
`haskap-data/run-envs/<run>/` में बनता है (resume अपने पहले रन वाले environment में ही जारी रहता है)। सिर्फ़ उसी
रन का sandbox इसे mount करता है (`harness/runtime/run_python.py`)। Terminal वाले
एजेंटों के PATH पर यह सबसे पहले होता है और वे इसमें install कर सकते हैं (`uv pip install`,
या `pip`, जो वहाँ uv का pip है)। Haskap पहले एजेंट से पहले और हर candidate की जाँचों से पहले,
tree जो घोषित करता है वह इसमें install करता है, target के code के किसी भी दूसरे run की तरह confined।
हर candidate का अपना environment होता है
(`run-envs/<run>/candidates/<candidate>/venv`), ताकि एक ही समय पर बन रहे candidates
एक-दूसरे के packages न बदल सकें। जाँचें अपना environment
read-only देखती हैं, और हर जाँच उस environment को रिकॉर्ड करती है जिस पर वह चली। Tree में मौजूद
Python lockfile ठीक उसी के versions पर install होती है; hand-off पर Haskap सौंपे गए
candidate का environment उसके tree से फिर से बनाता है, और ऐसी dependency पर block करता है जो
इस्तेमाल हो रही है पर घोषित नहीं, या घोषित है पर installed नहीं। रन पूरा होने के बाद जगह वापस पाने के लिए
`run-envs/<run>` delete करें।

### Browser जाँचें

Test हो रही application और एक headless Chrome एक साथ ऐसे bubblewrap
sandbox में चलते हैं जिसमें अपने loopback के अलावा कोई नेटवर्क नहीं है (`--unshare-net`), जिसे
रन का supervisor रन के sandbox के बाहर से शुरू करता है। Browser एक
खाली profile से शुरू होता है, और एक request filter वह सब रिकॉर्ड करता है जो पेज ने
कहीं और से load करने की कोशिश की। Launch commands सिर्फ़ उसी sandbox में,
candidate की एक copy पर, Haskap के चुने ports पर चलते हैं। Session ख़त्म होने पर हर service का process
group ख़त्म किया जाता है, फिर हर वह दूसरी process जो session की साबित होती है (उससे शुरू हुई,
या उसका token लिए हुए)। हर signal ऐसे pidfd से जाता है जो
process की जाँच से पहले खोला गया था (service का pidfd, उसके शुरू होते समय), इसलिए जिस process ने
दोबारा इस्तेमाल हुआ pid ले लिया हो, उसे कभी signal नहीं जाता।
Sandbox के PID namespace में बचा कुछ भी namespace के साथ ख़त्म हो जाता है।

Node की तैयारी, जो वही install करती है जो उसकी lockfile pin करती है, npm packages तक
सिर्फ़ उस step के चलने के दौरान पहुँचती है, sandbox के बाहर एक relay के ज़रिए
(`harness/specialists/deps.py`)। Relay package और tarball requests का जवाब
execution कंप्यूटर के cache से देता है, जो नहीं है उसे एक upstream
registry से fetch करता है, और client का भेजा कोई header आगे नहीं भेजता। npm खाली user और
global configuration के साथ और install scripts बंद करके चलता है, और हर tarball को
lockfile के integrity hash से जाँचता है। pnpm pinned version है,
`--ignore-scripts --ignore-pnpmfile` के साथ चलता है; यह lockfile version 9.0 install करता है, और
पुरानी lockfile या ऐसा workspace layout जो घोषित से अलग install करता, कुछ भी चलने से पहले
शब्दों में कारण बताकर अस्वीकार कर दिया जाता है।

### Process का जीवनकाल

रन के sandbox में सब कुछ रन के साथ ख़त्म होता है: sandbox का PID namespace
अपने supervisor के साथ ख़त्म हो जाता है। जाँच ख़त्म होने पर उसका process group, और उसका token रखने वाली
हर process, kill कर दी जाती है। जाँच और confined git भी, अपनी शुरू की हुई हर चीज़ के साथ,
तब ख़त्म हो जाते हैं जब उन्हें शुरू करने वाली process नहीं रहती
(`confine.py --parent`)। एजेंट terminal के background jobs उसका shell
ख़त्म होने पर ख़त्म हो जाते हैं। Provider runtime का sandbox उसे शुरू करने वाली process के साथ ख़त्म हो जाता है।

**Stop** (रोकें) रन को SIGTERM भेजता है, ताकि वह अपना रिकॉर्ड लिख सके, और पाँच मिनट बाद भी
जो चल रहा हो उसे kill कर देता है। रन उसे शुरू करने वाले UI के बाद भी चलता रहता है। UI
हर रन की process identity (pid, उस pid के लिए kernel का start time,
boot id और एक token जो सिर्फ़ उस process के पास है) रिकॉर्ड करता है और उस पर lock रखता है
(`harness/runtime/run_control.py`); बाद में आने वाला UI उस रन का control ले लेता है जिसका
UI चला गया हो (`control_reattached`), और जिस रन की process अपने
`run_end` के बिना चली गई हो, उसे `run_orphaned` के रूप में रिकॉर्ड किया जाता है और उसके लिए **Resume** (फिर से शुरू करें) पेश किया जाता है। UI जो रन, resume
या continuation शुरू करता है, वह एक keeper process के तहत चलता है
(`harness/runtime/run_keeper.py`)। Keeper रन के अपने session का leader है और
उसका child subreaper है, इसलिए रन की हर process उसकी descendant बनी रहती है। रन
ख़त्म होने पर keeper वह ख़त्म करता है जो रन पीछे छोड़ गया। जब तक रन चलता है,
keeper रन की processes की सूची (pid और start time) तब लिखता है जब सूची
बदलती है, जिसे हर आधे सेकंड पर जाँचा जाता है। अगर keeper ख़ुद kill हो जाए, तो बाद वाला UI
उस सूची और रिकॉर्ड किए गए session से बची हुई चीज़ें ख़त्म करता है। जो process
उससे आधे सेकंड से कम पहले शुरू हुई, या सूची के
ग़ायब या ख़राब होने पर कोई भी process, उसे signal नहीं भेजा जाता। जिस process को कोई रिकॉर्ड
रन की साबित नहीं करता, उसे signal नहीं भेजा जाता। बातचीत के turn और Git step
का control record होता है, पर keeper नहीं। Commit message के draft के पास दोनों में से कुछ नहीं; वह
उसे शुरू करने वाले UI के साथ ख़त्म होता है। Haskap रन की
process को signal तभी भेजता है जब वह pidfd के ज़रिए process की identity जाँच लेता है। जिस
kernel में pidfd group signals नहीं हैं, वहाँ यह group को number से signal सिर्फ़ तब तक भेजता है
जब तक जाँची गई process अब भी चल रही हो।
UI अपने शुरू किए children को उनके exit होते ही reap कर लेता है
(`harness/runtime/child_reaper.py`)।

## नेटवर्क अनुमतियाँ

### Process के हिसाब से नेटवर्क

Haskap जिस code पर भरोसा नहीं करता, उस पर शुरू की गई हर process को एक तय
set में से एक अनुमति मिलती है, जो इस बात से तय होती है कि process क्या है (`harness/runtime/untrusted.py`,
`NETWORK` और `permissions()`)। वह कहाँ चलती है, इससे उसे कुछ ज़्यादा नहीं मिलता।

* **none**: कोई internet socket बिल्कुल नहीं (न TCP, न UDP, न raw), और Unix sockets
  सिर्फ़ अपनी जगहों में।
* **registries**: package registries, नाम से, Haskap के
  allow-listing proxy के ज़रिए (`terminal_net.AllowListProxy`): PyPI और
  `files.pythonhosted.org`, npm registry, और वे indexes जिनके नाम
  `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX`, `HASKAP_NPM_UPSTREAM` और
  `UV_DEFAULT_INDEX` देते हैं। Loopback पर configured index तक सीधे पहुँचा जाता है,
  और loopback पर process उस तक पहुँचती है जिस पर वह ख़ुद listen करती है। अपना कोई UDP और कोई
  DNS नहीं: registries के नाम proxy resolve करता है।
* **browser-app**: अपना एक network namespace: application और Chrome
  अपने loopback पर, और Node की तैयारी के लिए एक Unix
  socket पर npm relay।
* **app**: सिर्फ़ उस application के दिए गए addresses जिसे Haskap ने इस
  कंप्यूटर पर शुरू किया (`terminal_net.TARGETS`, `confine_net` app allow-list); हर दूसरा
  address अस्वीकार होता है, और कोई address न दिया गया हो तो यह किसी तक नहीं पहुँचता। Test security workflow
  के Attacker एजेंट को यह mode दिया जाता है, एक sealed
  network namespace के अंदर (नीचे "सील किया गया target" देखें), जो इसी को
  terminal की पूरी पहुँच बना देता है। चूँकि run sandbox की कोई process किसी
  namespace में join नहीं कर सकती, इसलिए उस terminal का shell supervisor की तरफ़ (रन के
  broker पर) चलता है, sandboxed और sealed namespace से जुड़ा हुआ।
* **open**: run sandbox का नेटवर्क, नीचे दी गई सीमाओं के साथ। यह सिर्फ़ उस
  एजेंट के terminal को मिलता है जिसकी effective **Downloads** setting **Open** है।
* **loopback**: सिर्फ़ वे loopback ports जिन पर उसका अपना process tree listen करता है (वह
  loopback पर listen कर सकता है, और उसकी helper processes वहाँ आपस में बात कर सकती हैं);
  कोई internet address नहीं, कोई LAN address नहीं, इस कंप्यूटर की कोई दूसरी service नहीं। यह सिर्फ़
  Haskap के चलाए local model के model server को मिलता है
  (`harness/local_llm/server.py`), जो सिर्फ़ अपने scratch फ़ोल्डर में लिखता है,
  अपने runtime और model के फ़ोल्डरों के अलावा Haskap का कुछ नहीं पढ़ता, और
  model की memory तक सीमित एक systemd scope में चलता है। Haskap का model proxy इसका अकेला
  client है: हर request फिर भी proxy की सीमाओं और रिकॉर्ड से होकर जाती है।

| क्या चलता है | अनुमति |
|---|---|
| Target का test suite, reviewer का witness, और इनमें से किसी के भी Haskap re-runs (efficacy, evidence, measurement, completeness, test report) | registries |
| Tree जो घोषित करता है, उसके Haskap installs | registries |
| रन का Python environment बनाना, runner का `--version`, attachment पढ़ना | none |
| Documentation examples और documented `--help` | none |
| Working copy में git (और जिस भी filter का वह नाम ले), file editor, archive reader | none |
| Browser जाँचें | browser-app |
| एजेंट का terminal | none (Downloads Offline), registries (Downloads Registries only), open (Downloads Open) |

रन की web search setting इनमें से कोई row तय नहीं करती: web search और
page reader Haskap के अपने tools हैं ([research.md](../../guides/research.md#who-may-search)),
और सिर्फ़ **Downloads** ही एजेंट का terminal खोलता है। बंद होने पर web
search कोई install या browser जाँच नहीं छीनता; चालू होने पर किसी जाँच या
terminal को कुछ ज़्यादा नहीं देता। किसी allow-list में कोई
model provider या search provider नहीं है, और किसी जाँच को provider key या
session secret नहीं मिलता। Cloud metadata address (`169.254.169.254`, `169.254.170.2`,
`fd00:ec2::254`, `100.100.100.200`) हर mode में अस्वीकार होता है, open
terminal में भी। जो शुरुआत कोई नेटवर्क नहीं बताती, या ऐसी process जिसके लिए Haskap के पास
कोई entry नहीं है, कुछ भी चलने से पहले अस्वीकार कर दी जाती है।

अस्वीकृत connection की सूचना process के अपने error output पर दी जाती है, हर
address के लिए एक बार, उदाहरण के लिए: `haskap: connection to 10.20.30.40:80 refused (a private
or local network address): ...`। रन की शुरुआत यह table और वे
registries रिकॉर्ड करती है जिन तक वह पहुँचता है (`run_start.network`, `run_start.network_hosts`), जिन्हें
हर शुरुआत पर फिर से पढ़ा जाता है, resume की शुरुआत पर भी। हर एजेंट call अपने terminal का
mode और वह क्या अनुमति देता है, रिकॉर्ड करती है (`role_started.terminal_network`, `terminal_hosts`,
`terminal_private_hosts`, `terminal_notes`)।

Model requests terminal से होकर नहीं जातीं। Paid API पर requests
egress proxy से होकर जाती हैं, जिसके पास key होती है। Subscription runtimes अपने
sandbox से सीधे अपने provider को call करते हैं ([Credentials](#credentials))।

### सील किया गया target

Test security उस application की copy को test करता है जिसे Haskap इस
कंप्यूटर पर शुरू करता है। यह उस copy को, और testing एजेंटों के terminals को, एक sealed
network namespace के अंदर चलाता है: हर रन के लिए एक private network namespace
(`harness/runtime/sealed_net.py`)। चूँकि रन के अपने sandbox की कोई process
namespace बना या उसमें join नहीं कर सकती, इसलिए namespace supervisor की तरफ़ बनाया जाता है,
और उसमें join करने वाले shells भी वहीं चलते हैं: शुरू की गई application (उसी
एक app-start path से जिसे browser validation इस्तेमाल करता है), हर proof re-run की confined
process, और हर Attacker का live terminal रन का broker शुरू करता है,
sandboxed और उसी एक namespace से जुड़े हुए।

Sealed target क्या अनुमति देता है: शुरू की गई application अपने loopback पर bind करती है, और
testing terminal (या proof) उस application के address तक पहुँचता है। इसके अलावा कुछ भी
पहुँच में नहीं है, न terminal से, न ख़ुद application से:

* कोई internet नहीं: namespace में loopback से बाहर कोई route नहीं है, इसलिए कोई public host
  कोई packet भेजे जाने से पहले ही अस्वीकार हो जाता है;
* कोई host loopback नहीं: Haskap की अपनी services (UI और उसके ports) और इस
  कंप्यूटर के loopback पर हर दूसरी service एक अलग namespace में हैं, इसलिए वे
  पहुँच से बाहर हैं;
* कोई local network नहीं, कोई DNS नहीं, और कोई cloud metadata address नहीं;
* namespace के अंदर कोई दूसरा port, जो application का नहीं है, app नियम से
  अस्वीकार होता है (defence in depth: अकेला namespace अपने सदस्यों को
  एक-दूसरे तक पहुँचने देता, इसलिए terminal app mode में भी चलता है, `confine_net` app allow-list,
  जो सिर्फ़ शुरू की गई application के address की अनुमति देती है)।

क्यों: testing एजेंट कमज़ोरियों के लिए test हो रही application पर मनमाना input
चलाते हैं। Sealed namespace गारंटी देता है कि वे या
application जो भी करें, वह किसी third party, उस व्यक्ति की दूसरी services, या
ख़ुद Haskap तक नहीं पहुँच सकता: शुरू की गई copy के अलावा पहुँचने को कुछ है ही नहीं। Attacker के
terminal shell को रन का अपना filesystem isolation भी दिया जाता है (उसकी working copy
read-only, Haskap का data और home फ़ोल्डर छिपे हुए, लिखना सिर्फ़ अपने scratch में),
वही bubblewrap sandbox जो शुरू की गई application को मिलता है, इसलिए वह data
फ़ोल्डर या home के secrets उतना ही कम पढ़ सकता है जितना application। अगर namespace
बनाया न जा सके या उसमें join न किया जा सके, तो step को containment के बिना चलाने के बजाय blocker के रूप में
अस्वीकार कर दिया जाता है। Teardown हर shell, application और
namespace को ख़त्म करता है, और कोई process, namespace या thread बाक़ी नहीं रहता।

Attacker application का code पढ़ता है और अपने terminal से शुरू की गई copy को live probe करता है;
वह कोई फ़ाइल नहीं बदलता। वह जो भी proof लौटाता है, Haskap उसे एक
नई sealed copy पर फिर से चलाता है; यही ground truth तय करता है कि कौन-से findings आगे जाते हैं।

### एजेंट terminals

* **none**: वह एजेंट जिसकी effective **Downloads** setting **Offline** है।
* **registries**: वह एजेंट जिसकी effective **Downloads** setting **Registries only** है,
  उसका **Web access**, रन का web search और Settings चाहे जो अनुमति दें, और ऐसा
  terminal जिसे किसी तय की गई call ने set नहीं किया (उसकी call का रिकॉर्ड यह बताता है)। `pip`, `uv`
  और `npm` installs काम करते हैं; किसी web page पर `curl` काम नहीं करता, और न ही इस
  कंप्यूटर के किसी दूसरे program से connection।
* **open**: वह एजेंट जिसकी effective **Downloads** setting उस step में **Open** है
  (`terminal_net.decide`, `network_of`; custom एजेंट की run copy पढ़ी जाती है)।
  रन वही value रखता है जो Start पर थी। `pip`, `git` और `curl` काम करते हैं, और UDP भी। यह उसकी policy के भीतर है; यह कोई egress
  boundary नहीं है। Loopback पर यह फिर भी सिर्फ़ उन्हीं तक पहुँचता है जिन पर इसकी अपनी processes listen करती हैं,
  और किसी भी loopback address पर port 53 (name lookups) तक, और Unix sockets सिर्फ़ अपनी
  जगहों में और system resolver के फ़ोल्डर में, इसलिए कभी
  Haskap के orchestrator, model proxy या Haskap के sockets तक नहीं। Raw, SCTP और
  UDP-Lite sockets अस्वीकार होते हैं।

Helper के terminal को कभी उसके lead से ज़्यादा नहीं मिलता। हर mode में
terminal का शुरू किया server सिर्फ़ loopback पर listen करता है। UDP socket फिर भी
किसी भी address पर port 0 bind कर सकता है।

### Kernel क्या लागू करता है

`harness/runtime/confine_net.py` process tree पर एक seccomp filter install करता है
और उसके बाहर एक supervisor चलाता है:

* Supervisor हर `connect`, `bind` और `listen` पर फ़ैसला करता है। वह
  socket और address की copy बनाता है और call ख़ुद अपनी copy पर करता है, इसलिए जो thread
  जाँच के बाद address बदल दे, उसे कुछ हासिल नहीं होता।
* Registry-only process के लिए internet connection सिर्फ़
  proxy के ठीक उसी address और port पर बनता है, या ऐसे loopback address पर जहाँ उसे ले सकने वाला हर
  listening socket इसी terminal या
  जाँच की किसी process का हो। कोई दूसरा loopback port, local resolver (`127.0.0.53`), Haskap की अपनी services, किसी दूसरे एजेंट के
  servers, या कोई private, link-local, CGNAT या public address नहीं। बिना नेटवर्क वाली
  process कोई internet connection बिल्कुल नहीं बनाती।
* `0.0.0.0` या `::` पर `bind` की जगह loopback पर bind किया जाता है, ताकि application
  `127.0.0.1` और `localhost` से काम करे और कोई दूसरा कंप्यूटर उस तक न पहुँचे। इस कंप्यूटर के
  किसी LAN या public address पर `bind` अस्वीकार होता है (EACCES)।
* Unix socket से connect सिर्फ़ तब किया जाता है जब उसकी फ़ाइल ऐसी जगह के नीचे हो जहाँ
  process लिख सकती है। Supervisor फ़ाइल खोलता है और उसी
  खुली फ़ाइल के ज़रिए connect करता है, इसलिए जाँच के बाद बदला गया path किसी और चीज़ तक नहीं पहुँचता।
* Registry-only और बिना नेटवर्क वाली processes: कोई UDP, raw या दूसरी socket families नहीं,
  कोई Unix datagram sockets नहीं, netlink सिर्फ़ routing की जानकारी के लिए। हर mode में:
  कोई io_uring नहीं और कोई TCP Fast Open नहीं।
* Proxy settings Haskap set करता है और विरासत में मिली settings हटा दी जाती हैं। जो process
  उन्हें हटा दे, या किसी दूसरे proxy की ओर point कर दे, वह इससे ज़्यादा किसी तक नहीं पहुँचती:
  boundary filter है, setting नहीं।
* अगर supervisor fail हो जाए, तो call अस्वीकार हो जाती है। अगर supervisor kill हो जाए,
  तो shell भी उसके साथ ख़त्म हो जाता है। Seccomp user notification के बिना process
  शुरू नहीं होती; यह कभी open पर fall back नहीं करती।

### Allow-list proxy क्या लागू करता है

`terminal_net.AllowListProxy`, orchestrator में, registry-only
terminals और जाँचों को serve करता है:

* `CONNECT` target, या plain-HTTP request का host, normalization (case, एक trailing dot, IDNA) के बाद
  नाम से allow-list से match किया जाता है। किसी भी रूप में
  address literal अस्वीकार होता है, जब तक कोई configured index उसी
  literal से नामित न हो।
* Proxy नाम को एक बार resolve करता है और उसे अस्वीकार करता है जब कोई भी address loopback,
  private, link-local, CGNAT, multicast, reserved या unspecified हो। यह
  उसी address से connect करता है जिसे उसने जाँचा, इसलिए DNS rebinding से कुछ हासिल नहीं होता। Private
  address पर किसी कंपनी का mirror तभी पहुँच में आता है जब `HASKAP_PRIVATE_INDEXES` में उसका नाम हो।
* Public registries के लिए port 443; configured index के लिए वह port जो उसका URL
  बताता है।
* Tunnel में ऐसा TLS होना चाहिए जिसका ClientHello tunnel के अपने host (SNI) का नाम
  ठीक एक बार ले और encrypted ClientHello (ECH या ESNI) न माँगे।
  वरना proxy tunnel बंद कर देता है और registry को कुछ नहीं मिलता। इससे
  SNI के ज़रिए domain fronting रुकती है।
* Redirect client को वापस भेज दिया जाता है, कभी follow नहीं किया जाता।

### किस बात की गारंटी नहीं है

* Tunnel के अंदर सिर्फ़ पहला ClientHello पढ़ा जाता है। Haskap
  TLS decrypt नहीं करता, इसलिए जो CDN encrypted HTTP `Host` के आधार पर route करता है, वह फिर भी
  अपनी कोई दूसरी site serve कर सकता है। Server का
  certificate client जाँचता है, proxy नहीं।
* अनुमत registry अपने यहाँ host किया हुआ कोई भी package serve कर सकती है, और install
  confined process के अंदर package का अपना code चलाता है।
* एजेंट का loopback server दूसरे एजेंटों के terminals से बचा रहता है, उसी
  कंप्यूटर पर Haskap के confinement के बाहर चल रहे programs से नहीं।
* Loopback ownership `connect` के समय जाँची जाती है: किसी दूसरी
  process को सौंपा गया socket, या जाँच के बाद `SO_REUSEPORT` से साझा किया गया port, अलग से
  पहचाना नहीं जाता।
* जो Unix socket कोई और चीज़ process की अपनी जगहों के नीचे बना दे, वह
  पहुँच में होता है।
* Open terminal में UDP datagrams जाँचे नहीं जाते (`sendto` को
  `connect` की ज़रूरत नहीं), और private और LAN addresses पहुँच में होते हैं। किसी दूसरे
  program की सभी interfaces पर bind की गई service इस कंप्यूटर के network
  address से पहुँच में होती है।
* नाम से interface ढूँढने (`if_nametoindex`, scoped IPv6 literal)
  के लिए datagram socket चाहिए, और यह registry-only और बिना नेटवर्क वाली processes में fail होता है।

### Crews

Crews ([crews.md](../../guides/crews.md), `harness/crews/`) तब तक बंद रहता है जब तक owner उसे चालू न करे, और इसके लिए
owner का password और owner के पते पर email किया गया code चाहिए (वही जाँच जो
password बदलने में होती है; एक के लिए शुरू किया गया code दूसरे के लिए कभी स्वीकार नहीं होता)। तब Haskap
Iroh के साथ listen करता है (TLS 1.3 के साथ QUIC, हर Haskap की पहचान settings
फ़ोल्डर में रखी एक Ed25519 key से होती है, mode 600, जिसे हर sandbox छिपाता है)। रन जो भी शुरू करता है, वह इस तक नहीं पहुँच सकता।

* **कौन connect कर सकता है।** किसी connection की हर request उस key से जाँची जाती है जिसने उसे भेजा
  (`node.authorize`): ऐसा व्यक्ति जिसे owner ने जोड़ा ("trusted"); किसी crew के लिए, किसी member के
  Haskap पर उसका host और host के Haskap पर उसके members ("crew"), या कोई ऐसा व्यक्ति जिसे किसी trusted व्यक्ति ने
  crew से मिलवाया; या, सिर्फ़ तब जब कोई link खुला हो या जोड़ने की प्रक्रिया चल रही हो, जोड़ने वाले messages और
  कुछ नहीं। किसी भी दूसरी key का connection कोई message पढ़े जाने से पहले बंद कर दिया जाता है। किसी
  व्यक्ति को अपने लोगों में से हटाने पर सिर्फ़ वे crews बचती हैं जो आप दोनों साझा करते हैं; जिसे crew से निकाला गया, या जिसने
  उसे छोड़ दिया, या जिसकी crew ख़त्म हो गई, उसे उस crew के लिए अब अंदर नहीं आने दिया जाता, और जिस member के Haskap ने crew छोड़ी,
  वह crew से कुछ और नहीं लेता, उसके host को यह पता चलने से पहले भी।
* **किसी व्यक्ति को जोड़ना।** Link में एक बार इस्तेमाल होने वाला 128-bit secret होता है और यह 10
  मिनट बाद या एक बार इस्तेमाल होने पर काम करना बंद कर देता है; secret की तुलना constant time में होती है, और जो key एक घंटे के भीतर पाँच ग़लत
  secrets भेजती है, उसे उस घंटे के बाक़ी समय के लिए अस्वीकार कर दिया जाता है। दोनों में से कोई भी दूसरे को जोड़े, उससे पहले दोनों लोग
  दोनों keys और secret से निकाले गए छह emoji (36 bits) की तुलना करते हैं, ताकि जिसने रास्ते में
  link बदला हो, वह पकड़ में आ जाए।
  Emoji में हर Haskap की एक random value भी शामिल होती है: जुड़ने वाला Haskap पहले अपनी value का सिर्फ़ hash (commitment) भेजता है और inviter की value मिलने के बाद ही अपनी value बताता है, जिसे commitment से मिलाकर जाँचा जाता है (`harness/crews/invite.py`)। किसी भी तरफ़ की value दूसरी तरफ़ की value जानने के बाद चुनी नहीं जा सकती, इसलिए बीच में बैठा कोई व्यक्ति ऐसी key या value नहीं खोज सकता जिससे दोनों तरफ़ के emoji मिल जाएँ: उसके पास 2^36 में एक ही मौक़ा होता है। दोनों Haskap को यह version चाहिए (links version 2 हैं); पुराना Haskap update करने के संदेश के साथ अस्वीकार कर दिया जाता है।
* **क्या पार जाता है।** Messages length-prefixed JSON होते हैं, ज़्यादा से ज़्यादा 2 MiB के, जाँचे गए fields के साथ; साथ भेजी गई
  फ़ाइल ज़्यादा से ज़्यादा 512 MiB की होती है और उसके SHA-256 से जाँची जाती है; सिर्फ़ step की copy और
  उसका नतीजा ही फ़ाइल ले जा सकते हैं, एक Haskap से एक समय में ज़्यादा से ज़्यादा दो (कुल आठ), और सिर्फ़
  तब जब disk पर 1 GiB ख़ाली बचा रहे। Member का Haskap किसी crew के ज़्यादा से ज़्यादा 20 steps
  फ़ैसले के इंतज़ार में रखता है, और पूरे हो चुके step की copies एक घंटे बाद और उसका रिकॉर्ड
  एक हफ़्ते बाद हटा देता है। सिर्फ़ host का Haskap
  crew की बातचीत भेजता है, और member का Haskap उसे सिर्फ़ उसी host से लेता है। Member का
  message host के Haskap पर उसी member के message के रूप में दिखता है (उसकी key और नाम से चिह्नित), और Haskap
  को बताया जाता है कि यह किसने कहा। Owner की कोई key, sign-in, subscription या फ़ाइल किसी
  teammate के पास नहीं जाती। Teammate का Haskap जो कहता है कि वह चला सकता है, वह planner तक सिर्फ़ उन
  shapes के नामों के रूप में पहुँचता है जो किसी catalog entry और किसी connection के होते हैं; वापस भेजी गई अस्वीकृति अपने शब्द सिर्फ़
  अस्वीकृति के लिए ले जाती है (अनुमति नहीं, ठीक से बना हुआ नहीं), कभी किसी error का text नहीं, जो इस
  कंप्यूटर की फ़ाइलों के नाम बता सकता है; और दूसरे Haskap की अस्वीकृति उसी की होने के निशान के साथ, एक पंक्ति में दिखाई जाती है।
* **Teammate का step।** Member के Haskap को पेश किया गया step सिर्फ़ उस crew के host से आता है,
  जाँचे गए fields और रन की working copy की एक copy के साथ, जो regular फ़ाइलों और फ़ोल्डरों का tar होता है
  (कभी `.git`, link या special फ़ाइल नहीं; हर path लिखे जाने से पहले जाँचा जाता है, ज़्यादा से ज़्यादा
  50,000 फ़ाइलें)। यह वहाँ किसी भी रन की तरह चलता है, उस Haskap के sandbox में, उस व्यक्ति के अपने
  connections पर। जो entry चलने से पहले पुष्टि माँगती है, वह उस
  व्यक्ति की पुष्टि के बिना कभी शुरू नहीं होती, उसकी Crew work setting चाहे जो हो। Host के Haskap पर नतीजा सिर्फ़
  उसी Haskap से लिया जाता है जिसे step पेश किया गया था, और सिर्फ़ पहला नतीजा। उसका बदलाव एक Git patch होता है
  जो `git apply` चलने से पहले जाँचा जाता है (confined, रन की हर Git call की तरह): कोई absolute path नहीं, कोई
  `..` नहीं, `.git` में कुछ नहीं, कोई link नहीं बनता। उसके outputs जाँचे गए नामों पर regular फ़ाइलें होते हैं, और
  फिर Haskap की जाँचें उस step को वैसे ही जाँचती हैं जैसे किसी भी step को।
* **Teammate के step के लिए install करना।** Member के Haskap को पेश किया गया ऐसा step, जिसकी entry वहाँ
  installed नहीं है, अपने आप कभी कुछ install नहीं करता: व्यक्ति **Install and run** (install करें और चलाएँ) (या
  **Yes, and install**) चुनता है, जब तक उसने उस crew के लिए **Install what this crew's steps need** चालू न किया हो,
  जो default रूप से बंद है। दोनों ही तरह यह किसी catalog entry का Catalog का अपना install होता है (वही
  जाँचें, वही installer), host की भेजी कोई चीज़ कभी नहीं; licence, sign-in या entry की
  पुष्टि फिर भी उस व्यक्ति से पूछी जाती है। जो step अपने owner का बहुत देर तक इंतज़ार करता है, वह host के
  Haskap पर सिर्फ़ host के अपने रन के ज़रिए चलता है, उसके किसी भी step की तरह (उसका अपना sandbox और connections)।
  किसी दूसरे की जगह लेने वाला coding एजेंट (crew का default नियम, ताकि किसी को install न करना पड़े) एक
  catalog entry है जो उस member के Haskap पर पहले से installed है, उन्हीं में से चुनी गई जो उनके Haskap ने बताया कि उसके पास
  हैं, और उसे किसी भी step की तरह पेश किया जाता है: उनका Haskap offer जाँचता है और उसे उनकी अपनी
  Crew work, approval mode और connections के तहत चलाता है।
* **Teammate का एजेंट।** Saved एजेंट की definition crew की बातचीत के साथ जाती है ताकि उसके
  members **Save a copy** (एक copy save करें) कर सकें; copy वैसे ही import होती है जैसे कोई भी agent फ़ाइल
  (`custom.import_agent`), इसलिए उसे कोई project context, Web access, model chain या
  authorization नहीं मिलता।
* **Relays।** जब दो Haskap सीधे एक-दूसरे तक नहीं पहुँच पाते, तो n0 के public relays
  encrypted traffic ले जाते हैं; वे दोनों keys और traffic का size और timing देखते हैं, उसका content नहीं।

## Credentials

**Provider keys।** Paid API requests egress proxy से होकर जाती हैं
(`harness/runtime/proxy.py`), जिसके पास keys होती हैं। एजेंट को एक per-run
grant मिलता है जिसका, उसे जारी करने वाली process के बाहर, कोई मतलब नहीं। Proxy जो भी request
आगे भेजता है, वह `proxy.jsonl` में log होती है और रन के
spans से मिलाई जाती है। पेज से शुरू किया गया काम **Settings > Models** में save की गई key इस्तेमाल करता है
(`haskap-data/config/provider-keys.json`, mode 600, sandbox से छिपी हुई),
कभी shell में export की गई key नहीं।
पेज को कभी
key वापस नहीं मिलती, सिर्फ़ उसके पहले कुछ characters और आख़िरी चार, और key save करने पर
provider को कुछ नहीं भेजा जाता। Disconnect किया गया connection shell में
export की गई key से तब तक फिर से चालू नहीं होता जब तक कोई key save न की जाए या account फिर से sign in न करे
([providers.md](../../models/providers.md))।

**Subscription runtimes।** Claude Code, Codex, Kimi Code CLI और GitHub Copilot CLI
रन के sandbox के बाहर चलते हैं, उसके supervisor द्वारा शुरू किए जाते हैं, हर एक खाली home वाले
अपने bubblewrap sandbox में। उनके sign-ins ऐसी फ़ाइलों और फ़ोल्डरों में रहते हैं जिन्हें हर
run sandbox छिपाता है, और रन runtime तक सिर्फ़ एक socket से पहुँचता है जिसकी
per-run key उसके एजेंटों के tools के पास नहीं होती। Claude Code Claude sign-in
को अपने configuration फ़ोल्डर में रखता है; Haskap उसे कभी नहीं पढ़ता।
Runtime के अपने tools बंद रहते हैं: role के tools Haskap के हैं, जो
रन के sandbox के अंदर से MCP पर उन्हीं executors, path guard
और confinement के ज़रिए serve होते हैं। Haskap runtime की configuration लिखता है और उसकी home या working
directory में रखे गए instructions, hooks, skills और plugins को नज़रअंदाज़ करता है। पेज को
account का email, plan और status मिलता है, कभी token नहीं। Organization-managed Claude Code settings फिर भी Claude
Code के अपने sandbox के अंदर लागू होती हैं।

**GLM Coding Plan key।** Key रन के supervisor के पास रहती है और सिर्फ़ एक
Claude Code process को `ANTHROPIC_AUTH_TOKEN` के रूप में दी जाती है, कभी रन, tool या
MCP bridge को नहीं। उस process का अपना configuration फ़ोल्डर होता है, वह कभी
Claude sign-in नहीं पढ़ती, और ऐसे sandbox में चलती है जिसका बाहर जाने का एकमात्र रास्ता `api.z.ai` से जुड़ता है।

**GitHub token।** Token कभी किसी sandbox में नहीं दिखता। **Disconnect** (disconnect करें)
saved token को delete करता है और disconnection रिकॉर्ड करता है, इसलिए जब तक आप फिर से connect न करें,
न वह token और न export किया गया `GITHUB_TOKEN` दोबारा इस्तेमाल होता है। हर holder token भेजने से पहले
फिर से जाँच करता है (`harness.github.auth.require_current`), इसलिए
publishing, fetching, cloning और repository list, GitHub तक कोई
request पहुँचे बिना अस्वीकार हो जाते हैं। Haskap GitHub पर token revoke नहीं करता; उसे
GitHub की token settings में delete करें।

## Integrity जाँचें

Gate बताता है कि कोई बदलाव अपने tests, ज़रूरी जाँचों और reviews में पास हुआ या नहीं।
Post-run validation (`harness/decide/postrun.py`) बताता है कि रन के अपने
रिकॉर्ड यह दिखाते हैं या नहीं कि वह configuration के अनुसार बना: हर model call का हिसाब
(grants, charges, proxy log), हर tool call guarded (हर
call के लिए एक path-guard रिकॉर्ड), हर model call अपने role के instructions के साथ, हर subscription
call अपने plan रिकॉर्ड से match करती हुई, हर configured stage और gate नियम मौजूद,
और archive पूरा। Failure `postrun_failed` के रूप में रिकॉर्ड होता है।

रन अपना नतीजा सबसे आख़िर में रिकॉर्ड करता है (`postrun_result`), जो उससे पहले के
audit log, `spans.jsonl`, `hooks.jsonl`, `proxy.jsonl` और
`workflow.json` के digest से, और gate ने जिस candidate को परखा उसकी identity से बँधा होता है। नतीजा चार
states में से एक होता है (`harness/decide/integrity.py`):

| State | मतलब |
|---|---|
| Pending | रन पूरा नहीं हुआ है, या उसका validation अभी चल रहा है |
| Passed | कोई ज़रूरी finding नहीं, और नतीजा अब भी सबूत और candidate से match करता है |
| Failed | किसी ज़रूरी जाँच को उल्लंघन मिला |
| Indeterminate | ज़रूरी सबूत ग़ायब है: कोई जाँच स्थापित नहीं हो सकी, validation कभी पूरा नहीं हुआ, उसके बाद सबूत या candidate बदल गया, या नतीजा किसी candidate commit और tree से बँधा नहीं है |

सिर्फ़ Passed ही मंज़ूरी और publication की अनुमति देता है, और कोई भी चीज़ बाक़ी
states को override नहीं करती। Informational findings (ऐसी call जिसे egress proxy ने अस्वीकार किया) चेतावनी के रूप में दिखाए जाते हैं
और block नहीं करते। Resume एक नया रन है जिसका अपना validation होता है।
रिकॉर्ड कभी दोबारा नहीं लिखे जाते: मौजूदा नियमों के तहत पुनर्मूल्यांकन हर बार
रिकॉर्ड पढ़े जाने पर उन्हीं से निकाला जाता है। मंज़ूरी इन नतीजों का इस्तेमाल कैसे करती है, यह
[workflows.md](../../guides/workflows.md#review-and-approval) में है।

## सीमाएँ

### प्लेटफ़ॉर्म

एक कंप्यूटर पर verify किया गया: Ubuntu 26.04.1 LTS, x86_64, kernel 7.0, bubblewrap
0.11.1, Landlock ABI 8, seccomp user notification और unprivileged user
namespaces के साथ। `make sandbox-check` इस मशीन के versions verified versions के
बगल में दिखाता है।

Supported, लेकिन verify नहीं किए गए: दूसरे Linux x86_64 systems, और Linux ARM64
(aarch64) systems, kernel 6.12 या उससे नए (Landlock ABI 6), bubblewrap और unprivileged user namespaces के साथ। ऐसे
host पर किसी tool को `/etc` की ऐसी entry चाहिए हो सकती है जो allow-list में नहीं है;
`HASKAP_SANDBOX_WHOLE_ROOT=<reason>` set करने से पूरा root read-only दिखता है, और यह
हर रन में रिकॉर्ड होता है।

कमज़ोर confinement के साथ चलाने के बजाय अस्वीकार किए जाते हैं:

* macOS और Windows: supported नहीं। Haskap का confinement Linux का है
  (Landlock, seccomp, namespaces)।
* Landlock ABI 6 से नीचे वाले या seccomp user notification के बिना kernels, और
  ऐसे hosts जो unprivileged user namespaces की अनुमति नहीं देते (bubblewrap शुरू नहीं हो सकता)।
* Nix और Guix, जब तक `HASKAP_SANDBOX_WHOLE_ROOT` set न हो।

Unsupported और test नहीं किए गए: WSL, Haskap चलाने वाले containers, और
x86-64 और ARM64 के अलावा दूसरे processor architectures। Sandbox में aarch64 syscall numbers हैं, लेकिन इसे
ARM64 पर चलाया नहीं गया है।

ज्ञात प्रतिबंध: snap से install किए गए commands रन में नहीं चलते, और host की
pip और uv configuration नहीं पढ़ी जाती।

### Git

Haskap का git (`harness/runtime/host_git.py`) git 2.45.1 या उससे नया माँगता है। यह
ऐसी settings पर निर्भर है जो repository को चलाने के लिए कोई command बताने से रोकती हैं:
`core.hooksPath` और खाली `credential.helper` (git 2.9),
`protocol.<name>.allow` (2.12), `GIT_CONFIG_GLOBAL` (2.32), `core.fsmonitor=false`
को off के रूप में पढ़ा जाना (2.36), `GIT_NO_LAZY_FETCH` (2.45.0), और local-clone ownership check के साथ
upload-pack का lazily fetch करने से इनकार (CVE-2024-32004, 2.45.1)। जो
git पुराना version बताता है, या कोई version नहीं बताता, उसे नहीं चलाया जाता: git calls कारण के साथ fail होती हैं,
और रन अपनी शुरुआती जाँच पर अस्वीकार होता है। किसी distribution का पुराना git, जिसमें
fixes backport किए गए हों, वह भी अस्वीकार होता है। Ubuntu 26.04 का git (2.53) काफ़ी
नया है। जहाँ कंप्यूटर का git पुराना है (Ubuntu 24.04 में 2.43 है), वहाँ `./setup.sh`
git 2.53.0 को उसके source tarball से build करता है, kernel.org की signed `sha256sums.asc` में दिए sha256 से
जाँचकर, toolchains फ़ोल्डर के नीचे उसके अपने फ़ोल्डर में (`harness/runtime/own_git.py`)। इसके बाद Haskap की git calls वही build चलाती हैं,
जिसका version किसी भी git की तरह जाँचा जाता है, और https remotes system के CA certificates के साथ libcurl
इस्तेमाल करते हैं। यह build sandboxes में read-only bind होता है। स्रोत: git के release notes (2.9.0, 2.12.0, 2.32.0, 2.45.0, 2.45.1,
2.39.4) और git-scm.com पर git, git-config और git-upload-pack के manuals।

**Submodules।** Haskap की हर git call `diff.submodule=short` और
`status.submoduleSummary=false` pin करती है, इसलिए किसी बदलाव को पढ़ने से कभी किसी
submodule के अंदर git शुरू नहीं होता, और submodule की अपनी
configuration जिस diff driver या दूसरे command का नाम ले, वह नहीं चलता। जो submodule दूसरे commit पर चला गया हो, वह अपने पुराने और नए
commit ids के रूप में दिखता है (`tests/security/test_git_submodule_diff.py`)। Haskap के
अपने repositories में fetches `--no-recurse-submodules` इस्तेमाल करते हैं, और Haskap कभी
git से किसी submodule को fetch या update करने को नहीं कहता। Submodule में क्या है, उसका review
या जाँच नहीं होती।

**Git authorizations।** रिकॉर्ड किए गए authorization का digest keyed नहीं है:
authorization सिर्फ़ रन के publication रिकॉर्ड की file permissions से सुरक्षित है, जो
हर ऐसे फ़ोल्डर के बाहर है जिसमें एजेंट लिख सकता है। Authorization लागू करते समय candidate,
repository और remote की जाँचें फिर से चलाई जाती हैं।

### अन्य सीमाएँ

**Sandbox जोखिम घटाता है; यह पूर्ण isolation नहीं है।** यह
built-in और custom एजेंटों पर समान रूप से लागू होता है। Custom एजेंट अपने base से ज़्यादा access नहीं पा सकता,
लेकिन उसके instructions उससे उस access का बुरा इस्तेमाल करवा सकते हैं, उदाहरण के लिए
अपनी copy में ख़राब code लिखना या ग़लत ब्योरा देना। इसी के लिए
जाँचें, स्वतंत्र review और आपकी मंज़ूरी मौजूद हैं।

**Path guard यह परखता है कि tool call किसका नाम लेती है, यह नहीं कि program क्या करता है।** एक बार
command की अनुमति मिल जाने पर, वह जो script लिखता या चलाता है, वह दूसरे paths compute कर सकती है।
Landlock फिर भी सीमित करता है कि वह कहाँ लिख सकती है; यह सीमित नहीं करता कि वह क्या पढ़ सकती है।

**बाहर से लाया गया content भरोसेमंद नहीं है।** किसी dependency की README या remote error
message में instructions हो सकते हैं। Path guard और Landlock यह सीमित करते हैं कि
injected instruction disk पर किस तक पहुँच सकता है। Builder को उसकी अपनी working copy के अंदर
क्या लिखने के लिए मनाया जा सकता है, इसकी कोई सीमा नहीं है; वह बदलाव फिर किसी भी दूसरे बदलाव की तरह
review में जाता है। एजेंट संदिग्ध injection प्रयासों की सूचना देते हैं, और UI उन्हें दिखाता है,
लेकिन ये एजेंटों के अपने दावे हैं, कोई detector नहीं।

**दो model families के reviewers के फ़ैसले आपस में correlated होते हैं।** जब Anthropic और OpenAI ही
reviewing families हों, तो किसी candidate के दोनों reviewers उसी family से आते हैं जिसने
उसे build नहीं किया, इसलिए उनके verdicts correlated होते हैं। Reviewer का सबूत अक्सर
Haskap के फिर से चलाने पर reproduce नहीं होता; re-run एक रिकॉर्ड है, कोई
filter नहीं।

**Provider outage से reviewers हट जाते हैं।** अगर reviewing family का provider
down है और reviewer के backups ख़त्म हो चुके हैं, तो review अधूरा रहता है, अंतिम
जाँचें अस्वीकार करती हैं, और रन आपके पास escalate होता है।

**ख़र्च और request सीमाओं की अपनी हदें हैं।** Haskap क्या सीमित नहीं कर सकता, यह
[billing-and-limits.md](../../models/billing-and-limits.md#what-haskap-cannot-limit) में है।

**Stop चल रहे test suite का इंतज़ार करता है।** Builder के test run के दौरान stop
तब लागू होता है जब suite लौटता है।

**Locks local हैं।** Run control `flock` इस्तेमाल करता है, जो एक runs फ़ोल्डर साझा करने वाले
दो कंप्यूटरों के बीच तालमेल नहीं बिठाता।

**Audit log tamper-evident नहीं है।** `spans.jsonl` hash-chained है;
`audit.jsonl` append-only है और हर पंक्ति पर fsync होता है, जो crash झेल लेता है, पर
edit नहीं।

**Remote इस्तेमाल आपके gateway पर निर्भर है।** Generated Caddy configuration
अपनी certificate authority के साथ HTTPS serve करती है और TLS handshake के बाद non-private addresses को
अस्वीकार करती है; असली perimeter host firewall है। Device session
उस browser के storage में रखा एक bearer credential है। Haskap internet के सामने रखने के लिए नहीं बना है
([remote.md](../../install/remote.md#https-gateway))।

**Specialists परखते हैं, Haskap जाँचता है।** Browser failure तभी block करता है जब Haskap का execute किया
assertion model के बिना replay पर फिर से fail होता है। Visual
finding कभी block नहीं करती। Simulated user एक model है जो व्यक्ति की तरह काम करता है, और उस पर
यही label लगा होता है; यह असली users के बारे में सबूत नहीं है।

**एक owner।** UI एक व्यक्ति के लिए बनाया गया है। Email code उतना ही
मज़बूत है जितना owner का mailbox और codes भेजने वाला mail account: दोनों को
सुरक्षित रखें ([access.md](../../install/access.md))।
