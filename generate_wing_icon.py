from pathlib import Path
import math

from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageFont


ROOT = Path(__file__).resolve().parent
SIZE = 1024
SCALE = 3
BACKGROUND = "#060d18"
CYAN = "#00f0ff"
TEAL = "#0088aa"
WHITE_CYAN = "#e0ffff"


def font_path() -> str:
    candidates = (
        Path("C:/Windows/Fonts/bahnschrift.ttf"),
        Path("C:/Windows/Fonts/segoeuib.ttf"),
        Path("C:/Windows/Fonts/arialbd.ttf"),
        Path("C:/Windows/Fonts/consolab.ttf"),
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    raise FileNotFoundError("Install a bold Windows font to render the WING launcher artwork.")


def render_icon() -> Image.Image:
    canvas_size = SIZE * SCALE
    center = canvas_size // 2
    image = Image.new("RGBA", (canvas_size, canvas_size), BACKGROUND)
    glow = Image.new("RGBA", image.size, (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow)
    draw = ImageDraw.Draw(image)

    draw.ellipse(
        (26 * SCALE, 26 * SCALE, 998 * SCALE, 998 * SCALE),
        fill="#071421",
        outline=TEAL,
        width=3 * SCALE,
    )
    rings = ((462, CYAN, 8), (414, TEAL, 6), (346, CYAN, 5), (278, TEAL, 5))
    for radius, color, width in rings:
        bounds = (
            center - radius * SCALE,
            center - radius * SCALE,
            center + radius * SCALE,
            center + radius * SCALE,
        )
        glow_draw.ellipse(bounds, outline=(*ImageColor.getrgb(color), 175), width=width * SCALE * 3)
    image = Image.alpha_composite(image, glow.filter(ImageFilter.GaussianBlur(24 * SCALE)))
    draw = ImageDraw.Draw(image)

    for radius, color, width in rings:
        bounds = (
            center - radius * SCALE,
            center - radius * SCALE,
            center + radius * SCALE,
            center + radius * SCALE,
        )
        draw.ellipse(bounds, outline=color, width=width * SCALE)

    for tick in range(72):
        angle = tick * 5
        is_major = tick % 6 == 0
        inner = 431 if is_major else 440
        outer = 457
        start = point(center, inner * SCALE, angle)
        end = point(center, outer * SCALE, angle)
        draw.line((start, end), fill=CYAN if is_major else TEAL, width=(4 if is_major else 2) * SCALE)

    for angle in (0, 90, 180, 270):
        x, y = point(center, 414 * SCALE, angle)
        node = 8 * SCALE
        draw.ellipse((x - node, y - node, x + node, y + node), fill=WHITE_CYAN)

    inner_bounds = (
        center - 250 * SCALE,
        center - 250 * SCALE,
        center + 250 * SCALE,
        center + 250 * SCALE,
    )
    draw.ellipse(inner_bounds, fill="#071421", outline=TEAL, width=3 * SCALE)

    font = ImageFont.truetype(font_path(), 212 * SCALE)
    text = "WING"
    spacing = 12 * SCALE
    widths = [draw.textlength(letter, font=font) for letter in text]
    text_width = sum(widths) + spacing * (len(text) - 1)
    x = (canvas_size - text_width) / 2
    y = center - 122 * SCALE

    text_glow = Image.new("RGBA", image.size, (0, 0, 0, 0))
    glow_text_draw = ImageDraw.Draw(text_glow)
    cursor = x
    for letter, width in zip(text, widths):
        glow_text_draw.text((cursor, y), letter, font=font, fill=(0, 240, 255, 190))
        cursor += width + spacing
    image = Image.alpha_composite(image, text_glow.filter(ImageFilter.GaussianBlur(18 * SCALE)))

    draw = ImageDraw.Draw(image)
    cursor = x
    for letter, width in zip(text, widths):
        draw.text((cursor, y), letter, font=font, fill=WHITE_CYAN, stroke_width=1 * SCALE, stroke_fill=CYAN)
        cursor += width + spacing
    draw.line(
        (center - 150 * SCALE, center + 125 * SCALE, center + 150 * SCALE, center + 125 * SCALE),
        fill=CYAN,
        width=3 * SCALE,
    )

    return image.resize((SIZE, SIZE), Image.Resampling.LANCZOS)


def point(center: int, radius: int, degrees: float) -> tuple[int, int]:
    radians = math.radians(degrees - 90)
    return (
        round(center + radius * math.cos(radians)),
        round(center + radius * math.sin(radians)),
    )


def save_android_icons(artwork: Image.Image) -> None:
    densities = {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}
    resources = ROOT / "WING_Android" / "app" / "src" / "main" / "res"
    for density, size in densities.items():
        folder = resources / f"mipmap-{density}"
        folder.mkdir(parents=True, exist_ok=True)
        icon = artwork.resize((size, size), Image.Resampling.LANCZOS)
        icon.save(folder / "ic_launcher.png", optimize=True)

        scaled_size = size * 4
        round_icon = artwork.resize((scaled_size, scaled_size), Image.Resampling.LANCZOS)
        mask = Image.new("L", (scaled_size, scaled_size), 0)
        ImageDraw.Draw(mask).ellipse((1, 1, scaled_size - 2, scaled_size - 2), fill=255)
        round_icon.putalpha(mask)
        round_icon.resize((size, size), Image.Resampling.LANCZOS).save(
            folder / "ic_launcher_round.png",
            optimize=True,
        )


def main() -> None:
    artwork = render_icon()
    artwork.save(ROOT / "wing.ico", format="ICO", sizes=[(size, size) for size in (256, 128, 64, 48, 32, 16)])
    save_android_icons(artwork)
    print("Wrote WING reactor artwork to wing.ico and all Android mipmap densities.")


if __name__ == "__main__":
    main()
