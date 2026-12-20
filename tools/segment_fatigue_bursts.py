# encoding: utf-8
"""Segment fatigue bursts into shots and predict five phase timestamps."""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd


ROOT = Path(r"C:\Users\kore\Documents\Codex\2026-09-14\https-github-com-koreever66-kineshoot-initial")
PHASE_MODULE = ROOT / "outputs/video_verification/imu_features/phase_recognition_validation.py"
TRAIN_LABELS = ROOT / "outputs/video_verification/imu_features/imu_training_labels_20261003.csv"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--session-json", required=True)
    parser.add_argument("--capture-dir", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--capture-offset", type=int, default=0)
    return parser.parse_args()


def load_phase_module():
    spec = importlib.util.spec_from_file_location("phase_recognition_validation", PHASE_MODULE)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load phase model module")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_session(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if "sessions" in data:
        fatigue = [item for item in data["sessions"] if item.get("sessionType") == "fatigue"]
        if not fatigue:
            raise SystemExit("no fatigue session in archive")
        return fatigue[0]
    if data.get("sessionType") != "fatigue":
        raise SystemExit("session is not fatigue")
    return data


def group_bursts(session: dict) -> list[list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for record in session.get("records", []):
        burst_id = record.get("burstId") or f"legacy-{record.get('burstNo', 1)}"
        grouped.setdefault(burst_id, []).append(record)
    return [
        sorted(records, key=lambda row: row.get("shotInBurst", 0))
        for _, records in sorted(grouped.items(), key=lambda item: item[1][0].get("burstNo", 0))
    ]


def read_capture(path: Path) -> pd.DataFrame:
    frame = pd.read_csv(path)
    first_us = int(frame["timestamp_us"].iloc[0])
    frame["time_s"] = (frame["timestamp_us"] - first_us) / 1_000_000.0
    frame["gyro_mag"] = np.sqrt(
        frame["gx_dps"] ** 2 + frame["gy_dps"] ** 2 + frame["gz_dps"] ** 2
    )
    frame["gyro_smooth"] = frame["gyro_mag"].rolling(15, center=True, min_periods=1).median()
    return frame


def nearest_index(frame: pd.DataFrame, time_s: float) -> int:
    return int((frame["time_s"] - time_s).abs().idxmin())


def refine_segment(frame: pd.DataFrame, marker_start: float, marker_end: float) -> tuple[float, float, str]:
    baseline = float(np.percentile(frame["gyro_smooth"], 20))
    threshold = max(25.0, baseline + 15.0)
    active = frame["gyro_smooth"].to_numpy() >= threshold
    times = frame["time_s"].to_numpy()

    start_lo = nearest_index(frame, max(0.0, marker_start - 0.6))
    start_hi = nearest_index(frame, min(float(times[-1]), marker_start + 0.6))
    end_lo = nearest_index(frame, max(0.0, marker_end - 1.0))
    end_hi = nearest_index(frame, min(float(times[-1]), marker_end + 0.3))

    start_candidates = np.where(active[start_lo : start_hi + 1])[0]
    end_candidates = np.where(active[end_lo : end_hi + 1])[0]
    status = "predicted"
    if len(start_candidates):
        start_time = float(times[start_lo + int(start_candidates[0])])
    else:
        start_time = marker_start
        status = "start_marker_only"
    if len(end_candidates):
        end_time = float(times[end_lo + int(end_candidates[-1])])
    else:
        end_time = marker_end
        status = "end_marker_only"
    if end_time <= start_time:
        start_time = marker_start
        end_time = max(marker_end, start_time + 0.2)
        status = "marker_fallback"
    return start_time, end_time, status


def build_training_windows(prv) -> tuple[np.ndarray, list[str]]:
    rows = list(csv.DictReader(TRAIN_LABELS.open(encoding="utf-8-sig", newline="")))
    windows: list[dict[str, object]] = []
    for row in rows:
        if row.get("action") != "shot":
            continue
        intervals = prv.interval_from_row(row)
        if intervals is None:
            continue
        aligned = pd.read_csv(prv.aligned_path(row))
        for phase in prv.PHASES:
            start, end = intervals[phase]
            for center, width in prv.window_centers(start, end):
                window = prv.slice_interval(aligned, center - width / 2.0, center + width / 2.0)
                if len(window) < 5:
                    continue
                windows.append(
                    {
                        "player_id": row["player_id"],
                        "shot_no": row["shot_no"],
                        "phase": phase,
                        "features": prv.interval_features(window).tolist(),
                    }
                )
    matrix = np.asarray([item["features"] for item in windows], dtype=np.float64)
    matrix = prv.record_normalize(windows, matrix)
    matrix, _ = prv.standardize(matrix, matrix)
    labels = [str(item["phase"]) for item in windows]
    return matrix, labels


def predict_phase_times(prv, train_x: np.ndarray, train_y: list[str], frame: pd.DataFrame,
                        start: float, end: float) -> dict[str, float | str]:
    duration = end - start
    if duration <= 0.2:
        return {"phase_status": "segment_too_short"}
    count = max(4, min(40, int(duration / 0.10)))
    windows = []
    centers = []
    for center, width in prv.window_centers(start, end, count=count):
        window = prv.slice_interval(frame, center - width / 2.0, center + width / 2.0)
        if len(window) < 5:
            continue
        windows.append(
            {
                "player_id": "fatigue",
                "shot_no": "1",
                "features": prv.interval_features(window).tolist(),
            }
        )
        centers.append(center)
    if len(windows) < 3:
        return {"phase_status": "too_few_windows"}
    test_x = np.asarray([item["features"] for item in windows], dtype=np.float64)
    test_x = prv.record_normalize(windows, test_x)
    _, test_x = prv.standardize(train_x, test_x)
    scores = prv.knn_scores(train_x, train_y, test_x, prv.PHASES, k=5)
    ordered = prv.order_constrained_predictions(
        scores,
        [("fatigue", "1")] * len(windows),
        prv.PHASES,
    )

    def first_time(target: str) -> float | None:
        for center, phase in zip(centers, ordered):
            if phase == target:
                return float(center)
        return None

    shot_start = start
    dip = first_time("lift")
    release_point = first_time("release")
    release_instant = first_time("follow_through")
    finish = end
    status = "predicted"
    if dip is None or release_point is None or release_instant is None:
        status = "phase_partial"
    return {
        "shot_start_s": shot_start,
        "dip_start_s": dip,
        "release_point_s": release_point,
        "release_instant_s": release_instant,
        "finish_s": finish,
        "phase_status": status,
    }


def main() -> int:
    args = parse_args()
    session = load_session(Path(args.session_json))
    bursts = group_bursts(session)
    capture_dir = Path(args.capture_dir)
    prv = load_phase_module()
    train_x, train_y = build_training_windows(prv)

    output_rows: list[dict[str, object]] = []
    for burst in bursts:
        burst_no = int(burst[0].get("burstNo") or 1)
        capture_path = capture_dir / f"capture_{burst_no + args.capture_offset:03d}.csv"
        if not capture_path.exists():
            for shot in burst:
                output_rows.append({**shot, "segmentation_status": "missing_capture"})
            continue
        frame = read_capture(capture_path)
        marker_pairs_ok = all(
            shot.get("startMarkerTimeSeconds") is not None
            and shot.get("endMarkerTimeSeconds") is not None
            for shot in burst
        )
        if not marker_pairs_ok:
            for shot in burst:
                output_rows.append({**shot, "segmentation_status": "marker_incomplete"})
            continue

        for shot in burst:
            start_marker = float(shot["startMarkerTimeSeconds"])
            end_marker = float(shot["endMarkerTimeSeconds"])
            start, end, refine_status = refine_segment(frame, start_marker, end_marker)
            phase = predict_phase_times(prv, train_x, train_y, frame, start, end)
            output_rows.append(
                {
                    "burst_id": shot.get("burstId"),
                    "burst_no": burst_no,
                    "shot_in_burst": shot.get("shotInBurst"),
                    "shot_no": shot.get("shotNo"),
                    "shot_result": shot.get("shotResult"),
                    "data_validity": shot.get("dataValidity"),
                    "capture_file": str(capture_path),
                    "marker_start_s": start_marker,
                    "marker_end_s": end_marker,
                    "segment_start_s": start,
                    "segment_end_s": end,
                    "segmentation_status": refine_status if phase.get("phase_status") == "predicted" else str(phase.get("phase_status")),
                    **phase,
                }
            )

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8-sig", newline="") as handle:
        fieldnames = sorted({key for row in output_rows for key in row})
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(output_rows)
    print(output_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
