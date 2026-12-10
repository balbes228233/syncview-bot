"""Генератор баннеров SyncView в макете KLONER (1100x480, чёрный фон).

Запуск: python3 tools/make_banners.py
Кладёт PNG в tools/banners/ и пишет блок UI_BANNER_B64 в tools/banners/_block.py
"""
import base64
import os

from PIL import Image, ImageDraw, ImageFont

PREFIX = os.environ.get("PREFIX", "/data/user/0/com.aether.app.debug/files/linux")
FDIR = os.path.join(PREFIX, "share", "fonts", "TTF")
F_BOLD = os.path.join(FDIR, "DejaVuSans-Bold.ttf")
F_REG = os.path.join(FDIR, "DejaVuSans.ttf")
F_OBL = os.path.join(FDIR, "DejaVuSans-Oblique.ttf")

W, H = 1100, 480
BG = (0, 0, 0)
GREY = (143, 148, 159)
WHITE = (245, 246, 248)
DASH = (236, 239, 243)
FOOT = (72, 73, 77)
LINE = (125, 128, 132)
FILL = (236, 239, 244)
LW = 14

EYEBROW = "SYNCVIEW/BOT"
FOOTER = "SYNCVIEW/TOGETHER"

SECTIONS = {
    "main": ("SyncView", "видео вместе, синхронно", "play"),
    "create": ("Новая комната", "отправьте ссылку на видео", "plus"),
    "rooms": ("Мои комнаты", "до пяти последних комнат", "rooms"),
    "inline": ("В чате с другом", "@бот + ссылка = комната", "chat"),
    "help": ("Помощь", "как всё работает", "help"),
    "room": ("Комната готова", "пригласите друга и смотрите", "two"),
    "search": ("Поиск видео", "название вместо ссылки", "search"),
}


def cap_top(d, xy, text, font, fill, top):
    x, _ = xy
    bbox = d.textbbox((0, 0), text, font=font)
    d.text((x - bbox[0], top - bbox[1]), text, font=font, fill=fill)


def fit_bold(d, text, max_w=640, max_size=86):
    size = max_size
    while size > 30:
        f = ImageFont.truetype(F_BOLD, size)
        if d.textlength(text, font=f) <= max_w:
            return f
        size -= 2
    return ImageFont.truetype(F_BOLD, 30)


def ic_play(d):
    d.rounded_rectangle((760, 120, 1040, 340), radius=26, outline=LINE, width=LW)
    d.polygon([(865, 175), (865, 285), (960, 230)], fill=FILL)


def ic_plus(d):
    d.ellipse((780, 124, 1020, 364), outline=LINE, width=LW)
    d.rectangle((886, 184, 914, 304), fill=FILL)
    d.rectangle((840, 230, 960, 258), fill=FILL)


def ic_rooms(d):
    d.rounded_rectangle((760, 130, 890, 230), radius=16, outline=LINE, width=LW)
    d.rounded_rectangle((910, 130, 1040, 230), radius=16, outline=LINE, width=LW)
    d.rounded_rectangle((760, 250, 890, 350), radius=16, outline=LINE, width=LW)
    d.rounded_rectangle((910, 250, 1040, 350), radius=16, fill=FILL)


def ic_chat(d):
    d.rounded_rectangle((760, 120, 1040, 310), radius=30, outline=LINE, width=LW)
    d.polygon([(820, 305), (820, 370), (880, 308)], fill=LINE)
    f = ImageFont.truetype(F_BOLD, 120)
    bbox = d.textbbox((0, 0), "@", font=f)
    d.text((900 - (bbox[0] + bbox[2]) / 2, 215 - (bbox[1] + bbox[3]) / 2), "@", font=f, fill=FILL)


def ic_help(d):
    d.ellipse((780, 124, 1020, 364), outline=LINE, width=LW)
    f = ImageFont.truetype(F_BOLD, 150)
    bbox = d.textbbox((0, 0), "?", font=f)
    d.text((900 - (bbox[0] + bbox[2]) / 2, 244 - (bbox[1] + bbox[3]) / 2), "?", font=f, fill=FILL)


def ic_two(d):
    d.rounded_rectangle((750, 150, 950, 300), radius=20, outline=LINE, width=LW)
    d.rounded_rectangle((850, 200, 1050, 350), radius=20, outline=LINE, width=LW)
    d.polygon([(920, 240), (920, 310), (985, 275)], fill=FILL)


def ic_search(d):
    d.ellipse((770, 120, 960, 310), outline=LINE, width=LW)
    d.line((930, 280, 1030, 380), fill=LINE, width=LW + 6)
    d.polygon([(840, 180), (840, 250), (905, 215)], fill=FILL)


ICONS = {"play": ic_play, "plus": ic_plus, "rooms": ic_rooms,
         "chat": ic_chat, "help": ic_help, "two": ic_two, "search": ic_search}


def make(title, subtitle, icon):
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    cap_top(d, (61, 0), EYEBROW, ImageFont.truetype(F_OBL, 36), GREY, 56)
    d.rectangle((61, 112, 113, 118), fill=DASH)
    cap_top(d, (61, 0), title, fit_bold(d, title), WHITE, 171)
    cap_top(d, (61, 0), subtitle, ImageFont.truetype(F_REG, 34), GREY, 268)
    cap_top(d, (61, 0), FOOTER, ImageFont.truetype(F_REG, 30), FOOT, 421)
    ICONS[icon](d)
    return im


def main():
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "banners")
    os.makedirs(out, exist_ok=True)
    chunks = []
    for key, (title, sub, icon) in SECTIONS.items():
        im = make(title, sub, icon)
        im = im.quantize(colors=48, method=Image.Quantize.FASTOCTREE,
                         dither=Image.Dither.NONE)
        path = os.path.join(out, f"{key}.png")
        im.save(path, optimize=True)
        b64 = base64.b64encode(open(path, "rb").read()).decode()
        lines = [f'        "{b64[i:i + 100]}"' for i in range(0, len(b64), 100)]
        chunks.append(f'    "{key}": (\n' + "\n".join(lines) + "\n    ),")
        print(f"{key}: {os.path.getsize(path)} bytes")
    block = "UI_BANNER_B64 = {\n" + "\n".join(chunks) + "\n}\n"
    open(os.path.join(out, "_block.py"), "w", encoding="utf-8").write(block)
    print("block:", os.path.getsize(os.path.join(out, "_block.py")), "bytes")


if __name__ == "__main__":
    main()
