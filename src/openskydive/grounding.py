"""Multi-display Retina coordinate grounding, z-ordered hit-testing, pure-Python PNG/RGBA,
64-bit dHash delta gating with ROI cropping, and Set-of-Marks (SoM) badge rendering."""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from typing import Any

from .grammar import fmt_num

EPS = 1e-6

# ---------------------------------------------------------------------------
# 1. Coordinate transformation & z-ordered AX / Set-of-Marks grounder
# ---------------------------------------------------------------------------


def in_half_open_rect(px: float, py: float, rect: list[float] | tuple[float, float, float, float]) -> bool:
    x, y, w, h = rect
    return (x - EPS) <= px < (x + w - EPS) and (y - EPS) <= py < (y + h - EPS)


def to_cg_frames(scenario: dict[str, Any]) -> dict[str, list[float]]:
    """Convert element frames into CG global logical points (origin top-left of primary display)."""
    space = scenario.get("element_space", "cg_global_pt")
    displays = scenario["displays"]
    primary = next((d for d in displays if d.get("primary")), displays[0])
    primary_h = float(primary["size_pt"][1])
    out: dict[str, list[float]] = {}
    for elem in scenario.get("elements", []):
        x, y, w, h = (float(v) for v in elem["frame"])
        if space == "cocoa_global_pt":
            y = primary_h - (y + h)
        out[elem["id"]] = [x, y, w, h]
    return out


def image_px_to_pt(scenario: dict[str, Any], ix: float, iy: float) -> tuple[float, float]:
    """Map model-image pixel `(ix, iy)` -> backing pixel -> display-local logical pt -> CG global pt."""
    cap = scenario["capture"]
    disp = next(d for d in scenario["displays"] if d["id"] == cap["display"])
    pw, ph = float(cap["pixel_size"][0]), float(cap["pixel_size"][1])
    iw, ih = float(cap["image_size"][0]), float(cap["image_size"][1])
    scale = float(disp["scale"])
    bx = float(ix) * pw / iw
    by = float(iy) * ph / ih
    return float(disp["origin_pt"][0]) + bx / scale, float(disp["origin_pt"][1]) + by / scale


def pt_to_image_px(
    display: dict[str, Any],
    capture: dict[str, Any],
    gx: float,
    gy: float,
) -> tuple[float, float]:
    """Inverse transform: CG global logical point `(gx, gy)` -> model-image pixel `(ix, iy)`."""
    ox, oy = float(display["origin_pt"][0]), float(display["origin_pt"][1])
    scale = float(display["scale"])
    pw, ph = float(capture["pixel_size"][0]), float(capture["pixel_size"][1])
    iw, ih = float(capture["image_size"][0]), float(capture["image_size"][1])
    bx = (gx - ox) * scale
    by = (gy - oy) * scale
    return bx * iw / pw, by * ih / ph


def on_any_display(displays: list[dict[str, Any]], x: float, y: float) -> bool:
    return any(
        in_half_open_rect(
            x,
            y,
            (
                float(d["origin_pt"][0]),
                float(d["origin_pt"][1]),
                float(d["size_pt"][0]),
                float(d["size_pt"][1]),
            ),
        )
        for d in displays
    )


def hit_test(
    elements: list[dict[str, Any]],
    cg_frames: dict[str, list[float]],
    x: float,
    y: float,
) -> dict[str, Any] | None:
    hits = [e for e in elements if in_half_open_rect(x, y, cg_frames[e["id"]])]
    if not hits:
        return None
    return max(hits, key=lambda e: int(e["z"]))


def ground_scenario(scenario: dict[str, Any]) -> dict[str, Any]:
    """Resolve a planner output (`ax_id`, `label`, `som_mark`, `image_px`) against display + AX/SoM state."""
    displays = scenario["displays"]
    elements = scenario.get("elements", [])
    frames = to_cg_frames(scenario)
    by_id = {e["id"]: e for e in elements}
    mo = scenario["model_output"]
    action = scenario.get("action", "click")

    def center(eid: str) -> tuple[float, float]:
        x, y, w, h = frames[eid]
        return x + w / 2.0, y + h / 2.0

    def resolve_element(elem: dict[str, Any]) -> dict[str, Any]:
        cx, cy = center(elem["id"])
        if not on_any_display(displays, cx, cy):
            return {"outcome": "not_visible", "command": None}
        top = hit_test(elements, frames, cx, cy)
        if top is not None and top["id"] != elem["id"]:
            return {"outcome": "occluded", "command": None}
        if elem.get("has_ax"):
            cmd = f"{action} #{elem['id']}"
        else:
            cmd = f"{action} {fmt_num(cx)} {fmt_num(cy)}"
        return {
            "outcome": "target",
            "command": cmd,
            "target_id": elem["id"],
            "point_pt": [round(cx, 1), round(cy, 1)],
        }

    def resolve_point(x: float, y: float) -> dict[str, Any]:
        if not on_any_display(displays, x, y):
            return {"outcome": "not_visible", "command": None}
        top = hit_test(elements, frames, x, y)
        if top is None:
            return {
                "outcome": "target",
                "command": f"{action} {fmt_num(x)} {fmt_num(y)}",
                "target_id": None,
                "point_pt": [round(x, 1), round(y, 1)],
            }
        if top.get("blocker"):
            return {"outcome": "occluded", "command": None}
        if top.get("has_ax") and top.get("enabled", True):
            cx, cy = center(top["id"])
            return {
                "outcome": "target",
                "command": f"{action} #{top['id']}",
                "target_id": top["id"],
                "point_pt": [round(cx, 1), round(cy, 1)],
            }
        if not top.get("enabled", True):
            return {"outcome": "not_found", "command": None}
        return {
            "outcome": "target",
            "command": f"{action} {fmt_num(x)} {fmt_num(y)}",
            "target_id": top["id"],
            "point_pt": [round(x, 1), round(y, 1)],
        }

    kind = mo["kind"]
    if kind == "ax_id":
        elem = by_id.get(mo["id"])
        if elem is None or not elem.get("has_ax") or not elem.get("enabled", True) or elem.get("blocker"):
            return {"outcome": "not_found", "command": None}
        return resolve_element(elem)

    if kind == "label":
        want = str(mo["text"]).casefold()
        want_role = mo.get("role")
        cands = [
            e
            for e in elements
            if str(e.get("label", "")).casefold() == want
            and (want_role is None or e.get("role") == want_role)
            and e.get("enabled", True)
            and not e.get("blocker")
        ]
        visible: list[tuple[dict[str, Any], dict[str, Any]]] = []
        any_offscreen = False
        for elem in cands:
            res = resolve_element(elem)
            if res["outcome"] == "target":
                visible.append((elem, res))
            elif res["outcome"] == "not_visible":
                any_offscreen = True
        if not visible:
            return {"outcome": "not_visible" if any_offscreen else "not_found", "command": None}
        visible.sort(key=lambda pair: -int(pair[0]["z"]))
        if len(visible) > 1 and int(visible[0][0]["z"]) == int(visible[1][0]["z"]):
            return {"outcome": "not_found", "command": None}
        return visible[0][1]

    if kind == "som_mark":
        marks = scenario.get("som_marks") or []
        mark = next((m for m in marks if m.get("mark") == mo["mark"]), None)
        if mark is None:
            return {"outcome": "not_found", "command": None}
        linked = mark.get("element")
        if linked:
            elem = by_id.get(linked)
            if elem is None:
                return {"outcome": "not_found", "command": None}
            return resolve_element(elem)
        bx, by, bw, bh = (float(v) for v in mark["bbox_image_px"])
        px, py = image_px_to_pt(scenario, bx + bw / 2.0, by + bh / 2.0)
        return resolve_point(px, py)

    if kind == "image_px":
        px, py = image_px_to_pt(scenario, float(mo["point"][0]), float(mo["point"][1]))
        return resolve_point(px, py)

    raise ValueError(f"Unsupported model_output kind: {kind!r}")


# ---------------------------------------------------------------------------
# 2. Pure-Python RGBA image buffer & valid PNG encoder/decoder (zero deps)
# ---------------------------------------------------------------------------

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

_DIGIT_FONT_5X7: dict[str, tuple[int, ...]] = {
    "0": (0b01110, 0b10001, 0b10011, 0b10101, 0b11001, 0b10001, 0b01110),
    "1": (0b00100, 0b01100, 0b00100, 0b00100, 0b00100, 0b00100, 0b01110),
    "2": (0b01110, 0b10001, 0b00001, 0b00110, 0b01000, 0b10000, 0b11111),
    "3": (0b11110, 0b00001, 0b00001, 0b01110, 0b00001, 0b00001, 0b11110),
    "4": (0b00010, 0b00110, 0b01010, 0b10010, 0b11111, 0b00010, 0b00010),
    "5": (0b11111, 0b10000, 0b11110, 0b00001, 0b00001, 0b10001, 0b01110),
    "6": (0b00110, 0b01000, 0b10000, 0b11110, 0b10001, 0b10001, 0b01110),
    "7": (0b11111, 0b00001, 0b00010, 0b00100, 0b01000, 0b01000, 0b01000),
    "8": (0b01110, 0b10001, 0b10001, 0b01110, 0b10001, 0b10001, 0b01110),
    "9": (0b01110, 0b10001, 0b10001, 0b01111, 0b00001, 0b00010, 0b01100),
}


def _png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(chunk_type)
    crc = zlib.crc32(payload, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + chunk_type + payload + struct.pack(">I", crc)


def _paeth_predictor(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


class RGBAImage:
    """In-memory 8-bit RGBA framebuffer with fast pure-Python PNG encoding and drawing."""

    def __init__(
        self,
        width: int,
        height: int,
        data: bytearray | bytes | None = None,
        bg: tuple[int, int, int, int] = (244, 246, 250, 255),
    ) -> None:
        if width <= 0 or height <= 0:
            raise ValueError("RGBAImage dimensions must be positive")
        self.width = int(width)
        self.height = int(height)
        expected = self.width * self.height * 4
        if data is None:
            pixel = bytes((bg[0] & 0xFF, bg[1] & 0xFF, bg[2] & 0xFF, bg[3] & 0xFF))
            self.data = bytearray(pixel * (self.width * self.height))
        else:
            if len(data) != expected:
                raise ValueError(f"Expected {expected} RGBA bytes, got {len(data)}")
            self.data = bytearray(data) if not isinstance(data, bytearray) else data

    def clone(self) -> "RGBAImage":
        return RGBAImage(self.width, self.height, bytearray(self.data))

    def get_pixel(self, x: int, y: int) -> tuple[int, int, int, int]:
        idx = (y * self.width + x) * 4
        d = self.data
        return (d[idx], d[idx + 1], d[idx + 2], d[idx + 3])

    def set_pixel(self, x: int, y: int, rgba: tuple[int, int, int, int]) -> None:
        if 0 <= x < self.width and 0 <= y < self.height:
            idx = (y * self.width + x) * 4
            self.data[idx : idx + 4] = bytes(rgba)

    def fill_rect(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        rgba: tuple[int, int, int, int],
    ) -> None:
        x0 = max(0, int(x))
        y0 = max(0, int(y))
        x1 = min(self.width, int(x + w))
        y1 = min(self.height, int(y + h))
        if x1 <= x0 or y1 <= y0:
            return
        span_w = x1 - x0
        row_bytes = bytes((rgba[0] & 0xFF, rgba[1] & 0xFF, rgba[2] & 0xFF, rgba[3] & 0xFF)) * span_w
        stride = self.width * 4
        byte_w = span_w * 4
        buf = self.data
        for row in range(y0, y1):
            start = row * stride + x0 * 4
            buf[start : start + byte_w] = row_bytes

    def stroke_rect(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        rgba: tuple[int, int, int, int],
        thickness: int = 2,
    ) -> None:
        t = max(1, int(thickness))
        self.fill_rect(x, y, w, t, rgba)
        self.fill_rect(x, y + h - t, w, t, rgba)
        self.fill_rect(x, y, t, h, rgba)
        self.fill_rect(x + w - t, y, t, h, rgba)

    def draw_digits(
        self,
        x: int,
        y: int,
        text: str,
        fg: tuple[int, int, int, int] = (255, 255, 255, 255),
        scale: int = 1,
    ) -> None:
        cx = int(x)
        sc = max(1, int(scale))
        for ch in text:
            glyph = _DIGIT_FONT_5X7.get(ch)
            if glyph is None:
                cx += 4 * sc
                continue
            for row_idx, bits in enumerate(glyph):
                for col_idx in range(5):
                    if bits & (1 << (4 - col_idx)):
                        self.fill_rect(
                            cx + col_idx * sc,
                            int(y) + row_idx * sc,
                            sc,
                            sc,
                            fg,
                        )
            cx += 6 * sc

    def crop(self, x: int, y: int, w: int, h: int) -> "RGBAImage":
        x0 = max(0, min(self.width - 1, int(x)))
        y0 = max(0, min(self.height - 1, int(y)))
        x1 = max(x0 + 1, min(self.width, int(x + w)))
        y1 = max(y0 + 1, min(self.height, int(y + h)))
        cw, ch = x1 - x0, y1 - y0
        out = bytearray(cw * ch * 4)
        src_stride = self.width * 4
        dst_stride = cw * 4
        for row in range(ch):
            s_off = (y0 + row) * src_stride + x0 * 4
            d_off = row * dst_stride
            out[d_off : d_off + dst_stride] = self.data[s_off : s_off + dst_stride]
        return RGBAImage(cw, ch, out)

    def downscale(self, factor: int) -> "RGBAImage":
        f = max(1, int(factor))
        if f == 1:
            return self.clone()
        nw = max(1, self.width // f)
        nh = max(1, self.height // f)
        out = bytearray(nw * nh * 4)
        src = self.data
        src_w = self.width
        for ny in range(nh):
            sy = min(self.height - 1, ny * f + f // 2)
            row_base = sy * src_w
            dst_base = ny * nw
            for nx in range(nw):
                sx = min(src_w - 1, nx * f + f // 2)
                s_idx = (row_base + sx) * 4
                d_idx = (dst_base + nx) * 4
                out[d_idx : d_idx + 4] = src[s_idx : s_idx + 4]
        return RGBAImage(nw, nh, out)

    def to_png_bytes(self, compress_level: int = 1) -> bytes:
        ihdr = struct.pack(">IIBBBBB", self.width, self.height, 8, 6, 0, 0, 0)
        stride = self.width * 4
        scanlines = bytearray((stride + 1) * self.height)
        src = self.data
        for row in range(self.height):
            d_off = row * (stride + 1)
            scanlines[d_off] = 0  # Filter type 0 (None)
            s_off = row * stride
            scanlines[d_off + 1 : d_off + 1 + stride] = src[s_off : s_off + stride]
        compressed = zlib.compress(bytes(scanlines), level=compress_level)
        return (
            PNG_SIGNATURE
            + _png_chunk(b"IHDR", ihdr)
            + _png_chunk(b"IDAT", compressed)
            + _png_chunk(b"IEND", b"")
        )

    @classmethod
    def from_png_bytes(cls, png: bytes) -> "RGBAImage":
        if not png.startswith(PNG_SIGNATURE):
            raise ValueError("Invalid PNG signature")
        pos = len(PNG_SIGNATURE)
        width = height = color_type = None
        idat_parts: list[bytes] = []
        while pos + 8 <= len(png):
            length = struct.unpack(">I", png[pos : pos + 4])[0]
            ctype = png[pos + 4 : pos + 8]
            payload = png[pos + 8 : pos + 8 + length]
            pos += 12 + length
            if ctype == b"IHDR":
                width, height, bit_depth, color_type, comp, filt, interlace = struct.unpack(
                    ">IIBBBBB", payload
                )
                if bit_depth != 8 or color_type not in (2, 6) or comp != 0 or filt != 0 or interlace != 0:
                    raise ValueError("Only 8-bit non-interlaced RGB/RGBA PNGs are supported")
            elif ctype == b"IDAT":
                idat_parts.append(payload)
            elif ctype == b"IEND":
                break
        if width is None or height is None or color_type is None:
            raise ValueError("Missing IHDR in PNG")
        bpp = 4 if color_type == 6 else 3
        raw = zlib.decompress(b"".join(idat_parts))
        row_bytes = width * bpp
        expected = height * (1 + row_bytes)
        if len(raw) < expected:
            raise ValueError("Truncated PNG IDAT stream")
        recon = bytearray(height * row_bytes)
        for r in range(height):
            f_type = raw[r * (1 + row_bytes)]
            s_start = r * (1 + row_bytes) + 1
            d_start = r * row_bytes
            for i in range(row_bytes):
                x = raw[s_start + i]
                a = recon[d_start + i - bpp] if i >= bpp else 0
                b = recon[d_start - row_bytes + i] if r > 0 else 0
                c = recon[d_start - row_bytes + i - bpp] if (r > 0 and i >= bpp) else 0
                if f_type == 0:
                    val = x
                elif f_type == 1:
                    val = (x + a) & 0xFF
                elif f_type == 2:
                    val = (x + b) & 0xFF
                elif f_type == 3:
                    val = (x + ((a + b) >> 1)) & 0xFF
                elif f_type == 4:
                    val = (x + _paeth_predictor(a, b, c)) & 0xFF
                else:
                    raise ValueError(f"Unsupported PNG filter {f_type}")
                recon[d_start + i] = val

        if bpp == 4:
            return cls(width, height, recon)
        rgba = bytearray(width * height * 4)
        for p in range(width * height):
            rgba[p * 4 : p * 4 + 3] = recon[p * 3 : p * 3 + 3]
            rgba[p * 4 + 3] = 255
        return cls(width, height, rgba)


# ---------------------------------------------------------------------------
# 3. 64-bit difference hash (dHash) & delta ROI cropping
# ---------------------------------------------------------------------------


def compute_dhash(image: RGBAImage | bytes) -> int:
    """Compute a 64-bit horizontal difference hash over a 9x8 luminance sample grid."""
    img = RGBAImage.from_png_bytes(image) if isinstance(image, (bytes, bytearray)) else image
    w, h = img.width, img.height
    buf = img.data
    xs = [min(w - 1, int((col + 0.5) * w / 9.0)) for col in range(9)]
    ys = [min(h - 1, int((row + 0.5) * h / 8.0)) for row in range(8)]

    bits = 0
    for y in ys:
        row_off = y * w
        lums: list[int] = []
        for x in xs:
            idx = (row_off + x) * 4
            lum = (77 * buf[idx] + 150 * buf[idx + 1] + 29 * buf[idx + 2]) >> 8
            lums.append(lum)
        for col in range(8):
            bits = (bits << 1) | (1 if lums[col] > lums[col + 1] else 0)
    return bits


def hamming_distance(hash_a: int, hash_b: int) -> int:
    return (int(hash_a) ^ int(hash_b)).bit_count()


def compute_changed_roi(
    prev: RGBAImage,
    curr: RGBAImage,
    step: int = 8,
    channel_threshold: int = 10,
    pad_px: int = 16,
) -> tuple[int, int, int, int] | None:
    """Compute a padded `(x, y, w, h)` bounding box of changed pixels between two frames."""
    if (prev.width, prev.height) != (curr.width, curr.height):
        return (0, 0, curr.width, curr.height)
    if prev.data == curr.data:
        return None

    w, h = curr.width, curr.height
    a, b = prev.data, curr.data
    stride = max(1, int(step))
    min_x, min_y = w, h
    max_x, max_y = -1, -1

    for y in range(0, h, stride):
        row_off = y * w
        for x in range(0, w, stride):
            idx = (row_off + x) * 4
            if (
                abs(a[idx] - b[idx]) > channel_threshold
                or abs(a[idx + 1] - b[idx + 1]) > channel_threshold
                or abs(a[idx + 2] - b[idx + 2]) > channel_threshold
            ):
                if x < min_x:
                    min_x = x
                if y < min_y:
                    min_y = y
                if x > max_x:
                    max_x = x
                if y > max_y:
                    max_y = y

    if max_x < 0:
        # Fine fallback if difference fell strictly between coarse sample points
        for idx in range(0, len(a), 4):
            if a[idx : idx + 3] != b[idx : idx + 3]:
                p = idx // 4
                px, py = p % w, p // w
                min_x = min(min_x, px)
                min_y = min(min_y, py)
                max_x = max(max_x, px)
                max_y = max(max_y, py)
        if max_x < 0:
            return None

    x0 = max(0, min_x - pad_px)
    y0 = max(0, min_y - pad_px)
    x1 = min(w, max_x + stride + pad_px)
    y1 = min(h, max_y + stride + pad_px)
    return (x0, y0, x1 - x0, y1 - y0)


@dataclass
class DeltaResult:
    changed: bool
    dhash: int
    distance: int
    roi: tuple[int, int, int, int] | None
    roi_image: RGBAImage | None


class FrameDeltaGate:
    """Skips unchanged frames via 64-bit dHash + byte/tile comparison and crops changed ROIs."""

    def __init__(self, hamming_threshold: int = 1) -> None:
        self.hamming_threshold = max(1, int(hamming_threshold))
        self._last_image: RGBAImage | None = None
        self._last_hash: int | None = None

    def reset(self) -> None:
        self._last_image = None
        self._last_hash = None

    def evaluate(self, image: RGBAImage) -> DeltaResult:
        h = compute_dhash(image)
        if self._last_image is None or self._last_hash is None:
            self._last_image = image.clone()
            self._last_hash = h
            roi = (0, 0, image.width, image.height)
            return DeltaResult(changed=True, dhash=h, distance=64, roi=roi, roi_image=image.clone())

        dist = hamming_distance(self._last_hash, h)
        roi = compute_changed_roi(self._last_image, image)
        changed = dist >= self.hamming_threshold or roi is not None
        if not changed:
            return DeltaResult(changed=False, dhash=h, distance=dist, roi=None, roi_image=None)

        self._last_image = image.clone()
        self._last_hash = h
        eff_roi = roi or (0, 0, image.width, image.height)
        cropped = image.crop(*eff_roi)
        return DeltaResult(
            changed=True,
            dhash=h,
            distance=dist,
            roi=eff_roi,
            roi_image=cropped,
        )


# ---------------------------------------------------------------------------
# 4. Set-of-Marks (SoM) numbered badge renderer
# ---------------------------------------------------------------------------

_BADGE_PALETTE = [
    (220, 38, 38, 255),   # Red
    (37, 99, 235, 255),   # Blue
    (5, 150, 105, 255),   # Emerald
    (124, 58, 237, 255),  # Purple
    (217, 119, 6, 255),   # Amber
]


def render_som_overlay(
    image: RGBAImage,
    elements: list[dict[str, Any]],
    display: dict[str, Any],
    capture: dict[str, Any],
) -> tuple[RGBAImage, list[dict[str, Any]], list[str]]:
    """Draw numbered Set-of-Marks boxes onto a cloned model-sized RGBAImage.

    Returns `(annotated_image, som_marks, text_listing_lines)`.
    """
    annotated = image.clone()
    som_marks: list[dict[str, Any]] = []
    listing_lines: list[str] = []

    interactive = [
        e
        for e in sorted(elements, key=lambda item: int(item.get("z", 0)))
        if e.get("enabled", True) and not e.get("blocker")
    ]

    for idx, elem in enumerate(interactive, start=1):
        gx, gy, gw, gh = (float(v) for v in elem["frame"])
        ix0, iy0 = pt_to_image_px(display, capture, gx, gy)
        ix1, iy1 = pt_to_image_px(display, capture, gx + gw, gy + gh)
        bx = int(round(ix0))
        by = int(round(iy0))
        bw = max(4, int(round(ix1 - ix0)))
        bh = max(4, int(round(iy1 - iy0)))

        color = _BADGE_PALETTE[(idx - 1) % len(_BADGE_PALETTE)]
        annotated.stroke_rect(bx, by, bw, bh, color, thickness=2)

        label_digits = str(idx)
        badge_w = 6 * len(label_digits) + 4
        badge_h = 11
        badge_x = max(0, min(annotated.width - badge_w, bx))
        badge_y = max(0, by - badge_h if by >= badge_h else by)
        annotated.fill_rect(badge_x, badge_y, badge_w, badge_h, color)
        annotated.draw_digits(badge_x + 2, badge_y + 2, label_digits, fg=(255, 255, 255, 255), scale=1)

        som_marks.append(
            {
                "mark": idx,
                "bbox_image_px": [bx, by, bw, bh],
                "element": elem["id"] if elem.get("has_ax", True) else elem.get("id"),
            }
        )
        label_text = str(elem.get("label") or elem.get("title") or "")
        role = str(elem.get("role") or "AXElement")
        listing_lines.append(f'#{elem["id"]} {role} "{label_text}" [mark={idx}]')

    return annotated, som_marks, listing_lines
