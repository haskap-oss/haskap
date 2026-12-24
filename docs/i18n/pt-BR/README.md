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
  Uma fábrica de software de código aberto: os melhores projetos de IA de código aberto, cada um
  usado na parte do trabalho que faz melhor, encadeados em um único pipeline da sua ideia até um
  pull request mesclado. Executados sem modificações no seu próprio computador, cada um dentro dos
  mesmos controles: um sandbox, o seu limite de gastos, e nada é mantido até você aprovar.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alfa.** O Haskap roda em Linux e macOS. Espere bugs e mudanças.

## O que ele faz

Construir software bem exige muitas etapas: dar forma à ideia, planejar, escrever o código,
testá-lo, examiná-lo em busca de problemas de segurança, revisá-lo e entregá-lo. Ferramentas
tudo-em-um fazem algumas dessas etapas bem e deixam o resto em segundo plano. O Haskap entrega cada
etapa a um projeto de código aberto feito exatamente para ela, já usado e testado por muita gente, e
os encadeia em um único pipeline que você executa a partir de uma conversa.

- **Converse antes que qualquer coisa rode.** Comece uma conversa e mencione agentes com @ para
  testar a ideia primeiro: o Critic, o **Red team**, o **Assumption auditor**, o **Novelty analyst** e o
  Reviewer, ou agentes que você mesmo criou. Nada começa até você mandar
  ([Agentes](../../guides/agents.md)).
- **Um plano montado a partir do catálogo.** Descreva o que você quer. O Haskap pergunta o que
  precisa e propõe um fluxo de trabalho com base em 113 entradas do catálogo: agentes de programação
  (OpenCode, Codex, OpenHands, Aider e outros), scanners de segurança (Trivy, Gitleaks,
  OSV-Scanner, Opengrep), ferramentas de pesquisa, documentação e mídia, e pacotes de skills. Cada
  uma é fixada em uma versão e executada exatamente como seus autores a fizeram ([Entradas do
  catálogo](../../guides/entries.md)).
- **Da ideia ao pull request mesclado.** Uma execução constrói a mudança, roda os testes, verifica o
  resultado e o manda para revisão por um modelo de outra família. Você aprova, o Haskap abre o pull
  request e acompanha as verificações e revisões dele até você mesclar. Uma verificação que falha
  oferece **Corrigir** ([Fluxos de trabalho](../../guides/workflows.md)).
- **Os mesmos controles para cada ferramenta.** Cada entrada roda no seu próprio sandbox, com as
  suas conexões, dentro de um único limite de gastos, com os comandos arriscados verificados e o que
  produziu verificado. Nada é mantido até você aprovar ([Segurança](security.md)).
- **Seus próprios agentes e fluxos de trabalho.** Peça ao Haskap para criar um agente para uma
  tarefa que você faz com frequência, ou salve um fluxo de trabalho de que você gostou. Mencione
  seus agentes com @ em qualquer conversa, use-os como etapas e exporte ou importe agentes e fluxos
  de trabalho para compartilhá-los.
- **Seus modelos, suas máquinas.** Use um plano Claude, ChatGPT, GitHub Copilot, Kimi ou GLM, uma
  chave de API, o OpenRouter ou um modelo local ([Provedores de
  modelos](../../models/providers.md)). Execute neste computador, em uma VM nele ou em outra máquina
  que você adicionar ([Máquinas](../../guides/machines.md)).
- **Qualquer pessoa pode adicionar um projeto.** O catálogo cresce por pull request: um projeto de
  código aberto adicionado como entrada ganha na hora o sandbox, os limites, as conexões de modelos
  e os fluxos de trabalho ([Como contribuir](CONTRIBUTING.md)).

## Instalação

No Linux, você precisa de x86-64 com kernel 6.12 ou posterior. ARM64 funciona a partir do código-fonte, mas não
foi verificado de ponta a ponta. Para o app de Mac, veja [macOS](../../install/macos.md). O suporte nativo ao Windows
é experimental, sem Docker, WSL nem máquina virtual; veja [Windows](../../install/windows.md).

### App de desktop (.deb)

Baixe o `.deb` em [Releases](https://github.com/haskap-oss/haskap/releases) e então:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Ou compile você mesmo o pacote a partir de uma cópia do código-fonte com `make deb`; veja [Compilar os pacotes](../../install/desktop-app.md#build-the-packages).

Abra o **Haskap OSS** pelo menu de aplicativos. Na primeira inicialização, ele verifica este computador e
pergunta qual tamanho instalar (**Light**, **Medium** ou **Full**); nada é instalado até você
escolher. Depois, ele pede que você configure o proprietário. Para removê-lo: `sudo apt remove haskap-desktop`.

[Tamanhos de instalação](../../install/sizes.md) lista as entradas de cada tamanho e o espaço em disco que cada um ocupa.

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
`./setup.sh status` mostra o que está instalado. Detalhes: [Primeiros passos](../../install/getting-started.md).

## Primeira inicialização

1. Torne-se o proprietário: seu endereço do Gmail, uma senha do Haskap, uma senha de app do Gmail e, por fim, o
   código que o Haskap envia para você por e-mail ([Login](../../install/access.md)).
2. Conecte um modelo em **Settings, Models**.
3. Descreva o que você quer em uma nova conversa.

## Modos de aprovação

O Haskap verifica o que uma execução produziu antes de qualquer coisa ser mantida. O modo de aprovação decide quanto ele faz sem perguntar a você. Escolha-o no chip ao lado do botão de enviar; **Perguntar** é o padrão.

| | **Perguntar** | **Verificações aprovadas** | **Totalmente automático** |
|---|---|---|---|
| Manter o que uma execução produziu | pergunta a você | mantém se todas as verificações passaram, senão pergunta | mantém e diz o que as verificações encontraram |
| Mudar o plano de uma execução enquanto ela roda | pergunta a você | pergunta a você | muda e avisa na conversa |
| Aumentar o limite de gastos de uma execução ou quantas vezes o plano dela pode mudar | pergunta a você | pergunta a você | aumenta quando o restante vale a pena, e avisa |
| Envio para o GitHub | pergunta a você | pergunta a você | pergunta a você |
| Uma ação de risco **Muito alto**: uma que publica, paga ou não pode ser desfeita | pergunta a você | pergunta a você | pergunta a você |

Em todos os modos, o objetivo e as verificações do final ficam como estão, e o seu teto diário de gastos com chaves de API continua valendo. Um modo novo vale para toda execução cujas verificações terminem a partir daí ([Como o Haskap conduz uma execução](../../guides/workflows.md#haskap-drives-the-run)).

## Documentação

- [Primeiros passos](../../install/getting-started.md)
- [Entradas do catálogo](../../guides/entries.md)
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
e [Conformidade](../../reference/compliance.md).

Licença: Apache-2.0 ([LICENSE](../../../LICENSE)). [Avisos de terceiros](../../../THIRD_PARTY_NOTICES.md).

## Como contribuir

Quer ajudar? Leia primeiro [Como contribuir com o Haskap](CONTRIBUTING.md): ele explica o que é o Haskap e as regras que toda mudança segue.
