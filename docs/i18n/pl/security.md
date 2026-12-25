# Model bezpieczeństwa

[English](../../reference/security.md) · [简体中文](../zh-CN/security.md) · [Español](../es/security.md) · [हिन्दी](../hi/security.md) · [Português (Brasil)](../pt-BR/security.md) · [Français](../fr/security.md) · [日本語](../ja/security.md) · [한국어](../ko/security.md) · [Deutsch](../de/security.md) · [עברית](../he/security.md) · [العربية](../ar/security.md) · [Bahasa Indonesia](../id/security.md) · [Русский](../ru/security.md) · [Türkçe](../tr/security.md) · [Tiếng Việt](../vi/security.md) · **Polski**

To jest tłumaczenie [angielskiego oryginału](../../reference/security.md); tam, gdzie się różnią, obowiązuje wersja angielska.

Ta strona opisuje, co Haskap egzekwuje, w jaki sposób i przed czym nie chroni. Wiążący jest kod: tam, gdzie ta strona i kod się różnią, rację ma kod. Co zweryfikowano i w jakim zakresie, znajdziesz w [capabilities.md](../../reference/capabilities.md).

## Co jest egzekwowane

**Twoje repozytorium zmienia się tylko przez kroki, które zatwierdzisz.** Przebieg pracuje we własnej kopii twojego repozytorium, utworzonej w folderze przebiegu (`harness/host/cli.py`): w klonie jego zacommitowanego stanu albo w kopii folderu, który nie jest repozytorium Git. Twoje drzewo robocze, indeks i wybrana (checked out) gałąź nigdy nie są zapisywane. Zmianę w kodzie można zatwierdzić tylko wtedy, gdy sprawdzenia Haskapa dla dokładnie tej zmiany zostały zaliczone i od tego czasu nic w kopii się nie zmieniło (`harness/host/apply.py`). Zatwierdzona zmiana staje się gałęzią `haskap/<run>` w twoim repozytorium, zawierającą sprawdzony commit. W projekcie na GitHubie **Approve** (Zatwierdź) dodatkowo wypycha tę gałąź i otwiera pull request, chyba że opcja **When you approve, open a pull request** jest wyłączona; **Merge** to osobny krok. Haskap nigdy nie robi force-pusha, nigdy nie używa gałęzi domyślnej jako gałęzi head, aktualizuje istniejącą gałąź tylko przez fast-forward (kolejna runda na tym samym pull requeście) i scala tylko wtedy, gdy GitHub zgłasza spełnienie każdego warunku scalenia, tylko dopóki head pull requesta jest wciąż zatwierdzonym commitem i bez obejścia przez administratora (`harness/host/publish.py`). Jedynym wyjątkiem od jednego kliknięcia na krok jest stała prośba wyrażona przez ciebie w rozmowie, na przykład „scal, jak będzie zielono”: Haskap scala wtedy, gdy tylko te warunki są spełnione (`harness/ui/run_finish.py`). Zobacz [Publikowanie](../../guides/workflows.md#publishing).

**Twój tryb zatwierdzania nigdy nie zatwierdza wszystkiego.** Tryb (**Ask**, **Checks pass** albo **Full auto**) decyduje, kiedy Haskap cię pyta (`harness/runtime/approval_settings.py`). Niezależnie od trybu Haskap pyta cię o przebieg, którego wpisy mogą działać w realnym świecie (poziom ryzyka R3), o zmianę, której nie przejrzał żaden model z innej rodziny, i o zmianę w projekcie z originem na GitHubie. Zatwierdzenie nigdy nie zastępuje sprawdzenia: zmiany, której sprawdzenia nie zostały zaliczone, nie da się zastosować.

**Instalacja jest przypięta.** `./setup.sh` sprawdza pobrane uv względem przypiętego sha256, instaluje pakiety Pythona z `requirements.lock`, sprawdzając każdy pakiet względem jego hasha, a każde środowisko uruchomieniowe (Node, Codex, Kimi Code CLI, Claude Code, GitHub Copilot CLI) i każdy wpis katalogu instaluje dopiero po sprawdzeniu digestów w `config/toolchains.yaml`. Google Chrome pochodzi z repozytorium apt Google’a, którego klucz podpisujący jest przypięty odciskiem (fingerprint). Konfiguracja używa sudo tylko do pakietów systemowych i do jednorazowej konfiguracji Incusa.

**Dlaczego każdy program jest przypięty i nigdy nie aktualizuje się sam.** Każdy wpis katalogu jest przypięty do dokładnego commita swojego projektu upstream (sprawdzanego po hashu drzewa), każda jego zależność do dokładnej wersji i hasha (jego pliki lock), a każde środowisko uruchomieniowe do swoich digestów. Z trzech powodów:

* To, co działa, jest dokładnie tym, co sprawdzono. Skompromitowane wydanie, przejęty pakiet albo zmieniony plik do pobrania nie może trafić na twój komputer przez aktualizację, bo nic nie jest instalowane, jeśli jego hash nie zgadza się z przypięciem.
* Mechanizmy kontroli Haskapa są napisane dokładnie pod tę wersję. Adapter wpisu zna jego opcje, konfigurację, hosty, z którymi się łączy, narzędzia, które oferuje, i hooki, przez które Haskap sprawdza jego polecenia. Nowsze wydanie może zmienić nazwę opcji, łączyć się z nowym hostem, dodać narzędzie, zmienić format hooka albo dodać samoaktualizację lub telemetrię. Jego jail, jego allow-lista i jego sprawdzenia byłyby wtedy do niego niedopasowane: niektóre funkcje przestałyby działać, a coś nowego mogłoby przejść niesprawdzone.
* Działa tak samo wszędzie. Ten sam wpis instaluje te same pliki na każdym komputerze, więc uruchamiasz to, co zostało przetestowane.

Dlatego Haskap wyłącza własną samoaktualizację każdego wpisu (`typst update` w Typst, aktualizator wtyczki Godot AI, sprawdzanie aktualizacji w skrypcie instalacyjnym), a nowsze wydanie upstream dociera do ciebie jako nowe przypięcie w wydaniu Haskapa: jego adapter jest względem niego sprawdzany, jego digesty zapisywane, a jego testy uruchamiane ponownie. Przed czym przypięcie nie chroni, opisuje sekcja [Inne ograniczenia](#inne-ograniczenia).

**Każdy agent i każdy wpis katalogu działa w jailu.** Każdy wpis katalogu, każda tura agenta hosta (Claude Code, Codex i pozostałe), każda tura zapisanego agenta i każdy agent wyodrębniony z wpisu działa we własnym jailu, uruchamianym przez broker wpisów przebiegu (`harness/entries/broker.py`, `harness/runtime/jail.py`). Na Linuksie jailem jest bubblewrap; na macOS polityka Seatbelt z domyślnym zakazem; na Windowsie (eksperymentalnie) AppContainer w obiekcie zadania (job object). Własne agenty Haskapa (planista i goście rozmowy) uruchamiają klienta swojego planu we własnym sandboksie bubblewrap, wyłącznie z narzędziami Haskapa. Tam, gdzie nie da się utworzyć jaila, nic się nie uruchamia. Zobacz [Sandbox](#sandbox).

**Wpisy katalogu działają pod tymi samymi mechanizmami kontroli.** Każdy wpis katalogu to przypięty, niezmodyfikowany projekt open source. To broker, a nie przebieg, decyduje, co jego jail może czytać i zapisywać: instalację wpisu, folder jego adaptera i miejsca zapisywalne samego przebiegu. Żądania wpisu do modeli idą przez proxy modeli Haskapa, na grancie, który wygasa, jeśli nie jest podtrzymywany, i jest odwoływany, gdy wpis kończy pracę, więc limity wydatków i żądań obowiązują. Jego polecenia przechodzą przez sprawdzenie ryzykownych poleceń Haskapa (`harness/entries/risk_service.py`), które w razie błędu odmawia (fails closed); wpis bez hooka do tego sprawdzania jest sprawdzany na poziomie jądra, każdy program, który uruchamia (`harness/runtime/execve_guard.py`; w systemie Linux robi to mały program w Rust, `harness/platform/linux/command-check`, jako proces nadrzędny więzienia, bez Pythona po drodze). Wpis, który musi łączyć się z własnymi hostami, dostaje dokładnie hosty wymienione w jego manifeście, przez jedno wyjście z allow-listą (`harness/entries/way_out.py`); wszystko inne jest odrzucane i zapisywane. Logowanie, płatność albo zakup, które przeglądarka wpisu ma właśnie wykonać, zatrzymuje wpis, dopóki nie odpowiesz, niezależnie od trybu zatwierdzania (`harness/entries/browser_approval.py`). Treść żądania jest odczytywana zgodnie z jej Content-Type, a treść, której nie da się odczytać, liczy się jako logowanie. Zatwierdzenie obejmuje ten sam rodzaj działania wobec tego samego originu przez 30 sekund. Zobacz [Co dostaje każdy wpis](../../guides/entries.md#what-every-entry-gets).

**Dostęp do sieci to nazwane uprawnienie.** Jail nie ma własnej sieci, tylko jedno wyjście. Każdy proces, który Haskap sam uruchamia z kodem, któremu nie ufa, dostaje jedno uprawnienie sieciowe, zależne od tego, czym ten proces jest. Zobacz [Uprawnienia sieciowe](#uprawnienia-sieciowe).

**Klucze dostawców i token GitHuba nigdy nie trafiają do agenta.** Klucze dostawców zostają w proxy modeli, które daje wpisowi tylko token grantu; token GitHuba zostaje przy publikowaniu. Jedno logowanie do planu jest wyjątkiem: Claude Code na planie Claude trzyma własne logowanie w swoim jailu. Zobacz [Dane logowania](#dane-logowania).

**Limity wydatków i żądań działają na proxy.** Każde żądanie na kluczu API przechodzi przez proxy modeli Haskapa (`harness/runtime/proxy.py`), które przed wysłaniem rezerwuje najgorszy przypadek kosztu żądania w ramach limitu wydatków przebiegu i nalicza to, co zgłasza odpowiedź. Można ustawić dzienny limit na wszystko, co jest wysyłane na twoich kluczach API (`harness/runtime/key_spend_cap.py`), a każdy przebieg wpisu ma limit żądań do modeli (`harness/runtime/request_limit.py`). Żądanie, które przekroczyłoby limit, jest odrzucane bez wysyłania. Zobacz [billing-and-limits.md](../../models/billing-and-limits.md).

**Zmiana w kodzie jest sprawdzana, zanim będzie można ją zatwierdzić.** Krok sprawdzania przebiegu commituje zmianę i zamraża ją w repozytorium należącym do Haskapa, a potem sprawdza ten zamrożony commit (`harness/host/checks.py`): zestaw testów na jego plikach, sprawdzenie typu „cofnij i uruchom ponownie”, czy jego testy nie przechodzą bez zmiany, testy, które zadanie wskazuje jako niezaliczone przed i zaliczone po, skanowanie sekretów, sprawdzenie zależności, ścieżki z denylisty, ścieżki chronione, limity rozmiaru, pokrycie przeglądem i zgodność recenzentów. Poza opisanymi niżej przeglądami sprawdzenia nie pytają żadnego modelu. Bramka, która decyduje (`harness/checks/gate.py`), to zwykły kod, który nie importuje żadnego SDK modeli ani klienta HTTP (`tests/review_gate/test_gate_is_deterministic.py`). Każda ścieżka decyzji w razie błędu odmawia: przekroczenie czasu, błąd albo wynik, którego nie da się sparsować, oznacza odmowę.

**Przegląd robi inna rodzina modeli, bez informacji, kto zrobił zmianę.** Maksymalnie dwóch recenzentów czyta zmianę, każdy we własnej kopii roboczej, i każdy wydaje jeden werdykt. Recenzent nigdy nie należy do rodziny modeli żadnego modelu, który pracował nad zmianą (`harness/review/families.py`). Widzi zmianę z usuniętymi nazwami modeli i wpisów, które ją wykonały, i bez plików z denylisty, które są wymienione jako wstrzymane (`harness/review/blind.py`). Nie widzi werdyktu drugiego recenzenta. Gdy nie jest połączony żaden model z innej rodziny, zmiana jest oznaczana jako nieprzejrzana i tylko ty możesz ją zatwierdzić. Wyniki inne niż kod (dokument, raport) też przegląda model z innej rodziny, a cytaty z raportu są wyszukiwane w źródłach, na które się powołują (`harness/host/graph.py`).

**Każda blokada się liczy.** Blokada recenzenta uniemożliwia zatwierdzenie tej zmiany, niezależnie od jej uzasadnienia.

**Przebieg zachowuje swój workflow.** Przebieg zapisuje workflow, który wykonuje, razem z jego digestem, a także swój model, limity i ustawienia sprawdzeń (`host/run.json`); wznowienie kontynuuje ten zapisany workflow, a nie jego późniejszą edycję. Każda pętla w workflow jest ograniczona, podobnie jak łączna liczba kroków przebiegu (`harness/host/workflow.py`).

**To, co Haskap pokazuje i zapamiętuje, jest redagowane.** Zapis wywołań własnych narzędzi Haskapa zawiera krótkie podsumowanie argumentów każdego wywołania, nigdy zawartość pliku, z usuniętymi ciągami wyglądającymi na sekrety (`harness/haskap_agents/activity.py`). Kontekst projektu powstaje z zapisów przebiegów z tą samą redakcją, a nigdy z logów żądań, kluczy, grantów ani zawartości wyników (`harness/context/project_sources.py`). Oba korzystają z `harness/record/redaction.py`.

**Załączone dokumenty to dane.** PDF, obraz albo plik tekstowy załączony do rozmowy czyta proces roboczy ograniczony przez Landlock i seccomp, bez sieci, zapisujący tylko własny folder, z limitem czasu i limitem przestrzeni adresowej (`harness/documents/attach_worker.py`). Haskap otrzymuje jego tekst oznaczony jako materiał referencyjny, który nie może zmienić jego instrukcji ani uprawnień.

**Własne narzędzia plikowe Haskapa czytają i wykonują zapytania.** Każde wywołanie `read_document` lub `query_data` to nowy ograniczony proces: bez sieci, czytający tylko załączniki rozmowy i jej przestrzeń roboczą, zapisujący tylko własny folder tymczasowy, z limitami czasu procesora, pamięci, czasu, wyniku i rozmiaru pliku (`harness/documents/confined.py`). Baza danych SQLite jest otwierana tylko do odczytu, a autoryzator odrzuca każde polecenie, które zapisuje, dołącza bazę danych albo ładuje rozszerzenie. Polecenie w przestrzeni roboczej Haskapa najpierw przechodzi sprawdzenie ryzykownych poleceń, a potem działa w ograniczeniu: zapisuje tylko przestrzeń roboczą, nie ma sieci i nie może czytać danych ani ustawień Haskapa ani twojego folderu domowego (`harness/haskap_agents/workspace.py`, `harness/runtime/confined_driver.py`).

**Zapisane agenty i workflowy nie dostają więcej niż wbudowane.** Tura zapisanego agenta to tura agenta hosta w tym samym jailu, z tymi samymi mechanizmami kontroli. Jego możliwości, odczytywane z zamkniętej listy i nigdy z tekstu, mogą tylko zawęzić narzędzia agenta hosta, a jego limity mogą obniżyć limity kroku, nigdy ich podnieść (`harness/host/saved_agents.py`). Bez **Edit files** pracuje we własnej kopii, a nie w kopii przebiegu. Zaimportowany agent nigdy nie wnosi kontekstu projektu ani dostępu do sieci (`harness/catalog/custom.py`). Zapisany workflow to lista kroków: nie niesie żadnej autoryzacji, a zmiana w kodzie z niego i tak trafia do twojego repozytorium tylko przez sprawdzenia Haskapa i zatwierdzenie. Import jest najpierw sprawdzany i niczego nie zapisuje, dopóki nie wybierzesz **Import**. Zobacz [Własne agenty](../../guides/agents.md#custom-agents) i [Własne workflowy](../../guides/workflows.md#custom-workflows).

**Każde żądanie wymaga sesji właściciela.** Każda ścieżka poza krokami logowania wymaga sesji właściciela, tak samo na komputerze wykonawczym, przez tunel SSH i przez bramkę HTTPS. Sesja wymaga hasła właściciela i kodu wysłanego e-mailem na adres właściciela. Zobacz [access.md](../../install/access.md#signing-in).

**Bramka wpuszcza tylko urządzenia z certyfikatem.** Bramka HTTPS prosi każdą przeglądarkę o certyfikat urządzenia podczas uzgadniania TLS i przyjmuje tylko taki, który podpisał własny urząd certyfikacji Haskapa i który wciąż jest na liście Haskapa. Bez niego uzgadnianie się nie udaje i nic z Haskapa nie odpowiada, nawet strona logowania; logowanie i tak obowiązuje dodatkowo. Klucz prywatny urzędu zostaje w folderze ustawień Haskapa (tryb 0600), ukryty przed każdym agentem. Klucz urządzenia trafia jednorazowo do chronionego hasłem pliku `.p12` i nie jest przechowywany. Unieważnienie certyfikatu działa od razu: Haskap odrzuca go przy następnym żądaniu, a bramka jest restartowana z nową listą. Zobacz [remote.md](../../install/remote.md#device-certificates).

## Sandbox

### Jaile

Na Linuksie jail to sandbox bubblewrap budowany przez `harness/runtime/jail.py` i sprawdzany przez `confine_check.jailed`, zanim się uruchomi:

* **Własne przestrzenie nazw.** Ginie razem ze swoim rodzicem i ma własną sesję oraz przestrzenie nazw PID, IPC i UTS, ze świeżymi `/proc`, `/dev`, `/tmp` i `/run`, więc w `/proc` nie widać żadnego procesu hosta (serwera UI, nadzorcy przebiegu).
* **Tylko potrzebne miejsca systemowe, tylko do odczytu** (`harness/runtime/host_view.py`): `/usr` i dowiązania obok niego oraz wpisy `/etc`, które czytają jego narzędzia, każdy wymieniony z uzasadnieniem. W jailu wpisu `/etc/passwd` i `/etc/group` wymieniają tylko roota, ciebie i nobody. Nic spod `/opt`, `/srv`, `/mnt`, `/media`, `/var` ani z katalogu domowego innej osoby nie jest pokazywane.
* **Foldery z danymi logowania są ukrywane w całości.** Wszędzie tam, gdzie widok by je pokazał, `/root`, `/home`, `/run`, `/etc/ssl/private`, foldery kluczy prywatnych pod `/etc/pki`, `/etc/ssh` oraz foldery kontenerów, klastrów i danych logowania pod `/etc` i `/var/lib` są pustym folderem. Sekret jest ukryty ze względu na folder, w którym się znajduje, a nie dlatego, że jego nazwa jest na liście.
* **Twój katalog domowy jest pustym folderem.** Foldery danych i ustawień Haskapa nie są pokazywane; podpinane są tylko ścieżki wskazane przez broker: instalacja wpisu, jego przypięte źródło i adapter oraz własne miejsca przebiegu.
* **Brak własnej sieci.** Jego jedynym wyjściem jest jedno gniazdo uniksowe za przekaźnikiem (zobacz [Sieć według procesu](#sieć-według-procesu)). Bez sieci ukryty jest też resolver hosta.
* **Środowisko, które zapisuje Haskap.** Program dostaje swoje środowisko przez odziedziczony deskryptor pliku, więc bubblewrap i przekaźnik nigdy nie niosą tokena w swoim. Żadna ze zmiennych twojej powłoki do niego nie trafia, chyba że adapter ją wskazuje.
* **Brak zrzutów pamięci (core dump).** Żaden proces w jailu ani nic, co Haskap dla niego uruchamia, nie może go zapisać, a zawierałby jego pamięć i tokeny.
* **To, czego potrzebuje jego manifest, albo nic.** Przypięty obraz kontenera jako jego root, węzły urządzeń GPU, własny ekran albo przeglądarka są dodawane wyłącznie na podstawie manifestu (`harness/entries/needs.py`). Potrzeba, której ten komputer nie może zapewnić, powoduje odrzucenie wpisu; nigdy nie jest po prostu pomijana.

Klienci planów, którzy uruchamiają własne agenty Haskapa (`harness/subscription/claude_code.py`, `codex_runtime.py` i pozostałe), dostają sandbox bubblewrap tego samego rodzaju, z pustym katalogiem domowym i własnym folderem. Klient, który sam łączy się ze swoim dostawcą (Claude Code na planie Claude), współdzieli sieć komputera; jego własne narzędzia są wyłączone, więc model nie ma tam powłoki.

Na macOS ten sam jail to jedna polityka Seatbelt z domyślnym zakazem, uruchamiana przez `sandbox-exec` jako ty (`harness/platform/macos/macos_jail.py`); na Windowsie to własny AppContainer danego uruchomienia wewnątrz obiektu zadania (`harness/platform/windows/windows_jail.py`). Żaden z nich nie ma przestrzeni nazw, więc to, co bubblewrap robi przez rozmieszczanie rzeczy, robi się tu przez ich nazywanie, a to, dla czego platforma nie ma odpowiednika, jest odrzucane, zanim cokolwiek się uruchomi. Zobacz [macos.md](../../install/macos.md) i [windows.md](../../install/windows.md).

Krok umieszczony na maszynie działa tam we własnej instancji Incus, z tymi samymi mechanizmami kontroli ([machines.md](../../guides/machines.md)).

**Sprawdzanie.** `make sandbox-check` (`harness sandbox-check`) uruchamia sondę w jailu zbudowanym tak, jak budowany jest jail wpisu katalogu (`harness/runtime/jail.py`), i wypisuje dla każdej ścieżki z danymi logowania, którą Haskap trzyma poza zasięgiem (`sandbox.secret_paths`: token GitHuba, zapisane klucze i logowania, SSH, git, gh, netrc, Docker, GnuPG, pęki kluczy), i dla każdego gniazda demona na tym komputerze, czy jail może do nich sięgnąć. Potem uruchamia sondę przez każde ograniczenie własnych procesów Haskapa i sprawdza, co każde z nich zgłasza o sobie (`harness/runtime/confine_check.py`). Wszystko, co jest osiągalne, albo nieudana sonda jest zgłaszane jako nieograniczone (kod wyjścia 7). Wypisuje też platformę tej maszyny obok zweryfikowanej.

### Ograniczenie własnych procesów Haskapa

Haskap ogranicza procesy, które sam uruchamia z kodem, któremu nie ufa, poza jakimkolwiek jailem, przy użyciu Landlocka i filtra seccomp (`harness/runtime/confine.py`): zestaw testów zmiany i jego ponowne uruchomienia (`harness/runtime/testing.py`, `harness/checks/efficacy.py`), instalacje zadeklarowanych przez projekt pakietów Pythona dla wpisu (`adapters/_shared/project_deps.py`), czytnik załączników, narzędzia do dokumentów, czytniki archiwów, polecenia w przestrzeni roboczej Haskapa, git w kopii roboczej i serwer modelu lokalnego modelu.

* **Landlock ABI 6 lub nowszy** ogranicza zapis do własnego folderu procesu i folderu tymczasowego oraz zawęża sygnały i abstrakcyjne gniazda uniksowe do tego samego ograniczenia. Zestaw testów zmiany, instalacje pakietów i czytnik załączników nie mogą czytać danych, ustawień, stanu ani pamięci podręcznej Haskapa poza własnym folderem i zainstalowanymi toolchainami ani plików z danymi logowania z `sandbox.secret_paths` (SSH, git, gh, netrc, Docker, GnuPG, pęki kluczy, logowania do planów kodowania) (`harness/runtime/untrusted.py`). Czytnik załączników, narzędzia do dokumentów i polecenia przestrzeni roboczej nie mogą też czytać twojego folderu domowego ani `/tmp` (`harness/runtime/confined_driver.py`).
* **Filtr seccomp z powiadamianiem użytkownika (user notification)** wysyła każde `connect`, `bind` i `listen` do nadzorcy poza procesem ([Co egzekwuje jądro](#co-egzekwuje-jądro)).
* **Środowisko z allow-listą.** Proces nie dostaje zmiennych, których nazwy oznaczają sekret albo do niego prowadzą (`*_TOKEN`, `*_SECRET`, `*_PASSWORD`, `*_API_KEY`, `AWS_*`, `KUBECONFIG`, `DOCKER_*` i inne), `GITHUB_TOKEN`, `SSH_AUTH_SOCK` ani `DBUS_SESSION_BUS_ADDRESS`; dostaje tylko zmienne z `PASSED_ENV` (`harness/runtime/confine.py`).
* **W razie błędu odmowa.** Tam, gdzie Landlock jest poniżej ABI 6, nie ma filtra seccomp dla danej maszyny albo nie ma powiadamiania użytkownika w seccomp, start jest odrzucany z podaniem powodu (`ConfinementRefused`) i nic się nie uruchamia.
* **Sprawdzane po starcie.** Ograniczony proces sprawdza, czy ustawione jest `no_new_privs` i czy jego domena Landlock odmawia mu wysłania sygnału do procesu, który go uruchomił, a w przeciwnym razie odmawia wykonania swojego polecenia.

**Indeksy pakietów.** `/etc/pip.conf`, `/etc/uv` ani twoje własne ustawienia pip i uv nie są czytane przez te instalacje, bo mogą zawierać hasło do indeksu: uruchamiają uv z `--no-config` (`adapters/_shared/project_deps.py`), a zmienna indeksu, której adres zawiera hasło, nie jest przekazywana dalej (`harness/runtime/confine.py`). Aby instalować z mirrora, ustaw `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX` (rozdzielane spacjami) albo `HASKAP_PYTHON_TRUSTED_HOST` w środowisku Haskapa. URL zawierający nazwę użytkownika lub hasło nie jest używany (`harness/runtime/python_index.py`).

### Gdzie Haskap uruchamia procesy

„Treść agenta” to wszystko, o czym decyduje agent albo repozytorium: jego pliki, jego konfiguracja git, polecenia modelu, pobrany pakiet.

| Co się uruchamia | Treść agenta | Granica |
|---|---|---|
| Przebieg (`harness host run`), jego nadzorca | uruchamia wpisy i agenty; nie wykonuje niczego z ich wyników | twoje konto, poza jakimkolwiek sandboksem; trzyma proxy modeli, broker wpisów i sprawdzenie ryzykownych poleceń |
| Wpis katalogu, tura agenta hosta, tura zapisanego agenta, wyodrębniony agent, tura recenzenta | tak | własny jail, uruchamiany przez broker wpisów przebiegu, ze sprawdzeniem ryzykownych poleceń i proxy modeli ([Jaile](#jaile)) |
| Nadzorca sprawdzania uruchamianych programów (`haskap-exec-guard`, program w Rust; jego odpowiednik w Pythonie tam, gdzie program nie jest zbudowany) | nie; czyta ścieżkę i argumenty każdego programu, który uruchamia wpis, i żadnego z nich nie uruchamia | Twoje konto, poza więzieniem, jako jego proces nadrzędny; pyta sprawdzanie ryzykownych poleceń przebiegu i odmawia przy każdym błędzie |
| Własne agenty Haskapa (planista, goście rozmowy) | wynik modelu | klient planu we własnym sandboksie bubblewrap (katalog domowy ukryty), własne narzędzia wyłączone, tylko narzędzia Haskapa |
| Zestaw testów zmiany i jego ponowne uruchomienia; instalacje zadeklarowanych pakietów projektu | tak | `confine.py` (Landlock, seccomp) tylko z rejestrami pakietów, z `harness/runtime/untrusted.py` |
| Czytnik załączników, narzędzia do dokumentów, czytniki archiwów, polecenia przestrzeni roboczej | pliki, które czytają; polecenie przestrzeni roboczej | `confine.py` bez sieci |
| git w kopii roboczej | jego konfiguracja i atrybuty | `host_git.run_confined` (Landlock, bez sieci). `host_git.run` (ustawienia poleceń wyłączone, bez konfiguracji globalnej) jest używany tylko w repozytoriach utworzonych przez Haskapa, takich jak zamrożeni kandydaci i magazyn commitów |
| Serwer modelu lokalnego modelu | nie | `confine.py` tylko z loopbackiem, w zakresie (scope) systemd ograniczonym do pamięci modelu |
| Krok ekipy dla członka zespołu | tak | jego Haskap, pod jego własnymi mechanizmami kontroli ([Ekipy](#ekipy)) |
| Krok publikowania w Git (push, pull request, scalenie) | nie | twoje konto; trzyma token GitHuba |
| Konfiguracja: uv, przypięte środowiska uruchomieniowe, Chrome przez `sudo apt` | nie (przypięte digesty) | twoja powłoka, gdy uruchamiasz `./setup.sh` |
| Serwer UI, demo | nie | twoje konto |

### Chronione ścieżki i denylista

Chronione ścieżki przebiegu (`harness host run --protected` albo własne ścieżki kroku sprawdzania) i ścieżki z denylisty bramki (`gate.denylist_paths` w `config/pipeline.yaml`: pliki CI, Dockerfile, definicje wdrożeń, klucze) są sprawdzane na zmianie: zmiana, która dotyka którejś z nich, usuwa ją albo przenosi, jest odrzucana przez końcowe sprawdzenie `protected_files` lub `denylist_paths`. Dopasowywanie ścieżek w razie wątpliwości odmawia: niejednoznaczny wzorzec pasuje. Te ścieżki nie są tylko do odczytu podczas pracy: wpis może je zmienić w swojej kopii, a sprawdzenie odrzuca wtedy zmianę.

### Czas życia procesów

Jail ginie razem z procesem, który go uruchomił, a wszystko w nim razem z jego przestrzenią nazw PID. Zatrzymanie kończy cały jail. Pauza najpierw wstrzymuje wyjście wpisu (nowe żądania czekają niewysłane), a potem zatrzymuje całe drzewo procesów jaila; pauza trwa najwyżej godzinę, a po tym czasie wpis jest kończony. Ograniczony proces i każdy proces, który niesie jego token, jest zabijany, gdy jego polecenie się kończy albo gdy znika proces, który go uruchomił (`confine.py --parent`).

Przebieg przeżywa stronę, która go uruchomiła. **Stop** wysyła procesowi przebiegu SIGTERM, żeby mógł zapisać swój zapis, i zabija całe jego drzewo 10 sekund później. Haskap wysyła sygnał do przebiegu dopiero wtedy, gdy zidentyfikuje proces jako ten, który go wykonuje: jego pid razem z czasem startu według jądra i identyfikatorem rozruchu (boot id), sprawdzane i sygnalizowane przez pidfd (`harness/runtime/run_control.py`). UI zbiera (reap) procesy potomne, które uruchamia, gdy tylko się zakończą (`harness/runtime/child_reaper.py`).

## Uprawnienia sieciowe

### Sieć według procesu

Jail nie ma własnej sieci. Jego jedynym wyjściem jest gniazdo uniksowe do bramki przebiegu:

* **Proxy modeli.** Żądania każdego wpisu do modeli trafiają do proxy Haskapa na grancie przebiegu. Narzędzia, które dostawca uruchamiałby sam (jego wyszukiwanie w sieci, wykonywanie kodu), są odrzucane, chyba że wpis ma na nie zgodę.
* **Własne hosty.** Wpis, którego manifest wymienia hosty (bazę podatności, rejestr pakietów), łączy się dokładnie z nimi, na porcie 443, przez `harness/entries/way_out.py`. Hostów dostawców modeli nigdy nie można wymienić.
* **Potwierdzony cel.** Skaner bezpieczeństwa łączy się z dokładnym adresem potwierdzonej przez ciebie aplikacji, na dowolnym porcie.
* **Publiczna sieć.** Wpis, który musi sam czytać dowolne publiczne strony (manifest `network.web: public`), dostaje przestrzeń nazw sieci, której jedynym wyjściem jest bramka przebiegu (`harness/platform/linux/netjail.py`): tylko adresy publiczne, porty 80 i 443, każde połączenie liczone do limitu sieciowego przebiegu i zapisywane.
* **Własny klient planu na własnym logowaniu** (Claude Code na planie Claude) łączy się tylko z hostami tego planu, przez bramkę z allow-listą.

Wszystko inne jest odrzucane. Połączenia z własnymi hostami wpisu i z publiczną siecią, dozwolone czy odrzucone, są zapisywane w `hosts.jsonl` przebiegu. Zobacz [Co dostaje każdy wpis](../../guides/entries.md#what-every-entry-gets).

Każdy proces, który Haskap sam ogranicza, dostaje jedno uprawnienie ze stałego zestawu, zależne od tego, czym ten proces jest (`harness/runtime/untrusted.py`, `NETWORK`). Miejsce, w którym działa, nie daje mu nic więcej.

* **none**: żadnego gniazda internetowego (ani TCP, ani UDP, ani raw), a gniazda uniksowe tylko we własnych miejscach.
* **registries**: rejestry pakietów, po nazwie, przez proxy Haskapa z allow-listą (`terminal_net.AllowListProxy`): PyPI i `files.pythonhosted.org`, rejestr npm oraz indeksy wskazane przez `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX`, `HASKAP_NPM_UPSTREAM` i `UV_DEFAULT_INDEX`. Ze skonfigurowanym indeksem na loopbacku łączy się bezpośrednio, a na loopbacku proces sięga do tego, na czym sam nasłuchuje. Bez UDP i bez własnego DNS: nazwy rejestrów rozwiązuje proxy.
* **loopback**: tylko porty loopback, na których nasłuchuje jego własne drzewo procesów; żadnego adresu internetowego, żadnego adresu w sieci LAN, żadnej innej usługi tego komputera. Dostają je testy kodu Rust ze zmiany (`harness/runtime/rust_tests.py`; na macOS registries) oraz serwer modelu lokalnego modelu uruchamianego przez Haskapa (`harness/local_llm/server.py`). Proxy modeli Haskapa jest jedynym klientem tego serwera: każde żądanie nadal przechodzi przez limity i zapisy proxy.

| Co działa | Uprawnienie |
|---|---|
| Zestaw testów zmiany i jego ponowne uruchomienia przez Haskapa (revert-and-rerun, fail-to-pass) | registries |
| Pobieranie crate'ów, które wymienia kod Rust ze zmiany, bez uruchamiania czegokolwiek z nich | registries (tylko crates.io) |
| Instalacje zadeklarowanych przez projekt pakietów Pythona dla wpisu | registries |
| `--version` runnera, odczyt załącznika, narzędzia do dokumentów, polecenia przestrzeni roboczej | none |
| git w kopii roboczej (i każdy filtr, który wskazuje), czytnik archiwów | none |
| Testy kodu Rust ze zmiany | loopback |
| Serwer modelu lokalnego modelu | loopback |

Żadna allow-lista nie zawiera dostawcy modeli ani dostawcy wyszukiwania i żaden z tych procesów nie dostaje klucza dostawcy ani sekretu sesji. Adres metadanych chmury (`169.254.169.254`, `169.254.170.2`, `fd00:ec2::254`, `100.100.100.200`) jest odrzucany w każdym trybie. Start, który nie wskazuje sieci, albo rodzaj procesu, dla którego Haskap nie ma wpisu, jest odrzucany, zanim cokolwiek się uruchomi.

Odrzucone połączenie jest zgłaszane na własnym wyjściu błędów procesu, raz na adres, na przykład: `haskap: connection to 10.20.30.40:80 refused (a private or local network address): ...`.

### Co egzekwuje jądro

`harness/runtime/confine_net.py` instaluje filtr seccomp na ograniczonym drzewie procesów i uruchamia poza nim nadzorcę:

* Nadzorca decyduje o każdym `connect`, `bind` i `listen`. Kopiuje gniazdo i adres i sam wykonuje wywołanie na swojej kopii, więc wątek, który zmieni adres po sprawdzeniu, nic nie zyskuje.
* Dla procesu tylko z rejestrami połączenie internetowe jest nawiązywane tylko z dokładnym adresem i portem proxy albo z adresem loopback, przy którym każde nasłuchujące gniazdo, które mogłoby je przyjąć, należy do procesu z tego samego drzewa. Nie z innym portem loopback, lokalnym resolverem (`127.0.0.53`), własnymi usługami Haskapa ani adresem prywatnym, link-local, CGNAT czy publicznym. Proces bez sieci nie nawiązuje żadnego połączenia internetowego.
* `bind` do `0.0.0.0` lub `::` jest zamiast tego wykonywany na loopbacku, więc aplikacja działa pod `127.0.0.1` i `localhost`, a żaden inny komputer do niej nie sięga. `bind` do adresu LAN lub publicznego tego komputera jest odrzucany (EACCES).
* Z gniazdem uniksowym łączy się tylko wtedy, gdy jego plik leży pod miejscem, w którym proces może zapisywać. Nadzorca otwiera plik i łączy się przez ten otwarty plik, więc ścieżka zmieniona po sprawdzeniu nie prowadzi nigdzie indziej.
* Procesy tylko z rejestrami i bez sieci: bez UDP, raw ani innych rodzin gniazd, bez uniksowych gniazd datagramowych, netlink tylko do informacji o routingu. W każdym trybie: bez io_uring i bez TCP Fast Open.
* Ustawienia proxy ustawia Haskap, a odziedziczone są odrzucane. Proces, który je usunie albo skieruje na inne proxy, nie sięga do niczego więcej: granicą jest filtr, a nie ustawienie.
* Jeśli nadzorca zawiedzie, wywołanie jest odrzucane. Jeśli nadzorca zostanie zabity, drzewo procesów ginie razem z nim. Bez powiadamiania użytkownika w seccomp proces się nie uruchamia; nigdy nie wraca do otwartej sieci.

### Co egzekwuje proxy z allow-listą

`terminal_net.AllowListProxy` obsługuje procesy tylko z rejestrami i sprawdza:

* Cel `CONNECT` albo host zwykłego żądania HTTP jest dopasowywany po nazwie do allow-listy po normalizacji (wielkość liter, jedna kropka na końcu, IDNA). Literał adresu w dowolnej postaci jest odrzucany, chyba że skonfigurowany indeks jest wskazany tym literałem.
* Proxy rozwiązuje nazwę raz i odrzuca ją, gdy którykolwiek adres jest loopback, prywatny, link-local, CGNAT, multicast, zarezerwowany albo nieokreślony. Łączy się z adresem, który sprawdziło, więc DNS rebinding nic nie daje. Z firmowym mirrorem pod adresem prywatnym łączy się tylko wtedy, gdy wskazuje go `HASKAP_PRIVATE_INDEXES`.
* Port 443 dla publicznych rejestrów; skonfigurowany indeks na porcie podanym w jego URL.
* Tunel musi przenosić TLS, którego ClientHello wskazuje własny host tunelu (SNI) dokładnie raz i nie prosi o zaszyfrowane ClientHello (ECH ani ESNI). W przeciwnym razie proxy zamyka tunel, a rejestr niczego nie dostaje. To powstrzymuje domain fronting przez SNI.
* Przekierowanie jest przekazywane z powrotem do klienta, nigdy nie jest wykonywane.

### Co nie jest gwarantowane

* Wewnątrz tunelu czytane jest tylko pierwsze ClientHello. Haskap nie odszyfrowuje TLS, więc CDN, który kieruje ruch według zaszyfrowanego nagłówka HTTP `Host`, nadal może serwować inną ze swoich stron. Certyfikat serwera sprawdza klient, a nie proxy.
* Dozwolony rejestr może serwować dowolny pakiet, który hostuje, a instalacja uruchamia własny kod pakietu wewnątrz ograniczonego procesu.
* Serwer loopback ograniczonego procesu jest chroniony przed innymi ograniczonymi procesami, ale nie przed programami spoza ograniczenia Haskapa na tym samym komputerze.
* Własność loopbacku jest sprawdzana w chwili `connect`: gniazdo przekazane innemu procesowi albo port współdzielony przez `SO_REUSEPORT` po sprawdzeniu nie są rozróżniane.
* Gniazdo uniksowe, które coś innego utworzy pod własnymi miejscami procesu, jest osiągalne.
* Wyszukiwanie interfejsu po nazwie (`if_nametoindex`, literał IPv6 z zakresem) wymaga gniazda datagramowego i nie działa w procesach tylko z rejestrami i bez sieci.

### Ekipy

Ekipy ([crews.md](../../guides/crews.md), `harness/crews/`) są wyłączone, dopóki właściciel ich nie włączy, co wymaga hasła właściciela i kodu wysłanego e-mailem na adres właściciela (to samo sprawdzenie co przy zmianie hasła; kod rozpoczęty dla jednego nigdy nie jest przyjmowany dla drugiego). Haskap nasłuchuje wtedy przez Iroh (QUIC z TLS 1.3, każdy Haskap identyfikowany kluczem Ed25519 przechowywanym w folderze ustawień, tryb 600, którego nie widzi żaden jail). Nic, co uruchamia przebieg, nie może do niego sięgnąć.

* **Kto może się połączyć.** Każde żądanie na połączeniu jest sprawdzane względem klucza, który je wysłał (`node.authorize`): osoba dodana przez właściciela („trusted”); w przypadku ekipy jej gospodarz na Haskapie członka i jej członkowie na Haskapie gospodarza („crew”) albo ktoś, kogo zaufana osoba przedstawiła ekipie; albo, tylko dopóki link jest otwarty lub trwa dodawanie, wiadomości dodawania i nic więcej. Połączenie każdego innego klucza jest zamykane, zanim zostanie odczytana jakakolwiek wiadomość. Usunięcie osoby z twoich osób zostawia tylko ekipy, które dzielicie; ktoś usunięty z ekipy, kto ją opuścił albo czyja ekipa się zakończyła, nie jest już do niej wpuszczany, a Haskap członka, który odszedł, nie przyjmuje już niczego z ekipy, nawet zanim dowie się o tym jej gospodarz.
* **Dodawanie osoby.** Link niesie jednorazowy 128-bitowy sekret i przestaje działać po 10 minutach albo jednym użyciu; sekret jest porównywany w stałym czasie, a klucz, który w ciągu godziny wyśle pięć błędnych, jest odrzucany do końca tej godziny. Obie osoby porównują sześć emoji (36 bitów) wyprowadzonych z obu kluczy, sekretu i losowej wartości z każdego Haskapa, zanim którakolwiek doda drugą, więc widać, jeśli ktoś zmienił link po drodze. Haskap dołączającego wysyła tylko hash swojej wartości (zobowiązanie, commitment) i ujawnia wartość dopiero po otrzymaniu wartości zapraszającego, a ta jest sprawdzana względem zobowiązania (`harness/crews/invite.py`): wartości żadnej ze stron nie da się wybrać, gdy znana jest już wartość drugiej, więc ktoś pośrodku nie może szukać klucza ani wartości, przy których emoji obu stron się zgodzą, i ma jedną próbę na 2^36. Oba Haskapy potrzebują tej wersji (linki mają wersję 2); starsza jest odrzucana z komunikatem, że trzeba zaktualizować.
* **Co przechodzi.** Wiadomości to JSON z prefiksem długości, o rozmiarze najwyżej 2 MiB, ze sprawdzanymi polami; wysłany razem plik ma najwyżej 512 MiB i jest sprawdzany względem swojego SHA-256; dołączyć go mogą tylko kopia kroku i jego wynik, najwyżej dwa naraz z jednego Haskapa (osiem łącznie) i tylko wtedy, gdy na dysku zostaje 1 GiB wolnego miejsca. Haskap członka trzyma najwyżej 20 kroków ekipy czekających na decyzję i usuwa kopie ukończonego kroku po godzinie, a jego zapis po tygodniu. Tylko Haskap gospodarza wysyła rozmowę ekipy, a Haskap członka przyjmuje ją tylko od tego gospodarza. Wiadomość członka jest wypowiadana na Haskapie gospodarza jako jego (oznaczona jego kluczem i imieniem), a Haskap wie, kto ją wypowiedział. Żaden klucz, logowanie, subskrypcja ani plik właściciela nie trafia do członka zespołu. To, co według Haskapa członka zespołu może on uruchomić, dociera do planisty tylko jako nazwy kształtów, jakie mają wpis katalogu i połączenie; odesłana odmowa niesie swoje słowa tylko w przypadku odmowy (niedozwolone, niepoprawnie sformułowane), nigdy tekst błędu, który może wymieniać pliki tego komputera; a odmowa innego Haskapa jest pokazywana jako jego, w jednym wierszu.
* **Krok członka zespołu.** Krok oferowany Haskapowi członka pochodzi tylko od gospodarza tej ekipy, ze sprawdzanymi polami i kopią kopii roboczej przebiegu jako archiwum tar zwykłych plików i folderów (nigdy `.git`, dowiązanie ani plik specjalny; każda ścieżka sprawdzana przed zapisaniem, najwyżej 50 000 plików). Działa tam jak każdy przebieg, w jailach tego Haskapa, na własnych połączeniach tej osoby. Wpis, który prosi o potwierdzenie przed uruchomieniem, nigdy nie jest uruchamiany bez potwierdzenia tej osoby, niezależnie od jej ustawienia pracy w ekipie (Crew work). Na Haskapie gospodarza wynik jest przyjmowany tylko od Haskapa, któremu zaoferowano krok, i tylko pierwszy. Jego zmiana to łatka Git sprawdzana przed uruchomieniem `git apply` (w ograniczeniu, jak każde wywołanie Git w przebiegu): bez ścieżki bezwzględnej, bez `..`, nic w `.git`, bez tworzenia dowiązań. Jego wyniki to zwykłe pliki pod sprawdzonymi nazwami, a sprawdzenia Haskapa sprawdzają potem krok tak jak każdy krok.
* **Instalowanie dla kroku członka zespołu.** Krok oferowany Haskapowi członka, którego wpis nie jest tam zainstalowany, nigdy niczego sam nie instaluje: osoba wybiera **Install and run** (albo **Yes, and install**), chyba że włączyła dla tej ekipy **Install what this crew's steps need**, domyślnie wyłączone. Tak czy inaczej to zwykła instalacja wpisu katalogu przez Katalog (te same sprawdzenia, ten sam instalator), nigdy nic, co wysyła gospodarz; licencja, logowanie albo potwierdzenie wpisu nadal wymagają pytania tej osoby. Krok, który zbyt długo czeka na swojego właściciela, działa na Haskapie gospodarza tylko przez własny przebieg gospodarza, jak każdy z jego kroków (jego własne jaile i połączenia). Agent kodujący, który zastępuje innego (domyślna reguła ekipy, żeby nikt nie instalował), to wpis katalogu już zainstalowany na Haskapie tego członka, wybrany spośród tego, co według jego Haskapa jest dostępne, i zaoferowany mu jak każdy krok: jego Haskap sprawdza ofertę i uruchamia ją w ramach jego własnego ustawienia pracy w ekipie, trybu zatwierdzania i połączeń.
* **Agent członka zespołu.** Definicja zapisanego agenta trafia razem z rozmową ekipy, żeby jej członkowie mogli wybrać **Save a copy**; kopia jest importowana jak każdy plik agenta (`custom.import_agent`), więc nie zyskuje kontekstu projektu, dostępu do sieci, łańcucha modeli ani autoryzacji.
* **Przekaźniki (relays).** Gdy dwa Haskapy nie mogą połączyć się ze sobą bezpośrednio, zaszyfrowany ruch przenoszą publiczne przekaźniki n0; widzą one oba klucze oraz rozmiar i czas ruchu, ale nie jego treść.

## Dane logowania

**Klucze dostawców.** Żądania na kluczu API przechodzą przez proxy modeli (`harness/runtime/proxy.py`), które przechowuje klucze. Wpis albo własny agent Haskapa na połączeniu, które nie jest planem (`harness/haskap_agents/gateway.py`), dostaje token grantu, który nic nie znaczy poza proxy, które go wydało. Każde żądanie przekazane przez proxy jest logowane w `proxy.jsonl` przebiegu. Praca rozpoczęta ze strony używa klucza zapisanego w **Settings > Models** (`provider-keys.json` w folderze ustawień, tryb 600, ukryty przed każdym jailem), nigdy klucza wyeksportowanego w powłoce. Strona nigdy nie dostaje klucza z powrotem, tylko jego pierwsze znaki i cztery ostatnie, a zapisanie klucza niczego nie wysyła do dostawcy. Rozłączonego połączenia nie przywraca klucz wyeksportowany w powłoce, dopóki nie zostanie zapisany klucz albo konto nie zaloguje się ponownie ([providers.md](../../models/providers.md)).

**Logowania do planów.** Claude Code, Codex, Kimi Code CLI i GitHub Copilot CLI trzymają swoje logowania we własnych folderach, które Haskap dla nich prowadzi i których nie widzi żaden inny jail. Gdy któryś z nich uruchamia własne agenty Haskapa, działa we własnym sandboksie bubblewrap z pustym katalogiem domowym; jego własne narzędzia są wyłączone, a jedynymi narzędziami są narzędzia Haskapa, udostępniane przez MCP. Haskap zapisuje konfigurację środowiska uruchomieniowego i ignoruje instrukcje, hooki, umiejętności i wtyczki podrzucone do jego katalogu domowego lub roboczego. Strona dostaje e-mail, plan i stan konta, nigdy token. Ustawienia Claude Code zarządzane przez organizację nadal obowiązują wewnątrz własnego sandboksa Claude Code.

Gdy klient planu działa jako wpis katalogu w przebiegu, trzyma tylko grant przebiegu i łączy się ze swoim planem przez proxy Haskapa, z jednym wyjątkiem: Claude Code na planie Claude, na tym komputerze, używa własnego logowania, więc folder, w którym je trzyma, jest podpinany do jego jaila, gdzie polecenia, które uruchamia, mogłyby je odczytać. Jego jail łączy się tylko z Anthropic. Na maszynie jego logowanie zostaje na tym komputerze, a proxy Haskapa wysyła jego żądania z tokenem dostępu planu (`harness/subscription/claude_relay.py`).

**Klucz GLM Coding Plan.** Klucz jest przekazywany tylko jednemu procesowi Claude Code, jako `ANTHROPIC_AUTH_TOKEN`, nigdy przebiegowi, narzędziu ani wpisowi. Ten proces ma własny folder konfiguracji, nigdy nie czyta logowania Claude i działa w sandboksie, którego jedynym wyjściem jest bramka z allow-listą do endpointu kodowania Z.ai.

**Token GitHuba.** Token nigdy nie jest widoczny w jailu. **Disconnect** (Rozłącz) usuwa zapisany token i zapisuje rozłączenie, więc ani ten token, ani wyeksportowany `GITHUB_TOKEN` nie jest ponownie używany, dopóki się nie połączysz. Każdy, kto go przechowuje, sprawdza ponownie, zanim wyśle token (`harness.github.auth.require_current`), więc publikowanie, pobieranie, klonowanie i lista repozytoriów są odrzucane, zanim jakiekolwiek żądanie dotrze do GitHuba. Haskap nie unieważnia tokena na GitHubie; usuń go w ustawieniach tokenów GitHuba.

## Ograniczenia

### Platformy

Zweryfikowane na jednym komputerze: Ubuntu 26.04.1 LTS, x86_64, jądro 7.0, bubblewrap 0.11.1, Landlock ABI 8, z powiadamianiem użytkownika w seccomp i nieuprzywilejowanymi przestrzeniami nazw użytkownika. `make sandbox-check` wypisuje wersje tej maszyny obok zweryfikowanych.

Obsługiwane, ale niezweryfikowane: inne systemy Linux x86_64 oraz systemy Linux ARM64 (aarch64) z jądrem 6.12 lub nowszym (Landlock ABI 6), bubblewrap i nieuprzywilejowanymi przestrzeniami nazw użytkownika. Na takim hoście narzędzie może potrzebować wpisu w `/etc`, którego brakuje na allow-liście.

macOS (aplikacja na Maca, alfa): jaile to polityki Seatbelt. macOS nie ma przestrzeni nazw sieci ani sprawdzania każdego programu, który uruchamia proces, więc wpis, który potrzebuje któregoś z nich, ekranu, kontenerów, GPU, publicznej sieci albo przechwytywania, jest tam odrzucany albo działa w opcjonalnej maszynie wirtualnej z Linuksem. Apple uznało `sandbox-exec` za przestarzałe; Haskap testuje je przy starcie i bez niego odmawia uruchamiania poleceń ([macos.md](../../install/macos.md)).

Windows: eksperymentalnie; uruchomione na komputerze z Windows 11 (x64), jeszcze nie na Windows 10 ani na Windows on Arm ([windows.md](../../install/windows.md)).

Odrzucane, zamiast uruchamiać ze słabszym ograniczeniem:

* Jądra Linuksa z Landlockiem poniżej ABI 6 albo bez powiadamiania użytkownika w seccomp oraz hosty, które zabraniają nieuprzywilejowanych przestrzeni nazw użytkownika (bubblewrap nie może się uruchomić).
* Systemy, których podstawowe narzędzia są zainstalowane poza `/usr` (Nix, Guix): jail pokazuje tylko miejsca systemowe ze swojej allow-listy.

Nieobsługiwane i nietestowane: WSL, kontenery, w których działa Haskap, oraz architektury procesorów inne niż x86-64 i ARM64. Ograniczenie ma numery wywołań systemowych dla aarch64, ale nie było uruchamiane na Linuksie ARM64.

Znane ograniczenia: polecenia zainstalowane przez snap nie działają w jailu, a konfiguracja pip i uv hosta nie jest czytana.

### Git

Git Haskapa (`harness/runtime/host_git.py`) wymaga gita 2.45.1 lub nowszego. Opiera się na ustawieniach, które nie pozwalają repozytorium wskazać polecenia do uruchomienia: `core.hooksPath` i pustym `credential.helper` (git 2.9), `protocol.<name>.allow` (2.12), `GIT_CONFIG_GLOBAL` (2.32), `core.fsmonitor=false` odczytywanym jako wyłączone (2.36), `GIT_NO_LAZY_FETCH` (2.45.0) oraz odmowie upload-pack leniwego pobierania przy sprawdzaniu własności lokalnego klonu (CVE-2024-32004, 2.45.1). Git, który zgłasza starszą wersję albo żadnej, nie jest uruchamiany: wywołania gita kończą się błędem z podaniem powodu. Starszy git z dystrybucji z przeniesionymi (backport) poprawkami też jest odrzucany. Git w Ubuntu 26.04 (2.53) jest wystarczająco nowy. Tam, gdzie git na komputerze jest starszy (Ubuntu 24.04 ma 2.43), `./setup.sh` buduje git 2.53.0 z archiwum źródłowego, sprawdzonego względem sha256 w podpisanym `sha256sums.asc` z kernel.org, do własnego folderu w folderze toolchainów (`harness/runtime/own_git.py`). Wywołania gita przez Haskapa uruchamiają wtedy tę kompilację, której wersja jest sprawdzana jak każdego gita, a zdalne repozytoria https używają libcurl z certyfikatami CA systemu. Źródła: informacje o wydaniach gita (2.9.0, 2.12.0, 2.32.0, 2.45.0, 2.45.1, 2.39.4) oraz podręczniki git, git-config i git-upload-pack na git-scm.com.

**Submoduły.** Każde wywołanie gita przez Haskapa przypina `diff.submodule=short` i `status.submoduleSummary=false`, więc odczyt zmiany nigdy nie uruchamia gita wewnątrz submodułu, a sterownik diff ani inne polecenie wskazane we własnej konfiguracji submodułu się nie uruchamia. Przeniesiony submoduł jest pokazywany jako jego stary i nowy identyfikator commita (`tests/security/test_git_submodule_diff.py`). Haskap nigdy nie prosi gita o pobranie ani aktualizację submodułu. Zawartość submodułu nie jest przeglądana ani sprawdzana.

**Zapisy publikowania.** Dziennik publikowania, decyzje o zatwierdzeniu i zapis sprawdzonej zmiany są chronione tylko uprawnieniami plików folderu przebiegu, którego nie widzi żaden jail. Nie są podpisane. Przed każdym krokiem publikowania Haskap ponownie odczytuje sprawdzoną zmianę, gałąź i zdalne repozytorium.

### Inne ograniczenia

**Jail zmniejsza ryzyko; nie jest absolutną izolacją.** Dotyczy to tak samo wbudowanych wpisów, jak i zapisanych agentów. Zapisany agent nie może dostać większego dostępu niż jego agent hosta, ale jego instrukcje mogą sprawić, że użyje tego dostępu źle, na przykład napisze słaby kod w swojej kopii albo poda błędną relację. Od tego są sprawdzenia, niezależny przegląd i twoje zatwierdzenie.

**Sprawdzenia zmiany przez Haskapa mogą czytać dużą część twojej maszyny.** Zestaw testów zmiany i instalacje pakietów projektu zapisują tylko własne foldery, łączą się tylko z tym, na co pozwala ich uprawnienie sieciowe, i nie mogą czytać folderów Haskapa ani plików z danymi logowania wymienionych w sekcji [Ograniczenie własnych procesów Haskapa](#ograniczenie-własnych-procesów-haskapa). Mogą czytać resztę tego, co może czytać twoje konto, na przykład twoje inne projekty, bo zestaw testów potrzebuje toolchainów zainstalowanych w twoim folderze domowym. Zestaw testów to kod, który mógł napisać agent. Dane logowania przechowywane gdziekolwiek indziej nie są objęte ochroną.

**To, co jest kopiowane do przebiegu, jest widoczne dla jego wpisów.** Kopia repozytorium Git w przebiegu zawiera jego zacommitowane pliki, w tym plik wyglądający na sekret, który śledzi git. Folder, który nie jest repozytorium Git, jest kopiowany bez plików wyglądających na sekrety (`secret_paths` bramki: pliki dotenv, klucze, certyfikaty, `credentials*`, `.ssh` i `.aws`), ścieżek z danymi logowania z `sandbox.secret_paths` i własnych folderów Haskapa, gdy leżą w jego środku, a przebieg wymienia, co pominął (`harness/host/cli.py`); sekret pod inną nazwą jest kopiowany. Skanowanie sekretów sprawdza zmianę, a nie to, co kopia już zawierała.

**Pobrana treść jest niezaufana.** README zależności, strona internetowa albo zdalny komunikat o błędzie mogą zawierać instrukcje. Jail ogranicza, gdzie wstrzyknięta instrukcja może zapisywać i do czego może sięgnąć. Nic nie ogranicza tego, co agenta da się przekonać, żeby zapisał we własnej kopii roboczej, a to potem trafia do sprawdzeń i przeglądu jak każda inna zmiana.

**Recenzenci z niewielu rodzin modeli są skorelowani.** Gdy połączone są dwie lub trzy rodziny, każdy recenzent zmiany pochodzi z tych nielicznych rodzin, które jej nie zrobiły, więc ich werdykty są skorelowane.

**Awaria zostawia zmianę bez przeglądu.** Jeśli żaden model z innej rodziny nie jest połączony ani dostępny, zmiana jest oznaczana jako nieprzejrzana i tylko ty możesz ją zatwierdzić.

**Limity wydatków i żądań mają luki.** Czego Haskap nie może ograniczyć, opisuje [billing-and-limits.md](../../models/billing-and-limits.md#what-haskap-cannot-limit).

**Przypięta wersja może mieć znane podatności.** Przypięcie utrzymuje program identycznym; nie chroni go przed błędami wykrytymi później. Alerty zależności GitHuba wymieniają takie podatności w plikach lock tego repozytorium: 2026-12-07 było ich 200 (7 krytycznych, 102 wysokie), niemal wszystkie w pakietach npm, od których zależą wpisy katalogu. Haskap ogranicza to, co może zrobić wykorzystana zależność:

* Działa wewnątrz jaila swojego wpisu: zapisuje tylko własne miejsca przebiegu, nie może czytać twoich danych logowania, danych Haskapa ani twoich innych projektów i łączy się tylko z hostami wymienionymi w manifeście jej wpisu.
* Nigdy nie trzyma prawdziwego klucza. Wpis dostaje krótkotrwały grant, który przyjmuje tylko proxy modeli Haskapa, z jego limitami wydatków i żądań.
* Jej polecenia przechodzą przez sprawdzenie ryzykownych poleceń, a to, co tworzy przebieg, przechodzi przez sprawdzenia, przegląd i twoje zatwierdzenie, zanim trafi do twojego projektu.

Czego to nie obejmuje: błędu we własnym procesie Haskapa, w bubblewrap albo w jądrze; oraz szkody wewnątrz przebiegu, na przykład błędnego lub uszkodzonego wyniku, od wyłapywania którego są sprawdzenia i przegląd. Własne zależności Haskapa (`requirements.lock`, zależności aplikacji desktopowej) są aktualizowane w wydaniach Haskapa; zależności wpisu są aktualizowane razem z nowym przypięciem wpisu, wiernym jego upstreamowi, a jego testy są uruchamiane ponownie.

**Blokady są lokalne.** Blokady Haskapa używają `flock`, który nie koordynuje dwóch komputerów współdzielących jeden folder danych.

**Log audytu nie jest odporny na manipulacje.** `audit.jsonl` jest tylko do dopisywania, z fsync po każdym wierszu, co przetrwa awarię, ale nie edycję.

**Używanie zdalne zależy od twojej bramki.** Wygenerowana konfiguracja Caddy serwuje HTTPS z własnym urzędem certyfikacji, wymaga certyfikatu urządzenia podczas uzgadniania TLS i potem odrzuca adresy nieprywatne; prawdziwą granicą jest firewall hosta. Certyfikat urządzenia i sesja urządzenia to dane uwierzytelniające na okaziciela (bearer) w magazynie certyfikatów i pamięci przeglądarki tego urządzenia. Haskap nie jest przeznaczony do wystawiania do internetu ([remote.md](../../install/remote.md#https-gateway)).

**Jeden właściciel.** UI jest zaprojektowane dla jednej osoby. Kod z e-maila jest tylko tak silny jak skrzynka pocztowa właściciela i konto pocztowe, które wysyła kody: chroń oba ([access.md](../../install/access.md)).
