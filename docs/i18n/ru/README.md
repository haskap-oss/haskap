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
  <a href="../he/README.md">עברית</a> ·
  <a href="../ar/README.md">العربية</a> ·
  <a href="../id/README.md">Bahasa Indonesia</a> ·
  <b>Русский</b> ·
  <a href="../tr/README.md">Türkçe</a> ·
  <a href="../vi/README.md">Tiếng Việt</a> ·
  <a href="../pl/README.md">Polski</a>
</p>

<p align="center">
  Это перевод <a href="../../../README.md">английского оригинала</a>; если они расходятся, верна английская версия.
</p>

<p align="center">
  Популярные open-source ИИ-агенты и воркфлоу без изменений работают на вашем собственном компьютере с Linux или Mac,
  и у каждого одни и те же правила: своя песочница, ваш лимит расходов, и ничего не сохраняется,
  пока вы это не одобрите.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Альфа.** Haskap работает в Linux и macOS. Ждите багов и изменений.

## Что он делает

- **Каталог open-source проектов.** Агенты для кода, инструменты для исследований, сканеры безопасности,
  наборы навыков и многое другое; у каждого закреплена версия, и каждый работает ровно так, как его сделали авторы
  ([Записи каталога](../../guides/entries.md)).
- **Одна беседа.** Опишите, что вам нужно. Haskap спросит, чего ему не хватает, предложит план
  из того, что установлено, и выполнит его, когда вы нажмёте Start run (запустить).
- **Одни правила для каждой записи.** Каждый запуск идёт в песочнице, использует ваши подключения,
  укладывается в ваш лимит расходов, рискованные команды проверяются, и то, что он сделал, тоже
  проверяется. Вы одобряете результат, прежде чем что-либо сохранится ([Безопасность](security.md)).
- **Ваши собственные агенты и воркфлоу.** Попросите Haskap сделать агента для задачи, которую вы делаете часто,
  а потом упоминайте его через @ в любой беседе или используйте как шаг в воркфлоу
  ([Агенты](../../guides/agents.md), [Воркфлоу](../../guides/workflows.md)).
- **Ваши модели.** Подключите тариф Claude, ChatGPT, Kimi или GLM, GitHub Copilot (экспериментально),
  OpenRouter, API-ключ или локальный сервер моделей, например Ollama или llama.cpp, в разделе Settings, Models
  (Настройки, Модели) ([Провайдеры моделей](../../models/providers.md)).
- **Где запускать.** Запускайте шаг на этом компьютере, на Linux-VM на нём или на другом компьютере или
  сервере, который вы добавите в Settings, Machines (Настройки, Машины); везде действуют одни и те же правила
  ([Машины](../../guides/machines.md)).
- **Crews.** Делитесь беседой с людьми, которым доверяете, каждый на своём Haskap; Haskap хозяина хранит план
  и выполняет его ([Crews](../../guides/crews.md)).
- **С других устройств.** Открывайте Haskap с телефона или другого компьютера, дома или через VPN, например
  Tailscale; работа продолжает идти на этом компьютере ([Удалённый доступ](../../install/remote.md)).
- **Справка на каждой странице.** Кнопка **?** отвечает на вопросы о Haskap по его собственной документации
  ([Помощник справки](../../guides/help-assistant.md)). Страницы Haskap доступны на 16 языках.

## Установка

В Linux нужен x86-64 с ядром 6.12 или новее. ARM64 работает из исходников, но не проверен
от начала до конца. О приложении для Mac читайте в [macOS](../../install/macos.md). Нативная поддержка
Windows экспериментальная и включается вручную; смотрите [Windows](../../install/windows.md).

### Десктопное приложение (.deb)

Скачайте `.deb` со страницы [Releases](https://github.com/haskap-oss/haskap/releases), затем:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Откройте **Haskap OSS** из меню приложений. При первом запуске он проверит этот компьютер и
спросит, какой размер установить (**Light**, **Medium** или **Full**); ничего не устанавливается, пока вы
не выберете. Затем он попросит настроить владельца. Удалить: `sudo apt remove haskap-desktop`.

### Приложение для Mac

Приложение для Mac работает нативно, без виртуальной машины. Скачайте его со страницы
[Releases](https://github.com/haskap-oss/haskap/releases), затем прочитайте [macOS](../../install/macos.md)
о первом открытии, о том, что работает на Mac, и о том, как запуски ограничиваются.

### Из исходников

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` устанавливает то, чего не хватает, сверяет каждую загрузку с закреплённым хешем и
открывает Haskap в браузере. Запускайте его снова когда угодно, чтобы продолжить или починить
установку. `./setup.sh --required-only` пропускает записи каталога, а
`./setup.sh check` показывает, что установлено. Подробнее: [Начало работы](../../install/getting-started.md).

## Первый запуск

1. Станьте владельцем: ваш адрес Gmail, пароль Haskap, пароль приложения Gmail, затем
   код, который Haskap пришлёт вам на почту ([Вход](../../install/access.md)).
2. Подключите модель в разделе **Settings, Models** (Настройки, Модели).
3. Опишите, что вам нужно, в новой беседе.

## Документация

- [Начало работы](../../install/getting-started.md)
- [Записи каталога](../../guides/entries.md)
- [Агенты](../../guides/agents.md) и [воркфлоу](../../guides/workflows.md)
- [Машины](../../guides/machines.md) и [Crews](../../guides/crews.md)
- [Удалённый доступ](../../install/remote.md)
- [Провайдеры моделей](../../models/providers.md) и [правила для провайдеров](../../models/providers-policy.md)
- [Оплата и лимиты](../../models/billing-and-limits.md)
- [Безопасность](security.md)
- [macOS](../../install/macos.md)
- [Windows (экспериментально)](../../install/windows.md)
- [Решение проблем](../../install/troubleshooting.md)
- [Вся документация](../../README.md)

## Свободное и несвободное

Haskap и всё в этом репозитории за пределами `nonfree_upstream/` — open source.
Записи с несвободной лицензией (например, только для некоммерческого использования) лежат в
`nonfree_upstream/` под своими лицензиями, и Haskap спрашивает, прежде чем план использует одну из них.
Ничто в Haskap от них не зависит. Смотрите [Свободные и несвободные записи](../../guides/entries.md#free-and-non-free-entries)
и [Compliance](../../../COMPLIANCE.md).

Лицензия: Apache-2.0 ([LICENSE](../../../LICENSE)). [Уведомления о сторонних компонентах](../../../THIRD_PARTY_NOTICES.md).
