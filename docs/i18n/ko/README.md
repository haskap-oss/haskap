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
  널리 쓰이는 오픈 소스 AI 에이전트와 워크플로를 내 Linux 또는 Mac 컴퓨터에서 수정 없이 실행하고,
  모두 같은 통제 아래에 둡니다: 각자의 샌드박스, 내가 정한 지출 한도,
  그리고 승인하기 전에는 아무것도 남기지 않는다는 원칙.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **알파 버전입니다.** Haskap은 Linux와 macOS에서 실행됩니다. 버그와 변경이 있을 수 있습니다.

## 하는 일

- **오픈 소스 프로젝트 카탈로그.** 코딩 에이전트, 리서치 도구, 보안 스캐너,
  스킬 팩 등이 있으며, 각각 특정 버전에 고정되어 제작자가 만든 그대로 실행됩니다
  ([카탈로그 항목](../../guides/entries.md)).
- **하나의 대화.** 원하는 것을 설명하세요. Haskap은 필요한 것을 묻고, 설치된 것으로
  계획을 제안하며, Start run(실행 시작)을 누르면 실행합니다.
- **모든 항목에 같은 통제.** 모든 실행은 샌드박스 안에서 이루어지고, 내 연결을 사용하며,
  지출 한도 안에 머물고, 위험한 명령은 검사를 받으며, 만들어 낸 결과물도
  검사를 받습니다. 무엇이든 남기기 전에 결과를 직접 승인합니다([보안](security.md)).
- **나만의 에이전트와 워크플로.** 자주 하는 일을 맡을 에이전트를 만들어 달라고 Haskap에 요청한 다음,
  어느 대화에서든 @멘션하거나 워크플로의 한 단계로 사용하세요
  ([에이전트](../../guides/agents.md), [워크플로](../../guides/workflows.md)).
- **내 모델.** Settings, Models에서 Claude, ChatGPT, Kimi 또는 GLM 요금제, GitHub Copilot(실험적), OpenRouter, API 키, 또는
  Ollama나 llama.cpp 같은 로컬 모델 서버를 연결하세요([모델 제공자](../../models/providers.md)).
- **실행할 곳.** 단계를 이 컴퓨터, 그 안의 Linux VM, 또는 Settings, Machines에서 추가한 다른 컴퓨터나 서버에서 실행하세요. 어디서나 같은 통제가
  적용됩니다([머신](../../guides/machines.md)).
- **크루.** 신뢰하는 사람들과 대화를 공유하세요. 각자 자신의 Haskap을 쓰며, 호스트의 Haskap이 계획을 보관하고 실행합니다([크루](../../guides/crews.md)).
- **다른 기기에서.** 집에서나 Tailscale 같은 VPN을 통해 휴대폰이나 다른 컴퓨터에서 Haskap을 여세요. 작업은 계속 이 컴퓨터에서 실행됩니다([원격
  접속](../../install/remote.md)).
- **모든 페이지의 도움말.** **?** 버튼은 Haskap 자체 문서를 바탕으로 Haskap에 관한 질문에 답합니다([도움말
  도우미](../../guides/help-assistant.md)). Haskap의 페이지는 16개 언어로 제공됩니다.

## 설치

Linux에서는 커널 6.12 이상의 x86-64가 필요합니다. ARM64는 소스에서 동작하지만 처음부터 끝까지
검증되지는 않았습니다. Mac 앱은 [macOS](../../install/macos.md)를 참고하세요. 네이티브 Windows
지원은 실험적이며 직접 켜야 합니다. [Windows](../../install/windows.md)를 참고하세요.

### 데스크톱 앱 (.deb)

[Releases](https://github.com/haskap-oss/haskap/releases)에서 `.deb`를 내려받은 다음:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

애플리케이션 메뉴에서 **Haskap OSS**를 여세요. 처음 시작하면 이 컴퓨터를 점검하고
어떤 크기로 설치할지(**Light**, **Medium** 또는 **Full**) 묻습니다. 선택하기 전에는 아무것도
설치되지 않습니다. 그다음 소유자를 설정하라고 요청합니다. 제거하려면: `sudo apt remove haskap-desktop`.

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
`./setup.sh check`는 설치된 것을 보여 줍니다. 자세한 내용: [시작하기](../../install/getting-started.md).

## 처음 시작

1. 소유자가 되세요: Gmail 주소, Haskap 비밀번호, Gmail 앱 비밀번호를 입력한 다음,
   Haskap이 이메일로 보내는 코드를 입력합니다([로그인](../../install/access.md)).
2. **Settings, Models**에서 모델을 연결하세요.
3. 새 대화에서 원하는 것을 설명하세요.

## 문서

- [시작하기](../../install/getting-started.md)
- [카탈로그 항목](../../guides/entries.md)
- [에이전트](../../guides/agents.md) 및 [워크플로](../../guides/workflows.md)
- [머신](../../guides/machines.md) 및 [크루](../../guides/crews.md)
- [원격 접속](../../install/remote.md)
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
[규정 준수](../../../COMPLIANCE.md)를 참고하세요.

라이선스: Apache-2.0 ([LICENSE](../../../LICENSE)). [서드파티 고지](../../../THIRD_PARTY_NOTICES.md).
