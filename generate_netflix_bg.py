"""Generate the 1920x1080 cinematic dark Netflix background for Power BI.

Writes next to this script by default (previously it wrote to whatever the
current working directory happened to be), with optional --output/--size.
"""

import argparse
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

# Netflix brand red and dark crimson used for the two radial glows.
GLOW_1_COLOR = np.array([229, 9, 20])    # Netflix Red
GLOW_2_COLOR = np.array([178, 7, 16])    # Dark Crimson
BASE_COLOR = np.array([20, 20, 20])      # Dark gray-black canvas


def generate_background(width=1920, height=1080, output_path=None):
    """Render the radial-glow canvas and save it as PNG. Returns the path."""
    output_path = Path(output_path) if output_path else (
        Path(__file__).resolve().parent / "Netflix_Background.png"
    )

    # Base dark color (RGB: 20, 20, 20 - Netflix dark gray-black)
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    arr[:, :] = BASE_COLOR

    # Create coordinates grid
    y, x = np.ogrid[:height, :width]

    # Glow 1: Vibrant Netflix Red (Center on the left: x=250, y=250)
    glow1_x, glow1_y = 250, 250
    glow1_radius = 550.0
    dist1_sq = (x - glow1_x) ** 2 + (y - glow1_y) ** 2
    # Radial falloff
    intensity1 = np.exp(-dist1_sq / (2 * glow1_radius ** 2))

    # Glow 2: Dark Crimson Red (Center on the right: x=1650, y=800)
    glow2_x, glow2_y = 1650, 800
    glow2_radius = 650.0
    dist2_sq = (x - glow2_x) ** 2 + (y - glow2_y) ** 2
    intensity2 = np.exp(-dist2_sq / (2 * glow2_radius ** 2))

    # Combine glows into the base array
    for i in range(3):
        # Scale and add intensities
        glow_channel = (intensity1 * GLOW_1_COLOR[i] * 0.35) + (
            intensity2 * GLOW_2_COLOR[i] * 0.30
        )
        arr[:, :, i] = np.clip(arr[:, :, i] + glow_channel, 0, 255).astype(np.uint8)

    # Convert to PIL Image
    img = Image.fromarray(arr)

    # Apply a gentle Gaussian blur to smooth out the gradient glows
    img = img.filter(ImageFilter.GaussianBlur(radius=15))

    # Save the generated premium background image
    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(output_path, "PNG")
    print(f"Background image '{output_path}' successfully generated!")
    return output_path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate the Netflix red neon background (1920x1080 PNG)."
    )
    parser.add_argument(
        "--output", type=Path, default=None,
        help="Output PNG path (default: Netflix_Background.png next to this script).",
    )
    parser.add_argument(
        "--width", type=int, default=1920, help="Canvas width in pixels."
    )
    parser.add_argument(
        "--height", type=int, default=1080, help="Canvas height in pixels."
    )
    args = parser.parse_args(argv)
    if args.width <= 0 or args.height <= 0:
        parser.error("--width and --height must be positive integers.")
    generate_background(args.width, args.height, args.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
