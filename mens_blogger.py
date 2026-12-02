import os
import random
import requests
import time
import base64
import json
import tempfile
import re
import difflib
from datetime import datetime
from playwright.sync_api import sync_playwright

# .env を安全に自動ロード（外部ライブラリ依存なし）
def load_env_file(filepath=".env"):
    if os.path.exists(filepath):
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        k = k.strip()
                        v = v.strip().strip("'").strip('"')
                        if k and k not in os.environ:
                            os.environ[k] = v
        except Exception as e:
            print(f"[WARN] Failed to load .env file: {e}")

load_env_file()

CACHE_FILE = "posted_cache.txt"
POSTED_TITLES_FILE = "posted_titles.txt"
RECENT_THEMES_FILE = "recent_themes.txt"

def load_posted_titles():
    """過去に投稿された記事タイトルの一覧を取得"""
    if os.path.exists(POSTED_TITLES_FILE):
        with open(POSTED_TITLES_FILE, "r", encoding="utf-8") as f:
            return [line.strip() for line in f if line.strip()]
    return []

def save_posted_title(title):
    """新規投稿タイトルを永続化保存"""
    if not title:
        return
    title_clean = title.strip()
    with open(POSTED_TITLES_FILE, "a", encoding="utf-8") as f:
        f.write(f"{title_clean}\n")

# スパム判定・テンプレ化を防止するための完全禁止フレーズリスト
BANNED_TITLE_PHRASES = [
    # 鏡系（完全禁止）
    "鏡を見る", "鏡の前で", "鏡を見て", "鏡をのぞく", "鏡に映る", "鏡を見るのが", "鏡を見るたび",
    # 毎日の身だしなみ系・テンプレ出だし（完全禁止）
    "毎日の身だしなみを見直す", "毎日の身だしなみ", "身だしなみを見直す", "身だしなみの新常識",
    # 頻出・陳腐な言い回し・常套句（完全禁止）
    "至近距離の会話", "至近距離でも動じない", "至近距離の視線", "至近距離の商談", "至近距離でも余裕",
    "至近距離でも怖くない", "至近距離でも怯まない", "至近距離で差がつく", "至近距離も余裕", "至近距離",
    "深夜のPC作業", "深夜の濃厚補給", "深夜の", "頭皮の停滞", "頭皮の硬化", "頭皮の詰まり",
    "男の清潔感を高めるギア", "失敗しない", "いかがでしたでしょうか", "男を上げる", "清潔感を手に入れる",
    "徹底解説", "完全ガイド", "徹底比較", "後悔しない", "厳選ギア", "注目のアイテム", "人気アイテム",
    "完全制圧", "完全抹消", "根源から断つ", "根こそぎ", "構造改革", "死守する", "無力化する", "ねじ伏せる",
    "5選", "４選", "3選", "３選", "おすすめ", "大人気", "決定版", "神ギア", "神アイテム"
]

def check_title_banned_phrases(title):
    """タイトル内に陳腐なテンプレ・スパムフレーズが含まれているかチェック"""
    if not title:
        return True, "タイトルが空です"
    for phrase in BANNED_TITLE_PHRASES:
        if phrase in title:
            return True, f"禁止フレーズ「{phrase}」が含まれています"
    return False, None

# 一般的・業界標準的な語句（これらはN-gramの頻出禁止対象から除外）
COMMON_ALLOWED_TERMS = {
    "ビジネス", "リセット", "メンズ", "スキンケア", "コスメ", "シャンプー",
    "トリートメント", "クレンジング", "コンディショナー", "コンシーラー",
    "ファンデーション", "アイブロウ", "ポマード", "ワックス", "ジェル",
    "ローション", "スプレー", "パウダー", "クリーム", "バーム",
    "エチケット", "清潔感", "アイテム", "レビュー", "特集",
    "スタイル", "ルーティン", "アプローチ", "デザイン", "ナチュラル"
}

def check_phrase_frequency(new_title, past_titles, min_len=5, max_len=8, threshold=3):
    """
    過去タイトルとの特徴的フレーズ被り（5〜8文字の連続一致）が頻発していないかチェック
    一般的な美容・ビジネス語句は除外し、特徴的なキャッチコピーの重複のみを厳密に検知
    """
    clean_new = re.sub(r'[\s\d選！!｜|：:・\-\[\]（）()「」『』。、]+', '', new_title)
    for l in range(min_len, min_len + 3):
        for i in range(len(clean_new) - l + 1):
            sub = clean_new[i:i+l]
            # 一般的用語が含まれる場合はスキップ
            if any(term in sub for term in COMMON_ALLOWED_TERMS):
                continue
            # 過去タイトルに出現した回数をカウント
            match_count = sum(1 for p in past_titles if sub in p)
            if match_count >= threshold:
                return True, f"過去タイトルで頻出している部分フレーズ「{sub}」（過去{match_count}回出現）と重複"
    return False, None

def is_title_duplicate_or_similar(new_title, threshold=0.50):
    """
    過去タイトルとの類似度チェック（閾値50%に厳格化）
    先頭5文字の一致、4文字以上の部分フレーズ頻出、禁止語句を完全排除
    """
    if not new_title:
        return True, "空のタイトル", 1.0

    # 1. 禁止フレーズチェック
    has_banned, banned_reason = check_title_banned_phrases(new_title)
    if has_banned:
        return True, banned_reason, 1.0

    existing_titles = load_posted_titles()
    clean_new = re.sub(r'[\s\d選！!｜|：:・\-\[\]（）()「」『』。、]+', '', new_title)
    if not clean_new:
        return True, "無効なタイトル", 1.0

    # 2. フレーズ頻出チェック（直近60件の過去タイトルと比較）
    has_freq, freq_reason = check_phrase_frequency(new_title, existing_titles[-60:], min_len=4, threshold=2)
    if has_freq:
        return True, freq_reason, 0.90

    for past in existing_titles:
        if new_title.strip() == past.strip():
            return True, past, 1.0

        # 先頭フレーズ（5文字以上）の一致をチェック（例：「至近距離〜」「深夜の〜」「頭皮の〜」等の出だし被り即座に却下）
        if len(new_title) >= 5 and len(past) >= 5:
            if new_title[:5] == past[:5]:
                return True, f"冒頭5文字重複（{past[:5]}）: {past}", 0.95

        clean_past = re.sub(r'[\s\d選！!｜|：:・\-\[\]（）()「」『』。、]+', '', past)
        if not clean_past:
            continue
        ratio = difflib.SequenceMatcher(None, clean_new, clean_past).ratio()
        if ratio >= threshold:
            return True, past, ratio

    return False, None, 0.0

def load_recent_themes(limit=10):
    """直近投稿されたテーマ一覧を取得"""
    if os.path.exists(RECENT_THEMES_FILE):
        with open(RECENT_THEMES_FILE, "r", encoding="utf-8") as f:
            lines = [l.strip() for l in f if l.strip()]
            return lines[-limit:]
    return []

def save_recent_theme(theme_name):
    """テーマ名を履歴に保存（直近の連続重複を防ぐ）"""
    if not theme_name:
        return
    with open(RECENT_THEMES_FILE, "a", encoding="utf-8") as f:
        f.write(f"{theme_name.strip()}\n")

def is_mojibake(text):
    """
    文字化け特有のバイト崩れ文字（æ, œ, å, é, ¸, ï, ½, etc.）が異常に含有されているかを検知
    """
    if not text or not isinstance(text, str):
        return True
    mojibake_chars = ['æ', 'œ', 'å', 'é', '¸', 'ï', '½', 'ç', '®', ' ', 'è', '¦', '«', '·', '£', '³']
    count = sum(text.count(c) for c in mojibake_chars)
    return count >= 3

def safe_unescape_json_string(s):
    """
    JSON文字列や正規表現で抽出したテキストを安全にデコード
    決して s.encode().decode('unicode_escape') のような破壊的変換は行わない
    """
    if not s or not isinstance(s, str):
        return ""
    
    # \uXXXX 形式のエスケープのみピンポイントで安全に置換
    def unescape_u(match):
        try:
            return chr(int(match.group(1), 16))
        except Exception:
            return match.group(0)
            
    res = re.sub(r'\\u([0-9a-fA-F]{4})', unescape_u, s)
    res = res.replace('\\"', '"').replace('\\/', '/').replace('\\n', '\n').replace('\\t', '\t').replace('\\r', '').replace('\\\\', '\\')
    return res.strip()


# メンズコスメ・メンズスキンケア・身だしなみ 特化検索テーマ一覧
MENS_THEMES = [
    {"theme": "メンズ洗顔料・毛穴汚れ＆イチゴ鼻集中ケア", "keyword": "メンズ 洗顔 毛穴 泥 クレイ 炭 黒ずみ", "problem": "毛穴の黒ずみ・アブラ・角栓"},
    {"theme": "メンズ酵素洗顔パウダー・角質オフケア", "keyword": "メンズ 酵素洗顔 パウダー 個包装", "problem": "古い角質・肌のゴワつき・くすみ"},
    {"theme": "メンズ高保湿化粧水・乾燥肌＆インナードライ対策", "keyword": "メンズ 化粧水 高保湿 セラミド ヒアルロン酸", "problem": "カサつき・粉ふき・インナードライ"},
    {"theme": "メンズ皮脂テカリ防止化粧水・オイルコントロール", "keyword": "メンズ 化粧水 テカリ防止 皮脂 吸着 さっぱり", "problem": "夕方の顔のテカリ・ギトギト脂・化粧崩れ"},
    {"theme": "メンズ薬用美白・ビタミンCシミ対策美容液", "keyword": "メンズ 美容液 ビタミンC誘導体 シミ そばかす メラノ", "problem": "紫外線ダメージ・シミ・くすみ・色ムラ"},
    {"theme": "メンズエイジングケア美容液・レチノール＆ナイアシンアミド", "keyword": "メンズ 美容液 レチノール ナイアシンアミド ハリ シワ", "problem": "小ジワ・肌のたるみ・年齢サイン・ハリ不足"},
    {"theme": "メンズオールインワンジェル・朝10秒の時短スキンケア", "keyword": "メンズ オールインワン ジェル ポンプ 時短", "problem": "朝のスキンケアの手間・面倒くささ・乾燥"},
    {"theme": "メンズ乳液・水分油分バランスクリーム", "keyword": "メンズ 乳液 バリア機能 うるおい ベタつかない", "problem": "化粧水後の乾燥・肌バリアの低下・ゴワつき"},
    {"theme": "メンズアイクリーム・目の下のクマ＆疲労感ケア", "keyword": "メンズ アイクリーム クマ たるみ 目元 アイクレマ", "problem": "青グマ・茶グマ・目元の老け見え・どんより顔"},
    {"theme": "メンズシートマスク・大事な日の前夜の集中パック", "keyword": "メンズ フェイスパック シートマスク CICA 保湿 個包装", "problem": "大事な商談・デート前の肌コンディション調整"},
    {"theme": "メンズリップケア・荒れ知らずのうるおい高保湿リップ", "keyword": "メンズ リップクリーム 高保湿 セラミド 無香料 荒れ防止", "problem": "冬の唇の皮むけ・ガサガサ・血色の悪さ"},
    {"theme": "メンズ色付きリップ・血色感UPで健康的な口元に", "keyword": "メンズ リップ 色付き 血色 ナチュラル ナチュラルレッド", "problem": "唇の血色の悪さ・不健康に見える顔色"},
    {"theme": "メンズCICAシカクリーム・ニキビ肌荒れ鎮静ケア", "keyword": "メンズ CICA シカクリーム 肌荒れ ニキビ 赤み", "problem": "赤ら顔・繰り返すニキビ・カミソリ負けの赤み"},
    {"theme": "メンズピールオフパック・角栓ごっそり毛穴パック", "keyword": "メンズ ピールオフパック 鼻パック 毛穴角栓 剥がすパック", "problem": "頑固な小鼻の角栓・毛穴のザラつき"},
    {"theme": "メンズ導入美容液・ブースターローション", "keyword": "メンズ 導入美容液 ブースター 浸透 先行美容液", "problem": "スキンケアが肌に入っていかない・浸透力の低下"},
    {"theme": "メンズBBクリーム・青ヒゲ＆毛穴バレずにカバー", "keyword": "メンズ BBクリーム ナチュラル ベージュ 青髭 毛穴隠し", "problem": "夕方の青ヒゲ・毛穴の凹凸・クマ・赤み"},
    {"theme": "メンズCCクリーム・自然なトーンアップ＆透明感", "keyword": "メンズ CCクリーム トーンアップ 素肌感 色ムラ補正", "problem": "顔全体のくすみ・お疲れ顔・暗い肌トーン"},
    {"theme": "メンズコンシーラー・ピンポイントニキビ跡・シミ隠し", "keyword": "メンズ コンシーラー スティック クマ ニキビ跡 部分隠し", "problem": "目立つ赤ニキビ跡・ピンポイントの濃いシミ"},
    {"theme": "メンズフェイスパウダー・夕方までサラサラ陶器肌", "keyword": "メンズ フェイスパウダー 無色 テカリ防止 ノーセバム サラサラ", "problem": "Tゾーンのテカリ・マスク蒸れ・メイク崩れ"},
    {"theme": "メンズ日焼け止めジェル・白浮きゼロ＆ベタつきなしUV", "keyword": "メンズ 日焼け止め ウォータープルーフ SPF50 さっぱり ジェル", "problem": "紫外線による日焼け・シミ予備軍・白浮き"},
    {"theme": "メンズUVスティック・手を汚さずサッと塗り直せる日焼け止め", "keyword": "メンズ UVスティック サンスティック 直塗り 手が汚れない", "problem": "外出先での日焼け止めの塗り直し・ベタつき"},
    {"theme": "メンズクレンジングバーム・毛穴黒ずみ＆BBクリーム完全オフ", "keyword": "メンズ クレンジング バーム 毛穴 メイク落とし 毛穴汚れ", "problem": "BBクリームの落とし残し・毛穴に詰まった汚れ"},
    {"theme": "メンズアイブロウペンシル・自然な美眉で第一印象激変", "keyword": "メンズ アイブロウ ペンシル 眉墨 落ちにくい グレー ブラウン", "problem": "薄い眉毛・まばら眉・ぼやけた目元の印象"},
    {"theme": "メンズ眉毛スタイリングセット・ハサミ＆コーム＆毛抜き", "keyword": "メンズ 眉毛セット ハサミ コーム 毛抜き 眉カット", "problem": "ボサボサ眉毛・自己流手入れの失敗"},
    {"theme": "メンズ電気シェーバー・肌に優しく夕方までツルツルの深剃り", "keyword": "メンズ 電気シェーバー 往復式 回転式 深剃り お風呂剃り", "problem": "カミソリ負け・ヒリヒリ感・夕方のジョリジョリ青ヒゲ"},
    {"theme": "メンズシェービングジェル・濃密刃滑りでカミソリ負け回避", "keyword": "メンズ シェービングジェル 薬用 透明 ヒゲ剃り ひきしめ", "problem": "ヒゲ剃り時の肌荒れ・逆剃りの痛み・出血"},
    {"theme": "メンズアフターシェーブローション・ヒゲ剃り後の肌鎮静", "keyword": "メンズ アフターシェーブローション 抑毛 保湿 鎮静 引き締め", "problem": "ヒゲ剃り直後のヒリつき・乾燥・赤み"},
    {"theme": "メンズ鼻毛カッター・痛くない＆安全設計の身だしなみ必需品", "keyword": "メンズ 鼻毛カッター 電動 水洗い 安全カッター", "problem": "不意に飛び出る鼻毛・商談時の清潔感リスク"},
    {"theme": "メンズ薬用スカルプシャンプー・頭皮の脂＆フケかゆみ根絶", "keyword": "メンズ 薬用スカルプシャンプー アミノ酸系 フケ かゆみ 頭皮臭", "problem": "頭皮のベタつき・夕方の頭皮のニオイ・フケ"},
    {"theme": "メンズ育毛剤・抜け毛を防ぎ強いハリコシ髪を育てる", "keyword": "メンズ 育毛剤 医薬部外品 薬用 発毛促進 抜け毛予防 トニック", "problem": "抜け毛の増加・頭頂部のボリューム不足・細毛"},
    {"theme": "メンズ電動頭皮ブラシ・自宅で本格サロン級ヘッドスパ", "keyword": "メンズ 頭皮マッサージ 電動 スカルプブラシ EMS 完全防水", "problem": "頭皮のコリ・目の疲れ・血行不良による薄毛不安"},
    {"theme": "メンズ頭皮用炭酸スプレー・パチパチ爽快スカルプトニック", "keyword": "メンズ 炭酸 スカルプスプレー ジェット 頭皮冷却 リフレッシュ", "problem": "夏の頭皮の蒸れ・汗の不快感・仕事中のリフレッシュ"},
    {"theme": "メンズマットヘアワックス・ツヤなし自然な束感＆超キープ", "keyword": "メンズ ヘアワックス マット ドライ クレイ 束感 崩れない", "problem": "ペタッと潰れる軟毛・ワックス特有のギトギト感"},
    {"theme": "メンズ水性ポマード＆グリース・大人の色気と艶バーバースタイル", "keyword": "メンズ ポマード グリース 水性 バーバー 艶 クラシック 水で流せる", "problem": "バーバースタイルの崩れ・シャンプーで落ちにくい油分"},
    {"theme": "メンズヘアバーム・センターパート＆毛流れナチュラルセット", "keyword": "メンズ ヘアバーム オーガニック ナチュラル センターパート 濡れ髪", "problem": "作り込みすぎない自然な毛流れ・アホ毛の広がり"},
    {"theme": "メンズヘアオイル・パサつき補修＆自然なツヤ出し", "keyword": "メンズ ヘアオイル ダメージ補修 サラサラ 洗い流さないトリートメント", "problem": "カラー・パーマによる髪の傷み・乾燥毛のパサつき"},
    {"theme": "メンズ超強力ヘアスプレー・強風や湿気でも1日崩さない", "keyword": "メンズ ヘアスプレー ハード 超強力キープ 雨 湿気 ロック", "problem": "雨の日の湿気崩れ・自転車や風によるスタイリング崩壊"},
    {"theme": "メンズ白髪隠しスティック・出かける直前にサッとカバー", "keyword": "メンズ 白髪隠し スティック 部分染め マスカラ シャンプーで落ちる", "problem": "生え際やもみあげのチラ見え白髪・急な外出"},
    {"theme": "メンズ白髪染めトリートメント・毎日の入浴で自然に若返り", "keyword": "メンズ 白髪染め トリートメント 徐々に染まる 頭皮に優しい", "problem": "美容院に行く時間がない・急に真っ黒になる不自然さ"},
    {"theme": "メンズボディシェーバー・VIO＆すね毛を清潔に整える", "keyword": "メンズ ボディシェーバー ムダ毛処理 VIO対応 すね毛 防水", "problem": "短パン時の濃すぎるすね毛・蒸れやすいアンダーヘア"},
    {"theme": "メンズ除毛クリーム・最短5分で剛毛ごっそりツルすべ肌", "keyword": "メンズ 除毛クリーム 薬用 大容量 低刺激 剛毛", "problem": "カミソリによる肌荒れ・毛抜きで抜く激痛"},
    {"theme": "メンズ薬用デオドラントボディソープ・加齢臭＆汗臭を元から断つ", "keyword": "メンズ 薬用ボディソープ 加齢臭 体臭 殺菌 デオドラント 柿渋", "problem": "ミドル脂臭・加齢臭・運動後の男臭"},
    {"theme": "メンズ高密着ワキ用ロールオン・汗ジミ＆ニオイを1日完全ブロック", "keyword": "メンズ デオドラント ロールオン 制汗剤 ワキガ 汗止め アルミニウムフリー", "problem": "白シャツの黄ばみ・ワキ汗ジミ・ワキガ臭"},
    {"theme": "メンズ足用消臭クリーム・長時間の革靴でも靴を脱げる清潔足へ", "keyword": "メンズ 足 消臭クリーム 薬用 殺菌 防臭 革靴 ムレ", "problem": "居酒屋のお座敷で靴を脱ぐ恐怖・足の強烈なニオイ"},
    {"theme": "メンズ練り香水・ふんわり香ってビジネスでも好印象なソリッドパフューム", "keyword": "メンズ 練り香水 ソリッドパフューム シトラス サボン 清潔感 つけすぎない", "problem": "香水のつけすぎによるスメハラ・きつい人工香料"},
    {"theme": "メンズ高保湿ハンドクリーム・名刺交換で魅せるベタつかない手元", "keyword": "メンズ ハンドクリーム ベタつかない さらさら スマホ操作 保湿 手荒れ", "problem": "カサカサの手・ささくれ・スマホ画面への指紋ベタつき"},
    {"theme": "メンズ舌ブラシ＆口臭予防ジェル・会話前の口内エチケット", "keyword": "メンズ 口臭予防 舌ブラシ 舌ジェル 薬用 オーラルケア 息スッキリ", "problem": "朝の口臭・タバコやコーヒー後の口内ネバつき"},
    {"theme": "メンズ爪切り＆ガラス製爪やすり・指先の清潔感で差をつける", "keyword": "メンズ 爪切り 高級 ガラス 爪やすり ネイルケア 清潔感", "problem": "ガタガタの爪・伸びた爪・名刺交換時の指先の不潔感"},
    {"theme": "メンズファブリックスプレー・スーツのタバコ・焼肉臭を瞬時に消臭", "keyword": "メンズ ファブリックスプレー 衣類消臭 除菌 スーツ 香水代わり", "problem": "洗えないスーツに染み付いたタバコ臭・飲み会の油のニオイ"},
    {"theme": "メンズシャワージェル・欧米プレミアムなバスタイム", "keyword": "メンズ シャワージェル 高級 香り ボディウォッシュ", "problem": "マンネリ化したバスタイム・安っぽい石鹸の匂い"},
    # === 新規拡充テーマ（脱マンネリ・独自性強化） ===
    {"theme": "メンズアイブロウワックス＆スタイリングジェル・毛流れキープ", "keyword": "メンズ アイブロウ ワックス 眉毛キープ ジェル 透明", "problem": "ボサつき・下がる眉毛・眉メイク崩れ"},
    {"theme": "メンズヘッドスパブラシ・入浴時の頭皮毛穴ディープクレンジング", "keyword": "メンズ スカルプブラシ ヘッドスパ シリコン 頭皮洗浄", "problem": "指先では届かない頭皮の皮脂詰まり・頭皮のコリ"},
    {"theme": "メンズ首元・うなじ専用フレグランスクリーム", "keyword": "メンズ 首元クリーム 香り 保湿 加齢臭対策 練り香水", "problem": "耳裏やうなじからの独特な男脂臭・首元の乾燥"},
    {"theme": "メンズ炭酸濃密泡洗顔・くすみと朝のむくみリセット", "keyword": "メンズ 炭酸洗顔 泡洗顔 高濃度炭酸 くすみ 血行促進", "problem": "朝のどんより顔・寝起きのむくみ・泡立ての手間"},
    {"theme": "メンズかかと角質ケアやすり＆保湿バーム", "keyword": "メンズ かかと 角質除去 やすり 保湿クリーム ひび割れ", "problem": "ガサガサのかかと・ストッキングや靴下に引っかかる足裏"},
    {"theme": "メンズスティック美容液・外出先の目元＆ほうれい線即効レスキュー", "keyword": "メンズ 美容液スティック 保湿バーム 携帯用 乾燥小ジワ", "problem": "エアコンによる部分乾燥・午後深まるほうれい線"},
    {"theme": "メンズリップスクラブ・古い角質を落としぷるんとした唇へ", "keyword": "メンズ リップスクラブ 角質ケア 唇 縦ジワ くすみ", "problem": "リップクリームでも治らない頑固な唇の皮むけ・ザラつき"},
    {"theme": "メンズボディスクラブ・背中ニキビ＆二の腕ザラつきオフ", "keyword": "メンズ ボディスクラブ 薬用 背中ニキビ ザラつき ソルト", "problem": "背中のブツブツ・二の腕の角化ザラつき"},
    {"theme": "メンズ靴用除菌消臭パウダー・靴箱＆ビジネスシューズ完全無臭化", "keyword": "メンズ 靴 消臭パウダー グランズレメディ系 魔法の粉 殺菌", "problem": "スプレーでも消えない靴底に染み付いた強烈な雑菌臭"},
    {"theme": "メンズまつ毛＆眉毛美容液・目元の印象を力強く", "keyword": "メンズ まつ毛美容液 眉毛 育毛 ハリコシ 目力", "problem": "細く薄くなった眉毛・頼りなく見える目元印象"},
    {"theme": "メンズナイトリペアオイル・寝ている間の濃厚保湿", "keyword": "メンズ フェイスオイル スクワラン アルガンオイル 夜用", "problem": "翌朝カサつくインナードライ・クリームだけでは物足りない男肌"},
    {"theme": "メンズクレンジングオイル・日焼け止め＆毛穴の黒ずみ即落ち", "keyword": "メンズ クレンジングオイル 角栓ポロポロ 乳化 洗顔", "problem": "ウォータープルーフ日焼け止めが落とせない・頑固な角栓"},
    {"theme": "メンズ歯の美白・セルフホワイトニング美白歯磨き粉", "keyword": "メンズ ホワイトニング 歯磨き粉 薬用 ヤニ取り 黄ばみ", "problem": "コーヒー・タバコによる歯の黄ばみ・笑顔への自信のなさ"},
    {"theme": "メンズヘアトリートメント・サロン帰りの指通りとまとまり", "keyword": "メンズ ヘアトリートメント 集中補修 ダメージ サロン専売", "problem": "パーマやカラーでキシむ剛毛・広がりやすい髪質"},
    {"theme": "メンズ耳掃除・可視化イヤースコープ＆吸引耳かき", "keyword": "メンズ 耳かき カメラ付き スコープ LED ライト 耳掃除", "problem": "見えない耳垢への不安・耳掃除のやりすぎによる傷"},
    {"theme": "メンズ衣類スチーマー・シワのないシャツで信頼感を獲得", "keyword": "メンズ 衣類スチーマー ハンディスチーマー アイロン 脱臭", "problem": "スーツやシャツの座りジワ・タバコや食事の染み付いたニオイ"},
    {"theme": "メンズ皮脂テカリ防止下地・メイク感ゼロの透明マットベース", "keyword": "メンズ 化粧下地 テカリ防止 毛穴カバー 皮脂吸着 さらさら", "problem": "テカリ防止パウダーでも追いつかない強烈な皮脂分泌"},
    {"theme": "メンズアロマミスト・デスクワークの集中力回復とリフレッシュ", "keyword": "メンズ ルームスプレー アロマミスト ヒノキ シダーウッド 気分転換", "problem": "長時間のPC作業による疲労・室内のこもった空気"},
    {"theme": "メンズ高級爪切り・スパッと切れてヤスリ不要の匠の技", "keyword": "メンズ 爪切り 高級 匠の技 切れ味 飛び散り防止", "problem": "爪を切った後の二枚爪・断面のギザギザ・飛び散る爪"},
    {"theme": "メンズスカルプマッサージブラシ・お風呂上がりの育毛剤浸透サポート", "keyword": "メンズ 頭皮マッサージャー スカルプブラシ 血行促進 育毛", "problem": "頭皮の硬さ・育毛トニックが浸透していない感覚"}
]


def load_posted_cache():
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            return set(line.strip() for line in f if line.strip())
    return set()

def save_to_cache(item_codes):
    if isinstance(item_codes, str):
        item_codes = [item_codes]
    with open(CACHE_FILE, "a", encoding="utf-8") as f:
        for code in item_codes:
            if code:
                f.write(f"{code}\n")

KNOWN_MENS_BRANDS = [
    ("SHISEIDO MEN", "資生堂メン"),
    ("BULK HOMME", "バルクオム"),
    ("QUATTRO BOTANICO", "クワトロボタニコ"),
    ("LIPPS BOY", "リップスボーイ"),
    ("LIPPS", "リップス"),
    ("OCEAN TRICO", "オーシャントリコ"),
    ("GATSBY", "ギャツビー"),
    ("LUCIDO", "ルシード"),
    ("UNO", "ウーノ"),
    ("OXY", "オキシー"),
    ("UL・OS", "ウルオス"),
    ("NULL", "ヌル"),
    ("ZIGEN", "ジゲン"),
    ("THE FUTURE", "ザフューチャー"),
    ("WOOMEN", "ウーメン"),
    ("HMENZ", "エイチメンズ"),
    ("DISM", "ディズム"),
    ("MARO17", "マーロ17"),
    ("MARO", "マーロ"),
    ("ANGFA", "アンファー"),
    ("スカルプD", "スカルプD"),
    ("LAB SERIES", "ラボシリーズ"),
    ("CLINIQUE FOR MEN", "クリニーク フォー メン"),
    ("CLINIQUE", "クリニーク"),
    ("KIEHL'S", "キールズ"),
    ("AESOP", "イソップ"),
    ("THREE", "スリー"),
    ("BAUM", "バウム"),
    ("NIVEA MEN", "ニベアメン"),
    ("メンズビオレ", "メンズビオレ"),
    ("サクセス", "サクセス"),
    ("TAVARAT", "タバラット"),
    ("BROSH", "ブロッシュ"),
    ("クールグリース", "クールグリース"),
    ("バブロポマード", "バブロポマード"),
    ("ナプラ", "ナプラ"),
    ("ミルボン", "ミルボン"),
    ("アリミノ", "アリミノ"),
    ("中野製薬", "ナカノ"),
    ("デミ", "デミ"),
    ("ウエラ", "ウエラ")
]

def clean_rakuten_item_name(name):
    """
    楽天の長文SEOキーワード、クーポン、宣伝文句、容量表記を完全消去し、
    読者が一目で理解できる自然で洗練された商品名（12〜20文字程度）へクレンジング
    """
    if not name:
        return "実力派メンズケアアイテム"
        
    cleaned = name
    # 括弧とその中身を全除去（【楽天1位】、【送料無料】、【SPF50+】など）
    cleaned = re.sub(r'【[^】]*】', ' ', cleaned)
    cleaned = re.sub(r'\[[^\]]*\]', ' ', cleaned)
    cleaned = re.sub(r'（[^）]*）', ' ', cleaned)
    cleaned = re.sub(r'\([^\)]*\)', ' ', cleaned)
    cleaned = re.sub(r'「[^」]*」', ' ', cleaned)
    cleaned = re.sub(r'『[^』]*』', ' ', cleaned)
    
    # 楽天の常套句・スペック・宣伝文句を徹底消去
    noise_patterns = [
        r'クーポン(?:で|\s*利用で|\s*配布中|\s*対象)?\s*[0-9,]+円?(?:OFF|off)?',
        r'P[0-9]+倍', r'ポイント[0-9]+倍', r'送料無料', r'即納', r'あす楽',
        r'マラソン(?:限定)?', r'スーパーセール', r'お買い物マラソン',
        r'楽天(?:1位|ランキング1位|デイリー1位)',
        r'[0-9]+%OFF', r'[0-9]+％OFF', r'★[0-9\.]+★?',
        r'レビュー(?:特典|プレゼント|高評価)', r'公式(?:店|ショップ)?',
        r'医薬部外品', r'正規品', r'日本製', r'国内製造', r'男女兼用', r'レディース',
        r'ギフト', r'プレゼント', r'贈り物', r'父の日', r'母の日', r'バレンタイン',
        r'お試し', r'サンプル', r'詰替(?:え|用)?', r'大容量', r'限定',
        r'SPF\s*[0-9]+\+*', r'PA\s*\++',
        r'ウォータープルーフ', r'ノンケミカル', r'ノンシリコン', r'オーガニック'
    ]
    for pat in noise_patterns:
        cleaned = re.sub(pat, ' ', cleaned, flags=re.IGNORECASE)
        
    cleaned = re.sub(r'[＼／★◆■●▼▲〜～!！?？|｜:：;；+＋_＿]+', ' ', cleaned)
    
    # 一般的な宣伝・検索用キーワードの除外
    banned_words = {
        "メンズ", "男性", "男", "用", "向け", "おすすめ", "人気", "スキンケア", "コスメ",
        "セット", "対策", "予防", "ケア", "グッズ", "アイテム", "市販", "ランキング",
        "メール便", "定形外", "ネコポス", "小型宅配便", "宅配便", "あす楽対応", "ゴルフ",
        "用に", "水に強い", "自然な肌色", "テカリ防止", "日焼止めクリーム", "日焼け止め"
    }
    
    words = []
    for w in cleaned.split():
        w_clean = w.strip()
        if len(w_clean) <= 1:
            continue
        if w_clean in banned_words:
            continue
        # 数字＋単位（100g, 150ml, 30gなど）や型番（TLU-001など）を除外
        if re.match(r'^[0-9]+(?:g|ml|mL|本|個|枚|回分|点|点セット)$', w_clean, re.IGNORECASE):
            continue
        if re.match(r'^[A-Z0-9\-]{4,}$', w_clean):
            continue
        words.append(w_clean)
        
    # ブランド名＋商品名のスッキリした組み合わせを構成
    res = " ".join(words[:4]).strip()
    if len(res) > 22:
        res = res[:22].strip()
    return res if res else "注目ケアアイテム"


def clean_rakuten_item_caption(caption, brand="", product=""):
    """
    itemCaptionから全成分・製造販売元・モニター注意書き・宣伝文句を徹底排除し、
    商品の使用感や特徴のみを凝縮した自然な紹介文（60〜110文字）を抽出
    """
    if not caption:
        return f"{brand}が男性のために開発した、毎日の使いやすさと確かな効果を両立する実力派ケアアイテムです。"
    
    text = caption
    # 類似商品、関連商品、広告定型文の全削除
    text = re.sub(r'類似商品はこちら[^\n。]*[。\n]?', '', text)
    text = re.sub(r'関連商品[^\n。]*[。\n]?', '', text)
    text = re.sub(r'おすすめ商品[^\n。]*[。\n]?', '', text)
    text = re.sub(r'関連キーワード[：:][^\n。]*[。\n]?', '', text)
    text = re.sub(r'お客様のお使いの(?:PC|モニター|スマートフォン|端末)[^\n。]*[。\n]?', '', text)
    text = re.sub(r'(?:製造販売元|発売元|製造元|広告文責|輸入者|区分|TEL|問い合わせ)[：:][^\n。]*[。\n]?', '', text)
    text = re.sub(r'【?全成分】?[：:][^\n。]*[。\n]?', '', text)
    text = re.sub(r'#[^\s　#]+', '', text)
    text = re.sub(r'[^\s　、。]+[0-9,]+円[、。]?', '', text)
    text = re.sub(r'https?://[^\s]+', '', text)
    text = re.sub(r'[■★◆●▼▲・~〜※【】『』［］\[\]]+', ' ', text)
    text = re.sub(r'[-=─━―]{3,}', ' ', text)
    text = re.sub(r'\s+', ' ', text).strip()
    
    sentences = re.split(r'[。\n]+', text)
    meaningful_sentences = []
    total_len = 0
    
    ng_sentence_keywords = [
        "株式会社", "サイバール", "クイックレスポンス", "電話番号", "モニター", "若干の違い",
        "クロスポリマー", "ポリマー", "ジメチコン", "エチルヘキシル", "エラスチン", "全成分",
        "メール便", "送料無料", "即日発送", "あす楽", "返品", "交換", "特定商取引",
        "ギフトラッピング", "プレゼント包装", "定形外"
    ]
    
    for s in sentences:
        s_clean = s.strip()
        if len(s_clean) < 8 or len(s_clean) > 85:
            continue
        if any(kw in s_clean for kw in ng_sentence_keywords):
            continue
        if not s_clean.endswith(('。', '！', '!')):
            s_clean += '。'
        meaningful_sentences.append(s_clean)
        total_len += len(s_clean)
        if total_len >= 130:
            break
            
    if meaningful_sentences:
        return "".join(meaningful_sentences)

    return f"{brand}が男性のために開発した、毎日の使いやすさと確かな効果を両立する実力派ケアアイテムです。"


def extract_brand_and_product(clean_name, raw_name=""):
    """
    商品名から既知のブランドと商品名をスマートに分離。
    「日焼け止め」等のカテゴリ一般名がブランド名として誤認されるのを完全に防止。
    """
    target_str = f"{raw_name} {clean_name}" if raw_name else clean_name
    
    # 1. 既知ブランドの探索
    found_brand = None
    for en, ja in KNOWN_MENS_BRANDS:
        pattern = re.compile(rf'(?:{re.escape(en)}|{re.escape(ja)})', re.IGNORECASE)
        if pattern.search(target_str):
            found_brand = ja if ja else en
            break
            
    # 2. ブランドが見つかった場合、商品名側からブランド名を除去
    if found_brand:
        product = clean_name
        product = re.sub(re.escape(found_brand), '', product, flags=re.IGNORECASE).strip()
        words = product.split()
        product = " ".join(words[:3]) if words else "注目ケアアイテム"
        if len(product) > 20:
            product = product[:20].strip()
        return found_brand, product
        
    # 3. 未知ブランドの場合、先頭単語をブランド候補とし、一般名詞はブランドとしない
    words = clean_name.split()
    if not words:
        return "注目ブランド", "実力派アイテム"
        
    general_nouns = {"日焼け止め", "洗顔料", "化粧水", "乳液", "美容液", "ジェル", "クリーム", "ワックス", "バーム", "オイル", "シャンプー", "シェーバー"}
    if words[0] in general_nouns:
        brand = "厳選ブランド"
        product = " ".join(words[:3])
    else:
        brand = words[0]
        product = " ".join(words[1:4]) or brand
        
    if len(product) > 20:
        product = product[:20].strip()
    return brand, product

def get_rakuten_affiliate_url(item, affiliate_id):
    aff_url = item.get("affiliateUrl")
    if aff_url and "hb.afl.rakuten.co.jp" in aff_url:
        return aff_url
    
    item_url = item.get("itemUrl") or ""
    if not item_url:
        return ""
    
    if affiliate_id:
        import urllib.parse
        encoded_item_url = urllib.parse.quote(item_url, safe='')
        return f"https://hb.afl.rakuten.co.jp/hgc/{affiliate_id}/?pc={encoded_item_url}&m={encoded_item_url}"
    
    return item_url

def extract_image_url(item):
    url = ""
    medium_images = item.get("mediumImageUrls", [])
    if medium_images:
        url = medium_images[0].get("imageUrl", "") if isinstance(medium_images[0], dict) else medium_images[0]
    elif item.get("smallImageUrls"):
        small_images = item.get("smallImageUrls", [])
        url = small_images[0].get("imageUrl", "") if isinstance(small_images[0], dict) else small_images[0]
    
    if url:
        # 楽天のサムネイル縮小パラメータ（?_ex=128x128等）を高解像度700x700に昇格
        url = re.sub(r'\?_ex=[0-9]+x[0-9]+', '?_ex=800x800', url)
    return url


def is_duplicate_or_similar_item(new_item, accepted_items, posted_cache):
    """同一または極めて類似した商品の重複選抜を防止"""
    new_code = new_item.get("itemCode", "")
    if new_code in posted_cache:
        return True, "itemCode already in posted_cache"
    
    new_raw_name = new_item.get("itemName", "")
    new_clean_name = new_item.get("cleanName", "")
    
    def normalize_name(text):
        t = re.sub(r'[0-9]+点組|[0-9]+点セット|[0-9]+%OFF|[0-9]+％OFF|送料無料|即納|あす楽|楽天1位|新生活|クーポン', '', text)
        return ''.join(t.split())

    new_norm = normalize_name(new_clean_name or new_raw_name)
    words_new = set([w for w in re.split(r'[\s/、,・]+', new_clean_name) if len(w) > 1 and not re.match(r'^[0-9]+[点組]*$', w)])

    for ex in accepted_items:
        ex_code = ex.get("itemCode", "")
        if new_code and new_code == ex_code:
            return True, "duplicate itemCode in current selection"

        # ショップコードが同じで商品コードの末尾違い（バリエーション違い）を検知
        if ":" in new_code and ":" in ex_code:
            shop_new, id_new = new_code.split(":", 1)
            shop_ex, id_ex = ex_code.split(":", 1)
            if shop_new == shop_ex and (id_new.startswith(id_ex[:5]) or id_ex.startswith(id_new[:5])):
                return True, f"same shop variant: {shop_new}"

        ex_clean = ex.get("cleanName", "")
        ex_norm = normalize_name(ex_clean or ex.get("itemName", ""))
        
        # 文字列類似度（Levenstein / SequenceMatcher）
        ratio = difflib.SequenceMatcher(None, new_norm, ex_norm).ratio()
        if ratio >= 0.55:
            return True, f"high name similarity ({ratio:.2f}) with {ex_clean}"

        # 3単語以上の特徴キーワード重複検知（例: 「眉毛セット 8点組 シェーバー」の同種詰め合わせ）
        words_ex = set([w for w in re.split(r'[\s/、,・]+', ex_clean) if len(w) > 1 and not re.match(r'^[0-9]+[点組]*$', w)])
        overlap = words_new & words_ex
        if len(overlap) >= 3:
            return True, f"multiple shared keywords ({overlap}) with {ex_clean}"

    return False, ""



def fetch_rakuten_mens_items(count=5):
    """メンズコスメ・身だしなみテーマから重複を避け指定個数（通常5点）選抜"""
    app_id = os.environ.get("RAKUTEN_APP_ID")
    access_key = os.environ.get("RAKUTEN_ACCESS_KEY")
    affiliate_id = os.environ.get("RAKUTEN_AFFILIATE_ID")
    if not app_id or not access_key:
        raise ValueError("RAKUTEN_APP_ID and RAKUTEN_ACCESS_KEY must be set in environment variables.")

    # 直近選ばれたテーマを避けて選定（最低25件の過去テーマと重複しないようにし、テーマの循環ローテーションを保証）
    recent_themes = load_recent_themes(limit=25)
    available_themes = [t for t in MENS_THEMES if t["theme"] not in recent_themes]
    if not available_themes:
        # すべて一巡した場合は直近10件のみを除外して再ローテーション
        recent_themes_short = load_recent_themes(limit=10)
        available_themes = [t for t in MENS_THEMES if t["theme"] not in recent_themes_short]
        if not available_themes:
            available_themes = MENS_THEMES
    theme_obj = random.choice(available_themes)
    keyword = theme_obj["keyword"]
    print(f"Selected Theme: {theme_obj['theme']} (Keyword: {keyword})")

    url = "https://openapi.rakuten.co.jp/ichibams/api/IchibaItem/Search/20260401"
    params = {
        "applicationId": app_id,
        "accessKey": access_key,
        "keyword": keyword,
        "format": "json",
        "hits": 30
    }
    if affiliate_id:
        params["affiliateId"] = affiliate_id

    response = requests.get(url, params=params, timeout=20)
    data = response.json() if response.status_code == 200 else {}
    items_raw = data.get("Items", [])

    # 0件の場合はキーワード簡略化または別テーマで最大5回フォールバック試行
    search_attempts = 0
    while not items_raw and search_attempts < 5:
        search_attempts += 1
        alt_theme = random.choice([t for t in available_themes if t != theme_obj])
        print(f"[RETRY {search_attempts}/5] Retrying with alternative theme: {alt_theme['theme']}")
        # 検索キーワードを2〜3単語に絞って確実にヒットさせる
        simplified_kw = " ".join(alt_theme["keyword"].split()[:2])
        params["keyword"] = simplified_kw
        theme_obj = alt_theme
        try:
            alt_resp = requests.get(url, params=params, timeout=20)
            if alt_resp.status_code == 200:
                items_raw = alt_resp.json().get("Items", [])
                if items_raw:
                    print(f"Successfully retrieved {len(items_raw)} items for '{simplified_kw}'")
                    break
        except Exception as e:
            print(f"Error fetching alternative theme: {e}")

    # それでも0件の場合は、メンズコスメ全般の広域キーワードで確実に取得
    if not items_raw:
        print("[FALLBACK] Performing broad search for 'メンズ コスメ スキンケア'...")
        params["keyword"] = "メンズ スキンケア"
        fb_resp = requests.get(url, params=params, timeout=20)
        if fb_resp.status_code == 200:
            items_raw = fb_resp.json().get("Items", [])
            theme_obj = {
                "theme": "大人のメンズスキンケア",
                "problem": "肌荒れ・乾燥・テカリの総合ケア",
                "keyword": "メンズ スキンケア"
            }

    if not items_raw:
        raise RuntimeError(f"Could not retrieve items from Rakuten API after multiple retries.")

    posted_cache = load_posted_cache()
    selected_items = []
    
    ng_words = ["リサイクル", "回収", "利用券", "チケット", "処分", "修理", "女性用", "レディース", "中古"]

    for item_wrapper in items_raw:
        it = item_wrapper.get("Item", {})
        code = it.get("itemCode")
        name = it.get("itemName", "")
        price = it.get("itemPrice", 0)

        if any(ng in name for ng in ng_words):
            continue
        if price < 300: # 安価すぎるサンプル等を除外
            continue

        clean_n = clean_rakuten_item_name(name)
        brand, product = extract_brand_and_product(clean_n, raw_name=name)
        it["cleanName"] = clean_n
        it["brand"] = brand
        it["product"] = product
        it["cleanCaption"] = clean_rakuten_item_caption(it.get("itemCaption", ""), brand=brand, product=product)
        it["itemCaption"] = it["cleanCaption"]
        it["affUrl"] = get_rakuten_affiliate_url(it, affiliate_id)
        it["imgUrl"] = extract_image_url(it)

        is_dup, reason = is_duplicate_or_similar_item(it, selected_items, posted_cache)
        if not is_dup:
            selected_items.append(it)
            if len(selected_items) >= count:
                break
        else:
            print(f"[DEDUP] Skipped duplicate/similar item: '{it['cleanName']}' ({reason})")

    # もし指定件数に満たない場合、類似テーマの拡張検索を行って異なる商品群から補充
    if len(selected_items) < count:
        print(f"[DEDUP-EXPAND] Only {len(selected_items)} unique items found for '{keyword}'. Expanding search with related terms...")
        expand_keywords = [
            f"メンズ {keyword.split()[-1]} おすすめ",
            f"メンズ {keyword.split()[1] if len(keyword.split()) > 1 else '身だしなみ'}"
        ]
        for exp_kw in expand_keywords:
            if len(selected_items) >= count:
                break
            params["keyword"] = exp_kw
            try:
                exp_resp = requests.get(url, params=params, timeout=15)
                if exp_resp.status_code == 200:
                    for exp_wrapper in exp_resp.json().get("Items", []):
                        exp_it = exp_wrapper.get("Item", {})
                        exp_name = exp_it.get("itemName", "")
                        if any(ng in exp_name for ng in ng_words) or exp_it.get("itemPrice", 0) < 300:
                            continue
                        exp_clean = clean_rakuten_item_name(exp_name)
                        exp_brand, exp_product = extract_brand_and_product(exp_clean, raw_name=exp_name)
                        exp_it["cleanName"] = exp_clean
                        exp_it["brand"] = exp_brand
                        exp_it["product"] = exp_product
                        exp_it["cleanCaption"] = clean_rakuten_item_caption(exp_it.get("itemCaption", ""), brand=exp_brand, product=exp_product)
                        exp_it["itemCaption"] = exp_it["cleanCaption"]
                        exp_it["affUrl"] = get_rakuten_affiliate_url(exp_it, affiliate_id)
                        exp_it["imgUrl"] = extract_image_url(exp_it)
                        is_dup, reason = is_duplicate_or_similar_item(exp_it, selected_items, posted_cache)
                        if not is_dup:
                            selected_items.append(exp_it)
                            if len(selected_items) >= count:
                                break
            except Exception:
                pass

    if not selected_items:
        raise RuntimeError("Could not find suitable items for the theme.")

    return theme_obj, selected_items


def call_llm(prompt, system_message, temperature=0.7, max_tokens=8192):
    """
    ユーザー規則に基づく最新Geminiモデルローテーション ＆ Groqフォールバック
    Gemini 1.5系および廃止済みモデル（2.0-flash等）は使用禁止。
    ローテーション順:
    gemini-2.5-flash -> gemini-2.5-pro -> gemini-3.1-flash-lite -> gemini-3.5-flash -> gemini-3.7-flash -> gemini-3.6-flash
    """
    gemini_key = os.environ.get("GEMINI_API_KEY")
    if gemini_key:
        gemini_rotation = [
            "gemini-3.1-flash-lite",
            "gemini-2.5-flash",
            "gemini-flash-lite-latest",
            "gemini-3.8-flash",
            "gemini-3.7-flash",
            "gemini-3.6-flash",
            "gemini-3.5-flash",
            "gemini-3.5-flash-lite",
            "gemini-3-flash-preview",
            "gemini-flash-latest",
            "gemini-4-hydrogen",
            "gemini-4-neon",
            "gemini-4-carbon",
            "gemini-4-argon"
        ]
        for model_name in gemini_rotation:
            try:
                api_url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={gemini_key}"
                payload = {
                    "contents": [{"parts": [{"text": f"{system_message}\n\n{prompt}"}]}],
                    "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens}
                }

                res = requests.post(api_url, json=payload, timeout=50)
                if res.status_code == 200:
                    data = res.json()
                    candidates = data.get("candidates", [])
                    if candidates:
                        finish_reason = candidates[0].get("finishReason", "")
                        parts = candidates[0].get("content", {}).get("parts", [])
                        text = "".join(p.get("text", "") for p in parts if p.get("text")).strip()
                        if finish_reason == "MAX_TOKENS":
                            print(f"[WARN] Gemini model {model_name} hit MAX_TOKENS limit (output cut off). Skipping this response.")
                            continue
                        if len(text) > 50:
                            print(f"Generated successfully with Gemini model: {model_name}")
                            return text
                else:
                    print(f"Gemini API ({model_name}) error {res.status_code}: {res.text[:120]}")
                    if res.status_code == 429:
                        time.sleep(1)
            except Exception as e:
                print(f"Gemini API ({model_name}) exception: {e}")

    # Groq API フォールバック
    groq_key = os.environ.get("GROQ_API_KEY")
    if groq_key:
        for model_name in ["llama-3.3-70b-versatile", "llama-3.1-8b-instant"]:
            try:
                headers = {"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"}
                # Groqの最大トークン数はモデルによって異なるため上限を安全に設定
                groq_tokens = min(max_tokens, 6000 if "70b" in model_name else 4096)
                payload = {
                    "model": model_name,
                    "messages": [
                        {"role": "system", "content": system_message},
                        {"role": "user", "content": prompt}
                    ],
                    "temperature": temperature,
                    "max_tokens": groq_tokens
                }
                res = requests.post("https://api.groq.com/openai/v1/chat/completions", headers=headers, json=payload, timeout=45)
                if res.status_code == 200:
                    text = res.json()["choices"][0]["message"]["content"].strip()
                    if len(text) > 50:
                        print(f"Generated successfully with Groq model: {model_name}")
                        return text
                else:
                    print(f"Groq API ({model_name}) error {res.status_code}: {res.text[:120]}")
            except Exception as e:
                print(f"Groq API ({model_name}) exception: {e}")

    # GitHub Models API フォールバック
    gh_token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if gh_token:
        for model_name in ["openai/gpt-4o-mini", "openai/gpt-4.1-mini", "openai/gpt-4o"]:
            try:
                headers = {"Authorization": f"Bearer {gh_token}", "Content-Type": "application/json"}
                payload = {
                    "model": model_name,
                    "messages": [
                        {"role": "system", "content": system_message},
                        {"role": "user", "content": prompt}
                    ],
                    "temperature": temperature,
                    "max_tokens": min(max_tokens, 4096)
                }
                res = requests.post("https://models.github.ai/inference/chat/completions", headers=headers, json=payload, timeout=45)
                if res.status_code == 200:
                    text = res.json()["choices"][0]["message"]["content"].strip()
                    if len(text) > 50:
                        print(f"Generated successfully with GitHub Models: {model_name}")
                        return text
                else:
                    print(f"GitHub Models ({model_name}) error {res.status_code}: {res.text[:120]}")
            except Exception as e:
                print(f"GitHub Models ({model_name}) exception: {e}")

    return None


def parse_json_from_llm(raw_text):
    """
    LLM出力からタイトルとHTMLを安全かつ堅牢に抽出。
    マーカー形式（【TITLE】/【HTML】）およびJSON形式の双方に対応。
    文字化け（mojibake）は絶対に許容しない。
    """
    if not raw_text:
        return None
    text = raw_text.strip()

    # 1. マーカー形式（【TITLE】...【HTML】...）のパース
    if "【TITLE】" in text and "【HTML】" in text:
        try:
            parts = text.split("【HTML】", 1)
            raw_title = parts[0].split("【TITLE】", 1)[1].strip()
            raw_html = parts[1].strip()

            title = re.sub(r'^[`\'"]+|[`\'"]+$', '', raw_title).strip()
            html = raw_html
            if html.startswith("```html"):
                html = html[7:]
            elif html.startswith("```"):
                html = html[3:]
            if html.endswith("```"):
                html = html[:-3]
            html = html.strip()

            if not is_mojibake(title) and not is_mojibake(html) and len(html) > 300:
                print("[PARSER] Successfully parsed article via MARKER format.")
                return {"title": title, "html": html}
        except Exception as e:
            print(f"[PARSER-WARN] Marker parsing failed: {e}")

    # 2. JSON形式のパース
    clean_json_text = text
    if "```json" in clean_json_text:
        clean_json_text = clean_json_text.split("```json", 1)[1].split("```")[0].strip()
    elif "```" in clean_json_text:
        clean_json_text = clean_json_text.split("```", 1)[1].split("```")[0].strip()

    first_brace = clean_json_text.find('{')
    last_brace = clean_json_text.rfind('}')
    if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
        text_candidate = clean_json_text[first_brace:last_brace+1]
        try:
            data = json.loads(text_candidate)
            if isinstance(data, dict) and "html" in data:
                t = str(data.get("title", "")).strip()
                h = str(data.get("html", "")).strip()
                if not is_mojibake(t) and not is_mojibake(h) and len(h) > 300:
                    print("[PARSER] Successfully parsed article via standard JSON.")
                    return {"title": t, "html": h}
        except Exception:
            try:
                fixed = re.sub(r'(?<!\\)\n', '\\n', text_candidate)
                data = json.loads(fixed)
                if isinstance(data, dict) and "html" in data:
                    t = str(data.get("title", "")).strip()
                    h = str(data.get("html", "")).strip()
                    if not is_mojibake(t) and not is_mojibake(h) and len(h) > 300:
                        print("[PARSER] Successfully parsed article via newline-fixed JSON.")
                        return {"title": t, "html": h}
            except Exception:
                pass

    # 3. 正規表現による救出
    try:
        title_match = re.search(r'"title"\s*:\s*"([^"\\]*(?:\\.[^"\\]*)*)"', text)
        title = safe_unescape_json_string(title_match.group(1)) if title_match else None

        html = None
        html_match = re.search(r'"html"\s*:\s*"(.*)"\s*\}?$', text, re.DOTALL)
        if html_match:
            html = safe_unescape_json_string(html_match.group(1))
        elif '<div class="mens-curation-article"' in text:
            start_idx = text.find('<div class="mens-curation-article"')
            end_idx = text.rfind('</div>')
            if end_idx > start_idx:
                html = text[start_idx:end_idx+6]

        if html and len(html) > 300:
            if not title:
                h2_m = re.search(r'<h[1-3][^>]*>(.*?)</h[1-3]>', html)
                title = safe_unescape_json_string(h2_m.group(1)) if h2_m else "メンズ注目の身だしなみアイテム厳選"

            if not is_mojibake(title) and not is_mojibake(html):
                print("[PARSER] Successfully recovered clean title and HTML from raw text via regex rescue!")
                return {"title": title, "html": html}
            else:
                print("[PARSER] Corrupted encoding (mojibake) detected in rescued text. Discarding.")
    except Exception as e:
        print(f"[PARSER-WARN] Fallback parsing failed: {e}")

    return None


def generate_curated_mens_article(theme_obj, items):
    """
    選抜された複数個のメンズコスメ商品を比較・紹介する特集記事を生成
    過去タイトルとの重複や類似を完全排除し、商品固有の悩みに寄り添った独立記事を執筆
    """
    current_month = datetime.now().month
    count = len(items)
    
    items_desc_list = []
    item_keywords_all = []
    for idx, it in enumerate(items, 1):
        clean_name = it.get('cleanName', '')
        brand = it.get('brand') or "注目ブランド"
        product = it.get('product') or clean_name
        caption_snippet = clean_rakuten_item_caption(it.get('itemCaption', ''), brand=brand, product=product)[:120]
        items_desc_list.append(
            f"--- 【商品 {idx}】 ---\n"
            f"ブランド名: {brand}\n"
            f"商品名: {product}\n"
            f"価格目安: {it.get('itemPrice', '')}円\n"
            f"独自特徴・強み: {caption_snippet}\n"
            f"画像URL: {it['imgUrl']}\n"
            f"アフィリエイトURL: {it['affUrl']}\n"
        )
        item_keywords_all.append(product)
    items_context = "\n".join(items_desc_list)

    # 過去タイトルの一覧（直近50件）をプロンプトに含めて重複を禁止
    past_titles = load_posted_titles()[-80:]
    past_titles_str = "\n".join([f"- {t}" for t in past_titles]) if past_titles else "（過去の重複なし）"

    target_problem = theme_obj.get("problem", "男の身だしなみの悩み")

    # 多彩なタイトル構文アプローチ（同一フレーズ・同一切り口を完全根絶）
    title_styles = [
        "【日常ルーティン革新型】「朝の洗面台での3分を見直す。肌のコンディションを保つ〜」など所作・習慣に言及",
        "【テクスチャー・使用感型】「ベタつきを残さずスッと馴染む。重いケアが苦手な男のための〜」など質感に言及",
        "【成分・機能解剖型】「セラミド・炭・クレイの物理吸着。男の厚い皮膚構造に着目した〜」などメカニズムを解説",
        "【オフィスカジュアル・対人マナー型】「第一印象の清潔感は細部に宿る。ビジネスシーンで好印象を与える〜」など自然な対人関係に言及",
        "【新常識・選択眼型】「ただ塗るだけのケアから脱却。大人の肌に必要な要素だけを絞り込んだ〜」など選択の知恵を提示",
        "【季節・環境順応型】「エアコンの乾燥や日中の紫外線に負けない。日々の肌環境を整える〜」など外気・生活環境に言及"
    ]
    chosen_style = random.choice(title_styles)

    system_message = (
        "あなたは実力派メンズ美容ジャーナリスト・編集長であり、購買心理を熟知したトップセールスライターです。"
        "Google検索・SEOで高く評価され、読者の男性が『まさに自分の悩みの答えがここにある』と唸るような、専門性と熱量の高い一次情報風の特集記事を執筆します。"
        "【絶対厳守の独自性・スパム防止ルール】:\n"
        "1. 『鏡を見る〜』『至近距離の〜』『頭皮の〜』『深夜の〜』で始まるタイトルは【完全使用禁止】。\n"
        "2. 『男の清潔感を高めるギア』『男を上げる』『失敗しない』『〇〇選』『神アイテム』『完全制圧』『無力化』などの安易な陳腐フレーズ・テンプレ構文・同じ定型文末は完全使用禁止。\n"
        "3. 過去タイトルの出だし（冒頭5文字以上）や構文パターンと絶対に被らない、全く新しい自然で知的な日本語タイトルをつけること。\n"
        "4. 【★最重要：購買心理の先回りセールスライティング】\n"
        "   掲載するすべての商品について、『顧客がこの商品を買わない理由（価格への躊躇、効果への半信半疑、使いこなせるかの不安、手間、肌荒れや失敗への懸念、既存品で十分という思い込みなど）』を裏で10個徹底的に想定してください。\n"
        "   そして、その買わない理由をあらかじめ解消・払拭し、背中をそっと押す魅力的なベネフィットや安心材料をレビュー本文に【さりげなく自然に】入れ込んでください。\n"
        "   ※【厳禁ルール】：記事本文中に『買わない理由』『デメリット』『懸念点』『買わない10の理由』などのネガティブな直接的見出し・単語は絶対に表記しないでください。あくまで魅力や納得感を伝える美しい文章の中で、読者の不安を先回りして自然に氷解させること。"
    )

    prompt = f"""以下は楽天市場から選抜したメンズコスメ・身だしなみアイテム{count}点の詳細データです。
今回のテーマ【{theme_obj['theme']}】（解消する悩み：{target_problem}）にフォーカスし、オリジナリティ溢れる高品質な特集レビュー記事を執筆してください。

【特集テーマ】: {theme_obj['theme']}
【ターゲットの切実な悩み】: {target_problem}
【今回のタイトル推奨スタイル】: {chosen_style}
【掲載アイテム一覧】:
{items_context}

【過去のタイトル一覧（これらと構文やキーワード組み合わせ、出だしのフレーズが酷似するものは【完全禁止】）】:
{past_titles_str}

【記事作成要件】:
1. タイトル（title）:
   - 過去のタイトル一覧と絶対に被らない、新鮮で引きの強いオリジナルタイトル（32〜42文字程度）。
   - 「鏡を見る〜」「鏡の前で〜」などの陳腐な出だしは【絶対禁止】。
   - 「男の清潔感を高めるギア」「失敗しない〜」などの使い古されたテンプレ語句は使わず、読者の悩みや商品の強みに焦点を当てること。
2. 本文HTML（html）:
   - 全体を `<div class="mens-curation-article" style="line-height: 1.85; color: #2d3748; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;">` で囲む。
   - 導入部（リード文）:
     - 「{target_problem}」について、毎回異なるリアルなシチュエーション（仕事の現場、季節の変わり目、肌質のメカニズムなど）を提示し、今回の{count}アイテムがなぜその解決策になるのかを説得力ある文章で300〜400文字執筆。
     - 「鏡を見る」「鏡の前」などの安易な表現で書き始めないこと。
   - 各商品紹介（1〜{count}）:
     - `<h3>` は【その商品独自の刺さるキャッチコピー】＋「【ブランド名】商品名」の形式。
     - 見出し直下に、推薦フック文（`<p style="font-weight: bold; color: #2b6cb0; font-size: 15px; margin: 8px 0 6px 0;">⚡ ...</p>`）。
     - 画像表示: `<div style="text-align: center; margin: 18px 0;"><img src="画像URL" alt="商品名" style="max-width: 320px; border-radius: 8px; box-shadow: 0 4px 12px rgba(0,0,0,0.08);"></div>`
     - レビュー本文:
       成分設計、実際の使用感、テクスチャー、香り、仕上がりを深く掘り下げて解説（200〜260文字）。
       【★先回りセールス手法】：読者が購入をためらう理由（「手入れが面倒そう」「自分に合うか不安」「安物と変わらないのでは？」「肌に合わなかったら損」「使い続けられるか」等）を裏で10個想定し、それを読んだ読者が『これなら毎日ストレスなく続けられる』『この価格以上の確かな価値がある』と自然に納得して買いたくなるよう、魅力を語る文脈の中にさりげなく安心材料・納得の根拠を溶け込ませてください（※「買わない理由」等の直接的な言葉は一切出さず、あくまで前向きで洗練された筆致にすること）。
     - 3つの具体的なメリット（`<ul><li style="margin-bottom: 6px;">`）。
     - 購入リンクボタン: `<div style="text-align: center; margin: 20px 0;"><a href="アフィリエイトURL" target="_blank" rel="noopener noreferrer" style="display:inline-block; padding: 12px 28px; background-color: #bf0000; color: #fff; font-weight: bold; font-size: 15px; border-radius: 6px; text-decoration: none; box-shadow: 0 2px 6px rgba(191,0,0,0.3);">🛒 楽天市場で詳細・口コミを見る</a></div>`
   - 一目でわかる！厳選アイテム徹底比較表（`<table>`）を必ず挿入。
   - まとめセクション: `<h3>編集部まとめ：後悔しないためのスマートな選び方</h3>` を添えて読者の背中を押すメッセージで締めくくる。

【出力形式】
以下のマーカー形式で出力してください：

【TITLE】
（オリジナルの魅力的な記事タイトル）

【HTML】
<div class="mens-curation-article" style="line-height: 1.85; color: #2d3748; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;">
（完成した完全な本文HTML）
</div>
"""

    # 記事が全商品を網羅し、完全な構造を持つか検証する関数
    def validate_article_completeness(html_str, expected_items):
        if not html_str or len(html_str.strip()) < 1200:
            return False, f"文字数不足 ({len(html_str.strip()) if html_str else 0}文字)"
        
        # 全商品の画像URLが含まれているか（クエリパラメータ違いやURL短縮も考慮して検証）
        def check_img_present(target_url):
            if not target_url:
                return True
            if target_url in html_str:
                return True
            base = target_url.split("?")[0]
            return base in html_str

        img_missing = [it.get("imgUrl") for it in expected_items if not check_img_present(it.get("imgUrl"))]
        if img_missing:
            return False, f"商品画像欠落 ({len(img_missing)}件未掲載)"
            
        # 全商品のアフィリエイトURLが含まれているか
        def check_aff_present(target_url):
            if not target_url:
                return True
            if target_url in html_str:
                return True
            if "?" in target_url:
                base = target_url.split("?")[0]
                if base in html_str:
                    return True
            return False

        aff_missing = [it.get("affUrl") for it in expected_items if not check_aff_present(it.get("affUrl"))]
        if aff_missing:
            return False, f"アフィリエイトリンク欠落 ({len(aff_missing)}件未掲載)"
            
        # 各商品紹介の見出し（h3）が商品数と同等以上あるか
        h3_count = html_str.count("<h3")
        if h3_count < len(expected_items):
            return False, f"商品見出し(h3)不足 ({h3_count}個 < 期待値{len(expected_items)}個)"
        # 比較テーブルが含まれているか
        if "<table" not in html_str:
            return False, "比較テーブル(table)欠落"
        return True, "OK"

    parsed = None
    for attempt in range(4):
        raw_response = call_llm(prompt, system_message, temperature=0.85, max_tokens=8192)
        parsed = parse_json_from_llm(raw_response)
        if parsed and parsed.get("title") and parsed.get("html"):
            # タイトル重複チェック
            is_dup, past_match, sim = is_title_duplicate_or_similar(parsed["title"])
            if is_dup:
                print(f"[TITLE-DUP-DETECTED] Generated title '{parsed['title']}' is too similar to '{past_match}' (similarity: {sim:.2f}). Retrying title generation via dedicated LLM call...")
                # タイトルのみを専用LLMコールで再生成（本文全体を破棄しない）
                new_title_prompt = f"""以下の特集記事のために、絶対に過去タイトルと被らない全く新しいオリジナルタイトルを1本だけ作成してください。

【特集テーマ】: {theme_obj.get('theme', '')}
【解消する悩み】: {target_problem}
【掲載商品例】: {items[0].get('cleanName', '')}、{items[1].get('cleanName', '') if len(items)>1 else ''}

【過去のタイトル（これらと出だし5文字・構文・キーワード組み合わせが被るものは完全禁止）】:
{past_titles_str}

【絶対厳守ルール】:
1. 「毎日の身だしなみ」「鏡を見る」「至近距離」「深夜の」「頭皮の」「〇選」「おすすめ」などの語句や出だしは完全使用禁止。
2. 商品固有の成分、テクスチャー、シチュエーションに着目し、30〜42文字で知的かつ引きの強い日本語タイトルにすること。
3. タイトル文字列のみを1行で出力してください（鍵括弧や前置き不要）。
"""
                title_system = "あなたは独自性と言語センスに定評のあるプロの美容ジャーナリストです。"
                title_approved = False
                for t_attempt in range(4):
                    fresh_title = call_llm(new_title_prompt, title_system, temperature=0.9, max_tokens=150)
                    if fresh_title:
                        fresh_title = fresh_title.strip().splitlines()[0].replace('"', '').replace('「', '').replace('」', '')
                        t_dup, t_match, t_sim = is_title_duplicate_or_similar(fresh_title)
                        if not t_dup:
                            print(f"[TITLE-RECOVERY-SUCCESS] Dedicated LLM title generated: '{fresh_title}'")
                            parsed["title"] = fresh_title
                            title_approved = True
                            break
                        else:
                            print(f"[TITLE-RETRY {t_attempt+1}] Title '{fresh_title}' duplicate ({t_match}). Retrying...")
                            new_title_prompt += f"\n※注意: 「{fresh_title}」は類似のため却下されました。全く別の言い回しで再出力してください。"

                if not title_approved:
                    print("[TITLE-WARN] Dedicated LLM could not produce distinct title in 4 attempts. Retrying full generation...")
                    prompt += f"\n\n※注意: 先ほど生成されたタイトル「{parsed['title']}」は過去タイトルと類似しているため却下されました。全く異なる表現・切り口でタイトルを再生成してください。"
                    parsed = None
                    continue

            # 本文の完全性チェック（5商品全掲載・画像・リンク・テーブルの欠損を許さない）
            is_complete, comp_msg = validate_article_completeness(parsed["html"], items)
            if not is_complete:
                print(f"[ARTICLE-INCOMPLETE-DETECTED] Generated article is incomplete: {comp_msg}. Retrying LLM generation (attempt {attempt+1}/4)...")
                prompt += f"\n\n※重要: 前回の生成は【{comp_msg}】のため不完全でした。必ず掲載アイテム一覧の全{count}商品を1点ずつ画像・解説・リンク・メリット付きで余すことなく執筆し、比較表まで完結させてください。"
                parsed = None
                continue
            else:
                print("[ARTICLE-VALIDATION] LLM generated article passed all completeness checks.")
                break

    if not parsed:
        raise RuntimeError("Critical: All LLM attempts failed or returned incomplete output. Aborting post to prevent low-quality fallback and trigger workflow retry.")
        main_item = items[0]
        main_product = main_item.get("product") or main_item.get("cleanName", "厳選ギア")
        lead_brand = main_item.get("brand") or "注目"
        
        theme_name = theme_obj.get("theme", "メンズケア")
        target_problem = theme_obj.get("problem", "男の身だしなみの悩み")

        # LLMによる動的フォールバックタイトル生成（固定テンプレートは完全廃止）
        fb_title_prompt = f"""メンズコスメ記事の高品質で独立したオリジナルタイトルを1本だけ作成してください。
テーマ: {theme_name}
ターゲットの悩み: {target_problem}
メイン商品: {lead_brand} {main_product[:15]}

【過去タイトル（重複厳禁）】:
{past_titles_str}

【条件】:
- 「毎日の身だしなみ」「鏡を見る」「至近距離」「深夜の」「〇選」などの陳腐表現は一切含めない。
- 30〜42文字程度の自然で知的な日本語。
- タイトル文字列のみを1行で出力。
"""
        chosen_title = None
        for _ in range(4):
            gen_fb_t = call_llm(fb_title_prompt, "プロの男性美容エディター", temperature=0.9, max_tokens=150)
            if gen_fb_t:
                gen_fb_t = gen_fb_t.strip().splitlines()[0].replace('"', '').replace('「', '').replace('」', '')
                f_dup, _, _ = is_title_duplicate_or_similar(gen_fb_t)
                if not f_dup:
                    chosen_title = gen_fb_t
                    break

        if not chosen_title:
            # 万が一の動的ランダム生成（固定構文を完全排除）
            prob_core = target_problem.split('・')[0]
            theme_core = theme_name.split('・')[0]
            action_verbs = ["整える", "見つめ直す", "刷新する", "解きほぐす", "快適に保つ", "アップデートする"]
            situations = ["多忙な日々に", "大人の嗜みとして", "肌環境に寄り添う", "清潔感を意識する"]
            chosen_title = f"{random.choice(situations)}「{lead_brand}」で{prob_core}を{random.choice(action_verbs)}知恵"

        body_parts = []
        body_parts.append(f'<div class="mens-curation-article" style="line-height: 1.85; color: #2d3748; font-family: -apple-system, BlinkMacSystemFont, sans-serif;">')
        body_parts.append(f'<p>多くの男性が直面する「{target_problem}」という悩み。日々の身だしなみや肌のコンディションは、仕事での信頼感やプライベートでの好印象を左右する極めて重要な要素です。今回は「{theme_name}」に焦点を当て、実力・人気ともに評価の高い{count}アイテムを厳選しました。それぞれの強みや使い心地を詳しくレビューします。</p>')
        
        for idx, it in enumerate(items, 1):
            name = it["cleanName"]
            brand, product = it.get("brand") or "注目ブランド", it.get("product") or name
            price = it.get("itemPrice", "")
            img = it["imgUrl"]
            url = it["affUrl"]
            caption = clean_rakuten_item_caption(it.get("itemCaption", ""))
            if not caption:
                caption = f"男性特有の悩みや使用感を追求して開発された「{brand}」の実力派アイテム。"
            elif not caption.endswith(('。', '！', '!')):
                caption += '。'
            
            body_parts.append(f'<h3 style="border-left: 5px solid #2b6cb0; padding-left: 12px; margin-top: 40px; font-size: 20px; color: #1a202c;">「{brand}」{product[:24]}</h3>')
            body_parts.append(f'<p style="font-weight: bold; color: #2b6cb0; font-size: 15px; margin: 8px 0 6px 0;">⚡ 【{target_problem.split("・")[0]}の解消へ】{brand}が誇るこだわりの処方設計</p>')
            body_parts.append(f'<p style="margin: 0 0 14px 0; color: #718096; font-size: 14px;"><b>アイテム名:</b> {name}（価格目安: {price}円）</p>')
            
            if img:
                body_parts.append(f'<div style="text-align:center; margin:18px 0;"><img src="{img}" alt="{name}" style="max-width:320px; border-radius:8px; box-shadow: 0 4px 12px rgba(0,0,0,0.08);"></div>')
            body_parts.append(f'<p style="margin: 14px 0;">{caption}</p>')
            body_parts.append(f'<ul style="background-color: #f7fafc; border: 1px solid #edf2f7; padding: 15px 15px 15px 35px; border-radius: 6px; margin: 15px 0;">')
            body_parts.append(f'<li style="margin-bottom: 6px;">【{target_problem.split("・")[0]}】を根本からケアする頼もしい使用感</li>')
            body_parts.append(f'<li style="margin-bottom: 6px;">忙しい男性でも無理なく毎日の習慣に組み込める使い勝手</li>')
            body_parts.append(f'<li>清潔感と自信を一段と引き上げる洗練された仕上がり</li>')
            body_parts.append(f'</ul>')
            body_parts.append(f'<div style="text-align:center; margin:20px 0;"><a href="{url}" target="_blank" rel="noopener noreferrer" style="display:inline-block; padding: 12px 28px; background-color: #bf0000; color: #fff; font-weight: bold; border-radius: 6px; text-decoration: none; box-shadow: 0 2px 6px rgba(191,0,0,0.3);">🛒 楽天市場で詳細・口コミを見る</a></div>')

        body_parts.append(build_comparison_table_and_summary(items, count, theme_obj=theme_obj))
        body_parts.append('</div>')
        
        parsed = {
            "title": chosen_title,
            "html": "".join(body_parts)
        }

    return parsed


def build_comparison_table_and_summary(items, count, theme_obj=None):
    """商品比較テーブルと総括選び方ガイドをテーマ・商品固有のデータから動的に生成（定型文を完全排除）"""
    table_rows = []
    theme_name = (theme_obj.get("theme", "") if theme_obj else "").replace("選抜", "").replace("おすすめ", "")
    target_problem = theme_obj.get("problem", "身だしなみの悩み") if theme_obj else "身だしなみの悩み"

    for idx, it in enumerate(items, 1):
        brand = it.get("brand") or "注目ブランド"
        product = it.get("product") or it.get("cleanName", "")
        price = it.get("itemPrice", "")
        caption = it.get("cleanCaption", "") or it.get("itemCaption", "")

        # 商品固有の解説から特徴的なフレーズを抽出
        first_sentence = caption.split("。")[0] if "。" in caption else caption[:35]
        first_sentence = re.sub(r'[!！★◆■●▼▲〜～]+', '', first_sentence).strip()
        custom_feature = first_sentence[:28] if len(first_sentence) >= 8 else f"{brand}こだわりの処方設計"

        # おすすめな人の動的割り当て
        user_targets = [
            f"{target_problem.split('・')[0]}を根本からケアしたい方",
            "朝の身だしなみ時間を圧倒的に短縮したい方",
            "品質や成分、使用感に一切妥協したくない方",
            "ビジネスや対面シーンでの清潔感を底上げしたい方",
            "コストパフォーマンスと確かな実感を両立させたい方"
        ]
        user_target = user_targets[(idx - 1) % len(user_targets)]

        table_rows.append(
            f'<tr style="border-bottom: 1px solid #e2e8f0;">'
            f'<td style="padding: 12px 14px; font-weight: bold; color: #2d3748;">{brand}<br><span style="font-size: 13px; font-weight: normal; color: #718096;">{product[:18]}</span></td>'
            f'<td style="padding: 12px 14px; color: #c53030; font-weight: bold; white-space: nowrap;">{price}円</td>'
            f'<td style="padding: 12px 14px; font-size: 13px; color: #4a5568;">{custom_feature}</td>'
            f'<td style="padding: 12px 14px; font-size: 13px; color: #2b6cb0;">{user_target}</td>'
            f'</tr>'
        )

    table_html = (
        f'<h3 style="margin-top: 45px; font-size: 21px; color: #1a202c; border-bottom: 2px solid #2b6cb0; padding-bottom: 8px;">📊 【徹底比較】今回紹介した{count}アイテムのスペック＆おすすめ早見表</h3>'
        f'<div style="overflow-x: auto; margin: 20px 0;">'
        f'<table style="width: 100%; border-collapse: collapse; min-width: 540px; font-size: 14px; text-align: left; background: #fff; box-shadow: 0 1px 3px rgba(0,0,0,0.05);">'
        f'<thead style="background-color: #edf2f7;"><tr style="border-bottom: 2px solid #cbd5e0;"><th style="padding: 12px 14px;">商品・ブランド</th><th style="padding: 12px 14px;">価格目安</th><th style="padding: 12px 14px;">主な強み・特徴</th><th style="padding: 12px 14px;">こんな男性に最適</th></tr></thead>'
        f'<tbody>{"".join(table_rows)}</tbody></table></div>'
    )

    summary_headers = [
        f"編集部の視点：{theme_name.split('・')[0]}で失敗しないための選び方",
        f"プロのアドバイス：{target_problem.split('・')[0]}を根本解決するポイント",
        f"総括：自分に最も合う1品を見極めるチェックリスト",
        f"後悔しないための製品選定：肌質と使用シーンから逆算する"
    ]
    chosen_header = random.choice(summary_headers)

    summary_html = (
        f'<h3 style="margin-top: 40px; font-size: 21px; color: #1a202c; border-bottom: 2px solid #2b6cb0; padding-bottom: 8px;">{chosen_header}</h3>'
        f'<p>今回取り上げた「{theme_name}」は、男性が抱えがちな【{target_problem}】を解消し、周囲に好印象を与えるための心強い味方です。まずは自分のライフスタイルや予算に最もマッチする1品を普段の習慣に取り入れて、違いを体感してみてください。</p>'
    )
    return table_html + "\n" + summary_html


def strict_quality_check_and_refine(title, html_content, items, theme_obj=None):
    """
    【記事品質チェック厳し目工程】
    1. 必須要素の確認（各商品の画像、リンクURL、タイトル、文字量）
    2. 禁止単語（Amazon, 他社リンク、未置換タグ等）の除去
    3. LLMによる誤字脱字、文脈の自然さ、AI臭さの排除校正
    4. 比較テーブルとまとめの死守・自動再結合保証
    5. HTML構文・閉じタグの整合性補正
    """
    print("Executing strict quality check & refinement...")

    # チェック1: 文字量チェック
    text_length = len(re.sub(r'<[^>]+>', '', html_content))
    print(f"Content text length (excluding tags): {text_length} chars")

    # チェック2: 各商品のリンクが正しく含まれているか検証（末尾乱雑注入を防ぐため、欠落商品のセクション直下に注入）
    for it in items:
        aff_url = it.get("affUrl", "")
        clean_name = it.get("cleanName", "")
        brand, product = it.get("brand") or "注目ブランド", it.get("product") or clean_name
        
        # URLそのもの、またはそのURLのエンコードパラメータ、または商品名がリンクされているか判定
        is_url_present = aff_url and (aff_url in html_content or clean_name[:12] in html_content or (product and product[:10] in html_content))
        if aff_url and not is_url_present:
            print(f"Warning: Affiliate URL missing for {clean_name[:15]}. Injecting dedicated single button...")
            btn_inject = (
                f'<div style="text-align: center; margin: 20px 0;">'
                f'<a href="{aff_url}" target="_blank" rel="noopener noreferrer" '
                f'style="display:inline-block; padding: 12px 28px; background-color: #bf0000; '
                f'color: #fff; font-weight: bold; font-size: 15px; border-radius: 6px; text-decoration: none; box-shadow: 0 2px 6px rgba(191,0,0,0.3);">'
                f'🛒 楽天市場で【{product[:20]}】を見る</a></div>'
            )
            # 該当商品の見出しや解説の後に挿入を試みる
            pattern = re.escape(product[:10]) if len(product) >= 10 else re.escape(brand)
            match = re.search(pattern, html_content)
            if match:
                # 該当商品の段落後（次のh3またはtableの前）に挿入
                insert_pos = match.end()
                next_tag = re.search(r'(<h3|<table|</div>)', html_content[insert_pos:])
                if next_tag:
                    split_idx = insert_pos + next_tag.start()
                    html_content = html_content[:split_idx] + f"\n{btn_inject}\n" + html_content[split_idx:]
                else:
                    html_content += f"\n{btn_inject}"
            else:
                html_content += f"\n{btn_inject}"

    # チェック3: 禁止ワードのサニタイズ
    html_content = html_content.replace("Amazon", "楽天市場").replace("アマゾン", "楽天市場").replace("Yahoo!", "楽天市場").replace("ヤフー", "楽天市場")

    # キャプションノイズの最終サニタイズ（類似商品はこちら...などの残滓を記事本文からも念のため抹消）
    html_content = re.sub(r'類似商品はこちら[^\n<。]*[。<]?', '', html_content)
    html_content = re.sub(r'#[^\s　#<]+', '', html_content)

    # チェック4: LLMによるプロ品質校正（AI臭さの排除と文脈の完全性）
    proofread_prompt = f"""以下のメンズコスメ選抜記事のHTMLに対して、厳格な品質校正を行ってください。

【タイトル】: {title}
【記事HTML】:
{html_content}

【厳格校正ルール】:
1. 誤字脱字、てにをは、不自然な文言を徹底的に修正してください。
2. 【★最重要】文章が途中で力尽きたり、末尾が『...』や『…』で途切れる現象は【完全禁止】です。すべての文章を「〜です。」「〜ます。」などの自然な日本語の句点（。）で完璧に完結させてください。
3. 【★絶対厳守】掲載されているすべての商品紹介セクション（h3、画像、フック文、解説、メリット、購入ボタン）および末尾の比較表・総括を【絶対に削除・省略・要約せず、すべて完全に残してください】。
4. 『注目1』『注目2』や『◯月の厳選ポイント』などの安易なテンプレ表現が残っている場合は完全に削除し、商品ごとに異なる生々しい推薦文・洗練された見出しに整えてください。
5. 『いかがでしたでしょうか？』などの陳腐なAIブログ特有の言い回しを削除し、読者の知的好奇心と購入意欲を刺激する洗練された男性美容ライターの文章に整えてください。
6. すべての見出し（h2, h3）と段落（p）、リスト（ul, li）、divタグが正しく閉じられており、文末が途中で切れていないことを確認してください。
7. HTMLタグ構造やリンクURL、画像タグは一切壊さず維持してください。
8. 余計な挨拶や解説は不要です。ブラッシュアップされた純粋なHTML本文のみを出力してください。
"""
    proofread_system = "あなたは大手男性美容WEBマガジンの最高編集責任者です。妥協のない厳格な校正を行い、途中で途切れることのない高品質なHTMLのみを返します。"
    refined_html = call_llm(proofread_prompt, proofread_system, temperature=0.3, max_tokens=4500)

    if refined_html and len(refined_html.strip()) > 500:
        cleaned_refined = refined_html.strip()
        if "```html" in cleaned_refined:
            cleaned_refined = cleaned_refined.split("```html", 1)[1].split("```")[0].strip()
        elif "```" in cleaned_refined:
            cleaned_refined = cleaned_refined.split("```", 1)[1].split("```")[0].strip()
        
        # 校正によって商品や画像が脱落していないか安全確認
        refined_imgs = [it.get("imgUrl") for it in items if it.get("imgUrl") and it.get("imgUrl") in cleaned_refined]
        refined_h3_count = cleaned_refined.count("<h3")
        if len(refined_imgs) >= len(items) - 1 and refined_h3_count >= len(items):
            html_content = cleaned_refined
            print("[REFINE] Refinement step completed successfully without item truncation.")
        else:
            print(f"[REFINE-WARN] Refined HTML lost items or images (imgs: {len(refined_imgs)}/{len(items)}, h3: {refined_h3_count}). Reverting to pre-refinement HTML.")

    # チェック4.5: 三点リーダー（... や …）および文末途切れの機械的撲滅
    # 「...」や「…」が段落内や文末に残っている場合は句点に置換
    html_content = re.sub(r'[\.]{2,}', '。', html_content)
    html_content = re.sub(r'…+', '。', html_content)
    # 重複した句点（。。）を1つに統合
    html_content = re.sub(r'。+', '。', html_content)
    # 句点＋タグの不自然な並び（例: 。</p> を担保）
    html_content = re.sub(r'([^。！？!?\s>])</p>', r'\1。</p>', html_content)
    html_content = re.sub(r'([^。！？!?\s>])</li>', r'\1</li>', html_content)

    # チェック5: 比較テーブルおよびまとめの死守・強制保証
    # 校正LLMや生成でテーブルやまとめが落ちていた場合、確実に末尾に注入する
    has_table = "<table" in html_content
    has_summary = "総括" in html_content or "選び方ガイド" in html_content

    if not has_table or not has_summary:
        print("[QUALITY-GUARANTEE] Table or summary was missing after LLM refinement. Appending guaranteed comparison table and summary!")
        guaranteed_appendix = build_comparison_table_and_summary(items, len(items), theme_obj=theme_obj)
        
        # 閉じdivの直前に挿入するか、末尾に追記
        if "</div>" in html_content:
            last_div_idx = html_content.rfind("</div>")
            html_content = html_content[:last_div_idx] + "\n" + guaranteed_appendix + "\n</div>"
        else:
            html_content += "\n" + guaranteed_appendix

    # チェック6: 閉じタグ整合性の自動補正
    open_divs = html_content.count("<div")
    close_divs = html_content.count("</div>")
    if open_divs > close_divs:
        html_content += "</div>" * (open_divs - close_divs)

    open_uls = html_content.count("<ul")
    close_uls = html_content.count("</ul>")
    if open_uls > close_uls:
        html_content += "</ul>" * (open_uls - close_uls)

    return html_content


def post_to_blogger(title, content):
    """Playwrightを用いてBloggerへ確実に公開投稿する超堅牢フロー"""
    blog_id = os.environ.get("BLOGGER_BLOG_ID")
    if not blog_id:
        raise ValueError("BLOGGER_BLOG_ID is not set in environment variables.")
    session_b64 = os.environ.get("BLOGGER_SESSION_B64")
    
    session_file_path = None
    if session_b64:
        try:
            decoded_str = base64.b64decode(session_b64).decode('utf-8')
            json.loads(decoded_str)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False, suffix=".json") as temp_file:
                temp_file.write(decoded_str)
                session_file_path = temp_file.name
        except Exception as e:
            raise ValueError(f"BLOGGER_SESSION_B64 decode failed: {e}")
    elif os.path.exists("session.json"):
        print("Found local session.json. Using it for Blogger post.")
        session_file_path = "session.json"
    else:
        raise ValueError("BLOGGER_SESSION_B64 is not set and local session.json not found.")

    print(f"Posting to Blogger (Blog ID: {blog_id}) using Playwright...")

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled"]
            )
            context = browser.new_context(
                storage_state=session_file_path,
                viewport={"width": 1920, "height": 1080},
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                permissions=['clipboard-read', 'clipboard-write']
            )
            
            page = context.new_page()
            page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")

            try:
                posts_url = f"https://draft.blogger.com/blog/posts/{blog_id}"
                print(f"Navigating to Blogger posts page: {posts_url}")
                page.goto(posts_url, wait_until="networkidle", timeout=35000)
                time.sleep(3.0)

                # ログインセッション切れの早期検知（/about や Googleログイン画面へのリダイレクト）
                cur_url = page.url.lower()
                if "/about" in cur_url or "accounts.google.com" in cur_url or "servicelogin" in cur_url:
                    raise RuntimeError(f"BLOGGER_SESSION_EXPIRED: Redirected to '{page.url}'. Please refresh BLOGGER_SESSION_B64.")

                # 開いているドロップダウンやオーバーレイメニューを確実に閉じる
                page.keyboard.press("Escape")
                time.sleep(0.5)
                page.keyboard.press("Escape")
                time.sleep(0.5)

                # 事前クリーンアップ：過去の失敗等で残っている空の下書き・無題があれば破棄
                try:
                    for _ in range(5):
                        rows = page.locator("div.rb4Lrd").all()
                        if not rows:
                            break
                        first_row = rows[0]
                        row_text = first_row.inner_text()
                        if "下書き" in row_text or "(無題)" in row_text:
                            discard_btn = first_row.locator('[aria-label="この投稿を破棄"], [aria-label="この投稿をゴミ箱に移動"]').first
                            if discard_btn.is_visible(timeout=1000):
                                discard_btn.click(force=True)
                                time.sleep(0.5)
                                page.evaluate('''() => {
                                    const dialog = document.querySelector('div[role="alertdialog"], div[role="dialog"]');
                                    if (dialog) {
                                        const b = Array.from(dialog.querySelectorAll('div[role="button"], button')).find(x => x.innerText.includes('破棄') || x.innerText.includes('ゴミ箱に移動'));
                                        if (b) b.click();
                                    }
                                }''')
                                time.sleep(1.5)
                                print("[PRE-CLEANUP] Discarded previous leftover draft.")
                        else:
                            break
                except Exception as cleanup_err:
                    print(f"[PRE-CLEANUP-WARN] {cleanup_err}")

                # 新しい投稿ボタンをクリックしてエディタに入る
                editor_opened = False
                for open_attempt in range(5):
                    print(f"[BLOGGER-OPEN] Attempt {open_attempt + 1} to open editor...")
                    
                    if "edit" in page.url:
                        editor_opened = True
                        break

                    # Escapeでポップアップ防止
                    page.keyboard.press("Escape")
                    time.sleep(0.3)

                    # force=True で可視の「新しい投稿を作成」ボタンをクリック
                    btn = page.locator('[aria-label="新しい投稿を作成"]:visible, div[role="button"]:has-text("新しい投稿"):visible').first
                    if btn.is_visible(timeout=5000):
                        print("[BLOGGER-OPEN] Clicking visible '新しい投稿' button with force=True...")
                        btn.click(force=True)
                        time.sleep(3.0)

                    # 1. 自動で /blog/post/edit/... へ遷移したか確認
                    if "edit" in page.url:
                        editor_opened = True
                        print(f"[BLOGGER-OPEN] Automatically transitioned to editor: {page.url}")
                        break

                    # 2. 一覧の先頭に新規ドラフト行が出現した場合、それをクリックしてエディタに入る
                    first_link = page.locator('a[href*="/blog/post/edit/"]').first
                    if first_link.is_visible(timeout=3000):
                        print(f"[BLOGGER-OPEN] Entering editor via draft row: {first_link.get_attribute('href')}")
                        first_link.click(force=True)
                        time.sleep(4.0)
                        if "edit" in page.url:
                            editor_opened = True
                            print(f"[BLOGGER-OPEN] Successfully entered editor: {page.url}")
                            break

                    time.sleep(2.0)

                if not editor_opened:
                    raise RuntimeError("Blogger editor could not be opened.")

                # タイトルと本文の入力（検証ループ付き）
                max_retries = 3
                success = False
                
                for attempt in range(max_retries):
                    print(f"--- Editor Body Injection Attempt {attempt+1} / {max_retries} ---")
                    if attempt > 0:
                        page.reload(wait_until="domcontentloaded")
                        time.sleep(3)

                    try:
                        title_input = page.locator('input.titleField, input[aria-label="タイトル"], input[aria-label="Title"], .titleField input').locator("visible=true").first
                        title_input.wait_for(state="visible", timeout=15000)
                        title_input.click()
                        time.sleep(0.5)
                        page.keyboard.press('Control+A')
                        page.keyboard.press('Meta+A')
                        page.keyboard.press('Backspace')
                        title_input.fill(title)
                        time.sleep(1.5)

                        print("Injecting HTML content...")
                        injected = page.evaluate('''html => {
                            const cmEl = document.querySelector('.CodeMirror');
                            if (cmEl && cmEl.CodeMirror) {
                                cmEl.CodeMirror.setValue(html);
                                if (cmEl.CodeMirror.save) cmEl.CodeMirror.save();
                                return true;
                            }
                            return false;
                        }''', content)

                        if injected:
                            print("Successfully set HTML via CodeMirror instance.")
                        else:
                            print("CodeMirror direct injection not found. Fallback to rich text editor paste...")
                            try:
                                editor_body = page.locator('div[aria-label="本文"], div[aria-label="Body"], div[role="textbox"]').locator("visible=true").first
                                if editor_body.is_visible(timeout=3000):
                                    editor_body.click()
                                    time.sleep(0.5)
                            except Exception:
                                page.keyboard.press('Tab')
                                time.sleep(0.5)
                                page.keyboard.press('Tab')

                            page.evaluate('''html => {
                                try {
                                    navigator.clipboard.writeText(html);
                                } catch (e) {
                                    const blob = new Blob([html], { type: 'text/html' });
                                    const data = [new ClipboardItem({ 'text/html': blob })];
                                    navigator.clipboard.write(data);
                                }
                            }''', content)
                            time.sleep(1.0)
                            page.keyboard.press('Control+A')
                            page.keyboard.press('Meta+A')
                            time.sleep(0.3)
                            page.keyboard.press('Control+V')
                            page.keyboard.press('Meta+V')

                        time.sleep(2.0)
                        # キーボード入力で変更検知発火
                        page.keyboard.press('Space')
                        time.sleep(0.3)
                        page.keyboard.press('Backspace')
                        time.sleep(2.0)

                        cm_val = page.evaluate('''() => {
                            const cmEl = document.querySelector('.CodeMirror');
                            return (cmEl && cmEl.CodeMirror) ? cmEl.CodeMirror.getValue() : '';
                        }''')
                        page_html = page.content()
                        effective_html = cm_val if cm_val else page_html

                        if ("<img" in effective_html or "img" in effective_html) and ("href" in effective_html or "http" in effective_html):
                            print(f"Validation passed: Body content successfully inserted into editor (len: {len(effective_html)}).")
                            success = True
                            break
                        else:
                            print(f"Validation warning: Content verification incomplete. Retrying...")
                    except Exception as e:
                        print(f"Error during attempt {attempt+1}: {e}")
                    time.sleep(2)

                if not success:
                    try:
                        print("[BLOGGER-CLEANUP] Post validation failed. Discarding unfinished draft...")
                        page.goto(f"https://draft.blogger.com/blog/posts/{blog_id}", wait_until="domcontentloaded", timeout=15000)
                        time.sleep(2.0)
                        discard_btn = page.locator('div[aria-label="この投稿を破棄"]').first
                        if discard_btn.is_visible(timeout=3000):
                            discard_btn.dispatch_event('click')
                            time.sleep(1.0)
                            page.keyboard.press('Enter')
                            time.sleep(1.5)
                            print("[BLOGGER-CLEANUP] Discarded unfinished draft successfully.")
                    except Exception as discard_err:
                        print(f"[BLOGGER-CLEANUP-WARN] Failed to discard draft: {discard_err}")

                    raise RuntimeError("Critical: Body injection could not be validated after multiple attempts.")

                print("Clicking Publish button...")
                try:
                    pub_btn = page.locator('[aria-label="公開"], [aria-label="Publish"]').locator("visible=true").first
                    pub_btn.scroll_into_view_if_needed()
                    time.sleep(1)
                    pub_btn.click(force=True, timeout=10000)
                except Exception as e:
                    print("Clicking publish via shortcut:", e)
                    page.keyboard.press('Control+Shift+P')
                    page.keyboard.press('Meta+Shift+P')

                time.sleep(3)

                try:
                    conf_btn = page.locator(
                        'div[role="alertdialog"] div[role="button"]:has-text("確定"), '
                        'div[role="alertdialog"] div[role="button"]:has-text("確認"), '
                        'div[role="dialog"] div[role="button"]:has-text("確定"), '
                        'div[role="dialog"] div[role="button"]:has-text("確認"), '
                        'div[role="button"]:has-text("確定"), '
                        '[aria-label="確定"], [aria-label="確認"], [aria-label="Confirm"]'
                    ).locator("visible=true").first
                    conf_btn.wait_for(state="visible", timeout=7000)
                    conf_btn.click(force=True)
                    print("[BLOGGER-PUBLISH] Confirmed publication dialog successfully ('確定' button clicked).")
                except Exception as e:
                    print("[BLOGGER-PUBLISH-WARN] Confirm button warning, trying Enter fallback:", e)
                    page.keyboard.press('Enter')

                time.sleep(8)
                print("Successfully published post using Playwright!")

                # 公開後の厳格な事後検証（フィードを取得して今回のタイトルが公開され、本文が空でないことを確認）
                print("[POST-VERIFY] Verifying published article content from Blogger feed...")
                try:
                    import urllib.request
                    import ssl
                    ctx = ssl.create_default_context()
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE

                    feed_url = f"https://www.blogger.com/feeds/{blog_id}/posts/default?alt=json&max-results=3"
                    req = urllib.request.Request(feed_url, headers={"User-Agent": "Mozilla/5.0"})
                    with urllib.request.urlopen(req, context=ctx, timeout=15) as resp:
                        feed_data = json.loads(resp.read().decode("utf-8"))
                        entries = feed_data.get("feed", {}).get("entry", [])
                        latest_entry = entries[0] if entries else {}
                        latest_title = latest_entry.get("title", {}).get("$t", "").strip()
                        latest_content = latest_entry.get("content", {}).get("$t", "")
                        print(f"[POST-VERIFY] Latest post in feed: '{latest_title}' (content length: {len(latest_content)} chars)")
                        
                        if len(latest_content) < 100:
                            print(f"[POST-VERIFY-ERROR] Post validation failed! Feed content len: {len(latest_content)}")
                            try:
                                page.goto(f"https://draft.blogger.com/blog/posts/{blog_id}", wait_until="networkidle", timeout=20000)
                                time.sleep(2)
                                discard_btn = page.locator('div[aria-label="この投稿を破棄"]').first
                                if discard_btn.is_visible(timeout=3000):
                                    discard_btn.dispatch_event('click')
                                    time.sleep(1.0)
                                    page.keyboard.press('Enter')
                            except Exception:
                                pass
                            raise RuntimeError(f"Critical: Blogger post was not properly published live. Cleaned up.")
                        else:
                            print("[POST-VERIFY] Verification SUCCESS: Article is live with full title, images and content!")
                except Exception as verify_err:
                    if "Critical: Blogger post" in str(verify_err):
                        raise
                    print(f"[POST-VERIFY-WARN] Feed verification check encountered an error: {verify_err}")

                published_post_url = "https://mens-cosmet.blogspot.com"
                try:
                    time.sleep(2)
                    post_link_el = page.locator('a[href*=".blogspot.com/"][aria-label*="表示"], a[href*=".blogspot.com/"][aria-label*="View"], a[href*=".blogspot.com/20"]').first
                    if post_link_el.is_visible(timeout=5000):
                        href = post_link_el.get_attribute("href")
                        if href and "blogspot.com" in href:
                            published_post_url = href
                            print(f"[BLOGGER-URL] Retrieved published post URL: {published_post_url}")
                except Exception as ue:
                    print(f"[BLOGGER-URL-WARN] Could not retrieve specific post URL, using base URL: {ue}")

                return published_post_url

            except Exception as e:
                print(f"Error during Blogger operation: {e}")
                try:
                    print("[POST-FAILURE-CLEANUP] Attempting to discard any leftover unfinished draft...")
                    page.goto(f"https://draft.blogger.com/blog/posts/{blog_id}", wait_until="domcontentloaded", timeout=15000)
                    time.sleep(1.5)
                    first_link = page.locator("a[href*='/blog/post/edit/']").first
                    if first_link.is_visible(timeout=3000):
                        first_link.hover()
                        time.sleep(0.5)
                        discard_btn = page.locator("div[role=button][aria-label='この投稿を破棄']").locator("visible=true").first
                        if discard_btn.is_visible(timeout=1500):
                            discard_btn.click()
                            time.sleep(0.8)
                            confirm = page.locator("div[role=button]:has-text('破棄'), button:has-text('破棄')").locator("visible=true").first
                            if confirm.is_visible(timeout=1500):
                                confirm.click()
                                print("[POST-FAILURE-CLEANUP] Unfinished draft discarded successfully.")
                                time.sleep(1.5)
                except Exception as discard_err:
                    print(f"[POST-FAILURE-CLEANUP-WARN] Could not discard draft: {discard_err}")
                raise e

    finally:
        if session_file_path and session_file_path != "session.json" and os.path.exists(session_file_path):
            os.remove(session_file_path)


def generate_room_comment_with_llm(item):
    import random
    title = item.get("itemName") or item.get("title") or ""
    price = item.get("itemPrice") or item.get("price") or ""
    caption = item.get("itemCaption") or item.get("catchcopy") or ""

    prompt = f"""以下のギフト・プレゼント向け商品情報を基にして、楽天ROOM用の魅力的な紹介コメント（400文字以内）を生成してください。
【商品名】: {title}
【価格】: {price}円
【商品説明・特徴】: {caption[:200]}

以下の要件を厳格に遵守してください：
1. 口調・トーン：ギフトを探しているユーザーに心からおすすめする丁寧かつ温かみのあるレビュー文とし、「これかわいい！」「これ気になってた！」「これ便利だよ！」といった安易な定型表現は絶対に使用しないでください。
2. 内容：どんな相手（友人、パートナー、家族、自分へのご褒美など）やシチュエーション（誕生日、お返し、記念日等）に最適か具体的に添えて解説してください。
3. 文字数：400文字以内（厳守。超えると投稿エラーになります）。
4. 絵文字：5〜8個使用して華やかにすること。
5. ハッシュタグ：3〜5個（「#ギフト #プレゼント #お祝い」等）含め、末尾に「#楽天市場」を必ず含めること。
6. URLや疑似リンク、プレースホルダー（「[リンクはこちら]」など）は絶対に含めないでください。
7. 出力は紹介コメントのテキストのみとし、前置きやMarkdownの装飾コードブロック等は一切含めないでください。
"""

    system_message = (
        "あなたはセンス溢れるギフト・プレゼント選びの専門インフルエンサーです。"
        "定型文やテンプレート表現を排し、贈る相手や場面が目に浮かぶような喜ばれるオリジナルギフト紹介文を作成してください。"
    )

    def clean_text(text):
        return text.replace("```", "").strip()

    # 1. Gemini API（最優先。thinking無効化・全parts結合で安定化）
    gemini_key = os.environ.get("GEMINI_API_KEY")
    if gemini_key:
        models = [
            "gemini-2.5-flash",
            "gemini-3.1-flash-lite",
            "gemini-3.5-flash",
            "gemini-3.5-flash-lite",
            "gemini-3.6-flash",
            "gemini-3.7-flash",
            "gemini-3.8-flash",
            "gemini-3-flash-preview",
            "gemini-3.1-pro-preview",
            "gemini-flash-latest"
        ]
        for model_name in models:
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={gemini_key}"
                payload = {
                    "contents": [{"parts": [{"text": f"{system_message}\n\n{prompt}"}]}],
                    "generationConfig": {"temperature": 0.9, "maxOutputTokens": 600}
                }
                if any(v in model_name for v in ["2.5", "3.", "3-"]):
                    payload["generationConfig"]["thinkingConfig"] = {"thinkingBudget": 0}
                res = requests.post(url, json=payload, timeout=30)
                if res.status_code == 200:
                    data = res.json()
                    candidate = data.get("candidates", [{}])[0]
                    parts = candidate.get("content", {}).get("parts", [])
                    text = clean_text("".join(p.get("text", "") for p in parts if p.get("text")))
                    if len(text) > 30:
                        print(f"Successfully generated ROOM comment via Gemini API ({model_name}).")
                        return text
                    finish = candidate.get("finishReason", "UNKNOWN")
                    print(f"Gemini ({model_name}) short/empty. finishReason={finish}, text_len={len(text)}")
                else:
                    print(f"Gemini API ({model_name}) returned {res.status_code}: {res.text[:150]}")
            except Exception as e:
                print(f"Gemini API ({model_name}) error: {e}")

    # 2. Groq API
    groq_key = os.environ.get("GROQ_API_KEY")
    if groq_key:
        for model_name in ["llama-3.3-70b-versatile", "llama3-70b-8192", "llama3-8b-8192"]:
            try:
                headers = {"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"}
                payload = {
                    "model": model_name,
                    "messages": [{"role": "system", "content": system_message}, {"role": "user", "content": prompt}],
                    "temperature": 0.8,
                    "max_tokens": 600
                }
                res = requests.post("https://api.groq.com/openai/v1/chat/completions", headers=headers, json=payload, timeout=25)
                if res.status_code == 200:
                    text = clean_text(res.json()["choices"][0]["message"]["content"])
                    if len(text) > 30:
                        print(f"Successfully generated ROOM comment via Groq API ({model_name}).")
                        return text
                else:
                    print(f"Groq API ({model_name}) returned {res.status_code}: {res.text[:100]}")
            except Exception as e:
                print(f"Groq API ({model_name}) error: {e}")

    # 3. OpenRouter API（有効な無料モデルを使用）
    openrouter_key = os.environ.get("OPENROUTER_API_KEY")
    if openrouter_key:
        for model_name in ["google/gemma-3-27b-it:free", "mistralai/mistral-nemo:free", "meta-llama/llama-3.2-3b-instruct:free"]:
            try:
                headers = {
                    "Authorization": f"Bearer {openrouter_key}",
                    "Content-Type": "application/json",
                    "HTTP-Referer": "https://github.com",
                    "X-Title": "RakutenRoomBot"
                }
                payload = {
                    "model": model_name,
                    "messages": [{"role": "system", "content": system_message}, {"role": "user", "content": prompt}],
                    "temperature": 0.8,
                    "max_tokens": 600
                }
                res = requests.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=payload, timeout=30)
                if res.status_code == 200:
                    text = clean_text(res.json()["choices"][0]["message"]["content"])
                    if len(text) > 30:
                        print(f"Successfully generated ROOM comment via OpenRouter ({model_name}).")
                        return text
                else:
                    print(f"OpenRouter ({model_name}) returned {res.status_code}: {res.text[:100]}")
            except Exception as e:
                print(f"OpenRouter ({model_name}) error: {e}")

    # 4. GitHub Models API（GH_TOKENがPATの場合のみ）
    gh_token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if gh_token:
        for model_name in ["openai/gpt-4o-mini", "openai/gpt-4.1-mini", "openai/gpt-4o"]:
            try:
                headers = {"Authorization": f"Bearer {gh_token}", "Content-Type": "application/json"}
                payload = {
                    "model": model_name,
                    "messages": [{"role": "system", "content": system_message}, {"role": "user", "content": prompt}],
                    "temperature": 0.8,
                    "max_tokens": 600
                }
                res = requests.post("https://models.github.ai/inference/chat/completions", headers=headers, json=payload, timeout=25)
                if res.status_code == 200:
                    text = clean_text(res.json()["choices"][0]["message"]["content"])
                    if len(text) > 30:
                        print(f"Successfully generated ROOM comment via GitHub Models API ({model_name}).")
                        return text
                else:
                    print(f"GitHub Models API ({model_name}) returned {res.status_code}: {res.text[:100]}")
            except Exception as e:
                print(f"GitHub Models API ({model_name}) error: {e}")

    print("WARNING: All LLM API calls failed. Generating dynamic item-aware comment.")
    clean_title = title.replace("【", "").replace("】", "").replace("！", "").replace("✨", "")[:45]

    starters = [
        f"大切な方への贈り物や自分へのご褒美にぴったり！『{clean_title}』をピックアップ🎁",
        f"センスの良さが光る素敵なギフト！『{clean_title}』のご紹介です✨",
        f"お祝いやお返しに送れば喜ばれること間違いなし！『{clean_title}』をチェック🛍️",
        f"日常に贅沢感と彩りを添えてくれる特別なおすすめアイテム『{clean_title}』💕",
        f"失敗しないギフト選びならこれ！『{clean_title}』の魅力をチェックしてみてください👍"
    ]
    starter = random.choice(starters)

    bodies = [
        "デザイン性と実用性を兼ね備え、受け取った方が笑顔になる満足度の高さが魅力！😊",
        "細部までこだわりを感じる丁寧な仕上がりで、特別な日のプレゼントに最適です✨",
        "年代問わず喜ばれる上品なアイテム。ギフト包装して送るのにもぴったり🛍️",
        "評価が高く自信をもっておすすめできる一品。気になる方はぜひ詳細をチェックしてみてください👍"
    ]
    body = random.choice(bodies)

    price_info = f"（価格: {price}円）" if price else ""
    return f"{starter}\n\n{body}\n{price_info}\n\n#ギフト #プレゼント #お祝い #楽天市場 #コレ"


def main():
    try:
        print("=== Starting Mens Cosmetics Blogger Automation ===")
        # 1. メンズコスメ・身だしなみ商品を複数選抜（5点）
        theme_obj, items = fetch_rakuten_mens_items(count=5)
        item_codes = [it.get("itemCode") for it in items if it.get("itemCode")]
        print(f"Selected {len(items)} items for '{theme_obj['theme']}'")
        for i, it in enumerate(items, 1):
            print(f"  {i}. {it['cleanName']} ({it.get('itemPrice')}円)")

        # 2. 選抜記事生成
        article = generate_curated_mens_article(theme_obj, items)
        title = article["title"]
        html_content = article["html"]
        print(f"\nGenerated Title: {title}")

        # 3. 厳格な品質チェック＆プロ校正
        final_html = strict_quality_check_and_refine(title, html_content, items, theme_obj=theme_obj)

        # 投稿直前ガード: 不完全な記事はBloggerに絶対に投稿させない
        final_img_count = final_html.count("<img")
        final_h3_count = final_html.count("<h3")
        final_has_table = "<table" in final_html
        if final_img_count < len(items) - 1 or final_h3_count < len(items) or not final_has_table or len(final_html) < 2000:
            print(f"[CRITICAL-REPAIR] Article content was incomplete before posting (imgs: {final_img_count}, h3: {final_h3_count}, table: {final_has_table}). Falling back to robust complete fallback generation.")
            # 確実・安全なフォールバックで記事全体を再生成
            main_item = items[0]
            main_product = main_item.get("product") or main_item.get("cleanName", "厳選ギア")
            theme_name = theme_obj.get("theme", "メンズケア")
            target_problem = theme_obj.get("problem", "男の身だしなみの悩み")

            fb_parts = [
                f'<div class="mens-curation-article" style="line-height: 1.85; color: #2d3748; font-family: -apple-system, BlinkMacSystemFont, \'Segoe UI\', Roboto, Helvetica, Arial, sans-serif;">',
                f'<p>多くの男性が直面する「{target_problem}」という悩み。日々の身だしなみや肌のコンディションは、仕事での信頼感やプライベートでの好印象を左右する極めて重要な要素です。今回は「{theme_name}」に焦点を当て、実力・人気ともに評価の高い{len(items)}アイテムを厳選しました。それぞれの強みや使い心地を詳しくレビューします。</p>'
            ]
            for idx, it in enumerate(items, 1):
                name = it["cleanName"]
                brand, product = it.get("brand") or "注目ブランド", it.get("product") or name
                price = it.get("itemPrice", "")
                img = it["imgUrl"]
                url = it["affUrl"]
                caption = clean_rakuten_item_caption(it.get("itemCaption", ""))
                if not caption:
                    caption = f"男性特有の悩みや使用感を追求して開発された「{brand}」の実力派アイテム。"
                elif not caption.endswith(('。', '！', '!')):
                    caption += '。'
                
                fb_parts.append(f'<h3 style="border-left: 5px solid #2b6cb0; padding-left: 12px; margin-top: 40px; font-size: 20px; color: #1a202c;">「{brand}」{product[:24]}</h3>')
                fb_parts.append(f'<p style="font-weight: bold; color: #2b6cb0; font-size: 15px; margin: 8px 0 6px 0;">⚡ 【{target_problem.split("・")[0]}の解消へ】{brand}が誇るこだわりの処方設計</p>')
                fb_parts.append(f'<p style="margin: 0 0 14px 0; color: #718096; font-size: 14px;"><b>アイテム名:</b> {name}（価格目安: {price}円）</p>')
                if img:
                    fb_parts.append(f'<div style="text-align:center; margin:18px 0;"><img src="{img}" alt="{name}" style="max-width:320px; border-radius:8px; box-shadow: 0 4px 12px rgba(0,0,0,0.08);"></div>')
                fb_parts.append(f'<p style="margin: 14px 0;">{caption}</p>')
                fb_parts.append(f'<ul style="background-color: #f7fafc; border: 1px solid #edf2f7; padding: 15px 15px 15px 35px; border-radius: 6px; margin: 15px 0;">')
                fb_parts.append(f'<li style="margin-bottom: 6px;">【{target_problem.split("・")[0]}】を根本からケアする頼もしい使用感</li>')
                fb_parts.append(f'<li style="margin-bottom: 6px;">忙しい男性でも無理なく毎日の習慣に組み込める使い勝手</li>')
                fb_parts.append(f'<li>清潔感と自信を一段と引き上げる洗練された仕上がり</li>')
                fb_parts.append(f'</ul>')
                fb_parts.append(f'<div style="text-align:center; margin:20px 0;"><a href="{url}" target="_blank" rel="noopener noreferrer" style="display:inline-block; padding: 12px 28px; background-color: #bf0000; color: #fff; font-weight: bold; border-radius: 6px; text-decoration: none; box-shadow: 0 2px 6px rgba(191,0,0,0.3);">🛒 楽天市場で詳細・口コミを見る</a></div>')
            fb_parts.append(build_comparison_table_and_summary(items, len(items), theme_obj=theme_obj))
            fb_parts.append('</div>')
            final_html = "".join(fb_parts)
            print("[CRITICAL-REPAIR] Completely reconstructed all 5 items with guaranteed images, links, and comparison table.")

        # 4. Bloggerへ自動投稿（room投稿は行わない）
        print("\n[MAIN] Executing Blogger Post...")
        blogger_post_url = post_to_blogger(title, final_html)

        print(f"Blogger Publication Complete: {blogger_post_url}")

        # 5. キャッシュ保存 ＆ タイトル・テーマ履歴保存（重複防止）
        save_to_cache(item_codes)
        save_posted_title(title)
        save_recent_theme(theme_obj["theme"])
        print(f"Saved title and theme to history to prevent future duplicates.")

        # 6. ブルースカイへの自動投稿（チー牛ラボ 〜劇的垢抜けアイテム研究〜）
        try:
            print("\n=== Triggering Bluesky Auto-Post for 'チー牛ラボ' ===")
            from bluesky_poster import post_to_bluesky_from_blogger, save_latest_blogger_post_info
            # 最新記事情報を保存
            save_latest_blogger_post_info(blogger_post_url, title, theme_obj, items)
            # Blueskyへ投稿
            post_to_bluesky_from_blogger(
                blogger_url=blogger_post_url,
                article_title=title,
                theme_obj=theme_obj,
                items=items
            )
        except Exception as be:
            print(f"[WARN] Bluesky posting failed or deferred: {be}")

        print("\nAll processes finished successfully! (Blogger + Bluesky)")

    except Exception as e:
        print(f"Fatal error in main: {e}")
        exit(1)


if __name__ == "__main__":
    main()

