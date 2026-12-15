# 3D models

| File | Used by | Source and licence |
| --- | --- | --- |
| `car.glb` | Homepage showcase, Vehicle Decals card | "Car Concept" by Eric Chadwick / Darmstadt Graphics Group, from the Khronos glTF Sample Assets. **CC BY 4.0**, credit required (shown on the card). It began as a CC0 model by Unity Fan. |

`car.glb` is **generated**, in two steps:

```bash
python manage.py build_car_model
gltfpack -i static/models/car.glb -o static/models/car.glb -cc -tw -kn -km -ke
```

The command downloads the original (11.8 MB) and writes a 6.9 MB version: the
Khronos logo on the number plate is replaced with the InkPro logo, tangents
are dropped and normals and texture coordinates are stored as small integers
(`KHR_mesh_quantization`).

[gltfpack](https://github.com/zeux/meshoptimizer/releases) (v1.3) then brings
it to 2.0 MB: the geometry is meshopt-compressed (`EXT_meshopt_compression`,
unpacked in the browser by three.js's `MeshoptDecoder`, which `loadCar` in
`static/js/showcase3d.js` sets up) and the textures become WebP. `-kn -km`
keep the named nodes and materials the scene looks for (below). The shape is
not simplified; `-si 0.5` would save another ~0.6 MB at some cost to it.

If the car is ever swapped, keep the body paint in materials named `Paint 1…`
(the colour picker recolours those) and the front doors named `BodyDoorLColor1`
and `BodyDoorRColor1` (the door logo is projected onto them), or update
`carScene` in `static/js/showcase3d.js` to match. Update the credit in
`main/showcase.py` too.

Every other scene in the showcase is built in code and needs no files.
