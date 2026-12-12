"""FFmpeg 기반 화면 녹화.

게임 성능에 영향을 최소화하기 위한 설계:
  * 화면 캡처: Desktop Duplication(ddagrab) - GPU 메모리에서 바로 프레임을 가져옴
  * 인코딩: 그래픽카드 하드웨어 인코더(NVENC / AMF / QuickSync) 우선, CPU(x264)는 마지막 대안
  * 축소(1080p -> 720p): 가능하면 GPU에서 처리 (scale_cuda / scale_qsv)
  * 프로세스 우선순위: '낮음(BELOW_NORMAL)' 으로 실행해 게임이 항상 먼저 CPU를 쓰게 함

녹화는 2초짜리 .ts 조각으로 저장한다. 덕분에
  * 죽었을 때 최근 조각만 이어 붙여 즉시 리플레이를 만들 수 있고
  * 프로그램이 비정상 종료돼도 이미 저장된 조각은 살아남는다.
게임이 끝나면 조각들을 재인코딩 없이(-c copy) 하나의 mp4로 합친다.

화면 캡처(ddagrab)는 화면 모드 전환, UAC/잠금 화면 등으로 DXGI_ERROR_ACCESS_LOST(887a0026)를 받으면
되살아나지 않는다. 그러면 FFmpeg 은 소리만 계속 녹화해 '소리만 있고 화면은 멈춘' 영상이 된다.
그래서 영상 프레임이 멈추면 FFmpeg 을 새로 띄워 같은 폴더에 조각을 이어 쓴다(run).
각 run 의 시작 위치(base)는 벽시계 기준으로 맞춰 runs.csv 에 남기고, 합칠 때 끊긴 시간만큼 간격을 둬서
이벤트 시간이 뒤로 밀리지 않게 한다.
"""

from __future__ import annotations

import csv
import logging
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

SEGMENT_SECONDS = 2
# 파이프라인 인코더 옵션을 바꾸면 올린다. 설정에 캐시된 예전 탐지 결과(옛 옵션)를 다시 탐지하게 한다.
PIPELINE_REVISION = 2
AUDIO_RATE = 48000
AUDIO_CHANNELS = 2
# 영상 프레임 수가 이 시간(초) 넘게 그대로면 화면 캡처가 죽은 것으로 본다 (ddagrab 은 화면이 그대로여도 프레임을 낸다)
VIDEO_STALL_SECONDS = 5.0
# 조각 사이가 이만큼(초) 넘게 비면 녹화가 끊겼다 다시 시작된 곳으로 보고 합칠 때 간격을 보존한다
GAP_SECONDS = 0.5
RUNS_FILE = "runs.csv"  # run 별 조각 목록 파일 이름, base(초)

if os.name == "nt":
    CREATE_NO_WINDOW = 0x08000000
    BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
    LOW_PRIORITY_FLAGS = CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS
else:
    LOW_PRIORITY_FLAGS = 0


def popen_low_priority(cmd: list[str], **kwargs) -> subprocess.Popen:
    if os.name == "nt":
        kwargs.setdefault("creationflags", LOW_PRIORITY_FLAGS)
    else:
        kwargs.setdefault("preexec_fn", lambda: os.nice(10))
    return subprocess.Popen(cmd, **kwargs)


def run_quiet(cmd: list[str], timeout: float | None = None) -> subprocess.CompletedProcess:
    kwargs = {"creationflags": LOW_PRIORITY_FLAGS} if os.name == "nt" else {}
    return subprocess.run(cmd, capture_output=True, timeout=timeout, **kwargs)


# --------------------------------------------------------------------------- 인코딩 파이프라인

@dataclass
class Pipeline:
    """ddagrab 이후의 필터 체인 + 인코더 옵션 조합."""

    name: str
    vf: str | None
    codec_args: list[str]


def even(x: float) -> int:
    return max(2, int(round(x / 2.0)) * 2)


def target_size(src_w: int, src_h: int, target_h: int) -> tuple[int, int] | None:
    """축소할 크기. 축소가 필요 없으면 None."""
    if not target_h or src_h <= target_h:
        return None
    return even(src_w * target_h / src_h), even(target_h)


def build_pipelines(encoder: str, fps: int, bitrate_kbps: int,
                    size: tuple[int, int] | None) -> list[Pipeline]:
    """선호 순서대로 시도할 파이프라인 목록."""
    b = f"{bitrate_kbps}k"
    rate = ["-b:v", b, "-maxrate", f"{int(bitrate_kbps * 1.5)}k", "-bufsize", f"{bitrate_kbps * 2}k"]
    gop = ["-g", str(fps * SEGMENT_SECONDS), "-bf", "0"]
    nvenc = ["-c:v", "h264_nvenc", "-preset", "p2", "-tune", "ll", "-rc", "vbr", *rate, *gop]
    qsv = ["-c:v", "h264_qsv", "-preset", "veryfast", *rate, *gop]
    # AMF 는 -forced_idr 없이는 강제 키프레임을 IDR 로 만들지 않아 첫 프레임 이후 키프레임이 없다
    # (segment 가 나뉘지 않아 녹화 전체가 한 조각이 되고 데스 리플레이가 만들어지지 않음)
    amf = ["-c:v", "h264_amf", "-usage", "lowlatency", "-quality", "speed", "-rc", "vbr_peak", *rate, *gop,
           "-forced_idr", "1"]
    x264 = ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", *rate, *gop,
            "-pix_fmt", "yuv420p"]

    cpu_scale = "hwdownload,format=bgra" + (f",scale={size[0]}:{size[1]}:flags=bilinear" if size else "")

    out: dict[str, list[Pipeline]] = {
        "nvenc": [
            # 전부 GPU: D3D11 -> CUDA 매핑 후 GPU에서 축소
            Pipeline("nvenc-gpu",
                     f"hwmap=derive_device=cuda,scale_cuda={size[0]}:{size[1]}:format=nv12" if size else None,
                     nvenc),
            Pipeline("nvenc-cpuscale", cpu_scale + ",format=nv12", nvenc),
        ],
        "qsv": [
            Pipeline("qsv-gpu",
                     "hwmap=derive_device=qsv,format=qsv" + (f",scale_qsv=w={size[0]}:h={size[1]}" if size else ""),
                     qsv),
            Pipeline("qsv-cpuscale", cpu_scale + ",format=nv12", qsv),
        ],
        "amf": [
            # AMF는 D3D11 프레임을 바로 받을 수 있음 (축소가 필요 없을 때)
            *([Pipeline("amf-gpu", None, amf)] if not size else []),
            Pipeline("amf-cpuscale", cpu_scale + ",format=nv12", amf),
        ],
        "x264": [Pipeline("x264", cpu_scale + ",format=yuv420p", x264)],
    }
    order = ["nvenc", "amf", "qsv", "x264"] if encoder == "auto" else [encoder]
    if encoder != "auto" and encoder != "x264":
        order.append("x264")
    return [p for key in order for p in out.get(key, [])]


def ddagrab_input(monitor: int, fps: int) -> str:
    # draw_mouse=1: 리뷰할 때 커서 위치가 보이도록
    return f"ddagrab=output_idx={monitor}:framerate={fps}:draw_mouse=1"


def probe_pipeline(ffmpeg: Path, monitor: int, fps: int, pipeline: Pipeline, seconds: float = 1.5) -> tuple[bool, str]:
    cmd = [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", ddagrab_input(monitor, fps)]
    if pipeline.vf:
        cmd += ["-vf", pipeline.vf]
    cmd += [*pipeline.codec_args, "-t", str(seconds), "-f", "null", "-"]
    try:
        r = run_quiet(cmd, timeout=20)
    except subprocess.TimeoutExpired:
        return False, "timeout"
    except OSError as e:
        return False, str(e)
    return r.returncode == 0, r.stderr.decode(errors="ignore")[-500:]


def detect_pipeline(ffmpeg: Path, encoder: str, fps: int, bitrate: int, monitor: int,
                    size: tuple[int, int] | None) -> Pipeline | None:
    for p in build_pipelines(encoder, fps, bitrate, size):
        ok, err = probe_pipeline(ffmpeg, monitor, fps, p)
        log.info("인코더 테스트 %s: %s %s", p.name, "성공" if ok else "실패", "" if ok else err.strip())
        if ok:
            return p
    return None


# --------------------------------------------------------------------------- 조각 목록

@dataclass
class Segment:
    path: Path
    start: float  # 녹화 시작 기준 (초)
    end: float


def _read_rows(list_file: Path) -> list[tuple[str, float, float]]:
    rows: list[tuple[str, float, float]] = []
    try:
        with list_file.open(newline="", encoding="utf-8") as f:
            for row in csv.reader(f):
                if len(row) >= 3:
                    try:
                        rows.append((row[0], float(row[1]), float(row[2])))
                    except ValueError:
                        continue
    except OSError:
        return []
    return rows


def read_segments(seg_dir: Path, list_file: Path) -> list[Segment]:
    """segment 목록 CSV(완료된 조각만 기록됨)를 읽어 녹화 시작 기준 시간으로 정규화."""
    rows = _read_rows(list_file)
    if not rows:
        return []
    base = rows[0][1]
    return [Segment(seg_dir / name, s - base, e - base) for name, s, e in rows]


def run_list_name(run: int) -> str:
    return "segments.csv" if run == 0 else f"segments_{run}.csv"


def read_runs(seg_dir: Path) -> list[tuple[str, float]]:
    """(조각 목록 파일 이름, base) 목록. 첫 run 은 runs.csv 에 없고 base 가 0 이다."""
    return [(run_list_name(0), 0.0), *_read_base_rows(seg_dir / RUNS_FILE)]


def _read_base_rows(path: Path) -> list[tuple[str, float]]:
    out: list[tuple[str, float]] = []
    try:
        with path.open(newline="", encoding="utf-8") as f:
            for row in csv.reader(f):
                if len(row) >= 2:
                    try:
                        out.append((row[0], float(row[1])))
                    except ValueError:
                        continue
    except OSError:
        pass
    return out


def read_all_segments(seg_dir: Path) -> list[Segment]:
    """모든 run 의 조각을 하나의 시간축(첫 run 시작 기준, 끊긴 시간 포함)으로 읽는다."""
    norm: float | None = None
    out: list[Segment] = []
    for name, base in read_runs(seg_dir):
        rows = _read_rows(seg_dir / name)
        if norm is None:
            norm = rows[0][1] if rows else 0.0  # 첫 run 의 시작 (진행 보고 out_time 과 같은 기준)
        out += [Segment(seg_dir / n, base + s - norm, base + e - norm) for n, s, e in rows]
    return out


def gap_durations(segments: list[Segment]) -> dict[Path, float]:
    """녹화가 끊겼다 이어진 곳 바로 앞 조각에 '다음 조각 시작까지'의 길이를 준다 (합칠 때 간격 보존용)."""
    out: dict[Path, float] = {}
    for a, b in zip(segments, segments[1:]):
        if b.start - a.end > GAP_SECONDS:
            out[a.path] = b.start - a.start
    return out


def select_segments(segments: list[Segment], start: float, end: float) -> list[Segment]:
    return [s for s in segments if s.end > start and s.start < end]


# --------------------------------------------------------------------------- 녹화기

@dataclass
class RecorderConfig:
    ffmpeg: Path
    pipeline: Pipeline
    monitor: int = 0
    fps: int = 30
    audio_pipe: str | None = None  # 게임 소리 PCM 이 들어오는 named pipe


@dataclass
class _Progress:
    wall: float = 0.0
    out_time: float = 0.0  # 모든 run 을 잇는 시간축 기준
    started: bool = False


class FfmpegRecorder:
    def __init__(self, cfg: RecorderConfig, work_dir: Path):
        self.cfg = cfg
        self.work_dir = work_dir
        self.seg_dir = work_dir / "segments"
        self.log_file = work_dir / "ffmpeg.log"
        self.proc: subprocess.Popen | None = None
        self._progress = _Progress()
        self._lock = threading.Lock()
        self.started_wall: float | None = None
        self._log_handle = None
        self.run = 0  # 화면 캡처가 끊겨 다시 띄울 때마다 1씩
        self._base: float | None = 0.0  # 이번 run 의 시작 위치. 다시 띄운 run 은 첫 진행 보고 때 정한다
        self._start_number = 0
        self._frames = -1  # 이번 run 에서 마지막으로 본 영상 프레임 수
        self._frames_at: float | None = None  # 프레임 수가 마지막으로 늘어난 시각

    @property
    def list_file(self) -> Path:
        return self.seg_dir / run_list_name(self.run)

    # ------------------------------------------------------------------ control
    def command(self) -> list[str]:
        c = self.cfg
        cmd = [str(c.ffmpeg), "-hide_banner", "-loglevel", "warning", "-nostats",
               "-progress", "pipe:1", "-stats_period", "0.5",
               "-f", "lavfi", "-i", ddagrab_input(c.monitor, c.fps)]
        if c.audio_pipe:
            # 최근 FFmpeg 에서 -thread_queue_size 는 출력 옵션으로만 허용된다.
            cmd += ["-f", "s16le", "-ar", str(AUDIO_RATE),
                    "-ac", str(AUDIO_CHANNELS), "-i", c.audio_pipe]
        if c.pipeline.vf:
            cmd += ["-vf", c.pipeline.vf]
        cmd += c.pipeline.codec_args
        cmd += ["-force_key_frames", f"expr:gte(t,n_forced*{SEGMENT_SECONDS})"]
        cmd += ["-map", "0:v"]
        if c.audio_pipe:
            cmd += ["-map", "1:a", "-c:a", "aac", "-b:a", "160k"]
        cmd += ["-f", "segment", "-segment_time", str(SEGMENT_SECONDS), "-segment_format", "mpegts",
                "-segment_start_number", str(self._start_number),
                "-segment_list", str(self.list_file), "-segment_list_type", "csv",
                str(self.seg_dir / "seg_%05d.ts")]
        return cmd

    def start(self) -> None:
        self.seg_dir.mkdir(parents=True, exist_ok=True)
        # 다시 띄운 run 은 앞 run 의 조각 번호 다음부터 (파일 이름 순서 = 시간 순서)
        nums = [int(p.stem[4:]) for p in self.seg_dir.glob("seg_*.ts") if p.stem[4:].isdigit()]
        self._start_number = max(nums) + 1 if nums else 0
        cmd = self.command()
        log.info("녹화 시작 (run %d): %s", self.run, " ".join(cmd))
        self._log_handle = self.log_file.open("ab")
        proc = popen_low_priority(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._log_handle)
        self.proc = proc
        if self.started_wall is None:
            self.started_wall = time.monotonic()
        threading.Thread(target=self._read_progress, args=(proc, self.run), daemon=True,
                         name="ffmpeg-progress").start()

    def restart(self, audio_pipe: str | None) -> None:
        """화면 캡처가 끊겼을 때: 같은 폴더에 조각을 이어 쓰는 새 FFmpeg 을 띄운다 (먼저 stop() 할 것).

        오디오 헬퍼는 연결이 끊기면 끝나므로 새로 띄운 헬퍼의 pipe 를 넘겨받는다."""
        assert not self.is_running()
        with self._lock:
            self.run += 1
            self._base = None
            self._frames, self._frames_at = -1, None
        self.cfg.audio_pipe = audio_pipe
        self.start()

    def _read_progress(self, proc: subprocess.Popen, run: int) -> None:
        assert proc.stdout
        for raw in proc.stdout:
            line = raw.decode(errors="ignore").strip()
            key, _, value = line.partition("=")
            if key not in ("frame", "out_time_us"):
                continue
            try:
                n = int(value)
            except ValueError:
                continue
            now = time.monotonic()
            with self._lock:
                if run != self.run:
                    return  # 이미 다음 run 으로 넘어감
                if key == "frame":
                    if n > self._frames:
                        self._frames, self._frames_at = n, now
                    continue
                local = n / 1_000_000
                if self._base is None:
                    self._base = self._run_base(now, local)
                self._progress = _Progress(now, self._base + local, True)

    def _run_base(self, now: float, local: float) -> float:
        """다시 띄운 run 의 시작 위치: 앞 run 의 (벽시계 -> 영상 시간) 관계를 이어서 끊긴 시간만큼 뒤로 둔다."""
        p = self._progress
        base = (now - local) - (p.wall - p.out_time) if p.started else 0.0
        base = max(base, p.out_time if p.started else 0.0)  # 앞 run 의 마지막 위치보다 앞설 수는 없다
        try:
            with (self.seg_dir / RUNS_FILE).open("a", newline="", encoding="utf-8") as f:
                csv.writer(f).writerow([run_list_name(self.run), f"{base:.6f}"])
        except OSError:
            log.warning("runs.csv 기록 실패", exc_info=True)
        log.info("녹화 run %d 시작 위치 %.2f초", self.run, base)
        return base

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def video_stalled(self, seconds: float = VIDEO_STALL_SECONDS) -> bool:
        """FFmpeg 은 돌고 있는데 영상 프레임이 seconds 넘게 늘지 않음 (화면 캡처가 죽고 소리만 녹화되는 중)."""
        with self._lock:
            at = self._frames_at
        return at is not None and time.monotonic() - at > seconds

    def video_time_now(self) -> float | None:
        """지금 이 순간이 영상의 몇 초 지점인지 추정."""
        with self._lock:
            p = self._progress
        if not p.started:
            return None
        return p.out_time + (time.monotonic() - p.wall)

    def segments(self) -> list[Segment]:
        return read_all_segments(self.seg_dir)

    def stop(self, timeout: float = 10.0) -> None:
        if self.proc is None:
            return
        if self.proc.poll() is None:
            try:
                assert self.proc.stdin
                self.proc.stdin.write(b"q\n")
                self.proc.stdin.flush()
            except (OSError, ValueError):
                pass
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                log.warning("ffmpeg 가 제때 종료되지 않아 강제 종료합니다")
                self.proc.kill()
                self.proc.wait()
        if self._log_handle:
            self._log_handle.close()
            self._log_handle = None
        log.info("녹화 종료 (exit=%s)", self.proc.returncode)


# --------------------------------------------------------------------------- 조각 합치기

def concat_quote(path: Path) -> str:
    """concat 목록 파일용 따옴표 처리. 작은따옴표는 '\\'' 로 바꿔야 한다 (예: player's recordings)."""
    return "'" + path.as_posix().replace("'", "'\\''") + "'"


def concat_segments(ffmpeg: Path, segments: list[Path], output: Path, timeout: float = 600,
                    durations: dict[Path, float] | None = None) -> bool:
    """조각들을 재인코딩 없이 하나의 mp4로 합친다.

    durations: 조각별 길이 지정 (녹화가 끊겼던 곳의 간격을 보존할 때. gap_durations 참고)."""
    segments = [s for s in segments if s.exists() and s.stat().st_size > 0]
    if not segments:
        return False
    durations = {Path(k).name: v for k, v in (durations or {}).items()}
    list_path = output.with_suffix(".concat.txt")
    with list_path.open("w", encoding="utf-8") as f:
        for i, s in enumerate(segments):
            f.write(f"file {concat_quote(s)}\n")
            if s.name in durations and i + 1 < len(segments):
                f.write(f"duration {durations[s.name]:.6f}\n")
    tmp = output.with_name(output.stem + ".part.mp4")
    cmd = [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
           "-i", str(list_path), "-c", "copy", "-bsf:a", "aac_adtstoasc", "-movflags", "+faststart", str(tmp)]
    try:
        r = run_quiet(cmd, timeout=timeout)
        ok = r.returncode == 0 and tmp.exists()
        if not ok:
            # 오디오가 없는 녹화에서는 bsf 옵션이 실패할 수 있어 한 번 더 시도
            cmd.remove("-bsf:a")
            cmd.remove("aac_adtstoasc")
            r = run_quiet(cmd, timeout=timeout)
            ok = r.returncode == 0 and tmp.exists()
        if ok:
            tmp.replace(output)
        else:
            log.error("조각 합치기 실패: %s", r.stderr.decode(errors="ignore")[-500:])
        return ok
    except subprocess.TimeoutExpired:
        log.error("조각 합치기 시간 초과")
        return False
    finally:
        list_path.unlink(missing_ok=True)


def probe_duration(ffmpeg: Path, video: Path) -> float | None:
    ffprobe = ffmpeg.with_name(ffmpeg.name.replace("ffmpeg", "ffprobe"))
    if ffprobe.exists():
        r = run_quiet([str(ffprobe), "-v", "error", "-show_entries", "format=duration",
                       "-of", "default=nw=1:nk=1", str(video)], timeout=30)
        try:
            return float(r.stdout.decode().strip())
        except ValueError:
            pass
    # ffprobe 가 없으면 ffmpeg 출력에서 Duration 파싱
    r = run_quiet([str(ffmpeg), "-hide_banner", "-i", str(video)], timeout=30)
    import re

    m = re.search(r"Duration: (\d+):(\d+):(\d+\.?\d*)", r.stderr.decode(errors="ignore"))
    if m:
        h, mi, s = m.groups()
        return int(h) * 3600 + int(mi) * 60 + float(s)
    return None


def probe_stream_durations(ffmpeg: Path, video: Path) -> dict[str, float]:
    """스트림 종류별 길이 (예: {"video": 387.1, "audio": 1699.5}). ffprobe 가 없거나 실패하면 빈 dict."""
    ffprobe = ffmpeg.with_name(ffmpeg.name.replace("ffmpeg", "ffprobe"))
    if not ffprobe.exists():
        return {}
    try:
        r = run_quiet([str(ffprobe), "-v", "error", "-show_entries", "stream=codec_type,duration",
                       "-of", "csv=p=0", str(video)], timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    out: dict[str, float] = {}
    for line in r.stdout.decode(errors="ignore").splitlines():
        kind, _, dur = line.strip().partition(",")
        try:
            out.setdefault(kind, float(dur))
        except ValueError:
            continue
    return out


@dataclass
class ReplayClip:
    path: Path
    seek: float  # 클립 안에서 재생을 시작할 위치
    length: float
    extra: dict = field(default_factory=dict)


def build_replay_clip(ffmpeg: Path, segments: list[Segment], death_video_time: float,
                      before: float, after: float, output: Path) -> ReplayClip | None:
    start, end = death_video_time - before, death_video_time + after
    chosen = select_segments(segments, start, end)
    if not chosen:
        return None
    if not concat_segments(ffmpeg, [s.path for s in chosen], output, timeout=30,
                           durations=gap_durations(chosen)):
        return None
    seek = max(0.0, start - chosen[0].start)
    return ReplayClip(output, seek, end - max(start, chosen[0].start))
