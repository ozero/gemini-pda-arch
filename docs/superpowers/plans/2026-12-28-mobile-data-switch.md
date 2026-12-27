# モバイルデータのon/off 実装計画

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** モバイルデータをonにするたびにSIMを読み直し、そのSIMに合う設定で4Gにつなぐ。操作はバーのアイコンと端末内の画面で行う。

**Architecture:** 接続先を決める処理(`modem_carriers.py`)と保存(`modem_store.py`)を、ATコマンドを扱う`mt6797-modem.py`から分ける。画面(`modem-setup`)は一般ユーザーで動き、`modem-switch`だけをsudoで呼ぶ。常駐処理が状態ファイルを書き、バーのプラグインはそれを読むだけ。

**Tech Stack:** Python 3(標準ライブラリだけ。実機は3.14、チェック用コンテナは3.12)、`unittest`、POSIX sh、Luau(Noctalia 5.8、`plugin_api = 24`)、systemd、sudo。

**Spec:** `docs/superpowers/specs/2026-12-28-mobile-data-switch-design.md`

## Global Constraints

- 依存パッケージを増やさない。画面の文字は英語。
- IMSI、ICCID、電話番号、ログイン情報を、ログ、画面、状態ファイル、例外の文に出さない。事業者番号(5〜6桁)と名前だけ出してよい。
- テスト用のSIM情報はすべて架空。ICCIDは`98180000000000000010`(CRSMの16進表記)、IMSIは`440110000000001`の形にする。
- `AT+CFUN=1,1`は禁止。モデムの電源投入は起動ごとに1回だけ。
- 経路のmetricは`2048`(Wi-Fiは1024)。DNSの設定方法は今の`configure_interface`のまま。
- `/etc/gemini/modem.json`は0600、一時ファイルからの置き換えで書く。`/run/gemini/mobile-data.json`は0644。
- ビルド中とテスト中は通信しない。
- 各ファイルの先頭に`# SPDX-License-Identifier: MIT`。生成する`carriers.json`だけApache-2.0。
- コミットは`area: lower-case summary`、`Signed-off-by: ozero <139508+ozero@users.noreply.github.com>`、`Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`。
- pushと、実機のパッケージ更新・設定変更は、その前にユーザーの了承を取る。

## 設計書から変える点

| 変更 | 理由 |
|---|---|
| `modem-switch`に操作`list`を足す | 候補が1件だけのSIM(楽天など)でも`Change connection`で候補を出すため。設計書の4つの操作では出せない |
| ドコモのGID1(`00FFFF`、`01FFFF`)は自動で決めず、`spmode.ne.jp`を候補の先頭に出すだけにする | AOSPの一覧はドコモ回線のMVNOをGID1で区別していない。MVNOのSIMに誤ってドコモの設定を使うと、90秒待って失敗する |
| 保存データに`last`(最後に使ったSIMの識別値)を足す | offの間に`last used`の名前を出すため。日付だけでは同じ日の2枚を区別できない |
| `gemini-modem.service`から`ConditionPathExists`を外す | 設定ファイルがない新しい端末で、アイコンが出ず、操作を始められないため |
| 例外の文からATコマンドの引数と応答を除く | 今は失敗時に`AT+CGAUTH`のパスワードや応答がログに出うるため |

## Review Focus

1. **onの途中でoffを押す。** 最大90秒待たせず、数秒でoffになる(タスク4)。
2. **`modem.json`が0バイトか壊れている**(電池切れなど)。上書きせず、`config`の理由を出して止まる(タスク2、4)。
3. **SIMの名前に制御文字やUCS-2が入っている。** 端末の表示を壊さず、読めなければ一覧の名前を使う(タスク3)。
4. **接続中に端末の窓を閉じる。** 接続は続き、つながった設定は記憶される(タスク5)。
5. **窓が小さい、または途中で大きさが変わる。** 40桁×10行でも落ちずに操作できる(タスク6)。

## ファイル構成

| ファイル(`packages/gemini-base/`) | 役割 |
|---|---|
| `carrier-hints.json`(新規、手書き) | ローマ字名とGID1の見分け表 |
| `carriers.json`、`carriers.LICENSE`(新規) | 生成した一覧と、出典・Apache-2.0の全文 |
| `modem_carriers.py`(新規) | 候補を決める。ファイル読み込み以外の入出力なし |
| `modem_store.py`(新規) | `modem.json`の読み書き、移行、SIMの識別値 |
| `mt6797-modem.py`(変更) | AT手順、SIM読み取り、on/off、常駐、状態ファイル |
| `modem-switch`、`sudoers-modem`(新規) | sudoで許す入口 |
| `modem-setup`(新規) | 端末の画面 |
| `mobile-data-plugin.toml`、`mobile-data-indicator.luau`(新規) | バーのアイコン |
| `tests/`(新規) | `fake_at.py`と`test_*.py` |
| `../../card/update-carriers.py`(新規) | 一覧の生成(開発時だけ) |

テストの実行は、どのタスクでも `python3 -B -m unittest discover -s packages/gemini-base/tests -v`。

---

### Task 1: キャリア一覧と、接続先を決める処理

**Files:**
- Create: `card/update-carriers.py`, `packages/gemini-base/{carrier-hints.json,carriers.json,carriers.LICENSE,modem_carriers.py}`
- Create: `packages/gemini-base/tests/test_carriers.py`
- Modify: `check`(Python構文チェックの後)

**Interfaces — Produces** (`modem_carriers.py`):
- `Profile = dict` キーは`label, apn, auth, user, password`。`auth`は`0`なし、`1` PAP、`2` CHAP、`3` PAPまたはCHAP。
- `class Carriers`: `Carriers.load(directory: Path) -> Carriers`(`carriers.json`と`carrier-hints.json`を読む)
- `Carriers.plmn(imsi_prefix: str, mnc_digits: int | None) -> str` — `imsi_prefix`はIMSIの先頭6桁
- `Carriers.decide(plmn: str, gid1: str, spn: str) -> tuple[Profile | None, list[Profile]]` — 自動で決まった接続先(なければ`None`)と、並べ替えた全候補

**データの形:**
- `carriers.json`: `{"sources": [{"url","commit","sha256"}...], "carriers": {"44011": [["Rakuten","rakuten.jp",0,"",""]]}}`。キーはソートし、1事業者1行で書く。
- `carrier-hints.json`: `{"names": {"<元の名前>": "<表示名>"}, "gid1": [{"plmn": [...], "prefix": "26", "list": "44051", "labels": ["povo 2.0"], "auto": true}]}`

**GID1の表**(prefixの比較は大文字にそろえ、SIMの値が短ければ右を`F`で埋める):

| plmn | prefix | list | labels | auto |
|---|---|---|---|---|
| 44050 44051 44052 44054 | `10` | 44051 | auの4件 | false |
| 44050 44051 44054 | `20` | 44051 | UQ mobile | true |
| 44051 44054 | `22` | 44051 | J:COM MOBILE (A) | true |
| 44051 44054 | `24` | 44051 | BIGLOBE (type A) | true |
| 44051 44054 | `26` | 44051 | povo 2.0 | true |
| 44020 | `48FFFF` | 44020 | LINEMO | true |
| 44020 | `01FFFF` `16FFFF` | 44020 | Y!mobile | true |
| 44010 | `00FFFF` `01FFFF` | 44010 | docomo (sp-mode) | false |

- [ ] **Step 1: 失敗するテストを書く** (`test_carriers.py`。同梱の実データを使う)

```python
C = modem_carriers.Carriers.load(BASE)
def apn(p): return p["apn"] if p else None

def test_single_candidate_is_decided(self):
    chosen, all_ = C.decide("44011", "", "Rakuten")
    self.assertEqual((apn(chosen), chosen["auth"], len(all_)), ("rakuten.jp", 0, 1))
def test_povo_by_gid1(self):
    self.assertEqual(apn(C.decide("44051", "26FF", "")[0]), "povo.jp")
    self.assertEqual(apn(C.decide("44054", "26", "")[0]), "povo.jp")
def test_linemo_and_ymobile_share_an_apn_but_not_a_login(self):
    a, b = C.decide("44020", "48ffff", "")[0], C.decide("44020", "16FFFF", "")[0]
    self.assertEqual((a["label"], b["label"]), ("LINEMO", "Y!mobile"))
    self.assertNotEqual(a["user"], b["user"])
def test_docomo_is_only_put_first(self):
    chosen, all_ = C.decide("44010", "00FFFF", "")
    self.assertIsNone(chosen); self.assertEqual(all_[0]["apn"], "spmode.ne.jp"); self.assertEqual(len(all_), 21)
def test_au_is_only_put_first(self):
    chosen, all_ = C.decide("44051", "10", "")
    self.assertIsNone(chosen); self.assertTrue(all(p["label"].startswith("au ") for p in all_[:4]))
def test_spn_sorts_only(self):
    chosen, all_ = C.decide("44010", "", "IIJ")
    self.assertIsNone(chosen); self.assertEqual(all_[0]["apn"], "iijmio.jp")
def test_iijmio_types(self):
    for plmn in ("44003", "44010", "44051"):
        self.assertIn(("iijmio.jp", 3), [(p["apn"], p["auth"]) for p in C.decide(plmn, "", "")[1]])
def test_unknown_operator(self): self.assertEqual(C.decide("99999", "", ""), (None, []))
def test_plmn_digits(self):
    self.assertEqual(C.plmn("440110", 2), "44011"); self.assertEqual(C.plmn("310260", 3), "310260")
    self.assertEqual(C.plmn("440110", None), "44011"); self.assertEqual(C.plmn("310260", None), "310260")
def test_japanese_operators_have_ascii_names(self):
    for plmn, rows in C.data.items():
        if plmn[:3] in ("440", "441"): self.assertTrue(all(r[0].isascii() for r in rows), plmn)
def test_values_fit_the_modem(self):
    for rows in C.data.values():
        for _label, apn_, auth, user, password in rows:
            self.assertIn(auth, (0, 1, 2, 3)); self.assertLessEqual(max(map(len, (apn_, user, password))), 100)
            self.assertFalse(set('"\r\n\0') & set(apn_ + user + password))
```

- [ ] **Step 2: 実行して失敗を確かめる** — Expected: `ModuleNotFoundError: modem_carriers`

- [ ] **Step 3: `card/update-carriers.py [--from DIR]`を書いて一覧を生成する**

  取得元(括弧内はsha256の先頭。スクリプトには全桁を書き、違えば止める):
  - `https://raw.githubusercontent.com/LineageOS/android_vendor_lineage/3d683b1cdc0c76722069693d8d5e73d31004edf6/prebuilt/common/etc/apns-conf.xml`(`1a3e233a34b35781`)
  - `https://android.googlesource.com/device/sample/+/73f904fbeb872f5675cb5f18cd9dfb15856425a6/etc/apns-full-conf.xml?format=TEXT`(base64、`9e44015793ec01d0`)
  - `https://android.googlesource.com/platform/packages/providers/TelephonyProvider/+/bca387f553a4493c88e24455172225fd1049c91f/assets/latest_carrier_id/carrier_list.textpb?format=TEXT`(base64、`a6a8cc44afb9ad09`)

  `--from`は、同じ3つを`lineage.xml`、`aosp.xml`、`carrier_list.textpb`の名前で置いたフォルダ。規則:
  - `type`が空か、カンマ区切りに`default`を含むものを残す。`mcc`か`apn`がないもの、`carrier_enabled="false"`は除く。
  - `authtype`がないか`-1`なら、ユーザー名があれば`3`、なければ`0`。
  - Lineageを先に入れる(事業者、名前、APN、ログインが同じものは1件)。AOSPは、同じ事業者・APN(小文字)・ユーザー名がまだないものだけ足す。
  - 名前は`names`で置き換える。440/441でASCIIにならない名前が残れば止める。それ以外で漢字・かな・ハングルを含む名前は、APNで置き換える。
  - `gid1`の表の各行が`carrier_list.textpb`にあり、`labels`が一覧にあることを確かめる。なければ止める。

  Run: `card/update-carriers.py --from ~/build/gemini-pda/apn-research` / Expected: `44010=21 44051=14 44020=9 44003=2 44013=2 44011=1`

- [ ] **Step 4: `modem_carriers.py`を実装し、テストを通す**

  候補の順は、GID1の一致、SPNの一致(大文字小文字を無視し、一方が他方の先頭に含まれる)、元の順。自動で決めるのは、`auto`の行が1件に決まるときか、重複を除いた候補が1件のとき。`plmn()`は桁数が不明なら、一覧にある方(両方あれば5桁)を選ぶ。どちらもなければ5桁。

- [ ] **Step 5: `check`にテストの実行を足す** — 既存の`fail`を使い、失敗時は`fail 'the modem tests'`。Run: `./check`(ShellCheck入りのコンテナで)。`gemini-modem-calibration`のSC2174の警告は以前からあるので、同じコミットで`mkdir -p`と`chmod`に分けて直す。Expected: `check=pass`

- [ ] **Step 6: コミット** — `gemini-base: bundle a public list of carriers`

---

### Task 2: SIMごとの記憶

**Files:** Create: `packages/gemini-base/modem_store.py`, `packages/gemini-base/tests/test_store.py`

**Interfaces — Produces:**
- `class StoreError(RuntimeError)`
- `load(path: Path) -> dict` — `{"version": 2, "auto": bool, "salt": hex32文字, "last": str, "sims": {...}}`。旧形式の設定は`"legacy"`に入れて返す。ファイルがなければ`auto`は`False`、`salt`は新しい乱数。
- `save(path: Path, data: dict) -> None`
- `sim_key(data: dict, iccid_hex: str) -> str` — `hashlib.scrypt(iccid大文字, salt, n=2**14, r=8, p=1, dklen=16).hex()`
- `recall(data, key) -> dict | None` / `remember(data, key, profile, erat) -> None`(`last_used`と`last`も更新) / `forget(data, key) -> bool`
- `take_legacy(data, candidates: list) -> dict | None` — 候補に同じAPNがあるときだけ返す。`data`は変えない(`remember`が成功時に`legacy`を消す)
- `last_label(data) -> str`

- [ ] **Step 1: 失敗するテストを書く**

```python
V1 = {"apn": "rakuten.jp", "auth": 0, "user": "", "password": "", "erat": "3,4", "auto": True}
def test_missing_file_is_off(self): self.assertFalse(load(self.p)["auto"])
def test_v1_is_kept_aside(self):
    self.write(V1); d = load(self.p)
    self.assertEqual((d["version"], d["auto"], d["sims"], d["legacy"]["apn"]), (2, True, {}, "rakuten.jp"))
def test_legacy_needs_a_matching_candidate(self):
    self.write(V1); d = load(self.p)
    self.assertIsNone(take_legacy(d, [{"apn": "iijmio.jp"}])); self.assertEqual(take_legacy(d, [{"apn": "rakuten.jp"}])["apn"], "rakuten.jp")
def test_damaged_file_is_not_replaced(self):
    for raw in (b"", b"{", b"[]", b'{"version": 3}', b'{"version": 2, "sims": []}'):
        self.p.write_bytes(raw)
        with self.assertRaises(StoreError): load(self.p)
        self.assertEqual(self.p.read_bytes(), raw)
def test_two_sims(self):
    d = load(self.p); a, b = sim_key(d, "98180000000000000010"), sim_key(d, "98180000000000000020")
    remember(d, a, RAKUTEN, "3,4"); save(self.p, d); d = load(self.p)
    self.assertEqual(recall(d, a)["apn"], "rakuten.jp"); self.assertIsNone(recall(d, b)); self.assertEqual(last_label(d), "Rakuten")
def test_file_is_private_and_without_the_iccid(self):  # 0600、"98180000000000000010"も"8981"も含まない
def test_same_sim_differs_between_devices(self):  # 別のsaltなら別の値
```

- [ ] **Step 2: 失敗を確かめる** — Expected: `ModuleNotFoundError: modem_store`
- [ ] **Step 3: 実装する** — `save`は今の`mt6797-modem.py`の`save_profile`の書き方をそのまま移す。
- [ ] **Step 4: テストを通す** — Expected: `OK`
- [ ] **Step 5: コミット** — `gemini-base: remember 4G settings for each SIM`

---

### Task 3: SIMの読み取りと、ログに秘密を出さないAT処理

**Files:**
- Modify: `packages/gemini-base/mt6797-modem.py`(`WwanAT.command`、`WwanAT.require`、`connect_modem`)
- Create: `packages/gemini-base/tests/fake_at.py`, `packages/gemini-base/tests/test_sim.py`

**Interfaces:**
- Consumes: `Carriers.plmn`
- Produces (`mt6797-modem.py`):
  - `@dataclass(repr=False) class Sim: iccid: str; plmn: str; spn: str; gid1: str`
  - `class NoSim(ModemError)`、`class SimLocked(ModemError)`、`class NoRegistration(ModemError)`
  - `radio_off(at) -> None`(`AT+CFUN=0`、10秒)
  - `start_sim(at, stop_check=None) -> None`(順に`CFUN=0`、`CMEE=2`、`EGTYPE=0`、`CFUN=1`、`wait_sim_ready`)
  - `read_sim(at, carriers) -> Sim`
  - `attach(at, profile: dict, erat: str, timeout: float, progress, stop_check=None) -> dict` — 今の`connect_modem`の、`CEREG=3`から後ろ。SIMの準備後に設定し、`EGTYPE=4`でつなぐ
  - `signal_bars(at) -> int | None`
- Produces (`fake_at.py`): `FakeAT(sims: list, registers=lambda apn, auth: True)` — `command`、`require`、`close`を持ち、`log: list[str]`に送ったコマンドを残す。`CFUN=0`から`1`のたびに`sims`の次へ進む(最後は繰り返す)。`None`はSIMなし、`"PIN"`はPINロック。`CFUN=0`中のCRSMには`+CME ERROR: SIM not inserted`を返す

**SIMの読み取り**(`AT+CRSM=176,<EF>,0,0,<長さ>`。応答は`+CRSM: 144, 0, "<16進>"`):

| 値 | EF | 長さ | 扱い |
|---|---|---|---|
| ICCID | 12258 | 10 | 読めなければ`NoSim` |
| SPN | 28486 | 17 | 1バイト目を捨て、`FF`まで。先頭が`80`ならUCS-2、それ以外はGSM 7ビットの表。`81`と`82`は空にする |
| GID1 | 28478 | 0 | 状態が144以外なら空。右の`FF`は残す |
| EF_AD | 28589 | 0 | 4バイト目の下位4ビットが2か3ならMNCの桁数。ほかは`None` |
| IMSI | `AT+CIMI` | — | 先頭6桁だけ変数に残す |

- [ ] **Step 1: 失敗するテストを書く**

```python
def test_rakuten(self):
    s = m.read_sim(ready(FakeAT([RAKUTEN])), C); self.assertEqual((s.plmn, s.spn, s.gid1), ("44011", "Rakuten", ""))
def test_mnc_length_from_the_sim(self):   # EF_AD "00000003"、IMSI 310260… -> "310260"
def test_ad_of_ff_falls_back(self):       # 実機の楽天SIMはFFの列を返す -> "44011"
def test_spn_control_characters(self):    # "01" + "1B5B324A" + "41"(ESC [2J A) -> 表示できる文字だけ
def test_spn_ucs2(self):                  # "01" "80" "697D5929" -> "楽天"
def test_spn_garbage_is_empty(self):      # "01" "81" "FF…"、奇数桁、"ZZ" -> ""
def test_no_sim(self):  # FakeAT([None]) -> NoSim
def test_pin(self):     # FakeAT(["PIN"]) -> SimLocked、CPIN?以外のPINコマンドを送らない
def test_order(self):
    at = FakeAT([RAKUTEN]); m.start_sim(at); s = m.read_sim(at, C); m.attach(at, PROFILE, "3,4", 90, print)
    self.assertLess(at.index("AT+EGTYPE=0"), at.index("AT+CFUN=1")); self.assertLess(at.index("AT+CGDCONT=0"), at.index("AT+EGTYPE=4"))
def test_errors_hold_no_secrets(self):
    # AT+CGAUTH、AT+CIMI、AT+CRSMを、拒否と時間切れの両方で失敗させる
    for text in errors: self.assertNotRegex(text, r"secretpw|440110000000001|9818000000")
def test_repr_holds_no_secrets(self): self.assertNotIn("9818", repr(sim))
def test_bars(self):  # CESQの最後の値 -> 棒: 43->5、42->4、33->4、32->3、23->3、22->2、13->2、12->1、255->None
```

- [ ] **Step 2: 失敗を確かめる** — Expected: `FAIL`(`read_sim`がない)
- [ ] **Step 3: 実装する** — 例外の文は`AT+CGAUTH: rejected (+CME ERROR: ...)`か`AT+CGAUTH: timeout after 5s`の形だけにする(コマンドは`=`より前だけ)。SPNは`str.isprintable()`の文字だけ残す。RSRPは`値 - 141` dBm、しきい値は設計書4.1。
- [ ] **Step 4: テストを通す** — Expected: `OK`
- [ ] **Step 5: コミット** — `gemini-base: read the SIM before connecting 4G`

---

### Task 4: on / off、常駐処理、状態ファイル

**Files:**
- Modify: `packages/gemini-base/mt6797-modem.py`(`cmd_connect`、`cmd_disconnect`、`cmd_status`、`daemon`、`Lock`)、`packages/gemini-base/gemini-modem.service`
- Create: `packages/gemini-base/tests/test_switch.py`

**Interfaces:**
- Consumes: タスク1〜3のすべて
- Produces — どれも`dict`を返し、例外は`failed`に変える:
  - `switch_on(stop_check=None) -> dict`
  - `switch_use(request: dict) -> dict` — `{"sim": <識別値>, "label", "apn", "auth", "user", "password"}`
  - `switch_list() -> dict`(接続中ならつないだまま読む。offなら読んだ後に電波を止める)
  - `switch_off() -> dict`、`switch_forget() -> dict`
- 返す値:
  - `{"result": "connected", "operator": str, "apn": str}`、`{"result": "off"}`、`{"result": "forgotten"}`
  - `{"result": "choose", "sim": str, "operator": str, "plmn": str, "candidates": [Profile]}`
  - `{"result": "failed", "reason": <下の語>, "apn": str, "bars": int | None}`
- `reason`: `no-sim`、`pin`、`no-signal`(90秒でつながらない)、`modem`(応答なし、ポートなし)、`config`、`changed`(選ぶ間にSIMが替わった)、`interrupted`
- `write_state(state, operator="", bars=None, reason="") -> None` — `/run/gemini/mobile-data.json`。`state`は`off`、`connecting`、`connected`、`failed`、`choose`、`no-sim`。内容が同じなら書かない

**動き:**
- 接続先は、`recall`、`take_legacy`、`decide`の順に決める。つながったときだけ`remember`する。`auth`が3なら2で試し、`NoRegistration`のときだけ1で1回試し、つながった方を記憶する。
- `operator`は、決まった接続先の`label`、SPN、事業者番号の順に選ぶ。端末に日本語フォントがないので、漢字・かなを含むSPNは使わない。
- **割り込み:** 操作側は`LOCK`を待つ前に、別の`/run/gemini-modem.want`を`flock`で取り、`LOCK`を取ったら放す。`LOCK`を持つ側の`stop_check`は、`want`を`LOCK_NB`で試し、取られていれば`InterruptedError_`で終わる。プロセスが死ねば`flock`は消えるので、後始末は要らない。
- **`auto`:** `on`と`use`はSIMを読む前に`True`、`off`は`False`にして保存する。`on`が失敗しても`True`のまま。
- **常駐:** `auto`が偽なら、電波が出ていれば一度だけ`radio_off`し、`off`を書く。真で切れていれば`switch_on`と同じ処理をする。`choose`、`pin`、`config`の後は、`modem.json`の更新時刻が変わるまで再試行しない。ほかの失敗は60秒後。接続中は30秒ごとに、`LOCK`が空いていれば`signal_bars`を読む。
- **モデムなし:** 起動から180秒`/dev/wwan0at0`がなければ、状態ファイルを消して終了コード0で終わる。一度あったポートが消えたら`failed`、`modem`。
- `gemini modem connect --apn`は`switch_use`と同じ処理で今のSIMに記憶する。`--apn`なしは`switch_on`、`disconnect`は`switch_off`。`status`には`state`と保存済みSIMの名前・APNを出し、`user=`の行は消す。

- [ ] **Step 1: 失敗するテストを書く**(`FakeAT`を差し込み、`configure_interface`、`teardown_interface`、`sleep_check`、パスを差し替える)

```python
def test_on_remembers_after_success(self):      # 楽天 -> connected。2回目はdecideを呼ばずrecallで決まる
def test_on_failure_remembers_nothing(self):    # registers=False -> failed/no-signal、simsは空、autoはTrue
def test_swapped_sim_never_uses_the_old_settings(self):
    # 楽天でonの後、FakeATを44010のSIMに替えてon -> choose。logに"rakuten.jp"がなく、最後のCFUNは0
def test_legacy_of_another_carrier_is_not_used(self):   # v1がrakuten.jp、SIMが44051 -> choose
def test_use_checks_the_sim(self):              # sims=[A, B]でlistの後にuse -> failed/changed、EGTYPE=4を送らない
def test_chap_then_pap(self):                   # auth 1のときだけ登録 -> CGAUTHは2、1の順、記憶は1
def test_failed_change_keeps_the_old_one(self): # useが失敗 -> recallは前のAPNのまま
def test_list_while_connected_keeps_the_link(self):  # logに"AT+CFUN=0"も"AT+CGACT=0,0"もない
def test_off(self):                             # CGACT=0,0、teardown、CFUN=0の順。autoはFalse
def test_off_interrupts_on(self):               # 登録しないonを別スレッドで動かしoff -> 5秒未満でoff、onはinterrupted
def test_damaged_config(self):                  # 0バイトのmodem.json -> failed/config、ファイルは0バイトのまま、ATは送らない
def test_no_sim_is_retried_but_choose_is_not(self):  # daemonの1巡を2回。no-simは再試行、chooseは更新まで何も送らない
def test_boot_with_off_stops_the_radio_once(self):
def test_no_port(self):                         # 180秒後に状態ファイルなしで0
def test_state_and_output_hold_no_secrets(self):  # 全テストの出力と状態ファイルを架空のIMSI、ICCID、IP、パスワードで探す
```

- [ ] **Step 2: 失敗を確かめる** — Expected: `FAIL`(`switch_on`がない)
- [ ] **Step 3: 実装する** — 常駐の1巡を`daemon_step(memory) -> float`(次まで待つ秒数)に分け、テストから呼べるようにする。サービスは`ConditionPathExists`を消し、`ExecStart=/usr/bin/python3 -B /usr/lib/gemini/mt6797-modem.py daemon`にする。
- [ ] **Step 4: テストを通す** — Expected: `OK`
- [ ] **Step 5: 実機で、パッケージを入れずに試す**(`/run/gemini-test/`に置いた写しと、`modem.json`の写しを使う。常駐サービスは試験中だけ止める)
  - 楽天SIMで`off`、`on`。Expected: `connected`、20秒以内、`rakuten.jp`、metric 2048。出力とログにIMSIなどがない。
  - offのまま画面オフとスリープを1回ずつ。Expected: 復帰し、offのまま。
- [ ] **Step 6: コミット** — `gemini-base: switch 4G on for the SIM that is inside`

---

### Task 5: `modem-switch`とsudo

**Files:**
- Create: `packages/gemini-base/{modem-switch,sudoers-modem}`, `packages/gemini-base/tests/test_entry.py`
- Modify: `packages/gemini-base/mt6797-modem.py`(隠しサブコマンド`switch`)

**Interfaces:**
- Consumes: `switch_*`
- Produces: `sudo -n /usr/lib/gemini/modem-switch on|use|off|list|forget` — 標準出力にJSONを1行。処理できた結果は`failed`も含めて終了コード0、使い方の誤りは2。`use`は標準入力のJSONを読む(4096バイトまで)

- [ ] **Step 1: 失敗するテストを書く**

```python
def test_words(self):     # なし、"on x"、"ON"、"--help"、"daemon" -> 終了コード2、ATは開かない
def test_use_rejects(self):
    # apn/user/passwordに '"'、"\r\nAT+CFUN=1,1"、"\0"、"é"、101文字。authに4、"2"、true。simに"../x"。JSONでない入力、4097バイト
    # -> どれも終了コード2、ATコマンドは0件
def test_closed_window(self):
    # 標準出力の読み手を閉じてからon -> 接続とrememberは終わり、tracebackを出さない
def test_sudoers(self):   # 5つの語だけを完全な形で並べ、ワイルドカードがない
```

- [ ] **Step 2: 失敗を確かめる** — Expected: `FAIL`(`modem-switch`がない)
- [ ] **Step 3: 実装する** — `modem-switch`は、引数が1つで5つの語のどれかなら`exec /usr/bin/python3 -E -s -B /usr/lib/gemini/mt6797-modem.py switch "$1"`、違えば2で終わるshスクリプト。値はどれも印字可能なASCIIで100文字まで、`apn`は空でないこと。検査は`switch_use`の前に行う。
- [ ] **Step 4: テストを通す** — さらに`visudo -cf packages/gemini-base/sudoers-modem`。Expected: `OK`、`parsed OK`
- [ ] **Step 5: コミット** — `gemini-base: let the user switch 4G without a password`

---

### Task 6: 端末の画面

**Files:** Create: `packages/gemini-base/modem-setup`, `packages/gemini-base/tests/test_setup.py`

**Interfaces:**
- Consumes: `modem-switch`のJSON、`/run/gemini/mobile-data.json`
- Produces: `gemini modem setup`(ヘッダに`gemini-summary`と`gemini-usage`)。環境変数`GEMINI_MODEM_SWITCH`と`GEMINI_MOBILE_DATA_STATE`は、テスト用に命令と状態ファイルを差し替える
- `class App`: `App(run: Callable[[str, dict | None], None], state: dict)`、`key(k: int | str) -> None`、`reply(result: dict) -> None`、`lines(width: int, height: int) -> list[str]`、`done: bool`。cursesは`App`の外側だけで使う

**画面の文**(設計書4.2の配置):
- 主画面: offなら`Turn on`、onなら`Turn off`。続けて`Change connection`、`Close`。offの間のSIMの行は`SIM: Rakuten (last used)`
- 途中: `Reading the SIM...`、`Connecting to <apn>...  12 s`、`You can close this window; it goes on.`
- 成功: `Connected: Rakuten` / `Mobile data is off`。1秒後に閉じる
- 失敗: `no-sim` `No SIM found. If you just put it in, restart the Gemini.` / `pin` `This SIM asks for a PIN, which is not supported here.` / `no-signal` `No connection after 90 s. Out of reach, or the wrong connection.`と`Tried: <apn>`、`Signal: 3 of 5` / `modem` `The modem does not answer. Restart the Gemini.` / `config` `Cannot read /etc/gemini/modem.json.` / `changed` `The SIM was changed. Try again.` / `interrupted` `Stopped by another switch.` 続けて`Try again`、`Change connection`、`Close`
- 手入力: `APN`、`User`、`Password`(`*`で表示)、`Login type`(`None`、`PAP or CHAP`、`PAP`、`CHAP`)、`Connect`

- [ ] **Step 1: 失敗するテストを書く**

```python
def test_on_success_closes(self):        # Enter -> run("on")、reply(connected) -> 1秒後にdone
def test_choose_filter_and_use(self):    # 21件でreply(choose)、"iij" Enter -> run("use", simとiijmio.jpの全項目)
def test_change_asks_for_the_list(self): # run("list")。Escで戻ってもrunは増えない
def test_failure_stays_open(self):       # 各reasonの文が出て、doneはFalse。Try againは最後の操作を繰り返す
def test_password_is_hidden(self):       # lines()に"secretpw"がなく"********"がある
def test_small_window(self):             # 40x10で全画面が収まり、選択中の行が必ず見える。20x4でも例外なし
def test_resize_while_choosing(self):    # KEY_RESIZEの後も選択と絞り込みが残る
def test_reopened_while_connecting(self):  # 状態ファイルがconnecting -> 待つ画面。connectedになったら閉じる
def test_real_terminal(self):            # ptyで偽のmodem-switchを使い、Turn onからの終了と終了コード0
def test_second_window_exits(self):      # $XDG_RUNTIME_DIR/gemini-mobile-data.lockが取られていれば、すぐ0で終わる
```

- [ ] **Step 2: 失敗を確かめる** — Expected: `FAIL`(`modem-setup`がない)
- [ ] **Step 3: 実装する** — `modem-switch`は`subprocess.Popen([...], start_new_session=True)`で起動し、端末を閉じても続くようにする。ログイン情報は標準入力だけで渡す。待つ間は200 ミリ秒ごとにキーと子プロセスを見る。JSONでない応答とsudoの失敗は`modem`として扱う。
- [ ] **Step 4: テストを通す** — Expected: `OK`
- [ ] **Step 5: コミット** — `gemini-base: add the mobile data page`

---

### Task 7: バーのアイコンとパッケージ

**Files:**
- Create: `packages/gemini-base/{mobile-data-plugin.toml,mobile-data-indicator.luau}`, `packages/gemini-base/tests/test_package.py`
- Modify: `packages/gemini-base/{PKGBUILD,noctalia.toml,AGENTS.md}`, `README.md`

**Interfaces:**
- Consumes: 状態ファイル、`gemini modem setup`
- Produces: ウィジェット`gemini/mobile-data:indicator`

- [ ] **Step 1: 失敗するテストを書く** — `test_package.py`: `PKGBUILD`の`source`に新しい全ファイルがあり、`package()`が入れる。`noctalia.toml`の`end`が`["gemini/mobile-data:indicator", "network", "bluetooth", "volume", "battery"]`で、`plugins.enabled`に`gemini/gnss`と`gemini/mobile-data`がある。
- [ ] **Step 2: 失敗を確かめる** — Expected: `FAIL`
- [ ] **Step 3: プラグインを書く** — `gnss-mt6797d`の2つのファイルと同じ形。2秒ごとに`noctalia.readFileAsync`と`json.decode`で読む。アイコンは設計書4.1の表のとおり(`barWidget.setGlyph`)。色は`barWidget.setGlyphColor`で、通常`on_surface`、薄い`on_surface_variant`、エラー`error`。ファイルがないか読めないときは`setVisible(false)`。ツールチップは`Rakuten: connected`の形。タップで`noctalia.runAsync({"foot", "--app-id=gemini-mobile-data", "gemini", "modem", "setup"}, ...)`。
- [ ] **Step 4: パッケージに入れる** — `pkgrel=1.2`。置き場所は、Pythonの部品・`carriers.json`・`carrier-hints.json`・`modem-switch`が`/usr/lib/gemini/`、`modem-setup`が`/usr/lib/gemini/cmd/`、プラグインが`/usr/share/noctalia/plugins/mobile-data/`、`sudoers-modem`が`/etc/sudoers.d/21-gemini-modem`(0440、`backup`にも足す)、`carriers.LICENSE`が`/usr/share/licenses/gemini-base/`。`license`に`Apache-2.0`を足す。
- [ ] **Step 5: 文書を直す** — READMEの4Gの節に、画面での操作、SIMごとの記憶、一覧の出典と更新方法を書く。`AGENTS.md`の14行目を、4Gモデルではモバイルデータが使えるように直す。
- [ ] **Step 6: すべて確かめる** — `./check`と、`card/build-packages-container.sh`での`gemini-base`のビルドを並行して行う。Expected: `check=pass`、パッケージに上の全ファイルが正しい権限で入る
- [ ] **Step 7: コミット** — `gemini-base 98-1.2: a mobile data switch in the bar`

---

### Task 8: 実機での確認

始める前にユーザーの了承を取る: パッケージの更新、`~/.config/noctalia/00-gemini.toml`の変更(先に控えを取る)、再起動、SIMの差し替え。

- [ ] **Step 1: 入れる** — `modem.json`を控え、`pacman -U`で`gemini-base`だけを更新する。Expected: `sudo visudo -c`が通り、`gemini-modem.service`が動き、楽天の設定が`legacy`からSIMの記憶へ移る
- [ ] **Step 2: アイコンと画面** — off、on、変更、手入力、窓を閉じる操作を行い、画面の写しを撮る。Expected: 設計書4章のとおり。onは20秒以内
- [ ] **Step 3: offのまま再起動** — Expected: offのままで、`AT+CFUN?`が0
- [ ] **Step 4: Wi-Fiと同時に使う** — Expected: 既定の経路はwlan0(1024)、wwan0は2048。Wi-Fiを切ると4Gで通信できる
- [ ] **Step 5: SIMの差し替え(ユーザーの操作)** — 電源を切ってIIJmioに替え、初回は選択、再起動後は自動。Expected: `rakuten.jp`でつなごうとしない
- [ ] **Step 6: 通電したままの差し替え(ユーザーの操作)** — 新しいSIMを読めるか調べ、READMEと`no-sim`の案内文を結果に合わせる
- [ ] **Step 7: 秘密の確認** — `journalctl -b`、状態ファイル、プロセス一覧を、実際の値と端末上で照合し、件数だけ出力する。Expected: すべて0件
- [ ] **Step 8: 控えとテスト用ファイルを片付け、コミットしてpushの了承を取る**
