"""FILMPRINT 白模走位預演（blocking preview）：分鏡 JSON → Blender headless 24fps 預演。

- ``schema``：分鏡 JSON 契約（純 stdlib、fail-closed）。
- ``blender_blocking_script``：在 ``blender --background --python`` 內執行（Workbench 平光、CPU）。
- ``runner``：Python wrapper（env ``BLENDER_BIN``，不寫死個人路徑）＋輸出驗證。
"""