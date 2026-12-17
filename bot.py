import logging
import random
import re
from datetime import datetime, timedelta, timezone
import asyncio
import io
import math
import html
import json
import os
import time
import threading
import contextlib
try:
    import fcntl            # Linux/Mac
except ImportError:
    fcntl = None            # Windows
from pathlib import Path
import requests
import gc
os.environ.setdefault("OMP_THREAD_LIMIT", "1")  # tesseract একটাই থ্রেড ব্যবহার করবে
import pytesseract
from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageChops
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, MessageEntity, constants
from telegram.error import BadRequest, NetworkError
from telegram.request import HTTPXRequest
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    ExtBot,
    CommandHandler,
    ContextTypes,
    CallbackQueryHandler,
    MessageHandler,
    filters,
    ConversationHandler,
)

# --- "Query is too old" এরর ঠেকানো ---
# বাটনে চাপার পর টেলিগ্রামের উত্তর দেওয়ার সময় (~১ মিনিট) পেরিয়ে গেলে query.answer() BadRequest দেয়।
# আগে এতে পুরো হ্যান্ডলার থেমে যেত (সিগন্যাল/স্ক্রিনশট আসত না); এখন শুধু ওই এরর উপেক্ষা করে কাজ চলবে।
from telegram import CallbackQuery as _CQ
_orig_cq_answer = _CQ.answer


async def _safe_cq_answer(self, *args, **kwargs):
    try:
        return await _orig_cq_answer(self, *args, **kwargs)
    except BadRequest as e:
        m = str(e).lower()
        if "query is too old" in m or "query id is invalid" in m:
            return None
        raise
    except NetworkError as e:      # নেটওয়ার্ক সাময়িক কেটে গেলে হ্যান্ডলার থামবে না
        logging.warning("callback answer ব্যর্থ (নেটওয়ার্ক): %s", e)
        return None


_CQ.answer = _safe_cq_answer

# টোকেন এবং সেটিংস
# টোকেন ও API key কোডে না রেখে environment variable এ রাখুন:
#   export BOT_TOKEN='...'   export CHART_API_KEY='...'
TOKEN = os.getenv("BOT_TOKEN", "8763468036:AAHUAH4_daagz9fmASS_87T74HDNgd77Ofg")
STB_API_ERROR = os.getenv("API_ERROR_MSG") or "❌ STB API ERROR"
IS_CLONE = os.getenv("IS_CLONE") == "1"          # YOUR BOT থেকে চালু হওয়া ইউজারের বট
BRAND = os.getenv("BRAND_NAME") or "SWIFT AI"
DM_USER = os.getenv("DM_USER") or "@shakwat33s"
CHART_API_KEY = os.getenv("CHART_API_KEY", "API-BBZX-7USF-DQC9-QUQE")

# --- ব্রোকার সেটিংস ---
# নতুন ব্রোকার যোগ করতে এখানে একটা এন্ট্রি বাড়ালেই হবে (বাটন নিজে থেকে তৈরি হয়)।
#   candles = M1 ক্যান্ডেল API, ticks = টিক API, pro = নির্দিষ্ট তারিখের ক্যান্ডেল API (date=YYYY-MM-DD)
_BT = "https://bangladeshitrader.com"
BROKERS = {
    "quotex": {"name": "Quotex", "emoji": "🤑",
               "candles": f"{_BT}/chart/Qx.php", "ticks": None, "pro": None},
    "binolla": {"name": "Binolla", "emoji": "🟨",
                "candles": f"{_BT}/binolla/Binolla.php",
                "ticks": f"{_BT}/binolla/Binolla_ticks.php",
                "pro": f"{_BT}/binolla/Binollapro.php"},
    "pocket": {"name": "Pocket Option", "emoji": "2️⃣",
               "candles": f"{_BT}/pocketbroker/PocketBroker.php",
               "ticks": f"{_BT}/pocketbroker/PocketBroker_ticks.php",
               "pro": f"{_BT}/pocketbroker/PocketBrokerpro.php"},
    "iq": {"name": "IQ Option", "emoji": "🟧",
           "candles": f"{_BT}/iqoption/IQOption.php",
           "ticks": f"{_BT}/iqoption/IQOption_ticks.php",
           "pro": f"{_BT}/iqoption/IQOptionpro.php"},
    "tradowix": {"name": "TradoWix", "emoji": "🟪",
                 "candles": f"{_BT}/tradowix/Tradowix.php",
                 "ticks": f"{_BT}/tradowix/Tradowix_ticks.php",
                 "pro": f"{_BT}/tradowix/Tradowixpro.php"},
    "olymp": {"name": "Olymp Trade", "emoji": "🟥",
              "candles": f"{_BT}/olymptrade/OlympTrade.php",
              "ticks": f"{_BT}/olymptrade/OlympTrade_ticks.php",
              "pro": f"{_BT}/olymptrade/OlympTradepro.php"},
}
DEFAULT_BROKER = "quotex"
# যেসব বাটন চাপলে আগে ব্রোকার জিজ্ঞেস করা হবে (ডাটা/API লাগে এমন ফিচার)
BROKER_FEATURES = {
    "checker": "🔍 CHECKER", "checker2": "⚡ CHECKER 2.0", "ai_signal": "🤖 AI SIGNAL",
    "future_signal": "📈 REAL FUTURE", "otc_fs": "📊 OTC FUTURE SIGNAL",
    "market_live": "📺 MARKET LIVE", "otc_live": "📡 OTC LIVE",
    "candles": "🎨 CANDLE COLORS", "backtest": "🧪 BACKTEST", "trend": "📉 TREND FILTER",
    "recent_trend": "🕒 RECENT TREND",
}
_BK = r"(?:bk:\w+:)?"        # বাটনের callback_data তে ব্রোকার-প্রিফিক্স (bk:binolla:checker)


def get_broker(key) -> dict:
    return BROKERS.get(key) or BROKERS[DEFAULT_BROKER]


def cur_broker(context) -> str:
    k = context.user_data.get("broker")
    return k if k in BROKERS else DEFAULT_BROKER


def broker_name(context) -> str:
    return get_broker(cur_broker(context))["name"]


def feature_of(data: str) -> str:
    """'bk:binolla:checker' → 'checker'"""
    import re as _re
    return _re.sub(r"^bk:\w+:", "", data or "")
WELCOME_PHOTO_URL = "https://i.postimg.cc/DZgDCh88/IMG-20260315-220023-111.jpg"
# লগইনের পর Welcome মেসেজে এই ১৫ সেকেন্ডের ভিডিও যাবে (বট ফাইলের পাশেই welcome.mp4 রাখুন)
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WELCOME_VIDEO_FILE = os.path.join(_BASE_DIR, "welcome.mp4")
WELCOME_VIDEO_ID_FILE = os.path.join(os.getenv("DATA_DIR") or _BASE_DIR, "welcome_video_id.json")   # একবার আপলোডের পর Telegram file_id এখানে জমা থাকে (পরেরবার দ্রুত যায়)

# --- API সেটিংস (প্রয়োজনে এখানে বদলান) ---
# API-র ক্যান্ডেল time স্ট্রিং UTC+0 হলে 0, UTC+6 হলে 6 দিন।
# (Unix timestamp হলে এটি কোনো প্রভাব ফেলে না, কারণ timestamp সবসময় UTC।)
API_UTC_OFFSET_HOURS = 0
# API-র time যদি ক্যান্ডেলের CLOSE time হয় তাহলে False করুন (১ মিনিট পিছিয়ে ধরা হবে)
API_CANDLE_TIME_IS_OPEN = True
# True = Doji (open == close) লস/ব্যর্থ ধরা হবে, False = টাই (➖) দেখাবে
DOJI_IS_LOSS = True
# চেকারে সর্বোচ্চ কতটা M1 ক্যান্ডেল চাওয়া হবে (10080 = ৭ দিন)
API_MAX_COUNT = 10080

logging.basicConfig(level=logging.INFO)
# httpx লগে বট টোকেন সহ পুরো URL ছাপা হয়, তাই এটি চুপ রাখা হলো
logging.getLogger("httpx").setLevel(logging.WARNING)

# States Definition
LOGIN_USER, LOGIN_PASS = range(100, 102)
START_TIME, END_TIME, DAYS_COUNT = range(3)
AI_WAIT_PHOTO = 200
CHECKER_WAIT_SIGNALS, CHECKER_WAIT_DATE, CHECKER_WAIT_TZ, CHECKER_WAIT_MTG = range(300, 304)


# --- OCR ফাংশন (উন্নত: ক্রপ + বড় করা + ইনভার্ট + API পেয়ার লিস্টের সাথে মিলানো) ---
_CCY = {
    "USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD", "BDT", "MXN", "COP", "DZD", "INR", "PKR",
    "TRY", "ZAR", "SGD", "HKD", "NOK", "SEK", "DKK", "PLN", "CNH", "CNY", "BRL", "ARS", "EGP", "IDR",
    "NGN", "PHP", "THB", "VND", "SAR", "AED", "KES", "LBP", "RUB", "XAU", "XAG", "BTC", "ETH", "LTC",
    "BNB", "ADA", "DOT", "SOL", "XRP", "DOG", "AVA", "TON", "MAT",
}
_OCR_ALIASES = {"GOLD": "XAUUSD", "SILVER": "XAGUSD", "BITCOIN": "BTCUSD", "ETHEREUM": "ETHUSD"}
_OTC_RE = re.compile(r"(?<![A-Z0-9])[O0][T7I][C(G](?![A-Z0-9])")
_PAIR_SLASH_RE = re.compile(r"(?<![A-Z])([A-Z0]{3})\s{0,2}[/\\|\-_]\s{0,2}([A-Z0]{3})(?![A-Z])")
_PAIR_PLAIN_RE = re.compile(r"(?<![A-Z])([A-Z]{3})([A-Z]{3})(?![A-Z])")


def _ocr_variants(img):
    """স্ক্রিনশট থেকে OCR-এর জন্য একাধিক ক্রপ/প্রসেসড ছবি বানায় (পেয়ার নাম সাধারণত উপরে থাকে)।"""
    from PIL import ImageOps, ImageFilter
    img = img.convert("RGB")
    w, h = img.size
    regions = [
        # Quotex মোবাইল: পেয়ার নাম নিচের ট্রেড প্যানেলে ("AUD/NZD (OTC) 92%")
        ("bottom-panel", (0, int(h * 0.77), int(w * 0.85), int(h * 0.87))),
        # Quotex ডেস্কটপ: ডান পাশের প্যানেলের উপরে ("EUR/JPY (OTC) 77%")
        ("right-panel", (int(w * 0.88), int(h * 0.11), w, int(h * 0.24))),
        ("top-left", (0, 0, int(w * 0.65), int(h * 0.22))),
    ]
    for name, box in regions:
        crop = img.crop(box)
        cw, ch = crop.size
        scale = 3 if cw < 1000 else 2
        # কম RAM: বড় করা ছবির সর্বোচ্চ প্রস্থ ১৪০০px ও মোট ১.৫ মেগাপিক্সেল
        if cw * scale > 1400:
            scale = max(1, 1400 // max(cw, 1))
        while scale > 1 and (cw * scale) * (ch * scale) > 1_500_000:
            scale -= 1
        crop = crop.resize((max(1, cw * scale), max(1, ch * scale)), Image.BILINEAR)
        gray = ImageOps.autocontrast(crop.convert("L"))
        # গড় উজ্জ্বলতা কম হলে (ডার্ক থিম) ইনভার্ট — সাদা ব্যাকগ্রাউন্ডে কালো লেখা Tesseract-এ সবচেয়ে ভালো
        from PIL import ImageStat
        mean = ImageStat.Stat(gray).mean[0]
        if mean < 128:
            gray = ImageOps.invert(gray)
        gray = gray.filter(ImageFilter.SHARPEN)
        del crop
        yield (name, gray)
        binary = gray.point(lambda p: 255 if p > 140 else 0)
        yield (name, binary)
        del gray, binary
        gc.collect()


def _known_pairs():
    """API থেকে পেয়ার লিস্ট: {BASE: {'real': 'EURUSD', 'otc': 'EURUSD_otc'}} (না পেলে খালি)।"""
    try:
        data = fetch_pairs_api()
    except Exception:
        return {}
    known = {}
    for p in data or []:
        name = p.get("pair") if isinstance(p, dict) else str(p)
        if not name:
            continue
        is_otc = name.lower().endswith("_otc")
        base = (name[:-4] if is_otc else name).upper().replace("/", "").replace("-", "")
        known.setdefault(base, {})["otc" if is_otc else "real"] = name
    return known


def _extract_candidates(text: str, known: dict):
    """OCR টেক্সট থেকে (BASE, স্কোর) তালিকা।"""
    up = text.upper()
    found = {}

    def add(base, score):
        if len(base) < 5:
            return
        found[base] = max(found.get(base, 0), score)

    for m in _PAIR_SLASH_RE.finditer(up):
        a, b = m.group(1).replace("0", "O"), m.group(2).replace("0", "O")
        if a in _CCY and b in _CCY and a != b:
            add(a + b, 5)
        elif (a + b) in known:
            add(a + b, 4)
    for m in _PAIR_PLAIN_RE.finditer(up):
        a, b = m.group(1), m.group(2)
        if a in _CCY and b in _CCY and a != b:
            add(a + b, 4)
        elif (a + b) in known:
            add(a + b, 4)
    for word, base in _OCR_ALIASES.items():
        if re.search(r"(?<![A-Z])" + word + r"(?![A-Z])", up):
            add(base, 3)
    # API তালিকার ঠিক নাম সরাসরি লেখায় থাকলে (যেমন USCrude, UKBrent)
    squashed = re.sub(r"[^A-Z0-9]", "", up)
    for base in known:
        if len(base) >= 6 and base in squashed:
            add(base, 3)
    return found


# "AUD/NZD (OTC) 92%" / "EUR/JPY 90%" — পেয়ার নামের পাশে payout % থাকে; এটাই সবচেয়ে নির্ভরযোগ্য সূত্র
_ANCHOR_RE = re.compile(
    r"([A-Z0-9]{2,4})\s*[/\\|]\s*([A-Z0-9]{2,4})\s*(\(?\s*[O0][T7I][C(G]\s*\)?)?\s*\d{2,3}\s*%"
)


def _resolve_anchor(a: str, b: str, known: dict):
    """OCR-এর পড়া দুই অংশ → সঠিক BASE (যেমন EURJPY)। না পারলে None।"""
    import difflib
    a2, b2 = a.replace("0", "O"), b.replace("0", "O")
    joined = a2 + b2
    if joined in known:
        return joined
    if a2 in _CCY and b2 in _CCY and a2 != b2 and not known:
        return joined
    if known:
        close = difflib.get_close_matches(joined, list(known), n=1, cutoff=0.78)
        if close:
            return close[0]
    return None


def _anchored_matches(text: str, known: dict):
    out = []
    for m in _ANCHOR_RE.finditer(text.upper()):
        base = _resolve_anchor(m.group(1), m.group(2), known)
        if base:
            out.append((base, bool(m.group(3))))
    return out


def get_pair_from_image(image_bytes):
    """স্ক্রিনশট থেকে পেয়ার চেনে এবং বটের নামে ফেরত দেয় (যেমন EURUSD-OTC)। চিনতে না পারলে None।"""
    try:
        img = Image.open(io.BytesIO(bytes(image_bytes)))
        img.load()
        img.thumbnail((1280, 2560))  # খুব বড় স্ক্রিনশট ছোট করে RAM বাঁচায়
    except Exception:
        return None
    known = _known_pairs()
    votes, otc_votes, texts_seen = {}, 0, 0
    anchored = {}
    for _name, variant in _ocr_variants(img):
        for psm in (6, 11):
            try:
                text = pytesseract.image_to_string(variant, config=f"--oem 3 --psm {psm}", timeout=10)
            except Exception:
                continue
            if not text.strip():
                continue
            texts_seen += 1
            for base, is_otc in _anchored_matches(text, known):
                anchored[(base, is_otc)] = anchored.get((base, is_otc), 0) + 1
            if anchored:
                continue
            cands = _extract_candidates(text, known)
            has_otc = bool(_OTC_RE.search(text.upper()))
            for base, sc in cands.items():
                votes[base] = votes.get(base, 0) + sc + (2 if base in known else 0)
            if cands and has_otc:
                otc_votes += 1
        # payout-সহ পেয়ার লাইন পেলেই থামি (আর ভারী OCR চালানোর দরকার নেই)
        if anchored:
            break
        if votes:
            top = max(votes.values())
            if top >= 12:
                break
    if anchored:
        (base, want_otc), _n = max(anchored.items(), key=lambda kv: kv[1])
    elif not votes:
        return None
    else:
        base = max(votes, key=votes.get)
        want_otc = otc_votes > 0
    if known and base in known:
        opts = known[base]
        if want_otc and "otc" in opts:
            return bot_pair(opts["otc"])
        if not want_otc and "real" in opts:
            return bot_pair(opts["real"])
        # যেটা আছে সেটাই
        return bot_pair(opts.get("otc") or opts.get("real"))
    if known:
        # API তালিকার সাথে মিলিয়ে কাছাকাছি নাম খুঁজি (OCR-এর ছোট ভুল ঠিক করতে)
        import difflib
        close = difflib.get_close_matches(base, list(known), n=1, cutoff=0.84)
        if close:
            opts = known[close[0]]
            key = "otc" if (want_otc and "otc" in opts) else ("real" if "real" in opts else "otc")
            return bot_pair(opts[key])
        return None
    return None


# --- পেয়ার ফরম্যাট নরমালাইজেশন ---
def normalize_api_pair(pair_code: str) -> str:
    cleaned = pair_code.strip().upper().replace("/", "")
    cleaned = cleaned.replace("-OTC", "_otc").replace("_OTC", "_otc")
    if cleaned.endswith("_otc"):
        base = cleaned[:-4]
        return f"{base}_otc"
    return cleaned


# =====================================================================
#  PREMIUM EMOJI + রঙিন (styled) বাটন
# =====================================================================
# আপনার Telegram ID (বটে /myid লিখলে দেখাবে)। শুধু এই ID /setemoji ইত্যাদি কমান্ড চালাতে পারবে।
OWNER_ID = int(os.getenv("OWNER_ID", "5470323876") or 5470323876)

PREMIUM_EMOJI_FILE = os.path.join(os.getenv("DATA_DIR") or os.path.dirname(os.path.abspath(__file__)), "premium_emojis.json")

# চাইলে এখানে হাতে লিখেও দিতে পারেন, যেমন: {"🤖": "5368324170671202286"}
DEFAULT_PREMIUM_EMOJI = {}

# বট চালু হলেই এই প্যাকগুলো থেকে Premium ইমোজি নিজে থেকে লোড হবে (t.me/addemoji/ এর পরের নাম)।
# হাতে সেট করা বা আগে সেভ করা ইমোজি অগ্রাধিকার পায়, প্যাক শুধু বাকিগুলো পূরণ করে।
AUTO_EMOJI_PACKS = ["QUOTEX_VIP_SIGNAL1_by_TgEmodziBot"]

REMOVED_EMOJI_FILE = os.path.join(os.getenv("DATA_DIR") or os.path.dirname(os.path.abspath(__file__)), "removed_emojis.json")
PREMIUM_EMOJI = {}      # {সাধারণ ইমোজি: premium custom_emoji_id}
REMOVED_EMOJI = set()   # মালিক যেগুলো রিমুভ করেছেন — রিস্টার্টে প্যাক থেকে আবার অটো-লোড হবে না
_EMOJI_RE = None
_ICON_ORIG = {}         # বাটনের আসল লেবেল (fallback এর জন্য)
_FE0F = "\ufe0f"

# সোর্স ফাইলে ব্যবহৃত ইমোজি খোঁজার জন্য (আনুমানিক)
_EMOJI_FIND = re.compile(
    r"[\U0001F1E6-\U0001F1FF]{2}"
    r"|[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B50\u2B55\u23E9-\u23FA\u231A\u231B\u2B1B\u2B1C]"
    r"\ufe0f?(?:\u200d[\U0001F300-\U0001FAFF\u2600-\u27BF]\ufe0f?)*"
)


def _norm_emoji(e: str) -> str:
    return e.replace(_FE0F, "").strip()


def _rebuild_emoji_regex():
    global _EMOJI_RE
    keys = sorted(PREMIUM_EMOJI, key=len, reverse=True)
    if not keys:
        _EMOJI_RE = None
        return
    parts = ["".join(re.escape(ch) + _FE0F + "?" for ch in k) for k in keys]
    _EMOJI_RE = re.compile("(" + "|".join(parts) + ")")


def load_premium_emojis():
    PREMIUM_EMOJI.clear()
    PREMIUM_EMOJI.update({_norm_emoji(k): str(v) for k, v in DEFAULT_PREMIUM_EMOJI.items() if v})
    try:
        with open(PREMIUM_EMOJI_FILE, encoding="utf-8") as f:
            data = json.load(f)
        PREMIUM_EMOJI.update({_norm_emoji(k): str(v) for k, v in data.items() if v})
    except FileNotFoundError:
        pass
    except Exception as e:
        logging.warning("premium_emojis.json পড়া যায়নি: %s", e)
    _rebuild_emoji_regex()


def save_premium_emojis():
    with open(PREMIUM_EMOJI_FILE, "w", encoding="utf-8") as f:
        json.dump(PREMIUM_EMOJI, f, ensure_ascii=False, indent=1)
    _rebuild_emoji_regex()


def load_removed_emojis():
    REMOVED_EMOJI.clear()
    try:
        with open(REMOVED_EMOJI_FILE, encoding="utf-8") as f:
            REMOVED_EMOJI.update(_norm_emoji(x) for x in json.load(f))
    except FileNotFoundError:
        pass
    except Exception as e:
        logging.warning("removed_emojis.json পড়া যায়নি: %s", e)


def save_removed_emojis():
    with open(REMOVED_EMOJI_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(REMOVED_EMOJI), f, ensure_ascii=False, indent=1)


# ---- টেক্সট: Markdown(**bold**, `code`) → HTML, তারপর ইমোজি → <tg-emoji> ----
_CODE_SPLIT = re.compile(r"(<pre>.*?</pre>|<code>.*?</code>)", re.S)


def md_to_html(text: str) -> str:
    parts = re.split(r"(```.*?```|`[^`\n]*`)", text, flags=re.S)
    out = []
    for p in parts:
        if len(p) >= 6 and p.startswith("```") and p.endswith("```"):
            out.append("<pre>" + html.escape(p[3:-3].strip("\n"), quote=False) + "</pre>")
        elif len(p) >= 2 and p.startswith("`") and p.endswith("`"):
            out.append("<code>" + html.escape(p[1:-1], quote=False) + "</code>")
        else:
            e = html.escape(p, quote=False)
            e = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", e, flags=re.S)
            out.append(e)
    return "".join(out)


def apply_premium_emoji(html_text: str) -> str:
    if not _EMOJI_RE:
        return html_text
    segs = _CODE_SPLIT.split(html_text)
    for i in range(0, len(segs), 2):          # code/pre এর ভেতরে কাস্টম ইমোজি চলে না
        segs[i] = _EMOJI_RE.sub(
            lambda m: f'<tg-emoji emoji-id="{PREMIUM_EMOJI[_norm_emoji(m.group(0))]}">{m.group(0)}</tg-emoji>',
            segs[i],
        )
    return "".join(segs)


# ---- বাটন ----
def _make_button(text, callback_data=None, url=None, style=None, icon_id=None):
    base = {"callback_data": callback_data} if callback_data is not None else {"url": url}
    extra = {}
    if style:
        extra["style"] = style                      # primary(নীল) / success(সবুজ) / danger(লাল)
    if icon_id:
        extra["icon_custom_emoji_id"] = icon_id
    if not extra:
        return InlineKeyboardButton(text, **base)
    try:
        return InlineKeyboardButton(text, **base, **extra)                 # নতুন PTB (22.7+)
    except TypeError:
        return InlineKeyboardButton(text, **base, api_kwargs=extra)       # পুরনো PTB


def btn(label: str, callback_data=None, style=None, url=None):
    """লেবেলের শুরুর ইমোজির Premium ভার্সন থাকলে সেটি বাটনের আইকন হয়, না থাকলে সাধারণ ইমোজি থাকে।"""
    m = _EMOJI_RE.match(label) if _EMOJI_RE else None
    if m:
        icon_id = PREMIUM_EMOJI.get(_norm_emoji(m.group(0)))
        text = label[m.end():].strip()
        if icon_id and text:
            _ICON_ORIG[(text, callback_data, url)] = label
            return _make_button(text, callback_data, url, style, icon_id)
    return _make_button(label, callback_data, url, style, None)


def strip_button_icons(markup):
    """Premium আইকন বাদ দিয়ে কিবোর্ড ফেরত দেয় (Telegram রিজেক্ট করলে fallback)। কিছু বদলাতে না হলে একই অবজেক্ট।"""
    rows = getattr(markup, "inline_keyboard", None)
    if not rows:
        return markup
    changed, new_rows = False, []
    for row in rows:
        new_row = []
        for b in row:
            api = dict(getattr(b, "api_kwargs", None) or {})
            icon = getattr(b, "icon_custom_emoji_id", None) or api.get("icon_custom_emoji_id")
            if icon:
                changed = True
                style = getattr(b, "style", None) or api.get("style")
                label = _ICON_ORIG.get((b.text, b.callback_data, b.url), b.text)
                new_row.append(_make_button(label, b.callback_data, b.url, style, None))
            else:
                new_row.append(b)
        new_rows.append(new_row)
    return InlineKeyboardMarkup(new_rows) if changed else markup


# ---- সব মেসেজ/ক্যাপশনে স্বয়ংক্রিয় Premium ইমোজি ----
class PremiumBot(ExtBot):
    """send_message / send_photo / edit_message_text এর টেক্সটে ইমোজিকে Premium ইমোজিতে বদলায়।
    Telegram রিজেক্ট করলে (যেমন ভুল ID) সাধারণ ইমোজি দিয়ে আবার পাঠায়, বট থামে না।"""

    @staticmethod
    def _premium_kwargs(kwargs, key):
        txt = kwargs.get(key)
        if not PREMIUM_EMOJI or not isinstance(txt, str):
            return None
        pm = kwargs.get("parse_mode")
        pm = getattr(pm, "value", pm)
        if pm not in (None, "Markdown"):          # MarkdownV2/HTML হলে হাত দেওয়া হয় না
            return None
        new = dict(kwargs)
        new[key] = apply_premium_emoji(md_to_html(txt))
        new["parse_mode"] = "HTML"
        return new

    async def _send(self, method, key, args, kwargs):
        premium_kw = self._premium_kwargs(kwargs, key)
        first = premium_kw if premium_kw is not None else kwargs
        try:
            return await method(*args, **first)
        except BadRequest as e:
            markup = kwargs.get("reply_markup")
            stripped = strip_button_icons(markup) if markup is not None else None
            if premium_kw is None and stripped is markup:
                raise
            logging.warning("Premium ইমোজি পাঠানো যায়নি (%s) — সাধারণ ইমোজি দিয়ে আবার পাঠানো হচ্ছে", e)
            plain = dict(kwargs)
            if markup is not None:
                plain["reply_markup"] = stripped
            ph = plain.get("photo")
            if hasattr(ph, "seek"):          # প্রথম চেষ্টায় পড়া শেষ হওয়া BytesIO আবার শুরু থেকে
                ph.seek(0)
            return await method(*args, **plain)

    async def send_message(self, *args, **kwargs):
        return await self._send(super().send_message, "text", args, kwargs)

    async def send_photo(self, *args, **kwargs):
        return await self._send(super().send_photo, "caption", args, kwargs)

    async def send_video(self, *args, **kwargs):
        return await self._send(super().send_video, "caption", args, kwargs)

    async def edit_message_text(self, *args, **kwargs):
        return await self._send(super().edit_message_text, "text", args, kwargs)


# ---- মালিকের কমান্ড: ইমোজি ID সংগ্রহ ----
def _is_owner(update: Update) -> bool:
    return bool(OWNER_ID) and update.effective_user is not None and update.effective_user.id == OWNER_ID


async def _owner_only(update: Update) -> bool:
    if _is_owner(update):
        return True
    await update.message.reply_text(
        "⛔ This command is for the bot owner only.\n"
        "Set your ID as OWNER_ID in the file (send /myid to get your ID), then restart the bot."
    )
    return False


async def cmd_myid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"Your Telegram ID: {update.effective_user.id}")


async def cmd_setemoji(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _owner_only(update):
        return
    context.user_data.pop("emoji_remove", None)
    context.user_data["emoji_capture"] = True
    await update.message.reply_text(
        "✨ Now send Premium emojis. You can send many at once (each replaces its normal emoji).\n"
        "Send /done when finished.\n\n"
        "➕ Add from a pack: /emojipack https://t.me/addemoji/PACK_NAME\n"
        "➖ Remove: /removeemoji  or  /removepack PACK_LINK\n"
        "📋 See what is set / missing: /emojilist"
    )


async def cmd_done(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _owner_only(update):
        return
    context.user_data.pop("emoji_capture", None)
    context.user_data.pop("emoji_remove", None)
    await update.message.reply_text(f"✅ Done. {len(PREMIUM_EMOJI)} Premium emojis are set. They will show in new messages and menus.")


async def capture_emoji(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if msg is None or not _is_owner(update):
        return

    # রিমুভ মোড: যে ইমোজি পাঠাবেন (সাধারণ বা Premium) সেটার Premium সেটিং মুছে যাবে
    if context.user_data.get("emoji_remove"):
        text = (msg.text or msg.caption or "")
        keys = _keys_in_text(text)
        st = msg.sticker
        if st is not None and st.emoji and _norm_emoji(st.emoji) in PREMIUM_EMOJI:
            keys.append(_norm_emoji(st.emoji))
        keys = list(dict.fromkeys(keys))
        if not keys:
            await msg.reply_text("ℹ️ No set emoji found in this message. Send the emoji you want to remove, or /done to finish.")
            return
        _remove_keys(keys)
        await msg.reply_text(f"🗑 Removed {len(keys)}: " + " ".join(keys) + f"\n({len(PREMIUM_EMOJI)} left) — send more, or /done when finished")
        return

    if not context.user_data.get("emoji_capture"):
        return

    found = {}
    st = msg.sticker
    if st is not None and getattr(st, "custom_emoji_id", None) and st.emoji:
        found[_norm_emoji(st.emoji)] = st.custom_emoji_id

    ents = {}
    try:
        if msg.text:
            ents.update(msg.parse_entities([MessageEntity.CUSTOM_EMOJI]))
        if msg.caption:
            ents.update(msg.parse_caption_entities([MessageEntity.CUSTOM_EMOJI]))
    except Exception as e:
        logging.warning("entity পড়া যায়নি: %s", e)
    for ent, txt in ents.items():
        if ent.custom_emoji_id and txt.strip():
            found[_norm_emoji(txt)] = ent.custom_emoji_id

    if not found:
        await msg.reply_text("ℹ️ No Premium emoji found in this message. Send Premium emojis, or /done to finish.")
        return

    PREMIUM_EMOJI.update(found)
    if REMOVED_EMOJI.intersection(found):          # আগে রিমুভ করা থাকলে আবার অ্যাড করায় ব্ল্যাকলিস্ট থেকে সরে যাবে
        REMOVED_EMOJI.difference_update(found)
        save_removed_emojis()
    save_premium_emojis()
    await msg.reply_text(f"✅ Saved {len(found)} emojis: " + " ".join(found) + f"\n(Total {len(PREMIUM_EMOJI)})")


async def add_pack_emojis(bot, pack_name: str, respect_removed: bool = False) -> int:
    """প্যাকের প্রতিটি কাস্টম ইমোজির সাথে যুক্ত সাধারণ ইমোজির জায়গায় সেটি বসায়। নতুন কয়টি যোগ হলো তা ফেরত দেয়।
    respect_removed=True (অটো-লোড) হলে মালিকের রিমুভ করা ইমোজি বাদ যায়; হাতে /emojipack দিলে সেগুলো আবার ফেরে।"""
    sset = await bot.get_sticker_set(pack_name)
    added = 0
    unblocked = False
    for st in sset.stickers:
        if getattr(st, "custom_emoji_id", None) and st.emoji:
            key = _norm_emoji(st.emoji)
            if key in REMOVED_EMOJI:
                if respect_removed:
                    continue
                REMOVED_EMOJI.discard(key)
                unblocked = True
            if key not in PREMIUM_EMOJI:
                PREMIUM_EMOJI[key] = st.custom_emoji_id
                added += 1
    if unblocked:
        save_removed_emojis()
    return added


def _keys_in_text(text: str):
    """টেক্সটে থাকা সেট-করা ইমোজিগুলো (সাধারণ বা Premium — দুটোই একই অক্ষর) খুঁজে দেয়।"""
    t = (text or "").replace(_FE0F, "")
    found = []
    for k in sorted(PREMIUM_EMOJI, key=len, reverse=True):
        if k in t:
            found.append(k)
            t = t.replace(k, "")
    return found


def _remove_keys(keys):
    """ইমোজিগুলো মুছে ফাইলে সেভ করে এবং ব্ল্যাকলিস্টে রাখে, যাতে রিস্টার্টে প্যাক থেকে আবার না আসে।"""
    for k in keys:
        PREMIUM_EMOJI.pop(k, None)
        REMOVED_EMOJI.add(k)
    save_premium_emojis()
    save_removed_emojis()


async def auto_load_emoji_packs(application):
    """বট চালুর সময় AUTO_EMOJI_PACKS লোড করে।"""
    changed = False
    for name in AUTO_EMOJI_PACKS:
        try:
            n = await add_pack_emojis(application.bot, name, respect_removed=True)
            changed = changed or n > 0
            print(f"Premium প্যাক '{name}': নতুন {n}টি ইমোজি যোগ হয়েছে")
        except Exception as e:
            logging.warning("ইমোজি প্যাক '%s' লোড করা যায়নি: %s", name, e)
    if changed:
        save_premium_emojis()
    print(f"মোট Premium ইমোজি সেট আছে: {len(PREMIUM_EMOJI)}টি")


async def cmd_emojipack(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _owner_only(update):
        return
    name = (context.args[0] if context.args else "").strip().rstrip("/").split("/")[-1]
    if not name:
        await update.message.reply_text("Usage: /emojipack https://t.me/addemoji/PACK_NAME")
        return
    try:
        added = await add_pack_emojis(context.bot, name)
    except Exception as e:
        await update.message.reply_text(STB_API_ERROR)
        return
    save_premium_emojis()
    await update.message.reply_text(f"✅ Added {added} new emojis from the pack. Total {len(PREMIUM_EMOJI)}.\nSee what is missing: /emojilist")


async def cmd_removeemoji(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/removeemoji 🤖 🔥  → সরাসরি রিমুভ।   শুধু /removeemoji → রিমুভ মোড (একটার পর একটা পাঠান, শেষে /done)।"""
    if not await _owner_only(update):
        return
    args_text = " ".join(context.args or [])
    if args_text.strip():
        keys = _keys_in_text(args_text)
        if not keys:
            await update.message.reply_text("ℹ️ These emojis are not set. See what is set: /emojilist")
            return
        _remove_keys(keys)
        await update.message.reply_text(f"🗑 Removed {len(keys)}: " + " ".join(keys) + f"\n({len(PREMIUM_EMOJI)} left)")
        return
    context.user_data.pop("emoji_capture", None)
    context.user_data["emoji_remove"] = True
    await update.message.reply_text(
        "🗑 Remove mode on. Send the emoji whose Premium version you want to remove (normal or Premium, many at once is fine).\n"
        "Send /done when finished.\n\n"
        "Remove a whole pack: /removepack https://t.me/addemoji/PACK_NAME\n"
        "Remove all: /clearemoji"
    )


async def cmd_removepack(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _owner_only(update):
        return
    name = (context.args[0] if context.args else "").strip().rstrip("/").split("/")[-1]
    if not name:
        await update.message.reply_text("Usage: /removepack https://t.me/addemoji/PACK_NAME")
        return
    try:
        sset = await context.bot.get_sticker_set(name)
    except Exception as e:
        await update.message.reply_text(STB_API_ERROR)
        return
    pack_ids = {}
    for st in sset.stickers:
        if getattr(st, "custom_emoji_id", None) and st.emoji:
            pack_ids[_norm_emoji(st.emoji)] = st.custom_emoji_id
    # শুধু সেই ইমোজিই মোছা হবে যেগুলোর বর্তমান সেটিং এই প্যাকেরই (অন্য প্যাক/হাতে সেট করাগুলো থাকবে)
    keys = [k for k, v in pack_ids.items() if PREMIUM_EMOJI.get(k) == v]
    if not keys:
        await update.message.reply_text("ℹ️ No emoji from this pack is currently set.")
        return
    _remove_keys(keys)
    await update.message.reply_text(f"🗑 Removed {len(keys)} emojis from the pack. {len(PREMIUM_EMOJI)} left.\nTo add again: /emojipack https://t.me/addemoji/{name}")


def _emojis_used_in_bot():
    try:
        with open(os.path.abspath(__file__), encoding="utf-8") as f:
            code = f.read()
    except Exception:
        return []
    seen = []
    for m in _EMOJI_FIND.finditer(code):
        k = _norm_emoji(m.group(0))
        if k and k not in seen:
            seen.append(k)
    return seen


async def cmd_emojilist(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _owner_only(update):
        return
    used = _emojis_used_in_bot()
    missing = [e for e in used if e not in PREMIUM_EMOJI]
    text = f"📋 Emojis used in the bot: {len(used)} | Premium set: {len(used) - len(missing)}"
    if PREMIUM_EMOJI:
        text += f"\n\n✅ Currently set ({len(PREMIUM_EMOJI)}):\n" + " ".join(PREMIUM_EMOJI)
        text += "\n\n➖ To remove: /removeemoji"
    if missing:
        text += "\n\n❌ No Premium version yet for:\n" + " ".join(missing) + "\n\nSend their Premium versions with /setemoji."
    else:
        text += "\n\n🎉 All emojis have a Premium version set."
    await update.message.reply_text(text)


async def cmd_clearemoji(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _owner_only(update):
        return
    REMOVED_EMOJI.update(PREMIUM_EMOJI)            # রিস্টার্টে প্যাক থেকে আবার ফিরে না আসার জন্য
    PREMIUM_EMOJI.clear()
    save_premium_emojis()
    save_removed_emojis()
    await update.message.reply_text("🗑 All Premium emojis removed. The bot will now show normal emojis.")


def bn_to_en(text: str) -> str:
    """বাংলা সংখ্যা (১২৩) → ইংরেজি সংখ্যা (123)।"""
    return (text or "").translate(str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789"))


def bd_now() -> datetime:
    """বাংলাদেশ সময় (UTC+6), সার্ভারের লোকাল টাইম যাই হোক।"""
    return (datetime.now(timezone.utc) + timedelta(hours=6)).replace(tzinfo=None)


def fmt_tz(tz_minutes: int) -> str:
    sign = "+" if tz_minutes >= 0 else "-"
    h, m = divmod(abs(tz_minutes), 60)
    return f"UTC{sign}{h}:{m:02d}"


def parse_tz_offset(text: str):
    """'+6', '-3', 'UTC+5:30', '06:00' → মিনিট (int)। না বুঝলে None।"""
    s = bn_to_en(text).strip().upper().replace("UTC", "").replace("GMT", "").replace(" ", "")
    m = re.fullmatch(r"([+-]?)(\d{1,2})(?::?(\d{2}))?", s)
    if not m:
        return None
    hours = int(m.group(2))
    minutes = int(m.group(3) or 0)
    if hours > 14 or minutes > 59:
        return None
    total = hours * 60 + minutes
    return -total if m.group(1) == "-" else total


def parse_user_date(text: str):
    s = bn_to_en(text).strip()
    for fmt in ("%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


_TIME_FORMATS = [
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%d.%m.%Y %H:%M:%S",
    "%d.%m.%Y %H:%M",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%H:%M:%S",
    "%H:%M",
]


def candle_utc_datetime(raw_time):
    """ক্যান্ডেলের OPEN time → timezone-aware UTC datetime (না বুঝলে None)।"""
    if raw_time is None:
        return None
    s = str(raw_time).strip()
    dt_utc = None

    if isinstance(raw_time, (int, float)) or re.fullmatch(r"\d+(\.\d+)?", s):
        ts = float(s)
        if ts > 1e12:
            ts /= 1000.0
        dt_utc = datetime.fromtimestamp(ts, tz=timezone.utc)  # timestamp সবসময় UTC
    else:
        for fmt in _TIME_FORMATS:
            try:
                parsed = datetime.strptime(s, fmt)
            except ValueError:
                continue
            if fmt in ("%H:%M:%S", "%H:%M"):
                now_api = datetime.now(timezone.utc) + timedelta(hours=API_UTC_OFFSET_HOURS)
                parsed = now_api.replace(
                    hour=parsed.hour, minute=parsed.minute, second=parsed.second,
                    microsecond=0, tzinfo=None,
                )
            dt_utc = parsed.replace(tzinfo=timezone.utc) - timedelta(hours=API_UTC_OFFSET_HOURS)
            break

    if dt_utc is None:
        return None
    if not API_CANDLE_TIME_IS_OPEN:
        dt_utc -= timedelta(minutes=1)
    return dt_utc


def candle_local_datetime(raw_time, tz_minutes: int = 360):
    """ক্যান্ডেলের সময় নির্দিষ্ট টাইম জোনে (naive datetime)। ডিফল্ট UTC+6।"""
    dt = candle_utc_datetime(raw_time)
    if dt is None:
        return None
    return (dt + timedelta(minutes=tz_minutes)).replace(tzinfo=None)


def parse_candle_timestamp(raw_time):
    """পুরনো কোডের জন্য: বাংলাদেশ সময় (UTC+6)।"""
    return candle_local_datetime(raw_time, 360)


def normalize_candle_order(raw_data: list) -> list:
    """API ডাটা পুরনো থেকে নতুন (chronological) ক্রমে সাজায়।"""
    if not raw_data or len(raw_data) < 2:
        return list(raw_data or [])
    t_first = parse_candle_timestamp(raw_data[0].get("time"))
    t_last = parse_candle_timestamp(raw_data[-1].get("time"))
    if t_first and t_last:
        if t_first > t_last:
            return list(reversed(raw_data))
        return list(raw_data)
    return list(reversed(raw_data))


def candle_result(candle: dict, direction: str):
    """True = জিত, False = হার, None = টাই (open == close)।"""
    try:
        o = float(candle["open"])
        c = float(candle["close"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("bad candle data")
    if c == o:
        return None
    is_call = direction.strip().upper() in ("CALL", "BUY", "UP")
    return (c > o) if is_call else (c < o)


def build_candle_map(candles: list) -> dict:
    """{মিনিট-ইনডেক্স (epoch//60): (list index, candle)}"""
    cmap = {}
    for i, c in enumerate(candles):
        dt = candle_utc_datetime(c.get("time"))
        if dt is None:
            continue
        cmap[int(dt.timestamp()) // 60] = (i, c)
    return cmap


def evaluate_signal(cmap: dict, first_min, base_min: int, direction: str, mtg_steps: int, now_min: int):
    """
    return (status, step, attempted_minutes)
    status: win | loss | tie | pending | gap | old
    """
    if first_min is not None and base_min < first_min:
        return "old", None, []

    attempted = []
    for step in range(mtg_steps + 1):
        m = base_min + step
        if m >= now_min:                 # ক্যান্ডেল এখনো শেষ হয়নি
            return "pending", None, attempted
        entry = cmap.get(m)
        if entry is None:                # API ডাটায় এই ক্যান্ডেল নেই
            return "gap", None, attempted
        attempted.append(m)
        try:
            res = candle_result(entry[1], direction)
        except ValueError:
            return "gap", None, attempted
        if res is True:
            return "win", step, attempted
        if res is None and not DOJI_IS_LOSS:
            return "tie", step, attempted
    return "loss", None, attempted


def _norm_candle(c):
    """ব্রোকার API-র বিকল্প ফিল্ড নাম (o/h/l/c/t) → open/high/low/close/time।"""
    if isinstance(c, dict):
        for a, b in (("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"),
                     ("t", "time"), ("timestamp", "time"), ("epoch", "time")):
            if a in c and b not in c:
                c[b] = c[a]
    return c


def fetch_candles_by_date(pair_code: str, dates, broker: str):
    """Pro API (date=YYYY-MM-DD) থেকে নির্দিষ্ট UTC তারিখগুলোর M1 ক্যান্ডেল জোড়া লাগিয়ে আনে।"""
    url = get_broker(broker).get("pro")
    if not url:
        raise ValueError("no pro api")
    out = {}
    for d in dates:
        r = chart_get(url, {"timeframe": "M1", "pair": normalize_api_pair(pair_code),
                            "date": d}, timeout=30)
        r.raise_for_status()
        p = r.json()
        data = (p.get("data") or p.get("candles")) if isinstance(p, dict) else p
        for c in data or []:
            c = _norm_candle(c)
            dt = candle_utc_datetime(c.get("time"))
            if dt:
                out[int(dt.timestamp())] = c
    if not out:
        raise ValueError("empty pro data")
    return normalize_candle_order([out[k] for k in sorted(out)])


def checker_candles(pair_code: str, sigs, count: int, mtg: int, broker: str):
    """আজকের আগের তারিখ হলে Pro API (তারিখ অনুযায়ী), না পেলে/আজকের হলে count API।"""
    first = min(x["base_min"] for x in sigs)
    last = max(x["base_min"] for x in sigs) + mtg + 1
    today_utc = datetime.now(timezone.utc).date()
    d0 = datetime.fromtimestamp(first * 60, tz=timezone.utc).date()
    d1 = datetime.fromtimestamp(last * 60, tz=timezone.utc).date()
    if get_broker(broker).get("pro") and d0 < today_utc:
        dates = [(d0 + timedelta(days=i)).isoformat() for i in range((d1 - d0).days + 1)]
        try:
            return fetch_candles_by_date(pair_code, dates, broker)
        except Exception as e:
            logging.warning("pro API ব্যর্থ (%s) — count API দিয়ে চেষ্টা", e)
    return fetch_candles_for_checker(pair_code, count, broker)


def fetch_candles_for_checker(pair_code: str, count: int, broker: str = DEFAULT_BROKER):
    counts = [count] + [c for c in (5000, 2000, 1000) if c < count]
    last_err = None
    for c in counts:
        try:
            return fetch_candles_from_api(pair_code, "M1", c, broker)
        except Exception as e:  # বড় count না নিলে ছোট count দিয়ে আবার চেষ্টা
            last_err = e
    raise last_err


# =====================================================================
#  API KEY POOL: একাধিক key একসাথে (প্রতি key মিনিটে ৩০ রিকুয়েস্ট)
# =====================================================================
KEY_LIMIT_PER_MIN = 30      # প্রতি key-তে মিনিটে সর্বোচ্চ রিকুয়েস্ট
KEY_LIFETIME = 24 * 3600    # বটে যোগ করার পর key-র মেয়াদ (সেকেন্ড)
KEY_MAX_WAIT = 25           # সব key ভর্তি থাকলে সর্বোচ্চ অপেক্ষা (সেকেন্ড)
# YOUR BOT গুলোও এই একই ফাইল ব্যবহার করে, তাই লিমিট সবার মিলিয়ে গোনা হয়
KEY_POOL_FILE = os.getenv("KEY_POOL_FILE") or os.path.join(
    os.getenv("DATA_DIR") or _BASE_DIR, "api_keys.json")
_pool_lock = threading.Lock()
_ENV_KEY = CHART_API_KEY    # বটে আগে থেকে সেট করা key


def _old_key():
    """পুল চালুর আগের key (api_key.json বা কোডের key); এর কোনো মেয়াদ নেই।"""
    try:
        with open(API_KEY_FILE, encoding="utf-8") as f:
            return json.load(f).get("key") or _ENV_KEY
    except (OSError, ValueError):
        return _ENV_KEY


def _expired(k, now):
    return not k.get("permanent") and now - k["added"] >= KEY_LIFETIME


@contextlib.contextmanager
def _pool_state():
    """ফাইল লক করে key-র তালিকা পড়ে, কাজ শেষে সেভ করে।"""
    with _pool_lock, open(KEY_POOL_FILE + ".lock", "w") as lock:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(KEY_POOL_FILE, encoding="utf-8") as f:
                keys = json.load(f)
        except FileNotFoundError:
            keys = [_new_key(CHART_API_KEY)] if CHART_API_KEY else []
        if not IS_CLONE:
            old = _old_key()
            for k in keys:
                if k["key"] == old and not k.get("manual"):
                    k["permanent"] = True
        yield keys
        with open(KEY_POOL_FILE + ".tmp", "w", encoding="utf-8") as f:
            json.dump(keys, f)
        os.replace(KEY_POOL_FILE + ".tmp", KEY_POOL_FILE)


def _new_key(key):
    return {"key": key, "added": time.time(), "hits": [], "blocked": 0}


def pool_add(key):
    """নতুন key যোগ (আগে থাকলে মেয়াদ রিসেট)। মেয়াদ শেষ key মুছে যায়।"""
    with _pool_state() as keys:
        now = time.time()
        old = next((k for k in keys if k["key"] == key), None)
        if old and old.get("permanent"):
            return                              # আগের key যেমন আছে তেমনই থাকবে
        keys[:] = [k for k in keys if k["key"] != key and not _expired(k, now)]
        item = _new_key(key)
        item["manual"] = True
        if old:
            item["hits"] = old["hits"]
        keys.append(item)


def pool_remove(number):
    with _pool_state() as keys:
        if 1 <= number <= len(keys):
            keys.pop(number - 1)
            return True
        return False


def pool_status():
    with _pool_state() as keys:
        now = time.time()
        rows = []
        for i, k in enumerate(keys, 1):
            left = KEY_LIFETIME - (now - k["added"])
            used = sum(1 for t in k["hits"] if now - t < 60)
            if _expired(k, now):
                state = "⌛ expired"
            elif k["blocked"] > now:
                state = "⛔ paused"
            elif k.get("permanent"):
                state = "✅ active"
            else:
                state = f"✅ {int(left // 3600)}h {int(left % 3600 // 60)}m left"
            rows.append(f"{i}. {_mask_key(k['key'])} | {used}/{KEY_LIMIT_PER_MIN} | {state}")
    return "\n".join(rows) or "No keys. Use /setkey KEY"


def _take_key(skip, url):
    """সবচেয়ে ফাঁকা সচল key নেয়। (key, 0) অথবা (None, কত সেকেন্ড অপেক্ষা)।"""
    with _pool_state() as keys:
        now = time.time()
        alive = [k for k in keys if k["key"] not in skip
                 and not _expired(k, now) and k["blocked"] <= now
                 and k.get("bad", {}).get(url, 0) <= now]
        if not alive:
            return None, None
        for k in alive:
            k["hits"] = [t for t in k["hits"] if now - t < 60]
        best = min(alive, key=lambda k: len(k["hits"]))
        if len(best["hits"]) < KEY_LIMIT_PER_MIN:
            best["hits"].append(now)
            return best["key"], 0
        return None, min(k["hits"][0] for k in alive) + 60 - now


def _block_key(key, seconds, url=None):
    with _pool_state() as keys:
        for k in keys:
            if k["key"] == key:
                if url:
                    k.setdefault("bad", {})[url] = time.time() + seconds
                else:
                    k["blocked"] = time.time() + seconds


def chart_get(url, params, timeout=15):
    """key ঘুরিয়ে ঘুরিয়ে API কল; কোনো key সমস্যা করলে পরেরটা দিয়ে চেষ্টা।"""
    tried, waited, reason = set(), 0.0, "limit/expired"
    while True:
        key, wait = _take_key(tried, url)
        if key is None:
            if wait is None or waited + wait > KEY_MAX_WAIT:
                raise ValueError(f"no API key available: {reason}")
            time.sleep(wait + 0.1)
            waited += wait + 0.1
            continue
        try:
            r = requests.get(url, params={**params, "key": key}, timeout=timeout)
        except requests.RequestException as e:    # error লেখায় key ফাঁস না হয়
            raise ValueError(f"API connection error: {type(e).__name__}") from None
        try:
            body = r.json()
        except ValueError:
            body = None
        err = ""
        if isinstance(body, dict) and body.get("success") is False:
            err = f"{body.get('error') or ''} {body.get('message') or ''}".lower()
        if r.status_code == 429 or re.search(r"rate.?limit|too many|limit (exceeded|reached)", err):
            _block_key(key, 60)
        elif r.status_code in (401, 403) or re.search(r"expired|unauthori|(invalid|wrong).{0,10}key", err):
            _block_key(key, 600, url)
            reason = (err or f"HTTP {r.status_code}").replace(key, "***")[:100]
        else:
            if r.status_code >= 400:    # URL-এ key থাকে, তাই error-এ URL রাখা হয় না
                raise ValueError(f"API HTTP {r.status_code}")
            return r
        tried.add(key)


# --- API থেকে ক্যান্ডেল ডাটা আনা ---
def fetch_candles_from_api(pair_code: str, timeframe: str = "M1", count: int = 150, broker: str = DEFAULT_BROKER):
    api_pair = normalize_api_pair(pair_code)
    params = {
        "timeframe": timeframe,
        "pair": api_pair,
        "count": count,
    }
    resp = chart_get(get_broker(broker)["candles"], params)
    resp.raise_for_status()
    payload = resp.json()
    if isinstance(payload, dict):
        data = payload.get("data") or payload.get("candles")
        if payload.get("success") is False or not data:
            raise ValueError(payload.get("error") or f"API error code: {payload.get('code')}")
    else:
        data = payload
    if not data:
        raise ValueError("empty candle data")
    return normalize_candle_order([_norm_candle(x) for x in data])


# --- ক্যান্ডেল ডাটা থেকে সিগন্যাল বিশ্লেষণ ---
# --- নতুন স্ট্র্যাটেজি: EMA7 / EMA21 / Support Zone / Resistance Zone / Rejection ---
# ৫টির মধ্যে একই দিকে কমপক্ষে MIN_MATCH টি মিললে সিগন্যাল। সব সম্ভাব্য ফ্যাক্টর (৪টি) মিললে FULL MATCH।
# (Support ও Resistance একসাথে একই দিকে হয় না, তাই একটি দিকের সর্বোচ্চ ফ্যাক্টর ৪টি: EMA7, EMA21, Zone, Rejection)
MIN_MATCH = 2
MAX_FACTORS = 4
ZONE_LOOKBACK = 80       # জোন খুঁজতে কয়টি ক্যান্ডেল দেখা হবে
ZONE_TOL_ATR = 0.6       # জোনের পুরুত্ব = ATR(14) এর এই গুণ
REJ_WICK_RATIO = 0.5     # উইক ক্যান্ডেল রেঞ্জের কমপক্ষে এতটা হলে Rejection


def _ema_series(vals, n):
    k = 2 / (n + 1)
    out = [vals[0]]
    for v in vals[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def _cluster_levels(points, tol):
    """কাছাকাছি পিভট পয়েন্ট জোড়া লাগিয়ে জোন লেভেল; কমপক্ষে ২ বার ছুঁয়েছে এমন লেভেল রাখা হয়।"""
    groups = []
    for p in sorted(points):
        if groups and p - groups[-1][-1] <= tol:
            groups[-1].append(p)
        else:
            groups.append([p])
    return [sum(g) / len(g) for g in groups if len(g) >= 2]


def analyze_strategy(candles: list):
    """return {'direction': 'CALL'/'PUT'/None, 'matched': [...], 'call': [...], 'put': [...], 'strong': bool}"""
    res = {"direction": None, "matched": [], "call": [], "put": [], "strong": False}
    rows = []
    for c in candles:
        try:
            rows.append((float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"])))
        except (KeyError, TypeError, ValueError):
            continue
    if len(rows) < 30:
        return res
    opens = [r[0] for r in rows]
    highs = [r[1] for r in rows]
    lows = [r[2] for r in rows]
    closes = [r[3] for r in rows]
    o, h, l, c = rows[-1]

    votes = {}

    # 1) EMA 7 : দাম EMA7-এর উপরে/নিচে এবং EMA7 ঢাল একদিকে
    e7 = _ema_series(closes, 7)
    e21 = _ema_series(closes, 21)
    if c > e7[-1] and e7[-1] > e7[-2]:
        votes["EMA7"] = "CALL"
    elif c < e7[-1] and e7[-1] < e7[-2]:
        votes["EMA7"] = "PUT"

    # 2) EMA 21 : দাম EMA21-এর উপরে/নিচে এবং EMA7 ও EMA21 সেই দিকে সাজানো
    if c > e21[-1] and e7[-1] > e21[-1]:
        votes["EMA21"] = "CALL"
    elif c < e21[-1] and e7[-1] < e21[-1]:
        votes["EMA21"] = "PUT"

    # 3/4) Support / Resistance Zone (সুইং পিভট ক্লাস্টার)
    rng14 = [hh - ll for hh, ll in zip(highs[-15:-1], lows[-15:-1])]
    atr = (sum(rng14) / len(rng14)) if rng14 else 0
    tol = max(atr * ZONE_TOL_ATR, 1e-9)
    base_h = highs[-ZONE_LOOKBACK - 1:-1]
    base_l = lows[-ZONE_LOOKBACK - 1:-1]
    k = 2
    res_pts = [base_h[i] for i in range(k, len(base_h) - k) if base_h[i] == max(base_h[i - k:i + k + 1])]
    sup_pts = [base_l[i] for i in range(k, len(base_l) - k) if base_l[i] == min(base_l[i - k:i + k + 1])]
    sup_levels = _cluster_levels(sup_pts, tol)
    res_levels = _cluster_levels(res_pts, tol)
    at_sup = any(l <= lv + tol and l >= lv - tol and c >= lv - tol for lv in sup_levels)
    at_res = any(h >= lv - tol and h <= lv + tol and c <= lv + tol for lv in res_levels)
    if at_sup and not at_res:
        votes["Support"] = "CALL"
    elif at_res and not at_sup:
        votes["Resistance"] = "PUT"

    # 5) Rejection : লম্বা উইক (দাম ঠেলে ফেরত এসেছে)
    full = h - l
    if full > 0:
        body = abs(c - o)
        lower = min(o, c) - l
        upper = h - max(o, c)
        if lower >= full * REJ_WICK_RATIO and lower >= 2 * body and lower > upper:
            votes["Rejection"] = "CALL"
        elif upper >= full * REJ_WICK_RATIO and upper >= 2 * body and upper > lower:
            votes["Rejection"] = "PUT"

    res["call"] = [n for n, d in votes.items() if d == "CALL"]
    res["put"] = [n for n, d in votes.items() if d == "PUT"]
    if len(res["call"]) >= MIN_MATCH and len(res["call"]) > len(res["put"]):
        res["direction"], res["matched"] = "CALL", res["call"]
    elif len(res["put"]) >= MIN_MATCH and len(res["put"]) > len(res["call"]):
        res["direction"], res["matched"] = "PUT", res["put"]
    res["strong"] = res["direction"] is not None and len(res["matched"]) >= MAX_FACTORS
    return res


def strategy_overlays(candles: list):
    """চার্টে আঁকার জন্য স্ট্র্যাটেজির উপাদান: EMA7, EMA21, Support/Resistance জোন, Rejection।"""
    out = {"e7": [], "e21": [], "sup": [], "res": [], "tol": 0.0, "rej": None}
    rows = []
    for c in candles:
        try:
            rows.append((float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"])))
        except (KeyError, TypeError, ValueError):
            rows.append(None)
    good = [r for r in rows if r]
    if len(good) < 8 or len(good) != len(rows):
        return out
    closes = [r[3] for r in rows]
    highs = [r[1] for r in rows]
    lows = [r[2] for r in rows]
    out["e7"] = _ema_series(closes, 7)
    out["e21"] = _ema_series(closes, 21)
    rng14 = [hh - ll for hh, ll in zip(highs[-15:-1], lows[-15:-1])]
    atr = (sum(rng14) / len(rng14)) if rng14 else 0
    tol = max(atr * ZONE_TOL_ATR, 1e-9)
    out["tol"] = tol
    base_h = highs[-ZONE_LOOKBACK - 1:-1]
    base_l = lows[-ZONE_LOOKBACK - 1:-1]
    k = 2
    if len(base_h) > 2 * k + 1:
        res_pts = [base_h[i] for i in range(k, len(base_h) - k) if base_h[i] == max(base_h[i - k:i + k + 1])]
        sup_pts = [base_l[i] for i in range(k, len(base_l) - k) if base_l[i] == min(base_l[i - k:i + k + 1])]
        out["sup"] = _cluster_levels(sup_pts, tol)
        out["res"] = _cluster_levels(res_pts, tol)
    o, h, l, c = rows[-1]
    full = h - l
    if full > 0:
        body = abs(c - o)
        lower = min(o, c) - l
        upper = h - max(o, c)
        if lower >= full * REJ_WICK_RATIO and lower >= 2 * body and lower > upper:
            out["rej"] = "CALL"
        elif upper >= full * REJ_WICK_RATIO and upper >= 2 * body and upper > lower:
            out["rej"] = "PUT"
    return out


def analyze_signal_from_candles(candles: list):
    """return (direction, info, call_votes, put_votes). direction = None হলে সিগন্যাল নেই।"""
    r = analyze_strategy(candles)
    if r["direction"] is None:
        return None, "—", len(r["call"]), len(r["put"])
    direction = "CALL 🟢" if r["direction"] == "CALL" else "PUT 🔴"
    info = "STB SETUP 2.0"
    return direction, info, len(r["call"]), len(r["put"])


async def _no_signal(context, chat_id, wait_msg, pair):
    try:
        await wait_msg.delete()
    except Exception:
        pass
    await context.bot.send_message(
        chat_id=chat_id,
        text=(f"⏸ **NO SIGNAL — `{pair}`**\n\n"
              "Please try again in a moment or choose another pair."),
        parse_mode=constants.ParseMode.MARKDOWN,
    )


# --- ক্যান্ডেল ডাটা থেকে চার্ট (স্ক্রিনশট) জেনারেট ---
CHART_WATERMARK = os.getenv("WATERMARK") or "STB OWNER"


def _chart_clean_title(text: str) -> str:
    """চার্টের ফন্টে যে ইমোজি দেখায় না (▯ হয়) সেগুলো সরিয়ে ▲/▼ বসায়।"""
    text = text.replace("🟢", "▲").replace("🔴", "▼")
    return re.sub(r"[\U00010000-\U0010FFFF\u2600-\u27BF\ufe0f]", "", text).strip()


_FONT_CACHE = {}

def _chart_font(size: int, bold: bool = False):
    key = (size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    names = (["Orbitron-Bold.ttf", "Rajdhani-Bold.ttf", "Poppins-Bold.ttf", "Inter-Bold.ttf", "Roboto-Bold.ttf",
              "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "arialbd.ttf"] if bold else
             ["Rajdhani-Medium.ttf", "Poppins-Medium.ttf", "Poppins-Regular.ttf", "Inter-Regular.ttf",
              "Roboto-Regular.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf", "arial.ttf"])
    font = None
    for nm in names:
        try:
            font = ImageFont.truetype(nm, size); break
        except Exception:
            continue
    if font is None:
        try: font = ImageFont.load_default(size=size)
        except TypeError: font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def generate_chart_image(candles: list, pair_label: str, title_suffix: str, highlight_idx=None,
                         tz_minutes: int = 360, confidence=None, entry_time=None) -> io.BytesIO:
    """CYBER-HUD থিম: ঘোস্ট ক্যান্ডেল + রাডার রিং + ক্রসহেয়ার + কনফিডেন্স গেজ। আউটপুট 1920x1080।"""
    plot_candles = candles[-28:] if len(candles) > 28 else candles
    offset = max(0, len(candles) - len(plot_candles))
    ov = strategy_overlays(candles)
    if highlight_idx is None: hl = set()
    elif isinstance(highlight_idx, (list, set, tuple)): hl = set(highlight_idx)
    else: hl = {highlight_idx}

    W, H, S = 1280, 720, 2
    OUT = (1920, 1080)
    k = lambda v: int(round(v * S))

    CYAN, AMBER, VIOLET = (0, 229, 255), (255, 176, 32), (150, 100, 255)
    GREEN, RED = (24, 255, 160), (255, 60, 100)
    TXT, MUTED = (222, 232, 250), (110, 128, 165)

    # ---------- সিগন্যালের ধরন ----------
    raw = title_suffix or ""
    is_loss = raw.upper().startswith("LOSS")
    if is_loss:
        m = re.search(r"\((.*?)\)", raw)
        inner = m.group(1) if m else raw
        dm = re.search(r"\b(CALL|PUT|BUY|SELL|UP|DOWN)\b", inner, re.I)
        direction = dm.group(1).upper() if dm else ""
        badge_label, badge_main = "LOSS CANDLE", (direction or "LOSS")
        _tm = re.search(r"\d{1,2}:\d{2}", inner)
        if _tm and not entry_time:
            entry_time = _tm.group(0)
    else:
        clean = re.sub(r"[\U00010000-\U0010FFFF\u2600-\u27BF\ufe0f▲▼]", "", raw).strip()
        clean = re.sub(r"(?i)^signal\s*:?\s*", "", clean).strip()
        dm = re.search(r"\b(CALL|PUT|BUY|SELL|UP|DOWN)\b", clean, re.I)
        direction = dm.group(1).upper() if dm else ""
        badge_label, badge_main = "AI SIGNAL", (direction or clean or "SIGNAL")
    is_up = direction in ("CALL", "BUY", "UP")
    is_down = direction in ("PUT", "SELL", "DOWN")
    ACC = RED if is_loss else (GREEN if is_up else (RED if is_down else AMBER))

    conf_val = None
    if confidence is not None:
        mm = re.search(r"(\d+(?:\.\d+)?)", str(confidence))
        if mm:
            conf_val = max(0.0, min(100.0, float(mm.group(1))))

    def layer():
        return Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))

    def merge(base, lay):
        return Image.alpha_composite(base, lay)

    def dashed(dr, p0, p1, dash, gap, fill, width):
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        dist = math.hypot(dx, dy)
        if dist == 0: return
        ux, uy = dx / dist, dy / dist
        pos = 0.0
        while pos < dist:
            e = min(dist, pos + dash)
            dr.line([(p0[0] + ux * pos, p0[1] + uy * pos), (p0[0] + ux * e, p0[1] + uy * e)], fill=fill, width=width)
            pos += dash + gap

    def hexagon(cx, cy, r):
        return [(cx + r * math.cos(math.radians(60 * i - 30)), cy + r * math.sin(math.radians(60 * i - 30))) for i in range(6)]

    # ---------- ব্যাকগ্রাউন্ড ----------
    BG_A, BG_B = (6, 12, 26), (2, 4, 11)
    strip = Image.new("RGB", (1, 256))
    strip.putdata([tuple(int(BG_A[i] + (BG_B[i] - BG_A[i]) * y / 255) for i in range(3)) for y in range(256)])
    img = strip.resize((W * S, H * S), Image.BILINEAR).convert("RGBA")

    gw, gh = W // 4, H // 4
    glow = Image.new("RGBA", (gw, gh), (0, 0, 0, 0))
    gg = ImageDraw.Draw(glow)
    gg.ellipse([-gw * 0.2, gh * 0.55, gw * 0.5, gh * 1.45], fill=CYAN + (85,))
    gg.ellipse([gw * 0.50, gh * 0.15, gw * 0.98, gh * 0.95], fill=ACC + (46,))
    gg.ellipse([gw * 0.7, -gh * 0.4, gw * 1.2, gh * 0.3], fill=VIOLET + (70,))
    glow = glow.filter(ImageFilter.GaussianBlur(24)).resize(img.size, Image.BICUBIC)
    img = merge(img, glow); del glow

    # হেক্স গ্রিড
    hx = layer(); hd_ = ImageDraw.Draw(hx)
    r_h = k(24)
    dx_, dy_ = r_h * math.sqrt(3), r_h * 1.5
    row = 0; yy = 0
    while yy < H * S + r_h:
        xx = (dx_ / 2) if row % 2 else 0
        while xx < W * S + r_h:
            hd_.polygon(hexagon(xx, yy, r_h), outline=(120, 170, 255, 13))
            xx += dx_
        yy += dy_; row += 1
    img = merge(img, hx); del hx

    # ---------- জ্যামিতি ----------
    L, R_, RF = int(W * 0.050), int(W * 0.640), int(W * 0.775)
    T, B = int(H * 0.300), int(H * 0.855)
    n = len(plot_candles)
    lo = min(float(c["low"]) for c in plot_candles)
    hi = max(float(c["high"]) for c in plot_candles)
    pad = (hi - lo) * 0.20 or 1e-6
    ymin, ymax = lo - pad, hi + pad
    px = lambda i: (L + (i + 0.5) / n * (R_ - L)) * S
    py = lambda v: (B - (v - ymin) / (ymax - ymin) * (B - T)) * S
    step_x = (R_ - L) / n * S
    f_ax = _chart_font(k(12))

    # প্লট ফ্রেম (গ্লাস)
    pl = layer(); pd = ImageDraw.Draw(pl)
    pd.rounded_rectangle([k(L - 12), k(T - 22), k(RF + 62), k(B + 38)], radius=k(10), fill=(3, 8, 22, 150),
                         outline=(255, 255, 255, 22), width=k(1))
    # ভবিষ্যৎ জোনের আলাদা প্যানেল
    pd.rectangle([k(R_) + step_x / 2, k(T - 22), k(RF), k(B + 38)], fill=ACC + (7,))
    img = merge(img, pl); del pl

    # ওয়াটারমার্ক
    def stamp(lay, text, cx, cy, size, color, alpha, angle):
        f = _chart_font(k(size), True)
        bb = ImageDraw.Draw(lay).textbbox((0, 0), text, font=f)
        t = Image.new("RGBA", (bb[2] - bb[0] + k(20), bb[3] - bb[1] + k(20)), (0, 0, 0, 0))
        ImageDraw.Draw(t).text((k(10) - bb[0], k(10) - bb[1]), text, font=f, fill=color + (int(255 * alpha),))
        t = t.rotate(angle, expand=True, resample=Image.BICUBIC)
        lay.alpha_composite(t, (int(cx * W * S - t.width / 2), int(cy * H * S - t.height / 2)))
    wm = layer(); stamp(wm, CHART_WATERMARK, 0.34, 0.60, 104, (255, 255, 255), 0.05, 16)
    img = merge(img, wm); del wm

    # স্ক্যানলাইন
    sl = layer(); sd = ImageDraw.Draw(sl)
    for y in range(0, H * S, k(4)):
        sd.line([(0, y), (W * S, y)], fill=(0, 0, 0, 34), width=k(1.2))
    img = merge(img, sl); del sl

    # ---------- গ্রিড + স্কেল ----------
    gl = layer(); gd = ImageDraw.Draw(gl)
    for j in range(6):
        y = py(ymin + (ymax - ymin) * j / 5)
        dashed(gd, (k(L), y), (k(RF), y), k(3), k(9), (255, 255, 255, 30), k(1))
    img = merge(img, gl); del gl
    d = ImageDraw.Draw(img)
    closes = [float(c["close"]) for c in plot_candles]
    ly = py(closes[-1])
    for j in range(6):
        v = ymin + (ymax - ymin) * j / 5
        if abs(py(v) - ly) < k(18): continue
        d.line([(k(RF), py(v)), (k(RF) + k(6), py(v))], fill=MUTED + (255,), width=k(1.2))
        d.text((k(RF) + k(12), py(v)), f"{v:g}", font=f_ax, fill=MUTED + (255,), anchor="lm")
    step = max(1, n // 6)
    for i in range(0, n, step):
        dt = candle_local_datetime(plot_candles[i].get("time"), tz_minutes)
        if dt:
            d.line([(px(i), k(B)), (px(i), k(B) + k(6))], fill=MUTED + (255,), width=k(1.2))
            d.text((px(i), k(B) + k(20)), dt.strftime("%H:%M"), font=f_ax, fill=MUTED + (255,), anchor="mm")

    # ---------- S/R + হাইলাইট ----------
    zl = layer(); zd = ImageDraw.Draw(zl)
    half_tol = ov["tol"] / 2 if ov["tol"] else 0
    for levels, zc in ((ov["sup"], (0, 230, 150)), (ov["res"], (255, 90, 130))):
        for lv in levels:
            if lv + half_tol < ymin or lv - half_tol > ymax: continue
            y1 = max(k(T), py(lv + half_tol)); y2 = min(k(B), py(lv - half_tol))
            if y2 - y1 < k(3): y1, y2 = max(k(T), py(lv) - k(2)), min(k(B), py(lv) + k(2))
            zd.rectangle([k(L), y1, k(RF), y2], fill=zc + (28,))
            dashed(zd, (k(L), y1), (k(RF), y1), k(8), k(6), zc + (150,), k(1.2))
            dashed(zd, (k(L), y2), (k(RF), y2), k(8), k(6), zc + (150,), k(1.2))
    for idx in range(n):
        if offset + idx in hl:
            x = px(idx)
            zd.rectangle([x - step_x * 0.5, k(T) - k(10), x + step_x * 0.5, k(B) + k(10)], fill=AMBER + (34,))
            for (cx_, cy_, sx_, sy_) in ((x - step_x * .5, k(T) - k(10), 1, 1), (x + step_x * .5, k(T) - k(10), -1, 1),
                                         (x - step_x * .5, k(B) + k(10), 1, -1), (x + step_x * .5, k(B) + k(10), -1, -1)):
                zd.line([(cx_, cy_), (cx_ + sx_ * k(10), cy_)], fill=AMBER + (255,), width=k(2))
                zd.line([(cx_, cy_), (cx_, cy_ + sy_ * k(10))], fill=AMBER + (255,), width=k(2))
    img = merge(img, zl); del zl

    # ---------- EMA ----------
    if ov["e7"] and ov["e21"]:
        series = ((ov["e21"][offset:], VIOLET), (ov["e7"][offset:], AMBER))
        g = layer(); gd2 = ImageDraw.Draw(g)
        for s_, col in series:
            gd2.line([(px(i), py(v)) for i, v in enumerate(s_)], fill=col + (190,), width=k(5), joint="curve")
        g = g.filter(ImageFilter.GaussianBlur(k(5)))
        img = merge(img, g); del g
        d = ImageDraw.Draw(img)
        for s_, col in series:
            d.line([(px(i), py(v)) for i, v in enumerate(s_)], fill=col + (255,), width=k(2.2), joint="curve")

    # ---------- নিয়ন-টিউব ক্যান্ডেল ----------
    half = max(k(2.5), step_x * 0.26)
    cg = layer(); cgd = ImageDraw.Draw(cg)
    ct = layer(); ctd = ImageDraw.Draw(ct)
    geo = []
    for idx, c in enumerate(plot_candles):
        o, h, l, cl = float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"])
        col = GREEN if cl >= o else RED
        x = px(idx)
        y1, y2 = py(max(o, cl)), py(min(o, cl))
        if y2 - y1 < k(3): y2 = y1 + k(3)
        geo.append((x, py(h), py(l), y1, y2, col))
        cgd.rounded_rectangle([x - half, y1, x + half, y2], radius=k(3), outline=col + (220,), width=k(3))
        cgd.line([(x, py(h)), (x, py(l))], fill=col + (200,), width=k(3))
        ctd.rounded_rectangle([x - half, y1, x + half, y2], radius=k(3), fill=col + (70,), outline=col + (255,), width=k(1.8))
        ctd.line([(x, py(h)), (x, y1)], fill=col + (255,), width=k(1.6))
        ctd.line([(x, y2), (x, py(l))], fill=col + (255,), width=k(1.6))
        for yy_ in (py(h), py(l)):
            ctd.ellipse([x - k(2.4), yy_ - k(2.4), x + k(2.4), yy_ + k(2.4)], fill=col + (255,))
        # কোর লাইন (টিউবের ভেতরের উজ্জ্বল রেখা)
        ctd.line([(x, y1 + k(2)), (x, y2 - k(2))], fill=(255, 255, 255, 120), width=k(1.2))
    cg = cg.filter(ImageFilter.GaussianBlur(k(5)))
    img = merge(img, cg); img = merge(img, ct); del cg, ct
    d = ImageDraw.Draw(img)
    for idx in range(n):
        if offset + idx in hl:
            x, yh = geo[idx][0], geo[idx][1]
            my = yh - k(20)
            d.polygon([(x - k(9), my - k(9)), (x + k(9), my - k(9)), (x, my + k(5))], fill=AMBER + (255,))

    if ov["rej"]:
        lc = plot_candles[-1]
        ry = py(float(lc["low"])) + k(16) if ov["rej"] == "CALL" else py(float(lc["high"])) - k(16)
        rx = px(n - 1); r = k(7)
        d.polygon([(rx, ry - r), (rx + r, ry), (rx, ry + r), (rx - r, ry)], fill=(255, 255, 255, 255), outline=ACC + (255,))

    # ---------- শেষ প্রাইসে ক্রসহেয়ার/রেটিকল ----------
    last = closes[-1]
    lcol = GREEN if last >= float(plot_candles[-1]["open"]) else RED
    lx0 = px(n - 1)
    rt = layer(); rtd = ImageDraw.Draw(rt)
    rr = k(13)
    rtd.ellipse([lx0 - rr, ly - rr, lx0 + rr, ly + rr], outline=CYAN + (255,), width=k(1.6))
    for (a_, b_, c_, e_) in ((-1, 0, 1, 0), (0, -1, 0, 1)):
        rtd.line([(lx0 + a_ * (rr + k(6)), ly + b_ * (rr + k(6))), (lx0 + a_ * (rr - k(5)), ly + b_ * (rr - k(5)))], fill=CYAN + (255,), width=k(1.6))
        rtd.line([(lx0 + c_ * (rr + k(6)), ly + e_ * (rr + k(6))), (lx0 + c_ * (rr - k(5)), ly + e_ * (rr - k(5)))], fill=CYAN + (255,), width=k(1.6))
    dashed(rtd, (lx0 + rr + k(8), ly), (k(RF), ly), k(6), k(5), lcol + (220,), k(1.3))
    img = merge(img, rt); del rt
    d = ImageDraw.Draw(img)
    tag = f"{last:g}"; ft = _chart_font(k(13), True)
    tb = d.textbbox((k(RF) + k(12), ly), tag, font=ft, anchor="lm")
    d.polygon([(tb[0] - k(14), ly), (tb[0] - k(4), tb[1] - k(5)), (tb[2] + k(8), tb[1] - k(5)),
               (tb[2] + k(8), tb[3] + k(5)), (tb[0] - k(4), tb[3] + k(5))], fill=lcol + (255,))
    d.text((k(RF) + k(12), ly), tag, font=ft, fill=(4, 9, 22, 255), anchor="lm")

    # ---------- ঘোস্ট ক্যান্ডেল + রাডার (শুধু সিগন্যাল চার্টে) ----------
    if not is_loss and (is_up or is_down) and not hl:
        gx = (R_ + (RF - R_) * 0.52) * S
        body_h = k(78)
        if is_up:
            b_bot, b_top = ly, ly - body_h
            w_top, w_bot = b_top - k(26), b_bot + k(14)
        else:
            b_top, b_bot = ly, ly + body_h
            w_top, w_bot = b_top - k(14), b_bot + k(26)
        b_top = max(k(T) + k(34), b_top); b_bot = min(k(B) - k(10), b_bot)
        gcy = (b_top + b_bot) / 2
        hw = k(17)
        # রাডার রিং
        rg = layer(); rgd = ImageDraw.Draw(rg)
        for i, (rad, al) in enumerate(((k(34), 150), (k(58), 95), (k(84), 55), (k(112), 28))):
            rgd.ellipse([gx - rad, gcy - rad, gx + rad, gcy + rad], outline=ACC + (al,), width=k(1.6))
        rgd.line([(gx - k(120), gcy), (gx + k(120), gcy)], fill=ACC + (35,), width=k(1))
        rgd.line([(gx, gcy - k(120)), (gx, gcy + k(120))], fill=ACC + (35,), width=k(1))
        # ঘোস্ট বডি (গ্লো)
        rgd.rounded_rectangle([gx - hw, b_top, gx + hw, b_bot], radius=k(5), fill=ACC + (170,))
        rg2 = rg.filter(ImageFilter.GaussianBlur(k(9)))
        img = merge(img, rg2); del rg2
        img = merge(img, rg); del rg
        gl2 = layer(); g2 = ImageDraw.Draw(gl2)
        g2.rounded_rectangle([gx - hw, b_top, gx + hw, b_bot], radius=k(5), fill=ACC + (45,))
        g2.line([(gx, w_top), (gx, b_top)], fill=ACC + (255,), width=k(2))
        g2.line([(gx, b_bot), (gx, w_bot)], fill=ACC + (255,), width=k(2))
        # ড্যাশড আউটলাইন
        x0_, x1_ = gx - hw, gx + hw
        for p0, p1 in (((x0_, b_top), (x1_, b_top)), ((x1_, b_top), (x1_, b_bot)),
                       ((x1_, b_bot), (x0_, b_bot)), ((x0_, b_bot), (x0_, b_top))):
            dashed(g2, p0, p1, k(6), k(4), ACC + (255,), k(2.2))
        # শেষ ক্লোজ থেকে ঘোস্টে সংযোগ-রেখা
        dashed(g2, (lx0 + k(16), ly), (x0_, ly), k(5), k(5), ACC + (255,), k(1.8))
        img = merge(img, gl2); del gl2
        d = ImageDraw.Draw(img)
        # দিক-অ্যারো ঘোস্টের ভেতরে
        t_ = k(9)
        if is_up:
            d.polygon([(gx - t_, gcy + t_ * 0.6), (gx + t_, gcy + t_ * 0.6), (gx, gcy - t_)], fill=ACC + (255,))
        else:
            d.polygon([(gx - t_, gcy - t_ * 0.6), (gx + t_, gcy - t_ * 0.6), (gx, gcy + t_)], fill=ACC + (255,))
        # লেবেল চিপ
        lab = f"ENTRY {entry_time}" if entry_time else "NEXT CANDLE"
        fl = _chart_font(k(11), True)
        cy_ = (w_top - k(20)) if is_up else (w_bot + k(20))
        cy_ = min(max(cy_, k(T) + k(8)), k(B) - k(6))
        lb = d.textbbox((gx, cy_), lab, font=fl, anchor="mm")
        d.polygon([(lb[0] - k(14), cy_), (lb[0] - k(6), lb[1] - k(6)), (lb[2] + k(6), lb[1] - k(6)),
                   (lb[2] + k(14), cy_), (lb[2] + k(6), lb[3] + k(6)), (lb[0] - k(6), lb[3] + k(6))],
                  fill=(6, 12, 30, 245), outline=ACC + (255,), width=k(1.4))
        d.text((gx, cy_), lab, font=fl, fill=ACC + (255,), anchor="mm")

    # ---------- HUD ফ্রেম (কর্নার ব্র্যাকেট) ----------
    hb = layer(); hbd = ImageDraw.Draw(hb)
    mx, my_, ln = k(18), k(18), k(44)
    for (cx_, cy_, sx_, sy_) in ((mx, my_, 1, 1), (W * S - mx, my_, -1, 1), (mx, H * S - my_, 1, -1), (W * S - mx, H * S - my_, -1, -1)):
        hbd.line([(cx_, cy_), (cx_ + sx_ * ln, cy_)], fill=CYAN + (255,), width=k(3))
        hbd.line([(cx_, cy_), (cx_, cy_ + sy_ * ln)], fill=CYAN + (255,), width=k(3))
        hbd.line([(cx_ + sx_ * k(10), cy_ + sy_ * k(10)), (cx_ + sx_ * k(26), cy_ + sy_ * k(10))], fill=ACC + (255,), width=k(2))
    hbd.rectangle([mx, my_, W * S - mx, H * S - my_], outline=(255, 255, 255, 14), width=k(1))
    img = merge(img, hb); del hb
    d = ImageDraw.Draw(img)

    # ---------- হেডার ----------
    lgx, lgy, lgr = k(64), k(66), k(26)
    lgl = layer(); ImageDraw.Draw(lgl).polygon(hexagon(lgx, lgy, lgr), fill=CYAN + (255,))
    lgl = lgl.filter(ImageFilter.GaussianBlur(k(10)))
    img = merge(img, lgl); del lgl
    d = ImageDraw.Draw(img)
    d.polygon(hexagon(lgx, lgy, lgr), fill=(6, 18, 40, 255), outline=CYAN + (255,), width=k(2.4))
    d.text((lgx, lgy), "S", font=_chart_font(k(24), True), fill=CYAN + (255,), anchor="mm")
    d.text((lgx + lgr + k(14), lgy - k(9)), BRAND, font=_chart_font(k(22), True), fill=(255, 255, 255, 255), anchor="lm")
    d.text((lgx + lgr + k(14), lgy + k(14)), "// SIGNAL TERMINAL", font=_chart_font(k(11)), fill=CYAN + (255,), anchor="lm")
    d.text((k(40), k(128)), pair_label, font=_chart_font(k(30), True), fill=(255, 255, 255, 255), anchor="lm")
    dtl = candle_local_datetime(plot_candles[-1].get("time"), tz_minutes)
    meta = f"M1  |  {fmt_tz(tz_minutes)}" + (f"  |  {dtl.strftime('%d %b %Y')}" if dtl else "")
    d.text((k(40), k(158)), meta, font=_chart_font(k(13)), fill=MUTED + (255,), anchor="lm")
    lx = k(W * 0.45); lyy = k(128)
    for lab, col in (("EMA 7", AMBER), ("EMA 21", VIOLET)):
        d.line([(lx, lyy), (lx + k(20), lyy)], fill=col + (255,), width=k(3))
        d.ellipse([lx + k(20) - k(3), lyy - k(3), lx + k(20) + k(3), lyy + k(3)], fill=col + (255,))
        d.text((lx + k(30), lyy), lab, font=_chart_font(k(12)), fill=TXT + (255,), anchor="lm")
        lx += k(92)

    # সিগন্যাল ব্যাজ (চ্যামফার্ড HUD আকৃতি)
    bw, bh, cut = k(272), k(74), k(18)
    bx0, by0 = k(W - 46) - bw, k(36)
    def badge_poly(x0, y0, w, h, c):
        return [(x0 + c, y0), (x0 + w, y0), (x0 + w, y0 + h - c), (x0 + w - c, y0 + h), (x0, y0 + h), (x0, y0 + c)]
    bgl = layer(); ImageDraw.Draw(bgl).polygon(badge_poly(bx0, by0, bw, bh, cut), fill=ACC + (200,))
    bgl = bgl.filter(ImageFilter.GaussianBlur(k(12)))
    img = merge(img, bgl); del bgl
    d = ImageDraw.Draw(img)
    d.polygon(badge_poly(bx0, by0, bw, bh, cut), fill=(5, 10, 26, 255), outline=ACC + (255,), width=k(2.4))
    for i in range(3):                      # >>> চেভরন
        cx_ = bx0 + k(26) + i * k(11)
        d.polygon([(cx_, by0 + bh / 2 - k(9)), (cx_ + k(8), by0 + bh / 2), (cx_, by0 + bh / 2 + k(9))],
                  fill=ACC + (90 + 80 * i,))
    d.text((bx0 + k(70), by0 + k(21)), badge_label, font=_chart_font(k(11), True), fill=MUTED + (255,), anchor="lm")
    d.text((bx0 + k(70), by0 + k(48)), badge_main, font=_chart_font(k(28), True), fill=ACC + (255,), anchor="lm")
    if is_up or is_down:
        cxi, cyi, t = bx0 + bw - k(40), by0 + bh / 2, k(14)
        d.polygon(([(cxi - t, cyi + t * 0.7), (cxi + t, cyi + t * 0.7), (cxi, cyi - t)] if is_up
                   else [(cxi - t, cyi - t * 0.7), (cxi + t, cyi - t * 0.7), (cxi, cyi + t)]), fill=ACC + (255,))

    # ---------- ডান HUD প্যানেল: গেজ + ইনফো ----------
    px0, px1 = k(W * 0.845), k(W - 50)
    py0, py1 = k(T - 22), k(B + 38)
    pnl = layer(); pnd = ImageDraw.Draw(pnl)
    pnd.polygon([(px0 + k(14), py0), (px1, py0), (px1, py1 - k(14)), (px1 - k(14), py1), (px0, py1), (px0, py0 + k(14))],
                fill=(3, 8, 22, 170), outline=CYAN + (110,), width=k(1.4))
    img = merge(img, pnl); del pnl
    d = ImageDraw.Draw(img)
    pcx = (px0 + px1) / 2
    d.text((pcx, py0 + k(22)), "MATCH" if conf_val is not None else ("RESULT" if is_loss else "STATUS"), font=_chart_font(k(11), True),
           fill=MUTED + (255,), anchor="mm")
    gcy2 = py0 + k(92); gr = k(52)
    gl3 = layer(); g3 = ImageDraw.Draw(gl3)
    g3.ellipse([pcx - gr, gcy2 - gr, pcx + gr, gcy2 + gr], outline=(255, 255, 255, 30), width=k(8))
    if conf_val is not None:
        g3.arc([pcx - gr, gcy2 - gr, pcx + gr, gcy2 + gr], start=-90, end=-90 + 360 * conf_val / 100, fill=ACC + (255,), width=k(8))
        gl4 = gl3.filter(ImageFilter.GaussianBlur(k(6)))
        img = merge(img, gl4); del gl4
    img = merge(img, gl3); del gl3
    d = ImageDraw.Draw(img)
    if conf_val is not None:
        d.text((pcx, gcy2 - k(2)), f"{conf_val:g}%", font=_chart_font(k(22), True), fill=(255, 255, 255, 255), anchor="mm")
    else:
        d.text((pcx, gcy2), "LOSS" if is_loss else "LIVE", font=_chart_font(k(20), True), fill=ACC + (255,), anchor="mm")
    if is_loss:
        rows = [("ENTRY", entry_time or "-"), ("DIRECTION", direction or "-"), ("TF", "M1")]
    else:
        rows = [("ENTRY", entry_time or "NEXT"), ("EXPIRY", "1 MIN"), ("TF", "M1")]
    ry0 = gcy2 + gr + k(36)
    for i, (a_, b_) in enumerate(rows):
        yy = ry0 + i * k(46)
        d.line([(px0 + k(16), yy - k(22)), (px1 - k(16), yy - k(22))], fill=(255, 255, 255, 28), width=k(1))
        d.text((px0 + k(18), yy - k(8)), a_, font=_chart_font(k(10), True), fill=MUTED + (255,), anchor="lm")
        d.text((px0 + k(18), yy + k(10)), b_, font=_chart_font(k(16), True), fill=TXT + (255,), anchor="lm")

    # ---------- ফুটার: টিকার টেপ ----------
    ty0, ty1 = k(H - 56), k(H - 30)
    tp = layer(); tpd = ImageDraw.Draw(tp)
    tpd.rectangle([k(34), ty0, k(W - 34), ty1], fill=(255, 255, 255, 10))
    img = merge(img, tp); del tp
    d = ImageDraw.Draw(img)
    ft2 = _chart_font(k(11), True)
    unit = f"{BRAND}  //  {CHART_WATERMARK}  //  LIVE API  //  "
    x = k(44)
    _wbx = k(W - 56) - d.textlength(CHART_WATERMARK, font=_chart_font(k(13), True)) - k(40)
    while x < _wbx:
        d.text((x, (ty0 + ty1) / 2), unit, font=ft2, fill=MUTED + (255,), anchor="lm")
        x += d.textlength(unit, font=ft2)
    d.rectangle([_wbx - k(4), ty0 + k(1), _wbx + k(30), ty1 - k(1)], fill=(6, 12, 26, 255))
    # টেপ ঢাকতে ডান ব্যাজ
    fw = _chart_font(k(13), True)
    wb = d.textbbox((k(W - 56), (ty0 + ty1) / 2), CHART_WATERMARK, font=fw, anchor="rm")
    d.rectangle([wb[0] - k(18), ty0 + k(1), k(W - 34), ty1 - k(1)], fill=(24, 18, 8, 255))
    d.rectangle([wb[0] - k(18), ty0 + k(1), wb[0] - k(14), ty1 - k(1)], fill=AMBER + (255,))
    d.text((k(W - 56), (ty0 + ty1) / 2), CHART_WATERMARK, font=fw, fill=AMBER + (255,), anchor="rm")

    # ---------- ডাউনস্যাম্পল ----------
    final = img.convert("RGB").resize(OUT, Image.LANCZOS)
    final = final.filter(ImageFilter.UnsharpMask(radius=1.1, percent=55, threshold=2))
    buf = io.BytesIO()
    final.save(buf, format="PNG", compress_level=3)
    buf.seek(0)
    return buf


# --- সিগন্যাল লাইন পার্সার (যেকোনো ফরম্যাটে entry time, pair name, direction) ---
CURRENCY_CODES = {
    "AUD", "CAD", "CHF", "JPY", "USD", "EUR", "GBP", "NZD", "SGD", "BRL", "ARS", "BDT",
    "COP", "DZD", "EGP", "IDR", "INR", "MXN", "NGN", "PHP", "PKR", "TRY", "ZAR", "XAU", "XAG",
}
SPECIAL_SYMBOLS = {
    "AXP", "BA", "FB", "INTC", "JNJ", "MCD", "MSFT", "PFE",
    "AXJAUD", "CHIA50", "DJIUSD", "F40EUR", "FTSGBP", "HSIHKD", "IBXEUR", "JPXJPY",
    "NDXUSD", "STXEUR", "UKBRENT", "USCRUDE",
}
TIME_RE = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)")
DIR_RE = re.compile(r"\b(CALL|PUT|BUY|SELL|UP|DOWN)\b", re.IGNORECASE)


def _is_symbol(tok: str) -> bool:
    if tok in SPECIAL_SYMBOLS:
        return True
    if len(tok) == 6 and tok[:3] in CURRENCY_CODES and tok[3:] in CURRENCY_CODES:
        return True                                   # ফরেক্স/মেটাল (EURUSD, XAUUSD)
    if len(tok) == 6 and tok.endswith("USD") and tok[:3].isalpha():
        return True                                   # ক্রিপ্টো (BTCUSD, ETHUSD)
    return False


def _extract_symbol(line_upper: str):
    s = re.sub(r"(?<=[A-Z])\s*/\s*(?=[A-Z])", "", line_upper)   # EUR/USD → EURUSD
    is_otc = "OTC" in s
    for tok in re.findall(r"[A-Z0-9]+", s):
        base = tok[:-3] if (tok.endswith("OTC") and len(tok) > 3) else tok   # EURUSDOTC
        if _is_symbol(base):
            return base + ("-OTC" if is_otc else "")
    return None


def parse_signal_lines(raw_text: str):
    """
    return (parsed, skipped)
    parsed: [{entry_time, pair, direction, raw}]
    skipped: সিগন্যালের মতো দেখতে কিন্তু বোঝা যায়নি এমন লাইন
    """
    parsed, skipped = [], []

    for line in bn_to_en(raw_text).splitlines():
        clean_line = line.strip()
        if not clean_line:
            continue

        t_match = TIME_RE.search(clean_line)
        if not t_match:
            continue

        d_match = DIR_RE.search(clean_line)
        direction = None
        if d_match:
            direction = "CALL" if d_match.group(1).upper() in ("CALL", "BUY", "UP") else "PUT"
        elif any(e in clean_line for e in ("🟢", "🔼", "⬆")):
            direction = "CALL"
        elif any(e in clean_line for e in ("🔴", "🔽", "⬇")):
            direction = "PUT"

        pair = _extract_symbol(clean_line.upper())

        if direction and pair:
            parsed.append({
                "entry_time": f"{int(t_match.group(1)):02d}:{t_match.group(2)}",
                "pair": pair,
                "direction": direction,
                "raw": clean_line,
            })
        elif direction or pair:
            skipped.append(clean_line)

    return parsed, skipped


# --- KEYBOARDS ---
def _orig_main_menu_keyboard():
    # Telegram বাটনে মাত্র ৪টা লুক দেয়: primary(নীল), success(সবুজ), danger(লাল), আর None(ডিফল্ট/ধূসর)।
    # ২০টা আলাদা রং Telegram-এ সম্ভব নয়, তাই কাজ অনুযায়ী এই ৪ লুক ভাগ করে দেওয়া হয়েছে।
    B, G, R, N = "primary", "success", "danger", None
    keyboard = [
        [btn("CHECKER", "checker", G), btn("CHECKER 2.0", "checker2", G)],
        [btn("🤖 AI SIGNAL", "ai_signal", B), btn("📈 REAL FUTURE", "future_signal", B)],
        [btn("📊 OTC FUTURE SIGNAL", "otc_fs", B), btn("🎁 PREMIUM EMOJI", "emoji", G)],
        [btn("📺 MARKET LIVE", "market_live", R), btn("📡 OTC LIVE", "otc_live", R)],
        [btn("💰 LIVE PAYOUTS", "payouts", G), btn("🎨 CANDLE COLORS", "candles", N)],
        [btn("🧪 BACKTEST", "backtest", N), btn("📉 TREND FILTER", "trend", N)],
        [btn("🕒 RECENT TREND", "recent_trend", N), btn("📋 PAIR LIST", "pair_list", B)],
        [btn("📰 NEWS", "news", B), btn("🚫 NEWS FILTER", "news_filter", R)],
        [btn("♻️ SWAP C/P", "swap", G), btn("📝 FORMATTER", "formatter", N)],
        [btn("⏰ TIME CONVERTER", "time_conv", N), btn("✍️ TEXT FONT", "text_font", G)],
    ]
    if not IS_CLONE:
        keyboard.append([btn("🤖 YOUR BOT", "yourbot", G)])
    return InlineKeyboardMarkup(keyboard)


def loss_candle_keyboard():
    return InlineKeyboardMarkup([
        [btn("📉 LOSS CANDLES", "show_loss_candles", "danger")]
    ])


# --- LOGIN LOGIC ---
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["in_login"] = True          # লগইনের টেক্সট গেটে আটকাবে না
    await update.message.reply_text("🔐 **Authentication Required**\n\nPlease enter your **Username**:")
    return LOGIN_USER


async def process_username(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.text == adm_login_user():
        await update.message.reply_text("✅ Username accepted. Now enter your **Password**:")
        return LOGIN_PASS
    else:
        context.user_data.pop("in_login", None)
        await update.message.reply_text("❌ Invalid Username! Access Denied.")
        return ConversationHandler.END


def _load_welcome_video_id():
    try:
        with open(WELCOME_VIDEO_ID_FILE, encoding="utf-8") as f:
            data = json.load(f)
        # ভিডিও ফাইল বদলালে (সাইজ/সময় আলাদা হলে) পুরনো file_id বাতিল
        if data.get("sig") == _welcome_video_sig():
            return data.get("file_id")
    except Exception:
        pass
    return None


def _welcome_video_sig():
    try:
        st = os.stat(WELCOME_VIDEO_FILE)
        return f"{st.st_size}-{int(st.st_mtime)}"
    except OSError:
        return None


async def send_welcome_video(update: Update, caption: str):
    """Welcome মেসেজে ১৫ সেকেন্ডের ভিডিও পাঠায়। প্রথমবার ফাইল আপলোড হয়, পরে file_id দিয়ে।
    ভিডিও ফাইল না পেলে আগের মতো ফটো পাঠায়।"""
    markup = main_menu_keyboard()
    caption = adm_banner_caption(caption)
    md = constants.ParseMode.MARKDOWN
    cm = adm_custom_welcome()
    if cm:
        try:
            if cm[0] == "video":
                await update.message.reply_video(video=cm[1], caption=caption, reply_markup=markup,
                                                 parse_mode=md, supports_streaming=True)
            else:
                await update.message.reply_photo(photo=cm[1], caption=caption, reply_markup=markup, parse_mode=md)
            return
        except Exception as e:
            logging.warning("অ্যাডমিনের সেট করা Welcome মিডিয়া পাঠানো যায়নি (%s) — ডিফল্ট ব্যবহার হচ্ছে", e)
    if not os.path.exists(WELCOME_VIDEO_FILE):
        logging.warning("welcome.mp4 পাওয়া যায়নি (%s) — ফটো পাঠানো হচ্ছে", WELCOME_VIDEO_FILE)
        await update.message.reply_photo(photo=WELCOME_PHOTO_URL, caption=caption, reply_markup=markup, parse_mode=md)
        return

    file_id = _load_welcome_video_id()
    if file_id:
        try:
            await update.message.reply_video(video=file_id, caption=caption, reply_markup=markup,
                                             parse_mode=md, supports_streaming=True)
            return
        except BadRequest as e:
            logging.warning("সেভ করা video file_id কাজ করেনি (%s) — ফাইল থেকে আবার আপলোড", e)

    sent = await update.message.reply_video(
        video=Path(WELCOME_VIDEO_FILE), caption=caption, reply_markup=markup, parse_mode=md,
        supports_streaming=True, width=1080, height=1300, duration=15,
        read_timeout=120, write_timeout=120, connect_timeout=30,
    )
    try:
        vid = sent.video.file_id if sent.video else None
        if vid:
            with open(WELCOME_VIDEO_ID_FILE, "w", encoding="utf-8") as f:
                json.dump({"sig": _welcome_video_sig(), "file_id": vid}, f)
    except Exception as e:
        logging.warning("video file_id সেভ করা যায়নি: %s", e)


async def process_password(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.text == adm_login_pass():
        context.user_data.pop("in_login", None)
        try:
            adm_mark_authed(update.effective_user.id)
        except Exception as e:
            logging.warning("লগইন রেকর্ড সেভ হয়নি: %s", e)
        welcome_text = (
            f"👋 **Welcome to {BRAND}!**\n\n"
            "🔓 **Login Successful!**\n"
            f"📢 **NEWS:** 🔔 {BRAND} Bot is Active\n"
            "🔥 **HOT:** 1 Min Strategy\n\n"
            "💼 Select a feature to continue."
        )
        custom = adm_get("welcome_text")
        try:
            await send_welcome_video(update, custom or welcome_text)
        except Exception as e:
            if not custom:
                raise
            logging.warning("কাস্টম Welcome টেক্সট পাঠানো যায়নি (%s) — ডিফল্ট পাঠানো হচ্ছে", e)
            await send_welcome_video(update, welcome_text)
        return ConversationHandler.END
    else:
        context.user_data.pop("in_login", None)
        await update.message.reply_text("❌ Wrong Password! Access Denied.")
        return ConversationHandler.END


# --- CHECKER HANDLER (ANY FORMAT + 1 STEP MTG + LOSS CANDLE) ---
async def cancel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("chk", None)
    if update.message:
        await update.message.reply_text("❌ Cancelled.")
    return ConversationHandler.END


def _chk_date_keyboard():
    today = bd_now().date()
    labels = ["Today", "Yesterday", "2 days ago", "3 days ago"]
    buttons = []
    for i, label in enumerate(labels):
        d = today - timedelta(days=i)
        buttons.append(btn(f"{label} ({d.strftime('%d.%m.%Y')})", f"chk_date:{d.isoformat()}", "primary"))
    return InlineKeyboardMarkup([buttons[:2], buttons[2:]])


def _chk_tz_keyboard():
    opts = [("🇧🇩 UTC+6", 360), ("UTC+0", 0), ("🇮🇳 UTC+5:30", 330),
            ("🇵🇰 UTC+5", 300), ("🇧🇷 UTC-3", -180), ("UTC+3", 180)]
    btns = [btn(label, f"chk_tz:{v}", "primary") for label, v in opts]
    return InlineKeyboardMarkup([btns[0:2], btns[2:4], btns[4:6]])


def _chk_mtg_keyboard():
    btns = [btn("0 (Direct)" if n == 0 else f"{n} Step", f"chk_mtg:{n}", "success" if n == 0 else "primary")
            for n in range(6)]
    return InlineKeyboardMarkup([btns[0:3], btns[3:6]])


async def _ask_tz(chat_id, context):
    await context.bot.send_message(
        chat_id=chat_id,
        text=("🌐 Which time zone are the signal times in?\n"
              "(Both signal times and results will use this time zone)\n\n"
              "Tap a button or type it, e.g. +6, -3, +5:30"),
        reply_markup=_chk_tz_keyboard(),
    )


async def _ask_mtg(chat_id, context):
    await context.bot.send_message(
        chat_id=chat_id,
        text="🎯 Up to how many MTG steps should the result check?\n(0 = Direct only)\n\nTap a button or type a number (0-10)",
        reply_markup=_chk_mtg_keyboard(),
    )


SESSION_ENDED = "⌛ Session expired. Please press CHECKER again."


# --- CHECKER HANDLER: সিগন্যাল লিস্ট → তারিখ → টাইম জোন → MTG স্টেপ → রেজাল্ট ---
async def checker_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    context.user_data.pop("chk", None)
    msg = (
        "🔍 **SIGNAL CHECKER**\n\n"
        "First, send your signal list (Entry Time, Pair, Direction). Any format works:\n"
        "• `M1;EURUSD-OTC;03:20;CALL`\n"
        "• `03:22 USDBDT-OTC PUT`\n"
        "• `EURJPY - 03:25 - CALL`\n\n"
        "Then I will ask: Date, Time Zone, MTG Steps.\n"
        "Send /cancel to cancel."
    )
    await context.bot.send_message(chat_id=update.effective_chat.id, text=msg, parse_mode=constants.ParseMode.MARKDOWN)
    return CHECKER_WAIT_SIGNALS


async def checker_receive_signals(update: Update, context: ContextTypes.DEFAULT_TYPE):
    parsed, skipped = parse_signal_lines(update.message.text or "")
    if not parsed:
        await update.message.reply_text(
            "❌ No valid signals found. Please send Entry Time, Pair and Direction (CALL/PUT)."
        )
        return CHECKER_WAIT_SIGNALS

    context.user_data["chk"] = {"signals": parsed}
    note = f"✅ {len(parsed)} signals found."
    if skipped:
        note += f"\n⚠️ {len(skipped)} lines could not be understood and were skipped:\n" + "\n".join(f"• {ln[:60]}" for ln in skipped[:5])
    await update.message.reply_text(note)
    await update.message.reply_text(
        "📅 Which day do you want to check?\nTap a button or type a date (e.g. 25.11.2026)",
        reply_markup=_chk_date_keyboard(),
    )
    return CHECKER_WAIT_DATE


async def checker_date_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    chk = context.user_data.get("chk")
    if not chk:
        await query.edit_message_text(SESSION_ENDED)
        return ConversationHandler.END
    d = datetime.strptime(query.data.split(":", 1)[1], "%Y-%m-%d").date()
    chk["date"] = d
    await query.edit_message_text(f"📅 Date: {d.strftime('%d.%m.%Y')}")
    await _ask_tz(update.effective_chat.id, context)
    return CHECKER_WAIT_TZ


async def checker_date_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chk = context.user_data.get("chk")
    if not chk:
        await update.message.reply_text(SESSION_ENDED)
        return ConversationHandler.END
    d = parse_user_date(update.message.text or "")
    if d is None:
        await update.message.reply_text("❌ Invalid date. Please use DD.MM.YYYY (e.g. 25.11.2026)")
        return CHECKER_WAIT_DATE
    if d > bd_now().date() + timedelta(days=1):
        await update.message.reply_text("❌ Results for a future date cannot be checked. Please enter another date.")
        return CHECKER_WAIT_DATE
    chk["date"] = d
    await update.message.reply_text(f"📅 Date: {d.strftime('%d.%m.%Y')}")
    await _ask_tz(update.effective_chat.id, context)
    return CHECKER_WAIT_TZ


async def checker_tz_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    chk = context.user_data.get("chk")
    if not chk:
        await query.edit_message_text(SESSION_ENDED)
        return ConversationHandler.END
    tz = int(query.data.split(":", 1)[1])
    chk["tz"] = tz
    await query.edit_message_text(f"🌐 Time Zone: {fmt_tz(tz)}")
    await _ask_mtg(update.effective_chat.id, context)
    return CHECKER_WAIT_MTG


async def checker_tz_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chk = context.user_data.get("chk")
    if not chk:
        await update.message.reply_text(SESSION_ENDED)
        return ConversationHandler.END
    tz = parse_tz_offset(update.message.text or "")
    if tz is None:
        await update.message.reply_text("❌ Invalid time zone. Example: +6, -3, +5:30")
        return CHECKER_WAIT_TZ
    chk["tz"] = tz
    await update.message.reply_text(f"🌐 Time Zone: {fmt_tz(tz)}")
    await _ask_mtg(update.effective_chat.id, context)
    return CHECKER_WAIT_MTG


async def checker_mtg_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    chk = context.user_data.get("chk")
    if not chk:
        await query.edit_message_text(SESSION_ENDED)
        return ConversationHandler.END
    n = int(query.data.split(":", 1)[1])
    chk["mtg"] = n
    await query.edit_message_text(f"🎯 MTG: {'Direct only' if n == 0 else str(n) + ' Step'}")
    await run_checker(update.effective_chat.id, context)
    return ConversationHandler.END


async def checker_mtg_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chk = context.user_data.get("chk")
    if not chk:
        await update.message.reply_text(SESSION_ENDED)
        return ConversationHandler.END
    s = bn_to_en(update.message.text or "").strip()
    if not s.isdigit() or int(s) > 10:
        await update.message.reply_text("❌ Please enter a number from 0 to 10.")
        return CHECKER_WAIT_MTG
    chk["mtg"] = int(s)
    await run_checker(update.effective_chat.id, context)
    return ConversationHandler.END


async def run_checker(chat_id: int, context: ContextTypes.DEFAULT_TYPE):
    chk = context.user_data.get("chk") or {}
    signals = chk.get("signals") or []
    date_, tz, mtg = chk.get("date"), chk.get("tz"), chk.get("mtg")
    if not signals or date_ is None or tz is None or mtg is None:
        await context.bot.send_message(chat_id=chat_id, text=SESSION_ENDED)
        return

    wait_msg = await context.bot.send_message(
        chat_id=chat_id, text=f"⏳ Fetching API data and checking {len(signals)} signals...")

    tz_delta = timedelta(minutes=tz)
    now_min = int(time.time() // 60)

    # সিগন্যালের সময় → UTC মিনিট (রাত ১২টা পার হলে পরের দিন ধরা হয়)
    prev_mins, day_shift = None, 0
    for sig in signals:
        hh, mm = (int(x) for x in sig["entry_time"].split(":"))
        mins = hh * 60 + mm
        if prev_mins is not None and mins < prev_mins - 360:
            day_shift += 1
        prev_mins = mins
        local_dt = datetime(date_.year, date_.month, date_.day, hh, mm) + timedelta(days=day_shift)
        utc_dt = (local_dt - tz_delta).replace(tzinfo=timezone.utc)
        sig["base_min"] = int(utc_dt.timestamp() // 60)

    # প্রতি পেয়ারের জন্য একবার ডাটা আনা (যতটা পিছনের ক্যান্ডেল দরকার ততটা)
    by_pair = {}
    for sig in signals:
        by_pair.setdefault(sig["pair"], []).append(sig)

    data = {}
    for pair, sigs in by_pair.items():
        earliest = min(s["base_min"] for s in sigs)
        count = min(max(now_min - earliest + mtg + 10, 60), API_MAX_COUNT)
        try:
            candles = await asyncio.to_thread(checker_candles, pair, sigs, count, mtg, cur_broker(context))
            cmap = build_candle_map(candles)
            if not cmap:
                raise ValueError("no candle data")
            data[pair] = {"candles": candles, "cmap": cmap, "first_min": min(cmap)}
        except Exception as e:
            data[pair] = e

    stats = {"direct": 0, "mtg": {k: 0 for k in range(1, mtg + 1)},
             "loss": 0, "tie": 0, "pending": 0, "error": 0}
    lines, loss_entries = [], []
    _adm_rec = []      # অ্যাডমিন স্ট্যাটসের জন্য (পেয়ার, ফলাফল)

    for sig in signals:
        label = f"`{sig['entry_time']}` | `{sig['pair']}` | `{sig['direction']}` |"
        info = data[sig["pair"]]
        if isinstance(info, Exception):
            lines.append(f"{label} {STB_API_ERROR}")
            stats["error"] += 1
            continue

        status, step, attempted = evaluate_signal(
            info["cmap"], info["first_min"], sig["base_min"], sig["direction"], mtg, now_min)
        if status in ("win", "loss", "tie"):
            _adm_rec.append((sig["pair"], status))

        if status == "win":
            if step == 0:
                stats["direct"] += 1
                lines.append(f"{label} **✅**")
            else:
                stats["mtg"][step] += 1
                lines.append(f"{label} **✅{step}**")
        elif status == "loss":
            stats["loss"] += 1
            lines.append(f"{label} **❌**")
            idxs = [info["cmap"][m][0] for m in attempted]
            lo = max(0, min(idxs) - 20)
            hi = min(len(info["candles"]), max(idxs) + 9)
            loss_entries.append({
                "pair": sig["pair"],
                "entry_time": sig["entry_time"],
                "direction": sig["direction"],
                "window": info["candles"][lo:hi],
                "hl": [i - lo for i in idxs],
                "tz": tz,
                "date": date_.strftime("%d.%m.%Y"),
            })
        elif status == "tie":
            stats["tie"] += 1
            lines.append(f"{label} **➖** (Tie)")
        elif status == "pending":
            stats["pending"] += 1
            lines.append(f"{label} ⏳ Pending")
        elif status == "old":
            stats["error"] += 1
            lines.append(f"{label} {STB_API_ERROR}")
        else:  # gap
            stats["error"] += 1
            lines.append(f"{label} {STB_API_ERROR}")

    context.user_data["last_loss_entries"] = loss_entries
    context.user_data.pop("chk", None)
    try:
        adm_record_signals(chat_id, cur_broker(context), _adm_rec)
    except Exception as e:
        logging.warning("স্ট্যাটস রেকর্ড ব্যর্থ: %s", e)

    wins = stats["direct"] + sum(stats["mtg"].values())
    checked = wins + stats["loss"]
    rate = f"{wins / checked * 100:.1f}%" if checked else "N/A"
    parts = [f"✅ Direct: `{stats['direct']}`"]
    parts += [f"✅{k}: `{v}`" for k, v in stats["mtg"].items()]
    parts.append(f"❌ Loss: `{stats['loss']}`")
    if stats["tie"]:
        parts.append(f"➖ Tie: `{stats['tie']}`")
    if stats["pending"]:
        parts.append(f"⏳ Pending: `{stats['pending']}`")
    if stats["error"]:
        parts.append(f"{STB_API_ERROR}: `{stats['error']}`")

    header = (
        f"📋 **CHECKER RESULT**\n🏦 **Broker:** `{broker_name(context)}`\n"
        f"📅 `{date_.strftime('%d.%m.%Y')}` | 🌐 `{fmt_tz(tz)}` | 🎯 MTG: `{mtg}`\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    )
    footer = (
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        + " | ".join(parts)
        + f"\n📊 Win Rate: `{rate}` ({wins}/{checked})"
    )

    chunks, cur = [], header
    for ln in lines:
        if len(cur) + len(ln) + 1 > 3800:
            chunks.append(cur)
            cur = ""
        cur += ("\n" if cur else "") + ln
    cur += "\n" + footer
    chunks.append(cur)

    try:
        await wait_msg.delete()
    except Exception:
        pass
    for i, chunk in enumerate(chunks):
        is_last = i == len(chunks) - 1
        await context.bot.send_message(
            chat_id=chat_id,
            text=chunk,
            reply_markup=loss_candle_keyboard() if (is_last and loss_entries) else None,
            parse_mode=constants.ParseMode.MARKDOWN,
        )


async def show_loss_candles_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    loss_entries = context.user_data.get("last_loss_entries", [])
    if not loss_entries:
        await context.bot.send_message(chat_id=update.effective_chat.id, text="ℹ️ No loss candles found.")
        return

    for item in loss_entries:
        chart_buf = await asyncio.to_thread(
            generate_chart_image,
            item["window"],
            item["pair"],
            f"LOSS ({item['entry_time']} {item['direction']})",
            item["hl"],
            item["tz"],
        )
        caption = (
            "❌ **LOSS CANDLE**\n"
            f"📊 **Pair:** `{item['pair']}`\n"
            f"📅 **Date:** `{item['date']}` ({fmt_tz(item['tz'])})\n"
            f"⏰ **Entry:** `{item['entry_time']}`\n"
            f"♻️ **Direction:** `{item['direction']}`"
        )
        await context.bot.send_photo(
            chat_id=update.effective_chat.id,
            photo=chart_buf,
            caption=caption,
            parse_mode=constants.ParseMode.MARKDOWN,
        )


# --- MARKET LIVE SIGNAL (API BASED) ---
async def real_live_signal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if bd_now().weekday() in [5, 6]:
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text="❌ **REAL MARKET CLOSED!**\n\nIt is Saturday/Sunday. The real market is currently closed.",
            parse_mode=constants.ParseMode.MARKDOWN
        )
        return

    try:
        pair_name = random.choice(await api_pair_names(False, 10))
    except Exception:
        await context.bot.send_message(chat_id=update.effective_chat.id, text=STB_API_ERROR)
        return
    wait_msg = await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text=f"📡 Fetching API data & chart for `{pair_name}`...",
        parse_mode=constants.ParseMode.MARKDOWN
    )

    try:
        candles = await asyncio.to_thread(fetch_candles_from_api, pair_name, "M1", 100, cur_broker(context))
        direction, confidence, bull_c, bear_c = analyze_signal_from_candles(candles)
        if direction is None:
            await _no_signal(context, update.effective_chat.id, wait_msg, pair_name)
            return
        _entry_hhmm = (bd_now() + timedelta(minutes=1)).strftime("%H:%M")
        chart_buf = await asyncio.to_thread(generate_chart_image, candles, pair_name, f"Signal: {direction}",
                                            confidence=confidence, entry_time=_entry_hhmm)
        entry_time = (bd_now() + timedelta(minutes=1)).strftime("%H:%M")
        last_close = candles[-1].get("close", "N/A")

        caption = (
            f"=== **REAL LIVE SIGNAL (API)** ===\n🏦 **Broker:** `{broker_name(context)}`\n\n"
            f"📊 **PAIR:** `{pair_name}`\n"
            f"⏰ **ENTRY:** `{entry_time}`\n"
            "⏱ **EXPIRY:** `1 Minute`\n"
            f"♻️ **DIRECTION:** `{direction}`\n"
            f"💹 **Last Close:** `{last_close}`\n"
            f"📈 **MATCH:** `{confidence}`\n\n"
            f"Dm : {DM_USER}"
        )
        try:
            await wait_msg.delete()
        except Exception:
            pass
        photo_bytes = chart_buf.getvalue()      # bytes দিলে পুনরায় পাঠানোতেও ছবি খালি হয় না
        try:
            await context.bot.send_photo(
                chat_id=update.effective_chat.id,
                photo=photo_bytes,
                caption=caption,
                parse_mode=constants.ParseMode.MARKDOWN
            )
        except Exception:
            logging.exception("MARKET LIVE: ছবি পাঠানো ব্যর্থ — সাধারণ ক্যাপশনে আবার চেষ্টা")
            try:
                plain_caption = caption.replace("**", "").replace("`", "")
                await context.bot.send_photo(
                    chat_id=update.effective_chat.id,
                    photo=photo_bytes,
                    caption=plain_caption,
                    read_timeout=60, write_timeout=60,
                )
            except Exception:
                logging.exception("MARKET LIVE: ছবি দ্বিতীয়বারও ব্যর্থ — টেক্সটে পাঠানো হচ্ছে")
                await context.bot.send_message(chat_id=update.effective_chat.id, text=caption, parse_mode=constants.ParseMode.MARKDOWN)
    except Exception:
        logging.exception("MARKET LIVE signal error")
        try:
            await wait_msg.delete()
        except Exception:
            pass
        await context.bot.send_message(chat_id=update.effective_chat.id, text=STB_API_ERROR, parse_mode=constants.ParseMode.MARKDOWN)


# --- OTC LIVE SIGNAL (API + CHART SCREENSHOT) ---
async def otc_live_signal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    try:
        pair_name = random.choice(await api_pair_names(True, 10))
    except Exception:
        await context.bot.send_message(chat_id=update.effective_chat.id, text=STB_API_ERROR)
        return
    wait_msg = await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text=f"📡 Fetching OTC API data & chart for `{pair_name}`...",
        parse_mode=constants.ParseMode.MARKDOWN
    )

    try:
        candles = await asyncio.to_thread(fetch_candles_from_api, pair_name, "M1", 100, cur_broker(context))
        direction, confidence, bull_c, bear_c = analyze_signal_from_candles(candles)
        if direction is None:
            await _no_signal(context, update.effective_chat.id, wait_msg, pair_name)
            return
        _entry_hhmm = (bd_now() + timedelta(minutes=1)).strftime("%H:%M")
        chart_buf = await asyncio.to_thread(generate_chart_image, candles, pair_name, f"Signal: {direction}",
                                            confidence=confidence, entry_time=_entry_hhmm)

        entry_time = (bd_now() + timedelta(minutes=1)).strftime("%H:%M")
        last_close = candles[-1].get("close", "N/A")

        caption = (
            f"=== **OTC LIVE SIGNAL (API)** ===\n🏦 **Broker:** `{broker_name(context)}`\n\n"
            f"📊 **Pair:** `{pair_name}`\n"
            f"⏰ **Entry:** `{entry_time}`\n"
            "⏱ **Expiry:** `1 Minute`\n"
            f"♻️ **Direction:** `{direction}`\n"
            f"💹 **Last Close:** `{last_close}`\n"
            f"📈 **Match:** `{confidence}`\n\n"
            f"Dm : {DM_USER}"
        )

        await wait_msg.delete()
        await context.bot.send_photo(
            chat_id=update.effective_chat.id,
            photo=chart_buf,
            caption=caption,
            parse_mode=constants.ParseMode.MARKDOWN
        )
    except Exception as e:
        await wait_msg.delete()
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text=STB_API_ERROR,
            parse_mode=constants.ParseMode.MARKDOWN
        )


# --- AI SIGNAL HANDLER (API BASED) ---
async def ai_signal_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text="📸 **Please send a screenshot of your Quotex chart.**\n\nI will detect the pair, fetch API candles, and provide the signal for the next minute.",
        parse_mode=constants.ParseMode.MARKDOWN
    )
    return AI_WAIT_PHOTO


async def process_ai_screenshot(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.photo:
        p_msg = await update.message.reply_text("🔍 Analyzing Screenshot & Fetching API Data...")
        photo_file = await update.message.photo[-1].get_file()
        photo_bytes = await photo_file.download_as_bytearray()
        pair_name = await asyncio.to_thread(get_pair_from_image, photo_bytes)
        if not pair_name:
            await p_msg.delete()
            await update.message.reply_text(STB_API_ERROR)
            return AI_WAIT_PHOTO

        try:
            candles = await asyncio.to_thread(fetch_candles_from_api, pair_name, "M1", 100, cur_broker(context))
        except Exception:
            await p_msg.delete()
            await update.message.reply_text(STB_API_ERROR)
            return AI_WAIT_PHOTO

        sig_dir, confidence, _, _ = analyze_signal_from_candles(candles)
        if sig_dir is None:
            await _no_signal(context, update.effective_chat.id, p_msg, pair_name)
            return AI_WAIT_PHOTO
        direction = "🟢 CALL" if "CALL" in sig_dir else "🔴 PUT"
        entry_time = (bd_now() + timedelta(minutes=1)).strftime("%H:%M")

        output = (
            f"🚀 **{BRAND} LIVE SIGNAL (API)**\n🏦 **Broker:** `{broker_name(context)}`\n\n"
            f"📊 **Pair:** `{pair_name}`\n"
            f"⏰ **Entry:** `{entry_time}`\n"
            "⏱ **Expiry:** `1 Minute`\n"
            f"🎯 **Direction:** `{direction}`\n\n"
            "📈 **Trend Analysis**\n"
            f"• Match: `{confidence}`\n\n"
            "⚠️ **Risk Management:**\n"
            "• Use 2-5% of capital\n"
            "• Max 3 martingale if needed"
        )
        try:
            chart_buf = await asyncio.to_thread(generate_chart_image, candles, pair_name, f"Signal: {sig_dir}",
                                                confidence=confidence, entry_time=entry_time)
        except Exception:
            await p_msg.delete()
            await update.message.reply_text(STB_API_ERROR)
            return AI_WAIT_PHOTO
        await p_msg.delete()
        await context.bot.send_photo(
            chat_id=update.effective_chat.id,
            photo=chart_buf,
            caption=output,
            parse_mode=constants.ParseMode.MARKDOWN
        )
        return ConversationHandler.END
    else:
        await update.message.reply_text("❌ Please send a valid screenshot.")
        return AI_WAIT_PHOTO


# --- UNIVERSAL FS GENERATOR (API BASED) ---
async def fs_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    mode = "real" if feature_of(query.data) == "future_signal" else "otc"
    context.user_data['mode'] = mode

    if mode == "real":
        if bd_now().weekday() in [5, 6]:
            await context.bot.send_message(
                chat_id=update.effective_chat.id,
                text="❌ **SIGNAL NOT AVAILABLE!**\n\nIt is Saturday/Sunday. The real market is currently closed."
            )
            return ConversationHandler.END
        title = "📈 **Real Future Signals Generator**"
    else:
        title = "🎯 **OTC Future Signals Generator**"

    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text=f"{title} 📊\n\n🔹 Send **START** time (HH:MM)\n🏆 Example: `09:00`"
    )
    return START_TIME


async def get_start_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['start_time'] = update.message.text
    await update.message.reply_text("🔹 Send **END** time (HH:MM)\n🏆 Example: `17:00`")
    return END_TIME


async def get_end_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['end_time'] = update.message.text
    await update.message.reply_text("📊 Enter Analysis Days (e.g., 10)\n🏆 Example: `3`")
    return DAYS_COUNT


async def get_days_count(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mode = context.user_data.get('mode', 'otc')
    start_str = context.user_data.get('start_time')
    end_str = context.user_data.get('end_time')
    now = bd_now()

    try:
        start_time_obj = datetime.strptime(start_str, "%H:%M")
        end_time_obj = datetime.strptime(end_str, "%H:%M")
        start_dt = now.replace(hour=start_time_obj.hour, minute=start_time_obj.minute, second=0, microsecond=0)
        end_dt = now.replace(hour=end_time_obj.hour, minute=end_time_obj.minute, second=0, microsecond=0)

        if end_dt <= start_dt:
            end_dt += timedelta(days=1)
    except ValueError:
        await update.message.reply_text("❌ Invalid format! Please use HH:MM.")
        return ConversationHandler.END

    p_msg = await update.message.reply_text(f"🌀 Fetching API data for {mode.upper()} Signals...")

    header = "REAL MARKET SIGNALS" if mode == "real" else "OTC FUTURE SIGNALS"
    try:
        pairs = await api_pair_names(mode == "otc", 8)
    except Exception:
        await p_msg.delete()
        await update.message.reply_text(STB_API_ERROR)
        return ConversationHandler.END

    pair_directions = {}
    for p in pairs:
        try:
            c_data = await asyncio.to_thread(fetch_candles_from_api, p, "M1", 100, cur_broker(context))
            sig_dir, _, _, _ = analyze_signal_from_candles(c_data)
            pair_directions[p] = None if sig_dir is None else ("CALL" if "CALL" in sig_dir else "PUT")
        except Exception:
            pair_directions[p] = None

    pairs = [p for p in pairs if pair_directions.get(p)]
    if not pairs:
        await p_msg.delete()
        await update.message.reply_text(
            "⏸ No signal on any pair right now. Please try again in a moment.")
        return ConversationHandler.END

    signals = []
    current_pointer = start_dt
    idx = 0
    while current_pointer < end_dt and len(signals) < 20:
        pair = pairs[idx % len(pairs)]
        direction = pair_directions[pair]
        signals.append(f"M1;{pair};{current_pointer.strftime('%H:%M')};{direction}")
        current_pointer += timedelta(minutes=random.randint(2, 12))
        idx += 1

    output = (f"✅ {header}\n🌈 PREMIUM SIGNALS {BRAND}\n📅 Date: {start_dt.strftime('%d.%m.%Y')}\n🌐 Timezone: UTC +6:00\n\n") + "\n".join(signals)
    await p_msg.delete()
    safe_output = output.replace('.', '\\.').replace('-', '\\-').replace('+', '\\+')
    await context.bot.send_message(chat_id=update.effective_chat.id, text=f"```\n{safe_output}\n```", parse_mode=constants.ParseMode.MARKDOWN_V2)
    return ConversationHandler.END


# --- OTHER BUTTONS HANDLER ---
async def handle_buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = feature_of(query.data)
    await query.answer()

    if data.startswith("chk_"):
        await context.bot.send_message(chat_id=update.effective_chat.id, text=SESSION_ENDED)
        return

    pair_list_msg = (
        "📊 **TRADING PAIRS REFERENCE**\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "⚠️ Use CHECKER FORMAT for signals\n\n"
        f"❤️ **{BRAND}**\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "ADAUSD-OTC → Cardano (OTC)\n"
        "APTUSD-OTC → Aptos (OTC)\n"
        "ARBUSD-OTC → Arbitrum (OTC)\n"
        "ATOUSD-OTC → Cosmos (OTC)\n"
        "AVAUSD-OTC → Avalanche (OTC)\n"
        "AXSUSD-OTC → Axie Infinity (OTC)\n"
        "BCHUSD-OTC → Bitcoin Cash (OTC)\n"
        "BEAUSD-OTC → Beam (OTC)\n"
        "BNBUSD-OTC → Binance Coin (OTC)\n"
        "BONUSD-OTC → Bonk (OTC)\n"
        "BTCUSD-OTC → Bitcoin (OTC)\n"
        "DASUSD-OTC → Dash (OTC)\n"
        "DOGUSD-OTC → Dogecoin (OTC)\n"
        "DOTUSD-OTC → Polkadot (OTC)\n"
        "ETCUSD-OTC → Ethereum Classic (OTC)\n"
        "ETHUSD-OTC → Ethereum (OTC)\n"
        "FLOUSD-OTC → Floki (OTC)\n"
        "GALUSD-OTC → Gala (OTC)\n"
        "HMSUSD-OTC → Hamster Kombat (OTC)\n"
        "LINUSD-OTC → Chainlink (OTC)\n"
        "LTCUSD-OTC → Litecoin (OTC)\n"
        "MANUSD-OTC → Decentraland (OTC)\n"
        "MELUSD-OTC → Melania Meme (OTC)\n"
        "PEPUSD-OTC → Pepe (OTC)\n"
        "SHIUSD-OTC → Shiba Inu (OTC)\n"
        "SOLUSD-OTC → Solana (OTC)\n"
        "TIAUSD-OTC → Celestia (OTC)\n"
        "TONUSD-OTC → Toncoin (OTC)\n"
        "TRUUSD-OTC → Trump (OTC)\n"
        "TRXUSD-OTC → TRON (OTC)\n"
        "WIFUSD-OTC → Dogwifhat (OTC)\n"
        "XRPUSD-OTC → Ripple (OTC)\n"
        "ZECUSD-OTC → Zcash (OTC)\n"
        "AUDCAD → AUD/CAD\n"
        "AUDCHF → AUD/CHF\n"
        "AUDJPY → AUD/JPY\n"
        "AUDUSD → AUD/USD\n"
        "CADJPY → CAD/JPY\n"
        "CHFJPY → CHF/JPY\n"
        "EURAUD → EUR/AUD\n"
        "EURCAD → EUR/CAD\n"
        "EURCHF → EUR/CHF\n"
        "EURGBP → EUR/GBP\n"
        "EURJPY → EUR/JPY\n"
        "EURUSD → EUR/USD\n"
        "GBPAUD → GBP/AUD\n"
        "GBPCAD → GBP/CAD\n"
        "GBPCHF → GBP/CHF\n"
        "GBPJPY → GBP/JPY\n"
        "GBPUSD → GBP/USD\n"
        "USDCAD → USD/CAD\n"
        "USDCHF → USD/CHF\n"
        "USDJPY → USD/JPY\n"
        "AUDCAD-OTC → AUD/CAD (OTC)\n"
        "AUDCHF-OTC → AUD/CHF (OTC)\n"
        "AUDJPY-OTC → AUD/JPY (OTC)\n"
        "AUDNZD-OTC → AUD/NZD (OTC)\n"
        "AUDUSD-OTC → AUD/USD (OTC)\n"
        "CADCHF-OTC → CAD/CHF (OTC)\n"
        "CADJPY-OTC → CAD/JPY (OTC)\n"
        "CHFJPY-OTC → CHF/JPY (OTC)\n"
        "EURAUD-OTC → EUR/AUD (OTC)\n"
        "EURCAD-OTC → EUR/CAD (OTC)\n"
        "EURCHF-OTC → EUR/CHF (OTC)\n"
        "EURGBP-OTC → EUR/GBP (OTC)\n"
        "EURJPY-OTC → EUR/JPY (OTC)\n"
        "EURNZD-OTC → EUR/NZD (OTC)\n"
        "EURSGD-OTC → EUR/SGD (OTC)\n"
        "EURUSD-OTC → EUR/USD (OTC)\n"
        "GBPAUD-OTC → GBP/AUD (OTC)\n"
        "GBPCAD-OTC → GBP/CAD (OTC)\n"
        "GBPCHF-OTC → GBP/CHF (OTC)\n"
        "GBPJPY-OTC → GBP/JPY (OTC)\n"
        "GBPNZD-OTC → GBP/NZD (OTC)\n"
        "GBPUSD-OTC → GBP/USD (OTC)\n"
        "NZDCAD-OTC → NZD/CAD (OTC)\n"
        "NZDCHF-OTC → NZD/CHF (OTC)\n"
        "NZDJPY-OTC → NZD/JPY (OTC)\n"
        "NZDUSD-OTC → NZD/USD (OTC)\n"
        "USDCAD-OTC → USD/CAD (OTC)\n"
        "USDCHF-OTC → USD/CHF (OTC)\n"
        "USDJPY-OTC → USD/JPY (OTC)\n"
        "BRLUSD-OTC → USD/BRL (OTC)\n"
        "USDARS-OTC → USD/ARS (OTC)\n"
        "USDBDT-OTC → USD/BDT (OTC)\n"
        "USDCOP-OTC → USD/COP (OTC)\n"
        "USDDZD-OTC → USD/DZD (OTC)\n"
        "USDEGP-OTC → USD/EGP (OTC)\n"
        "USDIDR-OTC → USD/IDR (OTC)\n"
        "USDINR-OTC → USD/INR (OTC)\n"
        "USDMXN-OTC → USD/MXN (OTC)\n"
        "USDNGN-OTC → USD/NGN (OTC)\n"
        "USDPHP-OTC → USD/PHP (OTC)\n"
        "USDPKR-OTC → USD/PKR (OTC)\n"
        "USDTRY-OTC → USD/TRY (OTC)\n"
        "USDZAR-OTC → USD/ZAR (OTC)\n"
        "XAGUSD → Silver\n"
        "XAGUSD-OTC → Silver (OTC)\n"
        "XAUUSD → Gold\n"
        "XAUUSD-OTC → Gold (OTC)\n"
        "UKBRENT-OTC → UKBrent (OTC)\n"
        "USCRUDE-OTC → USCrude (OTC)\n"
        "AXJAUD → S&P/ASX 200\n"
        "CHIA50 → FTSE China A50 Index\n"
        "DJIUSD → Dow Jones\n"
        "F40EUR → CAC 40\n"
        "FTSGBP → FTSE 100\n"
        "HSIHKD → Hong Kong 50\n"
        "IBXEUR → IBEX 35\n"
        "JPXJPY → Nikkei 225\n"
        "NDXUSD → NASDAQ 100\n"
        "STXEUR → EURO STOXX 50\n"
        "AXP-OTC → American Express (OTC)\n"
        "BA-OTC → Boeing Company (OTC)\n"
        "FB-OTC → Facebook Inc (OTC)\n"
        "INTC-OTC → Intel (OTC)\n"
        "JNJ-OTC → Johnson & Johnson (OTC)\n"
        "MCD-OTC → McDonald's (OTC)\n"
        "MSFT-OTC → Microsoft (OTC)\n"
        "PFE-OTC → Pfizer Inc (OTC)\n\n"
        f"DM : {DM_USER} 👑"
    )

    responses = {
        "time_conv": f"⏰ **CURRENT TIME**\n🇧🇩 BD: `{bd_now().strftime('%H:%M:%S')}`",
        "pair_list": pair_list_msg
    }

    if data not in ["checker", "otc_fs", "future_signal", "ai_signal", "otc_live", "market_live", "show_loss_candles"]:
        text = responses.get(data, "🚧 This feature is under development.")
        await context.bot.send_message(chat_id=update.effective_chat.id, text=text, parse_mode=constants.ParseMode.MARKDOWN)


# =====================================================================
#  নতুন ফিচার: CHECKER 2.0, PREMIUM EMOJI, LIVE PAYOUTS, CANDLE COLORS,
#  BACKTEST, TREND FILTER, RECENT TREND, NEWS, NEWS FILTER,
#  SWAP C/P, FORMATTER, TEXT FONT
# =====================================================================
MD = constants.ParseMode.MARKDOWN
TOOL_WAIT_SWAP, TOOL_WAIT_FORMAT, TOOL_WAIT_FONT, TOOL_WAIT_CHK2 = range(400, 404)

PAIRS_API_URL = "https://bangladeshitrader.com/chart/api/pairs"
_pairs_cache = {"t": 0, "data": []}


def fetch_pairs_api():
    """Pairs API থেকে সব পেয়ার + payout + খোলা/বন্ধ (৩০ সেকেন্ড ক্যাশ)।"""
    if time.time() - _pairs_cache["t"] < 30 and _pairs_cache["data"]:
        return _pairs_cache["data"]
    r = requests.get(PAIRS_API_URL, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    j = r.json()
    if not j.get("success") or not j.get("data"):
        raise ValueError(j.get("error") or "pairs API error")
    _pairs_cache.update(t=time.time(), data=j["data"])
    return j["data"]


def bot_pair(p) -> str:
    """API নাম (EURCHF_otc) → বটের নাম (EURCHF-OTC)।"""
    s = p["pair"] if isinstance(p, dict) else p
    return s[:-4].upper() + "-OTC" if s.endswith("_otc") else s.upper()


def _open_sorted(data, otc: bool):
    return sorted((p for p in data if p.get("is_open") and bool(p.get("otc")) == otc and (p.get("payout") or 0) > 0),
                  key=lambda p: -p["payout"])


def _split_msg(text: str, limit: int = 3800):
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > limit and cur:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        chunks.append(cur)
    return chunks


TOOL_TITLES = {"candles": "🎨 CANDLE COLORS", "backtest": "🧪 BACKTEST", "trend": "📉 TREND FILTER"}


async def api_pair_names(otc: bool, limit: int = None):
    """শুধু Pairs API থেকে খোলা পেয়ার (payout বেশি আগে)। API ফেল/খালি হলে error দেয়।"""
    data = await asyncio.to_thread(fetch_pairs_api)
    ok = [p for p in data if p["pair"].split("_")[0].isupper()]
    items = _open_sorted(ok, otc)
    if limit:
        items = items[:limit]
    names = [bot_pair(p) for p in items]
    if not names:
        raise ValueError("no open pairs")
    return names


async def _top_pairs(n_otc: int = 8, n_real: int = 4):
    """API থেকে সর্বোচ্চ payout-এর খোলা পেয়ার: [(pair, payout)]। API না পেলে ডিফল্ট তালিকা।"""
    try:
        data = await asyncio.to_thread(fetch_pairs_api)
        # বড়-হাতের নাম ছাড়া (যেমন USCrude) পেয়ার চার্ট API-তে ঝামেলা করতে পারে, তাই বাদ
        ok = [p for p in data if p["pair"].split("_")[0].isupper()]
        otc = [(bot_pair(p), p["payout"]) for p in _open_sorted(ok, True)[:n_otc]]
        real = [(bot_pair(p), p["payout"]) for p in _open_sorted(ok, False)[:n_real]]
        if otc or real:
            return otc, real
    except Exception as e:
        logging.warning("pairs API error: %s", e)
    return [], []


def _pair_keyboard(tool: str, otc, real):
    rows = []
    for group in (otc, real):
        for i in range(0, len(group), 2):
            rows.append([btn(f"{p} {pay}%" if pay else p, f"pk:{tool}:{p}", "primary") for p, pay in group[i:i + 2]])
    return InlineKeyboardMarkup(rows)


def _candle_dir(c):
    try:
        o, cl = float(c["open"]), float(c["close"])
    except (KeyError, TypeError, ValueError):
        return None
    return 1 if cl > o else (-1 if cl < o else 0)


def _sma(vals, n):
    return sum(vals[-n:]) / n if len(vals) >= n else None


def trend_of(candles: list):
    """return (label, emoji, allowed_direction, strength%)"""
    closes = []
    for c in candles:
        try:
            closes.append(float(c["close"]))
        except (KeyError, TypeError, ValueError):
            pass
    fast, slow = _sma(closes, 10), _sma(closes, 30)
    if fast is None or slow is None:
        return "UNKNOWN", "❔", "—", 0
    last20 = [d for d in (_candle_dir(c) for c in candles[-20:]) if d is not None]
    ups = sum(1 for d in last20 if d == 1)
    downs = sum(1 for d in last20 if d == -1)
    diff = (fast - slow) / slow * 100 if slow else 0
    strength = int(100 * max(ups, downs) / max(1, ups + downs))
    if abs(diff) < 0.003 or strength < 55:
        return "SIDEWAYS", "↔️", "NO TRADE", strength
    if diff > 0:
        return "UPTREND", "📈", "CALL", strength
    return "DOWNTREND", "📉", "PUT", strength


# ---------- CHECKER 2.0 (দ্রুত চেক: আজকের তারিখ, UTC+6, MTG 2) ----------
async def checker2_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    msg = (
        "⚡ **CHECKER 2.0 (Quick Check)**\n\n"
        "Send your signal list and I will give the result right away.\n"
        "• Date: Today (🇧🇩 BD)\n• Time Zone: UTC+6:00\n• MTG: 2 Steps\n\n"
        "For another date or time zone, use the normal CHECKER.\n"
        "Example:\n`03:20 EURUSD-OTC CALL`\n`03:22 USDBDT-OTC PUT`\n\nCancel: /cancel"
    )
    await context.bot.send_message(chat_id=update.effective_chat.id, text=msg, parse_mode=MD)
    return TOOL_WAIT_CHK2


async def checker2_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    parsed, skipped = parse_signal_lines(update.message.text or "")
    if not parsed:
        await update.message.reply_text("❌ No valid signals found. Please send Entry Time, Pair and CALL/PUT.")
        return TOOL_WAIT_CHK2
    context.user_data["chk"] = {"signals": parsed, "date": bd_now().date(), "tz": 360, "mtg": 2}
    await run_checker(update.effective_chat.id, context)
    return ConversationHandler.END


# ---------- PREMIUM EMOJI ----------
async def premium_emoji_info(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    pack = AUTO_EMOJI_PACKS[0] if AUTO_EMOJI_PACKS else ""
    sample = " ".join(list(PREMIUM_EMOJI.keys())[:12]) or "—"
    text = (
        "🎁 **PREMIUM EMOJI**\n\n"
        f"✅ Loaded: `{len(PREMIUM_EMOJI)}` Premium emojis\n"
        f"Sample: {sample}\n\n"
        + (f"📦 Pack: https://t.me/addemoji/{pack}\n\n" if pack else "")
        + "ℹ️ All emojis in bot messages and buttons turn into Premium emojis automatically.\n"
        "(Telegram Premium is needed to see them; otherwise normal emojis are shown.)"
    )
    if _is_owner(update):
        text += (
            "\n\n👑 **Owner commands:**\n`/emojipack <name>` add pack\n`/emojilist` list\n"
            "`/removeemoji` remove emoji\n`/setemoji` set manually"
        )
    await context.bot.send_message(chat_id=update.effective_chat.id, text=text, parse_mode=MD,
                                   disable_web_page_preview=True)


# ---------- LIVE PAYOUTS (Pairs API) ----------
def _po_keyboard(active: str):
    def b(label, key):
        return btn(("✅ " if key == active else "") + label, f"po:{key}", "success" if key == active else "primary")
    return InlineKeyboardMarkup([
        [b("OTC", "otc"), b("REAL", "real"), b("TOP 10", "top")],
        [btn("🔄 Refresh", f"po:{active}", "primary")],
    ])


def _po_icon(v):
    return "🟢" if v >= 85 else ("🟡" if v >= 70 else "🟠")


def build_payouts_text(data, mode: str) -> str:
    if mode == "top":
        items = sorted((p for p in data if p.get("is_open") and (p.get("payout") or 0) > 0), key=lambda p: -p["payout"])[:10]
        title = "🏆 TOP 10 PAYOUT"
    elif mode == "real":
        items, title = _open_sorted(data, False), "📈 REAL MARKET PAYOUT"
    else:
        items, title = _open_sorted(data, True), "🌙 OTC PAYOUT"
    lines = [f"💰 **LIVE PAYOUTS — {title}**", "━━━━━━━━━━━━━━━━━━━━"]
    if not items:
        lines.append("No pairs are open right now.")
    for p in items:
        lines.append(f"{_po_icon(p['payout'])} `{bot_pair(p)}` : `{p['payout']}%`")
    closed = sum(1 for p in data if not p.get("is_open"))
    lines.append(f"\n📊 Open: `{len(items)}` | Closed: `{closed}`\n🕒 BD: `{bd_now().strftime('%H:%M:%S')}`")
    return "\n".join(lines)


async def payouts_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    chat_id = update.effective_chat.id
    try:
        data = await asyncio.to_thread(fetch_pairs_api)
        mode = "otc"
        if query.data.startswith("po:"):
            mode = query.data.split(":", 1)[1]
        text = build_payouts_text(data, mode)
    except Exception as e:
        await context.bot.send_message(chat_id=chat_id, text=STB_API_ERROR, parse_mode=MD)
        return
    if query.data.startswith("po:"):
        try:
            await context.bot.edit_message_text(chat_id=chat_id, message_id=query.message.message_id, text=text,
                                                parse_mode=MD, reply_markup=_po_keyboard(mode))
            return
        except BadRequest:
            return      # মেসেজ বদলায়নি (একই ডাটা)
    await context.bot.send_message(chat_id=chat_id, text=text, parse_mode=MD, reply_markup=_po_keyboard(mode))


# ---------- PAIR LIST (Pairs API; না পেলে আগের স্ট্যাটিক তালিকা) ----------
async def pair_list_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    try:
        data = await asyncio.to_thread(fetch_pairs_api)
    except Exception:
        return await handle_buttons(update, context)     # স্ট্যাটিক তালিকা দেখাবে
    await query.answer()
    chat_id = update.effective_chat.id
    cat_names = {"currencies": "💱 CURRENCIES", "crypto": "🪙 CRYPTO", "commodities": "🛢 COMMODITIES", "exotics": "🌍 EXOTICS / INDEX"}
    lines = ["📊 **TRADING PAIRS (LIVE API)**", "━━━━━━━━━━━━━━━━━━━━", "⚠️ Use CHECKER FORMAT for signals",
             "🟢 Open | 🔒 Closed | % = payout", "", f"❤️ **{BRAND}**"]
    for otc in (True, False):
        lines.append(f"\n**{'🌙 OTC' if otc else '📈 REAL'}**")
        for cat, name in cat_names.items():
            items = sorted((p for p in data if bool(p.get("otc")) == otc and p.get("category") == cat),
                           key=lambda p: bot_pair(p))
            if not items:
                continue
            lines.append(f"\n{name}")
            for p in items:
                st = f"🟢 {p['payout']}%" if p.get("is_open") else "🔒"
                lines.append(f"{bot_pair(p)} - {p['display']} {st}")
    lines.append(f"\nTotal: {len(data)} pairs\nDM : {DM_USER} 👑")
    for chunk in _split_msg("\n".join(lines)):
        await context.bot.send_message(chat_id=chat_id, text=chunk, parse_mode=MD)


# ---------- পেয়ার বেছে: CANDLE COLORS / BACKTEST / TREND FILTER ----------
async def tool_pick_pair(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    tool = feature_of(query.data)
    otc, real = await _top_pairs(8, 4)
    if not otc and not real:
        await context.bot.send_message(chat_id=update.effective_chat.id, text=STB_API_ERROR)
        return
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text=f"{TOOL_TITLES[tool]}\n\n📊 Choose a pair (live, highest payout first):",
        reply_markup=_pair_keyboard(tool, otc, real),
    )


async def tool_pair_selected(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    _, tool, pair = query.data.split(":", 2)
    chat_id = update.effective_chat.id
    wait = await context.bot.send_message(chat_id=chat_id, text=f"📡 Fetching API data for `{pair}`...", parse_mode=MD)
    try:
        count = 600 if tool == "backtest" else 100
        candles = await asyncio.to_thread(fetch_candles_from_api, pair, "M1", count, cur_broker(context))
        if tool == "candles":
            text = _candle_colors_text(pair, candles)
        elif tool == "backtest":
            text = _backtest_text(pair, candles)
        else:
            text = _trend_text(pair, candles)
        await wait.delete()
        await context.bot.send_message(chat_id=chat_id, text=text, parse_mode=MD)
    except Exception as e:
        await wait.delete()
        await context.bot.send_message(chat_id=chat_id, text=STB_API_ERROR, parse_mode=MD)


def _candle_colors_text(pair, candles):
    last = candles[-20:]
    icons = {1: "🟢", -1: "🔴", 0: "⚪", None: "❔"}
    rows = []
    for c in last:
        dt = candle_local_datetime(c.get("time"), 360)
        t = dt.strftime("%H:%M") if dt else "--:--"
        rows.append(f"`{t}` {icons[_candle_dir(c)]}")
    dirs = [_candle_dir(c) for c in last]
    g, r = dirs.count(1), dirs.count(-1)
    return (
        f"🎨 **CANDLE COLORS — {pair}**\n(Time: UTC+6, last {len(last)} M1 candles)\n\n"
        + "\n".join(rows)
        + f"\n\n🟢 Green: `{g}`  🔴 Red: `{r}`\n"
        + "Streak: " + "".join(icons[d] for d in dirs)
    )


def _backtest_text(pair, candles):
    """রোলিং উইন্ডোতে বটের নিজস্ব সিগন্যাল লজিক ব্যাকটেস্ট (পরের ক্যান্ডেলে ফলাফল)।"""
    win = tot = mtg1 = mtg2 = 0
    streak = max_loss_streak = 0
    for i in range(30, len(candles) - 3):
        direction, _, _, _ = analyze_signal_from_candles(candles[max(0, i - 80):i])
        if direction is None:
            continue
        is_call = "CALL" in direction
        want = 1 if is_call else -1
        d0 = _candle_dir(candles[i])
        if d0 is None:
            continue
        tot += 1
        if d0 == want:
            win += 1
            streak = 0
        else:
            streak += 1
            max_loss_streak = max(max_loss_streak, streak)
            d1 = _candle_dir(candles[i + 1])
            if d1 == want:
                mtg1 += 1
            else:
                d2 = _candle_dir(candles[i + 2])
                if d2 == want:
                    mtg2 += 1
    if tot == 0:
        return f"❌ `{pair}`: Not enough data for a backtest."
    loss = tot - win - mtg1 - mtg2
    pct = lambda x: f"{x * 100 / tot:.1f}%"
    return (
        f"🧪 **BACKTEST — {pair}**\n"
        f"Data: last `{len(candles)}` M1 candles | Total signals: `{tot}`\n\n"
        f"✅ Direct wins: `{win}` ({pct(win)})\n"
        f"♻️ Wins at MTG-1: `{mtg1}` ({pct(mtg1)})\n"
        f"♻️ Wins at MTG-2: `{mtg2}` ({pct(mtg2)})\n"
        f"❌ Lost all 3 steps: `{loss}` ({pct(loss)})\n\n"
        f"📊 Total wins with MTG-2: `{pct(win + mtg1 + mtg2)}`\n"
        f"🔻 Max losing streak: `{max_loss_streak}`\n\n"
        "⚠️ Past results do not guarantee future results."
    )


def _trend_text(pair, candles):
    label, emoji, allowed, strength = trend_of(candles)
    note = {
        "CALL": "✅ Take only **CALL** signals, avoid PUT.",
        "PUT": "✅ Take only **PUT** signals, avoid CALL.",
    }.get(allowed, "⛔ Trend is not clear, better not to trade now.")
    return (
        f"📉 **TREND FILTER — {pair}**\n\n"
        f"{emoji} Trend: `{label}`\n💪 Strength: `{strength}%`\n🎯 Allowed direction: `{allowed}`\n"
        f"💹 Last close: `{candles[-1].get('close', 'N/A')}`\n\n{note}"
    )


# ---------- RECENT TREND (একসাথে অনেক পেয়ার) ----------
async def recent_trend_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    chat_id = update.effective_chat.id
    wait = await context.bot.send_message(chat_id=chat_id, text="📡 Scanning recent trend of all pairs...")
    otc, real = await _top_pairs(8, 3)
    pairs = [p for p, _ in otc] + [p for p, _ in real]
    if bd_now().weekday() in (5, 6):
        pairs = [p for p, _ in otc]
    if not pairs:
        await wait.delete()
        await context.bot.send_message(chat_id=chat_id, text=STB_API_ERROR)
        return

    async def one(p):
        try:
            c = await asyncio.to_thread(fetch_candles_from_api, p, "M1", 60, cur_broker(context))
            return p, trend_of(c), None
        except Exception as e:
            return p, None, e

    results = await asyncio.gather(*(one(p) for p in pairs))
    lines = ["🕒 **RECENT TREND (M1)**", "━━━━━━━━━━━━━━━━━━━━"]
    for p, t, err in results:
        if err or t is None:
            lines.append(f"❔ `{p}` → no data")
        else:
            lines.append(f"{t[1]} `{p}` : `{t[0]}` ({t[3]}%) | `{t[2]}`")
    lines.append(f"\n🕒 BD: `{bd_now().strftime('%H:%M:%S')}`")
    await wait.delete()
    await context.bot.send_message(chat_id=chat_id, text="\n".join(lines), parse_mode=MD)


# ---------- NEWS / NEWS FILTER ----------
NEWS_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
_news_cache = {"t": 0, "data": []}


def _load_news():
    if time.time() - _news_cache["t"] < 600 and _news_cache["data"]:
        return _news_cache["data"]
    r = requests.get(NEWS_URL, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    out = []
    for e in r.json():
        try:
            dt = datetime.fromisoformat(e["date"]).astimezone(timezone.utc).replace(tzinfo=None) + timedelta(hours=6)
        except Exception:
            continue
        out.append({"dt": dt, "title": e.get("title", ""), "cur": e.get("country", ""), "impact": e.get("impact", "")})
    _news_cache.update(t=time.time(), data=out)
    return out


async def news_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    chat_id = update.effective_chat.id
    try:
        items = await asyncio.to_thread(_load_news)
        today = bd_now().date()
        todays = sorted((n for n in items if n["dt"].date() == today and n["impact"] in ("High", "Medium")),
                        key=lambda n: n["dt"])
        if not todays:
            text = "📰 **NEWS**\n\nNo important (High/Medium) news today. ✅"
        else:
            lines = [f"📰 **TODAY NEWS** ({today.strftime('%d.%m.%Y')}, 🇧🇩 BD)", "━━━━━━━━━━━━━━━━━━━━"]
            for n in todays[:25]:
                ic = "🔴" if n["impact"] == "High" else "🟠"
                lines.append(f"{ic} `{n['dt'].strftime('%H:%M')}` **{n['cur']}** — {n['title']}")
            lines.append("\n🔴 High  🟠 Medium")
            text = "\n".join(lines)
    except Exception as e:
        text = STB_API_ERROR
    await context.bot.send_message(chat_id=chat_id, text=text, parse_mode=MD)


async def news_filter_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    chat_id = update.effective_chat.id
    try:
        items = await asyncio.to_thread(_load_news)
        now = bd_now()
        high = sorted((n for n in items if n["impact"] == "High" and n["dt"].date() == now.date()), key=lambda n: n["dt"])
        if not high:
            text = "🚫 **NEWS FILTER**\n\nNo High-impact news today. Safe to trade. ✅"
        else:
            lines = ["🚫 **NEWS FILTER — NO TRADE ZONE**", "(Avoid ±30 minutes around High-impact news, BD time)", "━━━━━━━━━━━━━━━━━━━━"]
            blocked = False
            for n in high:
                s, e = n["dt"] - timedelta(minutes=30), n["dt"] + timedelta(minutes=30)
                active = s <= now <= e
                blocked = blocked or active
                lines.append(f"{'⛔' if active else '🔴'} `{s.strftime('%H:%M')}–{e.strftime('%H:%M')}` **{n['cur']}** {n['title']}")
            lines.append("\n" + ("⛔ **News zone is active now — do not trade!**" if blocked else "✅ No news zone right now."))
            text = "\n".join(lines)
    except Exception as e:
        text = STB_API_ERROR
    await context.bot.send_message(chat_id=chat_id, text=text, parse_mode=MD)


# ---------- SWAP C/P ----------
async def swap_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text="♻️ **SWAP C/P**\n\nSend your signal list and I will swap every CALL ↔ PUT (including 🟢 ↔ 🔴).\nCancel: /cancel",
        parse_mode=MD)
    return TOOL_WAIT_SWAP


_SWAP_MAP = {"CALL": "PUT", "PUT": "CALL", "BUY": "SELL", "SELL": "BUY", "UP": "DOWN", "DOWN": "UP",
             "🟢": "🔴", "🔴": "🟢", "🔼": "🔽", "🔽": "🔼", "⬆": "⬇", "⬇": "⬆"}


def _swap_repl(m):
    w = m.group(0)
    new = _SWAP_MAP.get(w.upper(), _SWAP_MAP.get(w))
    if new is None:
        return w
    if w.isupper() or not w.isalpha():
        return new
    return new.capitalize() if w[0].isupper() else new.lower()


async def swap_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text or ""
    swapped = re.sub(r"\b(?:CALL|PUT|BUY|SELL|UP|DOWN)\b|[🟢🔴🔼🔽⬆⬇]", _swap_repl, text, flags=re.IGNORECASE)
    if swapped == text:
        await update.message.reply_text("❌ No CALL/PUT found. Please send the list again.")
        return TOOL_WAIT_SWAP
    await update.message.reply_text(f"♻️ **SWAPPED:**\n```\n{swapped.replace('`', chr(39))}\n```", parse_mode=MD)
    return ConversationHandler.END


# ---------- FORMATTER (সিগন্যাল টাইম ২ মিনিট পিছানো) ----------
FORMATTER_BACK_MIN = 2   # কত মিনিট পিছাবে
# UTC+6:00 জাতীয় টাইম জোন অপরিবর্তিত থাকবে, শুধু সিগন্যাল টাইম বদলাবে
_FMT_TIME_RE = re.compile(
    r"(?P<tz>(?:UTC|GMT)\s*[+-]?\s*\d{1,2}(?::?\d{2})?)"
    r"|(?<![\d:])(?P<h>[01]?\d|2[0-3]):(?P<m>[0-5]\d)(?!\d)",
    re.IGNORECASE)


def shift_signal_times(text: str, minutes: int = FORMATTER_BACK_MIN):
    """লিস্টের সব টাইম পিছিয়ে দেয়, বাকি লেখা হুবহু রাখে। return (new_text, count)"""
    count = 0

    def repl(m):
        nonlocal count
        if m.group("tz"):
            return m.group(0)
        count += 1
        total = (int(m.group("h")) * 60 + int(m.group("m")) - minutes) % 1440
        return f"{total // 60:02d}:{total % 60:02d}"

    return _FMT_TIME_RE.sub(repl, bn_to_en(text)), count


async def formatter_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text=("📝 **FORMATTER**\n\nSend your signal list and I will move every signal time "
              f"{FORMATTER_BACK_MIN} minutes back.\n"
              "Example:\n`M1;NZDUSD-OTC;22:25;CALL`\n➡️ `M1;NZDUSD-OTC;22:23;CALL`\n\nCancel: /cancel"),
        parse_mode=MD)
    return TOOL_WAIT_FORMAT


async def formatter_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    shifted, count = shift_signal_times(update.message.text or "")
    if not count:
        await update.message.reply_text("❌ No signal time found. Please send the list again.")
        return TOOL_WAIT_FORMAT
    # লিস্ট বড় হলে ভাগ করে পাঠানো হবে
    for chunk in _split_msg(shifted.replace("`", "'"), 3500):
        await update.message.reply_text(f"```\n{chunk.rstrip()}\n```", parse_mode=MD)
    await update.message.reply_text(f"✅ {count} signal times moved {FORMATTER_BACK_MIN} minutes back.")
    return ConversationHandler.END


# ---------- TEXT FONT ----------
def _shift(text, upper, lower, digit=None):
    out = []
    for ch in text:
        if "A" <= ch <= "Z" and upper:
            out.append(chr(upper + ord(ch) - 65))
        elif "a" <= ch <= "z" and lower:
            out.append(chr(lower + ord(ch) - 97))
        elif "0" <= ch <= "9" and digit:
            out.append(chr(digit + ord(ch) - 48))
        else:
            out.append(ch)
    return "".join(out)


_SMALLCAPS = dict(zip("abcdefghijklmnopqrstuvwxyz", "ᴀʙᴄᴅᴇғɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢ"))


def make_fonts(t: str):
    return [
        ("𝗕𝗼𝗹𝗱", _shift(t, 0x1D5D4, 0x1D5EE, 0x1D7EC)),
        ("𝘐𝘵𝘢𝘭𝘪𝘤", _shift(t, 0x1D608, 0x1D622)),
        ("𝘽𝙤𝙡𝙙 𝙄𝙩𝙖𝙡𝙞𝙘", _shift(t, 0x1D63C, 0x1D656)),
        ("𝙼𝚘𝚗𝚘", _shift(t, 0x1D670, 0x1D68A, 0x1D7F6)),
        ("𝕱𝖗𝖆𝖐𝖙𝖚𝖗", _shift(t, 0x1D56C, 0x1D586)),
        ("𝔻𝕠𝕦𝕓𝕝𝕖-𝕊𝕥𝕣𝕦𝕔𝕜", _shift(t, 0x1D538, 0x1D552, 0x1D7D8)),
        ("𝓢𝓬𝓻𝓲𝓹𝓽", _shift(t, 0x1D4D0, 0x1D4EA)),
        ("Ⓒⓘⓡⓒⓛⓔⓓ", "".join(chr(0x24B6 + ord(c) - 65) if "A" <= c <= "Z" else chr(0x24D0 + ord(c) - 97) if "a" <= c <= "z" else c for c in t)),
        ("sᴍᴀʟʟ ᴄᴀᴘs", "".join(_SMALLCAPS.get(c.lower(), c) if c.isalpha() else c for c in t)),
        ("🅂🅀🅄🄰🅁🄴", "".join(chr(0x1F130 + ord(c.upper()) - 65) if c.isalpha() and c.isascii() else c for c in t)),
    ]


async def font_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text="✍️ **TEXT FONT**\n\nSend the text you want to style (in English).\nCancel: /cancel",
        parse_mode=MD)
    return TOOL_WAIT_FONT


async def font_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip().replace("`", "'")
    if not text or len(text) > 200:
        await update.message.reply_text("❌ Please send text of 1–200 characters.")
        return TOOL_WAIT_FONT
    lines = ["✍️ **TEXT FONT** (tap to copy)\n"]
    for name, styled in make_fonts(text):
        lines.append(f"{name}\n`{styled}`\n")
    await update.message.reply_text("\n".join(lines), parse_mode=MD)
    return ConversationHandler.END



# ---------- TIME CONVERTER (সিগন্যাল লিস্টের টাইম জোন বদলানো) ----------
TOOL_WAIT_TCL, TOOL_WAIT_TCZ = range(404, 406)
SESSION_ENDED_TC = "⌛ Session expired. Please press TIME CONVERTER again."
_TZ_TOKEN_RE = re.compile(r"(?:UTC|GMT)\s*[+-]?\s*\d{1,2}(?::?\d{2})?", re.IGNORECASE)


def _tc_keyboard():
    opts = [("🇧🇩 Bangladesh (UTC+6)", 360), ("🇵🇰 Pakistan (UTC+5)", 300),
            ("🇧🇷 Brazil (UTC-3)", -180), ("🇮🇳 India (UTC+5:30)", 330)]
    btns = [btn(label, f"tc_tz:{v}", "primary") for label, v in opts]
    return InlineKeyboardMarkup([btns[0:2], btns[2:4]])


def convert_signal_list(raw: str, tz_to: int):
    """সিগন্যাল লিস্টের সময়গুলো tz_to (মিনিট) এ বদলায়। (টেক্সট, বদলানো সময়ের সংখ্যা, tz_from, দিন বদলেছে কিনা)।
    লিস্টে 'Timezone: UTC +6:00' লাইন থাকলে সেটাই সোর্স টাইম জোন, না থাকলে UTC+6।"""
    lines = bn_to_en(raw).splitlines()
    tz_from = 360
    for ln in lines:
        if re.search(r"time\s*zone", ln, re.IGNORECASE):
            m = _TZ_TOKEN_RE.search(ln)
            if m:
                v = parse_tz_offset(m.group(0))
                if v is not None:
                    tz_from = v
            break
    delta = tz_to - tz_from
    state = {"count": 0, "day": False}

    def shift(m):
        total = int(m.group(1)) * 60 + int(m.group(2)) + delta
        if total // 1440 != 0:
            state["day"] = True
        total %= 1440
        state["count"] += 1
        return f"{total // 60:02d}:{total % 60:02d}"

    sign = "+" if tz_to >= 0 else "-"
    hh, mm = divmod(abs(tz_to), 60)
    new_tz = f"UTC {sign}{hh}:{mm:02d}"
    out = []
    for ln in lines:
        if re.search(r"time\s*zone", ln, re.IGNORECASE):
            ln = _TZ_TOKEN_RE.sub(new_tz, ln)
        else:
            ln = TIME_RE.sub(shift, ln)
        out.append(ln)
    return "\n".join(out), state["count"], tz_from, state["day"]


async def timeconv_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    context.user_data.pop("tc", None)
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text=("⏰ **TIME CONVERTER**\n\nSend your signal list (generated in UTC+6) and I will convert it to any time zone you choose.\n"
              "Cancel: /cancel"),
        parse_mode=MD)
    return TOOL_WAIT_TCL


async def timeconv_receive_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text or ""
    if not TIME_RE.search(bn_to_en(text)):
        await update.message.reply_text("❌ No time found in your message. Please send the signal list.")
        return TOOL_WAIT_TCL
    context.user_data["tc"] = {"text": text}
    await update.message.reply_text(
        "🌐 Which time zone do you want to convert to?\n\nTap a button or type it, e.g. +6, -3, +5:30",
        reply_markup=_tc_keyboard())
    return TOOL_WAIT_TCZ


async def _timeconv_finish(chat_id, context, tz: int):
    tc = context.user_data.pop("tc", None)
    if not tc:
        await context.bot.send_message(chat_id=chat_id, text=SESSION_ENDED_TC)
        return
    out, count, tz_from, day_changed = convert_signal_list(tc["text"], tz)
    head = f"⏰ **TIME CONVERTER**\n🌐 {fmt_tz(tz_from)} → {fmt_tz(tz)} ({count} times converted)"
    chunks = _split_msg(out.replace("`", "'"), 3500)
    for i, ch in enumerate(chunks):
        body = f"```\n{ch.strip()}\n```"
        await context.bot.send_message(chat_id=chat_id, text=(head + "\n\n" if i == 0 else "") + body, parse_mode=MD)
    if day_changed:
        await context.bot.send_message(chat_id=chat_id, text="ℹ️ Some times moved to the previous/next day in the new time zone.")


async def timeconv_tz_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not context.user_data.get("tc"):
        await query.edit_message_text(SESSION_ENDED_TC)
        return ConversationHandler.END
    tz = int(query.data.split(":", 1)[1])
    await query.edit_message_text(f"🌐 Time Zone: {fmt_tz(tz)}")
    await _timeconv_finish(update.effective_chat.id, context, tz)
    return ConversationHandler.END


async def timeconv_tz_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.user_data.get("tc"):
        await update.message.reply_text(SESSION_ENDED_TC)
        return ConversationHandler.END
    tz = parse_tz_offset(update.message.text or "")
    if tz is None:
        await update.message.reply_text("❌ Invalid time zone. Example: +6, -3, +5:30")
        return TOOL_WAIT_TCZ
    await update.message.reply_text(f"🌐 Time Zone: {fmt_tz(tz)}")
    await _timeconv_finish(update.effective_chat.id, context, tz)
    return ConversationHandler.END


# ---------- ব্রোকার সিলেকশন গেট ----------
def broker_keyboard(feature: str):
    btns = [btn(f"{b['emoji']} {b['name']}", f"bk:{k}:{feature}", "primary") for k, b in BROKERS.items()]
    return InlineKeyboardMarkup([btns[i:i + 2] for i in range(0, len(btns), 2)])


async def broker_gate(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ফিচার বাটনে চাপলে আগে ব্রোকার জিজ্ঞেস করে; ব্রোকার বেছে নিলে ফিচারের হ্যান্ডলারে যেতে দেয়।"""
    q = update.callback_query
    data = q.data or ""

    if data in BROKER_FEATURES:
        await q.answer()
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text=f"{BROKER_FEATURES[data]}\n\n🏦 **Which broker do you want to use?**\nChoose from the buttons below:",
            parse_mode=MD,
            reply_markup=broker_keyboard(data),
        )
        raise ApplicationHandlerStop

    parts = data.split(":", 2)
    if len(parts) == 3 and parts[1] in BROKERS and parts[2] in BROKER_FEATURES:
        context.user_data["broker"] = parts[1]
        try:
            await q.edit_message_text(f"🏦 Broker: **{BROKERS[parts[1]]['name']}**", parse_mode=MD)
        except Exception:
            pass
        return          # এবার ফিচারের নিজের হ্যান্ডলার চলবে
    await q.answer("❌ Invalid button", show_alert=False)
    raise ApplicationHandlerStop


BUILD_TAG = "market-live-photo-v3+admin"


# =====================================================================
#  API KEY আপডেট (শুধু এডমিন):  /setkey নতুন_KEY   |   /mykey
# =====================================================================
# Railway-তে Volume থাকলে DATA_DIR এ তার mount path দিন (যেমন /data)
API_KEY_FILE = os.path.join(os.getenv("DATA_DIR") or _BASE_DIR, "api_key.json")


def load_api_key():
    """আগে /setkey দিয়ে সেভ করা key থাকলে সেটিই ব্যবহার হবে।"""
    global CHART_API_KEY
    try:
        with open(API_KEY_FILE, encoding="utf-8") as f:
            saved = json.load(f).get("key")
        if saved:
            CHART_API_KEY = saved
    except FileNotFoundError:
        pass
    except Exception as e:
        logging.warning("api_key.json পড়া যায়নি: %s", e)


def _mask_key(key: str) -> str:
    return f"{key[:6]}****{key[-4:]}" if len(key) > 10 else "****"


async def cmd_setkey(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global CHART_API_KEY
    if not await _owner_only(update):
        return
    chat_id = update.effective_chat.id

    async def say(text):
        await context.bot.send_message(chat_id=chat_id, text=text)

    try:
        await update.message.delete()          # key যেন চ্যাটে থেকে না যায়
    except Exception:
        pass
    if update.effective_chat.type != "private":
        await say("⚠️ Please use this command in the bot's private chat.")
        return
    if not context.args or any(len(k) < 6 for k in context.args):
        await say("Usage: /setkey followed by your real API key(s)")
        return

    for key in context.args:
        CHART_API_KEY = key.strip()
        pool_add(CHART_API_KEY)
    await say(f"🔑 {len(context.args)} key(s) added.\n\n{pool_status()}")


async def cmd_delkey(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _owner_only(update):
        return
    ok = bool(context.args) and context.args[0].isdigit() and pool_remove(int(context.args[0]))
    await update.message.reply_text(
        ("🗑 Removed.\n\n" if ok else "Usage: /delkey NUMBER\n\n") + pool_status())


async def cmd_mykey(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _owner_only(update):
        return
    await update.message.reply_text(f"🔑 API keys (used this minute)\n\n{pool_status()}")


# =====================================================================
#  UPDATE: টপ ১০ পেয়ার বাটন + FUTURE SIGNAL এ একাধিক পেয়ার সিলেক্ট
# =====================================================================
import contextvars

_forced_pair = contextvars.ContextVar("forced_pair", default=None)
_orig_api_pair_names = api_pair_names
_orig_real_live = real_live_signal
_orig_otc_live = otc_live_signal
_orig_handle_buttons = handle_buttons


async def api_pair_names(otc: bool, limit: int = None):
    """ইউজার পেয়ার বেছে নিলে সেটিই ফেরত যাবে।"""
    forced = _forced_pair.get()
    if forced:
        return [forced]
    return await _orig_api_pair_names(otc, limit)


PAIRS_PER_PAGE = 20


async def open_pairs(otc: bool):
    """[(pair, payout)] সব খোলা পেয়ার (payout বেশি আগে)। রিয়েল মার্কেট খোলা থাকলে সেই পেয়ারের OTC বাদ।"""
    data = await asyncio.to_thread(fetch_pairs_api)
    data = [p for p in data if p["pair"].split("_")[0].isupper()]
    items = _open_sorted(data, otc)
    if otc:
        real_open = {p["pair"].upper() for p in data if p.get("is_open") and not p.get("otc")}
        items = [p for p in items if p["pair"].split("_")[0].upper() not in real_open]
    return [(bot_pair(p), p["payout"]) for p in items]


async def top10_pairs(otc: bool):
    """[(pair, payout)] টপ ১০। রিয়েল মার্কেট খোলা থাকলে সেই পেয়ারের OTC বাদ।"""
    return (await open_pairs(otc))[:10]


def _rows(buttons):
    return [buttons[i:i + 2] for i in range(0, len(buttons), 2)]


def _page_slice(pairs, page: int):
    """(এই পেজের পেয়ার, ক্ল্যাম্প করা পেজ, মোট পেজ)"""
    total = max(1, -(-len(pairs) // PAIRS_PER_PAGE))
    page = max(0, min(page, total - 1))
    return pairs[page * PAIRS_PER_PAGE:(page + 1) * PAIRS_PER_PAGE], page, total


def _nav_row(prefix, page, total):
    row = []
    if page > 0:
        row.append(btn("⬅ Prev", f"{prefix}{page - 1}", "primary"))
    row.append(btn(f"{page + 1}/{total}", "noop", None))
    if page < total - 1:
        row.append(btn("Next ➡", f"{prefix}{page + 1}", "primary"))
    return row


def _live_keyboard(kind, pairs, page=None):
    """page=None → টপ ১০ + 'সব পেয়ার' বাটন; page=n → সব খোলা পেয়ারের n নম্বর পেজ।"""
    if page is None:
        buttons = [btn(f"{p} {pay}%", f"lv:{kind}:{p}", "primary") for p, pay in pairs[:10]]
        rows = _rows(buttons)
        if len(pairs) > 10:
            rows.append([btn(f"📋 ALL OPEN PAIRS ({len(pairs)})", f"lva:{kind}:0", "success")])
        return InlineKeyboardMarkup(rows), None
    chunk, page, total = _page_slice(pairs, page)
    rows = _rows([btn(f"{p} {pay}%", f"lv:{kind}:{p}", "primary") for p, pay in chunk])
    if total > 1:
        rows.append(_nav_row(f"lva:{kind}:", page, total))
    rows.append([btn("🔟 TOP 10", f"lvt:{kind}", "primary")])
    return InlineKeyboardMarkup(rows), (page, total)


# ---------- MARKET LIVE / OTC LIVE ----------
async def _show_live_pairs(update, context, otc: bool):
    await update.callback_query.answer()
    chat_id = update.effective_chat.id
    if not otc and bd_now().weekday() in (5, 6):
        await context.bot.send_message(chat_id=chat_id, text="❌ The real market is closed now.")
        return
    try:
        pairs = await open_pairs(otc)
    except Exception:
        pairs = []
    if not pairs:
        await context.bot.send_message(chat_id=chat_id, text=STB_API_ERROR)
        return
    kind = "o" if otc else "r"
    markup, _ = _live_keyboard(kind, pairs)
    await context.bot.send_message(chat_id=chat_id, text="📊 Choose a pair (top 10 by payout):",
                                   reply_markup=markup)


async def real_live_signal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _show_live_pairs(update, context, False)


async def otc_live_signal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _show_live_pairs(update, context, True)


# ---------- FUTURE SIGNAL (একাধিক পেয়ার) ----------
def _fs_visible(context):
    """এই মুহূর্তে স্ক্রিনে দেখানো পেয়ার, (পেজ, মোট পেজ বা None)।"""
    pool = context.user_data.get("fs_pool", [])
    view = context.user_data.get("fs_view", "top")
    if view == "top":
        return pool[:10], None
    chunk, page, total = _page_slice(pool, int(view))
    context.user_data["fs_view"] = page
    return chunk, (page, total)


def _fs_keyboard(context):
    selected = context.user_data.get("fs_sel", [])
    pool = context.user_data.get("fs_pool", [])
    visible, pg = _fs_visible(context)
    buttons = [btn(f"{'✅ ' if p in selected else ''}{p} {pay}%", f"fsp:{p}",
                   "success" if p in selected else "primary")
               for p, pay in visible]
    rows = _rows(buttons)
    if pg and pg[1] > 1:
        rows.append(_nav_row("fsp:PG:", pg[0], pg[1]))
    rows.append([btn("Select all" if pg is None else "Select page", "fsp:ALL", None),
                 btn("Clear", "fsp:NONE", "danger")])
    if pg is None:
        if len(pool) > 10:
            rows.append([btn(f"📋 ALL OPEN PAIRS ({len(pool)})", "fsp:VIEWALL", "primary")])
    else:
        rows.append([btn("🔟 TOP 10", "fsp:TOP", "primary")])
    rows.append([btn(f"DONE ({len(selected)})", "fsp:DONE", "success")])
    return InlineKeyboardMarkup(rows)


async def fs_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    chat_id = update.effective_chat.id
    mode = "real" if feature_of(query.data) == "future_signal" else "otc"
    if mode == "real" and bd_now().weekday() in (5, 6):
        await context.bot.send_message(chat_id=chat_id, text="❌ The real market is closed now.")
        return ConversationHandler.END
    try:
        pairs = await open_pairs(mode == "otc")
    except Exception:
        pairs = []
    if not pairs:
        await context.bot.send_message(chat_id=chat_id, text=STB_API_ERROR)
        return ConversationHandler.END
    context.user_data.update(mode=mode, fs_pool=pairs, fs_list=pairs[:10], fs_sel=[], fs_view="top")
    await context.bot.send_message(chat_id=chat_id,
                                   text="📊 Select one or more pairs, then tap DONE:",
                                   reply_markup=_fs_keyboard(context))
    return START_TIME


async def get_start_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.user_data.get("fs_sel"):
        await update.message.reply_text("❌ Please select pairs from the buttons above first.")
        return START_TIME
    context.user_data["start_time"] = bn_to_en(update.message.text).strip()
    await update.message.reply_text("🔹 Send END time (HH:MM)\nExample: 17:00")
    return END_TIME


async def get_days_count(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mode = context.user_data.get("mode", "otc")
    now = bd_now()
    try:
        s = datetime.strptime(context.user_data["start_time"], "%H:%M")
        e = datetime.strptime(bn_to_en(context.user_data["end_time"]).strip(), "%H:%M")
    except (KeyError, ValueError):
        await update.message.reply_text("❌ Invalid format! Please use HH:MM.")
        return ConversationHandler.END
    start_dt = now.replace(hour=s.hour, minute=s.minute, second=0, microsecond=0)
    end_dt = now.replace(hour=e.hour, minute=e.minute, second=0, microsecond=0)
    if end_dt <= start_dt:
        end_dt += timedelta(days=1)

    wait = await update.message.reply_text("🌀 Analyzing the selected pairs...")
    found, skipped = [], []
    sem = asyncio.Semaphore(5)
    broker_key = cur_broker(context)

    async def _analyze(p):
        async with sem:
            try:
                candles = await asyncio.to_thread(fetch_candles_from_api, p, "M1", 100, broker_key)
                return p, analyze_strategy(candles)["direction"]
            except Exception:
                return p, None

    for p, direction in await asyncio.gather(*(_analyze(x) for x in context.user_data.get("fs_sel", []))):
        if direction:
            found.append((p, direction))
        else:
            skipped.append(p)
    await wait.delete()
    if not found:
        await update.message.reply_text("⏸ No signal on the selected pairs right now.")
        return ConversationHandler.END

    lines, t, i = [], start_dt, 0
    while t < end_dt and len(lines) < 20:
        p, direction = found[i % len(found)]
        lines.append(f"M1;{p};{t.strftime('%H:%M')};{direction}")
        t += timedelta(minutes=random.randint(2, 12))     # নির্দিষ্ট দূরত্ব নয়, প্রতিবার আলাদা গ্যাপ
        i += 1
    header = "REAL MARKET SIGNALS" if mode == "real" else "OTC FUTURE SIGNALS"
    body = "\n".join(lines)
    text = (f"```\n✅ {header}\n🌈 PREMIUM SIGNALS {BRAND}\n📅 Date: {start_dt.strftime('%d.%m.%Y')}\n"
            f"🌐 Timezone: UTC +6:00\n\n{body}\n```")
    if skipped:
        text += "\n⏸ No signal: " + ", ".join(skipped)
    await update.message.reply_text(text, parse_mode=constants.ParseMode.MARKDOWN)
    return ConversationHandler.END


# ---------- নতুন বাটনগুলোর হ্যান্ডলার ----------
async def handle_buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data or ""

    if data == "noop":
        await query.answer()
        return

    if data.startswith("lva:") or data.startswith("lvt:"):
        await query.answer()
        parts = data.split(":")
        kind = parts[1]
        try:
            pairs = await open_pairs(kind == "o")
        except Exception:
            pairs = []
        if not pairs:
            await context.bot.send_message(chat_id=update.effective_chat.id, text=STB_API_ERROR)
            return
        if parts[0] == "lvt":
            markup, _ = _live_keyboard(kind, pairs)
            text = "📊 Choose a pair (top 10 by payout):"
        else:
            markup, pg = _live_keyboard(kind, pairs, int(parts[2]))
            text = f"📋 All open pairs ({len(pairs)}) — page {pg[0] + 1}/{pg[1]}\nChoose a pair:"
        try:
            await query.edit_message_text(text, reply_markup=markup)
        except BadRequest:
            pass
        return

    if data.startswith("lv:"):
        _, kind, pair = data.split(":", 2)
        token = _forced_pair.set(pair)
        try:
            await (_orig_otc_live if kind == "o" else _orig_real_live)(update, context)
        finally:
            _forced_pair.reset(token)
        return

    if data.startswith("fsp:"):
        choice = data[4:]
        selected = context.user_data.setdefault("fs_sel", [])
        names = [p for p, _ in context.user_data.get("fs_pool", [])]
        if not names:
            await query.answer("Session expired, please start again from the menu.", show_alert=True)
            return
        if choice == "DONE":
            if not selected:
                await query.answer("Please select at least 1 pair.", show_alert=True)
                return
            await query.answer()
            await query.edit_message_text("✅ Selected: " + ", ".join(selected))
            await context.bot.send_message(chat_id=update.effective_chat.id,
                                           text="🔹 Send START time (HH:MM)\nExample: 09:00")
            return
        await query.answer()
        before = list(selected)
        if choice in ("VIEWALL", "TOP") or choice.startswith("PG:"):
            context.user_data["fs_view"] = ("top" if choice == "TOP"
                                            else 0 if choice == "VIEWALL" else int(choice[3:]))
            try:
                await query.edit_message_reply_markup(reply_markup=_fs_keyboard(context))
            except BadRequest:
                pass
            return
        if choice == "ALL":
            visible, _pg = _fs_visible(context)
            for p, _pay in visible:
                if p not in selected:
                    selected.append(p)
        elif choice == "NONE":
            selected.clear()
        elif choice in selected:
            selected.remove(choice)
        elif choice in names:
            selected.append(choice)
        if selected != before:
            await query.edit_message_reply_markup(reply_markup=_fs_keyboard(context))
        return

    if feature_of(data) in ("otc_fs", "future_signal"):
        await fs_start(update, context)
        return

    await _orig_handle_buttons(update, context)


# =====================================================================
#  ADMIN PANEL  —  শুধু OWNER_ID ব্যবহার করতে পারবে:  /admin
#  Users (list/search/per-user features) • Broadcast (schedule + report)
#  Bot Control • Stats • Activity Log • Backup
# =====================================================================
import sqlite3
import threading
import csv
import zipfile
import tempfile
import traceback
from telegram.error import Forbidden, RetryAfter, TelegramError
from telegram.ext import TypeHandler

ADM_DB_FILE = os.path.join(os.getenv("DATA_DIR") or _BASE_DIR, "admin.db")
ADM_TZ = timezone(timedelta(hours=6))          # Bangladesh time (UTC+6)
ADM_PAGE = 8                                   # ইউজার লিস্টে প্রতি পেজে কতজন
ADM_LOG_PAGE = 15                              # অ্যাক্টিভিটি লগে প্রতি পেজে কতটি
ADM_DEFAULT_MAINT_MSG = "🛠 The bot is under maintenance. Please try again later."
ADM_DEFAULT_LOGIN_USER = os.getenv("LOGIN_USER") or "SWIFT AI"
ADM_DEFAULT_LOGIN_PASS = os.getenv("LOGIN_PASS") or "SWIFT_TOP1"

# মেনুর সব ফিচার (callback নাম → লেবেল)। এগুলোই অন/অফ করা যায়।
ADM_FEATURES = {
    "checker": "🔍 CHECKER", "checker2": "⚡ CHECKER 2.0", "ai_signal": "🤖 AI SIGNAL",
    "future_signal": "📈 REAL FUTURE", "otc_fs": "📊 OTC FUTURE", "emoji": "🎁 PREMIUM EMOJI",
    "market_live": "📺 MARKET LIVE", "otc_live": "📡 OTC LIVE", "payouts": "💰 LIVE PAYOUTS",
    "candles": "🎨 CANDLE COLORS", "backtest": "🧪 BACKTEST", "trend": "📉 TREND FILTER",
    "recent_trend": "🕒 RECENT TREND", "pair_list": "📋 PAIR LIST", "news": "📰 NEWS",
    "news_filter": "🚫 NEWS FILTER", "swap": "♻️ SWAP C/P", "formatter": "📝 FORMATTER",
    "time_conv": "⏰ TIME CONVERTER", "text_font": "✍️ TEXT FONT",
    "yourbot": "🤖 YOUR BOT",
}
ADM_SEGMENTS = {
    "all": "👥 All users", "t": "🟢 Active today", "w": "📅 Active last 7 days",
    "i": "😴 Inactive 30+ days", "ids": "🎯 Selected IDs",
}

_adm_lock = threading.RLock()
_adm_db = None
_adm_cache = {"maint": False, "feat_off": set(), "broker_off": set(), "user_off": {}}
_adm_seen = {}
_adm_tasks = set()
_adm_counter = {"log": 0, "err": 0}


# ---------------------------------------------------------------------
#  ডাটাবেস
# ---------------------------------------------------------------------
def adm_db():
    global _adm_db
    if _adm_db is None:
        with _adm_lock:
            if _adm_db is None:
                os.makedirs(os.path.dirname(ADM_DB_FILE) or ".", exist_ok=True)
                con = sqlite3.connect(ADM_DB_FILE, check_same_thread=False)
                con.execute("PRAGMA journal_mode=WAL")
                con.execute("PRAGMA synchronous=NORMAL")
                con.executescript("""
                CREATE TABLE IF NOT EXISTS users(
                    user_id INTEGER PRIMARY KEY, username TEXT, name TEXT,
                    first_seen INTEGER, last_seen INTEGER,
                    blocked INTEGER DEFAULT 0, uses INTEGER DEFAULT 0);
                CREATE INDEX IF NOT EXISTS ix_users_last ON users(last_seen);
                CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
                CREATE TABLE IF NOT EXISTS user_off(
                    user_id INTEGER, feature TEXT, PRIMARY KEY(user_id, feature));
                CREATE TABLE IF NOT EXISTS usage(
                    day TEXT, feature TEXT, cnt INTEGER DEFAULT 0, PRIMARY KEY(day, feature));
                CREATE TABLE IF NOT EXISTS activity(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, user_id INTEGER,
                    name TEXT, action TEXT);
                CREATE INDEX IF NOT EXISTS ix_act_user ON activity(user_id);
                CREATE TABLE IF NOT EXISTS errors(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, user_id INTEGER, msg TEXT);
                CREATE TABLE IF NOT EXISTS signal_stats(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, user_id INTEGER,
                    broker TEXT, pair TEXT, result TEXT);
                CREATE TABLE IF NOT EXISTS broadcasts(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, created INTEGER, run_at INTEGER,
                    segment TEXT, ids TEXT, from_chat INTEGER, msg_id INTEGER, status TEXT,
                    total INTEGER DEFAULT 0, ok INTEGER DEFAULT 0,
                    blocked INTEGER DEFAULT 0, failed INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS auth(
                    user_id INTEGER PRIMARY KEY, epoch INTEGER, ts INTEGER);
                """)
                con.commit()
                _adm_db = con
                _adm_reload_cache()
    return _adm_db


def adm_rows(sql, args=()):
    con = adm_db()
    with _adm_lock:
        return con.execute(sql, tuple(args)).fetchall()


def adm_one(sql, args=()):
    con = adm_db()
    with _adm_lock:
        return con.execute(sql, tuple(args)).fetchone()


def adm_run(sql, args=()):
    """একটি লেখার কমান্ড চালিয়ে commit করে; প্রভাবিত সারি সংখ্যা ফেরত দেয়।"""
    con = adm_db()
    with _adm_lock:
        cur = con.execute(sql, tuple(args))
        con.commit()
        return cur.rowcount


def adm_insert(sql, args=()):
    con = adm_db()
    with _adm_lock:
        cur = con.execute(sql, tuple(args))
        con.commit()
        return cur.lastrowid


def adm_tx(items):
    """একাধিক (sql, args) একসাথে এক commit-এ।"""
    con = adm_db()
    with _adm_lock:
        for sql, args in items:
            con.execute(sql, tuple(args))
        con.commit()


def adm_get(key, default=None):
    r = adm_one("SELECT v FROM settings WHERE k=?", (key,))
    return r[0] if r and r[0] not in (None, "") else default


def adm_put(key, value):
    if value is None:
        adm_run("DELETE FROM settings WHERE k=?", (key,))
    else:
        adm_run("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (key, str(value)))
    _adm_reload_cache()


def _adm_reload_cache():
    _adm_cache["maint"] = adm_get("maint") == "1"
    for k, name in (("feat_off", "feat_off"), ("broker_off", "broker_off")):
        try:
            _adm_cache[k] = set(json.loads(adm_get(name, "[]")))
        except Exception:
            _adm_cache[k] = set()
    uo = {}
    for uid, feat in adm_rows("SELECT user_id, feature FROM user_off"):
        uo.setdefault(uid, set()).add(feat)
    _adm_cache["user_off"] = uo


def adm_login_user():
    return adm_get("login_user", ADM_DEFAULT_LOGIN_USER)


def adm_login_pass():
    return adm_get("login_pass", ADM_DEFAULT_LOGIN_PASS)


# ---- Force Re-login: অ্যাডমিন বাটন চাপলে সবাইকে আবার লগইন করতে হয় ----
# auth_epoch = 0 হলে কোনো বাধ্যবাধকতা নেই (আগের মতোই)। বাটন চাপলে নতুন epoch বসে;
# যার সংরক্ষিত epoch বর্তমান epoch-এর সমান নয়, সে লগইন না করা পর্যন্ত কোনো ফিচার ব্যবহার করতে পারে না।
def adm_auth_epoch() -> int:
    try:
        return int(adm_get("auth_epoch", "0"))
    except (TypeError, ValueError):
        return 0


def adm_is_authed(uid: int) -> bool:
    ep = adm_auth_epoch()
    if ep == 0:
        return True
    r = adm_one("SELECT epoch FROM auth WHERE user_id=?", (uid,))
    return bool(r) and r[0] == ep


def adm_mark_authed(uid: int):
    ep = adm_auth_epoch()
    if ep:
        adm_run("INSERT INTO auth(user_id,epoch,ts) VALUES(?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET epoch=excluded.epoch, ts=excluded.ts",
                (uid, ep, int(time.time())))


def adm_custom_welcome():
    v = adm_get("welcome_media")
    if v and ":" in v:
        kind, fid = v.split(":", 1)
        if kind in ("video", "photo") and fid:
            return kind, fid
    return None


# ---------------------------------------------------------------------
#  মেইন মেনু কাস্টমাইজ (ক্রম ও নাম) + নোটিশ ব্যানার
# ---------------------------------------------------------------------
ADM_MENU_PAGE = 6
# আসল মেনুর ক্রম ও রং (২টি করে এক সারিতে) — কাস্টমাইজ না করলে আগের মেনুই দেখায়
ADM_MENU_DEFAULT = [
    ("checker", "CHECKER", "success"), ("checker2", "CHECKER 2.0", "success"),
    ("ai_signal", "🤖 AI SIGNAL", "primary"), ("future_signal", "📈 REAL FUTURE", "primary"),
    ("otc_fs", "📊 OTC FUTURE SIGNAL", "primary"), ("emoji", "🎁 PREMIUM EMOJI", "success"),
    ("market_live", "📺 MARKET LIVE", "danger"), ("otc_live", "📡 OTC LIVE", "danger"),
    ("payouts", "💰 LIVE PAYOUTS", "success"), ("candles", "🎨 CANDLE COLORS", None),
    ("backtest", "🧪 BACKTEST", None), ("trend", "📉 TREND FILTER", None),
    ("recent_trend", "🕒 RECENT TREND", None), ("pair_list", "📋 PAIR LIST", "primary"),
    ("news", "📰 NEWS", "primary"), ("news_filter", "🚫 NEWS FILTER", "danger"),
    ("swap", "♻️ SWAP C/P", "success"), ("formatter", "📝 FORMATTER", None),
    ("time_conv", "⏰ TIME CONVERTER", None), ("text_font", "✍️ TEXT FONT", "success"),
]
if not IS_CLONE:
    ADM_MENU_DEFAULT.append(("yourbot", "🤖 YOUR BOT", "success"))


def _adm_menu_cfg():
    try:
        order = json.loads(adm_get("menu_order", "[]"))
    except Exception:
        order = []
    try:
        labels = json.loads(adm_get("menu_labels", "{}"))
    except Exception:
        labels = {}
    return (order if isinstance(order, list) else []), (labels if isinstance(labels, dict) else {})


def adm_menu_items():
    """[(key, label, style)] — বর্তমান ক্রম ও নাম অনুযায়ী।"""
    base = {k: (l, st) for k, l, st in ADM_MENU_DEFAULT}
    order, labels = _adm_menu_cfg()
    keys = []
    for k in order:
        if k in base and k not in keys:
            keys.append(k)
    keys += [k for k, _l, _s in ADM_MENU_DEFAULT if k not in keys]
    return [(k, (labels.get(k) or base[k][0]), base[k][1]) for k in keys]


def main_menu_keyboard():
    order, labels = _adm_menu_cfg()
    if not order and not labels:
        return _orig_main_menu_keyboard()           # কাস্টমাইজ না করলে হুবহু আগের মেনু
    return InlineKeyboardMarkup(_adm_rows_of([btn(l, k, st) for k, l, st in adm_menu_items()], 2))


def adm_menu_move(key, delta):
    keys = [k for k, _l, _s in adm_menu_items()]
    i = keys.index(key)
    j = i + delta
    if 0 <= j < len(keys):
        keys[i], keys[j] = keys[j], keys[i]
    adm_put("menu_order", json.dumps(keys))
    return keys.index(key)


def adm_clean_banner(t: str) -> str:
    """Markdown ভাঙতে পারে এমন চিহ্ন সরিয়ে নিরাপদ টেক্সট বানায়।"""
    t = (t or "").replace("*", "").replace("`", "'").replace("_", " ").replace("[", "(").replace("]", ")")
    t = re.sub(r"[ \t]+", " ", t)
    return t.strip()[:400]


def adm_banner_caption(caption: str) -> str:
    """Welcome ক্যাপশনের একদম উপরে নোটিশ ব্যানার (চালু থাকলে)। ক্যাপশন সীমা ১০২৪।"""
    if adm_get("banner_on") != "1":
        return caption
    b = adm_get("banner_text")
    if not b:
        return caption
    room = 1000 - len(caption) - len("📣 \n\n")
    if room < 20:
        return caption
    if len(b) > room:
        b = b[:room - 1] + "…"
    return f"📣 {b}\n\n{caption}"


# ---------------------------------------------------------------------
#  সময় ও সাহায্যকারী
# ---------------------------------------------------------------------
def adm_now() -> int:
    return int(time.time())


def adm_fmt(ts) -> str:
    return datetime.fromtimestamp(ts, ADM_TZ).strftime("%d.%m %H:%M") if ts else "—"


def adm_today_start() -> int:
    n = datetime.now(ADM_TZ)
    return int(n.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def adm_day_key() -> str:
    return datetime.now(ADM_TZ).strftime("%Y-%m-%d")


def adm_parse_time(text: str):
    """'21:30' (আজ/পরের বার) অথবা '2026-12-15 21:30' (BD সময়)। ভুল/অতীত হলে None।"""
    t = bn_to_en(text or "").strip()
    now = datetime.now(ADM_TZ)
    try:
        m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{2})", t)
        if m:
            y, mo, d, h, mi = (int(x) for x in m.groups())
            dt = datetime(y, mo, d, h, mi, tzinfo=ADM_TZ)
        else:
            m = re.fullmatch(r"(\d{1,2}):(\d{2})", t)
            if not m:
                return None
            h, mi = int(m.group(1)), int(m.group(2))
            dt = now.replace(hour=h, minute=mi, second=0, microsecond=0)
            if dt <= now:
                dt += timedelta(days=1)
    except ValueError:
        return None
    return dt if dt > now else None


def adm_user_label(r) -> str:
    uid, uname, name, blocked = r[0], r[1], r[2], r[4]
    base = (name or "").strip() or "User"
    tag = f"@{uname}" if uname else str(uid)
    return f"{'🚫 ' if blocked else ''}{base} · {tag}"[:48]


def _adm_rows_of(buttons, n=2):
    return [buttons[i:i + n] for i in range(0, len(buttons), n)]


def adm_counts():
    t0 = adm_today_start()
    now = adm_now()

    def c(extra="", args=()):
        return adm_one(f"SELECT COUNT(*) FROM users WHERE user_id!=? {extra}", (OWNER_ID,) + tuple(args))[0]

    return {
        "total": c(), "today": c("AND last_seen>=?", (t0,)),
        "w7": c("AND last_seen>=?", (now - 7 * 86400,)), "blocked": c("AND blocked=1"),
    }


def adm_segment_ids(seg, ids=None):
    if seg == "ids":
        return [int(i) for i in (ids or [])]
    now = adm_now()
    base = "SELECT user_id FROM users WHERE blocked=0 AND user_id!=?"
    if seg == "t":
        rows = adm_rows(base + " AND last_seen>=?", (OWNER_ID, adm_today_start()))
    elif seg == "w":
        rows = adm_rows(base + " AND last_seen>=?", (OWNER_ID, now - 7 * 86400))
    elif seg == "i":
        rows = adm_rows(base + " AND last_seen<?", (OWNER_ID, now - 30 * 86400))
    else:
        rows = adm_rows(base, (OWNER_ID,))
    return [r[0] for r in rows]


# ---------------------------------------------------------------------
#  ট্র্যাকিং: ইউজার, ব্যবহার, লগ, এরর, সিগন্যাল রেজাল্ট
# ---------------------------------------------------------------------
def adm_touch_user(user):
    now = adm_now()
    if now - _adm_seen.get(user.id, 0) < 15:
        return
    _adm_seen[user.id] = now
    adm_run(
        "INSERT INTO users(user_id,username,name,first_seen,last_seen) VALUES(?,?,?,?,?) "
        "ON CONFLICT(user_id) DO UPDATE SET username=excluded.username, name=excluded.name, "
        "last_seen=excluded.last_seen, blocked=0",
        (user.id, user.username or "", user.full_name or "", now, now))


def adm_log(user_id, name, action):
    adm_run("INSERT INTO activity(ts,user_id,name,action) VALUES(?,?,?,?)",
            (adm_now(), user_id, (name or "")[:60], (action or "")[:120]))
    _adm_counter["log"] += 1
    if _adm_counter["log"] % 200 == 0:
        adm_run("DELETE FROM activity WHERE id <= (SELECT MAX(id) FROM activity) - 5000")


def adm_usage(user, feat):
    adm_tx([
        ("INSERT INTO usage(day,feature,cnt) VALUES(?,?,1) "
         "ON CONFLICT(day,feature) DO UPDATE SET cnt=cnt+1", (adm_day_key(), feat)),
        ("UPDATE users SET uses=uses+1 WHERE user_id=?", (user.id,)),
        ("INSERT INTO activity(ts,user_id,name,action) VALUES(?,?,?,?)",
         (adm_now(), user.id, (user.full_name or "")[:60], "use:" + feat)),
    ])


def adm_record_signals(user_id, broker, rows):
    """চেকারের win/loss/tie ফলাফল স্ট্যাটসের জন্য জমা রাখে।"""
    if not rows:
        return
    ts = adm_now()
    adm_tx([("INSERT INTO signal_stats(ts,user_id,broker,pair,result) VALUES(?,?,?,?,?)",
             (ts, user_id, broker, str(pair).upper(), res)) for pair, res in rows])


def adm_log_error(err, update=None):
    try:
        tb = "".join(traceback.format_exception(type(err), err, err.__traceback__))[-1500:]
        uid = None
        if isinstance(update, Update) and update.effective_user:
            uid = update.effective_user.id
        adm_run("INSERT INTO errors(ts,user_id,msg) VALUES(?,?,?)",
                (adm_now(), uid, f"{type(err).__name__}: {err}\n{tb}".replace(CHART_API_KEY or "\0", "***")[:1800]))
        _adm_counter["err"] += 1
        if _adm_counter["err"] % 100 == 0:
            adm_run("DELETE FROM errors WHERE id <= (SELECT MAX(id) FROM errors) - 500")
    except Exception as e:                     # লগ করতে গিয়ে যেন বট না থামে
        logging.warning("এরর লগ সেভ হয়নি: %s", e)


# ---------------------------------------------------------------------
#  GATE: ট্র্যাকিং + মেইনটেনেন্স + ফিচার/ব্রোকার বন্ধ থাকলে আটকানো
# ---------------------------------------------------------------------
def adm_feature_of_callback(data: str):
    d = feature_of(data or "")
    if d in ADM_FEATURES:
        return d
    if d.startswith("po:"):
        return "payouts"
    if d.startswith(("lv:", "lva:", "lvt:")):
        parts = d.split(":")
        return "otc_live" if len(parts) > 1 and parts[1] == "o" else "market_live"
    return None


async def adm_gate(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user is None or user.is_bot:
        return
    is_owner = user.id == OWNER_ID
    msg = update.message
    q = update.callback_query

    if is_owner:
        # মালিক কমান্ড দিলে অপেক্ষমাণ অ্যাডমিন-ইনপুট বাতিল
        if msg and (msg.text or "").startswith("/"):
            context.user_data.pop("adm_wait", None)
        return                                  # মালিকের জন্য কোনো বাধা/গণনা নেই

    try:
        adm_touch_user(user)
    except Exception as e:
        logging.warning("ইউজার ট্র্যাকিং ব্যর্থ: %s", e)

    if q is not None:
        data = q.data or ""
        if data.startswith("adm:"):
            await q.answer("⛔ Owner only", show_alert=True)
            raise ApplicationHandlerStop
        if _adm_cache["maint"]:
            await q.answer(adm_get("maint_msg", ADM_DEFAULT_MAINT_MSG), show_alert=True)
            raise ApplicationHandlerStop
        if not adm_is_authed(user.id):
            await q.answer("🔐 Session expired. Please send /start and log in again.", show_alert=True)
            raise ApplicationHandlerStop
        feat = adm_feature_of_callback(data)
        m = re.match(r"^bk:(\w+):", data)
        broker = m.group(1) if m else (cur_broker(context) if feat in BROKER_FEATURES else None)
        if feat and feat in _adm_cache["feat_off"]:
            await q.answer("🚫 This feature is currently disabled by the admin.", show_alert=True)
            raise ApplicationHandlerStop
        if feat and feat in _adm_cache["user_off"].get(user.id, ()):
            await q.answer("🚫 This feature is not available for your account.", show_alert=True)
            raise ApplicationHandlerStop
        if broker and broker in _adm_cache["broker_off"]:
            await q.answer("🚫 This broker is currently unavailable.", show_alert=True)
            raise ApplicationHandlerStop
        if feat:
            try:
                adm_usage(user, feat)
            except Exception as e:
                logging.warning("ব্যবহার গণনা ব্যর্থ: %s", e)
        return

    if msg is not None:
        if _adm_cache["maint"]:
            try:
                await msg.reply_text(adm_get("maint_msg", ADM_DEFAULT_MAINT_MSG))
            except Exception:
                pass
            raise ApplicationHandlerStop
        text = msg.text or ""
        if (not text.startswith("/") and not context.user_data.get("in_login")
                and not adm_is_authed(user.id)):
            try:
                await msg.reply_text("🔐 Session expired. Please send /start and log in again.")
            except Exception:
                pass
            raise ApplicationHandlerStop
        if text.startswith("/"):
            try:
                adm_log(user.id, user.full_name, "cmd:" + text.split()[0][:30])
            except Exception:
                pass


# ---------------------------------------------------------------------
#  ভিউ (টেক্সট + বাটন) তৈরির ফাংশন
# ---------------------------------------------------------------------
_ADM_LINE = "━━━━━━━━━━━━━━━━━━━━"


def _kb(rows):
    return InlineKeyboardMarkup(rows)


def adm_view_home():
    c = adm_counts()
    text = (
        f"🛡 ADMIN PANEL\n{_ADM_LINE}\n"
        f"👥 Users: {c['total']}  |  🟢 Today: {c['today']}\n"
        f"🛠 Maintenance: {'ON 🔴' if _adm_cache['maint'] else 'OFF 🟢'}\n"
        f"🕐 BD time: {datetime.now(ADM_TZ).strftime('%d.%m.%Y %H:%M')}"
    )
    return text, _kb([
        [btn("👥 Users", "adm:users:0", "primary"), btn("📢 Broadcast", "adm:bc", "primary")],
        [btn("⚙️ Bot Control", "adm:ctl", "success"), btn("📊 Stats", "adm:st", "success")],
        [btn("📜 Activity Log", "adm:log:0", None)] + ([] if IS_CLONE else [btn("💾 Backup", "adm:bk", None)]),
        *([] if IS_CLONE else [[btn("🤖 User Bots", "adm:yb:l:0", "primary")]]),
        [btn("✖️ Close", "adm:close", "danger")],
    ])


def adm_view_users(page=0):
    total = adm_one("SELECT COUNT(*) FROM users WHERE user_id!=?", (OWNER_ID,))[0]
    pages = max(1, (total + ADM_PAGE - 1) // ADM_PAGE)
    page = max(0, min(page, pages - 1))
    rows = adm_rows(
        "SELECT user_id,username,name,last_seen,blocked FROM users WHERE user_id!=? "
        "ORDER BY last_seen DESC LIMIT ? OFFSET ?", (OWNER_ID, ADM_PAGE, page * ADM_PAGE))
    c = adm_counts()
    text = (f"👥 USERS\n{_ADM_LINE}\nTotal: {c['total']}  |  🟢 Today: {c['today']}  |  "
            f"📅 7d: {c['w7']}\n🚫 Blocked the bot: {c['blocked']}\nPage {page + 1}/{pages}")
    kb = [[btn(adm_user_label(r), f"adm:usr:{r[0]}", None)] for r in rows]
    nav = []
    if page > 0:
        nav.append(btn("◀️ Prev", f"adm:users:{page - 1}", None))
    nav.append(btn(f"{page + 1}/{pages}", "adm:noop", None))
    if page < pages - 1:
        nav.append(btn("Next ▶️", f"adm:users:{page + 1}", None))
    kb.append(nav)
    kb.append([btn("🔍 Search", "adm:usearch", "primary"), btn("🏠 Panel", "adm:home", None)])
    return text, _kb(kb)


def adm_view_user(uid):
    r = adm_one("SELECT user_id,username,name,first_seen,last_seen,blocked,uses FROM users "
                "WHERE user_id=?", (uid,))
    back = _kb([[btn("⬅️ Users", "adm:users:0", None), btn("🏠 Panel", "adm:home", None)]])
    if not r:
        return "❌ User not found.", back
    off = sorted(_adm_cache["user_off"].get(uid, ()))
    off_txt = ", ".join(ADM_FEATURES.get(f, f) for f in off) if off else "none"
    text = (
        f"👤 USER\n{_ADM_LINE}\n"
        f"🆔 ID: {r[0]}\n📛 Name: {r[2] or '—'}\n🔗 Username: {('@' + r[1]) if r[1] else '—'}\n"
        f"🕐 First seen: {adm_fmt(r[3])}\n🕑 Last seen: {adm_fmt(r[4])}\n"
        f"🧩 Feature uses: {r[6]}\n🚫 Blocked the bot: {'yes' if r[5] else 'no'}\n"
        f"⛔ Disabled for user: {off_txt}"
    )
    return text, _kb([
        [btn("🧩 Features", f"adm:ufm:{uid}", "primary"), btn("📜 Activity", f"adm:ua:{uid}", None)],
        [btn("⬅️ Users", "adm:users:0", None), btn("🏠 Panel", "adm:home", None)],
    ])


def adm_view_user_features(uid):
    off = _adm_cache["user_off"].get(uid, set())
    buttons = [btn(f"{'🚫' if f in off else '✅'} {label.split(' ', 1)[-1]}", f"adm:uf:{uid}:{f}",
                   "danger" if f in off else "success") for f, label in ADM_FEATURES.items()]
    kb = _adm_rows_of(buttons, 2)
    kb.append([btn("♻️ Enable all", f"adm:ufr:{uid}", "primary"), btn("⬅️ Back", f"adm:usr:{uid}", None)])
    return (f"🧩 FEATURES for user {uid}\n{_ADM_LINE}\n✅ = allowed   🚫 = disabled for this user\n"
            "Tap to toggle."), _kb(kb)


def adm_view_user_activity(uid):
    rows = adm_rows("SELECT ts,action FROM activity WHERE user_id=? ORDER BY id DESC LIMIT 15", (uid,))
    lines = [f"{adm_fmt(ts)} · {act}" for ts, act in rows] or ["No activity yet."]
    return (f"📜 ACTIVITY of {uid}\n{_ADM_LINE}\n" + "\n".join(lines)), _kb(
        [[btn("⬅️ Back", f"adm:usr:{uid}", None)]])


def adm_view_log(page=0):
    total = adm_one("SELECT COUNT(*) FROM activity")[0]
    pages = max(1, (total + ADM_LOG_PAGE - 1) // ADM_LOG_PAGE)
    page = max(0, min(page, pages - 1))
    rows = adm_rows("SELECT ts,user_id,name,action FROM activity ORDER BY id DESC LIMIT ? OFFSET ?",
                    (ADM_LOG_PAGE, page * ADM_LOG_PAGE))
    lines = [f"{adm_fmt(ts)} · {(name or '—')[:18]} ({uid}) · {act}" for ts, uid, name, act in rows]
    text = f"📜 ACTIVITY LOG\n{_ADM_LINE}\nPage {page + 1}/{pages}\n\n" + ("\n".join(lines) or "Empty.")
    nav = []
    if page > 0:
        nav.append(btn("◀️ Newer", f"adm:log:{page - 1}", None))
    if page < pages - 1:
        nav.append(btn("Older ▶️", f"adm:log:{page + 1}", None))
    kb = [nav] if nav else []
    kb.append([btn("🔄 Refresh", f"adm:log:{page}", None), btn("🏠 Panel", "adm:home", None)])
    return text[:3900], _kb(kb)


# ---- Broadcast ----
def adm_view_bc():
    buttons = []
    for key, label in ADM_SEGMENTS.items():
        n = "" if key == "ids" else f" ({len(adm_segment_ids(key))})"
        buttons.append(btn(f"{label}{n}", f"adm:bcs:{key}", "primary"))
    kb = _adm_rows_of(buttons, 1)
    pending = adm_one("SELECT COUNT(*) FROM broadcasts WHERE status='scheduled'")[0]
    kb.append([btn(f"📅 Scheduled ({pending})", "adm:bcl", None), btn("🧾 History", "adm:bch", None)])
    kb.append([btn("🏠 Panel", "adm:home", None)])
    return f"📢 BROADCAST\n{_ADM_LINE}\nChoose the audience:", _kb(kb)


def adm_view_bc_sched():
    rows = adm_rows("SELECT id,run_at,segment FROM broadcasts WHERE status='scheduled' ORDER BY run_at")
    lines, kb = [], []
    for bid, run_at, seg in rows:
        lines.append(f"#{bid} · {adm_fmt(run_at)} · {ADM_SEGMENTS.get(seg, seg)}")
        kb.append([btn(f"❌ Cancel #{bid}", f"adm:bcx:{bid}", "danger")])
    kb.append([btn("⬅️ Back", "adm:bc", None)])
    return f"📅 SCHEDULED\n{_ADM_LINE}\n" + ("\n".join(lines) or "Nothing scheduled."), _kb(kb)


def adm_view_bc_hist():
    rows = adm_rows("SELECT id,run_at,segment,status,total,ok,blocked,failed FROM broadcasts "
                    "WHERE status!='scheduled' ORDER BY id DESC LIMIT 10")
    lines = [f"#{i} · {adm_fmt(run_at)} · {ADM_SEGMENTS.get(seg, seg)} · {st}\n"
             f"   ✅ {ok}/{total}  🚫 {bl}  ⚠️ {fl}" for i, run_at, seg, st, total, ok, bl, fl in rows]
    return (f"🧾 BROADCAST HISTORY\n{_ADM_LINE}\n" + ("\n".join(lines) or "No broadcasts yet.")), _kb(
        [[btn("⬅️ Back", "adm:bc", None)]])


# ---- Bot Control ----
def adm_view_ctl():
    nf, nb = len(_adm_cache["feat_off"]), len(_adm_cache["broker_off"])
    text = (
        f"⚙️ BOT CONTROL\n{_ADM_LINE}\n"
        f"🛠 Maintenance: {'ON 🔴' if _adm_cache['maint'] else 'OFF 🟢'}\n"
        f"🧩 Disabled features: {nf}\n🏦 Disabled brokers: {nb}\n"
        + ("" if IS_CLONE else f"🔑 API key: {_mask_key(CHART_API_KEY or '')}\n") +
        f""
        f"🔐 Login username: {adm_login_user()}\n"
        + ("" if IS_CLONE else f"💾 Auto backup (daily 00:00): {'ON 🟢' if adm_get('auto_backup', '1') == '1' else 'OFF 🔴'}\n") +
        f""        f"🔐 Forced re-login: {'ACTIVE 🔴' if adm_auth_epoch() else 'not active'}"
    )
    return text, _kb([
        [btn("🧩 Features", "adm:feat", "primary"), btn("🏦 Brokers", "adm:brk", "primary")],
        [btn(f"🛠 Maintenance: {'ON → turn OFF' if _adm_cache['maint'] else 'OFF → turn ON'}",
             "adm:mnt", "danger" if not _adm_cache["maint"] else "success")],
        [btn("✏️ Maintenance message", "adm:mntmsg", None)],
        *([] if IS_CLONE else [[btn("🔑 API Key", "adm:key", None), btn("📡 API Status", "adm:apis", None)]]),
        [btn("🎛 Menu", "adm:menu:0", "primary"), btn("📣 Banner", "adm:ban", "primary")],
        [btn("👋 Welcome", "adm:wel", None), btn("🔐 Login Code", "adm:login", None)],
        *([] if IS_CLONE else [[btn(f"💾 Auto Backup: {'ON → turn OFF' if adm_get('auto_backup', '1') == '1' else 'OFF → turn ON'}",
             "adm:abk", "success" if adm_get("auto_backup", "1") == "1" else "danger")]]),
        [btn("🔐 Force Re-login", "adm:rel", "danger")],
        [btn("🏠 Panel", "adm:home", None)],
    ])


def adm_view_relogin():
    ep = adm_auth_epoch()
    total = adm_counts()["total"]
    if ep:
        done = adm_one("SELECT COUNT(*) FROM auth WHERE epoch=? AND user_id!=?", (ep, OWNER_ID))[0]
        ts = adm_get("auth_ts")
        status = (f"Status: ON 🔴 (forced at {adm_fmt(int(ts)) if ts else '—'} BD)\n"
                  f"✅ Logged in again: {done} / {total}\n"
                  f"⏳ Still need to log in: {max(0, total - done)}")
    else:
        status = "Status: OFF 🟢 (no forced login right now)"
    text = (f"🔐 FORCE RE-LOGIN\n{_ADM_LINE}\n"
            "Every user must log in again with the bot username & password before using any feature.\n\n"
            f"{status}")
    kb = [[btn("🔐 Force all users to re-login", "adm:relq", "danger")]]
    if ep:
        kb.append([btn("♻️ Turn OFF (let everyone in)", "adm:reloff", "success")])
    kb.append([btn("⬅️ Back", "adm:ctl", None)])
    return text, _kb(kb)


def adm_view_relogin_confirm():
    total = adm_counts()["total"]
    return (f"⚠️ CONFIRM\n{_ADM_LINE}\n{total} users will be logged out and must send /start and enter the "
            "username & password again before using any feature.\n\nContinue?"), _kb([
        [btn("✅ Yes, force re-login", "adm:relgo", "danger"), btn("❌ No", "adm:rel", None)]])


def adm_view_features():
    off = _adm_cache["feat_off"]
    buttons = [btn(f"{'🚫' if f in off else '✅'} {label.split(' ', 1)[-1]}", f"adm:gf:{f}",
                   "danger" if f in off else "success") for f, label in ADM_FEATURES.items()]
    kb = _adm_rows_of(buttons, 2)
    kb.append([btn("⬅️ Back", "adm:ctl", None)])
    return f"🧩 FEATURES (all users)\n{_ADM_LINE}\n✅ = on   🚫 = off\nTap to toggle.", _kb(kb)


def adm_view_brokers():
    off = _adm_cache["broker_off"]
    buttons = [btn(f"{'🚫' if k in off else '✅'} {b['name']}", f"adm:gb:{k}",
                   "danger" if k in off else "success") for k, b in BROKERS.items()]
    kb = _adm_rows_of(buttons, 2)
    kb.append([btn("⬅️ Back", "adm:ctl", None)])
    return f"🏦 BROKERS\n{_ADM_LINE}\n✅ = on   🚫 = off\nTap to toggle.", _kb(kb)


def adm_view_key():
    return (f"🔑 API KEY\n{_ADM_LINE}\n{pool_status()}\nRemove: /delkey NUMBER"), _kb([
        [btn("➕ Add key", "adm:keyset", "primary"), btn("📡 API Status", "adm:apis", None)],
        [btn("⬅️ Back", "adm:ctl", None)]])


def adm_view_welcome():
    t = adm_get("welcome_text")
    m = adm_custom_welcome()
    text = (f"👋 WELCOME MESSAGE\n{_ADM_LINE}\n"
            f"Text: {'custom' if t else 'default'}\n"
            f"Media: {m[0] if m else 'default (welcome.mp4 / photo)'}\n")
    if t:
        text += f"\n{t[:600]}"
    return text, _kb([
        [btn("✏️ Set text", "adm:welt", "primary"), btn("🎬 Set video/photo", "adm:welm", "primary")],
        [btn("♻️ Reset text", "adm:welrt", None), btn("♻️ Reset media", "adm:welrm", None)],
        [btn("⬅️ Back", "adm:ctl", None)]])


def adm_view_menu(page=0):
    items = adm_menu_items()
    pages = max(1, (len(items) + ADM_MENU_PAGE - 1) // ADM_MENU_PAGE)
    page = max(0, min(page, pages - 1))
    grid = ["  |  ".join(l for _k, l, _s in items[i:i + 2]) for i in range(0, len(items), 2)]
    text = (f"🎛 MAIN MENU\n{_ADM_LINE}\nLayout (2 per row, left → right):\n\n" + "\n".join(grid) +
            "\n\nTap a name to rename it • ⬆️ ⬇️ move it")
    kb = []
    for idx in range(page * ADM_MENU_PAGE, min(len(items), (page + 1) * ADM_MENU_PAGE)):
        k, l, _s = items[idx]
        kb.append([btn("⬆️", f"adm:mu:{k}", None), btn(f"{idx + 1}. {l}"[:30], f"adm:mr:{k}", "primary"),
                   btn("⬇️", f"adm:md:{k}", None)])
    nav = []
    if page > 0:
        nav.append(btn("◀️ Prev", f"adm:menu:{page - 1}", None))
    nav.append(btn(f"{page + 1}/{pages}", "adm:noop", None))
    if page < pages - 1:
        nav.append(btn("Next ▶️", f"adm:menu:{page + 1}", None))
    kb.append(nav)
    kb.append([btn("♻️ Reset all", "adm:mrs", "danger"), btn("⬅️ Back", "adm:ctl", None)])
    return text[:3900], _kb(kb)


def adm_view_banner():
    t = adm_get("banner_text")
    on = adm_get("banner_on") == "1" and bool(t)
    text = (f"📣 NOTICE BANNER\n{_ADM_LINE}\n"
            "Shown at the very top of the Welcome message (above the menu) for every user after login.\n\n"
            f"Status: {'ON 🟢' if on else 'OFF 🔴'}\n")
    text += f"\nPreview:\n📣 {t}" if t else "\nNo banner text set yet."
    kb = [[btn("✏️ Set text", "adm:bant", "primary")]]
    if t:
        kb.append([btn("🔕 Turn OFF" if on else "🔔 Turn ON", "adm:bantg", "danger" if on else "success"),
                   btn("🗑 Clear", "adm:banc", "danger")])
    kb.append([btn("⬅️ Back", "adm:ctl", None)])
    return text, _kb(kb)


def adm_view_login():
    pw = adm_login_pass()
    return (f"🔐 LOGIN CODE\n{_ADM_LINE}\nUsername: {adm_login_user()}\n"
            f"Password: {'•' * min(len(pw), 12)} ({len(pw)} chars)"), _kb([
        [btn("✏️ Change username & password", "adm:loginset", "primary")],
        [btn("⬅️ Back", "adm:ctl", None)]])


async def adm_api_status_text():
    async def one(bk):
        t0 = time.time()
        try:
            await asyncio.wait_for(asyncio.to_thread(fetch_candles_from_api, "EURUSD-OTC", "M1", 5, bk), 25)
            return True, int((time.time() - t0) * 1000), ""
        except Exception as e:
            return False, int((time.time() - t0) * 1000), (str(e) or type(e).__name__)[:50]

    async def pairs():
        t0 = time.time()
        try:
            await asyncio.wait_for(asyncio.to_thread(fetch_pairs_api), 25)
            return True, int((time.time() - t0) * 1000), ""
        except Exception as e:
            return False, int((time.time() - t0) * 1000), (str(e) or type(e).__name__)[:50]

    keys = list(BROKERS)
    res = await asyncio.gather(*[one(k) for k in keys], pairs())
    lines = []
    for k, (ok, ms, err) in zip(keys, res[:-1]):
        b = BROKERS[k]
        lines.append(f"{b['emoji']} {b['name']}: " + (f"✅ {ms} ms" if ok else f"❌ {err}"))
    ok, ms, err = res[-1]
    lines.append("📋 Pairs API: " + (f"✅ {ms} ms" if ok else f"❌ {err}"))
    return f"📡 API STATUS\n{_ADM_LINE}\n🔑 Key: {_mask_key(CHART_API_KEY or '')}\n\n" + "\n".join(lines)


# ---- Stats ----
def _adm_rate(w, l):
    return f"{w / (w + l) * 100:.1f}%" if (w + l) else "N/A"


def adm_view_stats():
    c = adm_counts()
    day = adm_day_key()
    today_uses = adm_one("SELECT COALESCE(SUM(cnt),0) FROM usage WHERE day=?", (day,))[0]
    wl = adm_one("SELECT COALESCE(SUM(result='win'),0), COALESCE(SUM(result='loss'),0) FROM signal_stats")
    e_total = adm_one("SELECT COUNT(*) FROM errors")[0]
    e_today = adm_one("SELECT COUNT(*) FROM errors WHERE ts>=?", (adm_today_start(),))[0]
    text = (
        f"📊 STATS\n{_ADM_LINE}\n"
        f"👥 Total users: {c['total']}\n🟢 Active today: {c['today']}  |  📅 7 days: {c['w7']}\n"
        f"🚫 Blocked the bot: {c['blocked']}\n"
        f"🧩 Feature uses today: {today_uses}\n"
        f"🎯 Checked signals: ✅ {wl[0]}  ❌ {wl[1]}  📈 {_adm_rate(wl[0], wl[1])}\n"
        f"⚠️ Errors: {e_total} total  |  {e_today} today"
    )
    return text, _kb([
        [btn("🏦 By Broker", "adm:stb", "primary"), btn("🎯 By Pair", "adm:stp", "primary")],
        [btn("🧩 Feature usage", "adm:stf", None)] + ([] if IS_CLONE else [btn("⚠️ Errors", "adm:ste", "danger")]),
        [btn("🔄 Refresh", "adm:st", None), btn("🏠 Panel", "adm:home", None)],
    ])


def adm_view_stats_broker():
    rows = adm_rows("SELECT broker, COALESCE(SUM(result='win'),0) w, COALESCE(SUM(result='loss'),0) l, "
                    "COALESCE(SUM(result='tie'),0) t FROM signal_stats GROUP BY broker "
                    "ORDER BY w + l DESC")
    lines = [f"{get_broker(b)['emoji']} {get_broker(b)['name']}: ✅ {w}  ❌ {l}  ➖ {t}  📈 {_adm_rate(w, l)}"
             for b, w, l, t in rows]
    return (f"🏦 WIN/LOSS BY BROKER\n{_ADM_LINE}\n" + ("\n".join(lines) or "No checked signals yet.")), _kb(
        [[btn("⬅️ Back", "adm:st", None)]])


def adm_view_stats_pair():
    rows = adm_rows("SELECT broker, pair, COALESCE(SUM(result='win'),0) w, COALESCE(SUM(result='loss'),0) l "
                    "FROM signal_stats GROUP BY broker, pair HAVING w + l > 0 ORDER BY w + l DESC LIMIT 20")
    lines = [f"{get_broker(b)['name']} · {p}: ✅ {w}  ❌ {l}  📈 {_adm_rate(w, l)}" for b, p, w, l in rows]
    return (f"🎯 WIN/LOSS BY PAIR (top 20)\n{_ADM_LINE}\n" + ("\n".join(lines) or "No checked signals yet.")), _kb(
        [[btn("⬅️ Back", "adm:st", None)]])


def adm_view_stats_feat():
    rows = adm_rows("SELECT feature, SUM(cnt), SUM(CASE WHEN day=? THEN cnt ELSE 0 END) FROM usage "
                    "GROUP BY feature ORDER BY 2 DESC", (adm_day_key(),))
    lines = [f"{ADM_FEATURES.get(f, f)}: today {td} · total {tot}" for f, tot, td in rows]
    return (f"🧩 FEATURE USAGE\n{_ADM_LINE}\n" + ("\n".join(lines) or "No usage yet.")), _kb(
        [[btn("⬅️ Back", "adm:st", None)]])


def adm_view_errors():
    total = adm_one("SELECT COUNT(*) FROM errors")[0]
    today = adm_one("SELECT COUNT(*) FROM errors WHERE ts>=?", (adm_today_start(),))[0]
    rows = adm_rows("SELECT ts,user_id,msg FROM errors ORDER BY id DESC LIMIT 5")
    parts = []
    for ts, uid, m in rows:
        first = m.split("\n", 1)[0][:160]
        tail = m.strip().splitlines()[-2:] if "\n" in m else []
        parts.append(f"{adm_fmt(ts)} · user {uid or '—'}\n{first}\n" + "\n".join(x.strip()[:140] for x in tail))
    text = f"⚠️ ERRORS\n{_ADM_LINE}\nTotal: {total}  |  Today: {today}\n\n" + ("\n\n".join(parts) or "No errors 🎉")
    return text[:3900], _kb([[btn("🧹 Clear errors", "adm:stec", "danger"), btn("⬅️ Back", "adm:st", None)]])


# ---------------------------------------------------------------------
#  ব্রডকাস্ট ইঞ্জিন
# ---------------------------------------------------------------------
def adm_new_broadcast(bc, status, run_at):
    return adm_insert(
        "INSERT INTO broadcasts(created,run_at,segment,ids,from_chat,msg_id,status) VALUES(?,?,?,?,?,?,?)",
        (adm_now(), run_at, bc["seg"], json.dumps(bc.get("ids") or []), bc["from"], bc["mid"], status))


def _adm_retry_seconds(e) -> float:
    ra = getattr(e, "retry_after", 1)
    return float(ra.total_seconds() if hasattr(ra, "total_seconds") else ra)


async def adm_run_broadcast(bot, bid):
    row = adm_one("SELECT segment,ids,from_chat,msg_id FROM broadcasts WHERE id=?", (bid,))
    if not row:
        return
    seg, ids_json, from_chat, mid = row
    ids = adm_segment_ids(seg, json.loads(ids_json or "[]"))
    adm_run("UPDATE broadcasts SET total=? WHERE id=?", (len(ids), bid))
    ok = blocked = failed = 0
    t0 = time.time()
    for uid in ids:
        for _attempt in range(2):
            try:
                await bot.copy_message(chat_id=uid, from_chat_id=from_chat, message_id=mid)
                ok += 1
                break
            except RetryAfter as e:
                await asyncio.sleep(_adm_retry_seconds(e) + 1)
                continue
            except Forbidden:
                blocked += 1
                adm_run("UPDATE users SET blocked=1 WHERE user_id=?", (uid,))
                break
            except TelegramError as e:
                low = str(e).lower()
                if "chat not found" in low or "deactivated" in low:
                    blocked += 1
                    adm_run("UPDATE users SET blocked=1 WHERE user_id=?", (uid,))
                else:
                    failed += 1
                break
            except Exception:
                failed += 1
                break
        else:
            failed += 1
        await asyncio.sleep(0.05)                # ~20 মেসেজ/সেকেন্ড (Telegram সীমার ভেতরে)
    adm_run("UPDATE broadcasts SET status='done', ok=?, blocked=?, failed=? WHERE id=?",
            (ok, blocked, failed, bid))
    try:
        await bot.send_message(
            chat_id=OWNER_ID,
            text=(f"📢 Broadcast #{bid} finished\n{_ADM_LINE}\n"
                  f"🎯 Audience: {ADM_SEGMENTS.get(seg, seg)} ({len(ids)})\n"
                  f"✅ Delivered: {ok}\n🚫 Blocked / left: {blocked}\n⚠️ Failed: {failed}\n"
                  f"⏱ Time: {int(time.time() - t0)}s"))
    except Exception as e:
        logging.warning("ব্রডকাস্ট রিপোর্ট পাঠানো যায়নি: %s", e)


def _adm_spawn(coro):
    t = asyncio.create_task(coro)
    _adm_tasks.add(t)
    t.add_done_callback(_adm_tasks.discard)
    return t


async def adm_scheduler(app):
    while True:
        try:
            due = adm_rows("SELECT id FROM broadcasts WHERE status='scheduled' AND run_at<=? ORDER BY run_at",
                           (adm_now(),))
            for (bid,) in due:
                if adm_run("UPDATE broadcasts SET status='sending' WHERE id=? AND status='scheduled'", (bid,)):
                    _adm_spawn(adm_run_broadcast(app.bot, bid))
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.exception("ব্রডকাস্ট শিডিউলার এরর")
        await asyncio.sleep(15)


async def adm_send_backup(bot, auto: bool = False):
    """ব্যাকআপ zip বানিয়ে মালিকের টেলিগ্রামে পাঠায়।"""
    buf = await asyncio.to_thread(adm_backup_bytes)
    fn = f"swift_backup_{datetime.now(ADM_TZ).strftime('%Y%m%d_%H%M')}.zip"
    cap = ("💾 Auto backup (daily 00:00 BD time)" if auto else "💾 Backup") + \
          ": users, settings, logs, stats, emoji files.\n(API key & bot token are not included.)"
    await bot.send_document(chat_id=OWNER_ID, document=buf, filename=fn, caption=cap,
                            read_timeout=120, write_timeout=120, connect_timeout=30)


async def adm_auto_backup(app):
    """প্রতিদিন বাংলাদেশ সময় রাত ১২:০০-তে মালিকের টেলিগ্রামে অটো-ব্যাকআপ পাঠায় (অ্যাডমিন প্যানেল থেকে অন/অফ)।"""
    while True:
        try:
            now = datetime.now(ADM_TZ)
            nxt = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
            await asyncio.sleep(max(1.0, (nxt - now).total_seconds()))
            if adm_get("auto_backup", "1") == "1":
                await adm_send_backup(app.bot, auto=True)
            await asyncio.sleep(5)          # আগেভাগে জেগে উঠলে একই রাতে দুইবার না পাঠানোর জন্য
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.exception("অটো-ব্যাকআপ এরর")
            await asyncio.sleep(300)


async def _adm_post_init_all(app):
    adm_db()
    adm_run("UPDATE broadcasts SET status='interrupted' WHERE status='sending'")
    _adm_spawn(adm_scheduler(app))
    if not IS_CLONE:
        _adm_spawn(adm_auto_backup(app))
    await auto_load_emoji_packs(app)
    if not IS_CLONE:
        yb_start_saved()
        _adm_spawn(yb_watchdog())


async def adm_post_shutdown(app):
    for t in list(_adm_tasks):
        t.cancel()
    if not IS_CLONE:
        for uid in list(YB_PROCS):
            yb_kill(uid)


# ---------------------------------------------------------------------
#  ব্যাকআপ
# ---------------------------------------------------------------------
def adm_backup_bytes():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        with tempfile.TemporaryDirectory() as td:
            dst = os.path.join(td, "admin.db")
            with _adm_lock:
                tgt = sqlite3.connect(dst)
                adm_db().backup(tgt)
                tgt.close()
            z.write(dst, "admin.db")
        sio = io.StringIO()
        w = csv.writer(sio)
        w.writerow(["user_id", "username", "name", "first_seen_utc", "last_seen_utc", "blocked", "uses"])
        for r in adm_rows("SELECT user_id,username,name,first_seen,last_seen,blocked,uses FROM users"):
            w.writerow([r[0], r[1], r[2],
                        datetime.fromtimestamp(r[3] or 0, timezone.utc).isoformat() if r[3] else "",
                        datetime.fromtimestamp(r[4] or 0, timezone.utc).isoformat() if r[4] else "",
                        r[5], r[6]])
        z.writestr("users.csv", sio.getvalue())
        for fn in (PREMIUM_EMOJI_FILE, REMOVED_EMOJI_FILE, WELCOME_VIDEO_ID_FILE):
            if os.path.exists(fn):
                z.write(fn, os.path.basename(fn))
    buf.seek(0)
    return buf


# ---------------------------------------------------------------------
#  হ্যান্ডলার: /admin, বাটন, টেক্সট-ইনপুট
# ---------------------------------------------------------------------
async def adm_show(update, context, text, kb=None):
    q = update.callback_query
    chat_id = update.effective_chat.id
    try:
        if q:
            await q.edit_message_text(text, reply_markup=kb)
        else:
            await context.bot.send_message(chat_id=chat_id, text=text, reply_markup=kb)
    except BadRequest as e:
        if "not modified" in str(e).lower():
            return
        await context.bot.send_message(chat_id=chat_id, text=text, reply_markup=kb)


async def adm_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _owner_only(update):
        return
    if update.effective_chat.type != "private":
        await update.message.reply_text("⚠️ Please use /admin in the bot's private chat.")
        return
    context.user_data.pop("adm_wait", None)
    text, kb = adm_view_home()
    await update.message.reply_text(text, reply_markup=kb)


_ADM_CANCEL_KB = lambda back: _kb([[btn("❌ Cancel", back, "danger")]])   # noqa: E731


async def adm_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not _is_owner(update):
        await q.answer("⛔ Owner only", show_alert=True)
        return
    await q.answer()
    p = (q.data or "").split(":")
    a = p[1] if len(p) > 1 else "home"
    if IS_CLONE and a in ("key", "keyset", "apis", "bk", "abk", "ste"):
        return
    chat_id = update.effective_chat.id
    ud = context.user_data

    async def show(view):
        await adm_show(update, context, *view)

    if a == "noop":
        return
    ud.pop("adm_wait", None)                      # প্যানেলে ঘুরলে অপেক্ষমাণ ইনপুট বাতিল

    if a == "close":
        try:
            await q.message.delete()
        except Exception:
            pass
        return
    if a == "home":
        return await show(adm_view_home())

    # ---------- User Bots (YOUR BOT) ----------
    if a == "yb" and not IS_CLONE:
        op, num = p[2], int(p[3])
        if op == "l":
            return await show(adm_view_ybots(num))
        if num not in yb_all_ids():
            return await show(adm_view_ybots(0))
        if op == "off":
            yb_set_blocked(num, True)
            cfg = yb_load(num)
            cfg["running"] = False
            yb_save(num, cfg)
            await asyncio.to_thread(yb_kill, num)
            try:
                await context.bot.send_message(num, "⛔ আপনার বটটি অ্যাডমিন বন্ধ করে দিয়েছেন।")
            except TelegramError:
                pass
        elif op == "on":
            yb_set_blocked(num, False)
            cfg = yb_load(num)
            if all(cfg.get(k) for k in YB_REQUIRED) and (yb_running(num) or not yb_full()):
                cfg["running"] = True
                yb_save(num, cfg)
                YB_FAILS.pop(num, None)
                if not yb_running(num):
                    yb_spawn(num)
        return await show(adm_view_ybot(num))

    # ---------- Users ----------
    if a == "users":
        return await show(adm_view_users(int(p[2]) if len(p) > 2 else 0))
    if a == "usearch":
        ud["adm_wait"] = {"t": "search"}
        return await show(("🔍 Send a user ID, @username or part of the name.", _ADM_CANCEL_KB("adm:users:0")))
    if a == "usr":
        return await show(adm_view_user(int(p[2])))
    if a == "ufm":
        return await show(adm_view_user_features(int(p[2])))
    if a == "uf":
        uid, feat = int(p[2]), p[3]
        if feat in ADM_FEATURES:
            if feat in _adm_cache["user_off"].get(uid, ()):
                adm_run("DELETE FROM user_off WHERE user_id=? AND feature=?", (uid, feat))
            else:
                adm_run("INSERT OR IGNORE INTO user_off(user_id,feature) VALUES(?,?)", (uid, feat))
            _adm_reload_cache()
        return await show(adm_view_user_features(uid))
    if a == "ufr":
        uid = int(p[2])
        adm_run("DELETE FROM user_off WHERE user_id=?", (uid,))
        _adm_reload_cache()
        return await show(adm_view_user_features(uid))
    if a == "ua":
        return await show(adm_view_user_activity(int(p[2])))

    # ---------- Broadcast ----------
    if a == "bc":
        ud.pop("bc", None)
        return await show(adm_view_bc())
    if a == "bcs":
        seg = p[2]
        if seg not in ADM_SEGMENTS:
            return await show(adm_view_bc())
        if seg == "ids":
            ud["adm_wait"] = {"t": "bc_ids"}
            return await show(("🎯 Send the Telegram user IDs (separated by space, comma or new line).",
                               _ADM_CANCEL_KB("adm:bc")))
        ud["bc"] = {"seg": seg, "ids": []}
        ud["adm_wait"] = {"t": "bc_msg"}
        n = len(adm_segment_ids(seg))
        return await show((f"✉️ Audience: {ADM_SEGMENTS[seg]} ({n} users)\n\n"
                           "Now send the message to broadcast — text, photo or video (caption allowed).\n"
                           "⚠️ Don't delete that message until the broadcast is finished.",
                           _ADM_CANCEL_KB("adm:bc")))
    if a == "bcgo":
        bc = ud.get("bc")
        if not bc or "mid" not in bc:
            return await show(("⌛ Session expired. Start again.", _kb([[btn("📢 Broadcast", "adm:bc", None)]])))
        bid = adm_new_broadcast(bc, "sending", adm_now())
        ud.pop("bc", None)
        _adm_spawn(adm_run_broadcast(context.bot, bid))
        return await show((f"🚀 Broadcast #{bid} started. A report will arrive when it finishes.",
                           _kb([[btn("🏠 Panel", "adm:home", None)]])))
    if a == "bcsch":
        bc = ud.get("bc")
        if not bc or "mid" not in bc:
            return await show(("⌛ Session expired. Start again.", _kb([[btn("📢 Broadcast", "adm:bc", None)]])))
        ud["adm_wait"] = {"t": "bc_time"}
        return await show(("⏰ Send the time (Bangladesh time, UTC+6):\n"
                           "• 21:30  → next 21:30\n• 2026-12-15 21:30  → exact date", _ADM_CANCEL_KB("adm:bc")))
    if a == "bcl":
        return await show(adm_view_bc_sched())
    if a == "bcx":
        adm_run("UPDATE broadcasts SET status='cancelled' WHERE id=? AND status='scheduled'", (int(p[2]),))
        return await show(adm_view_bc_sched())
    if a == "bch":
        return await show(adm_view_bc_hist())

    # ---------- Bot Control ----------
    if a == "ctl":
        return await show(adm_view_ctl())
    if a == "feat":
        return await show(adm_view_features())
    if a == "gf":
        f = p[2]
        if f in ADM_FEATURES:
            s = set(_adm_cache["feat_off"])
            s.symmetric_difference_update({f})
            adm_put("feat_off", json.dumps(sorted(s)))
        return await show(adm_view_features())
    if a == "brk":
        return await show(adm_view_brokers())
    if a == "gb":
        k = p[2]
        if k in BROKERS:
            s = set(_adm_cache["broker_off"])
            s.symmetric_difference_update({k})
            adm_put("broker_off", json.dumps(sorted(s)))
        return await show(adm_view_brokers())
    if a == "mnt":
        adm_put("maint", "0" if _adm_cache["maint"] else "1")
        return await show(adm_view_ctl())
    if a == "abk":
        adm_put("auto_backup", "0" if adm_get("auto_backup", "1") == "1" else "1")
        return await show(adm_view_ctl())
    if a == "rel":
        return await show(adm_view_relogin())
    if a == "relq":
        return await show(adm_view_relogin_confirm())
    if a == "relgo":
        adm_put("auth_epoch", str(max(int(time.time()), adm_auth_epoch() + 1)))
        adm_put("auth_ts", str(int(time.time())))
        return await show(adm_view_relogin())
    if a == "reloff":
        adm_put("auth_epoch", None)
        adm_put("auth_ts", None)
        return await show(adm_view_relogin())
    if a == "mntmsg":
        ud["adm_wait"] = {"t": "mnt_msg"}
        cur = adm_get("maint_msg", ADM_DEFAULT_MAINT_MSG)
        return await show((f"✏️ Send the new maintenance message.\n\nCurrent:\n{cur}", _ADM_CANCEL_KB("adm:ctl")))
    if a == "key":
        return await show(adm_view_key())
    if a == "keyset":
        ud["adm_wait"] = {"t": "setkey"}
        return await show(("🔑 Send one or more API keys (separated by space).\n(Your message will be deleted right away.)",
                           _ADM_CANCEL_KB("adm:key")))
    if a == "apis":
        await show(("⏳ Checking all APIs… (up to ~25 seconds)", None))
        txt = await adm_api_status_text()
        return await show((txt, _kb([[btn("🔄 Check again", "adm:apis", None), btn("⬅️ Back", "adm:ctl", None)]])))
    if a == "wel":
        return await show(adm_view_welcome())
    if a == "welt":
        ud["adm_wait"] = {"t": "welcome_text"}
        return await show(("✏️ Send the new Welcome text (same style as before, e.g. **bold**).",
                           _ADM_CANCEL_KB("adm:wel")))
    if a == "welm":
        ud["adm_wait"] = {"t": "welcome_media"}
        return await show(("🎬 Send the video or photo to use in the Welcome message.", _ADM_CANCEL_KB("adm:wel")))
    if a == "welrt":
        adm_put("welcome_text", None)
        return await show(adm_view_welcome())
    if a == "welrm":
        adm_put("welcome_media", None)
        return await show(adm_view_welcome())
    if a == "menu":
        return await show(adm_view_menu(int(p[2]) if len(p) > 2 else 0))
    if a in ("mu", "md"):
        if p[2] in {k for k, _l, _s in ADM_MENU_DEFAULT}:
            idx = adm_menu_move(p[2], -1 if a == "mu" else 1)
            return await show(adm_view_menu(idx // ADM_MENU_PAGE))
        return await show(adm_view_menu(0))
    if a == "mr":
        key = p[2]
        base = {k: l for k, l, _s in ADM_MENU_DEFAULT}
        if key not in base:
            return await show(adm_view_menu(0))
        cur = next(l for k, l, _s in adm_menu_items() if k == key)
        ud["adm_wait"] = {"t": "menu_label", "k": key}
        return await show((f"✏️ Rename button\n\nCurrent: {cur}\nDefault: {base[key]}\n\n"
                           "Send the new name (max 30 chars, emoji allowed).\nSend - to restore the default.",
                           _ADM_CANCEL_KB("adm:menu:0")))
    if a == "mrs":
        adm_put("menu_order", None)
        adm_put("menu_labels", None)
        return await show(adm_view_menu(0))
    if a == "ban":
        return await show(adm_view_banner())
    if a == "bant":
        ud["adm_wait"] = {"t": "banner_text"}
        return await show(("✏️ Send the banner text (max 400 chars).\n"
                           "Characters * _ ` [ ] are removed automatically.", _ADM_CANCEL_KB("adm:ban")))
    if a == "bantg":
        adm_put("banner_on", "0" if adm_get("banner_on") == "1" else "1")
        return await show(adm_view_banner())
    if a == "banc":
        adm_put("banner_text", None)
        adm_put("banner_on", None)
        return await show(adm_view_banner())
    if a == "login":
        return await show(adm_view_login())
    if a == "loginset":
        ud["adm_wait"] = {"t": "login_user"}
        return await show(("🔐 Send the new login USERNAME.\n(Your message will be deleted.)",
                           _ADM_CANCEL_KB("adm:login")))

    # ---------- Stats ----------
    if a == "st":
        return await show(adm_view_stats())
    if a == "stb":
        return await show(adm_view_stats_broker())
    if a == "stp":
        return await show(adm_view_stats_pair())
    if a == "stf":
        return await show(adm_view_stats_feat())
    if a == "ste":
        return await show(adm_view_errors())
    if a == "stec":
        adm_run("DELETE FROM errors")
        return await show(adm_view_errors())

    # ---------- Log / Backup ----------
    if a == "log":
        return await show(adm_view_log(int(p[2]) if len(p) > 2 else 0))
    if a == "bk":
        try:
            buf = await asyncio.to_thread(adm_backup_bytes)
            fn = f"swift_backup_{datetime.now(ADM_TZ).strftime('%Y%m%d_%H%M')}.zip"
            await context.bot.send_document(
                chat_id=chat_id, document=buf, filename=fn,
                caption="💾 Backup: users, settings, logs, stats, emoji files.\n(API key & bot token are not included.)")
        except Exception as e:
            adm_log_error(e, update)
            await context.bot.send_message(chat_id=chat_id, text=f"❌ Backup failed: {str(e)[:200]}")
        return


async def adm_capture(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """মালিকের পাঠানো টেক্সট/মিডিয়া, যখন প্যানেল কোনো ইনপুট চাইছে।"""
    global CHART_API_KEY
    ud = context.user_data
    w = ud.get("adm_wait")
    if not w:
        return
    msg = update.effective_message
    if msg is None:
        return
    chat_id = update.effective_chat.id
    t = w.get("t")
    text = (msg.text or "").strip()

    async def say(txt, kb=None):
        await context.bot.send_message(chat_id=chat_id, text=txt, reply_markup=kb)

    async def wipe():
        try:
            await msg.delete()
        except Exception:
            pass

    try:
        if t == "search":
            ud.pop("adm_wait", None)
            s = text.lstrip("@")
            conds, args = ["username LIKE ?", "name LIKE ?"], [f"%{s}%", f"%{s}%"]
            if s.isdigit():
                conds.append("user_id=?")
                args.append(int(s))
            rows = adm_rows(
                "SELECT user_id,username,name,last_seen,blocked FROM users WHERE user_id!=? AND ("
                + " OR ".join(conds) + ") ORDER BY last_seen DESC LIMIT 10", [OWNER_ID] + args)
            kb = [[btn(adm_user_label(r), f"adm:usr:{r[0]}", None)] for r in rows]
            kb.append([btn("🔍 Search again", "adm:usearch", "primary"), btn("⬅️ Users", "adm:users:0", None)])
            await say(f"🔍 Results for '{text[:40]}': {len(rows)}", _kb(kb))

        elif t == "bc_ids":
            ids = list(dict.fromkeys(int(x) for x in re.findall(r"\d{5,}", bn_to_en(text))))
            if not ids:
                await say("❌ No valid IDs found. Send numeric Telegram IDs.", _ADM_CANCEL_KB("adm:bc"))
            else:
                ud["bc"] = {"seg": "ids", "ids": ids}
                ud["adm_wait"] = {"t": "bc_msg"}
                await say(f"✅ {len(ids)} ID(s) saved.\n\n✉️ Now send the message to broadcast "
                          "(text, photo or video).\n⚠️ Don't delete it until the broadcast is finished.",
                          _ADM_CANCEL_KB("adm:bc"))

        elif t == "bc_msg":
            bc = ud.get("bc") or {"seg": "all", "ids": []}
            bc["from"], bc["mid"] = chat_id, msg.message_id
            ud["bc"] = bc
            ud.pop("adm_wait", None)
            n = len(adm_segment_ids(bc["seg"], bc.get("ids")))
            if n == 0:
                await say("⚠️ This audience has no users right now.", _kb([[btn("📢 Broadcast", "adm:bc", None)]]))
            else:
                await say(f"👆 This message will be sent.\n🎯 Audience: {ADM_SEGMENTS[bc['seg']]} ({n} users)",
                          _kb([[btn("🚀 Send now", "adm:bcgo", "success"), btn("⏰ Schedule", "adm:bcsch", "primary")],
                               [btn("❌ Cancel", "adm:bc", "danger")]]))

        elif t == "bc_time":
            dt = adm_parse_time(text)
            bc = ud.get("bc")
            if dt is None:
                await say("❌ Invalid or past time. Use 21:30 or 2026-12-15 21:30 (Bangladesh time).",
                          _ADM_CANCEL_KB("adm:bc"))
            elif not bc or "mid" not in bc:
                ud.pop("adm_wait", None)
                await say("⌛ Session expired. Start again.", _kb([[btn("📢 Broadcast", "adm:bc", None)]]))
            else:
                bid = adm_new_broadcast(bc, "scheduled", int(dt.timestamp()))
                ud.pop("bc", None)
                ud.pop("adm_wait", None)
                await say(f"⏰ Broadcast #{bid} scheduled for {dt.strftime('%d.%m.%Y %H:%M')} (BD time).\n"
                          "⚠️ Keep the message in this chat until then.",
                          _kb([[btn("📅 Scheduled", "adm:bcl", None), btn("🏠 Panel", "adm:home", None)]]))

        elif t == "mnt_msg":
            ud.pop("adm_wait", None)
            if text:
                adm_put("maint_msg", text[:500])
            await say("✅ Maintenance message updated.", _kb([[btn("⬅️ Back", "adm:ctl", None)]]))

        elif t == "setkey":
            ud.pop("adm_wait", None)
            await wipe()
            new = text.split()
            if not new or any(len(k) < 6 for k in new):
                await say("❌ Invalid key.", _kb([[btn("⬅️ Back", "adm:key", None)]]))
            else:
                for key in new:
                    CHART_API_KEY = key
                    pool_add(key)
                await say(f"🔑 {len(new)} key(s) added.\n\n{pool_status()}",
                          _kb([[btn("📡 API Status", "adm:apis", None), btn("⬅️ Back", "adm:ctl", None)]]))

        elif t == "welcome_text":
            if not text:
                await say("❌ Send some text.", _ADM_CANCEL_KB("adm:wel"))
            else:
                ud.pop("adm_wait", None)
                adm_put("welcome_text", text[:900])
                await say("✅ Welcome text updated.", _kb([[btn("⬅️ Back", "adm:wel", None)]]))

        elif t == "welcome_media":
            kind, fid = None, None
            if msg.video:
                kind, fid = "video", msg.video.file_id
            elif msg.photo:
                kind, fid = "photo", msg.photo[-1].file_id
            if not kind:
                await say("❌ Send a video or a photo.", _ADM_CANCEL_KB("adm:wel"))
            else:
                ud.pop("adm_wait", None)
                adm_put("welcome_media", f"{kind}:{fid}")
                await say(f"✅ Welcome {kind} updated.", _kb([[btn("⬅️ Back", "adm:wel", None)]]))

        elif t == "menu_label":
            key = w.get("k")
            base = {k: l for k, l, _s in ADM_MENU_DEFAULT}
            if key not in base:
                ud.pop("adm_wait", None)
                await say("⌛ Session expired.", _kb([[btn("🎛 Menu", "adm:menu:0", None)]]))
            elif not text:
                await say("❌ Send a name, or - to restore the default.", _ADM_CANCEL_KB("adm:menu:0"))
            else:
                _order, labels = _adm_menu_cfg()
                if text == "-" or text == base[key]:
                    labels.pop(key, None)
                else:
                    labels[key] = text[:30]
                adm_put("menu_labels", json.dumps(labels, ensure_ascii=False) if labels else None)
                ud.pop("adm_wait", None)
                idx = [k for k, _l, _s in adm_menu_items()].index(key)
                await say("✅ Button name updated.", _kb([[btn("🎛 Menu", f"adm:menu:{idx // ADM_MENU_PAGE}", None)]]))

        elif t == "banner_text":
            clean = adm_clean_banner(text)
            if not clean:
                await say("❌ Send some text.", _ADM_CANCEL_KB("adm:ban"))
            else:
                ud.pop("adm_wait", None)
                adm_put("banner_text", clean)
                adm_put("banner_on", "1")
                await say("✅ Banner saved and turned ON.", _kb([[btn("📣 Banner", "adm:ban", None)]]))

        elif t == "login_user":
            await wipe()
            if not text:
                await say("❌ Send a username.", _ADM_CANCEL_KB("adm:login"))
            else:
                ud["adm_wait"] = {"t": "login_pass", "u": text}
                await say("🔑 Now send the new PASSWORD.\n(Your message will be deleted.)",
                          _ADM_CANCEL_KB("adm:login"))

        elif t == "login_pass":
            await wipe()
            if not text:
                await say("❌ Send a password.", _ADM_CANCEL_KB("adm:login"))
            else:
                ud.pop("adm_wait", None)
                adm_put("login_user", w.get("u"))
                adm_put("login_pass", text)
                await say("✅ Login code updated.", _kb([[btn("⬅️ Back", "adm:login", None)]]))

        else:
            ud.pop("adm_wait", None)
    except ApplicationHandlerStop:
        raise
    except Exception as e:
        ud.pop("adm_wait", None)
        adm_log_error(e, update)
        try:
            await say("⚠️ Error: " + str(e)[:200])
        except Exception:
            pass
    raise ApplicationHandlerStop


# =====================================================================
#  YOUR BOT  —  ইউজার নিজের টোকেন দিয়ে এই বট চালাতে পারবে
# =====================================================================
import sys
import shutil
import subprocess

YB_DIR = os.path.join(os.getenv("DATA_DIR") or _BASE_DIR, "clones")
YB_MAX = int(os.getenv("MAX_CLONES", "0"))       # 0 = কোনো সীমা নেই
YB_PROCS = {}                                    # {user_id: Popen}
YB_FAILS = {}
YB_KEYS = {}                                     # কোন key দিয়ে চালু হয়েছে
_YB_TOKEN_RE = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{30,}$")

# key: (বাটনের নাম, ইনপুটের নির্দেশ)
YB_FIELDS = {
    "token": ("🔑 Bot Token", "@BotFather থেকে পাওয়া Bot Token পাঠান।"),
    "admin": ("👤 Admin ID", "Admin এর Telegram numeric ID পাঠান।"),
    "brand": ("✏️ Bot Name", "বটের নাম পাঠান (২-২৪ অক্ষর)।"),
    "dm": ("📞 DM Username", "সিগন্যালের সাথে যে DM username দেখাবে তা পাঠান (যেমন @yourname)। ডিফল্টে ফিরতে - পাঠান।"),
    "mark": ("💧 Watermark", "চার্টের watermark লেখা পাঠান (২-২০ অক্ষর)।"),
    "user": ("🔐 Username", "আপনার বটের login username পাঠান।"),
    "pass": ("🔐 Password", "আপনার বটের login password পাঠান (কমপক্ষে ৬ অক্ষর)।"),
    "err": ("⚠️ Error Message", "API/এরর হলে যে মেসেজ দেখাবে তা পাঠান। ডিফল্টে ফিরতে - পাঠান।"),
}
YB_REQUIRED = ("token", "admin", "brand", "user", "pass")


def _yb_dir(uid):
    return os.path.join(YB_DIR, str(int(uid)))


def yb_load(uid) -> dict:
    try:
        with open(os.path.join(_yb_dir(uid), "config.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def yb_save(uid, cfg):
    os.makedirs(_yb_dir(uid), exist_ok=True)
    path = os.path.join(_yb_dir(uid), "config.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)
    os.chmod(tmp, 0o600)                          # টোকেন অন্য সিস্টেম ইউজার পড়তে পারবে না
    os.replace(tmp, path)


def yb_all_ids():
    if not os.path.isdir(YB_DIR):
        return []
    return [int(n) for n in os.listdir(YB_DIR) if n.isdigit()]


def yb_running(uid) -> bool:
    p = YB_PROCS.get(uid)
    return p is not None and p.poll() is None


def yb_count() -> int:
    return sum(1 for u in list(YB_PROCS) if yb_running(u))


def yb_full() -> bool:
    return YB_MAX > 0 and yb_count() >= YB_MAX


def yb_blocked() -> set:
    try:
        return set(json.loads(adm_get("yb_blocked", "[]")))
    except Exception:
        return set()


def yb_set_blocked(uid, blocked: bool):
    ids = yb_blocked()
    if blocked:
        ids.add(uid)
    else:
        ids.discard(uid)
    adm_put("yb_blocked", json.dumps(sorted(ids)))


def _yb_status(uid, blocked) -> str:
    return "⛔" if uid in blocked else "🟢" if yb_running(uid) else "🔴"


def adm_view_ybots(page=0):
    blocked = yb_blocked()
    ids = [u for u in yb_all_ids() if yb_load(u).get("token")]
    ids.sort(key=lambda u: (not yb_running(u), u))          # চালু বট আগে
    pages = max(1, (len(ids) + ADM_PAGE - 1) // ADM_PAGE)
    page = max(0, min(page, pages - 1))
    text = (f"🤖 USER BOTS\n{_ADM_LINE}\nTotal: {len(ids)}  |  🟢 Running: {yb_count()}\n"
            f"⛔ Blocked: {len(blocked)}\nPage {page + 1}/{pages}")
    kb = []
    for u in ids[page * ADM_PAGE:(page + 1) * ADM_PAGE]:
        cfg = yb_load(u)
        who = cfg.get("owner_name") or str(u)
        kb.append([btn(f"{_yb_status(u, blocked)} @{cfg.get('bot_username') or '?'} • {who}"[:60],
                       f"adm:yb:v:{u}", None)])
    nav = []
    if page > 0:
        nav.append(btn("◀️ Prev", f"adm:yb:l:{page - 1}", None))
    if page < pages - 1:
        nav.append(btn("Next ▶️", f"adm:yb:l:{page + 1}", None))
    if nav:
        kb.append(nav)
    kb.append([btn("🔄 Refresh", f"adm:yb:l:{page}", None), btn("⬅️ Back", "adm:home", None)])
    return text, _kb(kb)


def adm_view_ybot(uid):
    cfg, blocked = yb_load(uid), yb_blocked()
    state = "⛔ Blocked" if uid in blocked else "🟢 Running" if yb_running(uid) else "🔴 Stopped"
    uname = f"@{cfg['owner_username']}" if cfg.get("owner_username") else "—"
    text = (f"🤖 @{cfg.get('bot_username') or '?'}\n{_ADM_LINE}\n"
            f"✏️ Bot name: {cfg.get('brand') or '—'}\n"
            f"🙍 User: {cfg.get('owner_name') or '—'} ({uname})\n"
            f"🆔 User ID: {uid}\n👤 Bot Admin ID: {cfg.get('admin') or '—'}\n"
            f"Status: {state}")
    action = (btn("✅ Allow & Start", f"adm:yb:on:{uid}", "success") if uid in blocked
              else btn("⛔ Stop & Block", f"adm:yb:off:{uid}", "danger"))
    return text, _kb([[action], [btn("⬅️ Back", "adm:yb:l:0", None)]])


def yb_spawn(uid):
    if uid in yb_blocked():
        return
    cfg = yb_load(uid)
    env = dict(os.environ)
    env.update({
        "IS_CLONE": "1",
        "BOT_TOKEN": cfg["token"],
        "OWNER_ID": str(cfg["admin"]),
        "DATA_DIR": _yb_dir(uid),
        "BRAND_NAME": cfg["brand"],
        "WATERMARK": cfg.get("mark") or cfg["brand"],
        "DM_USER": cfg.get("dm") or "",
        "LOGIN_USER": cfg["user"],
        "LOGIN_PASS": cfg["pass"],
        "CHART_API_KEY": CHART_API_KEY,
        "KEY_POOL_FILE": os.path.abspath(KEY_POOL_FILE),
        "API_ERROR_MSG": cfg.get("err") or "",
    })
    with open(os.path.join(_yb_dir(uid), "bot.log"), "w") as log:
        YB_PROCS[uid] = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__)],
            env=env, cwd=_BASE_DIR, stdout=log, stderr=subprocess.STDOUT)
    YB_KEYS[uid] = CHART_API_KEY


def yb_kill(uid):
    p = YB_PROCS.pop(uid, None)
    if p is None or p.poll() is not None:
        return
    p.terminate()
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()


def _yb_view(uid):
    cfg = yb_load(uid)
    lines = ["🤖 YOUR BOT", ""]
    for key, (label, _h) in YB_FIELDS.items():
        val = cfg.get(key)
        if val and key == "pass":
            val = "******"
        empty = "— (নাম)" if key == "mark" else "@shakwat33s" if key == "dm" else "❌ STB API ERROR" if key == "err" else "❗ দিন"
        lines.append(f"{label}: {val or empty}")
    if cfg.get("bot_username"):
        lines.append(f"\n🔗 @{cfg['bot_username']}")
    lines.append(f"\nStatus: {'🟢 Running' if yb_running(uid) else '🔴 Stopped'}")
    fields = [btn(label, f"yb:set:{key}", "primary") for key, (label, _h) in YB_FIELDS.items()]
    rows = [fields[i:i + 2] for i in range(0, len(fields), 2)]
    rows.append([btn("▶️ RUN", "yb:run", "success"), btn("⏹ STOP", "yb:stop", "danger")])
    rows.append([btn("🗑 DELETE MY BOT", "yb:del", "danger")])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def yb_show(context, chat_id, uid, note=""):
    text, kb = _yb_view(uid)
    await context.bot.send_message(chat_id, (note + "\n\n" if note else "") + text, reply_markup=kb)


async def yb_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid, chat_id = q.from_user.id, q.message.chat_id
    if q.message.chat.type != "private":
        await context.bot.send_message(chat_id, "🔒 YOUR BOT শুধু private chat এ ব্যবহার করুন।")
        return
    if uid != OWNER_ID and ("yourbot" in _adm_cache["feat_off"]
                            or "yourbot" in _adm_cache["user_off"].get(uid, ())):
        await context.bot.send_message(chat_id, "🚫 This feature is disabled by the admin.")
        return
    context.user_data.pop("yb_wait", None)
    act = q.data
    cfg = yb_load(uid)
    cfg["owner_name"] = q.from_user.full_name or ""
    cfg["owner_username"] = q.from_user.username or ""

    if act == "yourbot":
        cfg.setdefault("admin", uid)
        yb_save(uid, cfg)
        await yb_show(context, chat_id, uid)

    elif act.startswith("yb:set:"):
        key = act.split(":")[2]
        context.user_data["yb_wait"] = key
        await context.bot.send_message(chat_id, "✍️ " + YB_FIELDS[key][1])

    elif act == "yb:run":
        if uid in yb_blocked():
            await yb_show(context, chat_id, uid, "⛔ অ্যাডমিন আপনার বট বন্ধ রেখেছেন।")
            return
        missing = [YB_FIELDS[k][0] for k in YB_REQUIRED if not cfg.get(k)]
        if missing:
            await yb_show(context, chat_id, uid, "❌ আগে এগুলো দিন: " + ", ".join(missing))
            return
        if not yb_running(uid) and yb_full():
            await yb_show(context, chat_id, uid, "⚠️ এখন সব slot ভর্তি। পরে চেষ্টা করুন।")
            return
        await asyncio.to_thread(yb_kill, uid)     # নতুন সেটিং নিতে রিস্টার্ট
        YB_FAILS.pop(uid, None)
        yb_spawn(uid)
        await asyncio.sleep(5)
        if yb_running(uid):
            cfg["running"] = True
            yb_save(uid, cfg)
            await yb_show(context, chat_id, uid,
                          f"✅ বট চালু হয়েছে! @{cfg.get('bot_username', '')} এ গিয়ে /start দিন। Admin panel: /admin")
        else:
            await yb_show(context, chat_id, uid, "❌ বট চালু হয়নি। Token ঠিক আছে কিনা দেখে আবার চেষ্টা করুন।")

    elif act == "yb:stop":
        cfg["running"] = False
        yb_save(uid, cfg)
        await asyncio.to_thread(yb_kill, uid)
        await yb_show(context, chat_id, uid, "⏹ বট বন্ধ করা হয়েছে।")

    elif act == "yb:del":
        await context.bot.send_message(
            chat_id, "⚠️ আপনার বটের সব সেটিং ও ইউজার ডাটা মুছে যাবে। নিশ্চিত?",
            reply_markup=InlineKeyboardMarkup([[btn("🗑 হ্যাঁ, মুছুন", "yb:delyes", "danger"),
                                                btn("⬅️ না", "yourbot", None)]]))

    elif act == "yb:delyes":
        await asyncio.to_thread(yb_kill, uid)
        shutil.rmtree(_yb_dir(uid), ignore_errors=True)
        await context.bot.send_message(chat_id, "✅ মুছে ফেলা হয়েছে।")


async def yb_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    key = context.user_data.get("yb_wait")
    if not key:
        return
    uid, chat_id = update.effective_user.id, update.effective_chat.id
    if uid != OWNER_ID and (_adm_cache["maint"] or not adm_is_authed(uid)):
        context.user_data.pop("yb_wait", None)
        return
    val = (update.message.text or "").strip()
    if key == "pass":
        try:
            await update.message.delete()         # গোপন তথ্য চ্যাটে থাকবে না
        except TelegramError:
            pass

    cfg, err = yb_load(uid), None
    if key == "token":
        if not _YB_TOKEN_RE.match(val):
            err = "Token এর format ঠিক নেই।"
        elif val == TOKEN or any(u != uid and yb_load(u).get("token") == val for u in yb_all_ids()):
            err = "এই token আগে থেকেই ব্যবহার হচ্ছে।"
        else:
            try:
                r = await asyncio.to_thread(requests.get, f"https://api.telegram.org/bot{val}/getMe", timeout=15)
                data = r.json()
                if data.get("ok"):
                    cfg["bot_username"] = data["result"].get("username", "")
                else:
                    err = "Telegram এই token গ্রহণ করেনি।"
            except Exception:
                err = "Token যাচাই করা যায়নি, আবার পাঠান।"
    elif key == "admin":
        if val.isdigit() and 5 <= len(val) <= 15:
            val = int(val)
        else:
            err = "শুধু numeric ID পাঠান।"
    elif key in ("brand", "mark"):
        limit = 24 if key == "brand" else 20
        if not (2 <= len(val) <= limit) or any(c in val for c in "*_`[]<>\n"):
            err = f"২-{limit} অক্ষর দিন, * _ ` [ ] < > ছাড়া।"
    elif key == "user" and not (2 <= len(val) <= 32):
        err = "২-৩২ অক্ষরের username দিন।"
    elif key == "pass" and not (6 <= len(val) <= 64):
        err = "৬-৬৪ অক্ষরের password দিন।"
    elif key == "dm":
        if val == "-":
            val = ""
        else:
            val = "@" + val.lstrip("@")
            if not re.fullmatch(r"@[A-Za-z0-9_]{3,32}", val):
                err = "সঠিক username দিন (যেমন @yourname)।"
    elif key == "err":
        if val == "-":
            val = ""
        elif not (2 <= len(val) <= 200) or any(c in val for c in "*_`["):
            err = "২-২০০ অক্ষর দিন, * _ ` [ ছাড়া।"

    if err:
        await context.bot.send_message(chat_id, f"❌ {err}")
    else:
        context.user_data.pop("yb_wait", None)
        cfg[key] = val
        cfg["owner_name"] = update.effective_user.full_name or ""
        cfg["owner_username"] = update.effective_user.username or ""
        yb_save(uid, cfg)
        note = "✅ সেভ হয়েছে।" + (" পরিবর্তন কার্যকর করতে RUN চাপুন।" if yb_running(uid) else "")
        await yb_show(context, chat_id, uid, note)
    raise ApplicationHandlerStop


async def yb_cancel_wait(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """কমান্ড বা অন্য বাটন চাপলে অপেক্ষমাণ ইনপুট বাতিল।"""
    q = update.callback_query
    if q is not None and (q.data or "").startswith(("yb:", "yourbot")):
        return
    if q is not None or (update.message and (update.message.text or "").startswith("/")):
        context.user_data.pop("yb_wait", None)


async def yb_watchdog():
    """বন্ধ হয়ে যাওয়া বট আবার চালু করে (টানা ৫ বার ব্যর্থ হলে থেমে যায়)।"""
    while True:
        await asyncio.sleep(60)
        for uid in yb_all_ids():
            try:
                if not yb_load(uid).get("running"):
                    continue
                if yb_running(uid):
                    YB_FAILS.pop(uid, None)
                    if YB_KEYS.get(uid) != CHART_API_KEY:
                        await asyncio.to_thread(yb_kill, uid)
                        yb_spawn(uid)
                elif YB_FAILS.get(uid, 0) < 5 and not yb_full():
                    YB_FAILS[uid] = YB_FAILS.get(uid, 0) + 1
                    yb_spawn(uid)
            except Exception as e:
                logging.warning("YOUR BOT watchdog (%s): %s", uid, e)


def yb_start_saved():
    """মূল বট রিস্টার্ট হলে আগের চালু বটগুলো আবার চালু হবে।"""
    for uid in yb_all_ids():
        try:
            if yb_load(uid).get("running") and not yb_full():
                yb_spawn(uid)
        except Exception as e:
            logging.warning("YOUR BOT চালু হয়নি (%s): %s", uid, e)


def yb_register(app):
    app.add_handler(TypeHandler(Update, yb_cancel_wait), group=-4)
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND, yb_text), group=-3)
    app.add_handler(CallbackQueryHandler(yb_cb, pattern=r"^(yourbot$|yb:)"))


def main():
    print(f"✅ BUILD: {BUILD_TAG} (MARKET LIVE এ স্ক্রিনশট চালু)")
    if not TOKEN:
        raise SystemExit("BOT_TOKEN সেট করা নেই। আগে: export BOT_TOKEN='আপনার_টোকেন'")
    if not CHART_API_KEY:
        print("⚠️ CHART_API_KEY সেট করা নেই; API থেকে ডাটা আনা কাজ করবে না।")
    if not IS_CLONE:
        load_api_key()
    adm_db()
    print("✅ Admin panel ready — owner এ /admin লিখুন")
    load_removed_emojis()
    load_premium_emojis()
    print(f"Premium ইমোজি লোড হয়েছে: {len(PREMIUM_EMOJI)}টি")
    if not OWNER_ID:
        print("ℹ️ Premium ইমোজি সেট করতে: বটে /myid লিখে আপনার ID নিন, ফাইলে OWNER_ID = সেই নম্বর বসান, রিস্টার্ট করুন, তারপর বটে /setemoji লিখুন।")
    app = Application.builder().bot(PremiumBot(
        token=TOKEN,
        request=HTTPXRequest(connection_pool_size=32, connect_timeout=30, read_timeout=30,
                             write_timeout=30, pool_timeout=30),
    )).post_init(_adm_post_init_all).post_shutdown(adm_post_shutdown).build()

    login_h = ConversationHandler(
        entry_points=[CommandHandler('start', start)],
        states={
            LOGIN_USER: [MessageHandler(filters.TEXT & ~filters.COMMAND, process_username)],
            LOGIN_PASS: [MessageHandler(filters.TEXT & ~filters.COMMAND, process_password)],
        },
        fallbacks=[CommandHandler('start', start)]
    )

    checker_h = ConversationHandler(
        entry_points=[CallbackQueryHandler(checker_start, pattern=rf'^{_BK}checker$')],
        states={
            CHECKER_WAIT_SIGNALS: [MessageHandler(filters.TEXT & ~filters.COMMAND, checker_receive_signals)],
            CHECKER_WAIT_DATE: [
                CallbackQueryHandler(checker_date_cb, pattern='^chk_date:'),
                MessageHandler(filters.TEXT & ~filters.COMMAND, checker_date_text),
            ],
            CHECKER_WAIT_TZ: [
                CallbackQueryHandler(checker_tz_cb, pattern='^chk_tz:'),
                MessageHandler(filters.TEXT & ~filters.COMMAND, checker_tz_text),
            ],
            CHECKER_WAIT_MTG: [
                CallbackQueryHandler(checker_mtg_cb, pattern='^chk_mtg:'),
                MessageHandler(filters.TEXT & ~filters.COMMAND, checker_mtg_text),
            ],
        },
        fallbacks=[CommandHandler('cancel', cancel_cmd)],
        allow_reentry=True,
    )

    signal_h = ConversationHandler(
        entry_points=[CallbackQueryHandler(fs_start, pattern=rf'^{_BK}(otc_fs|future_signal)$')],
        states={
            START_TIME: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_start_time)],
            END_TIME: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_end_time)],
            DAYS_COUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_days_count)],
        },
        fallbacks=[CommandHandler('cancel', cancel_cmd)],
        allow_reentry=True,
    )

    ai_h = ConversationHandler(
        entry_points=[CallbackQueryHandler(ai_signal_start, pattern=rf'^{_BK}ai_signal$')],
        states={AI_WAIT_PHOTO: [MessageHandler(filters.PHOTO, process_ai_screenshot)]},
        fallbacks=[CommandHandler('cancel', cancel_cmd)]
    )

    tools_h = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(checker2_start, pattern=rf'^{_BK}checker2$'),
            CallbackQueryHandler(swap_start, pattern='^swap$'),
            CallbackQueryHandler(formatter_start, pattern='^formatter$'),
            CallbackQueryHandler(font_start, pattern='^text_font$'),
            CallbackQueryHandler(timeconv_start, pattern='^time_conv$'),
        ],
        states={
            TOOL_WAIT_CHK2: [MessageHandler(filters.TEXT & ~filters.COMMAND, checker2_receive)],
            TOOL_WAIT_SWAP: [MessageHandler(filters.TEXT & ~filters.COMMAND, swap_receive)],
            TOOL_WAIT_FORMAT: [MessageHandler(filters.TEXT & ~filters.COMMAND, formatter_receive)],
            TOOL_WAIT_FONT: [MessageHandler(filters.TEXT & ~filters.COMMAND, font_receive)],
            TOOL_WAIT_TCL: [MessageHandler(filters.TEXT & ~filters.COMMAND, timeconv_receive_list)],
            TOOL_WAIT_TCZ: [
                CallbackQueryHandler(timeconv_tz_cb, pattern='^tc_tz:'),
                MessageHandler(filters.TEXT & ~filters.COMMAND, timeconv_tz_text),
            ],
        },
        fallbacks=[CommandHandler('cancel', cancel_cmd)],
        allow_reentry=True,
    )

    # --- অ্যাডমিন প্যানেল ---
    app.add_handler(TypeHandler(Update, adm_gate), group=-2)     # ট্র্যাকিং + মেইনটেনেন্স/ফিচার/ব্রোকার গেট
    # ফিচার বাটনে চাপলে আগে ব্রোকার জিজ্ঞেস করবে
    app.add_handler(CallbackQueryHandler(
        broker_gate, pattern=rf"^(bk:\w+:)?({'|'.join(BROKER_FEATURES)})$"), group=-1)
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.User(OWNER_ID) & ~filters.COMMAND,
                                   adm_capture), group=-1)        # প্যানেলের টেক্সট/মিডিয়া ইনপুট
    if not IS_CLONE:
        yb_register(app)
    app.add_handler(CommandHandler('admin', adm_cmd))
    app.add_handler(CallbackQueryHandler(adm_cb, pattern=r'^adm:'))

    app.add_handler(login_h)
    app.add_handler(checker_h)
    app.add_handler(signal_h)
    app.add_handler(ai_h)
    app.add_handler(tools_h)

    app.add_handler(CommandHandler('myid', cmd_myid))
    if not IS_CLONE:
        app.add_handler(CommandHandler('setkey', cmd_setkey, filters=filters.UpdateType.MESSAGE))
        app.add_handler(CommandHandler('mykey', cmd_mykey, filters=filters.UpdateType.MESSAGE))
        app.add_handler(CommandHandler('delkey', cmd_delkey, filters=filters.UpdateType.MESSAGE))
    app.add_handler(CommandHandler('setemoji', cmd_setemoji))
    app.add_handler(CommandHandler('done', cmd_done))
    app.add_handler(CommandHandler('emojipack', cmd_emojipack))
    app.add_handler(CommandHandler('emojilist', cmd_emojilist))
    app.add_handler(CommandHandler('removeemoji', cmd_removeemoji))
    app.add_handler(CommandHandler('removepack', cmd_removepack))
    app.add_handler(CommandHandler('clearemoji', cmd_clearemoji))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, capture_emoji), group=1)

    app.add_handler(CallbackQueryHandler(show_loss_candles_callback, pattern='^show_loss_candles$'))
    app.add_handler(CallbackQueryHandler(otc_live_signal, pattern=rf'^{_BK}otc_live$'))
    app.add_handler(CallbackQueryHandler(real_live_signal, pattern=rf'^{_BK}market_live$'))
    app.add_handler(CallbackQueryHandler(premium_emoji_info, pattern='^emoji$'))
    app.add_handler(CallbackQueryHandler(payouts_cb, pattern='^(payouts|po:.*)$'))
    app.add_handler(CallbackQueryHandler(pair_list_cb, pattern='^pair_list$'))
    app.add_handler(CallbackQueryHandler(tool_pick_pair, pattern=rf'^{_BK}(candles|backtest|trend)$'))
    app.add_handler(CallbackQueryHandler(tool_pair_selected, pattern='^pk:'))
    app.add_handler(CallbackQueryHandler(recent_trend_cb, pattern=rf'^{_BK}recent_trend$'))
    app.add_handler(CallbackQueryHandler(news_cb, pattern='^news$'))
    app.add_handler(CallbackQueryHandler(news_filter_cb, pattern='^news_filter$'))
    app.add_handler(CallbackQueryHandler(handle_buttons))

    async def _on_error(update, context):
        logging.error("Unhandled error: %s", context.error, exc_info=context.error)
        adm_log_error(context.error, update)
    app.add_error_handler(_on_error)

    print(f"{BRAND} Bot is Running with UTC+06:00 Offset & Full API Signals...")
    app.run_polling(bootstrap_retries=-1)


if __name__ == '__main__':
    main()
