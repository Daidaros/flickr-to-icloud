#!/usr/bin/env python3
"""
Embed Flickr account-export JSON sidecars into image/video files for Apple Photos / iCloud.

Reads photo_<id>.json metadata and writes EXIF / IPTC / XMP using ExifTool.
Copies each media file to an output tree before modifying (originals stay untouched).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Any

__version__ = "1.0.0"

# Synthetic key when a photo is not in any Flickr album
SIN_ALBUM_ID = "__sin_album__"

# Flickr filename shapes:
# - {photo_id}_{secret}_o.ext with hex secret (letters a–f) -> id is the first number
# - {prefix}_{photo_id}_o.ext with both numbers and no letters in secret -> id is the second number
#   (e.g. 1313_5093744161_o.jpg, 2_337945361_o.jpg)
# - {slug}_{photo_id}_o.ext -> id is the last _<digits>_o before the extension
RE_ID_SECRET_O = re.compile(r"^(\d+)_([a-f0-9]+)_o\.([^.]+)$", re.I)
RE_SLUG_ID_O = re.compile(r"_(\d+)_o\.([^.]+)$", re.I)
RE_VIDEO = re.compile(r"_(\d+)\.(mov|mpg|avi|mp4|m4v)$", re.I)

FLICKR_ROTATION_TO_EXIF_ORIENTATION = {
    0: "1",
    90: "6",
    180: "3",
    270: "8",
}


def extract_photo_id(filename: str) -> str | None:
    m = RE_ID_SECRET_O.match(filename)
    if m:
        a, b = m.group(1), m.group(2)
        if any(c in "abcdefABCDEF" for c in b):
            return a
        if b.isdigit() and a.isdigit():
            # ``2_337945361``, ``1313_5093744161``: short prefix + longer id → second number is photo id.
            # ``6001440410_0177687187``: both long numeric → Flickr uses photo id first (matches JSON).
            if len(a) <= 4 and len(b) > len(a):
                return b
            return a
        return a
    m = RE_SLUG_ID_O.search(filename)
    if m:
        return m.group(1)
    m = RE_VIDEO.search(filename)
    if m:
        return m.group(1)
    return None


def flickr_date_to_exif(date_taken: str) -> str:
    """Flickr 'YYYY-MM-DD HH:MM:SS' -> EXIF date form 'YYYY:MM:DD HH:MM:SS'."""
    date_taken = date_taken.strip()
    if not date_taken:
        return ""
    if " " in date_taken:
        d, t = date_taken.split(" ", 1)
        return f"{d.replace('-', ':')} {t}"
    return date_taken.replace("-", ":")


def geo_millionths_to_decimal(s: str) -> float:
    return int(s) / 1_000_000.0


def sanitize_folder_name(name: str, max_len: int = 120) -> str:
    """Folder name safe on macOS / POSIX (no slash, NUL, or colon)."""
    bad = '/\\\0:'
    s = name.strip()
    if not s:
        return "_sin_album"
    for c in bad:
        s = s.replace(c, "-")
    s = re.sub(r"\s+", " ", s).strip()
    if not s or s in {".", ".."}:
        return "_sin_album"
    return s[:max_len]


def album_titles_from_json(data: dict[str, Any]) -> list[str]:
    raw = data.get("albums") or []
    titles: list[str] = []
    if not isinstance(raw, list):
        return titles
    for item in raw:
        if isinstance(item, dict):
            t = str(item.get("title") or "").strip()
            if t:
                titles.append(t)
    return titles


def parse_flickr_date_to_date(s: str) -> date | None:
    """Parse Flickr ``date_taken`` / ``date_imported`` (date portion)."""
    if not s or not str(s).strip():
        return None
    s = str(s).strip().split()[0]
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None


def best_calendar_date_for_sorting(data: dict[str, Any]) -> date | None:
    for key in ("date_taken", "date_imported"):
        d = parse_flickr_date_to_date(str(data.get(key) or ""))
        if d is not None:
            return d
    return None


def album_entries_for_photo(data: dict[str, Any], album_mode: str) -> list[tuple[str, str]]:
    """
    Album targets for path placement: list of (flickr_album_id, title).

    Uses album ``id`` so two sets with the same title stay distinct.
    """
    raw = data.get("albums") or []
    entries: list[tuple[str, str]] = []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            aid = str(item.get("id") or "").strip()
            title = str(item.get("title") or "").strip()
            if not title:
                title = aid or "_sin_titulo"
            if not aid:
                aid = "missing-id-" + sanitize_folder_name(title)[:40]
            entries.append((aid, title))
    if not entries:
        return [(SIN_ALBUM_ID, "_sin_album")]
    if album_mode == "first":
        return [entries[0]]
    return entries


def build_album_folder_name_by_id(
    to_process: list[str],
    json_by_id: dict[str, Path],
    album_mode: str,
) -> dict[str, str]:
    """
    Map each Flickr album id to a folder name ``YYYY.MM.DD <album title>``.

    The date is the earliest calendar day among photos assigned to that album
    (same rules as ``album_entries_for_photo`` / ``album_mode``).
    """
    min_date: dict[str, date] = {}
    id_title: dict[str, str] = {}

    for pid in to_process:
        data = json.loads(json_by_id[pid].read_text(encoding="utf-8"))
        cal = best_calendar_date_for_sorting(data)
        for aid, title in album_entries_for_photo(data, album_mode):
            id_title.setdefault(aid, title)
            if cal is None:
                continue
            if aid not in min_date:
                min_date[aid] = cal
            else:
                min_date[aid] = min(min_date[aid], cal)

    fallback = date(1970, 1, 1)
    out: dict[str, str] = {}
    for aid, title in id_title.items():
        d = min_date.get(aid, fallback)
        prefix = d.strftime("%Y.%m.%d")
        if aid == SIN_ALBUM_ID:
            folder = f"{prefix} _sin_album"
        else:
            safe = sanitize_folder_name(title)
            folder = f"{prefix} {safe}"
        if len(folder) > 200:
            folder = folder[:200].rstrip()
        out[aid] = folder
    return out


def destination_paths_for_photo(
    out_root: Path,
    root: Path,
    src: Path,
    data: dict[str, Any],
    *,
    by_album: bool,
    album_mode: str,
    album_folder_by_id: dict[str, str] | None,
) -> list[Path]:
    """
    Return one or more output paths for this photo.

    Default mirrors ``data-download-*`` under ``out_root``.
    With ``by_album``, files go under ``out_root/<YYYY.MM.DD title>/<filename>``.
    """
    if not by_album:
        return [out_root / src.relative_to(root)]

    assert album_folder_by_id is not None
    name = src.name
    out: list[Path] = []
    for aid, _ in album_entries_for_photo(data, album_mode):
        folder = album_folder_by_id[aid]
        out.append(out_root / folder / name)
    return out


def build_exiftool_command(dst: Path, data: dict[str, Any], apply_rotation: bool) -> list[str]:
    """Build exiftool argv for ``dst`` (path may use .mov temporarily for mislabeled QuickTime)."""
    date_exif = flickr_date_to_exif(str(data.get("date_taken") or ""))
    name = str(data.get("name") or "").strip()
    description = str(data.get("description") or "").strip()
    photopage = str(data.get("photopage") or "").strip()

    cmd: list[str] = [
        "exiftool",
        "-m",
        "-q",
        "-q",
        "-overwrite_original",
        "-charset",
        "filename=UTF8",
        "-codedcharacterset=utf8UTF8",
    ]

    ext = dst.suffix.lower()
    is_video = ext in {".mov", ".mpg", ".avi", ".mp4", ".m4v"}

    if date_exif:
        if is_video:
            cmd += [
                f"-CreateDate={date_exif}",
                f"-ModifyDate={date_exif}",
                f"-MediaCreateDate={date_exif}",
                f"-MediaModifyDate={date_exif}",
                f"-TrackCreateDate={date_exif}",
                f"-QuickTime:CreateDate={date_exif}",
                f"-QuickTime:ModifyDate={date_exif}",
            ]
        else:
            cmd += [
                f"-DateTimeOriginal={date_exif}",
                f"-CreateDate={date_exif}",
                f"-ModifyDate={date_exif}",
            ]

    if name:
        cmd += [
            f"-IPTC:ObjectName={name}",
            f"-XMP:Title={name}",
        ]

    if description:
        cmd += [
            f"-IPTC:Caption-Abstract={description}",
            f"-XMP:Description={description}",
        ]

    tags = data.get("tags") or []
    keywords = []
    if isinstance(tags, list):
        for item in tags:
            if isinstance(item, dict) and "tag" in item:
                keywords.append(str(item["tag"]))
            elif isinstance(item, str):
                keywords.append(item)
    # De-duplicate preserving order
    seen: set[str] = set()
    unique_kw: list[str] = []
    for k in keywords:
        if k not in seen:
            seen.add(k)
            unique_kw.append(k)
    for kw in unique_kw:
        cmd.append(f"-IPTC:Keywords+={kw}")
        cmd.append(f"-XMP:Subject+={kw}")

    geo = data.get("geo") or []
    if isinstance(geo, list) and geo:
        g0 = geo[0]
        if isinstance(g0, dict) and "latitude" in g0 and "longitude" in g0:
            lat = geo_millionths_to_decimal(str(g0["latitude"]))
            lon = geo_millionths_to_decimal(str(g0["longitude"]))
            cmd += [
                f"-GPSLatitude={lat}",
                f"-GPSLongitude={lon}",
            ]

    if photopage:
        cmd.append(f"-XMP:Source={photopage}")

    if apply_rotation:
        try:
            rot = int(data.get("rotation") or 0)
        except (TypeError, ValueError):
            rot = 0
        ori = FLICKR_ROTATION_TO_EXIF_ORIENTATION.get(rot)
        if ori and not is_video:
            cmd.append(f"-Orientation={ori}")

    cmd.append(str(dst))
    return cmd


def run_exiftool(
    dst: Path,
    data: dict[str, Any],
    apply_rotation: bool,
) -> tuple[int, str]:
    """Run exiftool; for AVI that is actually QuickTime, retry after renaming to .mov."""
    cmd = build_exiftool_command(dst, data, apply_rotation)
    r = subprocess.run(cmd, capture_output=True, text=True)
    err = (r.stderr or "") + (r.stdout or "")
    if r.returncode == 0:
        return 0, ""

    if dst.suffix.lower() == ".avi" and "looks more like a MOV" in err:
        tmp = dst.with_suffix(".mov")
        try:
            shutil.move(dst, tmp)
            cmd2 = build_exiftool_command(tmp, data, apply_rotation)
            r2 = subprocess.run(cmd2, capture_output=True, text=True)
            err2 = (r2.stderr or "") + (r2.stdout or "")
            if r2.returncode == 0:
                shutil.move(tmp, dst)
                return 0, ""
            try:
                shutil.move(tmp, dst)
            except OSError:
                pass
            return r2.returncode, err2
        except OSError as e:
            return r.returncode, f"{err}\n(move for MOV retry failed: {e})"

    return r.returncode, err


def find_json_dir(root: Path) -> Path:
    """Directory with the most ``photo_*.json`` files (searches under ``root``)."""
    counts: Counter[Path] = Counter()
    for j in root.rglob("photo_*.json"):
        if j.is_file():
            counts[j.parent] += 1
    if not counts:
        raise SystemExit(
            f"No photo_*.json files found under {root}\n"
            "Point --root at your unzipped Flickr account export."
        )
    return counts.most_common(1)[0][0]


def ensure_exiftool_available(dry_run: bool) -> None:
    if dry_run:
        return
    if shutil.which("exiftool") is None:
        raise SystemExit(
            "ExifTool is required but not found in PATH.\n"
            "Install:  brew install exiftool   (macOS)\n"
            "          apt install libimage-exiftool-perl   (Debian/Ubuntu)\n"
            "          https://exiftool.org/"
        )


def index_json_files(json_dir: Path) -> dict[str, Path]:
    out: dict[str, Path] = {}
    for j in json_dir.glob("photo_*.json"):
        m = re.match(r"photo_(\d+)\.json$", j.name)
        if m:
            out[m.group(1)] = j
    return out


def collect_media_files(root: Path) -> list[Path]:
    files: list[Path] = []
    seen: set[Path] = set()
    for dl in sorted(root.glob("**/data-download-*")):
        if not dl.is_dir():
            continue
        for p in sorted(dl.iterdir()):
            if p.is_file() and not p.name.startswith(".") and p not in seen:
                seen.add(p)
                files.append(p)
    return files


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Embed Flickr export metadata and prepare files for Apple Photos / iCloud.",
        epilog="See README.md for Flickr export layout and examples.",
    )
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    ap.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent,
        help="Project root containing data-download-* and photo JSON folder",
    )
    ap.add_argument(
        "--json-dir",
        type=Path,
        default=None,
        help="Folder with photo_<id>.json (default: auto-detect)",
    )
    ap.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output directory (default: <root>/icloud-ready)",
    )
    ap.add_argument(
        "--apply-flickr-rotation",
        action="store_true",
        help="Set EXIF Orientation from JSON rotation (may double-rotate if files are already upright)",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="Print actions only; do not copy or run exiftool",
    )
    ap.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Process at most N media files (0 = all)",
    )
    ap.add_argument(
        "--photo-ids",
        default="",
        help="Comma-separated photo ids to process (skips others; default: all with JSON)",
    )
    ap.add_argument(
        "--by-album",
        action="store_true",
        help="Place files in subfolders named after Flickr album titles (see --album-mode)",
    )
    ap.add_argument(
        "--album-mode",
        choices=("first", "each"),
        default="first",
        help="With --by-album: use only the first album, or copy into every album folder (default: first)",
    )
    args = ap.parse_args()

    ensure_exiftool_available(args.dry_run)

    root = args.root.resolve()
    json_dir = (args.json_dir or find_json_dir(root)).resolve()
    out_root = (args.output or (root / "icloud-ready")).resolve()

    json_by_id = index_json_files(json_dir)
    media_paths = collect_media_files(root)

    media_by_id: dict[str, Path] = {}
    duplicate_ids: list[tuple[str, Path, Path]] = []
    unparsed: list[Path] = []

    for p in media_paths:
        pid = extract_photo_id(p.name)
        if pid is None:
            unparsed.append(p)
            continue
        if pid in media_by_id:
            duplicate_ids.append((pid, media_by_id[pid], p))
        else:
            media_by_id[pid] = p

    json_ids = set(json_by_id.keys())
    media_ids = set(media_by_id.keys())

    orphan_json = sorted(json_ids - media_ids)
    missing_json = sorted(media_ids - json_ids)

    report_lines: list[str] = [
        f"JSON directory: {json_dir}",
        f"JSON files indexed: {len(json_by_id)}",
        f"Media files: {len(media_paths)}",
        f"Media with parsed id: {len(media_by_id)}",
        f"Orphan JSON (no matching file): {len(orphan_json)}",
        f"Media missing JSON: {len(missing_json)}",
        f"Duplicate photo_id in filenames: {len(duplicate_ids)}",
        f"Unparsed filenames: {len(unparsed)}",
        f"Output layout: "
        f"{'by album, folders YYYY.MM.DD <title> (' + args.album_mode + ')' if args.by_album else 'mirror data-download-*'}",
        "",
    ]

    if unparsed:
        report_lines.append("Unparsed (should be none):")
        for u in unparsed:
            report_lines.append(f"  {u}")
        report_lines.append("")

    if duplicate_ids:
        report_lines.append("Duplicate ids (using first file only):")
        for pid, first, second in duplicate_ids[:50]:
            report_lines.append(f"  id={pid}")
            report_lines.append(f"    first:  {first}")
            report_lines.append(f"    second: {second}")
        if len(duplicate_ids) > 50:
            report_lines.append(f"  ... and {len(duplicate_ids) - 50} more")
        report_lines.append("")

    if orphan_json:
        report_lines.append("Orphan JSON sample (first 30 ids):")
        for oid in orphan_json[:30]:
            report_lines.append(f"  {oid}")
        if len(orphan_json) > 30:
            report_lines.append(f"  ... total {len(orphan_json)}")
        report_lines.append("")

    if missing_json:
        report_lines.append("Missing JSON sample (first 30 ids):")
        for mid in missing_json[:30]:
            report_lines.append(f"  {mid} -> {media_by_id[mid]}")
        if len(missing_json) > 30:
            report_lines.append(f"  ... total {len(missing_json)}")
        report_lines.append("")

    mpg_sources = [p for p in media_paths if p.suffix.lower() == ".mpg"]
    if mpg_sources:
        report_lines.append(
            f"Note: {len(mpg_sources)} .mpg file(s) — ExifTool cannot embed metadata in MPEG-PS; "
            "those files are only copied. Adjust dates in Fotos or transcode to .mov."
        )
        for p in sorted(mpg_sources):
            report_lines.append(f"  {p.relative_to(root)}")
        report_lines.append("")

    to_process = [pid for pid in sorted(media_ids) if pid in json_by_id]
    if args.photo_ids.strip():
        only = {x.strip() for x in args.photo_ids.split(",") if x.strip()}
        to_process = [pid for pid in to_process if pid in only]
    if args.limit and args.limit > 0:
        to_process = to_process[: args.limit]

    album_folder_by_id: dict[str, str] | None = None
    if args.by_album:
        album_folder_by_id = build_album_folder_name_by_id(
            to_process, json_by_id, args.album_mode
        )

    errors: list[str] = []
    mpg_skipped: list[str] = []
    processed = 0

    for pid in to_process:
        src = media_by_id[pid]
        jpath = json_by_id[pid]
        data = json.loads(jpath.read_text(encoding="utf-8"))

        dst_paths = destination_paths_for_photo(
            out_root,
            root,
            src,
            data,
            by_album=args.by_album,
            album_mode=args.album_mode,
            album_folder_by_id=album_folder_by_id,
        )

        if args.dry_run:
            processed += len(dst_paths)
            continue

        for dst in dst_paths:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

            if dst.suffix.lower() == ".mpg":
                mpg_skipped.append(
                    f"{dst} (photo {pid}): ExifTool cannot write MPG; "
                    f"file copied without embedded metadata. date_taken={data.get('date_taken')!r}"
                )
                processed += 1
                continue

            rc, err_text = run_exiftool(dst, data, args.apply_flickr_rotation)
            if rc != 0:
                errors.append(f"{dst}: exiftool rc={rc}\n{err_text}")
            processed += 1

    report_lines.append(f"Processed: {processed}")
    report_lines.append(f"Errors: {len(errors)}")
    if mpg_skipped:
        report_lines.append("")
        report_lines.append(f"MPG (copied only, no embedded metadata): {len(mpg_skipped)}")
        report_lines.extend(mpg_skipped)
    if errors:
        report_lines.append("")
        report_lines.extend(errors[:100])
        if len(errors) > 100:
            report_lines.append(f"... and {len(errors) - 100} more errors")

    report_text = "\n".join(report_lines) + "\n"
    out_root.mkdir(parents=True, exist_ok=True)
    (out_root / "embed_report.txt").write_text(report_text, encoding="utf-8")

    print(report_text)
    if errors and not args.dry_run:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
