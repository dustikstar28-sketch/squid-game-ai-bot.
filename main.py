
import os
import io
import random
import asyncio
import logging

import requests
import psycopg
import PIL

from ddgs import DDGS
from PIL import Image, ImageDraw, ImageFont, ImageOps

from telegram import Update
from telegram.ext import (
    Application,
    MessageHandler,
    ContextTypes,
    filters,
)

# =========================
# НАСТРОЙКИ
# =========================

BOT_TOKEN = os.environ["BOT_TOKEN"]
DATABASE_URL = os.environ["DATABASE_URL"]

WEBHOOK_PATH = os.getenv("WEBHOOK_PATH", "telegram").strip("/")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET_TOKEN", "")
BASE_URL = os.getenv("BASE_URL") or os.getenv("RENDER_EXTERNAL_URL")
PORT = int(os.getenv("PORT", "10000"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

logger = logging.getLogger(__name__)

# =========================
# ПЕРСОНАЖИ И ПОИСКОВЫЕ ЗАПРОСЫ
# =========================

CHARACTERS = {
    "Сон Ги-хун": {
        "actor": "Lee Jung-jae",
        "queries": [
            '"Squid Game" "Lee Jung-jae" Gi-hun still',
            '"Squid Game" "Seong Gi-hun" scene',
        ],
        "aliases": ["gi-hun", "lee jung-jae", "lee jung jae"],
    },

    "Чо Сан-у": {
        "actor": "Park Hae-soo",
        "queries": [
            '"Squid Game" "Park Hae-soo" Sang-woo still',
            '"Squid Game" "Cho Sang-woo" scene',
        ],
        "aliases": ["sang-woo", "park hae-soo", "park haesoo"],
    },

    "Кан Сэ-бёк": {
        "actor": "Jung Ho-yeon",
        "queries": [
            '"Squid Game" "Jung Ho-yeon" Sae-byeok still',
            '"Squid Game" "Kang Sae-byeok" scene',
        ],
        "aliases": ["sae-byeok", "jung ho-yeon", "junghoyeon"],
    },

    "Абдул Али": {
        "actor": "Anupam Tripathi",
        "queries": [
            '"Squid Game" "Anupam Tripathi" Ali still',
            '"Squid Game" "Ali Abdul" scene',
        ],
        "aliases": ["ali abdul", "anupam tripathi"],
    },

    "Док-су": {
        "actor": "Heo Sung-tae",
        "queries": [
            '"Squid Game" "Heo Sung-tae" Deok-su still',
            '"Squid Game" "Jang Deok-su" scene',
        ],
        "aliases": ["deok-su", "jang deok-su", "heo sung-tae"],
    },

    "Хан Ми-нё": {
        "actor": "Kim Joo-ryoung",
        "queries": [
            '"Squid Game" "Kim Joo-ryoung" Mi-nyeo still',
            '"Squid Game" "Han Mi-nyeo" scene',
        ],
        "aliases": ["mi-nyeo", "kim joo-ryoung", "kim jooryoung"],
    },

    "Хван Джун-хо": {
        "actor": "Wi Ha-joon",
        "queries": [
            '"Squid Game" "Wi Ha-joon" Jun-ho still',
            '"Squid Game" "Hwang Jun-ho" scene',
        ],
        "aliases": ["jun-ho", "wi ha-joon", "wi hajoon"],
    },

    "Фронтмен": {
        "actor": "Lee Byung-hun",
        "queries": [
            '"Squid Game" "Lee Byung-hun" Front Man still',
            '"Squid Game" Front Man scene',
        ],
        "aliases": ["front man", "lee byung-hun"],
    },

    "Чон-бэ": {
        "actor": "Lee Seo-hwan",
        "queries": [
            '"Squid Game" "Lee Seo-hwan" Jung-bae still',
            '"Squid Game" "Jung-bae" scene',
        ],
        "aliases": ["jung-bae", "jung bae", "lee seo-hwan"],
    },

    "Ён-сик": {
        "actor": "Yang Dong-geun",
        "queries": [
            '"Squid Game" "Yang Dong-geun" Young-sik still',
            '"Squid Game" "Yong-sik" scene',
        ],
        "aliases": ["young-sik", "yong-sik", "yang dong-geun"],
    },

    "Танос": {
        "actor": "Choi Seung-hyun",
        "queries": [
            '"Squid Game" "Choi Seung-hyun" Thanos still',
            '"Squid Game" Thanos scene',
        ],
        "aliases": ["thanos", "choi seung-hyun", "choi seunghyun"],
    },
}

# =========================
# ЗАКРЕПЛЁННЫЕ УЧАСТНИКИ
# =========================

FIXED_CHARACTERS = {
    6644634205: "Чон-бэ",
    8643312925: "Ён-сик",
    6251991486: "Сон Ги-хун",
    8885821040: "Док-су",
    6277246689: "Танос",
}

# =========================
# БАЗА ДАННЫХ
# =========================

def get_member(chat_id, user_id):

    with psycopg.connect(
        DATABASE_URL,
        connect_timeout=20
    ) as conn:

        with conn.cursor() as cur:

            cur.execute(
                "SELECT pg_advisory_xact_lock(%s)",
                (chat_id,)
            )

            cur.execute(
                """
                SELECT participant_number, character
                FROM public.group_members
                WHERE chat_id = %s AND user_id = %s
                """,
                (chat_id, user_id)
            )

            existing = cur.fetchone()
            fixed = FIXED_CHARACTERS.get(user_id)

            if existing:
                number, old_character = existing

                if fixed and old_character != fixed:
                    cur.execute(
                        """
                        UPDATE public.group_members
                        SET character = %s
                        WHERE chat_id = %s AND user_id = %s
                        """,
                        (fixed, chat_id, user_id)
                    )
                    return number, fixed

                return number, old_character

            cur.execute(
                """
                SELECT COALESCE(MAX(participant_number), 0) + 1
                FROM public.group_members
                WHERE chat_id = %s
                """,
                (chat_id,)
            )

            number = cur.fetchone()[0]

            character = fixed or random.choice(
                list(CHARACTERS.keys())
            )

            cur.execute(
                """
                INSERT INTO public.group_members
                (chat_id, user_id, participant_number, character)
                VALUES (%s, %s, %s, %s)
                """,
                (chat_id, user_id, number, character)
            )

            return number, character


# =========================
# ПРОВЕРКА РЕЗУЛЬТАТА ПОИСКА
# =========================

def relevant_result(result, character):

    info = CHARACTERS[character]

    title = str(result.get("title", "")).lower()
    page_url = str(result.get("url", "")).lower()

    metadata = title + " " + page_url

    # Проверяем упоминание сериала
    show_found = (
        "squid game" in metadata
        or "squid-game" in metadata
        or "오징어 게임" in metadata
    )

    if not show_found:
        return False

    # Проверяем упоминание персонажа или актёра
    character_found = any(
        alias.lower() in metadata
        for alias in info["aliases"]
    )

    return character_found


# =========================
# ПОИСК КАРТИНКИ
# =========================

def find_image(character):

    if character not in CHARACTERS:
        raise RuntimeError("Неизвестный персонаж")

    info = CHARACTERS[character]

    for query in info["queries"]:

        try:

            results = DDGS(timeout=15).images(
                query=query,
                region="wt-wt",
                safesearch="on",
                max_results=30,
                backend="bing",
                size="Large",
                type_image="photo",
            )

            results = list(results)
            random.shuffle(results)

            for result in results:

                if not relevant_result(result, character):
                    continue

                image_url = result.get("image")

                if not image_url:
                    continue

                if not image_url.startswith("https://"):
                    continue

                try:

                    response = requests.get(
                        image_url,
                        timeout=15,
                        headers={
                            "User-Agent": "Mozilla/5.0"
                        },
                        stream=True
                    )

                    response.raise_for_status()

                    content_type = response.headers.get(
                        "Content-Type", ""
                    )

                    if not content_type.startswith("image/"):
                        continue

                    content = response.raw.read(
                        8 * 1024 * 1024 + 1
                    )

                    if len(content) > 8 * 1024 * 1024:
                        continue

                    image = Image.open(
                        io.BytesIO(content)
                    )

                    image.verify()

                    image = Image.open(
                        io.BytesIO(content)
                    )

                    image.load()

                    if image.width < 300 or image.height < 200:
                        continue

                    logger.info(
                        "Найден результат для %s: %s",
                        character,
                        result.get("title", "")
                    )

                    return image.convert("RGB")

                except Exception as error:
                    logger.warning(
                        "Ошибка загрузки картинки: %s",
                        error
                    )

        except Exception as error:
            logger.warning(
                "Ошибка Bing Images: %s",
                error
            )

    raise RuntimeError(
        "Не найдено изображение с подтверждением персонажа"
    )


# =========================
# ШРИФТ
# =========================

def get_font(size):

    paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
        os.path.join(
            os.path.dirname(PIL.__file__),
            "fonts",
            "DejaVuSans.ttf"
        ),
    ]

    for path in paths:

        if os.path.exists(path):
            return ImageFont.truetype(path, size)

    return ImageFont.load_default()


# =========================
# ТЕКСТ НА ФОТО
# =========================

def add_text(image, message_text):

    image = ImageOps.fit(
        image,
        (1080, 720),
        method=Image.Resampling.LANCZOS
    ).convert("RGBA")

    overlay = Image.new(
        "RGBA",
        image.size,
        (0, 0, 0, 0)
    )

    draw = ImageDraw.Draw(overlay)

    text = message_text[:350]
    font = get_font(42)

    max_width = 980
    lines = []
    current_line = ""

    for word in text.split():

        test_line = (
            current_line + " " + word
        ).strip()

        width = draw.textbbox(
            (0, 0),
            test_line,
            font=font
        )[2]

        if width <= max_width:
            current_line = test_line
        else:
            if current_line:
                lines.append(current_line)

            current_line = word

    if current_line:
        lines.append(current_line)

    lines = lines[:6]

    line_height = 55
    box_height = len(lines) * line_height + 55
    top = 720 - box_height

    draw.rectangle(
        (0, top, 1080, 720),
        fill=(0, 0, 0, 195)
    )

    y = top + 25

    for line in lines:

        draw.text(
            (45, y),
            line,
            font=font,
            fill=(255, 255, 255, 255),
            stroke_width=1,
            stroke_fill=(0, 0, 0, 255)
        )

        y += line_height

    result = Image.alpha_composite(
        image,
        overlay
    ).convert("RGB")

    output = io.BytesIO()

    result.save(
        output,
        format="JPEG",
        quality=88
    )

    output.seek(0)

    return output


# =========================
# ПОДГОТОВКА ФОТО
# =========================

def prepare_photo(chat_id, user_id, message_text):

    number, character = get_member(
        chat_id,
        user_id
    )

    image = find_image(character)

    photo = add_text(
        image,
        message_text
    )

    return photo, number, character


# =========================
# ОБРАБОТКА СООБЩЕНИЙ
# =========================

async def handle_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    message = update.effective_message
    user = update.effective_user

    if not message or not user or user.is_bot:
        return

    if not message.text:
        return

    message_text = message.text.strip()

    if not message_text:
        return

    chat_id = update.effective_chat.id
    user_id = user.id

    try:

        photo, number, character = await asyncio.to_thread(
            prepare_photo,
            chat_id,
            user_id,
            message_text
        )

        await message.reply_photo(
            photo=photo
        )

        logger.info(
            "Участник №%s | %s",
            number,
            character
        )

    except Exception:

        logger.exception(
            "Ошибка обработки сообщения"
        )

        await message.reply_text(
            "Не получилось найти подходящий кадр 😕 Попробуй позже."
        )


# =========================
# ЗАПУСК
# =========================

def main():

    if not BASE_URL:
        raise RuntimeError(
            "Не найдена RENDER_EXTERNAL_URL"
        )

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .build()
    )

    application.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_message
        )
    )

    webhook_url = (
        BASE_URL.rstrip("/")
        + "/"
        + WEBHOOK_PATH
    )

    logger.info("Бот запускается")

    application.run_webhook(
        listen="0.0.0.0",
        port=PORT,
        url_path=WEBHOOK_PATH,
        webhook_url=webhook_url,
        secret_token=WEBHOOK_SECRET or None,
        allowed_updates=["message"],
        drop_pending_updates=True
    )


if __name__ == "__main__":

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    main()
