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
  Popularni agenci i workflowy AI open source, uruchamiani bez zmian na twoim własnym komputerze z Linuksem lub Macu,
  każdy w obrębie tych samych kontroli: własny sandbox, twój limit wydatków i nic nie zostaje zachowane,
  dopóki tego nie zatwierdzisz.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alfa.** Haskap działa na Linuksie i macOS. Spodziewaj się błędów i zmian.

## Co robi

- **Katalog projektów open source.** Agenci do kodowania, narzędzia badawcze, skanery bezpieczeństwa,
  pakiety umiejętności i więcej, każdy przypięty do wersji i uruchamiany dokładnie tak, jak go stworzyli autorzy
  ([Wpisy katalogu](../../guides/entries.md)).
- **Jedna rozmowa.** Opisz, czego chcesz. Haskap zapyta o to, czego potrzebuje, zaproponuje plan
  z tego, co jest zainstalowane, i uruchomi go, gdy naciśniesz **Start run** (Uruchom przebieg).
- **Te same kontrole dla każdego wpisu.** Każdy przebieg działa w sandboksie, używa twoich połączeń,
  mieści się w twoim limicie wydatków, ma sprawdzane ryzykowne polecenia i sprawdzane to, co stworzył.
  Zatwierdzasz wynik, zanim cokolwiek zostanie zachowane ([Bezpieczeństwo](security.md)).
- **Twoi własni agenci i workflowy.** Poproś Haskapa o agenta do zadania, które często wykonujesz,
  a potem @wspomnij go w dowolnej rozmowie albo użyj go jako kroku w workflowie
  ([Agenci](../../guides/agents.md), [Workflowy](../../guides/workflows.md)).
- **Twoje modele.** Połącz plan Claude, ChatGPT, Kimi lub GLM, GitHub Copilot (eksperymentalny), OpenRouter,
  klucz API albo lokalny serwer modeli, taki jak Ollama lub llama.cpp, w **Settings, Models** (Ustawienia,
  Modele) ([Dostawcy modeli](../../models/providers.md)).
- **Miejsca uruchamiania.** Uruchom krok na tym komputerze, na działającej na nim maszynie wirtualnej z
  Linuksem albo na innym komputerze lub serwerze dodanym w **Settings, Machines** (Ustawienia, Maszyny),
  wszędzie z tymi samymi kontrolami ([Maszyny](../../guides/machines.md)).
- **Ekipy.** Udostępnij rozmowę osobom, którym ufasz, każdej na jej własnym Haskapie; Haskap gospodarza
  przechowuje plan i go wykonuje ([Ekipy](../../guides/crews.md)).
- **Z innych urządzeń.** Otwórz Haskap na telefonie lub innym komputerze, w domu albo przez VPN, taki jak
  Tailscale; praca nadal działa na tym komputerze ([Dostęp zdalny](../../install/remote.md)).
- **Pomoc na każdej stronie.** Przycisk **?** odpowiada na pytania o Haskap na podstawie jego własnej
  dokumentacji ([Asystent pomocy](../../guides/help-assistant.md)). Strony Haskapa są w 16 językach.

## Instalacja

Na Linuksie potrzebujesz x86-64 z jądrem 6.12 lub nowszym. ARM64 działa ze źródeł, ale nie został
zweryfikowany od początku do końca. Aplikacja na Maca: zobacz [macOS](../../install/macos.md). Natywna obsługa Windows
jest eksperymentalna i trzeba ją świadomie włączyć; zobacz [Windows](../../install/windows.md).

### Aplikacja desktopowa (.deb)

Pobierz plik `.deb` z [Releases](https://github.com/haskap-oss/haskap/releases), a potem:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Otwórz **Haskap OSS** z menu aplikacji. Przy pierwszym uruchomieniu sprawdza ten komputer i
pyta, jaki rozmiar zainstalować (**Light**, **Medium** lub **Full**); nic nie jest instalowane, dopóki
nie wybierzesz. Potem prosi o skonfigurowanie właściciela. Aby ją usunąć: `sudo apt remove haskap-desktop`.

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
`./setup.sh check` pokazuje, co jest zainstalowane. Szczegóły: [Pierwsze kroki](../../install/getting-started.md).

## Pierwsze uruchomienie

1. Zostań właścicielem: twój adres Gmail, hasło do Haskapa, hasło aplikacji Gmail, a potem
   kod, który Haskap wyśle ci e-mailem ([Logowanie](../../install/access.md)).
2. Połącz model w **Settings, Models** (Ustawienia, Modele).
3. Opisz, czego chcesz, w nowej rozmowie.

## Dokumentacja

- [Pierwsze kroki](../../install/getting-started.md)
- [Wpisy katalogu](../../guides/entries.md)
- [Agenci](../../guides/agents.md) i [workflowy](../../guides/workflows.md)
- [Maszyny](../../guides/machines.md) i [ekipy](../../guides/crews.md)
- [Dostęp zdalny](../../install/remote.md)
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
i [Compliance](../../../COMPLIANCE.md).

Licencja: Apache-2.0 ([LICENSE](../../../LICENSE)). [Informacje o oprogramowaniu firm trzecich](../../../THIRD_PARTY_NOTICES.md).
