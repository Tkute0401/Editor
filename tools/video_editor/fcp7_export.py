"""Final Cut Pro 7 XML (xmeml v4) timeline exporter for DaVinci Resolve, Premiere Pro, and Final Cut Pro."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from xml.dom import minidom

from .config import atomic_write_text
from .schemas import EditBlueprint, ProjectManifest


def _to_frames(sec: float, fps: int) -> int:
    return max(0, int(round(float(sec) * max(1, int(fps)))))


def export_fcp7_xml(
    blueprint: EditBlueprint,
    manifest: ProjectManifest,
    project_dir: Path,
    out_path: Path | None = None,
) -> Path:
    """
    Export `EditBlueprint` as an editable FCP7 XML (`xmeml version="4"`) sequence
    compatible with DaVinci Resolve, Adobe Premiere Pro, and Final Cut Pro.
    """
    fps = max(1, int(blueprint.fps or 30))
    width = int(blueprint.width or 1080)
    height = int(blueprint.height or 1920)
    item_map = {it.clip_id: it for it in manifest.items}

    root = ET.Element("xmeml", version="4")
    seq = ET.SubElement(root, "sequence", id=f"seq-{blueprint.project_slug}")
    ET.SubElement(seq, "name").text = f"{blueprint.project_slug}_timeline"

    rate = ET.SubElement(seq, "rate")
    ET.SubElement(rate, "timebase").text = str(fps)
    ET.SubElement(rate, "ntsc").text = "FALSE"

    media = ET.SubElement(seq, "media")
    video = ET.SubElement(media, "video")
    v_format = ET.SubElement(video, "format")
    v_chars = ET.SubElement(v_format, "samplecharacteristics")
    ET.SubElement(v_chars, "width").text = str(width)
    ET.SubElement(v_chars, "height").text = str(height)
    ET.SubElement(v_chars, "pixelaspectratio").text = "square"

    v_track = ET.SubElement(video, "track")
    broll_track = ET.SubElement(video, "track")
    audio = ET.SubElement(media, "audio")
    a_track = ET.SubElement(audio, "track")

    cursor_frames = 0
    for idx, cut in enumerate(blueprint.cuts):
        dur_sec = max(0.05, (cut.source_end - cut.source_start) / max(0.01, cut.speed))
        dur_frames = max(1, _to_frames(dur_sec, fps))
        in_f = _to_frames(cut.source_start, fps)
        out_f = in_f + _to_frames(cut.source_end - cut.source_start, fps)

        item = item_map.get(cut.clip_id)
        rel_p = getattr(item, "relative_path", None) or getattr(item, "local_path", None) if item else None
        src_path = (project_dir / rel_p).resolve() if rel_p else (project_dir / f"{cut.clip_id}.mp4")
        file_url = src_path.as_uri() if src_path.is_absolute() else f"file://{src_path.as_posix()}"

        for track_el, suffix in ((v_track, "v"), (a_track, "a")):
            ci = ET.SubElement(track_el, "clipitem", id=f"cut-{idx}-{suffix}")
            ET.SubElement(ci, "name").text = f"{cut.clip_id}_{idx}"
            ET.SubElement(ci, "start").text = str(cursor_frames)
            ET.SubElement(ci, "end").text = str(cursor_frames + dur_frames)
            ET.SubElement(ci, "in").text = str(in_f)
            ET.SubElement(ci, "out").text = str(out_f)
            f_el = ET.SubElement(ci, "file", id=f"file-{cut.clip_id}")
            ET.SubElement(f_el, "name").text = src_path.name
            ET.SubElement(f_el, "pathurl").text = file_url

        if cut.is_topic_change:
            mk = ET.SubElement(seq, "marker")
            ET.SubElement(mk, "name").text = f"Topic Shift #{idx}"
            ET.SubElement(mk, "in").text = str(cursor_frames)
            ET.SubElement(mk, "out").text = "-1"
            ET.SubElement(mk, "comment").text = f"zoom={cut.zoom_punch}, transition={cut.transition_in}"

        cursor_frames += dur_frames

    for b_idx, br in enumerate(blueprint.brolls):
        b_start = _to_frames(br.timeline_start, fps)
        b_end = _to_frames(br.timeline_end, fps)
        if b_end <= b_start:
            continue
        item = item_map.get(br.clip_id)
        rel_p = getattr(item, "relative_path", None) or getattr(item, "local_path", None) if item else None
        src_path = (project_dir / rel_p).resolve() if rel_p else (project_dir / f"{br.clip_id}.mp4")
        file_url = src_path.as_uri() if src_path.is_absolute() else f"file://{src_path.as_posix()}"
        ci = ET.SubElement(broll_track, "clipitem", id=f"broll-{b_idx}")
        ET.SubElement(ci, "name").text = f"broll_{br.clip_id}_{b_idx}"
        ET.SubElement(ci, "start").text = str(b_start)
        ET.SubElement(ci, "end").text = str(b_end)
        ET.SubElement(ci, "in").text = str(_to_frames(br.source_start, fps))
        ET.SubElement(ci, "out").text = str(_to_frames(br.source_start + (br.timeline_end - br.timeline_start), fps))
        f_el = ET.SubElement(ci, "file", id=f"bfile-{br.clip_id}-{b_idx}")
        ET.SubElement(f_el, "name").text = src_path.name
        ET.SubElement(f_el, "pathurl").text = file_url

    ET.SubElement(seq, "duration").text = str(max(1, cursor_frames))

    raw_xml = ET.tostring(root, encoding="utf-8")
    pretty = minidom.parseString(raw_xml).toprettyxml(indent="  ", encoding="utf-8").decode("utf-8")
    dest = out_path or (project_dir / "04_output" / f"{blueprint.project_slug}.xml")
    atomic_write_text(dest, pretty)
    return dest
