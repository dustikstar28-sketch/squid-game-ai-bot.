
import os
import io
import base64
import random
import asyncio
import logging
import textwrap

import requests
from PIL import Image, ImageDraw, ImageFont

from telegram import Update
from telegram.ext import (
    Application,
    MessageHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.getenv("BOT_TOKEN")
CF_ACCOUNT_ID = os.getenv("CF_ACCOUNT_ID")
CF_API_TOKEN = os.getenv("CF_API_TOKEN")

MODEL = "@cf/black-forest-labs/flux-1-schnell"

CHARACTERS = [
    "Korean male contestant number 007 in a green tracksuit",
    "Korean male contestant Jung Bae in a green tracksuit",
    "Korean male contestant Ryu in a green tracksuit",
    "random Korean contestant in a green tracksuit",
]

SCENES = [
    "sitting in a large dormitory with bunk beds",
    "talking to someone in a crowded dormitory",
    "standing among other contestants",
    "sitting on a bunk bed looking at the camera",
    "having a conversation in a dramatic room",
    "standing in a corridor",
    "sitting at a table with contestants",
]

def generate_image(message_text):
    character = random.choice(CHARACTERS)
    scene = random.choice(SCENES)

    prompt = (
        "Photorealistic cinematic screenshot from a Korean "
        "survival drama inspired by Squid Game. "
        f"Show {character}. "
        f"The character is {scene}. "
        "The character appears to be speaking naturally. "
        "Authentic green tracksuit, cinematic lighting, "
        "realistic Korean drama cinematography, detailed "
        "facial expressions, realistic dormitory environment. "
        "Medium shot, natural camera angle. "
        "No text, no subtitles, no watermark."
    )

    url = (
        f"https://api.cloudflare.com/client/v4/accounts/"
        f"{CF_ACCOUNT_ID}/ai/run/{MODEL}"
    )

    response = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {CF_API_TOKEN}",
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
        raise RuntimeError("Image generation failed")

    image_bytes = base64.b64decode(
        data["result"]["image"]
    )

    image = Image.open(
        io.BytesIO(image_bytes)
    ).convert("RGB")

    # Original Telegram message becomes the subtitle.
    width, height = image.size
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
                max(20, width // 30)
            )
            break

    # Preserve the original message, including line breaks.
    subtitle = textwrap.fill(
        message_text,
        width=32,
        replace_whitespace=False,
    )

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
        max(100, text_height + 65)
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

    return output


async def handle_message(update, context):
    message = update.effective_message

    if not message or not message.text:
        return

    if message.from_user and message.from_user.is_bot:
        return

    # Ignore commands, but process ordinary text.
    if message.text.startswith("/"):
        return

    async with context.application.bot_data["lock"]:
        try:
            photo = await asyncio.to_thread(
                generate_image,
                message.text,
            )

            await message.reply_photo(photo=photo)

        except Exception:
            logging.exception("Image generation failed")


async def post_init(application):
    application.bot_data["lock"] = asyncio.Lock()


def main():
    if not all([
        BOT_TOKEN,
        CF_ACCOUNT_ID,
        CF_API_TOKEN,
    ]):
        raise RuntimeError("Missing API credentials")

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_message,
        )
    )

    app.run_polling(
        allowed_updates=Update.ALL_TYPES
    )


if __name__ == "__main__":
    main()
