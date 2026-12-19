#!/usr/bin/env python3
"""Run the route generator bundled in the pinned shared nginx image."""
import argparse
import json
import os
from pathlib import Path
import subprocess
root = Path(os.environ['MYSCOUTEE_PACKAGING_PROJECT_ROOT']).resolve()
defaults = json.loads((Path(__file__).resolve().parent.parent / 'lib/defaults.json').read_text())
settings = json.loads((root / 'config/packaging/release/settings.json').read_text())
image = os.environ.get('NGINX_BASE_IMAGE', settings.get('build', {}).get('nginxNativeImage', defaults['build']['nginxNativeImage']))
source = subprocess.check_output(['docker', 'run', '--rm', '--network=none',
    '--entrypoint', 'cat', image, '/opt/myscoutee-nginx/tools/render-routes.py'], text=True)
# The pinned nginx image owns the route parser. Its default source path can
# predate the current application checkout, so supply the Java root explicitly.
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--check', action='store_true')
args = parser.parse_args()
renderer = {'PROJECT_ROOT': root, '__name__': 'myscoutee_routes'}
exec(compile(source, image + '/tools/render-routes.py', 'exec'), renderer)
java = root / 'server/app/java/src/main/java'
if not java.is_dir():
    raise SystemExit(f'Missing Java sources at {java}. Initialize the application checkout before rendering routes.')
renderer['JAVA'] = java
rendered = renderer['inventory']()
# The nginx parser sees the product checkout. Base controllers arrive through
# Maven, so include their public paths for the domains used by this product.
domains = root / 'server/app/java/gradle/base-domains.json'
if domains.is_file():
    shared = json.loads((Path(__file__).resolve().parent.parent / 'lib/base-public-routes.json').read_text())
    header, *rows = rendered.splitlines()
    routes = {json.loads(row.removesuffix(' 1;')) for row in rows}
    for domain in json.loads(domains.read_text()):
        routes.update(shared.get(domain, []))
    rendered = header + '\n' + ''.join(json.dumps(route) + ' 1;\n' for route in sorted(routes))
output = renderer['OUTPUT']
if args.check:
    if output.read_text() != rendered:
        raise SystemExit('nginx URL inventory is stale. Regenerate the public routes before packaging.')
else:
    output.write_text(rendered)
