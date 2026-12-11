<p align="center">
  <img src="../../../assets/haskap-oss.png" alt="شعار Haskap" width="112">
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
  <b>العربية</b> ·
  <a href="../id/README.md">Bahasa Indonesia</a> ·
  <a href="../ru/README.md">Русский</a> ·
  <a href="../tr/README.md">Türkçe</a> ·
  <a href="../vi/README.md">Tiếng Việt</a> ·
  <a href="../pl/README.md">Polski</a>
</p>

<p align="center">
  هذه ترجمة <a href="../../../README.md">للنص الإنجليزي الأصلي</a>؛ وحيث يختلف النصان، يُعتمد النص الإنجليزي.
</p>

<p align="center">
  وكلاء ومسارات عمل شائعة للذكاء الاصطناعي مفتوحة المصدر، تعمل دون تعديل على كمبيوترك الخاص بنظام Linux أو على جهاز Mac،
  وكل منها تحت الضوابط نفسها: بيئته المعزولة الخاصة، وحد إنفاقك، ولا يُحتفظ بشيء
  حتى توافق عليه.
</p>

<p align="center">
  <img alt="الإصدار 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="الحالة: ألفا" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="المنصة: Linux وmacOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="الترخيص: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **إصدار ألفا.** يعمل Haskap على Linux وmacOS. توقّع وجود أخطاء وتغييرات.

## ما الذي يفعله

- **فهرس من المشاريع مفتوحة المصدر.** وكلاء برمجة، وأدوات بحث، وماسحات أمنية،
  وحزم مهارات وغير ذلك، كل منها مثبّت على إصدار محدد ويعمل تمامًا كما صنعه مؤلفوه
  ([عناصر الفهرس](../../guides/entries.md)).
- **محادثة واحدة.** صِف ما تريد. يسأل Haskap عمّا يحتاج إليه، ويقترح خطة
  باستخدام ما هو مثبّت، وينفّذها عندما تضغط «بدء التشغيل».
- **الضوابط نفسها لكل عنصر.** يعمل كل تشغيل في بيئة معزولة، ويستخدم اتصالاتك،
  ويبقى ضمن حد إنفاقك، وتُفحص أوامره الخطرة، ويُفحص ما أنتجه.
  وأنت توافق على النتيجة قبل أن يُحتفظ بأي شيء ([الأمان](security.md)).
- **وكلاؤك ومسارات عملك الخاصة.** اطلب من Haskap إنشاء وكيل لعمل تقوم به كثيرًا،
  ثم أشر إليه بـ @ في أي محادثة أو استخدمه كخطوة في سير عمل
  ([الوكلاء](../../guides/agents.md)، [مسارات العمل](../../guides/workflows.md)).
- **نماذجك.** اربط خطة Claude أو ChatGPT أو Kimi أو GLM، أو GitHub Copilot (تجريبي)، أو OpenRouter، أو مفتاح
  API، أو خادم نماذج محليًا مثل Ollama أو llama.cpp في الإعدادات، النماذج ([مزوّدو
  النماذج](../../models/providers.md)).
- **أماكن التشغيل.** شغّل خطوة على هذا الحاسوب، أو على جهاز Linux افتراضي عليه، أو على حاسوب أو خادم آخر تضيفه
  في الإعدادات، الأجهزة، وكلها بالضوابط نفسها ([الأجهزة](../../guides/machines.md)).
- **الأطقم.** شارك محادثة مع أشخاص تثق بهم، كلٌّ على Haskap الخاص به؛ ويحتفظ Haskap لدى المضيف بالخطة وينفّذها
  ([الأطقم](../../guides/crews.md)).
- **من أجهزتك الأخرى.** افتح Haskap من هاتفك أو من حاسوب آخر، في المنزل أو عبر VPN مثل Tailscale؛ ويستمر العمل
  على هذا الحاسوب ([الوصول عن بُعد](../../install/remote.md)).
- **مساعدة في كل صفحة.** يجيب الزر **؟** عن الأسئلة حول Haskap من وثائقه الخاصة ([مساعد
  المساعدة](../../guides/help-assistant.md)). صفحات Haskap متوفرة بـ 16 لغة.

## التثبيت

على Linux تحتاج إلى معمارية x86-64 بنواة 6.12 أو أحدث. تعمل ARM64 من المصدر لكن لم
يُتحقق منها من البداية إلى النهاية. لتطبيق Mac، راجع [macOS](../../install/macos.md). دعم Windows
الأصلي تجريبي ويجب تفعيله صراحةً؛ راجع [Windows](../../install/windows.md).

### تطبيق سطح المكتب (.deb)

نزّل ملف `.deb` من [Releases](https://github.com/haskap-oss/haskap/releases)، ثم:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

افتح **Haskap OSS** من قائمة التطبيقات. عند التشغيل الأول يفحص هذا الكمبيوتر
ويسألك عن الحجم الذي تريد تثبيته (**خفيف** أو **متوسط** أو **كامل**)؛ ولا يُثبَّت شيء حتى
تختار. ثم يطلب منك إعداد المالك. لإزالته: `sudo apt remove haskap-desktop`.

### تطبيق Mac

يعمل تطبيق Mac أصليًا، دون جهاز افتراضي. نزّله من
[Releases](https://github.com/haskap-oss/haskap/releases)، ثم اقرأ [macOS](../../install/macos.md)
لمعرفة الفتح الأول، وما يعمل على جهاز Mac، وكيف تُعزل عمليات التشغيل.

### من المصدر

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

يثبّت `setup.sh` ما هو مفقود، ويفحص كل تنزيل مقابل قيمة التجزئة المثبّتة له،
ويفتح Haskap في متصفحك. شغّله مرة أخرى في أي وقت لمتابعة التثبيت أو
إصلاحه. يتخطى `./setup.sh --required-only` عناصر الفهرس، ويعرض
`./setup.sh check` ما هو مثبّت. التفاصيل: [البدء](../../install/getting-started.md).

## التشغيل الأول

1. كن المالك: عنوان Gmail الخاص بك، وكلمة مرور Haskap، وكلمة مرور تطبيق Gmail، ثم
   الرمز الذي يرسله إليك Haskap بالبريد الإلكتروني ([تسجيل الدخول](../../install/access.md)).
2. اربط نموذجًا في **الإعدادات، النماذج**.
3. صِف ما تريد في محادثة جديدة.

## الوثائق

- [البدء](../../install/getting-started.md)
- [عناصر الفهرس](../../guides/entries.md)
- [الوكلاء](../../guides/agents.md) و[مسارات العمل](../../guides/workflows.md)
- [الأجهزة](../../guides/machines.md) و[الأطقم](../../guides/crews.md)
- [الوصول عن بُعد](../../install/remote.md)
- [مزوّدو النماذج](../../models/providers.md) و[قواعد المزوّدين](../../models/providers-policy.md)
- [الفوترة والحدود](../../models/billing-and-limits.md)
- [الأمان](security.md)
- [macOS](../../install/macos.md)
- [Windows (تجريبي)](../../install/windows.md)
- [استكشاف الأخطاء وإصلاحها](../../install/troubleshooting.md)
- [كل الوثائق](../../README.md)

## الحر وغير الحر

Haskap، وكل ما في هذا المستودع خارج `nonfree_upstream/`، مفتوح المصدر.
العناصر التي ترخيصها غير حر (مثل المقصورة على الاستخدام غير التجاري) موجودة في
`nonfree_upstream/` بموجب تراخيصها الخاصة، ويسأل Haskap قبل أن تستخدم خطة أحدها.
لا شيء في Haskap يتطلبها. راجع [العناصر الحرة وغير الحرة](../../guides/entries.md#free-and-non-free-entries)
و[الامتثال](../../../COMPLIANCE.md).

الترخيص: Apache-2.0 ([LICENSE](../../../LICENSE)). [إشعارات الجهات الخارجية](../../../THIRD_PARTY_NOTICES.md).
