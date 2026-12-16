import asyncio
import io
import os
from datetime import datetime, timezone

import discord
from PIL import Image, ImageDraw, ImageFont, ImageOps

from config import BASE_DIR
from db import db
from helpers import is_mod
from streaks_system import get_user_streaks, streak_alive, today_local
from warnings_system import get_warnings

W, H = 900, 420

BG_IMAGE_PATH = os.path.join(BASE_DIR, "bg.jpg")

# Accent color for each theme. The same bg.jpg is used for all of them, tinted with this color.
TINT_COLORS = {
    "black": (0x9A, 0x9A, 0xA6),
    "blue": (0x3B, 0x6F, 0xD8),
    "red": (0xE0, 0x2B, 0x2B),
    "yellow": (0xE8, 0xC1, 0x2A),
    "orange": (0xF0, 0x7A, 0x2A),
    "pink": (0xE8, 0x4D, 0x9A),
    "green": (0x2E, 0xB8, 0x5C),
    "purple": (0x8E, 0x4D, 0xE8),
}

# Gradient fallback, used only if bg.jpg is missing
PROFILE_THEMES = {
    "black": ((0x2E, 0x2E, 0x35), (0x0B, 0x0B, 0x0E)),
    "blue": ((0x2B, 0x4C, 0x8C), (0x0A, 0x14, 0x33)),
    "red": ((0x8C, 0x2B, 0x2B), (0x2A, 0x08, 0x08)),
    "yellow": ((0x9C, 0x88, 0x1E), (0x2E, 0x28, 0x06)),
    "orange": ((0xA8, 0x5A, 0x1E), (0x30, 0x18, 0x06)),
    "pink": ((0x9C, 0x3A, 0x6E), (0x2E, 0x0C, 0x20)),
    "green": ((0x2B, 0x7A, 0x45), (0x08, 0x24, 0x12)),
    "purple": ((0x5A, 0x2B, 0x8C), (0x18, 0x08, 0x2A)),
}
DEFAULT_THEME = "black"

BADGE_COLORS = {
    "Veteran": (0xE0, 0xA8, 0x3B),
    "Booster": (0xF4, 0x7F, 0xFF),
    "Staff": (0x5B, 0x9B, 0xFF),
    "Clean Record": (0x4C, 0xCF, 0x84),
    "Streak Starter": (0xB0, 0xB0, 0xB8),
    "Social": (0x9B, 0x7B, 0xFF),
    "On Fire": (0xFF, 0x8A, 0x3D),
    "Unstoppable": (0xFF, 0x4D, 0x4D),
    "Legend": (0xFF, 0xD7, 0x00),
}

db.execute(
    """CREATE TABLE IF NOT EXISTS profile_prefs (
        guild_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        color TEXT NOT NULL,
        PRIMARY KEY (guild_id, user_id)
    )"""
)
db.commit()


def get_profile_color(guild_id, user_id):
    row = db.execute(
        "SELECT color FROM profile_prefs WHERE guild_id = ? AND user_id = ?",
        (guild_id, user_id),
    ).fetchone()
    return row[0] if row and row[0] in PROFILE_THEMES else DEFAULT_THEME


def set_profile_color(guild_id, user_id, color):
    db.execute(
        "INSERT INTO profile_prefs (guild_id, user_id, color) VALUES (?, ?, ?) "
        "ON CONFLICT(guild_id, user_id) DO UPDATE SET color = excluded.color",
        (guild_id, user_id, color),
    )
    db.commit()


def earn_badges(member, streak_rows, warning_count):
    """Works out which badges a member has earned. Change the rules here."""
    earned = []
    now = datetime.now(timezone.utc)

    if member.joined_at and (now - member.joined_at).days >= 365:
        earned.append("Veteran")
    if member.premium_since:
        earned.append("Booster")
    if is_mod(member):
        earned.append("Staff")
    if warning_count == 0:
        earned.append("Clean Record")
    if streak_rows:
        earned.append("Streak Starter")

    partners = {high if low == member.id else low for low, high, _, _ in streak_rows}
    if len(partners) >= 3:
        earned.append("Social")

    best = max((streak for _, _, streak, _ in streak_rows), default=0)
    if best >= 7:
        earned.append("On Fire")
    if best >= 30:
        earned.append("Unstoppable")
    if best >= 100:
        earned.append("Legend")

    return earned


def load_font(size, bold=False):
    names = ["DejaVuSans-Bold.ttf", "arialbd.ttf"] if bold else ["DejaVuSans.ttf", "arial.ttf"]
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def cover_crop(bg):
    """Scales an image to fill the card, then crops the middle."""
    ratio = max(W / bg.width, H / bg.height)
    bg = bg.resize((int(bg.width * ratio) + 1, int(bg.height * ratio) + 1))
    left = (bg.width - W) // 2
    top = (bg.height - H) // 2
    return bg.crop((left, top, left + W, top + H))


def draw_background(img, theme):
    """Draws bg.jpg, tinted with the theme color. Falls back to a gradient if bg.jpg is missing."""
    if not os.path.exists(BG_IMAGE_PATH):
        top_color, bottom_color = PROFILE_THEMES.get(theme, PROFILE_THEMES[DEFAULT_THEME])
        draw = ImageDraw.Draw(img)
        for y in range(H):
            t = y / (H - 1)
            color = tuple(int(a + (b - a) * t) for a, b in zip(top_color, bottom_color))
            draw.line([(0, y), (W, y)], fill=color)
        return

    bg = cover_crop(Image.open(BG_IMAGE_PATH).convert("RGB"))
    tint = TINT_COLORS.get(theme, TINT_COLORS[DEFAULT_THEME])
    gray = ImageOps.grayscale(bg)
    light = tuple(min(255, int(c * 1.1)) for c in tint)
    bg = ImageOps.colorize(gray, black=(8, 8, 10), white=light, mid=tint)
    bg = Image.blend(bg, Image.new("RGB", (W, H), (0, 0, 0)), 0.2)
    img.paste(bg, (0, 0))


def draw_panels(img, boxes):
    """Draws the dark see-through panels that sit on top of the background."""
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    for box in boxes:
        odraw.rounded_rectangle(box, radius=16, fill=(12, 12, 16, 150), outline=(255, 255, 255, 30), width=1)
    return Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")


def render_profile_card(name, handle, member_since, avatar_bytes, badges, top_rows, stats, theme):
    img = Image.new("RGB", (W, H))
    draw_background(img, theme)

    panel_boxes = [
        (40, 272, 460, 400),
        (480, 272, 860, 400),
    ]
    img = draw_panels(img, panel_boxes)
    draw = ImageDraw.Draw(img)

    avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA").resize((150, 150))
    mask = Image.new("L", (150, 150), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, 150, 150), fill=255)
    draw.ellipse((34, 34, 196, 196), outline=(0xE6, 0xE6, 0xEA), width=4)
    img.paste(avatar.convert("RGB"), (40, 40), mask)

    f_name = load_font(40, bold=True)
    f_sub = load_font(18)
    f_badge = load_font(16, bold=True)
    f_head = load_font(16, bold=True)
    f_row = load_font(19)
    f_stat = load_font(19, bold=True)
    white = (255, 255, 255)
    muted = (0xB0, 0xB0, 0xBA)

    draw.text((220, 62), name, font=f_name, fill=white)
    draw.text((220, 112), f"@{handle} · member since {member_since}", font=f_sub, fill=muted)

    x, y = 220, 150
    if not badges:
        draw.text((x, y + 6), "No badges yet", font=f_sub, fill=(0x90, 0x90, 0x9A))
    for label in badges:
        color = BADGE_COLORS.get(label, (200, 200, 200))
        text_w = draw.textbbox((0, 0), label, font=f_badge)[2]
        pill_w = text_w + 28
        if x + pill_w > W - 40:
            x, y = 220, y + 40
        draw.rounded_rectangle((x, y, x + pill_w, y + 32), radius=16, fill=(0x1A, 0x1A, 0x1F), outline=color, width=2)
        draw.text((x + 14, y + 7), label, font=f_badge, fill=color)
        x += pill_w + 10

    draw.text((58, 286), "TOP STREAKS", font=f_head, fill=muted)
    draw.text((500, 286), "STATS", font=f_head, fill=muted)

    if top_rows:
        for i, (partner, streak) in enumerate(top_rows, 1):
            ry = 316 + (i - 1) * 30
            badge_fill = (0xE0, 0x5A, 0x2B) if i == 1 else (0x3A, 0x3A, 0x44)
            draw.rounded_rectangle((58, ry, 84, ry + 22), radius=6, fill=badge_fill)
            draw.text((66, ry + 3), str(i), font=f_head, fill=white)
            draw.text((96, ry + 1), partner[:18], font=f_row, fill=white)
            label = f"{streak} days"
            label_w = draw.textbbox((0, 0), label, font=f_row)[2]
            draw.text((440 - 18 - label_w, ry + 1), label, font=f_row, fill=(0xFF, 0x9A, 0x5A))
    else:
        draw.text((58, 320), "No active streaks yet", font=f_sub, fill=muted)

    for i, (label, value) in enumerate(stats):
        ry = 316 + i * 30
        draw.text((500, ry + 1), label, font=f_row, fill=muted)
        value_w = draw.textbbox((0, 0), value, font=f_stat)[2]
        draw.text((840 - value_w, ry + 1), value, font=f_stat, fill=white)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


async def build_profile_card(guild, member, get_name):
    """Gathers the member's streaks, warnings, badges, and color, then renders the card."""
    avatar_bytes = await member.display_avatar.replace(size=256, format="png").read()

    today = today_local()
    rows = get_user_streaks(guild.id, member.id)
    active = [row for row in rows if streak_alive(row[3], today)]
    warning_count = len(get_warnings(guild.id, member.id))
    badges = earn_badges(member, rows, warning_count)
    theme = get_profile_color(guild.id, member.id)

    top_rows = []
    for low, high, streak, _ in active[:3]:
        partner_id = high if low == member.id else low
        partner = guild.get_member(partner_id)
        partner_name = partner.display_name if partner else f"user {str(partner_id)[-4:]}"
        top_rows.append((partner_name, streak))

    best_active = max((row[2] for row in active), default=0)
    member_since = member.joined_at.strftime("%b %Y") if member.joined_at else "unknown"
    stats = [
        ("Active streaks", str(len(active))),
        ("Best active streak", f"{best_active} days"),
        ("Warnings", str(warning_count)),
    ]

    return await asyncio.to_thread(
        render_profile_card,
        member.display_name,
        member.name,
        member_since,
        avatar_bytes,
        badges,
        top_rows,
        stats,
        theme,
    )