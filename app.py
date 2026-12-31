import base64
import datetime
import importlib
import io
import json
import os
import re
import shutil
import string
import time
import traceback
import unicodedata
import urllib.parse
import urllib.request

from google import genai
from google.genai import types
import gspread
from google.oauth2.service_account import Credentials
import pandas as pd
import pdfplumber
import pypdf
import streamlit as st

# 連携対象の「競馬分析用シート」ID
SPREADSHEET_ID = "1-WuffPHvbPHcdgb20pV4k9VZG7jeE8RAEhI83a2ScNo"

# ページ基本設定（Umael-Pro表記）
st.set_page_config(
    page_title="Umael-Pro", page_icon="🏆", layout="wide"
)


# 【全ページ共通】スマホ縦・横画面の広々表示レイアウト最適化CSS
st.markdown("""
<style>
/* スマホ縦持ち・横持ち（幅950px以下）で左右・上下の余白を極限まで削り全幅表示 */
@media (max-width: 950px) {
    .block-container {
        padding-top: 2.2rem !important;
        padding-bottom: 1.5rem !important;
        padding-left: 0.45rem !important;
        padding-right: 0.45rem !important;
        max-width: 100% !important;
    }
    /* 上部の白いヘッダー帯を透明・スリム化（左上の☰メニューボタンだけ残す） */
    header[data-testid="stHeader"] {
        background: transparent !important;
        height: 2.2rem !important;
    }
    /* 右上のGitHubアイコン等のツールバーをスマホでは非表示にして空間確保 */
    div[data-testid="stToolbar"] {
        display: none !important;
    }
    /* 見出しサイズをスマホ向けに少し締めて情報量を増やす */
    h1 { font-size: 1.35rem !important; margin-bottom: 0.3rem !important; }
    h2 { font-size: 1.15rem !important; margin-bottom: 0.25rem !important; }
    h3 { font-size: 1.02rem !important; margin-bottom: 0.2rem !important; }
}

/* スマホ横向き（landscape）時はさらに上の余白を詰めて表の縦幅を最大化 */
@media (orientation: landscape) and (max-height: 520px) {
    .block-container {
        padding-top: 1.6rem !important;
        padding-left: 0.4rem !important;
        padding-right: 0.4rem !important;
    }
    header[data-testid="stHeader"] {
        height: 1.6rem !important;
    }
}
</style>
""", unsafe_allow_html=True)

# ファイルパス・ディレクトリ設定


# ファイルパス・ディレクトリ設定
DB_FILE = "umael_database.csv"
DATA_DIR = "data"
RULE_G1_FILE = "saved_rules_g1.txt"
RULE_GENERAL_FILE = "saved_rules_general.txt"
RULE_HOKKAIDO_FILE = "saved_rules_hokkaido.txt"
RULE_2YO_G1_FILE = "saved_rules_2yo_g1.txt"
RULE_2YO_GEN_FILE = "saved_rules_2yo_gen.txt"
RULE_3YO_G1_FILE = "saved_rules_3yo_g1.txt"
RULE_3YO_GEN_FILE = "saved_rules_3yo_gen.txt"
RULE_JPN_FILE = "saved_rules_jpn.txt"

API_KEY_FILE = "api_key.txt"
RULE_POOL_FILE = "pending_rule_updates.json"


def load_rule_pool():
    if os.path.exists(RULE_POOL_FILE):
        try:
            with open(RULE_POOL_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def save_rule_pool(pool_data):
    try:
        json_str = json.dumps(pool_data, ensure_ascii=False, indent=2)
        with open(RULE_POOL_FILE, "w", encoding="utf-8") as f:
            f.write(json_str)
        sync_text_to_github(
            RULE_POOL_FILE, json_str, "Update pending_rule_updates.json via Umael-Pro"
        )
    except Exception as e:
        st.warning(f"⚠️ ルール改修プールの保存中にエラーが発生しました: {e}")


def resolve_rule_info_for_race(race_name, saved_rule_name=""):
    """レース名またはDB保存ルール名から (ルールファイルパス, デフォルトルール, 表示ラベル) を特定"""
    s_rule = str(saved_rule_name or "").strip()
    if "地方交流" in s_rule or "Jpn" in s_rule:
        return RULE_JPN_FILE, DEFAULT_JPN_RULES, "🐎 地方交流重賞(Jpn)専用ルール"
    elif "2歳G1" in s_rule:
        return RULE_2YO_G1_FILE, DEFAULT_2YO_G1_RULES, "👶 2歳G1専用ルール"
    elif "2歳G2" in s_rule or "2歳G3" in s_rule:
        return RULE_2YO_GEN_FILE, DEFAULT_2YO_GEN_RULES, "👶 2歳G2・G3専用ルール"
    elif "3歳G1" in s_rule:
        return RULE_3YO_G1_FILE, DEFAULT_3YO_G1_RULES, "🐴 3歳G1専用ルール"
    elif "3歳G2" in s_rule or "3歳G3" in s_rule:
        return RULE_3YO_GEN_FILE, DEFAULT_3YO_GEN_RULES, "🐴 3歳G2・G3専用ルール"
    elif "G1専用" in s_rule:
        return RULE_G1_FILE, DEFAULT_G1_RULES, "🏆 G1専用ルール（古馬・混合）"
    elif "北海道" in s_rule or "洋芝" in s_rule:
        return RULE_HOKKAIDO_FILE, DEFAULT_HOKKAIDO_RULES, "🌾 北海道・洋芝専用ルール"
    elif "平場" in s_rule or "G2・G3" in s_rule or "G2/G3" in s_rule:
        return RULE_GENERAL_FILE, DEFAULT_GENERAL_RULES, "🏇 平場・G2・G3専用ルール（古馬・混合）"

    r_name_clean = str(race_name).lower()
    if "2歳" in r_name_clean or any(k in r_name_clean for k in ["阪神jf", "朝日杯", "ホープフル"]):
        if "g1" in r_name_clean or any(k in r_name_clean for k in ["阪神jf", "朝日杯", "ホープフル"]):
            return RULE_2YO_G1_FILE, DEFAULT_2YO_G1_RULES, "👶 2歳G1専用ルール"
        return RULE_2YO_GEN_FILE, DEFAULT_2YO_GEN_RULES, "👶 2歳G2・G3専用ルール"
    elif "3歳" in r_name_clean or any(k in r_name_clean for k in ["皐月賞", "ダービー", "オークス", "菊花賞", "桜花賞", "nhkマイル", "秋華賞"]):
        is_3g1 = "g1" in r_name_clean or any(k in r_name_clean for k in ["皐月賞", "ダービー", "オークス", "菊花賞", "桜花賞", "nhkマイル", "秋華賞"])
        if is_3g1:
            return RULE_3YO_G1_FILE, DEFAULT_3YO_G1_RULES, "🐴 3歳G1専用ルール"
        return RULE_3YO_GEN_FILE, DEFAULT_3YO_GEN_RULES, "🐴 3歳G2・G3専用ルール"
    elif "jpn" in r_name_clean or "地方" in r_name_clean:
        return RULE_JPN_FILE, DEFAULT_JPN_RULES, "🐎 地方交流重賞(Jpn)専用ルール"
    elif "g1" in r_name_clean:
        return RULE_G1_FILE, DEFAULT_G1_RULES, "🏆 G1専用ルール（古馬・混合）"
    else:
        return RULE_GENERAL_FILE, DEFAULT_GENERAL_RULES, "🏇 平場・G2・G3専用ルール（古馬・混合）"


def get_unrecapped_races_for_rule(db_df, target_rule_file, exclude_race=""):
    """同じルールカテゴリに属する『評価済み・未回顧』のレース名リストを返す"""
    if db_df is None or db_df.empty or "レース名" not in db_df.columns:
        return []
    unrecapped = []
    for r_name, grp in db_df.groupby("レース名", sort=False):
        r_str = str(r_name).strip()
        if not r_str or r_str == str(exclude_race).strip():
            continue
        has_rank = (
            "確定着順" in grp.columns
            and (grp["確定着順"].astype(str).str.strip() != "").any()
        )
        has_memo = (
            "回顧メモ" in grp.columns
            and (grp["回顧メモ"].astype(str).str.strip() != "").any()
        )
        if has_rank or has_memo:
            continue

        saved_rule = ""
        if "評価ルール" in grp.columns:
            valid_r = grp["評価ルール"].dropna().astype(str).str.strip()
            valid_r = valid_r[valid_r != ""]
            if not valid_r.empty:
                saved_rule = valid_r.iloc[0]

        r_file, _, _ = resolve_rule_info_for_race(r_str, saved_rule)
        if r_file == target_rule_file:
            unrecapped.append(r_str)
    return unrecapped


def merge_pooled_rules_with_gemini(api_key, current_rule, pooled_items, model_name):
    """プールに溜まった複数レースの改修案をガッチャンコして1つの統合ルール全文を生成"""
    client = genai.Client(api_key=api_key)
    items_text = ""
    for idx, item in enumerate(pooled_items, 1):
        items_text += (
            f"\n--- 【プール {idx}件目：{item.get('race_name', '')}】 ---\n"
            f"{item.get('diff_text', '')}\n"
        )

    merge_prompt = f"""あなたは競馬予想ロジック設計の最高責任者「ウマエル」です。
同日・同開催期間に行われた複数レースの回顧から抽出された【複数のルール改修案（差分プール）】をすべて統合し、矛盾や重複を整理したうえで、現在の評価ルール全文へガッチャンコ反映させてください。

【現在適用中の評価ルール全文】
{current_rule}

【プールされた複数レース分の改修案一覧（全{len(pooled_items)}レース分）】
{items_text}

【厳守ルール】
1. 複数レースで共通する傾向や重複する補正は1つの洗練された条項へ綺麗に統合し、レース個別の重要な補正も漏れなく反映すること。
2. 現在のルールタイトルに記載されているバージョン番号（例: ver.8.3）を特定し、複数レース分をまとめた1回分の改訂として、バージョン番号を必ず「+0.1」だけ繰り上げること（例: ver.8.3 → ver.8.4）。
3. 元のルールのカテゴリ名（例：【G1専用...】等）と章立て構造（■ 0. 〜 ■ 9.）は1文字も崩さず維持すること。
4. 出力は必ず以下の2ブロック構成のみとし、区切り文字 `---FULL_MERGED_RULE---` を挟んで出力すること（余計な前置きやマークダウン装飾は不要）。

[ブロック1：全レース統合版の補正・改修サマリー]
【複数レース一括統合・改修サマリー（対象：{', '.join([i.get('race_name', '') for i in pooled_items])}）】
（全レースの改修ポイントを整理した箇条書き）

---FULL_MERGED_RULE---

[ブロック2：バージョン繰り上げ済みの完成版ルール全文]
（現行ルールの全章立てを維持したまま、全レース分の改修を統合した完成版全文）
"""
    response = client.models.generate_content(
        model=model_name,
        contents=[merge_prompt],
        config=types.GenerateContentConfig(temperature=0.0, seed=42),
    )
    return response.text
DRAFTS_DIR = "race_drafts"

# デフォルトルールテキスト定義
DEFAULT_G1_RULES = """【G1専用・評価表出力ルール（ver.8.3・レース質＆展開予想冒頭配置・頂点実績厳格化・開幕外枠デバフ・鉄砲個別判定・傷病デバフ・タフ馬場補正・単騎逃げ救済・直感相馬眼・YouTubeハイブリッド解析統合版）】
========================================
【G1専用 競馬予想評価ロジック＆運用仕様書 ver.8.3（完全統合マスター版）】
改訂日：2026年10月8日（Web解析サイト蓄積・Webアプリ完全適合版）
========================================
■ 0. システム運用・誤入力完全排除規定
・ブラウジング完全禁止、ファクトチェック厳格化。
■ 1. 基本方針・評価スタンス
■ 2. 【G1頂点基準】評価ランク定義とS評価認定必須要件
【S評価】93点以上、【A+評価】88～92点、【A評価】84～87点、【B+評価】80～83点、【B評価】76～79点、【C評価】75点以下。
■ 3. G1デバフ規定（傷病休養、鉄砲不振、距離限界、出遅れ、連戦疲労、タフ馬場ノメり、開幕外枠）
■ 4. G1ボーナス・救済加点規定（イン突き、開幕先行、超Hペース、前走度外視、長距離スロー捲り、単騎逃げ救済等）
■ 5. 表記・プロ評価＆YouTube自動解析統合ルール
■ 6. 【出力順序絶対規定】＆ 解析サイト蓄積用フォーマット
1. 🏁 レース質 ＆ 展開予想シミュレーション
2. 💰 G1限定・推奨券種＆ガミなし資金配分案
3. 📊 ウマエル解析サイト蓄積用データ
■ 7. レース解析冒頭：レース質 ＆ 展開予想シミュレーション必須フォーマット
■ 8. G1各評価点計算式
■ 9. ガミなし資金配分案ルール
"""

DEFAULT_GENERAL_RULES = """【平場・G2・G3専用 評価表出力ルール（ver.8.3・S評価厳格化＆開幕外枠デバフ・鉄砲個別判定・過重ハンデ地力救済・タフ馬場ノメりデバフ・単騎逃げ救済・直感相馬眼・軸飛び防止・前走度外視完全統合版）】
========================================
【平場・G2・G3専用 競馬予想評価ロジック＆運用仕様書 ver.8.3（完全統合マスター版）】
改訂日：2026年10月8日（Web解析サイト蓄積・Webアプリ完全適合版）
========================================
■ 0. システム運用・誤入力完全排除規定
■ 1. 基本方針・評価スタンス
■ 2. 評価ランク定義とS評価認定必須要件
■ 3. デバフ規定（傷病、鉄砲不振、距離限界、ハンデ見込まれ、連戦疲労、ノメり、開幕外枠）
■ 4. ボーナス・救済加点規定（ハンデ恵量、実績スランプ、死んだふりイン突き、開幕先行、超Hペース、過重地力救済等）
■ 5. 表記・プロ評価統合ルール
■ 6. 【出力順序絶対規定】
1. 🏁 レース質 ＆ 展開予想シミュレーション
2. 💰 推奨買い目＆資金配分（指示時のみ）
3. 📊 ウマエル解析サイト蓄積用データ
■ 7. レース解析冒頭フォーマット
■ 8. 各評価点計算式
"""

DEFAULT_HOKKAIDO_RULES = """【平場・G2・G3 北海道・洋芝（函館・札幌）専用 評価表出力ルール（ver.8.3・S評価厳格化＆開幕外枠デバフ・鉄砲個別判定・過重ハンデ地力救済・タフ馬場ノメりデバフ・洋芝滞在・単騎逃げ救済・直感相馬眼・軸飛び防止・前走度外視完全統合版）】
========================================
【平場・G2・G3 北海道・洋芝（函館・札幌）専用 競馬予想評価ロジック＆運用仕様書 ver.8.3（完全統合マスター版）】
改訂日：2026年10月8日（Web解析サイト蓄積・Webアプリ完全適合版）
========================================
■ 0. システム運用・誤入力完全排除規定
■ 1. 基本方針・洋芝評価スタンス（洋芝滞在・パワー血統・クッション値評価）
■ 2. 評価ランク定義
■ 3. デバフ規定（初の洋芝デバフ、傷病、鉄砲不振、ハンデ見込まれ、開幕外枠等）
■ 4. ボーナス・救済加点規定（洋芝実績・現地滞在ボーナス、洋芝激流対応血統、ハンデ恵量、洋芝イン差し等）
■ 5. 表記・プロ評価統合ルール
■ 6. 【出力順序絶対規定】
■ 7. レース解析冒頭フォーマット
■ 8. 各評価点計算式
"""

# 2歳・3歳専用デフォルトルールの自動生成
DEFAULT_2YO_G1_RULES = DEFAULT_G1_RULES.replace("【G1専用", "【2歳G1専用")
DEFAULT_2YO_GEN_RULES = DEFAULT_GENERAL_RULES.replace("【平場・G2・G3専用", "【2歳G2・G3専用")
DEFAULT_3YO_G1_RULES = DEFAULT_G1_RULES.replace("【G1専用", "【3歳G1専用")
DEFAULT_3YO_GEN_RULES = DEFAULT_GENERAL_RULES.replace("【平場・G2・G3専用", "【3歳G2・G3専用")

# 地方交流重賞専用デフォルトルールの自動生成
DEFAULT_JPN_RULES = DEFAULT_G1_RULES.replace("【G1専用", "【地方交流重賞(Jpn)専用")


# --------------------------------------------------
# 🛠 共通ヘルパー関数・ファイル入出力・正規化定義
# --------------------------------------------------

def load_saved_rules(file_path, default_text):
    if os.path.exists(file_path):
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                content = f.read()
                if content.strip():
                    return content
        except Exception:
            return default_text
    return default_text


def sync_text_to_github(file_path, text_content, commit_message):
    """指定ファイルをGitHubリポジトリへ自動上書き保存（再起動・不具合時の消失防止）"""
    gh_token = ""
    try:
        if "GITHUB_TOKEN" in st.secrets:
            gh_token = str(st.secrets["GITHUB_TOKEN"]).strip()
    except Exception:
        pass

    if not gh_token:
        return

    try:
        import base64
        api_url = f"https://api.github.com/repos/ATSUSHI6000/umael-app/contents/{file_path}"
        headers = {
            "Authorization": f"token {gh_token}",
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "Umael-Pro-App",
            "Content-Type": "application/json",
        }

        sha = None
        try:
            get_req = urllib.request.Request(api_url, headers=headers, method="GET")
            with urllib.request.urlopen(get_req, timeout=10) as res:
                res_data = json.loads(res.read().decode("utf-8"))
                sha = res_data.get("sha")
        except Exception:
            sha = None

        payload = {
            "message": commit_message,
            "content": base64.b64encode(text_content.encode("utf-8")).decode("utf-8"),
        }
        if sha:
            payload["sha"] = sha

        put_req = urllib.request.Request(
            api_url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="PUT",
        )
        with urllib.request.urlopen(put_req, timeout=15) as put_res:
            if put_res.status in (200, 201):
                st.toast(f"☁️ GitHubにも永久保存しました（{file_path}）")
    except Exception as e:
        st.warning(f"⚠️ GitHubへの自動バックアップ中にエラーが発生しました: {e}")


def save_rules_to_file(file_path, rule_text):
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(rule_text)
    sync_text_to_github(file_path, rule_text, f"Update {file_path} via Umael-Pro")


def clean_pop_number(val):
    if pd.isna(val) or val is None:
        return ""
    s = str(val).strip()
    if not s or s in ["-", "—", "nan", "None"]:
        return ""
    m = re.search(r"\d+", s)
    if m:
        return m.group(0)
    return s


def extract_year_from_race_name(race_name):
    current_year = time.strftime("%Y")
    if race_name is None or not str(race_name).strip():
        return current_year
    m = re.search(r"(20\d{2})", str(race_name))
    if m:
        return m.group(1)
    return current_year


def detect_race_grade(race_name):
    if not race_name:
        return "G3"
    name_norm = unicodedata.normalize('NFKC', str(race_name)).upper()
    g1_keywords = [
        "G1", "G-1", "JPN1", "JPN-1", "フェブラリーS", "高松宮記念", "大阪杯", "桜花賞", 
        "皐月賞", "天皇賞", "NHKマイルC", "ヴィクトリアマイル", "オークス", "日本ダービー", 
        "安田記念", "宝塚記念", "スプリンターズS", "秋華賞", "菊花賞", "天皇賞(秋)", 
        "エリザベス女王杯", "マイルCS", "ジャパンC", "チャンピオンズC", "阪神JF", 
        "朝日杯FS", "ホープフルS", "有馬記念", "東京大賞典", "川崎記念", "かしわ記念", 
        "帝王賞", "ジャパンダートクラシック", "JBCクラシック", "JBCスプリント", "JBCレディス"
    ]
    for kw in g1_keywords:
        if kw in name_norm or kw in str(race_name):
            return "G1"
            
    if "G2" in name_norm or "G-2" in name_norm or "JPN2" in name_norm:
        return "G2"
    if "G3" in name_norm or "G-3" in name_norm or "JPN3" in name_norm:
        return "G3"
    if "OP" in name_norm or "オープン" in name_norm or "L" in name_norm:
        return "OP"
        
    return "G3"


def ensure_drafts_dir():
    if not os.path.exists(DRAFTS_DIR):
        os.makedirs(DRAFTS_DIR, exist_ok=True)


def list_draft_races():
    ensure_drafts_dir()
    races = []
    for item in os.listdir(DRAFTS_DIR):
        folder_path = os.path.join(DRAFTS_DIR, item)
        if os.path.isdir(folder_path):
            races.append(item)
    return sorted(races)


def load_api_key():
    try:
        if "GEMINI_API_KEY" in st.secrets and st.secrets["GEMINI_API_KEY"].strip():
            return st.secrets["GEMINI_API_KEY"].strip()
    except Exception:
        pass

    if os.path.exists(API_KEY_FILE):
        try:
            with open(API_KEY_FILE, "r", encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            return ""
    return ""


def save_api_key(key_text):
    try:
        with open(API_KEY_FILE, "w", encoding="utf-8") as f:
            f.write(key_text.strip())
    except Exception:
        pass


def extract_text_from_pdf(pdf_file, page_option="1ページ目のみ"):
    text = ""
    pdf_file.seek(0)
    try:
        with pdfplumber.open(pdf_file) as pdf:
            if len(pdf.pages) > 0:
                pages_to_process = (
                    pdf.pages if page_option == "全ページ読み込む" or page_option == "全ページ" else [pdf.pages[0]]
                )
                for i, page in enumerate(pages_to_process):
                    page_text = page.extract_text(layout=True)
                    if not page_text or len(page_text.strip()) < 30:
                        page_text = page.extract_text()
                    if page_text:
                        text += (
                            f"\n--- 【PDF {i+1}ページ目抽出テキスト】 ---\n" + page_text + "\n"
                        )
    except Exception:
        pdf_file.seek(0)
        try:
            reader = pypdf.PdfReader(pdf_file)
            if len(reader.pages) > 0:
                pages_to_process = (
                    reader.pages if page_option == "全ページ読み込む" or page_option == "全ページ" else [reader.pages[0]]
                )
                for i, page in enumerate(pages_to_process):
                    t = page.extract_text()
                    if t:
                        text += f"\n--- 【PDF {i+1}ページ目抽出テキスト】 ---\n" + t + "\n"
        except Exception:
            pass
    return text


def fetch_text_from_url(url):
    url = url.strip()
    if not url:
        return ""

    youtube_match = re.search(r"(?:v=|\/)([0-9A-Za-z_-]{11})", url)
    if youtube_match:
        video_id = youtube_match.group(1)
        try:
            yt_module = importlib.import_module("youtube_transcript_api")
            YouTubeTranscriptApi = getattr(yt_module, "YouTubeTranscriptApi")
            transcript = YouTubeTranscriptApi.get_transcript(
                video_id, languages=["ja", "en"]
            )
            yt_text = " ".join([item["text"] for item in transcript])
            if yt_text.strip():
                return f"【YouTube字幕テキスト ({url})】:\n" + yt_text[:8000]
        except Exception:
            pass

    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
                    " AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0"
                    " Safari/537.36"
                )
            },
        )
        with urllib.request.urlopen(req, timeout=10) as response:
            html = response.read().decode("utf-8", errors="ignore")

        try:
            bs4_module = importlib.import_module("bs4")
            BeautifulSoup = getattr(bs4_module, "BeautifulSoup")
            soup = BeautifulSoup(html, "html.parser")
            for s in soup(["script", "style", "header", "footer", "nav"]):
                s.decompose()
            text = soup.get_text(separator=" ")
            lines = (line.strip() for line in text.splitlines())
            chunks = (phrase.strip() for line in lines for phrase in line.split("  "))
            clean_text = "\n".join(chunk for chunk in chunks if chunk)
            return f"【Webページ抽出テキスト ({url})】:\n" + clean_text[:8000]
        except Exception:
            clean_html = re.sub(
                r"<script.*?>.*?</script>", "", html, flags=re.DOTALL
            )
            clean_html = re.sub(
                r"<style.*?>.*?</style>", "", clean_html, flags=re.DOTALL
            )
            clean_html = re.sub(r"<[^>]+>", " ", clean_html)
            clean_text = re.sub(r"\s+", " ", clean_html).strip()
            return f"【Webページ抽出テキスト ({url})】:\n" + clean_text[:8000]

    except Exception as e:
        return f"【URL読み込みスキップ ({url}): {e}】"


def process_multiple_urls(urls_input_text):
    if not urls_input_text or not urls_input_text.strip():
        return ""

    urls = [
        line.strip()
        for line in urls_input_text.strip().splitlines()
        if line.strip().startswith("http")
    ]
    if not urls:
        return ""

    combined_url_text = (
        "\n=========================================\n【参考URL（YouTube/note/プロ予想）自動抽出データ】\n=========================================\n"
    )
    for url in urls:
        extracted = fetch_text_from_url(url)
        if extracted:
            combined_url_text += (
                extracted + "\n-----------------------------------------\n"
            )

    return combined_url_text


def prepare_file_parts(files_list, pdf_page_option="1ページ目のみ"):
    prompt_text = ""
    media_parts = []

    if files_list:
        for f in files_list:
            fname = f.name
            f.seek(0)
            file_bytes = f.read()

            if fname.lower().endswith((".txt", ".csv")):
                content = file_bytes.decode("utf-8", errors="ignore")
                if any(
                    k in fname
                    for k in ["過去", "傾向", "データ", "歴史", "前日", "回顧"]
                ):
                    prompt_text += (
                        f"\n=========================================\n【⚠️注意：ファイル「{fname}」は過去の参考資料です。】\n=========================================\n"
                        + content
                    )
                else:
                    prompt_text += (
                        f"\n=========================================\n【確定メイン出馬・追加データファイル:"
                        f" {fname}】\n=========================================\n"
                        + content
                    )

            else:
                bio = io.BytesIO(file_bytes)
                extracted = extract_text_from_pdf(bio, page_option=pdf_page_option)
                if extracted.strip():
                    if any(
                        k in fname
                        for k in ["過去", "傾向", "データ", "歴史", "前日", "回顧"]
                    ):
                        prompt_text += (
                            f"\n=========================================\n【⚠️注意：ファイル「{fname}」は過去の参考資料です】\n=========================================\n"
                            + extracted
                        )
                    else:
                        prompt_text += (
                            f"\n=========================================\n【確定メイン出馬・追加データ（PDF抽出）:"
                            f" {fname}】\n=========================================\n"
                            + extracted
                        )

                if len(extracted.strip()) < 100 or fname.lower().endswith((".png", ".jpg", ".jpeg")):
                    mime = f.type
                    if not mime or mime == "application/octet-stream":
                        if fname.lower().endswith(".pdf"):
                            mime = "application/pdf"
                        elif fname.lower().endswith(".png"):
                            mime = "image/png"
                        elif fname.lower().endswith((".jpg", ".jpeg")):
                            mime = "image/jpeg"

                    if mime:
                        media_parts.append(
                            types.Part.from_bytes(data=file_bytes, mime_type=mime)
                        )

    return prompt_text, media_parts


def normalize_race_name_for_comparison(name):
    if not name:
        return ""
    s = unicodedata.normalize('NFKC', str(name))
    s = s.lower()
    s = re.sub(r'\s+', '', s)
    s = re.sub(r'[_\-\–\—\(\)（）\[\]【】]', '', s)
    return s


def find_matching_existing_draft(target_race_name):
    existing_races = list_draft_races()
    target_key = normalize_race_name_for_comparison(target_race_name)
    if not target_key:
        return None
    for existing_race in existing_races:
        if normalize_race_name_for_comparison(existing_race) == target_key:
            return existing_race
    return None


def clean_race_name_from_filename(filename):
    if not filename:
        return ""
    
    base_name = os.path.splitext(filename)[0]
    cleaned = unicodedata.normalize('NFKC', base_name)
    
    noise_patterns = [
        r"競馬新聞", r"競馬新", r"出馬表", r"馬柱", r"確定データ", r"確定",
        r"過去データ", r"過去", r"傾向", r"回顧", r"データ", r"全ページ", r"印刷"
    ]
    for pat in noise_patterns:
        cleaned = re.sub(pat, "", cleaned, flags=re.IGNORECASE)
    
    cleaned = re.sub(r'[_\s\-\—]?(?:20\d{2})(?:[01]\d[0-3]\d)?', '', cleaned)
    cleaned = re.sub(r'[_\s\-\—]\d+$', '', cleaned)
    cleaned = re.sub(r'\(\d+\)$', '', cleaned)
    
    cleaned = re.sub(r'[\\/*?:"<>|]', "_", cleaned)
    cleaned = re.sub(r'[_\s\-\—]+', '_', cleaned)
    cleaned = cleaned.strip('_').strip()
    
    return cleaned if cleaned else re.sub(r'[\\/*?:"<>|]', "_", base_name).strip()


def detect_simple_race_name(files_g1, files_g2, files_g3, files_g4=None):
    check_lists = [files_g1, files_g2, files_g3]
    if files_g4:
        check_lists.append(files_g4)
        
    for flist in check_lists:
        if flist:
            for f in flist:
                clean_name = clean_race_name_from_filename(f.name)
                if clean_name:
                    return clean_name
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    return f"準備中レース_{timestamp}"


def save_draft_data(race_name, files_g1, files_g2, files_g3, files_g4, urls_text):
    ensure_drafts_dir()
    if not race_name or not race_name.strip():
        race_name = detect_simple_race_name(files_g1, files_g2, files_g3, files_g4)
    else:
        race_name = clean_race_name_from_filename(race_name)

    matched_existing_race = find_matching_existing_draft(race_name)
    if matched_existing_race:
        sanitized_name = matched_existing_race
    else:
        sanitized_name = re.sub(r'[\\/*?:"<>|]', "_", race_name.strip()).strip('_')

    race_dir = os.path.join(DRAFTS_DIR, sanitized_name)
    os.makedirs(race_dir, exist_ok=True)

    url_log_path = os.path.join(race_dir, "urls.txt")
    existing_urls = ""
    if os.path.exists(url_log_path):
        with open(url_log_path, "r", encoding="utf-8") as f:
            existing_urls = f.read()

    new_urls = urls_text.strip()
    if new_urls:
        combined_urls = (existing_urls + "\n" + new_urls).strip()
        with open(url_log_path, "w", encoding="utf-8") as f:
            f.write(combined_urls)

    saved_count = 0
    timestamp = int(time.time())
    
    group_tuples = [(1, files_g1), (2, files_g2), (3, files_g3), (4, files_g4)]

    for g_idx, file_list in group_tuples:
        if file_list:
            for idx, f in enumerate(file_list):
                f.seek(0)
                content = f.read()
                fname = f.name
                save_fname = f"g{g_idx}___{timestamp}___{idx}___{fname}"
                with open(os.path.join(race_dir, save_fname), "wb") as out_f:
                    out_f.write(content)
                saved_count += 1
    return saved_count, sanitized_name


def load_draft_data(race_name, pdf_page_option="1ページ目のみ"):
    ensure_drafts_dir()
    if not race_name or not race_name.strip():
        return "", [], "", [], "", [], "", [], "", []

    sanitized_name = re.sub(r'[\\/*?:"<>|]', "_", race_name.strip()).strip('_')
    race_dir = os.path.join(DRAFTS_DIR, sanitized_name)

    if not os.path.exists(race_dir):
        return "", [], "", [], "", [], "", [], "", []

    t1_all, p1_all = "", []
    t2_all, p2_all = "", []
    t3_all, p3_all = "", []
    t4_all, p4_all = "", []
    file_names = []

    for fname in sorted(os.listdir(race_dir)):
        fpath = os.path.join(race_dir, fname)
        if fname == "urls.txt":
            continue
        if os.path.isfile(fpath):
            if "___" in fname:
                original_fname = fname.split("___")[-1]
            elif "_" in fname:
                original_fname = fname.split("_", 2)[-1]
            else:
                original_fname = fname

            file_names.append(original_fname)
            with open(fpath, "rb") as f:
                file_bytes = f.read()

            group_idx = 1
            if fname.startswith("g2_") or fname.startswith("g2___"):
                group_idx = 2
            elif fname.startswith("g3_") or fname.startswith("g3___"):
                group_idx = 3
            elif fname.startswith("g4_") or fname.startswith("g4___"):
                group_idx = 4

            txt_content = ""
            media_parts = []

            is_past_ref = any(
                k in original_fname
                for k in ["過去", "傾向", "データ", "歴史", "前日", "回顧"]
            )

            if original_fname.lower().endswith((".txt", ".csv")):
                decoded = file_bytes.decode("utf-8", errors="ignore")
                if is_past_ref:
                    txt_content += (
                        f"\n=========================================\n【⚠️注意：ファイル「{original_fname}」は過去の参考資料です。】\n=========================================\n"
                        + decoded
                    )
                else:
                    txt_content += (
                        f"\n=========================================\n【確定メイン出馬データファイル:"
                        f" {original_fname}】\n=========================================\n"
                        + decoded
                    )
            else:
                bio = io.BytesIO(file_bytes)
                extracted = extract_text_from_pdf(bio, page_option=pdf_page_option)
                if extracted.strip():
                    if is_past_ref:
                        txt_content += (
                            f"\n=========================================\n【⚠️注意：ファイル「{original_fname}」は過去の参考資料です】\n=========================================\n"
                            + extracted
                        )
                    else:
                        txt_content += (
                            f"\n=========================================\n【確定メイン出馬データ（PDF抽出）:"
                            f" {original_fname}】\n=========================================\n"
                            + extracted
                        )

                if len(extracted.strip()) < 100 or original_fname.lower().endswith((".png", ".jpg", ".jpeg")):
                    mime = None
                    if original_fname.lower().endswith(".pdf"):
                        mime = "application/pdf"
                    elif original_fname.lower().endswith(".png"):
                        mime = "image/png"
                    elif original_fname.lower().endswith((".jpg", ".jpeg")):
                        mime = "image/jpeg"

                    if mime:
                        media_parts.append(
                            types.Part.from_bytes(data=file_bytes, mime_type=mime)
                        )

            if group_idx == 1:
                t1_all += txt_content + "\n"
                p1_all.extend(media_parts)
            elif group_idx == 2:
                t2_all += txt_content + "\n"
                p2_all.extend(media_parts)
            elif group_idx == 3:
                t3_all += txt_content + "\n"
                p3_all.extend(media_parts)
            elif group_idx == 4:
                t4_all += txt_content + "\n"
                p4_all.extend(media_parts)

    t5_all = ""
    url_log_path = os.path.join(race_dir, "urls.txt")
    if os.path.exists(url_log_path):
        with open(url_log_path, "r", encoding="utf-8") as f:
            urls_text = f.read()
            if urls_text.strip():
                t5_all = process_multiple_urls(urls_text)

    return t1_all, p1_all, t2_all, p2_all, t3_all, p3_all, t4_all, p4_all, t5_all, file_names


def delete_draft(race_name):
    ensure_drafts_dir()
    if not race_name or not race_name.strip():
        return False
    sanitized_name = re.sub(r'[\\/*?:"<>|]', "_", race_name.strip()).strip('_')
    race_dir = os.path.join(DRAFTS_DIR, sanitized_name)
    if os.path.exists(race_dir):
        shutil.rmtree(race_dir)
        return True
    return False

def list_draft_files(race_name):
    """下書きフォルダ内の保存ファイル一覧（実ファイル名と表示名）を軽量に取得"""
    import datetime

    ensure_drafts_dir()
    if not race_name or not race_name.strip():
        return []

    sanitized_name = re.sub(r'[\\/*?:"<>|]', "_", race_name.strip()).strip('_')
    race_dir = os.path.join(DRAFTS_DIR, sanitized_name)
    if not os.path.exists(race_dir):
        return []

    jst = datetime.timezone(datetime.timedelta(hours=9))
    items = []
    seq = 1
    for fname in sorted(os.listdir(race_dir)):
        fpath = os.path.join(race_dir, fname)
        if fname == "urls.txt" or not os.path.isfile(fpath):
            continue

        dt_label = ""
        if "___" in fname:
            parts = fname.split("___", 3)
            if len(parts) == 4 and parts[1].isdigit():
                dt_label = datetime.datetime.fromtimestamp(int(parts[1]), tz=jst).strftime("%m/%d %H:%M")
                original_fname = parts[3]
            else:
                original_fname = fname.split("___")[-1]
        elif "_" in fname:
            original_fname = fname.split("_", 2)[-1]
        else:
            original_fname = fname

        display_label = f"[{seq}] {original_fname}（{dt_label}）" if dt_label else f"[{seq}] {original_fname}"

        items.append({
            "save_fname": fname,
            "original_fname": original_fname,
            "label": display_label,
        })
        seq += 1

    return items

def delete_draft_files(race_name, target_save_fnames):
    """下書きフォルダ内の指定ファイルだけを個別削除（urls.txtは保護）"""
    ensure_drafts_dir()
    if not race_name or not race_name.strip() or not target_save_fnames:
        return 0

    sanitized_name = re.sub(r'[\\/*?:"<>|]', "_", race_name.strip()).strip('_')
    race_dir = os.path.join(DRAFTS_DIR, sanitized_name)
    if not os.path.exists(race_dir):
        return 0

    deleted_count = 0
    for fname in target_save_fnames:
        safe_fname = os.path.basename(fname)
        if not safe_fname or safe_fname == "urls.txt":
            continue
        fpath = os.path.join(race_dir, safe_fname)
        if os.path.isfile(fpath):
            os.remove(fpath)
            deleted_count += 1
    return deleted_count


def normalize_horse_num(val):
    if pd.isna(val):
        return ""
    s = re.sub(r"\D", "", str(val))
    return str(int(s)) if s else ""


def normalize_rank(val):
    if pd.isna(val):
        return ""
    s = str(val).strip()
    if not s or s in {"-", "—", "取消", "除外", "中止", "失格", "競走中止"}:
        return ""
    s = s.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    m = re.match(r"^\s*(\d+)\s*(?:着)?\s*$", s)
    if m:
        return str(int(m.group(1)))
    return ""


def convert_to_circled_numbers(text):
    if not text or not isinstance(text, str):
        return text

    import string

    tokens = {}

    def generate_token_key(index):
        chars = string.ascii_uppercase
        result = ""
        while True:
            result = chars[index % 26] + result
            index = index // 26 - 1
            if index < 0:
                break
        return f"__PROTECTED_TOKEN_{result}__"

    def save_protected(match):
        key = generate_token_key(len(tokens))
        tokens[key] = match.group(0)
        return key

    pattern = r'[\d,]+\s*円|\d+\s*点|\d+\s*頭|[1-3]\s*連[複単]|[1-3]\s*着'
    protected_text = re.sub(pattern, save_protected, text)

    circled_map = {
        "1": "①", "2": "②", "3": "③", "4": "④", "5": "⑤",
        "6": "⑥", "7": "⑦", "8": "⑧", "9": "⑨", "10": "⑩",
        "11": "⑪", "12": "⑫", "13": "⑬", "14": "⑭", "15": "⑮",
        "16": "⑯", "17": "⑰", "18": "⑱", "19": "⑲", "20": "⑳"
    }

    for num in range(20, 0, -1):
        s_num = str(num)
        if s_num in circled_map:
            protected_text = re.sub(rf'(?<!\d){s_num}(?!\d)', circled_map[s_num], protected_text)

    for key, original_val in tokens.items():
        protected_text = protected_text.replace(key, original_val)

    return protected_text


def safe_int(val, default=0):
    try:
        if isinstance(val, (pd.Series, list)):
            val = val[0] if len(val) > 0 else default
        num = pd.to_numeric(val, errors="coerce")
        if pd.isna(num):
            return default
        return int(num)
    except Exception:
        return default


# --------------------------------------------------
# 🧼 データベースクレンジング ＆ 単一軸（1頭固定）強制判定ロジック
# --------------------------------------------------

def sanitize_dataframe_columns(df, enforce_kiri_policy=False):
    if df is None or df.empty:
        return df
    df = df.copy()

    drop_target_cols = [c for c in df.columns if str(c).startswith("Unnamed:")]
    for drop_col in ["総合スコアグラフ", "軸ヒモ切り", "人気"]:
        if drop_col in df.columns:
            drop_target_cols.append(drop_col)

    if drop_target_cols:
        df = df.drop(columns=list(set(drop_target_cols)), errors="ignore")

    df = df.loc[:, ~df.columns.duplicated()]

    rename_map = {}
    for orig_c in df.columns:
        c_clean = str(orig_c).strip().replace(" ", "").replace("\n", "").replace("\r", "")
        if c_clean in ["着順", "確定着順", "順位", "着"] and "確定着順" not in rename_map.values():
            rename_map[orig_c] = "確定着順"
        elif c_clean in ["レース名", "レース", "Race", "RACE"] and "レース名" not in rename_map.values():
            rename_map[orig_c] = "レース名"
        elif c_clean in ["馬名", "競走馬名", "Horse", "HORSE"] and "馬名" not in rename_map.values():
            rename_map[orig_c] = "馬名"
        elif c_clean in ["馬番", "馬No", "馬NO", "No", "NO"] and "馬番" not in rename_map.values():
            rename_map[orig_c] = "馬番"
        elif c_clean in ["予想人気"] and "予想人気" not in rename_map.values():
            rename_map[orig_c] = "予想人気"
        elif c_clean in ["単勝人気", "人気"] and "単勝人気" not in rename_map.values():
            rename_map[orig_c] = "単勝人気"
        elif "評価" in c_clean and "評価" not in rename_map.values():
            rename_map[orig_c] = "評価"
        elif "軸" in c_clean and "軸" not in rename_map.values():
            rename_map[orig_c] = "軸"
        elif "ヒモ" in c_clean and "ヒモ" not in rename_map.values():
            rename_map[orig_c] = "ヒモ"
        elif "注" in c_clean and "注" not in rename_map.values():
            rename_map[orig_c] = "注"
        elif "切り" in c_clean and "切り" not in rename_map.values():
            rename_map[orig_c] = "切り"
        elif c_clean in ["メモ", "見解", "短評", "コメント"] and "メモ" not in rename_map.values():
            rename_map[orig_c] = "メモ"
        elif c_clean in ["回顧", "総評", "回顧メモ"] and "回顧メモ" not in rename_map.values():
            rename_map[orig_c] = "回顧メモ"
        elif c_clean in ["年度", "年"] and "年" not in rename_map.values():
            rename_map[orig_c] = "年"

    if rename_map:
        df = df.rename(columns=rename_map)

    df = df.loc[:, ~df.columns.duplicated()]

    if "総合スコア" in df.columns:
        df["総合スコア"] = pd.to_numeric(df["総合スコア"].astype(str).str.replace("点", "").str.strip(), errors="coerce").fillna(0).astype(int)

    def _clean_pop_int(val):
        if pd.isna(val) or val is None:
            return ""
        s = str(val).replace("人気", "").strip()
        m = re.search(r"\d+", s)
        return int(m.group()) if m else ""

    if "予想人気" in df.columns:
        df["予想人気"] = df["予想人気"].apply(_clean_pop_int)
    if "単勝人気" in df.columns:
        df["単勝人気"] = df["単勝人気"].apply(_clean_pop_int)

    for col in ["評価", "軸", "ヒモ", "注", "切り", "メモ", "総合スコア", "レース質展開予想", "推奨買い目", "信頼度", "波乱度"]:
        if col not in df.columns:
            df[col] = ""

    def calc_eval_and_marks(row):
        score_val = row.get("総合スコア", 0)
        try:
            score = int(float(score_val))
        except (ValueError, TypeError):
            score = 0

        current_eval = str(row.get("評価", "")).strip()

        def _rank_from_score(sc):
            if sc >= 93:
                return "S"
            elif sc >= 88:
                return "A+"
            elif sc >= 84:
                return "A"
            elif sc >= 80:
                return "B+"
            elif sc >= 76:
                return "B"
            else:
                return "C"

        if not current_eval or current_eval in ["-", "nan", "None"]:
            current_eval = _rank_from_score(score)
        elif enforce_kiri_policy:
            c_up = current_eval.upper()
            if c_up == "B-" or score <= 75:
                current_eval = "C" if score <= 75 else _rank_from_score(score)
            elif 76 <= score <= 79:
                current_eval = "B"
            elif score >= 80 and c_up in ["B", "C"]:
                current_eval = _rank_from_score(score)

        row["評価"] = current_eval
        memo_raw = str(row.get("メモ", "")).strip()

        if not memo_raw or memo_raw in ["-", "nan", "None"]:
            row["メモ"] = f"【縦横比較】総合スコア{score}点（{current_eval}評価）。過去実績・展開・馬場適性を総合査定。"

        return row

    df = df.apply(calc_eval_and_marks, axis=1)

    def _sync_memo_prefix(memo_text, label_prefix):
        m_str = str(memo_text or "").strip()
        cleaned = re.sub(r"^【(推奨|ヒモ|注|切り)】\s*", "", m_str).strip()
        return f"{label_prefix} {cleaned}" if cleaned else label_prefix

    if "レース名" in df.columns:
        def _norm_hnum_local(val):
            if pd.isna(val):
                return ""
            s = unicodedata.normalize("NFKC", str(val)).strip()
            if not s or s.lower() in {"none", "nan"}:
                return ""
            try:
                return str(int(float(s)))
            except Exception:
                m = re.search(r"\d+", s)
                return str(int(m.group(0))) if m else ""

        def _extract_jiku_num_from_tickets(ticket_text, valid_hnums):
            if not ticket_text or not valid_hnums:
                return ""
            t_norm = unicodedata.normalize("NFKC", str(ticket_text))
            t_norm = re.sub(r"<[^>]+>", " ", t_norm).replace("*", "")
            patterns = [
                r"【[^】]*(?:軸1頭|1頭軸|1着固定|頭固定)[^】]*】[\s:：]*(\d{1,2})(?!\d|\s*[頭点円連着])",
                r"【[^】]*フォーメーション[^】]*】[\s:：]*(\d{1,2})\s*[ー\-－–—→⇒]",
                r"【\s*単勝[^】]*】[\s:：]*(\d{1,2})(?!\d|\s*[頭点円連着])",
                r"(?:軸1頭|1頭軸|1着固定)[^\d\n]{0,15}(\d{1,2})(?!\d|\s*[頭点円連着])",
                r"単勝[^\d\n]{0,10}(\d{1,2})(?!\d|\s*[頭点円連着])",
            ]
            for pat in patterns:
                for m in re.finditer(pat, t_norm):
                    cand = str(int(m.group(1)))
                    if cand in valid_hnums:
                        return cand
            return ""

        processed_groups = []
        for r_name, group in df.groupby("レース名", sort=False):
            group = group.copy()
            if "総合スコア" in group.columns:
                group["_sort_num"] = pd.to_numeric(group["総合スコア"], errors="coerce").fillna(0)
                group = group.sort_values(by="_sort_num", ascending=False).drop(columns=["_sort_num"])

            valid_hnums = set()
            if "馬番" in group.columns:
                valid_hnums = {
                    _norm_hnum_local(v)
                    for v in group["馬番"].tolist()
                    if _norm_hnum_local(v) != ""
                }

            ticket_text = ""
            if "推奨買い目" in group.columns:
                t_series = group["推奨買い目"].dropna().astype(str).str.strip()
                t_non_empty = t_series[~t_series.isin(["", "nan", "None"])]
                if not t_non_empty.empty:
                    ticket_text = t_non_empty.iloc[0]

            target_jiku_num = _extract_jiku_num_from_tickets(ticket_text, valid_hnums)

            # 推奨買い目から単一軸が特定できない場合は、既存の単一「軸」マークを優先保持
            if not target_jiku_num and "軸" in group.columns and "馬番" in group.columns:
                existing_jiku_nums = [
                    _norm_hnum_local(r.get("馬番", ""))
                    for _, r in group.iterrows()
                    if str(r.get("軸", "")).strip() in {"〇", "○", "◎"}
                ]
                existing_jiku_nums = [n for n in existing_jiku_nums if n in valid_hnums]
                if len(set(existing_jiku_nums)) == 1:
                    target_jiku_num = existing_jiku_nums[0]

            has_assigned_jiku = False
            g_rows = []
            for idx, (_, row) in enumerate(group.iterrows()):
                r_dict = row.to_dict()
                c_eval = str(r_dict.get("評価", "")).strip().upper()
                row_hnum = _norm_hnum_local(r_dict.get("馬番", "")) if "馬番" in group.columns else ""

                if target_jiku_num:
                    is_jiku_row = (not has_assigned_jiku) and (row_hnum == target_jiku_num)
                else:
                    is_jiku_row = (not has_assigned_jiku) and (idx == 0) and (c_eval in ["S", "S+", "A+"])

                if is_jiku_row:
                    r_dict["軸"] = "〇"
                    r_dict["ヒモ"] = ""
                    r_dict["注"] = ""
                    r_dict["切り"] = ""
                    r_dict["メモ"] = _sync_memo_prefix(r_dict.get("メモ", ""), "【推奨】")
                    has_assigned_jiku = True
                else:
                    r_dict["軸"] = ""
                    if c_eval in ["S", "S+", "A+", "A", "A-", "B+"]:
                        r_dict["ヒモ"] = "〇"
                        r_dict["注"] = ""
                        r_dict["切り"] = ""
                        r_dict["メモ"] = _sync_memo_prefix(r_dict.get("メモ", ""), "【ヒモ】")
                    elif c_eval in ["B"]:
                        r_dict["ヒモ"] = ""
                        r_dict["注"] = "〇"
                        r_dict["切り"] = ""
                        r_dict["メモ"] = _sync_memo_prefix(r_dict.get("メモ", ""), "【注】")
                    else:
                        r_dict["ヒモ"] = ""
                        r_dict["注"] = ""
                        r_dict["切り"] = "〇"
                        r_dict["メモ"] = _sync_memo_prefix(r_dict.get("メモ", ""), "【切り】")
                g_rows.append(r_dict)
            if enforce_kiri_policy:
                # 軸に選ばれた馬は「注」枠を消費しない。残りのB評価を総合スコア降順で上位2頭だけ残す
                b_non_jiku_indices = [
                    i for i, r in enumerate(g_rows)
                    if not r.get("軸") and str(r.get("評価", "")).strip().upper() == "B"
                ]
                for b_idx in b_non_jiku_indices[2:]:
                    g_rows[b_idx]["評価"] = "C"
                    if safe_int(g_rows[b_idx].get("総合スコア", 0)) > 75:
                        g_rows[b_idx]["総合スコア"] = 75
                    g_rows[b_idx]["ヒモ"] = ""
                    g_rows[b_idx]["注"] = ""
                    g_rows[b_idx]["切り"] = "〇"
                    _m = _sync_memo_prefix(g_rows[b_idx].get("メモ", ""), "【切り】")
                    if "注上限降格" not in _m:
                        _m = f"{_m}（※注上限2頭によりC降格） 【注上限降格】"
                    g_rows[b_idx]["メモ"] = _m
            g_df = pd.DataFrame(g_rows)
            g_df["_jiku_sort"] = g_df["軸"].astype(str).str.strip().isin({"〇", "○", "◎"}).astype(int)
            g_df["_score_sort"] = pd.to_numeric(g_df["総合スコア"], errors="coerce").fillna(0)
            g_df = g_df.sort_values(by=["_jiku_sort", "_score_sort"], ascending=[False, False], kind="mergesort").drop(columns=["_jiku_sort", "_score_sort"]).reset_index(drop=True)
            processed_groups.append(g_df)

        if processed_groups:
            df = pd.concat(processed_groups, ignore_index=True)

    existing_years = df["年"].copy() if "年" in df.columns else pd.Series("", index=df.index)
    years = []
    current_year = time.strftime("%Y")
    for pos, (_, row) in enumerate(df.iterrows()):
        race_name = str(row.get("レース名", "") or "").strip()
        race_year_match = re.search(r"(20\d{2})", race_name)
        if race_year_match:
            year_val = race_year_match.group(1)
        else:
            raw_year = str(existing_years.iloc[pos] if pos < len(existing_years) else "").strip()
            raw_year_match = re.search(r"(20\d{2})", raw_year)
            year_val = raw_year_match.group(1) if raw_year_match else current_year
        years.append(year_val)

    if "年" in df.columns:
        df = df.drop(columns=["年"])
    df["年"] = years
    df = df[[col for col in df.columns if col != "年"] + ["年"]]

    return df


def migrate_and_clean_all_dbs():
    candidates = []

    def _norm_hnum_safe(val):
        if pd.isna(val):
            return ""
        s = unicodedata.normalize("NFKC", str(val)).strip()
        if not s or s.lower() in {"none", "nan"}:
            return ""
        try:
            return str(int(float(s)))
        except Exception:
            m = re.search(r"\d+", s)
            return str(int(m.group(0))) if m else s

    if os.path.isdir(DATA_DIR):
        for entry in sorted(os.listdir(DATA_DIR)):
            y_dir = os.path.join(DATA_DIR, entry)
            if not os.path.isdir(y_dir) or not re.fullmatch(r"20\d{2}", entry):
                continue
            y_file = os.path.join(y_dir, DB_FILE)
            if not os.path.exists(y_file):
                continue
            try:
                ydf = pd.read_csv(y_file, dtype=str).fillna("")
                if ydf.empty:
                    continue
                if "年" not in ydf.columns:
                    ydf["年"] = entry
                else:
                    ydf["年"] = ydf["年"].replace({"": entry, "None": entry, "nan": entry, "NaN": entry})
                candidates.append(sanitize_dataframe_columns(ydf))
            except Exception:
                continue

    if os.path.exists(DB_FILE):
        try:
            root_df = pd.read_csv(DB_FILE, dtype=str).fillna("")
            if not root_df.empty:
                candidates.append(sanitize_dataframe_columns(root_df))
        except Exception:
            pass

    if not candidates:
        return

    try:
        combined = pd.concat(candidates, ignore_index=True, sort=False).fillna("")
        combined = sanitize_dataframe_columns(combined)

        if "レース名" in combined.columns:
            combined["レース名"] = combined["レース名"].astype(str).str.strip()
            combined = combined[combined["レース名"] != ""].copy()

        # 馬番・馬名の表記揺れ（"1" vs "1.0" / "01" / 空白など）を吸収してから最新行(keep="last")を残す
        if "馬番" in combined.columns:
            combined["馬番"] = combined["馬番"].apply(_norm_hnum_safe)
        if "馬名" in combined.columns:
            combined["馬名"] = combined["馬名"].astype(str).str.strip()

        combined["_row_order"] = range(len(combined))
        if "レース名" in combined.columns and "馬番" in combined.columns:
            has_num = combined["馬番"] != ""
            with_num = combined[has_num].drop_duplicates(subset=["レース名", "馬番"], keep="last")
            without_num = combined[~has_num]
            combined = pd.concat([with_num, without_num], ignore_index=False).sort_values("_row_order", kind="mergesort")

        if "レース名" in combined.columns and "馬名" in combined.columns:
            has_name = combined["馬名"] != ""
            with_name = combined[has_name].drop_duplicates(subset=["レース名", "馬名"], keep="last")
            without_name = combined[~has_name]
            combined = pd.concat([with_name, without_name], ignore_index=False).sort_values("_row_order", kind="mergesort")

        combined = combined.drop(columns=["_row_order"]).reset_index(drop=True)
        combined = sanitize_dataframe_columns(combined)

        # 年列の補完（空欄ならレース名から抽出、それでも取れなければ現在年）
        fallback_year = (
            combined["レース名"].apply(extract_year_from_race_name)
            if "レース名" in combined.columns
            else pd.Series([time.strftime("%Y")] * len(combined), index=combined.index)
        )
        if "年" not in combined.columns:
            combined["年"] = fallback_year
        else:
            extracted_year = combined["年"].astype(str).str.extract(r"(20\d{2})", expand=False)
            combined["年"] = extracted_year.fillna(fallback_year).fillna(time.strftime("%Y"))
        combined = combined[[col for col in combined.columns if col != "年"] + ["年"]]

        combined.to_csv(DB_FILE, index=False, encoding="utf-8-sig")

        known_years = set()
        if os.path.isdir(DATA_DIR):
            known_years = {
                entry for entry in os.listdir(DATA_DIR)
                if os.path.isdir(os.path.join(DATA_DIR, entry)) and re.fullmatch(r"20\d{2}", entry)
            }
        row_years = set(combined["年"].dropna().astype(str).tolist())
        for year_val in sorted(known_years | row_years):
            if not re.fullmatch(r"20\d{2}", str(year_val)):
                continue
            year_dir = os.path.join(DATA_DIR, str(year_val))
            os.makedirs(year_dir, exist_ok=True)
            year_db_path = os.path.join(year_dir, DB_FILE)
            year_df = combined[combined["年"].astype(str) == str(year_val)].copy()
            if year_df.empty:
                if os.path.exists(year_db_path):
                    os.remove(year_db_path)
            else:
                year_df = year_df[[col for col in year_df.columns if col != "年"] + ["年"]]
                year_df.to_csv(year_db_path, index=False, encoding="utf-8-sig")
    except Exception as e:
        print(f"migrate_and_clean_all_dbs error: {e}")


# ==================================================
# 📊 Googleスプレッドシート自動連携コアロジック
# ==================================================

def get_gspread_client():
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive"
    ]
    try:
        if "gcp_service_account" in st.secrets:
            creds_dict = dict(st.secrets["gcp_service_account"])
            creds = Credentials.from_service_account_info(creds_dict, scopes=scopes)
            return gspread.authorize(creds)
    except Exception:
        pass
    return None


def load_db_from_sheet():
    gc = get_gspread_client()
    if not gc:
        return pd.DataFrame()
    try:
        sh = gc.open_by_key(SPREADSHEET_ID)
        worksheet = sh.worksheet("重賞レース分析")
        data = worksheet.get_all_records()
        if not data:
            return pd.DataFrame()
        df = pd.DataFrame(data).astype(str).fillna("")
        if "馬番" in df.columns:
            df["馬番"] = pd.to_numeric(df["馬番"], errors="coerce").fillna(0).astype(int)
        return sanitize_dataframe_columns(df)
    except Exception:
        return pd.DataFrame()


import traceback

def save_db_to_sheet(df):
    return
    """結果・回顧取り込み時のみ実行される安全版スプレッドシート同期処理"""
    gc = get_gspread_client()
    if not gc:
        st.error("⚠️ Googleスプレッドシートへの接続認証（gspread）に失敗しました。Secretsの設定を確認してください。")
        return
    if df is None or df.empty:
        st.warning("⚠️ 送信するデータが空（Empty）です。")
        return

    try:
        sh = gc.open_by_key(SPREADSHEET_ID)
        worksheet = sh.worksheet("重賞レース分析")
        
        # 1. 改行や特殊文字によるAPIエラーを防止
        clean_df = sanitize_dataframe_columns(df)
        clean_df = clean_df.fillna("").astype(str)
        for col in clean_df.columns:
            clean_df[col] = clean_df[col].str.replace('\r\n', ' / ').str.replace('\n', ' / ')
            
        all_values = worksheet.get_all_values()
        
        # 2. シートが空の場合はヘッダー付きで新規書き込み
        if not all_values or len(all_values) <= 1:
            header = clean_df.columns.tolist()
            new_data = clean_df.values.tolist()
            # 💡 NaN混入防止フィルター処理
            safe_new_data = [
                ["" if (v is None or pd.isna(v) or str(v).lower() in ["nan", "none", "null"]) else str(v) for v in row]
                for row in [header] + new_data
            ]
            worksheet.update('A1', safe_new_data)
            st.toast("✅ 「重賞レース分析」シートへ全データを新規保存しました！")
            return

        # 3. 既存データとマージ（取り込んだレース名のみ上書き更新）
        existing_df = pd.DataFrame(all_values[1:], columns=all_values[0])
        incoming_races = clean_df["レース名"].dropna().unique().tolist()
        
        if "レース名" in existing_df.columns:
            filtered_df = existing_df[~existing_df["レース名"].isin(incoming_races)]
        else:
            filtered_df = existing_df
        
        updated_df = pd.concat([filtered_df, clean_df], ignore_index=True)

        # 💡 【完全防護】NaNやfloat欠損値を徹底的に空文字""へ変換・文字列化！
        updated_df = updated_df.fillna("").astype(str)
        updated_df = updated_df.replace({"nan": "", "NaN": "", "None": "", "null": ""})

        # 💡 【完全防護】送信用リスト内のNaN/Noneを最終チェックで1個残らず空文字化
        raw_values = [updated_df.columns.tolist()] + updated_df.values.tolist()
        updated_values = [
            ["" if (v is None or pd.isna(v) or str(v).lower() in ["nan", "none", "null"]) else str(v) for v in row]
            for row in raw_values
        ]
        
        # 🛡️ 安全ガード: 書き込み用データが正しく準備できた場合のみ clear & update を実行
        if len(updated_values) > 1:
            worksheet.clear()
            worksheet.update('A1', updated_values)
            races_str = ", ".join(incoming_races)
            st.toast(f"✅ 【スプシ同期完了】 '{races_str}' の結果・回顧データを保存しました！")
        else:
            st.error("⚠️ 更新データの作成に失敗したため、スプレッドシート保護のため同期を中断しました。")

    except Exception as e:
        st.error(f"❌ スプレッドシート同期エラーが発生しました！")
        st.code(f"【エラー原因】:\n{e}\n\n【詳細スタックトレーサ】:\n{traceback.format_exc()}")


def load_db(selected_year=None):
    if selected_year is None:
        selected_year = f"{time.strftime('%Y')}年"
    migrate_and_clean_all_dbs()

    all_dfs = []

    if os.path.exists(DB_FILE):
        try:
            m_df = pd.read_csv(DB_FILE, dtype=str).fillna("")
            if not m_df.empty:
                m_df = sanitize_dataframe_columns(m_df)
                m_df["_src_priority"] = 1  # ルート直下のマスターDBを常に最優先
                all_dfs.append(m_df)
        except Exception:
            pass

    if os.path.exists(DATA_DIR):
        for entry in os.listdir(DATA_DIR):
            y_dir = os.path.join(DATA_DIR, entry)
            if os.path.isdir(y_dir):
                y_file = os.path.join(y_dir, DB_FILE)
                if os.path.exists(y_file):
                    try:
                        sub_df = pd.read_csv(y_file, dtype=str).fillna("")
                        if not sub_df.empty:
                            sub_df = sanitize_dataframe_columns(sub_df)
                            sub_df["_src_priority"] = 0  # 年度別ミラーは低優先度
                            all_dfs.append(sub_df)
                    except Exception:
                        pass

    if not all_dfs:
        sheet_df = load_db_from_sheet()
        if not sheet_df.empty:
            sheet_df = sanitize_dataframe_columns(sheet_df)
            sheet_df["_src_priority"] = 0
            all_dfs.append(sheet_df)

    if not all_dfs:
        return pd.DataFrame()

    combined = pd.concat(all_dfs, ignore_index=True)
    combined = combined.replace({"None": "", "none": "", "nan": "", "NaN": ""})

    if "レース名" in combined.columns:
        combined["レース名"] = combined["レース名"].astype(str).str.strip()
        combined = combined[combined["レース名"] != ""]

    if "馬名" in combined.columns and "レース名" in combined.columns:
        combined["馬名"] = combined["馬名"].astype(str).str.strip()
        rank_col = "確定着順" if "確定着順" in combined.columns else ("着順" if "着順" in combined.columns else None)
        if rank_col:
            combined["has_rank"] = combined[rank_col].apply(lambda x: 1 if str(x).strip() != "" else 0)
            combined = (
                combined.sort_values(
                    by=["has_rank", "_src_priority"],
                    ascending=[False, False],
                    kind="mergesort",
                )
                .drop_duplicates(subset=["レース名", "馬名"], keep="first")
                .drop(columns=["has_rank"])
            )
        else:
            combined = (
                combined.sort_values(by=["_src_priority"], ascending=[False], kind="mergesort")
                .drop_duplicates(subset=["レース名", "馬名"], keep="first")
            )

    if "_src_priority" in combined.columns:
        combined = combined.drop(columns=["_src_priority"])

    combined = sanitize_dataframe_columns(combined)

    if "年" not in combined.columns and "レース名" in combined.columns:
        combined["年"] = combined["レース名"].apply(extract_year_from_race_name)

    if selected_year and selected_year != "全期間":
        target_y = str(selected_year).replace("年", "").strip()
        combined = combined[combined["年"].astype(str) == target_y].reset_index(drop=True)

    # 💡 「馬番」を確実に綺麗な整数文字列（"5.0" -> "5"）へ変換
    if not combined.empty and "馬番" in combined.columns:
        def _to_int_str(val):
            try:
                if pd.isna(val) or val == "" or val is None:
                    return ""
                return str(int(float(val)))
            except:
                return str(val)
        combined["馬番"] = combined["馬番"].apply(_to_int_str)

    return combined.reset_index(drop=True)


def get_available_years_in_db():
    df = load_db(selected_year="全期間")
    if df.empty or "年" not in df.columns:
        return [f"{time.strftime('%Y')}年"]
    years = sorted(df["年"].dropna().unique().tolist(), reverse=True)
    formatted = [f"{y}年" for y in years if str(y).isdigit()]
    return formatted if formatted else [f"{time.strftime('%Y')}年"]


def save_to_db(new_df):
    if new_df is None or new_df.empty:
        return load_db()

    clean_save_df = sanitize_dataframe_columns(new_df)
    if "レース名" not in clean_save_df.columns:
        return load_db("全期間")

    save_races = clean_save_df["レース名"].astype(str).str.strip().unique().tolist()
    save_races = [r for r in save_races if r]

    # 【DB保存対象フィルタ】平地重賞（JRA G1〜3・地方Jpn1〜3・農水省指定海外競走）のみDB保存し、障害・地方独自重賞・平場特別はスキップ
    import unicodedata

    OBSTACLE_KEYWORDS_DB = [
        "障害", "ジャンプ", "J・G", "JG1", "JG2", "JG3", "J.G"
    ]

    GRADED_KEYWORDS_DB = [
        # --- 【JRA 中央平地G1（全24競走）】 ---
        "フェブラリーS", "高松宮記念", "大阪杯", "桜花賞", "皐月賞", "天皇賞",
        "NHKマイルC", "NHKマイル", "ヴィクトリアマイル", "オークス", "優駿牝馬",
        "日本ダービー", "東京優駿", "安田記念", "宝塚記念", "スプリンターズS",
        "秋華賞", "菊花賞", "エリザベス女王杯", "マイルCS", "ジャパンC",
        "チャンピオンズC", "阪神JF", "阪神ジュベナイルフィリーズ",
        "朝日杯FS", "朝日杯フューチュリティS", "有馬記念", "ホープフルS",

        # --- 【JRA 中央平地G2・G3（2027年キャピタルS昇格含む全競走）】 ---
        "中山金杯", "京都金杯", "シンザン記念", "フェアリーS", "京成杯", "日経新春杯",
        "アメリカジョッキークラブC", "アメリカJCC", "AJCC", "プロキオンS", "小倉牝馬S",
        "根岸S", "シルクロードS", "東京新聞杯", "きさらぎ賞", "クイーンC", "共同通信杯",
        "京都記念", "ダイヤモンドS", "阪急杯", "小倉大賞典", "中山記念", "チューリップ賞",
        "オーシャンS", "弥生賞", "ディープインパクト記念", "中山牝馬S", "フィリーズレビュー",
        "フィリーズR", "金鯱賞", "スプリングS", "ファルコンS", "フラワーC", "阪神大賞典",
        "愛知杯", "毎日杯", "日経賞", "マーチS", "ダービー卿チャレンジトロフィー",
        "ダービー卿CT", "チャーチルダウンズC", "ニュージーランドトロフィー",
        "ニュージーランドT", "阪神牝馬S", "アンタレスS", "福島牝馬S", "フローラS",
        "マイラーズC", "青葉賞", "ユニコーン", "京王杯スプリングC", "京王杯SC",
        "新潟大賞典", "京都新聞杯", "エプソムC", "平安S", "葵S", "目黒記念", "鳴尾記念",
        "函館スプリントS", "函館SS", "府中牝馬S", "しらさぎS", "ラジオNIKKEI賞",
        "北九州記念", "七夕賞", "函館記念", "小倉記念", "関屋記念", "エルムS", "レパードS",
        "CBC賞", "中京記念", "札幌記念", "新潟2歳S", "キーンランドC", "新潟記念",
        "小倉2歳S", "中京2歳S", "函館2歳S", "札幌2歳S", "アイビスサマーダッシュ",
        "アイビスSD", "クイーンS", "東海S", "京成杯オータムハンデキャップ",
        "京成杯オータムH", "京成杯AH", "紫苑S", "セントウルS", "ローズS",
        "セントライト記念", "オールカマー", "神戸新聞杯", "シリウスS", "毎日王冠",
        "京都大賞典", "サウジアラビアロイヤルC", "サウジアラビアRC", "アイルランドトロフィー",
        "アイルランドT", "富士S", "スワンS", "アルテミスS", "ファンタジーS",
        "京王杯2歳S", "みやこS", "アルゼンチン共和国杯", "武蔵野S", "デイリー杯2歳S",
        "福島記念", "東京スポーツ杯2歳S", "東スポ杯2歳S", "京都2歳S", "京阪杯",
        "チャレンジC", "ステイヤーズS", "中日新聞杯", "カペラS", "ターコイズS", "阪神C",
        "キャピタルS",

        # --- 【地方競馬 ダートグレード競走（Jpn1・Jpn2・Jpn3 全競走）】 ---
        "ブルーバードC", "クイーン賞", "佐賀記念", "雲取賞", "かきつばた記念",
        "ダイオライト記念", "黒船賞", "京浜盃", "兵庫女王盃", "川崎記念",
        "東京スプリント", "名古屋グランプリ", "名古屋GP", "かしわ記念",
        "兵庫チャンピオンシップ", "兵庫CS", "エンプレス杯", "羽田盃", "東京ダービー",
        "関東オークス", "さきたま杯", "帝王賞", "スパーキングレディーC",
        "マーキュリーC", "クラスターC", "北海道スプリントC", "ブリーダーズゴールドC",
        "不来方賞", "サマーチャンピオン", "白山大賞典", "オーバルスプリント",
        "日本テレビ盃", "マリーンC", "レディスプレリュード", "ジャパンダートクラシック",
        "JDD", "東京盃", "マイルCS南部杯", "南部杯", "エーデルワイス賞",
        "JBC2歳優駿", "JBCレディスクラシック", "JBCスプリント", "JBCクラシック",
        "浦和記念", "兵庫ジュニアグランプリ", "兵庫ジュニアGP", "全日本2歳優駿",
        "名古屋大賞典", "兵庫ゴールドトロフィー", "東京大賞典",

        # --- 【農林水産大臣指定 海外競馬発売対象競走（全84競走網羅）】 ---
        "アルマクトゥームチャレンジ", "サウジダービー", "リヤドダートスプリント",
        "1351ターフスプリント", "ネオムターフC", "レッドシーターフ", "サウジC",
        "ゴドルフィンマイル", "ドバイゴールドC", "UAEダービー", "アルクオーツスプリント",
        "ドバイゴールデンシャヒーン", "ドバイターフ", "ドバイシーマクラシック",
        "ドバイシーマ", "ドバイワールドC",
        "センテナリースプリントC", "スチュワーズC", "クイーンズシルバージュビリーC",
        "香港ゴールドC", "チェアマンズスプリントプライズ", "香港チャンピオンズマイル",
        "チャンピオンズマイル", "クイーンエリザベス2世C", "クイーンエリザベスⅡ世C",
        "チャンピオンズ&チャターC", "香港ヴァーズ", "香港スプリント", "香港マイル", "香港C",
        "ランヴェットS", "オーストラリアンC", "タンクレッドS", "TJスミスS",
        "クイーンエリザベスS", "ドンカスターマイル", "シドニーC", "クイーンズランドオークス",
        "クイーンズランドダービー", "コーフィールドC", "ジ・エベレスト", "ジエベレスト",
        "コックスプレート", "ヴィクトリアダービー", "メルボルンC",
        "チャンピオンズスプリント", "チャンピオンズS", "キングチャールズ3世S",
        "英2000ギニー", "英1000ギニー", "ロッキンジS", "愛2000ギニー", "愛1000ギニー",
        "タタソールズゴールドC", "英オークス", "コロネーションC", "英ダービー",
        "クイーンアンS", "セントジェームズパレスS", "プリンスオブウェールズS",
        "アスコットゴールドC", "コロネーションS", "コモンウェルスカップ", "コモンウェルスC",
        "クイーンエリザベス2世ジュビリーS", "プリティポリーS", "愛ダービー",
        "エクリプスS", "ジュライC", "愛オークス", "キングジョージ", "サセックスS",
        "ナッソーS", "グッドウッドC", "インターナショナルS", "ヨークシャーオークス",
        "ナンソープS", "アイリッシュチャンピオンS", "愛チャンピオンS", "英セントレジャー",
        "愛セントレジャー", "サンチャリオットS", "ブリティッシュチャンピオンズスプリント",
        "ブリティッシュチャンピオンズフィリーズ", "クイーンエリザベス2世S",
        "ブリティッシュチャンピオンズロングディスタンスC",
        "ガネー賞", "仏2000ギニー", "プールデッセデプーラン", "仏1000ギニー",
        "プールデッセデプーリッシュ", "アガカーン4世賞", "イスパーン賞", "仏ダービー",
        "ジョッケクルブ賞", "仏オークス", "ディアヌ賞", "サンクルー大賞", "パリ大賞典",
        "ロートシルト賞", "モーリスドゲスト賞", "ジャックルマロワ賞", "ジャンロマネ賞",
        "ムーランドロンシャン賞", "ヴェルメイユ賞", "凱旋門賞", "オペラ賞", "フォレ賞",
        "マルセルブサック賞", "ジャンリュックラガルデール賞", "アベイユドロンシャン賞",
        "カドラン賞", "ロワイヤルオーク賞", "バーデン大賞", "ベルリン大賞",
        "オイロパ賞", "バイエルン大賞",
        "ターフクラシックS", "ケンタッキーダービー", "プリークネスS", "マンハッタンS",
        "ベルモントS", "アーリントンミリオン", "サラトガダービー", "トラヴァーズS",
        "ジョッキークラブゴールドC", "ブリーダーズC", "BCクラシック", "BCターフ",
        "BCフィリー&メアターフ", "BCフィリー", "BCマイル", "BCスプリント",
        "BCダートマイル", "BCディスタフ", "BCフィリー&メアスプリント",
        "BCターフスプリント", "BCジュヴェナイル", "BCジュヴェナイルターフ",
        "BCジュヴェナイルフィリーズ", "BCジュヴェナイルフィリーズターフ",
    ]

    def _is_graded_race_for_db(r_name_val):
        s = unicodedata.normalize("NFKC", str(r_name_val)).strip()
        if not s:
            return False
        # 1. 障害レースは無条件で除外
        if any(obs in s for obs in OBSTACLE_KEYWORDS_DB):
            return False
        # 2. グレード表記（G1〜G3 / Jpn1〜Jpn3）が明記されていれば通す
        has_grade = bool(re.search(
            r"(?:^|[\s_＿\(（\[【・])(?:G[123ⅠⅡⅢ]|Jpn[123ⅠⅡⅢ])(?:$|[\s_＿\)）\]】・])",
            s,
            re.IGNORECASE
        ))
        if has_grade:
            return True
        # 3. 表記揺れ統一（「ステークス」->「S」、「カップ」->「C」、「チャンピオンシップ」->「CS」等）
        s_norm = (
            s.replace("ステークス", "S")
             .replace("カップ", "C")
             .replace("チャンピオンシップ", "CS")
             .replace("ヴィクトリアM", "ヴィクトリアマイル")
             .replace("・", "")
        )
        return any(kw in s or kw in s_norm for kw in GRADED_KEYWORDS_DB)
        

    save_races = [r for r in save_races if _is_graded_race_for_db(r)]
    if not save_races:
        st.caption("ℹ️ 非重賞（平場・特別・OP・L）のためデータベース（プール）への保存はスキップしました。")
        return load_db()
    clean_save_df = clean_save_df[clean_save_df["レース名"].astype(str).str.strip().isin(save_races)]

    if os.path.exists(DB_FILE):
        try:
            root_df = pd.read_csv(DB_FILE, dtype=str).fillna("")
            root_df = sanitize_dataframe_columns(root_df) if not root_df.empty else root_df
        except Exception:
            root_df = pd.DataFrame()
    else:
        root_df = pd.DataFrame()

    # 【既存値保護＆レース内自動補完】再評価やCSV取込時に空欄で既存の共通項目を消さない
    _race_common_cols_save = [
        "信頼度", "波乱度", "レース質展開予想", "波乱要素", "評価ルール", "推奨買い目"
    ]
    for _c in _race_common_cols_save:
        if _c not in clean_save_df.columns:
            clean_save_df[_c] = ""

    if not root_df.empty and "レース名" in root_df.columns:
        _existing_target = root_df[root_df["レース名"].astype(str).str.strip().isin(save_races)]
        if not _existing_target.empty:
            for _c in _race_common_cols_save:
                if _c in _existing_target.columns:
                    _old_map = (
                        _existing_target[_existing_target[_c].astype(str).str.strip() != ""]
                        .groupby(_existing_target["レース名"].astype(str).str.strip())[_c]
                        .first()
                    )
                    _mapped_old = clean_save_df["レース名"].astype(str).str.strip().map(_old_map).fillna("")
                    _blank_mask = clean_save_df[_c].astype(str).str.strip() == ""
                    clean_save_df.loc[_blank_mask, _c] = _mapped_old[_blank_mask]

        root_df = root_df[~root_df["レース名"].astype(str).str.strip().isin(save_races)]

    # 保存データ内でも同じレースの全頭に共通項目をブロードキャスト
    for _c in _race_common_cols_save:
        _new_map = (
            clean_save_df[clean_save_df[_c].astype(str).str.strip() != ""]
            .groupby(clean_save_df["レース名"].astype(str).str.strip())[_c]
            .first()
        )
        _mapped_new = clean_save_df["レース名"].astype(str).str.strip().map(_new_map).fillna("")
        _blank_mask2 = clean_save_df[_c].astype(str).str.strip() == ""
        clean_save_df.loc[_blank_mask2, _c] = _mapped_new[_blank_mask2]
    
    combined_root = pd.concat([root_df, clean_save_df], ignore_index=True, sort=False)
    combined_root = sanitize_dataframe_columns(combined_root)
    if "レース名" in combined_root.columns and "馬番" in combined_root.columns:
        combined_root = combined_root.drop_duplicates(subset=["レース名", "馬番"], keep="last").reset_index(drop=True)
    
    combined_root.to_csv(DB_FILE, index=False, encoding="utf-8-sig")

    # 📁 年度別ファイル（data/{年}/umael_database.csv）も完全同期（再評価後に初回評価へ戻るのを防止）
    if "レース名" in combined_root.columns:
        _year_series = (
            combined_root["年"].astype(str).str.strip()
            if "年" in combined_root.columns
            else pd.Series([""] * len(combined_root), index=combined_root.index)
        )
        _fallback_years = combined_root["レース名"].apply(extract_year_from_race_name).astype(str).str.strip()
        _effective_years = _year_series.where(_year_series.str.fullmatch(r"20\d{2}"), _fallback_years)

        _target_mask = combined_root["レース名"].astype(str).str.strip().isin(save_races)
        _affected_years = sorted({y for y in _effective_years[_target_mask].tolist() if re.fullmatch(r"20\d{2}", str(y))})

        for _y in _affected_years:
            _y_dir = os.path.join(DATA_DIR, _y)
            os.makedirs(_y_dir, exist_ok=True)
            _y_db_path = os.path.join(_y_dir, DB_FILE)
            _y_df = combined_root[_effective_years == _y].copy()
            if os.path.exists(_y_db_path):
                try:
                    _existing_y_df = pd.read_csv(_y_db_path, dtype=str).fillna("")
                    _existing_y_df = sanitize_dataframe_columns(_existing_y_df) if not _existing_y_df.empty else _existing_y_df
                    if not _existing_y_df.empty and "レース名" in _existing_y_df.columns:
                        _existing_y_races = _existing_y_df["レース名"].astype(str).str.strip()
                        _current_y_races = _y_df["レース名"].astype(str).str.strip()
                        _keep_only_y = _existing_y_df[
                            ~_existing_y_races.isin(save_races) & ~_existing_y_races.isin(_current_y_races)
                        ]
                        if not _keep_only_y.empty:
                            _y_df = pd.concat([_keep_only_y, _y_df], ignore_index=True, sort=False)
                except Exception:
                    pass
            if "年" in _y_df.columns:
                _y_df = _y_df[[c for c in _y_df.columns if c != "年"] + ["年"]]
            _y_df.to_csv(_y_db_path, index=False, encoding="utf-8-sig")

    sync_text_to_github(DB_FILE, combined_root.to_csv(index=False), "Update umael_database.csv via Umael-Pro")

    return load_db(selected_year="全期間")

def update_db_with_recap(race_name, result_df, memo_text=""):
    """
    回顧結果（result_df）をデータベース（umael_database.csv）へ安全に上書き・更新する関数
    （※ 馬番 1.0 / 1 の型ズレ自動吸収 ＆ 馬名マッチ二重ガード ＆ 年度別・スプレッドシート完全同期版）
    """
    if not os.path.exists(DB_FILE):
        return
    try:
        df = pd.read_csv(DB_FILE, dtype=str).fillna("")
        df = df.replace({"None": "", "none": "", "nan": "", "NaN": ""})

        if "レース名" not in df.columns or result_df.empty:
            return

        mask = df["レース名"].astype(str).str.strip() == str(race_name).strip()
        if not mask.any():
            return

        # AIからの結果テーブルのカラム名を事前正規化
        result_df = sanitize_dataframe_columns(result_df)

        # 🐴 馬番・馬名の超強力な正規化関数（1.0 などを 1 へ自動統一）
        def clean_num(v):
            if pd.isna(v) or not str(v).strip():
                return ""
            try:
                return str(int(float(str(v).strip())))
            except Exception:
                return str(v).strip()

        def clean_name(v):
            return str(v).replace(" ", "").replace("\u3000", "").strip() if pd.notna(v) else ""

        # AI結果側の検索キー作成
        res_copy = result_df.copy()
        if "馬番" in res_copy.columns:
            res_copy["clean_num"] = res_copy["馬番"].apply(clean_num)
        if "馬名" in res_copy.columns:
            res_copy["clean_name"] = res_copy["馬名"].apply(clean_name)

        # 上書き対象カラムの定義
        result_columns = [
            "確定着順", "単勝人気", "確定オッズ", "タイム", "上り3F",
            "勝因・敗因ショートメモ",
        ]
        for col in result_columns + ["回顧メモ"]:
            if col not in df.columns:
                df[col] = ""

        # 🎯 マッチング ＆ 上書き処理
        for idx in df.index[mask]:
            db_num = clean_num(df.at[idx, "馬番"]) if "馬番" in df.columns else ""
            db_name = clean_name(df.at[idx, "馬名"]) if "馬名" in df.columns else ""

            # ① まず馬番（1.0 ➔ 1 変換後）でヒットさせる
            match_row = pd.DataFrame()
            if "clean_num" in res_copy.columns and db_num:
                match_row = res_copy[res_copy["clean_num"] == db_num]
            
            # ② 馬番でヒットしなければ馬名でヒットさせる（二重ガード）
            if match_row.empty and "clean_name" in res_copy.columns and db_name:
                match_row = res_copy[res_copy["clean_name"] == db_name]

            if not match_row.empty:
                r_row = match_row.iloc[0]

                # 1. 単勝人気の表記ゆれ対応
                pop_val = r_row.get("単勝人気", r_row.get("人気", ""))
                if pd.notna(pop_val) and str(pop_val).strip():
                    df.at[idx, "単勝人気"] = str(pop_val).strip()

                # 2. 確定着順の表記ゆれを完全網羅
                rank_val = ""
                for rank_key in ["確定着順", "着順", "順位", "着"]:
                    if rank_key in r_row and pd.notna(r_row.get(rank_key)) and str(r_row.get(rank_key)).strip():
                        rank_val = str(r_row.get(rank_key)).strip()
                        break
                if rank_val:
                    df.at[idx, "確定着順"] = rank_val

                # 3. その他の項目を書き込み
                for col in result_columns:
                    if col not in ["単勝人気", "確定着順"]:
                        if col in r_row and pd.notna(r_row.get(col)) and str(r_row.get(col)).strip():
                            df.at[idx, col] = str(r_row.get(col)).strip()

            # 回顧メモの全体更新
            if memo_text:
                df.at[idx, "回顧メモ"] = str(memo_text).strip()

        # 💾 メインCSVの保存
        df = sanitize_dataframe_columns(df)
        df.to_csv(DB_FILE, index=False, encoding="utf-8-sig")
        sync_text_to_github(DB_FILE, df.to_csv(index=False), f"Update recap {race_name} in umael_database.csv")

        # 📁 年度別ファイルも同期保存
        year_val = extract_year_from_race_name(race_name)
        if "年" in df.columns and mask.any():
            saved_year = str(df.loc[mask, "年"].iloc[0]).strip()
            if re.fullmatch(r"20\d{2}", saved_year):
                year_val = saved_year
        year_dir = os.path.join(DATA_DIR, year_val)
        os.makedirs(year_dir, exist_ok=True)
        year_db_path = os.path.join(year_dir, DB_FILE)
        year_df = df[df["年"].astype(str) == str(year_val)].copy() if "年" in df.columns else df.copy()
        year_df = year_df[[col for col in year_df.columns if col != "年"] + (["年"] if "年" in year_df.columns else [])]
        year_df.to_csv(year_db_path, index=False, encoding="utf-8-sig")

        # 📊 スプレッドシート同期
        try:
            save_db_to_sheet(df)
        except Exception as e:
            print(f"スプレッドシート保存スキップ: {e}")

    except Exception as e:
        st.warning(f"⚠️ データベースの回顧・着順プール保存中に注意: {e}")


def delete_race_from_db(race_name):
    if os.path.exists(DB_FILE):
        try:
            df = pd.read_csv(DB_FILE)
            if "レース名" in df.columns:
                new_df = df[df["レース名"].astype(str) != str(race_name)]
                new_df.to_csv(DB_FILE, index=False, encoding="utf-8-sig")
                sync_text_to_github(DB_FILE, new_df.to_csv(index=False), f"Delete {race_name} from umael_database.csv")
                
                year_val = extract_year_from_race_name(race_name)
                year_db_path = os.path.join(DATA_DIR, year_val, DB_FILE)
                if os.path.exists(year_db_path):
                    ydf = pd.read_csv(year_db_path)
                    if "レース名" in ydf.columns:
                        new_ydf = ydf[ydf["レース名"].astype(str) != str(race_name)]
                        new_ydf.to_csv(year_db_path, index=False, encoding="utf-8-sig")
                return True
        except Exception:
            pass
    return False


def clear_db():
    if os.path.exists(DB_FILE):
        try:
            os.remove(DB_FILE)
        except Exception as e:
            st.error(f"DB_FILE削除エラー: {e}")
    if os.path.exists(DATA_DIR):
        try:
            shutil.rmtree(DATA_DIR)
        except Exception as e:
            st.error(f"DATA_DIR削除エラー: {e}")
    sync_text_to_github(DB_FILE, "", "Clear umael_database.csv via Umael-Pro")
    return True


# --------------------------------------------------
# 🧠 AIコア解析 ＆ 構造化JSONパース関数
# --------------------------------------------------

def _default_score_for_eval(raw_eval) -> int:
    val = unicodedata.normalize("NFKC", str(raw_eval or "")).strip().upper()
    if val.startswith("C") or val.startswith("B-"):
        return 75
    if val.startswith("B+"):
        return 80
    if val.startswith("B"):
        return 77
    return 80

def parse_json_ai_output(result_text):
    all_parsed_rows = []

    if not result_text or not str(result_text).strip():
        st.error("⚠️ AIからの返却レスポンスが空でした。")
        return pd.DataFrame()

    raw_text = str(result_text).strip()
    
    clean_text = re.sub(r"^```[a-zA-Z]*\n?", "", raw_text, flags=re.MULTILINE)
    clean_text = re.sub(r"\n?```$", "", clean_text, flags=re.MULTILINE).strip()

    data = None
    parse_error = None

    try:
        data = json.loads(clean_text)
    except Exception as e1:
        parse_error = str(e1)
        match = re.search(r'\{.*\}', clean_text, re.DOTALL)
        if match:
            try:
                data = json.loads(match.group(0))
                parse_error = None
            except Exception as e2:
                parse_error = f"1次エラー: {e1} | 2次(フォールバック)エラー: {e2}"

    if data is None or parse_error:
        st.error("❌ Gemini APIからの返却JSONのパースに失敗しました。")
        with st.expander("🛠️ デバッグ用：エラー内容 ＆ Rawレスポンス（クリックで展開）", expanded=True):
            st.code(f"エラー詳細: {parse_error}", language="text")
            st.text_area("AIから返ってきたRawレスポンス", value=raw_text, height=250)
        return pd.DataFrame()

    try:
        if isinstance(data, dict) and "races" in data and isinstance(data["races"], list):
            race_list = data["races"]
        elif isinstance(data, list):
            race_list = data
        else:
            race_list = [data]

        for race_data in race_list:
            if not isinstance(race_data, dict):
                continue

            import datetime
            default_today_title = f"{datetime.date.today().strftime('%Y%m%d')}_レース解析"
            race_title = str(race_data.get("race_name") or default_today_title).strip()
            confidence = race_data.get("confidence") or ""
            risk_level = race_data.get("risk_level") or ""
            race_quality_and_tenkai = race_data.get("race_quality_and_tenkai") or ""
            turbulent_factors = race_data.get("turbulent_factors") or ""
            recommended_tickets = race_data.get("recommended_tickets") or []
            recap_memo = race_data.get("recap_memo") or ""

            horses = race_data.get("horses") or []

            for idx, h in enumerate(horses):
                if not isinstance(h, dict):
                    continue

                raw_h_num = h.get("horse_num")
                h_num = safe_int(raw_h_num, default=idx + 1)
                
                raw_h_name = h.get("horse_name")
                h_name = str(raw_h_name).strip() if raw_h_name is not None and str(raw_h_name).strip() != "" else f"競走馬_{h_num}"

                pop_val = clean_pop_number(h.get("pop", "-"))
                total_score = safe_int(
                    h.get("total_score"),
                    default=_default_score_for_eval(h.get("eval")),
                )
                rank_eval = str(h.get("eval") or "A").strip()

                score_shubahyou = safe_int(h.get("score_shubahyou"), default=total_score)
                score_kettou = safe_int(h.get("score_kettou"), default=total_score)
                score_choukyou = safe_int(h.get("score_choukyou"), default=total_score)
                score_kin5so = safe_int(h.get("score_kin5so"), default=total_score)
                score_tenkai = safe_int(h.get("score_tenkai"), default=total_score)
                score_baba = safe_int(h.get("score_baba"), default=total_score)

                ai_jiku = str(h.get("jiku") or "").strip() == "〇"
                ai_himo = str(h.get("himo") or "").strip() == "〇"
                ai_chu = str(h.get("注") or h.get("chu") or "").strip() == "〇"
                ai_kiri = str(h.get("kiri") or "").strip() == "〇"

                jiku, himo, chu, kiri = "", "", "", ""
                if ai_jiku or rank_eval in ["S", "S+", "A+"]:
                    jiku = "〇"
                elif ai_himo or rank_eval in ["A", "A-", "B+"]:
                    himo = "〇"
                elif ai_chu or rank_eval in ["B"]:
                    chu = "〇"
                else:
                    kiri = "〇"

                memo = str(h.get("memo") or "").strip()
                if not memo or len(memo) < 10:
                    memo = (
                        f"【評価理由】総合スコア{total_score}点。データ・血統・適性面を考慮して評価を算出。"
                    )

                row_dict = {
                    "確定着順": clean_pop_number(h.get("rank", "")),
                    "馬番": h_num,
                    "馬名": h_name,
                    "総合スコア": total_score,
                    "評価": rank_eval,
                    "予想人気": pop_val,
                    "単勝人気": clean_pop_number(h.get("single_pop", "")),
                    "確定オッズ": str(h.get("odds") or "").strip(),
                    "タイム": str(h.get("time") or "").strip(),
                    "上り3F": str(h.get("agari") or "").strip(),
                    "勝因・敗因ショートメモ": str(h.get("short_memo") or "").strip(),
                    "出馬表点": score_shubahyou,
                    "血統点": score_kettou,
                    "調教点": score_choukyou,
                    "近5走点": score_kin5so,
                    "展開点": score_tenkai,
                    "馬場点": score_baba,
                    "軸": jiku,
                    "ヒモ": himo,
                    "注": chu,
                    "切り": kiri,
                    "メモ": memo,
                    "レース名": race_title,
                    "年": extract_year_from_race_name(race_title)
                }
                if confidence:
                    row_dict["信頼度"] = confidence
                if risk_level:
                    row_dict["波乱度"] = risk_level
                if race_quality_and_tenkai:
                    row_dict["レース質展開予想"] = race_quality_and_tenkai
                if turbulent_factors:  # 👈 ★ここから2行を追加！(2-B)
                    row_dict["波乱要素"] = turbulent_factors
                if recommended_tickets:
                    row_dict["推奨買い目"] = json.dumps(recommended_tickets, ensure_ascii=False)
                if recap_memo:
                    row_dict["回顧メモ"] = recap_memo

                all_parsed_rows.append(row_dict)

    except Exception as e:
        st.error(f"⚠️ 解析構造のデータ変換中にエラーが発生しました: {e}")

    if not all_parsed_rows:
        return pd.DataFrame()

    df = pd.DataFrame(all_parsed_rows)
    return df


# --------------------------------------------------
# 🧠 AI解析・再評価・厳選関数群
# --------------------------------------------------


def analyze_data_with_gemini(
    api_key,
    active_rules,
    text_group1,
    parts_group1,
    text_group2,
    parts_group2,
    text_group3,
    parts_group3,
    text_group4,
    parts_group4,
    text_group5,
    model_name,
):
    client = genai.Client(api_key=api_key)
    prompt_rules = str(active_rules)

    # 🗄 過去馬データベース（umael_database.csv）から該当馬の戦績・勝因敗因を自動抽出
    past_db_context = ""
    try:
        past_db = load_db(selected_year="全期間")
        if not past_db.empty and "馬名" in past_db.columns:
            all_input_text_clean = (
                f"{text_group1}\n{text_group2}\n{text_group3}\n{text_group4}"
                .replace(" ", "")
                .replace("\u3000", "")
            )
            past_db["_clean_name"] = (
                past_db["馬名"].astype(str).str.replace(" ", "").str.replace("\u3000", "").str.strip()
            )
            unique_db_horses = [
                n for n in past_db["_clean_name"].unique() if len(n) >= 2
            ]

            matched_names = [
                n for n in unique_db_horses if n in all_input_text_clean
            ]

            target_past_df = pd.DataFrame()
            is_image_fallback = False

            if matched_names:
                target_past_df = past_db[past_db["_clean_name"].isin(matched_names)].copy()
            elif len(all_input_text_clean.strip()) < 100:
                # 画像スクショのみで馬名テキストがない場合は、着順・勝因敗因が記録済みの直近データを渡す
                has_recap_mask = (
                    (past_db.get("確定着順", pd.Series([""] * len(past_db))).astype(str).str.strip() != "")
                    | (past_db.get("勝因・敗因ショートメモ", pd.Series([""] * len(past_db))).astype(str).str.strip() != "")
                )
                target_past_df = past_db[has_recap_mask].tail(200).copy()
                is_image_fallback = True

            if not target_past_df.empty:
                history_lines = []
                for _, p_row in target_past_df.iterrows():
                    p_horse = str(p_row.get("馬名", "")).strip()
                    p_race = str(p_row.get("レース名", "")).strip()
                    p_rank = str(p_row.get("確定着順", "")).strip() or "未確定"
                    p_pop = str(p_row.get("単勝人気", "")).strip() or str(p_row.get("予想人気", "")).strip() or "-"
                    p_score = str(p_row.get("総合スコア", "")).strip()
                    p_eval = str(p_row.get("評価", "")).strip()
                    p_short_memo = str(p_row.get("勝因・敗因ショートメモ", "")).strip()
                    p_lap_memo = str(p_row.get("個別ラップデータ", "")).strip()
                    p_eval_memo = str(p_row.get("メモ", "")).strip()

                    line = (
                        f"・馬名: {p_horse} ｜ 過去レース: {p_race} ｜ 確定着順: {p_rank}着（{p_pop}人気）"
                        f" ｜ 当時評価: {p_eval}({p_score}点)"
                    )
                    if p_short_memo:
                        line += f" ｜ 【回顧・勝因敗因】: {p_short_memo}"
                    if p_lap_memo:
                        line += f" ｜ 【公式ラップ・速度・位置推移】: {p_lap_memo}"
                    if p_eval_memo:
                        line += f" ｜ 【当時分析】: {p_eval_memo[:120]}"
                    history_lines.append(line)

                fallback_note = (
                    "※今回は出馬表が画像中心のため、過去DBの回顧済み履歴リストを提示します。今回の出走馬に該当する馬のみ抽出して評価に反映してください（該当しない馬は絶対に出力に含めないこと）。\n"
                    if is_image_fallback
                    else ""
                )
                past_db_context = (
                    "\n=== 【グループ6：過去馬データベース（umael_database）蓄積戦績・勝因敗因カルテ（自動抽出）】 ===\n"
                    f"{fallback_note}"
                    "※以下の過去データは、今回の出走馬が過去に出走したレースの確定着順およびAI回顧で特定された『勝因・敗因』の一次記録です。\n"
                    "・『不利・展開不向き・馬場不適で敗れた（巻き返し候補）』の敗因記録がある馬は、今回条件が好転するなら積極的に加点・評価引き上げを行ってください。\n"
                    "・『展開利や内枠に恵まれて好走した（過剰人気注意）』の勝因記録がある馬は、今回条件が厳しくなるなら過大評価せず厳格に査定してください。\n"
                    "・また、メモ欄（【縦横比較】や【反証】）にも過去の勝因・敗因ファクトを具体的に織り込んで記述してください。\n\n"
                    + "\n".join(history_lines)
                    + "\n"
                )
                if matched_names:
                    st.toast(f"🗄 過去馬DBから {len(matched_names)} 頭の過去戦績・勝因敗因を自動連携しました！")
    except Exception:
        past_db_context = ""

    json_prompt = f"""{prompt_rules}

【★レース名・グレードの厳格特定＆適合ルール（絶対厳守）】
1. 添付された出馬表・馬柱データから、「開催日（西暦8桁 YYYYMMDD）」「正確なレース名」「実際のレースグレード（G1, Jpn1, G2, Jpn2, G3, Jpn3, L, OP, 3歳以上1勝クラス等）」を正確に検知してください。
2. 上記で適用指示された評価ルールに基づき評価を行いますが、実際のレースデータがG1/Jpn1以外のグレード（例: G2, G3, OP, 条件戦など）である場合、G1専用の評価基準や表記を誤って全適用してはいけません。実際のレースのグレードに完全に合致させた出力を行ってください。
3. race_name は必ず以下のフォーマットで生成・出力してください！

フォーマット： YYYYMMDD_レース名_グレード
（例：20261007_ジャパンダートクラシック_Jpn1）
（例：20261011_毎日王冠_G2）
（例：20261025_菊花賞_G1）
（例：20261012_東京11Rペルセウスステークス_OP）

【★波乱度 ＆ 大波乱定義の必須分析指示（全グレード共通・G1完全対応）】
G1・重賞・平場等の【レースグレードに関係なく】、本レースの「波乱度（★☆☆〜★★★）」および「軸馬信頼度」を判定してください。
G1であっても大波乱・波乱含みの要素がある場合、または中波乱・大波乱（★★☆〜★★★）が見込まれるレース（ハンデ戦、同型多数のハイペース前崩れ想定、指数拮抗混戦、人気馬の斤量・馬場死角等）においては、グレードを問わず例外なく「なぜ荒れるのか（波乱のトリガー・本命飛びリスク・穴馬浮上シナリオ）」を具体的に定義し、turbulent_factors フィールドに出力してください。
また、波乱度が高いレースでは推奨買い目や展開予想にも高配当・波乱狙いのシナリオを積極的に盛り込んでください。

【★想定人気依存の完全排除 ＆ レース・メンバーレベル縦横比較による軸馬判定規定（最重要）】
1. **想定人気・オッズへの安易な引きずられを徹底排除**:
   想定1番人気や上位人気馬だからといって、安易に軸馬（最高評価・◎）や高得点に指定することを厳禁とします。人気は世間の買われ方に過ぎず、勝利の絶対的保証ではありません。
2. **縦の比較（過去走・レースレベルの深掘り）**:
   近5走の「レースレベル」「対戦相手のその後」「走破時計・上がりラップの質」「前走のハイペース巻き込まれ・外回り・前塞がり等の度外視できる不利」を徹底比較し、数字（着順）以上の真のパフォーマンスと地力を算出してください。
3. **横の比較（今回のメンバー構成における相対適性）**:
   今回の出走馬間における「展開利（単騎逃げ／ハイペース前崩れ）」「トラックバイアス・馬場適合」「斤量増減の恩恵」「枠順の利・不利」を相対比較し、今回の条件で最も優位に立つ馬を真の軸馬として選定してください。
4. **人気馬の死角摘出 ＆ 隠れた真の軸馬の抜擢**:
   過大評価された想定1〜5番人気（前走展開に恵まれただけ、斤量負荷増、展開不利など）は評価を下げ、逆に前走レベルの高いレースで好走/不利大敗した実力馬や条件一変の穴馬を、自信を持って軸馬（◎）に抜擢してください。

【★想定上位1〜5番人気 厳格ジャッジ規定（過剰人気・危険馬の炙り出し）】
想定1番人気だけでなく、想定1〜5番人気の上位人気グループ全体に対し、「上位人気だから大崩れしないだろう」「とりあえず対抗（○）・連下（▲/△）に残しておこう」という保険・妥協の評価を一切禁止します。
上位人気馬ほど以下の4項目で最も厳しい減点審査を行い、1つでも明確な不安要素があれば人気に引きずられず「B+以下への評価下げ」または「切り」判定を躊躇なく下してください。
1. **前走の恵まれ精査**: 前走の好走が「スローの展開利」「内枠・トラックバイアスの恩恵」「メンバーレベルが低いレース」によるものだった場合、着順を額面通り評価せず大幅に割り引くこと。
2. **条件替わり・適性ズレ**: 距離延長・短縮、初コース（急坂・小回り・直線形態）、馬場傾向の変化など、今回マイナスに働く要素がある場合、過去の実績点で相殺せず厳格に減点すること。
3. **縦の比較（相手関係・時計の裏付け）**: 前走までの対戦相手や走破時計・ラップ水準と今回のメンバーレベルを比較し、一線級相手で通用する客観的裏付けが薄い馬は過剰人気とみなして評価を下げること。
4. **今回の展開・枠順リスク**: 今回の想定ペースや枠順の並びから「脚を余す」「外を回される」「揉まれて力を出せない」リスクが高い場合、上位人気でも軸や対抗から外すこと。
※これら4つの厳格審査をすべてクリアした上位人気馬のみを「本物の実力馬」としてS〜A評価に据えてください。また、評価を下げた上位人気馬については、メモ欄および turbulent_factors に【危険な上位人気】として具体的な減点理由を明記してください。

【★切り判定（C評価）＆ 注（B評価）厳格査定ルール（全グレード共通・ハンデ戦別枠対応・絶対厳守）】

■ 0. 適用モードの自動判定（通常戦 / ハンデ戦別枠）
・添付された出馬表・レース条件・データに「ハンデ」表記がある G2・G3（およびその他ハンデ戦）は、下記の【A. 通常戦ルール】ではなく【B. ハンデ戦別枠ルール】を適用してください。
・「定量」「別定」「馬齢」（G1/Jpn1や別定・馬齢戦等）は【A. 通常戦ルール】を適用してください。
・ハンデ戦別枠ルールを適用したレースは、turbulent_factors（または展開・総評）に「ハンデ戦別枠ルール適用」と明記してください。

■ 1. 共通スコアボーダー ＆ 評価・印の完全一致（全モード共通）
・80点以上 ＝ B+ 以上（軸／ヒモ）
・76〜79点 ＝ B 評価（注） ※最大2頭まで（0〜2頭。無理に2頭埋める必要なし）
・75点以下 ＝ C 評価（切り）
※「B-」などの中間評価は使用禁止。査定の上げ下げを行った場合は、必ず「総合スコア」「評価」「印」を該当帯へ一致させてください。

■ 2. 【A. 通常戦ルール】（定量・別定・馬齢・G1/Jpn1等）
1. **即切り審査（甘さ排除）**:
   仮採点で76〜79点（B）や80点前後にいる馬であっても（想定1〜5番人気を含む）、以下に**2項目以上該当**（または**致命的な1項目に該当**）する場合は、情けで注・ヒモに残さず **75点以下・C評価（切り）** へ落としてください。
   ・距離／コース／馬場適性の明確なミスマッチ（同条件での度重なる大敗など）
   ・状態・調教面の明確な割引（急仕上げ・動き不良・明確な気配低下など）
   ・枠順と脚質の決定的な不利（極端な枠＋ハイペース先行、出遅れ常習など）
   ・同格戦での明確な力差（直近複数戦で好転材料なく着差1.0秒以上の敗戦続きなど）
   ・ローテ・騎手・斤量面の明確なマイナス変化が重複
2. **救済再審査ゲート（誤切り防止）**:
   仮採点や上記1で75点以下（C候補）になった**全頭**を、切り確定前に必ず再審査してください。
   「人気薄だから」「格上挑戦だから」という理由だけでの機械的C評価は禁止します。以下の**明確な好転根拠**が資料上で確認できる場合のみ、**76〜77点・B評価（注）** へ引き上げてください。
   ・前走の明確な敗因（不利・詰まり・大外回し・極端なトラックバイアス逆行など）
   ・得意条件への回帰（距離・コース・馬場・季節／洋芝適性など）
   ・近5走に着差0.5秒以内の善戦あり（見かけの着順だけで切らない）
   ・叩き良化・調教の明確な上積み
   ・展開が明確にハマる根拠（単騎逃げ濃厚・前崩れからの差し届く隊列など）
   ※「なんとなく不気味」「一発ありそう」等の曖昧な理由での救済は禁止（C確定）。

■ 3. 【B. ハンデ戦別枠ルール】（G2・G3ハンデ戦等）
ハンデ戦は斤量差で能力差が相殺されるため、通常戦の「格下・近走着順不振＝即切り」をそのまま当てはめず、以下の基準で厳格査定してください（スコアボーダー75点以下＝C・注MAX2頭は共通）。
1. **斤量ファクターの先処理**:
   ・**ハンデ恵量**（軽ハンデ／前走・実績比で2.0〜3.0kg減など明確な恩恵あり）：格下や近走着順不振だけで即切りにせず、優先的に救済再審査にかけること。
   ・**過重ハンデ**（トップハンデ・実績以上の負担重量・大幅斤量増）：能力上位でも負荷を重く見積もり（-5点目安）、他の不安材料が重なれば降格・切り判定を厳格に適用すること。
   ※斤量比較や前走重量が資料上で確認できない場合は、推測補完せず確認できる材料ベースで審査すること。
2. **ハンデ戦・即切り審査（甘さ排除）**:
   以下に**2項目以上該当**（または**致命的な1項目に該当**）する場合は **75点以下・C評価（切り）** へ落としてください。
   ・ハンデ恵量があっても補えない明確な適性ミスマッチ（距離・コース・馬場の壁）
   ・過重ハンデ＋展開不利、または状態・調教面の明確な割引
   ・軽量でも展開利がなく、近走で着差1.0秒以上の敗戦が続き好転根拠ゼロ
   ・実績馬でもピークアウト・大敗続きかつハンデ減の恩恵なし
3. **ハンデ戦・救済再審査ゲート（誤切り防止）**:
   75点以下（C候補）になった全頭を再審査し、以下の**明確な好転・ハンデ根拠**がある場合のみ **76〜77点・B評価（注）** へ引き上げてください。
   ・軽量ハンデ＋明確な展開利（単騎逃げ残り／前崩れ差しハマり等）
   ・過去重賞好走歴のある実績馬＋ハンデ恩恵または条件好転の噛み合い
   ・前走の明確な不利、または斤量差縮小による逆転余地が過去内容で裏付けられる
   ※ここでも「ハンデが軽いから何となく」の救済は禁止（適性・展開・過去内容の根拠が必須）。

■ 4. 注（B評価）の上限2頭ルール（通常戦・ハンデ戦共通）
・仮採点で76〜79点（B）にいる馬と、救済再審査ゲートを通過した馬が**合計3頭以上**になった場合は、以下の優先順で**上位2頭のみを B評価（注）** に残してください。
  1) 総合スコアが高い順
  2) 同点の場合：根拠が明確な順
     - 通常戦：前走の明確な不利／展開利／得意条件への回帰が強い馬
     - ハンデ戦：ハンデ恵量と展開・適性根拠が両方揃っている馬
・**3頭目以降は一律で 75点・C評価（切り）** に降格してください。
・該当馬がいない／1頭のみの場合は、無理に2頭埋めず **0頭または1頭** のまま確定してください。

【★レース質 ＆ 展開予想シミュレーションの必須生成指示】
ルール仕様に基づき、本レースの『レース質（瞬発力/持続力/消耗戦/加速戦）』および『展開予想（ペース・脚質位置取り・ハナ主張・中盤隊列・直線の攻防・勝ち馬の決定打）』を臨場感ある文章で詳細に作成し、race_quality_and_tenkai フィールドに出力してください。

【最重要・出走馬の確定判定指示】
添付されているテキストデータおよびスクショ画像/PDFから、今回のレースの【本物の出走馬一覧】を視覚的にも確認して抽出してください。

★【過去データ馬の絶対除外規則】：
資料内に「過去データ」「傾向」などの文脈で含まれている過去の馬は【今回の出走馬ではありません】！絶対に出力に含めないでください！

★【今回の本物出走馬の絶対条件】：
・今回対象レースの「確定出馬表（メイン馬柱スクショまたは確定データ）」に載っている馬です。
・馬番が 1 から順番に最後の馬番まで（1, 2, 3...）連続して並んでいる出走馬【全頭】を抽出してください。

★【印の絶対排他規則】：
各馬に対し、「軸」「ヒモ」「注」「切り」のいずれか【必ず1つだけ】に「〇」を付けてください。同一の馬に2つ以上の「〇」を重複させることは厳禁です。
・スコアと評価・印の対応：80点以上＝B+以上（軸／ヒモ）、76〜79点＝B（注）、75点以下＝C（切り）。「B-」は使用禁止。
・「注（B評価）」は全グレード・ハンデ戦を問わず【最大2頭まで（0〜2頭）】とし、3頭目以降は75点・C（切り）へ降格すること。

★【参考グループ：プロ予想・YouTube・Web参考URLのクロスチェック規則】：
参考グループが含まれている場合は、プロ陣営が本命・穴馬として推奨している馬のコメントや理由を分析に組み込み、総合スコアや『メモ』列の詳細根拠に補足も含めて反映してください！
参考URLがない場合は、メモに「プロ評価」は不要です！

【推奨券種・買い目フォーメーション表記の最重要ルール】
買い目に出力する【馬番の数字】は、必ず ①、②、③、④、⑤ ... ⑱ のような【丸囲み数字】で出力してください！
・推奨券種選定（パターン1〜10）から選んだ【2〜3券種のみ】を1行1券種ずつ配列で出力し、2券種パターンなら2要素、3券種パターンなら3要素と、選んだパターンの券種数と行数を必ず一致させてください。
・各行の【 】の中には「単一の券種名・買い方」のみを記載し、『【単勝＋三連複（パターン③）】 単勝：⑪』のようなパターン名の記載や券種名の重複は絶対に行わないでください（正しい例：『【単勝】 ⑪（ジュウリョクピエロ）』）。
・馬連・ワイド・三連複の買い方は、レースの波乱度や軸の信頼度に応じて【軸1頭流し】【フォーメーション】【BOX】を柔軟に使い分けてください。
  - 軸馬の信頼度が高い（S〜A）場合：【軸1頭流し】や【フォーメーション】で点数を絞って回収率重視
  - 波乱含み・大波乱混戦（★★☆〜★★★）や上位拮抗・軸不安（B以下）の場合：軸飛びリスクに備え、有力馬・穴馬を絡めた【BOX】（4〜5頭BOX目安／点数過多注意）を積極的に推奨すること
  - BOXの表記例：『【馬連 BOX】 ①, ②, ⑤, ⑯』『【ワイド BOX】 ②, ⑤, ⑪, ⑯』『【3連複 BOX】 ①, ②, ⑤, ⑪, ⑯』
・3連複フォーメーションの2列目（相手筆頭）は【原則3頭】を標準とし、少頭数や有力馬が明確に絞れる堅めのレースに限り【2頭】へ絞ることを許容する。

【全頭メモ欄（T列）の標準記述順序（※全項目省略禁止・1頭あたり450〜650文字程度で多角的かつ濃密に記述すること／CSV崩れ防止のためJSONのmemo値には改行を入れず1行文字列で出力）】
※厳守：資料に記載のない数値・走破時計・ラップ・調教タイム・馬体重・生産牧場などを推測や創作で補うことは禁止。確認できない項目は「資料上特記なし」等の事実ベースで記述し、確認できた材料を深掘りして文字数を満たすこと。
・文頭ラベル：【推奨】/【ヒモ】/【注】/【切り】のいずれかを必ず付与。
・【縦横比較】：近走の着順だけでなく、レースレベル・走破時計・上がりラップの質・不利や展開の恵まれの有無を精査し、今回のメンバー構成との相対比較および再現性を具体的に記述。
・【展開・馬場想定】：想定ペース・隊列・この馬の想定位置取り（ハナ／好位／中団／後方）と、当日のトラックバイアス・コース形態との噛み合いを具体的に記述。
・【プロ評価】：※YouTube URLやプロ予想等の参考グループが入力・提供されている場合のみ記載し、プロの視点での本命集中・穴推奨・軽視等の集計ファクトを記述する（※参考URL・参考グループが未入力の場合は、【プロ評価】の項目・見出し自体を一切不要とし、出力しないこと）。
・【タイム評価/BP】：生産者補正（上位50件：ノーザンファーム／社台ファーム／(有)社台コーポレーション白老ファーム／(有)三嶋牧場／(有)下河辺牧場／(有)ケイアイファーム／(有)千代田牧場／(株)ノースヒルズ／ダーレー・ジャパン・ファーム(有)／岡田スタッド／追分ファーム／(有)ビッグレッドファーム／(株)レイクヴィラファーム／(有)坂東牧場／(有)辻牧場／(有)フジワラファーム／(有)グランド牧場／(有)新冠タガノファーム／(有)ヤナガワ牧場／(有)杵臼牧場／(有)村田牧場／(株)チャンピオンズファーム／(有)岡田牧場／(有)高昭牧場／(有)ヒダカファーム／(株)白井牧場／(有)コスモヴューファーム／(有)谷川牧場／(有)飛野牧場／(有)新冠橋本牧場／錦岡牧場／(有)本間牧場／(有)笠松牧場／(株)タイヘイ牧場／(株)クラウン／(有)友田牧場／(株)松浦牧場／(有)服部牧場／鮫川 啓一／リョーケンファーム(株)／(有)村上欽哉牧場／(有)天羽禮治牧場／(有)宮内牧場／(有)オリエント牧場／(株)前谷牧場／(有)沖田牧場／(株)ハクレイファーム／(有)日高大洋牧場／(株)サンデーヒルズ／(有)ナカノファーム）（ダートBP適用外）、TI評価、持ち時計換算、およびローテーション（叩き何戦目・間隔・距離/条件替わりの影響）を具体的に記述。
・【調教・状態】：追い切り時計・ラストの伸び・併せ馬の内容・馬なり/強め等の負荷・前走時との比較や気配の上積み・割引材料を具体的に記述。
・重賞解析【FB/WT/RS】：枠順バイアス（FB）、馬体重適性（WT）、脚質バイアス（RS）それぞれの評価記号と具体的根拠を記述（平場・OPの場合はコース・枠・脚質適性を記述）。
・【買い目役割・妙味】：想定人気・オッズに対する期待値、なぜ「軸／ヒモ／注／切り」の役割に据えたのかの判断根拠を具体的に記述（C切り＝即切り該当項目と救済不可理由、救済B注＝救済した好転／ハンデ根拠、注上限で切り降格＝降格理由を簡潔に明記）。
・【反証】：期待馬であっても崩れる具体的なシナリオ・死角（前詰まり以外の展開逆行・馬場悪化・相手強化・折り合い等）を必ず1文以上で記述（想定1〜5番人気から評価を下げた場合は減点根拠を明記）。
・【特殊ラベル】：該当がある場合のみ末尾に独立記述（例：【危険な上位人気】【展開利大】【激走穴馬】【ハンデ戦別枠適用】【注上限降格】など）。

=== 【グループ1：テキスト・スクショ・PDFデータ（出馬表・近5走・血統）】 ===
{text_group1}

=== 【グループ2：競馬ブックデータ（スクショ画像/PDFデータ/調教）】 ===
{text_group2}

=== 【グループ3：前日傾向・当日の馬場情報データ】 ===
{text_group3}

=== 【グループ4：その他各種追加データ（テキスト・CSV・PDF・画像）】 ===
{text_group4}

=== 【グループ5：プロ予想・YouTube字幕・Web参考URL抽出データ】 ===
{text_group5}
{past_db_context}
【出力形式】
以下のJSON形式のみを出力してください。

{{
  "race_name": "必ず YYYYMMDD_レース名_グレード 形式",
  "confidence": "軸馬信頼度判定（例：S (鉄板軸) / A (有力軸) / B (波乱含み)）",
  "risk_level": "波乱度判定（例：★☆☆ (本命堅調) / ★★☆ (中波乱警戒) / ★★★ (大波乱混戦)）",
  "turbulent_factors": "💣 【大波乱・荒れる要素の定義 ＆ 激走トリガー】\n・ハンデ差や展開過熱、人気馬の死角など、本レースで波乱が起きる具体的要因と穴馬浮上シナリオを記述",
  "race_quality_and_tenkai": "🏁 【対象レース名】レース質 ＆ 展開予想シミュレーション\\n...",
  "recommended_tickets": [
        "【単勝】 ⑤（馬名）",
        "【ワイド 軸1頭流し】 ⑤ － ①, ②, ⑯"
    ],
  "horses": [
    {{
      "horse_num": 1,
      "horse_name": "馬名",
      "pop": "予想人気",
      "total_score": 85,
      "eval": "評価ランク",
      "score_shubahyou": 85,
      "score_kettou": 85,
      "score_choukyou": 85,
      "score_kin5so": 85,
      "score_tenkai": 85,
      "score_baba": 85,
      "jiku": "軸なら〇、違えば空文字",
      "himo": "ヒモなら〇、違えば空文字",
      "chu": "注なら〇、違えば空文字",
      "kiri": "切りなら〇、違えば空文字",
      "memo": "【推奨】 【縦横比較】前走〇〇Sは前半3Fが速く差し有利の流れながら好位インで立ち回り、直線で外へ持ち出して上がり最速で0.1秒差まで迫った強い内容。着順以上にメンバーレベルが高く、今回相手関係でも地力最上位と評価できる。【展開・馬場想定】同型の先行勢が揃い平均〜やや速めのペースを想定。好位〜中団前目で流れに乗れれば、今の内伸びかつ持続力を問われる馬場に最も噛み合う。【タイム評価/BP】ノーザンファーム生産馬でBP加点対象。持ち時計・TI評価ともにメンバー上位で、叩き2戦目のローテから上積みが見込める。【調教・状態】最終追い切りはウッドコースで馬なりのままラスト11秒台前半をマークし、前走時以上の反応と迫力を示している。【FB/WT/RS】好枠の偶数枠（FB○）で馬体重増減も安定（WT○）、操縦性の高い自在脚質も今の馬場傾向に適合（RS○）。【買い目役割・妙味】想定上位人気でも死角が少なく回収期待値の柱として軸評価に据えた。【反証】スタートで後手を踏むとインで包まれて進路を失うリスクがあり、極端な外差し馬場へ傾いた場合は差し届かない恐れがある。 【展開利大】"
    }}
  ]
}}
"""

    contents_payload = [json_prompt]
    contents_payload.extend(parts_group1)
    contents_payload.extend(parts_group2)
    contents_payload.extend(parts_group3)
    contents_payload.extend(parts_group4)

    max_retries = 5
    for attempt in range(max_retries):
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=contents_payload,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.0,
                    seed=42,
                ),
            )
            return response.text
        except Exception as e:
            err_msg = str(e)
            if "503" in err_msg or "UNAVAILABLE" in err_msg:
                if attempt < max_retries - 1:
                    time.sleep(5)
                    continue
                else:
                    raise Exception(
                        "⚠️ Googleサーバーが一時的に混雑しています。15秒ほど置いて再度実行ボタンを押してください。"
                    )
            elif "429" in err_msg or "RESOURCE_EXHAUSTED" in err_msg:
                raise Exception(
                    "⚠️ 本日の無料枠上限に達しました。別アカウントのAPIキーをご使用いただくか明日までお待ちください。"
                )
            else:
                raise e


def reevaluate_race_data_with_gemini(
    api_key,
    active_rules,
    current_tenkai,
    current_tickets,
    current_horses_str,
    add_text,
    add_parts,
    model_name,
):
    client = genai.Client(api_key=api_key)
    prompt_rules = str(active_rules)

    json_prompt = f"""{prompt_rules}

【★追加データによる差分再評価 ＆ メモ長文アップグレード指示】
事前に解析された「現在の予想データ（展開予想・買い目・馬ごとの評価・メモ）」に対し、新たに追加されたデータ（馬場情報・パドック・直前オッズ・追加のプロ予想等）を精査し、必要な部分のみを修正・更新してください。

※最重要（既存メモの自動長文修正 ＆ has_changes判定）：
・追加データによる評価変更が「ある馬・ない馬」を問わず、既存のメモが短文（目安320文字未満）または旧フォーマット（【展開・馬場想定】【調教・状態】【買い目役割・妙味】の3見出しのうち1つでも未記載）の場合は、その馬のメモも必ず下の【全頭メモ欄の標準記述順序】に沿って450〜650文字程度の多角的な長文へ自動で書き直してください。
・追加データで変更根拠がない馬については、スコア・内訳点（出馬表点〜馬場点）・評価・印（軸/ヒモ/注/切り）を勝手に変更せず維持し、現在のデータ・メモ・追加データに記載された事実のみを統合して長文に再構成してください（資料にない時計や事実の推測・創作は厳禁）。
・スコア・評価・印に変更がなくても、1頭でもメモを長文へ書き直した場合は、保存処理を通すため必ず `"has_changes": true` を返してください（全頭とも変更根拠がなく、かつ全頭のメモがすでに320文字以上＆3見出し完備の場合のみ `"has_changes": false`）。
・JSONのmemo値には改行を入れず1行文字列で出力してください。

【全頭メモ欄の標準記述順序（全頭必須・450〜650文字程度）】
・文頭ラベル：【推奨】/【ヒモ】/【注】/【切り】のいずれかを必ず付与。
・【縦横比較】：近走のレースレベル・ラップ・不利や恵まれの精査と今回メンバーとの相対比較。
・【展開・馬場想定】：想定ペース・隊列・位置取り・最新トラックバイアスとの噛み合い。
・【プロ評価】：既存メモまたは追加データにプロ予想・YouTube等の根拠が含まれる場合のみ記載（なければ見出しごと省略）。
・【タイム評価/BP】：既存メモ・資料にある範囲での生産者補正（ダートBP適用外）、TI評価、持ち時計換算、ローテーションの評価（不明項目は特記なし等で事実記述）。
・【調教・状態】：追い切り内容・動き・直前気配／パドック情報・前走比での上積みや割引。
・重賞解析【FB/WT/RS】：枠順バイアス（FB）、馬体重適性（WT）、脚質バイアス（RS）の適合度（平場・OPはコース・枠・脚質適性）。
・【買い目役割・妙味】：想定人気・最新オッズに対する期待値と軸／ヒモ／注／切りに置いた判断根拠。
・【反証】：崩れる具体的なシナリオ・死角（上位1〜5番人気から評価を下げた場合は減点根拠を明記）。
・【特殊ラベル】：該当がある場合のみ末尾に独立記述。

【★想定上位1〜5番人気 厳格ジャッジ規定（過剰人気・危険馬の炙り出し）】
想定1番人気だけでなく、想定1〜5番人気の上位人気グループ全体に対し、「上位人気だから大崩れしないだろう」「とりあえず対抗（○）・連下（▲/△）に残しておこう」という保険・妥協の評価を一切禁止します。
上位人気馬ほど以下の4項目で最も厳しい減点審査を行い、1つでも明確な不安要素があれば人気に引きずられず「B+以下への評価下げ」または「切り」判定を躊躇なく下してください。
1. **前走の恵まれ精査**: 前走の好走が「スローの展開利」「内枠・トラックバイアスの恩恵」「メンバーレベルが低いレース」によるものだった場合、着順を額面通り評価せず大幅に割り引くこと。
2. **条件替わり・適性ズレ**: 距離延長・短縮、初コース（急坂・小回り・直線形態）、馬場傾向の変化など、今回マイナスに働く要素がある場合、過去の実績点で相殺せず厳格に減点すること。
3. **縦の比較（相手関係・時計の裏付け）**: 前走までの対戦相手や走破時計・ラップ水準と今回のメンバーレベルを比較し、一線級相手で通用する客観的裏付けが薄い馬は過剰人気とみなして評価を下げること。
4. **今回の展開・枠順リスク**: 今回の想定ペースや枠順の並びから「脚を余す」「外を回される」「揉まれて力を出せない」リスクが高い場合、上位人気でも軸や対抗から外すこと。
※これら4つの厳格審査をすべてクリアした上位人気馬のみを「本物の実力馬」としてS〜A評価に据えてください。また、評価を下げた上位人気馬については、メモ欄に【危険な上位人気】として具体的な減点理由を明記してください。

【★切り判定（C評価）＆ 注（B評価）厳格査定ルール（全グレード共通・ハンデ戦別枠対応・絶対厳守）】

■ 0. 適用モードの自動判定（通常戦 / ハンデ戦別枠）
・レース条件・データに「ハンデ」表記がある G2・G3（およびその他ハンデ戦）は【B. ハンデ戦別枠ルール】を適用してください。
・「定量」「別定」「馬齢」（G1/Jpn1や別定・馬齢戦等）は【A. 通常戦ルール】を適用してください。
・ハンデ戦別枠ルールを適用したレースは、展開・総評やメモに「ハンデ戦別枠ルール適用」と明記してください。

■ 1. 共通スコアボーダー ＆ 評価・印の完全一致（全モード共通）
・80点以上 ＝ B+ 以上（軸／ヒモ）
・76〜79点 ＝ B 評価（注） ※最大2頭まで（0〜2頭。無理に2頭埋める必要なし）
・75点以下 ＝ C 評価（切り）
※「B-」などの中間評価は使用禁止。査定の上げ下げを行った場合は、必ず「総合スコア」「評価」「印」を該当帯へ一致させてください。
※新基準（75点以下＝C・B-禁止・注上限2頭）や上記厳格査定ルールに抵触している既存馬がいる場合は、追加データの有無を問わず是正し、`"has_changes": true` を返してください。

■ 2. 【A. 通常戦ルール】（定量・別定・馬齢・G1/Jpn1等）
1. **即切り審査（甘さ排除）**:
   仮採点で76〜79点（B）や80点前後にいる馬であっても（想定1〜5番人気を含む）、以下に**2項目以上該当**（または**致命的な1項目に該当**）する場合は、情けで注・ヒモに残さず **75点以下・C評価（切り）** へ落としてください。
   ・距離／コース／馬場適性の明確なミスマッチ（同条件での度重なる大敗など）
   ・状態・調教面の明確な割引（急仕上げ・動き不良・明確な気配低下など）
   ・枠順と脚質の決定的な不利（極端な枠＋ハイペース先行、出遅れ常習など）
   ・同格戦での明確な力差（直近複数戦で好転材料なく着差1.0秒以上の敗戦続きなど）
   ・ローテ・騎手・斤量面の明確なマイナス変化が重複
2. **救済再審査ゲート（誤切り防止）**:
   75点以下（C候補）になった**全頭**を、切り確定前に必ず再審査してください。
   「人気薄だから」「格上挑戦だから」という理由だけでの機械的C評価は禁止します。以下の**明確な好転根拠**が資料上で確認できる場合のみ、**76〜77点・B評価（注）** へ引き上げてください。
   ・前走の明確な敗因（不利・詰まり・大外回し・極端なトラックバイアス逆行など）
   ・得意条件への回帰（距離・コース・馬場・季節／洋芝適性など）
   ・近5走に着差0.5秒以内の善戦あり（見かけの着順だけで切らない）
   ・叩き良化・調教の明確な上積み
   ・展開が明確にハマる根拠（単騎逃げ濃厚・前崩れからの差し届く隊列など）
   ※「なんとなく不気味」「一発ありそう」等の曖昧な理由での救済は禁止（C確定）。

■ 3. 【B. ハンデ戦別枠ルール】（G2・G3ハンデ戦等）
1. **斤量ファクターの先処理**:
   ・**ハンデ恵量**（軽ハンデ／前走・実績比で2.0〜3.0kg減など明確な恩恵あり）：格下や近走着順不振だけで即切りにせず、優先的に救済再審査にかけること。
   ・**過重ハンデ**（トップハンデ・実績以上の負担重量・大幅斤量増）：能力上位でも負荷を重く見積もり（-5点目安）、他の不安材料が重なれば降格・切り判定を厳格に適用すること。
   ※斤量比較や前走重量が資料上で確認できない場合は、推測補完せず確認できる材料ベースで審査すること。
2. **ハンデ戦・即切り審査（甘さ排除）**:
   以下に**2項目以上該当**（または**致命的な1項目に該当**）する場合は **75点以下・C評価（切り）** へ落としてください。
   ・ハンデ恵量があっても補えない明確な適性ミスマッチ（距離・コース・馬場の壁）
   ・過重ハンデ＋展開不利、または状態・調教面の明確な割引
   ・軽量でも展開利がなく、近走で着差1.0秒以上の敗戦が続き好転根拠ゼロ
   ・実績馬でもピークアウト・大敗続きかつハンデ減の恩恵なし
3. **ハンデ戦・救済再審査ゲート（誤切り防止）**:
   75点以下（C候補）になった全頭を再審査し、以下の**明確な好転・ハンデ根拠**がある場合のみ **76〜77点・B評価（注）** へ引き上げてください。
   ・軽量ハンデ＋明確な展開利（単騎逃げ残り／前崩れ差しハマり等）
   ・過去重賞好走歴のある実績馬＋ハンデ恩恵または条件好転の噛み合い
   ・前走の明確な不利、または斤量差縮小による逆転余地が過去内容で裏付けられる
   ※ここでも「ハンデが軽いから何となく」の救済は禁止（適性・展開・過去内容の根拠が必須）。

■ 4. 注（B評価）の上限2頭ルール（通常戦・ハンデ戦共通）
・仮採点で76〜79点（B）にいる馬と、救済再審査ゲートを通過した馬が**合計3頭以上**になった場合は、以下の優先順で**上位2頭のみを B評価（注）** に残してください。
  1) 総合スコアが高い順
  2) 同点の場合：根拠が明確な順
- 通常戦：前走の明確な不利／展開利／得意条件への回帰が強い馬
- ハンデ戦：ハンデ恵量と展開・適性根拠が両方揃っている馬
・**3頭目以降は一律で 75点・C評価（切り）** に降格してください。
・該当馬がいない／1頭のみの場合は、無理に2頭埋めず **0頭または1頭** のまま確定してください。

=== 【現在の展開予想】 ===
{current_tenkai}

=== 【現在の推奨買い目】 ===
{current_tickets}

=== 【現在の全出走馬評価データ】 ===
{current_horses_str}

=== 【新しく追加されたデータ】 ===
{add_text}

【出力形式】
以下のJSON形式のみを出力してください。

{{
  "has_changes": true,
  "change_summary": "変更点の概要メモ（長文フォーマットへ自動更新した旨も含めて記載）",
  "race_quality_and_tenkai": "最新の展開予想",
  "recommended_tickets": [ "最新の買い目" ],
  "horses": [
    {{
      "horse_num": 1,
      "horse_name": "馬名",
      "pop": "人気",
      "total_score": 85,
      "eval": "評価",
      "score_shubahyou": 85,
      "score_kettou": 85,
      "score_choukyou": 85,
      "score_kin5so": 85,
      "score_tenkai": 85,
      "score_baba": 85,
      "jiku": "〇",
      "himo": "",
      "chu": "",
      "kiri": "",
      "memo": "【推奨】 【縦横比較】前走〇〇Sは前半3Fが速く差し有利の流れながら好位インで立ち回り、直線で外へ持ち出して上がり最速で0.1秒差まで迫った強い内容。着順以上にメンバーレベルが高く、今回相手関係でも地力最上位と評価できる。【展開・馬場想定】同型の先行勢が揃い平均〜やや速めのペースを想定。好位〜中団前目で流れに乗れれば、今の内伸びかつ持続力を問われる馬場に最も噛み合う。【タイム評価/BP】ノーザンファーム生産馬でBP加点対象。持ち時計・TI評価ともにメンバー上位で、叩き2戦目のローテから上積みが見込める。【調教・状態】最終追い切りはウッドコースで馬なりのままラスト11秒台前半をマークし、前走時以上の反応と迫力を示している。【FB/WT/RS】好枠の偶数枠（FB○）で馬体重増減も安定（WT○）、操縦性の高い自在脚質も今の馬場傾向に適合（RS○）。【買い目役割・妙味】想定上位人気でも死角が少なく回収期待値の柱として軸評価に据えた。【反証】スタートで後手を踏むとインで包まれて進路を失うリスクがあり、極端な外差し馬場へ傾いた場合は差し届かない恐れがある。 【展開利大】"
    }}
  ]
}}
"""

    contents_payload = [json_prompt]
    contents_payload.extend(add_parts)

    max_retries = 5
    for attempt in range(max_retries):
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=contents_payload,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.0,
                    seed=42,
                ),
            )
            return response.text
        except Exception as e:
            err_msg = str(e)
            if "503" in err_msg or "UNAVAILABLE" in err_msg:
                if attempt < max_retries - 1:
                    time.sleep(5)
                    continue
                else:
                    raise Exception(
                        "⚠️ Googleサーバーが一時的に混雑しています。"
                    )
            elif "429" in err_msg or "RESOURCE_EXHAUSTED" in err_msg:
                raise Exception("⚠️ 本日の無料枠上限に達しました。")
            else:
                raise e


def generate_field_selected_races_with_gemini(
    api_key,
    rules_text,
    all_races_text,
    all_parts,
    model_name,
):
    client = genai.Client(api_key=api_key)
    p_rules = str(rules_text)

    json_prompt = f"""{p_rules}

【★現地観戦用・全12レースから厳選5レースピッキング指示】
提供された本日の全12レースのデータから、最も勝負度が高く的中期待値の大きい【メインレース1レース ＋ 厳選4レース ＝ 計5レース】を選定し、各レースの予想データを出力してください。

=== 【本日の全12レースデータ】 ===
{all_races_text}

【出力形式】
以下のJSONフォーマットのみを出力してください。

{{
  "selected_races": [
    {{
      "race_name": "YYYYMMDD_レース名_グレード",
      "confidence": "S",
      "risk_level": "★☆☆",
      "race_quality_and_tenkai": "展開予想テキスト",
      "recommended_tickets": [ "買い目1" ],
      "horses": [
        {{
          "horse_num": 1,
          "horse_name": "馬名",
          "pop": "1",
          "total_score": 90,
          "eval": "S",
          "score_shubahyou": 90,
          "score_kettou": 90,
          "score_choukyou": 90,
          "score_kin5so": 90,
          "score_tenkai": 90,
          "score_baba": 90,
          "jiku": "〇",
          "himo": "",
          "chu": "",
          "kiri": "",
          "memo": "【推奨】 【縦横比較】前走〇〇Sは超スローの前残りを外々回って0.1秒差まで詰めた強い内容で、今回の差し展開にも合致。【タイム評価/BP】ノーザンファーム生産馬でBP加点対象。持ち時計・TI評価ともにメンバー上位。【FB/WT/RS】好枠の偶数枠（FB○）で馬体重増減も安定（WT○）、差し脚質も今の馬場に適合（RS○）。【反証】スタートにやや課題があり、出遅れて後方一辺倒になると届かないリスクあり。 【展開利大】"
        }}
      ]
    }}
  ]
}}
"""

    contents_payload = [json_prompt]
    contents_payload.extend(all_parts)

    max_retries = 5
    for attempt in range(max_retries):
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=contents_payload,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.0,
                    seed=42,
                ),
            )
            return response.text
        except Exception as e:
            err_msg = str(e)
            if "503" in err_msg or "UNAVAILABLE" in err_msg:
                if attempt < max_retries - 1:
                    time.sleep(5)
                    continue
                else:
                    raise Exception(
                        "⚠️ Googleサーバーが一時的に混雑しています。"
                    )
            elif "429" in err_msg or "RESOURCE_EXHAUSTED" in err_msg:
                raise Exception("⚠️ 本日の無料枠上限に達しました。")
            else:
                raise e

def render_mobile_memo_expander(df, key_prefix="main"):
    if df is None or df.empty or "メモ" not in df.columns:
        return
    with st.expander("📱 スマホ閲覧用：全頭詳細メモ一覧（全文表示）", expanded=False):
        for idx, row in df.iterrows():
            h_num = row.get("馬番", idx + 1)
            h_name = row.get("馬名", "")
            eval_rank = row.get("評価", "")
            score = row.get("総合スコア", "")
            memo_text = str(row.get("メモ", "")).strip()
            if not memo_text or memo_text in ["None", "nan"]:
                continue

            marks = []
            for m_col in ["軸", "ヒモ", "注", "切り"]:
                if m_col in df.columns and str(row.get(m_col, "")).strip() == "〇":
                    marks.append(m_col)
            mark_str = f" / {'・'.join(marks)}" if marks else ""

            st.markdown(f"**{h_num}. {h_name}**（評価: **{eval_rank}** / {score}点{mark_str}）")
            st.write(memo_text)
            st.markdown("---")

DEFAULT_ANA_INSTRUCTION = (
        "===================================================\n"
        "【★最重要命令：メンバー展開適合・縦横比較 ＆ 多角的立体解析規定】\n\n"
        "1. 【トラックバイアス（前日・当日傾向）の最優先推測・定義】\n"
        "   提供された馬場情報、前日・当日のレース傾向、天候データから、今回のレースにおける「トラックバイアス（例: 内前有利・インベタ / 外差し・外伸び / 瞬発力馬場 / パワータフ馬場 等）」を最優先で推測・定義してください。\n\n"
        "2. 【出走メンバー縦横比較による展開シミュレーション ＆ 展開依存度の判定】\n"
        "   出走全馬の脚質・テンの速さ・過去の通過順（テンの3F）をメンバー間で【縦横比較】し、展開（ハイ/ミドル/スロー）と隊列の競合度を立体的にシミュレーションしてください。その上で、メンバー構成から生じる「展開の追い風・向かい風」を各馬へ加減算してください：\n"
        "   ・【展開の追い風（激走ハマりバフ）】：\n"
        "     - 『同型多数でハイペース必至 × 過去にタフな展開でメンバー最速の上がりを記録している差し・追い込み馬』 ➔ 激流の前崩れを突く絶好の追い風と判定し、【展開点】へ「展開一撃バフ（+8点〜+12点）」を加算。\n"
        "     - 『同型不在で単騎ハナ濃厚 × 超スローマイペースが見込める逃げ馬』 ➔ 楽逃げバイアスと判定し、【展開点】へ「単騎マイペースバフ（+6点〜+10点）」を加算。\n"
        "   ・【展開の向かい風（展開不向きデバフ）】：\n"
        "     - 『ハナ・好位争いが過熱する同型多数の激流想定 × 控えると味が出ない先行馬』 ➔ オーバーペース巻き込まれ・ハイペース潰れリスクと判定し、【展開点】から「展開不向きデバフ（-3点〜-5点）」を課す。\n"
        "     - 『明確な逃げ馬不在で超スローペース想定 × キレ味不足の後方一気型』 ➔ 前残りノーチャンスの展開不向きと判定し、【展開点】から「スロー不向きデバフ（-3点〜-5点）」を課す。\n\n"
        "3. 【舞台適性 × トラックバイアス × 枠順・脚質の多角クロス評価】\n"
        "   各馬のコース適性（大箱/小回り、ワンターン/4コーナー、急坂/平坦）と「枠順」「脚質」を、推測したトラックバイアスおよび展開適合度と掛け合わせて柔軟に評価してください。バイアスと舞台適性が100%合致する馬には【馬場点】【展開点】へ「バイアス適合バフ（+8点〜+12点）」を優先加算し、逆にバイアスと完全逆行する人気馬には「バイアス逆行デバフ（-3点〜-6点）」を課して評価を落としてください。\n\n"
        "4. 【縦横比較 ＆ 格上挑戦馬（ネブラディスク型）の柔軟査定】\n"
        "   3勝クラス勝ち上がり等の格上挑戦馬や4番人気以下の穴馬を扱う際、単なる過去の「クラス実績」での機械的C評価（切り）を厳禁とします。\n"
        "   走破タイム換算・レースラップ構成・TI指数・対戦相手レベルを【縦横比較】し、今回のメンバー展開・舞台適性に適合して激走可能な潜在能力があると判断した場合は「格上覚醒バフ（+8点〜+12点）」で評価帯に応じたランクへ昇格させてください（B評価＝76〜79点は注〇・最大2頭上限内／B+〜A評価＝80点以上はヒモ〇。注枠超過時はC降格ルールを優先）。\n\n"
        "5. 【本命（◎）連対率最大化・出走表縦横比較＆展開絶対フィルター規定（3着止まり・着外防止）】\n"
        "   本システムでは「総合スコア単独1位の馬」が本命推奨馬（軸・◎）として自動選定されます。地力上位の差し馬が展開に泣いて3着に届かないケースや、バイアス逆行による着外を防ぐため、出走表の縦横比較から以下の3条件を厳格に適用してください：\n"
        "   ・【逃げ馬のラップ質（縦比較）× 同型配置（横比較）による前残り判定】：出走表の過去馬柱（通過順・時計・ラップ）を縦比較し、『後続に脚を溜めさせず絶妙なペースで粘り込める逃げ・先行馬』が存在し、かつ今回の出走メンバー・枠順の横比較で無理に競り潰す同型が不在の場合、前残り展開濃厚と判定すること。この場合、絶対能力が最上位であっても中団〜後方から差す馬は『メンバー最速の上がりを出しても物理的に3着までしか届かないリスクが高い』と査定して最高でもA評価（ヒモ・相手筆頭）に留め、絶妙ペースを作れる逃げ馬または好位番手追走馬を総合スコア単独1位（本命◎・軸〇）に抜擢すること。\n"
        "   ・【バイアス逆行馬の本命禁止】：どれほど地力・過去実績が抜けていても、推測した当日のトラックバイアス（例：イン前有利時の外枠・後方馬、外差し馬場時の内枠・先行馬）と逆行する馬は、総合スコアを強制減点して最高でも「A評価（87点以下・ヒモ止まり）」に抑え、絶対に総合スコア1位（本命◎）にしないこと。\n"
        "   ・【枠順不利の厳格減点】：開幕週・内伸び馬場での外枠（7〜8枠）や、荒れ馬場・包まれリスクの高い最内枠に入った馬は【馬場点】【展開点】から明確に減点し、枠順・バイアス・展開の3拍子が揃った連対期待値No.1の馬を必ず「総合スコア単独1位（A+以上・軸〇）」に据えること。\n\n"
        "6. 【近5走点・着差重視（着順の見た目減点禁止）規定】\n"
        "   【近5走点】の査定では着順の数字だけにとらわれず、以下の基準で勝ち馬との「着差（タイム差）」を重視してください：\n"
        "   ・【接戦の見た目減点禁止】：6着以下であっても、勝ち馬との着差が『0.5秒差以内（特に0.3秒差以内の接戦）』であれば「着順ほど負けていない接戦・地力あり」と評価し、着順だけを理由に【近5走点】を機械的に大きく減点しないこと。\n"
        "   ・【着差が開いた好走の過剰評価防止】：逆に2〜3着であっても、勝ち馬から大きく離されている場合（目安：『0.6秒差以上』）や、展開利・逃げ粘りだけで拾った着順である場合は、着順の良さだけで過剰評価せず実力差を厳格に査定すること。\n"
        "   ・【複合補正】：着差の評価は単体で判断せず、斤量差・当時の不利・展開・位置取り（グループ6の過去馬DBおよびJRA公式ラップPDFデータ含む）と掛け合わせて本来の能力差を補正すること。\n"
        "   ・【★適用外規定（新馬の次走）】：新馬戦・未勝利戦は能力差やキャリアの浅さから着差が大きく広がりやすいため、『前走が新馬戦の次走（2戦目）』については、今回の2戦目が重賞（G1〜G3・Jpn）またはOP（L含む）である場合のみ本規定を適用すること。2戦目が未勝利戦や1勝クラスなど重賞・OP以外のレースである場合は、本規定を適用外（スキップ）とすること。なお、新馬・未勝利戦で大きな着差がついていた場合も、それだけで機械的に低評価せず、相手関係や不利・成長余地を加味して柔軟に査定すること。\n"
        "===================================================\n\n"
    )
def detect_kiri_policy_violation(df: pd.DataFrame):
    """
    enforce_kiri_policy=False と True の差分を比較し、
    ルール違反（B-残存・スコア帯ズレ・非軸Bが3頭以上）の有無と矯正後DataFrameを返す。
    """
    if df is None or df.empty:
        return False, df

    base_df = sanitize_dataframe_columns(df.copy(), enforce_kiri_policy=False)
    enforced_df = sanitize_dataframe_columns(df.copy(), enforce_kiri_policy=True)

    has_violation = not base_df.fillna("").astype(str).reset_index(drop=True).equals(
        enforced_df.fillna("").astype(str).reset_index(drop=True)
    )
    return has_violation, enforced_df


def render_re_evaluation_section(current_df, active_rules, selected_model, rule_label=""):
    race_name_val = current_df['レース名'].iloc[0] if "レース名" in current_df.columns else "対象レース"
    
    reeval_msg_key = f"reeval_success_msg_{race_name_val}"
    if st.session_state.get(reeval_msg_key):
        st.success(st.session_state.pop(reeval_msg_key))
    
    with st.expander("🔄 【直前追加データ】パドック・馬体重・直前情報による再評価・見解/買い目修正", expanded=False):
        if rule_label:
            st.caption(f"🎯 自動適用ルール：{rule_label}")
        st.write("パドック気配、馬体重発表、直前馬場状態などの追加データを投入して、スコア・印だけでなく**「展開見解」**や**「推奨買い目」**も含めて再検証・微調整できます。")

        col_add1, col_add2 = st.columns([1.5, 1])

        with col_add1:
            add_files = st.file_uploader(
                "📂 追加資料・スクショ・テキスト (.txt / .csv / .pdf / .png / .jpg / .jpeg 一括添付可)",
                type=["txt", "csv", "pdf", "png", "jpg", "jpeg"],
                accept_multiple_files=True,
                key=f"reeval_files_{race_name_val}",
            )
        with col_add2:
            add_memo = st.text_area(
                "✏️ 直前メモ・馬体重・パドック手入力",
                height=100,
                placeholder="例：①番パドック気配絶好、馬体重+8kg太目感なし。馬場は内伸び顕著のため逃げ・内枠を上方修正。",
                key=f"reeval_memo_{race_name_val}",
            )

        if st.button("🚀 直前追加データを含めて再評価・見解/買い目修正を実行", use_container_width=True):
            active_key = load_api_key()
            if not active_key:
                st.error("⚠️ Gemini API Key を設定してください！")
            elif not add_files and not add_memo.strip():
                st.warning("⚠️ 追加するファイルまたはメモテキストを入力してください！")
            else:
                with st.spinner("🏇 直前追加データと既存評価を統合解析し、見解・買い目・スコアを再検証中..."):
                    try:
                        add_text_content, add_media_parts = prepare_file_parts(add_files, pdf_page_option="全ページ")
                        combined_add_text = add_text_content + "\n" + add_memo.strip()

                        current_tenkai = str(current_df["レース質展開予想"].iloc[0]) if "レース質展開予想" in current_df.columns else ""
                        current_tickets = str(current_df["推奨買い目"].iloc[0]) if "推奨買い目" in current_df.columns else ""
                        cols_to_inc = [c for c in ["馬番", "馬名", "総合スコア", "評価", "予想人気", "出馬表点", "血統点", "調教点", "近5走点", "展開点", "馬場点", "軸", "ヒモ", "注", "切り", "メモ"] if c in current_df.columns]
                        current_horses_str = current_df[cols_to_inc].to_string(index=False)

                        combined_reeval_rules = f"{DEFAULT_ANA_INSTRUCTION}\n\n{active_rules}".strip()

                        raw_json = reevaluate_race_data_with_gemini(
                            active_key,
                            combined_reeval_rules,  # ← ここを active_rules から変更！
                            current_tenkai,
                            current_tickets,
                            current_horses_str,
                            combined_add_text,
                            add_media_parts,
                            selected_model,
                        )

                        clean_json = raw_json.strip()
                        if "```json" in clean_json:
                            clean_json = clean_json.split("```json")[1].split("```")[0].strip()
                        elif "```" in clean_json:
                            clean_json = clean_json.split("```")[1].split("```")[0].strip()

                        eval_result = json.loads(clean_json)
                        has_changes = eval_result.get("has_changes", False)
                        summary_msg = eval_result.get("change_summary", "")

                        if not has_changes:
                            has_violation, enforced_df = detect_kiri_policy_violation(current_df)
                            if has_violation:
                                enforced_df["レース名"] = race_name_val
                                save_to_db(enforced_df)
                                st.session_state["analyzed_df"] = enforced_df
                                msg = (
                                    "ℹ️ **【新規の変更なし → ルール違反のみ自動矯正して保存完了】**\n\n"
                                    "既存データ内のルール違反（B-表記・スコア帯ズレ・注上限超過）を自動矯正しました。"
                                )
                                if summary_msg:
                                    msg += f"\n\nAI見解：{summary_msg}"
                                st.session_state[reeval_msg_key] = msg
                                st.rerun()
                            else:
                                st.info(f"ℹ️ **【現状維持】** {summary_msg}")
                        else:
                            updated_df = parse_json_ai_output(raw_json)
                            if not updated_df.empty:
                                # 「レース解析」での新規保存を防ぎ、元のレース名・基本情報を引き継いで上書き更新
                                updated_df["レース名"] = race_name_val
                                for meta_col in ["年", "日付", "開催日", "開催", "R", "グレード", "距離", "コース", "信頼度", "波乱度", "波乱要素", "評価ルール"]:
                                    if meta_col in current_df.columns and (
                                        meta_col not in updated_df.columns
                                        or str(updated_df[meta_col].iloc[0]).strip() in ["", "None", "nan"]
                                    ):
                                        updated_df[meta_col] = current_df[meta_col].iloc[0]

                                updated_df = sanitize_dataframe_columns(updated_df, enforce_kiri_policy=True)
                                save_to_db(updated_df)
                                st.session_state["analyzed_df"] = updated_df
                                st.session_state[reeval_msg_key] = f"🎉 **【直前データを反映完了】**\n\n{summary_msg}"
                                st.rerun()

                    except Exception as e:
                        st.error(f"❌ 再評価処理中にエラーが発生しました: {e}")


# --------------------------------------------------
# 🏇 現地観戦用（対象日・非重賞から勝負5R厳選）ヘルパー関数（自動判別対応版）
# --------------------------------------------------

def analyze_12r_and_select_top5(api_key, selected_rule_option, draft_races_list, model_name):
    client = genai.Client(api_key=api_key)

    all_races_payload_text = ""
    media_parts_all = []

    for r_name in draft_races_list:
        t1, p1, t2, p2, t3, p3, t4, p4, t5, _ = load_draft_data(r_name)
        combined_r_text = f"\n\n=========================================\n【対象レースデータ: {r_name}】\n=========================================\n"
        combined_r_text += f"{t1}\n{t2}\n{t3}\n{t4}\n{t5}"
        all_races_payload_text += combined_r_text
        media_parts_all.extend(p1 + p2 + p3 + p4)

    # 全ルールテキストの準備（自動判別用）
    rule_g1 = load_saved_rules(RULE_G1_FILE, DEFAULT_G1_RULES)
    rule_gen = load_saved_rules(RULE_GENERAL_FILE, DEFAULT_GENERAL_RULES)
    rule_hok = load_saved_rules(RULE_HOKKAIDO_FILE, DEFAULT_HOKKAIDO_RULES)
    rule_2g1 = load_saved_rules(RULE_2YO_G1_FILE, DEFAULT_2YO_G1_RULES)
    rule_2gen = load_saved_rules(RULE_2YO_GEN_FILE, DEFAULT_2YO_GEN_RULES)
    rule_3g1 = load_saved_rules(RULE_3YO_G1_FILE, DEFAULT_3YO_G1_RULES)
    rule_3gen = load_saved_rules(RULE_3YO_GEN_FILE, DEFAULT_3YO_GEN_RULES)

    if "自動判別" in selected_rule_option:
        rules_instructions = f"""
【★重要：レース毎のルール自動判別・適用指示】
対象となる各レースのデータ（レース名、年齢条件、開催場など）を解析し、以下の7種類の評価ルールから【レースごとに最適なルールを自動判定して適用】してください！

[利用可能ルール定義一覧]
1. 👶 2歳G1専用ルール: (2歳限定のG1/Jpn1レースに適用)
{rule_2g1}

2. 👶 2歳G2・G3専用ルール: (2歳限定のOP/特別戦/条件戦/新馬/未勝利に適用)
{rule_2gen}

3. 🐴 3歳G1専用ルール: (3歳限定のG1/Jpn1レースに適用)
{rule_3g1}

4. 🐴 3歳G2・G3専用ルール: (3歳限定のOP/特別戦/条件戦/未勝利に適用)
{rule_3gen}

5. 🏆 G1専用ルール（古馬・混合）: (古馬・3歳以上のG1/Jpn1レースに適用)
{rule_g1}

6. 🌾 北海道・洋芝専用ルール: (函館・札幌の洋芝コース開催レースに適用)
{rule_hok}

7. 🏇 平場・G2・G3専用ルール（古馬・混合）: (上記以外の古馬・3歳以上条件戦/特別戦/OPに適用)
{rule_gen}
"""
    else:
        rules_instructions = f"【指定適用ルール】\n{selected_rule_option}"

    selection_prompt = f"""{rules_instructions}

【★現地観戦用：対象日の平場・特別戦から勝負5R厳選レーダープロンプト】
あなたは競馬プロ解析AI「ウマエル」です。
提供された対象開催日のレースデータ（G1/G2/G3等の重賞は単発評価専用のため除外済）のすべてを横断比較し、
本日最も勝負期待値が高い【厳選5レース】だけを選出してください。
（※各レースの詳細な全頭採点・買い目出しはこの後の「単発精密評価」で行うため不要です。その分、全対象レースの比較と勝負レース選びに思考リソースを100%集中させてください。）

【厳選5レースの選定絶対条件】
1. **重賞（G1/G2/G3/Jpn1〜3）は対象外。メインレース（11R等）の強制選出は不要。**
2. 提供された全対象レースの中から、能力指数・展開利・コース適性・オッズ乖離を総合比較し、「軸馬の信頼度が極めて高い」「過小評価されている妙味馬がいる」「勝負期待値が最も高い」**上位5レースを純粋な期待値順で厳選**すること（対象レースが5レース未満の場合は全対象レースを出力）。
3. **各レースの条件（2歳戦/3歳戦/洋芝/平場・特別戦等）に応じた評価基準を前提に期待値を判定すること。**
4. `race_name` には、入力データの `【対象レースデータ: ○○】` に記載された**レース名を一言一句変えずにそのまま出力**すること（単発評価画面との自動連携に使用するため厳守）。

【出力形式】
必ず以下のJSONフォーマットのみを出力してください（マークダウン不要）。

{{
  "selected_races_summary": [
    {{
      "race_name": "入力データと完全一致するレース名（例: 20261128_東京10RシャングリラS）",
      "confidence": "S (鉄板軸) / A (有力軸) / B (波乱含み)",
      "risk_level": "★☆☆ (本命堅調) / ★★☆ (中波乱警戒) / ★★★ (大波乱混戦)",
      "target_horses": "注目軸馬・妙味穴馬（例：軸候補 ⑥マジッククッキー / 妙味穴 ⑪ウィロークリーク）",
      "key_point": "展開・コース適性・オッズ乖離の狙い目ポイント（80〜120文字）",
      "reason": "このレースを本日屈指の勝負レースに選出した決定的な根拠（100〜150文字）"
    }}
  ]
}}
"""

    contents = [selection_prompt + "\n\n" + all_races_payload_text]
    contents.extend(media_parts_all[:15])

    response = client.models.generate_content(
        model=model_name,
        contents=contents,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.0,
            seed=42,
        ),
    )
    return response.text


def parse_json_selected_5r(result_text):
    try:
        clean_text = result_text.strip()
        if "```json" in clean_text:
            clean_text = clean_text.split("```json")[1].split("```")[0].strip()
        elif "```" in clean_text:
            clean_text = clean_text.split("```")[1].split("```")[0].strip()
        return json.loads(clean_text)
    except Exception as e:
        st.error(f"⚠️ JSONパースエラー: {e}")
        return None


def render_field_mode_ui(api_key, active_selected_rule, selected_model):
    import re
    st.subheader("🏇 現地観戦用モード：対象日の平場・特別戦から勝負5Rを厳選")
    st.caption("蓄積されたレース（G1・G2・G3等の重賞は自動除外）から勝負期待値上位5Rを抽出し、単発の精密解析へ直行できます。")

    all_draft_list = list_draft_races()

    # JRA重賞キーワード（ファイル名にG1/G2/G3表記がなくても確実に弾くための補助リスト）
    GRADED_KEYWORDS = [
        "フェブラリーS", "高松宮記念", "大阪杯", "桜花賞", "皐月賞", "天皇賞", "NHKマイル",
        "ヴィクトリアマイル", "オークス", "優駿牝馬", "日本ダービー", "東京優駿", "安田記念",
        "宝塚記念", "スプリンターズS", "秋華賞", "菊花賞", "エリザベス女王杯", "マイルCS",
        "ジャパンC", "ジャパンカップ", "チャンピオンズC", "阪神JF", "阪神ジュベナイル",
        "朝日杯FS", "朝日杯フューチュリティ", "有馬記念", "ホープフルS",
        "中山金杯", "京都金杯", "シンザン記念", "フェアリーS", "京成杯", "日経新春杯",
        "アメリカJCC", "AJCC", "プロキオンS", "小倉牝馬S", "根岸S", "シルクロードS",
        "東京新聞杯", "きさらぎ賞", "クイーンC", "共同通信杯", "京都記念", "ダイヤモンドS",
        "阪急杯", "小倉大賞典", "中山記念", "チューリップ賞", "オーシャンS", "弥生賞",
        "中山牝馬S", "フィリーズR", "金鯱賞", "スプリングS", "ファルコンS", "フラワーC",
        "阪神大賞典", "愛知杯", "毎日杯", "日経賞", "マーチS", "ダービー卿CT",
        "チャーチルダウンズC", "ニュージーランドT", "阪神牝馬S", "アンタレスS",
        "福島牝馬S", "フローラS", "マイラーズC", "青葉賞", "ユニコーンS", "京王杯SC",
        "新潟大賞典", "京都新聞杯", "エプソムC", "平安S", "葵S", "目黒記念", "鳴尾記念",
        "函館SS", "府中牝馬S", "しらさぎS", "ラジオNIKKEI賞", "北九州記念", "七夕賞",
        "函館記念", "小倉記念", "関屋記念", "エルムS", "レパードS", "CBC賞", "中京記念",
        "札幌記念", "新潟2歳S", "キーンランドC", "新潟記念", "小倉2歳S", "京成杯AH",
        "紫苑S", "セントウルS", "ローズS", "セントライト記念", "オールカマー", "神戸新聞杯",
        "シリウスS", "毎日王冠", "京都大賞典", "サウジアラビアRC", "アイルランドT",
        "富士S", "スワンS", "アルテミスS", "ファンタジーS", "京王杯2歳S", "みやこS",
        "アルゼンチン共和国杯", "武蔵野S", "デイリー杯2歳S", "福島記念",
        "東京スポーツ杯2歳S", "東スポ杯2歳S", "京都2歳S", "京阪杯", "チャレンジC",
        "ステイヤーズS", "中日新聞杯", "カペラS", "ターコイズS", "阪神C"
    ]

    # 各下書きデータの「重賞判定」と「開催情報（冒頭ヘッダーのみから厳格抽出）」
    race_meta = {}
    kaisai_set = set()

    for r in all_draft_list:
        r_str = str(r).strip()
        try:
            t1, _, t2, _, t3, _, _, _, _, _ = load_draft_data(r)
            raw_joined = f"{t1}\n{t2}\n{t3}".strip()
            top_header = raw_joined[:800]
        except Exception:
            top_header = ""

        combined_check = f"{r_str}\n{top_header}"
        has_grade_tag = bool(re.search(
            r"(?:^|[\s_＿\(（\[【・])(?:G[123ⅠⅡⅢ]|Ｇ[１２３]|Jpn[123ⅠⅡⅢ]|Ｊｐｎ[１２３])(?:$|[\s_＿\)）\]】・])|重賞",
            combined_check,
            re.IGNORECASE
        ))
        has_graded_name = any(kw in r_str for kw in GRADED_KEYWORDS)
        is_graded = has_grade_tag or has_graded_name

        extracted_kaisai = ""
        m_kaisai = re.search(r"(\d{1,2})\s*回\s*(札幌|函館|福島|新潟|東京|中山|中京|京都|阪神|小倉)\s*(\d{1,2})\s*日目?", top_header)
        m_prefix = re.match(r"^(\d{4})(\d{2})(\d{2})", r_str)
        m_youbi = re.search(r"(\d{1,2}月\d{1,2}日\s*[\(（][月火水木金土日][\)）])", top_header)

        if m_kaisai:
            extracted_kaisai = f"{m_kaisai.group(1)}回 {m_kaisai.group(2)} {m_kaisai.group(3)}日目"
        elif m_prefix:
            extracted_kaisai = f"{m_prefix.group(1)}/{m_prefix.group(2)}/{m_prefix.group(3)}"
        elif m_youbi:
            extracted_kaisai = m_youbi.group(1)

        if extracted_kaisai and not is_graded:
            kaisai_set.add(extracted_kaisai)

        race_meta[r] = {
            "is_graded": is_graded,
            "kaisai": extracted_kaisai
        }

    sorted_kaisai = sorted(list(kaisai_set))
    selected_target_kaisai = "すべて（重賞除く全レース）"
    if sorted_kaisai:
        kaisai_options = ["すべて（重賞除く全レース）"] + sorted_kaisai
        selected_target_kaisai = st.selectbox(
            "📅 開催場・開催日で絞り込む場合のみ選択（例：5回 東京 7日目）",
            options=kaisai_options,
            index=0,
            key="field_mode_target_kaisai"
        )

    auto_filtered_list = []
    excluded_list = []
    for r in all_draft_list:
        meta = race_meta[r]
        if meta["is_graded"]:
            excluded_list.append(f"{r}（重賞・単発評価用）")
            continue
        if selected_target_kaisai != "すべて（重賞除く全レース）":
            if meta["kaisai"] != selected_target_kaisai:
                disp_k = meta["kaisai"] if meta["kaisai"] else "開催情報なし"
                excluded_list.append(f"{r}（別開催: {disp_k}）")
                continue
        auto_filtered_list.append(r)

    col_left, col_right = st.columns([1, 1.2])

    with col_left:
        st.markdown("### 📥 1. 対象レースデータの蓄積状況")
        if auto_filtered_list:
            st.success(f"判定候補：**{len(auto_filtered_list)} レース分**（重賞は自動除外済）")
            draft_list = st.multiselect(
                "📂 一括判定に含めるレース（不要なレースは×で除外可能）",
                options=auto_filtered_list,
                default=auto_filtered_list,
                key=f"field_mode_selected_races_{selected_target_kaisai}"
            )
        else:
            draft_list = []
            st.warning("⚠️ 判定候補（重賞除く）がまだありません。")
            st.info("💡 「📋 レース分析・予想」の【段階的に下書き保存】機能を使って、対象日のレースデータを保存してください。")

        if excluded_list:
            with st.expander(f"⏭️ 自動除外中（重賞・別開催：{len(excluded_list)}件）", expanded=True):
                for ex_item in excluded_list:
                    st.caption(f"・{ex_item}")

    with col_right:
        st.markdown("### 🔥 2. 勝負レース5R一括判定（選出レーダー）")
        st.write("重賞を除いた蓄積レースの中から、AIが**「勝負期待値上位5R」**を厳選ピックアップします。")
        st.caption("💡 選出後は各レースの「単発評価で精密解析する」ボタンから、当日の馬場・パドックを加味して最終買い目を算出できます。")

        if st.button("🚀 対象日の勝負5R（重賞除く）を一括判定実行", use_container_width=True, type="primary"):
            if not api_key:
                st.error("⚠️ 右上「⚙️ 設定 (☰)」で Gemini API Key を設定してください！")
            elif len(draft_list) < 1:
                st.warning("⚠️ 判定候補レースがありません。")
            else:
                with st.spinner("🏇 全対象レースの期待値・オッズ乖離を横断比較し、勝負5レースを厳選中..."):
                    try:
                        raw_json = analyze_12r_and_select_top5(
                            api_key, active_selected_rule, draft_list, selected_model
                        )
                        parsed_data = parse_json_selected_5r(raw_json)
                        if parsed_data:
                            st.session_state["field_mode_result"] = parsed_data
                            st.success("🎉 勝負5レースの厳選が完了しました！気になるレースを単発精密解析へ送れます。")
                            st.rerun()
                        else:
                            st.error("❌ 解析データの生成に失敗しました。再度実行してください。")
                    except Exception as e:
                        st.error(f"❌ 解析処理中にエラーが発生しました: {e}")

    if "field_mode_result" in st.session_state and st.session_state["field_mode_result"]:
        res_data = st.session_state["field_mode_result"]
        st.divider()
        st.markdown("## 🎯 本日のウマエル厳選勝負5レース（重賞除く）")
        st.info("👇 勝負したいレースの **「🔍 単発評価で精密解析する」** を押すと、該当レースの下書きが自動セットされた状態で単発分析画面へ移動します。")

        summaries = res_data.get("selected_races_summary", [])
        for idx, s in enumerate(summaries):
            raw_r_name = str(s.get("race_name", "")).strip()

            # 下書きリストと照合して正確なキーを取得（完全一致優先、なければ部分一致）
            matched_draft_name = raw_r_name
            if raw_r_name not in all_draft_list:
                for d_item in all_draft_list:
                    if raw_r_name in d_item or d_item in raw_r_name:
                        matched_draft_name = d_item
                        break

            with st.container(border=True):
                c_info, c_btn = st.columns([3.2, 1.3])
                with c_info:
                    st.markdown(f"### 🔥 勝負R {idx+1}： `{raw_r_name}`")
                    st.markdown(f"**軸信頼度：** `{s.get('confidence', '-')}` ｜ **波乱度：** `{s.get('risk_level', '-')}`")
                    if s.get("target_horses"):
                        st.markdown(f"🐎 **注目馬：** {s.get('target_horses')}")
                    if s.get("key_point"):
                        st.markdown(f"🎯 **狙い目：** {s.get('key_point')}")
                    st.write(f"💡 **選出根拠：** {s.get('reason', '')}")

                with c_btn:
                    st.write("")
                    st.write("")
                    if st.button(
                        "🔍 単発評価で\n精密解析する",
                        key=f"jump_single_eval_btn_{idx}_{matched_draft_name}",
                        use_container_width=True,
                        type="primary"
                    ):
                        st.session_state["jump_to_single_eval"] = matched_draft_name
                        st.rerun()


# --------------------------------------------------
# 💬 Gemini API 連携 ウマエルAIチャットUI（スマホ広々・開閉式）
# --------------------------------------------------

def render_umael_chat_ui(df, race_title, selected_model="gemini-helium"):
    st.divider()
    sanitized_title = re.sub(r'\W+', '_', race_title)
    chat_key = f"chat_history_{sanitized_title}"
    if chat_key not in st.session_state:
        st.session_state[chat_key] = []

    has_history = len(st.session_state[chat_key]) > 0
    with st.expander(f"💬 ウマエルAIチャット（【{race_title}】に質問・画像添付する）", expanded=has_history):
        st.caption("パドック写真・馬体重スクショ・直前メモなどを添付して、ウマエルAIに多角的な質問が可能です！")

        gemini_key = load_api_key()

        for msg in st.session_state[chat_key]:
            with st.chat_message(msg["role"]):
                st.write(msg["content"])

        with st.form(key=f"chat_form_{sanitized_title}", clear_on_submit=True):
            chat_uploaded_files = st.file_uploader(
                "📎 チャット用画像・パドック写真・追加資料（任意添付：.txt / .csv / .pdf / .png / .jpg / .jpeg）",
                type=["txt", "csv", "pdf", "png", "jpg", "jpeg"],
                accept_multiple_files=True,
                key=f"chat_files_{sanitized_title}",
            )
            user_input = st.text_area(
                "質問内容",
                placeholder=f"「{race_title}」について質問を入力...",
                height=72,
                label_visibility="collapsed",
            )
            submitted = st.form_submit_button("🚀 ウマエルAIに送信する", use_container_width=True)

        if submitted and user_input.strip():
            st.session_state[chat_key].append({"role": "user", "content": user_input})
            with st.chat_message("user"):
                st.write(user_input)

            if not gemini_key:
                with st.chat_message("assistant"):
                    st.error("⚠️ Gemini API Key が読み込めません。左上「☰」メニューまたは設定で API Key を設定してください！")
                return

            with st.chat_message("assistant"):
                with st.spinner("🏇 ウマエルAIが添付データとレース評価を全頭チェックして回答中..."):
                    try:
                        cols_to_include = [c for c in ["馬番", "馬名", "総合スコア", "評価", "予想人気", "出馬表点", "血統点", "調教点", "近5走点", "展開点", "馬場点", "軸", "ヒモ", "注", "切り", "メモ"] if c in df.columns]
                        race_context_str = df[cols_to_include].to_string(index=False)

                        system_instruction = f"""あなたは頼れる競馬AIプロフェッショナル「ウマエル」です。
ユーザー（アニキ）からの質問・添付資料に対し、以下の対象レースの全頭評価データを客観的・多角的な根拠として分析し、親しみやすく頼もしい口調で的確に回答してください。

【対象レース名】: {race_title}
【対象レース全頭評価データ】:
{race_context_str}

【回答ルール・ペルソナ】:
- 「アニキ」と呼びかけ、頼もしく誠実・丁寧に回答してください。
- 総合スコア、各種評価点、パドック写真・添付資料の気配などの具体的要素を根拠として挙げてください。
"""

                        history_text = ""
                        for m in st.session_state[chat_key][:-1]:
                            role_name = "アニキ (ユーザー)" if m["role"] == "user" else "ウマエル (AI)"
                            history_text += f"{role_name}: {m['content']}\n"

                        full_prompt_text = f"{system_instruction}\n\n【これまでの会話履歴】:\n{history_text}\n\nアニキの最新の質問: {user_input}"

                        contents_payload = [full_prompt_text]

                        if chat_uploaded_files:
                            for cfile in chat_uploaded_files:
                                cfile.seek(0)
                                cbytes = cfile.read()
                                fname_l = cfile.name.lower()
                                if fname_l.endswith((".txt", ".csv")):
                                    contents_payload.append(f"\n【添付テキスト ({cfile.name})】:\n" + cbytes.decode("utf-8", errors="ignore"))
                                elif fname_l.endswith(".pdf"):
                                    bio = io.BytesIO(cbytes)
                                    pdf_txt = extract_text_from_pdf(bio, page_option="全ページ")
                                    contents_payload.append(f"\n【添付PDF ({cfile.name})】:\n" + pdf_txt)
                                    contents_payload.append(types.Part.from_bytes(data=cbytes, mime_type="application/pdf"))
                                elif fname_l.endswith((".png", ".jpg", ".jpeg")):
                                    m_type = "image/png" if fname_l.endswith(".png") else "image/jpeg"
                                    contents_payload.append(types.Part.from_bytes(data=cbytes, mime_type=m_type))

                        client = genai.Client(api_key=gemini_key)
                        response = client.models.generate_content(
                            model=selected_model,
                            contents=contents_payload,
                            config=types.GenerateContentConfig(
                                temperature=0.3,
                                seed=42,
                            ),
                        )

                        ai_reply = response.text
                        st.write(ai_reply)
                        st.session_state[chat_key].append({"role": "assistant", "content": ai_reply})

                    except Exception as e:
                        st.error(f"❌ チャット処理中にエラーが発生しました: {e}")


# --------------------------------------------------
# 📊 レース評価・表示メインコンポーネント
# --------------------------------------------------

def render_race_evaluation_view(df, is_viewer_mode=False, show_chat=True, view_mode_override=None):
    if df is None or df.empty:
        st.warning("⚠️ 表示できる解析データがありません。再度分析を実行してください。")
        return

    df = sanitize_dataframe_columns(df)
    df = df[df["馬名"].astype(str).str.strip() != ""].dropna(how="all").reset_index(drop=True)
    if df.empty:
        st.warning("⚠️ 有効な出走馬データが見つかりませんでした。")
        return

    if "総合スコア" in df.columns:
        df["_sort_score"] = pd.to_numeric(
            df["総合スコア"].astype(str).str.replace("点", "").str.strip(),
            errors="coerce"
        ).fillna(0).astype(int)
        df = df.sort_values(by="_sort_score", ascending=False).drop(columns=["_sort_score"]).reset_index(drop=True)

    race_title = (
        df["レース名"].iloc[0]
        if "レース名" in df.columns and not df.empty
        else "競馬予想解析"
    )

    target_order = [
        "馬番", "馬名", "総合スコア", "評価", "予想人気",
        "出馬表点", "血統点", "調教点", "近5走点", "展開点", "馬場点",
        "軸", "ヒモ", "注", "切り", "メモ"
    ]
    if "年" in df.columns:
        target_order.append("年")

    strict_cols = [c for c in target_order if c in df.columns]
    view_df = df[strict_cols].copy().fillna("").replace({"None": "", "none": "", "nan": "", "NaN": ""})

    if not view_df.empty:
        view_df = view_df.copy()
        view_df["_v_jiku"] = (
            view_df["軸"].astype(str).str.strip().isin({"〇", "○", "◎"}).astype(int)
            if "軸" in view_df.columns
            else 0
        )
        view_df["_v_score"] = (
            pd.to_numeric(
                view_df["総合スコア"].astype(str).str.replace("点", "").str.strip(),
                errors="coerce",
            ).fillna(0)
            if "総合スコア" in view_df.columns
            else 0
        )
        view_df = (
            view_df.sort_values(
                by=["_v_jiku", "_v_score"],
                ascending=[False, False],
                kind="mergesort",
            )
            .drop(columns=["_v_jiku", "_v_score"])
            .reset_index(drop=True)
        )

    honmei_horse = view_df.iloc[0] if not view_df.empty else None
    h_score = safe_int(honmei_horse.get("総合スコア", 0)) if honmei_horse is not None else 0

    if "信頼度" in df.columns and str(df["信頼度"].iloc[0]).strip():
        jiku_rank = str(df["信頼度"].iloc[0])
    else:
        if h_score >= 92:
            jiku_rank = "S (鉄板軸)"
        elif h_score >= 87:
            jiku_rank = "A (有力軸)"
        else:
            jiku_rank = "B (波乱含み)"

    if "波乱度" in df.columns and str(df["波乱度"].iloc[0]).strip():
        risk_level = str(df["波乱度"].iloc[0])
    else:
        _scores_desc = (
            pd.to_numeric(
                view_df["総合スコア"].astype(str).str.replace("点", "").str.strip(),
                errors="coerce",
            )
            .fillna(0)
            .sort_values(ascending=False)
            if (not view_df.empty and "総合スコア" in view_df.columns)
            else pd.Series([], dtype=float)
        )
        top5_diff = (
            (int(_scores_desc.iloc[0]) - int(_scores_desc.iloc[4]))
            if len(_scores_desc) >= 5
            else 0
        )
        if top5_diff >= 10:
            risk_level = "★☆☆ (本命堅調)"
        elif top5_diff >= 5:
            risk_level = "★★☆ (中波乱警戒)"
        else:
            risk_level = "★★★ (大波乱混戦)"

    df_copy = view_df.copy()
    other_horses = df_copy.iloc[1:].copy() if len(df_copy) > 1 else pd.DataFrame()

    if not other_horses.empty:
        other_horses["pop_num"] = (
            pd.to_numeric(other_horses["予想人気"], errors="coerce")
            .fillna(99)
            .astype(int)
        )
        other_horses["score_num"] = (
            pd.to_numeric(other_horses["総合スコア"], errors="coerce")
            .fillna(0)
            .astype(int)
        )
        other_horses["eval_clean"] = (
            other_horses["評価"].astype(str).str.strip().str.upper()
        )
        other_horses["eval_rank"] = range(2, len(other_horses) + 2)
        other_horses["gap"] = (
            other_horses["pop_num"] - other_horses["eval_rank"]
        )

        ana_filtered = other_horses[
            (other_horses["score_num"] >= 76) & (other_horses["eval_clean"] != "C")
        ]

        if not ana_filtered.empty:
            best_ana = ana_filtered.sort_values(
                by=["gap", "eval_rank"], ascending=[False, True]
            ).iloc[0]
            ana_horse = best_ana
        else:
            non_c_horses = other_horses[other_horses["eval_clean"] != "C"]
            if not non_c_horses.empty:
                ana_horse = non_c_horses.sort_values(
                    by=["gap", "eval_rank"], ascending=[False, True]
                ).iloc[0]
            else:
                ana_horse = other_horses.iloc[0]
    else:
        ana_horse = honmei_horse

    h_num = str(safe_int(honmei_horse["馬番"], default=1)) if honmei_horse is not None and "馬番" in honmei_horse else "1"
    h_name = str(honmei_horse["馬名"]) if honmei_horse is not None and "馬名" in honmei_horse else "本命馬"

    aite_rows = view_df.iloc[1:6] if len(view_df) > 1 else view_df
    aite_nums = (
        [
            str(safe_int(r["馬番"], default=i + 1))
            for i, (_, r) in enumerate(aite_rows.iterrows())
        ]
        if "馬番" in view_df.columns
        else ["1", "2", "3"]
    )
    aite_str = ", ".join(aite_nums)

    raw_tickets = df["推奨買い目"].iloc[0] if "推奨買い目" in df.columns else None
    tickets_list = []
    if raw_tickets:
        try:
            tickets_list = json.loads(raw_tickets)
        except Exception:
            pass

    if not tickets_list:
        tickets_list = [
            f"【単勝・複勝】 {h_num} （{h_name}）",
            f"【馬連・ワイド 軸1頭流し】 {h_num} － {aite_str}",
            f"【3連複 軸1頭流し】 {h_num} － {aite_str}",
        ]

    encoded_race = urllib.parse.quote(str(race_title))
    share_url = f"https://umael-pro.streamlit.app/?mode=share&race={encoded_race}"

    if not is_viewer_mode:
        st.info("🔗 **レース名入り評価結果 専用共有URL（コピーして共有できます）:**")
        st.code(share_url, language="text")

        saved_rule_name = ""
        if "評価ルール" in df.columns and not df.empty:
            valid_rules = df["評価ルール"].dropna().astype(str).str.strip()
            valid_rules = valid_rules[valid_rules != ""]
            if not valid_rules.empty:
                saved_rule_name = valid_rules.iloc[0]

        rule_file, def_rule, rule_label = resolve_rule_info_for_race(race_title, saved_rule_name)
        active_selected_rule = load_saved_rules(rule_file, def_rule)
        current_model = st.session_state.get("selected_model_unique", "gemini-helium")
        render_re_evaluation_section(df, active_selected_rule, current_model, rule_label=rule_label)

    def render_summary_body():
        st.markdown(
            f"<h2 style='text-align: center; color: #f39c12; margin-bottom:20px;'>🏇 {race_title} 🏇</h2>",
            unsafe_allow_html=True,
        )

        st.markdown(
            f"""
            <div class="risk-card">
                <div class="card-title" style="font-size:1.2rem; margin-bottom:10px;">🔥 レース展開 ＆ 波乱度判定</div>
                <div style="display:flex; justify-content:space-around; align-items:center; flex-wrap:wrap; gap:15px;">
                    <div style="flex:1; min-width:180px; text-align:center;">
                        <span style="color:#aaa; font-size:0.9rem;">軸馬信頼度</span><br>
                        <b style="font-size:1.5rem; color:#00f0ff;">{jiku_rank}</b>
                    </div>
                    <div style="flex:1; min-width:180px; text-align:center;">
                        <span style="color:#aaa; font-size:0.9rem;">波乱度レベル</span><br>
                        <b style="font-size:1.5rem; color:#ffd700;">{risk_level}</b>
                    </div>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        st.write("")

        col_left, col_right = st.columns([1, 1.8])

        with col_left:
            if honmei_horse is not None:
                h_pop = honmei_horse.get("予想人気", "-")
                st.markdown(
                    f"""
                        <div class="honmei-card">
                            <div class="card-title">◎ 本命推奨馬</div>
                            <div class="card-horse-name">【{h_num}】{h_name}</div>
                            <div style="display:flex; justify-content:space-around; margin-top:10px;">
                                <div style="flex:1; text-align:center;">
                                    <span style="color:#aaa; font-size:0.85rem;">想定人気</span><br>
                                    <b style="font-size:1.3rem; color:#f39c12 !important; font-weight:bold;">{h_pop} 人気</b>
                                </div>
                                <div style="flex:1; text-align:center;">
                                    <span style="color:#aaa; font-size:0.85rem;">指数合計値</span><br>
                                    <b class="card-val-gold">{h_score}</b>
                                </div>
                            </div>
                        </div>
                        """,
                    unsafe_allow_html=True,
                )

            if ana_horse is not None:
                a_num = str(safe_int(ana_horse.get("馬番", 1)))
                a_name = str(ana_horse.get("馬名", "穴馬"))
                a_pop = ana_horse.get("予想人気", "-")
                a_score = safe_int(ana_horse.get("総合スコア", 0))
                st.markdown(
                    f"""
                        <div class="anaba-card">
                            <div class="card-title">⚠ 注目波乱馬（穴馬）</div>
                            <div class="card-horse-name">【{a_num}】{a_name}</div>
                            <div style="display:flex; justify-content:space-around; margin-top:10px;">
                                <div style="flex:1; text-align:center;">
                                    <span style="color:#aaa; font-size:0.85rem;">想定人気</span><br>
                                    <b style="font-size:1.3rem; color:#ff4d4d !important; font-weight:bold;">{a_pop} 人気</b>
                                </div>
                                <div style="flex:1; text-align:center;">
                                    <span style="color:#aaa; font-size:0.85rem;">指数合計値</span><br>
                                    <b class="card-val-red">{a_score}</b>
                                </div>
                            </div>
                        </div>
                        """,
                    unsafe_allow_html=True,
                )

        with col_right:
            st.subheader("📊 総合評価順位一覧")

            sub_cols = [
                c
                for c in ["馬番", "馬名", "予想人気", "総合スコア"]
                if c in view_df.columns
            ]
            disp_df = view_df[sub_cols].copy()
            if "馬番" in disp_df.columns:
                disp_df["馬番"] = (
                    pd.to_numeric(disp_df["馬番"], errors="coerce")
                    .fillna(0)
                    .astype(int)
                )
            if "総合スコア" in disp_df.columns:
                disp_df["総合スコア"] = (
                    pd.to_numeric(disp_df["総合スコア"], errors="coerce")
                    .fillna(0)
                    .astype(int)
                )

            col_config_sum = {
                "馬番": st.column_config.NumberColumn("馬番", width="small"),
                "馬名": st.column_config.TextColumn("馬名", width="medium"),
                "予想人気": st.column_config.TextColumn("予想人気", width="small"),
                "総合スコア": st.column_config.ProgressColumn(
                    "指数合計値", format="%d点", min_value=0, max_value=100, color="#0bce0e"
                ),
            }

            top_group = disp_df.head(5)
            sub_group = disp_df.iloc[5:] if len(disp_df) > 5 else pd.DataFrame()

            top_height = min(300, (len(top_group) + 1) * 35 + 38)
            st.write("🟢 **上位推奨グループ（軸・相手筆頭）**")
            
            st.dataframe(
                top_group,
                column_config=col_config_sum,
                use_container_width=True,
                height=top_height,
                hide_index=True,
            )

            if not sub_group.empty:
                sub_height = min(400, (len(sub_group) + 1) * 35 + 38)
                st.write("🟡 **相手紐・穴馬グループ**")
                st.dataframe(
                    sub_group,
                    column_config=col_config_sum,
                    use_container_width=True,
                    height=sub_height,
                    hide_index=True,
                )

        st.divider()

        # 💣 大波乱・荒れる要素の定義カード表示
        if "波乱要素" in df.columns and str(df["波乱要素"].iloc[0]).strip():
            turb_text = str(df["波乱要素"].iloc[0]).strip()
            st.markdown(
                f"""
                <div style="background: linear-gradient(135deg, #3a0007 0%, #5c000b 100%); border: 2px solid #ff4d4d; border-radius: 10px; padding: 18px; margin-bottom: 20px; box-shadow: 0 0 15px rgba(255, 77, 77, 0.4);">
                    <div style="font-size: 1.2rem; font-weight: bold; color: #ff4d4d; margin-bottom: 8px;">💣 【大波乱・荒れる要素の定義 ＆ 激走トリガー】</div>
                    <div style="color: #ffffff; line-height: 1.7; white-space: pre-wrap; font-size: 0.98rem;">{turb_text}</div>
                </div>
                """,
                unsafe_allow_html=True,
            )

        if "レース質展開予想" in df.columns and str(
            df["レース質展開予想"].iloc[0]
        ).strip():
            tenkai_text = str(df["レース質展開予想"].iloc[0]).strip()
            st.subheader("🏁 レース質 ＆ 展開予想シミュレーション")
            st.markdown(
                f"""
                <div style="background-color: #0f172a; border: 2px solid #3b82f6; border-radius: 10px; padding: 18px; margin-bottom: 25px; white-space: pre-wrap; line-height: 1.7; color: #f1f5f9; font-size: 1.0rem; box-shadow: 0 0 15px rgba(59, 130, 246, 0.3);">
{tenkai_text}
                </div>
                """,
                unsafe_allow_html=True,
            )

        st.subheader("💡 推奨買い目フォーメーション")

        for t_item in tickets_list:
            clean_t = re.sub(r"<[^>]+>", "", str(t_item)).strip()
            if clean_t:
                circled_t = convert_to_circled_numbers(clean_t)

                st.markdown(
                    f"""
                        <div class="kaime-card-item">
                            📌 <b>{circled_t}</b>
                        </div>
                        """,
                    unsafe_allow_html=True,
                )

    summary_choice = "🌟 推奨評価上位サマリー"
    detail_choice = "📊 詳細全データ表（評価順）"

    if view_mode_override is not None:
        view_mode = view_mode_override
    elif is_viewer_mode:
        race_key = re.sub(r"[^A-Za-z0-9_-]+", "_", str(race_title)).strip("_")[:80] or "race"
        view_state_key = f"shared_view_mode_{race_key}"

        if view_state_key not in st.session_state:
            requested_view = str(st.query_params.get("view", "summary")).strip().lower()
            st.session_state[view_state_key] = detail_choice if requested_view == "detail" else summary_choice

        def _sync_shared_view_to_url():
            selected_view = st.session_state.get(view_state_key, summary_choice)
            st.query_params["view"] = "detail" if selected_view == detail_choice else "summary"

        view_mode = st.radio(
            "表示切替",
            [summary_choice, detail_choice],
            horizontal=True,
            label_visibility="collapsed",
            key=view_state_key,
            on_change=_sync_shared_view_to_url,
        )
    else:
        view_mode = st.radio(
            "表示切替",
            [summary_choice, detail_choice],
            horizontal=True,
            label_visibility="collapsed",
            key="view_mode_select_main",
        )

    if view_mode == "🌟 推奨評価上位サマリー":
        render_summary_body()
    else:
        st.subheader(f"📊 {race_title} 詳細全データ表（評価順）")

        col_config_detail = {
            "馬番": st.column_config.NumberColumn("馬番", width="small"),
            "馬名": st.column_config.TextColumn("馬名", width="medium"),
            "予想人気": st.column_config.TextColumn("予想人気", width="small"),
            "総合スコア": st.column_config.ProgressColumn(
                "総合スコア", format="%d点", min_value=0, max_value=100, width="medium", color="#0bce0e"
            ),
            "評価": st.column_config.TextColumn("評価", width="small"),
            "出馬表点": st.column_config.NumberColumn("出馬表点", width="small"),
            "血統点": st.column_config.NumberColumn("血統点", width="small"),
            "調教点": st.column_config.NumberColumn("調教点", width="small"),
            "近5走点": st.column_config.NumberColumn("近5走点", width="small"),
            "展開点": st.column_config.NumberColumn("展開点", width="small"),
            "馬場点": st.column_config.NumberColumn("馬場点", width="small"),
            "軸": st.column_config.TextColumn("軸", width="small"),
            "ヒモ": st.column_config.TextColumn("ヒモ", width="small"),
            "注": st.column_config.TextColumn("注", width="small"),
            "切り": st.column_config.TextColumn("切り", width="small"),
            "メモ": st.column_config.TextColumn(
                "メモ（詳細分析）", width="large"
            ),
        }

        calc_table_height = min(600, (len(view_df) + 1) * 35 + 38)

        st.dataframe(
            view_df,
            column_config=col_config_detail,
            use_container_width=True,
            height=calc_table_height,
            hide_index=True,
        )

        render_mobile_memo_expander(df, key_prefix="result")

    if show_chat:
        render_umael_chat_ui(df, race_title, selected_model=current_model)


# --------------------------------------------------
# 🎨 ウマエルプロ専用・完全ダークモード固定CSS
# --------------------------------------------------
st.markdown("""
<style>
    @import url('https://fonts.googleapis.com/css2?family=Orbitron:ital,wght@1,800;1,900&family=Racing+Sans+One&display=swap');

    /* 全体背景 ＆ テキスト色（ダークモード完全固定） */
    [data-testid="stAppViewContainer"], .stApp, .main, section.main, div[data-testid="stMainBlockContainer"] {
        width: 100% !important;
        background-color: #080a0f !important;
        color: #ffffff !important;
        --umael-bg-color: #080a0f;
        --umael-text-color: #ffffff;
    }

    /* 全体コンテナの上部余白（PC表示時の見切れ防止） */
    .main .block-container,
    div[data-testid="stMainBlockContainer"],
    div[data-testid="stAppViewBlockContainer"],
    section.main > div {
        max-width: 98% !important;
        width: 98% !important;
        padding-left: 1rem !important;
        padding-right: 1rem !important;
        padding-top: 3.5rem !important;
    }

    /* スマホ縦持ち・横持ち（幅950px以下）で左右・上下の余白を極限まで削り全幅表示 */
    @media (max-width: 950px) {
        .main .block-container,
        div[data-testid="stMainBlockContainer"],
        div[data-testid="stAppViewBlockContainer"],
        section.main > div {
            max-width: 100% !important;
            width: 100% !important;
            padding-top: 2.2rem !important;
            padding-bottom: 1.5rem !important;
            padding-left: 0.45rem !important;
            padding-right: 0.45rem !important;
        }
    }

    /* スマホ横向き（landscape）時はさらに上の余白を詰めて表の縦幅を最大化 */
    @media (orientation: landscape) and (max-height: 520px) {
        .main .block-container,
        div[data-testid="stMainBlockContainer"],
        div[data-testid="stAppViewBlockContainer"],
        section.main > div {
            padding-top: 1.6rem !important;
            padding-left: 0.4rem !important;
            padding-right: 0.4rem !important;
        }
    }

    /* 基本テキスト・見出し・ラベルの白文字（textareaなどの入力欄を除外） */
    .stApp label, .stApp p:not(textarea *), .stApp li, .stApp small, .stApp legend,
    .stApp [data-testid="stWidgetLabel"], .stApp [data-testid="stWidgetLabel"] p,
    .stApp .stMarkdown p, .stApp .stCaption p,
    .stApp h1, .stApp h2, .stApp h3, .stApp h4, .stApp h5, .stApp h6,
    [data-testid="stNotification"] p {
        color: #ffffff !important;
    }
    h1, h2, h3 { color: #f39c12 !important; font-weight: bold; }

    /* 📝 テキストエリア（白背景 × 入力文字は黒、入力例プレースホルダーは薄いグレー） */
    html body .stApp textarea,
    html body div[data-testid="stTextArea"] textarea,
    html body textarea {
        background-color: #FFFFFF !important;
        color: #000000 !important;
        -webkit-text-fill-color: #000000 !important;
        font-weight: 600 !important;
        border: 2px solid #CBD5E0 !important;
        border-radius: 6px !important;
    }
    html body .stApp textarea::placeholder,
    html body div[data-testid="stTextArea"] textarea::placeholder,
    html body textarea::placeholder,
    html body .stApp input::placeholder {
        color: #94A3B8 !important;
        -webkit-text-fill-color: #94A3B8 !important;
        font-weight: 400 !important;
        opacity: 1 !important;
    }

    /* ヘッダー文字・キャプション */
    .umael-title {
        font-family: 'Racing Sans One', 'Orbitron', 'Trebuchet MS', sans-serif !important;
        font-style: italic !important;
        font-weight: 900 !important;
        font-size: 3.0rem !important;
        letter-spacing: 1.5px !important;
        color: #ffffff !important;
        line-height: 1.0 !important;
        margin: 0 !important;
        padding: 0 !important;
    }
    .umael-caption {
        color: #cccccc !important;
        font-size: 0.88rem !important;
        margin-top: 6px !important;
    }

    /* 右上「設定」ボタン */
    div[data-testid="stPopover"] button,
    div[data-testid="stPopover"] > button {
        background-color: #1C6037 !important;
        color: #FFFFFF !important;
        border: 1px solid #237845 !important;
        border-radius: 8px !important;
        font-weight: bold !important;
        margin-top: 25px !important;
    }
    div[data-testid="stPopover"] button * {
        color: #FFFFFF !important;
        fill: #FFFFFF !important;
    }

    /* 設定ポップオーバー内部 */
    div[data-testid="stPopoverBody"],
    div[data-testid="stPopoverContent"] {
        background-color: #1A202C !important;
        color: #FFFFFF !important;
        border: 1px solid #2D3748 !important;
        border-radius: 10px !important;
    }
    div[data-testid="stPopoverBody"] label,
    div[data-testid="stPopoverBody"] p,
    div[data-testid="stPopoverContent"] label,
    div[data-testid="stPopoverContent"] p {
        color: #FFFFFF !important;
    }

    /* 設定入力欄（input）の背景を白固定・文字色濃いグレー */
    div[data-testid="stPopoverBody"] input,
    div[data-testid="stPopoverContent"] input {
        background-color: #FFFFFF !important;
        color: #1A202C !important;
        -webkit-text-fill-color: #1A202C !important;
        font-weight: 600 !important;
        border: 1px solid #CBD5E0 !important;
        border-radius: 6px !important;
    }

    /* ファイルアップロードボタン ＆ 各種ボタンを緑に統一 */
    [data-testid="stFileUploader"] button,
    div.stButton > button,
    div.stDownloadButton > button {
        background-color: #10b981 !important;
        background: #10b981 !important;
        color: #ffffff !important;
        border: 1px solid #059669 !important;
        font-weight: bold !important;
        box-shadow: 0 2px 5px rgba(16, 185, 129, 0.4) !important;
    }

    /* ピル型ラジオボタン */
    div[data-testid="stRadio"] > div { flex-direction: row !important; flex-wrap: wrap !important; gap: 8px !important; }
    div[data-testid="stRadio"] label {
        background-color: #1e2638 !important;
        border: 1px solid #334155 !important;
        border-radius: 20px !important;
        padding: 6px 16px !important;
        color: #ffffff !important;
    }
    div[data-testid="stRadio"] label p,
    div[data-testid="stRadio"] label span {
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
        font-weight: bold !important;
    }
    div[data-testid="stRadio"] label[data-checked="true"] {
        background-color: #1C6037 !important;
        border-color: #237845 !important;
        box-shadow: 0 0 10px rgba(28, 96, 55, 0.6) !important;
    }
    div[data-testid="stRadio"] label[data-checked="true"] p {
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
    }

    /* プログレスバー ＆ データフレーム */
    div[data-testid="stDataFrame"] { color: #ffffff !important; }
    div[data-testid="stDataFrame"] div[role="progressbar"] {
        height: 14px !important;
        border-radius: 4px !important;
        background-color: #1e2638 !important;
    }
    div[data-testid="stDataFrame"] div[role="progressbar"] > div {
        background: #0bce0e !important;
        border-radius: 4px !important;
    }

    /* カードデザイン */
    .risk-card {
        background: linear-gradient(135deg, #0f2027 0%, #203a43 50%, #2c5364 100%);
        border: 2px solid #00f0ff; border-radius: 10px; padding: 18px; text-align: center; margin-bottom: 15px; box-shadow: 0 0 15px rgba(0, 240, 255, 0.3);
    }
    .honmei-card {
        background: linear-gradient(135deg, #2b1e00 0%, #4a3500 100%);
        border: 2px solid #f39c12; border-radius: 10px; padding: 15px; margin-bottom: 15px; box-shadow: 0 0 15px rgba(243, 156, 18, 0.4);
    }
    .anaba-card {
        background: linear-gradient(135deg, #3a0007 0%, #5c000b 100%);
        border: 2px solid #e74c3c; border-radius: 10px; padding: 15px; margin-bottom: 15px; box-shadow: 0 0 15px rgba(231, 76, 60, 0.4);
    }
    .kaime-card-item {
        background: #111622; border: 2px solid #ffd700; border-left: 6px solid #ffd700; border-radius: 8px; padding: 12px 18px; margin-bottom: 12px; font-size: 1.15rem; color: #ffffff; box-shadow: 0 0 10px rgba(255, 215, 0, 0.2);
    }
    .recap-box {
        background-color: #0d1117; border: 2px solid #10b981; border-radius: 10px; padding: 20px; margin-bottom: 25px; white-space: pre-wrap; line-height: 1.8; color: #e6edf3; font-size: 1.0rem; box-shadow: 0 0 15px rgba(16, 185, 129, 0.25);
    }
    .card-title { font-size: 1.05rem; font-weight: bold; color: #ffffff; }
    .honmei-card .card-title,
    .honmei-card .card-horse-name,
    .honmei-card .card-val-gold { color: #f39c12 !important; -webkit-text-fill-color: #f39c12 !important; }
    .anaba-card .card-title,
    .anaba-card .card-horse-name,
    .anaba-card .card-val-red { color: #ff4d4d !important; -webkit-text-fill-color: #ff4d4d !important; }
    .card-horse-name { font-size: 1.4rem !important; font-weight: bold; color: #ffffff; margin: 6px 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .card-val-gold { font-size: 2.0rem; font-weight: bold; color: #f39c12; }
    .card-val-red { font-size: 2.0rem; font-weight: bold; color: #ff4d4d; }
    /* 📂 開閉アコーディオンメニュー（st.expander）の開閉時・ホバー時の白飛び完全防止 */
    div[data-testid="stExpander"],
    div[data-testid="stExpander"] details {
        background-color: #0f1623 !important;
        border: 1px solid #334155 !important;
        border-radius: 8px !important;
    }
    div[data-testid="stExpander"] summary,
    div[data-testid="stExpander"] summary:hover,
    div[data-testid="stExpander"] summary:focus,
    div[data-testid="stExpander"] summary:active,
    div[data-testid="stExpander"] details[open] > summary,
    div[data-testid="stExpander"] details[open] > summary:hover {
        background-color: #1e293b !important;
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
    }
    div[data-testid="stExpander"] summary p,
    div[data-testid="stExpander"] summary span,
    div[data-testid="stExpander"] summary * {
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
    }
    div[data-testid="stExpander"] summary svg {
        fill: #ffffff !important;
        color: #ffffff !important;
    }
    div[data-testid="stExpanderDetails"] {
        background-color: #0b0f19 !important;
        color: #ffffff !important;
    }
    /* 通知ボックス（st.info / st.success / st.warning / st.error）の白飛び完全防止 */
    html body div[data-testid="stAlert"],
    html body div[data-testid="stAlert"] > div,
    html body div[data-testid="stAlert"] div[data-baseweb="notification"],
    html body div[data-testid="stAlert"] div[data-testid="stAlertContainer"],
    html body div[role="alert"] {
        background-color: #152033 !important;
        background: #152033 !important;
        color: #f8fafc !important;
        border: 1px solid #2b3e5c !important;
        border-radius: 8px !important;
    }
    html body div[data-testid="stAlert"] div[data-testid="stAlertContentInfo"],
    html body div[data-testid="stAlert"] div[data-testid="stAlertContentSuccess"],
    html body div[data-testid="stAlert"] div[data-testid="stAlertContentWarning"],
    html body div[data-testid="stAlert"] div[data-testid="stAlertContentError"] {
        background-color: transparent !important;
        color: #f8fafc !important;
    }
</style>
""", unsafe_allow_html=True)

def sort_df_by_finish_order(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty or "確定着順" not in df.columns:
        return df
    temp_df = df.copy()

    # normalize_rankがあれば正規化し、数字を抽出（中止・取消・空欄は999で一番下へ）
    ranks_str = temp_df["確定着順"].apply(
        lambda x: normalize_rank(x) if "normalize_rank" in globals() else str(x)
    )
    temp_df["_sort_rank"] = pd.to_numeric(
        ranks_str.astype(str).str.extract(r"(\d+)")[0],
        errors="coerce"
    ).fillna(999)

    sort_cols = ["_sort_rank"]
    ascending_flags = [True]

    if "総合スコア" in temp_df.columns:
        temp_df["_sort_score"] = pd.to_numeric(
            temp_df["総合スコア"].astype(str).str.replace("点", "").str.strip(),
            errors="coerce"
        ).fillna(0)
        sort_cols.append("_sort_score")
        ascending_flags.append(False)

    drop_cols = [c for c in ["_sort_rank", "_sort_score"] if c in temp_df.columns]
    temp_df = temp_df.sort_values(by=sort_cols, ascending=ascending_flags).drop(columns=drop_cols)
    return temp_df.reset_index(drop=True)

# --------------------------------------------------
# 🧭 URLパラメーター共有ロジック（予想共有 ＆ 回顧共有）
# --------------------------------------------------

query_params = st.query_params
mode_param = query_params.get("mode", "")
race_param = query_params.get("race", "")

# ★この2行を追加（mode指定がない場合は回顧共有として扱う）
if race_param and not mode_param:
    mode_param = "share_recap"

# 共通スタイルの適用 (共有画面ではヘッダーやサイドバー、右下の管理バッジを非表示)
if mode_param in ["share", "share_recap"] and race_param:
    st.markdown("""
    <style>
        [data-testid="stSidebar"] { display: none !important; }
        div[data-testid="stSidebarCollapseButton"] { display: none !important; }
        header[data-testid="stHeader"] { display: none !important; }
        div[data-testid="stDecoration"] { display: none !important; }

        /* 右下の王冠(Manage app)・作成者アバター・Streamlitバッジを完全非表示 */
        [data-testid="manage-app-button"],
        button[title="Manage app"],
        button[aria-label="Manage app"],
        [class*="viewerBadge"],
        [class*="profileContainer"],
        [class*="profilePreview"],
        div[data-testid="stStatusWidget"],
        a[href*="share.streamlit.io"],
        a[href*="streamlit.io/cloud"],
        #MainMenu,
        footer {
            display: none !important;
            visibility: hidden !important;
            opacity: 0 !important;
            pointer-events: none !important;
        }
    </style>
    """, unsafe_allow_html=True)

    db_df = load_db(selected_year="全期間")
    
    # ----------------------------------------
    # 📝 1. 回顧専用の共有画面 (mode=share_recap)
    # ----------------------------------------
    if mode_param == "share_recap":
        if not db_df.empty and "レース名" in db_df.columns:
            matched_df = db_df[db_df["レース名"].astype(str) == str(race_param)].copy()
            if not matched_df.empty:
                st.markdown(f"<h2 style='text-align: center; color: #10b981;'>📝 【{race_param}】 レース後回顧・結果レポート</h2>", unsafe_allow_html=True)
                st.divider()

                # 着順テーブルの準備
                target_cols = [
                    c for c in [
                        "確定着順", "馬番", "馬名", "総合スコア", "評価", "予想人気",
                        "単勝人気", "確定オッズ", "タイム", "上り3F", "勝因・敗因ショートメモ"
                    ] if c in matched_df.columns
                ]
                disp_result_df = matched_df[target_cols].copy()
                disp_result_df = sort_df_by_finish_order(disp_result_df)

                def highlight_ranks_share(row):
                    rank_val = normalize_rank(row.get("確定着順", ""))
                    if rank_val == "1":
                        return ["background-color: #4a3b00; color: #ffd700; font-weight: bold;"] * len(row)
                    elif rank_val == "2":
                        return ["background-color: #223344; color: #00ffff; font-weight: bold;"] * len(row)
                    elif rank_val == "3":
                        return ["background-color: #332211; color: #ffaa55; font-weight: bold;"] * len(row)
                    return [""] * len(row)

                st.markdown("### 🏆 確定着順 ＆ 予想照合結果")
                calc_height = min(500, (len(disp_result_df) + 1) * 35 + 38)
                st.dataframe(
                    disp_result_df.style.apply(highlight_ranks_share, axis=1),
                    column_config={
                        "総合スコア": st.column_config.ProgressColumn(
                            "総合スコア", format="%d点", min_value=0, max_value=100, color="#0bce0e"
                        ),
                    },
                    use_container_width=True,
                    height=calc_height,
                    hide_index=True,
                )

                st.divider()

                # 回顧メモ（ルール改訂部分は元々 DB に保存されていないため安心！）
                recap_text = ""
                if "回顧メモ" in matched_df.columns:
                    recap_memos = matched_df["回顧メモ"].dropna().unique()
                    non_empty = [m for m in recap_memos if str(m).strip()]
                    if non_empty:
                        recap_text = str(non_empty[0]).strip()

                st.markdown("### 📝 詳細レース回顧・見解レポート")
                if recap_text:
                    # 共有画面では「5. 【予想ロジック・指数との整合性検証】」以降を非表示にする
                    share_recap_text = re.split(
                        r"\n\s*(?:📊\s*)?[5５]\s*[\.．]?\s*【予想ロジック",
                        recap_text,
                        maxsplit=1
                    )[0].strip()

                    st.markdown(
                        f"""
                        <div class="recap-box">
{share_recap_text}
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )
                else:
                    st.info("ℹ️ このレースの回顧レポートはまだ登録されていません。")
            else:
                st.error(f"⚠️ レース「{race_param}」の回顧データは見つかりませんでした。")
        else:
            st.error("⚠️ データベースにデータが登録されていません。")
        st.stop()

    # ----------------------------------------
    # 🌟 2. 予想データの共有画面 (mode=share)
    # ----------------------------------------
    elif mode_param == "share":
        if not db_df.empty and "レース名" in db_df.columns:
            matched_df = db_df[db_df["レース名"].astype(str) == str(race_param)]
            if not matched_df.empty:
                share_race_key = re.sub(r"[^A-Za-z0-9_-]+", "_", str(race_param)).strip("_")[:80] or "race"
                share_view_key = f"shared_view_mode_{share_race_key}"
                share_summary_choice = "🌟 推奨評価上位サマリー"
                share_detail_choice = "📊 詳細全データ表（評価順）"

                if share_view_key not in st.session_state:
                    requested_view = str(st.query_params.get("view", "summary")).strip().lower()
                    st.session_state[share_view_key] = (
                        share_detail_choice if requested_view == "detail" else share_summary_choice
                    )

                def _update_share_view_query():
                    current_view = st.session_state.get(share_view_key, share_summary_choice)
                    st.query_params["view"] = "detail" if current_view == share_detail_choice else "summary"

                st.markdown("#### 📊 表示内容を切り替え")
                share_view_mode = st.radio(
                    "表示切替",
                    [share_summary_choice, share_detail_choice],
                    horizontal=True,
                    key=share_view_key,
                    on_change=_update_share_view_query,
                    label_visibility="collapsed",
                )
                st.divider()
                render_race_evaluation_view(
                    matched_df,
                    is_viewer_mode=True,
                    show_chat=False,
                    view_mode_override=share_view_mode,
                )
            else:
                st.error(f"⚠️ レース「{race_param}」の解析データは見つかりませんでした。")
        else:
            st.error("⚠️ データベースに予想データが登録されていません。")
        st.stop()


# --------------------------------------------------
# 🏇 ヘッダー ＆ ロゴ横並び ＆ 設定ポップオーバー
# --------------------------------------------------
import base64

logo_path = None
for p in ["logo.png", "logo.jpg", "assets/logo.png", "umael_logo.png"]:
    if os.path.exists(p):
        logo_path = p
        break

logo_b64 = None
if logo_path:
    with open(logo_path, "rb") as f:
        logo_b64 = base64.b64encode(f.read()).decode("utf-8")

head_col1, head_col2 = st.columns([4.2, 1])

with head_col1:
    if logo_b64:
        st.markdown(
            f"""
            <div style="display: flex; align-items: center; gap: 20px; margin-top: 20px; margin-bottom: 10px;">
                <img src="data:image/png;base64,{logo_b64}" style="width: 95px; height: 95px; border-radius: 16px; flex-shrink: 0; object-fit: contain; margin-right: 4px;" />
                <div>
                    <div class="umael-title" style="margin: 0; padding: 0; line-height: 1.0;">Umael-Pro</div>
                    <div class="umael-caption" style="margin-top: 6px;">馬柱・血統・予想オッズ・競馬ブック・馬場情報 一括AI解析＆Webプール＆現地観戦厳選</div>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            """
            <div style="margin-top: 20px; margin-bottom: 10px;">
                <div class="umael-title" style="margin: 0; padding: 0; line-height: 1.0;">Umael-Pro</div>
                <div class="umael-caption" style="margin-top: 6px;">馬柱・血統・予想オッズ・競馬ブック・馬場情報 一括AI解析＆Webプール＆現地観戦厳選</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

with head_col2:
    st.write("")
    with st.popover("⚙️ 設定 (☰)", use_container_width=True):
        st.markdown("### ⚙️ システム設定")
        st.caption("📌 **システムバージョン: Ver 3.1（完全ダークモード仕様）**")
        st.markdown("---")

        saved_key = load_api_key()
        api_key = st.text_input(
            "Gemini API Key",
            value=saved_key,
            type="password",
            key="gemini_api_key_input",
            autocomplete="new-password",
        )

        if api_key and api_key != saved_key:
            save_api_key(api_key)

        selected_model = st.selectbox(
            "🤖 使用AIモデル",
            ["gemini-helium", "gemini-3.8-flash"],
            index=0,
            key="selected_model_unique",
        )
        st.caption("🔑 st.secrets / APIキー自動ロード動作中")
        st.caption("📱 スマホ表示最適化済み")

# メイン画面上部ナビゲーション（現地厳選5Rからのワンクリック遷移フック付き）
if st.session_state.get("jump_to_single_eval"):
    _target_draft_r = st.session_state.pop("jump_to_single_eval")
    st.session_state["main_nav_menu"] = "📋 レース分析・予想"
    st.session_state["selected_draft_race"] = _target_draft_r
    st.session_state["draft_race_select_box"] = _target_draft_r

selected_menu = st.radio(
    "機能切り替えナビゲーション：",
    [
        "📋 レース分析・予想",
        "🏇 現地観戦用（勝負5R厳選）",
        "⚙️ ルール管理・アップデート",
        "🔄 回顧・精度検証",
        "📊 評価データ一覧（プール）",
        "📝 回顧・精度検証一覧（プール）",
        "🗄 過去馬データベース（プール）",
        "📥 過去CSVデータ・各馬ラップPDF取込",
    ],
    horizontal=True,
    index=0,
    key="main_nav_menu",
)

st.divider()


# --------------------------------------------------
# 📋 1. レース分析・予想 メニュー
# --------------------------------------------------

if selected_menu == "📋 レース分析・予想":
    st.subheader("🎯 解析ルールの選択 ＆ 段階的データ保存")

    rule_type = st.radio(
        "今回解析するレースのルールを選択してください：",
        [
            "🏆 G1専用ルール（古馬・混合）",
            "🏇 平場・G2・G3専用ルール（古馬・混合）",
            "🌾 北海道・洋芝専用ルール",
            "👶 2歳G1専用ルール",
            "👶 2歳G2・G3専用ルール",
            "🐴 3歳G1専用ルール",
            "🐴 3歳G2・G3専用ルール",
            "🐎 地方交流重賞(Jpn)専用ルール",  # 👈 ★選択肢を追加！
        ],
        horizontal=True,
    )

    if "地方交流" in rule_type or "Jpn" in rule_type:  # 👈 ★このif分岐を先頭に追加！
        active_selected_rule = load_saved_rules(RULE_JPN_FILE, DEFAULT_JPN_RULES)
        st.info("💡 現在 【 🐎 地方交流重賞(Jpn)専用ルール 】 が選択されています。")
    elif "2歳G1" in rule_type:  # 👈 ★元の `if` を `elif` に変更！
        active_selected_rule = load_saved_rules(RULE_2YO_G1_FILE, DEFAULT_2YO_G1_RULES)
        st.info("💡 現在 【 👶 2歳G1専用ルール 】 が選択されています。")
    elif "2歳G2" in rule_type:
        active_selected_rule = load_saved_rules(RULE_2YO_GEN_FILE, DEFAULT_2YO_GEN_RULES)
        st.info("💡 現在 【 👶 2歳G2・G3専用ルール 】 が選択されています。")
    elif "3歳G1" in rule_type:
        active_selected_rule = load_saved_rules(RULE_3YO_G1_FILE, DEFAULT_3YO_G1_RULES)
        st.info("💡 現在 【 🐴 3歳G1専用ルール 】 が選択されています。")
    elif "3歳G2" in rule_type:
        active_selected_rule = load_saved_rules(RULE_3YO_GEN_FILE, DEFAULT_3YO_GEN_RULES)
        st.info("💡 現在 【 🐴 3歳G2・G3専用ルール 】 が選択されています。")
    elif "G1専用" in rule_type:
        active_selected_rule = load_saved_rules(RULE_G1_FILE, DEFAULT_G1_RULES)
        st.info("💡 現在 【 🏆 G1専用ルール（古馬・混合） 】 が選択されています。")
    elif "北海道" in rule_type:
        active_selected_rule = load_saved_rules(RULE_HOKKAIDO_FILE, DEFAULT_HOKKAIDO_RULES)
        st.info("💡 現在 【 🌾 北海道・洋芝専用ルール 】 が選択されています。")
    else:
        active_selected_rule = load_saved_rules(RULE_GENERAL_FILE, DEFAULT_GENERAL_RULES)
        st.info("💡 現在 【 🏇 平場・G2・G3専用ルール（古馬・混合） 】 が選択されています。")

    # 💡 以下の【穴馬一撃ピックアップ規定】を追加して active_selected_rule の先頭へ結合！
    # --------------------------------------------------
    # 🎯 メンバー展開適合・縦横比較 ＆ 多角的立体解析規定（完全網羅版）
    # --------------------------------------------------
    ana_instruction = DEFAULT_ANA_INSTRUCTION
    active_selected_rule = ana_instruction + active_selected_rule

    st.divider()

    st.subheader("📁 レースデータの蓄積・下書き管理")

    upload_mode = st.radio(
        "運用モードを選択してください：",
        [
            "📥 金〜日曜のデータを段階的に下書き保存・一括解析",
            "⚡ 今日届いたデータで直接解析（単発実行）",
        ],
        horizontal=True,
    )

    draft_race_name = ""
    draft_choice = ""
    existing_drafts = list_draft_races()

    if "段階的" in upload_mode:
        draft_col1, draft_col2 = st.columns([1.5, 1])

        with draft_col1:
            default_idx = 0
            if "selected_draft_race" in st.session_state and st.session_state["selected_draft_race"] in existing_drafts:
                default_idx = existing_drafts.index(st.session_state["selected_draft_race"]) + 1

            draft_choice = st.selectbox(
                "📂 保存・編集する対象レースを選択（新規または既存）：",
                ["✨ 【新規レースとして保存（馬柱からレース名自動判定）】"] + existing_drafts,
                index=default_idx,
                key="draft_race_select_box"
            )
            
            if draft_choice == "✨ 【新規レースとして保存（馬柱からレース名自動判定）】":
                draft_race_name = st.text_input(
                    "✏️ レース名を手動指定する場合（※空欄ならファイル名から自動設定されます）",
                    "",
                )
                display_target_name = draft_race_name.strip() if draft_race_name.strip() else "✨ 新規レース（自動判定）"
            else:
                draft_race_name = draft_choice
                display_target_name = draft_choice

            st.info(f"🎯 **現在の操作対象:** ` {display_target_name} `")

        with draft_col2:
            if draft_race_name and draft_race_name not in [
                "✨ 【新規レースとして保存（馬柱からレース名自動判定）】",
                "",
            ]:
                st.write("📦 **選択中レースの蓄積状況**")
                saved_items = list_draft_files(draft_race_name)
                if saved_items:
                    st.success(f"保存済みファイル: {len(saved_items)}件")
                    with st.expander("保存中のファイル一覧・個別削除", expanded=True):
                        for item in saved_items:
                            st.caption(f"・{item['label']}")
                        st.write("")

                        label_to_save = {item["label"]: item["save_fname"] for item in saved_items}
                        draft_del_ver = st.session_state.get("draft_del_ver", 0)
                        selected_labels = st.multiselect(
                            "削除するファイルを選択（複数選択OK）",
                            options=list(label_to_save.keys()),
                            placeholder="消したいファイルを選んでください",
                            key=f"del_files_{draft_race_name}_{draft_del_ver}",
                        )
                        if st.button(
                            "🗑️ 選択したファイルを削除",
                            use_container_width=True,
                            disabled=not selected_labels,
                            key=f"btn_del_files_{draft_race_name}_{draft_del_ver}",
                        ):
                            target_fnames = [label_to_save[lbl] for lbl in selected_labels]
                            del_cnt = delete_draft_files(draft_race_name, target_fnames)
                            if del_cnt > 0:
                                st.session_state["draft_del_ver"] = draft_del_ver + 1
                                st.session_state["selected_draft_race"] = draft_race_name
                                st.toast(f"🗑️ {del_cnt}件のファイルを下書きから削除しました！")
                                st.rerun()
                            else:
                                st.warning("⚠️ 削除対象のファイルが見つかりませんでした。")
                else:
                    st.caption("まだ保存されているファイルはありません。")

    st.divider()
    st.subheader("📂 データのアップロード (.txt / .csv / .pdf / .png / .jpg / .jpeg / URL)")

    uploader_ver = st.session_state.get("uploader_key_ver", 0)

    files_group1 = st.file_uploader(
        "1. レース資料一括アップロード（出馬表・枠順・血統・調教・馬場傾向・その他すべてまとめて選択OK）",
        type=["txt", "csv", "pdf", "png", "jpg", "jpeg"],
        accept_multiple_files=True,
        key=f"fg1_{uploader_ver}",
    )
    files_group2 = []
    files_group3 = []
    files_group4 = []

    pdf_page_opt = st.radio(
        "📄 競馬ブックPDFの読み込み範囲",
        ["1ページ目のみ（推奨）", "全ページ読み込む"],
        index=0,
        key="pdf_page_opt",
    )

    st.write("")
    urls_group5_input = st.text_area(
        "🔗 2. プロ予想・YouTube・Web参考URL（改行して複数貼り付けOK）",
        height=90,
        placeholder="https://www.youtube.com/watch?v=...\nhttps://note.com/...",
        key=f"ug5_{uploader_ver}",
    )

    st.divider()

    if "段階的" in upload_mode:
        btn_col1, btn_col2, btn_col3 = st.columns([1.2, 1.5, 1])

        with btn_col1:
            if st.button("💾 今回のデータを下書き保存する", use_container_width=True):
                if (
                    not files_group1
                    and not files_group2
                    and not files_group3
                    and not files_group4
                    and not urls_group5_input.strip()
                ):
                    st.warning("⚠️ 追加保存するファイルまたはURLを入力してください！")
                else:
                    with st.spinner("💾 ファイル・データを下書き保存中..."):
                        target_name = draft_race_name.strip() if draft_race_name and draft_race_name.strip() else ""
                        try:
                            saved_c, actual_draft_name = save_draft_data(
                                target_name,
                                files_group1,
                                files_group2,
                                files_group3,
                                files_group4,
                                urls_group5_input,
                            )
                            st.session_state["uploader_key_ver"] = st.session_state.get("uploader_key_ver", 0) + 1
                            st.session_state["selected_draft_race"] = actual_draft_name
                            st.session_state.pop("analyzed_df", None)
                            st.toast(f"🎉 レース「{actual_draft_name}」にデータ（ファイル{saved_c}件/URL）を下書き保存しました！")
                            st.rerun()
                        except Exception as e:
                            st.error(f"❌ 保存中にエラーが発生しました: {e}")

        with btn_col2:
            if st.button(
                "🔥 蓄積された全データでAI一括解析を実行", use_container_width=True
            ):
                active_key = load_api_key()
                if not active_key:
                    st.error("⚠️ Gemini API Key が設定されていません。右上「⚙️ 設定 (☰)」で入力してください！")
                else:
                    pdf_opt_val = (
                        "1ページ目のみ"
                        if "1ページ目のみ" in pdf_page_opt
                        else "全ページ"
                    )

                    target_draft = (
                        draft_race_name
                        if (
                            draft_race_name
                            and draft_choice
                            != "✨ 【新規レースとして保存（馬柱からレース名自動判定）】"
                        )
                        else ""
                    )
                    dt1, dp1, dt2, dp2, dt3, dp3, dt4, dp4, dt5, _ = (
                        load_draft_data(target_draft, pdf_page_option=pdf_opt_val)
                        if target_draft
                        else ("", [], "", [], "", [], "", [], "", [])
                    )

                    nt1, np1 = prepare_file_parts(
                        files_group1, pdf_page_option=pdf_opt_val
                    )
                    nt2, np2 = prepare_file_parts(
                        files_group2, pdf_page_option=pdf_opt_val
                    )
                    nt3, np3 = prepare_file_parts(
                        files_group3, pdf_page_option=pdf_opt_val
                    )
                    nt4, np4 = prepare_file_parts(
                        files_group4, pdf_page_option=pdf_opt_val
                    )
                    nt5 = process_multiple_urls(urls_group5_input)

                    comb_t1 = dt1 + "\n" + nt1
                    comb_p1 = dp1 + np1
                    comb_t2 = dt2 + "\n" + nt2
                    comb_p2 = dp2 + np2
                    comb_t3 = dt3 + "\n" + nt3
                    comb_p3 = dp3 + np3
                    comb_t4 = dt4 + "\n" + nt4
                    comb_p4 = dp4 + np4
                    comb_t5 = dt5 + "\n" + nt5

                    if (
                        not comb_t1.strip()
                        and not comb_t2.strip()
                        and not comb_t3.strip()
                        and not comb_t4.strip()
                        and not comb_p1
                        and not comb_p2
                        and not comb_p3
                        and not comb_p4
                    ):
                        st.warning(
                            "⚠️ 解析対象のデータが見つかりません。ファイルをアップロードするか、下書きデータを保存してください。"
                        )
                    else:
                        with st.spinner(
                            "🏇 馬柱・出馬表からレース名を自動取得しつつ、全データでAI一括解析中..."
                        ):
                            try:
                                result_text = analyze_data_with_gemini(
                                    active_key,
                                    active_selected_rule,
                                    comb_t1,
                                    comb_p1,
                                    comb_t2,
                                    comb_p2,
                                    comb_t3,
                                    comb_p3,
                                    comb_t4,
                                    comb_p4,
                                    comb_t5,
                                    selected_model,
                                )
                                df = parse_json_ai_output(result_text)
                                if not df.empty and "総合スコア" in df.columns:
                                    df["総合スコア"] = (
                                        pd.to_numeric(df["総合スコア"], errors="coerce")
                                        .fillna(0)
                                        .astype(int)
                                    )
                                    df = df.sort_values(
                                        by="総合スコア", ascending=False
                                    ).reset_index(drop=True)

                                    # 💡 【完全自動整形】ダミー名を完全排除し、20XXXXXX_レース名_GX 形式を絶対強制生成
                                    import datetime
                                    ai_race_title = str(df["レース名"].iloc[0]).strip() if ("レース名" in df.columns and not df.empty) else ""
                                    
                                    # 「20261008_競馬解析_OP」などのダミー名を排除
                                    if "競馬解析" in ai_race_title or "準備中レース" in ai_race_title:
                                        ai_race_title = ""

                                    # ① AIが正しい「20XXXXXX_...」形式を出力している場合
                                    if ai_race_title and re.match(r"^20\d{6}_", ai_race_title):
                                        final_race_title = ai_race_title
                                    else:
                                        # ② 本文・下書き名・AI出力から日付（8桁）を探す（見つからなければ本日の日付）
                                        date_match = re.search(r"20\d{6}", comb_t1) or re.search(r"20\d{6}", ai_race_title) or re.search(r"20\d{6}", target_draft)
                                        date_str = date_match.group(0) if date_match else time.strftime("%Y%m%d")

                                        # ③ ベースとなるレース名の取得（AI抽出 ➔ 下書き名 ➔ ファイル名 ➔ 本文検索 の順で完全自動救出！）
                                        base_name = target_draft if (target_draft and target_draft.strip() and not target_draft.startswith("✨")) else ai_race_title
                                        base_name = re.sub(r"^20\d{6}_?", "", base_name).strip()
                                        base_name = re.sub(r"_(G[1-3]|Jpn[1-3]|OP|L)$", "", base_name, flags=re.IGNORECASE).strip()
                                        
                                        if not base_name or "レース解析" in base_name or "競馬解析" in base_name:
                                            # ファイル名からレース名を自動救出
                                            fname_detected = detect_simple_race_name(files_group1, files_group2, files_group3, files_group4)
                                            if fname_detected and "準備中レース" not in fname_detected:
                                                base_name = fname_detected
                                            else:
                                                # 本文から「〇〇ステークス」「〇〇賞」「〇〇C」などを自動検索
                                                m_race = re.search(r"([一-龠ぁ-ゔァ-ヴーa-zA-Z0-9]+(?:ステークス|カップ|賞|記念|S|C|特別|オープン|OP))", comb_t1)
                                                base_name = m_race.group(1) if m_race else "未命名レース"

                                        # ④ グレードの自動判定と結合
                                        grade_str = detect_race_grade(base_name)
                                        final_race_title = f"{date_str}_{base_name}_{grade_str}"

                                    # 💡 全データフレームの「レース名」列を綺麗に一括統一！
                                    df["レース名"] = final_race_title
                                    df["評価ルール"] = rule_type
                                    df = sanitize_dataframe_columns(df, enforce_kiri_policy=True)

                                    auto_race_title = final_race_title

                                    save_to_db(df)

                                    if target_draft:
                                        delete_draft(target_draft)
                                        if "selected_draft_race" in st.session_state:
                                            del st.session_state["selected_draft_race"]

                                    st.session_state["analyzed_df"] = df
                                    st.session_state["analysis_success_msg"] = (
                                        f"🎉 【{auto_race_title}】の自動解析が完了し、データベースに保存されました！"
                                    )
                                    st.rerun()
                                else:
                                    st.error(
                                        "⚠️ 解析結果から出走馬データを抽出できませんでした。"
                                    )
                            except Exception as e:
                                st.error(f"❌ 解析中にエラーが発生しました: {e}")

        with btn_col3:
            if st.button("🗑️ この下書きを削除", use_container_width=True):
                if draft_race_name and draft_race_name not in [
                    "✨ 【新規レースとして保存（馬柱からレース名自動判定）】",
                    "",
                ]:
                    with st.spinner("🗑️ 下書きデータを削除中..."):
                        delete_draft(draft_race_name)
                        if "selected_draft_race" in st.session_state:
                            del st.session_state["selected_draft_race"]
                        st.toast(f"🗑️ レース「{draft_race_name}」の下書きデータを削除しました！")
                        st.session_state.pop("analyzed_df", None)
                        st.rerun()

    else:
        if st.button("🔥 AI分析を実行する", use_container_width=True):
            active_key = load_api_key()
            if not active_key:
                st.error("⚠️ Gemini API Key が設定されていません。右上「⚙️ 設定 (☰)」で入力してください！")
            elif (
                not files_group1
                and not files_group2
                and not files_group3
                and not files_group4
                and not urls_group5_input.strip()
            ):
                st.warning(
                    "⚠️ 解析するデータファイルまたはURLを1つ以上入力してください！"
                )
            else:
                with st.spinner(
                    "🏇 馬柱からレース名（YYYYMMDD_レース名_グレード）を自動取得して解析中..."
                ):
                    try:
                        pdf_opt_val = (
                            "1ページ目のみ"
                            if "1ページ目のみ" in pdf_page_opt
                            else "全ページ"
                        )

                        t1, p1 = prepare_file_parts(
                            files_group1, pdf_page_option=pdf_opt_val
                        )
                        t2, p2 = prepare_file_parts(
                            files_group2, pdf_page_option=pdf_opt_val
                        )
                        t3, p3 = prepare_file_parts(
                            files_group3, pdf_page_option=pdf_opt_val
                        )
                        t4, p4 = prepare_file_parts(
                            files_group4, pdf_page_option=pdf_opt_val
                        )
                        t5 = process_multiple_urls(urls_group5_input)

                        result_text = analyze_data_with_gemini(
                            active_key,
                            active_selected_rule,
                            t1,
                            p1,
                            t2,
                            p2,
                            t3,
                            p3,
                            t4,
                            p4,
                            t5,
                            selected_model,
                        )

                        df = parse_json_ai_output(result_text)

                        if not df.empty and "総合スコア" in df.columns:
                            df["総合スコア"] = (
                                pd.to_numeric(df["総合スコア"], errors="coerce")
                                .fillna(0)
                                .astype(int)
                            )
                            df = df.sort_values(
                                by="総合スコア", ascending=False
                            ).reset_index(drop=True)

                            # 💡 単発解析時も 20XXXXXX_レース名_GX 形式へ強制一括整形
                            ai_race_title = str(df["レース名"].iloc[0]).strip() if ("レース名" in df.columns and not df.empty) else ""
                            
                            if "競馬解析" in ai_race_title or "準備中レース" in ai_race_title:
                                ai_race_title = ""

                            if ai_race_title and re.match(r"^20\d{6}_", ai_race_title):
                                final_race_title = ai_race_title
                            else:
                                date_match = re.search(r"20\d{6}", t1) or re.search(r"20\d{6}", ai_race_title)
                                date_str = date_match.group(0) if date_match else time.strftime("%Y%m%d")

                                base_name = re.sub(r"^20\d{6}_?", "", ai_race_title).strip() if ai_race_title else ""
                                base_name = re.sub(r"_(G[1-3]|Jpn[1-3]|OP|L)$", "", base_name, flags=re.IGNORECASE).strip()
                                
                                if not base_name or "レース解析" in base_name or "競馬解析" in base_name:
                                    fname_detected = detect_simple_race_name(files_group1, files_group2, files_group3, files_group4)
                                    if fname_detected and "準備中レース" not in fname_detected:
                                        base_name = fname_detected
                                    else:
                                        m_race = re.search(r"([一-龠ぁ-ゔァ-ヴーa-zA-Z0-9]+(?:ステークス|カップ|賞|記念|S|C|特別|オープン|OP))", t1)
                                        base_name = m_race.group(1) if m_race else "未命名レース"

                                grade_str = detect_race_grade(base_name)
                                final_race_title = f"{date_str}_{base_name}_{grade_str}"

                            df["レース名"] = final_race_title
                            df["評価ルール"] = rule_type
                            df = sanitize_dataframe_columns(df, enforce_kiri_policy=True)

                            auto_race_title = final_race_title

                            save_to_db(df)

                            st.session_state["analyzed_df"] = df
                            st.session_state["analysis_success_msg"] = (
                                f"🎉 【{auto_race_title}】の自動解析が完了し、データベースに保存されました！"
                            )
                            st.rerun()
                        else:
                            st.error(
                                "⚠️ アップロードされたデータから出走馬を検出できませんでした。"
                            )

                    except Exception as e:
                        st.error(f"❌ 解析中にエラーが発生しました:\n{e}")

    if (
        "analyzed_df" in st.session_state
        and not st.session_state["analyzed_df"].empty
    ):
        st.divider()
        if (
            "analysis_success_msg" in st.session_state
            and st.session_state["analysis_success_msg"]
        ):
            st.success(st.session_state["analysis_success_msg"])

        render_race_evaluation_view(
            st.session_state["analyzed_df"], is_viewer_mode=False, show_chat=True
        )


# --------------------------------------------------
# 🏇 2. 現地観戦用（勝負5R厳選） メニュー UI
# --------------------------------------------------

elif selected_menu == "🏇 現地観戦用（勝負5R厳選）":
    st.info("💡 **【🤖 レース別ルール自動判別モード（全自動）】** 蓄積された各レースのデータ（2歳/3歳/G1/洋芝/平場等）をAIが全自動解析し、レースごとに最適なルールを適用して勝負5Rを厳選します。")
    
    active_selected_rule = "🤖 AIによるレース別ルール自動判別モード"
    active_key = load_api_key()
    render_field_mode_ui(active_key, active_selected_rule, selected_model)


elif selected_menu == "⚙️ ルール管理・アップデート":
    st.subheader("⚙️ 解析ルールの管理・アップデート")
    st.write(
        "「G1専用」「平場・G2・G3」「北海道・洋芝」「2歳G1」「2歳G2・G3」「3歳G1」「3歳G2・G3」の各ルールテキストをアップロード＆保存して更新できます。"
    )

    sub_tab1, sub_tab2, sub_tab3, sub_tab4, sub_tab5, sub_tab6, sub_tab7, sub_tab8 = st.tabs([
        "🏆 G1専用(古馬/混合)",
        "🏇 平場・G2・G3(古馬/混合)",
        "🌾 北海道・洋芝専用",
        "👶 2歳G1専用",
        "👶 2歳G2・G3専用",
        "🐴 3歳G1専用",
        "🐴 3歳G2・G3専用",
        "🐎 地方交流重賞(Jpn)",
    ])

    # 1. G1専用ルール(古馬/混合)
    with sub_tab1:
        st.markdown("#### 🏆 G1専用ルール（古馬/混合）のアップロード ＆ 保存")
        current_g1_rule = load_saved_rules(RULE_G1_FILE, DEFAULT_G1_RULES)
        col_g1_1, col_g1_2 = st.columns([2, 1])
        with col_g1_1:
            up_g1 = st.file_uploader("📂 G1用ルールテキスト (.txt) を選択", type=["txt"], key="up_g1_file_v5")
            if up_g1 is not None:
                uploaded_g1_text = up_g1.read().decode("utf-8", errors="ignore")
                if uploaded_g1_text.strip() and uploaded_g1_text != st.session_state.get("last_up_g1_text"):
                    save_rules_to_file(RULE_G1_FILE, uploaded_g1_text)
                    st.session_state["g1_rule_area_input"] = uploaded_g1_text
                    st.session_state["last_up_g1_text"] = uploaded_g1_text
                    st.toast("🎉 アップロードしたG1ルールを自動読み込み＆保存しました！")
                    st.rerun()
        with col_g1_2:
            st.write("")
            if st.button("🔄 G1初期ルールに戻す", key="btn_g1_def_v5", use_container_width=True):
                save_rules_to_file(RULE_G1_FILE, DEFAULT_G1_RULES)
                st.session_state["g1_rule_area_input"] = DEFAULT_G1_RULES
                st.session_state.pop("last_up_g1_text", None)
                st.toast("🔄 G1初期ルールにリセットしました！")
                st.rerun()

        if "g1_rule_area_input" not in st.session_state:
            st.session_state["g1_rule_area_input"] = current_g1_rule

        g1_input_text = st.text_area("G1専用ルールテキスト（直接編集可能）", height=300, key="g1_rule_area_input")
        if st.button("💾 G1専用ルールとして更新・保存する", use_container_width=True, key="save_g1_btn_v5"):
            if g1_input_text.strip():
                save_rules_to_file(RULE_G1_FILE, g1_input_text)
                st.toast("🎉 G1専用ルールを更新・保存しました！")
            else:
                st.error("⚠️ 空のルールは保存できません。")

    # 2. 平場・G2・G3専用ルール(古馬/混合)
    with sub_tab2:
        st.markdown("#### 🏇 平場・G2・G3専用ルール（古馬/混合）のアップロード ＆ 保存")
        current_gen_rule = load_saved_rules(RULE_GENERAL_FILE, DEFAULT_GENERAL_RULES)
        col_gen_1, col_gen_2 = st.columns([2, 1])
        with col_gen_1:
            up_gen = st.file_uploader("📂 平場・G2・G3用ルールテキスト (.txt) を選択", type=["txt"], key="up_gen_file_v5")
            if up_gen is not None:
                uploaded_gen_text = up_gen.read().decode("utf-8", errors="ignore")
                if uploaded_gen_text.strip() and uploaded_gen_text != st.session_state.get("last_up_gen_text"):
                    save_rules_to_file(RULE_GENERAL_FILE, uploaded_gen_text)
                    st.session_state["gen_rule_area_input"] = uploaded_gen_text
                    st.session_state["last_up_gen_text"] = uploaded_gen_text
                    st.toast("🎉 アップロードした平場・G2・G3ルールを自動読み込み＆保存しました！")
                    st.rerun()
        with col_gen_2:
            st.write("")
            if st.button("🔄 平場・G2・G3初期ルールに戻す", key="btn_gen_def_v5", use_container_width=True):
                save_rules_to_file(RULE_GENERAL_FILE, DEFAULT_GENERAL_RULES)
                st.session_state["gen_rule_area_input"] = DEFAULT_GENERAL_RULES
                st.session_state.pop("last_up_gen_text", None)
                st.toast("🔄 平場・G2・G3初期ルールにリセットしました！")
                st.rerun()

        if "gen_rule_area_input" not in st.session_state:
            st.session_state["gen_rule_area_input"] = current_gen_rule

        gen_input_text = st.text_area("平場・G2・G3専用ルールテキスト（直接編集可能）", height=300, key="gen_rule_area_input")
        if st.button("💾 平場・G2・G3専用ルールとして更新・保存する", use_container_width=True, key="save_gen_btn_v5"):
            if gen_input_text.strip():
                save_rules_to_file(RULE_GENERAL_FILE, gen_input_text)
                st.toast("🎉 平場・G2・G3専用ルールを更新・保存しました！")
            else:
                st.error("⚠️ 空のルールは保存できません。")

    # 3. 北海道・洋芝専用ルール
    with sub_tab3:
        st.markdown("#### 🌾 北海道・洋芝専用ルールのアップロード ＆ 保存")
        current_hok_rule = load_saved_rules(RULE_HOKKAIDO_FILE, DEFAULT_HOKKAIDO_RULES)
        col_hok_1, col_hok_2 = st.columns([2, 1])
        with col_hok_1:
            up_hok = st.file_uploader("📂 北海道・洋芝用ルールテキスト (.txt) を選択", type=["txt"], key="up_hok_file_v5")
            if up_hok is not None:
                uploaded_hok_text = up_hok.read().decode("utf-8", errors="ignore")
                if uploaded_hok_text.strip() and uploaded_hok_text != st.session_state.get("last_up_hok_text"):
                    save_rules_to_file(RULE_HOKKAIDO_FILE, uploaded_hok_text)
                    st.session_state["hok_rule_area_input"] = uploaded_hok_text
                    st.session_state["last_up_hok_text"] = uploaded_hok_text
                    st.toast("🎉 アップロードした北海道・洋芝ルールを自動読み込み＆保存しました！")
                    st.rerun()
        with col_hok_2:
            st.write("")
            if st.button("🔄 北海道・洋芝初期ルールに戻す", key="btn_hok_def_v5", use_container_width=True):
                save_rules_to_file(RULE_HOKKAIDO_FILE, DEFAULT_HOKKAIDO_RULES)
                st.session_state["hok_rule_area_input"] = DEFAULT_HOKKAIDO_RULES
                st.session_state.pop("last_up_hok_text", None)
                st.toast("🔄 北海道・洋芝初期ルールにリセットしました！")
                st.rerun()

        if "hok_rule_area_input" not in st.session_state:
            st.session_state["hok_rule_area_input"] = current_hok_rule

        hok_input_text = st.text_area("北海道・洋芝専用ルールテキスト（直接編集可能）", height=300, key="hok_rule_area_input")
        if st.button("💾 北海道・洋芝専用ルールとして更新・保存する", use_container_width=True, key="save_hok_btn_v5"):
            if hok_input_text.strip():
                save_rules_to_file(RULE_HOKKAIDO_FILE, hok_input_text)
                st.toast("🎉 北海道・洋芝専用ルールを更新・保存しました！")
            else:
                st.error("⚠️ 空のルールは保存できません。")

    # 4. 2歳G1専用ルール
    with sub_tab4:
        st.markdown("#### 👶 2歳G1専用ルールのアップロード ＆ 保存")
        current_2yo_g1_rule = load_saved_rules(RULE_2YO_G1_FILE, DEFAULT_2YO_G1_RULES)
        col_2g1_1, col_2g1_2 = st.columns([2, 1])
        with col_2g1_1:
            up_2g1 = st.file_uploader("📂 2歳G1用ルールテキスト (.txt) を選択", type=["txt"], key="up_2g1_file_v5")
            if up_2g1 is not None:
                uploaded_2g1_text = up_2g1.read().decode("utf-8", errors="ignore")
                if uploaded_2g1_text.strip() and uploaded_2g1_text != st.session_state.get("last_up_2g1_text"):
                    save_rules_to_file(RULE_2YO_G1_FILE, uploaded_2g1_text)
                    st.session_state["2g1_rule_area_input"] = uploaded_2g1_text
                    st.session_state["last_up_2g1_text"] = uploaded_2g1_text
                    st.toast("🎉 アップロードした2歳G1ルールを自動読み込み＆保存しました！")
                    st.rerun()
        with col_2g1_2:
            st.write("")
            if st.button("🔄 2歳G1初期ルールに戻す", key="btn_2g1_def_v5", use_container_width=True):
                save_rules_to_file(RULE_2YO_G1_FILE, DEFAULT_2YO_G1_RULES)
                st.session_state["2g1_rule_area_input"] = DEFAULT_2YO_G1_RULES
                st.session_state.pop("last_up_2g1_text", None)
                st.toast("🔄 2歳G1初期ルールにリセットしました！")
                st.rerun()

        if "2g1_rule_area_input" not in st.session_state:
            st.session_state["2g1_rule_area_input"] = current_2yo_g1_rule

        two_g1_input_text = st.text_area("2歳G1専用ルールテキスト（直接編集可能）", height=300, key="2g1_rule_area_input")
        if st.button("💾 2歳G1専用ルールとして更新・保存する", use_container_width=True, key="save_2g1_btn_v5"):
            if two_g1_input_text.strip():
                save_rules_to_file(RULE_2YO_G1_FILE, two_g1_input_text)
                st.toast("🎉 2歳G1専用ルールを更新・保存しました！")
            else:
                st.error("⚠️ 空のルールは保存できません。")

    # 5. 2歳G2・G3専用ルール
    with sub_tab5:
        st.markdown("#### 👶 2歳G2・G3専用ルールのアップロード ＆ 保存")
        current_2yo_gen_rule = load_saved_rules(RULE_2YO_GEN_FILE, DEFAULT_2YO_GEN_RULES)
        col_2gen_1, col_2gen_2 = st.columns([2, 1])
        with col_2gen_1:
            up_2gen = st.file_uploader("📂 2歳G2・G3用ルールテキスト (.txt) を選択", type=["txt"], key="up_2gen_file_v5")
            if up_2gen is not None:
                uploaded_2gen_text = up_2gen.read().decode("utf-8", errors="ignore")
                if uploaded_2gen_text.strip() and uploaded_2gen_text != st.session_state.get("last_up_2gen_text"):
                    save_rules_to_file(RULE_2YO_GEN_FILE, uploaded_2gen_text)
                    st.session_state["2gen_rule_area_input"] = uploaded_2gen_text
                    st.session_state["last_up_2gen_text"] = uploaded_2gen_text
                    st.toast("🎉 アップロードした2歳G2・G3ルールを自動読み込み＆保存しました！")
                    st.rerun()
        with col_2gen_2:
            st.write("")
            if st.button("🔄 2歳G2・G3初期ルールに戻す", key="btn_2gen_def_v5", use_container_width=True):
                save_rules_to_file(RULE_2YO_GEN_FILE, DEFAULT_2YO_GEN_RULES)
                st.session_state["2gen_rule_area_input"] = DEFAULT_2YO_GEN_RULES
                st.session_state.pop("last_up_2gen_text", None)
                st.toast("🔄 2歳G2・G3初期ルールにリセットしました！")
                st.rerun()

        if "2gen_rule_area_input" not in st.session_state:
            st.session_state["2gen_rule_area_input"] = current_2yo_gen_rule

        two_gen_input_text = st.text_area("2歳G2・G3専用ルールテキスト（直接編集可能）", height=300, key="2gen_rule_area_input")
        if st.button("💾 2歳G2・G3専用ルールとして更新・保存する", use_container_width=True, key="save_2gen_btn_v5"):
            if two_gen_input_text.strip():
                save_rules_to_file(RULE_2YO_GEN_FILE, two_gen_input_text)
                st.toast("🎉 2歳G2・G3専用ルールを更新・保存しました！")
            else:
                st.error("⚠️ 空のルールは保存できません。")

    # 6. 3歳G1専用ルール
    with sub_tab6:
        st.markdown("#### 🐴 3歳G1専用ルールのアップロード ＆ 保存")
        current_3yo_g1_rule = load_saved_rules(RULE_3YO_G1_FILE, DEFAULT_3YO_G1_RULES)
        col_3g1_1, col_3g1_2 = st.columns([2, 1])
        with col_3g1_1:
            up_3g1 = st.file_uploader("📂 3歳G1用ルールテキスト (.txt) を選択", type=["txt"], key="up_3g1_file_v5")
            if up_3g1 is not None:
                uploaded_3g1_text = up_3g1.read().decode("utf-8", errors="ignore")
                if uploaded_3g1_text.strip() and uploaded_3g1_text != st.session_state.get("last_up_3g1_text"):
                    save_rules_to_file(RULE_3YO_G1_FILE, uploaded_3g1_text)
                    st.session_state["3g1_rule_area_input"] = uploaded_3g1_text
                    st.session_state["last_up_3g1_text"] = uploaded_3g1_text
                    st.toast("🎉 アップロードした3歳G1ルールを自動読み込み＆保存しました！")
                    st.rerun()
        with col_3g1_2:
            st.write("")
            if st.button("🔄 3歳G1初期ルールに戻す", key="btn_3g1_def_v5", use_container_width=True):
                save_rules_to_file(RULE_3YO_G1_FILE, DEFAULT_3YO_G1_RULES)
                st.session_state["3g1_rule_area_input"] = DEFAULT_3YO_G1_RULES
                st.session_state.pop("last_up_3g1_text", None)
                st.toast("🔄 3歳G1初期ルールにリセットしました！")
                st.rerun()

        if "3g1_rule_area_input" not in st.session_state:
            st.session_state["3g1_rule_area_input"] = current_3yo_g1_rule

        three_g1_input_text = st.text_area("3歳G1専用ルールテキスト（直接編集可能）", height=300, key="3g1_rule_area_input")
        if st.button("💾 3歳G1専用ルールとして更新・保存する", use_container_width=True, key="save_3g1_btn_v5"):
            if three_g1_input_text.strip():
                save_rules_to_file(RULE_3YO_G1_FILE, three_g1_input_text)
                st.toast("🎉 3歳G1専用ルールを更新・保存しました！")
            else:
                st.error("⚠️ 空のルールは保存できません。")

    # 7. 3歳G2・G3専用ルール
    with sub_tab7:
        st.markdown("#### 🐴 3歳G2・G3専用ルールのアップロード ＆ 保存")
        current_3yo_gen_rule = load_saved_rules(RULE_3YO_GEN_FILE, DEFAULT_3YO_GEN_RULES)
        col_3gen_1, col_3gen_2 = st.columns([2, 1])
        with col_3gen_1:
            up_3gen = st.file_uploader("📂 3歳G2・G3用ルールテキスト (.txt) を選択", type=["txt"], key="up_3gen_file_v5")
            if up_3gen is not None:
                uploaded_3gen_text = up_3gen.read().decode("utf-8", errors="ignore")
                if uploaded_3gen_text.strip() and uploaded_3gen_text != st.session_state.get("last_up_3gen_text"):
                    save_rules_to_file(RULE_3YO_GEN_FILE, uploaded_3gen_text)
                    st.session_state["3gen_rule_area_input"] = uploaded_3gen_text
                    st.session_state["last_up_3gen_text"] = uploaded_3gen_text
                    st.toast("🎉 アップロードした3歳G2・G3ルールを自動読み込み＆保存しました！")
                    st.rerun()
        with col_3gen_2:
            st.write("")
            if st.button("🔄 3歳G2・G3初期ルールに戻す", key="btn_3gen_def_v5", use_container_width=True):
                save_rules_to_file(RULE_3YO_GEN_FILE, DEFAULT_3YO_GEN_RULES)
                st.session_state["3gen_rule_area_input"] = DEFAULT_3YO_GEN_RULES
                st.session_state.pop("last_up_3gen_text", None)
                st.toast("🔄 3歳G2・G3初期ルールにリセットしました！")
                st.rerun()

        if "3gen_rule_area_input" not in st.session_state:
            st.session_state["3gen_rule_area_input"] = current_3yo_gen_rule

        three_gen_input_text = st.text_area("3歳G2・G3専用ルールテキスト（直接編集可能）", height=300, key="3gen_rule_area_input")
        if st.button("💾 3歳G2・G3専用ルールとして更新・保存する", use_container_width=True, key="save_3gen_btn_v5"):
            if three_gen_input_text.strip():
                save_rules_to_file(RULE_3YO_GEN_FILE, three_gen_input_text)
                st.toast("🎉 3歳G2・G3専用ルールを更新・保存しました！")
            else:
                st.error("⚠️ 空のルールは保存できません。")

    # 8. 地方交流重賞(Jpn)専用ルール
    with sub_tab8:
        st.markdown("#### 🐎 地方交流重賞(Jpn)専用ルールのアップロード ＆ 保存")
        current_jpn_rule = load_saved_rules(RULE_JPN_FILE, DEFAULT_JPN_RULES)
        col_jpn_1, col_jpn_2 = st.columns([2, 1])
        with col_jpn_1:
            up_jpn = st.file_uploader("📂 地方交流重賞用ルールテキスト (.txt) を選択", type=["txt"], key="up_jpn_file_v5")
            if up_jpn is not None:
                uploaded_jpn_text = up_jpn.read().decode("utf-8", errors="ignore")
                if uploaded_jpn_text.strip() and uploaded_jpn_text != st.session_state.get("last_up_jpn_text"):
                    save_rules_to_file(RULE_JPN_FILE, uploaded_jpn_text)
                    st.session_state["jpn_rule_area_input"] = uploaded_jpn_text
                    st.session_state["last_up_jpn_text"] = uploaded_jpn_text
                    st.toast("🎉 アップロードした地方交流重賞ルールを自動読み込み＆保存しました！")
                    st.rerun()
        with col_jpn_2:
            st.write("")
            if st.button("🔄 地方交流重賞初期ルールに戻す", key="btn_jpn_def_v5", use_container_width=True):
                save_rules_to_file(RULE_JPN_FILE, DEFAULT_JPN_RULES)
                st.session_state["jpn_rule_area_input"] = DEFAULT_JPN_RULES
                st.session_state.pop("last_up_jpn_text", None)
                st.toast("🔄 地方交流重賞初期ルールにリセットしました！")
                st.rerun()

        if "jpn_rule_area_input" not in st.session_state:
            st.session_state["jpn_rule_area_input"] = current_jpn_rule

        jpn_input_text = st.text_area("地方交流重賞専用ルールテキスト（直接編集可能）", height=300, key="jpn_rule_area_input")
        if st.button("💾 地方交流重賞専用ルールとして更新・保存する", use_container_width=True, key="save_jpn_btn_v5"):
            if jpn_input_text.strip():
                save_rules_to_file(RULE_JPN_FILE, jpn_input_text)
                st.toast("🎉 地方交流重賞専用ルールを更新・保存しました！")
            else:
                st.error("⚠️ 空のルールは保存できません。")


# --------------------------------------------------
# 🔄 4. 回顧・精度検証 メニュー
# --------------------------------------------------

elif selected_menu == "🔄 回顧・精度検証":
    st.subheader("🔄 レース後回顧 ＆ 全着順自動照合 ＆ ルール自動検証")
    db_df = load_db(selected_year="全期間")
    # 📦 ルール改修プール管理パネル（複数レース溜まっている場合の表示＆手動統合）
    current_pool = load_rule_pool()
    active_pool_entries = {k: v for k, v in current_pool.items() if v}
    if active_pool_entries:
        total_pooled_cnt = sum(len(v) for v in active_pool_entries.values())
        with st.expander(
            f"📦 ルール改修プール待機中（合計 {total_pooled_cnt} レース分がガッチャンコ待機中）",
            expanded=True,
        ):
            st.info(
                "💡 同じルールの未回顧レースが残っているため、改修案が一時プールされています。全レース回顧完了時に自動で統合されますが、下のボタンから今すぐ手動統合もできます！"
            )
            for p_rule_file, p_items in active_pool_entries.items():
                _, p_def_rule, p_label = resolve_rule_info_for_race("", p_items[0].get("rule_label", ""))
                if not p_items[0].get("rule_label"):
                    # ファイル名からラベル逆引き
                    label_map = {
                        RULE_G1_FILE: "🏆 G1専用ルール（古馬・混合）",
                        RULE_2YO_G1_FILE: "👶 2歳G1専用ルール",
                        RULE_2YO_GEN_FILE: "👶 2歳G2・G3専用ルール",
                        RULE_3YO_G1_FILE: "🐴 3歳G1専用ルール",
                        RULE_3YO_GEN_FILE: "🐴 3歳G2・G3専用ルール",
                        RULE_GENERAL_FILE: "🏇 平場・G2・G3専用ルール（古馬・混合）",
                        RULE_HOKKAIDO_FILE: "🌾 北海道・洋芝専用ルール",
                        RULE_JPN_FILE: "🐎 地方交流重賞(Jpn)専用ルール",
                    }
                    p_label = label_map.get(p_rule_file, p_rule_file)

                st.markdown(f"**{p_label}**（蓄積中：**{len(p_items)}レース分**）")
                for it in p_items:
                    st.caption(f"・ `{it.get('race_name', '')}` （{it.get('saved_at', '')} プール）")

                p_col1, p_col2 = st.columns([2, 1])
                with p_col1:
                    if st.button(
                        f"🔥 {p_label} のプール（{len(p_items)}件）を今すぐガッチャンコ統合する",
                        key=f"manual_merge_{p_rule_file}",
                        use_container_width=True,
                    ):
                        active_key_m = load_api_key()
                        if not active_key_m:
                            st.error("⚠️ Gemini API Key を設定してください！")
                        else:
                            with st.spinner("🧠 プール中の全レース改修案をAIでガッチャンコ統合中..."):
                                base_rule_txt = load_saved_rules(p_rule_file, p_def_rule)
                                merged_raw = merge_pooled_rules_with_gemini(
                                    active_key_m, base_rule_txt, p_items, selected_model
                                )
                                st.session_state["merged_rule_result"] = {
                                    "rule_file": p_rule_file,
                                    "rule_label": p_label,
                                    "raw_text": merged_raw,
                                    "count": len(p_items),
                                }
                                current_pool.pop(p_rule_file, None)
                                save_rule_pool(current_pool)
                                st.rerun()
                with p_col2:
                    if st.button(
                        "🗑️ プールを破棄",
                        key=f"clear_pool_{p_rule_file}",
                        use_container_width=True,
                    ):
                        current_pool.pop(p_rule_file, None)
                        save_rule_pool(current_pool)
                        st.toast("🗑️ 該当ルールの改修プールをクリアしました！")
                        st.rerun()
                st.markdown("---")

    # ガッチャンコ統合完了結果の表示＆ワンクリック上書き保存枠
    if st.session_state.get("merged_rule_result"):
        m_res = st.session_state["merged_rule_result"]
        st.success(
            f"🎉 【{m_res['rule_label']}】全 {m_res['count']} レース分のルール改修案をガッチャンコ統合しました！"
        )
        m_raw = m_res["raw_text"].strip()
        if "---FULL_MERGED_RULE---" in m_raw:
            m_diff, m_full = m_raw.split("---FULL_MERGED_RULE---", 1)
        else:
            m_diff, m_full = m_raw, m_raw

        st.markdown("#### 📌 1. 全レース統合版・改修サマリー")
        st.code(m_diff.strip(), language="text")

        st.markdown("#### 📋 2. 完成版：バージョン更新済み 統合ルール全文")
        st.code(m_full.strip(), language="text")

        b_c1, b_c2 = st.columns([2, 1])
        with b_c1:
            if st.button(
                f"💾 この統合ルールをそのまま「{m_res['rule_label']}」へ上書き保存する",
                key="apply_merged_rule_direct",
                use_container_width=True,
            ):
                save_rules_to_file(m_res["rule_file"], m_full.strip())
                st.session_state.pop("merged_rule_result", None)
                st.success(f"✅ {m_res['rule_label']} を最新バージョンへ上書き更新し、GitHubにも保存しました！")
        with b_c2:
            if st.button("✖ 統合結果を閉じる", key="close_merged_rule_box", use_container_width=True):
                st.session_state.pop("merged_rule_result", None)
                st.rerun()
        st.divider()

    if db_df.empty:
        st.info("💡 過去馬データベースに予想データがありません。「📋 レース分析・予想」で解析を実行してください！")
    else:
        # DBに登録されている全レースリストを取得
        all_races = [str(r).strip() for r in db_df["レース名"].dropna().unique() if str(r).strip()]

        if not all_races:
            st.info("💡 対象となる予想データが存在しません。")
        else:
            default_idx = 0
            if "analyzed_df" in st.session_state and not st.session_state["analyzed_df"].empty:
                latest_race = str(st.session_state["analyzed_df"]["レース名"].iloc[0]).strip()
                if latest_race in all_races:
                    default_idx = all_races.index(latest_race)

            selected_race = st.selectbox(
                "🎯 回顧対象のレースを選択してください（※再回顧・データ上書き更新も可能）",
                all_races,
                index=default_idx
            )

            col_r1, col_r2 = st.columns(2)
            with col_r1:
                res_text_input = st.text_area(
                    "1. 結果テキストのコピペ（netkeiba/JRA結果画面等）", height=180
                )
            with col_r2:
                res_file_inputs = st.file_uploader(
                    "2. 複数ソース結果ファイル (.txt / .csv / .pdf / .png / .jpg / .jpeg 一括選択可)",
                    type=["txt", "csv", "pdf", "png", "jpg", "jpeg"],
                    accept_multiple_files=True,
                    key="recap_multi_file_uploader",
                )

            if st.button(
                "🏁 回顧 ＆ 全着順照合 ＆ ルール検証を実行する", use_container_width=True
            ):
                active_key = load_api_key()
                if not active_key:
                    st.error("⚠️ Gemini API Key が設定されていません。右上「⚙️ 設定 (☰)」で入力してください！")
                elif not res_text_input and not res_file_inputs:
                    st.warning("⚠️ 結果テキストのコピペまたはファイルを1つ以上読み込ませてください！")
                else:
                    with st.spinner(
                        "🏇 AIが全結果データを統合し、全着順を照合・深掘り長文回顧＆ルール検証中..."
                    ):
                        try:
                            raw_result = res_text_input.strip() if res_text_input else ""
                            attached_media_names = []

                            if res_file_inputs:
                                for res_file in res_file_inputs:
                                    res_file.seek(0)
                                    fname_lower = res_file.name.lower()
                                    if fname_lower.endswith(".pdf"):
                                        pdf_txt = extract_text_from_pdf(res_file, page_option="全ページ")
                                        if pdf_txt.strip():
                                            raw_result += f"\n=========================================\n【結果ファイル: {res_file.name}】\n=========================================\n" + pdf_txt
                                        attached_media_names.append(res_file.name)
                                    elif fname_lower.endswith((".txt", ".csv")):
                                        txt_data = res_file.read().decode("utf-8", errors="ignore")
                                        raw_result += f"\n=========================================\n【結果ファイル: {res_file.name}】\n=========================================\n" + txt_data
                                    elif fname_lower.endswith((".png", ".jpg", ".jpeg")):
                                        attached_media_names.append(res_file.name)

                            if attached_media_names:
                                media_note = (
                                    f"\n【添付結果画像・PDFファイル: {', '.join(attached_media_names)}】\n"
                                    "※添付された画像・PDF内のレース結果表（確定着順・馬番・馬名・単勝人気・確定オッズ・タイム・上り3F・通過順・コメント等）を視覚的に隅々まで読み取り、全頭分のデータとして統合してください。\n"
                                )
                                raw_result = (raw_result + "\n" + media_note).strip()

                            target_df = db_df[
                                db_df["レース名"].astype(str) == str(selected_race)
                            ]
                            cols = [
                                c
                                for c in [
                                    "馬番", "馬名", "総合スコア", "評価", "軸", "ヒモ", "注", "切り", "メモ",
                                ]
                                if c in target_df.columns
                            ]
                            predict_summary = target_df[cols].to_string(index=False)

                            # --- 🎯 DB保存ルールダイレクト最優先判定（横スベリ完全遮断） ---
                            saved_rule_name = ""
                            if "評価ルール" in target_df.columns and not target_df.empty:
                                valid_rules = target_df["評価ルール"].dropna().astype(str).str.strip()
                                valid_rules = valid_rules[valid_rules != ""]
                                if not valid_rules.empty:
                                    saved_rule_name = valid_rules.iloc[0]

                            rule_file, def_rule, rule_label = resolve_rule_info_for_race(
                                selected_race, saved_rule_name
                            )
                            current_rule = load_saved_rules(rule_file, def_rule)

                            prompt = (
                                "あなたは競馬予想プロフェッショナル「AI」です。\n"
                                "以下の「予想データ」「現在適用中の評価ルール」「実際のレース結果データ（複数ソース統合版）」を突き合わせ、全着順テーブル、プロ視点による詳細で長文の【本格レース回顧・見解レポート】、および【ルール改修案の自動判定】を行ってください。\n\n"
                                "【★海外G1・Web自動パトロール補足指示（重要）】\n"
                                "提供された結果データに「通過順」「ラップ・ペース詳細」「外国馬のレースぶり・陣営コメント」が不足している場合は、必ずGoogle検索を実行し、日本語（JRA-VAN Ver.World・netkeiba等）および英語（HKJC公式・Racing Post・BloodHorse等の現地レースレポート）の情報を検索・統合してください。\n"
                                "特に1〜3着馬および注目馬について、『逃げ粘り・先行抜け出し・好位差し・後方一気』のどの戦法で、直線でどの位置からどう伸びたのかを客観的事実に基づいて正確に記述してください。\n\n"
                                f"【予想データ】\n{predict_summary}\n\n"
                                f"【現在適用中の評価ルール】\n{current_rule}\n\n"
                                f"【実際のレース結果データ（複数ソース統合版）】\n{raw_result}\n\n"
                                "【出力フォーマット要求】\n"
                                "1. 提供された結果データ・ファイルから【出走全頭分】の着順・オッズ・タイム・上り3Fを1頭も省略せず、必ず以下の全頭確定着順テーブルをTSV（タブ区切り）テキストのみで出力してください（コードブロック ```tsv は含めないこと）：\n\n"
                                "確定着順\t馬番\t馬名\t単勝人気\t確定オッズ\tタイム\t上り3F\t評価\t勝因・敗因ショートメモ\n\n"
                                "※対象レースの全出走馬を1頭も漏らさず全件出力すること！\n"
                                "※「確定オッズ」および「上り3F」の数値は、5.1 や 37.6 のように小数第1位までの表示とし、5.100000 のような不要な0は絶対に出力しないでください。\n\n"
                                "2. テーブルの後に、改行して「---RESULT_MEMO---」という行をはさみ、その下に【詳細レース回顧・長文見解】を以下の5項目構成で長文かつ具体的に深掘りして出力してください：\n\n"
                                "   📌 1. 【レース全体の展開 ＆ 馬場・ペース振り返り】\n"
                                "   ・スタートから道中のペース（ハイ・ミドル・スロー）とトラックバイアス（内外・前後有利）の分析\n"
                                "   ・事前予想の展開シミュレーションとの合致点・乖離点の検証\n\n"
                                "   🏆 2. 【上位入線馬（1〜3着馬）の勝因・勝負の分かれ目】\n"
                                "   ・勝ち馬および好走馬の勝因（展開の助け、コース取り、馬場適性、騎手好判断など）の詳細見解\n\n"
                                "   ⚠️ 3. 【人気裏切り馬・凡走馬の敗因分析】\n"
                                "   ・1〜3番人気で敗れた馬や注目馬の敗因（出遅れ、展開不向き、馬場ノメり、距離限界、疲労、傷病等）を深掘り\n\n"
                                "   🎯 4. 【次走巻き返し注目馬 ＆ 危険な人気馬メモ】\n"
                                "   ・不利や展開不向きで崩れた「次走狙い目馬」\n"
                                "   ・今回展開や恵まれた枠順で激走した「次走過剰人気注意馬」\n\n"
                                "   📊 5. 【予想ロジック・指数との整合性検証】\n"
                                "   ・指数・評価（S, A, B等）通りに好走した馬の検証、および評価から外れた波乱要素の要因特定\n\n"
                                "3. 回顧コメントの後に、改行して「---RULE_UPDATE---」という行をはさみ、ルール改修案がある場合は必ず以下の【厳格な2ブロック構成】で出力してください：\n\n"
                                "【★重要規則：バージョン繰り上げ指定】\n"
                                "現在適用中のルールタイトルに記載されているバージョン（例: ver.8.3）を特定し、必ずバージョン番号を「+0.1」繰り上げたタイトル（例: ver.8.4）に改訂・ナンバリングしてください！\n\n"
                                "[ブロック1：今回の補正・改修部分のみの枠]\n"
                                "【今回追加・修正された改修案（補正内容）】\n"
                                "（例：ver.8.3 → ver.8.4 への改修点、新設・変更された箇条書き条項のみを記述）\n\n"
                                "---FULL_MERGED_RULE---\n\n"
                                "[ブロック2：バージョン繰り上げ済みのルール全文枠]\n"
                                "【◯◯専用・評価表出力ルール（ver.8.X・...）】\n"
                                "（※【最重要命令】提供された『現在適用中の評価ルール』のヘッダータイトルカテゴリ（例：【G1専用ルール...】等）を絶対に維持してください！古馬G1の回顧であるにもかかわらず『3歳G1専用』や『2歳G1専用』など全く別の年齢カテゴリのルールタイトルへ勝手に書き換えることは【厳重禁止】とします。章立て構造（■ 0. 〜 ■ 9.）を1文字も崩さず完全維持し、バージョン番号を+0.1繰り上げ、該当項目へ補正を統合した完成版全文を出力してください）\n"
                            )

                            client = genai.Client(api_key=active_key)
                            contents_list = [prompt]
                            
                            if res_file_inputs:
                                for res_file in res_file_inputs:
                                    if res_file.name.lower().endswith((".png", ".jpg", ".jpeg", ".pdf")):
                                        res_file.seek(0)
                                        mime_t = res_file.type
                                        if not mime_t or mime_t == "application/octet-stream":
                                            if res_file.name.lower().endswith(".pdf"):
                                                mime_t = "application/pdf"
                                            elif res_file.name.lower().endswith(".png"):
                                                mime_t = "image/png"
                                            elif res_file.name.lower().endswith((".jpg", ".jpeg")):
                                                mime_t = "image/jpeg"
                                        if mime_t:
                                            contents_list.append(
                                                types.Part.from_bytes(
                                                    data=res_file.read(), mime_type=mime_t
                                                )
                                            )

                            response = client.models.generate_content(
                                model=selected_model,
                                contents=contents_list,
                                config=types.GenerateContentConfig(
                                    tools=[types.Tool(google_search=types.GoogleSearch())],
                                    temperature=1.0,
                                ),
                            )
                            ai_res_out = response.text

                            tbl_part = ai_res_out
                            memo_part = "回顧コメントの抽出を完了しました。"
                            rule_update_part = (
                                "【ルール変更なし】現行ロジックのままで問題ありません。"
                            )

                            if "---RESULT_MEMO---" in ai_res_out:
                                tbl_part, rest_part = ai_res_out.split("---RESULT_MEMO---", 1)
                                if "---RULE_UPDATE---" in rest_part:
                                    memo_part, rule_update_part = rest_part.split(
                                        "---RULE_UPDATE---", 1
                                    )
                                else:
                                    memo_part = rest_part
                            elif "---RULE_UPDATE---" in ai_res_out:
                                tbl_part, rule_update_part = ai_res_out.split(
                                    "---RULE_UPDATE---", 1
                                )

                            clean_tbl = (
                                tbl_part.replace("```tsv", "").replace("```", "").strip()
                            )
                            res_df = pd.read_csv(
                                io.StringIO(clean_tbl),
                                sep="\t",
                                dtype=str,
                                on_bad_lines="skip",
                            )

                            res_df = res_df.drop(columns=["軸ヒモ切り", "人気"], errors="ignore").fillna("").replace({"None": "", "none": "", "nan": "", "NaN": ""})

                            for col_name in ["確定オッズ", "上り3F"]:
                                if col_name in res_df.columns:
                                    def clean_decimal(v):
                                        if pd.isna(v) or not str(v).strip():
                                            return ""
                                        try:
                                            val = float(str(v).strip())
                                            return f"{val:.1f}"
                                        except Exception:
                                            return str(v)
                                    res_df[col_name] = res_df[col_name].apply(clean_decimal)

                            update_db_with_recap(selected_race, res_df, memo_part)

                            def highlight_ranks(row):
                                rank_val = normalize_rank(row.get("確定着順", ""))
                                if rank_val == "1":
                                    return [
                                        "background-color: #4a3b00; color: #ffd700; font-weight: bold;"
                                    ] * len(row)
                                elif rank_val == "2":
                                    return [
                                        "background-color: #223344; color: #00ffff; font-weight: bold;"
                                    ] * len(row)
                                elif rank_val == "3":
                                    return [
                                        "background-color: #332211; color: #ffaa55; font-weight: bold;"
                                    ] * len(row)
                                return [""] * len(row)

                            st.success(
                                f"🎉 レース「{selected_race}」の複数ソース統合照合 ＆ 深掘り回顧 ＆ ルール検証が完了し、データベースに着順がプール保存されました！"
                            )

                            encoded_race = urllib.parse.quote(selected_race)
                            share_url = f"https://umael-pro.streamlit.app/?mode=share_recap&race={encoded_race}"

                            st.subheader("🔗 回顧結果の共有用URL")
                            st.code(share_url, language="text")
                            st.caption("💡 上記のURLをコピーして貼り付けることで、他のブラウザや端末からいつでもこのレースの回顧結果を直接開くことができます。")

                            calc_res_height = min(500, (len(res_df) + 1) * 35 + 38)
                            st.subheader("🏆 全着順 & 予想照合結果")
                            st.dataframe(
                                res_df.style.hide(axis="index").apply(highlight_ranks, axis=1),
                                use_container_width=True,
                                height=calc_res_height,
                                hide_index=True,
                            )

                            st.subheader("📝 詳細レース回顧・長文見解")
                            st.markdown(
                                f"""
                                <div class="recap-box">
{memo_part.strip()}
                                </div>
                                """,
                                unsafe_allow_html=True,
                            )

                            # 🌐 AIがネットパトロールで参照したWebソースを表示
                            try:
                                g_meta = response.candidates[0].grounding_metadata
                                if g_meta and getattr(g_meta, "grounding_chunks", None):
                                    with st.expander("🌐 AIがネットパトロールで参照したレース記事・情報源"):
                                        seen_uris = set()
                                        for chunk in g_meta.grounding_chunks:
                                            web_info = getattr(chunk, "web", None)
                                            if web_info and web_info.uri and web_info.uri not in seen_uris:
                                                seen_uris.add(web_info.uri)
                                                st.markdown(f"・ [{web_info.title or web_info.uri}]({web_info.uri})")
                            except Exception:
                                pass

                            st.subheader("⚙️ 評価ルールの見直し・改修結果（自動プール＆一括統合対応）")
                            rule_update_clean = rule_update_part.strip()
                            pool_data = load_rule_pool()
                            existing_items = pool_data.get(rule_file, [])
                            unrecapped_others = get_unrecapped_races_for_rule(
                                db_df, rule_file, exclude_race=selected_race
                            )

                            if "【ルール変更なし】" in rule_update_clean:
                                st.success(
                                    "✅ 今回のレース検証結果：このレース単体でのルール変更はありません。"
                                )
                                if existing_items and not unrecapped_others:
                                    st.info(
                                        f"📦 なお、同じ【{rule_label}】で過去にプールされていた {len(existing_items)} レース分の改修案について、未回顧レースがすべて完了しました！画面上部のプールパネルから一括統合できます。"
                                    )
                            else:
                                if "---FULL_MERGED_RULE---" in rule_update_clean:
                                    diff_summary, full_rule_body = rule_update_clean.split("---FULL_MERGED_RULE---", 1)
                                else:
                                    diff_summary = rule_update_clean
                                    full_rule_body = f"{current_rule}\n\n=========================================\n【今回のレース回顧に基づく追記・改修案】\n=========================================\n{rule_update_clean}"

                                # 同レース名が既にプールにあれば上書き更新
                                updated_items = [
                                    it for it in existing_items if it.get("race_name") != selected_race
                                ]
                                updated_items.append(
                                    {
                                        "race_name": selected_race,
                                        "rule_label": rule_label,
                                        "diff_text": diff_summary.strip(),
                                        "saved_at": time.strftime("%Y-%m-%d %H:%M"),
                                    }
                                )

                                # パターンA：まだ同じルールの「未回顧レース」が残っている場合 → プールして待機！
                                if unrecapped_others:
                                    pool_data[rule_file] = updated_items
                                    save_rule_pool(pool_data)
                                    st.info(
                                        f"📦 **【ルール改修を一時プールしました（現在 {len(updated_items)} レース分蓄積中）】**\n\n"
                                        f"同じ **{rule_label}** に属する未回顧レースがまだ **{len(unrecapped_others)} 件** 残っています：\n"
                                        f"👉 残り未回顧：`{', '.join(unrecapped_others)}`\n\n"
                                        f"全てのレースの回顧が終わった瞬間に、今回分も含めて**自動で1つのルールへガッチャンコ統合**します！"
                                    )
                                    st.markdown("#### 📌 今回プールに保存された改修案（差分メモ）")
                                    st.code(diff_summary.strip(), language="text")

                                # パターンB：未回顧レースが0件（全レース完了！）の場合
                                else:
                                    # 過去プール分も含めて2レース以上ある場合は自動でガッチャンコ統合！
                                    if len(updated_items) >= 2:
                                        st.success(
                                            f"🎊 **【{rule_label} の全レース回顧が完了！】** プールされていた全 **{len(updated_items)} レース分**（`{', '.join([i['race_name'] for i in updated_items])}`）の改修案を自動でガッチャンコ統合します！"
                                        )
                                        merged_raw_auto = merge_pooled_rules_with_gemini(
                                            active_key, current_rule, updated_items, selected_model
                                        )
                                        if "---FULL_MERGED_RULE---" in merged_raw_auto:
                                            final_diff, final_full = merged_raw_auto.split("---FULL_MERGED_RULE---", 1)
                                        else:
                                            final_diff, final_full = merged_raw_auto, merged_raw_auto

                                        # 統合完了したのでプールをクリアしてセッションに保持
                                        pool_data.pop(rule_file, None)
                                        save_rule_pool(pool_data)
                                        st.session_state["merged_rule_result"] = {
                                            "rule_file": rule_file,
                                            "rule_label": rule_label,
                                            "raw_text": merged_raw_auto,
                                            "count": len(updated_items),
                                        }

                                        st.markdown("#### 📌 1. 全レース統合版・改修サマリー（バージョン更新内容）")
                                        st.code(final_diff.strip(), language="text")

                                        st.markdown("#### 📋 2. 完成版：バージョン更新済み 統合ルール全文")
                                        st.code(final_full.strip(), language="text")
                                        st.info(f"👆 画面上部の「統合済みルール案・上書き保存」パネルから「{rule_label}」へ上書き保存できます。")

                                    # 1レース単独だった場合は通常通り出力
                                    else:
                                        st.warning("⚠️ 新しいルール改修案が提案されました！")
                                        st.session_state["merged_rule_result"] = {
                                            "rule_file": rule_file,
                                            "rule_label": rule_label,
                                            "raw_text": f"{diff_summary.strip()}\n---FULL_MERGED_RULE---\n{full_rule_body.strip()}",
                                            "count": 1,
                                        }
                                        st.markdown("#### 📌 1. 今回の補正・改修部分（バージョン更新内容）")
                                        st.code(diff_summary.strip(), language="text")

                                        st.markdown("#### 📋 2. 保存用：バージョン更新済み 完全統合ルール全文")
                                        st.code(full_rule_body.strip(), language="text")
                                        st.info(f"👆 画面上部の「統合済みルール案・上書き保存」パネルから「{rule_label}」へ上書き保存できます。")

                        except Exception as e:
                            st.error(f"❌ 回顧処理中にエラーが発生しました: {e}")


# --------------------------------------------------
# 📊 5. 評価データ一覧（プール） メニュー
# --------------------------------------------------

elif selected_menu == "📊 評価データ一覧（プール）":
    st.subheader("📊 評価データ一覧（プール閲覧専用画面）")
    
    available_years = get_available_years_in_db()
    selected_year = st.selectbox("📅 閲覧する年度を選択してください：", available_years + ["全期間"], index=0)

    db_df = load_db(selected_year=selected_year)

    if db_df.empty:
        st.info("💡 選択された年度にデータベースデータがありません。")
    else:
        all_races = sorted([str(r).strip() for r in db_df["レース名"].dropna().unique() if str(r).strip() != ""]) if "レース名" in db_df.columns else []

        eval_race_options = ["--- 🎯 レースを選択してください ---"] + all_races

        selected_eval_race = st.selectbox(
            "🎯 閲覧・再評価する予想データ（レース）を選択してください：",
            eval_race_options,
            index=0,
            key="eval_pool_race_select"
        )

        # === 回顧前の既存レース・メモ自動長文修正ヘルパー ===
        _MEMO_REQ_TAGS = ("【展開・馬場想定】", "【調教・状態】", "【買い目役割・妙味】")
        _MEMO_MIN_CHARS = 320

        def _is_unreviewed_race_df(rdf):
            if rdf.empty:
                return False
            for _rcol in ["確定着順", "回顧メモ", "勝因・敗因ショートメモ", "個別ラップデータ"]:
                if _rcol in rdf.columns:
                    _vals = rdf[_rcol].fillna("").astype(str).str.strip()
                    _vals = _vals[~_vals.isin({"", "-", "None", "none", "nan", "NaN"})]
                    if not _vals.empty:
                        return False
            return True

        def _is_memo_complete(memo_text):
            _m = str(memo_text or "").strip()
            return (len(_m) >= _MEMO_MIN_CHARS) and all(_t in _m for _t in _MEMO_REQ_TAGS)

        def _memo_needs_upgrade(memo_text):
            _m = str(memo_text or "").strip()
            if not _m:
                return False
            return not _is_memo_complete(_m)

        def _race_needs_memo_upgrade(rdf):
            if rdf.empty or "メモ" not in rdf.columns:
                return False
            return any(_memo_needs_upgrade(m) for m in rdf["メモ"].tolist())

        def _save_local_dbs_safely(target_df, target_race_name):
            save_df = target_df.copy()
            if "年" not in save_df.columns:
                save_df["年"] = ""
            _fb_years = save_df["レース名"].apply(extract_year_from_race_name)
            _valid_y = save_df["年"].astype(str).str.strip().str.fullmatch(r"20\d{2}")
            save_df.loc[~_valid_y, "年"] = _fb_years[~_valid_y]
            save_df = save_df[[c for c in save_df.columns if c != "年"] + ["年"]]
            save_df.to_csv(DB_FILE, index=False, encoding="utf-8-sig")

            _t_mask = save_df["レース名"].astype(str).str.strip() == str(target_race_name).strip()
            _target_years = sorted({
                str(y).strip()
                for y in save_df.loc[_t_mask, "年"].tolist()
                if re.fullmatch(r"20\d{2}", str(y).strip())
            })
            for y_str in _target_years:
                y_dir = os.path.join(DATA_DIR, y_str)
                os.makedirs(y_dir, exist_ok=True)
                y_db_path = os.path.join(y_dir, DB_FILE)
                y_df = save_df[save_df["年"].astype(str).str.strip() == y_str].copy()
                # 年度別CSVのみに残っている別レースを消さずに保持
                if os.path.exists(y_db_path):
                    try:
                        _ex_y = pd.read_csv(y_db_path, dtype=str, encoding="utf-8-sig").fillna("")
                        if not _ex_y.empty and "レース名" in _ex_y.columns:
                            _cur_races = set(y_df["レース名"].astype(str).str.strip().tolist())
                            _keep_y = _ex_y[
                                ~_ex_y["レース名"].astype(str).str.strip().isin(_cur_races)
                                & (_ex_y["レース名"].astype(str).str.strip() != str(target_race_name).strip())
                            ]
                            if not _keep_y.empty:
                                y_df = pd.concat([_keep_y, y_df], ignore_index=True, sort=False).fillna("")
                    except Exception:
                        pass
                y_df = y_df[[c for c in y_df.columns if c != "年"] + ["年"]]
                y_df.to_csv(y_db_path, index=False, encoding="utf-8-sig")
            return save_df

        def _upgrade_race_memos_only(target_race_name, api_key, model_name):
            def _c_num(v):
                try:
                    return str(int(float(str(v).strip())))
                except Exception:
                    return re.sub(r"\D", "", str(v))

            def _c_name(v):
                return str(v).replace(" ", "").replace("\u3000", "").strip()

            target_r_clean = str(target_race_name).strip()
            if os.path.exists(DB_FILE):
                full_db = pd.read_csv(DB_FILE, dtype=str, encoding="utf-8-sig").fillna("")
                full_db = full_db.replace({"None": "", "none": "", "nan": "", "NaN": ""})
            else:
                full_db = pd.DataFrame()

            # 万一ルートDBに対象レースが無く、年度別CSVにのみ存在する場合の救済読み込み
            _has_target_in_root = (
                not full_db.empty
                and "レース名" in full_db.columns
                and (full_db["レース名"].astype(str).str.strip() == target_r_clean).any()
            )
            if not _has_target_in_root and os.path.isdir(DATA_DIR):
                for _entry in sorted(os.listdir(DATA_DIR)):
                    _y_path = os.path.join(DATA_DIR, _entry, DB_FILE)
                    if re.fullmatch(r"20\d{2}", _entry) and os.path.isfile(_y_path):
                        try:
                            _y_tmp = pd.read_csv(_y_path, dtype=str, encoding="utf-8-sig").fillna("")
                            _y_tmp = _y_tmp.replace({"None": "", "none": "", "nan": "", "NaN": ""})
                            if (
                                not _y_tmp.empty
                                and "レース名" in _y_tmp.columns
                                and (_y_tmp["レース名"].astype(str).str.strip() == target_r_clean).any()
                            ):
                                _only_target = _y_tmp[_y_tmp["レース名"].astype(str).str.strip() == target_r_clean].copy()
                                if "年" not in _only_target.columns:
                                    _only_target["年"] = _entry
                                full_db = pd.concat([full_db, _only_target], ignore_index=True, sort=False).fillna("")
                                break
                        except Exception:
                            continue

            if full_db.empty or "レース名" not in full_db.columns:
                return 0, 0, pd.DataFrame()
            if "メモ" not in full_db.columns:
                full_db["メモ"] = ""

            mask = full_db["レース名"].astype(str).str.strip() == target_r_clean
            rdf = full_db[mask].copy()
            if rdf.empty or not _is_unreviewed_race_df(rdf):
                return 0, 0, rdf

            target_indices = [
                idx for idx in full_db.index[mask]
                if _memo_needs_upgrade(full_db.at[idx, "メモ"])
                and (str(full_db.at[idx, "馬名"]).strip() if "馬名" in full_db.columns else "") != ""
            ]
            if not target_indices:
                return 0, 0, rdf

            def _first_val(col):
                if col not in rdf.columns:
                    return ""
                for x in rdf[col].tolist():
                    s = str(x).strip()
                    if s:
                        return s
                return ""

            r_conf = _first_val("信頼度")
            r_risk = _first_val("波乱度")
            r_tenkai = _first_val("レース質展開予想")
            r_tickets = _first_val("推奨買い目")

            all_summary_lines = []
            for _, row in rdf.iterrows():
                mark_str = "・".join([k for k in ["軸", "ヒモ", "注", "切り"] if str(row.get(k, "")).strip() in {"〇", "○", "◎"}]) or "-"
                all_summary_lines.append(
                    f"馬番{_c_num(row.get('馬番', ''))} {row.get('馬名', '')} / 人気:{row.get('予想人気', '-')} / 総合:{row.get('総合スコア', '-')}({row.get('評価', '-')}) / 印:{mark_str}"
                )
            all_summary = "\n".join(all_summary_lines)

            client = genai.Client(api_key=api_key)
            updated_cnt = 0
            incomplete_cnt = 0
            batch_size = 6
            max_retries = 5

            try:
                for i in range(0, len(target_indices), batch_size):
                    b_indices = target_indices[i : i + batch_size]
                    batch_items = []
                    for idx in b_indices:
                        row = full_db.loc[idx]
                        mark_str = "・".join([k for k in ["軸", "ヒモ", "注", "切り"] if str(row.get(k, "")).strip() in {"〇", "○", "◎"}]) or ""
                        batch_items.append({
                            "horse_num": _c_num(row.get("馬番", "")),
                            "horse_name": str(row.get("馬名", "")).strip(),
                            "pop": str(row.get("予想人気", "")).strip(),
                            "total_score": str(row.get("総合スコア", "")).strip(),
                            "eval": str(row.get("評価", "")).strip(),
                            "scores": {
                                "出馬表点": str(row.get("出馬表点", "")).strip(),
                                "血統点": str(row.get("血統点", "")).strip(),
                                "調教点": str(row.get("調教点", "")).strip(),
                                "近5走点": str(row.get("近5走点", "")).strip(),
                                "展開点": str(row.get("展開点", "")).strip(),
                                "馬場点": str(row.get("馬場点", "")).strip(),
                            },
                            "mark": mark_str,
                            "current_memo": str(row.get("メモ", "")).strip(),
                        })

                    batch_json = json.dumps(batch_items, ensure_ascii=False, indent=2)
                    memo_prompt = f"""あなたは競馬データ解析の専門家です。
以下の既存予想データ（スコア・評価・印・買い目は確定済み）を元に、対象馬の「memo（分析メモ）」のみを多角的かつ濃密な長文（1頭あたり最低350文字以上、目安450〜650文字程度）へ書き直してください。

※絶対厳守：
・提供データ（展開予想・買い目・各スコア・current_memo）に書かれていない過去レース名・着差・走破時計・ラップ・調教タイム・馬体重・生産牧場などを推測や創作で補うことは厳禁です。未記載の項目は「既存データ上は詳細未記載」等の事実記述に留め、確認できる材料とスコア配分・メンバー比較・印の意味合いを深掘りして記述してください。
・【展開・馬場想定】【調教・状態】【買い目役割・妙味】の3見出しは1頭残らず必ず含めてください。
・文頭ラベル（【推奨】/【ヒモ】/【注】/【切り】）と馬の評価・印の意味を必ず一致させてください。
・CSV崩れ防止のため、memo値の中に改行を入れず1行文字列で出力してください。

【必須の構成順序】
・文頭ラベル：【推奨】/【ヒモ】/【注】/【切り】
・【縦横比較】：既存メモの過去走証拠・各点数バランス・全体メンバー構成での相対立ち位置
・【展開・馬場想定】：レース質・展開予想を踏まえた位置取り・馬場・コースとの噛み合い
・【プロ評価】：current_memoにプロ予想・YouTube等の記載がある場合のみ引き継いで記載（なければ見出しごと省略）
・【タイム評価/BP】：既存メモにあるBP/生産者・TI・持ち時計・ローテ情報と点数の裏付け
・【調教・状態】：既存メモにある追い切り・状態面の記載と調教点の評価
・【FB/WT/RS】：既存メモにあるFB/WT/RS記号・根拠（平場・OP等はコース・枠・脚質適性）
・【買い目役割・妙味】：予想人気・買い目・印に対する期待値と役割の判断根拠
・【反証】：崩れる具体的なリスク・死角（上位1〜5番人気で評価が低い馬は減点理由を明記）
・【特殊ラベル】：current_memoにある場合、または該当がある場合のみ末尾に独立記述

=== 【レース共通情報】 ===
レース名: {target_r_clean}
信頼度: {r_conf} / 波乱度: {r_risk}
展開予想: {r_tenkai}
推奨買い目: {r_tickets}

=== 【全出走馬サマリー（相対比較用）】 ===
{all_summary}

=== 【書き直し対象馬（JSON）】 ===
{batch_json}

=== 【出力形式（JSONのみ）】 ===
{{"horses": [{{"horse_num": "1", "horse_name": "馬名", "memo": "【推奨】 【縦横比較】...【展開・馬場想定】...【タイム評価/BP】...【調教・状態】...【FB/WT/RS】...【買い目役割・妙味】...【反証】..."}}]}}
"""
                    raw_text = ""
                    for attempt in range(max_retries):
                        try:
                            resp = client.models.generate_content(
                                model=model_name,
                                contents=[memo_prompt],
                                config=types.GenerateContentConfig(
                                    response_mime_type="application/json",
                                    temperature=0.0,
                                    seed=42,
                                ),
                            )
                            if not getattr(resp, "text", None) or not str(resp.text).strip():
                                raise ValueError("AIからの返却レスポンスが空でした。")
                            raw_text = str(resp.text).strip()
                            break
                        except Exception as _e:
                            _err_msg = str(_e)
                            if "503" in _err_msg or "UNAVAILABLE" in _err_msg:
                                if attempt < max_retries - 1:
                                    time.sleep(5)
                                    continue
                                raise Exception(
                                    "⚠️ Googleサーバーが一時的に混雑しています。15秒ほど置いて再度実行してください。"
                                )
                            elif "429" in _err_msg or "RESOURCE_EXHAUSTED" in _err_msg:
                                raise Exception(
                                    "⚠️ 本日の無料枠上限に達しました。別アカウントのAPIキーをご使用いただくか明日までお待ちください。"
                                )
                            else:
                                raise _e

                    raw_j = re.sub(r"^```[a-zA-Z]*\n?", "", raw_text, flags=re.MULTILINE)
                    raw_j = re.sub(r"\n?```$", "", raw_j, flags=re.MULTILINE).strip()
                    try:
                        parsed = json.loads(raw_j)
                    except Exception:
                        _m_json = re.search(r"\{.*\}", raw_j, re.DOTALL)
                        if not _m_json:
                            raise ValueError("AIの返却テキストからJSONオブジェクトを抽出できませんでした。")
                        parsed = json.loads(_m_json.group(0))

                    if isinstance(parsed, dict):
                        _horses_out = parsed.get("horses") or []
                    elif isinstance(parsed, list):
                        _horses_out = parsed
                    else:
                        _horses_out = []

                    res_by_num = {}
                    res_by_name = {}
                    for h in _horses_out:
                        if not isinstance(h, dict):
                            continue
                        hn = _c_num(h.get("horse_num", ""))
                        hm = _c_name(h.get("horse_name", ""))
                        mv = str(h.get("memo", "")).replace("\r", " ").replace("\n", " ").strip()
                        if mv:
                            if hn:
                                res_by_num[hn] = mv
                            if hm:
                                res_by_name[hm] = mv

                    batch_updated = 0
                    for idx in b_indices:
                        d_num = _c_num(full_db.at[idx, "馬番"]) if "馬番" in full_db.columns else ""
                        d_name = _c_name(full_db.at[idx, "馬名"]) if "馬名" in full_db.columns else ""
                        new_m = res_by_num.get(d_num) or res_by_name.get(d_name) or ""
                        if new_m and _is_memo_complete(new_m):
                            full_db.at[idx, "メモ"] = new_m
                            updated_cnt += 1
                            batch_updated += 1
                        else:
                            incomplete_cnt += 1

                    # バッチ成功ごとにローカル保存（後半バッチで失敗しても前半の更新分を保護）
                    if batch_updated > 0:
                        full_db = _save_local_dbs_safely(full_db, target_r_clean)
            finally:
                # 1頭でも更新できていれば、途中例外時も含めてGitHubへバックアップ
                if updated_cnt > 0:
                    sync_text_to_github(
                        DB_FILE,
                        full_db.to_csv(index=False),
                        f"Upgrade unreviewed race memos: {target_r_clean}",
                    )

            return updated_cnt, incomplete_cnt, full_db[mask].copy()

        # 一括修正・自動修正メッセージの保持表示
        if st.session_state.get("_memo_auto_toast"):
            st.toast(st.session_state.pop("_memo_auto_toast"), icon="📝")
        if st.session_state.get("_memo_auto_warn"):
            st.warning(st.session_state.pop("_memo_auto_warn"))
        if st.session_state.get("_memo_bulk_msg"):
            st.success(st.session_state.pop("_memo_bulk_msg"))
        if st.session_state.get("_memo_bulk_warn"):
            st.warning(st.session_state.pop("_memo_bulk_warn"))

        # レース切替時のみ失敗フラグを自動解除（同一画面でのクリック連打によるAPI連発を防止）
        _prev_race = st.session_state.get("_memo_prev_selected_race")
        _cur_race_sel = str(selected_eval_race).strip() if selected_eval_race else ""
        _fail_map = st.session_state.setdefault("_memo_upgrade_fail_map", {})
        if _prev_race and _prev_race != _cur_race_sel:
            _fail_map.pop(_prev_race, None)
        st.session_state["_memo_prev_selected_race"] = _cur_race_sel

        _tried_set = st.session_state.setdefault("_memo_upgraded_tried", set())

        # 回顧前の未修正レースがあるときだけ案内＆一括ボタンを表示
        _unrev_target_races = []
        if not db_df.empty and "レース名" in db_df.columns:
            for _rn in sorted({str(x).strip() for x in db_df["レース名"].tolist() if str(x).strip()}):
                _sub_r = db_df[db_df["レース名"].astype(str).str.strip() == _rn]
                if _is_unreviewed_race_df(_sub_r) and _race_needs_memo_upgrade(_sub_r):
                    _unrev_target_races.append(_rn)

        if _unrev_target_races:
            st.info(f"📝 回顧前の未長文化レースが **{len(_unrev_target_races)}件** あります（`{'`, `'.join(_unrev_target_races)}`）。レースを選ぶと自動で1回だけ長文修正されます。")
            if st.button(f"🔄 表示中年度（{selected_year}）の回顧前レースを一括で長文修正（スコア・印は維持）", key="btn_bulk_upgrade_memos"):
                _b_key = load_api_key()
                if not _b_key:
                    st.error("⚠️ Gemini API Key が設定されていません。")
                else:
                    _done_logs = []
                    _err_logs = []
                    with st.spinner("📝 回顧前レースのメモを多角的な長文へ書き直し中（スコア・印・買い目はそのまま維持）..."):
                        for _idx_r, _tr in enumerate(_unrev_target_races):
                            try:
                                _cnt, _inc, _ = _upgrade_race_memos_only(_tr, _b_key, selected_model)
                                _tried_set.add(_tr)
                                _fail_map.pop(_tr, None)
                                if _inc > 0:
                                    _err_logs.append(f"{_tr}: {_cnt}頭更新・{_inc}頭は文字数/見出し未達のため未更新")
                                else:
                                    _done_logs.append(f"{_tr}（{_cnt}頭）")
                            except Exception as _be:
                                _be_str = str(_be)
                                _err_logs.append(f"{_tr}: {_be_str}")
                                if "無料枠上限" in _be_str or "429" in _be_str or "RESOURCE_EXHAUSTED" in _be_str:
                                    _rest_cnt = len(_unrev_target_races) - _idx_r - 1
                                    if _rest_cnt > 0:
                                        _err_logs.append(f"無料枠上限のため残り {_rest_cnt} レースを中断しました。")
                                    break
                    if _err_logs:
                        st.session_state["_memo_bulk_warn"] = "⚠️ 一部注意・失敗: " + " / ".join(_err_logs)
                    if _done_logs:
                        st.session_state["_memo_bulk_msg"] = "✅ メモ長文修正完了：" + "、".join(_done_logs)
                    if _done_logs or _err_logs:
                        st.rerun()

        if selected_eval_race and selected_eval_race != "--- 🎯 レースを選択してください ---":
            matched_df = db_df[db_df["レース名"].astype(str).str.strip() == _cur_race_sel].copy()
            if not matched_df.empty:
                _cur_race_key = _cur_race_sel
                if _cur_race_key in _fail_map:
                    st.warning(f"⚠️ メモ長文自動修正をスキップしました: {_fail_map[_cur_race_key]}")
                    if st.button("🔁 このレースのメモ長文修正を再試行する", key=f"btn_retry_memo_{_cur_race_key}"):
                        _fail_map.pop(_cur_race_key, None)
                        _tried_set.discard(_cur_race_key)
                        st.rerun()
                elif (
                    _cur_race_key not in _tried_set
                    and _is_unreviewed_race_df(matched_df)
                    and _race_needs_memo_upgrade(matched_df)
                ):
                    _auto_key = load_api_key()
                    if _auto_key:
                        try:
                            with st.spinner(f"📝 「{_cur_race_key}」は回顧前のため、メモだけ多角的な長文へ自動修正中（スコア・印・買い目は維持）..."):
                                _u_cnt, _inc_cnt, _u_rdf = _upgrade_race_memos_only(_cur_race_key, _auto_key, selected_model)
                            _tried_set.add(_cur_race_key)
                            _fail_map.pop(_cur_race_key, None)
                            if _u_cnt > 0:
                                st.session_state["_memo_auto_toast"] = f"✅ {_cur_race_key} のメモ {_u_cnt}頭分を長文へ更新しました！"
                                if _inc_cnt > 0:
                                    st.session_state["_memo_auto_warn"] = f"⚠️ {_cur_race_key}: {_inc_cnt}頭は320文字または必須3見出し未達のため未更新です（一括ボタンから再試行できます）。"
                                st.rerun()
                            elif _inc_cnt > 0:
                                st.warning(f"⚠️ {_cur_race_key}: {_inc_cnt}頭が320文字または必須3見出し未達のため未更新です（一括ボタンから再試行できます）。")
                        except Exception as _ae:
                            _fail_map[_cur_race_key] = str(_ae)
                            st.warning(f"⚠️ メモ長文自動修正をスキップしました: {_ae}")
                            if st.button("🔁 このレースのメモ長文修正を再試行する", key=f"btn_retry_memo_{_cur_race_key}"):
                                _fail_map.pop(_cur_race_key, None)
                                _tried_set.discard(_cur_race_key)
                                st.rerun()

                if "総合スコア" in matched_df.columns:
                    matched_df["_sort_jiku"] = matched_df["軸"].astype(str).str.strip().isin({"〇", "○", "◎"}).astype(int) if "軸" in matched_df.columns else 0
                    matched_df["_sort_score"] = pd.to_numeric(
                        matched_df["総合スコア"].astype(str).str.replace("点", "").str.strip(),
                        errors="coerce"
                    ).fillna(0).astype(int)
                    matched_df = matched_df.sort_values(by=["_sort_jiku", "_sort_score"], ascending=[False, False], kind="mergesort").drop(columns=["_sort_jiku", "_sort_score"]).reset_index(drop=True)

                render_race_evaluation_view(matched_df, is_viewer_mode=False, show_chat=True)
            else:
                st.error(f"⚠️ 選択されたレース「{selected_eval_race}」のデータが見つかりませんでした。")
        else:
            st.info("👆 上のドロップダウンから閲覧・表示したいレースを選択してください。")

# --------------------------------------------------
# 📝 6. 回顧・精度検証一覧（プール） メニュー
# --------------------------------------------------

elif selected_menu == "📝 回顧・精度検証一覧（プール）":
    st.subheader("📝 回顧・精度検証データ一覧（プール閲覧専用画面）")
    
    available_years = get_available_years_in_db()
    selected_year = st.selectbox("📅 閲覧する年度を選択してください：", available_years + ["全期間"], index=0, key="recap_year_select")

    db_df = load_db(selected_year=selected_year)

    if db_df.empty:
        st.info("💡 選択された年度に予想・回顧データが見つかりません。")
    else:
        all_races_sorted = sorted([str(r).strip() for r in db_df["レース名"].dropna().unique() if str(r).strip() != ""]) if "レース名" in db_df.columns else []

        if "回顧メモ" in db_df.columns or "確定着順" in db_df.columns:
            recap_mask = (
                (db_df.get("回顧メモ", pd.Series([""]*len(db_df))).astype(str).str.strip() != "") |
                (db_df.get("確定着順", pd.Series([""]*len(db_df))).astype(str).str.strip() != "")
            )
            recap_races = sorted([str(r).strip() for r in db_df[recap_mask]["レース名"].dropna().unique() if str(r).strip() != ""]) if "レース名" in db_df.columns else []
        else:
            recap_races = []

        if not recap_races:
            st.warning("⚠️ 回顧・着順データが保存されているレースがまだありません。")
            st.info("💡 サイドバーの「🔄 回顧・精度検証」メニューからレース結果を取り込むと、ここに自動プールされます！")
            target_race_options = all_races_sorted
        else:
            st.success(f"📦 回顧・検証済みレース: 全 {len(recap_races)} 件")
            other_races = [r for r in all_races_sorted if r not in recap_races]
            target_race_options = recap_races + other_races

        recap_race_options = ["--- 🎯 レースを選択してください ---"] + target_race_options

        selected_recap_race = st.selectbox(
            "🏁 閲覧する回顧データ（レース）を選択してください：",
            recap_race_options,
            index=0,
            key="recap_pool_race_select"
        )

        if selected_recap_race and selected_recap_race != "--- 🎯 レースを選択してください ---":
            race_df = db_df[db_df["レース名"].astype(str) == str(selected_recap_race)].copy()

            if "総合スコア" in race_df.columns:
                race_df["_sort_score"] = pd.to_numeric(
                    race_df["総合スコア"].astype(str).str.replace("点", "").str.strip(),
                    errors="coerce"
                ).fillna(0).astype(int)
                race_df = race_df.sort_values(by="_sort_score", ascending=False).drop(columns=["_sort_score"]).reset_index(drop=True)

            recap_text = ""
            if "回顧メモ" in race_df.columns:
                recap_memos = race_df["回顧メモ"].dropna().unique()
                non_empty = [m for m in recap_memos if str(m).strip()]
                if non_empty:
                    recap_text = str(non_empty[0]).strip()

            target_cols = [
                c for c in [
                    "確定着順", "馬番", "馬名", "総合スコア", "評価", "予想人気",
                    "単勝人気", "確定オッズ", "タイム", "上り3F", "勝因・敗因ショートメモ", "年"
                ] if c in race_df.columns
            ]
            disp_result_df = race_df[target_cols].copy()
            disp_result_df = sort_df_by_finish_order(disp_result_df)

            def highlight_ranks_view(row):
                rank_val = normalize_rank(row.get("確定着順", ""))
                if rank_val == "1":
                    return ["background-color: #4a3b00; color: #ffd700; font-weight: bold;"] * len(row)
                elif rank_val == "2":
                    return ["background-color: #223344; color: #00ffff; font-weight: bold;"] * len(row)
                elif rank_val == "3":
                    return ["background-color: #332211; color: #ffaa55; font-weight: bold;"] * len(row)
                return [""] * len(row)

            st.markdown(f"### 🏆 【{selected_recap_race}】 全頭確定着順 ＆ 照合結果")

            calc_height = min(500, (len(disp_result_df) + 1) * 35 + 38)
            st.dataframe(
                disp_result_df.style.apply(highlight_ranks_view, axis=1),
                column_config={
                    "総合スコア": st.column_config.ProgressColumn(
                        "総合スコア", format="%d点", min_value=0, max_value=100, color="#0bce0e"
                    ),
                },
                use_container_width=True,
                height=calc_height,
                hide_index=True,
            )

            st.divider()

            st.markdown("### 📝 詳細レース回顧・見解レポート")
            if recap_text:
                st.markdown(
                    f"""
                    <div class="recap-box">
{recap_text}
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
            else:
                st.info("ℹ️ このレースにはまだプロ回顧コメントレポートが入力されていません。")
        else:
            st.info("👆 上のドロップダウンから閲覧したい回顧レースを選択してください。")


# --------------------------------------------------
# 🗄 7. 過去馬データベース（プール） メニュー
# --------------------------------------------------

elif selected_menu == "🗄 過去馬データベース（プール）":
    st.subheader("🗄️ 過去馬データベース（プール一覧・レース別閲覧）")
    
    available_years = get_available_years_in_db()
    selected_year = st.selectbox("📅 閲覧する年度を選択してください：", available_years + ["全期間"], index=0, key="db_year_select")

    db_df = load_db(selected_year=selected_year)

    # 【レース単位の共通項目・歯抜け自動補完】同じレース名の中で1頭でも入っていれば全頭へ自動コピー
    if not db_df.empty and "レース名" in db_df.columns:
        _race_common_cols = [
            c for c in [
                "信頼度", "波乱度", "レース質展開予想", "波乱要素", "評価ルール", "推奨買い目", "年"
            ] if c in db_df.columns
        ]
        if _race_common_cols:
            db_df = db_df.fillna("").replace({"None": "", "none": "", "nan": "", "NaN": ""})
            for _col in _race_common_cols:
                _valid_map = (
                    db_df[db_df[_col].astype(str).str.strip() != ""]
                    .groupby(db_df["レース名"].astype(str).str.strip())[_col]
                    .first()
                )
                _mapped = db_df["レース名"].astype(str).str.strip().map(_valid_map).fillna("")
                _is_blank = db_df[_col].astype(str).str.strip() == ""
                db_df.loc[_is_blank, _col] = _mapped[_is_blank]

    if not db_df.empty:
        st.success(f"📦 現在 {len(db_df)} 件の解析馬データがプールされています")

        with st.expander("🛠 データベースの削除・整理メニュー", expanded=False):
            col_del_1, col_del_2 = st.columns(2)

            with col_del_1:
                st.markdown("##### 📌 特定のレースデータを削除")
                races_list_del = (
                    db_df["レース名"].unique().tolist()
                    if "レース名" in db_df.columns
                    else []
                )
                selected_race_to_del = st.selectbox(
                    "削除するレースを選択してください", races_list_del, key="db_del_select"
                )
                if st.button("🗑️ 選択したレースを削除する", key="btn_del_race"):
                    if selected_race_to_del:
                        delete_race_from_db(selected_race_to_del)
                        st.success(
                            f"✅ レース「{selected_race_to_del}」のデータを削除しました！"
                        )
                        st.rerun()

            with col_del_2:
                st.markdown("##### 💣 全件一括削除")
                confirm_clear = st.checkbox(
                    "本当にすべてのデータを一括削除します", key="chk_confirm_clear"
                )
                if st.button("💥 データベースを全件クリアする", key="btn_clear_all"):
                    if confirm_clear:
                        clear_db()
                        st.success("💥 データベースを全件削除し、完全リセットしました！")
                        st.rerun()

        st.divider()

        all_races_in_db = (
            sorted([str(r).strip() for r in db_df["レース名"].dropna().unique() if str(r).strip() != ""]) if "レース名" in db_df.columns else []
        )
        race_selector_options = ["🌐 すべてのレース（全件一括表示）"] + all_races_in_db

        selected_db_race = st.selectbox(
            "📂 表示・閲覧するレースを選択してください：",
            race_selector_options,
            index=0,
            key="db_race_filter_selectbox",
        )

        st.write("")

        disp_db_df = db_df.copy().fillna("").replace({"None": "", "none": "", "nan": "", "NaN": ""})

        def db_highlight_ranks(row):
            rank_val = normalize_rank(row.get("確定着順", ""))
            if rank_val == "1":
                return ["background-color: #4a3b00; color: #ffd700; font-weight: bold;"] * len(row)
            elif rank_val == "2":
                return ["background-color: #223344; color: #00ffff; font-weight: bold;"] * len(row)
            elif rank_val == "3":
                return ["background-color: #332211; color: #ffaa55; font-weight: bold;"] * len(row)
            return [""] * len(row)

        db_col_config = {
            "確定着順": st.column_config.TextColumn("着順", width="small"),
            "馬番": st.column_config.NumberColumn("馬番", width="small"),
            "単勝人気": st.column_config.TextColumn("単勝人気", width="small"),
            "予想人気": st.column_config.TextColumn("予想人気", width="small"),
            "総合スコア": st.column_config.ProgressColumn(
                "総合スコア", format="%d点", min_value=0, max_value=100, color="#0bce0e"
            ),
            "メモ": st.column_config.TextColumn("メモ（詳細分析）", width="large"),
        }

        clean_strict_cols = [
            c for c in [
                "確定着順", "レース名", "馬番", "馬名", "予想人気", "総合スコア", "評価",
                "出馬表点", "血統点", "調教点", "近5走点", "展開点", "馬場点",
                "軸", "ヒモ", "注", "切り", "メモ", "レース質展開予想", "推奨買い目",
                "信頼度", "波乱度", "単勝人気", "確定オッズ", "タイム", "上り3F",
                "勝因・敗因ショートメモ", "個別ラップデータ", "回顧メモ", "年"
            ] if c in disp_db_df.columns
        ]

        if selected_db_race != "🌐 すべてのレース（全件一括表示）":
            filtered_df = disp_db_df[disp_db_df["レース名"].astype(str) == str(selected_db_race)].copy()
            
            if "総合スコア" in filtered_df.columns:
                filtered_df["_sort_score"] = filtered_df["総合スコア"].astype(str).str.replace("点", "").str.strip()
                filtered_df["_sort_score"] = pd.to_numeric(filtered_df["_sort_score"], errors="coerce").fillna(0)
                filtered_df = filtered_df.sort_values(by="_sort_score", ascending=False).drop(columns=["_sort_score"]).reset_index(drop=True)

            st.markdown(f"### 🏇 【{selected_db_race}】 解析データ（出走頭数: {len(filtered_df)}頭）")

            disp_single_df = filtered_df[[c for c in clean_strict_cols if c in filtered_df.columns]]
            disp_single_df = disp_single_df[disp_single_df["馬名"].astype(str).str.strip() != ""].dropna(how="all").reset_index(drop=True)

            calc_db_single_height = min(800, (len(disp_single_df) + 1) * 38 + 40)

            st.dataframe(
                disp_single_df.style.apply(db_highlight_ranks, axis=1),
                column_config=db_col_config,
                use_container_width=True,
                height=calc_db_single_height,
                hide_index=True,
            )

            render_mobile_memo_expander(disp_single_df, key_prefix="pool")

            st.divider()

            dl_col1, dl_col2 = st.columns(2)
            with dl_col1:
                single_csv_data = filtered_df.to_csv(index=False).encode("utf-8-sig")
                st.download_button(
                    label=f"📥 「{selected_db_race}」のみCSVダウンロード",
                    data=single_csv_data,
                    file_name=f"{selected_db_race}_database.csv",
                    mime="text/csv",
                    use_container_width=True,
                )
            with dl_col2:
                all_csv_data = db_df.to_csv(index=False).encode("utf-8-sig")
                st.download_button(
                    label="📦 全データベース（一括）CSVダウンロード",
                    data=all_csv_data,
                    file_name="race_all_database.csv",
                    mime="text/csv",
                    use_container_width=True,
                )

        else:
            st.markdown("### 🌐 プール済み全レース・全頭一覧")
            
            disp_db_df = disp_db_df[[c for c in clean_strict_cols if c in disp_db_df.columns]]

            if "レース名" in disp_db_df.columns:
                if "総合スコア" in disp_db_df.columns:
                    disp_db_df["_sort_score"] = disp_db_df["総合スコア"].astype(str).str.replace("点", "").str.strip()
                    disp_db_df["_sort_score"] = pd.to_numeric(disp_db_df["_sort_score"], errors="coerce").fillna(0)
                    disp_db_df = disp_db_df.sort_values(by=["レース名", "_sort_score"], ascending=[True, False]).drop(columns=["_sort_score"]).reset_index(drop=True)
                else:
                    disp_db_df = disp_db_df.sort_values(by=["レース名"]).reset_index(drop=True)                    

            search_race = st.text_input("🔍 部分一致テキスト検索（レース名や馬名で絞り込み）", "")
            if search_race:
                mask = (
                    disp_db_df["レース名"].astype(str).str.contains(search_race, na=False) |
                    disp_db_df["馬名"].astype(str).str.contains(search_race, na=False)
                )
                filtered_all_df = disp_db_df[mask]
                filtered_all_df = filtered_all_df[filtered_all_df["馬名"].astype(str).str.strip() != ""].dropna(how="all")
                calc_all_height = min(800, (len(filtered_all_df) + 1) * 38 + 40)
                st.dataframe(
                    filtered_all_df.style.apply(db_highlight_ranks, axis=1),
                    column_config=db_col_config,
                    use_container_width=True,
                    height=calc_all_height,
                    hide_index=True,
                )
            else:
                disp_db_df = disp_db_df[disp_db_df["馬名"].astype(str).str.strip() != ""].dropna(how="all")
                calc_all_height = min(800, (len(disp_db_df) + 1) * 38 + 40)
                st.dataframe(
                    disp_db_df.style.apply(db_highlight_ranks, axis=1),
                    column_config=db_col_config,
                    use_container_width=True,
                    height=calc_all_height,
                    hide_index=True,
                )

            csv_data = db_df.to_csv(index=False).encode("utf-8-sig")
            st.download_button(
                label="📦 データベースをCSVで一括ダウンロード",
                data=csv_data,
                file_name="race_all_database.csv",
                mime="text/csv",
            )
    else:
        st.info("💡 まだプールされたデータはありません。")


# --------------------------------------------------
# 📥 8. 過去CSVデータ ＆ 翌日ラップPDF取込 メニュー
# --------------------------------------------------

elif selected_menu == "📥 過去CSVデータ・各馬ラップPDF取込":
    st.subheader("📥 過去CSVデータ ＆ 各馬ラップPDF取込")

    tab_csv, tab_lap = st.tabs([
        "📦 過去CSVデータ一括取込",
        "⏱️ 各馬ラップPDF取込（後付け紐付け）",
    ])

    # ==================================================
    # タブ1：従来の過去CSVデータ一括取込
    # ==================================================
    with tab_csv:
        st.write("保存・バックアップしてある過去のCSVファイル（一括DB用CSV、または単一レースCSV）をアップロードして、データベースへ一括インポート・同期保存します。")

        uploaded_csv_files = st.file_uploader(
            "📂 バックアップCSVファイルを選択（複数ファイル一括選択可能）",
            type=["csv"],
            accept_multiple_files=True,
            key="backup_csv_uploader",
        )

        if st.button("🚀 過去CSVデータをデータベースへ一括取り込み・同期", use_container_width=True, type="primary"):
            if not uploaded_csv_files:
                st.warning("⚠️ インポートするCSVファイルを1つ以上選択してください！")
            else:
                with st.spinner("📦 CSVデータを読み込み、データベースに自動クレンジング・割り振り保存中..."):
                    imported_dfs = []
                    failed_files = []

                    for csv_file in uploaded_csv_files:
                        try:
                            csv_file.seek(0)
                            try:
                                df_temp = pd.read_csv(csv_file, dtype=str, encoding="utf-8-sig").fillna("")
                            except Exception:
                                csv_file.seek(0)
                                df_temp = pd.read_csv(csv_file, dtype=str, encoding="cp932").fillna("")

                            if not df_temp.empty and "レース名" in df_temp.columns:
                                imported_dfs.append(df_temp)
                            else:
                                failed_files.append(csv_file.name)
                        except Exception as e:
                            failed_files.append(f"{csv_file.name} ({e})")

                    if imported_dfs:
                        try:
                            combined_import_df = pd.concat(imported_dfs, ignore_index=True, sort=False)
                            updated_db = save_to_db(combined_import_df)

                            imported_races = (
                                combined_import_df["レース名"]
                                .dropna()
                                .astype(str)
                                .str.strip()
                                .unique()
                                .tolist()
                            )
                            imported_races = [r for r in imported_races if r]

                            st.success(
                                f"🎉 CSVファイルのインポートが完了しました！ (合計 {len(imported_races)} レース分 / {len(combined_import_df)} 件の馬データ)"
                            )

                            st.markdown("#### 📋 取り込まれた対象レース一覧")
                            for r_name in imported_races:
                                st.write(f"・ `{r_name}`")

                            if failed_files:
                                st.warning(
                                    f"⚠️ 以下のファイルはフォーマット不備または空のためスキップされました: {', '.join(failed_files)}"
                                )

                        except Exception as e:
                            st.error(f"❌ データベース統合処理中にエラーが発生しました: {e}")
                    else:
                        st.error("❌ 有効なCSVデータを取り込めませんでした。ファイルのフォーマットを確認してください。")

    # ==================================================
    # タブ2：JRA公式「各馬ラップタイムPDF」後付け取込
    # ==================================================
    with tab_lap:
        st.write(
            "翌日以降に公開されるJRA公式の**「各馬ラップタイムデータ／ポジションマップPDF」**をアップロードすると、日曜に作成した回顧レポートや評価を壊さず、該当レースの全頭へ**区間ラップ・最高速度・位置取り推移**を自動で後付け保存します（複数レース一括選択可）。"
        )

        # 既存DB内のレース一覧を取得（手動紐付けオプション用）
        _lap_existing_races = []
        if os.path.exists(DB_FILE):
            try:
                _tmp_lap_db = pd.read_csv(DB_FILE, dtype=str).fillna("")
                if not _tmp_lap_db.empty and "レース名" in _tmp_lap_db.columns:
                    _lap_existing_races = sorted(
                        {str(x).strip() for x in _tmp_lap_db["レース名"].tolist() if str(x).strip()},
                        reverse=True,
                    )
            except Exception:
                pass

        manual_target_race = st.selectbox(
            "🎯 紐付け先レース（基本は自動判定／1ファイルのみ取込時に手動指定も可）",
            ["自動判定（推奨）"] + _lap_existing_races,
            index=0,
            key="lap_pdf_manual_target",
        )

        lap_pdf_files = st.file_uploader(
            "📂 JRA公式「各馬ラップタイムPDF」を選択（複数ファイル一括選択可能）",
            type=["pdf"],
            accept_multiple_files=True,
            key="lap_pdf_uploader",
        )

        if st.button(
            "🚀 各馬ラップPDFを解析してデータベースへ後付け保存",
            use_container_width=True,
            type="primary",
            key="btn_import_lap_pdfs",
        ):
            active_key = load_api_key()
            if not active_key:
                st.error("⚠️ Gemini API Key が設定されていません。右上「⚙️ 設定 (☰)」で入力してください！")
            elif not lap_pdf_files:
                st.warning("⚠️ 取り込むラップPDFファイルを1つ以上選択してください！")
            else:
                with st.spinner("⏱️ 全頭の200m区間ラップ・最高速度・ポジション推移を解析し、データベースへ紐付け中..."):
                    try:
                        # 既存DBを読み込み
                        if os.path.exists(DB_FILE):
                            db_df = pd.read_csv(DB_FILE, dtype=str).fillna("")
                            db_df = db_df.replace({"None": "", "none": "", "nan": "", "NaN": ""})
                        else:
                            db_df = pd.DataFrame()

                        if not db_df.empty and "個別ラップデータ" not in db_df.columns:
                            db_df["個別ラップデータ"] = ""

                        def _fix_race_name_typos(s):
                            t = unicodedata.normalize("NFKC", str(s or "")).strip()
                            t = t.replace("ステックス", "ステークス").replace("スティークス", "ステークス")
                            t = t.replace("フューチュリティー", "フューチュリティ")
                            t = t.replace("ヂュベナイル", "ジュベナイル")
                            t = re.sub(r"ステ[ー―‐‑–—\-ッ]?クス", "ステークス", t)
                            return t

                        def _norm_race_key(s):
                            t = _fix_race_name_typos(s)
                            t = re.sub(r"20\d{2}[/\-年]?\d{1,2}[/\-月]?\d{1,2}日?[_\s\-]*", "", t)
                            t = re.sub(r"第\d+回", "", t)
                            # (春)(秋)は区別を残し、それ以外の括弧内は除去
                            t = re.sub(r"[\(（\[【]\s*(春|秋)\s*[\)）\]】]", r"\1", t)
                            t = re.sub(r"[\(（\[【][^\)）\]】]*[\)）\]】]", "", t)
                            t = re.sub(
                                r"(?:^|[_\s])(?:G(?:[123]|III|II|I)|Jpn(?:[123]|III|II|I)|OP|L)(?:$|[_\s])",
                                "",
                                t,
                                flags=re.IGNORECASE,
                            )
                            t = (
                                t.replace("フューチュリティステークス", "FS")
                                .replace("フューチュリティS", "FS")
                                .replace("フューチュリティ", "FS")
                                .replace("ジュベナイルフィリーズ", "JF")
                                .replace("ジュヴェナイルフィリーズ", "JF")
                                .replace("チャンピオンシップ", "CS")
                                .replace("ステークス", "S")
                                .replace("カップ", "C")
                                .replace("トロフィー", "T")
                                .replace("ハンデキャップ", "H")
                                .replace("ヴィクトリアM", "ヴィクトリアマイル")
                            )
                            t = re.sub(r"[_\s・\-ー―‐‑–—ッ]", "", t).lower()
                            return t

                        def _clean_h_num(v):
                            try:
                                return str(int(float(str(v).strip())))
                            except Exception:
                                return re.sub(r"\D", "", str(v))

                        def _clean_h_name(v):
                            return str(v).replace(" ", "").replace("\u3000", "").strip()

                        client = genai.Client(api_key=active_key)
                        updated_races_log = []
                        created_races_log = []

                        for pdf_f in lap_pdf_files:
                            pdf_f.seek(0)
                            pdf_bytes = pdf_f.read()
                            pdf_txt = extract_text_from_pdf(io.BytesIO(pdf_bytes), page_option="全ページ")

                            lap_prompt = f"""あなたは競馬データ解析の専門家です。
添付されたJRA公式「各馬ラップタイムデータ（1ページ目）」および「各馬ポジションマップ（2ページ目）」から、レース情報と出走全頭のラップ・速度・位置取り推移を1頭も漏らさず抽出し、JSON形式のみで出力してください。

※重要：下の抽出テキスト補助はPDFフォント等の都合で長音「ー」抜け・文字化け（例：「ステークス」→「ステックス」等）を含むことがあります。レース名・馬名・開催日・数値は必ず添付PDF原本の見た目を最優先で確認し、正確なJRA公式表記で出力してください。

【抽出テキスト補助】
{pdf_txt}

【出力JSONフォーマット】
{{
  "race_date": "開催日をYYYYMMDDの数字8桁のみで出力（例: 20261206）",
  "race_name": "正確なJRA公式レース名（例: チャンピオンズカップ / 阪神ジュベナイルフィリーズ / 朝日杯フューチュリティステークス）",
  "grade": "グレード（G1 / G2 / G3 / OP 等）",
  "horses": [
    {{
      "rank": "確定着順（数字のみ、例: 1）",
      "horse_num": "馬番（数字のみ、例: 11）",
      "horse_name": "馬名",
      "time": "公式走破タイム（例: 1:50.0）",
      "first_3f": "前半3ハロン（例: 36.2）",
      "pass_1000m": "1000m通過（例: 1:01.3）",
      "last_4f": "上がり4ハロン（例: 48.7）",
      "last_3f": "公式上がり3ハロン（例: 35.8）",
      "last_2f": "上がり2ハロン（例: 23.6）",
      "max_speed_first": "前半最高速度の数値のみ（例: 66.6）",
      "max_speed_last": "後半最高速度の数値のみ（例: 63.7）",
      "section_laps": "200mごとの区間ラップをハイフン繋ぎ（例: 12.9-10.9-12.4-12.4-12.7-12.9-12.2-11.4-12.2）",
      "position_summary": "2ページ目のポジションマップから読み取れる位置取り・タイム差推移の要約（例: 200m+0.3秒好位→1000m+0.3秒2番手→ゴール0.0秒差）"
    }}
  ]
}}
"""
                            resp = client.models.generate_content(
                                model=selected_model,
                                contents=[
                                    lap_prompt,
                                    types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"),
                                ],
                                config=types.GenerateContentConfig(
                                    response_mime_type="application/json",
                                    temperature=0.0,
                                    seed=42,
                                ),
                            )
                            raw_j = re.sub(r"^```[a-zA-Z]*\n?", "", resp.text.strip(), flags=re.MULTILINE)
                            raw_j = re.sub(r"\n?```$", "", raw_j, flags=re.MULTILINE).strip()
                            parsed = json.loads(raw_j)

                            r_date_digits = re.sub(r"\D", "", str(parsed.get("race_date") or ""))
                            r_date = r_date_digits[:8] if len(r_date_digits) >= 8 else ""
                            r_name = _fix_race_name_typos(parsed.get("race_name") or "")
                            r_grade = str(parsed.get("grade") or detect_race_grade(r_name)).strip()
                            horses_data = parsed.get("horses") or []

                            # 馬ごとのサマリー辞書を作成
                            lap_by_num = {}
                            lap_by_name = {}
                            for h in horses_data:
                                h_num_c = _clean_h_num(h.get("horse_num", ""))
                                h_name_c = _clean_h_name(h.get("horse_name", ""))
                                lap_str = (
                                    f"[公式ラップ] 走破:{h.get('time', '-')} | "
                                    f"前半3F:{h.get('first_3f', '-')} / 1000m:{h.get('pass_1000m', '-')} / "
                                    f"上り4F:{h.get('last_4f', '-')} / 上り3F:{h.get('last_3f', '-')} / 上り2F:{h.get('last_2f', '-')} | "
                                    f"最高速度(前{h.get('max_speed_first', '-')}・後{h.get('max_speed_last', '-')}km/h) | "
                                    f"区間:{h.get('section_laps', '-')} | "
                                    f"位置推移:{h.get('position_summary', '-')}"
                                )
                                if h_num_c:
                                    lap_by_num[h_num_c] = (lap_str, h)
                                if h_name_c:
                                    lap_by_name[h_name_c] = (lap_str, h)

                            # DB内の既存レースとマッチング
                            # 優先順：0) 手動指定 → 1) 日付+レース名 → 2) 同日+馬名3頭以上一致 → 3) 同年+レース名 → 4) 同年+馬名大半一致
                            matched_db_race = None
                            if not db_df.empty and "レース名" in db_df.columns:
                                existing_races = [str(x).strip() for x in db_df["レース名"].unique() if str(x).strip()]

                                if (
                                    len(lap_pdf_files) == 1
                                    and manual_target_race != "自動判定（推奨）"
                                    and manual_target_race in existing_races
                                ):
                                    matched_db_race = manual_target_race
                                else:
                                    target_norm = _norm_race_key(r_name)
                                    pdf_h_names = {
                                        _clean_h_name(h.get("horse_name", ""))
                                        for h in horses_data
                                        if _clean_h_name(h.get("horse_name", ""))
                                    }
                                    r_year = r_date[:4] if len(r_date) >= 4 else ""

                                    cands = []
                                    for er in existing_races:
                                        er_rows = db_df[db_df["レース名"].astype(str).str.strip() == er]
                                        has_eval = 0
                                        if "総合スコア" in er_rows.columns:
                                            has_eval = int(
                                                pd.to_numeric(
                                                    er_rows["総合スコア"].astype(str).str.replace("点", "").str.strip(),
                                                    errors="coerce",
                                                )
                                                .fillna(0)
                                                .gt(0)
                                                .any()
                                            )
                                        er_h_names = (
                                            {
                                                _clean_h_name(x)
                                                for x in er_rows["馬名"].tolist()
                                                if _clean_h_name(x)
                                            }
                                            if "馬名" in er_rows.columns
                                            else set()
                                        )
                                        overlap = len(pdf_h_names & er_h_names)

                                        er_year = ""
                                        if "年" in er_rows.columns:
                                            ys = [str(y).strip() for y in er_rows["年"].tolist() if re.fullmatch(r"20\d{2}", str(y).strip())]
                                            if ys:
                                                er_year = ys[0]
                                        if not er_year:
                                            er_year = extract_year_from_race_name(er)

                                        date_ok = bool(r_date and r_date in re.sub(r"\D", "", er))
                                        if not date_ok and r_date:
                                            for dcol in ["日付", "開催日"]:
                                                if dcol in er_rows.columns:
                                                    if er_rows[dcol].astype(str).apply(lambda x: r_date in re.sub(r"\D", "", x)).any():
                                                        date_ok = True
                                                        break

                                        er_norm = _norm_race_key(er)
                                        exact_name = bool(target_norm and er_norm and target_norm == er_norm)
                                        name_ok = bool(
                                            len(target_norm) >= 2
                                            and len(er_norm) >= 2
                                            and (exact_name or target_norm in er_norm or er_norm in target_norm)
                                        )
                                        year_ok = (not r_year) or (er_year == r_year)

                                        cands.append({
                                            "name": er,
                                            "has_eval": has_eval,
                                            "exact_name": exact_name,
                                            "overlap": overlap,
                                            "date_ok": date_ok,
                                            "name_ok": name_ok,
                                            "year_ok": year_ok,
                                        })

                                    min_major = max(8, int(len(pdf_h_names) * 0.7)) if pdf_h_names else 999
                                    for tier in (
                                        [c for c in cands if c["date_ok"] and c["name_ok"]],
                                        [c for c in cands if c["date_ok"] and c["overlap"] >= 3],
                                        [c for c in cands if c["year_ok"] and c["name_ok"]],
                                        [c for c in cands if c["year_ok"] and c["overlap"] >= min_major],
                                    ):
                                        if tier:
                                            best = sorted(
                                                tier,
                                                key=lambda c: (c["has_eval"], c["exact_name"], c["overlap"], c["name"]),
                                                reverse=True,
                                            )[0]
                                            matched_db_race = best["name"]
                                            break

                            if matched_db_race:
                                mask = db_df["レース名"].astype(str).str.strip() == matched_db_race
                                hit_cnt = 0
                                for idx in db_df.index[mask]:
                                    d_num = _clean_h_num(db_df.at[idx, "馬番"]) if "馬番" in db_df.columns else ""
                                    d_name = _clean_h_name(db_df.at[idx, "馬名"]) if "馬名" in db_df.columns else ""
                                    found_tuple = lap_by_num.get(d_num) or lap_by_name.get(d_name)
                                    if found_tuple:
                                        db_df.at[idx, "個別ラップデータ"] = found_tuple[0]
                                        for _col, _h_key in [("確定着順", "rank"), ("タイム", "time"), ("上り3F", "last_3f")]:
                                            if _col not in db_df.columns:
                                                db_df[_col] = ""
                                            _new_v = str(found_tuple[1].get(_h_key, "")).strip()
                                            if _new_v and not str(db_df.at[idx, _col]).strip():
                                                db_df.at[idx, _col] = _new_v
                                        hit_cnt += 1
                                updated_races_log.append(f"`{matched_db_race}`（{hit_cnt}頭にラップ紐付け完了）")
                            else:
                                # DB未登録レースの場合は新規レコードとして追加
                                new_r_title = f"{r_date or time.strftime('%Y%m%d')}_{r_name}_{r_grade}"
                                new_rows = []
                                for h in horses_data:
                                    h_num_c = _clean_h_num(h.get("horse_num", ""))
                                    h_name_c = _clean_h_name(h.get("horse_name", ""))
                                    found_tuple = lap_by_num.get(h_num_c) or lap_by_name.get(h_name_c)
                                    new_rows.append({
                                        "確定着順": str(h.get("rank", "")).strip(),
                                        "レース名": new_r_title,
                                        "馬番": h_num_c,
                                        "馬名": str(h.get("horse_name", "")).strip(),
                                        "タイム": str(h.get("time", "")).strip(),
                                        "上り3F": str(h.get("last_3f", "")).strip(),
                                        "個別ラップデータ": found_tuple[0] if found_tuple else "",
                                        "年": (r_date[:4] if len(r_date) >= 4 else time.strftime("%Y")),
                                    })
                                if new_rows:
                                    db_df = pd.concat([db_df, pd.DataFrame(new_rows)], ignore_index=True, sort=False).fillna("")
                                    created_races_log.append(f"`{new_r_title}`（{len(new_rows)}頭を新規登録）")

                        # DB保存＆年度別同期＆GitHubバックアップ
                        if not db_df.empty:
                            if "年" not in db_df.columns:
                                db_df["年"] = ""
                            if "レース名" in db_df.columns:
                                _fb_years = db_df["レース名"].apply(extract_year_from_race_name)
                                _valid_y = db_df["年"].astype(str).str.strip().str.fullmatch(r"20\d{2}")
                                db_df.loc[~_valid_y, "年"] = _fb_years[~_valid_y]

                            db_df.to_csv(DB_FILE, index=False, encoding="utf-8-sig")
                            sync_text_to_github(DB_FILE, db_df.to_csv(index=False), "Update individual lap data in umael_database.csv")
                            if "年" in db_df.columns:
                                for y_val, y_grp in db_df.groupby("年"):
                                    y_str = str(y_val).strip()
                                    if re.fullmatch(r"20\d{2}", y_str):
                                        y_dir = os.path.join(DATA_DIR, y_str)
                                        os.makedirs(y_dir, exist_ok=True)
                                        y_grp.to_csv(os.path.join(y_dir, DB_FILE), index=False, encoding="utf-8-sig")

                        if updated_races_log or created_races_log:
                            st.success("🎉 各馬ラップPDFの解析＆データベース保存が完了しました！（既存の回顧・評価データはそのまま保持されています）")
                            for msg in updated_races_log:
                                st.write(f"✅ **既存レースへ後付け合体：** {msg}")
                            for msg in created_races_log:
                                st.write(f"🆕 **新規レースとして保存：** {msg}")
                        else:
                            st.warning("⚠️ 紐付け可能なデータが見つかりませんでした。")

                    except Exception as e:
                        st.error(f"❌ ラップPDFの解析・保存中にエラーが発生しました: {e}")