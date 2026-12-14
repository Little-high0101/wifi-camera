"""生成应用图标：pc/assets/icon.png + pc/assets/wificam.ico"""

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent / "assets"
OUT.mkdir(parents=True, exist_ok=True)

S = 1024
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)

# 圆角深色底
d.rounded_rectangle([38, 38, S - 38, S - 38], radius=210, fill=(15, 23, 42, 255),
                    outline=(30, 41, 59, 255), width=18)

# 摄像头机身
d.rounded_rectangle([190, 330, 834, 760], radius=86, fill=(59, 130, 246, 255))
# 顶部取景凸起
d.rounded_rectangle([360, 262, 664, 360], radius=40, fill=(59, 130, 246, 255))
# 镜头外圈
d.ellipse([382, 414, 642, 674], fill=(15, 23, 42, 255))
# 镜头内圈
d.ellipse([432, 464, 592, 624], fill=(37, 99, 235, 255))
# 绿色录制点
d.ellipse([482, 514, 542, 574], fill=(34, 197, 94, 255))

# 天线/信号弧（右上）
d.arc([640, 150, 900, 410], start=270, end=360, fill=(34, 197, 94, 255), width=34)
d.arc([700, 210, 840, 350], start=270, end=360, fill=(34, 197, 94, 255), width=34)

# 输出 PNG（256）与 ICO（多尺寸）
img.resize((256, 256), Image.LANCZOS).save(OUT / "icon.png")
img.save(OUT / "wificam.ico", format="ICO",
         sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print("图标已生成:", OUT / "icon.png", OUT / "wificam.ico")
