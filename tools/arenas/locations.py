"""New location arenas (0.9.4): the user's location assets, kept in their own
treatment (materials, lighting intent), exported as game worlds.

  python locations.py -- <id> [--find]

Each world is exported in its own coordinates (metres, Z up) next to a JSON
of court spots ([x, y, z, rot] in Godot coordinates); the game puts the chosen
spot at the court. Spots come from a height probe: a grid of rays finds flat,
clear rectangles big enough for a court and its run-off (16 x 6 m). Terrains
go to Terrain3D as height and colour maps (see the Godot side,
tools/build_terrains.gd) instead of meshes.
"""
import bpy, bmesh, sys, os, math, json, random
from mathutils import Vector, Matrix
from mathutils.bvhtree import BVHTree

D, X = "/opt/assets/cgt/dl/", "/opt/assets/cgt/x/"
GAME = "/home/user/chezadodge-kwepena-/"
OUT = GAME + "assets/worlds/"
WORK = os.environ.get("LOC_WORK", "/tmp/locwork/")
os.makedirs(WORK, exist_ok=True)
COURT = (16.0, 6.5)   # court 14 x 4 plus run-off


# ---------------------------------------------------------------- helpers
def fresh():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def open_blend(p):
    try: bpy.ops.wm.open_mainfile(filepath=p, load_ui=False)
    except RuntimeError as e: print("WARN", str(e)[:100])


def find_missing(*dirs):
    for d in dirs:
        try: bpy.ops.file.find_missing_files(directory=d)
        except Exception: pass


def meshes():
    return [o for o in bpy.context.scene.objects if o.type == 'MESH']


def bounds(objs):
    lo = Vector((1e9,) * 3); hi = Vector((-1e9,) * 3)
    for o in objs:
        for c in o.bound_box:
            w = o.matrix_world @ Vector(c); lo = Vector(map(min, lo, w)); hi = Vector(map(max, hi, w))
    return lo, hi


def mat(name, col, rough=0.6, metal=0.0, emit=None, emit_s=0.0):
    m = bpy.data.materials.new(name); m.use_nodes = True
    p = m.node_tree.nodes["Principled BSDF"]
    p.inputs["Base Color"].default_value = (*col, 1); p.inputs["Roughness"].default_value = rough; p.inputs["Metallic"].default_value = metal
    if emit:
        p.inputs["Emission Color"].default_value = (*emit, 1); p.inputs["Emission Strength"].default_value = emit_s
    return m


def tex_mat(name, folder, scale=0.5):
    """Principled material from a folder of colour / normal / roughness maps,
    box-projected in object space (for meshes without usable UVs)."""
    m = bpy.data.materials.new(name); m.use_nodes = True
    nt = m.node_tree; p = nt.nodes["Principled BSDF"]
    files = sorted(os.listdir(folder))
    def pick(*keys):
        for k in keys:
            for f in files:
                if k in f.lower() and not f.lower().endswith(".exr"): return os.path.join(folder, f)
    tc = nt.nodes.new("ShaderNodeTexCoord"); mp = nt.nodes.new("ShaderNodeMapping"); mp.inputs["Scale"].default_value = (scale,) * 3
    nt.links.new(tc.outputs["Object"], mp.inputs[0])
    def img(path, non_color=False):
        t = nt.nodes.new("ShaderNodeTexImage"); t.image = bpy.data.images.load(path, check_existing=True)
        t.projection = 'BOX'; t.projection_blend = 0.3
        if non_color: t.image.colorspace_settings.name = 'Non-Color'
        nt.links.new(mp.outputs[0], t.inputs[0]); return t
    d = pick("diff", "color", "albedo", "basecolor")
    if d: nt.links.new(img(d).outputs[0], p.inputs["Base Color"])
    n = pick("nor_gl", "normalgl", "normal")
    if n:
        nm = nt.nodes.new("ShaderNodeNormalMap"); nt.links.new(img(n, True).outputs[0], nm.inputs["Color"]); nt.links.new(nm.outputs[0], p.inputs["Normal"])
    r = pick("rough")
    if r: nt.links.new(img(r, True).outputs[0], p.inputs["Roughness"])
    return m


def world_bvh(objs):
    bm = bmesh.new()
    dg = bpy.context.evaluated_depsgraph_get()
    for o in objs:
        e = o.evaluated_get(dg)
        try: me = e.to_mesh()
        except Exception: continue
        tmp = bmesh.new(); tmp.from_mesh(me); tmp.transform(o.matrix_world)
        tmp_me = bpy.data.meshes.new("_t"); tmp.to_mesh(tmp_me); tmp.free()
        bm.from_mesh(tmp_me); bpy.data.meshes.remove(tmp_me)
        e.to_mesh_clear()
    bmesh.ops.triangulate(bm, faces=bm.faces[:])
    bvh = BVHTree.FromBMesh(bm); bm.free()
    return bvh


def probe(bvh, x0, x1, y0, y1, step, z_from, down=True, z_floor=-1e9):
    """Height grid: first surface hit along a vertical ray per cell."""
    nx = int((x1 - x0) / step) + 1; ny = int((y1 - y0) / step) + 1
    H = [[None] * nx for _ in range(ny)]; N = [[None] * nx for _ in range(ny)]
    for j in range(ny):
        for i in range(nx):
            p = Vector((x0 + i * step, y0 + j * step, z_from))
            hit = bvh.ray_cast(p, Vector((0, 0, -1 if down else 1)), 1e5)
            if hit[0] is not None and hit[0].z > z_floor: H[j][i] = hit[0].z; N[j][i] = hit[1]
    return {"x0": x0, "y0": y0, "step": step, "nx": nx, "ny": ny, "H": H, "N": N}


def spots(g, size=COURT, tol=0.18, angles=(0, 90), stride=2, ground=None, limit=12, min_gap=22.0, min_nz=0.97):
    """Flat rectangles: every cell under the court within tol of the median,
    all near-horizontal. ground=(zmin, zmax) keeps spots at that level."""
    out = []
    st = g["step"]; hx, hy = size[0] / 2, size[1] / 2
    for j in range(0, g["ny"], stride):
        for i in range(0, g["nx"], stride):
            cx = g["x0"] + i * st; cy = g["y0"] + j * st
            for a in angles:
                ca, sa = math.cos(math.radians(a)), math.sin(math.radians(a))
                zs = []; ok = True
                u = -hx
                while u <= hx and ok:
                    v = -hy
                    while v <= hy:
                        x = cx + u * ca - v * sa; y = cy + u * sa + v * ca
                        ii = int(round((x - g["x0"]) / st)); jj = int(round((y - g["y0"]) / st))
                        if not (0 <= ii < g["nx"] and 0 <= jj < g["ny"]) or g["H"][jj][ii] is None or abs(g["N"][jj][ii].z) < min_nz:
                            ok = False; break
                        zs.append(g["H"][jj][ii]); v += st
                    u += st
                if not ok or not zs: continue
                zs.sort(); med = zs[len(zs) // 2]
                if zs[-1] - zs[0] > tol: continue
                if ground and not (ground[0] <= med <= ground[1]): continue
                out.append((zs[-1] - zs[0], cx, cy, med, a))
    out.sort()
    picked = []
    for s in out:
        if all(math.hypot(s[1] - p[1], s[2] - p[2]) > min_gap for p in picked): picked.append(s)
        if len(picked) >= limit: break
    return picked


def to_godot(x, y, z, rot_deg):
    """Blender (Z up, -Y forward) -> Godot (Y up): (x, z, -y), rotation about Y."""
    return [round(x, 3), round(z, 3), round(-y, 3), round(rot_deg, 1)]


def flatten(objs, cx, cy, cz, rot, size=(18.0, 8.0), blend=3.0):
    """Level the ground under a court (grass courts get only lines painted on)."""
    ca, sa = math.cos(math.radians(rot)), math.sin(math.radians(rot))
    for o in objs:
        mw = o.matrix_world; inv = mw.inverted()
        me = o.data; moved = 0
        for v in me.vertices:
            w = mw @ v.co
            dx, dy = w.x - cx, w.y - cy
            u = dx * ca + dy * sa; t = -dx * sa + dy * ca
            ou = max(0.0, abs(u) - size[0] / 2); ot = max(0.0, abs(t) - size[1] / 2)
            d = math.hypot(ou, ot)
            if d > blend or abs(w.z - cz) > 1.2: continue
            k = 1.0 - (d / blend) ** 2 if d > 0 else 1.0
            nz = w.z + (cz - 0.012 - w.z) * k
            v.co = inv @ Vector((w.x, w.y, nz)); moved += 1
        if moved: me.update()


def topdown(name, lo, hi, res=1024, passes=("color",)):
    """Orthographic top view (minimap / colour map), evenly lit."""
    sc = bpy.context.scene
    if not sc.world: sc.world = bpy.data.worlds.new("flat")
    sc.world.use_nodes = True
    bg = sc.world.node_tree.nodes.get("Background")
    if bg: bg.inputs[0].default_value = (1, 1, 1, 1); bg.inputs[1].default_value = 1.0
    cam = bpy.data.objects.new("TopCam", bpy.data.cameras.new("TopCam")); sc.collection.objects.link(cam)
    cam.data.type = 'ORTHO'; size = max(hi.x - lo.x, hi.y - lo.y); cam.data.ortho_scale = size
    cam.location = ((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, hi.z + 50); cam.rotation_euler = (0, 0, 0)
    cam.data.clip_end = hi.z - lo.z + 200
    sc.camera = cam
    sc.render.engine = 'CYCLES'; sc.cycles.samples = 24; sc.cycles.use_denoising = True
    sc.render.resolution_x = res; sc.render.resolution_y = res; sc.render.resolution_percentage = 100
    sc.render.film_transparent = True
    try: sc.render.image_settings.media_type = 'IMAGE'
    except Exception: pass
    sc.render.image_settings.file_format = 'PNG'; sc.render.image_settings.color_mode = 'RGBA'
    sc.view_settings.view_transform = 'Standard'
    sc.render.filepath = WORK + name + ".png"
    bpy.ops.render.render(write_still=True)
    bpy.data.objects.remove(cam, do_unlink=True)
    return {"center": [(lo.x + hi.x) / 2, (lo.y + hi.y) / 2], "size": size, "file": WORK + name + ".png"}


def drop(names=(), types=('CAMERA', 'LIGHT')):
    for o in list(bpy.data.objects):
        if o.type in types or o.name in names: bpy.data.objects.remove(o, do_unlink=True)


def lights_json():
    """Point/area/spot lights of the scene, for the game to light the same way."""
    out = []
    for o in bpy.data.objects:
        if o.type != 'LIGHT' or o.data.type == 'SUN': continue
        p = o.matrix_world.translation; c = o.data.color
        out.append({"pos": to_godot(p.x, p.y, p.z, 0)[:3], "col": "#%02x%02x%02x" % tuple(int(min(1, x) * 255) for x in c),
                    "e": round(o.data.energy, 1), "type": o.data.type})
    return out


def decimate(objs, keep_tris):
    """Lighter copies of very dense props (the game also builds distance LODs)."""
    for o in objs:
        n = sum(len(p.vertices) - 2 for p in o.data.polygons)
        if n <= keep_tris: continue
        md = o.modifiers.new("Dec", 'DECIMATE'); md.ratio = keep_tris / n; md.use_collapse_triangulate = True


def sanitize_images(objs):
    """Every texture an exported material uses is written to a plain-named PNG
    first: packed images with non-ASCII names fail inside the glTF exporter,
    which then writes textures without images (Godot refuses those files)."""
    import re
    done = {}
    for o in objs:
        if o.type != 'MESH': continue
        for m in o.data.materials:
            if not m or not m.use_nodes: continue
            # roughness/metallic packed from mismatched images break the exporter:
            # keep colour and normal maps, set a matte surface
            for n in m.node_tree.nodes:
                if n.type == 'BSDF_PRINCIPLED':
                    for key, val in (("Roughness", 0.85), ("Metallic", 0.0)):
                        inp = n.inputs.get(key)
                        if inp and inp.links and any(l.from_node.type != 'TEX_IMAGE' or True for l in inp.links):
                            src = inp.links[0].from_node
                            if src.type == 'TEX_IMAGE' and src.image and src.image.size[0] >= 2048:
                                m.node_tree.links.remove(inp.links[0]); inp.default_value = val
            for n in m.node_tree.nodes:
                if n.type != 'TEX_IMAGE' or not n.image or n.image in done: continue
                im = n.image
                safe = re.sub(r"[^A-Za-z0-9_]+", "_", im.name.rsplit(".", 1)[0]).strip("_") or "img"
                safe = "%s_%d" % (safe, len(done))
                try:
                    if im.size[0] == 0: raise RuntimeError("empty")
                    im.filepath_raw = WORK + safe + ".png"; im.file_format = 'PNG'; im.save()
                    # a fresh 8-bit image read back from the file
                    fresh = bpy.data.images.load(WORK + safe + ".png", check_existing=False)
                    fresh.name = safe; fresh.colorspace_settings.name = im.colorspace_settings.name
                    for mm in bpy.data.materials:
                        if mm.use_nodes:
                            for nn in mm.node_tree.nodes:
                                if nn.type == 'TEX_IMAGE' and nn.image == im: nn.image = fresh
                    done[im] = True; done[fresh] = True
                except Exception as e:
                    print("DROP IMAGE", im.name, e)
                    m.node_tree.nodes.remove(n)


def export(id, objs=None, meta=None, image_format='WEBP'):
    sc = bpy.context.scene
    for o in list(sc.objects): o.select_set(False)
    objs = objs or [o for o in sc.objects if o.type == 'MESH' and not o.hide_render]
    vl = set(bpy.context.view_layer.objects)
    objs = [o for o in objs if o in vl]
    sanitize_images(objs)
    for o in objs: o.select_set(True)
    if objs: bpy.context.view_layer.objects.active = objs[0]
    path = OUT + id + ".glb"
    bpy.ops.export_scene.gltf(filepath=path, export_format='GLB', use_selection=True, export_apply=True,
                              export_image_format=image_format, export_yup=True, export_cameras=False,
                              export_lights=False, export_animations=False, export_skins=False, export_morph=False)
    if meta is not None:
        json.dump(meta, open(WORK + id + "_world.json", "w"), indent=1)
    print("EXPORTED", path, round(os.path.getsize(path) / 1048576, 1), "MB")
    return path


# ---------------------------------------------------------------- locations
def house17(args):
    """House 17.2 compound: a court in the yard, the lodge behind it. The open
    ground around it is a Terrain3D field in the game."""
    fresh(); bpy.ops.import_scene.gltf(filepath=D + "house17.2.glb")
    T = X + "house.17.2.textures_3/"
    mapping = {"planks": "3", "planks.001": "11", "planks.002": "1", "wall.001": "9", "wall": "4", "fence": "1"}
    made = {k: tex_mat("tx_" + k.replace(".", "_"), T + v) for k, v in mapping.items() if os.path.isdir(T + v)}
    metal = mat("metal", (0.45, 0.45, 0.47), 0.4, 1.0)
    for o in meshes():
        for i, m in enumerate(o.data.materials):
            if m and m.name in made: o.data.materials[i] = made[m.name]
            elif m and m.name == "metal": o.data.materials[i] = metal
    # the packed-earth yard the court sits in
    bpy.ops.mesh.primitive_plane_add(size=1, location=(-22.1, 0, -0.006)); y = bpy.context.object
    y.name = "Yard"; y.scale = (15.6, 43.0, 1); bpy.ops.object.transform_apply(scale=True)
    y.data.materials.append(tex_mat("tx_yard", "/home/user/chezadodge-kwepena-/tex/ambientcg", 0.35) if False else mat("Yard", (0.36, 0.26, 0.17), 0.95))
    lo, hi = bounds(meshes())
    courts = [to_godot(-22.1, 0.0, 0.0, 90.0)]
    export("house17", meta={"courts": courts, "bounds": [list(lo), list(hi)]})



LIBERTY_SCALE = 4.9   # the scan's statue is 19 units tall, the real one 93 m

def liberty_load():
    fresh(); bpy.ops.import_scene.fbx(filepath=X + "Liberty.Island.FBX/liberty island.fbx")
    find_missing(X + "Liberty.Island.FBX")
    for o in [o for o in bpy.context.scene.objects if o.parent is None]:
        o.scale = tuple(v * LIBERTY_SCALE for v in o.scale); o.location = tuple(v * LIBERTY_SCALE for v in o.location)
    bpy.context.view_layer.update()
    for o in meshes():
        for x in bpy.context.view_layer.objects: x.select_set(False)
        o.select_set(True); bpy.context.view_layer.objects.active = o
        bpy.ops.object.parent_clear(type='CLEAR_KEEP_TRANSFORM')
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    return meshes()

def liberty_find(args):
    """Court spots on Liberty Island: paved plaza courts and lawn courts."""
    ms = liberty_load(); lo, hi = bounds(ms)
    print("BOUNDS", [round(v, 1) for v in lo], [round(v, 1) for v in hi], "dims", [round(v, 1) for v in (hi - lo)])
    bvh = world_bvh(ms)
    g = probe(bvh, lo.x + 6, hi.x - 6, lo.y + 6, hi.y - 6, 1.0, hi.z + 10)
    found = spots(g, tol=0.35, angles=(0, 30, 60, 90, 120, 150), stride=2, limit=30, min_gap=26.0)
    td = topdown("liberty_top", lo, hi, 2048)
    # colour under each spot from the top view (grass is green, paving grey)
    import numpy as np
    img = bpy.data.images.load(td["file"]); px = np.array(img.pixels[:]).reshape(img.size[1], img.size[0], 4)
    out = []
    for f in found:
        u = (f[1] - (td["center"][0] - td["size"] / 2)) / td["size"]; v = (f[2] - (td["center"][1] - td["size"] / 2)) / td["size"]
        x = int(u * img.size[0]); y = int(v * img.size[1])
        c = px[max(0, min(img.size[1] - 1, y)), max(0, min(img.size[0] - 1, x)), :3]
        kind = "grass" if c[1] > c[0] * 1.08 and c[1] > c[2] * 1.05 else "paved"
        out.append({"x": round(f[1], 2), "y": round(f[2], 2), "z": round(f[3], 3), "rot": f[4], "flat": round(f[0], 3), "kind": kind, "rgb": [round(float(v), 3) for v in c]})
        print("SPOT", out[-1])
    json.dump({"spots": out, "top": td, "bounds": [list(lo), list(hi)]}, open(WORK + "liberty_spots.json", "w"), indent=1)



def heightgrid(bvh, lo, hi, step, path):
    """Walkable height map for explore mode: float32 grid + header (x0, y0, step, nx, ny)."""
    import struct
    g = probe(bvh, lo.x, hi.x, lo.y, hi.y, step, hi.z + 20)
    with open(path, "wb") as f:
        f.write(struct.pack("<4sffffii", b"HGT1", g["x0"], g["y0"], step, 0.0, g["nx"], g["ny"]))
        for j in range(g["ny"]):
            row = [(g["H"][j][i] if g["H"][j][i] is not None else -100.0) for i in range(g["nx"])]
            f.write(struct.pack("<%df" % len(row), *row))
    print("HEIGHTS", path, g["nx"], g["ny"])


def liberty(args):
    """Liberty Island: the photo scan at true size, five courts (two painted on
    paving, three lines-only on lawns), a height map for walking between them
    and the top view as the explore map."""
    ms = liberty_load()
    sel = json.load(open(WORK + "liberty_courts.json"))
    names = ["plaza", "fort", "lawn_n", "lawn_e", "lawn_s"]
    courts = []
    for k in names:
        c = sel[k]
        flatten(ms, c["x"], c["y"], c["z"], c["rot"], size=(18.0, 8.4), blend=2.5)
        courts.append(to_godot(c["x"], c["y"], c["z"], c["rot"]) + [c["kind"]])
    for o in ms: o.name = "Island"
    lo, hi = bounds(ms)
    bvh = world_bvh(ms)
    heightgrid(bvh, lo, hi, 1.0, OUT + "liberty_height.bin")
    td = topdown("liberty_map", lo, hi, 2048)
    import shutil; shutil.copy(td["file"], OUT + "liberty_map.png")
    export("liberty", ms, meta={"courts": courts, "names": names, "map": {"center": to_godot(td["center"][0], td["center"][1], 0, 0)[:3], "size": td["size"]},
                                 "water_z": -1.5})



BAKE = GAME + "tools/terrain_src/bake/"


def bake_terrain(id, terrain_objs, spot, half=400.0, step=1.0, color_res=2048):
    """Height (EXR, metres) and colour (PNG) of a terrain in court space for
    Terrain3D: grid aligned with the court, court at the origin."""
    os.makedirs(BAKE, exist_ok=True)
    bvh = world_bvh(terrain_objs)
    cx, cy, cz = spot
    lo, hi = bounds(terrain_objs)
    x0 = max(lo.x, cx - half); x1 = min(hi.x, cx + half); y0 = max(lo.y, cy - half); y1 = min(hi.y, cy + half)
    n = int(max(x1 - x0, y1 - y0) / step); n = max(64, min(n, 2048))
    import numpy as np
    H = np.full((n, n), 0.0, dtype=np.float32)
    for j in range(n):
        for i in range(n):
            # image row j = Godot +Z = Blender -Y
            p = Vector((x0 + i * step, y1 - j * step, hi.z + 10))
            h = bvh.ray_cast(p, Vector((0, 0, -1)), 1e5)
            H[j, i] = (h[0].z - cz) if h[0] is not None else (lo.z - cz)
    img = bpy.data.images.new(id + "_height", n, n, alpha=False, float_buffer=True)
    px = np.zeros((n, n, 4), dtype=np.float32); px[..., 0] = H[::-1]; px[..., 3] = 1.0
    img.pixels.foreach_set(px.ravel()); img.filepath_raw = BAKE + id + "_height.exr"; img.file_format = 'OPEN_EXR'; img.save()
    td = topdown(id + "_color", Vector((x0, y0, lo.z)), Vector((x0 + n * step, y0 + n * step, hi.z)), color_res)
    import shutil; shutil.copy(td["file"], BAKE + id + "_color.png")
    json.dump({"x0": x0 - cx, "z0": -(y1 - cy), "spacing": step, "n": n}, open(BAKE + id + "_terrain.json", "w"))
    print("BAKED", id, n)


def pick(found, prefer=None):
    if not found: raise RuntimeError("no court spot")
    if prefer: found = sorted(found, key=prefer)
    return found[0]


def yacht(args):
    """Superyacht on the open sea: the court on its top deck."""
    fresh(); bpy.ops.import_scene.fbx(filepath=D + "Superyacht.fbx")
    ys = meshes(); lo, hi = bounds(ys); L = max(hi.x - lo.x, hi.y - lo.y)
    s = 110.0 / L
    for o in [o for o in bpy.context.scene.objects if o.parent is None]:
        o.scale = tuple(v * s for v in o.scale); o.location = tuple(v * s for v in o.location)
    bpy.context.view_layer.update()
    lo, hi = bounds(ys)
    dz = -(lo.z + 3.2)   # keel 3.2 m under the water line
    for o in [o for o in bpy.context.scene.objects if o.parent is None]: o.location.z += dz
    bpy.context.view_layer.update(); lo, hi = bounds(ys)
    hull = mat("Hull", (0.93, 0.93, 0.91), 0.22); hull2 = mat("HullDark", (0.12, 0.14, 0.17), 0.3)
    teak = tex_mat("Teak", X + "house.17.2.textures_3/11", 0.6) if os.path.isdir(X + "house.17.2.textures_3/11") else mat("Teak", (0.55, 0.38, 0.22), 0.6)
    chrome = mat("Chrome", (0.8, 0.8, 0.82), 0.12, 1.0); glass = mat("Glass", (0.06, 0.09, 0.12), 0.05, 0.6); rubber = mat("Rubber", (0.05, 0.05, 0.05), 0.8)
    for o in ys:
        for i, m in enumerate(o.data.materials):
            n = (m.name.lower() if m else "")
            o.data.materials[i] = glass if "glass" in n else teak if ("teak" in n or "floor" in n) else chrome if ("chrome" in n) else rubber if "rubber" in n else hull2 if "body2" in n else hull
    bvh = world_bvh(ys)
    g = probe(bvh, lo.x + 2, hi.x - 2, lo.y + 2, hi.y - 2, 0.5, hi.z + 5)
    found = spots(g, size=(16.0, 6.4), tol=0.2, angles=(0, 90), stride=1, limit=60, min_gap=3.0, min_nz=0.95)
    for f in found[:10]: print("SPOT", [round(v, 2) for v in f])
    # the highest open deck with room for the court and nothing tall around it
    open_ = [f for f in found if clear_around(g, f)]
    print("OPEN SPOTS", len(open_), "of", len(found))
    best = pick(open_ or found, prefer=lambda f: -f[3])
    # clear the deck furniture next to the court (loungers, bars) so the
    # court is open; the hull and the decks themselves stay
    clear_deck(ys, best, margin=2.6)
    flatten(ys, best[1], best[2], best[3], best[4], size=(17.0, 7.0), blend=0.5)
    export("yacht", ys, meta={"courts": [to_godot(best[1], best[2], best[3], best[4])], "sea": 0.0})


def garage(args):
    """Underground garage: a painted court on the wet concrete, its own lights."""
    open_blend(D + "Underground+Garage+Scene.blend")
    lj = lights_json()
    ms = [o for o in meshes() if not o.hide_render]
    lo, hi = bounds(ms)
    print("BOUNDS", [round(v, 1) for v in lo], [round(v, 1) for v in hi])
    bvh = world_bvh(ms)
    # probe from just under the ceiling: pillars and parked things stand out
    zf = lo.z + min(3.0, (hi.z - lo.z) * 0.6)
    g = probe(bvh, lo.x + 1, hi.x - 1, lo.y + 1, hi.y - 1, 0.5, zf)
    # the floor is the most common height under the probe
    import collections
    cnt = collections.Counter(round(h, 1) for row in g["H"] for h in row if h is not None)
    floor = cnt.most_common(1)[0][0]
    print("FLOOR", floor, cnt.most_common(5))
    found = []
    for size in ((17.0, 7.0), (15.5, 5.6), (15.0, 5.0)):
        found = spots(g, size=size, tol=0.12, angles=(0, 90), stride=1, ground=(floor - 0.2, floor + 0.2), limit=10, min_gap=6.0)
        if found: print("COURT SIZE", size); break
    for f in found[:6]: print("SPOT", [round(v, 2) for v in f])
    cx, cy = (lo.x + hi.x) / 2, (lo.y + hi.y) / 2
    best = pick(found, prefer=lambda f: math.hypot(f[1] - cx, f[2] - cy))
    drop()
    export("garage", ms, meta={"courts": [to_godot(best[1], best[2], best[3], best[4])], "lights": lj})


def city(args):
    """Cyber city, retextured by material names: several courts (street level and rooftops)."""
    fresh(); bpy.ops.import_scene.fbx(filepath=D + "punkcyber1.fbx")
    for o in list(bpy.context.scene.objects):
        if o.name in ("Cube.044",) or o.type in ('LIGHT', 'CAMERA'): bpy.data.objects.remove(o, do_unlink=True)
    ms = meshes(); lo, hi = bounds(ms)
    print("CITY BOUNDS", [round(v, 1) for v in lo], [round(v, 1) for v in hi])
    for o in ms:
        if "Regular Building" in o.name: print("BUILDING", o.name, [round(v, 2) for v in o.dimensions])
    s = float(args[0]) if args else 1.0
    if s != 1.0:
        for o in [o for o in bpy.context.scene.objects if o.parent is None]:
            o.scale = tuple(v * s for v in o.scale); o.location = tuple(v * s for v in o.location)
        bpy.context.view_layer.update(); lo, hi = bounds(ms)
    random.seed(4)
    facade = mat("Facade", (0.09, 0.10, 0.13), 0.55, 0.2)
    m = bpy.data.materials.new("Windows"); m.use_nodes = True; nt = m.node_tree; p = nt.nodes["Principled BSDF"]
    b = nt.nodes.new("ShaderNodeTexBrick"); b.inputs["Scale"].default_value = 3.0
    b.inputs["Color1"].default_value = (1.0, 0.75, 0.45, 1); b.inputs["Color2"].default_value = (0.05, 0.07, 0.10, 1); b.inputs["Mortar"].default_value = (0.02, 0.02, 0.03, 1)
    nt.links.new(b.outputs[0], p.inputs["Base Color"]); nt.links.new(b.outputs[0], p.inputs["Emission Color"]); p.inputs["Emission Strength"].default_value = 2.5
    win = m
    asphalt = mat("WetAsphalt", (0.035, 0.035, 0.04), 0.18); concrete = mat("Concrete2", (0.22, 0.22, 0.24), 0.85)
    gold = mat("Gold", (1.0, 0.72, 0.28), 0.25, 1.0); metal_d = mat("DarkMetal", (0.12, 0.12, 0.13), 0.4, 1.0); metal_l = mat("LightMetal", (0.6, 0.6, 0.62), 0.35, 1.0)
    glass = mat("Glass2", (0.1, 0.14, 0.18), 0.05, 0.3)
    neons = [mat("Neon%d" % i, (0.02, 0.02, 0.02), 0.5, 0.0, c, 18.0) for i, c in enumerate([(1.0, 0.1, 0.6), (0.1, 0.9, 1.0), (0.7, 0.2, 1.0), (1.0, 0.6, 0.1)])]
    screen = mat("Screen", (0.05, 0.05, 0.05), 0.2, 0.0, (0.3, 0.7, 1.0), 6.0); trash = mat("Trash", (0.02, 0.02, 0.02), 0.3)
    for o in ms:
        for i, mm in enumerate(o.data.materials):
            n = (mm.name if mm else "").lower(); on = o.name.lower()
            if "window" in n: nm = win
            elif "building" in n or n.startswith("material.012") or n.startswith("material.018"): nm = facade
            elif "gold" in n: nm = gold
            elif "glass" in n: nm = glass
            elif "wire_" in n or "neon" in on or "sign" in on: nm = random.choice(neons)
            elif "vending" in n or "aboard" in n or "sony" in n: nm = screen
            elif "trash" in n: nm = trash
            elif n.startswith("material.001") or "asphalt" in n: nm = asphalt
            elif "concrete" in n or "aistandard" in n: nm = concrete
            elif "dark metal" in n or "black" in n: nm = metal_d
            elif "metal" in n or "iron" in n or "ac." in n or "vent" in n: nm = metal_l
            else: nm = random.choice([facade, concrete, metal_d])
            o.data.materials[i] = nm
    decimate(ms, 60000)
    bvh = world_bvh(ms)
    g = probe(bvh, lo.x + 1, hi.x - 1, lo.y + 1, hi.y - 1, 0.5, hi.z + 5)
    hs = sorted(h for row in g["H"] for h in row if h is not None)
    street = hs[len(hs) // 20]
    # at true size (a vending machine is 1.85 m) the block is a set of
    # streets: the courts go along them, painted on the asphalt
    low = []
    for tol in (0.08, 0.15, 0.3):
        low = spots(g, size=(16.0, 6.4), tol=tol, angles=(0, 90), stride=1, ground=(street - 0.3, street + 0.8), limit=6, min_gap=14.0)
        if len(low) >= 2: break
    for f in low[:6]: print("STREET", [round(v, 2) for v in f])
    courts = [to_godot(f[1], f[2], f[3], f[4]) for f in low[:3]]
    export("city", ms, meta={"courts": courts})


def terrain_location(id, path, terrain_names, court_hint=None, keep_tris=150000, extra=None, image_format='WEBP'):
    open_blend(path)
    drop()
    # scatter systems (particles, geometry-node scatters) would be baked into
    # millions of instances: the game draws its own grass
    for o in list(bpy.data.objects):
        if o.name.startswith(("SCATTER5", "scatter_obj")): bpy.data.objects.remove(o, do_unlink=True); continue
        if o.type == 'MESH':
            for md in list(o.modifiers):
                if md.type in ('PARTICLE_SYSTEM', 'NODES', 'FLUID'): o.modifiers.remove(md)
    ms = [o for o in meshes() if not o.hide_render]
    ters = [o for o in ms if any(o.name.startswith(t) for t in terrain_names)]
    lo, hi = bounds(ters)
    print(id, "TERRAIN BOUNDS", [round(v, 1) for v in lo], [round(v, 1) for v in hi], [o.name for o in ters])
    if extra: extra(ms, ters)
    bvh = world_bvh(ters)
    cx, cy = court_hint or ((lo.x + hi.x) / 2, (lo.y + hi.y) / 2)
    g = probe(bvh, max(lo.x + 10, cx - 90), min(hi.x - 10, cx + 90), max(lo.y + 10, cy - 90), min(hi.y - 10, cy + 90), 1.0, hi.z + 5)
    found = []
    for tol in (0.6, 1.2, 2.0, 3.5):
        found = spots(g, size=(18.0, 8.0), tol=tol, angles=(0,), stride=2, limit=10, min_gap=10.0, min_nz=0.8)
        if found: break
    best = pick(found, prefer=lambda f: f[0] + 0.02 * math.hypot(f[1] - cx, f[2] - cy))
    print(id, "COURT", [round(v, 2) for v in best])
    flatten(ters, best[1], best[2], best[3], 0, size=(20.0, 10.0), blend=6.0)
    bake_terrain(id, ters, (best[1], best[2], best[3]))
    for o in ters: o.name = "Terrain_" + o.name
    # terrains must face up: Blender draws both sides, the game culls the back
    for o in ters:
        bm = bmesh.new(); bm.from_mesh(o.data)
        bm.normal_update()
        up = sum((o.matrix_world.to_3x3() @ f.normal).z * f.calc_area() for f in bm.faces)
        if up < 0:
            bmesh.ops.reverse_faces(bm, faces=bm.faces[:]); bm.to_mesh(o.data); o.data.update(); print("FLIPPED", o.name)
        bm.free()
    decimate(ters, keep_tris)
    export(id, [o for o in ms if o.type == 'MESH' and not o.hide_render], meta={"courts": [to_godot(best[1], best[2], best[3], 0.0)]}, image_format=image_format)


def landscape(args):
    def tidy(ms, ters):
        for o in ms:
            # the enclosing box is a fog volume in Blender (a solid wall in a game)
            if o.name.startswith("立方体"): o.hide_render = True
            # the pond: the game draws its own water there
            if o.data.materials and o.data.materials[0] and "Water" in o.data.materials[0].name: o.name = "Lake"
        simplify_materials([o for o in ms if not o.hide_render])
    # the heat-map textures do not survive the exporter's WebP encoder (it
    # leaves the textures without images, which Godot rejects): PNG/JPEG here
    terrain_location("landscape", D + "landscape_by_freak.blend", ["高度图"], keep_tris=180000, extra=tidy, image_format='AUTO')


def wonderful(args):
    def keep(ms, ters):
        for o in ms:
            if o.name.startswith("Cube"): o.hide_render = True
        bake_procedural([o for o in ms if not o.hide_render and o.type == 'MESH'], 2048)
    terrain_location("wonderful", D + "wonderfulWorld.blend", ["land", "Landscape"], keep_tris=90000, extra=keep)


def desert(args):
    def retex(ms, ters):
        sand = tex_mat("Sand", GAME + "tools/terrain_src", 0.08)
        for o in ms:
            if o.name.startswith(("Куб", "Grass", "bush")): o.hide_render = True
            for i, m in enumerate(o.data.materials):
                missing = m and m.use_nodes and any(n.type == 'TEX_IMAGE' and n.image and not n.image.packed_file and not os.path.exists(bpy.path.abspath(n.image.filepath)) for n in m.node_tree.nodes)
                if missing: o.data.materials[i] = sand
    terrain_location("desert", X + "Desert+field+blend/Desert field.blend", ["objct", "mountain", "Площина"], keep_tris=200000, extra=retex)



def clear_deck(objs, f, margin=2.5, low=0.05, high=4.0):
    """Remove whole pieces of deck furniture (connected parts) that stand on
    or next to the court; the hull and the deck itself (one big part) stay."""
    _, cx, cy, z, a = f
    ca, sa = math.cos(math.radians(a)), math.sin(math.radians(a))
    hx, hy = 8.0 + margin, 3.2 + margin
    for o in objs:
        bm = bmesh.new(); bm.from_mesh(o.data); mw = o.matrix_world
        bm.verts.ensure_lookup_table()
        seen = set(); kill = []
        for v0 in bm.verts:
            if v0.index in seen: continue
            island = []; stack = [v0]; seen.add(v0.index)
            while stack:
                v = stack.pop(); island.append(v)
                for e in v.link_edges:
                    w = e.other_vert(v)
                    if w.index not in seen: seen.add(w.index); stack.append(w)
            ws = [mw @ v.co for v in island]
            zmin = min(p.z for p in ws); zmax = max(p.z for p in ws)
            if zmin < z + low or zmax > z + high or len(island) > 20000: continue
            hit = False
            for p in ws:
                dx, dy = p.x - cx, p.y - cy
                u = dx * ca + dy * sa; t = -dx * sa + dy * ca
                if abs(u) <= hx and abs(t) <= hy: hit = True; break
            if hit: kill.extend(island)
        if kill:
            bmesh.ops.delete(bm, geom=kill, context='VERTS'); bm.to_mesh(o.data); o.data.update()
            print("CLEARED", o.name, len(kill))
        bm.free()


def clear_around(g, f, margin=2.5, above=0.6):
    """True when nothing stands more than `above` over the court within `margin`
    of it (so the camera sees the court, not deck furniture)."""
    _, cx, cy, z, a = f
    ca, sa = math.cos(math.radians(a)), math.sin(math.radians(a))
    hx, hy = 8.0 + margin, 3.2 + margin
    st = g["step"]; u = -hx
    while u <= hx:
        v = -hy
        while v <= hy:
            x = cx + u * ca - v * sa; y = cy + u * sa + v * ca
            ii = int(round((x - g["x0"]) / st)); jj = int(round((y - g["y0"]) / st))
            if 0 <= ii < g["nx"] and 0 <= jj < g["ny"]:
                h = g["H"][jj][ii]
                if h is not None and h > z + above: return False
            v += st
        u += st
    return True


def bake_procedural(objs, res=2048):
    """Bake procedural (node-only) materials to colour textures, so the game
    gets the location's own look (glTF carries image textures only)."""
    sc = bpy.context.scene
    sc.render.engine = 'CYCLES'; sc.cycles.samples = 8
    sc.render.bake.use_pass_direct = False; sc.render.bake.use_pass_indirect = False; sc.render.bake.use_pass_color = True
    for o in objs:
        mats = [m for m in o.data.materials if m and m.use_nodes]
        if not mats or any(any(n.type == 'TEX_IMAGE' and n.image for n in m.node_tree.nodes) for m in mats): continue
        for x in bpy.context.view_layer.objects:
            try: x.select_set(False)
            except Exception: pass
        if o not in set(bpy.context.view_layer.objects): continue
        o.select_set(True); bpy.context.view_layer.objects.active = o
        if not o.data.uv_layers:
            bpy.ops.object.mode_set(mode='EDIT'); bpy.ops.mesh.select_all(action='SELECT')
            bpy.ops.uv.smart_project(angle_limit=1.15, island_margin=0.002); bpy.ops.object.mode_set(mode='OBJECT')
        img = bpy.data.images.new(o.name + "_bake", res, res)
        nodes = []
        for m in mats:
            n = m.node_tree.nodes.new("ShaderNodeTexImage"); n.image = img; m.node_tree.nodes.active = n; nodes.append(n)
        try:
            bpy.ops.object.bake(type='DIFFUSE')
        except Exception as e:
            print("BAKE FAILED", o.name, e); continue
        img.filepath_raw = WORK + o.name + "_bake.png"; img.file_format = 'PNG'; img.save()
        nm = bpy.data.materials.new(o.name + "_baked"); nm.use_nodes = True
        t = nm.node_tree.nodes.new("ShaderNodeTexImage"); t.image = img
        bsdf = nm.node_tree.nodes["Principled BSDF"]; nm.node_tree.links.new(t.outputs[0], bsdf.inputs["Base Color"]); bsdf.inputs["Roughness"].default_value = 0.9
        o.data.materials.clear(); o.data.materials.append(nm)
        print("BAKED MATERIAL", o.name)



def _upstream_image(sock, depth=0):
    if depth > 8 or not sock.links: return None
    nd = sock.links[0].from_node
    if nd.type == 'TEX_IMAGE' and nd.image: return nd.image
    for inp in nd.inputs:
        im = _upstream_image(inp, depth + 1)
        if im: return im
    return None


def simplify_materials(objs):
    """Clean glTF-ready materials: the image behind Base Color, the normal map,
    a matte surface. Used where a node graph is too tangled for the exporter."""
    done = {}
    for o in objs:
        if o.type != 'MESH': continue
        for i, m in enumerate(o.data.materials):
            if not m or not m.use_nodes: continue
            if m.name in done: o.data.materials[i] = done[m.name]; continue
            bsdf = next((n for n in m.node_tree.nodes if n.type == 'BSDF_PRINCIPLED'), None)
            if bsdf is None: continue
            col = _upstream_image(bsdf.inputs["Base Color"])
            nrm = None
            nl = bsdf.inputs["Normal"].links
            if nl and nl[0].from_node.type == 'NORMAL_MAP': nrm = _upstream_image(nl[0].from_node.inputs["Color"])
            nm = bpy.data.materials.new(m.name + "_game"); nm.use_nodes = True
            nt = nm.node_tree; p = nt.nodes["Principled BSDF"]
            p.inputs["Roughness"].default_value = 0.8
            if col:
                t = nt.nodes.new("ShaderNodeTexImage"); t.image = col; nt.links.new(t.outputs[0], p.inputs["Base Color"])
            else:
                p.inputs["Base Color"].default_value = bsdf.inputs["Base Color"].default_value
            if nrm:
                t = nt.nodes.new("ShaderNodeTexImage"); t.image = nrm; nrm.colorspace_settings.name = 'Non-Color'
                n2 = nt.nodes.new("ShaderNodeNormalMap"); nt.links.new(t.outputs[0], n2.inputs["Color"]); nt.links.new(n2.outputs[0], p.inputs["Normal"])
            done[m.name] = nm; o.data.materials[i] = nm


if __name__ == "__main__":
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    globals()[argv[0]](argv[1:])
