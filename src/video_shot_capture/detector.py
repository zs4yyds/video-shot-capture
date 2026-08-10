from __future__ import annotations

import contextlib
import queue
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np

from .models import SENSITIVITY_THRESHOLDS, DetectionStrategy, Segment
from .video_io import TimedVideoReader, video_capture

ProgressCallback = Callable[[int, str], None]
CancelCallback = Callable[[], bool]


def scenedetect_available() -> bool:
    """PySceneDetect（及任一视频后端）是否可用。"""
    try:
        import scenedetect  # noqa: F401

        return True
    except Exception:
        return False


def _kill_and_wait(proc: subprocess.Popen) -> None:
    proc.kill()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5)


def hidden_subprocess_kwargs() -> dict[str, object]:
    kwargs: dict[str, object] = {}
    if sys.platform != "win32":
        return kwargs
    kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    startupinfo = getattr(subprocess, "STARTUPINFO", None)
    startf_use_show_window = getattr(subprocess, "STARTF_USESHOWWINDOW", None)
    if startupinfo is not None and startf_use_show_window is not None:
        info = startupinfo()
        info.dwFlags |= startf_use_show_window
        info.wShowWindow = 0
        kwargs["startupinfo"] = info
    return kwargs


def histogram_distance(frame_a: np.ndarray, frame_b: np.ndarray) -> float:
    hist_a = _histogram(frame_a)
    hist_b = _histogram(frame_b)
    return float(cv2.compareHist(hist_a, hist_b, cv2.HISTCMP_BHATTACHARYYA))


def _histogram(frame: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    return cv2.calcHist([hsv], [0, 1, 2], None, [8, 8, 8], [0, 180, 0, 256, 0, 256])


def edge_distance(frame_a: np.ndarray, frame_b: np.ndarray) -> float:
    gray_a = cv2.cvtColor(frame_a, cv2.COLOR_BGR2GRAY)
    gray_b = cv2.cvtColor(frame_b, cv2.COLOR_BGR2GRAY)
    diff = cv2.absdiff(gray_a, gray_b)
    mean_diff = float(diff.mean())
    edges_a = cv2.Canny(gray_a, 80, 160)
    edges_b = cv2.Canny(gray_b, 80, 160)
    edge_change = float(cv2.absdiff(edges_a, edges_b).mean())
    return mean_diff + edge_change


def detect_cuts_from_frames(frames: list[np.ndarray], strategy: str, threshold: float) -> list[int]:
    cuts: list[int] = []
    distance_fn = histogram_distance if strategy == DetectionStrategy.HISTOGRAM.value else edge_distance
    for index in range(1, len(frames)):
        score = distance_fn(frames[index - 1], frames[index])
        if score > threshold:
            cuts.append(index)
    return cuts


def ffmpeg_cut_times(
    video_path: Path,
    ffmpeg: Path,
    threshold: float,
    cancel: CancelCallback | None = None,
    timeout_sec: float = 1200.0,
    progress: ProgressCallback | None = None,
    total_frames: int | None = None,
) -> list[float]:
    cmd = [
        str(ffmpeg),
        "-hide_banner",
        "-nostdin",
        "-i",
        str(video_path),
        "-vf",
        f"select='gt(scene,{threshold})',showinfo",
        "-f",
        "null",
        "-",
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        **hidden_subprocess_kwargs(),
    )
    assert proc.stderr is not None
    line_queue: queue.Queue[str | None] = queue.Queue()

    def _read_stderr() -> None:
        try:
            for line in proc.stderr:
                line_queue.put(line)
        finally:
            line_queue.put(None)

    reader = threading.Thread(target=_read_stderr, daemon=True)
    reader.start()
    times: list[float] = []
    pattern = re.compile(r"pts_time:(\d+(?:\.\d+)?)")
    frame_pattern = re.compile(r"\bn:(\d+)\b")
    if progress:
        progress(10, "正在启动 ffmpeg scene 检测")
    deadline = time.monotonic() + max(1.0, timeout_sec)
    while True:
        if cancel and cancel():
            reader.join(timeout=2)
            _kill_and_wait(proc)
            raise InterruptedError("已取消")
        if time.monotonic() > deadline:
            reader.join(timeout=2)
            _kill_and_wait(proc)
            raise RuntimeError(f"ffmpeg scene 检测超时（超过 {timeout_sec:.0f} 秒）")
        try:
            line = line_queue.get(timeout=0.2)
        except queue.Empty:
            if proc.poll() is not None and line_queue.empty():
                break
            continue
        if line is None:
            break
        match = pattern.search(line)
        if match:
            try:
                times.append(float(match.group(1)))
            except ValueError:
                continue
        frame_match = frame_pattern.search(line)
        if frame_match and total_frames and total_frames > 0:
            try:
                frame_number = int(frame_match.group(1))
            except ValueError:
                frame_number = 0
            pct = min(85, int(frame_number / total_frames * 100))
            if progress:
                progress(pct, f"ffmpeg scene 检测中：{frame_number}/{total_frames} 帧")
    reader.join(timeout=2)
    proc.wait()
    if proc.returncode not in (0, None):
        raise RuntimeError(f"ffmpeg scene 检测失败，退出码 {proc.returncode}")
    return times


def merge_cuts(cuts: list[float], duration: float, min_segment_seconds: float) -> list[Segment]:
    if duration <= 0:
        raise ValueError("duration must be positive")
    valid_cuts = sorted({float(cut) for cut in cuts if 0.0 < cut < duration})
    boundaries = [0.0] + valid_cuts + [duration]
    while len(boundaries) > 2 and boundaries[1] - 0.0 < min_segment_seconds:
        boundaries.pop(1)
    segments: list[Segment] = []
    for index in range(len(boundaries) - 1):
        start = boundaries[index]
        end = boundaries[index + 1]
        if end - start < min_segment_seconds and segments:
            segments[-1].end = end
            continue
        segments.append(Segment(index=len(segments), start=start, end=end))
    return segments


def detect_segments(
    video_path: Path,
    strategy: str,
    sensitivity: str,
    min_segment_seconds: float,
    ffmpeg: Path | None = None,
    threshold_override: float | None = None,
    progress: ProgressCallback | None = None,
    cancel: CancelCallback | None = None,
) -> list[Segment]:
    thresholds = SENSITIVITY_THRESHOLDS.get(strategy, SENSITIVITY_THRESHOLDS[DetectionStrategy.HISTOGRAM.value])
    threshold = float(thresholds.get(sensitivity, thresholds["medium"]))
    if threshold_override is not None and strategy != DetectionStrategy.COMBINED.value:
        threshold = float(threshold_override)
    duration = _probe_duration(video_path, ffmpeg)

    if strategy in (
        DetectionStrategy.SCENEDETECT.value,
        DetectionStrategy.SCENEDETECT_ADAPTIVE.value,
    ):
        if not scenedetect_available():
            raise RuntimeError("智能转场检测不可用：未安装 scenedetect / PyAV")
        cuts = _scenedetect_cuts(
            video_path,
            strategy,
            threshold,
            duration,
            progress,
            cancel,
            min_segment_seconds,
            ffmpeg,
        )
        return merge_cuts(cuts, duration, min_segment_seconds)

    if strategy == DetectionStrategy.ADAPTIVE.value:
        cuts = _adaptive_cuts(
            video_path,
            sensitivity,
            duration,
            min_segment_seconds,
            progress,
            cancel,
        )
        return merge_cuts(cuts, duration, min_segment_seconds)

    if strategy == DetectionStrategy.FFMPEG.value:
        if ffmpeg is None or not ffmpeg.exists():
            raise RuntimeError("ffmpeg scene 策略不可用：未找到随包 ffmpeg")
        total_frames = int(duration * 25.0)
        cuts = ffmpeg_cut_times(
            video_path,
            ffmpeg,
            threshold,
            cancel,
            progress=progress,
            total_frames=total_frames,
        )
        if progress:
            progress(90, f"ffmpeg scene 检测完成，共 {len(cuts)} 个切换点")
        return merge_cuts(cuts, duration, min_segment_seconds)

    if strategy == DetectionStrategy.COMBINED.value:
        cuts = _combined_cuts(video_path, sensitivity, ffmpeg, duration, progress, cancel)
        return merge_cuts(cuts, duration, min_segment_seconds)

    cuts = _opencv_cuts(
        video_path,
        strategy,
        threshold,
        duration,
        progress,
        cancel,
        min_gap_seconds=min_segment_seconds,
    )
    return merge_cuts(cuts, duration, min_segment_seconds)


def _scenedetect_cuts(
    video_path: Path,
    strategy: str,
    threshold: float,
    duration: float,
    progress: ProgressCallback | None,
    cancel: CancelCallback | None,
    min_segment_seconds: float,
    ffmpeg: Path | None = None,
) -> list[float]:
    """PySceneDetect 镜头边界检测：默认 GPU(CUDA) 解码，异常自动降级 CPU。"""
    if progress:
        progress(5, "智能转场检测：PySceneDetect 分析中")

    if ffmpeg is not None and ffmpeg.exists():
        hwaccels = _ffmpeg_hwaccels(ffmpeg)
        if "cuda" in hwaccels:
            use_gpu = False
            try:
                _fps, width, height = _probe_video_geometry(video_path)
                # 低分辨率下 CPU 解码更快且 NVDEC 像素差异可能漏检，只在高清视频上启用 GPU
                use_gpu = width * height >= 1_500_000
            except Exception:
                use_gpu = False
            if use_gpu:
                try:
                    if progress:
                        progress(5, "智能转场检测：已启用 GPU（CUDA）解码")
                    return _run_scenedetect_raw(
                        video_path,
                        ffmpeg,
                        "cuda",
                        strategy,
                        threshold,
                        duration,
                        progress,
                        cancel,
                        min_segment_seconds,
                    )
                except InterruptedError:
                    raise
                except Exception as exc:
                    if progress:
                        progress(5, f"GPU 解码失败（{exc}），降级为 CPU 解码")
            elif progress:
                progress(5, "视频分辨率较低，使用 CPU 解码（GPU 仅对高清视频有收益）")
        try:
            return _run_scenedetect_raw(
                video_path,
                ffmpeg,
                None,
                strategy,
                threshold,
                duration,
                progress,
                cancel,
                min_segment_seconds,
            )
        except InterruptedError:
            raise
        except Exception as exc:
            if progress:
                progress(5, f"ffmpeg 解码失败（{exc}），降级为 PyAV 软件解码")
    return _run_scenedetect_pyav(
        video_path,
        strategy,
        threshold,
        duration,
        progress,
        cancel,
        min_segment_seconds,
    )


def _ffmpeg_hwaccels(ffmpeg: Path) -> set[str]:
    try:
        completed = subprocess.run(
            [str(ffmpeg), "-hide_banner", "-hwaccels"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
            **hidden_subprocess_kwargs(),
        )
    except Exception:
        return set()
    return {
        line.strip()
        for line in completed.stdout.splitlines()
        if line.strip() and not line.strip().startswith(("Hardware", "acceleration"))
    }


def _probe_video_geometry(video_path: Path) -> tuple[float, int, int]:
    import av

    container = av.open(str(video_path))
    try:
        stream = container.streams.video[0]
        width = int(stream.codec_context.width)
        height = int(stream.codec_context.height)
        rate = stream.average_rate
        fps = float(rate) if rate else 25.0
        if width <= 0 or height <= 0:
            raise RuntimeError("无法获取视频分辨率")
        return fps, width, height
    finally:
        container.close()


def _make_scenedetect_detector(strategy: str, threshold: float, min_segment_seconds: float):
    from scenedetect import AdaptiveDetector, ContentDetector

    if strategy == DetectionStrategy.SCENEDETECT.value:
        return ContentDetector(threshold=threshold, min_scene_len=min_segment_seconds)
    return AdaptiveDetector(adaptive_threshold=threshold, min_scene_len=min_segment_seconds)


def _run_scenedetect_raw(
    video_path: Path,
    ffmpeg: Path,
    hwaccel: str | None,
    strategy: str,
    threshold: float,
    duration: float,
    progress: ProgressCallback | None,
    cancel: CancelCallback | None,
    min_segment_seconds: float,
    timeout_sec: float = 1200.0,
) -> list[float]:
    """通过 ffmpeg 解码（GPU/CPU）并缩放后逐帧送入 PySceneDetect。"""
    from scenedetect import FrameTimecode, SceneManager

    fps, width, height = _probe_video_geometry(video_path)
    scale = min(1.0, 640.0 / width)
    out_w = max(2, int(round(width * scale / 2) * 2))
    out_h = max(2, int(round(height * scale / 2) * 2))
    frame_bytes = out_w * out_h * 3
    total_frames = max(1, int(round(duration * fps)))
    manager = SceneManager()
    manager.add_detector(_make_scenedetect_detector(strategy, threshold, min_segment_seconds))
    cmd = [
        str(ffmpeg),
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
    ]
    if hwaccel:
        cmd += ["-hwaccel", hwaccel]
    cmd += [
        "-i",
        str(video_path),
        "-map",
        "0:v:0",
        "-an",
        "-sn",
        "-dn",
        "-vf",
        f"scale={out_w}:{out_h}",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-",
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **hidden_subprocess_kwargs(),
    )
    assert proc.stdout is not None and proc.stderr is not None
    stderr_lines: list[str] = []
    chunk_queue: queue.Queue[bytes | None] = queue.Queue(maxsize=16)

    def _read_stdout() -> None:
        try:
            while True:
                chunk = proc.stdout.read(frame_bytes)
                chunk_queue.put(chunk if chunk else None)
                if not chunk:
                    break
        finally:
            with contextlib.suppress(queue.Full):
                chunk_queue.put(None)

    stdout_reader = threading.Thread(target=_read_stdout, daemon=True)
    stdout_reader.start()

    def _drain_stderr() -> None:
        for line in proc.stderr:
            stderr_lines.append(line)

    drainer = threading.Thread(target=_drain_stderr, daemon=True)
    drainer.start()
    frame_index = 0
    deadline = time.monotonic() + max(1.0, timeout_sec)
    try:
        while True:
            if cancel and cancel():
                raise InterruptedError("已取消")
            if time.monotonic() > deadline:
                raise RuntimeError(f"ffmpeg 解码超时（超过 {timeout_sec:.0f} 秒）")
            try:
                chunk = chunk_queue.get(timeout=0.2)
            except queue.Empty:
                if proc.poll() is not None and not stdout_reader.is_alive() and chunk_queue.empty():
                    break
                continue
            if chunk is None:
                break
            if len(chunk) != frame_bytes:
                raise RuntimeError(
                    f"ffmpeg 输出帧数据不完整（{len(chunk)}/{frame_bytes} 字节）"
                )
            frame = np.frombuffer(chunk, dtype=np.uint8).reshape(out_h, out_w, 3)
            # scenedetect<0.8 私有 API：detect_scenes 的 callback 只在命中切点时触发，
            # 无法做逐帧进度/取消，因此手动逐帧喂入；升级 0.8+ 时需同步适配。
            manager._process_frame(FrameTimecode(frame_index, float(fps)), frame)
            frame_index += 1
            if frame_index % 15 == 0:
                pct = min(95, max(5, int(frame_index / total_frames * 100)))
                if progress:
                    progress(pct, f"智能转场检测中：{frame_index}/{total_frames} 帧")
        drainer.join(timeout=2)
        proc.wait()
        if proc.returncode not in (0, None):
            tail = "".join(stderr_lines)[-500:].strip()
            raise RuntimeError(f"ffmpeg 解码失败（{hwaccel or 'cpu'}）：{tail}")
        manager._post_process(FrameTimecode(frame_index, float(fps)))
        cuts = sorted({cut.seconds for cut in manager.get_cut_list()})
        if progress:
            progress(95, f"智能转场检测完成，共 {len(cuts)} 个切换点")
        return cuts
    finally:
        if proc.poll() is None:
            _kill_and_wait(proc)
        stdout_reader.join(timeout=2)
        drainer.join(timeout=2)


def _run_scenedetect_pyav(
    video_path: Path,
    strategy: str,
    threshold: float,
    duration: float,
    progress: ProgressCallback | None,
    cancel: CancelCallback | None,
    min_segment_seconds: float,
) -> list[float]:
    """纯软件解码（PyAV）回退路径。"""
    import av
    from scenedetect import FrameTimecode, SceneManager

    container = av.open(str(video_path))
    try:
        stream = container.streams.video[0]
        rate = stream.average_rate
        fps = float(rate) if rate else 25.0
        total_frames = max(1, int(round(duration * fps)))
        manager = SceneManager()
        manager.add_detector(_make_scenedetect_detector(strategy, threshold, min_segment_seconds))
        frame_index = 0
        decode_errors = 0
        try:
            for frame in container.decode(stream):
                if cancel and cancel():
                    raise InterruptedError("已取消")
                try:
                    nd = frame.to_ndarray(format="bgr24")
                except Exception:
                    decode_errors += 1
                    continue
                manager._process_frame(FrameTimecode(frame_index, float(fps)), nd)
                frame_index += 1
                if frame_index % 15 == 0:
                    pct = min(95, max(5, int(frame_index / total_frames * 100)))
                    if progress:
                        progress(pct, f"智能转场检测中：{frame_index}/{total_frames} 帧")
        except InterruptedError:
            raise
        except Exception as exc:
            decode_errors += 1
            if progress:
                progress(5, f"PyAV 解码中断（{exc}），已处理 {frame_index} 帧")
        if frame_index == 0:
            raise RuntimeError("PyAV 软件解码未获取到任何帧")
        if decode_errors and progress:
            progress(
                min(95, max(5, int(frame_index / total_frames * 100))),
                f"PyAV 解码：{decode_errors} 帧解码失败，已跳过",
            )
        manager._post_process(FrameTimecode(frame_index, float(fps)))
        cuts = sorted({cut.seconds for cut in manager.get_cut_list()})
        if progress:
            progress(95, f"智能转场检测完成，共 {len(cuts)} 个切换点")
        return cuts
    finally:
        container.close()


def _combined_cuts(
    video_path: Path,
    sensitivity: str,
    ffmpeg: Path | None,
    duration: float,
    progress: ProgressCallback | None,
    cancel: CancelCallback | None,
) -> list[float]:
    hist_threshold = float(
        SENSITIVITY_THRESHOLDS[DetectionStrategy.HISTOGRAM.value].get(sensitivity, 0.35)
    )
    edge_threshold = float(
        SENSITIVITY_THRESHOLDS[DetectionStrategy.EDGE.value].get(sensitivity, 22.0)
    )
    if progress:
        progress(5, "组合策略：直方图 + 像素/边缘差异")
    try:
        cuts = _combined_opencv_cuts(
            video_path,
            hist_threshold,
            edge_threshold,
            duration,
            progress,
            cancel,
        )
    except (RuntimeError, OSError) as exc:
        if ffmpeg is None or not ffmpeg.exists():
            raise
        if progress:
            progress(10, f"组合策略 OpenCV 读取失败（{exc}），降级为 ffmpeg scene")
        cuts = []
    if ffmpeg is not None and ffmpeg.exists():
        ffmpeg_threshold = float(
            SENSITIVITY_THRESHOLDS[DetectionStrategy.FFMPEG.value].get(sensitivity, 0.35)
        )
        if progress:
            progress(70, "组合策略：ffmpeg scene")
        cuts.extend(
            ffmpeg_cut_times(
                video_path,
                ffmpeg,
                ffmpeg_threshold,
                cancel,
                progress=progress,
                total_frames=int(duration * 25.0),
            )
        )
    return sorted(set(cuts))


def _combined_opencv_cuts(
    video_path: Path,
    hist_threshold: float,
    edge_threshold: float,
    duration: float,
    progress: ProgressCallback | None,
    cancel: CancelCallback | None,
) -> list[float]:
    reader = TimedVideoReader.open(video_path)
    try:
        fps = reader.fps
        total = reader.frame_count
        previous: np.ndarray | None = None
        cuts: list[float] = []
        frame_index = 0
        while True:
            if cancel and cancel():
                raise InterruptedError("已取消")
            ok, frame = reader.read()
            if not ok and isinstance(frame, Exception):
                raise frame
            if not ok or frame is None:
                break
            if previous is not None:
                if histogram_distance(previous, frame) > hist_threshold:
                    cuts.append(frame_index / fps)
                if edge_distance(previous, frame) > edge_threshold:
                    cuts.append(frame_index / fps)
            previous = frame
            frame_index += 1
            if total > 0 and frame_index % 30 == 0:
                pct = min(95, int(frame_index / total * 100))
                if progress:
                    progress(pct, f"正在检测切换点：{frame_index}/{total} 帧")
        return cuts
    finally:
        reader.close()


def _opencv_cuts(
    video_path: Path,
    strategy: str,
    threshold: float,
    duration: float,
    progress: ProgressCallback | None,
    cancel: CancelCallback | None,
    min_gap_seconds: float = 0.25,
) -> list[float]:
    reader = TimedVideoReader.open(video_path)
    try:
        fps = reader.fps
        total = reader.frame_count
        distance_fn = histogram_distance if strategy == DetectionStrategy.HISTOGRAM.value else edge_distance
        previous: np.ndarray | None = None
        cuts: list[float] = []
        frame_index = 0
        prev_score = 0.0
        min_gap_frames = max(1, int(round(min_gap_seconds * fps))) if fps > 0 else 1
        last_cut_frame = -min_gap_frames
        while True:
            if cancel and cancel():
                raise InterruptedError("已取消")
            ok, frame = reader.read()
            if not ok and isinstance(frame, Exception):
                raise frame
            if not ok or frame is None:
                break
            if previous is not None:
                score = distance_fn(previous, frame)
                if (
                    score > threshold
                    and score >= prev_score
                    and (frame_index - last_cut_frame) >= min_gap_frames
                ):
                    cuts.append(frame_index / fps)
                    last_cut_frame = frame_index
                prev_score = score
            previous = frame
            frame_index += 1
            if total > 0 and frame_index % 30 == 0:
                pct = min(95, int(frame_index / total * 100))
                if progress:
                    progress(pct, f"正在检测切换点：{frame_index}/{total} 帧")
        return cuts
    finally:
        reader.close()


def _adaptive_cuts(
    video_path: Path,
    sensitivity: str,
    duration: float,
    min_gap_seconds: float,
    progress: ProgressCallback | None,
    cancel: CancelCallback | None,
) -> list[float]:
    """自适应阈值检测：滑动窗口内用 均值 + k*标准差 动态计算阈值。"""
    k_map = {"low": 3.2, "medium": 2.6, "high": 2.0}
    k = k_map.get(sensitivity, 2.6)
    window_size = 60
    reader = TimedVideoReader.open(video_path)
    try:
        fps = reader.fps
        total = reader.frame_count
        previous: np.ndarray | None = None
        scores: list[float] = []
        cuts: list[float] = []
        frame_index = 0
        prev_score = 0.0
        min_gap_frames = max(1, int(round(min_gap_seconds * fps))) if fps > 0 else 1
        last_cut_frame = -min_gap_frames
        while True:
            if cancel and cancel():
                raise InterruptedError("已取消")
            ok, frame = reader.read()
            if not ok and isinstance(frame, Exception):
                raise frame
            if not ok or frame is None:
                break
            if previous is not None:
                score = histogram_distance(previous, frame)
                scores.append(score)
                if len(scores) > window_size:
                    scores.pop(0)
                if len(scores) >= 20:
                    mean = float(np.mean(scores))
                    std = float(np.std(scores))
                    threshold = mean + k * std
                    if (
                        score > threshold
                        and score >= prev_score
                        and (frame_index - last_cut_frame) >= min_gap_frames
                    ):
                        cuts.append(frame_index / fps)
                        last_cut_frame = frame_index
                prev_score = score
            previous = frame
            frame_index += 1
            if total > 0 and frame_index % 30 == 0:
                pct = min(95, int(frame_index / total * 100))
                if progress:
                    progress(pct, f"自适应检测中：{frame_index}/{total} 帧")
        return cuts
    finally:
        reader.close()


def _probe_duration(video_path: Path, ffmpeg: Path | None = None) -> float:
    try:
        with video_capture(video_path) as cap:
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
            if total > 0 and fps > 0:
                return total / fps
    except RuntimeError:
        # OpenCV 打不开时交给 ffmpeg 探测
        pass
    if ffmpeg is not None and ffmpeg.exists():
        try:
            completed = subprocess.run(
                [str(ffmpeg), "-hide_banner", "-nostdin", "-i", str(video_path)],
                stdout=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                check=False,
                **hidden_subprocess_kwargs(),
            )
            match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", completed.stderr)
            if match:
                return int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))
        except Exception:
            pass
    raise RuntimeError(f"无法探测视频时长：{video_path}")
