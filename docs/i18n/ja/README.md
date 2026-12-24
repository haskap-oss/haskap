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
  オープンソースのソフトウェア工場です。最良のオープンソース AI プロジェクトを、それぞれが最も得意とする作業に使い、あなたのアイデアからマージされたプルリクエストまでをひとつのパイプラインにつなぎます。お使いのコンピューターで改変せずに実行し、どれも同じ管理のもとで動きます。サンドボックス、あなたの支出上限、そしてあなたが承認するまで何も残さないことです。
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **アルファ版です。** Haskap は Linux と macOS で動作します。バグや変更があるものと考えてください。

## できること

ソフトウェアをきちんと作るには、多くのステップが必要です。アイデアを形にし、計画を立て、コードを書き、テストし、セキュリティ上の問題がないかスキャンし、レビューし、リリースする。オールインワンのツールは、その一部をうまくこなしても、残りはおまけ程度です。Haskap は各ステップを、まさにそのステップのために作られ、すでに多くの人に使われ検証されてきたオープンソースプロジェクトに任せ、それらを会話から実行するひとつのパイプラインにつなぎます。

- **何かを実行する前に話し合う。** 会話を始めてエージェントを @メンションし、まずアイデアを試してもらいましょう。Critic、**Red team**、**Assumption auditor**、**Novelty analyst**、Reviewer、あるいは自分で作ったエージェントです。あなたが指示するまで何も始まりません（[エージェント](../../guides/agents.md)）。
- **カタログから組み立てる計画。** やりたいことを説明してください。Haskap は必要なことを尋ね、115 のカタログエントリーからワークフローを提案します。コーディングエージェント（OpenCode、Codex、OpenHands、Aider など）、セキュリティスキャナー（Trivy、Gitleaks、OSV-Scanner、Opengrep）、リサーチ、ドキュメント、メディアのツール、そしてスキルパックです。どれもバージョンを固定し、作者が作ったとおりに実行します（[カタログエントリー](../../guides/entries.md)）。
- **アイデアからマージされたプルリクエストまで。** 実行では、変更を作り、テストを走らせ、チェックし、別のモデルファミリーのモデルにレビューさせます。あなたが承認すると、Haskap がプルリクエストを開き、あなたがマージするまでそのチェックとレビューを追いかけます。チェックが失敗すると **修正する** が表示されます（[ワークフロー](../../guides/workflows.md)）。
- **どのツールにも同じ管理。** どのエントリーも専用のサンドボックスで、あなたの接続を使い、ひとつの支出上限の範囲で動き、危険なコマンドがチェックされ、作ったものもチェックされます。あなたが承認するまで何も残りません（[セキュリティ](security.md)）。
- **あなた自身のエージェントとワークフロー。** よく行う仕事のためのエージェントを Haskap に作らせたり、気に入ったワークフローを保存したりできます。自分のエージェントはどの会話でも @メンションでき、ステップとしても使えます。エージェントとワークフローは、エクスポートとインポートで共有できます。
- **あなたのモデル、あなたのマシン。** Claude、ChatGPT、GitHub Copilot、Kimi、GLM のプラン、API キー、OpenRouter、またはローカルモデルを使えます（[モデルプロバイダー](../../models/providers.md)）。このコンピューター、その上の VM、または追加した別のマシンで実行できます（[マシン](../../guides/machines.md)）。
- **誰でもプロジェクトを追加できる。** カタログはプルリクエストで増えていきます。エントリーとして追加されたオープンソースプロジェクトは、すぐにサンドボックス、上限、モデル接続、ワークフローを利用できます（[コントリビュート](CONTRIBUTING.md)）。

## インストール

Linux では、カーネル 6.12 以降の x86-64 が必要です。ARM64 はソースからなら動作しますが、エンドツーエンドでは検証されていません。Mac アプリについては [macOS](../../install/macos.md) を参照してください。ネイティブの Windows サポートは実験的で、Docker、WSL、仮想マシンを必要としません。[Windows](../../install/windows.md) を参照してください。

### デスクトップアプリ (.deb)

[Releases](https://github.com/haskap-oss/haskap/releases) から `.deb` をダウンロードし、次を実行します。

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

ソースコードのチェックアウトで `make deb` を実行して、自分でパッケージをビルドすることもできます。[パッケージのビルド](../../install/desktop-app.md#build-the-packages)を参照してください。

アプリケーションメニューから **Haskap OSS** を開きます。初回起動時にこのコンピューターを確認し、どのサイズをインストールするか（**Light**、**Medium**、**Full**）を尋ねます。選ぶまで何もインストールされません。続いて Haskap が開きます。削除するには `sudo apt remove haskap-desktop` を実行します。

各サイズのエントリーとそれぞれのディスク容量は[インストールサイズ](../../install/sizes.md)にあります。

### Mac アプリ

Mac アプリは仮想マシンなしでネイティブに動作します。[Releases](https://github.com/haskap-oss/haskap/releases) からダウンロードし、初回の起動、Mac で何が動くか、実行がどのように閉じ込められるかについて [macOS](../../install/macos.md) をお読みください。

### ソースから

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` は足りないものをインストールし、すべてのダウンロードを固定されたハッシュと照合し、ブラウザーで Haskap を開きます。インストールを続けたり修復したりするには、いつでも再実行してください。`./setup.sh --required-only` はカタログエントリーを省略し、`./setup.sh status` はインストール済みのものを表示します。詳細は [はじめに](../../install/getting-started.md) を参照してください。

## 初回起動

1. **このコンピューターで開始** を押します。アカウントは必要ありません。Haskap を別のデバイスから開くには、あとで設定の **アクセスとデバイス** でサインインを追加します（[アクセス](../../install/access.md)）。
2. **Settings, Models** でモデルを接続します。
3. 新しい会話で、やりたいことを説明します。

## 承認モード

Haskap は、何かを残す前に、実行が作ったものをチェックします。承認モードは、Haskap があなたに確認せずにどこまで行うかを決めます。送信ボタンの横のチップで選びます。既定は **確認する** です。

| | **確認する** | **チェック合格時** | **完全自動** |
|---|---|---|---|
| 実行が作ったものを残す | 確認 | すべてのチェックに合格すれば保持、そうでなければ確認 | 保持し、チェックの結果を伝える |
| 実行中にその計画を変える | 確認 | 確認 | 変更し、会話でそう伝える |
| 実行の支出上限や、計画を変えられる回数を引き上げる | 確認 | 確認 | 残りにその価値があれば引き上げ、そう伝える |
| GitHub へのプッシュ | 確認 | 確認 | 確認 |
| リスクが **非常に高い** と評価された操作（投稿、支払い、元に戻せない操作） | 確認 | 確認 | 確認 |

どのモードでも、目標と最後のチェックはそのままで、API キーの 1 日の支出上限も守られます。新しいモードは、それ以降にチェックが終わるすべての実行に適用されます（[Haskap が実行を進める仕組み](../../guides/workflows.md#haskap-drives-the-run)）。

## ドキュメント

- [はじめに](../../install/getting-started.md)
- [カタログエントリー](../../guides/entries.md)
- [モデルプロバイダー](../../models/providers.md) と [プロバイダーのルール](../../models/providers-policy.md)
- [課金と上限](../../models/billing-and-limits.md)
- [セキュリティ](security.md)
- [macOS](../../install/macos.md)
- [Windows（実験的）](../../install/windows.md)
- [トラブルシューティング](../../install/troubleshooting.md)
- [すべてのドキュメント](../../README.md)

## フリーと非フリー

Haskap、およびこのリポジトリのうち `nonfree_upstream/` 以外のすべてはオープンソースです。ライセンスがフリーでないエントリー（非商用限定のものなど）は、それぞれ独自のライセンスのもとで `nonfree_upstream/` に置かれ、計画でそれを使う前に Haskap が確認を求めます。Haskap のどの部分もそれらを必要としません。[フリーと非フリーのエントリー](../../guides/entries.md#free-and-non-free-entries) と [コンプライアンス](../../reference/compliance.md) を参照してください。

ライセンス: Apache-2.0（[LICENSE](../../../LICENSE)）。[サードパーティーに関する通知](../../../THIRD_PARTY_NOTICES.md)。

## コントリビュート

協力したい方は、まず [Haskap へのコントリビュート](CONTRIBUTING.md) をお読みください。Haskap とは何か、そしてすべての変更が従うルールが書かれています。
