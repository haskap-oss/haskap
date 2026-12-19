<p align="center">
  <img src="../../../assets/haskap-oss.png" alt="Haskap logo" width="112">
</p>

<h1 align="center">Haskap</h1>

<p align="center">
  <a href="../../../README.md">English</a> ·
  <a href="../zh-CN/README.md">简体中文</a> ·
  <b>Español</b> ·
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
  <a href="../pl/README.md">Polski</a>
</p>

<p align="center">
  <i>Esta es una traducción del <a href="../../../README.md">documento original en inglés</a>; si difieren, prevalece la versión en inglés.</i>
</p>

<p align="center">
  Una fábrica de software de código abierto: los mejores proyectos de IA de código abierto, cada uno
  usado para la parte del trabajo que mejor hace, encadenados en un solo pipeline desde tu idea
  hasta una pull request fusionada. Se ejecutan sin modificar en tu propio equipo, cada uno dentro
  de los mismos controles: un sandbox, tu límite de gasto y nada se conserva hasta que lo apruebes.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alfa.** Haskap funciona en Linux y macOS. Cuenta con encontrar errores y cambios.

## Qué hace

Hacer bien el software exige muchos pasos: dar forma a la idea, planificar, escribir el código, probarlo, analizarlo en busca de problemas de seguridad, revisarlo y publicarlo. Las herramientas todo en uno hacen bien algunos de esos pasos y el resto, como algo secundario. Haskap encarga cada paso a un proyecto de código abierto hecho exactamente para ese paso, que mucha gente ya usa y ha probado, y los encadena en un solo pipeline que ejecutas desde una conversación.

- **Háblalo antes de que nada se ejecute.** Empieza una conversación y menciona agentes con @ para poner a prueba la idea primero: Critic, **Red team**, **Assumption auditor**, Reviewer y Researcher, o agentes que hayas creado tú. Nada empieza hasta que lo digas ([Agentes](../../guides/agents.md)).
- **Un plan hecho con el catálogo.** Describe lo que quieres. Haskap pregunta lo que necesita y propone un flujo de trabajo a partir de 112 entradas del catálogo: agentes de programación (OpenCode, Codex, OpenHands, Aider y más), escáneres de seguridad (Trivy, Gitleaks, OSV-Scanner, Opengrep), herramientas de investigación, documentación y multimedia, y paquetes de skills. Cada una está fijada a una versión y se ejecuta exactamente como la hicieron sus autores ([Entradas del catálogo](../../guides/entries.md)).
- **De la idea a la pull request fusionada.** Una ejecución construye el cambio, ejecuta las pruebas, lo comprueba y hace que lo revise un modelo de otra familia. Tú lo apruebas, y Haskap abre la pull request y sigue sus comprobaciones y revisiones hasta que la fusiones. Si una comprobación falla, ofrece **Corregirlo** ([Flujos de trabajo](../../guides/workflows.md)).
- **Los mismos controles para cada herramienta.** Cada entrada se ejecuta en su propio sandbox, con tus conexiones, dentro de un único límite de gasto, con sus comandos arriesgados comprobados y lo que produjo también comprobado. Nada se conserva hasta que lo apruebes ([Seguridad](security.md)).
- **Tus propios agentes y flujos de trabajo.** Pide a Haskap que cree un agente para una tarea que haces a menudo, o guarda un flujo de trabajo que te guste. Menciona tus agentes con @ en cualquier conversación, úsalos como pasos y exporta o importa agentes y flujos de trabajo para compartirlos.
- **Equipos.** Comparte una conversación con personas de confianza, cada una en su propio Haskap, mediante una conexión cifrada de extremo a extremo. Planifica con ellas y ejecuta pasos en el Haskap de un compañero bajo sus propios controles: las herramientas y los ordenadores de varias personas trabajando como uno solo, para un equipo de trabajo o un hackathon ([Equipos](../../guides/crews.md)).
- **Tus modelos, tus máquinas.** Usa un plan de Claude, ChatGPT, GitHub Copilot, Kimi o GLM, una clave de API, OpenRouter o un modelo local ([Proveedores de modelos](../../models/providers.md)). Ejecuta en este ordenador, en una VM dentro de él o en otra máquina que añadas ([Máquinas](../../guides/machines.md)).
- **Cualquiera puede añadir un proyecto.** El catálogo crece mediante pull requests: un proyecto de código abierto añadido como entrada obtiene al instante el sandbox, los límites, las conexiones de modelos y los flujos de trabajo ([Contribuir](CONTRIBUTING.md)).

## Instalación

En Linux necesitas x86-64 con kernel 6.12 o posterior. ARM64 funciona desde el código fuente, pero no se ha verificado de principio a fin. Para la app de Mac, consulta [macOS](../../install/macos.md). El soporte nativo para Windows es experimental y no necesita Docker, WSL ni máquina virtual; consulta [Windows](../../install/windows.md).

### Aplicación de escritorio (.deb)

Descarga el `.deb` desde [Releases](https://github.com/haskap-oss/haskap/releases) y luego:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

O compila tú mismo el paquete desde una copia del código fuente con `make deb`; consulta [Compilar los paquetes](../../install/desktop-app.md#build-the-packages).

Abre **Haskap OSS** desde el menú de aplicaciones. En el primer inicio comprueba este equipo y pregunta qué tamaño instalar (**Light**, **Medium** o **Full**); no se instala nada hasta que elijas. Después te pide que configures el propietario. Para desinstalarla: `sudo apt remove haskap-desktop`.

**Light** es una primera muestra del catálogo: unas pocas entradas que solo necesitan un modelo conectado. **Medium**, la opción por defecto, añade las herramientas del día a día de cada estante, y **Full** es todas las entradas. El equipo de Haskap elige a mano Light y Medium; una entrada nueva va en Full hasta que se revisa. Consulta [Tamaños de instalación](../../install/sizes.md).

### App de Mac

La app de Mac se ejecuta de forma nativa, sin máquina virtual. Descárgala desde [Releases](https://github.com/haskap-oss/haskap/releases) y luego lee [macOS](../../install/macos.md) para saber cómo es la primera apertura, qué se ejecuta en un Mac y cómo se confinan las ejecuciones.

### Desde el código fuente

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` instala lo que falta, comprueba cada descarga contra su hash fijado y abre Haskap en tu navegador. Vuelve a ejecutarlo en cualquier momento para continuar o reparar una instalación. `./setup.sh --required-only` omite las entradas del catálogo y `./setup.sh status` muestra lo que está instalado. Detalles: [Primeros pasos](../../install/getting-started.md).

## Primer inicio

1. Conviértete en el propietario: tu dirección de Gmail, una contraseña de Haskap, una contraseña de aplicación de Gmail y luego el código que Haskap te envía por correo ([Inicio de sesión](../../install/access.md)).
2. Conecta un modelo en **Settings, Models**.
3. Describe lo que quieres en una conversación nueva.

## Documentación

- [Primeros pasos](../../install/getting-started.md)
- [Entradas del catálogo](../../guides/entries.md)
- [Proveedores de modelos](../../models/providers.md) y [reglas de los proveedores](../../models/providers-policy.md)
- [Facturación y límites](../../models/billing-and-limits.md)
- [Seguridad](security.md)
- [macOS](../../install/macos.md)
- [Windows (experimental)](../../install/windows.md)
- [Solución de problemas](../../install/troubleshooting.md)
- [Toda la documentación](../../README.md)

## Libre y no libre

Haskap, y todo lo que hay en este repositorio fuera de `nonfree_upstream/`, es de código abierto. Las entradas cuya licencia no es libre (por ejemplo, solo para uso no comercial) están en `nonfree_upstream/` bajo sus propias licencias, y Haskap pregunta antes de que un plan use una. Nada en Haskap las requiere. Consulta [Entradas libres y no libres](../../guides/entries.md#free-and-non-free-entries) y [Cumplimiento](../../reference/compliance.md).

Licencia: Apache-2.0 ([LICENSE](../../../LICENSE)). [Avisos de terceros](../../../THIRD_PARTY_NOTICES.md).

## Contribuir

¿Quieres ayudar? Lee primero [Contribuir a Haskap](CONTRIBUTING.md): explica qué es Haskap y las reglas que sigue cada cambio.
