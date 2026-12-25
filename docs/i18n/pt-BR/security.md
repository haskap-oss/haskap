# Modelo de segurança

[English](../../reference/security.md) · [简体中文](../zh-CN/security.md) · [Español](../es/security.md) · [हिन्दी](../hi/security.md) · **Português (Brasil)** · [Français](../fr/security.md) · [日本語](../ja/security.md) · [한국어](../ko/security.md) · [Deutsch](../de/security.md) · [עברית](../he/security.md) · [العربية](../ar/security.md) · [Bahasa Indonesia](../id/security.md) · [Русский](../ru/security.md) · [Türkçe](../tr/security.md) · [Tiếng Việt](../vi/security.md) · [Polski](../pl/security.md)

Esta é uma tradução do [documento original em inglês](../../reference/security.md); onde os dois divergirem, vale o inglês.

Esta página diz o que o Haskap impõe, como, e contra o que ele não protege.
A autoridade é o código: onde esta página e o código divergirem, o código
está certo. O que foi verificado, e até que ponto, está em
[capabilities.md](../../reference/capabilities.md).

## O que é imposto

**Seu repositório só muda por etapas que você aprova.** Uma execução trabalha em
uma cópia própria do seu repositório, feita na pasta da execução
(`harness/host/cli.py`): um clone do estado com commit, ou uma cópia de uma
pasta que não é um repositório Git. Sua árvore de trabalho, seu índice e a branch
em checkout nunca são gravados. Uma mudança de código só pode ser aprovada quando
as verificações do Haskap sobre exatamente essa mudança passaram e nada na cópia
mudou desde então (`harness/host/apply.py`). Uma mudança aprovada vira uma branch
`haskap/<run>` no seu repositório, contendo o commit verificado. Para um projeto
no GitHub, **Approve** (aprovar) também faz push dessa branch e abre um pull
request, a menos que **When you approve, open a pull request** esteja desligado;
**Merge** é uma etapa separada. O Haskap nunca faz force-push, nunca usa a branch
padrão como branch head, só atualiza uma branch existente por fast-forward (uma
rodada seguinte no mesmo pull request) e só faz merge quando o GitHub informa que
todas as pré-condições de merge foram atendidas, só enquanto o head do pull
request ainda é o commit aprovado, e sem bypass de administrador
(`harness/host/publish.py`). A
única exceção a um clique por etapa é um pedido permanente que você fez na
conversa, como "faça o merge quando estiver verde": o Haskap então faz o merge
assim que essas pré-condições valerem (`harness/ui/run_finish.py`). Veja
[Publishing](../../guides/workflows.md#publishing).

**Seu modo de aprovação nunca aprova tudo.** O modo (**Ask**, **Checks pass** ou
**Full auto**) decide quando o Haskap pergunta a você
(`harness/runtime/approval_settings.py`). Qualquer que seja o modo, o Haskap
pergunta a você no caso de uma execução cujas entradas podem agir no mundo real
(nível de risco R3), de uma mudança que nenhum modelo de outra família revisou e
de uma mudança em um projeto com origin no GitHub. A aprovação nunca substitui
uma verificação: uma mudança cujas verificações não passaram não pode ser
aplicada.

**A instalação é fixada.** `./setup.sh` confere o uv que baixa com um sha256
fixado, instala os pacotes Python a partir de `requirements.lock` com cada pacote
conferido com seu hash, e instala cada runtime (Node, Codex, Kimi Code CLI,
Claude Code, GitHub Copilot CLI) e cada entrada do catálogo só depois de
conferir os digests em `config/toolchains.yaml`. O Google Chrome vem do
repositório apt do Google, cuja chave de assinatura é fixada pela impressão
digital. O setup usa sudo só para pacotes do sistema e para a configuração
inicial, feita uma única vez, do Incus.

**Por que cada programa é fixado e nunca se atualiza sozinho.** Cada entrada do catálogo é fixada em um commit exato do seu projeto original (verificado pelo hash da sua árvore), cada uma das suas dependências em uma versão e um hash exatos (seus lockfiles) e cada ambiente de execução nos seus digests. Três motivos:

* O que roda é exatamente o que foi verificado. Uma versão comprometida, um pacote sequestrado ou um download alterado não chega ao seu computador por uma atualização, porque nada é instalado se o hash não bater com o fixado.
* Os controles do Haskap são escritos para essa versão exata. O adaptador de uma entrada conhece as opções, a configuração, os hosts que ela acessa, as ferramentas que oferece e os hooks pelos quais o Haskap verifica os comandos dela. Uma versão mais nova pode renomear uma opção, acessar um host novo, adicionar uma ferramenta, mudar o formato de um hook ou trazer uma atualização automática ou telemetria. O jail, a lista de permissões e as verificações dela deixariam de servir: algumas funções parariam de funcionar e algo novo poderia passar sem verificação.
* Funciona igual em todo lugar. A mesma entrada instala os mesmos arquivos em todo computador, então o que foi testado é o que você roda.

Por isso o Haskap desliga a atualização automática de cada entrada (o `typst update` do Typst, o atualizador do plugin do Godot AI, a verificação de atualização de um script de instalação), e uma versão mais nova do projeto original chega até você como um novo pin em uma versão do Haskap: o adaptador é verificado com ela, os digests são registrados e os testes rodam de novo. Contra o que um pin não protege está em [Outras limitações](#outras-limitações).

**Todo agente e toda entrada do catálogo roda em um jail.** Cada entrada do
catálogo, cada turno de um agente host (Claude Code, Codex e os outros), cada
turno de um agente salvo e cada agente extraído de uma entrada roda em um jail
próprio, iniciado pelo broker de entradas da execução
(`harness/entries/broker.py`, `harness/runtime/jail.py`). No Linux, o jail é o
bubblewrap; no macOS, uma política Seatbelt que nega por padrão; no Windows
(experimental), um AppContainer dentro de um job object.
Os agentes do próprio Haskap (o planejador e os convidados de uma conversa)
executam o cliente do seu plano em um sandbox bubblewrap próprio, só com as
ferramentas do Haskap. Onde um jail não pode ser criado, nada é iniciado. Veja
[Sandbox](#sandbox).

**As entradas do catálogo rodam sob os mesmos controles.** Cada entrada do
catálogo é um projeto de código aberto fixado e não modificado. É o broker, e não
a execução, que decide o que o jail dela pode ler e gravar: a instalação da
entrada, sua pasta de adaptador e os locais graváveis da própria execução. As
requisições de modelo da entrada passam pelo proxy de modelos do Haskap com uma
concessão que expira se não for mantida viva e é revogada quando a entrada
termina, então os limites de gastos e de requisições se aplicam. Seus comandos
passam pela verificação de comandos arriscados do Haskap
(`harness/entries/risk_service.py`), que falha em modo fechado (fail closed); uma
entrada sem hook para ela é verificada no kernel, a cada programa que inicia
(`harness/runtime/execve_guard.py`; no Linux, um pequeno programa em Rust, `harness/platform/linux/command-check`, faz isso como processo pai da jaula, sem Python no caminho). Uma entrada que precisa alcançar hosts
próprios recebe exatamente os hosts que seu manifesto nomeia, por uma única saída
com lista de permissões (`harness/entries/way_out.py`); todo o resto é recusado e
registrado. Um login, pagamento ou compra que o navegador de uma entrada está
prestes a fazer interrompe a entrada até você responder, qualquer que seja o modo
de aprovação (`harness/entries/browser_approval.py`). O corpo da requisição é
lido conforme diz seu Content-Type, e um corpo que não pode ser lido conta como
login. Uma aprovação cobre o mesmo tipo de ação para a mesma origem por 30
segundos. Veja
[What every entry gets](../../guides/entries.md#what-every-entry-gets).

**O acesso à rede é uma permissão nomeada.** Um jail não tem rede própria, só a
sua única saída. Cada processo que o próprio Haskap inicia sobre código em que
não confia recebe uma permissão de rede, decidida pelo que o processo é. Veja
[Permissões de rede](#permissões-de-rede).

**As chaves dos provedores e o token do GitHub nunca chegam a um agente.** As
chaves dos provedores ficam no proxy de modelos, que dá a uma entrada só um token
de concessão; o token do GitHub fica com a publicação. Um login de plano é uma
exceção: o Claude Code no plano Claude guarda o próprio login no seu jail. Veja
[Credenciais](#credenciais).

**Os limites de gastos e de requisições valem no proxy.** Toda requisição com uma
chave de API passa pelo proxy de modelos do Haskap (`harness/runtime/proxy.py`),
que reserva o pior caso da requisição contra o limite de gastos da execução antes
de enviá-la e cobra o que a resposta informa. Pode ser definido um teto diário
para tudo o que é enviado com as suas chaves de API
(`harness/runtime/key_spend_cap.py`), e cada execução de entrada tem um limite de
requisições de modelo (`harness/runtime/request_limit.py`). Uma requisição que
ultrapassaria um limite é recusada sem ser enviada. Veja
[billing-and-limits.md](../../models/billing-and-limits.md).

**Uma mudança de código é verificada antes de poder ser aprovada.** A etapa de
verificação de uma execução faz commit da mudança e a congela em um repositório
que pertence ao Haskap, e então verifica esse commit congelado
(`harness/host/checks.py`): a suíte de testes nos arquivos dele, a verificação de
reverter e reexecutar, que confere se seus testes falham sem a mudança, os testes
que a tarefa indica como falhando antes e passando depois, uma varredura de
segredos, a verificação de dependências, caminhos da lista de bloqueio, caminhos
protegidos, limites de tamanho, cobertura de revisores e consenso. Fora as
revisões abaixo, as verificações não consultam nenhum modelo. O gate que decide
(`harness/checks/gate.py`) é código simples que não importa nenhum SDK de modelo
nem cliente HTTP (`tests/review_gate/test_gate_is_deterministic.py`). Todo
caminho de decisão falha em modo fechado: um tempo esgotado, um erro ou uma saída
que não pode ser analisada é uma recusa.

**A revisão é feita por outra família de modelos, sem saber quem fez a
mudança.** Até dois revisores leem, cada um, a mudança em uma cópia de trabalho
própria e escrevem um veredito. Um revisor nunca é da família de nenhum modelo
que trabalhou na mudança (`harness/review/families.py`). A mudança lhe é
mostrada sem os nomes dos modelos e das entradas que a fizeram, e sem os arquivos
da lista de bloqueio, que são indicados como retidos (`harness/review/blind.py`).
Ele não vê o veredito do outro revisor. Quando nenhum modelo de outra família
está conectado, a mudança é marcada como não revisada, e só você pode aprová-la.
Resultados que não são código (um documento, um relatório) também são revisados
por um modelo de outra família, e as citações de um relatório são procuradas nas
fontes que ele cita (`harness/host/graph.py`).

**Todo bloqueio conta.** O bloqueio de um revisor impede a aprovação daquela
mudança, qualquer que seja sua evidência.

**Uma execução mantém seu fluxo de trabalho.** Uma execução salva o fluxo de
trabalho que executa, com seu digest, e seu modelo, seus limites e suas
configurações de verificação (`host/run.json`); uma retomada continua esse fluxo
salvo, não uma edição posterior dele. Todo laço em um fluxo de trabalho é
limitado, e o número total de etapas da execução também
(`harness/host/workflow.py`).

**O que o Haskap mostra e lembra tem os dados sensíveis ocultados.** O registro
que o Haskap mantém das próprias chamadas de ferramentas guarda um resumo curto
dos argumentos de cada chamada, nunca o conteúdo de um arquivo, com as strings
com formato de segredo removidas (`harness/haskap_agents/activity.py`). O
contexto de projeto é montado a partir dos registros das execuções com a mesma
ocultação, e nunca a partir de logs de requisições, chaves, concessões ou do
conteúdo das saídas (`harness/context/project_sources.py`). Os dois usam
`harness/record/redaction.py`.

**Documentos anexados são dados.** Um PDF, imagem ou arquivo de texto anexado a
uma conversa é lido por um worker confinado com Landlock e seccomp, sem rede,
gravando só na própria pasta, com limite de tempo e limite de espaço de
endereçamento (`harness/documents/attach_worker.py`). O Haskap recebe o texto
rotulado como material de referência que não pode mudar suas instruções nem
permissões.

**As ferramentas de arquivos do próprio Haskap leem e consultam.** Cada chamada
de `read_document` ou `query_data` é um novo processo confinado: sem rede, lendo
só os anexos da conversa e o workspace dela, gravando só em uma pasta de rascunho
própria, com limites de tempo de CPU, memória, tempo, saída e tamanho de arquivo
(`harness/documents/confined.py`). Um banco SQLite é aberto somente para leitura,
e um autorizador recusa toda instrução que grava, anexa um banco ou carrega uma
extensão. Um comando no workspace do Haskap passa primeiro pela verificação de
comandos arriscados e depois roda confinado: só grava no workspace, não tem rede
e não consegue ler os dados nem as configurações do Haskap, nem a sua pasta
pessoal (`harness/haskap_agents/workspace.py`,
`harness/runtime/confined_driver.py`).

**Agentes e fluxos de trabalho salvos não recebem mais do que os embutidos.** O
turno de um agente salvo é o turno de um agente host no mesmo jail, com os mesmos
controles. Suas capacidades, lidas de uma lista fechada e nunca de texto, só
restringem as ferramentas do agente host, e seus limites podem baixar os limites
de uma etapa, nunca aumentá-los (`harness/host/saved_agents.py`). Sem **Edit
files**, ele trabalha em uma cópia própria, não na da execução. Um agente
importado nunca traz contexto de projeto nem acesso à Web
(`harness/catalog/custom.py`). Um fluxo de trabalho salvo é uma lista de etapas:
ele não carrega nenhuma autorização, e uma mudança de código vinda dele ainda só
chega ao seu repositório pelas verificações do Haskap e por uma aprovação. Uma
importação é verificada primeiro e não grava nada até você escolher **Import**.
Veja [Custom agents](../../guides/agents.md#custom-agents) e
[Custom workflows](../../guides/workflows.md#custom-workflows).

**Toda requisição precisa da sessão do proprietário.** Toda rota, exceto as
etapas de login, precisa da sessão do proprietário, no computador de execução,
por um túnel SSH e pelo gateway HTTPS da mesma forma. Uma sessão precisa da senha
do proprietário e de um código enviado por e-mail para o endereço do
proprietário. Veja [access.md](../../install/access.md#signing-in).

**O gateway só deixa entrar dispositivos com um certificado.** O gateway HTTPS
pede a cada navegador um certificado de dispositivo durante o handshake TLS e só
aceita um que a própria autoridade certificadora do Haskap tenha assinado e que
ainda esteja na lista do Haskap. Sem ele, o handshake falha e nada do Haskap
responde, nem mesmo a página de login; o login continua valendo além disso. A
chave privada da autoridade fica na pasta de configurações do Haskap (modo 0600),
escondida de todos os agentes. A chave de um dispositivo vai uma única vez para
um arquivo `.p12` protegido por senha e não é guardada. Revogar um certificado
vale na hora: o Haskap o recusa na próxima requisição, e o gateway é reiniciado
com a nova lista. Veja [remote.md](../../install/remote.md#device-certificates).

## Sandbox

### Jails

No Linux, um jail é um sandbox bubblewrap montado por `harness/runtime/jail.py`
e verificado por `confine_check.jailed` antes de iniciar:

* **Namespaces próprios.** Ele morre com o processo pai e tem uma sessão e
  namespaces de PID, IPC e UTS próprios, com `/proc`, `/dev`, `/tmp` e `/run`
  novos, para que nenhum processo do host (o servidor da UI, o supervisor da
  execução) fique visível em `/proc`.
* **Só os locais do sistema de que precisa, somente leitura**
  (`harness/runtime/host_view.py`): `/usr` e os links ao lado dele e as entradas
  de `/etc` que suas ferramentas leem, cada uma listada com o motivo. No jail de
  uma entrada, `/etc/passwd` e `/etc/group` nomeiam só root, você e nobody. Nada
  em `/opt`, `/srv`, `/mnt`, `/media`, `/var` ou no diretório home de outra
  pessoa é mostrado.
* **Pastas que guardam credenciais ficam ocultas por inteiro.** Onde quer que a
  visão fosse mostrar uma delas, `/root`, `/home`, `/run`, `/etc/ssl/private`, as
  pastas de chaves privadas em `/etc/pki`, `/etc/ssh` e as pastas de contêineres,
  clusters e credenciais em `/etc` e `/var/lib` são uma pasta vazia. Um segredo
  fica oculto por causa da pasta em que está, não porque seu nome está listado.
* **Seu diretório home é uma pasta vazia.** As pastas de dados e de configurações
  do Haskap não são mostradas; só os caminhos que o broker nomeia são montados: a
  instalação da entrada, seu código-fonte fixado e seu adaptador, e os locais da
  própria execução.
* **Sem rede própria.** Sua única saída é um socket Unix atrás de um encaminhador
  (veja [Rede por processo](#rede-por-processo)). Sem rede, o resolvedor do host
  também fica oculto.
* **Um ambiente que o Haskap escreve.** O programa recebe seu ambiente por um
  descritor de arquivo herdado, então nem o bubblewrap nem o encaminhador carregam
  um token no ambiente deles. Nenhuma das variáveis do seu shell chega ao
  programa, a menos que o adaptador as nomeie.
* **Sem core dumps.** Nenhum processo no jail, e nada que o Haskap inicie para
  ele, pode gravar um, que conteria sua memória e seus tokens.
* **O que seu manifesto precisa, ou nada.** A imagem fixada de um contêiner como
  sua raiz, os nós de dispositivo de uma GPU, um display próprio ou um navegador
  são adicionados só a partir do manifesto (`harness/entries/needs.py`). Uma
  necessidade que este computador não consegue atender faz a entrada ser
  recusada; ela nunca é deixada de fora.

Os clientes de plano que executam os agentes do próprio Haskap
(`harness/subscription/claude_code.py`, `codex_runtime.py` e os outros) recebem
um sandbox bubblewrap do mesmo tipo, com um home vazio e uma pasta própria. Um
cliente que chama o próprio provedor (o Claude Code no plano Claude) compartilha
a rede do computador; suas próprias ferramentas ficam desligadas, então o modelo
não tem shell ali.

No macOS, o mesmo jail é uma política Seatbelt que nega por padrão, iniciada por
`sandbox-exec` como você (`harness/platform/macos/macos_jail.py`); no Windows, é um
AppContainer próprio daquele lançamento dentro de um job object
(`harness/platform/windows/windows_jail.py`). Nenhum dos dois tem namespaces, então o que
o bubblewrap faz posicionando as coisas é feito nomeando-as, e o que a plataforma
não tem como expressar é recusado antes que qualquer coisa inicie. Veja
[macos.md](../../install/macos.md) e [windows.md](../../install/windows.md).

Uma etapa colocada em uma máquina roda ali em uma instância Incus própria, com os
mesmos controles ([machines.md](../../guides/machines.md)).

**Como verificar.** `make sandbox-check` (`harness sandbox-check`) inicia uma
sonda em um jail construído do mesmo jeito que o jail de uma entrada do catálogo
(`harness/runtime/jail.py`) e imprime, para cada caminho de credenciais que o
Haskap mantém fora de alcance (`sandbox.secret_paths`: o token do GitHub, chaves
e logins salvos, SSH, git, gh, netrc, Docker, GnuPG, chaveiros) e cada socket de
daemon deste computador, se o jail consegue alcançá-lo. Depois inicia uma sonda
por cada confinamento dos processos do próprio Haskap e confere o que cada uma
relata sobre si mesma (`harness/runtime/confine_check.py`). Qualquer coisa
alcançável, ou uma sonda que falha, é relatada como não contida (código de
saída 7). Ele também imprime a plataforma desta máquina ao lado da verificada.

### Confinamento dos processos do próprio Haskap

O Haskap confina os processos que ele mesmo inicia sobre código em que não
confia, fora de qualquer jail, com Landlock e um filtro seccomp
(`harness/runtime/confine.py`): a suíte de testes de uma mudança e suas
reexecuções (`harness/runtime/testing.py`, `harness/checks/efficacy.py`), as
instalações dos pacotes Python declarados de um projeto para uma entrada
(`adapters/_shared/project_deps.py`), o leitor de anexos, as ferramentas de
documentos, os leitores de arquivos compactados, os comandos no workspace do
Haskap, o git em uma cópia de trabalho e o servidor de modelo de um modelo local.

* **Landlock ABI 6 ou posterior** limita as gravações à própria pasta do processo
  e a uma pasta de rascunho, e restringe sinais e sockets Unix abstratos ao mesmo
  confinamento. A suíte de testes de uma mudança, as instalações de pacotes e o
  leitor de anexos não conseguem ler os dados, as configurações, o estado e o
  cache do Haskap além da própria pasta e das toolchains instaladas, nem os
  arquivos de credenciais de `sandbox.secret_paths` (SSH, git, gh, netrc,
  Docker, GnuPG, chaveiros, os logins dos planos)
  (`harness/runtime/untrusted.py`). O leitor de anexos, as ferramentas de
  documentos e os comandos do workspace também não conseguem ler a sua pasta
  pessoal nem `/tmp` (`harness/runtime/confined_driver.py`).
* **Um filtro seccomp com notificação ao espaço de usuário (user notification)**
  envia todo `connect`, `bind` e `listen` a um supervisor fora do processo
  ([O que o kernel impõe](#o-que-o-kernel-impõe)).
* **Um ambiente com lista de permissões.** O processo não recebe variáveis cujos
  nomes indicam ou levam a um segredo (`*_TOKEN`, `*_SECRET`, `*_PASSWORD`,
  `*_API_KEY`, `AWS_*`, `KUBECONFIG`, `DOCKER_*` e outras), `GITHUB_TOKEN`,
  `SSH_AUTH_SOCK` nem `DBUS_SESSION_BUS_ADDRESS`; ele recebe só as variáveis em
  `PASSED_ENV` (`harness/runtime/confine.py`).
* **Falha em modo fechado.** Onde o Landlock está abaixo da ABI 6, não há filtro
  seccomp para a máquina ou não há notificação ao espaço de usuário do seccomp, o
  início é recusado com o motivo (`ConfinementRefused`) e nada roda.
* **Verificado depois do início.** O processo confinado confere se
  `no_new_privs` está definido e se seu domínio Landlock lhe recusa enviar um
  sinal a quem o iniciou, e se recusa a executar seu comando caso contrário.

**Índices de pacotes.** `/etc/pip.conf`, `/etc/uv` e as suas próprias
configurações de pip e uv não são lidos por essas instalações, porque podem
conter a senha de um índice: elas executam o uv com `--no-config`
(`adapters/_shared/project_deps.py`), e uma variável de índice cujo endereço
traz uma senha não é repassada (`harness/runtime/confine.py`). Para instalar a
partir de um espelho, defina `HASKAP_PYTHON_INDEX`,
`HASKAP_PYTHON_EXTRA_INDEX` (separados por espaço) ou
`HASKAP_PYTHON_TRUSTED_HOST` no ambiente do Haskap. Uma URL que traz um nome de
usuário ou senha não é usada (`harness/runtime/python_index.py`).

### Onde o Haskap inicia processos

"Conteúdo de agente" é qualquer coisa que um agente ou o repositório decide: seus
arquivos, sua configuração do git, os comandos de um modelo, um pacote baixado.

| O que inicia | Conteúdo de agente | Fronteira |
|---|---|---|
| Uma execução (`harness host run`), seu supervisor | inicia entradas e agentes; não executa nada da saída deles | a sua conta, fora de qualquer sandbox; ela guarda o proxy de modelos, o broker de entradas e a verificação de comandos arriscados |
| Uma entrada do catálogo, o turno de um agente host, o turno de um agente salvo, um agente extraído, o turno de um revisor | sim | seu próprio jail, iniciado pelo broker de entradas da execução, com a verificação de comandos arriscados e o proxy de modelos ([Jails](#jails)) |
| O supervisor da verificação de programas (`haskap-exec-guard`, um programa em Rust; seu equivalente em Python onde o programa não foi compilado) | não; lê o caminho e os argumentos de cada programa que uma entrada inicia, e não executa nenhum deles | sua conta, fora da jaula, como processo pai dela; consulta a verificação de comandos arriscados da execução e recusa diante de qualquer falha |
| Os agentes do próprio Haskap (o planejador, os convidados de uma conversa) | saída do modelo | o cliente do plano em seu próprio sandbox bubblewrap (home oculto), com as próprias ferramentas desligadas, só com as ferramentas do Haskap |
| A suíte de testes de uma mudança e suas reexecuções; instalações dos pacotes declarados de um projeto | sim | `confine.py` (Landlock, seccomp) só com registros de pacotes, conforme `harness/runtime/untrusted.py` |
| O leitor de anexos, as ferramentas de documentos, os leitores de arquivos compactados, os comandos do workspace | os arquivos que leem; um comando do workspace | `confine.py` sem rede |
| git em uma cópia de trabalho | sua configuração e seus atributos | `host_git.run_confined` (Landlock, sem rede). `host_git.run` (configurações de comando desligadas, sem configuração global) é usado só em repositórios que o Haskap criou, como candidatos congelados e o armazenamento de commits |
| O servidor de modelo de um modelo local | não | `confine.py` só com loopback, em um escopo do systemd limitado à memória do modelo |
| A etapa de uma crew para um colega de equipe | sim | o Haskap da pessoa, sob os controles dela ([Crews](#crews)) |
| Uma etapa de publicação no Git (push, pull request, merge) | não | a sua conta; ela guarda o token do GitHub |
| Setup: uv, os runtimes fixados, o Chrome por `sudo apt` | não (digests fixados) | o seu shell, quando você executa `./setup.sh` |
| O servidor da UI, a demo | não | a sua conta |

### Caminhos protegidos e a lista de bloqueio

Os caminhos protegidos de uma execução (`harness host run --protected`, ou os da
própria etapa de verificação) e os caminhos da lista de bloqueio do gate
(`gate.denylist_paths` em `config/pipeline.yaml`: arquivos de CI, Dockerfiles,
definições de implantação, chaves) são verificados na mudança: uma mudança que
toque, exclua ou mova um deles é recusada pela verificação final
`protected_files` ou `denylist_paths`. A correspondência de caminhos falha em
modo fechado: um padrão ambíguo corresponde. Esses caminhos não são somente
leitura enquanto o trabalho é feito: uma entrada pode alterá-los na sua cópia, e
a verificação então recusa a mudança.

### Tempo de vida dos processos

Um jail morre com o processo que o iniciou, e tudo o que está nele morre com seu
namespace de PID. Stop encerra o jail inteiro. Uma pausa primeiro retém a saída
da entrada (novas requisições esperam sem ser enviadas) e depois para a árvore de
processos inteira do jail; uma pausa dura no máximo uma hora, e passado esse
tempo a entrada é encerrada. Um processo confinado, e qualquer processo que porte
seu token, é morto quando seu comando termina ou quando o processo que o iniciou deixa de
existir (`confine.py --parent`).

Uma execução sobrevive à página que a iniciou. **Stop** envia SIGTERM ao processo
da execução, para que ela possa gravar seu registro, e mata a árvore inteira dele
10 segundos depois. O Haskap só envia sinal a uma execução depois de identificar o
processo como aquele que a executa: seu pid junto com o horário de início segundo
o kernel e o boot id, conferidos e sinalizados por um pidfd
(`harness/runtime/run_control.py`). A UI recolhe os filhos que inicia assim que
eles terminam (`harness/runtime/child_reaper.py`).

## Permissões de rede

### Rede por processo

Um jail não tem rede própria. Sua única saída é um socket Unix para um gate da
execução:

* **O proxy de modelos.** As requisições de modelo de toda entrada vão para o
  proxy do Haskap com a concessão da execução. Ferramentas que um provedor
  executaria por conta própria (sua busca na web, execução de código) são
  recusadas, a menos que a entrada tenha permissão para elas.
* **Hosts próprios.** Uma entrada cujo manifesto nomeia hosts (um banco de dados
  de vulnerabilidades, um registro de pacotes) alcança exatamente esses, na porta
  443, por `harness/entries/way_out.py`. Os hosts de provedores de modelos nunca
  podem ser nomeados.
* **Um alvo confirmado.** Um scanner de segurança alcança o endereço exato do app
  que você confirmou, em qualquer porta.
* **A web pública.** Uma entrada que precisa ler por si mesma páginas públicas
  arbitrárias (manifesto `network.web: public`) recebe um namespace de rede cuja
  única saída é o gate da execução (`harness/platform/linux/netjail.py`): só endereços
  públicos, portas 80 e 443, cada conexão contada contra o limite de web da
  execução e registrada.
* **O próprio cliente de um plano com o próprio login** (o Claude Code no plano
  Claude) alcança só os hosts desse plano, por um gate com lista de permissões.

Todo o resto é recusado. As conexões aos hosts próprios de uma entrada e à web
pública, permitidas ou recusadas, são registradas no `hosts.jsonl` da execução.
Veja [What every entry gets](../../guides/entries.md#what-every-entry-gets).

Todo processo que o próprio Haskap confina recebe uma permissão de um conjunto
fixo, decidida pelo que o processo é (`harness/runtime/untrusted.py`, `NETWORK`).
O lugar onde ele roda não lhe dá nada a mais.

* **none**: nenhum socket de internet (nem TCP, nem UDP, nem raw), e sockets Unix
  só nos seus próprios locais.
* **registries**: os registros de pacotes, por nome, pelo proxy com lista de
  permissões do Haskap (`terminal_net.AllowListProxy`): o PyPI e
  `files.pythonhosted.org`, o registro npm, e os índices que
  `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX`, `HASKAP_NPM_UPSTREAM` e
  `UV_DEFAULT_INDEX` nomeiam. Um índice configurado no loopback é alcançado
  diretamente, e no loopback o processo alcança o que ele mesmo escuta. Sem UDP e
  sem DNS próprio: o proxy resolve os nomes dos registros.
* **loopback**: só as portas de loopback em que a sua própria árvore de processos
  escuta; nenhum endereço de internet, nenhum endereço de LAN, nenhum outro
  serviço deste computador. Recebem-na os testes do código Rust de uma
  mudança (`harness/runtime/rust_tests.py`; no macOS, registries) e o servidor de
  modelo de um modelo local que o Haskap executa
  (`harness/local_llm/server.py`). O proxy de modelos do Haskap é o único
  cliente desse servidor: toda requisição ainda passa pelos limites e
  registros do proxy.

| O que roda | Permissão |
|---|---|
| A suíte de testes de uma mudança, e as reexecuções dela pelo Haskap (reverter e reexecutar, fail-to-pass) | registries |
| O download dos crates que o código Rust de uma mudança nomeia, sem executar nada deles | registries (só crates.io) |
| As instalações dos pacotes Python declarados de um projeto para uma entrada | registries |
| O `--version` de um executor, ler um anexo, as ferramentas de documentos, os comandos do workspace | none |
| git em uma cópia de trabalho (e qualquer filtro que ele nomeie), o leitor de arquivos compactados | none |
| Os testes do código Rust de uma mudança | loopback |
| O servidor de modelo de um modelo local | loopback |

Nenhuma lista de permissões contém um provedor de modelos nem um provedor de
busca, e nenhum desses processos recebe uma chave de provedor nem um segredo de
sessão. Um endereço de metadados de nuvem (`169.254.169.254`, `169.254.170.2`,
`fd00:ec2::254`, `100.100.100.200`) é recusado em todos os modos. Um início que
não nomeie rede, ou um tipo de processo para o qual o Haskap não tem entrada, é
recusado antes que qualquer coisa rode.

Uma conexão recusada é informada na própria saída de erro do processo, uma vez
por endereço, por exemplo: `haskap: connection to 10.20.30.40:80 refused (a private
or local network address): ...`.

### O que o kernel impõe

`harness/runtime/confine_net.py` instala um filtro seccomp na árvore de processos
confinada e executa um supervisor fora dela:

* O supervisor decide todo `connect`, `bind` e `listen`. Ele copia o socket e o
  endereço e faz a chamada ele mesmo na sua cópia, então uma thread que altere o
  endereço depois da verificação não ganha nada.
* Para um processo só com registros de pacotes, uma conexão de internet é feita
  só para o endereço e a porta exatos do proxy, ou para um endereço de loopback em
  que todo socket em escuta que poderia aceitá-la pertence a um processo da mesma
  árvore. Não para outra porta de loopback, o resolvedor local (`127.0.0.53`), os
  próprios serviços do Haskap, nem um endereço privado, link-local, CGNAT ou
  público. Um processo sem rede não faz conexão de internet nenhuma.
* Um `bind` em `0.0.0.0` ou `::` é feito no loopback em vez disso, então uma
  aplicação funciona por `127.0.0.1` e `localhost` e nenhum outro computador a
  alcança. Um `bind` em um endereço de LAN ou público deste computador é recusado
  (EACCES).
* Um socket Unix só é conectado quando seu arquivo fica abaixo de um local em que
  o processo pode gravar. O supervisor abre o arquivo e conecta por esse arquivo
  aberto, então um caminho alterado depois da verificação não alcança mais nada.
* Processos só com registros de pacotes e sem rede: nada de UDP, raw ou outras
  famílias de sockets, nada de sockets Unix de datagrama, netlink só para
  informações de roteamento. Todos os modos: nada de io_uring e nada de TCP Fast
  Open.
* As configurações de proxy são definidas pelo Haskap, e as herdadas são
  descartadas. Um processo que as remova, ou as aponte para outro proxy, não
  alcança nada a mais: a fronteira é o filtro, não a configuração.
* Se o supervisor falhar, a chamada é recusada. Se o supervisor for morto, a
  árvore de processos vai junto. Sem notificação ao espaço de usuário do seccomp,
  o processo não inicia; ele nunca recai para uma rede aberta.

### O que o proxy com lista de permissões impõe

`terminal_net.AllowListProxy` atende os processos só com registros de pacotes e
verifica:

* O destino do `CONNECT`, ou o host de uma requisição HTTP simples, é comparado
  por nome com a lista de permissões depois da normalização (maiúsculas e
  minúsculas, um ponto final, IDNA). Um endereço literal em qualquer forma é
  recusado, a menos que um índice configurado seja nomeado por esse literal.
* O proxy resolve o nome uma vez e o recusa quando qualquer endereço é de
  loopback, privado, link-local, CGNAT, multicast, reservado ou não especificado.
  Ele se conecta ao endereço que verificou, então DNS rebinding não ganha nada. Um
  espelho corporativo em um endereço privado só é alcançado quando
  `HASKAP_PRIVATE_INDEXES` o nomeia.
* Porta 443 para os registros públicos; para um índice configurado, a porta que
  sua URL nomeia.
* Um túnel precisa transportar TLS cujo ClientHello nomeie o próprio host do
  túnel (SNI) exatamente uma vez e não peça um ClientHello criptografado (ECH ou
  ESNI). Caso contrário, o proxy fecha o túnel e o registro não recebe nada. Isso
  impede domain fronting por SNI.
* Um redirecionamento é devolvido ao cliente, nunca seguido.

### O que não é garantido

* Dentro de um túnel, só o primeiro ClientHello é lido. O Haskap não
  descriptografa TLS, então uma CDN que roteia pelo `Host` HTTP criptografado
  ainda pode servir outro dos seus sites. É o cliente, não o proxy, que verifica
  o certificado do servidor.
* Um registro permitido pode servir qualquer pacote que hospede, e uma instalação
  executa o próprio código do pacote dentro do processo confinado.
* O servidor de loopback de um processo confinado fica protegido de outros
  processos confinados, não de programas fora do confinamento do Haskap no mesmo
  computador.
* A posse no loopback é verificada no momento do `connect`: um socket repassado a
  outro processo, ou uma porta compartilhada com `SO_REUSEPORT` depois da
  verificação, não é distinguido.
* Um socket Unix que outra coisa crie abaixo dos próprios locais do processo é
  alcançável.
* Buscar uma interface pelo nome (`if_nametoindex`, um literal IPv6 com escopo)
  precisa de um socket de datagrama e falha em processos só com registros de
  pacotes e sem rede.

### Crews

O Crews ([crews.md](../../guides/crews.md), `harness/crews/`) fica desligado a
menos que o proprietário o ligue, o que exige a senha do proprietário e um código
enviado por e-mail para o endereço do proprietário (a mesma verificação de uma
troca de senha; um código iniciado para uma nunca é aceito para a outra). O
Haskap então escuta com Iroh (QUIC com TLS 1.3, cada Haskap identificado por uma
chave Ed25519 guardada na pasta de configurações, modo 600, que não é mostrada a
nenhum jail). Nada que uma execução inicie consegue alcançá-lo.

* **Quem pode se conectar.** Toda requisição em uma conexão é conferida com a
  chave que a fez (`node.authorize`): uma pessoa que o proprietário adicionou
  ("trusted"); para uma crew, seu host no Haskap de um membro e seus membros no do
  host ("crew"), ou alguém que uma pessoa de confiança apresentou a uma crew; ou,
  só enquanto um link está aberto ou uma adição está em andamento, as mensagens de
  adição e nada mais. A conexão de qualquer outra chave é fechada antes que uma
  mensagem seja lida. Remover uma pessoa das suas pessoas deixa só as crews que
  vocês compartilham; alguém retirado de uma crew, ou que saiu dela, ou cuja crew
  terminou, deixa de ser admitido por ela, e o Haskap de um membro que saiu não
  recebe mais nada da crew, mesmo antes de o host ficar sabendo.
* **Adicionar uma pessoa.** Um link carrega um segredo de uso único de 128 bits e
  deixa de funcionar depois de 10 minutos ou de um uso; o segredo é comparado em
  tempo constante, e uma chave que envie cinco segredos errados em uma hora é
  recusada pelo resto dela. As duas pessoas comparam seis emojis (36 bits)
  derivados das duas chaves, do segredo e de um valor aleatório de cada Haskap
  antes que uma adicione a outra, então quem tiver alterado o link no caminho é
  percebido. O Haskap de quem entra envia só um hash do seu valor (um compromisso)
  e revela o valor depois de ter recebido o de quem convida, que é conferido com o
  compromisso (`harness/crews/invite.py`): o valor de nenhum dos lados pode ser
  escolhido depois que o do outro é conhecido, então alguém no meio não consegue
  procurar uma chave ou um valor que faça os emojis dos dois lados coincidirem, e
  tem uma única chance em 2^36. Os dois Haskaps precisam desta versão (os links
  são da versão 2); um mais antigo é recusado com uma mensagem que diz para
  atualizar.
* **O que atravessa.** As mensagens são JSON com prefixo de tamanho, de no máximo
  2 MiB, com campos verificados; um arquivo enviado junto tem no máximo 512 MiB e
  é conferido com seu SHA-256; só a cópia de uma etapa e seu resultado podem levar
  um, no máximo dois de cada vez a partir de um Haskap (oito no total), e só
  quando restar 1 GiB livre no disco. O Haskap de um membro mantém no máximo 20
  etapas de uma crew aguardando decisão, e remove as cópias de uma etapa concluída
  depois de uma hora e seu registro depois de uma semana. Só o Haskap do host
  envia a conversa de uma crew, e o Haskap de um membro só a aceita desse host. A
  mensagem de um membro é dita no Haskap do host como sendo dele (marcada com sua
  chave e seu nome), e o Haskap é informado de quem a disse. Nenhuma chave, login,
  assinatura ou arquivo do proprietário vai para um colega de equipe. O que o
  Haskap de um colega diz que consegue executar chega ao planejador só como nomes
  das formas que uma entrada do catálogo e uma conexão têm; uma recusa devolvida
  traz suas palavras só no caso de uma recusa (não permitido, malformado), nunca o
  texto de um erro, que pode nomear arquivos deste computador; e a recusa de outro
  Haskap é mostrada marcada como sendo dele, em uma linha.
* **A etapa de um colega.** Uma etapa oferecida ao Haskap de um membro vem só do
  host daquela crew, com campos verificados e uma cópia da cópia de trabalho da
  execução como um tar de arquivos regulares e pastas (nunca `.git`, um link ou um
  arquivo especial; cada caminho verificado antes de ser gravado, no máximo 50.000
  arquivos). Ela roda ali como qualquer execução, nos jails daquele Haskap, com as
  próprias conexões daquela pessoa. Uma entrada que pede confirmação antes de
  rodar nunca é iniciada sem a confirmação da pessoa, qualquer que seja o Crew
  work dela. No Haskap do host, um resultado só é aceito do Haskap ao qual a etapa
  foi oferecida, e só o primeiro. Sua mudança é um patch do Git verificado antes
  de o `git apply` rodar (confinado, como toda chamada de Git de uma execução):
  nenhum caminho absoluto, nenhum `..`, nada em `.git`, nenhum link criado. Suas
  saídas são arquivos regulares em nomes verificados, e as verificações do Haskap
  então verificam a etapa como verificam qualquer etapa.
* **Instalar para a etapa de um colega.** Uma etapa oferecida ao Haskap de um
  membro cuja entrada não está instalada ali nunca instala nada sozinha: a pessoa
  escolhe **Install and run** (ou **Yes, and install**), a menos que tenha ligado
  **Install what this crew's steps need** para aquela crew, desligado por padrão.
  De qualquer forma, é a instalação do próprio Catalog de uma entrada do catálogo
  (as mesmas verificações, o mesmo instalador), nunca algo que o host envie; uma
  licença, um login ou a confirmação de uma entrada continuam perguntando à
  pessoa. Uma etapa que espera demais pelo seu dono roda no Haskap do host só pela
  própria execução do host, como qualquer uma das etapas dele (seus próprios jails
  e conexões). Um agente de programação que substitui outro (a regra padrão da
  crew, para que ninguém instale) é uma entrada do catálogo já instalada no Haskap
  daquele membro, escolhida a partir do que o Haskap dele disse que tem, e
  oferecida a ele como qualquer etapa: o Haskap dele verifica a oferta e a executa
  sob o próprio Crew work, modo de aprovação e conexões.
* **O agente de um colega.** A definição de um agente salvo vai junto com a
  conversa da crew para que seus membros possam usar **Save a copy**; a cópia é
  importada como qualquer arquivo de agente (`custom.import_agent`), então não
  ganha contexto de projeto, Web access, cadeia de modelos nem autorização.
* **Relays.** Quando dois Haskaps não conseguem se alcançar diretamente, os relays
  públicos da n0 transportam o tráfego criptografado; eles veem as duas chaves e o
  tamanho e o momento do tráfego, não o seu conteúdo.

## Credenciais

**Chaves dos provedores.** As requisições com uma chave de API passam pelo proxy
de modelos (`harness/runtime/proxy.py`), que guarda as chaves. Uma entrada, ou um
agente do próprio Haskap em uma conexão que não é um plano
(`harness/haskap_agents/gateway.py`), recebe um token de concessão que não
significa nada fora do proxy que o emitiu. Toda requisição que o proxy encaminha
é registrada no `proxy.jsonl` da execução. O trabalho iniciado pela página usa a
chave salva em **Settings > Models** (`provider-keys.json` na pasta de
configurações, modo 600, oculto de todo jail), nunca uma chave exportada em um
shell. A página nunca recebe uma chave de volta, só seus primeiros caracteres e
os quatro últimos, e salvar uma chave não envia nada ao provedor. Uma conexão
desconectada não é reativada por uma chave exportada no shell até que uma chave
seja salva ou a conta faça login de novo
([providers.md](../../models/providers.md)).

**Logins de plano.** O Claude Code, o Codex, o Kimi Code CLI e o GitHub Copilot
CLI guardam seus logins em pastas que o próprio Haskap mantém para eles, que não
são mostradas a nenhum outro jail. Quando um deles executa os agentes do próprio
Haskap, ele roda em um sandbox bubblewrap próprio com um home vazio; suas
próprias ferramentas ficam desligadas e suas únicas ferramentas são as do Haskap,
servidas por MCP. O Haskap grava a configuração do runtime e ignora instruções,
hooks, skills e plugins plantados no seu home ou diretório de trabalho. A página
recebe o e-mail, o plano e o status da conta, nunca um token. As configurações do
Claude Code gerenciadas pela organização continuam valendo dentro do próprio
sandbox do Claude Code.

Quando o cliente de um plano roda como uma entrada do catálogo em uma execução,
ele só tem a concessão da execução e alcança seu plano pelo proxy do Haskap, com
uma exceção: o Claude Code no plano Claude, neste computador, usa o próprio
login, então a pasta que o guarda é montada no seu jail, onde os comandos que ele
executa poderiam lê-lo. Seu jail alcança só a Anthropic. Em uma máquina, seu
login fica neste computador, e o proxy do Haskap envia as requisições dele com o
token de acesso do plano (`harness/subscription/claude_relay.py`).

**Chave do GLM Coding Plan.** A chave é dada a um único processo do Claude Code,
como `ANTHROPIC_AUTH_TOKEN`, nunca a uma execução, a uma ferramenta ou a uma
entrada. Esse processo tem sua própria pasta de configuração, nunca lê o login do
Claude e roda em um sandbox cuja única saída é um gate com lista de permissões
para o endpoint de programação da Z.ai.

**Token do GitHub.** O token nunca fica visível em um jail. **Disconnect**
(desconectar) exclui o token armazenado e registra a desconexão, então nem esse
token nem um `GITHUB_TOKEN` exportado é usado de novo até você conectar. Todo
detentor confere de novo antes de enviar o token
(`harness.github.auth.require_current`), então publicar, buscar, clonar e a lista
de repositórios são recusados sem que uma requisição chegue ao GitHub. O Haskap
não revoga o token no GitHub; exclua-o nas configurações de tokens do GitHub.

## Limitações

### Plataformas

Verificado em um computador: Ubuntu 26.04.1 LTS, x86_64, kernel 7.0, bubblewrap
0.11.1, Landlock ABI 8, com notificação ao espaço de usuário do seccomp e user
namespaces sem privilégios. `make sandbox-check` imprime as versões desta máquina
ao lado das verificadas.

Suportados, mas não verificados: outros sistemas Linux x86_64, e sistemas Linux
ARM64 (aarch64), com kernel 6.12 ou posterior (Landlock ABI 6), bubblewrap e user
namespaces sem privilégios. Em um host assim, uma ferramenta pode precisar de uma
entrada de `/etc` que falta na lista de permissões.

macOS (o app para Mac, alpha): os jails são políticas Seatbelt. O macOS não tem
namespace de rede nem verificação de cada programa que um processo inicia, então
uma entrada que precise de um desses, de um display, de contêineres, de uma GPU,
da web pública ou de interceptação é recusada ali, ou roda na VM Linux opcional.
A Apple descontinuou o `sandbox-exec`; o Haskap o testa na inicialização e se
recusa a executar comandos sem ele ([macos.md](../../install/macos.md)).

Windows: experimental; executado em um PC com Windows 11 (x64), ainda não no Windows 10
nem no Windows on Arm ([windows.md](../../install/windows.md)).

Recusados em vez de rodar com confinamento mais fraco:

* Kernels Linux com Landlock abaixo da ABI 6 ou sem notificação ao espaço de
  usuário do seccomp, e hosts que proíbem user namespaces sem privilégios (o
  bubblewrap não consegue iniciar).
* Sistemas cujas ferramentas básicas estão instaladas fora de `/usr` (Nix,
  Guix): um jail mostra só os locais do sistema da sua lista de permissões.

Não suportados e não testados: WSL, contêineres que executam o Haskap, e
arquiteturas de processador além de x86-64 e ARM64. O confinamento tem os números
de syscall de aarch64, mas não foi executado em Linux ARM64.

Restrições conhecidas: comandos instalados via snap não rodam em um jail, e a
configuração de pip e uv do host não é lida.

### Git

O git do Haskap (`harness/runtime/host_git.py`) precisa do git 2.45.1 ou
posterior. Ele depende de configurações que impedem um repositório de nomear um
comando a executar: `core.hooksPath` e um `credential.helper` vazio (git 2.9),
`protocol.<name>.allow` (2.12), `GIT_CONFIG_GLOBAL` (2.32), `core.fsmonitor=false`
lido como desligado (2.36), `GIT_NO_LAZY_FETCH` (2.45.0), e a recusa do
upload-pack em buscar de forma preguiçosa (lazy fetch) junto com a verificação de
propriedade do clone local (CVE-2024-32004, 2.45.1). Um git que informe uma
versão mais antiga, ou nenhuma, não é executado: as chamadas de git falham com o
motivo. Um git mais antigo de uma distribuição com as correções portadas
(backport) também é recusado. O git do Ubuntu 26.04 (2.53) é recente o bastante.
Onde o git do computador é mais antigo (o Ubuntu 24.04 tem o 2.43), `./setup.sh`
compila o git 2.53.0 a partir do tarball de código-fonte, conferido com o sha256
no `sha256sums.asc` assinado do kernel.org, em uma pasta própria dentro da pasta
de toolchains (`harness/runtime/own_git.py`). As chamadas de git do Haskap passam
então a usar esse build, que tem a versão verificada como qualquer git, e os
remotes https usam libcurl com os certificados de CA do sistema. Fontes: as notas
de versão do git (2.9.0, 2.12.0, 2.32.0, 2.45.0, 2.45.1, 2.39.4) e os manuais
git, git-config e git-upload-pack em git-scm.com.

**Submódulos.** Toda chamada de git do Haskap fixa `diff.submodule=short` e
`status.submoduleSummary=false`, então ler uma mudança nunca inicia o git dentro
de um submódulo, e um diff driver ou outro comando que a própria configuração de
um submódulo nomeie não roda. Um submódulo movido aparece como seus ids de commit
antigo e novo (`tests/security/test_git_submodule_diff.py`). O Haskap nunca pede
ao git para buscar ou atualizar um submódulo. O que um submódulo contém não é
revisado nem verificado.

**Registros de publicação.** O diário de publicação, as decisões de aprovação e o
registro da mudança verificada são protegidos só pelas permissões de arquivo da
pasta da execução, que não é mostrada a nenhum jail. Eles não são assinados.
Antes de cada etapa de publicação, o Haskap lê de novo a mudança verificada, a
branch e o remote.

### Outras limitações

**Um jail reduz o risco; ele não é um isolamento absoluto.** Isso vale tanto para
entradas embutidas quanto para agentes salvos. Um agente salvo não consegue mais
acesso do que o seu agente host, mas suas instruções podem fazê-lo usar esse
acesso mal, por exemplo para escrever código ruim na própria cópia ou para dar um
relato errado. As verificações, a revisão independente e a sua aprovação existem
para isso.

**As verificações que o Haskap faz de uma mudança podem ler boa parte da sua
máquina.** A suíte de testes de uma mudança e as instalações de pacotes de um
projeto só gravam nas próprias pastas, só alcançam o que sua permissão de rede
permite e não conseguem ler as pastas do Haskap nem os arquivos de credenciais
listados em
[Confinamento dos processos do próprio Haskap](#confinamento-dos-processos-do-próprio-haskap).
Elas podem ler o resto do que a sua conta pode ler, como os seus outros
projetos, porque uma suíte de testes precisa das toolchains instaladas na sua
pasta pessoal. A suíte de testes é código que um agente pode ter escrito. Uma
credencial guardada em qualquer outro lugar não está coberta.

**O que é copiado para uma execução fica visível para as entradas dela.** A cópia
que a execução faz de um repositório Git contém os arquivos com commit, inclusive
um arquivo parecido com segredo que o git rastreia. Uma pasta que não é um
repositório Git é copiada sem os arquivos que parecem segredos (os `secret_paths`
do gate: arquivos dotenv, chaves, certificados, `credentials*`, `.ssh` e
`.aws`), os caminhos de credenciais de `sandbox.secret_paths` e as pastas do
próprio Haskap quando ficam dentro dela, e a execução informa o que deixou de
fora (`harness/host/cli.py`); um segredo com outro nome é copiado. A varredura
de segredos verifica a mudança, não o que a cópia já continha.

**O conteúdo obtido não é confiável.** O README de uma dependência, uma página web
ou uma mensagem de erro remota pode conter instruções. O jail limita onde uma
instrução injetada pode gravar e o que ela pode alcançar. Nada limita o que um
agente pode ser persuadido a escrever dentro da própria cópia de trabalho, que
depois vai para as verificações e para a revisão como qualquer outra mudança.

**Revisores de poucas famílias de modelos se correlacionam.** Com duas ou três
famílias conectadas, todo revisor de uma mudança vem das poucas famílias que não
a fizeram, então seus vereditos se correlacionam.

**Uma indisponibilidade deixa uma mudança sem revisão.** Se nenhum modelo de
outra família estiver conectado ou utilizável, a mudança é marcada como não
revisada, e só você pode aprová-la.

**Os limites de gastos e de requisições têm brechas.** O que o Haskap não
consegue limitar está em
[billing-and-limits.md](../../models/billing-and-limits.md#what-haskap-cannot-limit).

**Uma versão fixada pode ter vulnerabilidades conhecidas.** Um pin mantém um programa idêntico; não o mantém livre de falhas descobertas depois. Os alertas de dependências do GitHub listam essas vulnerabilidades nos lockfiles deste repositório: em 2026-12-07 eram 200 (7 críticas, 102 altas), quase todas em pacotes npm dos quais entradas do catálogo dependem. O Haskap limita o que uma dependência explorada pode fazer:

* Ela roda dentro do jail da sua entrada: escreve só nos lugares da própria execução, não consegue ler suas credenciais, os dados do Haskap nem seus outros projetos e só acessa os hosts que o manifesto da sua entrada nomeia.
* Ela nunca tem uma chave real. A entrada recebe uma permissão de curta duração que só o proxy de modelos do Haskap aceita, com seus limites de gasto e de pedidos.
* Os comandos dela passam pela verificação de comandos arriscados, e o que a execução produz passa pelas verificações, pela revisão e pela sua aprovação antes de chegar ao seu projeto.

O que isso não cobre: uma falha no próprio processo do Haskap, no bubblewrap ou no kernel; e um dano dentro da execução, como um resultado errado ou corrompido, que as verificações e a revisão existem para pegar. As dependências do próprio Haskap (`requirements.lock`, as do app de desktop) são atualizadas em versões do Haskap; as de uma entrada, com um novo pin da entrada, fiel ao projeto original, e os testes rodam de novo.

**Os locks são locais.** Os locks do Haskap usam `flock`, que não coordena dois
computadores que compartilham uma mesma pasta de dados.

**O log de auditoria não é à prova de adulteração.** `audit.jsonl` é só de
acréscimo, com um fsync por linha, o que sobrevive a uma falha mas não a uma
edição.

**O uso remoto depende do seu gateway.** A configuração do Caddy gerada serve
HTTPS com sua própria autoridade certificadora, exige um certificado de
dispositivo no handshake TLS e recusa endereços não privados depois dele; o
firewall do host é o perímetro real. Um certificado de dispositivo e a sessão de
um dispositivo são credenciais de portador (bearer) no repositório de
certificados e no armazenamento do navegador daquele dispositivo. O Haskap não
foi feito para ficar exposto à internet
([remote.md](../../install/remote.md#https-gateway)).

**Um só proprietário.** A UI foi feita para uma pessoa. O código por e-mail só é
tão forte quanto a caixa de correio do proprietário e a conta de e-mail que envia
os códigos: proteja as duas ([access.md](../../install/access.md)).
