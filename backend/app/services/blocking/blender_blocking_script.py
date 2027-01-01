"""在 Blender 內执行的白模走位預演腳本（Blender 5.2.5 LTS / Python 3.13 相容）。

用法::

    blender --background --python blender_blocking_script.py -- spec.json out_dir

設計（FP_H3_BLOCKING_EVOLUTION_RESEARCH §2）：
- 角色＝膠囊身＋球頭＋朝向楔形＋柔和色標（**無四肢**——避免生成動作僵硬）；
  头部与楔形用角色色标（Workbench color_type=MATERIAL 呈现），身体灰白。
- Workbench 平光（FLAT）＋世界浅灰背景；关闭格线/地板/坐标轴等 viewport 叠加
  （背景渲染本就不含 overlay，这里再防御性关闭）；不用文字物件（避免被模型抄进成片）。
- 24fps PNG 序列；逐帧回读计算平均亮度写入 manifest.json（供 runner 验证非黑屏）。
- 另存 blocking.blend 以便重做。
- 本脚本只依赖 Blender 内建（bpy/mathutils/numpy）与本包 schema.py；不碰 GPU 专用引擎。
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _parse_args() -> tuple[Path, Path]:
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1:]
    else:
        argv = argv[1:]
    if len(argv) < 2:
        raise SystemExit("usage: blender --background --python blender_blocking_script.py -- spec.json out_dir")
    return Path(argv[0]), Path(argv[1])


def _fail(message: str) -> "SystemExit":
    return SystemExit(f"BLOCKING_SCRIPT_FAILED: {message}")


def main() -> None:
    import bpy
    import numpy as np
    from mathutils import Euler

    sys.path.insert(0, str(HERE))
    from schema import hex_to_rgb01, load_spec_file, total_frames_for  # noqa: PLC0415  (Blender 内嵌 Python 平面导入)

    spec_path, out_dir = _parse_args()
    spec = load_spec_file(spec_path)  # fail-closed：无效 JSON 在建模前即拒
    out_dir.mkdir(parents=True, exist_ok=True)

    scene = bpy.context.scene
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene  # factory settings 重建了 scene 引用

    # ---- 世界：浅灰平光背景 ----
    if scene.world is None:
        scene.world = bpy.data.worlds.new("BlockingWorld")
    if hasattr(scene.world, "use_nodes"):  # 5.2 警告 6.0 移除；屆時节点树应为常开
        scene.world.use_nodes = True
    world_nodes = scene.world.node_tree.nodes
    bg_node = next((node for node in world_nodes if node.type == "BACKGROUND"), None)
    if bg_node is None:
        bg_node = world_nodes.new("ShaderNodeBackground")
    out_node = next((node for node in world_nodes if node.type == "OUTPUT_WORLD"), None)
    if out_node is not None:
        scene.world.node_tree.links.new(bg_node.outputs["Background"], out_node.inputs["Surface"])
    bg_node.inputs["Color"].default_value = (0.82, 0.82, 0.82, 1.0)

    def _material(name: str, rgb: tuple[float, float, float]) -> "bpy.types.Material":
        mat = bpy.data.materials.new(name)
        # Workbench color_type=MATERIAL 读取 diffuse color（不走 Cycles 节点）。
        mat.diffuse_color = (rgb[0], rgb[1], rgb[2], 1.0)
        if hasattr(mat, "use_nodes"):
            mat.use_nodes = False
        return mat

    def _assign(obj: "bpy.types.Object", mat: "bpy.types.Material") -> None:
        obj.data.materials.clear()
        obj.data.materials.append(mat)

    mat_ground = _material("ground", (0.75, 0.75, 0.75))
    mat_body = _material("character_body", (0.92, 0.92, 0.90))

    # ---- 地面 ----
    bpy.ops.mesh.primitive_plane_add(size=1.0, location=(0.0, 0.0, 0.0))
    ground = bpy.context.object
    ground.name = "blocking_ground"
    ground.scale = (spec["scene"]["width_m"], spec["scene"]["depth_m"], 1.0)
    _assign(ground, mat_ground)

    # ---- 道具／場景幾何：長方塊（W4280，與 W4277 scene_blender 同一邏輯）----
    # size_m scalar＝等立方（置於地面）；[x, y, z]＝長方塊；z0＝底面高度（可疊層／懸空）；name＝物件標籤。
    direction = spec.get("direction", {})
    shot_stages = direction.get("shots", [])
    scenes = direction.get("scenes", {})
    scoped_props = []
    actor_meshes = {}
    for index, prop in enumerate(spec["props"]):
        size = prop["size_m"]
        if isinstance(size, (list, tuple)):
            sx, sy, sz = float(size[0]), float(size[1]), float(size[2])
        else:
            sx = sy = sz = float(size)
        z0 = float(prop.get("z0", 0.0))
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(prop["position"][0], prop["position"][1], z0 + sz / 2.0))
        cube = bpy.context.object
        cube.name = str(prop.get("name") or f"blocking_prop_{index}")
        cube.scale = (sx, sy, sz)
        color = hex_to_rgb01(prop["color"]) if prop.get("color") else (0.6, 0.6, 0.62)
        _assign(cube, _material(f"prop_{index}", color))
        if "scene_id" in prop:
            scoped_props.append((prop["scene_id"], cube))

    # ---- 角色：膠囊身＋球頭＋朝向楔形（無四肢）＋色標 ----
    # 比例（米）：身体椭球半高 0.62、中心 z=0.75；头球 r=0.15、z=1.52；楔形在头前方。
    for character in spec["characters"]:
        cid = character["id"]
        s = float(character.get("scale", 1.0))  # W4280：人偶縮放（與 W4277 scene_blender 一致）
        tag = _material(f"tag_{cid}", hex_to_rgb01(character["color"]))
        root = bpy.data.objects.new(f"character_{cid}", None)
        scene.collection.objects.link(root)

        bpy.ops.mesh.primitive_uv_sphere_add(segments=16, ring_count=12, radius=1.0, location=(0.0, 0.0, 0.75 * s))
        body = bpy.context.object
        body.name = f"body_{cid}"
        body.scale = (0.22 * s, 0.22 * s, 0.62 * s)
        _assign(body, mat_body)
        body.parent = root

        bpy.ops.mesh.primitive_uv_sphere_add(segments=16, ring_count=12, radius=0.15 * s, location=(0.0, 0.0, 1.52 * s))
        head = bpy.context.object
        head.name = f"head_{cid}"
        _assign(head, tag)
        head.parent = root

        # 朝向楔形：锥体默认朝 +Z，绕 X 转 -90° 后朝 +Y（yaw=0 面朝 +Y）。
        bpy.ops.mesh.primitive_cone_add(vertices=12, radius1=0.06 * s, depth=0.18 * s, location=(0.0, 0.16 * s, 1.52 * s))
        wedge = bpy.context.object
        wedge.name = f"facing_{cid}"
        wedge.rotation_euler = Euler((math.radians(-90.0), 0.0, 0.0))
        _assign(wedge, tag)
        wedge.parent = root

        for kf in character["path"]:
            frame = int(kf["frame"]) + 1  # spec 0 起算 → Blender 1 起算
            root.location = (kf["position"][0], kf["position"][1], float(kf.get("z", 0.0)))  # W4280：高度（懸浮／站上面塊）
            root.rotation_euler = Euler((0.0, 0.0, math.radians(kf["yaw_deg"])))
            root.keyframe_insert(data_path="location", frame=frame)
            root.keyframe_insert(data_path="rotation_euler", frame=frame)
        cuts = {shot["end_frame"] + 1 for shot in shot_stages[:-1]}
        _set_linear(root, constant_after=cuts)
        actor_meshes[cid] = (body, head, wedge)

    # ---- 摄影机：焦段＋推拉摇移（yaw 0 面朝 +Y；pitch 正＝抬头） ----
    cam_data = bpy.data.cameras.new("blocking_camera")
    cam_data.lens = float(spec["camera"]["lens_mm"])
    camera = bpy.data.objects.new("blocking_camera", cam_data)
    scene.collection.objects.link(camera)
    scene.camera = camera
    _animate_camera(camera, cam_data, spec, Euler)

    # ---- 渲染设定：Workbench 平光、24fps、PNG 序列 ----
    total_frames = total_frames_for(spec)
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.render.resolution_x = int(spec["resolution"]["width"])
    scene.render.resolution_y = int(spec["resolution"]["height"])
    scene.render.fps = 24
    scene.render.fps_base = 1.0
    scene.frame_start = 1
    scene.frame_end = total_frames
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    # 逐幀在渲染循环内设定 filepath（write_still 不自動加幀號，5.2 實測）。

    _workbench_setup(scene)

    # ---- 逐帧渲染＋亮度统计（回读 PNG，numpy 在 Blender 内建） ----
    means: list[float] = []
    files: list[str] = []
    stage_by_start = {shot["start_frame"] + 1: shot for shot in shot_stages}
    for frame in range(1, total_frames + 1):
        scene.frame_set(frame)
        if scenes and frame in stage_by_start:
            shot = stage_by_start[frame]
            scene_id = shot["scene_id"]
            dims = scenes[scene_id]
            ground.scale = (dims["width_m"], dims["depth_m"], 1.0)
            for cid, meshes in actor_meshes.items():
                for obj in meshes:
                    obj.hide_render = cid not in shot["characters"]
            for owner_scene, obj in scoped_props:
                obj.hide_render = owner_scene != scene_id
        scene.render.filepath = str(out_dir / f"frame_{frame:04d}")
        bpy.ops.render.render(write_still=True)
        png = out_dir / f"frame_{frame:04d}.png"
        if not png.is_file():
            raise _fail(f"render produced no file for frame {frame}")
        image = bpy.data.images.load(str(png))
        pixels = np.array(image.pixels[:], dtype=np.float64).reshape(-1, 4)
        means.append(float(pixels[:, :3].mean() * 255.0))
        bpy.data.images.remove(image)
        files.append(png.name)

    manifest = {
        "frame_count": total_frames,
        "fps": 24,
        "duration_sec": total_frames / 24.0,
        "resolution": dict(spec["resolution"]),
        "blender_version": bpy.app.version_string,
        "object_count": len(scene.objects),
        "per_frame_mean_luminance": means,
        "files": files,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    bpy.ops.wm.save_as_mainfile(filepath=str(out_dir / "blocking.blend"))


def _animate_camera(camera, cam_data, spec, euler):
    shots = spec.get("direction", {}).get("shots", [])
    cuts = {shot["end_frame"] + 1 for shot in shots[:-1]}
    for shot in shots:
        cam_data.lens = float(shot["lens_mm"])
        cam_data.keyframe_insert(data_path="lens", frame=shot["start_frame"] + 1)
    if shots:
        _set_linear(cam_data, all_constant=True)
    for kf in spec["camera"]["path"]:
        frame = int(kf["frame"]) + 1
        camera.location = tuple(kf["position"])
        camera.rotation_euler = euler(
            (math.radians(90.0 + kf["pitch_deg"]), 0.0, math.radians(kf["yaw_deg"]))
        )
        camera.keyframe_insert(data_path="location", frame=frame)
        camera.keyframe_insert(data_path="rotation_euler", frame=frame)
    _set_linear(camera, constant_after=cuts)


def _set_linear(obj: "bpy.types.Object", *, constant_after=(), all_constant=False) -> None:
    """所有 F-curve 设为 LINEAR（走位/运镜匀速，符合预演用途）。

    Blender 5.x 採分層 Action（action.fcurves 已移除）：經
    ``layers→strips→channelbags.fcurves`` 取曲線，並用 animation_data.action_slot
    的 handle 只匹配本物件的 channelbag；Blender 4.x 留 ``action.fcurves`` 兼容路徑。
    """
    animation = obj.animation_data
    if animation is None or animation.action is None:
        return
    action = animation.action
    fcurves = []
    if hasattr(action, "fcurves"):
        fcurves = list(action.fcurves)  # Blender ≤ 4.x legacy
    if not fcurves and hasattr(action, "layers"):
        slot = getattr(animation, "action_slot", None)
        slot_handle = getattr(slot, "handle", None)
        for layer in action.layers:
            for strip in layer.strips:
                for channelbag in getattr(strip, "channelbags", []):
                    if slot_handle is not None and getattr(channelbag, "slot_handle", None) != slot_handle:
                        continue
                    fcurves.extend(channelbag.fcurves)
    for fcurve in fcurves:
        for point in fcurve.keyframe_points:
            point.interpolation = "CONSTANT" if all_constant or point.co[0] in constant_after else "LINEAR"
        fcurve.update()


def _workbench_setup(scene: "bpy.types.Scene") -> None:
    """Workbench 平光＋材质色标＋关闭一切叠加（防御性：属性不存在即跳过）。"""
    display = scene.display
    shading = display.shading
    try:
        shading.type = "SOLID"
        shading.light = "FLAT"
        shading.color_type = "MATERIAL"
    except (TypeError, AttributeError):
        pass
    for attr, value in (
        ("background_type", "WORLD"),
        ("show_specular_highlight", False),
        ("shadow", False),
        ("color_single", (0.8, 0.8, 0.8, 1.0)),
    ):
        if hasattr(shading, attr):
            try:
                setattr(shading, attr, value)
            except (TypeError, ValueError):
                pass
    for attr in ("show_grid", "show_floor", "show_origins"):
        if hasattr(display, attr):
            try:
                setattr(display, attr, False)
            except (TypeError, ValueError):
                pass


if __name__ == "__main__":
    main()