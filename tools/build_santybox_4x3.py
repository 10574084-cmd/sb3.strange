#!/usr/bin/env python3
"""Build 4:3 Scratch-compatible editions of Santybox - Strange.\n\nThis build is automatically published to the wenkaa release.

The original archive is read-only. The 4:3 edition compresses horizontal
positions from 640px to 480px while preserving original vertical positions,
sprite sizes, scripts, visibility states, and layer ordering.
The high-compression edition transcodes WAV assets to high-quality LAME VBR
q=0 MP3; a separate lossless edition retains every original WAV byte.
"""
import argparse
import copy
import hashlib
import json
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

SCALE = 0.75
FFMPEG_BIN = shutil.which("ffmpeg")
if not FFMPEG_BIN:
    try:
        import imageio_ffmpeg
        FFMPEG_BIN = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as error:
        raise RuntimeError("FFmpeg binary not found; install imageio-ffmpeg.") from error
COORDINATE_INPUTS = {
    # Only horizontal coordinates are compressed for the narrower 4:3 stage.
    "motion_gotoxy": ("X",),
    "motion_glidesecstoxy": ("X",),
    "motion_setx": ("X",),
    "motion_changexby": ("DX",),
}
def scale_number(value, factor=SCALE):
    number = round(float(value) * factor, 4)
    if abs(number - round(number)) < 1e-9:
        return str(int(round(number)))
    return str(number).rstrip("0").rstrip(".")


def scale_shadow_literals(value, factor=SCALE):
    """Scale numeric primitive shadows only, leaving connected reporters intact."""
    if isinstance(value, list):
        if len(value) >= 2 and value[0] == 4 and isinstance(value[1], str):
            try:
                return [
                    value[0],
                    scale_number(value[1], factor),
                    *[scale_shadow_literals(item, factor) for item in value[2:]],
                ]
            except (ValueError, TypeError):
                pass
        return [scale_shadow_literals(item, factor) for item in value]
    if isinstance(value, dict):
        return {key: scale_shadow_literals(item, factor) for key, item in value.items()}
    return value


def fit_project_to_4x3(project):
    """Adapt the source 640x360 layout to Scratch's 480x360 stage.

    Only horizontal positions and X-axis movement distances are compressed
    to 75%. Preserve original Y positions, sprite sizes, size-changing blocks,
    visibility states, all scripts (including Preview loops), and layer order.
    """
    scaled_targets = 0
    scaled_blocks = 0
    config_updates = 0

    for target in project.get("targets", []):
        if not target.get("isStage"):
            if isinstance(target.get("x"), (int, float)):
                target["x"] = round(target["x"] * SCALE, 4)
            # Deliberately preserve Y and size from the original source.
            scaled_targets += 1

        # X is used by the source project as a global position variable.
        for variable in target.get("variables", {}).values():
            if (
                len(variable) >= 2
                and str(variable[0]).strip().lower() == "x"
                and isinstance(variable[1], (int, float))
            ):
                variable[1] = round(variable[1] * SCALE, 4)

        for block in target.get("blocks", {}).values():
            opcode = block.get("opcode", "")
            inputs = block.get("inputs", {})
            changed = False

            for input_name in COORDINATE_INPUTS.get(opcode, ()):
                if input_name in inputs:
                    inputs[input_name] = scale_shadow_literals(inputs[input_name], SCALE)
                    changed = True

            if changed:
                scaled_blocks += 1

        # Update TurboWarp's saved stage configuration only. Do not rewrite
        # costumes, visibility, layerOrder, or any Preview sprite scripts.
        for comment in target.get("comments", {}).values():
            text = comment.get("text", "")
            marker = "// _twconfig_"
            if marker in text:
                before_marker = text.split(marker, 1)[0].rstrip()
                lines = before_marker.splitlines()
                try:
                    json.loads(lines[-1])
                    prefix = "\n".join(lines[:-1]).rstrip()
                except (ValueError, IndexError):
                    prefix = before_marker
                config = {"width": 480, "height": 360}
                comment["text"] = (
                    prefix
                    + "\n"
                    + json.dumps(config, separators=(",", ":"))
                    + " "
                    + marker
                )
                config_updates += 1

    return scaled_targets, scaled_blocks, config_updates


def verify_project_archive(path, project, expected_sound_format=None):
    with zipfile.ZipFile(path, "r") as archive:
        bad = archive.testzip()
        if bad:
            raise RuntimeError(f"{path.name}: CRC check failed at {bad}")

        names = set(archive.namelist())
        parsed = json.loads(archive.read("project.json").decode("utf-8-sig"))
        image_refs = {
            costume.get("md5ext")
            for target in parsed.get("targets", [])
            for costume in target.get("costumes", [])
        }
        sound_refs = {
            sound.get("md5ext")
            for target in parsed.get("targets", [])
            for sound in target.get("sounds", [])
        }
        missing_images = sorted(ref for ref in image_refs if ref not in names)
        missing_sounds = sorted(ref for ref in sound_refs if ref not in names)
        if missing_images or missing_sounds:
            raise RuntimeError(
                f"{path.name}: missing {len(missing_images)} images and "
                f"{len(missing_sounds)} sounds"
            )
        if expected_sound_format:
            formats = {
                sound.get("dataFormat")
                for target in parsed.get("targets", [])
                for sound in target.get("sounds", [])
            }
            if formats != {expected_sound_format}:
                raise RuntimeError(f"Unexpected sound formats: {formats}")
        return len(image_refs), len(sound_refs), len(names)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()

    source = args.source
    output_dir = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    if not zipfile.is_zipfile(source):
        raise RuntimeError("Source asset is not an SB3/ZIP archive.")

    with zipfile.ZipFile(source, "r") as archive:
        bad = archive.testzip()
        if bad:
            raise RuntimeError(f"Source ZIP CRC check failed at {bad}")
        source_files = {
            name: archive.read(name)
            for name in archive.namelist()
            if not name.endswith("/")
        }

    if "project.json" not in source_files:
        raise RuntimeError("Source has no root project.json.")

    original_project = json.loads(source_files["project.json"].decode("utf-8-sig"))
    project_4x3 = copy.deepcopy(original_project)
    scaled_targets, scaled_blocks, config_updates = fit_project_to_4x3(project_4x3)

    # The 4:3 lossless edition keeps every original media byte unchanged.
    lossless_files = {
        name: data for name, data in source_files.items() if name != "project.json"
    }
    lossless_project_bytes = json.dumps(
        project_4x3, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    lossless_path = output_dir / "Santybox-Strange-Scratch-4x3-Lossless.sb3"
    with zipfile.ZipFile(
        lossless_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        archive.writestr("project.json", lossless_project_bytes)
        for name, data in lossless_files.items():
            archive.writestr(name, data)

    # High-quality audio transcode for the recommended small/fast edition.
    optimized_project = copy.deepcopy(project_4x3)
    converted_assets = {}
    original_wav_bytes = 0
    mp3_bytes = 0

    wav_assets = {
        name: data
        for name, data in source_files.items()
        if name.lower().endswith(".wav")
    }

    with tempfile.TemporaryDirectory(prefix="santybox-mp3-") as temp:
        temp_dir = Path(temp)

        for old_name, wav_bytes in wav_assets.items():
            original_wav_bytes += len(wav_bytes)
            input_path = temp_dir / old_name
            output_path = temp_dir / (old_name[:-4] + ".mp3")
            input_path.write_bytes(wav_bytes)

            command = [
                FFMPEG_BIN,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(input_path),
                "-map_metadata",
                "-1",
                "-vn",
                "-c:a",
                "libmp3lame",
                "-q:a",
                "0",
                "-ar",
                "44100",
                str(output_path),
            ]
            subprocess.run(command, check=True)
            mp3_bytes_data = output_path.read_bytes()
            digest = hashlib.md5(mp3_bytes_data).hexdigest()
            new_name = digest + ".mp3"
            converted_assets[old_name] = (new_name, mp3_bytes_data)
            mp3_bytes += len(mp3_bytes_data)

    updated_sound_refs = 0
    for target in optimized_project.get("targets", []):
        for sound in target.get("sounds", []):
            old_name = sound.get("md5ext")
            if old_name not in converted_assets:
                continue
            new_name, _ = converted_assets[old_name]
            sound["assetId"] = new_name[:-4]
            sound["dataFormat"] = "mp3"
            sound["md5ext"] = new_name
            updated_sound_refs += 1

    optimized_files = {
        name: data
        for name, data in source_files.items()
        if name != "project.json" and not name.lower().endswith(".wav")
    }
    for new_name, data in converted_assets.values():
        optimized_files[new_name] = data

    optimized_project_bytes = json.dumps(
        optimized_project, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    optimized_path = output_dir / "Santybox-Strange-Scratch-4x3-Optimized.sb3"
    with zipfile.ZipFile(
        optimized_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        archive.writestr("project.json", optimized_project_bytes)
        for name, data in optimized_files.items():
            archive.writestr(name, data)

    # Decomp package: readable project JSON and all optimized media separated.
    decomp_path = output_dir / "Santybox-Strange-Decomp-4x3-Optimized.zip"
    image_refs = {
        costume.get("md5ext")
        for target in optimized_project.get("targets", [])
        for costume in target.get("costumes", [])
    }
    sound_refs = {
        sound.get("md5ext")
        for target in optimized_project.get("targets", [])
        for sound in target.get("sounds", [])
    }

    with zipfile.ZipFile(
        decomp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        root = "Santybox-Strange-4x3-Decomp/"
        archive.writestr(
            root + "project.json",
            json.dumps(optimized_project, ensure_ascii=False, indent=2),
        )
        for name, data in optimized_files.items():
            if name != "project.json":
                archive.writestr(root + name, data)
        readme = [
            "# Santybox - Strange — 4:3 Decomp Edition",
            "",
            "- Stage: 480 x 360 (4:3).",
            "- Stage: 480 x 360 (4:3); horizontal positions and X-axis movement are scaled to 75%.",
            "- Original vertical positions, vertical motion, and sprite sizes are preserved.",
            "- Original sprite visibility, all scripts and loops, and layer ordering are preserved.",
            "- SVG image bytes preserved unchanged.",
            "- Sounds converted from WAV to high-quality LAME VBR q=0 MP3 to reduce size.",
            "- MP3 conversion is lossy; the separate Scratch 4:3 Lossless edition retains the original WAV files.",
            f"- Targets: {len(optimized_project.get('targets', []))}",
            f"- Images: {len(image_refs)}",
            f"- Sounds: {len(sound_refs)}",
            "",
            "See assets-list.txt for all referenced media.",
        ]
        archive.writestr(root + "README.md", "\n".join(readme) + "\n")
        archive.writestr(
            root + "assets-list.txt",
            "\n".join(sorted(image_refs | sound_refs)) + "\n",
        )

    lossless_stats = verify_project_archive(lossless_path, project_4x3, "wav")
    optimized_stats = verify_project_archive(optimized_path, optimized_project, "mp3")
    with zipfile.ZipFile(decomp_path, "r") as archive:
        bad = archive.testzip()
        if bad:
            raise RuntimeError(f"Decomp ZIP CRC check failed at {bad}")

    if len(original_project.get("targets", [])) != len(optimized_project.get("targets", [])):
        raise RuntimeError("Target count changed unexpectedly.")
    if len(image_refs) != 541 or len(sound_refs) != 70:
        raise RuntimeError(
            f"Unexpected asset count: images={len(image_refs)}, sounds={len(sound_refs)}"
        )

    report = [
        "SANTYBOX - STRANGE 4:3 BUILD",
        "============================",
        f"Original source: {source.name}",
        f"Targets preserved: {len(optimized_project.get('targets', []))}",
        f"Images preserved: {len(image_refs)} (SVG bytes unchanged)",
        f"Sounds preserved: {len(sound_refs)} (MP3 edition, q=0)",
        "Stage: 480 x 360 (4:3)",
        "Composition: horizontal fit from 640 x 360 to 480 x 360; original vertical layout and sprite sizes preserved",
        f"Targets transformed: {scaled_targets}",
        f"Blocks adjusted: {scaled_blocks}",
        f"TurboWarp config comments updated: {config_updates}",
        "Preview: all original scripts and loops preserved.",
        "Layer order and visibility states preserved for all sprites.",
        "Layout: X positions and horizontal motion scaled to 75%; original Y positions and sprite sizes preserved.",
        f"Sound references updated: {updated_sound_refs}",
        f"Original WAV bytes: {original_wav_bytes:,}",
        f"MP3 bytes: {mp3_bytes:,}",
        f"Lossless 4:3 SB3 bytes: {lossless_path.stat().st_size:,}",
        f"Optimized 4:3 SB3 bytes: {optimized_path.stat().st_size:,}",
        f"Decomp ZIP bytes: {decomp_path.stat().st_size:,}",
        f"Lossless ZIP entries verified: {lossless_stats[2]}",
        f"Optimized ZIP entries verified: {optimized_stats[2]}",
        "All referenced assets are present.",
        "Both SB3 files and the Decomp ZIP passed ZIP integrity checks.",
        "Note: the optimized edition uses lossy MP3 audio; use the Lossless edition for original WAV audio.",
    ]
    (output_dir / "Inspection-4x3.txt").write_text(
        "\n".join(report) + "\n", encoding="utf-8"
    )

    for path in (lossless_path, optimized_path, decomp_path):
        print(f"{path.name}: {path.stat().st_size:,} bytes")
    print("\n".join(report))


if __name__ == "__main__":
    main()
