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
  <b>עברית</b> ·
  <a href="../ar/README.md">العربية</a> ·
  <a href="../id/README.md">Bahasa Indonesia</a> ·
  <a href="../ru/README.md">Русский</a> ·
  <a href="../tr/README.md">Türkçe</a> ·
  <a href="../vi/README.md">Tiếng Việt</a> ·
  <a href="../pl/README.md">Polski</a>
</p>

<p align="center">
  זהו תרגום של <a href="../../../README.md">המקור באנגלית</a>; במקרה של סתירה ביניהם, הנוסח האנגלי הוא הקובע.
</p>

<p align="center">
  סוכני AI ותהליכי עבודה פופולריים בקוד פתוח, שרצים בלי שינוי במחשב Linux או Mac שלך,
  כל אחד בתוך אותן בקרות: ארגז חול משלו, מגבלת ההוצאות שלך, ושום דבר לא נשמר
  עד שאתם מאשרים אותו.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **אלפא.** Haskap רץ ב-Linux וב-macOS. צפו לבאגים ולשינויים.

## מה הוא עושה

- **קטלוג של פרויקטים בקוד פתוח.** סוכני קוד, כלי מחקר, סורקי אבטחה,
  חבילות מיומנויות ועוד, כל אחד נעוץ לגרסה ורץ בדיוק כפי שהמחברים שלו בנו אותו
  ([רשומות בקטלוג](../../guides/entries.md)).
- **שיחה אחת.** תארו מה אתם רוצים. Haskap שואל את מה שהוא צריך, מציע תוכנית
  שמשתמשת במה שמותקן, ומריץ אותה כשאתם לוחצים על **התחלת ההרצה**.
- **אותן בקרות לכל רשומה.** כל הרצה רצה בארגז חול, משתמשת בחיבורים שלך,
  נשארת בתוך מגבלת ההוצאות שלך, הפקודות המסוכנות שלה נבדקות, ומה שהיא יצרה
  נבדק. אתם מאשרים את התוצאה לפני ששום דבר נשמר ([אבטחה](security.md)).
- **הסוכנים ותהליכי העבודה שלכם.** בקשו מ-Haskap ליצור סוכן לעבודה שאתם עושים לעיתים קרובות,
  ואז אזכרו אותו עם @ בכל שיחה או השתמשו בו כשלב בתהליך עבודה
  ([סוכנים](../../guides/agents.md), [תהליכי עבודה](../../guides/workflows.md)).
- **המודלים שלכם.** חברו תוכנית Claude, ChatGPT, Kimi או GLM, את GitHub Copilot (ניסיוני), את OpenRouter, מפתח
  API, או שרת מודלים מקומי כמו Ollama או llama.cpp בהגדרות, מודלים ([ספקי מודלים](../../models/providers.md)).
- **מקומות להרצה.** הריצו שלב במחשב הזה, במכונה וירטואלית של Linux שעליו, או במחשב או בשרת אחר שתוסיפו
  בהגדרות, מכונות, וכולם עם אותן בקרות ([מכונות](../../guides/machines.md)).
- **צוותים.** שתפו שיחה עם אנשים שאתם סומכים עליהם, כל אחד ב-Haskap שלו; ה-Haskap של המארח שומר את התוכנית
  ומריץ אותה ([צוותים](../../guides/crews.md)).
- **מהמכשירים האחרים שלכם.** פתחו את Haskap מהטלפון או ממחשב אחר, מהבית או דרך VPN כמו Tailscale; העבודה
  ממשיכה לרוץ במחשב הזה ([גישה מרחוק](../../install/remote.md)).
- **עזרה בכל עמוד.** הכפתור **?** עונה על שאלות על Haskap מתוך התיעוד שלו ([עוזר
  העזרה](../../guides/help-assistant.md)). הדפים של Haskap זמינים ב-16 שפות.

## התקנה

ב-Linux צריך x86-64 עם ליבה 6.12 ומעלה. ARM64 עובד מקוד המקור, אבל לא
אומת מקצה לקצה. לאפליקציית Mac, ראו [macOS](../../install/macos.md). תמיכה מקורית ב-Windows
היא ניסיונית ויש להפעיל אותה במפורש; ראו [Windows](../../install/windows.md).

### אפליקציית שולחן העבודה (.deb)

הורידו את קובץ ה-`.deb` מ-[Releases](https://github.com/haskap-oss/haskap/releases), ואז:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

פתחו את **Haskap OSS** מתפריט היישומים. בהפעלה הראשונה הוא בודק את המחשב הזה
ושואל איזה גודל להתקין (**Light**, **Medium** או **Full**); שום דבר לא מותקן עד
שבוחרים. אחר כך הוא מבקש להגדיר את הבעלים. כדי להסיר אותו: `sudo apt remove haskap-desktop`.

### אפליקציית Mac

אפליקציית Mac רצה באופן מקורי, בלי מכונה וירטואלית. הורידו אותה
מ-[Releases](https://github.com/haskap-oss/haskap/releases), ואז קראו את [macOS](../../install/macos.md)
לגבי הפתיחה הראשונה, מה רץ ב-Mac ואיך הרצות מוגבלות.

### מקוד המקור

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` מתקין את מה שחסר, בודק כל הורדה מול ה-hash הנעוץ שלה,
ופותח את Haskap בדפדפן שלך. אפשר להריץ אותו שוב בכל עת כדי להמשיך התקנה או
לתקן אותה. `./setup.sh --required-only` מדלג על הרשומות בקטלוג,
ו-`./setup.sh check` מציג מה מותקן. פרטים: [צעדים ראשונים](../../install/getting-started.md).

## הפעלה ראשונה

1. הפכו לבעלים: כתובת ה-Gmail שלכם, סיסמה ל-Haskap, סיסמת אפליקציה של Gmail, ואז
   הקוד ש-Haskap שולח לכם בדוא״ל ([התחברות](../../install/access.md)).
2. חברו מודל ב**הגדרות, מודלים**.
3. תארו מה אתם רוצים בשיחה חדשה.

## תיעוד

- [צעדים ראשונים](../../install/getting-started.md)
- [רשומות בקטלוג](../../guides/entries.md)
- [סוכנים](../../guides/agents.md) ו[תהליכי עבודה](../../guides/workflows.md)
- [מכונות](../../guides/machines.md) ו[צוותים](../../guides/crews.md)
- [גישה מרחוק](../../install/remote.md)
- [ספקי מודלים](../../models/providers.md) ו[כללי ספקים](../../models/providers-policy.md)
- [חיוב ומגבלות](../../models/billing-and-limits.md)
- [אבטחה](security.md)
- [macOS](../../install/macos.md)
- [Windows (ניסיוני)](../../install/windows.md)
- [פתרון בעיות](../../install/troubleshooting.md)
- [כל התיעוד](../../README.md)

## חופשי ולא חופשי

Haskap, וכל מה שבמאגר הזה מחוץ ל-`nonfree_upstream/`, הוא קוד פתוח.
רשומות שהרישיון שלהן אינו חופשי (למשל לשימוש לא מסחרי בלבד) נמצאות
ב-`nonfree_upstream/` תחת הרישיונות שלהן, ו-Haskap שואל לפני שתוכנית משתמשת באחת מהן.
שום דבר ב-Haskap לא דורש אותן. ראו [רשומות חופשיות ולא חופשיות](../../guides/entries.md#free-and-non-free-entries)
ו-[Compliance](../../../COMPLIANCE.md).

רישיון: Apache-2.0 ([LICENSE](../../../LICENSE)). [הודעות צד שלישי](../../../THIRD_PARTY_NOTICES.md).
