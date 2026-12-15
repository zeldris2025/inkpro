"""Build the car shown for Vehicle Decals in the homepage service showcase.

The source is the Khronos "Car Concept" sample asset (CC-BY 4.0, Eric Chadwick
/ Darmstadt Graphics Group, from a CC0 model by Unity Fan). As published it is
11.7 MB and carries the Khronos logo on its number plate, so this command
rewrites it into ``static/models/car.glb``:

* The logo texture is replaced with an InkPro plate. The same image also
  feeds a few small emissive emblems, which become InkPro marks with it.
* Tangents are dropped. three.js shades normal maps without them.
* Normals become signed bytes and in-range texture coordinates become
  unsigned shorts (``KHR_mesh_quantization``, which three.js reads natively).
* The 2048px ambient-occlusion map is halved and the tyre maps reduced.

Positions and indices are untouched, so the shape is exactly the original.

The site serves the result after a second pass through gltfpack (meshopt
geometry, WebP textures; 6.9 MB down to 2.0 MB). The command is in
``static/models/README.md``; run it after this one.

    python manage.py build_car_model                  # downloads the source
    python manage.py build_car_model --source CarConcept.glb
"""

import io
import json
import math
import struct
import urllib.request
from array import array
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

SOURCE_URL = (
    'https://raw.githubusercontent.com/KhronosGroup/glTF-Sample-Assets/main/'
    'Models/CarConcept/glTF-Binary/CarConcept.glb'
)
FLOAT, BYTE, UBYTE, SHORT, USHORT, UINT = 5126, 5120, 5121, 5122, 5123, 5125
COMPONENT_SIZE = {FLOAT: 4, BYTE: 1, UBYTE: 1, SHORT: 2, USHORT: 2, UINT: 4}
COMPONENT_CODE = {FLOAT: 'f', BYTE: 'b', UBYTE: 'B', SHORT: 'h', USHORT: 'H', UINT: 'I'}
WIDTH = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4, 'MAT4': 16}
#: Longest side allowed per image index of the source, where it is reduced.
IMAGE_LIMITS = {2: 1024, 10: 512, 11: 512}
#: The source image holding the Khronos logo (plate and emblems).
LOGO_IMAGE = 3
PLATE_BLACK = (10, 10, 10)


def pad4(data):
    return data + b'\0' * (-len(data) % 4)


class Command(BaseCommand):
    help = 'Build static/models/car.glb from the Khronos Car Concept sample.'

    def add_arguments(self, parser):
        parser.add_argument('--source', help='A local CarConcept.glb instead of downloading it.')

    def handle(self, *args, **options):
        from PIL import Image

        if options['source']:
            raw = Path(options['source']).read_bytes()
        else:
            self.stdout.write(f'Downloading {SOURCE_URL}')
            with urllib.request.urlopen(SOURCE_URL, timeout=120) as response:
                raw = response.read()

        magic, _version, _length = struct.unpack_from('<4sII', raw, 0)
        if magic != b'glTF':
            raise CommandError('The source is not a binary glTF (.glb) file.')
        json_length = struct.unpack_from('<I', raw, 12)[0]
        gltf = json.loads(raw[20:20 + json_length])
        bin_start = 20 + json_length + 8
        source_bin = raw[bin_start:]

        def view_bytes(view_index):
            view = gltf['bufferViews'][view_index]
            start = view.get('byteOffset', 0)
            return source_bin[start:start + view['byteLength']], view.get('byteStride')

        def read_accessor(accessor):
            """The accessor's values as a flat list, in element order."""
            data, stride = view_bytes(accessor['bufferView'])
            ctype, width = accessor['componentType'], WIDTH[accessor['type']]
            size = COMPONENT_SIZE[ctype]
            stride = stride or size * width
            offset = accessor.get('byteOffset', 0)
            fmt = '<' + COMPONENT_CODE[ctype] * width
            values = []
            for i in range(accessor['count']):
                values.extend(struct.unpack_from(fmt, data, offset + i * stride))
            return values

        out = bytearray()
        views = []

        def add_view(data, stride=None, target=None):
            while len(out) % 4:
                out.append(0)
            view = {'buffer': 0, 'byteOffset': len(out), 'byteLength': len(data)}
            if stride:
                view['byteStride'] = stride
            if target:
                view['target'] = target
            out.extend(data)
            views.append(view)
            return len(views) - 1

        if any('sparse' in a for a in gltf['accessors']) or any(
            'targets' in p for m in gltf['meshes'] for p in m['primitives']
        ):
            raise CommandError('Sparse accessors or morph targets are not handled.')

        # Classify every accessor by how the meshes use it.
        usage = {}
        for mesh in gltf['meshes']:
            for primitive in mesh['primitives']:
                for name, index in primitive['attributes'].items():
                    usage[index] = name
                if 'indices' in primitive:
                    usage[primitive['indices']] = 'INDICES'
                primitive['attributes'].pop('TANGENT', None)

        new_accessors = []
        for index, accessor in enumerate(gltf['accessors']):
            kind = usage.get(index)
            accessor = dict(accessor)
            if kind == 'TANGENT':
                new_accessors.append(None)  # dropped; nothing references it now
                continue
            values = read_accessor(accessor) if kind else None
            accessor.pop('byteOffset', None)

            if kind == 'NORMAL' and accessor['componentType'] == FLOAT:
                packed = array('b')
                for i in range(0, len(values), 3):
                    x, y, z = values[i:i + 3]
                    norm = math.sqrt(x * x + y * y + z * z) or 1.0
                    packed.extend(
                        [round(x / norm * 127), round(y / norm * 127), round(z / norm * 127), 0]
                    )
                accessor.update(componentType=BYTE, normalized=True)
                accessor.pop('min', None)
                accessor.pop('max', None)
                accessor['bufferView'] = add_view(packed.tobytes(), stride=4, target=34962)
            elif (
                kind and kind.startswith('TEXCOORD')
                and accessor['componentType'] == FLOAT
                and values and min(values) >= 0.0 and max(values) <= 1.0
            ):
                packed = array('H', [round(v * 65535) for v in values])
                accessor.update(componentType=USHORT, normalized=True)
                accessor.pop('min', None)
                accessor.pop('max', None)
                accessor['bufferView'] = add_view(packed.tobytes(), stride=4, target=34962)
            elif kind:
                code = COMPONENT_CODE[accessor['componentType']]
                data = array(code, values).tobytes()
                if kind == 'INDICES':
                    accessor['bufferView'] = add_view(data, target=34963)
                else:
                    width = WIDTH[accessor['type']] * COMPONENT_SIZE[accessor['componentType']]
                    accessor['bufferView'] = add_view(data, stride=width, target=34962)
            else:
                raise CommandError(f'Accessor {index} is not used by any mesh; not handled.')
            new_accessors.append(accessor)

        # Renumber accessors around the dropped tangents.
        remap, kept = {}, []
        for old, accessor in enumerate(new_accessors):
            if accessor is not None:
                remap[old] = len(kept)
                kept.append(accessor)
        for mesh in gltf['meshes']:
            for primitive in mesh['primitives']:
                primitive['attributes'] = {k: remap[v] for k, v in primitive['attributes'].items()}
                if 'indices' in primitive:
                    primitive['indices'] = remap[primitive['indices']]
        gltf['accessors'] = kept

        plate = self.plate(Image)
        for index, image in enumerate(gltf['images']):
            data, _ = view_bytes(image['bufferView'])
            if index == LOGO_IMAGE:
                data = plate
            elif index in IMAGE_LIMITS:
                picture = Image.open(io.BytesIO(data))
                limit = IMAGE_LIMITS[index]
                picture.thumbnail((limit, limit), Image.LANCZOS)
                buffer = io.BytesIO()
                picture.save(buffer, 'PNG', optimize=True)
                data = buffer.getvalue()
            image['bufferView'] = add_view(data)
            image['mimeType'] = 'image/png'

        gltf['bufferViews'] = views
        gltf['buffers'] = [{'byteLength': len(out)}]
        for key in ('extensionsUsed', 'extensionsRequired'):
            gltf[key] = sorted(set(gltf.get(key, [])) | {'KHR_mesh_quantization'})
        gltf.setdefault('asset', {})['copyright'] = (
            'Car Concept by Eric Chadwick / Darmstadt Graphics Group, CC-BY 4.0; '
            'from a CC0 model by Unity Fan. Optimised and rebadged for InkPro.'
        )

        json_chunk = json.dumps(gltf, separators=(',', ':')).encode()
        json_chunk += b' ' * (-len(json_chunk) % 4)
        bin_chunk = pad4(bytes(out))
        total = 12 + 8 + len(json_chunk) + 8 + len(bin_chunk)
        glb = (
            struct.pack('<4sII', b'glTF', 2, total)
            + struct.pack('<I4s', len(json_chunk), b'JSON') + json_chunk
            + struct.pack('<I4s', len(bin_chunk), b'BIN\0') + bin_chunk
        )

        target = Path(settings.BASE_DIR) / 'static' / 'models' / 'car.glb'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(glb)
        self.stdout.write(self.style.SUCCESS(
            f'Wrote {target} ({len(glb) / 1e6:.1f} MB, from {len(raw) / 1e6:.1f} MB)'
        ))
        self.stdout.write('Now compress it with gltfpack: see static/models/README.md.')

    def plate(self, Image):
        """A 512x128 number plate: the on-dark InkPro logo centred on black."""
        logo_path = Path(settings.BASE_DIR) / 'static' / 'img' / 'inkpro-logo-on-dark.png'
        plate = Image.new('RGB', (512, 128), PLATE_BLACK)
        logo = Image.open(logo_path).convert('RGBA')
        logo.thumbnail((440, 112), Image.LANCZOS)
        plate.paste(logo, ((512 - logo.width) // 2, (128 - logo.height) // 2), logo)
        buffer = io.BytesIO()
        plate.save(buffer, 'PNG', optimize=True)
        return buffer.getvalue()
