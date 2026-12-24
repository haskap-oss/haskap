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
  <a href="../ru/README.md">Русский</a> ·
  <a href="../tr/README.md">Türkçe</a> ·
  <a href="../vi/README.md">Tiếng Việt</a> ·
  <b>Polski</b>
</p>

<p align="center">
  To jest tłumaczenie <a href="../../../README.md">angielskiego oryginału</a>; tam, gdzie się różnią, obowiązuje wersja angielska.
</p>

<p align="center">
  Fabryka oprogramowania open source: najlepsze projekty AI open source, każdy użyty do tej części
  pracy, którą wykonuje najlepiej, połączone w jeden pipeline od twojego pomysłu do scalonego pull
  requesta. Uruchamiane bez zmian na twoim własnym komputerze, każdy w obrębie tych samych kontroli:
  sandbox, twój limit wydatków i nic nie zostaje zachowane, dopóki tego nie zatwierdzisz.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alfa.** Haskap działa na Linuksie i macOS. Spodziewaj się błędów i zmian.

## Co robi

Żeby dobrze zbudować oprogramowanie, trzeba przejść wiele kroków: dopracować pomysł, zaplanować,
napisać kod, przetestować go, przeskanować pod kątem problemów z bezpieczeństwem, zrobić przegląd i
go wydać. Narzędzia typu wszystko w jednym robią dobrze część tych kroków, a resztę po macoszemu.
Haskap powierza każdy krok projektowi open source zbudowanemu dokładnie do tego kroku, już używanemu
i sprawdzonemu przez wiele osób, i łączy je w jeden pipeline, który uruchamiasz z rozmowy.

- **Najpierw rozmowa, potem uruchamianie.** Zacznij rozmowę i @wspomnij agentów, żeby najpierw
  sprawdzili pomysł: Critic, **Red team**, **Assumption auditor**, **Novelty analyst** i Reviewer
  albo twoi własni agenci. Nic nie rusza, dopóki tego nie powiesz
  ([Agenci](../../guides/agents.md)).
- **Plan zbudowany z katalogu.** Opisz, czego chcesz. Haskap zapyta o to, czego potrzebuje, i
  zaproponuje workflow ze 113 wpisów katalogu: agenci do kodowania (OpenCode, Codex, OpenHands,
  Aider i inni), skanery bezpieczeństwa (Trivy, Gitleaks, OSV-Scanner, Opengrep), narzędzia do
  badań, dokumentacji i multimediów oraz pakiety umiejętności. Każdy jest przypięty do wersji i
  uruchamiany dokładnie tak, jak go stworzyli autorzy ([Wpisy katalogu](../../guides/entries.md)).
- **Od pomysłu do scalonego pull requesta.** Przebieg buduje zmianę, uruchamia testy, sprawdza ją i
  oddaje do przeglądu modelowi z innej rodziny. Ty ją zatwierdzasz, a Haskap otwiera pull request i
  śledzi jego sprawdzenia i przeglądy, dopóki go nie scalisz. Przy nieudanym sprawdzeniu pojawia się
  **Napraw** ([Workflowy](../../guides/workflows.md)).
- **Te same kontrole dla każdego narzędzia.** Każdy wpis działa we własnym sandboksie, na twoich
  połączeniach, w ramach jednego limitu wydatków, ma sprawdzane ryzykowne polecenia i sprawdzane to,
  co stworzył. Nic nie zostaje zachowane, dopóki tego nie zatwierdzisz
  ([Bezpieczeństwo](security.md)).
- **Twoi własni agenci i workflowy.** Poproś Haskapa o agenta do zadania, które często wykonujesz,
  albo zapisz workflow, który ci się podoba. @wspominaj swoich agentów w dowolnej rozmowie, używaj
  ich jako kroków, a agentów i workflowy eksportuj lub importuj, żeby się nimi dzielić.
- **Twoje modele, twoje maszyny.** Używaj planu Claude, ChatGPT, GitHub Copilot, Kimi lub GLM,
  klucza API, OpenRouter albo modelu lokalnego ([Dostawcy modeli](../../models/providers.md)).
  Uruchamiaj na tym komputerze, w maszynie wirtualnej (VM) na nim albo na innej maszynie, którą
  dodasz ([Maszyny](../../guides/machines.md)).
- **Każdy może dodać projekt.** Katalog rośnie dzięki pull requestom: projekt open source dodany
  jako wpis od razu dostaje sandbox, limity, połączenia z modelami i workflowy
  ([Współtworzenie](CONTRIBUTING.md)).

## Instalacja

Na Linuksie potrzebujesz x86-64 z jądrem 6.12 lub nowszym. ARM64 działa ze źródeł, ale nie został
zweryfikowany od początku do końca. Aplikacja na Maca: zobacz [macOS](../../install/macos.md). Natywna obsługa Windows
jest eksperymentalna i działa bez Dockera, WSL ani maszyny wirtualnej; zobacz [Windows](../../install/windows.md).

### Aplikacja desktopowa (.deb)

Pobierz plik `.deb` z [Releases](https://github.com/haskap-oss/haskap/releases), a potem:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Możesz też samodzielnie zbudować pakiet z kopii kodu źródłowego poleceniem `make deb`; zobacz [Budowanie pakietów](../../install/desktop-app.md#build-the-packages).

Otwórz **Haskap OSS** z menu aplikacji. Przy pierwszym uruchomieniu sprawdza ten komputer i
pyta, jaki rozmiar zainstalować (**Light**, **Medium** lub **Full**); nic nie jest instalowane, dopóki
nie wybierzesz. Potem otwiera Haskapa. Aby ją usunąć: `sudo apt remove haskap-desktop`.

[Rozmiary instalacji](../../install/sizes.md) wymieniają wpisy każdego rozmiaru i miejsce na dysku, jakie każdy zajmuje.

### Aplikacja na Maca

Aplikacja na Maca działa natywnie, bez maszyny wirtualnej. Pobierz ją z
[Releases](https://github.com/haskap-oss/haskap/releases), a potem przeczytaj [macOS](../../install/macos.md)
o pierwszym otwarciu, o tym, co działa na Macu, i o tym, jak izolowane są przebiegi.

### Ze źródeł

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` instaluje to, czego brakuje, sprawdza każde pobranie względem przypiętego hasha i
otwiera Haskap w przeglądarce. Uruchom go ponownie w dowolnej chwili, żeby kontynuować lub naprawić
instalację. `./setup.sh --required-only` pomija wpisy katalogu, a
`./setup.sh status` pokazuje, co jest zainstalowane. Szczegóły: [Pierwsze kroki](../../install/getting-started.md).

## Pierwsze uruchomienie

1. Naciśnij **Uruchom na tym komputerze**: konto nie jest potrzebne. Aby otworzyć Haskapa z innego urządzenia,
   dodaj później logowanie w **Ustawienia, Dostęp i urządzenia** ([Dostęp](../../install/access.md)).
2. Połącz model w **Settings, Models** (Ustawienia, Modele).
3. Opisz, czego chcesz, w nowej rozmowie.

## Tryby zatwierdzania

Haskap sprawdza, co zrobił przebieg, zanim cokolwiek zostanie zachowane. Tryb zatwierdzania decyduje, ile Haskap robi bez pytania cię. Wybierasz go z chipa obok przycisku wysyłania; domyślny jest **Pytaj**.

| | **Pytaj** | **Po sprawdzeniach** | **Pełna automatyka** |
|---|---|---|---|
| Zachowanie tego, co zrobił przebieg | pyta cię | zachowuje, gdy wszystkie sprawdzenia przeszły, inaczej pyta | zachowuje i mówi ci, co wykazały sprawdzenia |
| Zmiana planu przebiegu w trakcie | pyta cię | pyta cię | zmienia go i mówi o tym w rozmowie |
| Podniesienie limitu wydatków przebiegu albo liczby zmian jego planu | pyta cię | pyta cię | podnosi go, gdy reszta jest tego warta, i mówi o tym |
| Wypychanie na GitHub | pyta cię | pyta cię | pyta cię |
| Akcja o ryzyku **Bardzo wysokie**: taka, która coś publikuje, płaci lub jest nieodwracalna | pyta cię | pyta cię | pyta cię |

W każdym trybie cel i sprawdzenia na końcu pozostają takie, jakie są, a twój dzienny limit wydatków na klucze API obowiązuje. Nowy tryb dotyczy każdego przebiegu, którego sprawdzenia skończą się od tej chwili ([Jak Haskap prowadzi przebieg](../../guides/workflows.md#haskap-drives-the-run)).

## Dokumentacja

- [Pierwsze kroki](../../install/getting-started.md)
- [Wpisy katalogu](../../guides/entries.md)
- [Dostawcy modeli](../../models/providers.md) i [zasady dostawców](../../models/providers-policy.md)
- [Rozliczenia i limity](../../models/billing-and-limits.md)
- [Bezpieczeństwo](security.md)
- [macOS](../../install/macos.md)
- [Windows (eksperymentalnie)](../../install/windows.md)
- [Rozwiązywanie problemów](../../install/troubleshooting.md)
- [Cała dokumentacja](../../README.md)

## Wolne i niewolne

Haskap i wszystko w tym repozytorium poza `nonfree_upstream/` jest open source.
Wpisy, których licencja nie jest wolna (na przykład tylko do użytku niekomercyjnego), znajdują się w
`nonfree_upstream/` na własnych licencjach, a Haskap pyta, zanim plan użyje któregoś z nich.
Nic w Haskapie ich nie wymaga. Zobacz [Wolne i niewolne wpisy](../../guides/entries.md#free-and-non-free-entries)
i [Compliance](../../reference/compliance.md).

Licencja: Apache-2.0 ([LICENSE](../../../LICENSE)). [Informacje o oprogramowaniu firm trzecich](../../../THIRD_PARTY_NOTICES.md).

## Współtworzenie

Chcesz pomóc? Najpierw przeczytaj [Współtworzenie Haskap](CONTRIBUTING.md): opisuje, czym jest Haskap i jakich zasad przestrzega każda zmiana.
