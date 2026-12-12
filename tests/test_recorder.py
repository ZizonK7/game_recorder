"""녹화 파이프라인 테스트.

실제 화면 캡처(ddagrab)는 Windows 에서만 되므로, 여기서는 ffmpeg 의 테스트 영상(testsrc)으로
조각 저장 -> 조각 목록 -> 데스 리플레이 클립 -> 최종 합치기 흐름을 검증한다.
"""

import shutil
import time
from pathlib import Path

import pytest

from lolrec.recorder import ffmpeg as rec


def test_target_size():
    assert rec.target_size(1920, 1080, 720) == (1280, 720)
    assert rec.target_size(2560, 1440, 720) == (1280, 720)
    assert rec.target_size(3440, 1440, 720) == (1720, 720)
    assert rec.target_size(1280, 720, 720) is None
    assert rec.target_size(1920, 1080, 0) is None


def test_build_pipelines_order_and_options():
    ps = rec.build_pipelines("auto", 30, 5000, (1280, 720))
    names = [p.name for p in ps]
    assert names[0] == "nvenc-gpu" and names[-1] == "x264"
    assert "amf-gpu" not in names  # 축소가 필요하면 AMF는 CPU 축소 사용
    nv = ps[0]
    assert "scale_cuda=1280:720" in nv.vf
    assert nv.codec_args[nv.codec_args.index("-g") + 1] == "60"
    only_amf = [p.name for p in rec.build_pipelines("amf", 60, 5000, None)]
    assert only_amf == ["amf-gpu", "amf-cpuscale", "x264"]
    # AMF 는 forced_idr 가 없으면 2초 키프레임이 생기지 않아 조각이 나뉘지 않는다
    for p in rec.build_pipelines("amf", 30, 5000, None)[:2]:
        assert p.codec_args[p.codec_args.index("-forced_idr") + 1] == "1"
    assert rec.build_pipelines("nvenc", 30, 5000, None)[0].vf is None


def test_read_and_select_segments(tmp_path):
    lst = tmp_path / "segments.csv"
    lst.write_text("seg_00000.ts,1.4,3.4\nseg_00001.ts,3.4,5.4\nseg_00002.ts,5.4,7.4\nbad\n")
    segs = rec.read_segments(tmp_path, lst)
    assert [round(s.start, 2) for s in segs] == [0.0, 2.0, 4.0]
    assert [s.path.name for s in rec.select_segments(segs, 3.0, 4.5)] == ["seg_00001.ts", "seg_00002.ts"]
    assert rec.read_segments(tmp_path, tmp_path / "missing.csv") == []


FFMPEG = shutil.which("ffmpeg")


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg 없음")
@pytest.mark.parametrize("with_audio", [False, True])
def test_segment_record_replay_and_concat(tmp_path, monkeypatch, with_audio):
    monkeypatch.setattr(rec, "ddagrab_input", lambda monitor, fps: f"testsrc2=size=320x180:rate={fps}:duration=10")
    pipeline = rec.Pipeline("test-x264", "format=yuv420p",
                            ["-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-bf", "0"])
    # 파일을 PCM 입력으로 쓰면 Windows 에서도 실제 오디오 녹화 옵션을 검증할 수 있다.
    audio_path = None
    if with_audio:
        audio_path = tmp_path / "audio.pcm"
        audio_path.write_bytes(bytes(10 * rec.AUDIO_RATE * rec.AUDIO_CHANNELS * 2))
    r = rec.FfmpegRecorder(
        rec.RecorderConfig(Path(FFMPEG), pipeline, fps=15, audio_pipe=str(audio_path) if audio_path else None),
        tmp_path,
    )
    r.start()
    deadline = time.monotonic() + 20
    try:
        assert r.proc is not None
        assert r.proc.wait(timeout=20) == 0, r.log_file.read_text(encoding="utf-8", errors="replace")
        while r.video_time_now() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert r.video_time_now() is not None
    finally:
        r.stop()
    segs = r.segments()
    assert len(segs) >= 4
    assert abs(segs[1].start - rec.SEGMENT_SECONDS) < 0.2

    clip = rec.build_replay_clip(Path(FFMPEG), segs, death_video_time=5.0, before=3.0, after=1.0,
                                 output=tmp_path / "death.mp4")
    assert clip and clip.path.exists()
    assert 0 <= clip.seek < rec.SEGMENT_SECONDS + 0.01
    assert abs(clip.length - 4.0) < 0.01

    out = tmp_path / "video.mp4"
    assert rec.concat_segments(Path(FFMPEG), sorted(r.seg_dir.glob("seg_*.ts")), out)
    dur = rec.probe_duration(Path(FFMPEG), out)
    assert dur is not None and dur >= segs[-1].end - 0.5
    for video in (out, clip.path):
        info = rec.run_quiet([FFMPEG, "-hide_banner", "-i", str(video)], timeout=30).stderr.decode(errors="replace")
        assert "Video: h264" in info
        assert ("Audio: aac" in info) == with_audio


@pytest.mark.skipif(FFMPEG is None or not hasattr(__import__("os"), "mkfifo"), reason="ffmpeg/mkfifo 없음")
def test_record_with_audio_pipe(tmp_path, monkeypatch):
    """Windows named pipe 대신 FIFO 로 오디오 헬퍼를 흉내내 오디오 트랙 포함 녹화를 검증."""
    import os
    import threading

    monkeypatch.setattr(rec, "ddagrab_input", lambda monitor, fps: f"testsrc2=size=320x180:rate={fps}")
    fifo = tmp_path / "audio.pipe"
    os.mkfifo(fifo)
    stop = threading.Event()

    def helper():
        chunk = b"\x00\x00" * rec.AUDIO_CHANNELS * (rec.AUDIO_RATE // 50)  # 20ms 무음
        try:
            with open(fifo, "wb", buffering=0) as f:
                while not stop.is_set():
                    f.write(chunk)
                    time.sleep(0.02)
        except (BrokenPipeError, ValueError):
            pass  # ffmpeg 가 끝나면 pipe 가 닫힘 (실제 헬퍼도 이때 종료)

    t = threading.Thread(target=helper, daemon=True)
    t.start()
    pipeline = rec.Pipeline("test-x264", "format=yuv420p", ["-c:v", "libx264", "-preset", "ultrafast"])
    r = rec.FfmpegRecorder(rec.RecorderConfig(Path(FFMPEG), pipeline, fps=15, audio_pipe=str(fifo)), tmp_path)
    r.start()
    time.sleep(3)
    r.stop()
    stop.set()
    out = tmp_path / "video.mp4"
    assert rec.concat_segments(Path(FFMPEG), sorted(r.seg_dir.glob("seg_*.ts")), out)
    info = rec.run_quiet([FFMPEG, "-hide_banner", "-i", str(out)]).stderr.decode()
    assert "Audio: aac" in info and "Video: h264" in info


def test_concat_quote():
    assert rec.concat_quote(Path("/a/b.ts")) == "'/a/b.ts'"
    assert rec.concat_quote(Path("/player's recordings/seg.ts")) == r"'/player'\''s recordings/seg.ts'"


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg 없음")
def test_concat_in_folder_with_quote(tmp_path):
    folder = tmp_path / "player's recordings"
    folder.mkdir()
    segs = []
    for i in range(2):
        seg = folder / f"seg_{i:05d}.ts"
        rec.run_quiet([FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                       "testsrc2=size=160x90:rate=10", "-t", "1", "-c:v", "libx264", "-preset", "ultrafast",
                       "-f", "mpegts", str(seg)], timeout=30)
        assert seg.exists()
        segs.append(seg)
    out = folder / "video.mp4"
    assert rec.concat_segments(Path(FFMPEG), segs, out)
    assert out.exists()


def test_read_all_segments_keeps_gap_between_runs(tmp_path):
    (tmp_path / "segments.csv").write_text("seg_00000.ts,1.4,3.4\nseg_00001.ts,3.4,5.0\n", encoding="utf-8")
    (tmp_path / "segments_1.csv").write_text("seg_00002.ts,0.0,2.0\nseg_00003.ts,2.0,4.0\n", encoding="utf-8")
    (tmp_path / rec.RUNS_FILE).write_text("segments_1.csv,20.0\n", encoding="utf-8")
    segs = rec.read_all_segments(tmp_path)
    assert [s.path.name for s in segs] == [f"seg_{i:05d}.ts" for i in range(4)]
    assert [(round(s.start, 3), round(s.end, 3)) for s in segs] == [(0, 2), (2, 3.6), (18.6, 20.6), (20.6, 22.6)]
    # 끊긴 곳 바로 앞 조각만 다음 조각 시작까지 늘린다
    assert rec.gap_durations(segs) == {tmp_path / "seg_00001.ts": pytest.approx(16.6)}
    # runs.csv 가 없던 예전 녹화는 그대로
    (tmp_path / rec.RUNS_FILE).unlink()
    assert len(rec.read_all_segments(tmp_path)) == 2


def test_video_stall_detected_from_progress(tmp_path, monkeypatch):
    """화면 캡처가 죽으면 FFmpeg 은 소리만 녹화하며 frame= 이 멈춘다 -> video_stalled."""
    pipeline = rec.Pipeline("x", None, [])
    r = rec.FfmpegRecorder(rec.RecorderConfig(Path("ffmpeg"), pipeline), tmp_path)

    class FakeProc:
        stdout = [b"frame=0\n", b"out_time_us=N/A\n", b"frame=30\n", b"out_time_us=1000000\n"]

    now = [100.0]
    monkeypatch.setattr(rec.time, "monotonic", lambda: now[0])
    assert not r.video_stalled()  # 진행 보고 전
    r._read_progress(FakeProc(), 0)
    assert r.video_time_now() == pytest.approx(1.0)
    now[0] += rec.VIDEO_STALL_SECONDS - 1
    assert not r.video_stalled()
    now[0] += 2
    assert r.video_stalled()
    # 지난 run 의 진행 보고는 무시
    r.run = 1
    FakeProc.stdout = [b"frame=999\n"]
    r._read_progress(FakeProc(), 0)
    assert r.video_stalled()


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg 없음")
def test_restart_continues_segments_and_keeps_gap(tmp_path, monkeypatch):
    """화면 캡처가 끊겨 다시 띄우면 조각 번호를 이어 쓰고, 합친 영상에 끊긴 시간이 그대로 남는다.

    realtime: 실제 화면 캡처처럼 실시간으로 (시작 위치를 벽시계로 맞추므로)."""
    monkeypatch.setattr(rec, "ddagrab_input", lambda monitor, fps: f"testsrc2=size=160x90:rate={fps}:duration=4,realtime")
    pipeline = rec.Pipeline("test-x264", "format=yuv420p",
                            ["-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-bf", "0"])
    r = rec.FfmpegRecorder(rec.RecorderConfig(Path(FFMPEG), pipeline, fps=15), tmp_path)
    r.start()
    assert r.proc.wait(timeout=20) == 0
    r.stop()
    first = r.segments()
    assert first and first[-1].end == pytest.approx(4.0, abs=0.2)
    time.sleep(2.0)  # 화면 캡처가 끊겨 있던 시간
    r.restart(None)
    assert r.proc.wait(timeout=20) == 0
    r.stop()
    segs = r.segments()
    names = [s.path.name for s in segs]
    assert names == sorted(names) and len(set(names)) == len(names) and len(segs) > len(first)
    assert sorted(p.name for p in r.seg_dir.glob("seg_*.ts")) == names
    second = segs[len(first)]
    assert second.start - first[-1].end > 1.5  # 끊긴 시간이 시간축에 남는다
    out = tmp_path / "video.mp4"
    assert rec.concat_segments(Path(FFMPEG), [s.path for s in segs], out, durations=rec.gap_durations(segs))
    dur = rec.probe_duration(Path(FFMPEG), out)
    assert dur == pytest.approx(segs[-1].end, abs=0.3)
    # 끊긴 곳에 걸친 데스 리플레이도 같은 시간축
    clip = rec.build_replay_clip(Path(FFMPEG), segs, death_video_time=second.start + 1.0, before=3.0, after=1.0,
                                 output=tmp_path / "death.mp4")
    assert clip is not None
    clip_dur = rec.probe_duration(Path(FFMPEG), clip.path)
    assert clip_dur >= clip.seek + clip.length - 0.3
