<h1 align="center">Como contribuir com o Haskap</h1>

<p align="center">
  <a href="../../../.github/CONTRIBUTING.md">English</a> ·
  <a href="../zh-CN/CONTRIBUTING.md">简体中文</a> ·
  <a href="../es/CONTRIBUTING.md">Español</a> ·
  <a href="../hi/CONTRIBUTING.md">हिन्दी</a> ·
  <b>Português (Brasil)</b> ·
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
  Esta é uma tradução do <a href="../../../.github/CONTRIBUTING.md">documento original em inglês</a>; onde os dois divergirem, vale o inglês.
</p>

Valeu por dar uma olhada. O Haskap ainda está no começo, e qualquer ajuda, de qualquer tamanho, faz
uma diferença de verdade: um relato de bug, uma correção, uma tradução, trabalho nas versões para
Mac ou Windows, uma nova entrada do catálogo ou um recurso que você gostaria que ele tivesse. Esta
página explica o que o Haskap quer ser, como colocá-lo para rodar e o que esperamos de um pull
request.

## O que estamos construindo

Construir software exige muitas etapas: dar forma à ideia, planejar, escrever o código, testar,
fazer as verificações de segurança, revisar e entregar. Muitos projetos de código aberto fazem uma
dessas etapas muito bem. O Haskap junta todos eles. Cada etapa vai para o projeto que faz isso
melhor, os projetos são encadeados em um único pipeline, e tudo roda a partir de uma conversa, com
os seus próprios modelos e nas suas próprias máquinas.

O Haskap não tenta substituir esses projetos nem refazer o que eles fazem. Ele é a camada em volta
deles: o sandbox, o limite de gastos, as conexões de modelos, os fluxos de trabalho e a etapa de
aprovação no final. Quando um trabalho precisa de um novo tipo de ferramenta, a resposta costuma ser
uma nova entrada do catálogo, e não código novo dentro do Haskap que faça o trabalho sozinho.

## A promessa de onde vem todo o resto

Todo projeto do catálogo deve funcionar exatamente como funciona sem o Haskap: cada recurso, cada
modo e cada agente suportado, em cada conexão de modelo e em cada lugar onde ele pode rodar. Se algo
que um projeto original sabe fazer não funciona no Haskap, isso é um bug no adaptador dele. Por
favor, corrija ou relate, em vez de anotar como uma limitação. Antes de trabalhar em uma entrada,
leia o projeto original com calma (o README, a documentação, a configuração e as opções de linha de
comando), para saber tudo o que ele deveria fazer. Se um recurso precisa de algo que a pessoa tem
que fornecer, como a própria conta ou aceitar uma licença, o Haskap pede isso a ela. O recurso não é
deixado de lado.

Daí vêm algumas regras:

- O código original nunca é modificado. Cada entrada roda o código-fonte original em um commit
  fixado, verificado pelo hash. O Haskap muda o que está em volta de um projeto, não o projeto em
  si.
- Tudo é fixado e nada se atualiza sozinho. Uma versão mais nova do projeto original chega como um
  novo pin, com o adaptador verificado de novo e os testes rodados outra vez.
- Chaves e contas sempre vêm da própria pessoa, pelo sistema de contas do Haskap. Nunca embuta a
  chave de teste ou a credencial padrão de um projeto original.
- Toda entrada recebe os mesmos controles: o sandbox, os limites de gastos e de requisições, a
  verificação de comandos arriscados, as verificações do que ela produziu e a aprovação. Os
  adaptadores só mudam na forma como aplicam isso.
- A segurança é garantida pelo sistema, não pela confiança. Se um sandbox ou uma verificação não
  puder ser configurado, a execução não começa, e nada recorre em silêncio a algo mais fraco. O
  Haskap nunca precisa de privilégios de administrador para o próprio uso.

A gente também se importa muito com a experiência de uso. Qualquer pessoa deve conseguir dizer o
que quer, escolher entre opções simples e entender o que está acontecendo, sem ler um arquivo de
configuração nem abrir um terminal.

## Preparando o ambiente

Você precisa de Linux em x86-64 com kernel 6.12 ou posterior. O macOS também funciona, mas a maior
parte do desenvolvimento acontece no Linux.

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

O `setup.sh` instala o que estiver faltando e confere cada download com o hash fixado. Você pode
rodá-lo de novo quando quiser para continuar ou reparar uma instalação. Ele também compila
as partes do Haskap escritas em Rust (`harness/platform/`), com o seu próprio Rust ou, se ele faltar ou for
antigo demais, com um fixado que ele baixa. Depois de mudar esse Rust, rode-o de novo.

Para experimentar a interface sem nenhuma chave, rode `make demo-empty`. Isso inicia o app de
verdade com agentes roteirizados e substitutos locais, então nada chama um modelo nem sai do seu
computador.

Os testes rodam pelo `scripts/run_tests.py`. Rode os da parte que você mudou, por exemplo:

```bash
.venv/bin/python scripts/run_tests.py -n 4 tests/ui/test_projects_ui.py
```

A suíte inteira precisa passar antes de qualquer coisa ser mesclada. Ela é grande, então você não
precisa rodar tudo enquanto trabalha.

## Como ajudar

**Bugs.** Abra uma issue com o formulário de relato de bug. Conte o que você fez, o que esperava e
o que aconteceu, junto com o seu sistema operacional e como você instalou o Haskap. Correções são
muito bem-vindas, e as pequenas são um ótimo jeito de conhecer o código.

**Mac e Windows.** O Linux vem primeiro, depois o macOS, depois o Windows, e cada um precisa cumprir
a mesma promessa antes de considerarmos pronto. Se você usa um Mac ou um PC com Windows, testar e
corrigir coisas por lá é um dos trabalhos mais úteis agora. O [TO-DO.md](../../../TO-DO.md)
tem os itens em aberto.

**Traduções.** O app está disponível em 15 idiomas, e cada texto dele está traduzido para todos, em
`harness/ui/words/<code>.json` (alguns textos também têm uma versão para Mac). Se você mudar ou
adicionar texto no app, ele também precisa ser traduzido. Falantes nativos revisando as traduções
que já existem ajudariam muito. A documentação fica em inglês, exceto o README, a página de
segurança e este guia, que são traduzidos em `docs/i18n/`. Uma mudança em qualquer um deles precisa
da mesma mudança nas 15 traduções.

**Entradas do catálogo.** Cada entrada é um projeto original fixado em `catalog_upstream/<id>/`
mais um adaptador em `adapters/<id>_adapter/`.
[Como uma entrada é construída](../../guides/entries.md#how-an-entry-is-built) explica cada parte.
Dê uma olhada em um adaptador que já existe para um tipo parecido de projeto antes de começar um
novo. Uma entrada nova vai para a instalação Full; a equipe do Haskap revisa quais entradas merecem um lugar no Light ou no Medium ([Tamanhos de instalação](../../install/sizes.md)).

**Recursos.** Para qualquer coisa maior que uma correção, abra uma issue primeiro, para a gente
conversar sobre como isso se encaixa antes de você investir tempo.

Um recurso novo do próprio Haskap chega como um dos [Experimentos](../../guides/experiments.md): escondido, com as rotas recusadas, até a pessoa instalar os Experimentos, e só sai deles quando a equipe do Haskap decide que está pronto. Uma entrada do catálogo nova ou atualizada, e uma correção, não vão para lá. O [AGENTS.md](../../../AGENTS.md) explica como fazer, para você e para o seu agente de programação.

## Como um projeto entra no catálogo

Adicionar um projeto de código aberto, ou passá-lo para uma versão mais nova, segue sempre as mesmas
etapas:

1. **Leia tudo.** O README, a documentação, a configuração, as opções de linha de comando, os
   plugins, os conectores e os extras opcionais dele, para saber tudo o que ele sabe fazer.
2. **Confira a licença.** Uma licença livre vai para o catálogo principal. Uma licença que não é
   livre, mas ainda permite redistribuí-lo, vai para a área não livre, como o Debian faz. Termos que
   proíbem redistribuí-lo, ou usá-lo junto com outras ferramentas, deixam o projeto de fora.
3. **Fixe-o, sem mudanças.** Importe-o em um commit fixado com `scripts/upstream_import.py` (uma
   tag de versão, quando houver). Só o registro dele, com o hash da árvore, entra no commit. Tudo o
   que ele instala também é fixado por hash, com as atualizações automáticas e a telemetria
   desligadas.
4. **Faça cada recurso funcionar.** Instale o que cada recurso precisa. Cada serviço que ele pode
   usar (um login do GitHub, Sentry, Notion, um provedor de imagem ou de voz) ganha uma conta em
   `adapters/<id>_adapter/accounts.yaml`, listada no `accounts:` do manifesto com a finalidade dela. A
   pessoa conecta a conta uma vez na Configuração da entrada, e as execuções passam a usá-la daí em
   diante. Conectores hospedados são declarados em `pack.remote_mcp`, com OAuth no navegador da
   pessoa quando o serviço usa isso. Hermes Agent e Knowledge Work Data são bons exemplos. Nunca
   marque um recurso como indisponível porque ele precisa de uma conta. Só um bloqueio real, como
   termos de um fornecedor que proíbem isso, vira um aviso no catálogo, com o motivo.
5. **Dê a ele os controles do Haskap.** Ele roda no sandbox com os mesmos limites, verificações de
   comandos, verificações de resultados e aprovação que qualquer outra entrada. Onde o Haskap faz
   algo por conta própria (abrir um pull request depois da sua aprovação, uma versão mais nova como
   um novo pin), isso substitui o jeito próprio da entrada de fazer aquilo.
6. **Faça com que ele seja encontrado.** Adicione a linha dele ao guia do catálogo, as skills e as
   linhas "People ask for this when" (as pessoas pedem isto quando) dele à busca de ferramentas
   (`scripts/tool_search_skills.py`, `scripts/tool_search_lines.py`), as estrelas, os tamanhos e o
   aviso de terceiros dele, e os textos do catálogo dele nos 15 idiomas.
7. **Teste-o.** Adicione testes offline para ele e rode-o de verdade (`scripts/live_entry.py`)
   quando ele usar um modelo, registrando no manifesto dele as requisições que isso levou.

[Funcionalidade completa](../../guides/entries.md#full-functionality)
e [Como uma entrada é construída](../../guides/entries.md#how-an-entry-is-built)
explicam cada parte em detalhe.

## Escrevendo a mudança

- Adicione ou atualize testes para o que você mudar.
- Se a sua mudança deixar código que nada mais usa, apague. "Sem uso" quer dizer que nada que uma
  pessoa consegue alcançar hoje (o app, a linha de comando, um fluxo de trabalho embutido, um
  comando que um agente roda) acaba chamando esse código.
- O Haskap ainda não teve uma versão estável, então não existe código de migração ou de
  compatibilidade para dados que só existiram durante o desenvolvimento. Mude os formatos
  diretamente.
- Todo arquivo começa com um comentário de cabeçalho curto (o caminho dele, para que serve e o que
  o usa), e cada função tem um comentário acima dela. Siga o estilo dos arquivos ao redor do seu.
- Parte do backend do Haskap é uma biblioteca em Rust, `harness/platform/shared/native/`. Ela não tem cópia em
  Python: o resto do Haskap e todo adaptador importam o módulo Python que fica na frente dela (por
  exemplo, `harness/entries/kinds.py`). Adaptadores são escritos em Python.
- Os programas em Rust em `harness/platform/` espelham código Python que continua existindo como alternativa.
  Se você mudar um, mude o outro. Os testes de comparação (`tests/entries/test_exec_guard_rust.py`
  e `tests/entries/test_native_helpers.py`) verificam se eles continuam se comportando igual.
- Na interface, escreva para a pessoa que está usando, com palavras simples. A barra lateral pode
  ficar de qualquer lado, então tudo o que flutua em um canto deve ir para o lado oposto a ela.
  Árabe e hebraico espelham o layout, então confira a sua mudança em um deles também.
- Nunca faça commit de credenciais ou dados pessoais.

## Enviando um pull request

Mantenha cada pull request com uma única mudança. Na descrição, conte o que muda para quem usa o
Haskap e como você testou, incluindo o que você não conseguiu testar, como outro sistema
operacional ou uma conta que você não tem. O modelo de pull request tem uma checklist curta baseada
nesta página.

As mensagens de commit neste repositório são uma frase simples descrevendo o que o Haskap agora
faz. Dê uma olhada no `git log` para ver exemplos.

Se você encontrar um problema de segurança, por favor não publique em uma issue pública. Relate em
particular pelos security advisories do GitHub para este repositório.

Ao contribuir, você concorda que o seu trabalho seja licenciado sob a Apache-2.0, como o resto do
Haskap ([LICENSE](../../../LICENSE)).
