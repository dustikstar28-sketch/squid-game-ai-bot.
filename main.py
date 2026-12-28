
import os
import re
import io
import html
import asyncio
import logging
import random
import textwrap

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
    "Чон-бэ": [
        '"Jung-bae" "Squid Game" still',
        '"Lee Seo-hwan" "Squid Game" scene',
        '"Jung Bae" Squid Game screenshot',
        'Squid Game season 2 Jung-bae character',
    ],

    "Ён-сик": [
        '"Yong-sik" "Squid Game" still',
        '"Yang Dong-geun" "Squid Game" scene',
        '"Yong Sik" Squid Game screenshot',
        'Squid Game season 2 Yong-sik character',
    ],

    "Сон Ги-хун": [
        '"Seong Gi-hun" "Squid Game" still',
        '"Lee Jung-jae" "Squid Game" scene',
        '"Player 456" Squid Game screenshot',
        'Squid Game Gi-hun character closeup',
    ],

    "Док-су": [
        '"Jang Deok-su" "Squid Game" still',
        '"Heo Sung-tae" "Squid Game" scene',
        '"Deok-su" Squid Game screenshot',
        'Squid Game season 1 gangster Deok-su',
    ],

    "Танос": [
        '"Thanos" "Squid Game" still',
        '"Choi Seung-hyun" "Squid Game" scene',
        '"Player 230" Squid Game screenshot',
        'Squid Game season 2 Thanos character',
    ],

    "Чо Сан-у": [
        '"Cho Sang-woo" "Squid Game" still',
        '"Park Hae-soo" "Squid Game" scene',
        '"Player 218" Squid Game screenshot',
    ],

    "Кан Сэ-бёк": [
        '"Kang Sae-byeok" "Squid Game" still',
        '"Jung Ho-yeon" "Squid Game" scene',
        '"Player 067" Squid Game screenshot',
    ],

    "Али": [
        '"Ali Abdul" "Squid Game" still',
        '"Anupam Tripathi" "Squid Game" scene',
        '"Player 199" Squid Game screenshot',
    ],

    "Хан Ми-нё": [
        '"Han Mi-nyeo" "Squid Game" still',
        '"Kim Joo-ryoung" "Squid Game" scene',
        '"Player 212" Squid Game screenshot',
    ],

    "Хван Джун-хо": [
        '"Hwang Jun-ho" "Squid Game" still',
        '"Wi Ha-joon" "Squid Game" scene',
        'Squid Game detective Jun-ho screenshot',
    ],

    "Фронтмен": [
        '"Front Man" "Squid Game" still',
        '"Lee Byung-hun" "Squid Game" scene',
        'Squid Game Front Man black mask screenshot',
    ],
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
# БАЗА ДАННЫХ
# ============================================================

def get_member(chat_id: int, user_id: int):
    """
    Возвращает постоянный номер и персонажа участника.
    Новые назначения записываются в Supabase.
    """

    fixed_character = FIXED_CHARACTERS.get(user_id)

    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:

            # Не допускаем одновременного назначения
            # одинакового номера нескольким участникам группы.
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

            character = (
                fixed_character
                if fixed_character
                else random.choice(CHARACTER_NAMES)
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
# ПОИСК ИЗОБРАЖЕНИЙ
# ============================================================

def find_image(character: str):
    """
    Ищет изображения через несколько поисковых запросов
    и два поисковых backend.

    Проверяет:
    - наличие прямой ссылки;
    - доступность изображения;
    - тип содержимого;
    - размер файла;
    - возможность открыть изображение;
    - минимальное разрешение.
    """

    queries = CHARACTERS.get(
        character,
        [
            f'"{character}" "Squid Game" still',
            f'Squid Game {character} character scene',
        ],
    )

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }

    checked_urls = set()

    for query in queries:

        for backend in ("bing", "duckduckgo"):

            logger.info(
                "Поиск персонажа %s через %s: %s",
                character,
                backend,
                query,
            )

            try:
                results = DDGS(timeout=20).images(
                    query=query,
                    region="wt-wt",
                    safesearch="on",
                    max_results=35,
                    backend=backend,
                )

                for result in results:

                    image_url = (
                        result.get("image")
                        or result.get("content")
                    )

                    if not image_url:
                        continue

                    if image_url in checked_urls:
                        continue

                    checked_urls.add(image_url)

                    if not image_url.startswith("https://"):
                        continue

                    try:
                        response = requests.get(
                            image_url,
                            headers=headers,
                            timeout=(5, 15),
                            stream=True,
                            allow_redirects=True,
                        )

                        if response.status_code != 200:
                            response.close()
                            continue

                        content_type = response.headers.get(
                            "Content-Type", ""
                        ).lower()

                        if not content_type.startswith("image/"):
                            response.close()
                            continue

                        content_length = response.headers.get(
                            "Content-Length"
                        )

                        if content_length:
                            try:
                                if int(content_length) > 8 * 1024 * 1024:
                                    response.close()
                                    continue
                            except ValueError:
                                pass

                        data = response.content
                        response.close()

                        if not data or len(data) > 8 * 1024 * 1024:
                            continue

                        # Проверяем, что файл действительно изображение.
                        try:
                            test_image = Image.open(io.BytesIO(data))
                            test_image.verify()

                            image = Image.open(
                                io.BytesIO(data)
                            ).convert("RGB")

                        except Exception:
                            continue

                        width, height = image.size

                        if width < 300 or height < 200:
                            continue

                        logger.info(
                            "Изображение найдено для %s: %s",
                            character,
                            image_url,
                        )

                        return image

                    except requests.RequestException as error:
                        logger.warning(
                            "Ошибка загрузки изображения: %s",
                            error,
                        )
                        continue

                    except Exception as error:
                        logger.warning(
                            "Неподходящее изображение: %s",
                            error,
                        )
                        continue

            except Exception as error:
                logger.warning(
                    "Ошибка поиска через %s: %s",
                    backend,
                    error,
                )
                continue

    raise RuntimeError(
        f"Не удалось найти и скачать изображение: {character}"
    )


# ============================================================
# ОФОРМЛЕНИЕ ИЗОБРАЖЕНИЯ
# ============================================================

def get_font(size: int):
    font_paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]

    for path in font_paths:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass

    return ImageFont.load_default()


def add_text(
    image: Image.Image,
    message: str,
    participant_number: int,
    character: str,
):
    """
    Создаёт изображение 1080x720 с подписью.
    """

    image = ImageOps.fit(
        image,
        (1080, 720),
        method=Image.Resampling.LANCZOS,
    ).convert("RGB")

    draw = ImageDraw.Draw(image)

    # Затемнение нижней части изображения.
    overlay_height = 235

    overlay = Image.new(
        "RGBA",
        (1080, overlay_height),
        (0, 0, 0, 205),
    )

    image.paste(
        overlay,
        (0, 720 - overlay_height),
        overlay,
    )

    draw = ImageDraw.Draw(image)

    small_font = get_font(29)
    message_font = get_font(43)

    header = f"УЧАСТНИК №{participant_number} • {character}"

    draw.text(
        (40, 505),
        header,
        font=small_font,
        fill=(255, 210, 80),
        stroke_width=1,
        stroke_fill=(0, 0, 0),
    )

    # Удаляем лишние переносы и ограничиваем длину.
    message = re.sub(r"\s+", " ", message).strip()
    message = message[:350]

    # Переносим текст по ширине изображения.
    words = message.split()
    lines = []
    current_line = ""

    for word in words:
        candidate = (
            f"{current_line} {word}".strip()
        )

        if draw.textlength(candidate, font=message_font) <= 990:
            current_line = candidate
        else:
            if current_line:
                lines.append(current_line)

            current_line = word

    if current_line:
        lines.append(current_line)

    # Не более трёх строк.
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

def prepare_photo(chat_id: int, user_id: int, message: str):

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
# ОБРАБОТКА СООБЩЕНИЙ
# ============================================================

async def handle_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    if not update.message:
        return

    if not update.message.text:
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
            "Сообщение обработано: user=%s, character=%s, number=%s",
            user.id,
            character,
            number,
        )

    except Exception:
        logger.exception("Ошибка обработки сообщения")

        try:
            await update.message.reply_text(
                "Не удалось найти подходящий кадр. "
                "Попробуй отправить сообщение ещё раз."
            )
        except Exception:
            logger.exception("Не удалось отправить сообщение об ошибке")


# ============================================================
# ЗАПУСК TELEGRAM-БОТА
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

    logger.info("Запуск Telegram-бота")
    logger.info("Webhook URL: %s", webhook_url)

    application.run_webhook(
        listen="0.0.0.0",
        port=PORT,
        url_path=WEBHOOK_PATH,
        webhook_url=webhook_url,
        secret_token=WEBHOOK_SECRET_TOKEN or None,
        allowed_updates=Update.ALL_TYPES,
    )


if __name__ == "__main__":
    # Совместимость с Python 3.14 на Render.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    main()
