"""앱 아이콘(packaging/icon.ico)을 만든다. 화면 favicon과 같은 모양: 보라색 둥근 사각형 + 흰 말풍선.

    .venv/Scripts/python packaging/make_icon.py
"""
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
SIZE = 256
S = SIZE / 32  # favicon의 32칸 좌표를 그대로 키운다

img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
draw = ImageDraw.Draw(img)
draw.rounded_rectangle((0, 0, SIZE - 1, SIZE - 1), radius=int(8 * S), fill="#4b45c6")
# 말풍선: M8 11h16v8H14l-4 4v-4H8z
bubble = [(8, 11), (24, 11), (24, 19), (14, 19), (10, 23), (10, 19), (8, 19)]
draw.polygon([(x * S, y * S) for x, y in bubble], fill="white")
# 말풍선 안의 점 세 개(사고 중): 이 앱의 주제
for cx in (12.5, 16, 19.5):
    r = 1.1 * S
    draw.ellipse((cx * S - r, 15 * S - r, cx * S + r, 15 * S + r), fill="#4b45c6")

img.save(HERE / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print(HERE / "icon.ico")
