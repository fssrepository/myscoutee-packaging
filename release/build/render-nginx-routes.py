#!/usr/bin/env python3
"""Run the route generator bundled in the pinned shared nginx image."""
import argparse
import json
import os
import re
from pathlib import Path
import subprocess
root = Path(os.environ['MYSCOUTEE_PACKAGING_PROJECT_ROOT']).resolve()
frontend = Path(subprocess.check_output(['bash', '-ec',
    'source "$1"; release_frontend_directory "$2"', '_',
    Path(__file__).resolve().parents[1] / 'lib/release-config.sh', root], text=True).strip())
if frontend.name == 'react':
    # The single-page example only serves /. Keep the monolith's checked-in
    # API and public URL policy without loading the Angular route compiler.
    inventory = (root / 'config/nginx/http/public-routes.map').read_text().splitlines()
    if '"/" 1;' not in inventory:
        raise SystemExit('Missing public root for the React example')
    raise SystemExit(0)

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
# Embedded applications use Base routes. An app with its own routes owns the inventory.
base = frontend / 'node_modules/@fssrepository/myscoutee-base'
if not (frontend / 'src/app/app.routes.ts').is_file():
    frontend = base
os.environ['MYSCOUTEE_FRONTEND_DIR'] = str(frontend)
rendered = renderer['inventory']()
# The nginx parser sees the product checkout. Base controllers arrive through
# Maven, so include their public paths for the domains used by this product.
domains = root / 'server/app/java/gradle/base-domains.json'
if domains.is_file():
    shared = json.loads((Path(__file__).resolve().parent.parent / 'lib/base-public-routes.json').read_text())
    header, *rows = rendered.splitlines()
    routes = {json.loads(row.removesuffix(' 1;')) for row in rows}
    # Both route trees delegate the static document routes to this package.
    documents = (base / 'dist/app/public-routes.js').read_text()
    routes.update('/' + path for path in re.findall(r"\bpath:\s*'([a-z0-9-]+)'", documents))
    for domain in json.loads(domains.read_text()):
        routes.update(shared.get(domain, []))
    rendered = header + '\n' + ''.join(json.dumps(route) + ' 1;\n' for route in sorted(routes))
output = renderer['OUTPUT']
if args.check:
    if output.read_text() != rendered:
        raise SystemExit('nginx URL inventory is stale. Regenerate the public routes before packaging.')
else:
    output.write_text(rendered)
