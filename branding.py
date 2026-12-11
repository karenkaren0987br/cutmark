"""Reusable avatar spiral and nickname overlay for NumPy BGR video frames."""

import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps


DEFAULT_AVATAR = Path(__file__).with_name('avatar.jpg')


def ease_out(value):
    return 1 - (1 - min(1, max(0, value))) ** 3


def layer(image):
    array = np.asarray(image)
    return array[..., 2::-1].astype(np.float32), array[..., 3:4].astype(np.float32) / 255


def blend(frame, sprite, x, y, opacity=1):
    color, alpha = sprite
    height, width = color.shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(frame.shape[1], x + width), min(frame.shape[0], y + height)
    if x1 <= x0 or y1 <= y0 or opacity <= 0:
        return
    region = np.s_[y0 - y:y1 - y, x0 - x:x1 - x]
    mask = alpha[region] * opacity
    target = frame[y0:y1, x0:x1]
    target[:] = color[region] * mask + target * (1 - mask)


class Branding:
    """Call apply(frame, seconds) on each composed frame, mutating it in place."""

    def __init__(self, width, height, *, avatar=DEFAULT_AVATAR, nickname='drillknight',
                 appear_at=.10, hold_until=1.30, font=None):
        self.appear_at = appear_at
        self.hold_until = hold_until
        self.avatar_size = round(width * .175)
        self.canvas = round(width * .30)
        self.avatar_cx = width // 2
        self.avatar_cy = round(height * (.79 if height > width else .86))
        if hold_until < appear_at:
            raise ValueError('hold_until must not come before appear_at')

        with Image.open(avatar) as photo:
            size = self.avatar_size * 2
            self.avatar = ImageOps.fit(photo.convert('RGB'), (size, size)).convert('RGBA')
        mask = Image.new('L', (size, size))
        ImageDraw.Draw(mask).ellipse((1, 1, size - 2, size - 2), fill=255)
        self.avatar.putalpha(mask)
        ImageDraw.Draw(self.avatar).ellipse((4, 4, size - 5, size - 5),
                                             outline=(240, 249, 255, 241), width=4)
        self.still_avatar = layer(self.avatar.resize((self.avatar_size,) * 2,
                                                    Image.Resampling.LANCZOS))

        text_size = max(16, round(width * .030))
        if font is None:
            for path in ('C:/Windows/Fonts/segoeuib.ttf', 'DejaVuSans-Bold.ttf'):
                try:
                    typeface = ImageFont.truetype(path, text_size)
                    break
                except OSError:
                    typeface = ImageFont.load_default(size=text_size)
        else:
            typeface = ImageFont.truetype(str(font), text_size)
        left, top, right, bottom = typeface.getbbox(nickname, stroke_width=1)
        mark = Image.new('RGBA', (right - left + 8, bottom - top + 8))
        ImageDraw.Draw(mark).text((4 - left, 4 - top), nickname, font=typeface,
                                  fill=(249, 251, 255, 247), stroke_width=1,
                                  stroke_fill=(12, 12, 20, 172))
        self.nick = layer(mark)
        margin_x = round(width * (.19 if height > width else .052))
        margin_y = round(height * (.18 if height > width else .055))
        self.nick_x = width - mark.width - margin_x
        self.nick_y = height - mark.height - margin_y

    def spiral(self, progress):
        canvas = Image.new('RGBA', (self.canvas, self.canvas))
        draw = ImageDraw.Draw(canvas)
        center = self.canvas / 2
        steps = max(4, round(160 * ease_out(progress / .62)))
        fade = min(1, progress / .14) * (1 - ease_out((progress - .60) / .40))
        points = []
        for step in range(steps + 1):
            u = step / 160
            radius = center * (.06 + .86 * u)
            angle = math.tau * (2.65 * u + .42 * progress)
            points.append((center + radius * math.cos(angle), center + radius * math.sin(angle)))
        width = max(2, round(self.canvas / 108))
        draw.line(points, fill=(105, 202, 255, round(177 * fade)), width=width)
        draw.line(points[-max(4, steps // 5):], fill=(255, 222, 155, round(255 * fade)),
                  width=width + 1)
        glow = Image.new('RGBA', canvas.size, (127, 197, 255, 0))
        glow.putalpha(canvas.getchannel('A').filter(ImageFilter.GaussianBlur(width * 2)))
        glow.alpha_composite(canvas)
        return layer(glow)

    def apply(self, frame, seconds):
        elapsed = seconds - self.appear_at
        if elapsed < 0:
            return frame
        reveal = ease_out((elapsed - .13) / .44)
        fade = 1 - ease_out((seconds - self.hold_until) / .26)
        if elapsed < .80 and fade > 0:
            sprite = self.spiral(elapsed / .80)
            blend(frame, sprite, self.avatar_cx - self.canvas // 2,
                  self.avatar_cy - self.canvas // 2, fade)
        if reveal > 0 and fade > 0:
            if reveal < 1:
                size = round(self.avatar_size * (.30 + .70 * reveal))
                sprite = layer(self.avatar.resize((size, size), Image.Resampling.LANCZOS))
            else:
                size = self.avatar_size
                sprite = self.still_avatar
            drift = round(self.avatar_size * .22 * (1 - reveal))
            blend(frame, sprite, self.avatar_cx - size // 2,
                  self.avatar_cy - size // 2 + drift, reveal * fade)
        mark = ease_out((seconds - self.hold_until) / .23)
        blend(frame, self.nick, self.nick_x, self.nick_y, .48 * mark)
        return frame
