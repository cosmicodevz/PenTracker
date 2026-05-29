import os
from PIL import Image, ImageDraw

def create_icon():
    os.makedirs("assets", exist_ok=True)
    img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Dark rounded rectangle base
    draw.rounded_rectangle([0, 0, 255, 255], radius=48, fill="#0a0c12")

    # Draw simple USB plug shape in white lines
    # Connector bar at top
    draw.rectangle([100, 40, 156, 80], outline="white", width=8)
    # Body rectangle
    draw.rectangle([80, 80, 176, 176], outline="white", width=8)
    # Two prongs at bottom
    draw.line([108, 176, 108, 216], fill="white", width=8)
    draw.line([148, 176, 148, 216], fill="white", width=8)

    # Status circle in bottom-right corner (56px diameter)
    draw.ellipse([184, 184, 240, 240], fill="#2ed573")

    # Save as .ico file
    img.save("assets/icon.ico", format="ICO")
    print("Successfully generated assets/icon.ico (256x256)")

if __name__ == "__main__":
    create_icon()
