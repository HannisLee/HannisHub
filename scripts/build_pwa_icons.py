"""生成 PWA / iOS 主屏幕所需的 PNG 图标，图形与 frontend/app/icon.svg 保持一致。

用法：python3 scripts/build_pwa_icons.py
输出到 frontend/public/，由 Next.js 静态导出原样复制到 frontend/out/。

- icon-192.png / icon-512.png：沿用 SVG 的圆角红黑外框，透明圆角外侧。
- icon-maskable-512.png：满版背景 + 缩小的图形，供 Android 自适应裁切使用。
- apple-touch-icon.png：180px 满版不透明图标。iOS 会自行加圆角，透明像素会变成黑色，故不能带透明边。
"""

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "frontend" / "public"

BG = (0x14, 0x14, 0x13, 255)
RED = (0xC6, 0x45, 0x45, 255)
CREAM = (0xFA, 0xF9, 0xF5, 255)
SUPERSAMPLE = 4  # 先放大绘制再缩小，获得抗锯齿边缘


def _thick_line(draw: ImageDraw.ImageDraw, p1, p2, width: float, color) -> None:
    """绘制圆头线段（SVG 的 stroke-linecap=round 效果）。"""
    draw.line([p1, p2], fill=color, width=round(width))
    r = width / 2
    for x, y in (p1, p2):
        draw.ellipse([x - r, y - r, x + r, y + r], fill=color)


def _render(size: int, *, frame: bool, pad: float, full_bleed: bool, terminal: bool = False) -> Image.Image:
    """按 64 单位的 SVG 坐标系绘制图标。

    frame：是否绘制圆角外框；pad：图形四周留白比例；full_bleed：背景是否铺满整个正方形。
    """
    s = size * SUPERSAMPLE
    img = Image.new("RGBA", (s, s), BG if full_bleed else (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    scale = s * (1 - 2 * pad) / 64
    offset = s * pad

    def t(v: float) -> float:
        return offset + v * scale

    if frame:
        # SVG 中外框为 rect(3,3,58,58) 加 6 宽描边，外缘即 0..64
        draw.rounded_rectangle(
            [t(0), t(0), t(64), t(64)], radius=18 * scale, fill=BG, outline=RED, width=round(6 * scale),
        )

    stroke = 8 * scale
    if terminal:
        # 终端 App：提示符「>_」，与 HannisHub 的 H 图标区分
        _thick_line(draw, (t(17), t(20)), (t(30), t(32)), stroke, CREAM)
        _thick_line(draw, (t(30), t(32)), (t(17), t(44)), stroke, CREAM)
        _thick_line(draw, (t(36), t(45)), (t(48), t(45)), stroke, RED)
        return img.resize((size, size), Image.LANCZOS)
    _thick_line(draw, (t(18), t(16)), (t(18), t(48)), stroke, RED)
    _thick_line(draw, (t(46), t(16)), (t(46), t(48)), stroke, RED)
    _thick_line(draw, (t(18), t(32)), (t(46), t(32)), stroke, RED)
    draw.rounded_rectangle([t(27), t(27), t(37), t(37)], radius=3 * scale, fill=CREAM)
    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    for out_dir, terminal in ((OUT_DIR, False), (OUT_DIR / "apps" / "terminal", True)):
        out_dir.mkdir(parents=True, exist_ok=True)
        _render(192, frame=True, pad=0, full_bleed=False, terminal=terminal).save(out_dir / "icon-192.png", optimize=True)
        _render(512, frame=True, pad=0, full_bleed=False, terminal=terminal).save(out_dir / "icon-512.png", optimize=True)
        _render(512, frame=False, pad=0.2, full_bleed=True, terminal=terminal).save(out_dir / "icon-maskable-512.png", optimize=True)
        _render(180, frame=False, pad=0.12, full_bleed=True, terminal=terminal).save(out_dir / "apple-touch-icon.png", optimize=True)
    print(f"已生成图标到 {OUT_DIR}")


if __name__ == "__main__":
    main()
