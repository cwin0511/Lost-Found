import logging
import sys
import time

import numpy as np
import pytest
from PIL import Image

from app.worker import preprocess, recon, segment


def test_colmap_gpu_support_detection_is_conservative():
    assert recon._colmap_build_supports_gpu("COLMAP 4.2 without GPU support") is False
    assert recon._colmap_build_supports_gpu("COLMAP 4.2 with GPU support") is True
    assert recon._colmap_build_supports_gpu("COLMAP version unknown") is False


def test_colmap_gpu_auto_requires_cuda_build_and_nvidia_device(monkeypatch):
    monkeypatch.setattr(recon, "_colmap_has_gpu_support", lambda _: False)
    monkeypatch.setattr(recon, "_nvidia_gpu_available", lambda: True)
    assert recon._resolve_colmap_gpu("colmap", "auto") is False

    monkeypatch.setattr(recon, "_colmap_has_gpu_support", lambda _: True)
    monkeypatch.setattr(recon, "_nvidia_gpu_available", lambda: False)
    assert recon._resolve_colmap_gpu("colmap", "auto") is False

    monkeypatch.setattr(recon, "_nvidia_gpu_available", lambda: True)
    assert recon._resolve_colmap_gpu("colmap", "auto") is True


def test_colmap_gpu_on_rejects_cpu_only_binary(monkeypatch):
    monkeypatch.setattr(recon, "_colmap_has_gpu_support", lambda _: False)
    with pytest.raises(RuntimeError, match="built with GPU support"):
        recon._resolve_colmap_gpu("colmap", "on")


def test_image_backend_status_reports_session_provider_order(monkeypatch):
    class FakeSession:
        class InnerSession:
            @staticmethod
            def get_providers():
                return ["DmlExecutionProvider", "CPUExecutionProvider"]

        inner_session = InnerSession()

    monkeypatch.setattr(segment, "_SESSION_CACHE", {"test-model": FakeSession()})
    monkeypatch.setattr(segment, "_OCR_PROVIDER", "DmlExecutionProvider")

    status = segment.get_image_backend_status()

    assert status["rembg_session_providers"]["test-model"] == [
        "DmlExecutionProvider",
        "CPUExecutionProvider",
    ]
    assert status["ocr_provider_requested"] == "DmlExecutionProvider"


def test_opencl_operations_are_attributed_to_the_current_reconstruction(monkeypatch):
    image = np.zeros((512, 512), dtype=np.uint8)
    monkeypatch.setattr(segment, "_OPENCL_READY", True)
    monkeypatch.setattr(segment, "_OPENCL_FALLBACK_WARNED", set())
    monkeypatch.setattr(segment, "get_opencl_status", lambda: "test-opencl")
    monkeypatch.setattr(
        segment.cv2,
        "GaussianBlur",
        lambda *_args, **_kwargs: image,
    )
    first_reconstruction_operations: set[str] = set()
    second_reconstruction_operations: set[str] = set()

    segment._gaussian_blur(
        image,
        (51, 51),
        sigma_x=18.0,
        opencl_operations_used=first_reconstruction_operations,
    )
    first_status = segment.get_image_backend_status(first_reconstruction_operations)
    second_status = segment.get_image_backend_status(second_reconstruction_operations)

    assert first_status["opencv_umat_operations"] == ["GaussianBlur"]
    assert second_status["opencv_umat_operations"] == []


def test_external_command_logs_elapsed_time(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="app.worker.recon")

    recon._run_cmd([sys.executable, "-c", "pass"], tmp_path)

    assert "External stage timing" in caplog.text
    assert "elapsed_ms=" in caplog.text


def test_photo_fallback_includes_timing_and_backend_metrics(tmp_path, monkeypatch):
    monkeypatch.setattr(recon, "generate_photo_spin_preview", lambda *args: None)
    timings = {"frame_preprocessing_ms": 12.5}

    result = recon._fallback_photo_mode(
        [],
        tmp_path,
        {},
        None,
        time.perf_counter(),
        0,
        0,
        0,
        "test fallback",
        stage_timings_ms=timings,
    )

    assert result.metrics_json["stage_timings_ms"]["frame_preprocessing_ms"] == 12.5
    assert "photo_spin_render_ms" in result.metrics_json["stage_timings_ms"]
    assert "compute_backends" in result.metrics_json
    assert result.status == "needs_retake"
    assert result.render_mode == "photo"

    approved = recon._fallback_photo_mode(
        [],
        tmp_path,
        {},
        None,
        time.perf_counter(),
        0,
        0,
        0,
        "explicit photo publication",
        approved_photo_only=True,
    )
    assert approved.status == "available"
    assert approved.render_mode == "photo"


def test_frame_preprocessing_logs_decode_and_output_timings(tmp_path, caplog):
    source = tmp_path / "source"
    source.mkdir()
    rng = np.random.default_rng(42)
    images = []
    for index in range(3):
        path = source / f"A_{index:04d}.jpg"
        image = rng.integers(30, 220, (240, 320, 3), dtype=np.uint8)
        Image.fromarray(image).save(path)
        images.append(path)

    caplog.set_level(logging.INFO, logger="app.worker.preprocess")
    preprocess.normalize_and_select_frames(images, tmp_path / "output")

    assert "Frame preprocessing timing" in caplog.text
    assert "decode_score_ms=" in caplog.text
    assert "output_ms=" in caplog.text


def test_large_gaussian_blur_matches_cpu_result(monkeypatch):
    image = np.arange(1024 * 1024, dtype=np.uint8).reshape((1024, 1024))
    expected = segment.cv2.GaussianBlur(image, (51, 51), sigmaX=18.0)

    monkeypatch.setattr(segment, "_OPENCL_READY", True)
    actual = segment._gaussian_blur(
        image,
        (51, 51),
        sigma_x=18.0,
    )

    np.testing.assert_allclose(actual, expected, atol=1)


def test_sobel_magnitude_matches_cpu_result_for_large_images(monkeypatch):
    rows, cols = np.indices((1024, 1024))
    rgb = np.stack(
        ((rows % 256), (cols % 256), ((rows + cols) % 256)),
        axis=2,
    ).astype(np.uint8)
    gray = segment.cv2.cvtColor(rgb, segment.cv2.COLOR_RGB2GRAY)
    grad_x = segment.cv2.Sobel(gray, segment.cv2.CV_32F, 1, 0, ksize=3)
    grad_y = segment.cv2.Sobel(gray, segment.cv2.CV_32F, 0, 1, ksize=3)
    expected = segment.cv2.magnitude(grad_x, grad_y)

    monkeypatch.setattr(segment, "_OPENCL_READY", True)
    actual = segment._sobel_magnitude(rgb)

    np.testing.assert_allclose(actual, expected, rtol=1e-5, atol=1e-2)
