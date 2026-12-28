
import os
import io
import re
import random
import logging
import asyncio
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
# НАСТРОЙКИ
# ============================================================

BOT_TOKEN = os.getenv("BOT_TOKEN")
DATABASE_URL = os.getenv("DATABASE_URL")

PORT = int(os.getenv("PORT", "10000"))
WEBHOOK_PATH = os.getenv("WEBHOOK_PATH", "telegram").strip("/")
WEBHOOK_SECRET_TOKEN = os.getenv("WEBHOOK_SECRET_TOKEN")
BASE_URL = os.getenv("RENDER_EXTERNAL_URL") or os.getenv("BASE_URL")

MAX_IMAGE_SIZE = 8 * 1024 * 1024
MAX_CACHED_IMAGES = 12

if not BOT_TOKEN:
    raise RuntimeError("Не задан BOT_TOKEN")

if not DATABASE_URL:
    raise RuntimeError("Не задан DATABASE_URL")

if not BASE_URL:
    raise RuntimeError("Не задан RENDER_EXTERNAL_URL или BASE_URL")


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

logger = logging.getLogger("squid-game-bot")


# ============================================================
# ПЕРСОНАЖИ И ПОИСКОВЫЕ ЗАПРОСЫ
# ============================================================

CHARACTERS = {
    "Чон-бэ": {
        "search": [
            "Jung-bae Squid Game character",
            "Lee Seo-hwan Squid Game Jung-bae",
            "Jung Bae Squid Game scenes",
        ],
    },

    "Ён-сик": {
        "search": [
            "Yong-sik Squid Game character",
            "Yang Dong-geun Squid Game Yong-sik",
            "Player 007 Squid Game",
        ],
    },

    "Сон Ги-хун": {
        "search": [
            "Seong Gi-hun Squid Game",
            "Lee Jung-jae Squid Game Gi-hun",
            "Player 456 Squid Game",
        ],
    },

    "Док-су": {
        "search": [
            "Jang Deok-su Squid Game",
            "Heo Sung-tae Squid Game Deok-su",
            "Player 101 Squid Game",
        ],
    },

    "Танос": {
        "search": [
            "Thanos Squid Game season 2",
            "Choi Seung-hyun Squid Game Thanos",
            "Player 230 Squid Game",
        ],
    },

    "Чо Сан-у": {
        "search": [
            "Cho Sang-woo Squid Game",
            "Park Hae-soo Squid Game",
            "Player 218 Squid Game",
        ],
    },

    "Кан Сэ-бёк": {
        "search": [
            "Kang Sae-byeok Squid Game",
            "Jung Ho-yeon Squid Game",
            "Player 067 Squid Game",
        ],
    },

    "Али": {
        "search": [
            "Ali Abdul Squid Game",
            "Anupam Tripathi Squid Game",
            "Player 199 Squid Game",
        ],
    },

    "Хан Ми-нё": {
        "search": [
            "Han Mi-nyeo Squid Game",
            "Kim Joo-ryoung Squid Game",
            "Player 212 Squid Game",
        ],
    },

    "Хван Джун-хо": {
        "search": [
            "Hwang Jun-ho Squid Game",
            "Wi Ha-joon Squid Game",
            "Squid Game detective Jun-ho",
        ],
    },

    "Фронтмен": {
        "search": [
            "Front Man Squid Game",
            "Lee Byung-hun Squid Game Front Man",
            "Squid Game masked leader",
        ],
    },
}

CHARACTER_NAMES = list(CHARACTERS.keys())


# ============================================================
# ЗАКРЕПЛЁННЫЕ ПЕРСОНАЖИ
# ============================================================

FIXED_CHARACTERS = {
    6644634205: "Чон-бэ",
    8643312925: "Ён-сик",
    6251991486: "Сон Ги-хун",
    8885821040: "Док-су",
    6277246689: "Танос",
}


# ============================================================
# КЭШ ФОТОГРАФИЙ
# ============================================================

IMAGE_CACHE = {}
IMAGE_CACHE_LOCK = threading.Lock()

LAST_IMAGE = {}
MESSAGE_COUNTER = {}


# ============================================================
# SUPABASE
# ============================================================

def get_member(chat_id, user_id):

    fixed_character = FIXED_CHARACTERS.get(user_id)

    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:

            # Защита от одновременного назначения номеров.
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
# ЗАГРУЗКА ФОТОГРАФИИ
# ============================================================

def download_image(url):

    if not url:
        return None

    if not url.startswith(("https://", "http://")):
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

            if image.width < 250 or image.height < 180:
                return None

            return image

    except Exception as error:

        logger.debug(
            "Не удалось скачать изображение: %s",
            error,
        )

        return None


# ============================================================
# ПОИСК ФОТОГРАФИЙ
# ============================================================

def search_images(character):

    queries = CHARACTERS[character]["search"]

    found_images = []
    seen_urls = set()

    for query in queries:

        # Сначала Bing, затем DuckDuckGo.
        for backend in ("bing", "duckduckgo"):

            logger.info(
                "Ищем %s через %s: %s",
                character,
                backend,
                query,
            )

            try:

                results = DDGS(timeout=15).images(
                    query=query,
                    region="wt-wt",
                    safesearch="off",
                    max_results=25,
                    backend=backend,
                )

                for result in results:

                    url = result.get("image")

                    if not url or url in seen_urls:
                        continue

                    seen_urls.add(url)

                    found_images.append(url)

                    if len(found_images) >= 30:
                        return found_images

            except Exception as error:

                logger.warning(
                    "Поиск через %s не сработал: %s",
                    backend,
                    error,
                )

                continue

    return found_images


# ============================================================
# ПОЛУЧЕНИЕ ФОТОГРАФИИ ПЕРСОНАЖА
# ============================================================

def find_image(character, chat_id, user_id):

    cache_key = character

    counter_key = (chat_id, user_id)

    MESSAGE_COUNTER[counter_key] = (
        MESSAGE_COUNTER.get(counter_key, 0) + 1
    )

    count = MESSAGE_COUNTER[counter_key]

    with IMAGE_CACHE_LOCK:
        cached = IMAGE_CACHE.get(cache_key, [])

    # Ищем новые фотографии, если кэш пустой
    # или если пора его пополнить.
    should_search = (
        not cached
        or (
            len(cached) < MAX_CACHED_IMAGES
            and count % 5 == 0
        )
    )

    if should_search:

        urls = search_images(character)

        random.shuffle(urls)

        for url in urls:

            with IMAGE_CACHE_LOCK:

                if any(
                    item["url"] == url
                    for item in IMAGE_CACHE.get(cache_key, [])
                ):
                    continue

                if len(IMAGE_CACHE.get(cache_key, [])) >= MAX_CACHED_IMAGES:
                    break

            image = download_image(url)

            if image is None:
                continue

            with IMAGE_CACHE_LOCK:

                IMAGE_CACHE.setdefault(
                    cache_key,
                    [],
                ).append({
                    "url": url,
                    "image": image,
                })

                logger.info(
                    "Добавлена фотография для %s. Кэш: %s",
                    character,
                    len(IMAGE_CACHE[cache_key]),
                )

    with IMAGE_CACHE_LOCK:
        cached = IMAGE_CACHE.get(cache_key, [])

    if not cached:
        raise RuntimeError(
            f"Не удалось найти фотографии персонажа: {character}"
        )

    last_url = LAST_IMAGE.get(cache_key)

    available = [
        item for item in cached
        if item["url"] != last_url
    ]

    if not available:
        available = cached

    selected = random.choice(available)

    LAST_IMAGE[cache_key] = selected["url"]

    return selected["image"].copy()


# ============================================================
# ТЕКСТ НА ФОТОГРАФИИ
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

    draw = ImageDraw.Draw(image)

    # Затемнённая область для субтитров.
    draw.rectangle(
        (0, 485, 1080, 720),
        fill=(15, 15, 15),
    )

    header_font = get_font(29)
    message_font = get_font(43)

    draw.text(
        (40, 505),
        f"УЧАСТНИК №{number} • {character}",
        font=header_font,
        fill=(255, 210, 80),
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
# ПОДГОТОВКА ФОТО
# ============================================================

def prepare_photo(chat_id, user_id, message):

    number, character = get_member(
        chat_id,
        user_id,
    )

    image = find_image(
        character,
        chat_id,
        user_id,
    )

    photo = add_text(
        image,
        message,
        number,
        character,
    )

    return photo, number, character


# ============================================================
# ОБРАБОТКА СООБЩЕНИЙ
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
            "Отправлена фотография %s для участника №%s",
            character,
            number,
        )

    except Exception:

        logger.exception(
            "Ошибка обработки сообщения"
        )

        try:

            await update.message.reply_text(
                "Не удалось найти фотографию персонажа. "
                "Попробуй отправить сообщение ещё раз."
            )

        except Exception:
            logger.exception(
                "Не удалось отправить сообщение об ошибке"
            )


# ============================================================
# ЗАПУСК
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

    logger.info("Запуск Squid Game AI Bot")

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
