#!/usr/bin/env python3
"""在原图上叠加分析标注，不重绘、不生成、不动原图其余像素。

用法：
  python3 系统维护/脚本/annotate.py --image 原图 --spec 标注.json --out 输出图
  python3 系统维护/脚本/annotate.py --image 原图 --spec 标注.json --dry

spec 是 JSON，items 支持四类：
  label  文字，可带阴影、可旋转
  arrow  细线箭头，可带弧度
  dash   虚线：line / ellipse / rect / poly 四种
  tag    单字角标，自动套一个虚线圈（用于背/中/前、明/暗）

写完会自动核对：所有改动的像素必须落在标注包围盒内，越界即报错。

依赖：Pillow（python3 -m pip install pillow）
"""

import argparse
import json
import os
import sys

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
except ImportError:
    print("缺少 Pillow：python3 -m pip install pillow")
    sys.exit(2)

# 采样自参考图的实际色值
COLORS = {
    "w": (250, 250, 250),   # 白字、白线，主说明
    "y": (248, 208, 96),    # 黄字、黄线，景别与光位标签
    "r": (200, 52, 46),     # 红，仅用于构图三角
    "k": (28, 28, 28),      # 近黑，浅底时用
}

FONT_CANDIDATES = ["Hanzipen.ttc", "Hannotate.ttc", "Wawati.ttc"]
FONT_DIRS = ["/System/Library/AssetsV2", "/System/Library/Fonts", "/Library/Fonts",
             os.path.expanduser("~/Library/Fonts")]


def find_font_path(name):
    for d in FONT_DIRS:
        for root, _, files in os.walk(d):
            if name in files:
                return os.path.join(root, name)
    return None


def load_font(size):
    for name in FONT_CANDIDATES:
        p = find_font_path(name)
        if p:
            return ImageFont.truetype(p, size)
    # 兜底：苹方
    for p in ("/System/Library/Fonts/PingFang.ttc",
              "/System/Library/Fonts/Hiragino Sans GB.ttc"):
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    raise SystemExit("找不到可用中文字体，请手动指定")


def dash_walk(points, dash, gap):
    """把折线按弧长切成虚线段，返回 [(p0,p1), ...]。"""
    segs = []
    dist_acc = 0.0
    on = True
    remain = dash
    prev = points[0]
    for nxt in points[1:]:
        x0, y0 = prev
        x1, y1 = nxt
        seg_len = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
        if seg_len == 0:
            continue
        t = 0.0
        while t < seg_len:
            step = min(remain, seg_len - t)
            a = (x0 + (x1 - x0) * t / seg_len, y0 + (y1 - y0) * t / seg_len)
            b = (x0 + (x1 - x0) * (t + step) / seg_len, y0 + (y1 - y0) * (t + step) / seg_len)
            if on:
                segs.append((a, b))
            t += step
            remain -= step
            if remain <= 1e-6:
                on = not on
                remain = dash if on else gap
        prev = nxt
    return segs


def ellipse_points(box, steps=720):
    import math
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    rx, ry = (x1 - x0) / 2, (y1 - y0) / 2
    pts = []
    for i in range(steps + 1):
        a = 2 * math.pi * i / steps
        pts.append((cx + rx * math.cos(a), cy + ry * math.sin(a)))
    return pts


def quad_curve(p0, p1, curve, steps=80):
    """二次贝塞尔：curve 是控制点相对中点的法向偏移比例。"""
    x0, y0 = p0
    x1, y1 = p1
    mx, my = (x0 + x1) / 2, (y0 + y1) / 2
    dx, dy = x1 - x0, y1 - y0
    L = max(((dx ** 2 + dy ** 2) ** 0.5), 1e-6)
    cx, cy = mx - dy / L * curve * L, my + dx / L * curve * L
    pts = []
    for i in range(steps + 1):
        t = i / steps
        x = (1 - t) ** 2 * x0 + 2 * (1 - t) * t * cx + t ** 2 * x1
        y = (1 - t) ** 2 * y0 + 2 * (1 - t) * t * cy + t ** 2 * y1
        pts.append((x, y))
    return pts


def arrow_head(draw, pts, color, width):
    import math
    x1, y1 = pts[-1]
    x0, y0 = pts[-6] if len(pts) > 6 else pts[0]
    ang = math.atan2(y1 - y0, x1 - x0)
    size = max(9, width * 2.6)
    left = (x1 - size * math.cos(ang - 0.42), y1 - size * math.sin(ang - 0.42))
    right = (x1 - size * math.cos(ang + 0.42), y1 - size * math.sin(ang + 0.42))
    draw.polygon([(x1, y1), left, right], fill=color)


def text_bbox_size(text, font):
    d = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    box = d.multiline_textbbox((0, 0), text, font=font, spacing=int(font.size * 0.32))
    return box[2] - box[0], box[3] - box[1]


def draw_label(base, item, scale):
    text = item["text"]
    size = int(item.get("size", 48) * scale)
    font = load_font(size)
    color = COLORS.get(item.get("color", "w"), COLORS["w"])
    spacing = int(size * 0.34)
    w, h = text_bbox_size(text, font)
    pad = int(size * 0.7)
    layer = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))

    # 可选：文字下面垫一道暗笔刷，专治亮底糊字。给数字则当透明度用
    if item.get("plate"):
        pv = item.get("plate")
        alpha = 96 if isinstance(pv, bool) else int(pv)
        pl = Image.new("RGBA", layer.size, (0, 0, 0, 0))
        dp = ImageDraw.Draw(pl)
        dp.rounded_rectangle([pad * 0.35, pad * 0.75, layer.width - pad * 0.35,
                              layer.height - pad * 0.75],
                             radius=int(size * 0.35), fill=(10, 10, 10, alpha))
        layer = Image.alpha_composite(layer, pl.filter(ImageFilter.GaussianBlur(int(size * 0.18))))

    d = ImageDraw.Draw(layer)
    shadow = item.get("shadow", True)
    if shadow:
        sh = Image.new("RGBA", layer.size, (0, 0, 0, 0))
        ds = ImageDraw.Draw(sh)
        ds.multiline_text((pad, pad + int(size * 0.06)), text, font=font,
                          fill=(0, 0, 0, 190), spacing=spacing,
                          stroke_width=max(1, size // 30), stroke_fill=(0, 0, 0, 150))
        sh = sh.filter(ImageFilter.GaussianBlur(int(size * 0.08)))
        layer = Image.alpha_composite(layer, sh)

    d = ImageDraw.Draw(layer)
    d.multiline_text((pad, pad), text, font=font, fill=color + (255,), spacing=spacing,
                     stroke_width=max(1, size // 34), stroke_fill=(0, 0, 0, 120))

    angle = item.get("angle", 0)
    if angle:
        layer = layer.rotate(angle, resample=Image.BICUBIC, expand=True)

    x, y = item["xy"]
    anchor = item.get("anchor", "lt")
    if anchor[0] == "c":
        x -= w // 2
    elif anchor[0] == "r":
        x -= w
    if anchor[1] == "c":
        y -= h // 2
    elif anchor[1] == "b":
        y -= h

    # 墨迹中心对齐：旋转会把画布撑大，按中心落位才不会漂
    import math
    cx, cy = x + w / 2, y + h / 2
    if angle:
        a = math.radians(angle)
        corners = [(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)]
        rot = [(c[0] * math.cos(a) - c[1] * math.sin(a),
                c[0] * math.sin(a) + c[1] * math.cos(a)) for c in corners]
        bw = max(p[0] for p in rot) - min(p[0] for p in rot)
        bh = max(p[1] for p in rot) - min(p[1] for p in rot)
    else:
        bw, bh = w, h

    paste_x = int(cx - layer.width / 2)
    paste_y = int(cy - layer.height / 2)
    base.alpha_composite(layer, (paste_x, paste_y))
    # 笔刷底比字宽出去一点，包围盒要跟着放大，否则自检会误报
    extra = int(pad * 0.65) if item.get("plate") else 0
    # 阴影偏移 0.06×字号 + 高斯模糊 0.08×字号，再加旋转外扩，都会让墨迹越出文字框
    grow = int(size * 0.12)
    return (cx - bw / 2 - extra - grow, cy - bh / 2 - extra - grow,
            cx + bw / 2 + extra + grow, cy + bh / 2 + extra + grow)


def draw_arrow(base, item, scale):
    d = ImageDraw.Draw(base)
    color = COLORS.get(item.get("color", "w"), COLORS["w"])
    width = max(2, int(item.get("width", 4) * scale))
    pts = quad_curve(tuple(item["from"]), tuple(item["to"]), item.get("curve", 0.0))
    d.line(pts, fill=color, width=width, joint="curve")
    if item.get("head", True):
        arrow_head(d, pts, color, width)
    xs = [p[0] for p in pts] + [p[0] for p in pts[:6]]
    ys = [p[1] for p in pts]
    m = width * 4
    return (min(xs) - m, min(ys) - m, max(xs) + m, max(ys) + m)


def draw_dash(base, item, scale):
    d = ImageDraw.Draw(base)
    color = COLORS.get(item.get("color", "w"), COLORS["w"])
    width = max(2, int(item.get("width", 4) * scale))
    dash = item.get("dash", 26 * scale)
    gap = item.get("gap", 17 * scale)
    shape = item.get("shape", "line")

    if shape == "ellipse":
        pts = ellipse_points(item["box"])
    elif shape == "rect":
        x0, y0, x1, y1 = item["box"]
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
    elif shape == "poly":
        pts = [tuple(p) for p in item["pts"]]
        if item.get("closed"):
            pts.append(pts[0])
    else:
        pts = [tuple(p) for p in item["pts"]]

    for a, b in dash_walk(pts, dash, gap):
        d.line([a, b], fill=color, width=width)
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    m = width * 3
    return (min(xs) - m, min(ys) - m, max(xs) + m, max(ys) + m)


def draw_tag(base, item, scale):
    """单字角标：一个虚线圈 + 一个字，压在圈中间。"""
    size = int(item.get("size", 44) * scale)
    r = int(item.get("r", size * 1.15))
    x, y = item["xy"]
    base_i = draw_dash(base, {"shape": "ellipse", "color": item.get("color", "y"),
                              "width": 3, "box": [x - r, y - r, x + r, y + r],
                              "dash": 10 * scale, "gap": 7 * scale}, scale)
    draw_label(base, {"text": item["text"], "xy": [x, y], "anchor": "cc",
                      "size": size, "color": item.get("color", "y"),
                      "shadow": False, "angle": 0}, scale)
    return (min(base_i[0], x - r), min(base_i[1], y - r),
            max(base_i[2], x + r), max(base_i[3], y + r))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--spec", required=True)
    ap.add_argument("--out")
    ap.add_argument("--dry", action="store_true", help="只校验 spec，不出图")
    ap.add_argument("--force", action="store_true", help="压到关键区也照样出图")
    a = ap.parse_args()

    src = Image.open(a.image).convert("RGBA")
    W, H = src.size
    scale = W / 1080.0
    spec = json.load(open(a.spec, encoding="utf-8"))
    items = spec.get("items", [])
    if not items:
        raise SystemExit("spec 里没有 items")

    boxes = []
    base = src.copy()
    for it in items:
        t = it.get("type", "label")
        if t == "label":
            boxes.append(draw_label(base, it, scale))
        elif t == "arrow":
            boxes.append(draw_arrow(base, it, scale))
        elif t == "dash":
            boxes.append(draw_dash(base, it, scale))
        elif t == "tag":
            boxes.append(draw_tag(base, it, scale))
        else:
            raise SystemExit(f"未知 type：{t}")

    # 越界自检：改动的像素必须全在标注包围盒内
    from PIL import ImageChops
    diff = ImageChops.difference(src.convert("RGB"), base.convert("RGB")).convert("L")
    allowed = Image.new("L", (W, H), 0)
    da = ImageDraw.Draw(allowed)
    for b in boxes:
        # 留 16px 给阴影模糊和旋转抗锯齿，仍足以抓住任何越界改动
        da.rectangle([max(0, b[0] - 16), max(0, b[1] - 16),
                      min(W, b[2] + 16), min(H, b[3] + 16)], fill=255)
    outside = 0
    for px, ok in zip(diff.get_flattened_data(), allowed.get_flattened_data()):
        if px > 8 and ok == 0:
            outside += 1

    fatal, warn = [], []
    protect = spec.get("protect", [])
    margin = int(spec.get("margin", 24) * scale)
    for b, it in zip(boxes, items):
        kind = it.get("type", "label")
        # 三分线、箭头本来就要出边，只有文字和角标查边界
        if kind in ("label", "tag") and (b[0] < margin or b[1] < margin
                                         or b[2] > W - margin or b[3] > H - margin):
            fatal.append("「{0}」出画或贴边，至少留 {1}px：{2}".format(
                (it.get("text") or kind)[:10], margin,
                [int(v) for v in b]))
        # 只有文字和角标受保护区约束；细虚线、箭头是勾轮廓用的，可以穿过
        if kind in ("label", "tag"):
            for p in protect:
                if not (b[2] < p[0] or b[0] > p[2] or b[3] < p[1] or b[1] > p[3]):
                    fatal.append("文字「{0}」压到关键区 {1}，挪位".format(
                        (it.get("text") or "")[:12], p))
            crop = src.crop([max(0, int(b[0])), max(0, int(b[1])),
                             min(W, int(b[2])), min(H, int(b[3]))]).convert("L")
            if crop.width and crop.height:
                lum = sum(crop.get_flattened_data()) / (crop.width * crop.height)
                col = it.get("color", "w")
                if lum > 150 and col == "w" and not it.get("plate"):
                    warn.append("「{0}」底下偏亮（{1:.0f}），白字会糊：挪位或加 plate".format(
                        (it.get("text") or "")[:10], lum))
                if lum < 55 and col == "k":
                    warn.append("「{0}」底下偏暗（{1:.0f}），黑字会糊".format(
                        (it.get("text") or "")[:10], lum))

    n_chars = sum(len(i.get("text", "")) for i in items)
    if len(items) > 14:
        warn.append("条目 {0} 条，超过 14 条，砍到 14 以内".format(len(items)))

    print("画布 {0}x{1}，条目 {2} 个，汉字 {3} 个".format(W, H, len(items), n_chars))
    print("越界像素：{0}".format(outside))
    for w in warn:
        print("提醒：" + w)
    for f in fatal:
        print("拦截：" + f)

    if a.dry:
        sys.exit(1 if (fatal or outside) else 0)

    if (fatal or outside) and not a.force:
        for f in fatal:
            print("拦截：不出图")
        print("共 {0} 处问题，改完再来；确要保留加 --force".format(len(fatal) + (1 if outside else 0)))
        sys.exit(1)

    out = a.out or os.path.join(os.path.dirname(a.image),
                               os.path.splitext(os.path.basename(a.image))[0] + "-annotated.png")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    base.convert("RGB").save(out, quality=95)
    print("已写出：" + out)


if __name__ == "__main__":
    main()
