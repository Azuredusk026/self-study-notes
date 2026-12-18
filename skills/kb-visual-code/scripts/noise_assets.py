"""Check the two noise references offline. Use --fetch to also compare upstream bytes."""

import argparse
import hashlib
import json
from pathlib import Path
from urllib.request import Request, urlopen

KB = Path(__file__).resolve().parents[3] / '知识库'
ARTICLE = '01_数学与采样/程序噪声'
IMAGE = 'noise/Perlin_noise_example.png'
EXAMPLE = 'stb_perlin.h.txt'
COMMONS = 'https://commons.wikimedia.org/wiki/File:Perlin_noise_example.png'
PNG_URL = 'https://upload.wikimedia.org/wikipedia/commons/8/88/Perlin_noise_example.png'
REVISION = '21866938dc8288aec83f31bb02e655a0d3847cd7'
SOURCE = f'https://github.com/nothings/stb/blob/{REVISION}/stb_perlin.h'
RAW_URL = f'https://raw.githubusercontent.com/nothings/stb/{REVISION}/stb_perlin.h'


def check_bytes(path, data, expected):
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected:
        raise ValueError(f'{path.name} SHA-256 mismatch, got {digest}')
    if path.name == EXAMPLE:
        for notice in (b'ALTERNATIVE A - MIT License', b'Copyright (c) 2017 Sean Barrett',
                       b'ALTERNATIVE B - Public Domain', b'float stb_perlin_fbm_noise3('):
            if notice not in data:
                raise ValueError(f'Missing {notice!r}')
    elif not (data.startswith(b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR') and
              data[16:24] == (1000).to_bytes(4, 'big') * 2):
        raise ValueError('Expected 1000 x 1000 PNG')


def verify(path, url, expected, fetch):
    if fetch:
        request = Request(url, headers={'User-Agent': 'KBVisualCode/1.0 (local study notes, image attribution)'})
        with urlopen(request, timeout=25) as response:
            data = response.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise ValueError('Download exceeds 1 MiB')
        check_bytes(path, data, expected)
        if not path.exists():
            path.parent.mkdir(exist_ok=True)
            with path.open('xb') as target:
                target.write(data)
    check_bytes(path, path.read_bytes(), expected)
    print('OK', path.name, expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fetch', action='store_true', help='Check upstream and restore missing files only')
    args = parser.parse_args()
    registry = json.loads((KB / 'assets/registry.json').read_text(encoding='utf-8'))
    assets = registry['assets']
    for field in ('asset_id', 'local_path'):
        if len({item[field] for item in assets}) != len(assets):
            raise ValueError(f'Duplicate {field}')
    image, = [item for item in assets if item['asset_id'] == 'noise-perlin-grayscale']
    example_dir = KB / 'examples/noise'
    code = json.loads((example_dir / 'source.json').read_text(encoding='utf-8'))
    if (image['local_path'] != IMAGE or image['source_url'] != COMMONS or
            image['author'] != 'Lord Belbury' or not image['license'].startswith('CC0 1.0') or
            image['publication_status'] != 'adopted' or ARTICLE not in image['article_usage']):
        raise ValueError('Check Commons metadata')
    if (code['file'] != EXAMPLE or code['source_url'] != SOURCE or
            code['author'] != 'Sean Barrett' or code['license'] != 'MIT'):
        raise ValueError('Check stb metadata')
    verify(KB / 'assets' / IMAGE, PNG_URL, image['sha256'], args.fetch)
    verify(example_dir / EXAMPLE, RAW_URL, code['sha256'], args.fetch)
    article = (KB / (ARTICLE + '.md')).read_text(encoding='utf-8')
    for text in ('## ' + image['section_usage'], f'](../assets/{IMAGE})', image['caption'],
                 f'](../examples/noise/{EXAMPLE})', 'stb_perlin_fbm_noise3'):
        if not text or text not in article:
            raise ValueError(f'Missing article reference {text!r}')
    print('OK noise metadata and article references')


if __name__ == '__main__':
    main()
