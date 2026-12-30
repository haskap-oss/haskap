<h1 align="center">Contribuir a Haskap</h1>

<p align="center">
  <a href="../../../.github/CONTRIBUTING.md">English</a> ·
  <a href="../zh-CN/CONTRIBUTING.md">简体中文</a> ·
  <b>Español</b> ·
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
  <a href="../pl/CONTRIBUTING.md">Polski</a>
</p>

<p align="center">
  <i>Esta es una traducción del <a href="../../../.github/CONTRIBUTING.md">documento original en inglés</a>; si difieren, prevalece la versión en inglés.</i>
</p>

Gracias por pasarte. Haskap todavía está en sus inicios, y cualquier ayuda, grande o pequeña, se
nota de verdad: un informe de error, una corrección, una traducción, trabajo en las versiones de
Mac o Windows, una nueva entrada del catálogo o una función que te gustaría que tuviera. Esta
página explica qué quiere ser Haskap, cómo ponerlo en marcha y qué buscamos en una pull request.

## Qué estamos construyendo

Hacer software lleva muchos pasos: dar forma a la idea, planificar, escribir el código, probarlo,
revisar la seguridad, hacer la revisión y publicarlo. Muchos proyectos de código abierto hacen uno
de esos pasos realmente bien. Haskap los junta. Cada paso va al proyecto que mejor lo hace, los
proyectos se encadenan en un solo pipeline y todo se maneja desde una conversación, con tus propios
modelos y en tus propias máquinas.

Haskap no intenta sustituir esos proyectos ni rehacer lo que hacen. Es la capa que los rodea: el
sandbox, el límite de gasto, las conexiones de modelos, los flujos de trabajo y el paso de
aprobación al final. Cuando un trabajo necesita un tipo nuevo de herramienta, la respuesta suele ser
una nueva entrada del catálogo, no código nuevo dentro de Haskap que haga el trabajo por su cuenta.

## La promesa de la que sale todo lo demás

Cada proyecto del catálogo debe funcionar exactamente igual que sin Haskap: cada función, cada modo
y cada agente compatible, con cada conexión de modelo y en cada sitio donde pueda ejecutarse. Si
algo que un proyecto original sabe hacer no funciona en Haskap, es un error de su adaptador. Por
favor, corrígelo o infórmalo en lugar de apuntarlo como una limitación. Antes de ponerte con una
entrada, léete bien el proyecto original (su README, su documentación, su configuración y sus
opciones de línea de comandos), para saber todo lo que se supone que hace. Si una función necesita
algo que la persona tiene que aportar, como su propia cuenta o aceptar una licencia, Haskap se lo
pide. La función no se quita.

De ahí salen unas cuantas reglas:

- El código original nunca se modifica. Cada entrada ejecuta el código fuente original en un commit
  fijado, comprobado por su hash. Haskap cambia lo que rodea a un proyecto, no el proyecto en sí.
- Todo está fijado y nada se actualiza solo. Una versión nueva del proyecto original llega como un
  nuevo pin, con su adaptador revisado otra vez y sus pruebas ejecutadas de nuevo.
- Las claves y las cuentas solo vienen de la propia persona, a través del sistema de cuentas de
  Haskap. Nunca metas la clave de prueba ni las credenciales por defecto de un proyecto original.
- Todas las entradas tienen los mismos controles: el sandbox, los límites de gasto y de
  solicitudes, la comprobación de comandos arriesgados, las comprobaciones de lo que produjo y la
  aprobación. Los adaptadores solo se diferencian en cómo los aplican.
- La seguridad la impone el sistema, no la confianza. Si no se puede montar un sandbox o una
  comprobación, la ejecución no arranca, y nada recurre en silencio a algo más débil. Haskap nunca
  necesita permisos de administrador para su propio uso.

También nos importa mucho cómo se siente usarlo. Cualquiera debería poder decir lo que quiere,
elegir entre opciones sencillas y entender qué está pasando, sin leer un archivo de configuración ni
abrir una terminal.

## Ponerlo en marcha

Necesitas Linux en x86-64 con kernel 6.12 o posterior. macOS también funciona, pero la mayor parte
del desarrollo se hace en Linux.

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` instala lo que falta y comprueba cada descarga contra su hash fijado. Puedes volver a
ejecutarlo cuando quieras para continuar o reparar una instalación. También compila las
partes de Haskap escritas en Rust (`harness/platform/`), con tu propio Rust o, si falta o es demasiado
antiguo, con uno fijado que descarga. Después de cambiar ese Rust, vuelve a ejecutarlo.

Para probar la interfaz sin ninguna clave, ejecuta `make demo-empty`. Arranca la app de verdad con
agentes guionizados y sustitutos locales, así que nada llama a un modelo ni sale de tu ordenador.

Las pruebas se ejecutan con `scripts/run_tests.py`. Ejecuta las de la parte que hayas cambiado, por
ejemplo:

```bash
.venv/bin/python scripts/run_tests.py -n 4 tests/ui/test_projects_ui.py
```

Toda la suite tiene que pasar antes de fusionar nada. Es grande, así que no hace falta que la
ejecutes entera mientras trabajas.

## Cómo ayudar

**Errores.** Abre una issue con el formulario de informe de errores. Cuenta qué hiciste, qué
esperabas y qué pasó, además de tu sistema operativo y cómo instalaste Haskap. Las correcciones son
muy bienvenidas, y las pequeñas son una buena forma de conocer el código.

**Mac y Windows.** Primero va Linux, luego macOS y luego Windows, y cada uno tiene que cumplir la
misma promesa antes de darlo por terminado. Si usas un Mac o un PC con Windows, probar y arreglar
cosas ahí es de lo más útil ahora mismo. En [TO-DO.md](../../../TO-DO.md) están los puntos
pendientes.

**Traducciones.** La app está disponible en 15 idiomas, y cada texto que contiene está traducido a
todos ellos, en `harness/ui/words/<code>.json` (algunos textos tienen además una versión para Mac).
Si cambias o añades texto en la app, también hay que traducirlo. Que hablantes nativos revisen las
traducciones existentes ayudaría muchísimo. La documentación se queda en inglés, salvo el README, la
página de seguridad y esta guía, que están traducidos en `docs/i18n/`. Si cambias cualquiera de
ellos, hay que hacer el mismo cambio en las 15 traducciones.

**Entradas del catálogo.** Cada entrada es un proyecto original fijado en
`catalog_upstream/<id>/` más un adaptador en `adapters/<id>_adapter/`.
[Cómo se construye una entrada](../../guides/entries.md#how-an-entry-is-built) repasa las piezas.
Échale un vistazo a un adaptador existente para un tipo de proyecto parecido antes de empezar uno
nuevo. Una entrada nueva va en la instalación Full; el equipo de Haskap revisa qué entradas se ganan un sitio en Light o Medium ([Tamaños de instalación](../../install/sizes.md)).

**Funciones nuevas.** Para cualquier cosa más grande que una corrección, abre primero una issue,
para que podamos hablar de cómo encaja antes de que le dediques tiempo.

Una función nueva del propio Haskap llega como uno de los [Experimentos](../../guides/experiments.md): oculta, con sus rutas rechazadas, hasta que la persona instala los Experimentos, y solo sale de ellos cuando el equipo de Haskap decide que está lista. Una entrada del catálogo nueva o actualizada, y una corrección, no van ahí. [AGENTS.md](../../../AGENTS.md) explica cómo hacerlo, para ti y para tu agente de programación.

## Cómo entra un proyecto en el catálogo

Añadir un proyecto de código abierto, o pasarlo a una versión más nueva, sigue siempre los mismos
pasos:

1. **Léetelo todo.** Su README, su documentación, su configuración, sus opciones de línea de
   comandos, sus plugins, sus conectores y sus extras opcionales, para saber todo lo que sabe hacer.
2. **Revisa su licencia.** Una licencia libre va en el catálogo principal. Una licencia que no es
   libre, pero que aun así permite redistribuirlo, va en el área no libre, como hace Debian. Unas
   condiciones que prohíben redistribuirlo, o usarlo junto con otras herramientas, lo dejan fuera.
3. **Fíjalo, sin cambios.** Impórtalo en un commit fijado con `scripts/upstream_import.py` (una
   etiqueta de versión, si la hay). Solo se hace commit de su registro, con el hash del árbol. Todo
   lo que instala también se fija por hash, con las autoactualizaciones y la telemetría
   desactivadas.
4. **Haz que funcione cada función.** Instala lo que necesita cada función. Cada servicio que puede
   usar (un inicio de sesión de GitHub, Sentry, Notion, un proveedor de imagen o de voz) tiene una
   cuenta en `adapters/<id>_adapter/accounts.yaml`, listada en el `accounts:` del manifiesto con para qué
   sirve. La persona la conecta una vez en la Configuración de la entrada, y las ejecuciones la usan
   a partir de entonces. Los conectores alojados se declaran en `pack.remote_mcp`, con OAuth en el
   navegador de la persona cuando el servicio lo usa. Hermes Agent y Knowledge Work Data son buenos
   ejemplos. Nunca marques una función como no disponible porque necesite una cuenta. Solo un
   bloqueo real, como unas condiciones del proveedor que lo prohíban, se convierte en un aviso en el
   catálogo, con el motivo.
5. **Dale los controles de Haskap.** Se ejecuta en el sandbox con los mismos límites, comprobaciones
   de comandos, comprobaciones de resultados y aprobación que cualquier otra entrada. Donde Haskap
   hace algo por sí mismo (abrir una pull request después de tu aprobación, una versión más nueva
   como un nuevo pin), eso sustituye la forma propia que tiene la entrada de hacerlo.
6. **Haz que se pueda encontrar.** Añade su fila a la guía del catálogo, sus skills y sus líneas
   "People ask for this when" (la gente lo pide cuando) a la búsqueda de herramientas
   (`scripts/tool_search_skills.py`, `scripts/tool_search_lines.py`), sus estrellas, sus tamaños y
   su aviso de terceros, y sus textos del catálogo en los 15 idiomas.
7. **Pruébalo.** Añade pruebas sin conexión para él y ejecútalo en vivo (`scripts/live_entry.py`)
   cuando use un modelo, apuntando en su manifiesto las solicitudes que hizo.

[Funcionalidad completa](../../guides/entries.md#full-functionality)
y [Cómo se construye una entrada](../../guides/entries.md#how-an-entry-is-built)
explican cada parte en detalle.

## Escribir el cambio

- Añade o actualiza pruebas para lo que cambies.
- Si tu cambio deja código que ya nada usa, bórralo. "Sin uso" significa que nada a lo que una
  persona pueda llegar hoy (la app, la línea de comandos, un flujo de trabajo integrado, un comando
  que ejecuta un agente) acaba llamándolo.
- Haskap todavía no ha tenido una versión estable, así que no hay código de migración ni de
  compatibilidad para datos que solo existieron durante el desarrollo. Cambia los formatos
  directamente.
- Cada archivo empieza con un breve comentario de cabecera (su ruta, para qué sirve y qué lo usa),
  y cada función lleva un comentario encima. Copia el estilo de los archivos de alrededor.
- Una parte del backend de Haskap es una biblioteca en Rust, `harness/platform/shared/native/`. No tiene copia
  en Python: el resto de Haskap y todos los adaptadores importan el módulo de Python que tiene delante
  (por ejemplo, `harness/entries/kinds.py`). Los adaptadores se escriben en Python.
- Los programas en Rust de `harness/platform/` replican código Python que se mantiene como alternativa. Si
  cambias uno, cambia el otro. Las pruebas de comparación (`tests/entries/test_exec_guard_rust.py`
  y `tests/entries/test_native_helpers.py`) comprueban que siguen comportándose igual.
- En la interfaz, escribe para la persona que la usa, con palabras sencillas. La barra lateral
  puede estar a cualquiera de los dos lados, así que lo que flote en una esquina debe ir en el lado
  contrario. El árabe y el hebreo invierten el diseño, así que revisa también tu cambio en uno de
  ellos.
- Nunca hagas commit de credenciales ni datos personales.

## Enviar una pull request

Limita cada pull request a un solo cambio. En la descripción, cuenta qué cambia para alguien que usa
Haskap y cómo lo probaste, incluido lo que no pudiste probar, como otro sistema operativo o una
cuenta que no tienes. La plantilla de pull request trae una lista de comprobación corta basada en
esta página.

Los mensajes de commit de este repositorio son una frase sencilla que describe lo que Haskap hace
ahora. Echa un vistazo a `git log` para ver ejemplos.

Si encuentras un problema de seguridad, por favor no lo publiques en una issue pública. Infórmalo
en privado a través de los avisos de seguridad (security advisories) de GitHub para este
repositorio.

Al contribuir, aceptas que tu trabajo quede bajo la licencia Apache-2.0, como el resto de Haskap
([LICENSE](../../../LICENSE)).
