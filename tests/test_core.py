from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
import pytest

import video_shot_capture.paths as paths_module
import video_shot_capture.video_io as video_io_module
from video_shot_capture import __version__, detector
from video_shot_capture.detector import (
    _probe_duration,
    detect_cuts_from_frames,
    detect_segments,
    ffmpeg_cut_times,
    merge_cuts,
)
from video_shot_capture.exporter import (
    collect_videos_from_folder,
    export_frames,
    safe_filename_component,
    unique_output_path,
)
from video_shot_capture.models import CandidateFrame, DetectionSettings, DetectionStrategy, Segment
from video_shot_capture.paths import TOOL_ID, data_dir, output_dir, state_dir
from video_shot_capture.presets import (
    delete_preset,
    load_presets,
    load_settings,
    presets_path,
    save_preset,
    save_settings,
    settings_path,
)
from video_shot_capture.sampler import (
    extract_frame,
    extract_frames_stream,
    find_first_timestamp,
    first_frame_is_acceptable,
    sample_candidates,
)
from video_shot_capture.video_io import TimedVideoReader, path_needs_temp_copy
from videoclean_tool_auth.licensing import (
    authorization_required,
    current_machine_code,
    current_machine_codes,
    license_allows_tool,
    normalize_machine_code,
    strict_features_enabled,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _read_image_unicode_safe(path: Path):
    """Windows 上 OpenCV imread 不支持非 ASCII 路径，改用 np.fromfile + imdecode。"""
    if os.name == "nt":
        return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    return cv2.imread(str(path))


def test_detect_histogram_cut() -> None:
    black = np.zeros((48, 64, 3), dtype=np.uint8)
    white = np.full((48, 64, 3), 255, dtype=np.uint8)
    frames = [black] * 5 + [white] * 5

    cuts = detect_cuts_from_frames(frames, "histogram", threshold=0.10)

    assert cuts == [5]


def test_detect_edge_cut() -> None:
    flat = np.zeros((48, 64, 3), dtype=np.uint8)
    noisy = np.random.default_rng(7).integers(0, 256, size=(48, 64, 3), dtype=np.uint8)
    frames = [flat] * 4 + [noisy] * 4

    cuts = detect_cuts_from_frames(frames, "edge", threshold=5.0)

    assert cuts == [4]


def test_merge_cuts_short_segment_merged() -> None:
    segments = merge_cuts([1.0, 1.6], duration=4.0, min_segment_seconds=1.0)

    assert len(segments) == 2
    assert segments[0].start == 0.0
    assert segments[0].end == 1.6
    assert segments[1].start == 1.6
    assert segments[1].end == 4.0


def test_candidate_sampling_includes_first_and_steps() -> None:
    segment = Segment(index=0, start=0.5, end=5.0)

    candidates = sample_candidates(segment, first_timestamp=0.5, interval=2.0)

    timestamps = [candidate.timestamp for candidate in candidates]
    assert timestamps == [0.5, 2.5, 4.5]
    assert candidates[0].is_first


def test_candidate_sampling_long_interval_only_first() -> None:
    segment = Segment(index=0, start=0.0, end=1.0)

    candidates = sample_candidates(segment, first_timestamp=0.0, interval=2.0)

    assert [candidate.timestamp for candidate in candidates] == [0.0]
    assert candidates[0].is_first


def test_candidate_sampling_all_frames() -> None:
    segment = Segment(index=0, start=0.0, end=1.0)

    candidates = sample_candidates(
        segment,
        first_timestamp=0.0,
        interval=0.5,
        all_frames=True,
        fps=10.0,
    )

    assert [candidate.timestamp for candidate in candidates] == [
        round(index / 10.0, 3) for index in range(10)
    ]
    assert candidates[0].is_first


def test_first_frame_filter_skips_black_and_bright() -> None:
    settings = DetectionSettings(
        first_frame_filter=True,
        black_threshold=30.0,
        bright_threshold=245.0,
        blur_threshold=1.0,
    )
    black = np.zeros((32, 32, 3), dtype=np.uint8)
    white = np.full((32, 32, 3), 255, dtype=np.uint8)
    flat = np.full((32, 32, 3), 128, dtype=np.uint8)
    textured = np.random.default_rng(7).integers(0, 256, size=(32, 32, 3), dtype=np.uint8)

    assert not first_frame_is_acceptable(black, settings)
    assert not first_frame_is_acceptable(white, settings)
    assert not first_frame_is_acceptable(flat, settings)
    assert first_frame_is_acceptable(textured, settings)


def test_first_frame_filter_boundary_values() -> None:
    settings = DetectionSettings(
        first_frame_filter=True,
        black_threshold=0.0,
        bright_threshold=255.0,
        blur_threshold=0.0,
    )
    black = np.zeros((32, 32, 3), dtype=np.uint8)
    white = np.full((32, 32, 3), 255, dtype=np.uint8)

    # 边界值应包含在合格范围内（>= 黑场阈值、<= 过亮阈值、>= 模糊阈值）
    assert first_frame_is_acceptable(black, settings)
    assert first_frame_is_acceptable(white, settings)


def test_collect_videos_recurses_one_level(tmp_path: Path) -> None:
    root_video = tmp_path / "a.mp4"
    child_dir = tmp_path / "child"
    grandchild_dir = child_dir / "grandchild"
    child_dir.mkdir()
    grandchild_dir.mkdir()
    child_video = child_dir / "b.mkv"
    deep_video = grandchild_dir / "c.mp4"
    text_file = tmp_path / "note.txt"
    for path in (root_video, child_video, deep_video):
        path.write_bytes(b"x")
    text_file.write_text("skip", encoding="utf-8")

    paths = collect_videos_from_folder(tmp_path)

    assert root_video in paths
    assert child_video in paths
    assert deep_video not in paths
    assert text_file not in paths


def test_collect_videos_skips_hidden_files(tmp_path: Path) -> None:
    hidden = tmp_path / ".hidden.mp4"
    visible = tmp_path / "visible.mp4"
    hidden.write_bytes(b"x")
    visible.write_bytes(b"x")

    paths = collect_videos_from_folder(tmp_path)

    assert visible in paths
    assert hidden not in paths


def test_safe_filename_and_unique_output(tmp_path: Path) -> None:
    assert safe_filename_component("a/b:c.mp4") == "a_b_c.mp4"
    path = tmp_path / "frame.jpg"
    path.write_bytes(b"x")

    assert unique_output_path(path).name == "frame_2.jpg"


def test_combined_uses_per_strategy_thresholds(tmp_path: Path) -> None:
    video_path = tmp_path / "subtle.avi"
    rng = np.random.default_rng(2)
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 90))
    base = np.full((90, 160, 3), 128, dtype=np.uint8)
    for _ in range(30):
        noise = rng.integers(-4, 5, (90, 160, 3)).astype(np.int16)
        frame = np.clip(base.astype(np.int16) + noise, 0, 255).astype(np.uint8)
        writer.write(frame)
    writer.release()

    combined = detect_segments(video_path, DetectionStrategy.COMBINED.value, "low", 0.05)
    edge = detect_segments(video_path, DetectionStrategy.EDGE.value, "low", 0.05)

    assert len(edge) == 1
    assert len(combined) == 1


def test_detect_segment_timestamps_near_expected(tmp_path: Path) -> None:
    video_path = tmp_path / "timing.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 90))
    for _ in range(30):
        writer.write(np.full((90, 160, 3), 255, dtype=np.uint8))
    for _ in range(30):
        writer.write(np.zeros((90, 160, 3), dtype=np.uint8))
    writer.release()

    segments = detect_segments(video_path, DetectionStrategy.HISTOGRAM.value, "low", 0.5)

    assert len(segments) == 2
    assert abs(segments[0].end - 3.0) <= 0.5
    assert abs(segments[1].start - 3.0) <= 0.5
    assert abs(segments[1].start - segments[0].end) <= 0.01


def test_combined_covers_single_strategies(tmp_path: Path) -> None:
    video_path = tmp_path / "union.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 90))
    for _ in range(30):
        writer.write(np.full((90, 160, 3), 255, dtype=np.uint8))
    for _ in range(30):
        writer.write(np.zeros((90, 160, 3), dtype=np.uint8))
    writer.release()

    histogram = detect_segments(video_path, DetectionStrategy.HISTOGRAM.value, "low", 0.5)
    edge = detect_segments(video_path, DetectionStrategy.EDGE.value, "low", 0.5)
    combined = detect_segments(video_path, DetectionStrategy.COMBINED.value, "low", 0.5)

    assert len(histogram) >= 2
    assert len(edge) >= 2
    assert len(combined) >= max(len(histogram), len(edge))


def test_sensitivity_changes_segment_count(tmp_path: Path) -> None:
    video_path = tmp_path / "sensitivity.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 90))
    for level in range(100, 201, 20):
        for _ in range(10):
            writer.write(np.full((90, 160, 3), level, dtype=np.uint8))
    writer.release()

    low = detect_segments(video_path, DetectionStrategy.EDGE.value, "low", 0.5)
    high = detect_segments(video_path, DetectionStrategy.EDGE.value, "high", 0.5)

    assert len(low) >= 5
    assert len(high) < len(low)


def test_all_black_video_single_segment(tmp_path: Path) -> None:
    video_path = tmp_path / "black-all.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 90))
    for _ in range(60):
        writer.write(np.zeros((90, 160, 3), dtype=np.uint8))
    writer.release()

    segments = detect_segments(video_path, DetectionStrategy.HISTOGRAM.value, "low", 0.5)

    assert len(segments) == 1
    assert abs(segments[0].end - 6.0) <= 0.5


def test_short_video_detects(tmp_path: Path) -> None:
    video_path = tmp_path / "short.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 90))
    for _ in range(5):
        writer.write(np.full((90, 160, 3), 128, dtype=np.uint8))
    writer.release()

    segments = detect_segments(video_path, DetectionStrategy.HISTOGRAM.value, "low", 0.5)

    assert len(segments) >= 1
    assert segments[0].end > 0


def test_png_export_decodable_and_sized(tmp_path: Path) -> None:
    height, width = 90, 160
    video_path = tmp_path / "sized-png.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (width, height))
    for _ in range(10):
        writer.write(np.full((height, width, 3), 128, dtype=np.uint8))
    writer.release()
    segments = [Segment(index=0, start=0.0, end=1.0, first_timestamp=0.0)]
    output_dir_path = tmp_path / "out"

    ok, failed = export_frames(
        video_path,
        segments,
        DetectionSettings(export_format="png"),
        output_dir_path,
        {0},
        set(),
    )

    assert ok == 1
    assert failed == 0
    for image_path in output_dir_path.rglob("*.png"):
        image = _read_image_unicode_safe(image_path)
        assert image is not None
        assert image.shape[:2] == (height, width)


def test_preset_from_dict_ignores_bad_types() -> None:
    settings = DetectionSettings.from_dict(
        {
            "strategy": "not-a-strategy",
            "sensitivity": "ultra",
            "min_segment_seconds": "oops",
            "candidate_interval": -1,
            "first_frame_filter": "maybe",
            "black_threshold": 9999,
            "export_format": "bmp",
        }
    )

    assert settings.strategy == DetectionStrategy.SCENEDETECT.value
    assert settings.sensitivity == "medium"
    assert settings.min_segment_seconds == 0.5
    assert settings.candidate_interval == 0.5
    assert settings.candidate_all_frames is True
    assert settings.first_frame_filter is False
    assert settings.black_threshold == 255.0
    assert settings.export_format == "jpg"


def test_preset_export_format_jpeg_normalized() -> None:
    settings = DetectionSettings.from_dict({"export_format": "jpeg"})

    assert settings.export_format == "jpg"


def test_probe_duration_falls_back_to_ffmpeg(tmp_path: Path) -> None:
    video_path = tmp_path / "unreadable.avi"
    video_path.write_bytes(b"not a video")
    fake_ffmpeg = tmp_path / "ffmpeg.exe"
    fake_ffmpeg.write_bytes(b"#!/bin/sh\n")

    completed = mock.Mock()
    completed.stderr = "  Duration: 00:01:30.50, start: 0.000000, bitrate: 0 kb/s"
    with mock.patch.object(detector, "video_capture", side_effect=RuntimeError("无法打开视频")), mock.patch.object(
        detector.subprocess, "run", return_value=completed
    ):
        duration = _probe_duration(video_path, ffmpeg=fake_ffmpeg)

    assert duration == pytest.approx(90.5)


def test_ffmpeg_cancel_raises_interrupted(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not available")
    video_path = tmp_path / "cancel.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 90))
    for _ in range(30):
        writer.write(np.full((90, 160, 3), 128, dtype=np.uint8))
    writer.release()

    with pytest.raises(InterruptedError):
        ffmpeg_cut_times(video_path, Path(ffmpeg), 0.3, cancel=lambda: True)


def test_path_needs_temp_copy_is_platform_aware() -> None:
    expected = os.name == "nt"
    assert path_needs_temp_copy(Path("中文路径.mp4")) is expected


def test_merge_cuts_filters_invalid_boundaries() -> None:
    segments = merge_cuts([-1.0, 0.0, 1.0, 2.0, 99.0], duration=4.0, min_segment_seconds=0.5)

    assert [segment.start for segment in segments] == [0.0, 1.0, 2.0]
    assert [segment.end for segment in segments] == [1.0, 2.0, 4.0]


def test_safe_filename_reserved_and_long_names() -> None:
    assert safe_filename_component("CON.mp4") == "CON_file.mp4"
    assert safe_filename_component("a" * 200) == "a" * 64


def test_extract_frame_accepts_unsupported_pos_msec(tmp_path: Path, monkeypatch) -> None:
    video_path = tmp_path / "unreadable.avi"
    video_path.write_bytes(b"x")

    class FakeCap:
        def get(self, prop: int) -> float:
            return 0.0

        def set(self, *args) -> bool:
            return True

        def release(self) -> None:
            return None

    class FakeReader:
        def __init__(self, *args, **kwargs) -> None:
            return None

        @classmethod
        def open(cls, *args, **kwargs) -> FakeReader:
            return cls()

        def __enter__(self) -> FakeReader:
            return self

        def __exit__(self, *_exc_info) -> None:
            return None

        @property
        def cap(self) -> FakeCap:
            return FakeCap()

        def read(self):
            return True, np.zeros((16, 16, 3), dtype=np.uint8)

    monkeypatch.setattr(
        "video_shot_capture.sampler.TimedVideoReader",
        FakeReader,
    )

    assert extract_frame(video_path, 1.0) is not None


def test_timed_reader_queue_is_bounded() -> None:
    class FakeCap:
        def __init__(self) -> None:
            self._n = 0

        def read(self):
            if self._n < 200:
                self._n += 1
                return True, np.zeros((4, 4, 3), dtype=np.uint8)
            return False, None

        def get(self, prop: int) -> float:
            return 0.0

        def set(self, *args) -> bool:
            return True

        def release(self) -> None:
            return None

    reader = TimedVideoReader(FakeCap(), None, timeout_sec=5)
    try:
        reader.read()
        time.sleep(0.05)
        reader.read()
        assert reader._queue.qsize() <= 4
    finally:
        reader.close()


def test_extract_frame_rejects_consistently_bad_seek(tmp_path: Path, monkeypatch) -> None:
    video_path = tmp_path / "bad-seek.avi"
    video_path.write_bytes(b"x")

    class FakeCap:
        def get(self, prop: int) -> float:
            return 60000.0

        def set(self, *args) -> bool:
            return True

        def release(self) -> None:
            return None

    class FakeReader:
        @classmethod
        def open(cls, *args, **kwargs) -> FakeReader:
            return cls()

        def __enter__(self) -> FakeReader:
            return self

        def __exit__(self, *_exc_info) -> None:
            return None

        @property
        def cap(self) -> FakeCap:
            return FakeCap()

        def read(self):
            return True, np.zeros((16, 16, 3), dtype=np.uint8)

    monkeypatch.setattr("video_shot_capture.sampler.TimedVideoReader", FakeReader)

    assert extract_frame(video_path, 1.0) is None


def test_find_first_timeout_propagates(tmp_path: Path, monkeypatch) -> None:
    video_path = tmp_path / "hang.avi"
    video_path.write_bytes(b"x")

    class FakeReader:
        fps = 25.0

        @classmethod
        def open(cls, *args, **kwargs) -> FakeReader:
            return cls()

        def __enter__(self) -> FakeReader:
            return self

        def __exit__(self, *_exc_info) -> None:
            return None

        def read(self):
            raise RuntimeError("视频读取超过 30 秒无数据，可能为网络盘、损坏文件或解码器卡死")

    monkeypatch.setattr("video_shot_capture.sampler.TimedVideoReader", FakeReader)
    settings = DetectionSettings(first_frame_filter=True)

    with pytest.raises(RuntimeError):
        find_first_timestamp(video_path, 0.0, 1.0, settings)


def test_extract_stream_stops_after_timeout(monkeypatch) -> None:
    calls = {"reads": 0, "sets": 0}

    class FakeCap:
        def set(self, *args) -> bool:
            calls["sets"] += 1
            return True

        def get(self, prop: int) -> float:
            return 1000.0

        def release(self) -> None:
            return None

    monkeypatch.setattr(
        "video_shot_capture.sampler.open_video_capture",
        lambda _path: (FakeCap(), None),
    )

    def fake_read(cap, timeout_sec: float):
        calls["reads"] += 1
        if calls["reads"] == 2:
            raise RuntimeError("视频读取超时")
        return True, np.zeros((4, 4, 3), dtype=np.uint8)

    monkeypatch.setattr("video_shot_capture.sampler._read_one_timeout", fake_read)

    frames = list(extract_frames_stream(Path("sample.mp4"), [1.0, 2.0, 3.0]))

    assert calls["reads"] == 2
    assert calls["sets"] == 2
    assert len(frames) == 1


def test_extract_stream_honors_cancel(monkeypatch) -> None:
    reads = [0]

    class FakeCap:
        def set(self, *args) -> bool:
            return True

        def get(self, prop: int) -> float:
            return 1000.0

        def release(self) -> None:
            return None

    monkeypatch.setattr(
        "video_shot_capture.sampler.open_video_capture",
        lambda _path: (FakeCap(), None),
    )

    def fake_read(cap, timeout_sec: float):
        reads[0] += 1
        return True, np.zeros((4, 4, 3), dtype=np.uint8)

    monkeypatch.setattr("video_shot_capture.sampler._read_one_timeout", fake_read)

    frames = list(
        extract_frames_stream(
            Path("sample.mp4"),
            [1.0, 2.0, 3.0],
            cancel=lambda: reads[0] > 0,
        )
    )

    assert reads[0] == 1
    assert len(frames) == 1


def test_extract_stream_validates_seek(monkeypatch) -> None:
    class FakeCap:
        def set(self, *args) -> bool:
            return True

        def get(self, prop: int) -> float:
            return 60000.0

        def release(self) -> None:
            return None

    monkeypatch.setattr(
        "video_shot_capture.sampler.open_video_capture",
        lambda _path: (FakeCap(), None),
    )
    monkeypatch.setattr(
        "video_shot_capture.sampler._read_one_timeout",
        lambda cap, timeout_sec: (True, np.zeros((4, 4, 3), dtype=np.uint8)),
    )

    frames = list(extract_frames_stream(Path("sample.mp4"), [1.0, 2.0]))

    assert frames == [None, None]


def test_export_cancel_does_not_count_remaining_as_failed(tmp_path: Path, monkeypatch) -> None:
    reads = [0]

    class FakeCap:
        def set(self, *args) -> bool:
            return True

        def get(self, prop: int) -> float:
            return 1000.0

        def release(self) -> None:
            return None

    monkeypatch.setattr(
        "video_shot_capture.sampler.open_video_capture",
        lambda _path: (FakeCap(), None),
    )

    def fake_read(cap, timeout_sec: float):
        reads[0] += 1
        return True, np.zeros((8, 8, 3), dtype=np.uint8)

    monkeypatch.setattr("video_shot_capture.sampler._read_one_timeout", fake_read)
    source = tmp_path / "sample.mp4"
    segments = [
        Segment(index=0, start=0.0, end=1.0, first_timestamp=0.0),
        Segment(index=1, start=1.0, end=2.0, first_timestamp=1.0),
        Segment(index=2, start=2.0, end=3.0, first_timestamp=2.0),
    ]

    ok, failed = export_frames(
        source,
        segments,
        DetectionSettings(),
        tmp_path / "out",
        {0, 1, 2},
        set(),
        cancel=lambda: reads[0] > 0,
    )

    assert ok == 1
    assert failed == 0


def test_export_stop_iteration_on_cancel_not_failed(tmp_path: Path, monkeypatch) -> None:
    reads = [0]
    cancel_calls = [0]

    class FakeCap:
        def set(self, *args) -> bool:
            return True

        def get(self, prop: int) -> float:
            return 1000.0

        def release(self) -> None:
            return None

    monkeypatch.setattr(
        "video_shot_capture.sampler.open_video_capture",
        lambda _path: (FakeCap(), None),
    )

    def fake_read(cap, timeout_sec: float):
        reads[0] += 1
        return True, np.zeros((8, 8, 3), dtype=np.uint8)

    monkeypatch.setattr("video_shot_capture.sampler._read_one_timeout", fake_read)
    source = tmp_path / "sample.mp4"
    segments = [
        Segment(index=0, start=0.0, end=1.0, first_timestamp=0.0),
        Segment(index=1, start=1.0, end=2.0, first_timestamp=1.0),
        Segment(index=2, start=2.0, end=3.0, first_timestamp=2.0),
    ]

    def cancel() -> bool:
        cancel_calls[0] += 1
        # 第 4 次调用时（导出循环已放行、生成器内部检查时）才取消
        return cancel_calls[0] >= 4

    ok, failed = export_frames(
        source,
        segments,
        DetectionSettings(),
        tmp_path / "out",
        {0, 1, 2},
        set(),
        cancel=cancel,
    )

    assert ok == 1
    assert failed == 0
    assert reads[0] == 1


def test_self_check_reports_full_access_license_policy(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("VIDEO_SHOT_CAPTURE_AUTH_STRICT_FEATURES", raising=False)
    monkeypatch.delenv("VIDEOCLEAN_TOOL_AUTH_STRICT_FEATURES", raising=False)
    monkeypatch.setattr("video_shot_capture.paths.state_dir", lambda: tmp_path / "state")

    from video_shot_capture.app import run_self_check

    result = tmp_path / "result.json"
    code = run_self_check(["--result-json", str(result)])

    assert code == 0
    payload = json.loads(result.read_text(encoding="utf-8"))
    assert payload["license_policy"] == "full_access"
    assert payload["strict_features_enabled"] is False
    assert payload["authorization_required"] is False


def test_preset_save_load_delete(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("video_shot_capture.presets.state_dir", lambda: tmp_path / "state")
    settings = DetectionSettings(strategy="edge", sensitivity="high", sensitivity_value=36.0)

    save_preset("测试预设", settings)
    presets = load_presets()
    assert "测试预设" in presets
    assert presets["测试预设"].sensitivity_value == pytest.approx(36.0)

    delete_preset("测试预设")
    assert "测试预设" not in load_presets()


def test_preset_duplicate_overwrites(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("video_shot_capture.presets.state_dir", lambda: tmp_path / "state")
    first = DetectionSettings(strategy="histogram", sensitivity="low")
    second = DetectionSettings(strategy="edge", sensitivity="high", sensitivity_value=36.0)

    save_preset("同名预设", first)
    save_preset("同名预设", second)

    presets = load_presets()
    assert len(presets) == 1
    assert presets["同名预设"].strategy == "edge"
    assert presets["同名预设"].sensitivity_value == pytest.approx(36.0)


def test_settings_round_trip(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("video_shot_capture.presets.state_dir", lambda: tmp_path / "state")
    settings = DetectionSettings(
        strategy="edge",
        sensitivity="low",
        sensitivity_value=12.0,
        candidate_interval=3.0,
        export_format="png",
    )

    assert save_settings(settings) is True
    loaded = load_settings()

    assert loaded.strategy == "edge"
    assert loaded.sensitivity == "low"
    assert loaded.sensitivity_value == pytest.approx(12.0)
    assert loaded.candidate_interval == pytest.approx(3.0)
    assert loaded.export_format == "png"


def test_export_png_and_same_timestamp_dedup(tmp_path: Path) -> None:
    video_path = tmp_path / "dedup.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (64, 64))
    for _ in range(30):
        writer.write(np.full((64, 64, 3), 128, dtype=np.uint8))
    writer.release()
    segment = Segment(index=0, start=0.0, end=3.0, first_timestamp=0.5)
    segment.candidates = [CandidateFrame(segment_index=0, timestamp=0.5, selected=True)]
    segments = [segment]
    output_dir = tmp_path / "out"

    ok, failed = export_frames(
        video_path,
        segments,
        DetectionSettings(export_format="png"),
        output_dir,
        {0},
        {(0, 0.5)},
    )

    assert ok == 1
    assert failed == 0
    assert len(list(output_dir.rglob("*.png"))) == 1
    assert not list(output_dir.rglob("*.jpg"))


def test_export_all_first_frames(tmp_path: Path) -> None:
    video_path = tmp_path / "all-first.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (64, 64))
    for _ in range(40):
        writer.write(np.full((64, 64, 3), 128, dtype=np.uint8))
    writer.release()
    segments = [
        Segment(index=0, start=0.0, end=2.0, first_timestamp=0.0),
        Segment(index=1, start=2.0, end=4.0, first_timestamp=2.0),
    ]
    output_dir = tmp_path / "out"

    ok, failed = export_frames(
        video_path,
        segments,
        DetectionSettings(),
        output_dir,
        {0, 1},
        set(),
    )

    assert ok == 2
    assert failed == 0
    names = [path.name for path in output_dir.rglob("*.jpg")]
    assert len(names) == 2
    assert all(name.startswith("all-first_") for name in names)
    assert any("片段01" in name and "首帧" in name and "000.000" in name for name in names)


def test_output_dir_state_dir_env_mapping(tmp_path: Path, monkeypatch) -> None:
    host_output = tmp_path / "host_out"
    host_state = tmp_path / "host_state"
    host_data = tmp_path / "host_data"
    monkeypatch.setenv("VIDEOCLEAN_OUTPUT_DIR", str(host_output))
    monkeypatch.setenv("VIDEOCLEAN_TOOL_STATE_DIR", str(host_state))
    monkeypatch.setenv("VIDEOCLEAN_DATA_DIR", str(host_data))

    assert output_dir() == (host_output / TOOL_ID).resolve()
    assert state_dir() == host_state.resolve()
    assert data_dir() == host_data.resolve()


def test_tool_manifest_consistent() -> None:
    with (REPO_ROOT / "pyproject.toml").open("rb") as handle:
        pyproject = tomllib.load(handle)
    manifest = json.loads((REPO_ROOT / "scripts" / "suite" / "tool.json").read_text(encoding="utf-8"))

    assert pyproject["project"]["version"] == __version__ == manifest["version"]
    assert manifest["entry"]["env"]["VIDEO_SHOT_CAPTURE_AUTH_REQUIRED"] == "1"
    assert manifest["requiresLicense"] is True


def test_machine_code_format() -> None:
    code = current_machine_code()
    assert code.startswith("VCL-")
    parts = code.split("-")
    assert len(parts) == 9
    assert all(len(part) == 4 for part in parts[1:])
    assert all(ch in "0123456789ABCDEF" for part in parts[1:] for ch in part)


def test_machine_code_accepts_new_and_legacy_formats() -> None:
    codes = current_machine_codes()
    assert any(code.startswith("VCL-") for code in codes)
    assert any(code.startswith("VC-") for code in codes)
    # 新旧两种格式都必须能通过归一化，且互不冲突。
    for code in codes:
        assert normalize_machine_code(code) == code


def test_export_partial_failure_continues(tmp_path: Path, monkeypatch) -> None:
    video_path = tmp_path / "partial.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (64, 64))
    for _ in range(30):
        writer.write(np.full((64, 64, 3), 128, dtype=np.uint8))
    writer.release()
    segments = [
        Segment(index=0, start=0.0, end=1.0, first_timestamp=0.0),
        Segment(index=1, start=1.0, end=2.0, first_timestamp=1.0),
        Segment(index=2, start=2.0, end=3.0, first_timestamp=2.0),
    ]

    def fake_validated(cap, target_ms: float, timeout_sec: float = 8.0):
        if abs(target_ms - 1000.0) < 1.0:
            return None
        return np.zeros((64, 64, 3), dtype=np.uint8)

    monkeypatch.setattr("video_shot_capture.sampler._read_validated_frame", fake_validated)
    output_dir_path = tmp_path / "out"

    ok, failed = export_frames(
        video_path,
        segments,
        DetectionSettings(),
        output_dir_path,
        {0, 1, 2},
        set(),
    )

    assert ok == 2
    assert failed == 1
    assert len(list(output_dir_path.rglob("*.jpg"))) == 2


def test_sync_suite_e2e(tmp_path: Path) -> None:
    target = tmp_path / "app_extensions" / "video_shot_capture" / "tool.json"
    result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "sync_suite.py"),
            "--target",
            str(target),
            "--no-copy",
        ],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    manifest = json.loads(target.read_text(encoding="utf-8"))
    assert manifest["version"] == __version__
    assert manifest["entry"]["env"]["VIDEO_SHOT_CAPTURE_AUTH_REQUIRED"] == "1"

    bad_target = tmp_path / "unprotected" / "tool.json"
    bad_result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "sync_suite.py"),
            "--target",
            str(bad_target),
            "--no-copy",
        ],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=False,
    )
    assert bad_result.returncode == 2


def test_sync_suite_copies_build_dir(tmp_path: Path) -> None:
    target = tmp_path / "app_extensions" / "video_shot_capture" / "tool.json"
    build_dir = tmp_path / "build"
    (build_dir / "VideoShotCapture.exe").mkdir(parents=True)
    (build_dir / "VideoShotCapture.exe" / "placeholder.txt").write_text("x", encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "sync_suite.py"),
            "--target",
            str(target),
            "--build-dir",
            str(build_dir),
        ],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    dest = target.parent / "VideoShotCapture"
    assert (dest / "VideoShotCapture.exe" / "placeholder.txt").exists()


def test_authorization_env_truth_table(monkeypatch) -> None:
    monkeypatch.delenv("VIDEO_SHOT_CAPTURE_AUTH_REQUIRED", raising=False)
    monkeypatch.delenv("VIDEOCLEAN_TOOL_AUTH_REQUIRED", raising=False)
    assert authorization_required() is False

    monkeypatch.setenv("VIDEO_SHOT_CAPTURE_AUTH_REQUIRED", "1")
    assert authorization_required() is True
    monkeypatch.delenv("VIDEO_SHOT_CAPTURE_AUTH_REQUIRED")
    monkeypatch.setenv("VIDEOCLEAN_TOOL_AUTH_REQUIRED", "true")
    assert authorization_required() is True
    monkeypatch.setenv("VIDEO_SHOT_CAPTURE_AUTH_REQUIRED", "0")
    assert authorization_required() is True  # 任一开关为真即启用

    monkeypatch.delenv("VIDEO_SHOT_CAPTURE_AUTH_REQUIRED")
    monkeypatch.delenv("VIDEOCLEAN_TOOL_AUTH_REQUIRED")
    monkeypatch.delenv("VIDEO_SHOT_CAPTURE_AUTH_STRICT_FEATURES", raising=False)
    monkeypatch.delenv("VIDEOCLEAN_TOOL_AUTH_STRICT_FEATURES", raising=False)
    assert strict_features_enabled() is False
    monkeypatch.setenv("VIDEO_SHOT_CAPTURE_AUTH_STRICT_FEATURES", "1")
    assert strict_features_enabled() is True

    # 全量放行决策：无 features 时非严格放行、严格拒绝；有 features 时严格放行
    assert license_allows_tool({}, "video_shot_capture", strict=False) is True
    assert license_allows_tool({}, "video_shot_capture", strict=True) is False
    assert (
        license_allows_tool(
            {"features": ["video_shot_capture"]},
            "video_shot_capture",
            strict=True,
        )
        is True
    )


def test_corrupt_settings_and_presets_fall_back(tmp_path: Path, monkeypatch) -> None:
    state = tmp_path / "state"
    monkeypatch.setattr("video_shot_capture.presets.state_dir", lambda: state)
    state.mkdir()
    settings_path().write_text("{broken", encoding="utf-8")
    presets_path().write_text("not json", encoding="utf-8")

    assert load_settings().strategy == DetectionStrategy.SCENEDETECT.value
    assert load_presets() == {}


def test_data_dir_frozen_fallback(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(paths_module, "_writable_dir", lambda _path: False)
    monkeypatch.setattr(paths_module.sys, "frozen", True, raising=False)
    monkeypatch.setattr(paths_module.sys, "executable", str(tmp_path / "app" / "VideoShotCapture.exe"))
    monkeypatch.delenv("LOCALAPPDATA", raising=False)

    assert paths_module.data_dir() == Path.home() / "AppData" / "Local" / "VideoShotCapture"


def test_ffmpeg_path_prefers_bundled_bin(tmp_path: Path, monkeypatch) -> None:
    bundled = tmp_path / "app"
    bin_dir = bundled / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "ffmpeg").write_bytes(b"x")
    monkeypatch.setattr(paths_module, "app_dir", lambda: bundled)

    assert paths_module.ffmpeg_path() == (bin_dir / "ffmpeg").resolve()


def test_temp_copy_cache_reuse_and_cleanup(tmp_path: Path, monkeypatch) -> None:
    temp_dir = tmp_path / "temp"
    temp_dir.mkdir()
    monkeypatch.setattr(video_io_module, "_candidate_ascii_temp_dirs", lambda: [temp_dir])
    source = tmp_path / "中文视频.mp4"
    source.write_bytes(b"x")

    copy1 = video_io_module._cached_temp_copy(source)
    copy2 = video_io_module._cached_temp_copy(source)

    assert copy1 != source
    assert copy2 == copy1
    video_io_module._release_temp_copy(copy1)
    video_io_module._release_temp_copy(copy2)
    assert copy1.exists()

    video_io_module._cleanup_temp_copies()
    assert not copy1.exists()


def test_export_empty_selection(tmp_path: Path) -> None:
    video_path = tmp_path / "empty.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (64, 64))
    for _ in range(10):
        writer.write(np.full((64, 64, 3), 128, dtype=np.uint8))
    writer.release()
    segments = [Segment(index=0, start=0.0, end=1.0, first_timestamp=0.0)]
    output_dir_path = tmp_path / "out"

    ok, failed = export_frames(video_path, segments, DetectionSettings(), output_dir_path, set(), set())

    assert ok == 0
    assert failed == 0
    assert not list(output_dir_path.rglob("*.jpg"))


def test_export_dir_auto_created(tmp_path: Path) -> None:
    video_path = tmp_path / "auto.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (64, 64))
    for _ in range(10):
        writer.write(np.full((64, 64, 3), 128, dtype=np.uint8))
    writer.release()
    segments = [Segment(index=0, start=0.0, end=1.0, first_timestamp=0.0)]
    output_dir_path = tmp_path / "nested" / "does" / "not" / "exist"

    ok, failed = export_frames(video_path, segments, DetectionSettings(), output_dir_path, {0}, set())

    assert ok == 1
    assert failed == 0
    assert output_dir_path.exists()
    assert list(output_dir_path.rglob("*.jpg"))


def test_special_char_name_export(tmp_path: Path) -> None:
    video_path = tmp_path / "a&b#c 视频!.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (64, 64))
    for _ in range(10):
        writer.write(np.full((64, 64, 3), 128, dtype=np.uint8))
    writer.release()
    segments = [Segment(index=0, start=0.0, end=1.0, first_timestamp=0.0)]
    output_dir_path = tmp_path / "out"

    ok, failed = export_frames(video_path, segments, DetectionSettings(), output_dir_path, {0}, set())

    assert ok == 1
    assert failed == 0
    assert list(output_dir_path.rglob("*.jpg"))


def test_exported_images_decodable_and_sized(tmp_path: Path) -> None:
    height, width = 90, 160
    video_path = tmp_path / "sized.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (width, height))
    for _ in range(30):
        writer.write(np.full((height, width, 3), 128, dtype=np.uint8))
    writer.release()
    segments = [Segment(index=0, start=0.0, end=3.0, first_timestamp=0.0)]
    output_dir_path = tmp_path / "out"

    ok, failed = export_frames(video_path, segments, DetectionSettings(), output_dir_path, {0}, set())

    assert ok == 1
    assert failed == 0
    for image_path in output_dir_path.rglob("*.jpg"):
        image = _read_image_unicode_safe(image_path)
        assert image is not None
        assert image.shape[:2] == (height, width)


def test_cli_subprocess_smoke(tmp_path: Path) -> None:
    env = dict(os.environ)
    env["VIDEOCLEAN_TOOL_STATE_DIR"] = str(tmp_path / "state")
    env["VIDEOCLEAN_OUTPUT_DIR"] = str(tmp_path / "out")
    result_json = tmp_path / "self-check.json"
    self_check = subprocess.run(
        [
            sys.executable,
            "-m",
            "video_shot_capture.app",
            "--self-check",
            "--result-json",
            str(result_json),
        ],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        env=env,
        check=False,
    )
    assert self_check.returncode == 0, self_check.stderr
    payload = json.loads(result_json.read_text(encoding="utf-8"))
    assert payload["ok"] is True

    machine = subprocess.run(
        [sys.executable, "-m", "video_shot_capture.app", "--machine-code"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        env=env,
        check=False,
    )
    code = machine.stdout.strip()
    assert machine.returncode == 0
    assert code.startswith("VCL-")
    assert len(code.split("-")) == 9


def test_ffmpeg_scene_real_detection(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not available")
    video_path = tmp_path / "scenes.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 90))
    for _ in range(30):
        writer.write(np.full((90, 160, 3), 255, dtype=np.uint8))
    for _ in range(30):
        writer.write(np.zeros((90, 160, 3), dtype=np.uint8))
    writer.release()

    segments = detect_segments(
        video_path,
        DetectionStrategy.FFMPEG.value,
        "medium",
        0.5,
        ffmpeg=Path(ffmpeg),
    )

    assert len(segments) >= 2
    assert segments[0].end <= segments[1].start + 1e-6


@pytest.mark.skipif(not detector.scenedetect_available(), reason="PySceneDetect 未安装")
@pytest.mark.parametrize(
    "strategy",
    [DetectionStrategy.SCENEDETECT.value, DetectionStrategy.SCENEDETECT_ADAPTIVE.value],
)
def test_scenedetect_detects_synthetic_cuts(tmp_path: Path, strategy: str) -> None:
    video_path = tmp_path / "scenes.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 90))
    for color in ((255, 255, 255), (0, 0, 0), (0, 0, 255)):
        for _ in range(30):
            writer.write(np.full((90, 160, 3), color, dtype=np.uint8))
    writer.release()

    segments = detect_segments(video_path, strategy, "medium", 0.5)

    assert len(segments) == 3
    assert segments[0].start == 0.0
    assert segments[1].start == pytest.approx(3.0, abs=0.2)
    assert segments[2].start == pytest.approx(6.0, abs=0.2)


@pytest.mark.skipif(
    sys.platform.startswith("win"),
    reason="Windows 不允许创建 CON 保留文件名，保留名清洗已由 test_safe_filename_reserved_and_long_names 覆盖",
)
def test_export_reserved_name_video(tmp_path: Path) -> None:
    video_path = tmp_path / "CON.mp4"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (64, 64))
    for _ in range(10):
        writer.write(np.full((64, 64, 3), 128, dtype=np.uint8))
    writer.release()
    segments = [Segment(index=0, start=0.0, end=1.0, first_timestamp=0.0)]
    output_dir_path = tmp_path / "out"

    ok, failed = export_frames(video_path, segments, DetectionSettings(), output_dir_path, {0}, set())

    assert ok == 1
    assert failed == 0
    subdirs = [path.name for path in output_dir_path.iterdir() if path.is_dir()]
    assert any(name.startswith("CON_file_") for name in subdirs)
