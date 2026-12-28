
import os
import io
import re
import json
import base64
import asyncio
import logging
import random
import time
import threading

import requests
import psycopg

from PIL import Image, ImageDraw, ImageFont, ImageOps
from ddgs import DDGS

from telegram import Update
from telegram.ext import (
    Application,
    MessageHandler,
    ContextTypes,
    filters,
)


# ============================================================
# CONFIG
# ============================================================

BOT_TOKEN = os.getenv("BOT_TOKEN")
DATABASE_URL = os.getenv("DATABASE_URL")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")

GROQ_MODEL = "qwen/qwen3.8-27b"

PORT = int(os.getenv("PORT", "10000"))
WEBHOOK_PATH = os.getenv("WEBHOOK_PATH", "telegram").strip("/")
WEBHOOK_SECRET_TOKEN = os.getenv("WEBHOOK_SECRET_TOKEN")
BASE_URL = os.getenv("RENDER_EXTERNAL_URL") or os.getenv("BASE_URL")

MAX_IMAGE_SIZE = 8 * 1024 * 1024
MIN_CONFIDENCE = 0.75

# Не больше двух проверок при первоначальном поиске.
MAX_VISION_CHECKS = 2

# Пауза между запросами Vision.
VISION_INTERVAL = 25

# Сколько подтверждённых кадров хранить на персонажа.
MAX_CACHED_IMAGES = 8

# Попытка найти новый кадр каждые 4 сообщения.
REFRESH_EVERY = 4

if not BOT_TOKEN:
    raise RuntimeError("Не задан BOT_TOKEN")

if not DATABASE_URL:
    raise RuntimeError("Не задан DATABASE_URL")

if not GROQ_API_KEY:
    raise RuntimeError("Не задан GROQ_API_KEY")

if not BASE_URL:
    raise RuntimeError("Не задан RENDER_EXTERNAL_URL или BASE_URL")


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

logger = logging.getLogger("squid-game-bot")


# ============================================================
# CHARACTERS
# ============================================================

CHARACTERS = {
    "Чон-бэ": {
        "aliases": "Jung-bae, Jung Bae, Lee Seo-hwan",
        "queries": [
            '"Jung-bae" "Squid Game" still',
            '"Lee Seo-hwan" "Squid Game" scene',
            '"Jung Bae" Squid Game screenshot',
        ],
    },

    "Ён-сик": {
        "aliases": "Yong-sik, Yong Sik, Yang Dong-geun, Player 007",
        "queries": [
            '"Yong-sik" "Squid Game" still',
            '"Yang Dong-geun" "Squid Game" scene',
            '"Player 007" "Squid Game" screenshot',
        ],
    },

    "Сон Ги-хун": {
        "aliases": "Seong Gi-hun, Gi-hun, Lee Jung-jae, Player 456",
        "queries": [
            '"Seong Gi-hun" "Squid Game" still',
            '"Lee Jung-jae" "Squid Game" scene',
            '"Player 456" Squid Game screenshot',
        ],
    },

    "Док-су": {
        "aliases": "Jang Deok-su, Deok-su, Heo Sung-tae",
        "queries": [
            '"Jang Deok-su" "Squid Game" still',
            '"Heo Sung-tae" "Squid Game" scene',
            '"Deok-su" Squid Game screenshot',
        ],
    },

    "Танос": {
        "aliases": "Thanos, Player 230, Choi Seung-hyun, T.O.P.",
        "queries": [
            '"Thanos" "Squid Game" still',
            '"Choi Seung-hyun" "Squid Game" scene',
            '"Player 230" Squid Game screenshot',
        ],
    },

    "Чо Сан-у": {
        "aliases": "Cho Sang-woo, Park Hae-soo, Player 218",
        "queries": [
            '"Cho Sang-woo" "Squid Game" still',
            '"Park Hae-soo" "Squid Game" scene',
            '"Player 218" Squid Game screenshot',
        ],
    },

    "Кан Сэ-бёк": {
        "aliases": "Kang Sae-byeok, Jung Ho-yeon, Player 067",
        "queries": [
            '"Kang Sae-byeok" "Squid Game" still',
            '"Jung Ho-yeon" "Squid Game" scene',
            '"Player 067" Squid Game screenshot',
        ],
    },

    "Али": {
        "aliases": "Ali Abdul, Anupam Tripathi, Player 199",
        "queries": [
            '"Ali Abdul" "Squid Game" still',
            '"Anupam Tripathi" "Squid Game" scene',
            '"Player 199" Squid Game screenshot',
        ],
    },

    "Хан Ми-нё": {
        "aliases": "Han Mi-nyeo, Kim Joo-ryoung, Player 212",
        "queries": [
            '"Han Mi-nyeo" "Squid Game" still',
            '"Kim Joo-ryoung" "Squid Game" scene',
            '"Player 212" Squid Game screenshot',
        ],
    },

    "Хван Джун-хо": {
        "aliases": "Hwang Jun-ho, Wi Ha-joon",
        "queries": [
            '"Hwang Jun-ho" "Squid Game" still',
            '"Wi Ha-joon" "Squid Game" scene',
            'Squid Game detective Jun-ho screenshot',
        ],
    },

    "Фронтмен": {
        "aliases": "Front Man, Lee Byung-hun, masked leader",
        "queries": [
            '"Front Man" "Squid Game" still',
            '"Lee Byung-hun" "Squid Game" scene',
            'Squid Game Front Man black mask screenshot',
        ],
    },
}

CHARACTER_NAMES = list(CHARACTERS.keys())


FIXED_CHARACTERS = {
    6644634205: "Чон-бэ",
    8643312925: "Ён-сик",
    6251991486: "Сон Ги-хун",
    8885821040: "Док-су",
    6277246689: "Танос",
}


# ============================================================
# CACHE
# ============================================================

# Кэш существует, пока работает процесс Render.
IMAGE_CACHE = {}
IMAGE_CACHE_LOCK = threading.Lock()

# Защита от одновременных запросов Vision.
VISION_LOCK = threading.Lock()
LAST_VISION_CALL = 0.0

# Последний показанный кадр и счётчик сообщений.
LAST_IMAGE = {}
MESSAGE_COUNTER = {}


# ============================================================
# DATABASE
# ============================================================

def get_member(chat_id, user_id):

    fixed_character = FIXED_CHARACTERS.get(user_id)

    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:

            cur.execute(
                "SELECT pg_advisory_xact_lock(%s)",
                (chat_id,),
            )

            cur.execute(
                """
                SELECT participant_number, character
                FROM public.group_members
                WHERE chat_id = %s AND user_id = %s
                """,
                (chat_id, user_id),
            )

            existing = cur.fetchone()

            if existing:
                number, character = existing

                if fixed_character and character != fixed_character:
                    character = fixed_character

                    cur.execute(
                        """
                        UPDATE public.group_members
                        SET character = %s
                        WHERE chat_id = %s AND user_id = %s
                        """,
                        (character, chat_id, user_id),
                    )

                return number, character

            cur.execute(
                """
                SELECT COALESCE(MAX(participant_number), 0) + 1
                FROM public.group_members
                WHERE chat_id = %s
                """,
                (chat_id,),
            )

            number = cur.fetchone()[0]

            character = fixed_character or random.choice(
                CHARACTER_NAMES
            )

            cur.execute(
                """
                INSERT INTO public.group_members
                (chat_id, user_id, participant_number, character)
                VALUES (%s, %s, %s, %s)
                """,
                (chat_id, user_id, number, character),
            )

            return number, character


# ============================================================
# DOWNLOAD IMAGE
# ============================================================

def download_image(url):

    if not url or not url.startswith("https://"):
        return None

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
        )
    }

    try:
        with requests.get(
            url,
            headers=headers,
            timeout=(5, 15),
            stream=True,
            allow_redirects=True,
        ) as response:

            if response.status_code != 200:
                return None

            content_type = response.headers.get(
                "Content-Type", ""
            ).lower()

            if not content_type.startswith("image/"):
                return None

            content_length = response.headers.get("Content-Length")

            if content_length:
                try:
                    if int(content_length) > MAX_IMAGE_SIZE:
                        return None
                except ValueError:
                    pass

            data = bytearray()

            for chunk in response.iter_content(65536):
                if not chunk:
                    continue

                data.extend(chunk)

                if len(data) > MAX_IMAGE_SIZE:
                    return None

            if not data:
                return None

            image = Image.open(io.BytesIO(data))
            image.verify()

            image = Image.open(
                io.BytesIO(data)
            ).convert("RGB")

            if image.width < 300 or image.height < 200:
                return None

            return image

    except Exception as error:
        logger.debug("Ошибка загрузки изображения: %s", error)
        return None


# ============================================================
# GROQ VISION
# ============================================================

def verify_character(image, character):

    global LAST_VISION_CALL

    info = CHARACTERS[character]

    image = image.copy()
    image.thumbnail((768, 768))

    buffer = io.BytesIO()

    image.save(
        buffer,
        format="JPEG",
        quality=70,
    )

    encoded = base64.b64encode(
        buffer.getvalue()
    ).decode("utf-8")

    prompt = f"""
Check whether the visible person in this image is the
Squid Game character: {character}.

Actor and aliases: {info['aliases']}.

Inspect the actual visual content.
Do not accept a different character from the same show.
Do not guess from the filename.
If uncertain, reject.

Return JSON only:
{{"match": true, "confidence": 0.95}}
"""

    with VISION_LOCK:

        for attempt in range(3):

            # Не превышаем частоту собственных запросов.
            elapsed = time.monotonic() - LAST_VISION_CALL

            if elapsed < VISION_INTERVAL:
                wait_time = VISION_INTERVAL - elapsed

                logger.info(
                    "Пауза перед Vision: %.1f сек.",
                    wait_time,
                )

                time.sleep(wait_time)

            LAST_VISION_CALL = time.monotonic()

            try:
                response = requests.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {GROQ_API_KEY}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": GROQ_MODEL,
                        "messages": [
                            {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "text",
                                        "text": prompt,
                                    },
                                    {
                                        "type": "image_url",
                                        "image_url": {
                                            "url": (
                                                "data:image/jpeg;base64,"
                                                + encoded
                                            )
                                        },
                                    },
                                ],
                            }
                        ],
                        "temperature": 0,
                        "max_completion_tokens": 120,
                        "response_format": {
                            "type": "json_object"
                        },
                    },
                    timeout=60,
                )

                if response.status_code == 429:

                    if attempt == 2:
                        logger.warning(
                            "Groq rate limit: все повторы исчерпаны"
                        )
                        return None

                    wait_time = 30

                    match = re.search(
                        r"try again in ([0-9.]+)s",
                        response.text,
                        re.IGNORECASE,
                    )

                    if match:
                        wait_time = float(match.group(1)) + 2

                    logger.warning(
                        "Groq HTTP 429. Ждём %.1f секунд",
                        wait_time,
                    )

                    time.sleep(wait_time)
                    continue

                if response.status_code != 200:
                    logger.warning(
                        "Groq HTTP %s: %s",
                        response.status_code,
                        response.text[:300],
                    )
                    return None

                data = response.json()

                content = data["choices"][0]["message"]["content"]
                result = json.loads(content)

                confidence = float(
                    result.get("confidence", 0)
                )

                accepted = (
                    result.get("match") is True
                    and confidence >= MIN_CONFIDENCE
                )

                logger.info(
                    "Vision %s: match=%s confidence=%.2f",
                    character,
                    accepted,
                    confidence,
                )

                return accepted

            except Exception:
                logger.exception("Ошибка распознавания")
                return None

    return None


# ============================================================
# SAVE VERIFIED IMAGE
# ============================================================

def save_verified_image(character, image, url):

    with IMAGE_CACHE_LOCK:

        images = IMAGE_CACHE.setdefault(character, [])

        if any(item["url"] == url for item in images):
            return

        if len(images) >= MAX_CACHED_IMAGES:
            return

        images.append({
            "url": url,
            "image": image.copy(),
        })

        logger.info(
            "Кэш %s: %s подтверждённых кадров",
            character,
            len(images),
        )


# ============================================================
# SEARCH FOR NEW IMAGE
# ============================================================

def search_new_image(character, max_checks):

    info = CHARACTERS[character]

    checked_urls = set()
    checks = 0

    for query in info["queries"]:

        for backend in ("bing", "duckduckgo"):

            if checks >= max_checks:
                return False

            logger.info(
                "Поиск %s через %s: %s",
                character,
                backend,
                query,
            )

            try:
                results = DDGS(timeout=20).images(
                    query=query,
                    region="wt-wt",
                    safesearch="on",
                    max_results=25,
                    backend=backend,
                )

                for result in results:

                    if checks >= max_checks:
                        return False

                    url = result.get("image")

                    if not url or url in checked_urls:
                        continue

                    checked_urls.add(url)

                    with IMAGE_CACHE_LOCK:
                        already_saved = any(
                            item["url"] == url
                            for item in IMAGE_CACHE.get(character, [])
                        )

                    if already_saved:
                        continue

                    image = download_image(url)

                    if image is None:
                        continue

                    checks += 1

                    logger.info(
                        "Проверка %s/%s для %s",
                        checks,
                        max_checks,
                        character,
                    )

                    result_ok = verify_character(
                        image,
                        character,
                    )

                    # None означает ошибку API, а не неправильный кадр.
                    if result_ok is None:
                        logger.warning(
                            "Проверка прервана из-за ошибки Vision"
                        )
                        return False

                    if result_ok:
                        save_verified_image(
                            character,
                            image,
                            url,
                        )

                        logger.info(
                            "Подтверждён кадр: %s",
                            character,
                        )

                        return True

                    logger.info(
                        "Кадр не подходит: %s",
                        character,
                    )

            except Exception:
                logger.exception(
                    "Ошибка поискового backend: %s",
                    backend,
                )

    return False


# ============================================================
# GET IMAGE
# ============================================================

def find_image(character):

    with IMAGE_CACHE_LOCK:
        cached = IMAGE_CACHE.get(character, [])

    count_key = character

    MESSAGE_COUNTER[count_key] = (
        MESSAGE_COUNTER.get(count_key, 0) + 1
    )

    message_count = MESSAGE_COUNTER[count_key]

    # Если кадров ещё нет, пытаемся найти первые два.
    if not cached:

        search_new_image(
            character,
            MAX_VISION_CHECKS,
        )

    else:
        # Иногда пополняем кэш одним новым кадром.
        if (
            len(cached) < MAX_CACHED_IMAGES
            and message_count % REFRESH_EVERY == 0
        ):
            search_new_image(
                character,
                1,
            )

    with IMAGE_CACHE_LOCK:
        cached = IMAGE_CACHE.get(character, [])

    if not cached:
        raise RuntimeError(
            f"Нет подтверждённых изображений для {character}"
        )

    # Стараемся не показывать один кадр два раза подряд.
    last_url = LAST_IMAGE.get(character)

    available = [
        item for item in cached
        if item["url"] != last_url
    ]

    if not available:
        available = cached

    selected = random.choice(available)

    LAST_IMAGE[character] = selected["url"]

    return selected["image"].copy()


# ============================================================
# TEXT ON IMAGE
# ============================================================

def get_font(size):

    paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]

    for path in paths:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass

    return ImageFont.load_default()


def add_text(image, message, number, character):

    image = ImageOps.fit(
        image,
        (1080, 720),
        method=Image.Resampling.LANCZOS,
    ).convert("RGB")

    overlay = Image.new(
        "RGBA",
        (1080, 235),
        (0, 0, 0, 210),
    )

    image.paste(
        overlay,
        (0, 485),
        overlay,
    )

    draw = ImageDraw.Draw(image)

    header_font = get_font(29)
    message_font = get_font(43)

    draw.text(
        (40, 505),
        f"УЧАСТНИК №{number} • {character}",
        font=header_font,
        fill=(255, 210, 80),
        stroke_width=1,
        stroke_fill=(0, 0, 0),
    )

    message = re.sub(
        r"\s+",
        " ",
        message,
    ).strip()[:350]

    words = message.split()
    lines = []
    current = ""

    for word in words:

        candidate = (current + " " + word).strip()

        if draw.textlength(
            candidate,
            font=message_font,
        ) <= 990:
            current = candidate

        else:
            if current:
                lines.append(current)

            current = word

    if current:
        lines.append(current)

    lines = lines[:3]

    y = 555

    for line in lines:

        draw.text(
            (40, y),
            line,
            font=message_font,
            fill=(255, 255, 255),
            stroke_width=2,
            stroke_fill=(0, 0, 0),
        )

        y += 53

    output = io.BytesIO()

    image.save(
        output,
        format="JPEG",
        quality=90,
        optimize=True,
    )

    output.seek(0)

    return output


# ============================================================
# PREPARE PHOTO
# ============================================================

def prepare_photo(chat_id, user_id, message):

    number, character = get_member(
        chat_id,
        user_id,
    )

    image = find_image(character)

    photo = add_text(
        image,
        message,
        number,
        character,
    )

    return photo, number, character


# ============================================================
# TELEGRAM HANDLER
# ============================================================

async def handle_message(update, context):

    if not update.message or not update.message.text:
        return

    message = update.message.text.strip()

    if not message:
        return

    user = update.effective_user
    chat = update.effective_chat

    if not user or not chat:
        return

    try:

        photo, number, character = await asyncio.to_thread(
            prepare_photo,
            chat.id,
            user.id,
            message,
        )

        await update.message.reply_photo(
            photo=photo,
            read_timeout=60,
            write_timeout=60,
            connect_timeout=30,
        )

        logger.info(
            "Отправлен кадр: %s, участник %s",
            character,
            number,
        )

    except Exception:

        logger.exception("Ошибка обработки сообщения")

        try:
            await update.message.reply_text(
                "Не удалось найти подтверждённый кадр. "
                "Попробуй ещё раз позже."
            )

        except Exception:
            logger.exception(
                "Не удалось отправить сообщение об ошибке"
            )


# ============================================================
# START
# ============================================================

def main():

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .build()
    )

    application.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_message,
        )
    )

    webhook_url = (
        f"{BASE_URL.rstrip('/')}/{WEBHOOK_PATH}"
    )

    logger.info("Запуск бота")

    application.run_webhook(
        listen="0.0.0.0",
        port=PORT,
        url_path=WEBHOOK_PATH,
        webhook_url=webhook_url,
        secret_token=WEBHOOK_SECRET_TOKEN or None,
        allowed_updates=Update.ALL_TYPES,
    )


if __name__ == "__main__":

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    main()
