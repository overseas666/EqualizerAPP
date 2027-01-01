"""Рисует icon.ico: кольцо звука и кнопка, как на главном экране. Нужен Pillow, запускать только при смене иконки."""
import math, os
from PIL import Image, ImageDraw
N = 1024; im = Image.new('RGBA', (N, N)); d = ImageDraw.Draw(im); C = N / 2
d.rounded_rectangle((0, 0, N - 1, N - 1), 230, fill='#161616')
for i in range(36):
    a = math.radians(i * 10 - 90); h = 62 + 62 * abs(math.sin(i * 1.7) * math.cos(i * .6)); r = 262
    d.line([(C + math.cos(a) * q, C + math.sin(a) * q) for q in (r, r + h)], fill='#e6dada' if i < 24 else '#6d6868', width=26)
d.ellipse((C - 200, C - 200, C + 200, C + 200), fill='#e6dada'); d.polygon([(C - 62, C - 100), (C - 62, C + 100), (C + 112, C)], fill='#161616')
im.save(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'icon.ico'), sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
im.resize((256, 256)).save(os.path.join(os.environ.get('TEMP', '.'), 'eqapp_icon.png'))
