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
  लोकप्रिय open-source AI एजेंट और workflows, बिना किसी बदलाव के, आपके अपने Linux या Mac कंप्यूटर पर चलते हैं,
  और हर एक उन्हीं नियंत्रणों के भीतर: उसका अपना sandbox, आपकी ख़र्च सीमा, और आपकी मंज़ूरी से पहले
  कुछ भी नहीं रखा जाता।
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alpha.** Haskap Linux और macOS पर चलता है। Bugs और बदलावों के लिए तैयार रहें।

## यह क्या करता है

- **Open-source projects का एक catalog।** Coding एजेंट, research tools, security scanners,
  skill packs और बहुत कुछ; हर एक किसी version पर pinned है और ठीक वैसे ही चलता है जैसा उसके लेखकों ने उसे बनाया
  ([Catalog entries](../../guides/entries.md))।
- **एक ही बातचीत।** बताइए कि आपको क्या चाहिए। Haskap जो जानना ज़रूरी है वह पूछता है, जो installed है
  उसी से एक plan प्रस्तावित करता है, और जब आप Start run (रन शुरू करें) दबाते हैं तब उसे चलाता है।
- **हर entry के लिए वही नियंत्रण।** हर रन sandbox में होता है, आपके connections इस्तेमाल करता है,
  आपकी ख़र्च सीमा के भीतर रहता है, उसके जोखिम भरे commands जाँचे जाते हैं, और उसने जो बनाया वह भी
  जाँचा जाता है। कुछ भी रखे जाने से पहले नतीजे को आप मंज़ूरी देते हैं ([सुरक्षा](security.md))।
- **आपके अपने एजेंट और workflows।** जो काम आप अक्सर करते हैं, उसके लिए Haskap से एक एजेंट बनवाइए,
  फिर किसी भी बातचीत में उसे @mention कीजिए या किसी workflow में एक step के रूप में इस्तेमाल कीजिए
  ([एजेंट](../../guides/agents.md), [Workflows](../../guides/workflows.md))।
- **आपके models।** Settings, Models में Claude, ChatGPT, Kimi या GLM plan, GitHub Copilot (प्रयोगात्मक),
  OpenRouter, कोई API key, या Ollama अथवा llama.cpp जैसा local model server जोड़िए ([Model
  providers](../../models/providers.md))।
- **चलाने की जगहें।** कोई step इसी कंप्यूटर पर, इस पर चल रही Linux VM में, या Settings, Machines में जोड़े गए
  किसी दूसरे कंप्यूटर या server पर चलाइए, हर जगह वही नियंत्रण ([मशीनें](../../guides/machines.md))।
- **क्रू।** अपनी बातचीत उन लोगों के साथ साझा कीजिए जिन पर आप भरोसा करते हैं, हर कोई अपने Haskap पर; host का
  Haskap plan को रखता है और उसे चलाता है ([क्रू](../../guides/crews.md))।
- **आपके दूसरे devices से।** अपने फ़ोन या किसी दूसरे कंप्यूटर से Haskap खोलिए, घर पर या Tailscale जैसे VPN के
  ज़रिए; काम इसी कंप्यूटर पर चलता रहता है ([Remote access](../../install/remote.md))।
- **हर पेज पर सहायता।** **?** बटन Haskap के अपने documentation से उसके बारे में सवालों के जवाब देता है ([Help
  assistant](../../guides/help-assistant.md))। Haskap के पेज 16 भाषाओं में हैं।

## Install करना

Linux पर आपको x86-64 और kernel 6.12 या उससे नया चाहिए। ARM64 source से चलता है, लेकिन उसे शुरू से
अंत तक verify नहीं किया गया है। Mac app के लिए [macOS](../../install/macos.md) देखें। Native Windows
support प्रायोगिक है और opt-in है; देखें [Windows](../../install/windows.md)।

### Desktop app (.deb)

[Releases](https://github.com/haskap-oss/haskap/releases) से `.deb` download करें, फिर:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

अपने application menu से **Haskap OSS** खोलें। पहली बार शुरू होने पर यह इस कंप्यूटर की जाँच करता है और
पूछता है कि कौन-सा size install करना है (**Light**, **Medium** या **Full**); जब तक आप चुनते नहीं, कुछ भी
install नहीं होता। फिर यह आपसे owner सेट अप करने को कहता है। इसे हटाने के लिए: `sudo apt remove haskap-desktop`।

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
`./setup.sh check` दिखाता है कि क्या installed है। विवरण: [Getting started](../../install/getting-started.md)।

## पहली शुरुआत

1. Owner बनें: आपका Gmail पता, एक Haskap password, एक Gmail app password, फिर वह
   code जो Haskap आपको email करता है ([Sign in करना](../../install/access.md))।
2. **Settings, Models** में एक model जोड़ें।
3. नई बातचीत में बताएँ कि आपको क्या चाहिए।

## दस्तावेज़

- [Getting started (शुरुआत करना)](../../install/getting-started.md)
- [Catalog entries](../../guides/entries.md)
- [एजेंट](../../guides/agents.md) और [workflows](../../guides/workflows.md)
- [मशीनें](../../guides/machines.md) और [क्रू](../../guides/crews.md)
- [Remote access](../../install/remote.md)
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
और [Compliance](../../../COMPLIANCE.md)।

Licence: Apache-2.0 ([LICENSE](../../../LICENSE))। [Third-party notices](../../../THIRD_PARTY_NOTICES.md)।
