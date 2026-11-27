# ChezaDodge arena packs

3D worlds downloaded by the game the first time an arena is played
(see `scripts/packs.gd` in the game). Each `.pck` is a Godot resource pack
built by `tools/build_packs.gd` from the worlds made with `tools/arenas/*.py`
on the main branches (Poly Haven / ambientCG textures are CC0).

`v1/` matches `Packs.VERSION = 1` in the game.

0.9.5 adds the location worlds (Liberty Island, House 17.2, the yacht, the
underground garage, the cyber city, Green Hills, wonderfulWorld and the
desert), exported by `tools/arenas/locations.py` from the scenes uploaded for
the game. Their textures are capped at 4096 px and GPU-compressed (both the
desktop and the mobile variants are in each pack), so every pack stays under
100 MB.

0.9.5b adds the five new characters (the Realism Cast) for the online APK:
`hq_shared` (textures they share) and one pack per character (`hq_skinny`,
`hq_rani`, `hq_hs003`, `hq_rh013`, `hq_afman`: model, own textures,
animations), downloaded together on first launch. They are built by
`tools/build_packs.gd -- chars` from game-ready, GPU-compressed data and carry
the phone texture variants only (desktop and offline builds have the
characters inside).
