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
  מפעל תוכנה בקוד פתוח: פרויקטי ה-AI הטובים ביותר בקוד פתוח, כל אחד משמש לחלק בעבודה שהוא עושה הכי
  טוב, ומחוברים לצינור עבודה אחד מהרעיון שלך ועד pull request ממוזג. רצים בלי שינוי במחשב שלך, כל
  אחד בתוך אותן בקרות: ארגז חול, מגבלת ההוצאות שלך, ושום דבר לא נשמר עד שאתם מאשרים אותו.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **אלפא.** Haskap רץ ב-Linux וב-macOS. צפו לבאגים ולשינויים.

## מה הוא עושה

בניית תוכנה טובה דורשת שלבים רבים: לגבש את הרעיון, לתכנן, לכתוב את הקוד, לבדוק אותו, לסרוק אותו
לאיתור בעיות אבטחה, לסקור אותו ולשחרר אותו. כלי הכול-באחד עושים חלק מהשלבים האלה היטב ואת השאר רק
בדרך אגב. Haskap מוסר כל שלב לפרויקט קוד פתוח שנבנה בדיוק בשביל השלב הזה, וכבר נמצא בשימוש ונבדק
בידי אנשים רבים, ומחבר אותם לצינור עבודה אחד שאתם מריצים מתוך שיחה.

- **מדברים על זה לפני שמשהו רץ.** פתחו שיחה ואזכרו סוכנים עם @ כדי לבחון קודם את הרעיון: המבקר,
  **Red team**, **Assumption auditor**, הסוקר, המסביר והחוקר, או סוכנים שיצרתם בעצמכם. שום דבר לא
  מתחיל עד שאתם אומרים ([סוכנים](../../guides/agents.md)).
- **תוכנית שנבנית מהקטלוג.** תארו מה אתם רוצים. Haskap שואל את מה שהוא צריך ומציע תהליך עבודה מתוך
  112 רשומות בקטלוג: סוכני קוד (OpenCode, Codex, OpenHands, Aider ועוד), סורקי אבטחה (Trivy,
  Gitleaks, OSV-Scanner, Opengrep), כלי מחקר, תיעוד ומדיה, וחבילות מיומנויות. כל אחת נעוצה לגרסה
  ורצה בדיוק כפי שהמחברים שלה בנו אותה ([רשומות בקטלוג](../../guides/entries.md)).
- **מהרעיון ועד ה-pull request הממוזג.** הרצה בונה את השינוי, מריצה את הטסטים, בודקת אותו ומעבירה
  אותו לסקירה של מודל ממשפחה אחרת. אתם מאשרים, Haskap פותח את ה-pull request ועוקב אחרי הבדיקות
  והסקירות שלו עד שאתם ממזגים. בדיקה שנכשלה מציעה **תיקון** ([תהליכי
  עבודה](../../guides/workflows.md)).
- **אותן בקרות לכל כלי.** כל רשומה רצה בארגז חול משלה, על החיבורים שלך, בתוך מגבלת הוצאות אחת,
  הפקודות המסוכנות שלה נבדקות ומה שהיא יצרה נבדק. שום דבר לא נשמר עד שאתם מאשרים אותו
  ([אבטחה](security.md)).
- **הסוכנים ותהליכי העבודה שלכם.** בקשו מ-Haskap ליצור סוכן לעבודה שאתם עושים לעיתים קרובות, או שמרו
  תהליך עבודה שאהבתם. אזכרו את הסוכנים שלכם עם @ בכל שיחה, השתמשו בהם כשלבים, וייצאו או ייבאו סוכנים
  ותהליכי עבודה כדי לשתף אותם.
- **צוותים.** שתפו שיחה עם אנשים שאתם סומכים עליהם, כל אחד ב-Haskap שלו, דרך חיבור מוצפן מקצה לקצה.
  תכננו יחד, והריצו שלבים ב-Haskap של חבר צוות תחת הבקרות שלו: הכלים והמחשבים של כמה אנשים עובדים
  כאחד, לצוות או להאקתון ([צוותים](../../guides/crews.md)).
- **המודלים שלכם, המכונות שלכם.** השתמשו בתוכנית Claude, ChatGPT, GitHub Copilot, Kimi או GLM, במפתח
  API, ב-OpenRouter או במודל מקומי ([ספקי מודלים](../../models/providers.md)). הריצו במחשב הזה, ב-VM
  שעליו, או במכונה אחרת שאתם מוסיפים ([מכונות](../../guides/machines.md)).
- **כל אחד יכול להוסיף פרויקט.** הקטלוג גדל דרך pull requests: פרויקט קוד פתוח שנוסף כרשומה מקבל מיד
  את ארגז החול, המגבלות, החיבורים למודלים ותהליכי העבודה ([תרומה
  לפרויקט](CONTRIBUTING.md)).

## התקנה

ב-Linux צריך x86-64 עם ליבה 6.12 ומעלה. ARM64 עובד מקוד המקור, אבל לא
אומת מקצה לקצה. לאפליקציית Mac, ראו [macOS](../../install/macos.md). תמיכה מקורית ב-Windows
היא ניסיונית, בלי Docker, WSL או מכונה וירטואלית; ראו [Windows](../../install/windows.md).

### אפליקציית שולחן העבודה (.deb)

הורידו את קובץ ה-`.deb` מ-[Releases](https://github.com/haskap-oss/haskap/releases), ואז:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

או בנו את החבילה בעצמכם מעותק של קוד המקור עם `make deb`; ראו [בניית החבילות](../../install/desktop-app.md#build-the-packages).

פתחו את **Haskap OSS** מתפריט היישומים. בהפעלה הראשונה הוא בודק את המחשב הזה
ושואל איזה גודל להתקין (**Light**, **Medium** או **Full**); שום דבר לא מותקן עד
שבוחרים. אחר כך הוא מבקש להגדיר את הבעלים. כדי להסיר אותו: `sudo apt remove haskap-desktop`.

**Light** הוא טעימה ראשונה מהקטלוג: כמה רשומות שצריכות רק מודל מחובר. **Medium**, ברירת המחדל, מוסיף את הכלים היומיומיים מכל מדף, ו-**Full** כולל את כל הרשומות. צוות Haskap בוחר את Light ואת Medium ידנית; רשומה חדשה נכנסת ל-Full עד שהיא נבדקת. ראו [גודלי התקנה](../../install/sizes.md).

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
ו-`./setup.sh status` מציג מה מותקן. פרטים: [צעדים ראשונים](../../install/getting-started.md).

## הפעלה ראשונה

1. הפכו לבעלים: כתובת ה-Gmail שלכם, סיסמה ל-Haskap, סיסמת אפליקציה של Gmail, ואז
   הקוד ש-Haskap שולח לכם בדוא״ל ([התחברות](../../install/access.md)).
2. חברו מודל ב**הגדרות, מודלים**.
3. תארו מה אתם רוצים בשיחה חדשה.

## תיעוד

- [צעדים ראשונים](../../install/getting-started.md)
- [רשומות בקטלוג](../../guides/entries.md)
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
ו-[Compliance](../../reference/compliance.md).

רישיון: Apache-2.0 ([LICENSE](../../../LICENSE)). [הודעות צד שלישי](../../../THIRD_PARTY_NOTICES.md).

## תרומה לפרויקט

רוצים לעזור? קראו קודם את [תרומה ל-Haskap](CONTRIBUTING.md): שם מוסבר מה Haskap ומהם הכללים שכל שינוי מקיים.
