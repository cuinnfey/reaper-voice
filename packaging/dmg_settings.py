"""dmgbuild settings for the installer window (no AppleScript, no Finder: dmgbuild writes the .DS_Store itself).

Run by build_app.sh:  dmgbuild -s packaging/dmg_settings.py -D app=<.app> -D art=<art dir> -D icns=<.icns> "REAPER Voice" out.dmg"""
import os

app = defines["app"]            # noqa: F821  (dmgbuild injects `defines`)
art = defines["art"]            # noqa: F821
icns = defines.get("icns")      # noqa: F821

format = "UDZO"
filesystem = "HFS+"
files = [app]
symlinks = {"Applications": "/Applications"}          # keeps its normal Applications icon
background = os.path.join(art, "background.png")      # the @2x file next to it is picked up for Retina
icon = icns                                            # the volume icon
icon_size = 112
text_size = 13
window_rect = ((200, 120), (660, 400))                 # fixed size: matches the background
default_view = "icon-view"
show_icon_preview = False
show_status_bar = False
show_tab_view = False
show_toolbar = False
show_pathbar = False
show_sidebar = False
sidebar_width = 0
include_icon_view_settings = "auto"
icon_locations = {os.path.basename(app): (165, 190), "Applications": (495, 190)}
arrange_by = None
grid_offset = (0, 0)
grid_spacing = 100
label_pos = "bottom"
