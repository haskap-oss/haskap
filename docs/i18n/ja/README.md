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
  <b>日本語</b> ·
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

この文書は[英語版](../../../README.md)の翻訳であり、内容に食い違いがある場合は英語版が正となります。

<p align="center">
  人気のオープンソース AI エージェントとワークフローを、お使いの Linux または Mac のコンピューターで改変せずに実行します。どれも同じ管理のもとで動きます。専用のサンドボックス、あなたの支出上限、そしてあなたが承認するまで何も残さないことです。
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **アルファ版です。** Haskap は Linux と macOS で動作します。バグや変更があるものと考えてください。

## できること

- **オープンソースプロジェクトのカタログ。** コーディングエージェント、リサーチツール、セキュリティスキャナー、スキルパックなどを、それぞれバージョンを固定し、作者が作ったとおりに実行します（[カタログエントリー](../../guides/entries.md)）。
- **ひとつの会話。** やりたいことを説明してください。Haskap は必要なことを尋ね、インストール済みのものを使った計画を提案し、Start run を押すとそれを実行します。
- **すべてのエントリーに同じ管理。** どの実行もサンドボックス化され、あなたの接続を使い、支出上限の範囲に収まり、危険なコマンドがチェックされ、作ったものもチェックされます。何かが残される前に、あなたが結果を承認します（[セキュリティ](security.md)）。
- **あなた自身のエージェントとワークフロー。** よく行う仕事のためのエージェントを Haskap に作らせ、どの会話でも @メンションしたり、ワークフローのステップとして使ったりできます（[エージェント](../../guides/agents.md)、[ワークフロー](../../guides/workflows.md)）。
- **あなたのモデル。** Settings, Models で、Claude、ChatGPT、Kimi、GLM のプラン、GitHub Copilot（試験運用）、OpenRouter、API キー、または Ollama や llama.cpp などのローカルモデルサーバーを接続します（[モデルプロバイダー](../../models/providers.md)）。
- **実行する場所。** ステップを、このコンピューター、その上の Linux VM、または Settings, Machines で追加した別のコンピューターやサーバーで実行できます。どこでも同じ管理が適用されます（[マシン](../../guides/machines.md)）。
- **クルー。** 信頼できる人と会話を共有します。各自が自分の Haskap を使い、ホストの Haskap が計画を保持して実行します（[クルー](../../guides/crews.md)）。
- **ほかのデバイスから。** 自宅から、または Tailscale などの VPN 経由で、スマートフォンや別のコンピューターから Haskap を開けます。作業はこのコンピューターで実行され続けます（[リモートアクセス](../../install/remote.md)）。
- **すべてのページにヘルプ。** **?** ボタンは、Haskap 自身のドキュメントをもとに Haskap についての質問に答えます（[ヘルプアシスタント](../../guides/help-assistant.md)）。Haskap のページは 16 言語で表示できます。

## インストール

Linux では、カーネル 6.12 以降の x86-64 が必要です。ARM64 はソースからなら動作しますが、エンドツーエンドでは検証されていません。Mac アプリについては [macOS](../../install/macos.md) を参照してください。ネイティブの Windows サポートは実験的で、明示的に有効にした場合のみ使えます。[Windows](../../install/windows.md) を参照してください。

### デスクトップアプリ (.deb)

[Releases](https://github.com/haskap-oss/haskap/releases) から `.deb` をダウンロードし、次を実行します。

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

アプリケーションメニューから **Haskap OSS** を開きます。初回起動時にこのコンピューターを確認し、どのサイズをインストールするか（**Light**、**Medium**、**Full**）を尋ねます。選ぶまで何もインストールされません。続いてオーナーの設定を求められます。削除するには `sudo apt remove haskap-desktop` を実行します。

### Mac アプリ

Mac アプリは仮想マシンなしでネイティブに動作します。[Releases](https://github.com/haskap-oss/haskap/releases) からダウンロードし、初回の起動、Mac で何が動くか、実行がどのように閉じ込められるかについて [macOS](../../install/macos.md) をお読みください。

### ソースから

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` は足りないものをインストールし、すべてのダウンロードを固定されたハッシュと照合し、ブラウザーで Haskap を開きます。インストールを続けたり修復したりするには、いつでも再実行してください。`./setup.sh --required-only` はカタログエントリーを省略し、`./setup.sh check` はインストール済みのものを表示します。詳細は [はじめに](../../install/getting-started.md) を参照してください。

## 初回起動

1. オーナーになります。Gmail アドレス、Haskap のパスワード、Gmail のアプリパスワードを入力し、続いて Haskap がメールで送るコードを入力します（[サインイン](../../install/access.md)）。
2. **Settings, Models** でモデルを接続します。
3. 新しい会話で、やりたいことを説明します。

## ドキュメント

- [はじめに](../../install/getting-started.md)
- [カタログエントリー](../../guides/entries.md)
- [エージェント](../../guides/agents.md) と [ワークフロー](../../guides/workflows.md)
- [マシン](../../guides/machines.md) と [クルー](../../guides/crews.md)
- [リモートアクセス](../../install/remote.md)
- [モデルプロバイダー](../../models/providers.md) と [プロバイダーのルール](../../models/providers-policy.md)
- [課金と上限](../../models/billing-and-limits.md)
- [セキュリティ](security.md)
- [macOS](../../install/macos.md)
- [Windows（実験的）](../../install/windows.md)
- [トラブルシューティング](../../install/troubleshooting.md)
- [すべてのドキュメント](../../README.md)

## フリーと非フリー

Haskap、およびこのリポジトリのうち `nonfree_upstream/` 以外のすべてはオープンソースです。ライセンスがフリーでないエントリー（非商用限定のものなど）は、それぞれ独自のライセンスのもとで `nonfree_upstream/` に置かれ、計画でそれを使う前に Haskap が確認を求めます。Haskap のどの部分もそれらを必要としません。[フリーと非フリーのエントリー](../../guides/entries.md#free-and-non-free-entries) と [コンプライアンス](../../../COMPLIANCE.md) を参照してください。

ライセンス: Apache-2.0（[LICENSE](../../../LICENSE)）。[サードパーティーに関する通知](../../../THIRD_PARTY_NOTICES.md)。
