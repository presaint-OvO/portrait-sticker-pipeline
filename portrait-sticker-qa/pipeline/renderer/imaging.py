"""Photo preparation, sticker presentation and grid layout from the single-photo workflow."""

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
from scipy import ndimage

HERE = Path(__file__).resolve().parent
ASSETS = HERE / "assets"
SIZE = 768
RESAMPLE = Image.Resampling.LANCZOS


def portrait_crop(photo):
    import cv2

    preview = photo.copy()
    preview.thumbnail((1024, 1024), RESAMPLE)
    if min(preview.size) < 16:
        return None
    # Load from bytes so Windows filenames containing Chinese characters also work.
    model = (ASSETS / "face_detection_yunet_2023mar.onnx").read_bytes()
    detector = cv2.FaceDetectorYN.create("onnx", np.frombuffer(model, dtype=np.uint8),
                                         np.empty(0, dtype=np.uint8), preview.size, 0.76)
    _, faces = detector.detect(cv2.cvtColor(np.asarray(preview), cv2.COLOR_RGB2BGR))
    if faces is None or not len(faces):
        return None
    face = max(faces, key=lambda item: item[2] * item[3])
    x, y, w, h = map(float, face[:4])
    sx, sy = photo.width / preview.width, photo.height / preview.height
    # Include headwear above the face and enough chest to see the clothes.
    side = max(2.5 * w * sx, 2.65 * h * sy)
    width = min(photo.width, round(side))
    height = min(photo.height, round(side))
    left = max(0, min(photo.width - width, round((x + w / 2) * sx - width / 2)))
    top = max(0, min(photo.height - height, round((y - 0.60 * h) * sy)))
    return (left, top, left + width, top + height)


def prepare_photo(path, padding, crop):
    with Image.open(path) as source:
        rgba = ImageOps.exif_transpose(source).convert("RGBA")
    bounds = rgba.getchannel("A").getbbox()
    if bounds is None:
        raise ValueError("输入图完全透明。")
    if padding is not None:
        rgba = rgba.crop(bounds)
    photo = Image.new("RGBA", rgba.size, "white")
    photo.alpha_composite(rgba)
    photo = photo.convert("RGB")
    if padding is not None:
        photo = ImageOps.expand(photo, padding, "white")
    if crop:
        method = "explicit"
        left, top, right, bottom = crop
        if not (0 <= left < right <= photo.width and 0 <= top < bottom <= photo.height):
            raise ValueError(f"裁框 {crop} 超出照片范围 {photo.size} 或为空。")
    else:
        crop = portrait_crop(photo)
        method = "face" if crop else "whole_image"
        if crop is None and padding is None and bounds != (0, 0, *photo.size):
            crop, method = bounds, "alpha_bounds"
    reference = photo.crop(crop) if crop else photo
    reference = ImageOps.pad(reference, (SIZE, SIZE), method=RESAMPLE, color="white")
    return photo, reference, {"method": method, "box": crop or (0, 0, *photo.size)}


def present(raw, cutout, destination, shadow_settings, keep_symbols):
    with Image.open(raw) as source, Image.open(cutout) as cut:
        rgb = np.asarray(source.convert("RGB"), dtype=float)
        alpha = np.clip((np.asarray(cut.getchannel("A"), dtype=float) - 4) / 242, 0, 1)
    if keep_symbols:
        # BiRefNet may skip ink or tears detached from the sticker silhouette.
        labels, _ = ndimage.label((rgb.min(axis=2) < 174) & (alpha < 0.1))
        for label, box in enumerate(ndimage.find_objects(labels), 1):
            if box is None:
                continue
            height, width = (axis.stop - axis.start for axis in box)
            component = labels[box] == label
            if 3 <= width <= 120 and 3 <= height <= 150 and component.sum() >= 12:
                alpha[box] = np.maximum(alpha[box], component)
    mask = Image.fromarray(np.uint8(np.round(alpha * 255)))
    offset = Image.new("L", mask.size)
    offset.paste(mask, tuple(shadow_settings["offset_xy"]))
    shadow = offset.filter(ImageFilter.GaussianBlur(shadow_settings["sigma_px"]))
    background = 255 * (1 - shadow_settings["opacity"] * np.asarray(shadow, dtype=float) / 255)
    composite = rgb * alpha[..., None] + background[..., None] * (1 - alpha[..., None])
    Image.fromarray(np.uint8(np.clip(composite + 0.5, 0, 255))).save(destination)


def make_sheet(folder, emotions, font, *, input_label="输入照片"):
    cell, caption, gap, margin = 512, 50, 6, 8
    width = 2 * margin + 4 * cell + 3 * gap
    height = width + 4 * caption
    sheet = Image.new("RGB", (width, height), "#e8e8e8")
    draw = ImageDraw.Draw(sheet)
    tiles = [("input", input_label)] + [(name, item["label"]) for name, item in emotions.items()]
    for index, (name, label) in enumerate(tiles):
        x = margin + index % 4 * (cell + gap)
        y = margin + index // 4 * (cell + caption + gap)
        draw.rectangle((x, y, x + cell - 1, y + cell + caption - 1), fill="white")
        with Image.open(folder / f"{name}.png") as tile:
            tile = tile.convert("RGB")
            tile.thumbnail((cell, cell), RESAMPLE)
            sheet.paste(tile, (x + (cell - tile.width) // 2, y + (cell - tile.height) // 2))
        draw.text((x + cell // 2, y + cell + caption // 2), label, font=font,
                  fill="#242424", anchor="mm")
    destination = folder / f"{folder.name}_4x4.png"
    sheet.save(destination)
    return destination


