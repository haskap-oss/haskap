<p align="center">
  <img src="../../../assets/haskap-oss.png" alt="Haskap logo" width="112">
</p>

<h1 align="center">Haskap</h1>

<p align="center">
  <a href="../../../README.md">English</a> ·
  <a href="../zh-CN/README.md">简体中文</a> ·
  <a href="../es/README.md">Español</a> ·
  <a href="../hi/README.md">हिन्दी</a> ·
  <b>Português (Brasil)</b> ·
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
  Esta é uma tradução do <a href="../../../README.md">documento original em inglês</a>; onde os dois divergirem, vale o inglês.
</p>

<p align="center">
  Agentes e fluxos de trabalho de IA populares de código aberto, executados sem modificações no seu próprio computador Linux ou Mac,
  cada um dentro dos mesmos controles: um sandbox próprio, o seu limite de gastos, e nada é mantido
  até você aprovar.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alfa.** O Haskap roda em Linux e macOS. Espere bugs e mudanças.

## O que ele faz

- **Um catálogo de projetos de código aberto.** Agentes de programação, ferramentas de pesquisa, scanners de segurança,
  pacotes de skills e mais, cada um fixado em uma versão e executado exatamente como seus autores o fizeram
  ([Entradas do catálogo](../../guides/entries.md)).
- **Uma conversa.** Descreva o que você quer. O Haskap pergunta o que precisa, propõe um plano
  com o que está instalado e o executa quando você clica em Start run (iniciar execução).
- **Os mesmos controles para cada entrada.** Cada execução roda em sandbox, usa as suas conexões,
  fica dentro do seu limite de gastos, tem os comandos arriscados verificados e tem o que produziu
  verificado. Você aprova o resultado antes que qualquer coisa seja mantida ([Segurança](security.md)).
- **Seus próprios agentes e fluxos de trabalho.** Peça ao Haskap para criar um agente para uma tarefa que você faz com frequência,
  depois mencione-o com @ em qualquer conversa ou use-o como etapa de um fluxo de trabalho
  ([Agentes](../../guides/agents.md), [Fluxos de trabalho](../../guides/workflows.md)).
- **Seus modelos.** Conecte um plano Claude, ChatGPT, Kimi ou GLM, o GitHub Copilot (experimental), o
  OpenRouter, uma chave de API ou um servidor de modelos local, como Ollama ou llama.cpp, em Settings, Models
  ([Provedores de modelos](../../models/providers.md)).
- **Onde executar.** Execute uma etapa neste computador, em uma VM Linux nele ou em outro computador ou
  servidor que você adiciona em Settings, Machines, todos com os mesmos controles
  ([Máquinas](../../guides/machines.md)).
- **Equipes.** Compartilhe uma conversa com pessoas em quem você confia, cada uma no seu próprio Haskap; o
  Haskap do anfitrião guarda o plano e o executa ([Equipes](../../guides/crews.md)).
- **Dos seus outros dispositivos.** Abra o Haskap no celular ou em outro computador, em casa ou por uma VPN
  como o Tailscale; o trabalho continua rodando neste computador ([Acesso remoto](../../install/remote.md)).
- **Ajuda em cada página.** O botão **?** responde a perguntas sobre o Haskap a partir da própria documentação
  ([Assistente de ajuda](../../guides/help-assistant.md)). As páginas do Haskap estão em 16 idiomas.

## Instalação

No Linux, você precisa de x86-64 com kernel 6.12 ou posterior. ARM64 funciona a partir do código-fonte, mas não
foi verificado de ponta a ponta. Para o app de Mac, veja [macOS](../../install/macos.md). O suporte nativo ao Windows
é experimental e opcional; veja [Windows](../../install/windows.md).

### App de desktop (.deb)

Baixe o `.deb` em [Releases](https://github.com/haskap-oss/haskap/releases) e então:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Abra o **Haskap OSS** pelo menu de aplicativos. Na primeira inicialização, ele verifica este computador e
pergunta qual tamanho instalar (**Light**, **Medium** ou **Full**); nada é instalado até você
escolher. Depois, ele pede que você configure o proprietário. Para removê-lo: `sudo apt remove haskap-desktop`.

### App de Mac

O app de Mac roda nativamente, sem máquina virtual. Baixe-o em
[Releases](https://github.com/haskap-oss/haskap/releases) e então leia [macOS](../../install/macos.md)
para a primeira abertura, o que roda em um Mac e como as execuções são confinadas.

### A partir do código-fonte

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

O `setup.sh` instala o que estiver faltando, confere cada download com o hash fixado e
abre o Haskap no seu navegador. Execute-o de novo a qualquer momento para continuar ou reparar uma
instalação. `./setup.sh --required-only` pula as entradas do catálogo, e
`./setup.sh check` mostra o que está instalado. Detalhes: [Primeiros passos](../../install/getting-started.md).

## Primeira inicialização

1. Torne-se o proprietário: seu endereço do Gmail, uma senha do Haskap, uma senha de app do Gmail e, por fim, o
   código que o Haskap envia para você por e-mail ([Login](../../install/access.md)).
2. Conecte um modelo em **Settings, Models**.
3. Descreva o que você quer em uma nova conversa.

## Documentação

- [Primeiros passos](../../install/getting-started.md)
- [Entradas do catálogo](../../guides/entries.md)
- [Agentes](../../guides/agents.md) e [fluxos de trabalho](../../guides/workflows.md)
- [Máquinas](../../guides/machines.md) e [equipes](../../guides/crews.md)
- [Acesso remoto](../../install/remote.md)
- [Provedores de modelos](../../models/providers.md) e [regras dos provedores](../../models/providers-policy.md)
- [Cobrança e limites](../../models/billing-and-limits.md)
- [Segurança](security.md)
- [macOS](../../install/macos.md)
- [Windows (experimental)](../../install/windows.md)
- [Solução de problemas](../../install/troubleshooting.md)
- [Toda a documentação](../../README.md)

## Livre e não livre

O Haskap, e tudo neste repositório fora de `nonfree_upstream/`, é de código aberto.
Entradas cuja licença não é livre (por exemplo, só para uso não comercial) ficam em
`nonfree_upstream/` sob suas próprias licenças, e o Haskap pergunta antes que um plano use uma delas.
Nada no Haskap depende delas. Veja [Entradas livres e não livres](../../guides/entries.md#free-and-non-free-entries)
e [Conformidade](../../../COMPLIANCE.md).

Licença: Apache-2.0 ([LICENSE](../../../LICENSE)). [Avisos de terceiros](../../../THIRD_PARTY_NOTICES.md).
