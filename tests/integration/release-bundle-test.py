#!/usr/bin/env python3
"""Real signatures over disposable packages; never use deployment keys or hosts."""
import base64
import hashlib
import importlib.util
import itertools
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import unittest

ROOT = Path(os.environ.get('MYSCOUTEE_PACKAGING_PROJECT', Path.cwd())).resolve()
SOURCE = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('release_bundle', SOURCE / 'release/signing/prepare-release.py')
bundle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bundle)


class ReleaseBundle(unittest.TestCase):
    def check_host_download(self, work, source, output, catalog, fingerprint):
        # Execute both modes with a real signed DEB. Stop at the mandatory backup.
        commands = work / 'commands'
        commands.mkdir()
        log = work / 'calls'
        def stub(name, script):
            file = commands / name
            file.write_text('#!/bin/bash\nset -eu\necho "' + name + ' $*" >> "$CALLS"\n' + script)
            file.chmod(0o755)
        stub('ssh', 'printf "%s" "${!#}" > "$CALLS.ssh"')
        stub('scp', 'exit 98')
        stub('curl', '''
while [[ "$1" != --output ]]; do shift; done
cp "$RELEASE/${4##*/}" "$2"
if [[ "$2" == *.deb && "$CORRUPT" == yes ]]; then printf x >> "$2"; fi
''')
        stub('dpkg-query', 'printf "%s" "$INSTALLED"')
        stub('env', 'exit 91')
        stub('apt-get', 'exit 92')
        stub('dpkg', '''case "$1" in
  --validate-version|--compare-versions) exec /usr/bin/dpkg "$@" ;;
  *) exit 93 ;;
esac''')
        url = catalog['artifact_url']
        config = work / 'install.env'
        config.write_text(f'REMOTE_HOST=test.invalid\nREMOTE_USER=test\nRELEASE_PUBLIC_KEY_FINGERPRINT={fingerprint}\n')
        def invoke(*args, corrupt='no', installed='1.6.1-go'):
            log.write_text('')
            (work / 'calls.ssh').unlink(missing_ok=True)
            return subprocess.run(['bash', SOURCE / 'client-tools/install.sh', *args], text=True,
                capture_output=True, env=dict(os.environ, CONFIG_FILE=str(config), CALLS=str(log),
                RELEASE=str(output), CORRUPT=corrupt, INSTALLED=installed, MYSCOUTEE_PACKAGING_PROJECT_ROOT=str(source),
                PATH=str(commands) + ':/usr/bin:/bin'))
        result = invoke(url)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sum(line.startswith('ssh ') for line in log.read_text().splitlines()), 1)
        self.assertNotIn('scp ', log.read_text())
        self.assertNotIn('curl ', log.read_text())
        self.assertIn('/client-tools/install.sh', log.read_text())
        self.assertIn('--local', log.read_text())
        result = invoke('--local', url, fingerprint)
        self.assertEqual(result.returncode, 91, result.stderr)
        self.assertIn('MYSCOUTEE_BACKUP_REQUIRE_COMPLETE=true', log.read_text())
        self.assertNotIn('ssh ', log.read_text())
        self.assertEqual(log.read_text().count('.deb\n'), 1)
        for location, key, options, message in [
                (url, 'sha256:' + '0'*64, {}, 'trusted fingerprint'),
                (url, fingerprint, {'corrupt': 'yes'}, 'does not match signed release'),
                (url, fingerprint, {'installed': '1.6.2-go'}, 'refusing downgrade'),
                (url.replace('github.com', 'other.invalid'), fingerprint, {}, 'GitHub release DEB URL'),
                (url.replace('/v1.6.1/', '/v1.6.2/'), fingerprint, {}, 'tag, product or Debian filename mismatch')]:
            result = invoke('--local', location, key, **options)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(message, result.stderr)
            self.assertNotIn('backup-production.sh', log.read_text())
            if key != fingerprint or location != url:
                self.assertNotIn('.deb\n', log.read_text())

        def host_args():
            command = (work / 'calls.ssh').read_text()
            tokens = shlex.split(next(part for part in command.split(';') if '--local' in part))
            return tokens[tokens.index('--local'):]

        # A local signing key is never part of the server invocation.
        key_path = work / 'test-private.pem'
        repo = url.split('github.com/')[1].split('/releases/')[0]
        config.write_text(config.read_text() + f'LOCAL_SIGNING_REPOSITORY={repo}\nLOCAL_SIGNING_KEY_PATH={key_path}\n')
        release = output / 'v1.6.1'
        asset = dict(name=url.split('/')[-1], browser_download_url=url, state='uploaded',
                     size=catalog['artifact_size_bytes'], digest=catalog['artifact_sha256'])
        listing = dict(tag_name='v1.6.1', draft=False, assets=[asset])
        self.assertNotEqual(invoke(url).returncode, 0)
        self.assertNotIn('ssh ', log.read_text())
        release.write_text(json.dumps(listing))
        result = invoke(url)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(str(key_path), log.read_text())
        self.assertNotIn(key_path.read_text().splitlines()[1], log.read_text())
        self.assertNotIn('scp ', log.read_text())
        self.assertFalse(any(line.startswith('curl ') and line.endswith('.deb') for line in log.read_text().splitlines()))
        args = host_args()
        self.assertEqual(args[:3], ['--local', url, fingerprint])
        self.assertEqual(len(args), 7)
        result = invoke(*args)
        self.assertEqual(result.returncode, 91, result.stderr)
        self.assertIn('MYSCOUTEE_BACKUP_REQUIRE_COMPLETE=true', log.read_text())
        for index, value in [(1, url.replace('/example/', '/another/')), (3, '1'),
                             (4, 'sha256:' + '0'*64), (6, base64.b64encode(bytes(64)).decode())]:
            tampered = args.copy()
            tampered[index] = value
            result = invoke(*tampered)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('curl ', log.read_text())
            self.assertNotIn('backup-production.sh', log.read_text())
        self.assertIn('does not match signed release', invoke(*args, corrupt='yes').stderr)
        asset['digest'] = 'sha256:' + '0'*64
        release.write_text(json.dumps(listing))
        self.assertIn('checksum does not match', invoke(url).stderr)
        self.assertNotIn('ssh ', log.read_text())
        # Signed or partially signed releases never fall back, even with local approval enabled.
        manifest = next(output.glob('*-release_*.json'))
        listing['assets'].append({'name': manifest.name})
        release.write_text(json.dumps(listing))
        result = invoke(url)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(host_args(), ['--local', url, fingerprint])
        original = manifest.read_bytes()
        manifest.write_text('{}')
        result = invoke('--local', url, fingerprint)
        manifest.write_bytes(original)
        self.assertIn('manifest schema', result.stderr)
        self.assertNotIn('backup-production.sh', log.read_text())

    def test_native_and_minimal_project_complete_catalog(self):
        for project, suffix in itertools.product(('myscoutee', 'sample-template'), ('', '-java', '-go', '-rust', '-python', '-nodejs', '-dotnet', '-php')):
            version = '1.6.1' if suffix else '1.0.0'
            minimum = '1.6.0' if suffix else version
            catalog_name = f'myscoutee-update{suffix}.json'
            with self.subTest(project=project, suffix=suffix), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                source = work / 'source'
                for relative in ('config/packaging/release/update-compatibility-policy.json',
                                 'config/packaging/release-project.json'):
                    target = source / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    origin = ROOT / relative
                    if relative == 'config/packaging/release-project.json' and (ROOT / 'config/packaging/release-project.json').exists():
                        origin = ROOT / 'config/packaging/release-project.json'
                    shutil.copyfile(origin, target)
                    target.chmod(0o644)
                dependency = 'config/packaging/node_modules/@fssrepository/myscoutee-packaging'
                shutil.copytree(ROOT / dependency, source / dependency)
                shutil.copyfile(ROOT / 'config/packaging/package.json', source / 'config/packaging/package.json')
                policy_path = source / 'config/packaging/release-project.json'
                policy = json.loads(policy_path.read_text())
                policy['packageName'] = project
                if project != 'myscoutee':
                    policy['images'] = [row for row in policy['images']
                                        if row['service'] not in ('registry-demo', 'payment-simulator')]
                    for row in policy['images']:
                        row['repository'] = row['repository'].replace('myscoutee-', project + '-')
                        row['sinceVersion'] = '1.0.0'
                policy_path.write_text(json.dumps(policy))
                output = work / 'release'
                output.mkdir()
                package = work / 'package'
                (package / 'DEBIAN').mkdir(parents=True)
                (package / 'DEBIAN/control').write_text(
                    f'Package: {project}\nVersion: {version}{suffix}\nArchitecture: amd64\n'
                    'Maintainer: Test <test@example.invalid>\nDescription: Signing fixture\n')
                marker = package / f'opt/{project}/packaging/VERSION'
                marker.parent.mkdir(parents=True)
                marker.write_text(version + '\n')
                deb = output / f'{project}_{version}{suffix}_amd64.deb'
                client = work / 'client'
                client.mkdir()
                for name in ('README.md', 'install.env.example', 'install.sh', 'purge.sh',
                             'forward-localhost.sh', 'remote-transport.sh', 'verify-deployment/run.mjs'):
                    target = client / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text('fixture\n')
                for name in ('release-project.sh', 'release-project.json'):
                    origin = source / ('config/packaging/release-project.json' if name.endswith('.json') else dependency + '/release/lib/release-project.sh')
                    shutil.copyfile(origin, client / name)
                for name in ('verify-release.sh', 'client-project.sh'):
                    shutil.copyfile(source / dependency / 'client-tools' / name, client / name)
                (client / 'VERSION').write_text(version + '\n')
                archive = output / f'{project}-client-tools_{version}.tar.gz'
                with tarfile.open(archive, 'w:gz') as stream:
                    stream.add(client, arcname='.')
                key = work / 'test-private.pem'
                subprocess.run(['openssl', 'genpkey', '-algorithm', 'Ed25519', '-out', key], check=True)
                key.chmod(0o600)
                args = (deb, archive, key, 'v' + version, minimum, version, 'example/' + project, 'stable', source)
                embedded = package / 'usr/share' / project / archive.name
                embedded.parent.mkdir(parents=True)
                build = ['dpkg-deb', '--root-owner-group', '--build', package, deb]
                for content in (None, b'different client tools'):
                    if content is not None:
                        embedded.write_bytes(content)
                    subprocess.run(build, check=True, stdout=subprocess.DEVNULL)
                    with self.assertRaises(subprocess.CalledProcessError):
                        bundle.prepare_release(*args)
                    self.assertFalse((output / 'RELEASE.json').exists())
                shutil.copyfile(archive, embedded)
                subprocess.run(build, check=True, stdout=subprocess.DEVNULL)
                record = bundle.prepare_release(*args)
                self.assertTrue(record['artifactSignaturesVerified'])
                self.assertTrue(record['updateManifestSignatureVerified'])
                self.assertCountEqual(record['upload'], [
                    deb.name, deb.name + '.sha256', f'{project}-release_{version}{suffix}.json',
                    catalog_name, 'release-public.pem'])
                self.assertTrue((output / (archive.name + '.sha256')).is_file())
                self.assertTrue(all((output / name).is_file() for name in record['upload']))
                self.assertFalse(any('private' in name for name in record['upload']))
                envelope = json.loads((output / catalog_name).read_text())
                catalog = json.loads(base64.b64decode(envelope['manifestBase64'], validate=True))
                self.assertEqual(catalog['artifact_sha256'], 'sha256:' + hashlib.sha256(deb.read_bytes()).hexdigest())
                self.assertEqual(catalog['artifact_size_bytes'], deb.stat().st_size)
                self.assertEqual(catalog['artifact_url'], f'https://github.com/example/{project}/releases/download/v{version}/{deb.name}')
                self.assertFalse(catalog['backup_required'])
                if suffix == '-go':
                    self.check_host_download(work, source, output, catalog, record['trustedPublicKeySpkiSha256'])
                before = {name: (output / name).read_bytes() for name in record['upload']}
                with self.assertRaisesRegex(ValueError, 'already exists'):
                    bundle.prepare_release(*args)
                self.assertEqual(before, {name: (output / name).read_bytes() for name in record['upload']})
                with self.assertRaisesRegex(ValueError, 'Tag/channel'):
                    bundle.prepare_release(deb, archive, key, 'v1.0.1', *args[4:])
                message, signature = work / 'message', work / 'signature'
                message.write_bytes(b'myscoutee-update-catalog-v1\n' + base64.b64decode(envelope['manifestBase64']) + b' ')
                signature.write_bytes(base64.b64decode(envelope['signature']))
                check = subprocess.run(['openssl', 'pkeyutl', '-verify', '-pubin', '-inkey', output / 'release-public.pem', '-rawin', '-in', message, '-sigfile', signature], capture_output=True)
                self.assertNotEqual(check.returncode, 0, 'Modified catalog bytes must fail signature verification')



if __name__ == '__main__':
    unittest.main()
