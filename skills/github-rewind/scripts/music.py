#!/usr/bin/env python3
"""Puts the tune for saved videos into a finished rewind page: python3 music.py rewind.html

Run it last. The tune is some 330,000 letters on one line, so opening the page afterwards is slow going for an agent.
"""
import base64, pathlib, sys

page = pathlib.Path(sys.argv[1] if len(sys.argv) == 2 else sys.exit(__doc__))
tune = base64.b64encode((pathlib.Path(__file__).resolve().parent.parent / "assets" / "music.aac").read_bytes())
html = page.read_bytes()
if html.count(b"{{MUSIC}}") != 1:
    sys.exit(f"{page} has no place for the tune: either it is in there already, or the page is not made from the template.")
page.write_bytes(html.replace(b"{{MUSIC}}", tune))
print(f"The tune is in {page}.")
