<p align="center">
  <img src="../../../assets/haskap-oss.png" alt="Haskap logo" width="112">
</p>

<h1 align="center">Haskap</h1>

<p align="center">
  <a href="../../../README.md">English</a> ·
  <a href="../zh-CN/README.md">简体中文</a> ·
  <a href="../es/README.md">Español</a> ·
  <b>हिन्दी</b> ·
  <a href="../pt-BR/README.md">Português (Brasil)</a> ·
  <a href="../fr/README.md">Français</a> ·
  <a href="../ja/README.md">日本語</a> ·
  <a href="../ko/README.md">한국어</a> ·
  <a href="../de/README.md">Deutsch</a> ·
  <a href="../he/README.md">עברית</a> ·
  <a href="../ar/README.md">العربية</a> ·
  <a href="../id/README.md">Bahasa Indonesia</a> ·
  <a href="../ru/README.md">Русский</a> ·
  <a href="../tr/README.md">Türkçe</a> ·
  <a href="../vi/README.md">Tiếng Việt</a> ·
  <a href="../pl/README.md">Polski</a>
</p>

<p align="center">
  यह अंग्रेज़ी दस्तावेज़ <a href="../../../README.md">README.md</a> का अनुवाद है; जहाँ दोनों में अंतर हो, वहाँ अंग्रेज़ी संस्करण सही माना जाए।
</p>

<p align="center">
  एक open-source software factory: सबसे अच्छे open-source AI projects, हर एक काम के उस हिस्से के लिए
  इस्तेमाल होता है जिसे वह सबसे अच्छा करता है, और सब आपके idea से लेकर merged pull request तक एक
  pipeline में जुड़े हैं। ये बिना किसी बदलाव के आपके अपने कंप्यूटर पर चलते हैं, और हर एक उन्हीं
  नियंत्रणों के भीतर: sandbox, आपकी ख़र्च सीमा, और आपकी मंज़ूरी से पहले कुछ भी नहीं रखा जाता।
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alpha.** Haskap Linux और macOS पर चलता है। Bugs और बदलावों के लिए तैयार रहें।

## यह क्या करता है

अच्छा software बनाने में कई steps लगते हैं: idea को आकार देना, planning, code लिखना, उसे test करना,
security समस्याओं के लिए उसे scan करना, उसका review करना और उसे ship करना। All-in-one tools इनमें से
कुछ steps अच्छे से करते हैं और बाक़ी को बस खानापूर्ति की तरह। Haskap हर step को ऐसे open-source
project को सौंपता है जो ठीक उसी step के लिए बना है और जिसे बहुत से लोग पहले से इस्तेमाल और test कर
चुके हैं, और उन्हें एक pipeline में जोड़ता है जिसे आप एक बातचीत से चलाते हैं।

- **कुछ भी चलने से पहले बात कर लीजिए।** एक बातचीत शुरू कीजिए और पहले idea को परखने के लिए एजेंटों को
  @mention कीजिए: Critic, **Red team**, **Assumption auditor**, **Novelty analyst** और Reviewer,
  या वे एजेंट जो आपने ख़ुद बनाए हैं। जब तक आप न कहें, कुछ भी शुरू नहीं होता
  ([एजेंट](../../guides/agents.md))।
- **Catalog से बना plan।** बताइए कि आपको क्या चाहिए। Haskap जो जानना ज़रूरी है वह पूछता है और 115
  catalog entries में से एक workflow प्रस्तावित करता है: coding एजेंट (OpenCode, Codex,
  OpenHands, Aider और भी), security scanners (Trivy, Gitleaks, OSV-Scanner, Opengrep), research,
  documentation और media tools, और skill packs। हर एक किसी version पर pinned है और ठीक वैसे ही चलता
  है जैसा उसके लेखकों ने उसे बनाया ([Catalog entries](../../guides/entries.md))।
- **Idea से merged pull request तक।** एक रन बदलाव बनाता है, tests चलाता है, उसे जाँचता है, और किसी
  दूसरी family के model से उसका review करवाता है। आप उसे मंज़ूरी देते हैं, फिर Haskap pull request
  खोलता है और जब तक आप merge न कर दें, उसके checks और reviews पर नज़र रखता है। कोई check fail हो तो
  **इसे ठीक करें** का विकल्प मिलता है ([Workflows](../../guides/workflows.md))।
- **हर tool के लिए वही नियंत्रण।** हर entry अपने sandbox में, आपके connections पर, एक ही ख़र्च सीमा
  के भीतर चलती है; उसके जोखिम भरे commands जाँचे जाते हैं और उसने जो बनाया वह भी जाँचा जाता है। आपकी
  मंज़ूरी से पहले कुछ भी नहीं रखा जाता ([सुरक्षा](security.md))।
- **आपके अपने एजेंट और workflows।** जो काम आप अक्सर करते हैं, उसके लिए Haskap से एक एजेंट बनवाइए, या
  कोई पसंदीदा workflow save कीजिए। किसी भी बातचीत में अपने एजेंटों को @mention कीजिए, उन्हें steps
  के रूप में इस्तेमाल कीजिए, और साझा करने के लिए एजेंट और workflows export या import कीजिए।
- **आपके models, आपकी मशीनें।** Claude, ChatGPT, GitHub Copilot, Kimi या GLM plan, कोई API key,
  OpenRouter, या कोई local model इस्तेमाल कीजिए ([Model providers](../../models/providers.md))। इसी
  कंप्यूटर पर, उस पर चल रही किसी VM में, या आपकी जोड़ी हुई किसी दूसरी मशीन पर चलाइए
  ([मशीनें](../../guides/machines.md))।
- **कोई भी project जोड़ सकता है।** Catalog pull request से बढ़ता है: entry के रूप में जोड़े गए
  open-source project को तुरंत sandbox, सीमाएँ, model connections और workflows मिल जाते हैं
  ([योगदान](CONTRIBUTING.md))।

## Install करना

Linux पर आपको x86-64 और kernel 6.12 या उससे नया चाहिए। ARM64 source से चलता है, लेकिन उसे शुरू से
अंत तक verify नहीं किया गया है। Mac app के लिए [macOS](../../install/macos.md) देखें। Native Windows
support प्रायोगिक है, और इसके लिए Docker, WSL या virtual machine की ज़रूरत नहीं है; देखें [Windows](../../install/windows.md)।

### Desktop app (.deb)

[Releases](https://github.com/haskap-oss/haskap/releases) से `.deb` download करें, फिर:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

या source code की copy से `make deb` चलाकर package खुद build करें; [Packages build करना](../../install/desktop-app.md#build-the-packages) देखें।

अपने application menu से **Haskap OSS** खोलें। पहली बार शुरू होने पर यह इस कंप्यूटर की जाँच करता है और
पूछता है कि कौन-सा size install करना है (**Light**, **Medium** या **Full**); जब तक आप चुनते नहीं, कुछ भी
install नहीं होता। फिर यह Haskap खोलता है। इसे हटाने के लिए: `sudo apt remove haskap-desktop`।

[Install sizes](../../install/sizes.md) हर size की entries और हर एक की disk space बताता है।

### Mac app

Mac app native रूप से चलता है, किसी virtual machine के बिना। इसे
[Releases](https://github.com/haskap-oss/haskap/releases) से download करें, फिर पहली बार खोलने, Mac पर
क्या चलता है और रन कैसे confined रहते हैं, यह जानने के लिए [macOS](../../install/macos.md) पढ़ें।

### Source से

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` जो कुछ missing है उसे install करता है, हर download को उसके pinned hash से जाँचता है, और
Haskap को आपके browser में खोलता है। किसी installation को जारी रखने या ठीक करने के लिए इसे कभी भी
दोबारा चलाएँ। `./setup.sh --required-only` catalog entries को छोड़ देता है, और
`./setup.sh status` दिखाता है कि क्या installed है। विवरण: [Getting started](../../install/getting-started.md)।

## पहली शुरुआत

1. **इस कंप्यूटर पर शुरू करें** दबाएँ: किसी account की ज़रूरत नहीं है। Haskap को किसी दूसरे डिवाइस से खोलने के लिए, बाद में
   **सेटिंग्स, ऐक्सेस और डिवाइस** में साइन-इन जोड़ें ([ऐक्सेस](../../install/access.md))।
2. **Settings, Models** में एक model जोड़ें।
3. नई बातचीत में बताएँ कि आपको क्या चाहिए।

## स्वीकृति मोड

कुछ भी रखने से पहले Haskap जाँचता है कि रन ने क्या बनाया। स्वीकृति मोड तय करता है कि वह आपसे पूछे बिना कितना करता है। इसे send button के पास वाले chip से चुनें; **पूछें** default है।

| | **पूछें** | **जाँच पास होने पर** | **पूरी तरह ऑटो** |
|---|---|---|---|
| रन ने जो बनाया उसे रखना | आपसे पूछता है | हर जाँच पास हो तो रखता है, नहीं तो पूछता है | रखता है और बताता है कि जाँचों में क्या मिला |
| चलते रन का plan बदलना | आपसे पूछता है | आपसे पूछता है | बदल देता है और बातचीत में बताता है |
| रन की ख़र्च सीमा, या उसका plan कितनी बार बदल सकता है, बढ़ाना | आपसे पूछता है | आपसे पूछता है | बाकी काम इसके लायक हो तो बढ़ाता है, और बताता है |
| GitHub पर push करना | आपसे पूछता है | आपसे पूछता है | आपसे पूछता है |
| **बहुत अधिक** जोखिम वाली कार्रवाई: ऐसी कार्रवाई जो पोस्ट करे, भुगतान करे या पूर्ववत न की जा सके | आपसे पूछता है | आपसे पूछता है | आपसे पूछता है |

हर मोड में लक्ष्य और आख़िर की जाँचें वैसी ही रहती हैं, और API keys के लिए आपकी रोज़ की ख़र्च सीमा लागू रहती है। नया मोड हर उस रन पर लागू होता है जिसकी जाँचें उसके बाद पूरी होती हैं ([Haskap रन कैसे चलाता है](../../guides/workflows.md#haskap-drives-the-run))।

## दस्तावेज़

- [Getting started (शुरुआत करना)](../../install/getting-started.md)
- [Catalog entries](../../guides/entries.md)
- [Model providers](../../models/providers.md) और [provider नियम](../../models/providers-policy.md)
- [Billing और सीमाएँ](../../models/billing-and-limits.md)
- [सुरक्षा](security.md)
- [macOS](../../install/macos.md)
- [Windows (प्रायोगिक)](../../install/windows.md)
- [Troubleshooting (समस्या निवारण)](../../install/troubleshooting.md)
- [सारे दस्तावेज़](../../README.md)

## Free और non-free

Haskap, और इस repository में `nonfree_upstream/` के बाहर की हर चीज़, open source है।
जिन entries का licence free नहीं है (जैसे केवल non-commercial), वे अपने-अपने licences के तहत
`nonfree_upstream/` में रहती हैं, और कोई plan उनमें से किसी को इस्तेमाल करे, उससे पहले Haskap आपसे पूछता है।
Haskap में कुछ भी उन पर निर्भर नहीं है। देखें [Free और non-free entries](../../guides/entries.md#free-and-non-free-entries)
और [Compliance](../../reference/compliance.md)।

Licence: Apache-2.0 ([LICENSE](../../../LICENSE))। [Third-party notices](../../../THIRD_PARTY_NOTICES.md)।

## योगदान

मदद करना चाहते हैं? पहले [Haskap में योगदान](CONTRIBUTING.md) पढ़ें: इसमें बताया गया है कि Haskap क्या है और हर बदलाव किन नियमों का पालन करता है।
