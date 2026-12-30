<h1 align="center">Współtworzenie Haskapa</h1>

<p align="center">
  <a href="../../../.github/CONTRIBUTING.md">English</a> ·
  <a href="../zh-CN/CONTRIBUTING.md">简体中文</a> ·
  <a href="../es/CONTRIBUTING.md">Español</a> ·
  <a href="../hi/CONTRIBUTING.md">हिन्दी</a> ·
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
  <b>Polski</b>
</p>

<p align="center">
  To jest tłumaczenie <a href="../../../.github/CONTRIBUTING.md">angielskiego oryginału</a>; tam, gdzie się różnią, obowiązuje wersja angielska.
</p>

Dzięki, że zaglądasz. Haskap jest jeszcze na wczesnym etapie i każda pomoc, mała czy duża, robi
prawdziwą różnicę: zgłoszenie błędu, poprawka, tłumaczenie, praca nad wersją na Maca lub Windows,
nowy wpis katalogu albo funkcja, której ci brakuje. Ta strona wyjaśnia, czym Haskap chce być, jak go
uruchomić i na co patrzymy w pull requeście.

## Co budujemy

Tworzenie oprogramowania to wiele kroków: dopracowanie pomysłu, planowanie, pisanie kodu,
testowanie, sprawdzanie bezpieczeństwa, przegląd i wydanie. Mnóstwo projektów open source robi
jeden z tych kroków naprawdę dobrze. Haskap je łączy. Każdy krok trafia do projektu, który robi go
najlepiej, projekty są połączone w jeden pipeline, a całość działa z poziomu rozmowy, na twoich
własnych modelach i twoich własnych maszynach.

Haskap nie próbuje zastąpić tych projektów ani odtwarzać tego, co robią. To warstwa wokół nich:
sandbox, limit wydatków, połączenia z modelami, workflowy i krok zatwierdzania na końcu. Kiedy jakieś
zadanie wymaga nowego rodzaju narzędzia, odpowiedzią jest zwykle nowy wpis katalogu, a nie nowy kod
w Haskapie, który sam wykonuje to zadanie.

## Obietnica, z której wynika cała reszta

Każdy projekt w katalogu powinien działać dokładnie tak, jak działa bez Haskapa: każda funkcja,
każdy tryb i każdy obsługiwany agent, przy każdym połączeniu z modelem i wszędzie, gdzie może
działać. Jeśli coś, co potrafi projekt upstream, nie działa w Haskapie, to błąd w jego adapterze.
Napraw go albo zgłoś, zamiast zapisywać to jako ograniczenie. Zanim zabierzesz się za wpis,
porządnie przeczytaj projekt upstream (jego README, dokumentację, konfigurację i opcje wiersza
poleceń), żeby wiedzieć wszystko, co ma robić. Jeśli funkcja wymaga czegoś, co musi dostarczyć
dana osoba, na przykład własnego konta albo akceptacji licencji, Haskap o to poprosi. Funkcja nie
jest pomijana.

Z tego wynika kilka zasad:

- Kod upstream nigdy nie jest modyfikowany. Każdy wpis uruchamia kod źródłowy upstream z
  przypiętego commita, sprawdzonego po hashu. Haskap zmienia to, co jest wokół projektu, a nie sam
  projekt.
- Wszystko jest przypięte i nic nie aktualizuje się samo. Nowsze wydanie upstream przychodzi jako
  nowe przypięcie, z ponownie sprawdzonym adapterem i ponownie uruchomionymi testami.
- Klucze i konta pochodzą zawsze od samej osoby, przez system kont Haskapa. Nigdy nie wbudowuj
  klucza próbnego ani domyślnych danych logowania z projektu upstream.
- Każdy wpis dostaje te same kontrole: sandbox, limity wydatków i zapytań, sprawdzanie ryzykownych
  poleceń, sprawdzenia tego, co stworzył, i zatwierdzenie. Adaptery różnią się tylko tym, jak je
  zapewniają.
- Bezpieczeństwo wymusza system, a nie zaufanie. Jeśli sandboksu albo sprawdzenia nie da się
  uruchomić, przebieg się nie zaczyna i nic po cichu nie przechodzi na coś słabszego. Haskap nigdy
  nie potrzebuje uprawnień administratora na własny użytek.

Bardzo zależy nam też na tym, jak się z niego korzysta. Każdy powinien móc powiedzieć, czego chce,
wybrać spośród prostych opcji i rozumieć, co się dzieje, bez czytania pliku konfiguracyjnego czy
otwierania terminala.

## Przygotowanie

Potrzebujesz Linuksa na x86-64 z jądrem 6.12 lub nowszym. macOS też działa, ale większość prac
rozwojowych odbywa się na Linuksie.

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` instaluje to, czego brakuje, i sprawdza każde pobranie względem przypiętego hasha. Możesz
go uruchomić ponownie w dowolnym momencie, żeby dokończyć albo naprawić instalację. Buduje też
części Haskapa napisane w Ruście (`harness/platform/`): twoim własnym Rustem, a gdy go brakuje albo jest za
stary, przypiętym, który pobiera. Po zmianie tego kodu w Ruście uruchom go ponownie.

Żeby wypróbować interfejs bez żadnych kluczy, uruchom `make demo-empty`. Startuje prawdziwa
aplikacja z oskryptowanymi agentami i lokalnymi zastępnikami, więc nic nie wywołuje modelu ani nie
opuszcza twojego komputera.

Testy uruchamia się przez `scripts/run_tests.py`. Uruchom te dotyczące części, którą zmieniłeś, na
przykład:

```bash
.venv/bin/python scripts/run_tests.py -n 4 tests/ui/test_projects_ui.py
```

Zanim cokolwiek zostanie scalone, musi przejść cały zestaw testów. Jest duży, więc nie musisz go
uruchamiać w całości w trakcie pracy.

## Jak możesz pomóc

**Błędy.** Otwórz issue z formularzem zgłoszenia błędu. Napisz, co zrobiłeś, czego się
spodziewałeś i co się stało, a do tego swój system operacyjny i sposób instalacji Haskapa.
Poprawki są bardzo mile widziane, a te małe to dobry sposób, żeby poznać kod.

**Mac i Windows.** Najpierw Linux, potem macOS, potem Windows, i każdy z nich musi spełnić tę samą
obietnicę, zanim uznamy go za gotowy. Jeśli masz Maca albo komputer z Windows, testowanie i
naprawianie rzeczy właśnie tam to teraz jedna z najbardziej przydatnych prac. Otwarte punkty są w
[TO-DO.md](../../../TO-DO.md).

**Tłumaczenia.** Aplikacja jest dostępna w 15 językach i każdy tekst w niej jest przetłumaczony na
wszystkie, w `harness/ui/words/<code>.json` (niektóre teksty mają też wersję na Maca). Jeśli
zmieniasz albo dodajesz tekst w aplikacji, trzeba go też przetłumaczyć. Bardzo pomogliby rodzimi
użytkownicy języków, którzy przejrzą istniejące tłumaczenia. Dokumentacja zostaje po angielsku,
oprócz README, strony o bezpieczeństwie i tego przewodnika, które są przetłumaczone w `docs/i18n/`.
Każda zmiana w którymś z nich wymaga tej samej zmiany we wszystkich 15 tłumaczeniach.

**Wpisy katalogu.** Każdy wpis to projekt upstream przypięty w `catalog_upstream/<id>/` plus
adapter w `adapters/<id>_adapter/`.
[Jak zbudowany jest wpis](../../guides/entries.md#how-an-entry-is-built) omawia poszczególne
elementy. Zanim zaczniesz nowy adapter, zajrzyj do istniejącego dla podobnego rodzaju projektu. Nowy wpis trafia do instalacji Full; to, które wpisy zasługują na miejsce w Light lub Medium, sprawdza zespół Haskapa ([Rozmiary instalacji](../../install/sizes.md)).

**Funkcje.** Przy wszystkim, co jest większe niż poprawka, najpierw otwórz issue, żebyśmy mogli
pogadać, jak to pasuje, zanim poświęcisz na to czas.

Nowa funkcja samego Haskapa trafia do [Eksperymentów](../../guides/experiments.md): jest ukryta, a jej ścieżki odrzucane, dopóki osoba nie zainstaluje Eksperymentów, i wychodzi z nich dopiero wtedy, gdy zespół Haskapa uzna, że jest gotowa. Nowy lub zaktualizowany wpis w katalogu ani poprawka tam nie trafiają. [AGENTS.md](../../../AGENTS.md) opisuje, jak to zrobić, dla ciebie i twojego agenta programistycznego.

## Jak projekt trafia do katalogu

Dodanie projektu open source albo przeniesienie go na nowsze wydanie zawsze przechodzi przez te same
kroki:

1. **Przeczytaj wszystko.** Jego README, dokumentację, konfigurację, opcje wiersza poleceń, wtyczki,
   konektory i opcjonalne dodatki, żeby wiedzieć wszystko, co potrafi.
2. **Sprawdź licencję.** Wolna licencja trafia do głównego katalogu. Licencja, która nie jest wolna,
   ale nadal pozwala na dalsze rozpowszechnianie, trafia do części non-free, tak jak w Debianie.
   Warunki, które zabraniają dalszego rozpowszechniania albo używania razem z innymi narzędziami,
   zostawiają projekt poza katalogiem.
3. **Przypnij go bez zmian.** Zaimportuj go z przypiętego commita za pomocą
   `scripts/upstream_import.py` (z tagu wydania, jeśli jest). Commitowany jest tylko jego zapis, z
   hashem drzewa. Wszystko, co instaluje, też jest przypięte po hashu, z wyłączonymi
   samoaktualizacjami i telemetrią.
4. **Spraw, żeby działała każda funkcja.** Zainstaluj to, czego potrzebuje każda funkcja. Każda
   usługa, z której może korzystać (logowanie przez GitHub, Sentry, Notion, dostawca obrazów albo
   mowy), dostaje konto w `adapters/<id>_adapter/accounts.yaml`, wymienione pod `accounts:` w manifeście
   razem z tym, do czego służy. Osoba łączy je raz w Konfiguracji wpisu, a przebiegi korzystają z
   niego od tej pory. Hostowane konektory deklaruje się w `pack.remote_mcp`, z OAuth w przeglądarce
   tej osoby, jeśli usługa go używa. Hermes Agent i Knowledge Work Data to dobre przykłady. Nigdy
   nie oznaczaj funkcji jako niedostępnej dlatego, że wymaga konta. Tylko prawdziwa przeszkoda, na
   przykład warunki dostawcy, które tego zabraniają, staje się informacją w katalogu, z podaniem
   powodu.
5. **Daj mu kontrole Haskapa.** Działa w sandboksie z tymi samymi limitami, sprawdzaniem poleceń,
   sprawdzaniem wyników i zatwierdzeniem co każdy inny wpis. Tam, gdzie Haskap robi coś sam
   (otwiera pull requesta po twoim zatwierdzeniu, nowsze wydanie jako nowe przypięcie), zastępuje to
   własny sposób wpisu.
6. **Spraw, żeby dało się go znaleźć.** Dodaj jego wiersz do przewodnika po katalogu, jego skille i
   linie "People ask for this when" (ludzie proszą o to, gdy) do wyszukiwania narzędzi
   (`scripts/tool_search_skills.py`, `scripts/tool_search_lines.py`), jego gwiazdki, rozmiary i
   informację o zewnętrznym oprogramowaniu, a także jego teksty katalogu we wszystkich 15 językach.
7. **Przetestuj go.** Dodaj dla niego testy offline i uruchom go na żywo (`scripts/live_entry.py`),
   jeśli korzysta z modelu, zapisując w jego manifeście zapytania, których to wymagało.

[Pełna funkcjonalność](../../guides/entries.md#full-functionality)
i [Jak zbudowany jest wpis](../../guides/entries.md#how-an-entry-is-built)
omawiają każdą część szczegółowo.

## Pisanie zmiany

- Dodaj albo zaktualizuj testy dla tego, co zmieniasz.
- Jeśli po twojej zmianie zostaje kod, którego nic już nie używa, usuń go. "Nieużywany" znaczy, że
  nic, do czego osoba może dziś dotrzeć (aplikacja, wiersz poleceń, wbudowany workflow, polecenie
  uruchamiane przez agenta), ostatecznie go nie wywołuje.
- Haskap nie miał jeszcze stabilnego wydania, więc nie ma kodu migracji ani zgodności dla danych,
  które istniały tylko w trakcie rozwoju. Zmieniaj formaty bezpośrednio.
- Każdy plik zaczyna się od krótkiego komentarza nagłówkowego (jego ścieżka, do czego służy i co go
  używa), a nad każdą funkcją jest komentarz. Wzoruj się na stylu sąsiednich plików.
- Część backendu Haskapa to biblioteka w Ruście, `harness/platform/shared/native/`. Nie ma ona kopii w Pythonie:
  reszta Haskapa i każdy adapter importują moduł Pythona, który stoi przed nią (na przykład
  `harness/entries/kinds.py`). Adaptery pisze się w Pythonie.
- Programy w Ruście w `harness/platform/` odzwierciedlają kod w Pythonie, który zostaje jako ich zapasowa
  wersja. Jeśli zmieniasz jedno, zmień i drugie. Testy porównawcze
  (`tests/entries/test_exec_guard_rust.py` i `tests/entries/test_native_helpers.py`) sprawdzają,
  czy nadal zachowują się tak samo.
- W interfejsie pisz dla osoby, która z niego korzysta, prostymi słowami. Pasek boczny może być po
  dowolnej stronie, więc wszystko, co unosi się w rogu, powinno trafić na stronę przeciwną. Arabski
  i hebrajski odwracają układ, więc sprawdź swoją zmianę także w jednym z nich.
- Nigdy nie commituj danych logowania ani danych osobowych.

## Wysyłanie pull requesta

Ogranicz każdy pull request do jednej zmiany. W opisie napisz, co się zmienia dla kogoś, kto używa
Haskapa, i jak to przetestowałeś, łącznie z tym, czego nie udało ci się przetestować, na przykład
innego systemu operacyjnego albo konta, którego nie masz. Szablon pull requesta zawiera krótką
listę kontrolną opartą na tej stronie.

Wiadomości commitów w tym repozytorium to jedno proste zdanie opisujące, co Haskap teraz robi.
Przykłady znajdziesz w `git log`.

Jeśli znajdziesz problem z bezpieczeństwem, nie publikuj go w publicznym issue. Zgłoś go zamiast
tego prywatnie przez security advisories GitHuba dla tego repozytorium.

Wnosząc wkład, zgadzasz się, że twoja praca jest objęta licencją Apache-2.0, tak jak reszta
Haskapa ([LICENSE](../../../LICENSE)).
