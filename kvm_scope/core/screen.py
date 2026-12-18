"""What is on the SUT's screen, as a structure the AI can act on.

``parse()`` takes the OCR worker's layout read (text lines with their box,
text colour and background colour, plus focus frames and switches) and works
out, without any image library:

    kind      bios / uefi_shell / post / os / unknown
    style     graphical (a frame marks the focus) or text (colour marks it)
    title     the setup's own title in the header
    changes   the "N changes were made" counter, when the screen shows one
    tabs      the top menu of a text-mode setup, with the selected one
    menu      the left menu of a graphical setup, with the selected one
    page      the page title (text mode: the selected tab)
    options   [{label, value, kind, focused, at}] in screen order
    focus     the focused option's label
    buttons   short labels in the footer (APPLY CHANGES, EXIT)
    keys      the key legend (F10: Save & Exit, ...)
    help      the help text beside the options

Everything here is a reading of pixels, not a fact from the firmware: OCR
mixes up look-alikes and layouts differ between vendors. ``confidence`` says
how much of the screen fitted the shapes above; the caller falls back to a
screenshot when it is low.
"""

from __future__ import annotations

import re

from .bios_guard import looks_like_bios

HEADER, FOOTER = 0.08, 0.92          # share of the height
HELP_FROM = 0.65                     # text-mode help panel starts this far right
SWITCH_WORDS = {"on": "ON", "off": "OFF", "enabled": "Enabled", "disabled": "Disabled"}
SHELL = re.compile(r"(^|\s)(shell>|fs\d+:\\?\S*>)", re.I)
POST = re.compile(r"press\s+(f\d+|del|esc|delete)\b|<f\d+>|\bf\d+\s*=\s*\w", re.I)
OS_WORDS = ("recycle bin", "type here to search", "login:", "password:", "this pc",
            "task manager", "command prompt", "powershell", "ubuntu", "localhost login")
CHANGES = re.compile(r"(\d+)\s*changes?\s*(?:were|was|have\s+been|has\s+been)?\s*made", re.I)
LEGEND = re.compile(r"^\s*(?:[^\s:：]{1,8}|\S+/\S+)?\s*[:：]\s*\S")


def _mid(n):
    return n["x"] + n["w"] / 2, n["y"] + n["h"] / 2


def _inside(n, box, slack=4):
    cx, cy = _mid(n)
    return (box["x"] - slack <= cx <= box["x"] + box["w"] + slack
            and box["y"] - slack <= cy <= box["y"] + box["h"] + slack)


def _overlap(a, b):
    return not (a["x"] + a["w"] <= b["x"] or b["x"] + b["w"] <= a["x"]
                or a["y"] + a["h"] <= b["y"] or b["y"] + b["h"] <= a["y"])


def _dist(a, b):
    if not a or not b:
        return 0
    return sum(abs(x - y) for x, y in zip(a, b))


def _bright(c):
    return sum(c) if c else 0


def _rows(lines):
    """Lines sharing a row, top to bottom, each row left to right."""
    rows = []
    for n in sorted(lines, key=lambda n: n["y"] + n["h"] / 2):
        cy = n["y"] + n["h"] / 2
        if rows and abs(cy - rows[-1]["cy"]) < min(n["h"], rows[-1]["h"]) / 2:
            rows[-1]["parts"].append(n)
        else:
            rows.append({"cy": cy, "h": n["h"], "parts": [n]})
    for r in rows:
        r["parts"].sort(key=lambda n: n["x"])
    return rows


def _usual(colours):
    """The colour most of the others are close to."""
    colours = [c for c in colours if c]
    if not colours:
        return None
    return max(colours, key=lambda c: sum(_dist(c, o) < 90 for o in colours))


def _odd_one(items, colour_of, min_items=3):
    """Index of the single item whose colour stands out, or None."""
    if len(items) < min_items:
        return None
    usual = _usual([colour_of(i) for i in items])
    odd = [k for k, i in enumerate(items) if colour_of(i) and _dist(colour_of(i), usual) > 150]
    return odd[0] if len(odd) == 1 else None


def _value(text):
    v = text.strip()
    if v.startswith("[") and v.endswith("]"):
        v = v[1:-1].strip()
    return v


def classify(text, has_options):
    low = text.lower()
    if SHELL.search(text):
        return "uefi_shell"
    if looks_like_bios(text) or (has_options and re.search(r"select (item|screen)|change opt", low)):
        return "bios"
    if POST.search(text):
        return "post"
    if any(w in low for w in OS_WORDS):
        return "os"
    return "unknown"


def parse(read):
    """read: the OCR worker's layout answer. Returns the structure above."""
    width, height = read.get("width") or 1, read.get("height") or 1
    lines = [dict(n) for n in read.get("lines", []) if n.get("text", "").strip()]
    frames = list(read.get("frames") or [])
    # A "switch" drawn over text is a letter, not a switch.
    switches = [s for s in read.get("switches") or [] if not any(_overlap(s, n) for n in lines)]
    text = "\n".join(" ".join(p["text"] for p in r["parts"]) for r in _rows(lines))
    out = {"kind": "unknown", "style": "graphical" if frames or switches else "text",
           "title": None, "changes": None, "tabs": [], "menu": [], "page": None, "options": [],
           "focus": None, "buttons": [], "keys": [], "help": [], "text": text}
    m = CHANGES.search(text)
    if m:
        out["changes"] = int(m.group(1))

    head = [n for n in lines if _mid(n)[1] < height * HEADER]
    foot = [n for n in lines if _mid(n)[1] > height * FOOTER]
    body = [n for n in lines if n not in head and n not in foot]

    # Header: a row of several short items is a tab bar; the rest is the title.
    for row in _rows(head):
        parts = row["parts"]
        short = [p for p in parts if len(p["text"].split()) <= 4 and "copyright" not in p["text"].lower()]
        if len(parts) >= 3 and len(short) == len(parts):
            odd = _odd_one(parts, lambda p: p.get("bg"))
            out["tabs"] = [{"name": p["text"], "selected": k == odd} for k, p in enumerate(parts)]
        elif out["title"] is None:
            out["title"] = max(parts, key=lambda p: p["h"])["text"]
    for n in foot:
        t = n["text"].strip()
        if len(t.split()) <= 3 and not CHANGES.search(t) and "copyright" not in t.lower():
            out["buttons"].append(t)

    # Help panel and key legend on the right (text-mode setups).
    side = [n for n in body if n["x"] > width * HELP_FROM]
    if side and not any(n["x"] + n["w"] > width * HELP_FROM and n["x"] < width * 0.5 for n in body):
        body = [n for n in body if n not in side]
        for n in sorted(side, key=lambda n: n["y"]):
            (out["keys"] if LEGEND.match(n["text"]) else out["help"]).append(n["text"].strip())
        out["help"] = [" ".join(out["help"])] if out["help"] else []

    # Left menu: a column of items in the left quarter. Option labels of a
    # text-mode setup form such a column too, but their values line up in a
    # second column on the same rows; a menu's neighbours are whatever the
    # page happens to show, so they do not line up.
    column = [n for n in body if n["x"] < width * 0.25 and n["x"] + n["w"] < width * 0.3]
    if column:
        x0 = min(n["x"] for n in column)
        column = [n for n in column if n["x"] - x0 < width * 0.02]
    partners = []
    for n in column:
        cy = n["y"] + n["h"] / 2
        beside = [o for o in body if o is not n and o["x"] > n["x"] + n["w"]
                  and abs(o["y"] + o["h"] / 2 - cy) < min(o["h"], n["h"]) / 2]
        if beside:
            partners.append(min(o["x"] for o in beside))
    table = (len(partners) >= len(column) / 2 and partners
             and max(partners) - min(partners) < width * 0.015)
    framed = any(_inside(n, f) for n in column for f in frames)
    if len(column) >= 4 and (framed or not table):
        sel = [k for k, n in enumerate(column) if any(_inside(n, f) for f in frames)]
        if not sel:
            odd = _odd_one(column, lambda n: n.get("fg"))
            odd = odd if odd is not None else _odd_one(column, lambda n: n.get("bg"))
            sel = [odd] if odd is not None else [k for k, n in enumerate(column) if n.get("highlight")][:1]
        out["menu"] = [{"name": n["text"], "selected": k in sel} for k, n in enumerate(column)]
        body = [n for n in body if n not in column]
    menu_sel = next((m["name"] for m in out["menu"] if m["selected"]), None)

    # Page title: a clearly taller line at the top of the content.
    if body:
        heights = sorted(n["h"] for n in body)
        usual_h = heights[len(heights) // 2]
        top = min(body, key=lambda n: n["y"])
        if top["h"] >= usual_h * 1.25:
            out["page"] = top["text"]
            body = [n for n in body if n is not top]
    if out["page"] is None:
        out["page"] = next((t["name"] for t in out["tabs"] if t["selected"]), None) or menu_sel

    # Options: label and value on one row, or the value on the next row (graphical).
    rows = _rows(body)
    options, used = [], set()
    for k, row in enumerate(rows):
        if k in used:
            continue
        label = row["parts"][0]
        opt = {"label": label["text"].strip(), "value": None, "kind": "section",
               "at": [round(_mid(label)[0]), round(_mid(label)[1])], "_lines": [label]}
        if len(row["parts"]) > 1:
            opt["value"] = _value(" ".join(p["text"] for p in row["parts"][1:]))
            opt["kind"] = "choice" if row["parts"][1]["text"].strip().startswith("[") else "text"
            opt["_lines"] += row["parts"][1:]
        elif k + 1 < len(rows) and len(rows[k + 1]["parts"]) == 1:
            nxt = rows[k + 1]["parts"][0]
            gap = nxt["y"] - (label["y"] + label["h"])
            dimmer = _bright(nxt.get("fg")) > _bright(label.get("fg")) + 60
            word = nxt["text"].strip().lower() in SWITCH_WORDS
            if 0 <= gap < label["h"] * 0.8 and nxt["x"] >= label["x"] - 10 and (dimmer or word):
                opt["value"] = nxt["text"].strip()
                opt["kind"] = "text"
                opt["_lines"].append(nxt)
                used.add(k + 1)
        band = [label["y"], max(n["y"] + n["h"] for n in opt["_lines"])]
        sw = next((s for s in switches if band[0] - 4 <= s["y"] + s["h"] / 2 <= band[1] + 4), None)
        if sw is not None:
            opt["kind"], opt["value"] = "switch", "ON" if sw["on"] else "OFF"
        elif opt["value"] and opt["value"].lower() in SWITCH_WORDS:
            opt["value"] = SWITCH_WORDS[opt["value"].lower()]
        options.append(opt)

    # Focus: inside a frame, else the one row drawn in a different colour.
    real = [o for o in options if o["kind"] != "section"]
    focused = None
    content_frames = [f for f in frames if not any(_inside(n, f) for n in column)] if out["menu"] else frames
    for o in real:
        if any(_inside(o["_lines"][0], f) for f in content_frames):
            focused = o
            break
    if focused is None and real:
        odd = _odd_one(real, lambda o: o["_lines"][0].get("fg"))
        if odd is None:
            odd = _odd_one(real, lambda o: o["_lines"][0].get("bg"))
        if odd is None:
            odd = next((k for k, o in enumerate(real) if o["_lines"][0].get("highlight")), None)
        focused = real[odd] if odd is not None else None
    for o in options:
        o["focused"] = o is focused
        del o["_lines"]
    out["options"] = options
    out["focus"] = focused["label"] if focused else None
    if focused is None and out["menu"] and menu_sel:
        out["focus"] = menu_sel      # nothing chosen on the right: the menu has the focus

    out["kind"] = classify(text, bool(real))
    if out["kind"] != "bios":
        out["tabs"], out["menu"], out["options"], out["focus"], out["page"] = [], [], [], None, None
    fitted = sum(1 for o in real if o["value"]) + len(out["menu"]) + len(out["tabs"])
    out["confidence"] = round(min(1.0, fitted / 6), 2) if out["kind"] == "bios" else 0.0
    return out


def summary(screen):
    """A few lines of plain text for the AI and the timeline."""
    if screen["kind"] != "bios":
        return f"畫面：{screen['kind']}"
    parts = [f"BIOS Setup（{'圖形化' if screen['style'] == 'graphical' else '文字模式'}）"]
    if screen["page"]:
        parts.append(f"頁 {screen['page']}")
    if screen["focus"]:
        parts.append(f"焦點 {screen['focus']}")
    if screen["changes"] is not None:
        parts.append(f"變更 {screen['changes']} 項")
    return " · ".join(parts)


# What the AI can do on each kind of screen; read_screen lists it so the AI
# does not try BIOS actions on a shell prompt, or typing into BIOS Setup.
TOOLS = {
    "bios": ["bios_read_page", "bios_goto", "bios_set", "bios_map_build", "hid_key", "click_at"],
    "uefi_shell": ["hid_type", "hid_key", "wait_for_text", "read_screen_text"],
    "post": ["wait_for_text", "hid_key"],
    "os": ["hid_type", "hid_key", "hid_mouse", "click_at", "read_screen_text"],
}


def tools_for(kind):
    return TOOLS.get(kind, ["capture_frame", "read_screen_text"])
