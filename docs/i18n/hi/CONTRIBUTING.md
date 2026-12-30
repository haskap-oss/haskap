<h1 align="center">Haskap में योगदान</h1>

<p align="center">
  <a href="../../../.github/CONTRIBUTING.md">English</a> ·
  <a href="../zh-CN/CONTRIBUTING.md">简体中文</a> ·
  <a href="../es/CONTRIBUTING.md">Español</a> ·
  <b>हिन्दी</b> ·
  <a href="../pt-BR/CONTRIBUTING.md">Português (Brasil)</a> ·
  <a href="../fr/CONTRIBUTING.md">Français</a> ·
  <a href="../ja/CONTRIBUTING.md">日本語</a> ·
  <a href="../ko/CONTRIBUTING.md">한국어</a> ·
  <a href="../de/CONTRIBUTING.md">Deutsch</a> ·
  <a href="../he/CONTRIBUTING.md">עברית</a> ·
  <a href="../ar/CONTRIBUTING.md">العربية</a> ·
  <a href="../id/CONTRIBUTING.md">Bahasa Indonesia</a> ·
  <a href="../ru/CONTRIBUTING.md">Русский</a> ·
  <a href="../tr/CONTRIBUTING.md">Türkçe</a> ·
  <a href="../vi/CONTRIBUTING.md">Tiếng Việt</a> ·
  <a href="../pl/CONTRIBUTING.md">Polski</a>
</p>

<p align="center">
  यह अंग्रेज़ी दस्तावेज़ <a href="../../../.github/CONTRIBUTING.md">CONTRIBUTING.md</a> का अनुवाद है; जहाँ दोनों में अंतर हो, वहाँ अंग्रेज़ी संस्करण सही माना जाए।
</p>

यहाँ आने के लिए शुक्रिया। Haskap अभी शुरुआती दौर में है, और किसी भी आकार की मदद सच में फ़र्क़ डालती है:
एक bug report, एक fix, एक अनुवाद, Mac या Windows versions पर काम, एक नई catalog entry, या कोई ऐसा
feature जो आप चाहते हैं कि इसमें हो। यह पेज बताता है कि Haskap क्या बनना चाहता है, इसे कैसे चलाएँ, और
किसी pull request में हम क्या देखते हैं।

## हम क्या बना रहे हैं

Software बनाने में बहुत से steps लगते हैं: idea को आकार देना, planning, code लिखना, testing, security
checks, review और ship करना। बहुत से open-source projects इनमें से कोई एक step बहुत अच्छे से करते हैं।
Haskap उन्हें साथ लाता है। हर step उस project को जाता है जो उसमें सबसे अच्छा है, projects एक pipeline
में जोड़े जाते हैं, और पूरी चीज़ एक बातचीत से चलती है, आपके अपने models पर और आपकी अपनी मशीनों पर।

Haskap उन projects की जगह लेने या उनका काम दोबारा बनाने की कोशिश नहीं करता। यह उनके चारों ओर की परत
है: sandbox, ख़र्च सीमा, model connections, workflows, और आख़िर में मंज़ूरी का step। जब किसी काम के लिए
नए तरह के tool की ज़रूरत हो, तो जवाब आमतौर पर एक नई catalog entry होता है, न कि Haskap के अंदर नया code
जो वह काम ख़ुद करे।

## वह वादा जिससे बाक़ी सब निकलता है

Catalog का हर project ठीक वैसे ही काम करना चाहिए जैसे वह Haskap के बिना करता है: हर feature, हर mode
और हर supported एजेंट, हर model connection पर और हर उस जगह जहाँ वह चल सकता है। अगर कोई upstream
project कुछ कर सकता है और वह Haskap में काम नहीं करता, तो यह उसके adapter का bug है। कृपया उसे limitation
के रूप में लिख देने के बजाय fix कीजिए या report कीजिए। किसी entry पर काम करने से पहले upstream project
को ठीक से पढ़ लीजिए (उसका README, docs, config और command-line options), ताकि आपको पता हो कि उसे क्या-क्या
करना चाहिए। अगर किसी feature को ऐसी चीज़ चाहिए जो व्यक्ति को ख़ुद देनी हो, जैसे उसका अपना account या
किसी licence को स्वीकार करना, तो Haskap उससे वह माँगता है। Feature हटाया नहीं जाता।

इससे कुछ नियम निकलते हैं:

- Upstream code कभी बदला नहीं जाता। हर entry upstream source को एक pinned commit पर चलाती है, जिसे उसके
  hash से जाँचा जाता है। Haskap project के आसपास की चीज़ें बदलता है, project को नहीं।
- सब कुछ pinned है और कुछ भी ख़ुद update नहीं होता। Upstream का नया release एक नए pin के रूप में आता
  है, उसका adapter फिर से जाँचा जाता है और उसके tests दोबारा चलाए जाते हैं।
- Keys और accounts हमेशा सिर्फ़ उसी व्यक्ति से आते हैं, Haskap के account system के ज़रिए। किसी upstream
  की trial key या default credential को कभी code में न डालें।
- हर entry को वही नियंत्रण मिलते हैं: sandbox, ख़र्च और request सीमाएँ, जोखिम भरे command की जाँच,
  उसने जो बनाया उसकी जाँच, और मंज़ूरी। Adapters में फ़र्क़ सिर्फ़ इतना है कि वे इन्हें कैसे लागू करते हैं।
- सुरक्षा system लागू करता है, भरोसा नहीं। अगर कोई sandbox या जाँच set up नहीं हो पाती, तो रन शुरू
  नहीं होता, और कुछ भी चुपचाप किसी कमज़ोर चीज़ पर नहीं लौटता। Haskap को अपने इस्तेमाल के लिए कभी admin
  rights की ज़रूरत नहीं होती।

हमें इस बात की भी बहुत परवाह है कि इसे इस्तेमाल करना कैसा लगता है। कोई भी बता सके कि उसे क्या चाहिए,
आसान विकल्पों में से चुन सके, और समझ सके कि क्या हो रहा है, बिना कोई config file पढ़े या terminal
खोले।

## Setup करना

आपको x86-64 पर Linux चाहिए, kernel 6.12 या उससे नया। macOS पर भी चलता है, लेकिन ज़्यादातर development
Linux की तरफ़ होता है।

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` जो कुछ missing है उसे install करता है और हर download को उसके pinned hash से जाँचता है।
किसी install को जारी रखने या ठीक करने के लिए आप इसे कभी भी दोबारा चला सकते हैं। यह Haskap के Rust
में लिखे हिस्से (`harness/platform/`) भी build करता है: आपके अपने Rust से, या वह न हो या बहुत पुराना हो तो एक
pinned Rust download करके। उस Rust code को बदलने के बाद इसे दोबारा चलाइए।

बिना किसी key के interface आज़माने के लिए `make demo-empty` चलाइए। यह scripted एजेंटों और local
stand-ins के साथ असली app शुरू करता है, इसलिए कुछ भी किसी model को call नहीं करता और न ही आपके कंप्यूटर
से बाहर जाता है।

Tests `scripts/run_tests.py` से चलते हैं। आपने जो हिस्सा बदला है उसके tests चलाइए, उदाहरण के लिए:

```bash
.venv/bin/python scripts/run_tests.py -n 4 tests/ui/test_projects_ui.py
```

कुछ भी merge होने से पहले पूरा suite pass होना चाहिए। यह बड़ा है, इसलिए काम करते समय आपको इसे पूरा
चलाने की ज़रूरत नहीं है।

## मदद करने के तरीक़े

**Bugs।** Bug report form से एक issue खोलिए। बताइए कि आपने क्या किया, आपको क्या उम्मीद थी और क्या हुआ,
साथ में अपना OS और यह कि आपने Haskap कैसे install किया। Fixes का दिल से स्वागत है, और छोटे fixes code
को जानने का अच्छा तरीक़ा हैं।

**Mac और Windows।** पहले Linux, फिर macOS, फिर Windows, और हर एक को वही वादा पूरा करना होता है तभी
हम उसे पूरा मानते हैं। अगर आप Mac या Windows PC पर हैं, तो वहाँ चीज़ें test और fix करना अभी सबसे काम
के कामों में से है। [TO-DO.md](../../../TO-DO.md) में खुले items हैं।

**अनुवाद।** App 15 भाषाओं में उपलब्ध है, और इसका हर text उन सभी में अनुवादित है,
`harness/ui/words/<code>.json` में (कुछ strings का Mac version भी है)। अगर आप app में कोई text बदलते
या जोड़ते हैं, तो उसका भी अनुवाद होना चाहिए। Native speakers अगर मौजूदा अनुवादों को जाँचें तो बहुत
मदद होगी। Docs अंग्रेज़ी में ही रहते हैं, सिवाय README, security पेज और इस guide के, जिनका अनुवाद
`docs/i18n/` में है। इनमें से किसी में भी बदलाव हो, तो वही बदलाव सभी 15 अनुवादों में भी करना होगा।

**Catalog entries।** हर entry `catalog_upstream/<id>/` में pinned एक upstream project है, और साथ में
`adapters/<id>_adapter/` में एक adapter।
[एक entry कैसे बनती है](../../guides/entries.md#how-an-entry-is-built) सभी हिस्सों को एक-एक करके
समझाता है। नया adapter शुरू करने से पहले मिलते-जुलते project का कोई मौजूदा adapter देख लीजिए। नई entry Full install में आती है; कौन-सी entries Light या Medium में जगह पाने लायक हैं, यह Haskap team review करती है ([Install sizes](../../install/sizes.md))।

**Features।** किसी fix से बड़ी किसी भी चीज़ के लिए, कृपया पहले एक issue खोलिए, ताकि आपके समय लगाने से
पहले हम बात कर सकें कि वह कैसे फ़िट होती है।

Haskap की अपनी कोई नई feature [प्रयोग](../../guides/experiments.md) में से एक के रूप में आती है: छिपी हुई, उसके routes मना किए हुए, जब तक व्यक्ति प्रयोग install न करे, और वह उनसे तभी बाहर आती है जब Haskap टीम तय करे कि वह तैयार है। कोई नई या अपडेट की गई catalog entry, और कोई fix, वहाँ नहीं जाते। [AGENTS.md](../../../AGENTS.md) बताता है कि यह कैसे करें, आपके और आपके coding agent के लिए।

## कोई project catalog में कैसे आता है

कोई open-source project जोड़ना, या उसे नए release पर ले जाना, हमेशा इन्हीं steps से होकर जाता है:

1. **सब कुछ पढ़िए।** उसका README, docs, configuration, command-line options, plugins, connectors और
   optional extras, ताकि आपको पता हो कि वह क्या-क्या कर सकता है।
2. **उसका licence जाँचिए।** Free licence वाला project मुख्य catalog में जाता है। जो licence free नहीं
   है, लेकिन फिर भी उसे आगे बाँटने की इजाज़त देता है, वह non-free हिस्से में जाता है, जैसा Debian
   करता है। जो शर्तें उसे आगे बाँटने से, या दूसरे tools के साथ इस्तेमाल करने से रोकती हैं, वे उसे
   बाहर रखती हैं।
3. **उसे बिना बदले pin कीजिए।** उसे `scripts/upstream_import.py` से एक pinned commit पर import
   कीजिए (जहाँ release tag हो, वहाँ वही)। सिर्फ़ उसका record, tree के hash के साथ, commit होता है। वह
   जो कुछ install करता है, वह भी hash से pinned होता है, और self-updates और telemetry बंद रहते हैं।
4. **हर feature को काम करवाइए।** हर feature को जो चाहिए, वह install कीजिए। हर service जिसे वह
   इस्तेमाल कर सकता है (GitHub sign-in, Sentry, Notion, कोई image या speech provider) को
   `adapters/<id>_adapter/accounts.yaml` में एक account मिलता है, जो manifest के `accounts:` में इस बात के साथ
   लिखा जाता है कि वह किस लिए है। व्यक्ति उसे entry के सेटअप में एक बार connect करता है, और उसके बाद
   से रन उसे इस्तेमाल करते हैं। Hosted connectors `pack.remote_mcp` में declare किए जाते हैं, और जहाँ
   service OAuth इस्तेमाल करती है, वहाँ OAuth व्यक्ति के browser में होता है। Hermes Agent और
   Knowledge Work Data अच्छे उदाहरण हैं। किसी feature को कभी इसलिए unavailable mark न करें कि उसे
   account चाहिए। सिर्फ़ कोई असली रुकावट, जैसे किसी vendor की शर्तें जो इसकी मनाही करती हों, catalog
   में वजह के साथ एक notice बनती है।
5. **उसे Haskap के नियंत्रण दीजिए।** वह sandbox में बाक़ी हर entry जैसी सीमाओं, command जाँच, नतीजों
   की जाँच और मंज़ूरी के साथ चलता है। जहाँ Haskap कोई काम ख़ुद करता है (आपकी मंज़ूरी के बाद pull
   request खोलना, नया release एक नए pin के रूप में), वहाँ वह entry के अपने तरीक़े की जगह लेता है।
6. **उसे ढूँढने लायक बनाइए।** Catalog guide में उसकी row जोड़िए, tool search में उसकी skills और
   "People ask for this when" (लोग इसे तब माँगते हैं जब) lines (`scripts/tool_search_skills.py`,
   `scripts/tool_search_lines.py`), उसके stars, sizes और third-party notice, और सभी 15 भाषाओं में
   उसके catalog texts।
7. **उसे test कीजिए।** उसके लिए offline tests जोड़िए, और जहाँ वह किसी model का इस्तेमाल करता है वहाँ
   उसे live चलाइए (`scripts/live_entry.py`), और उसमें जितनी requests लगीं, उन्हें उसके manifest में
   दर्ज कीजिए।

[पूरी functionality](../../guides/entries.md#full-functionality)
और [एक entry कैसे बनती है](../../guides/entries.md#how-an-entry-is-built)
हर हिस्से को विस्तार से समझाते हैं।

## बदलाव लिखना

- आप जो बदलें, उसके लिए tests जोड़िए या update कीजिए।
- अगर आपके बदलाव के बाद ऐसा code बचता है जिसे अब कुछ भी इस्तेमाल नहीं करता, तो उसे delete कर दीजिए।
  "इस्तेमाल न होने" का मतलब है कि आज कोई व्यक्ति जिस चीज़ तक पहुँच सकता है (app, command line, कोई
  built-in workflow, कोई command जिसे एजेंट चलाता है), उनमें से कुछ भी आख़िरकार उसे call नहीं करता।
- Haskap का अभी तक कोई stable release नहीं आया है, इसलिए सिर्फ़ development के दौरान मौजूद रहे data के
  लिए कोई migration या compatibility code नहीं है। Formats को सीधे बदलिए।
- हर file एक छोटे header comment से शुरू होती है (उसका path, वह किस लिए है और उसे क्या इस्तेमाल करता
  है), और हर function के ऊपर एक comment होता है। अपने आसपास की files का style अपनाइए।
- Haskap के backend का एक हिस्सा Rust library है, `harness/platform/shared/native/`। इसकी कोई Python copy नहीं है:
  बाकी Haskap और हर adapter इसके आगे वाला Python module import करते हैं (जैसे
  `harness/entries/kinds.py`)। Adapters Python में लिखे जाते हैं।
- `harness/platform/` के Rust programs उस Python code की नकल हैं जो उनके fallback के रूप में बना रहता है। एक को
  बदलें तो दूसरे को भी बदलिए। तुलना वाले tests (`tests/entries/test_exec_guard_rust.py` और
  `tests/entries/test_native_helpers.py`) जाँचते हैं कि दोनों अब भी एक जैसा व्यवहार करते हैं।
- Interface में, उसे इस्तेमाल करने वाले व्यक्ति के लिए आसान शब्दों में लिखिए। Sidebar किसी भी तरफ़ हो
  सकता है, इसलिए किसी कोने में तैरती हर चीज़ उसकी उलटी तरफ़ होनी चाहिए। Arabic और Hebrew में layout
  उलट जाता है, इसलिए अपना बदलाव इनमें से किसी एक में भी जाँचिए।
- Credentials या निजी data कभी commit न करें।

## Pull request भेजना

हर pull request में एक ही बदलाव रखिए। Description में बताइए कि Haskap इस्तेमाल करने वाले के लिए क्या
अलग है और आपने उसे कैसे test किया, जिसमें वह भी शामिल हो जो आप test नहीं कर पाए, जैसे कोई दूसरा OS या
कोई account जो आपके पास नहीं है। Pull request template में इसी पेज पर आधारित एक छोटी checklist है।

इस repo में commit messages एक सीधा-सादा वाक्य होते हैं जो बताता है कि Haskap अब क्या करता है।
उदाहरणों के लिए `git log` देखिए।

अगर आपको कोई security समस्या मिले, तो कृपया उसे किसी public issue में post न करें। इसके बजाय इस
repository के लिए GitHub की security advisories के ज़रिए उसे निजी तौर पर report कीजिए।

योगदान देकर आप सहमत होते हैं कि आपका काम, Haskap के बाक़ी हिस्से की तरह, Apache-2.0 के तहत licensed
है ([LICENSE](../../../LICENSE))।
