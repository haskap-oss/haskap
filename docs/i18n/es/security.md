# Modelo de seguridad

[English](../../reference/security.md) · [简体中文](../zh-CN/security.md) · **Español** · [हिन्दी](../hi/security.md) · [Português (Brasil)](../pt-BR/security.md) · [Français](../fr/security.md) · [日本語](../ja/security.md) · [한국어](../ko/security.md) · [Deutsch](../de/security.md) · [עברית](../he/security.md) · [العربية](../ar/security.md) · [Bahasa Indonesia](../id/security.md) · [Русский](../ru/security.md) · [Türkçe](../tr/security.md) · [Tiếng Việt](../vi/security.md) · [Polski](../pl/security.md)

Esta es una traducción del [documento original en inglés](../../reference/security.md); si difieren, prevalece la versión en inglés.

Esta página explica qué aplica Haskap, cómo lo hace y contra qué no protege.
El código es la autoridad: donde esta página y el código no coincidan, el
código tiene razón. Qué se verificó, y hasta dónde, está en
[capabilities.md](../../reference/capabilities.md).

## Qué se aplica

**Tu repositorio cambia solo mediante pasos que tú apruebas.** Una ejecución
trabaja en su propia copia de tu repositorio, hecha en la carpeta de la
ejecución (`harness/host/cli.py`): un clon de su estado con commit, o una copia
de una carpeta que no es un repositorio Git. Tu árbol de trabajo, tu índice y
la rama que tienes activa nunca se escriben. Un cambio de código solo puede
aprobarse cuando las comprobaciones de Haskap sobre ese cambio exacto pasaron
y nada en la copia cambió desde entonces (`harness/host/apply.py`). Un cambio
aprobado se convierte en una rama `haskap/<run>` en tu repositorio, que
contiene el commit comprobado. Para un proyecto en GitHub, **Approve**
(aprobar) también hace push de esa rama y abre una pull request, salvo que
**When you approve, open a pull request** esté desactivado; **Merge**
(fusionar) es un paso aparte. Haskap nunca hace force-push, nunca usa la rama
predeterminada como rama head, actualiza una rama existente solo por
fast-forward (una ronda de seguimiento en la misma pull request) y fusiona solo
cuando GitHub informa de que se cumplen todas las condiciones previas de la
fusión, solo mientras el head de la pull request siga siendo el commit
aprobado, y sin que un administrador se salte las reglas
(`harness/host/publish.py`). La única
excepción a una pulsación por paso es una petición permanente que hiciste en
la conversación, como "fusiónala cuando esté en verde": Haskap entonces
fusiona en cuanto se cumplen esas condiciones previas
(`harness/ui/run_finish.py`). Consulta
[Publicación](../../guides/workflows.md#publishing).

**Tu modo de aprobación nunca lo aprueba todo.** El modo (**Ask**, **Checks
pass** o **Full auto**) decide cuándo te pregunta Haskap
(`harness/runtime/approval_settings.py`). Sea cual sea el modo, Haskap te
pregunta por una ejecución cuyas entradas pueden actuar en el mundo real
(nivel de riesgo R3), por un cambio que ningún modelo de otra familia revisó y
por un cambio en un proyecto con un origin de GitHub. La aprobación nunca
sustituye a una comprobación: un cambio cuyas comprobaciones no pasaron no
puede aplicarse.

**La instalación está fijada.** `./setup.sh` comprueba el uv que descarga
contra un sha256 fijado, instala los paquetes de Python desde
`requirements.lock` comprobando cada paquete contra su hash, e instala cada
runtime (Node, Codex, Kimi Code CLI, Claude Code, GitHub Copilot CLI) y
cada entrada del catálogo solo después de comprobar los digests de
`config/toolchains.yaml`. Google Chrome viene del repositorio apt de Google,
cuya clave de firma está fijada por su huella digital. Setup usa sudo solo
para los paquetes del sistema y para la configuración inicial de Incus, que se
hace una sola vez.

**Por qué cada programa está fijado y nunca se actualiza solo.** Cada entrada del catálogo está fijada a un commit exacto de su proyecto original (comprobado por el hash de su árbol), cada una de sus dependencias a una versión y un hash exactos (sus lockfiles) y cada entorno de ejecución a sus digests. Tres razones:

* Lo que se ejecuta es exactamente lo que se comprobó. Una versión comprometida, un paquete secuestrado o una descarga alterada no pueden llegar a tu ordenador mediante una actualización, porque no se instala nada cuyo hash no coincida con el fijado.
* Los controles de Haskap están escritos para esa versión exacta. El adaptador de una entrada conoce sus opciones, su configuración, los hosts a los que llega, las herramientas que ofrece y los hooks con los que Haskap revisa sus comandos. Una versión nueva puede renombrar una opción, llegar a un host nuevo, añadir una herramienta, cambiar el formato de un hook o traer una autoactualización o telemetría. Su jail, su lista de permitidos y sus comprobaciones dejarían de corresponderle: algunas funciones dejarían de funcionar y algo nuevo podría quedar sin revisar.
* Funciona igual en todas partes. La misma entrada instala los mismos archivos en cada ordenador, así que lo que se probó es lo que ejecutas.

Por eso Haskap desactiva la autoactualización propia de cada entrada (el `typst update` de Typst, el actualizador del plugin de Godot AI, la comprobación de actualizaciones de un script de instalación), y una versión nueva del proyecto original te llega como un nuevo pin en una versión de Haskap: su adaptador se revisa contra ella, se registran sus digests y se vuelven a ejecutar sus pruebas. Contra qué no protege un pin está en [Otras limitaciones](#otras-limitaciones).

**Cada agente y cada entrada del catálogo se ejecutan en una jaula.** Cada
entrada del catálogo, cada turno de un agente anfitrión (Claude Code, Codex y
los demás), cada turno de un agente guardado y cada agente extraído de una
entrada se ejecutan en una jaula propia, iniciada por el intermediario de
entradas de la ejecución (`harness/entries/broker.py`,
`harness/runtime/jail.py`). En Linux la jaula es bubblewrap; en macOS, una
política Seatbelt que deniega por defecto; en Windows (experimental),
un AppContainer dentro de un job object. Los agentes
propios de Haskap (el planificador y los invitados de una conversación)
ejecutan el cliente de su plan en un sandbox de bubblewrap propio, solo con
las herramientas de Haskap. Donde no se puede crear una jaula, no se inicia
nada. Consulta [Sandbox](#sandbox).

**Las entradas del catálogo se ejecutan bajo los mismos controles.** Cada
entrada del catálogo es un proyecto de código abierto fijado y sin modificar.
El intermediario, no la ejecución, decide qué puede leer y escribir su jaula:
la instalación de la entrada, su carpeta de adaptador y los lugares de
escritura propios de la ejecución. Las solicitudes de modelo de la entrada
pasan por el proxy de modelos de Haskap con una concesión que caduca salvo que
se mantenga viva y que se revoca cuando la entrada termina, así que se aplican
los límites de gasto y de solicitudes. Sus comandos pasan por la comprobación
de comandos arriesgados de Haskap (`harness/entries/risk_service.py`), que
falla cerrada; una entrada sin hook para ella se comprueba en el kernel, en
cada programa que inicia (`harness/runtime/execve_guard.py`; en Linux lo hace un pequeño programa en Rust, `harness/platform/linux/command-check`, como proceso padre de la jaula, sin Python de por medio). Una entrada que
debe llegar a hosts propios obtiene exactamente los hosts que nombra su
manifiesto, a través de una única salida con lista de permitidos
(`harness/entries/way_out.py`); todo lo demás se rechaza y se registra. Un
inicio de sesión, un pago o una compra que el navegador de una entrada está a
punto de hacer detiene la entrada hasta que respondas, sea cual sea el modo de
aprobación (`harness/entries/browser_approval.py`). El cuerpo de la solicitud
se lee según indica su Content-Type, y un cuerpo que no se puede leer cuenta
como un inicio de sesión. Una aprobación cubre el mismo tipo de acción hacia el
mismo origen durante 30 segundos. Consulta
[Lo que recibe cada entrada](../../guides/entries.md#what-every-entry-gets).

**El acceso a la red es un permiso con nombre.** Una jaula no tiene red
propia, solo su única salida. Cada proceso que Haskap inicia por sí mismo
sobre código en el que no confía recibe un permiso de red, decidido por lo que
es el proceso. Consulta [Permisos de red](#permisos-de-red).

**Las claves de los proveedores y el token de GitHub nunca llegan a un
agente.** Las claves de los proveedores se quedan en el proxy de modelos, que
solo da a una entrada un token de concesión; el token de GitHub se queda con la
publicación. Un inicio de sesión de plan es una excepción: Claude Code con el
plan de Claude guarda su propio inicio de sesión en su jaula. Consulta
[Credenciales](#credenciales).

**Los límites de gasto y de solicitudes se aplican en el proxy.** Cada
solicitud con una clave de API pasa por el proxy de modelos de Haskap
(`harness/runtime/proxy.py`), que reserva el peor caso de la solicitud contra
el límite de gasto de la ejecución antes de enviarla y cobra lo que indica la
respuesta. Se puede fijar un tope diario para todo lo enviado con tus claves de
API (`harness/runtime/key_spend_cap.py`), y cada ejecución de una entrada tiene
un límite de solicitudes de modelo (`harness/runtime/request_limit.py`). Una
solicitud que superaría un límite se rechaza sin enviarse. Consulta
[billing-and-limits.md](../../models/billing-and-limits.md).

**Un cambio de código se comprueba antes de poder aprobarse.** El paso de
comprobación de una ejecución hace commit del cambio y lo congela en un
repositorio que es de Haskap, y luego comprueba ese commit congelado
(`harness/host/checks.py`): el conjunto de pruebas sobre sus archivos, la
comprobación de revertir y volver a ejecutar, que confirma que sus pruebas
fallan sin el cambio, las pruebas que la tarea nombra como fallidas antes y
superadas después, un escaneo de secretos, la comprobación de dependencias, las
rutas de la lista de denegación, las rutas protegidas, los límites de tamaño,
la cobertura de revisores y el consenso. Aparte de las revisiones descritas
abajo, las comprobaciones no consultan a ningún modelo. La puerta que decide
(`harness/checks/gate.py`) es código simple que no importa ningún SDK de
modelos ni cliente HTTP (`tests/review_gate/test_gate_is_deterministic.py`).
Cada camino de decisión falla cerrado: un tiempo de espera agotado, un error o
una salida que no se puede analizar es un rechazo.

**La revisión la hace otra familia de modelos, sin saber quién hizo el
cambio.** Hasta dos revisores leen cada uno el cambio en una copia de trabajo
propia y escriben un veredicto. Un revisor nunca es de la familia de ningún
modelo que trabajó en el cambio (`harness/review/families.py`). Se le muestra
el cambio sin los nombres de los modelos y entradas que lo hicieron, y sin los
archivos de la lista de denegación, que se nombran como retenidos
(`harness/review/blind.py`). No ve el veredicto del otro revisor. Cuando no hay
conectado ningún modelo de otra familia, el cambio se marca como no revisado y
solo tú puedes aprobarlo. Los resultados que no son código (un documento, un
informe) también los revisa un modelo de otra familia, y las citas de un
informe se buscan en las fuentes que citan (`harness/host/graph.py`).

**Cada bloqueo cuenta.** El bloqueo de un revisor impide aprobar ese cambio,
sean cuales sean sus pruebas.

**Una ejecución conserva su flujo de trabajo.** Una ejecución guarda el flujo
de trabajo que ejecuta, con su digest, y su modelo, sus límites y sus ajustes
de comprobación (`host/run.json`); una reanudación continúa ese flujo de
trabajo guardado, no una edición posterior de él. Cada bucle de un flujo de
trabajo está acotado, y también el número total de pasos de la ejecución
(`harness/host/workflow.py`).

**Lo que Haskap muestra y recuerda se censura.** El registro que Haskap guarda
de sus propias llamadas a herramientas conserva un breve resumen de los
argumentos de cada llamada, nunca el contenido de un archivo, con las cadenas
con forma de secreto eliminadas (`harness/haskap_agents/activity.py`). El
contexto del proyecto se construye a partir de los registros de las
ejecuciones con la misma censura, y nunca a partir de registros de
solicitudes, claves, concesiones ni del contenido de las salidas
(`harness/context/project_sources.py`). Ambos usan
`harness/record/redaction.py`.

**Los documentos adjuntos son datos.** Un PDF, una imagen o un archivo de
texto adjunto a una conversación lo lee un worker (proceso trabajador)
confinado con Landlock y seccomp, sin red, que solo escribe en su propia
carpeta, con un límite de tiempo y un límite de espacio de direcciones
(`harness/documents/attach_worker.py`). Haskap recibe su texto etiquetado como
material de referencia que no puede cambiar sus instrucciones ni sus permisos.

**Las herramientas de archivos propias de Haskap leen y consultan.** Cada
llamada a `read_document` o `query_data` es un proceso confinado nuevo: sin
red, que solo lee los adjuntos de la conversación y su espacio de trabajo, que
solo escribe en una carpeta temporal propia, con límites de tiempo de CPU,
memoria, tiempo, salida y tamaño de archivo (`harness/documents/confined.py`).
Una base de datos SQLite se abre en solo lectura, y un autorizador rechaza toda
sentencia que escriba, adjunte una base de datos o cargue una extensión. Un
comando en el espacio de trabajo de Haskap pasa primero la comprobación de
comandos arriesgados y luego se ejecuta confinado: solo escribe en el espacio
de trabajo, no tiene red y no puede leer los datos ni la configuración de
Haskap ni tu carpeta personal (`harness/haskap_agents/workspace.py`,
`harness/runtime/confined_driver.py`).

**Los agentes y flujos de trabajo guardados no obtienen más que los
integrados.** El turno de un agente guardado es el turno de un agente
anfitrión en la misma jaula, con los mismos controles. Sus capacidades, leídas
de una lista cerrada y nunca de un texto, solo restringen las herramientas del
agente anfitrión, y sus límites pueden bajar los límites de un paso, nunca
subirlos (`harness/host/saved_agents.py`). Sin **Edit files** trabaja en una
copia propia, no en la de la ejecución. Un agente importado nunca trae
contexto del proyecto ni Web access (`harness/catalog/custom.py`). Un flujo de
trabajo guardado es una lista de pasos: no lleva ninguna autorización, y un
cambio de código que salga de él sigue llegando a tu repositorio solo a través
de las comprobaciones de Haskap y una aprobación. Una importación se comprueba
primero y no escribe nada hasta que eliges **Import**. Consulta
[Agentes personalizados](../../guides/agents.md#custom-agents) y
[Flujos de trabajo personalizados](../../guides/workflows.md#custom-workflows).

**Cada solicitud necesita la sesión del propietario.** Todas las rutas salvo
los pasos de inicio de sesión necesitan la sesión del propietario, por igual en
el equipo de ejecución, a través de un túnel SSH y a través de la pasarela
HTTPS. Una sesión necesita la contraseña del propietario y un código enviado
por correo a la dirección del propietario. Consulta
[access.md](../../install/access.md#signing-in).

**La pasarela solo deja entrar a dispositivos con un certificado.** La
pasarela HTTPS pide a cada navegador un certificado de dispositivo durante el
handshake de TLS y solo acepta uno que haya firmado la autoridad de
certificación propia de Haskap y que siga en la lista de Haskap. Sin uno, el
handshake falla y nada de Haskap responde, ni siquiera la página de inicio de
sesión; el inicio de sesión se sigue aplicando por encima. La clave privada de
la autoridad se queda en la carpeta de configuración de Haskap (modo 0600),
oculta a todos los agentes. La clave de un dispositivo va una sola vez a un
archivo `.p12` protegido por contraseña y no se conserva. Revocar un
certificado tiene efecto de inmediato: Haskap lo rechaza en la siguiente
solicitud, y la pasarela se reinicia con la nueva lista. Consulta
[remote.md](../../install/remote.md#device-certificates).

## Sandbox

### Jaulas

En Linux una jaula es un sandbox de bubblewrap construido por
`harness/runtime/jail.py` y comprobado por `confine_check.jailed` antes de
iniciarse:

* **Sus propios espacios de nombres.** Muere con su proceso padre y tiene una
  sesión y espacios de nombres de PID, IPC y UTS propios, con `/proc`, `/dev`,
  `/tmp` y `/run` nuevos, así que ningún proceso del host (el servidor de la
  UI, el supervisor de la ejecución) es visible en `/proc`.
* **Solo los lugares del sistema que necesita, en solo lectura**
  (`harness/runtime/host_view.py`): `/usr` y los enlaces que hay junto a él, y
  las entradas de `/etc` que leen sus herramientas, cada una listada con su
  motivo. En la jaula de una entrada, `/etc/passwd` y `/etc/group` solo nombran
  a root, a ti y a nobody. No se muestra nada bajo `/opt`, `/srv`, `/mnt`,
  `/media`, `/var` ni el directorio personal de otra persona.
* **Las carpetas que contienen credenciales se ocultan enteras.** Allí donde la
  vista mostraría una, `/root`, `/home`, `/run`, `/etc/ssl/private`, las
  carpetas de claves privadas bajo `/etc/pki`, `/etc/ssh` y las carpetas de
  contenedores, clústeres y credenciales bajo `/etc` y `/var/lib` son una
  carpeta vacía. Un secreto se oculta por la carpeta en la que está, no porque
  su nombre esté en una lista.
* **Tu directorio personal es una carpeta vacía.** Las carpetas de datos y de
  configuración de Haskap no se muestran; solo se montan las rutas que nombra
  el intermediario: la instalación de la entrada, su código fuente fijado y su
  adaptador, y los lugares propios de la ejecución.
* **Sin red propia.** Su única salida es un socket Unix detrás de un
  reenviador (consulta [Red según el proceso](#red-según-el-proceso)). Sin red,
  el resolvedor del host también se oculta.
* **Un entorno que escribe Haskap.** El programa recibe su entorno a través de
  un descriptor de archivo heredado, así que bubblewrap y el reenviador nunca
  llevan un token en el suyo. Ninguna de las variables de tu shell le llega
  salvo que el adaptador las nombre.
* **Sin volcados de memoria (core dumps).** Ningún proceso de la jaula, ni nada
  que Haskap inicie para ella, puede escribir uno, que contendría su memoria y
  sus tokens.
* **Lo que necesita su manifiesto, o nada.** La imagen fijada de un contenedor
  como raíz, los nodos de dispositivo de una GPU, una pantalla propia o un
  navegador se añaden solo a partir del manifiesto
  (`harness/entries/needs.py`). Una necesidad que este equipo no puede cubrir
  hace que se rechace la entrada; nunca se omite.

Los clientes de plan que ejecutan los agentes propios de Haskap
(`harness/subscription/claude_code.py`, `codex_runtime.py` y los demás)
reciben un sandbox de bubblewrap del mismo tipo, con un directorio personal
vacío y su propia carpeta. Un cliente que llama a su proveedor por sí mismo
(Claude Code con el plan de Claude) comparte la red del equipo; sus propias
herramientas están desactivadas, así que el modelo no tiene shell allí.

En macOS la misma jaula es una única política Seatbelt que deniega por
defecto, iniciada por `sandbox-exec` con tu usuario
(`harness/platform/macos/macos_jail.py`); en Windows es un AppContainer propio del
lanzamiento dentro de un job object (`harness/platform/windows/windows_jail.py`).
Ninguno de los dos tiene espacios de nombres, así que lo que bubblewrap hace
colocando cosas se hace nombrándolas, y lo que la plataforma no puede expresar
se rechaza antes de que se inicie nada. Consulta
[macos.md](../../install/macos.md) y [windows.md](../../install/windows.md).

Un paso asignado a una máquina se ejecuta allí en una instancia de Incus
propia, con los mismos controles ([machines.md](../../guides/machines.md)).

**Comprobarlo.** `make sandbox-check` (`harness sandbox-check`) inicia una
sonda en una jaula construida como se construye la jaula de una entrada del
catálogo (`harness/runtime/jail.py`) y muestra, para cada ruta de credenciales
que Haskap mantiene fuera de alcance (`sandbox.secret_paths`: el token de
GitHub, las claves y los inicios de sesión guardados, SSH, git, gh, netrc,
Docker, GnuPG, llaveros) y cada socket de daemon de este equipo, si la jaula
puede alcanzarlo. Luego inicia una sonda a través de cada confinamiento de los
procesos propios de Haskap y comprueba lo que cada una informa de sí misma
(`harness/runtime/confine_check.py`). Cualquier cosa alcanzable, o una sonda
fallida, se informa como no contenida (código de salida 7). También muestra la
plataforma de este equipo junto a la verificada.

### Confinamiento de los procesos propios de Haskap

Haskap confina los procesos que inicia por sí mismo sobre código en el que no
confía, fuera de cualquier jaula, con Landlock y un filtro seccomp
(`harness/runtime/confine.py`): el conjunto de pruebas de un cambio y sus
nuevas ejecuciones (`harness/runtime/testing.py`,
`harness/checks/efficacy.py`), las instalaciones de los paquetes de Python
declarados por un proyecto para una entrada
(`adapters/_shared/project_deps.py`), el lector de adjuntos, las herramientas
de documentos, los lectores de archivos comprimidos, los comandos en el
espacio de trabajo de Haskap, git en una copia de trabajo y el servidor de
modelos de un modelo local.

* **Landlock ABI 6 o posterior** limita las escrituras a la carpeta propia del
  proceso y a una carpeta temporal, y restringe las señales y los sockets Unix
  abstractos al mismo confinamiento. El conjunto de pruebas de un cambio, las
  instalaciones de paquetes y el lector de adjuntos no pueden leer los datos,
  la configuración, el estado ni la caché de Haskap más allá de su propia
  carpeta y las toolchains instaladas, ni los archivos de credenciales de
  `sandbox.secret_paths` (SSH, git, gh, netrc, Docker, GnuPG, llaveros, los
  inicios de sesión de los planes) (`harness/runtime/untrusted.py`). El lector
  de adjuntos, las herramientas de documentos y los comandos del espacio de
  trabajo tampoco pueden leer tu carpeta personal ni `/tmp`
  (`harness/runtime/confined_driver.py`).
* **Un filtro seccomp con notificación al espacio de usuario** envía cada
  `connect`, `bind` y `listen` a un supervisor fuera del proceso
  ([Lo que aplica el kernel](#lo-que-aplica-el-kernel)).
* **Un entorno con lista de permitidos.** El proceso no recibe variables cuyos
  nombres indican un secreto o llevan a uno (`*_TOKEN`, `*_SECRET`,
  `*_PASSWORD`, `*_API_KEY`, `AWS_*`, `KUBECONFIG`, `DOCKER_*` y otras),
  `GITHUB_TOKEN`, `SSH_AUTH_SOCK` ni `DBUS_SESSION_BUS_ADDRESS`; solo recibe
  las variables de `PASSED_ENV` (`harness/runtime/confine.py`).
* **Falla cerrado.** Donde Landlock está por debajo de ABI 6, no hay filtro
  seccomp para la máquina o no hay notificación al espacio de usuario de
  seccomp, el inicio se rechaza con el motivo (`ConfinementRefused`) y no se
  ejecuta nada.
* **Comprobado tras el inicio.** El proceso confinado comprueba que
  `no_new_privs` está activado y que su dominio de Landlock le niega enviar una
  señal a quien lo inició, y si no, se niega a ejecutar su comando.

**Índices de paquetes.** Estas instalaciones no leen `/etc/pip.conf`,
`/etc/uv` ni tu propia configuración de pip y uv, porque pueden contener la
contraseña de un índice: ejecutan uv con `--no-config`
(`adapters/_shared/project_deps.py`), y una variable de índice cuya dirección
lleva una contraseña no se transmite (`harness/runtime/confine.py`). Para
instalar desde un mirror, define `HASKAP_PYTHON_INDEX`,
`HASKAP_PYTHON_EXTRA_INDEX` (separados por espacios) o
`HASKAP_PYTHON_TRUSTED_HOST` en el entorno de Haskap. No se usa una URL que
lleve un nombre de usuario o una contraseña
(`harness/runtime/python_index.py`).

### Dónde inicia procesos Haskap

"Contenido del agente" es cualquier cosa que decide un agente o el
repositorio: sus archivos, su configuración de git, los comandos de un modelo,
un paquete descargado.

| Qué se inicia | Contenido del agente | Límite |
|---|---|---|
| Una ejecución (`harness host run`), su supervisor | inicia entradas y agentes; no ejecuta nada de su salida | tu cuenta, fuera de cualquier sandbox; contiene el proxy de modelos, el intermediario de entradas y la comprobación de comandos arriesgados |
| Una entrada del catálogo, el turno de un agente anfitrión, el turno de un agente guardado, un agente extraído, el turno de un revisor | sí | su propia jaula, iniciada por el intermediario de entradas de la ejecución, con la comprobación de comandos arriesgados y el proxy de modelos ([Jaulas](#jaulas)) |
| El supervisor de la comprobación de programas (`haskap-exec-guard`, un programa en Rust; su equivalente en Python donde el programa no está compilado) | no; lee la ruta y los argumentos de cada programa que inicia una entrada, y no ejecuta ninguno | tu cuenta, fuera de la jaula, como su proceso padre; consulta la comprobación de comandos arriesgados de la ejecución y rechaza ante cualquier fallo |
| Los agentes propios de Haskap (el planificador, los invitados de una conversación) | salida del modelo | el cliente del plan en su propio sandbox de bubblewrap (directorio personal oculto), sus propias herramientas desactivadas, solo las herramientas de Haskap |
| El conjunto de pruebas de un cambio y sus nuevas ejecuciones; las instalaciones de los paquetes declarados por un proyecto | sí | `confine.py` (Landlock, seccomp) con acceso solo a los registros de paquetes, según `harness/runtime/untrusted.py` |
| El lector de adjuntos, las herramientas de documentos, los lectores de archivos comprimidos, los comandos del espacio de trabajo | los archivos que leen; un comando del espacio de trabajo | `confine.py` sin red |
| git en una copia de trabajo | su configuración y sus atributos | `host_git.run_confined` (Landlock, sin red). `host_git.run` (ajustes de comandos desactivados, sin configuración global) solo se usa en repositorios que hizo Haskap, como los candidatos congelados y el almacén de commits |
| El servidor de modelos de un modelo local | no | `confine.py` solo con loopback, en un scope de systemd limitado a la memoria del modelo |
| El paso de una crew para un compañero | sí | su Haskap, bajo sus propios controles ([Crews](#crews)) |
| Un paso de publicación de Git (push, pull request, merge) | no | tu cuenta; contiene el token de GitHub |
| Setup: uv, los runtimes fijados, Chrome mediante `sudo apt` | no (digests fijados) | tu shell, cuando ejecutas `./setup.sh` |
| El servidor de la UI, la demo | no | tu cuenta |

### Rutas protegidas y la lista de denegación

Las rutas protegidas de una ejecución (`harness host run --protected`, o las
propias de un paso de comprobación) y las rutas de la lista de denegación de
la puerta (`gate.denylist_paths` en `config/pipeline.yaml`: archivos de CI,
Dockerfiles, definiciones de despliegue, claves) se comprueban sobre el
cambio: un cambio que toca, elimina o mueve una de ellas lo rechaza la
comprobación final `protected_files` o `denylist_paths`. La coincidencia de
rutas falla cerrada: un patrón ambiguo coincide. Estas rutas no son de solo
lectura mientras se hace el trabajo: una entrada puede cambiarlas en su copia,
y entonces la comprobación rechaza el cambio.

### Duración de los procesos

Una jaula muere con el proceso que la inició, y todo lo que hay en ella con su
espacio de nombres de PID. Stop termina la jaula entera. Una pausa primero
retiene la salida de la entrada (las nuevas solicitudes esperan sin enviarse)
y luego detiene todo el árbol de procesos de la jaula; una pausa dura como
máximo una hora, y pasado ese tiempo se pone fin a la entrada. Un proceso
confinado, y cualquier proceso que lleve su token, se mata cuando termina su
comando o cuando el proceso que lo inició ya no existe
(`confine.py --parent`).

Una ejecución sobrevive a la página que la inició. **Stop** (detener) envía
SIGTERM al proceso de la ejecución, para que pueda escribir su registro, y
mata todo su árbol 10 segundos después. Haskap envía una señal a una ejecución
solo después de haber identificado el proceso como el que la ejecuta: su pid
junto con la hora de inicio según el kernel y el boot id, comprobados y
señalizados mediante un pidfd (`harness/runtime/run_control.py`). La UI recoge
a los hijos que inicia en cuanto terminan
(`harness/runtime/child_reaper.py`).

## Permisos de red

### Red según el proceso

Una jaula no tiene red propia. Su única salida es un socket Unix hacia una
puerta de la ejecución:

* **El proxy de modelos.** Las solicitudes de modelo de cada entrada van al
  proxy de Haskap con la concesión de la ejecución. Las herramientas que un
  proveedor ejecutaría por sí mismo (su búsqueda web, su ejecución de código)
  se rechazan salvo que la entrada tenga permiso para ellas.
* **Hosts propios.** Una entrada cuyo manifiesto nombra hosts (una base de
  datos de vulnerabilidades, un registro de paquetes) llega exactamente a esos,
  en el puerto 443, a través de `harness/entries/way_out.py`. Los hosts de los
  proveedores de modelos nunca pueden nombrarse.
* **Un objetivo confirmado.** Un escáner de seguridad llega a la dirección
  exacta de la aplicación que confirmaste, en cualquier puerto.
* **La web pública.** Una entrada que debe leer por sí misma páginas públicas
  arbitrarias (manifiesto `network.web: public`) recibe un espacio de nombres
  de red cuya única salida es la puerta de la ejecución
  (`harness/platform/linux/netjail.py`): solo direcciones públicas, puertos 80 y 443,
  y cada conexión se cuenta contra el límite web de la ejecución y se
  registra.
* **El cliente propio de un plan con su propio inicio de sesión** (Claude Code
  con el plan de Claude) solo llega a los hosts de ese plan, a través de una
  puerta con lista de permitidos.

Todo lo demás se rechaza. Las conexiones a los hosts propios de una entrada y
a la web pública, permitidas o rechazadas, se registran en el `hosts.jsonl` de
la ejecución. Consulta
[Lo que recibe cada entrada](../../guides/entries.md#what-every-entry-gets).

Cada proceso que Haskap confina por sí mismo recibe un permiso de un conjunto
fijo, decidido por lo que es el proceso (`harness/runtime/untrusted.py`,
`NETWORK`). El lugar donde se ejecuta no le da nada más.

* **none**: ningún socket de internet (ni TCP, ni UDP, ni raw), y sockets Unix
  solo en sus propios lugares.
* **registries**: los registros de paquetes, por nombre, a través del proxy con
  lista de permitidos de Haskap (`terminal_net.AllowListProxy`): PyPI y
  `files.pythonhosted.org`, el registro de npm y los índices que nombran
  `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX`, `HASKAP_NPM_UPSTREAM` y
  `UV_DEFAULT_INDEX`. A un índice configurado en loopback se llega
  directamente, y en loopback el proceso llega a lo que él mismo escucha. Sin
  UDP y sin DNS propio: el proxy resuelve los nombres de los registros.
* **loopback**: solo los puertos de loopback en los que escucha su propio
  árbol de procesos; ninguna dirección de internet, ninguna dirección de la
  LAN, ningún otro servicio de este equipo. Lo reciben las pruebas del código
  Rust de un cambio (`harness/runtime/rust_tests.py`; en macOS, registries) y
  el servidor de modelos de un modelo local que ejecuta Haskap
  (`harness/local_llm/server.py`). El proxy de modelos de Haskap es el único
  cliente de ese servidor: cada solicitud sigue pasando por los límites y los registros del
  proxy.

| Qué se ejecuta | Permiso |
|---|---|
| El conjunto de pruebas de un cambio, y las nuevas ejecuciones que hace Haskap de él (revertir y volver a ejecutar, fail-to-pass) | registries |
| La descarga de los crates que nombra el código Rust de un cambio, sin ejecutar nada de ellos | registries (solo crates.io) |
| Las instalaciones de los paquetes de Python declarados por un proyecto para una entrada | registries |
| El `--version` de un ejecutor, leer un adjunto, las herramientas de documentos, los comandos del espacio de trabajo | none |
| git en una copia de trabajo (y cualquier filtro que nombre), el lector de archivos comprimidos | none |
| Las pruebas del código Rust de un cambio | loopback |
| El servidor de modelos de un modelo local | loopback |

Ninguna lista de permitidos contiene un proveedor de modelos ni un proveedor
de búsqueda, y ninguno de estos procesos recibe una clave de proveedor ni un
secreto de sesión. Una dirección de metadatos de la nube (`169.254.169.254`,
`169.254.170.2`, `fd00:ec2::254`, `100.100.100.200`) se rechaza en todos los
modos. Un inicio que no nombra ninguna red, o un tipo de proceso para el que
Haskap no tiene entrada, se rechaza antes de que se ejecute nada.

Una conexión rechazada se informa en la salida de error del propio proceso,
una vez por dirección, por ejemplo: `haskap: connection to 10.20.30.40:80 refused (a private
or local network address): ...`.

### Lo que aplica el kernel

`harness/runtime/confine_net.py` instala un filtro seccomp en el árbol de
procesos confinado y ejecuta un supervisor fuera de él:

* El supervisor decide cada `connect`, `bind` y `listen`. Copia el socket y la
  dirección y hace la llamada él mismo sobre su copia, así que un hilo que
  cambie la dirección después de la comprobación no gana nada.
* Para un proceso con permiso registries, una conexión de internet solo se
  hace a la dirección y el puerto exactos del proxy, o a una dirección de
  loopback donde cada socket en escucha que podría aceptarla pertenece a un
  proceso del mismo árbol. No a otro puerto de loopback, al resolvedor local
  (`127.0.0.53`), a los servicios propios de Haskap ni a una dirección privada,
  link-local, CGNAT o pública. Un proceso sin red no hace ninguna conexión de
  internet.
* Un `bind` a `0.0.0.0` o `::` se hace a loopback en su lugar, así que una
  aplicación funciona mediante `127.0.0.1` y `localhost` y ningún otro equipo
  llega a ella. Un `bind` a una dirección de la LAN o pública de este equipo se
  rechaza (EACCES).
* A un socket Unix solo se conecta cuando su archivo está bajo un lugar en el
  que el proceso puede escribir. El supervisor abre el archivo y se conecta a
  través de ese archivo abierto, así que una ruta cambiada después de la
  comprobación no llega a nada más.
* Procesos con permiso registries y sin red: sin UDP, raw ni otras familias de
  sockets, sin sockets Unix de datagramas, netlink solo para información de
  enrutamiento. En todos los modos: sin io_uring y sin TCP Fast Open.
* Los ajustes de proxy los define Haskap y los heredados se descartan. Un
  proceso que los elimine, o los apunte a otro proxy, no llega a nada más: el
  límite es el filtro, no el ajuste.
* Si el supervisor falla, la llamada se rechaza. Si se mata al supervisor, el
  árbol de procesos muere con él. Sin notificación al espacio de usuario de
  seccomp, el proceso no se inicia; nunca recurre a una red abierta.

### Lo que aplica el proxy de lista de permitidos

`terminal_net.AllowListProxy` sirve a los procesos con permiso registries y
comprueba:

* El destino de `CONNECT`, o el host de una solicitud HTTP sin cifrar, se
  compara por nombre con la lista de permitidos tras normalizarlo (mayúsculas
  y minúsculas, un punto final, IDNA). Un literal de dirección, en cualquier
  forma, se rechaza salvo que un índice configurado se nombre con ese literal.
* El proxy resuelve el nombre una vez y lo rechaza cuando alguna dirección es
  de loopback, privada, link-local, CGNAT, multicast, reservada o no
  especificada. Se conecta a la dirección que comprobó, así que el DNS
  rebinding no gana nada. A un mirror de empresa en una dirección privada solo
  se llega cuando `HASKAP_PRIVATE_INDEXES` lo nombra.
* Puerto 443 para los registros públicos; un índice configurado, en el puerto
  que nombra su URL.
* Un túnel debe llevar TLS cuyo ClientHello nombre el propio host del túnel
  (SNI) exactamente una vez y no pida un ClientHello cifrado (ECH o ESNI). Si
  no, el proxy cierra el túnel y el registro no recibe nada. Esto impide el
  domain fronting mediante SNI.
* Una redirección se devuelve al cliente, nunca se sigue.

### Lo que no está garantizado

* Dentro de un túnel solo se lee el primer ClientHello. Haskap no descifra TLS,
  así que una CDN que enruta por el `Host` HTTP cifrado aún puede servir otro
  de sus sitios. El cliente, no el proxy, comprueba el certificado del
  servidor.
* Un registro permitido puede servir cualquier paquete que aloje, y una
  instalación ejecuta el código propio del paquete dentro del proceso
  confinado.
* El servidor de loopback de un proceso confinado queda protegido de otros
  procesos confinados, no de los programas que están fuera del confinamiento de
  Haskap en el mismo equipo.
* La propiedad de loopback se comprueba en el momento del `connect`: un socket
  entregado a otro proceso, o un puerto compartido con `SO_REUSEPORT` después
  de la comprobación, no se distingue.
* Un socket Unix que otra cosa crea bajo los lugares propios del proceso es
  alcanzable.
* Buscar una interfaz por nombre (`if_nametoindex`, un literal IPv6 con ámbito)
  necesita un socket de datagramas y falla en los procesos con permiso
  registries y sin red.

### Crews

Crews ([crews.md](../../guides/crews.md), `harness/crews/`) está desactivado
salvo que el propietario lo active, lo que requiere la contraseña del
propietario y un código enviado por correo a su dirección (la misma
comprobación que un cambio de contraseña; un código iniciado para una nunca se
acepta para la otra). Entonces Haskap escucha con Iroh (QUIC con TLS 1.3, cada
Haskap identificado por una clave Ed25519 guardada en la carpeta de
configuración, con modo 600, que no se muestra a ninguna jaula). Nada de lo que
inicia una ejecución puede llegar a él.

* **Quién puede conectarse.** Cada solicitud de una conexión se comprueba
  contra la clave que la hizo (`node.authorize`): una persona que el
  propietario añadió ("trusted"); en una crew, su anfitrión en el Haskap de un
  miembro y sus miembros en el del anfitrión ("crew"), o alguien a quien una
  persona de confianza presentó a una crew; o, solo mientras hay un enlace
  abierto o una incorporación en curso, los mensajes de incorporación y nada
  más. La conexión de cualquier otra clave se cierra antes de leer ningún
  mensaje. Quitar a una persona de tus personas deja solo las crews que tienen
  en común; a alguien a quien se sacó de una crew, que la dejó o cuya crew
  terminó, ya no se le deja entrar por ella, y el Haskap de un miembro que se
  fue ya no acepta nada más de la crew, incluso antes de que su anfitrión se
  entere.
* **Añadir a una persona.** Un enlace lleva un secreto de un solo uso de 128
  bits y deja de funcionar tras 10 minutos o un uso; el secreto se compara en
  tiempo constante, y una clave que envíe cinco incorrectos en una hora queda
  rechazada durante el resto de esa hora. Ambas personas comparan seis emoji
  (36 bits) derivados de las dos claves, del secreto y de un valor aleatorio de
  cada Haskap antes de que ninguna añada a la otra, así que se detecta a quien
  haya cambiado el enlace por el camino. El Haskap que se une envía solo un
  hash de su valor (un compromiso) y revela el valor después de tener el del
  que invita, que se comprueba contra el compromiso
  (`harness/crews/invite.py`): el valor de ningún lado puede elegirse una vez
  conocido el del otro, así que alguien en medio no puede buscar una clave o un
  valor que haga coincidir los emoji de ambos lados, y tiene una sola
  oportunidad entre 2^36. Ambos Haskap necesitan esta versión (los enlaces son
  de la versión 2); uno más antiguo se rechaza con un mensaje que pide
  actualizar.
* **Lo que cruza.** Los mensajes son JSON con prefijo de longitud, de 2 MiB
  como máximo y con campos comprobados; un archivo que se envía con ellos es de
  512 MiB como máximo y se comprueba contra su SHA-256; solo la copia de un
  paso y su resultado pueden llevar uno, como máximo dos a la vez desde un
  mismo Haskap (ocho en total), y solo cuando quede 1 GiB libre en el disco.
  El Haskap de un miembro mantiene como máximo 20 pasos de una crew a la espera
  de una decisión, y elimina las copias de un paso terminado al cabo de una
  hora y su registro al cabo de una semana. Solo el Haskap del anfitrión envía
  la conversación de una crew, y el Haskap de un miembro solo la acepta de ese
  anfitrión. El mensaje de un miembro aparece en el Haskap del anfitrión como
  suyo (marcado con su clave y su nombre), y a Haskap se le dice quién lo dijo.
  Ninguna clave, inicio de sesión, suscripción ni archivo del propietario llega
  a un compañero. Lo que el Haskap de un compañero dice que puede ejecutar
  llega al planificador solo como nombres de las formas que tienen una entrada
  del catálogo y una conexión; un rechazo devuelto lleva sus palabras solo si
  es un rechazo (no permitido, mal formado), nunca el texto de un error, que
  puede nombrar archivos de este equipo; y el rechazo de otro Haskap se muestra
  marcado como suyo, en una línea.
* **El paso de un compañero.** Un paso ofrecido al Haskap de un miembro solo
  llega del anfitrión de esa crew, con campos comprobados y una copia de la
  copia de trabajo de la ejecución como un tar de archivos y carpetas normales
  (nunca `.git`, un enlace ni un archivo especial; cada ruta se comprueba antes
  de escribirla, 50 000 archivos como máximo). Allí se ejecuta como cualquier
  ejecución, en las jaulas de ese Haskap, con las conexiones propias de esa
  persona. Una entrada que pide confirmación antes de ejecutarse nunca se
  inicia sin la confirmación de la persona, sea cual sea su Crew work. En el
  Haskap del anfitrión, un resultado se acepta solo del Haskap al que se
  ofreció el paso, y solo el primero. Su cambio es un parche de Git que se
  comprueba antes de que se ejecute `git apply` (confinado, como toda llamada a
  Git de una ejecución): ninguna ruta absoluta, ningún `..`, nada en `.git`,
  ningún enlace creado. Sus salidas son archivos normales con nombres
  comprobados, y después las comprobaciones de Haskap comprueban el paso como
  comprueban cualquier paso.
* **Instalar para el paso de un compañero.** Un paso ofrecido al Haskap de un
  miembro cuya entrada no está instalada allí nunca instala nada por sí solo:
  la persona elige **Install and run** (o **Yes, and install**), salvo que haya
  activado **Install what this crew's steps need** para esa crew, desactivado
  por defecto. En cualquier caso es la propia instalación del Catalog de una
  entrada del catálogo (las mismas comprobaciones, el mismo instalador), nunca
  algo que envíe el anfitrión; una licencia, un inicio de sesión o la
  confirmación de una entrada siguen preguntando a la persona. Un paso que
  espera demasiado a su responsable se ejecuta en el Haskap del anfitrión solo
  mediante la propia ejecución del anfitrión, como cualquiera de sus pasos (sus
  propias jaulas y conexiones). Un agente de programación que sustituye a otro
  (la regla predeterminada de la crew, para que nadie tenga que instalar) es
  una entrada del catálogo ya instalada en el Haskap de ese miembro, elegida
  entre lo que su Haskap dijo que tiene, y se le ofrece como cualquier paso: su
  Haskap comprueba la oferta y la ejecuta bajo su propio Crew work, su modo de
  aprobación y sus conexiones.
* **El agente de un compañero.** La definición de un agente guardado va con la
  conversación de la crew para que sus miembros puedan usar **Save a copy**; la
  copia se importa como cualquier archivo de agente (`custom.import_agent`),
  así que no obtiene contexto del proyecto, Web access, cadena de modelos ni
  autorización.
* **Relés.** Cuando dos Haskap no pueden alcanzarse directamente, los relés
  públicos de n0 transportan el tráfico cifrado; ven las dos claves y el tamaño
  y el momento del tráfico, no su contenido.

## Credenciales

**Claves de los proveedores.** Las solicitudes con una clave de API pasan por
el proxy de modelos (`harness/runtime/proxy.py`), que guarda las claves. Una
entrada, o el agente propio de Haskap con una conexión que no es un plan
(`harness/haskap_agents/gateway.py`), recibe un token de concesión que no
significa nada fuera del proxy que lo emitió. Cada solicitud que reenvía el
proxy se registra en el `proxy.jsonl` de la ejecución. El trabajo iniciado
desde la página usa la clave guardada en **Settings > Models**
(`provider-keys.json` en la carpeta de configuración, modo 600, oculto a todas
las jaulas), nunca una clave exportada en una shell. La página nunca recibe de
vuelta una clave, solo sus primeros caracteres y los cuatro últimos, y guardar
una clave no envía nada al proveedor. Una conexión desconectada no se reactiva
con una clave exportada en la shell hasta que se guarde una clave o la cuenta
vuelva a iniciar sesión ([providers.md](../../models/providers.md)).

**Inicios de sesión de plan.** Claude Code, Codex, Kimi Code CLI y GitHub
Copilot CLI guardan sus inicios de sesión en las carpetas propias que Haskap
tiene para ellos, que no se muestran a ninguna otra jaula. Cuando uno de ellos
ejecuta los agentes propios de Haskap, se ejecuta en un sandbox de bubblewrap
propio con un directorio personal vacío; sus propias herramientas están
desactivadas y sus únicas herramientas son las de Haskap, servidas por MCP.
Haskap escribe la configuración del runtime e ignora las instrucciones, hooks,
skills y plugins colocados en su directorio personal o de trabajo. La página
recibe el correo, el plan y el estado de la cuenta, nunca un token. La
configuración de Claude Code gestionada por la organización sigue aplicándose
dentro del propio sandbox de Claude Code.

Cuando el cliente de un plan se ejecuta como entrada del catálogo en una
ejecución, solo tiene la concesión de la ejecución y llega a su plan a través
del proxy de Haskap, con una excepción: Claude Code con el plan de Claude, en
este equipo, usa su propio inicio de sesión, así que la carpeta que lo
contiene se monta en su jaula, donde los comandos que ejecuta podrían leerlo.
Su jaula solo llega a Anthropic. En una máquina, su inicio de sesión se queda
en este equipo, y el proxy de Haskap envía sus solicitudes con el token de
acceso del plan (`harness/subscription/claude_relay.py`).

**Clave de GLM Coding Plan.** La clave se entrega a un único proceso de Claude
Code, como `ANTHROPIC_AUTH_TOKEN`, nunca a una ejecución, a una herramienta ni
a una entrada. Ese proceso tiene su propia carpeta de configuración, nunca lee
el inicio de sesión de Claude y se ejecuta en un sandbox cuya única salida es
una puerta con lista de permitidos hacia el endpoint de programación de Z.ai.

**Token de GitHub.** El token nunca es visible en una jaula. **Disconnect**
(desconectar) elimina el token almacenado y registra la desconexión, así que ni
ese token ni un `GITHUB_TOKEN` exportado se vuelven a usar hasta que te
conectes. Cada componente que lo tiene vuelve a comprobarlo antes de enviar el
token (`harness.github.auth.require_current`), así que la publicación, el
fetch, la clonación y la lista de repositorios se rechazan sin que ninguna
solicitud llegue a GitHub. Haskap no revoca el token en GitHub; elimínalo en
la configuración de tokens de GitHub.

## Limitaciones

### Plataformas

Verificado en un equipo: Ubuntu 26.04.1 LTS, x86_64, kernel 7.0, bubblewrap
0.11.1, Landlock ABI 8, con notificación al espacio de usuario de seccomp y
espacios de nombres de usuario sin privilegios. `make sandbox-check` muestra
las versiones de este equipo junto a las verificadas.

Compatible pero no verificado: otros sistemas Linux x86_64 y sistemas Linux
ARM64 (aarch64), con kernel 6.12 o posterior (Landlock ABI 6), bubblewrap y
espacios de nombres de usuario sin privilegios. En un host así, una
herramienta puede necesitar una entrada de `/etc` que falta en la lista de
permitidos.

macOS (la aplicación de Mac, alfa): las jaulas son políticas Seatbelt. macOS
no tiene espacio de nombres de red ni comprobación de cada programa que inicia
un proceso, así que una entrada que necesite uno de ellos, una pantalla,
contenedores, una GPU, la web pública o la interceptación se rechaza allí, o se
ejecuta en la VM de Linux opcional. Apple ha declarado obsoleto
`sandbox-exec`; Haskap lo prueba al arrancar y se niega a ejecutar comandos
sin él ([macos.md](../../install/macos.md)).

Windows: experimental; probado en un PC con Windows 11 (x64), aún no en Windows 10
ni en Windows on Arm ([windows.md](../../install/windows.md)).

Se rechazan en lugar de ejecutarse con un confinamiento más débil:

* Kernels de Linux con Landlock por debajo de ABI 6 o sin notificación al
  espacio de usuario de seccomp, y hosts que prohíben los espacios de nombres
  de usuario sin privilegios (bubblewrap no puede iniciarse).
* Sistemas cuyas herramientas básicas están instaladas fuera de `/usr` (Nix,
  Guix): una jaula solo muestra los lugares del sistema de su lista de
  permitidos.

Sin soporte y sin probar: WSL, contenedores que ejecutan Haskap y
arquitecturas de procesador distintas de x86-64 y ARM64. El confinamiento
tiene los números de syscall de aarch64, pero no se ha ejecutado en Linux
ARM64.

Restricciones conocidas: los comandos instalados con snap no se ejecutan en
una jaula, y no se lee la configuración de pip y uv del host.

### Git

El git de Haskap (`harness/runtime/host_git.py`) necesita git 2.45.1 o
posterior. Se apoya en ajustes que impiden que un repositorio nombre un
comando que ejecutar: `core.hooksPath` y un `credential.helper` vacío (git
2.9), `protocol.<name>.allow` (2.12), `GIT_CONFIG_GLOBAL` (2.32),
`core.fsmonitor=false` interpretado como desactivado (2.36),
`GIT_NO_LAZY_FETCH` (2.45.0) y la negativa de upload-pack a hacer lazy fetch
junto con la comprobación de propiedad del clon local (CVE-2024-32004,
2.45.1). Un git que informa de una versión anterior, o de ninguna, no se
ejecuta: las llamadas a git fallan con el motivo. También se rechaza el git
más antiguo de una distribución aunque tenga las correcciones adaptadas
(backported). El git de Ubuntu 26.04 (2.53) es lo bastante reciente. Donde el
git del equipo es más antiguo (Ubuntu 24.04 tiene 2.43), `./setup.sh` compila
git 2.53.0 desde su tarball de código fuente, comprobado contra el sha256 del
`sha256sums.asc` firmado de kernel.org, en su propia carpeta dentro de la
carpeta de toolchains (`harness/runtime/own_git.py`). Las llamadas a git de
Haskap ejecutan entonces esa compilación, cuya versión se comprueba como la de
cualquier git, y los remotos https usan libcurl con los certificados de CA del
sistema. Fuentes: las notas de versión de git (2.9.0, 2.12.0, 2.32.0, 2.45.0,
2.45.1, 2.39.4) y los manuales de git, git-config y git-upload-pack en
git-scm.com.

**Submódulos.** Cada llamada a git de Haskap fija `diff.submodule=short` y
`status.submoduleSummary=false`, así que leer un cambio nunca inicia git
dentro de un submódulo, y no se ejecuta un driver de diff ni otro comando que
nombre la configuración propia de un submódulo. Un submódulo movido se muestra
como sus ids de commit antiguo y nuevo
(`tests/security/test_git_submodule_diff.py`). Haskap nunca pide a git que
obtenga o actualice un submódulo. El contenido de un submódulo no se revisa ni
se comprueba.

**Registros de publicación.** El diario de publicación, las decisiones de
aprobación y el registro del cambio comprobado están protegidos solo por los
permisos de archivo de la carpeta de la ejecución, que no se muestra a ninguna
jaula. No están firmados. Antes de cada paso de publicación, Haskap vuelve a
leer el cambio comprobado, la rama y el remoto.

### Otras limitaciones

**Una jaula reduce el riesgo; no es un aislamiento absoluto.** Esto se aplica
por igual a las entradas integradas y a los agentes guardados. Un agente
guardado no puede obtener más acceso que su agente anfitrión, pero sus
instrucciones pueden hacer que use mal ese acceso, por ejemplo para escribir
código deficiente en su copia o para dar una explicación falsa. Para eso están
las comprobaciones, la revisión independiente y tu aprobación.

**Las comprobaciones de Haskap sobre un cambio pueden leer buena parte de tu
máquina.** El conjunto de pruebas de un cambio y las instalaciones de paquetes
de un proyecto solo escriben en sus propias carpetas, solo llegan a lo que
permite su permiso de red y no pueden leer las carpetas de Haskap ni los
archivos de credenciales enumerados en
[Confinamiento de los procesos propios de Haskap](#confinamiento-de-los-procesos-propios-de-haskap).
Pueden leer el resto de lo que tu cuenta puede leer, como tus otros proyectos,
porque un conjunto de pruebas necesita las toolchains instaladas en tu carpeta
personal. El conjunto de pruebas es código que puede haber escrito un agente.
Una credencial guardada en cualquier otro lugar no está cubierta.

**Lo que se copia en una ejecución es visible para sus entradas.** La copia
que hace la ejecución de un repositorio Git contiene sus archivos con commit,
incluido un archivo con aspecto de secreto que git sigue. Una carpeta que no
es un repositorio Git se copia sin los archivos con aspecto de secreto (los
`secret_paths` de la puerta: archivos dotenv, claves, certificados,
`credentials*`, `.ssh` y `.aws`), las rutas de credenciales de
`sandbox.secret_paths` y las carpetas propias de Haskap cuando están dentro de
ella, y la ejecución indica lo que dejó fuera (`harness/host/cli.py`); un
secreto con otro nombre sí se copia. El escaneo de secretos comprueba el
cambio, no lo que la copia ya contenía.

**El contenido obtenido no es de confianza.** El README de una dependencia,
una página web o un mensaje de error remoto pueden contener instrucciones. La
jaula acota dónde puede escribir una instrucción inyectada y a qué puede
llegar. Nada acota lo que se puede persuadir a un agente de escribir dentro de
su propia copia de trabajo, que después pasa a las comprobaciones y a la
revisión como cualquier otro cambio.

**Los revisores de pocas familias de modelos están correlacionados.** Con dos
o tres familias conectadas, todos los revisores de un cambio vienen de las
pocas familias que no lo hicieron, así que sus veredictos están
correlacionados.

**Una caída deja un cambio sin revisar.** Si no hay conectado o utilizable
ningún modelo de otra familia, el cambio se marca como no revisado y solo tú
puedes aprobarlo.

**Los límites de gasto y de solicitudes tienen fisuras.** Lo que Haskap no
puede limitar está en
[billing-and-limits.md](../../models/billing-and-limits.md#what-haskap-cannot-limit).

**Una versión fijada puede tener vulnerabilidades conocidas.** Un pin mantiene un programa idéntico; no lo mantiene libre de fallos descubiertos después. Las alertas de dependencias de GitHub enumeran esas vulnerabilidades en los lockfiles de este repositorio: el 2026-12-07 eran 200 (7 críticas, 102 altas), casi todas en paquetes npm de los que dependen entradas del catálogo. Haskap limita lo que puede hacer una dependencia explotada:

* Se ejecuta dentro del jail de su entrada: solo escribe en los lugares propios de la ejecución, no puede leer tus credenciales, los datos de Haskap ni tus otros proyectos, y solo llega a los hosts que nombra el manifiesto de su entrada.
* Nunca tiene una clave real. La entrada recibe un permiso de corta duración que solo acepta el proxy de modelos de Haskap, con sus límites de gasto y de solicitudes.
* Sus comandos pasan por la comprobación de comandos arriesgados, y lo que produce la ejecución pasa por las comprobaciones, la revisión y tu aprobación antes de llegar a tu proyecto.

Lo que esto no cubre: un fallo en el propio proceso de Haskap, en bubblewrap o en el kernel; y el daño dentro de la ejecución, como un resultado erróneo o dañado, que las comprobaciones y la revisión deben detectar. Las dependencias propias de Haskap (`requirements.lock`, las de la app de escritorio) se actualizan en versiones de Haskap; las de una entrada, con un nuevo pin de la entrada, fiel a su proyecto original, y se vuelven a ejecutar sus pruebas.

**Los bloqueos son locales.** Los bloqueos de Haskap usan `flock`, que no
coordina dos equipos que comparten una misma carpeta de datos.

**El log de auditoría no deja evidencia de manipulación.** `audit.jsonl` es de
solo adición con un fsync por línea, lo que sobrevive a un fallo del sistema
pero no a una edición.

**El uso remoto depende de tu pasarela.** La configuración de Caddy generada
sirve HTTPS con su propia autoridad de certificación, exige un certificado de
dispositivo en el handshake de TLS y rechaza las direcciones no privadas
después de él; el cortafuegos del host es el perímetro real. Un certificado de
dispositivo y una sesión de dispositivo son credenciales de portador guardadas
en el almacén de certificados y en el almacenamiento del navegador de ese
dispositivo. Haskap no está pensado para exponerse a internet
([remote.md](../../install/remote.md#https-gateway)).

**Un solo propietario.** La UI está diseñada para una persona. El código por
correo es tan robusto como el buzón del propietario y la cuenta de correo que
envía los códigos: protege ambos ([access.md](../../install/access.md)).
