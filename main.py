
import os
import io
import base64
import random
import asyncio
import logging
import textwrap
import secrets

import requests
from PIL import Image, ImageDraw, ImageFont

from telegram import Update
from telegram.ext import (
    Application,
    MessageHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)

BOT_TOKEN = os.getenv("BOT_TOKEN")
CF_ACCOUNT_ID = os.getenv("CF_ACCOUNT_ID")
CF_API_TOKEN = os.getenv("CF_API_TOKEN")

MODEL = "@cf/black-forest-labs/flux-1-schnell"

PORT = int(os.getenv("PORT", "10000"))
BASE_URL = os.getenv("RENDER_EXTERNAL_URL")
WEBHOOK_PATH = os.getenv("WEBHOOK_PATH")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET_TOKEN")

CHARACTERS = [
    "a Korean male contestant wearing a green tracksuit",
    "a Korean male contestant number 007 wearing a green tracksuit",
    "a Korean male contestant inspired by Jung Bae",
    "a Korean male contestant inspired by Ryu",
    "a random Korean contestant wearing a green tracksuit",
]

SCENES = [
    "sitting in a large dormitory with bunk beds",
    "talking to another contestant in a dormitory",
    "standing among other contestants",
    "sitting on a bunk bed",
    "having a serious conversation",
    "standing in a corridor",
    "sitting at a table with contestants",
    "looking surprised at another contestant",
    "speaking directly to someone outside the frame",
]


def generate_image(message_text):
    character = random.choice(CHARACTERS)
    scene = random.choice(SCENES)

    prompt = (
        "Photorealistic cinematic still from a fictional "
        "Korean survival game drama. "
        f"Show {character}. "
        f"The scene: {scene}. "
        "The character appears to be speaking naturally, "
        "with a realistic facial expression. "
        "Green contestant tracksuits, huge dormitory, "
        "cinematic lighting, detailed environment, "
        "natural skin texture, realistic film photography, "
        "medium shot, authentic Korean television aesthetic. "
        "New original scene. "
        "No text, no subtitles, no logos, no watermark."
    )

    url = (
        "https://api.cloudflare.com/client/v4/accounts/"
        f"{CF_ACCOUNT_ID}/ai/run/{MODEL}"
    )

    response = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {CF_API_TOKEN}",
            "Content-Type": "application/json",
        },
        json={
            "prompt": prompt,
            "steps": 4,
        },
        timeout=180,
    )

    response.raise_for_status()

    data = response.json()

    if not data.get("success"):
        raise RuntimeError("Cloudflare generation failed")

    image_bytes = base64.b64decode(
        data["result"]["image"]
    )

    image = Image.open(
        io.BytesIO(image_bytes)
    ).convert("RGB")

    return add_subtitles(image, message_text)


def add_subtitles(image, message_text):
    width, height = image.size

    # Keep the original message unchanged.
    subtitle = message_text

    draw = ImageDraw.Draw(image)

    font = ImageFont.load_default()

    font_paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
    ]

    for path in font_paths:
        if os.path.exists(path):
            font = ImageFont.truetype(
                path,
                max(20, width // 30),
            )
            break

    # Split long text into readable lines.
    lines = textwrap.wrap(
        subtitle,
        width=32,
        break_long_words=True,
        break_on_hyphens=False,
    )

    subtitle = "\n".join(lines)

    bbox = draw.multiline_textbbox(
        (0, 0),
        subtitle,
        font=font,
        spacing=8,
        align="center",
        stroke_width=2,
    )

    text_height = bbox[3] - bbox[1]

    box_height = min(
        height,
        max(100, text_height + 65),
    )

    overlay = Image.new(
        "RGBA",
        (width, box_height),
        (0, 0, 0, 205),
    )

    image = image.convert("RGBA")

    image.paste(
        overlay,
        (0, height - box_height),
        overlay,
    )

    draw = ImageDraw.Draw(image)

    draw.multiline_text(
        (width // 2, height - box_height // 2),
        subtitle,
        font=font,
        fill="white",
        anchor="mm",
        align="center",
        spacing=8,
        stroke_width=2,
        stroke_fill="black",
    )

    output = io.BytesIO()

    image.convert("RGB").save(
        output,
        format="JPEG",
        quality=94,
    )

    output.seek(0)
    output.name = "squid_scene.jpg"

    return output


async def handle_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    message = update.effective_message

    if not message or not message.text:
        return

    if message.from_user and message.from_user.is_bot:
        return

    if message.text.startswith("/"):
        return

    lock = context.application.bot_data["generation_lock"]

    async with lock:
        try:
            photo = await asyncio.to_thread(
                generate_image,
                message.text,
            )

            await message.reply_photo(
                photo=photo,
            )

        except Exception:
            logging.exception(
                "Could not generate image"
            )


async def post_init(application):
    application.bot_data["generation_lock"] = asyncio.Lock()


def main():
    required = [
        BOT_TOKEN,
        CF_ACCOUNT_ID,
        CF_API_TOKEN,
        BASE_URL,
        WEBHOOK_PATH,
        WEBHOOK_SECRET,
    ]

    if not all(required):
        raise RuntimeError(
            "Missing required environment variables"
        )

    if len(WEBHOOK_SECRET) < 32:
        raise RuntimeError("Webhook secret is too short")

    if not WEBHOOK_PATH.replace("-", "").replace("_", "").isalnum():
        raise RuntimeError("Invalid webhook path")

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    application.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_message,
        )
    )

    application.run_webhook(
        listen="0.0.0.0",
        port=PORT,
        url_path=WEBHOOK_PATH,
        webhook_url=(
            f"{BASE_URL.rstrip('/')}/{WEBHOOK_PATH}"
        ),
        secret_token=WEBHOOK_SECRET,
        allowed_updates=Update.ALL_TYPES,
    )


if __name__ == "__main__":
    import asyncio

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    main()
