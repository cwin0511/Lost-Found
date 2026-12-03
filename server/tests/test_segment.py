from PIL import Image, ImageOps

from app.worker import segment


def test_segment_image_applies_exif_orientation_to_image_and_mask(
    tmp_path,
    monkeypatch,
):
    image_path = tmp_path / "rotated.jpg"
    image = Image.new("RGB", (32, 24), color=(20, 40, 60))
    exif = image.getexif()
    exif[274] = 6
    image.save(image_path, exif=exif)

    monkeypatch.setattr(segment, "get_rembg_session", lambda _: object())

    def remove_with_orientation(image, session):
        return ImageOps.exif_transpose(image).convert("RGBA")

    monkeypatch.setattr("rembg.remove", remove_with_orientation)

    rgb, mask = segment.segment_image(image_path)

    assert rgb.shape[:2] == mask.shape
    assert mask.shape == (32, 24)
