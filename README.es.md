<p align="center">
  <img src="assets/haskap-oss.png" alt="Haskap logo" width="112">
</p>

<h1 align="center">Haskap</h1>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="README.zh-CN.md">简体中文</a> ·
  <b>Español</b> ·
  <a href="README.hi.md">हिन्दी</a> ·
  <a href="README.pt-BR.md">Português (Brasil)</a> ·
  <a href="README.fr.md">Français</a> ·
  <a href="README.ja.md">日本語</a> ·
  <a href="README.ko.md">한국어</a> ·
  <a href="README.de.md">Deutsch</a>
</p>

<p align="center">
  <i>Esta es una traducción del <a href="README.md">documento original en inglés</a>; si difieren, prevalece la versión en inglés.</i>
</p>

<p align="center">
  Agentes y flujos de trabajo de IA populares y de código abierto, ejecutados sin modificar en tu propio equipo Linux o Mac,
  cada uno dentro de los mismos controles: su propio sandbox, tu límite de gasto y nada se conserva
  hasta que lo apruebes.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alfa.** Haskap funciona en Linux y macOS. Cuenta con encontrar errores y cambios.

## Qué hace

- **Un catálogo de proyectos de código abierto.** Agentes de programación, herramientas de investigación, escáneres de seguridad, paquetes de skills y más, cada uno fijado a una versión y ejecutado exactamente como lo hicieron sus autores ([Entradas del catálogo](docs/entries.md)).
- **Una sola conversación.** Describe lo que quieres. Haskap pregunta lo que necesita, propone un plan con lo que está instalado y lo ejecuta cuando pulsas Start run.
- **Los mismos controles para cada entrada.** Cada ejecución se hace en un sandbox, usa tus conexiones, se mantiene dentro de tu límite de gasto, pasa sus comandos arriesgados por una comprobación y somete a comprobación lo que produjo. Apruebas el resultado antes de que se conserve nada ([Seguridad](docs/security.es.md)).
- **Tus propios agentes y flujos de trabajo.** Pide a Haskap que cree un agente para una tarea que haces a menudo y luego menciónalo con @ en cualquier conversación o úsalo como paso de un flujo de trabajo ([Agentes](docs/agents.md), [Flujos de trabajo](docs/workflows.md)).
- **Tus modelos.** Conecta un plan de Claude, ChatGPT, Kimi o GLM, OpenRouter o una clave de API en Settings, Models ([Proveedores de modelos](docs/providers.md)).

## Instalación

En Linux necesitas x86-64 con kernel 6.12 o posterior. ARM64 funciona desde el código fuente, pero no se ha verificado de principio a fin. Para la app de Mac, consulta [macOS](docs/macos.md). El soporte nativo para Windows es experimental y hay que activarlo expresamente; consulta [Windows](docs/windows.md).

### Aplicación de escritorio (.deb)

Descarga el `.deb` desde [Releases](https://github.com/haskap-oss/haskap/releases) y luego:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Abre **Haskap OSS** desde el menú de aplicaciones. En el primer inicio comprueba este equipo y pregunta qué tamaño instalar (**Light**, **Medium** o **Full**); no se instala nada hasta que elijas. Después te pide que configures el propietario. Para desinstalarla: `sudo apt remove haskap-desktop`.

### App de Mac

La app de Mac se ejecuta de forma nativa, sin máquina virtual. Descárgala desde [Releases](https://github.com/haskap-oss/haskap/releases) y luego lee [macOS](docs/macos.md) para saber cómo es la primera apertura, qué se ejecuta en un Mac y cómo se confinan las ejecuciones.

### Desde el código fuente

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` instala lo que falta, comprueba cada descarga contra su hash fijado y abre Haskap en tu navegador. Vuelve a ejecutarlo en cualquier momento para continuar o reparar una instalación. `./setup.sh --required-only` omite las entradas del catálogo y `./setup.sh check` muestra lo que está instalado. Detalles: [Primeros pasos](docs/getting-started.md).

## Primer inicio

1. Conviértete en el propietario: tu dirección de Gmail, una contraseña de Haskap, una contraseña de aplicación de Gmail y luego el código que Haskap te envía por correo ([Inicio de sesión](docs/access.md)).
2. Conecta un modelo en **Settings, Models**.
3. Describe lo que quieres en una conversación nueva.

## Documentación

- [Primeros pasos](docs/getting-started.md)
- [Entradas del catálogo](docs/entries.md)
- [Proveedores de modelos](docs/providers.md) y [reglas de los proveedores](docs/providers-policy.md)
- [Facturación y límites](docs/billing-and-limits.md)
- [Seguridad](docs/security.es.md)
- [macOS](docs/macos.md)
- [Windows (experimental)](docs/windows.md)
- [Solución de problemas](docs/troubleshooting.md)
- [Toda la documentación](docs/README.md)

## Libre y no libre

Haskap, y todo lo que hay en este repositorio fuera de `nonfree_upstream/`, es de código abierto. Las entradas cuya licencia no es libre (por ejemplo, solo para uso no comercial) están en `nonfree_upstream/` bajo sus propias licencias, y Haskap pregunta antes de que un plan use una. Nada en Haskap las requiere. Consulta [Entradas libres y no libres](docs/entries.md#free-and-non-free-entries) y [Cumplimiento](COMPLIANCE.md).

Licencia: Apache-2.0 ([LICENSE](LICENSE)). [Avisos de terceros](THIRD_PARTY_NOTICES.md).
