"""
Pack the NetBox device type library into the plugin.

    git clone --depth 1 https://github.com/netbox-community/devicetype-library
    python scripts/build_library.py devicetype-library

Writes netbox_import/device_type_library.zip: index.json with one line for each
device type, and one file for each manufacturer with the definitions.
The library is in the public domain (CC0).
"""
import datetime
import json
import sys
import zipfile
from pathlib import Path

import yaml

TARGET = Path(__file__).parent.parent / 'netbox_import' / 'device_type_library.zip'
#: Say that the library has a picture. The pictures are not packed.
LEFT_OUT = ('front_image', 'rear_image')
Loader = getattr(yaml, 'CSafeLoader', yaml.SafeLoader)


def main(folder):
    makers, index = {}, []
    for path in sorted(Path(folder, 'device-types').glob('*/*.y*ml')):
        data = yaml.load(path.read_text(encoding='utf-8'), Loader)
        for name in ('manufacturer', 'model', 'part_number', 'slug'):
            data[name] = str(data.get(name) or '')
        makers.setdefault(data['manufacturer'], {})[data['slug']] = {
            name: value for name, value in data.items() if name not in LEFT_OUT}
    for number, maker in enumerate(sorted(makers)):
        for slug, data in sorted(makers[maker].items()):
            index.append([slug, maker, data['model'], data['part_number'], f'{data["u_height"]:g}',
                          len(data.get('interfaces') or ()), f'{number}.json'])
    if len({line[0] for line in index}) != len(index):
        sys.exit('Two device types have the same slug.')

    files = {'index.json': {'date': datetime.date.today().isoformat(), 'types': index}}
    files.update({f'{number}.json': makers[maker] for number, maker in enumerate(sorted(makers))})
    with zipfile.ZipFile(TARGET, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, content in files.items():
            # A fixed time, so that the same library gives the same file.
            info = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, json.dumps(content, separators=(',', ':'), ensure_ascii=False, default=str))
    print(f'{len(index)} device types, {TARGET.stat().st_size // 1024} kB')


if __name__ == '__main__':
    main(*sys.argv[1:])
