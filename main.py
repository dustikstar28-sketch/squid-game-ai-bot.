
import os
import io
import random
import asyncio
import logging

import requests
import psycopg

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
# ПЕРСОНАЖИ
# =========================

CHARACTERS = [
    ("Сон Ги-хун", "Seong Gi-hun Squid Game Lee Jung-jae"),
    ("Чо Сан-у", "Cho Sang-woo Squid Game Park Hae-soo"),
    ("Кан Сэ-бёк", "Kang Sae-byeok Squid Game Jung Ho-yeon"),
    ("Абдул Али", "Ali Abdul Squid Game Anupam Tripathi"),
    ("Док-су", "Jang Deok-su Squid Game Heo Sung-tae"),
    ("Хан Ми-нё", "Han Mi-nyeo Squid Game Kim Joo-ryoung"),
    ("Хван Джун-хо", "Hwang Jun-ho Squid Game Wi Ha-joon"),
    ("Фронтмен", "Front Man Squid Game Lee Byung-hun"),
    ("Чон-бэ", "Jung-bae Squid Game Lee Seo-hwan"),
    ("Ён-сик", "Young-sik Squid Game Yang Dong-geun"),
    ("Танос", "Thanos Squid Game Choi Seung-hyun"),
]

CHARACTER_QUERIES = dict(CHARACTERS)

# =========================
# ЗАКРЕПЛЁННЫЕ ПЕРСОНАЖИ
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
        connect_timeout=15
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

            fixed_character = FIXED_CHARACTERS.get(user_id)

            if existing:
                number, old_character = existing

                if fixed_character and old_character != fixed_character:

                    cur.execute(
                        """
                        UPDATE public.group_members
                        SET character = %s
                        WHERE chat_id = %s AND user_id = %s
                        """,
                        (fixed_character, chat_id, user_id)
                    )

                    return number, fixed_character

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

            if fixed_character:
                character = fixed_character
            else:
                character = random.choice(CHARACTERS)[0]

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
# ПОИСК ИЗОБРАЖЕНИЙ
# =========================

def find_image(character):

    query = CHARACTER_QUERIES.get(character)

    if not query:
        raise RuntimeError("Персонаж не найден")

    search_query = query + " Squid Game TV series photo"

    results = DDGS().images(
        search_query,
        region="wt-wt",
        safesearch="on",
        max_results=15,
        backend="auto"
    )

    results = list(results)
    random.shuffle(results)

    for result in results:

        image_url = result.get("image")

        if not image_url:
            continue

        if not image_url.startswith(("https://", "http://")):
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

            image = Image.open(io.BytesIO(content))
            image.verify()

            image = Image.open(io.BytesIO(content))
            image.load()

            if image.width < 200 or image.height < 150:
                continue

            return image.convert("RGB")

        except Exception as error:
            logger.warning(
                "Ошибка загрузки картинки: %s",
                error
            )

    raise RuntimeError("Изображения не найдены")


# =========================
# ШРИФТ
# =========================

def get_font(size):

    paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
    ]

    for path in paths:

        if os.path.exists(path):
            return ImageFont.truetype(path, size)

    return ImageFont.load_default()


# =========================
# ДОБАВЛЕНИЕ ТЕКСТА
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

        test_line = (current_line + " " + word).strip()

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

async def handle_message(update, context):

    message = update.effective_message
    user = update.effective_user

    if not message or not user:
        return

    if user.is_bot:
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
            "Участник №%s | %s | ID %s",
            number,
            character,
            user_id
        )

    except Exception:

        logger.exception(
            "Ошибка обработки сообщения"
        )

        await message.reply_text(
            "Не получилось найти изображение 😕 Попробуй позже."
        )


# =========================
# ЗАПУСК БОТА
# =========================

def main():

    if not BASE_URL:
        raise RuntimeError(
            "Не найдена переменная RENDER_EXTERNAL_URL"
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
