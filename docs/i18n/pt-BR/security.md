# Modelo de segurança

[English](../../reference/security.md) · [简体中文](../zh-CN/security.md) · [Español](../es/security.md) · [हिन्दी](../hi/security.md) · **Português (Brasil)** · [Français](../fr/security.md) · [日本語](../ja/security.md) · [한국어](../ko/security.md) · [Deutsch](../de/security.md)

Esta é uma tradução do [documento original em inglês](../../reference/security.md); onde os dois divergirem, vale o inglês.

Esta página diz o que o Haskap impõe, como, e contra o que ele não protege.
A autoridade é o código: onde esta página e o código divergirem, o código
está certo. O que foi verificado, e até que ponto, está em
[capabilities.md](../../reference/capabilities.md).

## O que o Haskap impõe

**Seu repositório só muda por etapas que você aprova.** Uma execução copia o
repositório (um clone do seu repositório no GitHub, ou um checkout local) para uma
cópia de trabalho e trabalha nela. Suas branches locais, remotes e arquivos não são
alterados. Depois da revisão, cada etapa de Git no GitHub é uma aprovação separada: fazer push
do commit final para uma branch, abrir um pull request (rascunho ou pronto), marcá-lo como
pronto, fazer o merge, ou fazer commit diretamente na branch padrão (avançado). O Haskap
executa cada etapa como aprovada, ou a recusa. Ele nunca faz force-push, só atualiza
uma branch existente por fast-forward e só faz merge quando você
aprova o merge. Em um repositório vazio, o primeiro push também cria a
branch padrão sobre um commit base vazio. Veja
[Publishing](../../guides/workflows.md#publishing).

Quando a pasta de dados está dentro do checkout do Haskap (`<checkout>/haskap-data`),
o Haskap grava um `pytest.ini` no topo das pastas de cópias de trabalho,
worktrees, snapshots e projetos ali, e também o mostra dentro do sandbox.
O pytest para de procurar configurações nesse arquivo, então os testes do seu projeto
nunca carregam o `conftest.py` do próprio Haskap nem as configurações de pytest dele.

**A instalação é fixada.** `./setup.sh` confere o uv que baixa com um
sha256 fixado, instala os pacotes Python a partir de `requirements.lock` com cada
pacote conferido com seu hash, e instala cada runtime (Node, Codex,
Kimi Code CLI, Claude Code, GitHub Copilot CLI, pnpm) e cada entrada do catálogo
só depois de conferir os digests em
`config/toolchains.yaml`. O Google Chrome vem do repositório apt do Google,
cuja chave de assinatura é fixada pela impressão digital. O setup usa sudo só para o apt.

**Os agentes trabalham em um sandbox.** Todo comando que executa agentes roda dentro
do bubblewrap. O terminal de um agente, seu editor de arquivos e seu leitor de arquivos compactados, os
testes do alvo, as verificações do Haskap, os exemplos da documentação e o git em uma cópia
de trabalho também rodam sob Landlock e um filtro seccomp. As verificações de navegador e os
runtimes dos provedores (Claude Code, Codex, Kimi Code CLI, GitHub Copilot CLI) rodam cada um em um sandbox
bubblewrap próprio, sem Landlock nem seccomp. As ferramentas web
(`web_search`, `fetch_url`), o leitor de registros, `delegate`, `think`, `finish`
e a lista de tarefas rodam no próprio processo do Haskap. Onde o confinamento não pode ser
estabelecido, nada é iniciado. Veja [Sandbox](#sandbox).

**As entradas do catálogo rodam sob os mesmos controles.** Cada entrada do catálogo é um
projeto de código aberto fixado e não modificado, iniciado pelo supervisor da execução em um
jail próprio (`harness/entries/broker.py`). É o broker, e não a execução, que decide
o que o jail pode ler e gravar: a instalação da entrada, sua pasta de adaptador
e os locais graváveis da própria execução. As requisições de modelo da entrada passam pelo
proxy de modelos do Haskap com uma concessão que expira se não for mantida viva e é revogada
quando a entrada termina, então os limites de gastos e de requisições se aplicam. Seus comandos passam
pela mesma verificação de comandos arriscados que os de todo agente
(`harness/entries/risk_service.py`), que falha em modo fechado (fail closed). Uma entrada que precisa
alcançar hosts próprios recebe exatamente os hosts que seu manifesto nomeia, por uma única
saída com lista de permissões (`harness/entries/way_out.py`); todo o resto é recusado
e registrado. Um login, pagamento ou compra que o navegador de uma entrada está prestes a
fazer interrompe a entrada até você responder, qualquer que seja o modo de aprovação
(`harness/entries/browser_approval.py`). O corpo da requisição é lido conforme diz seu
Content-Type, e um corpo que não pode ser lido conta como login. Uma aprovação
cobre o mesmo tipo de ação para a mesma origem por 30 segundos. Veja
[entries.md](../../guides/entries.md).

**O acesso à rede é uma permissão nomeada.** Cada processo que o Haskap inicia sobre código em que
não confia recebe uma permissão de rede, decidida pelo que o processo é.
Veja [Permissões de rede](#permissões-de-rede).

**As credenciais nunca chegam a um agente.** As chaves dos provedores ficam no proxy de saída,
as credenciais de assinatura ficam com seu runtime fora do sandbox, e o
token do GitHub fica com o publicador. Veja [Credenciais](#credenciais).

**A revisão do build é cega e independente por padrão.** Cada revisor trabalha em um
snapshot sem histórico do git, nomes de branches ou autor, sob um id opaco de
candidato, e não vê o veredito do outro revisor. Seu terminal e seu editor de arquivos
não conseguem ler o snapshot de outro revisor, a cópia de trabalho de um construtor, a pasta de rascunho de outra
chamada nem os registros da execução: dentro do sandbox da execução, o Landlock
deixa as ferramentas de um agente lerem só o próprio local delas, os arquivos de programa do Haskap e os
do sistema ([O que o kernel impõe](#o-que-o-kernel-impõe)). Um construtor ainda
consegue ler o que outros candidatos da execução fizeram commit, pelo histórico do git compartilhado da cópia
de trabalho. Um fluxo de trabalho pode definir uma etapa de revisão ou julgamento com um valor de
Communication diferente de Blind, mas o Haskap avisa que a revisão não é mais
independente e registra o aviso. A separação por família de modelos continua valendo: um
candidato nunca é revisado pela família do seu construtor, nem pela de qualquer auxiliar cujo
trabalho o construtor aproveitou, em qualquer profundidade. Para um candidato de revisão, que contém código
escrito por construtores anteriores, é preferida uma família que não escreveu nenhuma parte dele;
quando não há uma família assim disponível, o revisor ainda assim nunca é da família
do construtor atual. Os auxiliares do próprio revisor são evidência para o seu único
veredito e nunca contam como revisões independentes adicionais.

**Todo bloqueio conta.** O bloqueio de um revisor impede a aprovação daquele candidato
na rodada, qualquer que seja sua evidência. O Haskap executa de novo a evidência do bloqueio em
um snapshot limpo e registra o resultado (`reproduced`, `witness_passed` ou
`inconclusive`), mas o resultado não muda a decisão.

**As verificações finais não fazem chamadas a modelos.** Tudo em `harness/decide/` é
código simples que não importa nenhum SDK de modelo nem cliente HTTP. As verificações incluem a
suíte de testes no candidato congelado, a verificação de que o novo teste do candidato
falha com a correção revertida, uma varredura de segredos, caminhos da lista de bloqueio, limites de tamanho,
cobertura de revisores e consenso. Todo caminho de decisão falha em modo fechado: um tempo esgotado,
um erro ou uma saída que não pode ser analisada é uma recusa.

**As configurações e os modelos ficam vinculados à execução.** Cada execução salva a definição de fluxo de
trabalho que executa, com um digest de cada configuração com que roda. Uma execução, ou
a retomada de uma, se recusa a iniciar se uma configuração mudou desde que a definição foi
resolvida. Uma execução congela, no Start, o modelo e a conexão de cada agente com
seus substitutos. Uma chamada só troca de modelo ao longo dessa lista e só quando seu modelo
está indisponível ou num limite ([agents.md](../../guides/agents.md#backups)).

**Uma execução alcança os próprios registros e nada mais.** Veja
[Escopo dos registros](#escopo-dos-registros).

**Os registros da execução são verificados antes da aprovação.** A validação pós-execução prova, a partir dos
próprios registros da execução, que ela rodou como configurada. Veja
[Verificações de integridade](#verificações-de-integridade).

**A saída das ferramentas é mostrada sob demanda, com dados sensíveis ocultados.** A visualização ao vivo da página da execução mostra um
resumo de uma linha de cada chamada de ferramenta, nunca sua saída. Quem abre uma
chamada em **Activity** busca a saída dela (`/api/run/<id>/tool-output`), com dados ocultados
por `harness/record/redaction.py` e cortada em 12.000 caracteres, com o corte
indicado. O relatório de solução de problemas usa a mesma ocultação
([troubleshooting.md](../../install/troubleshooting.md)).

**Documentos anexados são dados.** Um PDF ou arquivo de texto anexado a uma conversa
é lido por um worker sob o mesmo confinamento Landlock que o shell de um agente,
sem rede, com limite de tempo e limite de espaço de endereçamento. O Haskap
recebe o texto rotulado como material de referência que não pode mudar suas
instruções nem permissões.

**As ferramentas de Documents leem e consultam; elas não alteram arquivos.** Cada chamada de
Read documents, Query data ou Make charts é um novo processo com o confinamento
das ferramentas de CAD: sem rede, o escopo de leitura do agente, gravações só na própria pasta
de rascunho, e limites de tempo de CPU, memória, tempo, saída e tamanho de arquivo. Um arquivo precisa
estar na própria cópia do agente. Um banco SQLite é aberto somente para leitura, e um
autorizador recusa toda instrução que grava, anexa um banco ou carrega uma
extensão. O Haskap grava um gráfico na cópia de trabalho só para um agente que
pode alterar arquivos ali, e a guarda de caminhos julga esse caminho como uma gravação.

**Agentes e fluxos de trabalho personalizados não recebem mais do que os embutidos.** Um agente personalizado
roda no mesmo sandbox que todo agente, com a mesma guarda de caminhos, os mesmos arquivos
protegidos, a mesma permissão de rede, o mesmo tratamento de credenciais e a mesma contabilização de requisições. Ele
recebe só as ferramentas que tem, e em uma etapa só aquelas que o papel da etapa
permite; sua configuração **Downloads** deixa seus comandos Offline, limitados aos
registros de pacotes ou Open, com ou sem **Web access**. Suas instruções são texto depois das instruções do próprio Haskap: nenhum
texto define uma ferramenta, um caminho, uma permissão de rede ou uma autorização de gasto. Um
fluxo de trabalho personalizado é uma lista de etapas: ele não pode remover a revisão independente, as
verificações finais nem a sua aprovação, e não carrega nenhuma autorização. Um arquivo
importado ou um fluxo de trabalho rascunhado é verificado pelo mesmo validador e nunca traz uma
cadeia de modelos, Web search, contexto de projeto, uso de API paga ou autorização de Git.
Veja [Custom agents](../../guides/agents.md#custom-agents) e
[Custom workflows](../../guides/workflows.md#custom-workflows).

**Toda requisição precisa da sessão do proprietário.** Toda rota, exceto as etapas de
login, precisa da sessão do proprietário, no computador de execução, por um túnel
SSH e pelo gateway HTTPS da mesma forma. Uma sessão precisa da senha do proprietário
e de um código enviado por e-mail para o endereço do proprietário. Veja
[access.md](../../install/access.md#signing-in).

## Sandbox

### O sandbox da execução

Todo comando interno que executa agentes ou código do repositório (uma execução, um
turno de conversa, `sandbox-check` e as verificações do alvo; `SANDBOXED_COMMANDS`
em `harness/cli.py`) se reexecuta dentro do bubblewrap antes de fazer
qualquer coisa (`harness/runtime/sandbox.py`):

* **Uma raiz vazia e somente leitura** que mostra só os locais do sistema de que uma execução precisa
  (`harness/runtime/host_view.py`): `/usr` e os links ao lado dele, as entradas de `/etc`
  que suas ferramentas leem (cada uma listada com o motivo), o resolvedor de DNS onde
  há rede, e a pasta do Google Chrome para as verificações de navegador.
  `/etc/passwd` e `/etc/group` nomeiam só root, você e nobody. Nada em
  `/opt`, `/srv`, `/mnt`, `/media`, `/var` ou no diretório home de outra pessoa
  é mostrado.
* **Pastas que guardam credenciais são negadas por inteiro.** Onde quer que a visão fosse
  mostrar uma delas, `/root`, `/home`, `/run` (sockets de daemons, `/run/user/<uid>` com
  D-Bus, chaveiros e o agente SSH, segredos montados), `/etc/ssl/private`, as
  pastas de chaves privadas em `/etc/pki`, `/etc/ssh` e as pastas de contêineres, clusters
  e credenciais em `/etc` e `/var/lib` são uma pasta vazia somente leitura.
  O que a execução precisa abaixo de uma delas é montado de volta por cima. Um segredo fica
  oculto por causa da pasta em que está, não porque seu nome está listado.
* **Seu diretório home é um tmpfs vazio**, para onde quer que `$HOME` aponte: tanto
  `$HOME` quanto o diretório home que o banco de usuários nomeia ficam ocultos.
* **A pasta de dados do Haskap é substituída por uma vazia**, onde quer que esteja, e só
  o que a execução precisa é recolocado: os próprios registros da execução, sua cópia de trabalho e
  worktrees, seus próprios registros salvos ([Escopo dos registros](#escopo-dos-registros)), seu
  ambiente Python e as toolchains fixadas. Os registros, configurações, chaves de provedores
  e logins de outras execuções não ficam visíveis. Um arquivo de credenciais que ainda
  ficaria visível é substituído por um arquivo vazio, e o sandbox se recusa a
  iniciar se algum puder ser lido.
* **O repositório alvo é mostrado somente leitura**, com seus arquivos dotenv de nível
  superior e seus arquivos parecidos com segredos que o git não rastreia (nomes que casam com
  `gate.secret_paths`, como `certs/dev.key` ou `config/.env.local`) mostrados como
  arquivos vazios. A cópia de trabalho é feita só com arquivos rastreados, então nenhuma verificação
  precisa deles. Um arquivo rastreado parecido com segredo fica na cópia de trabalho, onde só
  a guarda de caminhos se recusa a lê-lo.
* **Um `/tmp` privado e um novo namespace de PID**, para que nenhum processo do host (o servidor
  da UI, o publicador) fique visível em `/proc`.
* **Um ambiente com lista de permissões.** O processo da execução não recebe
  variáveis cujos nomes indicam ou levam a um segredo (`*_TOKEN`, `*_SECRET`,
  `*_PASSWORD`, `*_API_KEY`, `AWS_*`, `KUBECONFIG`, `DOCKER_*` e outras),
  `GITHUB_TOKEN`, `SSH_AUTH_SOCK` nem `DBUS_SESSION_BUS_ADDRESS`. As ferramentas dos agentes
  e as verificações recebem só as variáveis em `PASSED_ENV`
  (`harness/runtime/confine.py`). Um agente não consegue ler o ambiente de outro processo
  por `/proc`.

Lá dentro, `sandbox.verify` confere tudo isso do lado do próprio processo em sandbox,
e o comando se recusa a iniciar se algo ainda estiver alcançável.
`make sandbox-check` imprime o que está e o que não está alcançável, e a plataforma
desta máquina ao lado da verificada.

**PATH.** O sandbox mantém só as entradas do PATH que ele mostra. Uma entrada relativa, uma
pasta oculta ou a pasta de um snap é descartada, e o primeiro registro da execução lista
cada uma com o motivo (`run_start.path_dropped`). Snaps não conseguem rodar em um
sandbox: uma ferramenta básica (`sh`, `bash`, `git`, `env`) que seja um snap é recusada,
e o comando de qualquer outro snap não é encontrado dentro de uma execução.

**Hosts que a lista de permissões não comporta.** Em um computador cujas ferramentas básicas estão
instaladas fora de `/usr` (Nix, Guix), as execuções são recusadas até que
`HASKAP_SANDBOX_WHOLE_ROOT` seja definida com um motivo. O sandbox então mostra a raiz
inteira somente leitura, com as pastas de credenciais ainda ocultas, e o primeiro
registro da execução diz isso (`run_start.host_view`). O Haskap nunca escolhe isso sozinho.

**Índices de pacotes.** `/etc/pip.conf`, `/etc/uv` e as suas próprias configurações de pip e uv
não são mostrados em uma execução, porque podem conter a senha de um índice. Para
instalar a partir de um espelho, defina `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX`
(separados por espaço) ou `HASKAP_PYTHON_TRUSTED_HOST` no ambiente do Haskap.
O Haskap os passa ao uv e ao pip em toda execução. Uma URL que traz um nome de usuário ou
senha não é usada (`harness/runtime/python_index.py`).

### Confinamento das ferramentas dos agentes

Tudo o que um agente controla inicia primeiro por `harness/runtime/confine_check.py`:
o terminal de um agente, seu editor de arquivos e seu leitor de arquivos compactados, os testes do alvo
e as verificações do Haskap, os exemplos da documentação, o git em uma cópia de trabalho, o
sandbox das verificações de navegador e os sandboxes dos runtimes dos provedores. Os auxiliares delegados
e as buscas de auxiliares usam os mesmos caminhos. O Landlock e o filtro seccomp abaixo
se aplicam ao terminal, ao editor de arquivos, ao leitor de arquivos compactados, aos testes e verificações,
aos exemplos da documentação e ao git. Os sandboxes do navegador e dos runtimes são
só bubblewrap.

* **Landlock ABI 6 ou posterior** limita as gravações à própria cópia de trabalho do processo
  ou snapshot de revisão e a um diretório de rascunho, e restringe sinais e sockets Unix
  abstratos ao mesmo confinamento. No sandbox de uma execução, ele também limita o que
  o terminal, o editor de arquivos e os exemplos da documentação de um agente leem: não as
  outras cópias de trabalho, snapshots e pastas de rascunho da execução, seus registros, sua
  pasta de tarefas nem o `/tmp` privado da execução; só o próprio local deles, a pasta do git
  da própria worktree, o checkout, o interpretador, as toolchains
  e os arquivos do sistema. O local de um papel que só lê o repositório
  (pesquisa, o planejador, um Evaluator sem candidato) é a cópia de trabalho
  da execução. Ele não consegue ler as worktrees dos construtores dentro dela (a pasta de trabalho
  de cada candidato, inclusive arquivos sem commit, desta execução e de execuções pausadas).
  Ele consegue listar os nomes nelas, porque o Landlock dá o direito de listar uma
  pasta a tudo o que está abaixo dela. Ele consegue ler os commits do histórico do git
  da cópia. Um revisor lê só o snapshot do candidato que recebeu.
* **Um filtro seccomp com notificação ao espaço de usuário (user notification)** envia todo `connect`, `bind`
  e `listen` a um supervisor fora do processo
  ([O que o kernel impõe](#o-que-o-kernel-impõe)).
* **Falha em modo fechado.** Onde o bubblewrap está ausente ou falha, o Landlock está abaixo da ABI 6,
  não há filtro seccomp para a máquina ou não há notificação ao espaço de usuário do seccomp,
  ou a visão do host não pode ser restringida e nenhuma alternativa foi declarada, o início é
  recusado com o motivo (`ConfinementRefused`) e nada roda.
* **Verificado depois do início.** O processo confinado confere se `no_new_privs`
  está definido e se seu domínio Landlock lhe recusa enviar um sinal a quem o iniciou, e
  se recusa a executar seu comando caso contrário. O terminal de um agente é verificado de
  fora assim que seu shell está no ar. O terminal tmux do SDK (cujo painel é um
  `/bin/bash` não confinado) é substituído pelo terminal confinado do Haskap
  (`harness/agents/confined_terminal.py`), que refaz toda sessão como o
  shell confinado.
* **Uma sonda a cada início de execução.** Cada execução inicia uma sonda por cada
  confinamento (uma verificação, e um terminal sem rede, só com registros de pacotes e
  aberto) e registra o resultado como `run_start.confinement`. Uma execução cuja sonda
  falha é recusada, e a recusa é registrada.

Uma execução cujos registros mostram uma ABI do Landlock abaixo de 6 (`run_start.tool_confinement`)
não é oferecida para aprovação: seus agentes poderiam ter escrito o log dela.

### Onde o Haskap inicia processos

"Conteúdo de agente" é qualquer coisa que um agente ou o repositório decide: seus arquivos, sua
configuração do git, os comandos de um modelo, um pacote baixado.

| O que inicia | Conteúdo de agente | Fronteira |
|---|---|---|
| Uma execução, uma retomada, um turno de conversa, um rascunho de mensagem de commit | inicia agentes | sandbox de execução do bubblewrap (`--unshare-pid --unshare-ipc --die-with-parent --new-session`), depois a sonda da execução |
| `sandbox-check` e as verificações do alvo | o código do alvo | o mesmo sandbox de execução; não fazem chamada a modelo e não recebem chave de provedor |
| O terminal de um agente, no início e depois de cada reset | sim | `confine.py` (Landlock, seccomp) sob o supervisor de conexões dele; verificado depois do início |
| O editor de arquivos e o leitor de arquivos compactados | os arquivos que leem | `confine.py` sem rede |
| Os testes do alvo, as verificações do Haskap e suas reexecuções, as instalações Python da execução, os leitores de anexos (`harness/runtime/untrusted.py`) | sim | `confine.py` com a rede do seu tipo |
| Exemplos da documentação e `--help` documentado | sim | `confine.py` sem rede |
| git em uma cópia de trabalho ou worktree | sua configuração e seus atributos | `host_git.run_confined` (Landlock, sem rede), inclusive leituras. `host_git.run` (configurações de comando desligadas, sem configuração global) é usado só em repositórios que o Haskap criou: clones gerenciados, cópias limpas e o armazenamento de commits |
| Verificações de navegador: a aplicação, sua preparação, o Chrome | sim | bubblewrap sem rede, exceto seu próprio loopback (`--unshare-net`) |
| Claude Code, Codex, Kimi Code CLI, GitHub Copilot CLI | saída do modelo | cada um em seu próprio sandbox bubblewrap (`--unshare-pid --unshare-ipc --die-with-parent --new-session`, home oculto), sem Landlock nem seccomp, na rede do computador (GLM: só `api.z.ai`) |
| Uma entrada do catálogo | sim | seu próprio jail, iniciado pelo broker de entradas da execução fora do sandbox da execução, com a verificação de comandos arriscados e o proxy de modelos ([As entradas do catálogo rodam sob os mesmos controles](#o-que-o-haskap-impõe)) |
| Uma etapa de Git (push, pull request, merge) | não | a sua conta; ela guarda o token do GitHub |
| O OpenHands SDK dentro de uma execução | o workspace | seus mecanismos de plugins e de descoberta são desligados; seu terminal tmux é substituído pelo confinado |
| Setup: uv, os runtimes fixados, o Chrome por `sudo apt-get` | não (digests fixados) | o seu shell, quando você executa `./setup.sh` |
| O servidor da UI, a demo | não | a sua conta |

### Escopo dos registros

Antes de um sandbox iniciar, seu supervisor decide para quais registros salvos o comando
é (`harness/runtime/record_scope.py`). O sandbox mostra uma visão da
pasta de tickets que contém só esses:

| Comando | Pasta de tickets dentro | Pasta de execuções dentro | Locais de trabalho compartilhados dentro |
|---|---|---|---|
| um turno de conversa | sua própria transcrição, respostas transmitidas e anexos; sua tarefa, se tiver uma | sua própria execução de especificação | seu repositório alvo (ou novo projeto), somente leitura |
| uma execução | a tarefa a partir da qual foi iniciada, a conversa que a escreveu e seus anexos, somente leitura | sua própria execução | seu repositório alvo, somente leitura; sua cópia de trabalho, worktrees e pasta de snapshots, graváveis |
| uma retomada | a tarefa que sua origem registrou, com aquela conversa e seus anexos, somente leitura | sua própria execução; as execuções que ela continua, somente leitura | como uma execução, na cópia de trabalho que sua origem usou |
| `sandbox-check` e as verificações do alvo | nada | nada | o repositório alvo, somente leitura |

As cópias de trabalho, worktrees, snapshots de revisão, novos projetos e
clones gerenciados de todas as outras execuções ficam ocultos.

**O que o leitor de registros mostra a cada agente.** Dentro da própria execução, um agente
lê registros só pela ferramenta somente leitura `run_records`
(`harness/context/records_tool.py`), a partir de uma lista de permissões. Cada escopo pertence ao
papel de quem chama:

* Um agente que escreve a mudança (qualquer um exceto um revisor, o Evaluator e
  os auxiliares deles) nunca lê os registros próprios dos revisores ou do Evaluator:
  suas buscas, respostas, vereditos de revisão e registros dos auxiliares aparecem como uma
  linha oculta. O produtor de um loop ainda lê as notas e a
  evidência do Evaluator no estado do loop, que são o feedback do loop.
* Um revisor de segurança ou de arquitetura lê os próprios registros e os dos seus auxiliares, nunca
  os da outra revisão nem os do Evaluator.
* O Evaluator lê todos eles, exceto em uma avaliação de confirmação (Refine
  contra a confirmação de uma rubrica), que não recebe `run_records` e recebe um briefing sem
  notas anteriores.

Essas regras decidem o que a ferramenta retorna. Assim como o cegamento da revisão, elas
não são uma fronteira de leitura (o Landlock limita gravações, não leituras). Lá dentro, uma busca por id (uma conversa, um
anexo) também é conferida com a lista do comando: um id conhecido ou adivinhado
é recusado e registrado no `record_refusals.jsonl` da execução. O que um turno grava
que precisa da pasta inteira (o número de série de uma nova tarefa, a transcrição verificada)
é feito pelo supervisor fora do sandbox. O histórico da UI, fora de todo
sandbox e atrás da sessão do proprietário, ainda lista todas as conversas.

**Contexto de projeto.** Um turno de conversa não consegue abrir o índice do projeto nem
outra conversa. Seu supervisor responde às requisições do turno por
[contexto de projeto](../../guides/workflows.md#project-context) fora do sandbox, só para
a própria conversa do turno, e confere naquele momento se a conversa
e cada fonte estão no mesmo projeto, não estão na Trash, não foram excluídas e continuam
compartilhadas. Um turno não pode nomear outra conversa ou projeto. Os itens são
texto citado com os segredos removidos. Eles não dão nenhuma permissão: ferramentas, provedores,
gastos, busca na web, aprovações e autorização de Git são decididos por código que
não os lê.

### Arquivos protegidos

Os arquivos e pastas que a tarefa lista em *Protected files* são montados somente leitura
em todo workspace onde aparecem (as worktrees dos construtores e dos auxiliares, a do
engenheiro de testes, os snapshots dos revisores, as árvores em que rodam as verificações do candidato)
antes que o shell de um agente, seu editor de arquivos ou uma verificação inicie ali. As pastas
acima de um caminho protegido viram pontos de montagem, então não podem ser renomeadas. Nenhum
processo consegue alterar, truncar, substituir, renomear ou excluir um arquivo protegido: a
gravação falha com "Read-only file system" ou "Device or resource busy". As
montagens são feitas de fora pelo supervisor do sandbox; nenhum processo lá dentro
tem os direitos de fazê-las ou desfazê-las (`harness/runtime/protected_fs.py`,
`protect_mounts.py`). Onde elas não podem ser feitas, o agente não é iniciado.
O sandbox pode mostrar uma pasta do host em dois caminhos (uma pasta de dados alcançada
por um link simbólico que o sandbox não mostra é montada como escrita e
como resolvida). O supervisor então monta o arquivo somente leitura em cada caminho: ele
os encontra pelo número de dispositivo e de inode, não pelo nome. Em um fluxo de trabalho em loop, os
arquivos e testes do avaliador e a rubrica também são entradas protegidas.

As recusas da guarda de caminhos e a verificação final `protected_files` (que recusa
um candidato cujo diff toca um caminho protegido) continuam como salvaguardas. A
**Activity** da execução mostra cada tentativa em palavras simples.

Limites: o supervisor precisa ter permissão para entrar nos namespaces do sandbox (uma política
do host que negue isso interrompe os agentes de uma tarefa com arquivos protegidos); uma
renomeação através de um desses pontos de montagem falha com EXDEV, então `mv` e `git mv`
para a pasta de um arquivo protegido copiam ou falham; um caminho protegido que é um
link simbólico protege seu destino, mas o link pode ser substituído (a verificação
final pega isso); e a cópia descartável da aplicação usada pelas verificações de navegador não é
coberta. Lockfiles, arquivos de CI e os outros caminhos da lista de bloqueio não são
somente leitura em um workspace: a guarda de caminhos recusa uma chamada de ferramenta que nomeie um deles,
e a verificação final `denylist_paths` recusa um candidato que altere um deles. Uma
mudança que o git registra sem mudança no disco (por exemplo
`git update-index` com `--skip-worktree`) é recusada pela verificação final
`protected_files`. As máscaras para arquivos não rastreados parecidos com segredos no repositório
alvo cobrem só nomes em `gate.secret_paths`; elas não cobrem um
link simbólico, um arquivo não rastreado em um repositório git aninhado, nem
o próprio checkout do Haskap quando ele é o alvo.

### Guarda de caminhos

A guarda de caminhos (path guard, `harness/runtime/pathguard.py`) é um hook em toda chamada de ferramenta.
Para um revisor, um papel somente leitura e um auxiliar com permissões de leitor ou
revisor, ela recusa chamadas que nomeiem um caminho fora do próprio
workspace do agente. Ela não prende um construtor nem o auxiliar de um construtor à sua worktree:
o Landlock limita onde eles podem gravar, não o que podem nomear ou ler. Para
todo agente, ela recusa chamadas que nomeiem um caminho da lista de bloqueio (configuração
de CI, manifestos de implantação, segredos, lockfiles, o próprio código de decisão
do Haskap), e chamadas que leiam um arquivo que contém credenciais
(`gate.secret_paths` em `config/pipeline.yaml`: `.env*`, chaves, certificados,
`*.tfvars`, pastas `secrets/` e afins). Um agente pode ler workflows de CI,
Dockerfiles e definições de implantação. Cada decisão é uma linha no
`hooks.jsonl` da execução. O executor de hooks do SDK falha em modo aberto, então o gate confere a
lista de bloqueio de novo contra o diff final.

### O ambiente Python da execução

Cada execução tem seu próprio ambiente Python, criado com o uv fixado em
`haskap-data/run-envs/<run>/` (uma retomada continua no da sua primeira execução). Só o
sandbox daquela execução o monta (`harness/runtime/run_python.py`). Agentes com
terminal o têm em primeiro lugar no PATH e podem instalar nele (`uv pip install`,
ou `pip`, que ali é o pip do uv). O Haskap instala nele o que uma árvore declara
antes do primeiro agente e antes das verificações de cada candidato, confinado como qualquer
outra execução do código do alvo. Cada candidato tem seu próprio ambiente
(`run-envs/<run>/candidates/<candidate>/venv`), então candidatos construídos ao mesmo
tempo não conseguem alterar os pacotes uns dos outros. As verificações veem seu ambiente
somente leitura, e toda verificação registra o ambiente em que rodou. Um lockfile Python
na árvore é instalado nas versões exatas; em uma passagem de bastão, o Haskap reconstrói o
ambiente do candidato entregue a partir da árvore dele e bloqueia em uma dependência que é
usada mas não declarada, ou declarada mas não instalada. Exclua `run-envs/<run>`
para recuperar o espaço quando a execução terminar.

### Verificações de navegador

A aplicação em teste e um Chrome headless rodam juntos em um sandbox bubblewrap
sem rede, exceto seu próprio loopback (`--unshare-net`), iniciado pelo
supervisor da execução de fora do sandbox da execução. O navegador começa com um
perfil vazio, e um filtro de requisições registra tudo o que a página tentou carregar
de outro lugar. Os comandos de inicialização rodam só nesse sandbox, em uma cópia do
candidato, em portas que o Haskap escolhe. Quando a sessão termina, o grupo de processos
de cada serviço é encerrado, depois cada outro processo que se comprova ser da sessão (iniciado a partir
dela, ou portando seu token). Cada sinal passa por um pidfd aberto antes de o
processo ser verificado (o de um serviço, quando ele inicia), então um processo que pegou um
pid reutilizado nunca recebe o sinal.
Qualquer outra coisa que reste no namespace de PID do sandbox termina com o namespace.

Uma preparação Node que instala o que seu lockfile fixa alcança pacotes npm
só enquanto essa etapa roda, por um relay fora do sandbox
(`harness/specialists/deps.py`). O relay responde a requisições de pacotes e tarballs
a partir do cache do computador de execução, busca o que falta em um único registro
upstream e não repassa nenhum cabeçalho que o cliente enviou. O npm roda com configuração
de usuário e global vazia e scripts de instalação desligados, e confere cada tarball com o
hash de integridade do lockfile. O pnpm é a versão fixada, executado com
`--ignore-scripts --ignore-pnpmfile`; ele instala a versão 9.0 de lockfile, e um
lockfile mais antigo ou um layout de workspace que instalaria algo diferente do declarado é
recusado com uma explicação antes que qualquer coisa rode.

### Tempo de vida dos processos

Tudo no sandbox de uma execução termina com a execução: o namespace de PID do sandbox
morre com seu supervisor. O grupo de processos de uma verificação, e qualquer processo que
porte seu token, é morto quando a verificação termina. Uma verificação e o git confinado também
terminam, com tudo o que iniciaram, assim que o processo que os iniciou deixa de existir
(`confine.py --parent`). Os jobs em segundo plano do terminal de um agente terminam quando seu shell
termina. O sandbox de um runtime de provedor morre com o processo que o iniciou.

**Stop** envia SIGTERM a uma execução, para que ela possa gravar seu registro, e mata o que
ainda estiver rodando cinco minutos depois. Uma execução sobrevive à UI que a iniciou. A UI
registra a identidade de processo de cada execução (pid, o horário de início desse pid segundo o kernel,
o boot id e um token que só aquele processo tem) e mantém um lock sobre ela
(`harness/runtime/run_control.py`); uma UI posterior assume o controle de uma execução cuja
UI deixou de existir (`control_reattached`), e uma execução cujo processo deixou de existir sem seu
`run_end` é registrada como `run_orphaned` e recebe a oferta de **Resume**. Uma execução, retomada
ou continuação que a UI inicia roda sob um processo guardião
(`harness/runtime/run_keeper.py`). O guardião lidera a própria sessão da execução e
é o child subreaper dela, então todo processo da execução continua sendo seu descendente. Quando
a execução termina, o guardião encerra o que a execução deixou. Enquanto a execução vive, o
guardião grava uma lista dos processos da execução (pid e horário de início) quando a lista
muda, conferida a cada meio segundo. Se o próprio guardião for morto, uma UI posterior
usa essa lista e a sessão registrada para encerrar o que restou. Um processo que
iniciou menos de meio segundo antes disso, ou qualquer processo quando a lista está
ausente ou danificada, não recebe sinal. Um processo que nenhum registro comprove ser da
execução não recebe sinal. Um turno de conversa e uma etapa de Git
têm um registro de controle, mas não têm guardião. Um rascunho de mensagem de commit não tem nenhum dos dois;
ele termina com a UI que o iniciou. O Haskap só envia sinal a um processo de uma
execução depois de conferir a identidade do processo por um pidfd. Em um
kernel sem sinais de grupo por pidfd, ele sinaliza o grupo pelo número só enquanto
o processo conferido ainda roda.
A UI recolhe os filhos que inicia assim que eles terminam
(`harness/runtime/child_reaper.py`).

## Permissões de rede

### Rede por processo

Todo processo que o Haskap inicia sobre código em que não confia recebe uma permissão de
um conjunto fixo, decidida pelo que o processo é (`harness/runtime/untrusted.py`,
`NETWORK` e `permissions()`). O lugar onde ele roda não lhe dá nada a mais.

* **none**: nenhum socket de internet (nem TCP, nem UDP, nem raw), e sockets Unix
  só nos seus próprios locais.
* **registries**: os registros de pacotes, por nome, pelo proxy com lista de permissões
  do Haskap (`terminal_net.AllowListProxy`): o PyPI e
  `files.pythonhosted.org`, o registro npm, e os índices que
  `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX`, `HASKAP_NPM_UPSTREAM` e
  `UV_DEFAULT_INDEX` nomeiam. Um índice configurado no loopback é alcançado diretamente,
  e no loopback o processo alcança o que ele mesmo escuta. Sem UDP e sem
  DNS próprio: o proxy resolve os nomes dos registros.
* **browser-app**: um namespace de rede próprio: a aplicação e o Chrome no
  seu próprio loopback e, para uma preparação Node, o relay do npm em um socket
  Unix.
* **app**: só os endereços informados de uma aplicação que o Haskap iniciou neste
  computador (`terminal_net.TARGETS`, lista de permissões de app do `confine_net`); todo outro
  endereço é recusado, e sem endereço informado ele não alcança nada. O agente Attacker
  do fluxo de trabalho Test security recebe este modo, dentro de um namespace de rede
  selado (veja "O alvo selado" abaixo) que faz dele todo o alcance do
  terminal. Como um processo no sandbox da execução não consegue entrar em um
  namespace, o shell desse terminal roda do lado do supervisor (o broker da
  execução), em sandbox e ligado ao namespace selado.
* **open**: a rede do sandbox da execução, com os limites abaixo. Só o
  terminal de um agente cuja configuração **Downloads** efetiva é **Open** a recebe.
* **loopback**: só as portas de loopback em que a sua própria árvore de processos escuta (ela pode
  escutar no loopback, e seus processos auxiliares podem conversar entre si ali);
  nenhum endereço de internet, nenhum endereço de LAN, nenhum outro serviço deste computador. Só
  o servidor de modelo de um modelo local que o Haskap executa a recebe
  (`harness/local_llm/server.py`), que além disso só grava em sua pasta de rascunho,
  não lê nada do Haskap além das pastas do seu runtime e do seu modelo, e roda em um
  escopo do systemd limitado à memória do modelo. O proxy de modelos do Haskap é seu único
  cliente: toda requisição ainda passa pelos limites e registros do proxy.

| O que roda | Permissão |
|---|---|
| A suíte de testes do alvo, a testemunha de um revisor, e as reexecuções de qualquer um deles pelo Haskap (eficácia, evidência, medição, completude, relatório de testes) | registries |
| As instalações, pelo Haskap, do que uma árvore declara | registries |
| Criar o ambiente Python da execução, o `--version` de um executor, ler um anexo | none |
| Exemplos da documentação e `--help` documentado | none |
| git em uma cópia de trabalho (e qualquer filtro que ele nomeie), o editor de arquivos, o leitor de arquivos compactados | none |
| Verificações de navegador | browser-app |
| O terminal de um agente | none (Downloads Offline), registries (Downloads Registries only), open (Downloads Open) |

A configuração de busca na web da execução não decide nenhuma dessas linhas: a busca na web e o
leitor de páginas são ferramentas do próprio Haskap ([research.md](../../guides/research.md#who-may-search)),
e só **Downloads** abre o terminal de um agente. Desligada, a busca
na web não tira nenhuma instalação nem verificação de navegador; ligada, não dá a nenhuma verificação nem
terminal nada a mais. Nenhuma lista de permissões contém um
provedor de modelos nem um provedor de busca, e nenhuma verificação recebe uma chave de provedor nem um
segredo de sessão. Um endereço de metadados de nuvem (`169.254.169.254`, `169.254.170.2`,
`fd00:ec2::254`, `100.100.100.200`) é recusado em todos os modos, inclusive no terminal
open. Um início que não nomeie rede, ou um tipo de processo para o qual o Haskap
não tem entrada, é recusado antes que qualquer coisa rode.

Uma conexão recusada é informada na própria saída de erro do processo, uma vez por
endereço, por exemplo: `haskap: connection to 10.20.30.40:80 refused (a private
or local network address): ...`. O início de uma execução registra a tabela e os
registros de pacotes que ela alcança (`run_start.network`, `run_start.network_hosts`), lidos
de novo a cada início, inclusive o de uma retomada. Cada chamada de agente registra o modo do seu terminal
e o que ele permite (`role_started.terminal_network`, `terminal_hosts`,
`terminal_private_hosts`, `terminal_notes`).

As requisições de modelo não passam por um terminal. As requisições em uma API paga passam
pelo proxy de saída, que guarda a chave. Os runtimes de assinatura chamam seu
provedor diretamente a partir do próprio sandbox ([Credenciais](#credenciais)).

### O alvo selado

O Test security testa a cópia de uma aplicação que o Haskap inicia neste
computador. Ele executa essa cópia, e os terminais dos agentes de teste, dentro de um namespace
de rede selado: um namespace de rede privado por execução
(`harness/runtime/sealed_net.py`). Como um processo no próprio sandbox de uma execução
não consegue criar nem entrar em um namespace, o namespace é criado do lado do supervisor,
e os shells que entram nele também rodam ali: a aplicação iniciada (pelo
único caminho de inicialização de app que a validação de navegador usa), o processo confinado de cada
reexecução de prova e o terminal ao vivo de cada Attacker são iniciados pelo broker da execução,
em sandbox e ligados ao único namespace.

O que o alvo selado permite: a aplicação iniciada faz bind no seu loopback, e um
terminal de teste (ou uma prova) alcança o endereço dessa aplicação. Nada mais é
alcançável, nem a partir de um terminal nem a partir da própria aplicação:

* sem internet: o namespace não tem rota para fora do loopback, então um host público é
  recusado antes que qualquer pacote seja enviado;
* sem loopback do host: os próprios serviços do Haskap (a UI e suas portas) e todo outro
  serviço no loopback deste computador estão em outro namespace, então ficam
  inalcançáveis;
* sem rede local, sem DNS e sem endereço de metadados de nuvem;
* uma segunda porta dentro do namespace, que não seja a da aplicação, é recusada pela
  regra de app (defesa em profundidade: o namespace sozinho deixaria seus membros alcançarem
  uns aos outros, então o terminal também roda em modo app, lista de permissões de app do `confine_net`,
  que permite só o endereço da aplicação iniciada).

Por quê: os agentes de teste injetam entradas arbitrárias em uma aplicação que está sendo testada em busca de
fraquezas. O namespace selado garante que o que quer que eles ou a
aplicação façam não consiga alcançar um terceiro, os outros serviços da pessoa nem o
próprio Haskap: não há nada a alcançar além da cópia iniciada. O shell do terminal de um
Attacker também recebe o isolamento de sistema de arquivos da própria execução (sua cópia de trabalho
somente leitura, os dados do Haskap e a pasta home ocultos, gravando só na sua pasta de rascunho),
o mesmo sandbox bubblewrap que a aplicação iniciada recebe, então ele não consegue ler pastas
de dados nem segredos do home mais do que a aplicação consegue. Se o namespace
não puder ser criado ou não for possível entrar nele, a etapa é recusada como bloqueio em vez de rodar
sem contenção. O encerramento termina todo shell, a aplicação e o
namespace, sem deixar processo, namespace ou thread.

Um Attacker lê o código da aplicação e sonda ao vivo a cópia iniciada a partir do
seu terminal; ele não altera nenhum arquivo. O Haskap reexecuta cada prova que ele devolve contra uma
cópia selada nova, a verdade de referência que decide quais achados seguem adiante.

### Terminais dos agentes

* **none**: um agente cujo **Downloads** efetivo é **Offline**.
* **registries**: um agente cujo **Downloads** efetivo é **Registries only**,
  qualquer que seja seu **Web access**, a busca na web da execução e o que Settings permite, e um
  terminal que nenhuma chamada decidida configurou (o registro da sua chamada diz isso). Instalações com `pip`, `uv`
  e `npm` funcionam; `curl` para uma página web não funciona, e nem uma
  conexão com outro programa neste computador.
* **open**: um agente cujo **Downloads** efetivo é **Open** naquela etapa
  (`terminal_net.decide`, `network_of`; a cópia da execução de um agente personalizado é lida).
  A execução mantém o valor que tinha no Start. `pip`, `git` e `curl` funcionam, e UDP também. Isso está dentro da política dele; não é uma fronteira
  de saída. No loopback, ele ainda alcança só o que seus próprios processos escutam,
  e a porta 53 em qualquer endereço de loopback (consultas de nomes), e sockets Unix só nos
  seus próprios locais e na pasta do resolvedor do sistema, então nunca
  o orquestrador do Haskap, o proxy de modelos nem os sockets do Haskap. Sockets raw, SCTP e
  UDP-Lite são recusados.

O terminal de um auxiliar nunca recebe mais do que o do seu líder. Em todos os modos, um servidor que o
terminal inicia escuta só no loopback. Um socket UDP ainda pode fazer bind na porta 0 em
qualquer endereço.

### O que o kernel impõe

`harness/runtime/confine_net.py` instala um filtro seccomp na árvore de processos
e executa um supervisor fora dela:

* O supervisor decide todo `connect`, `bind` e `listen`. Ele copia o
  socket e o endereço e faz a chamada ele mesmo na sua cópia, então uma thread
  que altere o endereço depois da verificação não ganha nada.
* Para um processo só com registros de pacotes, uma conexão de internet é feita só para o
  endereço e a porta exatos do proxy, ou para um endereço de loopback em que todo
  socket em escuta que poderia aceitá-la pertence a um processo deste terminal ou
  verificação. Não para outra porta de loopback, o resolvedor local (`127.0.0.53`), os próprios serviços do Haskap, os servidores de outro
  agente, nem um endereço privado, link-local, CGNAT ou público. Um processo sem
  rede não faz conexão de internet nenhuma.
* Um `bind` em `0.0.0.0` ou `::` é feito no loopback em vez disso, então uma aplicação
  funciona por `127.0.0.1` e `localhost` e nenhum outro computador a alcança. Um
  `bind` em um endereço de LAN ou público deste computador é recusado (EACCES).
* Um socket Unix só é conectado quando seu arquivo fica abaixo de um local em que o
  processo pode gravar. O supervisor abre o arquivo e conecta por esse
  arquivo aberto, então um caminho alterado depois da verificação não alcança mais nada.
* Processos só com registros de pacotes e sem rede: nada de UDP, raw ou outras famílias de sockets,
  nada de sockets Unix de datagrama, netlink só para informações de roteamento. Todos os modos:
  nada de io_uring e nada de TCP Fast Open.
* As configurações de proxy são definidas pelo Haskap, e as herdadas são descartadas. Um processo que
  as remova, ou as aponte para outro proxy, não alcança nada a mais: a
  fronteira é o filtro, não a configuração.
* Se o supervisor falhar, a chamada é recusada. Se o supervisor for morto,
  o shell vai junto. Sem notificação ao espaço de usuário do seccomp, o processo não
  inicia; ele nunca recai para o modo aberto.

### O que o proxy com lista de permissões impõe

`terminal_net.AllowListProxy`, no orquestrador, atende os terminais só com registros de pacotes
e verifica:

* O destino do `CONNECT`, ou o host de uma requisição HTTP simples, é comparado por nome
  com a lista de permissões depois da normalização (maiúsculas e minúsculas, um ponto final, IDNA). Um
  endereço literal em qualquer forma é recusado, a menos que um índice configurado seja nomeado por
  esse literal.
* O proxy resolve o nome uma vez e o recusa quando qualquer endereço é de loopback,
  privado, link-local, CGNAT, multicast, reservado ou não especificado. Ele se conecta ao
  endereço que verificou, então DNS rebinding não ganha nada. Um espelho corporativo em um
  endereço privado só é alcançado quando `HASKAP_PRIVATE_INDEXES` o nomeia.
* Porta 443 para os registros públicos; para um índice configurado, a porta que sua URL
  nomeia.
* Um túnel precisa transportar TLS cujo ClientHello nomeie o próprio host do túnel (SNI)
  exatamente uma vez e não peça um ClientHello criptografado (ECH ou ESNI).
  Caso contrário, o proxy fecha o túnel e o registro não recebe nada. Isso
  impede domain fronting por SNI.
* Um redirecionamento é devolvido ao cliente, nunca seguido.

### O que não é garantido

* Dentro de um túnel, só o primeiro ClientHello é lido. O Haskap não descriptografa
  TLS, então uma CDN que roteia pelo `Host` HTTP criptografado ainda pode servir
  outro dos seus sites. É o cliente, não o proxy, que verifica o
  certificado do servidor.
* Um registro permitido pode servir qualquer pacote que hospede, e uma instalação executa o
  próprio código do pacote dentro do processo confinado.
* O servidor de loopback de um agente fica protegido dos terminais de outros agentes, não de
  programas fora do confinamento do Haskap no mesmo computador.
* A posse no loopback é verificada no momento do `connect`: um socket repassado a outro
  processo, ou uma porta compartilhada com `SO_REUSEPORT` depois da verificação, não é
  distinguido.
* Um socket Unix que outra coisa crie abaixo dos próprios locais do processo é
  alcançável.
* Em um terminal open, os datagramas UDP não são verificados (`sendto` não precisa de
  `connect`), e endereços privados e de LAN são alcançáveis. Um serviço de outro
  programa com bind em todas as interfaces é alcançável pelo endereço de rede
  deste computador.
* Buscar uma interface pelo nome (`if_nametoindex`, um literal IPv6 com escopo)
  precisa de um socket de datagrama e falha em processos só com registros de pacotes e sem rede.

### Crews

O Crews ([crews.md](../../guides/crews.md), `harness/crews/`) fica desligado a menos que o proprietário o ligue, o que
exige a senha do proprietário e um código enviado por e-mail para o endereço do proprietário (a mesma verificação de uma
troca de senha; um código iniciado para uma nunca é aceito para a outra). O Haskap então escuta
com Iroh (QUIC com TLS 1.3, cada Haskap identificado por uma chave Ed25519 guardada na pasta
de configurações, modo 600, que todo sandbox oculta). Nada que uma execução inicie consegue alcançá-lo.

* **Quem pode se conectar.** Toda requisição em uma conexão é conferida com a chave que a fez
  (`node.authorize`): uma pessoa que o proprietário adicionou ("trusted"); para uma crew, seu host no
  Haskap de um membro e seus membros no do host ("crew"), ou alguém que uma pessoa de confiança apresentou a uma
  crew; ou, só enquanto um link está aberto ou uma adição está em andamento, as mensagens de adição e
  nada mais. A conexão de qualquer outra chave é fechada antes que uma mensagem seja lida. Remover uma
  pessoa das suas pessoas deixa só as crews que vocês compartilham; alguém retirado de uma crew, ou que
  saiu dela, ou cuja crew terminou, deixa de ser admitido por ela, e o Haskap de um membro que saiu
  não recebe mais nada da crew, mesmo antes de o host ficar sabendo.
* **Adicionar uma pessoa.** Um link carrega um segredo de uso único de 128 bits e deixa de funcionar depois de 10
  minutos ou de um uso; o segredo é comparado em tempo constante, e uma chave que envie cinco segredos
  errados em uma hora é recusada pelo resto dela. As duas pessoas comparam seis emojis derivados das
  duas chaves e do segredo (36 bits) antes que uma adicione a outra, então quem tiver alterado o
  link no caminho é percebido.
  Os emojis também incluem um valor aleatório de cada Haskap: o Haskap que entra envia primeiro só um hash do seu valor (um compromisso) e o revela depois de receber o de quem convida, que o confere com o compromisso (`harness/crews/invite.py`). Nenhum valor pode ser escolhido depois que o do outro é conhecido, então alguém no meio não consegue procurar uma chave ou um valor que faça os emojis dos dois lados coincidirem: tem uma única chance em 2^36. Os dois Haskaps precisam desta versão (os links são da versão 2); um mais antigo é recusado com uma mensagem pedindo para atualizar.
* **O que atravessa.** As mensagens são JSON com prefixo de tamanho, de no máximo 2 MiB, com campos verificados; um
  arquivo enviado junto tem no máximo 512 MiB e é conferido com seu SHA-256; só a cópia de uma etapa e
  seu resultado podem levar um, no máximo dois de cada vez a partir de um Haskap (oito no total), e só
  quando restar 1 GiB livre no disco. O Haskap de um membro mantém no máximo 20 etapas de uma crew
  aguardando decisão, e remove as cópias de uma etapa concluída depois de uma hora e seu registro
  depois de uma semana. Só o Haskap do host
  envia a conversa de uma crew, e o Haskap de um membro só a aceita desse host. A mensagem de um membro
  é dita no Haskap do host como sendo dele (marcada com sua chave e seu nome), e o Haskap
  é informado de quem a disse. Nenhuma chave, login, assinatura ou arquivo do proprietário vai para um
  colega de equipe. O que o Haskap de um colega diz que consegue executar chega ao planejador só como nomes das
  formas que uma entrada do catálogo e uma conexão têm; uma recusa devolvida traz suas palavras só no caso de uma
  recusa (não permitido, malformado), nunca o texto de um erro, que pode nomear arquivos deste
  computador; e a recusa de outro Haskap é mostrada marcada como sendo dele, em uma linha.
* **A etapa de um colega.** Uma etapa oferecida ao Haskap de um membro vem só do host daquela crew,
  com campos verificados e uma cópia da cópia de trabalho da execução como um tar de arquivos regulares e pastas
  (nunca `.git`, um link ou um arquivo especial; cada caminho verificado antes de ser gravado, no máximo
  50.000 arquivos). Ela roda ali como qualquer execução, no sandbox daquele Haskap, com as próprias
  conexões daquela pessoa. Uma entrada que pede confirmação antes de rodar nunca é iniciada sem a
  confirmação da pessoa, qualquer que seja o Crew work dela. No Haskap do host, um resultado só é aceito
  do Haskap ao qual a etapa foi oferecida, e só o primeiro. Sua mudança é um patch do Git
  verificado antes de o `git apply` rodar (confinado, como toda chamada de Git de uma execução): nenhum caminho absoluto, nenhum
  `..`, nada em `.git`, nenhum link criado. Suas saídas são arquivos regulares em nomes verificados, e
  as verificações do Haskap então verificam a etapa como verificam qualquer etapa.
* **Instalar para a etapa de um colega.** Uma etapa oferecida ao Haskap de um membro cuja entrada não está
  instalada ali nunca instala nada sozinha: a pessoa escolhe **Install and run** (ou
  **Yes, and install**), a menos que tenha ligado **Install what this crew's steps need** para aquela
  crew, desligado por padrão. De qualquer forma, é a instalação do próprio Catalog de uma entrada do catálogo (as mesmas
  verificações, o mesmo instalador), nunca algo que o host envie; uma licença, um login ou a
  confirmação de uma entrada continuam perguntando à pessoa. Uma etapa que espera demais pelo seu dono roda no
  Haskap do host só pela própria execução do host, como qualquer uma das etapas dele (seu próprio sandbox e conexões).
  Um agente de programação que substitui outro (a regra padrão da crew, para que ninguém instale) é uma
  entrada do catálogo já instalada no Haskap daquele membro, escolhida a partir do que o Haskap dele disse que
  tem, e oferecida a ele como qualquer etapa: o Haskap dele verifica a oferta e a executa sob o próprio
  Crew work, modo de aprovação e conexões.
* **O agente de um colega.** A definição de um agente salvo vai junto com a conversa da crew para que seus
  membros possam usar **Save a copy**; a cópia é importada como qualquer arquivo de agente
  (`custom.import_agent`), então não ganha contexto de projeto, Web access, cadeia de modelos nem
  autorização.
* **Relays.** Quando dois Haskaps não conseguem se alcançar diretamente, os relays públicos da n0 transportam o
  tráfego criptografado; eles veem as duas chaves e o tamanho e o momento do tráfego, não o seu conteúdo.

## Credenciais

**Chaves dos provedores.** As requisições de API paga passam pelo proxy de saída
(`harness/runtime/proxy.py`), que guarda as chaves. Um agente recebe uma concessão
por execução que não significa nada fora do processo que a emitiu. Toda requisição
que o proxy encaminha é registrada em `proxy.jsonl` e conciliada com os
spans da execução. O trabalho iniciado pela página usa a chave salva em **Settings > Models**
(`haskap-data/config/provider-keys.json`, modo 600, oculto do sandbox),
nunca uma chave exportada em um shell.
A página nunca recebe
uma chave de volta, só seus primeiros caracteres e os quatro últimos, e salvar uma chave não envia
nada ao provedor. Uma conexão desconectada não é reativada por uma chave
exportada no shell até que uma chave seja salva ou a conta faça login de novo
([providers.md](../../models/providers.md)).

**Runtimes de assinatura.** Claude Code, Codex, Kimi Code CLI e GitHub Copilot CLI rodam fora do
sandbox da execução, iniciados pelo supervisor dela, cada um em um sandbox bubblewrap
próprio com um home vazio. Seus logins ficam guardados em arquivos e pastas que todo
sandbox de execução oculta, e a execução só alcança um runtime por um socket com uma
chave por execução que as ferramentas dos seus agentes não têm. O Claude Code guarda o login do Claude
na própria pasta de configuração; o Haskap nunca o lê.
As ferramentas próprias do runtime ficam desligadas: as ferramentas do papel são as do Haskap, servidas
por MCP de dentro do sandbox da execução, pelos mesmos executores, guarda de caminhos
e confinamento. O Haskap grava a configuração do runtime e ignora
instruções, hooks, skills e plugins plantados no seu home ou diretório
de trabalho. A página recebe o e-mail, o plano e o status da conta, nunca um
token. As configurações do Claude Code gerenciadas pela organização continuam valendo dentro do próprio
sandbox do Claude Code.

**Chave do GLM Coding Plan.** A chave fica com o supervisor da execução e é dada a um único
processo do Claude Code, como `ANTHROPIC_AUTH_TOKEN`, nunca a uma execução, a uma ferramenta ou
à ponte MCP. Esse processo tem sua própria pasta de configuração, nunca lê o
login do Claude e roda em um sandbox cuja única saída se conecta a `api.z.ai`.

**Token do GitHub.** O token nunca fica visível em um sandbox. **Disconnect** exclui
o token armazenado e registra a desconexão, então nem esse token nem um
`GITHUB_TOKEN` exportado é usado de novo até você conectar. Todo detentor confere de novo
antes de enviar o token (`harness.github.auth.require_current`), então
publicar, buscar, clonar e a lista de repositórios são recusados sem que uma
requisição chegue ao GitHub. O Haskap não revoga o token no GitHub; exclua-o
nas configurações de tokens do GitHub.

## Verificações de integridade

O gate diz se uma mudança passou nos seus testes, verificações obrigatórias e revisões.
A validação pós-execução (`harness/decide/postrun.py`) diz se os próprios
registros da execução mostram que ela foi produzida como configurada: toda chamada de modelo contabilizada
(concessões, cobranças, log do proxy), toda chamada de ferramenta passada pela guarda (um registro da guarda de caminhos por
chamada), toda chamada de modelo com as instruções do seu papel, toda chamada de assinatura
batendo com seu registro de plano, todo estágio configurado e toda regra do gate presentes,
e o arquivamento completo. Uma falha é registrada como `postrun_failed`.

A execução registra seu resultado por último (`postrun_result`), vinculado a um digest do
log de auditoria anterior a ele, `spans.jsonl`, `hooks.jsonl`, `proxy.jsonl` e
`workflow.json`, e à identidade do candidato que o gate julgou. O resultado é um de quatro
estados (`harness/decide/integrity.py`):

| Estado | Significado |
|---|---|
| Pending | a execução não terminou, ou sua validação ainda está rodando |
| Passed | nenhum achado obrigatório, e o resultado ainda bate com a evidência e o candidato |
| Failed | uma verificação obrigatória encontrou uma violação |
| Indeterminate | falta evidência obrigatória: uma verificação não pôde ser estabelecida, a validação nunca terminou, a evidência ou o candidato mudaram depois dela, ou o resultado não vincula nenhum commit e árvore do candidato |

Só Passed permite aprovação e publicação, e nada se sobrepõe aos outros
estados. Achados informativos (uma chamada que o proxy de saída recusou) são mostrados como
avisos e não bloqueiam. Uma retomada é uma nova execução com sua própria validação.
Os registros nunca são reescritos: a reavaliação sob as regras atuais é calculada
a partir dos registros cada vez que eles são lidos. Como a aprovação usa esses resultados está em
[workflows.md](../../guides/workflows.md#review-and-approval).

## Limitações

### Plataformas

Verificado em um computador: Ubuntu 26.04.1 LTS, x86_64, kernel 7.0, bubblewrap
0.11.1, Landlock ABI 8, com notificação ao espaço de usuário do seccomp e user namespaces
sem privilégios. `make sandbox-check` imprime as versões desta máquina ao lado das
verificadas.

Suportados, mas não verificados: outros sistemas Linux x86_64, e sistemas Linux ARM64
(aarch64), com kernel 6.12 ou posterior (Landlock ABI 6), bubblewrap e user namespaces sem privilégios. Em um
host assim, uma ferramenta pode precisar de uma entrada de `/etc` que falta na lista de permissões; definir
`HASKAP_SANDBOX_WHOLE_ROOT=<reason>` mostra a raiz inteira somente leitura, o que fica registrado
em cada execução.

Recusados em vez de rodar com confinamento mais fraco:

* macOS e Windows: não suportados. O confinamento do Haskap é o do Linux
  (Landlock, seccomp, namespaces).
* Kernels com Landlock abaixo da ABI 6 ou sem notificação ao espaço de usuário do seccomp, e
  hosts que proíbem user namespaces sem privilégios (o bubblewrap não consegue iniciar).
* Nix e Guix, a menos que `HASKAP_SANDBOX_WHOLE_ROOT` esteja definida.

Não suportados e não testados: WSL, contêineres que executam o Haskap, e arquiteturas
de processador além de x86-64 e ARM64. O sandbox tem os números de syscall de aarch64, mas
não foi executado em ARM64.

Restrições conhecidas: comandos instalados via snap não rodam em uma execução, e a configuração de pip e uv
do host não é lida.

### Git

O git do Haskap (`harness/runtime/host_git.py`) precisa do git 2.45.1 ou posterior. Ele
depende de configurações que impedem um repositório de nomear um comando a executar:
`core.hooksPath` e um `credential.helper` vazio (git 2.9),
`protocol.<name>.allow` (2.12), `GIT_CONFIG_GLOBAL` (2.32), `core.fsmonitor=false`
lido como desligado (2.36), `GIT_NO_LAZY_FETCH` (2.45.0), e a recusa do upload-pack em
buscar de forma preguiçosa (lazy fetch) junto com a verificação de propriedade do clone local (CVE-2024-32004, 2.45.1). Um
git que informe uma versão mais antiga, ou nenhuma, não é executado: as chamadas de git falham com o
motivo, e uma execução é recusada na verificação de início. Um git mais antigo de uma distribuição com
as correções portadas (backport) também é recusado. O git do Ubuntu 26.04 (2.53) é recente
o bastante. Onde o git do computador é mais antigo (o Ubuntu 24.04 tem o 2.43), `./setup.sh`
compila o git 2.53.0 a partir do tarball de código-fonte, conferido com o sha256 no
`sha256sums.asc` assinado do kernel.org, em uma pasta própria dentro da pasta de
toolchains (`harness/runtime/own_git.py`). As chamadas de git do Haskap passam então a usar esse build,
que tem a versão verificada como qualquer git, e os remotes https usam libcurl com os
certificados de CA do sistema. O build é montado somente leitura nos sandboxes. Fontes: as notas de versão do git (2.9.0, 2.12.0, 2.32.0, 2.45.0, 2.45.1,
2.39.4) e os manuais git, git-config e git-upload-pack em git-scm.com.

**Submódulos.** Toda chamada de git do Haskap fixa `diff.submodule=short` e
`status.submoduleSummary=false`, então ler uma mudança nunca inicia o git dentro de um
submódulo, e um diff driver ou outro comando que a própria configuração de um submódulo
nomeie não roda. Um submódulo movido aparece como seus ids de commit antigo e novo
(`tests/security/test_git_submodule_diff.py`). Os fetches do Haskap
para os próprios repositórios usam `--no-recurse-submodules`, e o Haskap nunca pede ao
git para buscar ou atualizar um submódulo. O que um submódulo contém não é revisado
nem verificado.

**Autorizações de Git.** O digest de uma autorização registrada não usa chave: a
autorização é protegida só pelas permissões de arquivo do registro de
publicação da execução, fora de toda pasta gravável por agentes. As verificações do candidato,
do repositório e do remote são executadas de novo quando ela é realizada.

### Outras limitações

**O sandbox reduz o risco; ele não é um isolamento absoluto.** Isso vale tanto para
agentes embutidos quanto para personalizados. Um agente personalizado não consegue mais acesso do que
a sua base, mas suas instruções podem fazê-lo usar esse acesso mal, por
exemplo para escrever código ruim na própria cópia ou para dar um relato errado. As
verificações, a revisão independente e a sua aprovação existem para isso.

**A guarda de caminhos julga o que uma chamada de ferramenta nomeia, não o que um programa faz.** Uma vez
que um comando é permitido, um script que ele escreve ou executa pode calcular outros caminhos.
O Landlock ainda limita onde ele pode gravar; ele não limita o que pode ler.

**O conteúdo obtido não é confiável.** O README de uma dependência ou uma mensagem de erro
remota pode conter instruções. A guarda de caminhos e o Landlock limitam o que uma
instrução injetada consegue alcançar no disco. Nada limita o que um construtor pode ser
persuadido a escrever dentro da própria cópia de trabalho, que depois vai para revisão como
qualquer outra mudança. Os agentes relatam suspeitas de tentativas de injeção, e a UI as mostra,
mas essas são alegações dos próprios agentes, não um detector.

**Revisores de duas famílias de modelos se correlacionam.** Com Anthropic e OpenAI como
as únicas famílias revisoras, os dois revisores de um candidato vêm da família
que não o construiu, então seus vereditos se correlacionam. A evidência de um revisor muitas vezes
não se reproduz quando o Haskap a executa de novo; a reexecução é um registro, não um
filtro.

**Uma indisponibilidade de provedor remove revisores.** Se o provedor da família revisora estiver
fora do ar e os substitutos do revisor se esgotarem, a revisão fica parcial, as verificações
finais recusam, e a execução é escalada para você.

**Os limites de gastos e de requisições têm brechas.** O que o Haskap não consegue limitar está em
[billing-and-limits.md](../../models/billing-and-limits.md#what-haskap-cannot-limit).

**Uma parada espera uma suíte de testes em andamento.** Uma parada durante a execução de testes de um construtor
só tem efeito quando a suíte retorna.

**Os locks são locais.** O controle de execuções usa `flock`, que não coordena dois
computadores que compartilham uma mesma pasta de execuções.

**O log de auditoria não é à prova de adulteração.** `spans.jsonl` é encadeado por hash;
`audit.jsonl` é só de acréscimo, com um fsync por linha, o que sobrevive a uma falha mas
não a uma edição.

**O uso remoto depende do seu gateway.** A configuração do Caddy gerada serve
HTTPS com sua própria autoridade certificadora e recusa endereços não privados depois
do handshake TLS; o firewall do host é o perímetro real. A sessão de um dispositivo é uma
credencial de portador (bearer) no armazenamento daquele navegador. O Haskap não foi feito para ficar exposto à
internet ([remote.md](../../install/remote.md#https-gateway)).

**Os especialistas julgam, o Haskap verifica.** Uma falha de navegador só bloqueia quando uma
asserção que o Haskap executou falha de novo na reprodução sem o modelo. Um achado
visual nunca bloqueia. Um usuário simulado é um modelo agindo como uma pessoa, rotulado
como tal; não é evidência sobre usuários reais.

**Um só proprietário.** A UI foi feita para uma pessoa. O código por e-mail só é tão
forte quanto a caixa de correio do proprietário e a conta de e-mail que envia os códigos: proteja
as duas ([access.md](../../install/access.md)).
