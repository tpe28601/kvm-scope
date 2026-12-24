"""What is on the SUT's screen, as a structure the AI can act on.

``parse()`` takes the OCR worker's layout read (text lines with their box,
text colour and background colour, plus focus frames and switches) and works
out, without any image library:

    kind      bios / boot_menu / uefi_shell / post / os / unknown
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
    pointer   True for a graphical setup driven by the mouse: a left menu whose
              open page is marked by a coloured bar, with switches above it.
              Arrow keys reach those switches there, so bios_nav clicks instead.
    side      [{label, value, at}] the switches above such a menu
    more      a scroll bar shows that the page goes on below
    scroll    {down: [x, y], top, height} the arrow to click and the thumb, or None

Everything here is a reading of pixels, not a fact from the firmware: OCR
mixes up look-alikes and layouts differ between vendors. ``confidence`` says
how much of the screen fitted the shapes above; the caller falls back to a
screenshot when it is low.
"""

from __future__ import annotations

import re

from .bios_guard import SETUP_ONLY, looks_like_bios

HEADER, FOOTER = 0.08, 0.92          # share of the height
HELP_FROM = 0.65                     # text-mode help panel starts this far right
SWITCH_WORDS = {"on": "ON", "off": "OFF", "enabled": "Enabled", "disabled": "Disabled"}
SHELL = re.compile(r"(^|\s)(shell>|fs\d+:\\?\S*>)", re.I)
POST = re.compile(r"press\s+(f\d+|del|esc|delete)\b|<f\d+>|\bf\d+\s*=\s*\w", re.I)
OS_WORDS = ("recycle bin", "type here to search", "login:", "password:", "this pc",
            "task manager", "command prompt", "powershell", "ubuntu", "localhost login")
KEY_NAME = re.compile(r"\bf\d{1,2}\b|\b(del|delete|esc|escape)\b", re.I)
MENU_TITLE = re.compile(r"pre-?\s*boot\s*tasks|one.?time\s*boot\s*(settings|menu)|select\s*(a\s*)?boot\s*device"
                        r"|boot\s*(device|option)?\s*(menu|manager)", re.I)
BOOT_DEVICE = re.compile(r"windows\s*boot\s*manager|\buefi\b|\bnvme\b|\busb\b|\bpxe\b|\bipv[46]\b|\bnic\b|\bssd\b|\bhdd\b"
                         r"|\bnetwork\b|\bhard\s*dis[ck]\b|\bcd|\bdvd", re.I)
CHANGES = re.compile(r"(\d+)\s*changes?\s*(?:were|was|have\s+been|has\s+been)?\s*made", re.I)
# Only Setup lets options be changed and saved, so only its boot page looks like this.
SETUP_PAGE = re.compile(r"\bf10\b\W*save|change\s*opt|select\s*screen|boot\s*option\s*#?\s*\d+\W*\[|boot\s*option\s*priorit", re.I)
FIRMWARE_MENU = re.compile(r"\buefi\s+(?=boot\s*(device|option)?\s*(menu|manager))", re.I)
KEY_TITLE = re.compile(r"\W*f\d{1,2}\W{1,3}(one.?time\s*)?boot\s*(device|option|selection)?\s*menu\W*", re.I)
KEY_OPENS = re.compile(r"\b(setup|bios|boot|menu|diagnostics?|recovery|network)\b", re.I)
SETUP_PAGES = {"main", "advanced", "security", "storage", "power", "power management", "performance", "passwords",
               "display", "overview", "system logs", "boot", "exit", "save & exit", "chipset", "boot configuration",
               "integrated devices", "connection", "virtualization support", "system management", "authentication"}
LEGEND = re.compile(r"^\s*(?:[^\s:：]{1,8}|\S+/\S+)?\s*[:：]\s*\S")


def _mid(n):
    return n["x"] + n["w"] / 2, n["y"] + n["h"] / 2


def _inside(n, box, slack=4):
    cx, cy = _mid(n)
    return (box["x"] - slack <= cx <= box["x"] + box["w"] + slack
            and box["y"] - slack <= cy <= box["y"] + box["h"] + slack)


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


def _covered(s, lines):
    """Is this "switch" a letter? Then a text line lies over most of it."""
    for n in lines:
        w = min(s["x"] + s["w"], n["x"] + n["w"]) - max(s["x"], n["x"])
        h = min(s["y"] + s["h"], n["y"] + n["h"]) - max(s["y"], n["y"])
        if w > 0 and h > 0 and w * h > s["w"] * s["h"] * 0.25:
            return True
    return False


def _side_menu(body, bars, switches, width):
    """The left menu of a setup that is driven by the mouse, or None. The menu is
    the longest evenly spaced run of the left column: the switches above it and
    a lone "About" below it are not pages."""
    column = [n for n in body if n["x"] < width * 0.25 and n["x"] + n["w"] < width * 0.3]
    if not column:
        return None
    x0 = min(n["x"] for n in column)
    column = sorted((n for n in column if n["x"] - x0 < width * 0.02), key=lambda n: n["y"])
    gaps = [b["y"] + b["h"] / 2 - a["y"] - a["h"] / 2 for a, b in zip(column, column[1:])]
    if len(gaps) < 3:
        return None
    pitch, runs = sorted(gaps)[len(gaps) // 2], [[column[0]]]
    for n, gap in zip(column[1:], gaps):
        if gap > pitch * 2.2:
            runs.append([])
        runs[-1].append(n)
    menu = max(runs, key=len)
    if len(menu) < 4:
        return None
    top, bottom = menu[0]["y"], menu[-1]["y"] + menu[-1]["h"]
    right = max(n["x"] + n["w"] for n in menu)
    content = min([n["x"] for n in body if n["x"] > right and top <= _mid(n)[1] <= bottom] or [width * 0.25])
    # The page's title is large and stands over the content, which starts no further right.
    tall = sorted(n["h"] for n in menu)[len(menu) // 2] * 1.35
    content = min([content] + [n["x"] - width * 0.01 for n in body if n["x"] > right and n["h"] >= tall and n["y"] < top])
    side = [n for n in body if n not in menu and n["x"] + n["w"] < content]
    marks = [k for k, n in enumerate(menu) if any(
        b["x"] + b["w"] <= n["x"] + 2 and n["x"] - b["x"] < width * 0.02
        and b["y"] <= _mid(n)[1] <= b["y"] + b["h"] for b in bars)]
    above = [s for s in switches if s["x"] + s["w"] < content and s["y"] < top]
    if not (marks or above or any(n["text"].strip().lower() in ("on", "off") for n in side)):
        return None
    # The whole row is the button. Beside the text the pointer hides no letters.
    at = round(min(right + (content - right) * 0.3, content - 20))
    toggles = []
    for s in above:
        card = sorted((n for n in side if abs(n["x"] - s["x"]) < 15 and 0 < s["y"] - n["y"] < s["h"] * 5),
                      key=lambda n: n["y"])
        toggles.append({"label": " ".join(n["text"].strip() for n in card) or None,
                        "value": "ON" if s["on"] else "OFF",
                        "at": [round(_mid(s)[0]), round(_mid(s)[1])]})
    return {"menu": menu, "marks": marks, "side": side, "toggles": toggles, "click_x": at}


def _squash(text):
    return re.sub(r"\W+", "", text or "").lower()


def _choices(names, left, circles, switches):
    """Several circles, one of them filled: [(the name they stand under or None, their
    texts, the chosen ones, lines that only explain a circle)]. ``left``: every line of
    the page, to see where the explanations end."""
    def text_of(c):
        beside = [n for n in names if abs(_mid(n)[1] - _mid(c)[1]) < n["h"] * 0.6 and 0 < n["x"] - c["x"] - c["w"] < n["h"] * 1.5]
        return min(beside, key=lambda n: n["x"], default=None)
    marked = {}
    for c in sorted(circles, key=lambda c: c["on"]):
        n = text_of(c)
        if n is not None:
            marked[id(n)] = (n, c)
    if not marked:
        return []
    out = {}
    for row in _rows([n for n, _c in marked.values()]):
        parts, edge = list(row["parts"]), min(marked[id(n)][1]["x"] for n in row["parts"]) + 5
        parts += [n for n in names if id(n) not in marked and n["x"] > edge and abs(_mid(n)[1] - row["cy"]) < n["h"] / 2]
        if len(parts) < 2:
            continue                        # one alone is no choice: the knob of a pale switch
        above = [n for n in names if id(n) not in marked and n["x"] <= edge and n["y"] < parts[0]["y"] - 5]
        name = max(above, key=lambda n: n["y"], default=None)
        if name is not None and any(name["y"] < s["y"] < parts[0]["y"] and s["x"] <= edge + 5 for s in switches):
            name = None                     # that one belongs to a switch in between
        end = min((n["y"] for n in left if n["x"] <= edge and n["y"] > parts[0]["y"] + 5), default=float("inf"))
        about = [n for n in names if parts[0]["y"] + 5 < n["y"] < end and any(abs(n["x"] - p["x"]) <= 12 for p in parts)
                 and id(n) not in marked]
        group = out.setdefault(id(name) if name is not None else id(row), (name, [], [], []))
        group[1].extend(sorted(parts, key=lambda n: n["x"]))
        group[2].extend(n for n in parts if id(n) in marked and marked[id(n)][1]["on"])
        group[3].extend(about)
    return list(out.values())


def _greyed(n):
    """Drawn so pale that it cannot be changed now."""
    return bool(n.get("fg") and n.get("bg")) and abs(_bright(n["bg"]) - _bright(n["fg"])) < 230


def _pointer_page(found, body, switches, circles, height, out):
    """Fill in page, menu and options of a setup driven by the mouse."""
    menu = found["menu"]
    content = [n for n in body if n not in menu and n not in found["side"]]
    # The banner over the content names the open page. Only it: the mark in the
    # menu can sit on an entry that is not open yet.
    heights = sorted(n["h"] for n in content)
    usual = heights[len(heights) // 2] if heights else 0
    banner = max((n for n in content if _mid(n)[1] < height * 0.15 and n["h"] >= usual * 1.2),
                 key=lambda n: n["h"], default=None)
    if banner:
        out["page"] = banner["text"].strip()
        edge = banner["y"] + banner["h"] * 1.25
        out["buttons"] += [n["text"].strip() for n in content if n is not banner and _mid(n)[1] < edge]
        content = [n for n in content if _mid(n)[1] >= edge]
    thumb = out["scroll"]
    if thumb:                               # its arrows read as a "4" or an "A"
        content = [n for n in content if not thumb["left"] - 8 <= n["x"] + n["w"] / 2 <= thumb["right"] + 8]
    marks = found["marks"]
    named = [k for k, n in enumerate(menu) if out["page"] and _squash(n["text"]) == _squash(out["page"])]
    if len(marks) != 1 and named:
        marks = named
    out["menu"] = [{"name": n["text"].strip(), "selected": k in marks[:1],
                    "at": [found["click_x"], round(_mid(n)[1])]} for k, n in enumerate(menu)]
    out["side"], out["pointer"] = found["toggles"], True

    order = [n for r in _rows(content) for n in r["parts"]]
    prose = [n for n in order if len(n["text"].split()) > 8 or n["text"].strip().endswith((".", ":"))]
    names = [n for n in order if n not in prose]
    values, valued, taken, choices = {}, {}, [], {}
    within = [s for s in switches if height * HEADER < s["y"] < height * FOOTER]
    for name, texts, chosen, about in _choices(names, order, circles, within):
        taken += about
        if name is not None:
            taken += texts
            # Two dots or none: which one is chosen is not known.
            sure = chosen[0] if len(chosen) == 1 else None
            values[id(name)] = ("choice", sure["text"].strip() if sure else None, sure or texts[0])
            choices[id(name)] = [n["text"].strip() for n in texts]
    for s in sorted(within, key=lambda s: s["y"]):
        word = next((n for n in names if n["text"].strip().lower() in SWITCH_WORDS
                     and 0 <= n["x"] - s["x"] < s["w"] * 3 and abs(_mid(n)[1] - _mid(s)[1]) < s["h"]), None)
        above = [n for n in names if n is not word and id(n) not in values and n not in taken and abs(n["x"] - s["x"]) < 15
                 and 0 < s["y"] - n["y"] and not n["text"].strip().startswith("-")]
        if word is not None:
            taken.append(word)
        if above:
            values[id(max(above, key=lambda n: n["y"]))] = ("switch", "ON" if s["on"] else "OFF", s)
    for word in names:                      # the switch itself was not made out: its word says enough
        if word in taken or word["text"].strip().lower() not in ("on", "off") or any(
                n is not word and abs(_mid(n)[1] - _mid(word)[1]) < word["h"] / 2 for n in names):
            continue
        above = [n for n in names if id(n) not in values and n not in taken and n["y"] < word["y"]
                 and word["h"] < word["x"] - n["x"] < word["h"] * 3]
        if above:
            taken.append(word)
            values[id(max(above, key=lambda n: n["y"]))] = ("switch", word["text"].strip().upper(), dict(word, x=word["x"] - word["w"]))
    for n in names:                         # a grey value right under its dark name
        if id(n) in values or n in taken:
            continue
        under = [o for o in names if o is not n and o not in taken and abs(o["x"] - n["x"]) < 12
                 and -n["h"] * 0.3 <= o["y"] - n["y"] - n["h"] < n["h"] * 0.5
                 and _bright(o.get("fg")) > _bright(n.get("fg")) + 160]
        if under:
            taken.append(under[0])
            values[id(n)] = ("text", under[0]["text"].strip(), n)
            valued[id(n)] = under[0]
    options, rows = [], []
    for n in names:
        if n in taken or not _squash(n["text"]):
            continue
        kind, value, at = values.get(id(n), ("section", None, n))
        rows.append([n["x"], round(_mid(n)[1]), None if value is None else round(_mid(valued.get(id(n), at))[1])])
        options.append({"label": n["text"].strip(), "value": value, "kind": kind, "focused": False,
                        "at": [round(_mid(at)[0]), round(_mid(at)[1])]}
                       | ({"choices": choices[id(n)]} if id(n) in choices else {})
                       | ({"disabled": True} if _greyed(n) else {}))
    out["options"] = options
    # Where everything stands, for joining the screens of a scrolled page (bios_nav.PageRows).
    down = thumb["down"] if thumb else None
    out["spots"] = {"top": round(edge if banner else height * HEADER), "line": usual or 20,
                    "bottom": round(min(height * FOOTER, down[1] + height * 0.01) if down else height * FOOTER),
                    "thumb": [thumb["top"], thumb["height"]] if thumb else None, "rows": rows,
                    "lines": [[n["text"].strip(), n["x"], round(_mid(n)[1])] for n in order]}
    out["help"] = [" ".join(n["text"].strip() for n in prose)] if prose else []
    return options


def _menu_title(rows):
    """(row number of a boot menu's title, sure) or (None, False). A title is a short
    row that names the menu itself. "F12 Boot Menu" is one only when no other row
    offers a key: on a logo screen it is an offer."""
    offers = sum(bool(KEY_NAME.search(r) and KEY_OPENS.search(r)) for r in rows)
    for k, row in enumerate(rows):
        plain = FIRMWARE_MENU.sub("", row)            # "UEFI Boot Menu" is a title, "UEFI: USB Disk" a device
        if len(row.split()) > 6 or not MENU_TITLE.search(row) or BOOT_DEVICE.search(plain):
            continue
        if not KEY_NAME.search(row):
            return k, True
        if offers == 1 and KEY_TITLE.fullmatch(row.strip()):
            return k, True
    return None, False


def is_boot_menu(text):
    """Surely the one-time boot menu (F12): its title above at least one device, and
    nothing that only Setup shows. ``text``: one row per line."""
    if edits_settings(text):
        return False                # Setup has a boot page with the same devices
    rows = text.split("\n")
    title, sure = _menu_title(rows)
    if not sure or any(re.search(r"\bsetup\b", r, re.I) for r in rows[:title]):
        return False
    return any(BOOT_DEVICE.search(r) for r in rows[title + 1:] if not KEY_NAME.search(r))


def may_be_boot_menu(text):
    """Not surely a menu, but it has the title of one and no proof of Setup."""
    return not edits_settings(text) and _menu_title(text.split("\n"))[1]


def edits_settings(text):
    """Does the text say that settings can be changed and saved here?"""
    low = text.lower()
    return bool(CHANGES.search(text) or SETUP_PAGE.search(text) or any(w in low for w in SETUP_ONLY))


def proves_setup(text, options, names):
    """What only Setup shows. Its name alone proves nothing: a boot menu lists "BIOS
    Setup" too, and choosing the wrong entry there starts the machine. ``names``:
    the tab bar or left menu."""
    if edits_settings(text) or sum(n.strip().lower() in SETUP_PAGES for n in names) >= 3:
        return True
    return not may_be_boot_menu(text) and any(o["kind"] in ("choice", "switch") for o in options)


def classify(text, has_options, proven):
    """``proven``: see proves_setup(). A screen that looks like Setup without that is
    "unclear": nothing may work on it as if it were Setup."""
    low = text.lower()
    if is_boot_menu(text) and not proven:
        return "boot_menu"
    if SHELL.search(text):
        return "uefi_shell"
    if looks_like_bios(text) or (has_options and re.search(r"select (item|screen)|change opt", low)):
        if proven:
            return "bios"
        rows = text.split("\n")
        logo = any(KEY_NAME.search(r) and KEY_OPENS.search(r) for r in rows) and not any(BOOT_DEVICE.search(r) for r in rows)
        return "post" if logo and not may_be_boot_menu(text) else "unclear"
    if may_be_boot_menu(text):
        return "unclear"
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
    switches = [s for s in read.get("switches") or [] if not _covered(s, lines)]
    bars = list(read.get("bars") or [])
    text = "\n".join(" ".join(p["text"] for p in r["parts"]) for r in _rows(lines))
    out = {"kind": "unknown", "style": "graphical" if frames or switches or bars else "text",
           "title": None, "changes": None, "tabs": [], "menu": [], "page": None, "options": [],
           "focus": None, "buttons": [], "keys": [], "help": [],
           "pointer": False, "side": [], "text": text,
           "more": False, "scroll": None}
    thumb = max(read.get("thumbs") or [], key=lambda t: t["h"], default=None)
    if thumb:
        down = thumb.get("down")
        end = down[1] if down else height * 0.88
        out["more"] = end - thumb["y"] - thumb["h"] > 16
        out["scroll"] = {"down": down, "top": thumb["y"], "height": thumb["h"],
                         "left": thumb["x"], "right": thumb["x"] + thumb["w"]}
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

    menu_in_frame = any(f["x"] < width * 0.1 and f["w"] < width * 0.3 for f in frames)
    found = None if menu_in_frame or out["tabs"] else _side_menu(body, bars, switches, width)
    if found:
        real = [o for o in _pointer_page(found, body, switches, read.get("circles") or [], height, out) if o["kind"] != "section"]
        out["style"] = "graphical"
        out["focus"] = next((m["name"] for m in out["menu"] if m["selected"]), None)
        return _finish(out, text, real)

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
    return _finish(out, text, real)


def _finish(out, text, real):
    names = [t["name"] for t in out["tabs"] + out["menu"]]
    out["kind"] = classify(text, bool(real), proves_setup(text, real, names))
    if out["kind"] != "bios":
        out["tabs"], out["menu"], out["options"], out["focus"], out["page"] = [], [], [], None, None
        out["pointer"], out["side"] = False, []
        out.pop("spots", None)
    fitted = sum(1 for o in real if o["value"]) + len(out["menu"]) + len(out["tabs"])
    out["confidence"] = round(min(1.0, fitted / 6), 2) if out["kind"] == "bios" else 0.0
    return out


def summary(screen):
    """A few lines of plain text for the AI and the timeline."""
    old = (f"注意：畫面已 {screen['frame_age_ms'] / 1000:.0f} 秒沒有更新，這是舊畫面"
           if screen.get("stalled") else None)
    if screen["kind"] != "bios":
        what = {"boot_menu": "開機選單（選裝置會直接開機）",
                "unclear": "分不清是 BIOS Setup 還是開機選單，請看截圖確認"}.get(screen["kind"], screen["kind"])
        return f"畫面：{what}" + (f" · {old}" if old else "")
    parts = [f"BIOS Setup（{'圖形化' if screen['style'] == 'graphical' else '文字模式'}）"]
    if screen["page"]:
        parts.append(f"頁 {screen['page']}")
    if screen["focus"]:
        parts.append(f"焦點 {screen['focus']}")
    if screen["changes"] is not None:
        parts.append(f"變更 {screen['changes']} 項")
    if old:
        parts.append(old)
    return " · ".join(parts)


# What the AI can do on each kind of screen; read_screen lists it so the AI
# does not try BIOS actions on a shell prompt, or typing into BIOS Setup.
TOOLS = {
    "bios": ["bios_read_page", "bios_goto", "bios_set", "bios_map_build", "hid_key", "click_at"],
    "boot_menu": ["capture_frame", "read_screen_text", "hid_key", "click_at"],
    "unclear": ["capture_frame", "read_screen_text"],
    "uefi_shell": ["hid_type", "hid_key", "wait_for_text", "read_screen_text"],
    "post": ["wait_for_text", "hid_key"],
    "os": ["hid_type", "hid_key", "hid_mouse", "click_at", "read_screen_text"],
}


def tools_for(kind):
    return TOOLS.get(kind, ["capture_frame", "read_screen_text"])
