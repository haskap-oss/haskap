<p align="center">
  <img src="../../../assets/haskap-oss.png" alt="Haskap logo" width="112">
</p>

<h1 align="center">Haskap</h1>

<p align="center">
  <a href="../../../README.md">English</a> ·
  <a href="../zh-CN/README.md">简体中文</a> ·
  <a href="../es/README.md">Español</a> ·
  <a href="../hi/README.md">हिन्दी</a> ·
  <a href="../pt-BR/README.md">Português (Brasil)</a> ·
  <a href="../fr/README.md">Français</a> ·
  <a href="../ja/README.md">日本語</a> ·
  <b>한국어</b> ·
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
  이 문서는 <a href="../../../README.md">영어 원문</a>의 번역이며, 두 문서의 내용이 다를 때는 영어 원문이 맞습니다.
</p>

<p align="center">
  오픈 소스 소프트웨어 공장: 가장 뛰어난 오픈 소스 AI 프로젝트를 각자 가장 잘하는 작업에 쓰고, 아이디어부터 병합된 풀 리퀘스트까지 하나의 파이프라인으로 연결합니다. 내
  컴퓨터에서 수정 없이 실행하고, 모두 같은 통제 아래에 둡니다: 샌드박스, 내가 정한 지출 한도, 그리고 승인하기 전에는 아무것도 남기지 않는다는 원칙.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **알파 버전입니다.** Haskap은 Linux와 macOS에서 실행됩니다. 버그와 변경이 있을 수 있습니다.

## 하는 일

소프트웨어를 제대로 만들려면 여러 단계가 필요합니다: 아이디어 다듬기, 계획, 코드 작성, 테스트, 보안 문제 스캔, 리뷰, 출시. 올인원 도구는 그중 일부는 잘하지만 나머지는
덤으로 처리합니다. Haskap은 각 단계를 바로 그 단계를 위해 만들어지고 이미 많은 사람이 쓰고 검증한 오픈 소스 프로젝트에 맡기고, 이를 대화에서 실행하는 하나의
파이프라인으로 연결합니다.

- **실행하기 전에 먼저 이야기하세요.** 대화를 시작하고 에이전트를 @멘션해 아이디어부터 검증하세요: Critic, **Red team**,
  **Assumption auditor**, **Novelty analyst**, Reviewer, 또는 직접 만든 에이전트. 내가 말하기 전에는 아무것도 시작되지
  않습니다([에이전트](../../guides/agents.md)).
- **카탈로그로 만드는 계획.** 원하는 것을 설명하세요. Haskap은 필요한 것을 묻고 115개 카탈로그 항목으로 워크플로를 제안합니다: 코딩 에이전트(OpenCode,
  Codex, OpenHands, Aider 등), 보안 스캐너(Trivy, Gitleaks, OSV-Scanner, Opengrep), 리서치·문서·미디어 도구, 스킬 팩.
  각각 특정 버전에 고정되어 제작자가 만든 그대로 실행됩니다([카탈로그 항목](../../guides/entries.md)).
- **아이디어부터 병합된 풀 리퀘스트까지.** 실행은 변경을 만들고, 테스트를 돌리고, 검사한 뒤, 다른 계열의 모델에게 리뷰를 받습니다. 내가 승인하면 Haskap이 풀
  리퀘스트를 열고, 내가 병합할 때까지 체크와 리뷰를 따라갑니다. 체크가 실패하면 **고치기**가 나타납니다([워크플로](../../guides/workflows.md)).
- **모든 도구에 같은 통제.** 모든 항목은 각자의 샌드박스에서, 내 연결을 사용해, 하나의 지출 한도 안에서 실행되며, 위험한 명령은 검사를 받고 만들어 낸 결과물도 검사를
  받습니다. 승인하기 전에는 아무것도 남지 않습니다([보안](security.md)).
- **나만의 에이전트와 워크플로.** 자주 하는 일을 맡을 에이전트를 만들어 달라고 Haskap에 요청하거나, 마음에 드는 워크플로를 저장하세요. 어느 대화에서든 내 에이전트를
  @멘션하고, 단계로 사용하고, 에이전트와 워크플로를 내보내거나 가져와 공유할 수 있습니다.
- **내 모델, 내 머신.** Claude, ChatGPT, GitHub Copilot, Kimi 또는 GLM 요금제, API 키, OpenRouter, 또는 로컬 모델을
  사용하세요([모델 제공자](../../models/providers.md)). 이 컴퓨터, 그 위의 VM, 또는 추가한 다른 머신에서 실행할 수
  있습니다([머신](../../guides/machines.md)).
- **누구나 프로젝트를 추가할 수 있습니다.** 카탈로그는 풀 리퀘스트로 늘어납니다: 항목으로 추가된 오픈 소스 프로젝트는 샌드박스, 한도, 모델 연결, 워크플로를 바로 갖추게
  됩니다([기여하기](CONTRIBUTING.md)).

## 설치

Linux에서는 커널 6.12 이상의 x86-64가 필요합니다. ARM64는 소스에서 동작하지만 처음부터 끝까지
검증되지는 않았습니다. Mac 앱은 [macOS](../../install/macos.md)를 참고하세요. 네이티브 Windows
지원은 실험적이며 Docker, WSL, 가상 머신 없이 동작합니다. [Windows](../../install/windows.md)를 참고하세요.

### 데스크톱 앱 (.deb)

[Releases](https://github.com/haskap-oss/haskap/releases)에서 `.deb`를 내려받은 다음:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

또는 소스 코드를 체크아웃한 폴더에서 `make deb`로 패키지를 직접 빌드하세요. [패키지 빌드](../../install/desktop-app.md#build-the-packages)를 참고하세요.

애플리케이션 메뉴에서 **Haskap OSS**를 여세요. 처음 시작하면 이 컴퓨터를 점검하고
어떤 크기로 설치할지(**Light**, **Medium** 또는 **Full**) 묻습니다. 선택하기 전에는 아무것도
설치되지 않습니다. 그다음 Haskap이 열립니다. 제거하려면: `sudo apt remove haskap-desktop`.

각 크기에 든 항목과 각각의 디스크 용량은 [설치 크기](../../install/sizes.md)에 있습니다.

### Mac 앱

Mac 앱은 가상 머신 없이 네이티브로 실행됩니다.
[Releases](https://github.com/haskap-oss/haskap/releases)에서 내려받은 다음, 처음 열 때의 절차,
Mac에서 무엇이 실행되는지, 실행이 어떻게 격리되는지는 [macOS](../../install/macos.md)를 읽어 보세요.

### 소스에서 설치

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh`는 빠진 것을 설치하고, 모든 다운로드를 고정된 해시와 대조해 검사한 뒤,
브라우저에서 Haskap을 엽니다. 설치를 이어 가거나 복구하려면 언제든 다시
실행하세요. `./setup.sh --required-only`는 카탈로그 항목을 건너뛰고,
`./setup.sh status`는 설치된 것을 보여 줍니다. 자세한 내용: [시작하기](../../install/getting-started.md).

## 처음 시작

1. **이 컴퓨터에서 시작**을 누르세요. 계정이 필요 없습니다. 다른 기기에서 Haskap을 열려면 나중에
   **설정, 액세스 및 기기**에서 로그인을 추가하세요([액세스](../../install/access.md)).
2. **Settings, Models**에서 모델을 연결하세요.
3. 새 대화에서 원하는 것을 설명하세요.

## 승인 모드

Haskap은 무엇이든 남기기 전에 실행이 만든 것을 검사합니다. 승인 모드는 Haskap이 묻지 않고 어디까지 하는지를 정합니다. 보내기 버튼 옆의 칩에서 고르세요. 기본값은 **묻기**입니다.

| | **묻기** | **검사 통과 시** | **완전 자동** |
|---|---|---|---|
| 실행이 만든 것을 남기기 | 묻기 | 모든 검사를 통과하면 유지, 아니면 묻기 | 유지하고 검사 결과를 알려 줌 |
| 실행 중에 그 계획 바꾸기 | 묻기 | 묻기 | 바꾸고 대화에서 알려 줌 |
| 실행의 지출 한도나 계획을 바꿀 수 있는 횟수 올리기 | 묻기 | 묻기 | 남은 작업이 그만한 가치가 있으면 올리고 알려 줌 |
| GitHub에 푸시 | 묻기 | 묻기 | 묻기 |
| **매우 높음** 위험으로 평가된 작업(게시, 결제 또는 되돌릴 수 없는 작업) | 묻기 | 묻기 | 묻기 |

어느 모드에서든 목표와 마지막 검사는 그대로이고, API 키의 하루 지출 상한도 지켜집니다. 새 모드는 그 뒤에 검사가 끝나는 모든 실행에 적용됩니다([Haskap이 실행을 이끄는 방식](../../guides/workflows.md#haskap-drives-the-run)).

## 문서

- [시작하기](../../install/getting-started.md)
- [카탈로그 항목](../../guides/entries.md)
- [모델 제공자](../../models/providers.md) 및 [제공자 규칙](../../models/providers-policy.md)
- [요금 및 한도](../../models/billing-and-limits.md)
- [보안](security.md)
- [macOS](../../install/macos.md)
- [Windows (실험적)](../../install/windows.md)
- [문제 해결](../../install/troubleshooting.md)
- [전체 문서](../../README.md)

## 자유 라이선스와 비자유 라이선스

Haskap과, 이 저장소에서 `nonfree_upstream/` 밖에 있는 모든 것은 오픈 소스입니다.
라이선스가 자유롭지 않은(예: 비상업적 용도 전용) 항목은 각자의 라이선스에 따라
`nonfree_upstream/`에 있으며, 계획이 그런 항목을 사용하기 전에 Haskap이 먼저 묻습니다.
Haskap의 어떤 기능도 이들을 필요로 하지 않습니다. [자유 항목과 비자유 항목](../../guides/entries.md#free-and-non-free-entries)과
[규정 준수](../../reference/compliance.md)를 참고하세요.

라이선스: Apache-2.0 ([LICENSE](../../../LICENSE)). [서드파티 고지](../../../THIRD_PARTY_NOTICES.md).

## 기여하기

도움을 주고 싶으신가요? 먼저 [Haskap에 기여하기](CONTRIBUTING.md)를 읽어 주세요. Haskap이 무엇인지, 모든 변경이 따르는 규칙이 무엇인지 설명합니다.
