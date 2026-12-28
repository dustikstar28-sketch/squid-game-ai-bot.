
import os
import io
import re
import json
import base64
import asyncio
import logging
import random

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
MAX_VISION_CHECKS = 15
MIN_CONFIDENCE = 0.75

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
# IMAGE DOWNLOAD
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
        logger.debug("Ошибка загрузки: %s", error)
        return None


# ============================================================
# GROQ VISION
# ============================================================

def verify_character(image, character):

    """
    Проверяет, изображён ли на фотографии
    нужный персонаж из Squid Game.
    """

    info = CHARACTERS[character]

    # Уменьшаем изображение для передачи в API.
    image = image.copy()
    image.thumbnail((1024, 1024))

    buffer = io.BytesIO()

    image.save(
        buffer,
        format="JPEG",
        quality=85,
    )

    encoded = base64.b64encode(
        buffer.getvalue()
    ).decode("utf-8")

    prompt = f"""
You are checking a screenshot from the Korean TV series Squid Game.

Target fictional character: {character}.
Alternative names and actor reference: {info['aliases']}.

Look at the actual image, not just the filename.

Determine whether the image visibly depicts the requested
fictional Squid Game character.

Do not guess based only on the fact that it is from Squid Game.
A different character from the same show is NOT a match.
A poster or collage is NOT a match unless the requested
character is clearly visible.

Return only JSON:
{{
  "match": true,
  "confidence": 0.90,
  "reason": "short explanation"
}}

If uncertain, return match false.
"""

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
                "max_completion_tokens": 250,
                "response_format": {
                    "type": "json_object"
                },
            },
            timeout=45,
        )

        if response.status_code != 200:
            logger.warning(
                "Groq Vision HTTP %s: %s",
                response.status_code,
                response.text[:500],
            )
            return False

        result = response.json()

        content = (
            result["choices"][0]["message"]["content"]
        )

        parsed = json.loads(content)

        match = parsed.get("match") is True

        confidence = float(
            parsed.get("confidence", 0)
        )

        reason = parsed.get("reason", "")

        logger.info(
            "Vision: %s | match=%s | confidence=%.2f | %s",
            character,
            match,
            confidence,
            reason,
        )

        return match and confidence >= MIN_CONFIDENCE

    except Exception:
        logger.exception("Ошибка Groq Vision")
        return False


# ============================================================
# SEARCH
# ============================================================

def find_image(character):

    info = CHARACTERS.get(character)

    if not info:
        raise RuntimeError(
            f"Неизвестный персонаж: {character}"
        )

    checked_urls = set()
    vision_checks = 0

    for query in info["queries"]:

        for backend in ("bing", "duckduckgo"):

            if vision_checks >= MAX_VISION_CHECKS:
                break

            logger.info(
                "Поиск: %s | %s",
                character,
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

                    if vision_checks >= MAX_VISION_CHECKS:
                        break

                    url = result.get("image")

                    if not url or url in checked_urls:
                        continue

                    checked_urls.add(url)

                    image = download_image(url)

                    if image is None:
                        continue

                    vision_checks += 1

                    logger.info(
                        "Проверка изображения %s/%s для %s",
                        vision_checks,
                        MAX_VISION_CHECKS,
                        character,
                    )

                    if verify_character(image, character):

                        logger.info(
                            "Подтверждён кадр персонажа: %s",
                            character,
                        )

                        return image

                    logger.info(
                        "Кадр не прошёл проверку: %s",
                        character,
                    )

            except Exception:
                logger.exception(
                    "Ошибка поискового backend: %s",
                    backend,
                )
                continue

        if vision_checks >= MAX_VISION_CHECKS:
            break

    raise RuntimeError(
        f"Не найден подтверждённый кадр: {character}. "
        f"Проверено изображений: {vision_checks}"
    )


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
                "Не нашёл подтверждённый кадр этого персонажа. "
                "Попробуй ещё раз позже."
            )

        except Exception:
            logger.exception("Не удалось отправить ошибку")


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
