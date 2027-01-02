"""Standards-compliant Darktable/Lightroom/DxO XMP RDF/XML renderer, shadow sidecars & 3-mode exporter."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import logging
import os
import shutil
import threading
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.assets import get_asset_detail
from mirrormere.db.queries.edits_cloud import (
    get_active_edit_stack,
    update_edit_stack_shadow_xmp,
)
from mirrormere.db.queries.settings import get_setting
from mirrormere.models import (
    AssetDetail,
    ParametricRecipe,
    XmpExportRequest,
    XmpExportResult,
)

logger = logging.getLogger(__name__)

MIRRORMERE_CREATOR_TOOL = "Mirrormere"
IPTC_EXT_NS = "http://iptc.org/std/Iptc4xmpExt/2008-02-29/"
IPTC_TRAINED_ALGORITHMIC_MEDIA = (
    "http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia"
)

_RDF_NS = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
_DC_NS = "http://purl.org/dc/elements/1.1/"
_LR_NS = "http://ns.adobe.com/lightroom/1.0/"

_STANDARD_XMP_NAMESPACES: dict[str, str] = {
    "x": "adobe:ns:meta/",
    "rdf": _RDF_NS,
    "xmp": "http://ns.adobe.com/xap/1.0/",
    "dc": _DC_NS,
    "lr": _LR_NS,
    "photoshop": "http://ns.adobe.com/photoshop/1.0/",
    "mwg-rs": "http://www.metadataworkinggroup.com/schemas/regions/",
    "stDim": "http://ns.adobe.com/xap/1.0/sType/Dimensions#",
    "stArea": "http://ns.adobe.com/xmp/sType/Area#",
    "crs": "http://ns.adobe.com/camera-raw-settings/1.0/",
    "exif": "http://ns.adobe.com/exif/1.0/",
    "exifEX": "http://cipa.jp/exif/1.0/",
    "tiff": "http://ns.adobe.com/tiff/1.0/",
    "aux": "http://ns.adobe.com/exif/1.0/aux/",
    "darktable": "http://darktable.sf.net/",
    "xmpMM": "http://ns.adobe.com/xap/1.0/mm/",
    "iptcExt": IPTC_EXT_NS,
}

_BAG_UNION_TAGS = frozenset({f"{{{_DC_NS}}}subject", f"{{{_LR_NS}}}hierarchicalSubject"})


def _fmt_signed_int(val: float) -> str:
    iv = int(round(val))
    return f"+{iv}" if iv > 0 else str(iv)


def _fmt_signed_float(val: float, decimals: int = 2) -> str:
    fv = round(float(val), decimals)
    if abs(fv) < 10 ** (-decimals):
        return f"0.{'0' * decimals}"
    sign = "+" if fv > 0 else ""
    return f"{sign}{fv:.{decimals}f}"


def _build_hierarchical_and_flat_subjects(asset_detail: AssetDetail) -> tuple[list[str], list[str]]:
    """Build lr:hierarchicalSubject entries and mirror EVERY node into dc:subject."""
    hier: list[str] = []

    if asset_detail.location is not None:
        loc_parts = [
            p.strip()
            for p in (
                asset_detail.location.country,
                asset_detail.location.region,
                asset_detail.location.city,
                asset_detail.location.locality,
            )
            if p and p.strip()
        ]
        if loc_parts:
            hier.append("Location|" + "|".join(loc_parts))

    seen_people: set[str] = set()
    for face in asset_detail.faces:
        if face.assignment_state in ("user_confirmed", "auto_assigned") and face.person_name:
            name = face.person_name.strip()
            if name and name.lower() not in seen_people:
                seen_people.add(name.lower())
                hier.append(f"People|{name}")

    seen_tags: set[str] = set()
    if asset_detail.vlm is not None:
        for tag in asset_detail.vlm.tags:
            cleaned = tag.strip()
            if cleaned and cleaned.lower() not in seen_tags:
                seen_tags.add(cleaned.lower())
                hier.append(f"Tags|{cleaned}")

    # Mirror every hierarchical node into dc:subject for universal Lightroom/Darktable/DxO interop
    flat_subjects: list[str] = []
    seen_flat: set[str] = set()
    for entry in hier:
        for node in entry.split("|"):
            cleaned = node.strip()
            if cleaned and cleaned.lower() not in seen_flat:
                seen_flat.add(cleaned.lower())
                flat_subjects.append(cleaned)

    return hier, flat_subjects


def render_xmp_xml(
    asset_detail: AssetDetail,
    recipe: ParametricRecipe | None,
    *,
    include_crs: bool = True,
    include_ai_provenance: bool = True,
) -> str:
    """Render standards-compliant Adobe/Darktable/DxO RDF/XML XMP sidecar content.

    Emits standard xmp:, dc:, lr:, photoshop:, mwg-rs:Regions, crs:*, and optional iptcExt:DigitalSourceType tags.
    Never emits fragile binary darktable:history blobs.
    """
    attrs: list[tuple[str, str]] = [
        ("rdf:about", ""),
        ("xmlns:xmp", "http://ns.adobe.com/xap/1.0/"),
        ("xmlns:dc", "http://purl.org/dc/elements/1.1/"),
        ("xmlns:lr", "http://ns.adobe.com/lightroom/1.0/"),
        ("xmlns:photoshop", "http://ns.adobe.com/photoshop/1.0/"),
        ("xmlns:mwg-rs", "http://www.metadataworkinggroup.com/schemas/regions/"),
        ("xmlns:stDim", "http://ns.adobe.com/xap/1.0/sType/Dimensions#"),
        ("xmlns:stArea", "http://ns.adobe.com/xmp/sType/Area#"),
        ("xmlns:crs", "http://ns.adobe.com/camera-raw-settings/1.0/"),
        ("xmp:CreatorTool", MIRRORMERE_CREATOR_TOOL),
        ("xmp:Rating", str(int(asset_detail.rating))),
    ]

    has_active_ai_variant = any(
        v.is_active and v.is_ai_generated and v.status != "deleted"
        for v in asset_detail.variants
    )
    if include_ai_provenance and has_active_ai_variant:
        attrs.append(("xmlns:iptcExt", IPTC_EXT_NS))
        attrs.append(("iptcExt:DigitalSourceType", IPTC_TRAINED_ALGORITHMIC_MEDIA))

    if asset_detail.flag == "pick":
        attrs.append(("xmp:Label", "Green"))
    elif asset_detail.flag == "reject":
        attrs.append(("xmp:Label", "Red"))

    if asset_detail.location is not None:
        if asset_detail.location.country:
            attrs.append(("photoshop:Country", asset_detail.location.country.strip()))
        if asset_detail.location.region:
            attrs.append(("photoshop:State", asset_detail.location.region.strip()))
        if asset_detail.location.city:
            attrs.append(("photoshop:City", asset_detail.location.city.strip()))

    if include_crs and recipe is not None:
        has_crop = (
            recipe.crop_x > 1e-5
            or recipe.crop_y > 1e-5
            or recipe.crop_w < (1.0 - 1e-5)
            or recipe.crop_h < (1.0 - 1e-5)
            or abs(recipe.straighten_deg) > 1e-4
        )
        crop_right = min(1.0, recipe.crop_x + recipe.crop_w)
        crop_bottom = min(1.0, recipe.crop_y + recipe.crop_h)
        attrs.extend(
            [
                ("crs:Version", "15.0"),
                ("crs:HasSettings", "True"),
                ("crs:HasCrop", "True" if has_crop else "False"),
                ("crs:CropLeft", f"{recipe.crop_x:.6f}"),
                ("crs:CropTop", f"{recipe.crop_y:.6f}"),
                ("crs:CropRight", f"{crop_right:.6f}"),
                ("crs:CropBottom", f"{crop_bottom:.6f}"),
                ("crs:CropAngle", f"{recipe.straighten_deg:.2f}"),
                ("crs:Exposure2012", _fmt_signed_float(recipe.exposure_ev, 2)),
                ("crs:Contrast2012", _fmt_signed_int(recipe.contrast)),
                ("crs:Highlights2012", _fmt_signed_int(recipe.highlights)),
                ("crs:Shadows2012", _fmt_signed_int(recipe.shadows)),
                ("crs:Whites2012", _fmt_signed_int(recipe.whites)),
                ("crs:Blacks2012", _fmt_signed_int(recipe.blacks)),
                (
                    "crs:Temperature",
                    str(int(recipe.temperature_k))
                    if recipe.temperature_k is not None
                    else _fmt_signed_int(recipe.temp_shift),
                ),
                ("crs:Tint", _fmt_signed_int(recipe.tint)),
                ("crs:Vibrance", _fmt_signed_int(recipe.vibrance)),
                ("crs:Saturation", _fmt_signed_int(recipe.saturation)),
                ("crs:Clarity2012", _fmt_signed_int(recipe.clarity)),
            ]
        )

    children: list[str] = []

    title_text = (asset_detail.user_caption or "").strip()
    desc_text = title_text or (
        asset_detail.vlm.scene_summary.strip()
        if asset_detail.vlm is not None and asset_detail.vlm.scene_summary
        else ""
    )

    if title_text:
        children.append(
            "      <dc:title>\n"
            "        <rdf:Alt>\n"
            f'          <rdf:li xml:lang="x-default">{escape(title_text)}</rdf:li>\n'
            "        </rdf:Alt>\n"
            "      </dc:title>"
        )

    if desc_text:
        children.append(
            "      <dc:description>\n"
            "        <rdf:Alt>\n"
            f'          <rdf:li xml:lang="x-default">{escape(desc_text)}</rdf:li>\n'
            "        </rdf:Alt>\n"
            "      </dc:description>"
        )

    hier_subjects, flat_subjects = _build_hierarchical_and_flat_subjects(asset_detail)

    if flat_subjects:
        items = "\n".join(f"          <rdf:li>{escape(s)}</rdf:li>" for s in flat_subjects)
        children.append(f"      <dc:subject>\n        <rdf:Bag>\n{items}\n        </rdf:Bag>\n      </dc:subject>")

    if hier_subjects:
        items = "\n".join(f"          <rdf:li>{escape(h)}</rdf:li>" for h in hier_subjects)
        children.append(
            f"      <lr:hierarchicalSubject>\n        <rdf:Bag>\n{items}\n        </rdf:Bag>\n      </lr:hierarchicalSubject>"
        )

    # MWG-RS confirmed/auto-assigned face regions
    named_faces = [
        f
        for f in asset_detail.faces
        if f.assignment_state in ("user_confirmed", "auto_assigned") and f.person_name
    ]
    if named_faces:
        dim_w = int(asset_detail.width or 1000)
        dim_h = int(asset_detail.height or 1000)
        region_items: list[str] = []
        for face in named_faces:
            cx = min(1.0, max(0.0, face.bbox_x + face.bbox_w * 0.5))
            cy = min(1.0, max(0.0, face.bbox_y + face.bbox_h * 0.5))
            region_items.append(
                '            <rdf:li rdf:parseType="Resource">\n'
                f"              <mwg-rs:Name>{escape(face.person_name.strip())}</mwg-rs:Name>\n"
                "              <mwg-rs:Type>Face</mwg-rs:Type>\n"
                f'              <mwg-rs:Area stArea:x="{cx:.6f}" stArea:y="{cy:.6f}" '
                f'stArea:w="{face.bbox_w:.6f}" stArea:h="{face.bbox_h:.6f}" stArea:unit="normalized"/>\n'
                "            </rdf:li>"
            )
        regions_block = "\n".join(region_items)
        children.append(
            '      <mwg-rs:Regions rdf:parseType="Resource">\n'
            f'        <mwg-rs:AppliedToDimensions stDim:w="{dim_w}" stDim:h="{dim_h}" stDim:unit="pixel"/>\n'
            "        <mwg-rs:RegionList>\n"
            "          <rdf:Bag>\n"
            f"{regions_block}\n"
            "          </rdf:Bag>\n"
            "        </mwg-rs:RegionList>\n"
            "      </mwg-rs:Regions>"
        )

    attr_lines = "\n".join(f"      {k}={quoteattr(v)}" for k, v in attrs)
    body = ("\n" + "\n".join(children) + "\n    ") if children else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="Mirrormere">\n'
        '  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
        f"    <rdf:Description\n{attr_lines}>{body}</rdf:Description>\n"
        "  </rdf:RDF>\n"
        "</x:xmpmeta>\n"
    )


def _collect_namespaces(xml_text: str) -> list[tuple[str, str]]:
    """Extract (prefix, uri) namespace bindings declared in an XML document."""
    found: list[tuple[str, str]] = []
    try:
        for _event, elem in ET.iterparse(io.StringIO(xml_text), events=("start-ns",)):
            prefix, uri = elem
            if prefix and uri:
                found.append((prefix, uri))
    except ET.ParseError:
        pass
    return found


def _parse_xmp_tree(xml_text: str) -> ET.Element | None:
    cleaned = xml_text.lstrip("\ufeff").strip()
    if not cleaned:
        return None
    try:
        return ET.fromstring(cleaned)
    except ET.ParseError:
        pass
    for start_tok, end_tok in (
        ("<x:xmpmeta", "</x:xmpmeta>"),
        ("<rdf:RDF", "</rdf:RDF>"),
    ):
        s_idx = cleaned.find(start_tok)
        e_idx = cleaned.rfind(end_tok)
        if s_idx != -1 and e_idx != -1 and e_idx > s_idx:
            try:
                return ET.fromstring(cleaned[s_idx : e_idx + len(end_tok)])
            except ET.ParseError:
                continue
    return None


def _extract_bag_items(elem: ET.Element) -> list[str]:
    li_tag = f"{{{_RDF_NS}}}li"
    items: list[str] = []
    for li in elem.iter(li_tag):
        txt = (li.text or "").strip()
        if txt:
            items.append(txt)
    return items


def merge_xmp_xml(existing_xml: str, new_xml: str) -> str:
    """Non-destructively merge Mirrormere's rendered XMP into an existing RDF/XML tree.

    Preserves unknown third-party namespaces and structures (e.g., darktable:*, aux:*,
    exif:*, crs:* tone curves and masks) while updating Mirrormere-managed attributes
    and tags cleanly.
    """
    existing_root = _parse_xmp_tree(existing_xml)
    new_root = _parse_xmp_tree(new_xml)
    if existing_root is None or new_root is None:
        logger.warning("Existing XMP could not be parsed for merge; writing fresh Mirrormere XMP")
        return new_xml

    rdf_tag = f"{{{_RDF_NS}}}RDF"
    desc_tag = f"{{{_RDF_NS}}}Description"
    about_attr = f"{{{_RDF_NS}}}about"

    existing_rdf = existing_root if existing_root.tag == rdf_tag else existing_root.find(f".//{rdf_tag}")
    new_desc = new_root.find(f".//{desc_tag}")
    if existing_rdf is None or new_desc is None:
        return new_xml

    existing_descs = list(existing_rdf.findall(desc_tag))
    if not existing_descs:
        target_desc = ET.SubElement(existing_rdf, desc_tag, {about_attr: ""})
        existing_descs = [target_desc]
    else:
        target_desc = existing_descs[0]

    # Register standard XMP namespaces first, then overlay existing & new document prefixes
    # so third-party prefixes (darktable:, aux:, custom:) are preserved verbatim without ns0: mangling.
    uri_to_prefix: dict[str, str] = {uri: pfx for pfx, uri in _STANDARD_XMP_NAMESPACES.items()}
    for pfx, uri in _collect_namespaces(new_xml):
        uri_to_prefix[uri] = pfx
    for pfx, uri in _collect_namespaces(existing_xml):
        uri_to_prefix[uri] = pfx
    for uri, pfx in uri_to_prefix.items():
        ET.register_namespace(pfx, uri)

    # 1. Merge scalar attributes emitted by Mirrormere into target_desc
    for attr_key, attr_val in new_desc.attrib.items():
        if attr_key == about_attr and about_attr in target_desc.attrib:
            continue
        for other_desc in existing_descs:
            if other_desc is not target_desc and attr_key in other_desc.attrib:
                del other_desc.attrib[attr_key]
            # Remove any child-element form of the same scalar property to prevent duplicate RDF values
            for old_el in list(other_desc.findall(attr_key)):
                other_desc.remove(old_el)
        target_desc.set(attr_key, attr_val)

    # 2. Merge child elements (union-merge dc:subject / lr:hierarchicalSubject; replace others)
    for new_child in list(new_desc):
        ctag = new_child.tag
        if ctag in _BAG_UNION_TAGS:
            combined: list[str] = []
            seen_low: set[str] = set()
            for desc in existing_descs:
                for old_el in list(desc.findall(ctag)):
                    for item in _extract_bag_items(old_el):
                        low = item.lower()
                        if low not in seen_low:
                            seen_low.add(low)
                            combined.append(item)
                    desc.remove(old_el)
                if ctag in desc.attrib:
                    del desc.attrib[ctag]
            for item in _extract_bag_items(new_child):
                low = item.lower()
                if low not in seen_low:
                    seen_low.add(low)
                    combined.append(item)

            merged_el = ET.Element(ctag)
            bag_el = ET.SubElement(merged_el, f"{{{_RDF_NS}}}Bag")
            for item in combined:
                li_el = ET.SubElement(bag_el, f"{{{_RDF_NS}}}li")
                li_el.text = item
            target_desc.append(merged_el)
        else:
            for desc in existing_descs:
                for old_el in list(desc.findall(ctag)):
                    desc.remove(old_el)
                if ctag in desc.attrib:
                    del desc.attrib[ctag]
            target_desc.append(copy.deepcopy(new_child))

    ET.indent(existing_root, space="  ")
    serialized = ET.tostring(existing_root, encoding="unicode", xml_declaration=True)
    return serialized if serialized.endswith("\n") else serialized + "\n"


def _write_text_atomic(target: Path, content: str) -> str:
    """Atomically write UTF-8 XMP text via hidden temp file + os.replace(); returns SHA-256 hex."""
    encoded = content.encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".tmp.{target.name}.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(encoded)
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise
    return digest


def _xmp_filename(filename: str, stem: str, naming_style: str) -> str:
    if naming_style == "darktable_ext":
        return f"{filename}.xmp"
    return f"{stem}.xmp"


def write_shadow_xmp(db: Database, config: BootstrapConfig, asset_id: int) -> Path:
    """Render and atomically write shadow XMP under DATA_DIR/sidecars/<library_id>/<rel_dir>/<stem>.xmp."""
    with db.read_conn() as rconn:
        detail = get_asset_detail(rconn, asset_id)
        if detail is None:
            raise ValueError(f"Asset {asset_id} not found")
        active_stack = get_active_edit_stack(rconn, asset_id)
        row = rconn.execute(
            "SELECT dir_path, stem FROM assets WHERE id = ?",
            (asset_id,),
        ).fetchone()
        assert row is not None
        dir_path = str(row["dir_path"]).strip("/")
        stem = str(row["stem"])
        xmp_ai_provenance = (
            (get_setting(rconn, "xmp_ai_provenance", "true") or "true").strip().lower() == "true"
        )

    xml_str = render_xmp_xml(
        detail,
        active_stack.recipe if active_stack is not None else None,
        include_crs=True,
        include_ai_provenance=xmp_ai_provenance,
    )
    rel_parts = [str(detail.library_id)]
    if dir_path:
        rel_parts.append(dir_path)
    rel_parts.append(f"{stem}.xmp")
    rel_posix = "/".join(rel_parts)

    target = config.sidecars_dir / rel_posix
    digest = _write_text_atomic(target, xml_str)

    if active_stack is not None:
        with db.write_tx() as wconn:
            update_edit_stack_shadow_xmp(
                wconn,
                active_stack.id,
                shadow_xmp_rel_path=rel_posix,
                xmp_content_sha256=digest,
            )

    return target


def _is_mirrormere_xmp(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return MIRRORMERE_CREATOR_TOOL in text


def export_xmp_assets(
    db: Database,
    config: BootstrapConfig,
    req: XmpExportRequest,
) -> XmpExportResult:
    """Export standards-compliant XMP sidecars in Mode A (export_bundle), Mode B (sidecar_tree), or Mode C (in_place)."""
    unique_ids = list(dict.fromkeys(int(aid) for aid in req.asset_ids))
    records: list[dict[str, object]] = []

    with db.read_conn() as rconn:
        xmp_ai_provenance = (
            (get_setting(rconn, "xmp_ai_provenance", "true") or "true").strip().lower() == "true"
        )
        for aid in unique_ids:
            detail = get_asset_detail(rconn, aid)
            if detail is None:
                continue
            active_stack = get_active_edit_stack(rconn, aid)
            meta_row = rconn.execute(
                """
                SELECT a.dir_path, a.stem, a.filename, a.rel_path,
                       l.root_path, l.allow_in_place_xmp
                FROM assets a
                JOIN libraries l ON l.id = a.library_id
                WHERE a.id = ?
                """,
                (aid,),
            ).fetchone()
            if meta_row is None:
                continue
            records.append(
                {
                    "detail": detail,
                    "active_stack": active_stack,
                    "dir_path": str(meta_row["dir_path"]).strip("/"),
                    "stem": str(meta_row["stem"]),
                    "filename": str(meta_row["filename"]),
                    "rel_path": str(meta_row["rel_path"]),
                    "root_path": Path(str(meta_row["root_path"])).expanduser().resolve(),
                    "allow_in_place_xmp": bool(meta_row["allow_in_place_xmp"]),
                }
            )

    if req.mode == "in_place":
        if not req.confirm_in_place:
            raise PermissionError(
                "In-place XMP export requires explicit confirm_in_place=True confirmation."
            )
        for rec in records:
            if not rec["allow_in_place_xmp"]:
                detail_obj = rec["detail"]
                assert isinstance(detail_obj, AssetDetail)
                raise PermissionError(
                    f"Library {detail_obj.library_id} has allow_in_place_xmp disabled; "
                    "enable opt-in in-place XMP in Settings -> Libraries first."
                )

    utc_stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    if req.mode == "in_place":
        out_dir = (
            records[0]["root_path"]
            if records and isinstance(records[0]["root_path"], Path)
            else config.data_dir
        )
    elif req.output_dir:
        out_dir = Path(req.output_dir).expanduser().resolve()
    else:
        prefix = "bundle" if req.mode == "export_bundle" else "sidecars"
        out_dir = config.data_dir / "exports" / f"{prefix}_{utc_stamp}"

    exported_files: list[str] = []
    skipped_foreign: list[str] = []

    for rec in records:
        detail = rec["detail"]
        active_stack = rec["active_stack"]
        assert isinstance(detail, AssetDetail)
        dir_path = str(rec["dir_path"])
        stem = str(rec["stem"])
        filename = str(rec["filename"])
        rel_path = str(rec["rel_path"])
        root_path = rec["root_path"]
        assert isinstance(root_path, Path)

        src_media = root_path / rel_path
        xmp_name = _xmp_filename(filename, stem, req.naming_style)
        xml_str = render_xmp_xml(
            detail,
            active_stack.recipe if active_stack is not None else None,
            include_crs=True,
            include_ai_provenance=xmp_ai_provenance,
        )

        if req.mode == "in_place":
            target_xmp = src_media.parent / xmp_name
            if target_xmp.exists():
                if not req.overwrite_foreign and not _is_mirrormere_xmp(target_xmp):
                    skipped_foreign.append(str(target_xmp))
                    continue
                existing_xml = target_xmp.read_text(encoding="utf-8", errors="replace")
                xml_str = merge_xmp_xml(existing_xml, xml_str)
            _write_text_atomic(target_xmp, xml_str)
            exported_files.append(str(target_xmp))
        else:
            dest_subdir = (out_dir / dir_path) if dir_path else out_dir
            dest_subdir.mkdir(parents=True, exist_ok=True)
            if req.mode == "export_bundle" and src_media.is_file():
                dst_media = dest_subdir / filename
                if not dst_media.exists():
                    try:
                        os.link(src_media, dst_media)
                    except OSError:
                        shutil.copy2(src_media, dst_media)
            target_xmp = dest_subdir / xmp_name
            _write_text_atomic(target_xmp, xml_str)
            exported_files.append(str(target_xmp))

        # Keep shadow XMP synced alongside export
        with contextlib.suppress(Exception):
            write_shadow_xmp(db, config, detail.id)

    return XmpExportResult(
        exported_count=len(exported_files),
        output_dir=str(out_dir),
        files=exported_files,
        skipped_foreign=skipped_foreign,
    )
