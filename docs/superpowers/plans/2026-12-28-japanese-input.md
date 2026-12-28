# 日本語入力(Mozc) 実装計画

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Gemini PDAでMozcによる日本語入力を使えるようにし、左バーのアイコンで状態を見せ、切り替える。

**Architecture:** fcitx5がUmbrielの入力メソッドとして動く。`ime-watch`がD-Busの通知を状態の行に変え、Noctaliaのプラグインがそれを`runStream`で読んで表示する。フォントは独立したパッケージ。

**Tech Stack:** POSIX sh(`busctl`、`dbus-monitor`)、Luau(Noctalia 5.8、`plugin_api = 24`)、fontconfig、makepkg、Python `unittest`。

**Spec:** `docs/superpowers/specs/2026-12-28-japanese-input-design.md`

## Global Constraints

- 定期的な確認(ポーリング)をしない。
- `fcitx5-mozc`と`ttf-biz-ud-gothic`は`optdepends`。なくてもエラーもアイコンも出ない。
- 画面の文字は英語。各ファイルの先頭に`# SPDX-License-Identifier: MIT`(形式が許すもの)。
- コミットは`area: summary`、`Signed-off-by`と`Co-Authored-By`付き。pushと実機への変更は了承を取ってから。

## Review Focus

1. **fcitx5が起動していない、または途中で落ちる。** アイコンが消え、勝手に起動もしない(タスク2)。
2. **fcitx5がバーより後に起動する。** その時点でアイコンが出る(タスク2)。
3. **同じ状態の通知が続く。** 行を増やさない(タスク2)。
4. **fcitx5が返事をしない。** 25秒(D-Busの標準)で諦め、アイコンを消す(タスク2)。
5. **日本語フォントを入れても英数字の書体が変わらない**(タスク1)。

### Task 1: フォントのパッケージ

**Files:** Create `packages/ttf-biz-ud-gothic/{PKGBUILD,64-biz-ud-gothic.conf,OFL.txt}`、`packages/gemini-base/tests/test_fonts.py`。Modify `card/build-packages.sh`(`ALL`)、`README.md`。

**Interfaces:** Produces: ファミリー名`BIZ UDPGothic`、`BIZ UDGothic`。

- [ ] テスト: 規則を通した`fc-match`で、かな(`charset=3042`)は`sans-serif`と`serif`が`BIZ UDPGothic`、`monospace`が`BIZ UDGothic`。かなの指定がなければDejaVuのまま。失敗を確かめる
- [ ] 規則とPKGBUILDを書く。zipは`sha256=30692df6…cd759`で固定。規則は`conf.avail`に置き、`conf.default`からリンクする
- [ ] テストが通ることを確かめ、コミット

### Task 2: 状態を流す`ime-watch`

**Files:** Create `packages/gemini-base/ime-watch`、`packages/gemini-base/tests/test_ime_watch.py`。

**Interfaces:** Produces: `/usr/lib/gemini/ime-watch`。標準出力に`on`、`off`、`none`を1行ずつ。最初に1回、その後は変わったときだけ。

- [ ] テスト(偽の`busctl`と`dbus-monitor`): `State`の2が`on`、0と1が`off`、失敗が`none`。同じ状態は1行だけ。監視が終われば`none`。`busctl`は`--auto-start=no --timeout=25`で呼ぶ。失敗を確かめる
- [ ] 実装する。監視の対象は`NewIcon`と、`org.fcitx.Fcitx5`の`NameOwnerChanged`だけ
- [ ] テストが通ることを確かめ、コミット

### Task 3: アイコン、fcitx5の設定、パッケージ

**Files:** Create `packages/gemini-base/{input-method-plugin.toml,input-method-indicator.luau,fcitx5-config,fcitx5-profile,fcitx5-classicui.conf}`、`tests/test_input_method.py`。Modify `PKGBUILD`、`umbriel.toml`、`noctalia.toml`、`tests/test_package.py`。

**Interfaces:** Consumes: Task 2の3つの行。Produces: バーの部品`gemini/input-method:indicator`。

- [ ] テスト: バーの末尾の先頭が新しい部品。プラグインが3つの状態を扱い、クリックで`fcitx5-remote -t`。`ShareInputState=All`、グループは`keyboard-us`と`mozc`、候補の書体は`BIZ UDPGothic`。自動起動はfcitx5付属のもの(systemdが実行)に任せ、X11部分は設定で止める。全ファイルが`source`と`package()`にある。失敗を確かめる
- [ ] 実装し、`gemini-base`を98-1.4にする
- [ ] 全テストを通し、コミット

### Task 4: ビルドと実機

- [ ] コンテナで2つのパッケージをビルドし、中身を確かめる
- [ ] インストール用スクリプトを実機に置き、ユーザーが`sudo`で実行する
- [ ] 実機で確かめる: Fn+Qとタップの切り替えとアイコン、foot・qutebrowser・ランチャーでの入力、変換、候補の表示、待機中のCPU使用
